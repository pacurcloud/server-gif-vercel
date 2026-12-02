"""Stickers con sonido (#s+a).

WhatsApp no documenta este formato. Según el bot original (``utils/soundSticker.js``) un sticker con
sonido es un ``Message`` cuyo único campo es el 134 (``audioStickerMessage``) que envuelve a un
``stickerMessage`` con un ``AudioMessage`` en el campo 26. Aquí se compone ese mensaje a nivel de
bytes protobuf, sin depender de las clases generadas por ninguna librería.

ESTADO: la parte multimedia (audio Opus, forma de onda) y la composición binaria están probadas
con tests; el envío real a WhatsApp NO se ha podido verificar. Por eso ``#s+a`` siempre tiene un
respaldo (sticker normal + audio aparte) y puede desactivarse en Ajustes.
"""

from __future__ import annotations

import json
import logging
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .ffmpeg import Tools, run_ffmpeg

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

log = logging.getLogger("botstickers.soundsticker")

# Campos protobuf (waE2E)
SOUND_STICKER_FIELD = 134  # Message.audioStickerMessage (FutureProofMessage)
FUTURE_PROOF_MESSAGE = 1  # FutureProofMessage.message
MESSAGE_STICKER = 26  # Message.stickerMessage
STICKER_AUDIO = 26  # StickerMessage.audioMessage (extensión no oficial)
STICKER_PREMIUM = 24
AUDIO_CONTEXT_INFO = 17
CONTEXT_MEDIA_DOMAIN_INFO = 74
MEDIA_KEY_DOMAIN_E2EE_CHAT = 1
WAVEFORM_BARS = 32


@dataclass(frozen=True)
class StickerAudio:
    path: Path  # .ogg Opus
    seconds: int
    waveform: bytes | None


# --------------------------------------------------------------------------- audio
def ogg_opus_duration(data: bytes) -> float | None:
    """Duración real en segundos de un Ogg/Opus leyendo el último granule y OpusHead pre-skip."""
    try:
        last = data.rfind(b"OggS")
        head = data.find(b"OpusHead")
        if last < 0 or head < 0 or last + 14 > len(data) or head + 12 > len(data):
            return None
        (granule,) = struct.unpack_from("<Q", data, last + 6)
        (pre_skip,) = struct.unpack_from("<H", data, head + 10)
        return max(0.0, granule - pre_skip) / 48000.0
    except Exception:
        return None


def _audio_lead_seconds(tools: Tools, source: Path, max_lead: float = 30.0) -> float:
    """Si el video empieza después del audio (start_time), devuelve el desfase para recortarlo."""
    cmd = [
        tools.ffprobe, "-v", "error", "-show_entries",
        "format=start_time:stream=codec_type,start_time", "-of", "json", str(source),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=15, creationflags=_NO_WINDOW, check=False)
        data = json.loads(proc.stdout or b"{}")
        streams = data.get("streams") or []
        v_start = next((float(s["start_time"]) for s in streams if s.get("codec_type") == "video" and s.get("start_time") is not None), None)
        a_start = next((float(s["start_time"]) for s in streams if s.get("codec_type") == "audio" and s.get("start_time") is not None), None)
        base = float((data.get("format") or {}).get("start_time") or 0.0)
        if v_start is None or a_start is None or v_start <= a_start:
            return 0.0
        lead = v_start - base
        return lead if 0.01 < lead < max_lead else 0.0
    except Exception:
        return 0.0


def extract_sticker_audio(tools: Tools, source: Path, seconds: float, out: Path) -> StickerAudio | None:
    """Audio Opus mono 48 kHz del video + forma de onda de 32 barras. None si no hay audio útil."""
    lead = _audio_lead_seconds(tools, source)
    trim = f"atrim=start={lead:.3f},asetpts=PTS-STARTPTS," if lead else ""
    try:
        run_ffmpeg(tools, [
            "-i", source, "-vn", "-map", "0:a:0", "-af", f"{trim}aresample=48000:async=1:first_pts=0",
            "-t", f"{seconds:.3f}", "-c:a", "libopus", "-b:a", "48k", "-ac", "1", "-ar", "48000",
            "-application", "audio", "-map_metadata", "-1", "-f", "ogg", out,
        ])
    except Exception as exc:
        log.info("Sin audio utilizable para el sticker: %s", exc)
        return None
    if not out.exists():
        return None
    raw = out.read_bytes()
    real = ogg_opus_duration(raw)
    if len(raw) <= 1024 or (real is not None and real < 0.3):
        out.unlink(missing_ok=True)
        return None
    return StickerAudio(out, max(1, round(real if real is not None else seconds)), _waveform(tools, out))


