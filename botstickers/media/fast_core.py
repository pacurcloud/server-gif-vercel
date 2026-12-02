"""Capa opcional acelerada en Rust (``botstickers_rs`` vía PyO3/maturin) con fallback a Python puro."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

log = logging.getLogger("botstickers.fast_core")

try:
    import botstickers_rs  # type: ignore

    HAS_RUST_CORE = True
except ImportError:
    botstickers_rs = None
    HAS_RUST_CORE = False

_CHUNK_SIZE = 64 * 1024


def _detect_magic_py(head: bytes) -> str | None:
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "mp4"
    if len(head) >= 4 and head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm/mkv"
    if len(head) >= 8 and head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if len(head) >= 3 and head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if len(head) >= 6 and head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if len(head) >= 4 and head[:4] == b"OggS":
        return "ogg"
    if len(head) >= 2 and head[:2] == b"BM":
        return "bmp"
    return None


def fast_hash_file(path: Path | str) -> str:
    """Devuelve el SHA-256 hexadecimal de ``path``, usando Rust si está compilado."""
    if HAS_RUST_CORE and hasattr(botstickers_rs, "fast_hash_file"):
        return str(botstickers_rs.fast_hash_file(str(path)))

    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while chunk := fh.read(_CHUNK_SIZE):
            h.update(chunk)
    return h.hexdigest()


def prevalidate_media_file(path: Path | str, max_bytes: int = 0) -> tuple[bool, str, int]:
    """Prevalida existencia, tamaño máximo y cabecera multimedia antes de invocar FFmpeg.

    Devuelve ``(ok, detalle, size_bytes)``.
    """
    if HAS_RUST_CORE and hasattr(botstickers_rs, "prevalidate_media_file"):
        ok, detail, size = botstickers_rs.prevalidate_media_file(str(path), int(max_bytes))
        return bool(ok), str(detail), int(size)

    p = Path(path)
    try:
        st = p.stat()
    except OSError as exc:
        return False, f"No accesible: {exc}", 0
    if not p.is_file():
        return False, "La ruta no es un archivo regular.", 0
    size = st.st_size
    if size == 0:
        return False, "El archivo está vacío (0 bytes).", 0
    if max_bytes > 0 and size > max_bytes:
        return False, f"El archivo supera el límite de {max_bytes} bytes ({size} bytes).", size

    try:
        with p.open("rb") as fh:
            head = fh.read(16)
    except OSError as exc:
        return False, f"No se pudo abrir: {exc}", size

    kind = _detect_magic_py(head)
    if kind is None:
        return False, "Cabecera multimedia no reconocida.", size
    return True, kind, size
