"""#recortar: video a 1:1 (recorte, barras negras o fondo difuminado)."""

from __future__ import annotations

from pathlib import Path

from ..errors import UserError
from .ffmpeg import Tools, probe, run_ffmpeg

MAX_SECONDS = 5 * 60
SIDE_NORMAL, SIDE_HQ = 720, 1920

MODES = {
    "recorte": ("recorte", "recortar", "crop", "corte"),
    "barras": ("barras", "bordes", "negro", "pad"),
    "blur": ("blur", "fondo", "difuminado", "desenfoque"),
}
LABELS = {"recorte": "recortado", "barras": "con barras", "blur": "con fondo difuminado"}


def parse_mode(arg: str | None) -> str | None:
    if not arg:
        return "recorte"
    arg = arg.lower()
    return next((mode for mode, aliases in MODES.items() if arg in aliases), None)


def _even(n: float) -> int:
    return max(2, int(n) // 2 * 2)


def build_filter(mode: str, s: int) -> str:
    if mode == "recorte":
        return f"[0:v:0]scale={s}:{s}:force_original_aspect_ratio=increase,crop={s}:{s},setsar=1[v]"
    if mode == "barras":
        return (f"[0:v:0]scale={s}:{s}:force_original_aspect_ratio=decrease,"
                f"pad={s}:{s}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1[v]")
    small = _even(s / 4)
    return (
        f"[0:v:0]split[a][b];[a]scale={small}:{small}:force_original_aspect_ratio=increase,crop={small}:{small},"
        f"boxblur=10:2,scale={s}:{s}[bg];[b]scale={s}:{s}:force_original_aspect_ratio=decrease[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[v]"
    )


def to_square(tools: Tools, source: Path, dest: Path, mode: str, hq: bool) -> int:
    """Convierte ``source`` a 1:1 en ``dest`` y devuelve el lado en píxeles."""
    info = probe(tools, source)
    if not info.has_video:
        raise UserError("El archivo no es un video válido.")
    if info.duration > MAX_SECONDS:
        raise UserError(f"El video es muy largo (máx. {MAX_SECONDS // 60} minutos).")
    base = min(info.width, info.height) if mode == "recorte" else max(info.width, info.height)
    side = _even(min(base or SIDE_NORMAL, SIDE_HQ if hq else SIDE_NORMAL))
    args: list[object] = [
        "-i", source, "-filter_complex", build_filter(mode, side), "-map", "[v]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", 17 if hq else 23, "-pix_fmt", "yuv420p",
    ]
    if info.has_audio:
        args += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "256k" if hq else "128k", "-ac", 2]
    else:
        args += ["-an"]
    run_ffmpeg(tools, [*args, "-movflags", "+faststart", dest], timeout=300)
    return side