def _waveform(tools: Tools, ogg: Path) -> bytes | None:
    try:
        with tempfile.TemporaryDirectory() as tmp:
            pcm = Path(tmp) / "a.pcm"
            run_ffmpeg(tools, ["-i", ogg, "-f", "s16le", "-ac", "1", "-ar", "8000", pcm])
            raw = pcm.read_bytes()
    except Exception:
        return None
    samples = struct.unpack(f"<{len(raw) // 2}h", raw[: len(raw) // 2 * 2])
    if not samples:
        return None
    per = max(1, len(samples) // WAVEFORM_BARS)
    peaks = [max((abs(v) for v in samples[i * per:(i + 1) * per]), default=0) for i in range(WAVEFORM_BARS)]
    top = max(peaks) or 1
    return bytes(round(p / top * 99) for p in peaks)


# --------------------------------------------------------------------------- protobuf a mano
def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def f_varint(field: int, value: int) -> bytes:
    return varint(field << 3) + varint(value)


def f_bytes(field: int, data: bytes) -> bytes:
    return varint(field << 3 | 2) + varint(len(data)) + data


def parse_fields(buf: bytes) -> list[tuple[int, int, Any]]:
    """Decodificador mínimo: [(campo, tipo_wire, valor)]. Lo usan los tests y #s+a para validar."""
    out: list[tuple[int, int, Any]] = []
    pos = 0

    def read_varint() -> int:
        nonlocal pos
        shift = value = 0
        while True:
            b = buf[pos]
            pos += 1
            value |= (b & 0x7F) << shift
            if b < 0x80:
                return value
            shift += 7

    while pos < len(buf):
        tag = read_varint()
        field, wire = tag >> 3, tag & 7
        if wire == 0:
            out.append((field, wire, read_varint()))
        elif wire == 2:
            n = read_varint()
            out.append((field, wire, buf[pos:pos + n]))
            pos += n
        elif wire == 1:
            out.append((field, wire, buf[pos:pos + 8]))
            pos += 8
        elif wire == 5:
            out.append((field, wire, buf[pos:pos + 4]))
            pos += 4
        else:
            raise ValueError(f"wire type no soportado: {wire}")
    return out


def build_audio_message(upload: Any, audio: StickerAudio) -> bytes:
    """``AudioMessage`` a partir de la respuesta de subida de neonize/whatsmeow."""
    media_key = bytes(getattr(upload, "MediaKey", b"") or b"")
    if not media_key:
        raise ValueError("La subida no devolvió MediaKey")
    msg = b""
    if getattr(upload, "URL", ""):
        msg += f_bytes(1, upload.URL.encode())
    msg += f_bytes(2, b"audio/ogg; codecs=opus")
    msg += f_bytes(3, bytes(getattr(upload, "FileSHA256", b"") or b""))
    msg += f_varint(4, int(getattr(upload, "FileLength", 0) or audio.path.stat().st_size))
    msg += f_varint(5, audio.seconds)
    msg += f_bytes(7, media_key)
    msg += f_bytes(8, bytes(getattr(upload, "FileEncSHA256", b"") or b""))
    if getattr(upload, "DirectPath", ""):
        msg += f_bytes(9, upload.DirectPath.encode())
    msg += f_varint(10, 0 if not hasattr(upload, "MediaKeyTimestamp") else int(upload.MediaKeyTimestamp or 0))
    if audio.waveform:
        msg += f_bytes(19, audio.waveform)
    # contextInfo.mediaDomainInfo: el cliente lo usa para descifrar el audio del sticker
    domain = f_varint(1, MEDIA_KEY_DOMAIN_E2EE_CHAT) + f_bytes(2, media_key)
    return msg + f_bytes(AUDIO_CONTEXT_INFO, f_bytes(CONTEXT_MEDIA_DOMAIN_INFO, domain))


def compose_sound_sticker(sticker_message: bytes, audio_message: bytes) -> bytes:
    """Bytes de un ``Message`` con ``audioStickerMessage`` listo para enviar.

    ``sticker_message`` = ``StickerMessage`` ya serializado (el que genera la librería para un sticker normal).
    """
    sticker = sticker_message + f_varint(STICKER_PREMIUM, 0) + f_bytes(STICKER_AUDIO, audio_message)
    inner = f_bytes(MESSAGE_STICKER, sticker)  # Message{stickerMessage}
    return f_bytes(SOUND_STICKER_FIELD, f_bytes(FUTURE_PROOF_MESSAGE, inner))


def unwrap_sound_sticker_message(raw_message: bytes) -> bytes | None:
    """Extrae el ``Message`` interno de un ``audioStickerMessage`` (campo 134 -> campo 1)."""
    try:
        for field, wire, val in parse_fields(raw_message):
            if field == SOUND_STICKER_FIELD and wire == 2:
                for inner_f, inner_w, inner_v in parse_fields(val):
                    if inner_f == FUTURE_PROOF_MESSAGE and inner_w == 2:
                        return inner_v
    except Exception:
        return None
    return None


def extract_embedded_audio_bytes(raw_sticker_message: bytes) -> bytes | None:
    """Extrae los bytes de ``AudioMessage`` (campo 26) incrustados en un ``StickerMessage``."""
    try:
        for field, wire, val in parse_fields(raw_sticker_message):
            if field == STICKER_AUDIO and wire == 2:
                return val
    except Exception:
        return None
    return None
