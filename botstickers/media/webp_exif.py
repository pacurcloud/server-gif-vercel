"""Metadatos de stickers de WhatsApp (nombre del paquete y autor) dentro del chunk EXIF de un WebP.

Se manipula el contenedor RIFF directamente para no recodificar la imagen: así se conserva
el tamaño que ya se ajustó para que quepa en WhatsApp.
"""

from __future__ import annotations

import io
import json
import secrets
import struct
import zipfile

# Cabecera TIFF mínima que usa WhatsApp; el JSON va justo después (22 bytes).
_EXIF_HEADER = bytes([
    0x49, 0x49, 0x2A, 0x00, 0x08, 0x00, 0x00, 0x00, 0x01, 0x00, 0x41, 0x57,
    0x07, 0x00, 0x00, 0x00, 0x00, 0x00, 0x16, 0x00, 0x00, 0x00,
])
_FLAG_ALPHA, _FLAG_EXIF, _FLAG_ANIM = 0x10, 0x08, 0x02


class WebPError(ValueError):
    pass


def build_exif(pack_name: str, author: str, emojis: tuple[str, ...] = ("🎭",)) -> bytes:
    payload = json.dumps(
        {
            "sticker-pack-id": secrets.token_hex(16),
            "sticker-pack-name": pack_name,
            "sticker-pack-publisher": author,
            "emojis": list(emojis),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    header = bytearray(_EXIF_HEADER)
    struct.pack_into("<I", header, 14, len(payload))
    return bytes(header) + payload


def read_pack_info(webp: bytes) -> dict | None:
    """Devuelve el JSON de paquete/autor de un sticker, o None si no tiene."""
    for fourcc, payload in _chunks(webp):
        if fourcc == b"EXIF" and len(payload) > len(_EXIF_HEADER):
            try:
                return json.loads(payload[len(_EXIF_HEADER):].decode("utf-8"))
            except ValueError:
                return None
    return None


def set_exif(webp: bytes, exif: bytes) -> bytes:
    """Devuelve el mismo WebP con el chunk EXIF reemplazado por ``exif``."""
    chunks = [(f, p) for f, p in _chunks(webp) if f != b"EXIF"]
    if not chunks:
        raise WebPError("WebP vacío")

    if chunks[0][0] != b"VP8X":
        width, height, has_alpha = _canvas_from_bitstream(chunks)
        flags = _FLAG_ALPHA if has_alpha else 0
        vp8x = bytes([flags, 0, 0, 0]) + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
        chunks.insert(0, (b"VP8X", vp8x))

    head = bytearray(chunks[0][1])
    head[0] |= _FLAG_EXIF
    if any(f == b"ANIM" for f, _ in chunks):
        head[0] |= _FLAG_ANIM
    chunks[0] = (b"VP8X", bytes(head))
    chunks.append((b"EXIF", exif))

    body = b"".join(_pack_chunk(f, p) for f, p in chunks)
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WEBP" + body


def _pack_chunk(fourcc: bytes, payload: bytes) -> bytes:
    pad = b"\x00" if len(payload) % 2 else b""
    return fourcc + struct.pack("<I", len(payload)) + payload + pad


def _chunks(webp: bytes) -> list[tuple[bytes, bytes]]:
    if len(webp) < 12 or webp[:4] != b"RIFF" or webp[8:12] != b"WEBP":
        raise WebPError("No es un archivo WebP")
    out: list[tuple[bytes, bytes]] = []
    pos = 12
    while pos + 8 <= len(webp):
        fourcc = webp[pos:pos + 4]
        (size,) = struct.unpack_from("<I", webp, pos + 4)
        payload = webp[pos + 8:pos + 8 + size]
        if len(payload) < size:
            raise WebPError("WebP truncado")
        out.append((fourcc, payload))
        pos += 8 + size + (size & 1)
    return out


def _canvas_from_bitstream(chunks: list[tuple[bytes, bytes]]) -> tuple[int, int, bool]:
    has_alpha = any(f == b"ALPH" for f, _ in chunks)
    for fourcc, p in chunks:
        if fourcc == b"VP8 " and len(p) >= 10 and p[3:6] == b"\x9d\x01\x2a":
            return (int.from_bytes(p[6:8], "little") & 0x3FFF, int.from_bytes(p[8:10], "little") & 0x3FFF, has_alpha)
        if fourcc == b"VP8L" and len(p) >= 5 and p[0] == 0x2F:
            bits = int.from_bytes(p[1:5], "little")
            return ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1, bool((bits >> 28) & 1) or has_alpha)
    raise WebPError("No se encontró el bitstream VP8/VP8L")


def modify_was_metadata(zip_bytes: bytes, pack_name: str, author: str) -> bytes:
    """Actualiza ``overridden_metadata`` dentro de un sticker ``.was`` (ZIP)."""
    try:
        src = zipfile.ZipFile(io.BytesIO(zip_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise WebPError("Sticker .was inválido") from exc

    with src:
        names = src.namelist()
        target = next((n for n in names if "overridden_metadata" in n), None)
        if target is None:
            raise WebPError("overridden_metadata no encontrado en el .was")
        out_buf = io.BytesIO()
        with zipfile.ZipFile(out_buf, "w") as dst:
            for info in src.infolist():
                data = src.read(info.filename)
                if info.filename == target:
                    try:
                        meta = json.loads(data.decode("utf-8"))
                    except ValueError as exc:
                        raise WebPError("overridden_metadata corrupto") from exc
                    meta["sticker-pack-name"] = pack_name
                    meta["sticker-pack-publisher"] = author
                    data = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                dst.writestr(info, data, compress_type=info.compress_type)
        return out_buf.getvalue()


def rename_sticker(data: bytes, pack_name: str, author: str) -> tuple[bytes, str]:
    """Renombra paquete/autor en WebP o ``.was`` (ZIP). Devuelve ``(bytes, mimetype)``."""
    if data[:4] == b"PK\x03\x04":
        return modify_was_metadata(data, pack_name, author), "application/was"
    existing = read_pack_info(data) or {}
    emojis = tuple(existing.get("emojis") or ["🎭"])
    return set_exif(data, build_exif(pack_name, author, emojis=emojis)), "image/webp"
