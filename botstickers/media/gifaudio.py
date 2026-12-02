"""Pipeline de ``#m-ga``: MP4 -> paquete "GIF + audio".

Un ``.gif`` real no puede contener audio, y WhatsApp reproduce los "GIF" (videos con la
bandera ``gifPlayback``) en bucle y sin sonido. Por eso se genera un paquete:

* ``<nombre>.gif``          GIF real optimizado con paleta (para guardar/compartir fuera de WhatsApp)
* ``<nombre>_loop.mp4``     H.264 sin audio, para enviarse como GIF de WhatsApp (``gifPlayback``)
* ``<nombre>_sound.mp4``    H.264 + AAC: la misma animación conservando el audio dentro del archivo
* ``<nombre>.ogg``          el audio solo, Opus (formato nativo de WhatsApp para notas de voz)
"""

from __future__ import annotations

import logging
import secrets
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from ..errors import MediaError, UserError
from .fast_core import prevalidate_media_file
from .ffmpeg import MediaInfo, Tools, probe, run_ffmpeg

log = logging.getLogger("botstickers.mga")

WHATSAPP_VIDEO_LIMIT = 15 * 1024 * 1024  # WhatsApp admite ~16 MB por video
GIF_SOFT_LIMIT = 8 * 1024 * 1024
ENCODE_TIMEOUT = 180.0


@dataclass(frozen=True)
class GifAudioOptions:
    max_seconds: int = 30
    width: int = 480
    fps: int = 15
    make_gif: bool = True
    make_loop: bool = True
    make_audio: bool = True


@dataclass(frozen=True)
class GifAudioResult:
    folder: Path
    info: MediaInfo
    seconds: float
    loop_video: Path | None
    sound_video: Path
    gif: Path | None
    audio: Path | None

    @property
    def has_audio(self) -> bool:
        return self.audio is not None

    @property
    def files(self) -> list[Path]:
        return [p for p in (self.gif, self.loop_video, self.sound_video, self.audio) if p]


def process_video(
    tools: Tools, source: Path, out_root: Path, opts: GifAudioOptions, *, name: str | None = None
) -> GifAudioResult:
    ok, detail, _size = prevalidate_media_file(source)
    if not ok:
        raise UserError(f"Archivo de video no válido ({detail}).")
    info = probe(tools, source)
    if not info.has_video:
        raise UserError("El archivo no contiene video. Envía un MP4.")
    seconds = min(info.duration, opts.max_seconds) if info.duration > 0 else float(opts.max_seconds)
    if seconds < 0.2:
        raise UserError("El video es demasiado corto.")

    name = name or f"mga_{time.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(2)}"
    folder = out_root / name
    folder.mkdir(parents=True, exist_ok=False)
    try:
        sound = _encode_sound_video(tools, source, folder / f"{name}_sound.mp4", info, seconds, opts)
        loop = _strip_audio(tools, sound, folder / f"{name}_loop.mp4") if opts.make_loop else None
        gif = _make_gif(tools, source, folder / f"{name}.gif", seconds, opts) if opts.make_gif else None
        audio = _extract_audio(tools, source, folder / f"{name}.ogg", seconds) if (opts.make_audio and info.has_audio) else None
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)  # no dejar carpetas a medias
        raise
    log.info(
        "#m-ga listo: %.1fs, audio=%s, gif=%s",
        seconds, "sí" if audio else "no", f"{gif.stat().st_size // 1024} KB" if gif else "no",
    )
    return GifAudioResult(folder, info, seconds, loop, sound, gif, audio)


def _scale(width: int) -> str:
    # 'min(...)' evita ampliar videos pequeños; h=-2 mantiene proporción con alto par (exigido por H.264).
    return f"scale=w='min({width},iw)':h=-2:flags=lanczos"


def _encode_sound_video(
    tools: Tools, source: Path, out: Path, info: MediaInfo, seconds: float, opts: GifAudioOptions
) -> Path:
    fps = round(min(opts.fps, info.fps) if info.fps > 0 else opts.fps, 3)
    audio_args = ["-c:a", "aac", "-b:a", "96k", "-ac", "2"] if info.has_audio else ["-an"]
    attempts = [(opts.width, 27), (opts.width, 31), (opts.width, 35), (min(opts.width, 320), 37)]
    for width, crf in attempts:
        run_ffmpeg(
            tools,
            [
                "-i", source, "-t", f"{seconds:.3f}",
                "-vf", f"fps={fps},{_scale(width)},format=yuv420p",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", crf, "-movflags", "+faststart",
                *audio_args, out,
            ],
            timeout=ENCODE_TIMEOUT,
        )
        if out.stat().st_size <= WHATSAPP_VIDEO_LIMIT:
            return out
        log.info("MP4 de %.1f MB (crf %s, %spx): se recomprime.", out.stat().st_size / 1048576, crf, width)
    raise UserError("El video queda demasiado pesado para WhatsApp. Prueba con uno más corto.")


def _strip_audio(tools: Tools, sound_video: Path, out: Path) -> Path:
    run_ffmpeg(tools, ["-i", sound_video, "-an", "-c:v", "copy", "-movflags", "+faststart", out])
    return out


def _make_gif(tools: Tools, source: Path, out: Path, seconds: float, opts: GifAudioOptions) -> Path:
    fps = min(12, opts.fps)  # los GIF pesan mucho: >12 fps casi no se nota
    for width in (min(opts.width, 400), 320, 240):
        graph = (
            f"fps={fps},{_scale(width)},split[a][b];"
            "[a]palettegen=max_colors=128:stats_mode=diff[p];"
            "[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle"
        )
        run_ffmpeg(tools, ["-i", source, "-t", f"{seconds:.3f}", "-an", "-vf", graph, "-loop", "0", out],
                   timeout=ENCODE_TIMEOUT)
        if out.stat().st_size <= GIF_SOFT_LIMIT:
            break
    return out


def _extract_audio(tools: Tools, source: Path, out: Path, seconds: float) -> Path | None:
    try:
        run_ffmpeg(
            tools,
            [
                "-i", source, "-t", f"{seconds:.3f}", "-vn", "-map", "0:a:0", "-map_metadata", "-1",
                "-c:a", "libopus", "-b:a", "64k", "-ac", "2", "-ar", "48000", "-application", "audio", out,
            ],
        )
    except MediaError as exc:
        log.warning("No se pudo extraer el audio: %s", exc)
        return None
    if not out.exists() or out.stat().st_size < 1024:  # pista de audio vacía
        out.unlink(missing_ok=True)
        return None
    return out
