"""Imagen/video -> sticker WebP de 512x512 que cabe en el límite de WhatsApp.

Mejora sobre el original: en vez de recorrer niveles de calidad uno por uno (y estimar
tamaños), se hace una búsqueda binaria sobre una escalera ordenada de calidades: ~4 codificaciones
en lugar de hasta 12.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from ..errors import MediaError
from .ffmpeg import Tools, run_ffmpeg
from .webp_exif import build_exif, set_exif

log = logging.getLogger("botstickers.stickers")

SIZE = 512
TARGET_ANIMATED = int(os.environ.get("STICKER_MAX_KB", "1000")) * 1024
TARGET_STATIC = 280 * 1024
DEFAULT_PACK = "BotStickers"
DEFAULT_AUTHOR = "BotStickers"

IMAGE_QUALITY = [80, 60, 40, 25]
# (fps, calidad libwebp): de mejor a peor. El tamaño es monótono en este orden.
VIDEO_LEVELS = [(15, 75), (12, 60), (12, 45), (10, 35), (10, 25), (8, 15), (8, 8), (6, 4), (6, 1)]
SHORTER_SECONDS = (12, 8, 5)

_BASE_FILTER = (
    f"scale=w={SIZE}:h={SIZE}:force_original_aspect_ratio=decrease:flags=lanczos,format=rgba,"
    f"pad=width={SIZE}:height={SIZE}:x=({SIZE}-iw)/2:y=({SIZE}-ih)/2:color=0x00000000"
)

_FONT_CANDIDATES = [
    "C:/Windows/Fonts/arialbd.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
]
FONT_FILE = next((f for f in _FONT_CANDIDATES if Path(f).exists()), None)


def wrap_text(text: str, width: int = 13) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if len(candidate) <= width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word[:width]
    if current:
        lines.append(current)
    return lines


def _filter_path(path: str) -> str:
    return path.replace("\\", "/").replace(":", "\\:")


def _drawtext(workdir: Path, text: str) -> str:
    """Filtro drawtext. El texto va en un archivo (textfile=) para evitar cualquier inyección o escape."""
    (workdir / "overlay.txt").write_text("\n".join(wrap_text(text)), encoding="utf-8")
    font = f"fontfile='{_filter_path(FONT_FILE)}':" if FONT_FILE else ""
    return (
        f"drawtext={font}textfile=overlay.txt:expansion=none:fontcolor=white:fontsize=48:"
        "bordercolor=black:borderw=3:x=(w-text_w)/2:y=h-th-25"
    )


def make_sticker(
    tools: Tools,
    source: Path,
    workdir: Path,
    *,
    is_video: bool,
    max_seconds: int,
    overlay_text: str | None = None,
    pack_name: str = "",
    author: str = "",
    allow_shorten: bool = True,
) -> bytes:
    """Devuelve los bytes del sticker WebP (con EXIF de paquete/autor)."""
    text = f",{_drawtext(workdir, overlay_text)}" if overlay_text else ""
    out = workdir / "sticker.webp"

    def encode(fps: int | None, quality: int, seconds: int) -> bytes:
        vf = (f"fps={fps}," if fps else "") + _BASE_FILTER + text
        args: list[object] = ["-i", source]
        if is_video:
            args += ["-t", seconds]
        else:
            args += ["-frames:v", 1]
        args += [
            "-vf", vf, "-vcodec", "libwebp", "-lossless", 0, "-q:v", quality,
            "-compression_level", 4 if is_video else 6, "-pix_fmt", "yuva420p", "-an",
        ]
        if is_video:
            args += ["-loop", 0]
        run_ffmpeg(tools, [*args, "-f", "webp", out], cwd=workdir, timeout=150)
        return out.read_bytes()

    if is_video:
        data = _fit_video(encode, max_seconds, allow_shorten)
    else:
        data = _fit_static(encode)
    return set_exif(data, build_exif(pack_name or DEFAULT_PACK, author))


def _fit_static(encode) -> bytes:
    best: bytes | None = None
    for q in IMAGE_QUALITY:
        data = encode(None, q, 0)
        if len(data) <= TARGET_STATIC:
            return data
        best = data if best is None or len(data) < len(best) else best
    log.warning("Sticker estático de %d KB tras la máxima compresión.", len(best or b"") // 1024)
    return best  # type: ignore[return-value]


def _fit_video(encode, max_seconds: int, allow_shorten: bool = True) -> bytes:
    lo, hi = 0, len(VIDEO_LEVELS) - 1
    fit: bytes | None = None
    smallest: bytes | None = None
    while lo <= hi:
        mid = (lo + hi) // 2
        fps, quality = VIDEO_LEVELS[mid]
        data = encode(fps, quality, max_seconds)
        if len(data) <= TARGET_ANIMATED:
            fit, hi = data, mid - 1  # cabe: probar con mejor calidad
        else:
            smallest = data if smallest is None or len(data) < len(smallest) else smallest
            lo = mid + 1
    if fit:
        return fit
    fps, quality = VIDEO_LEVELS[-1]
    for seconds in (s for s in SHORTER_SECONDS if allow_shorten and s < max_seconds):  # último recurso: acortar
        data = encode(fps, quality, seconds)
        if len(data) <= TARGET_ANIMATED:
            return data
        smallest = data if len(data) < len(smallest or data) else smallest
    if smallest is None:
        raise MediaError("no se pudo generar el sticker")
    log.warning("Sticker animado de %d KB tras la máxima compresión.", len(smallest) // 1024)
    return smallest

