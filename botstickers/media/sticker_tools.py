"""Sticker -> imagen (#toimg) y sticker animado -> MP4 (#tomp4).

ffmpeg no decodifica WebP animado, así que los fotogramas se leen con Pillow y se
envían a ffmpeg por stdin como video crudo (igual que hace el bot original con webpmux).
"""

from __future__ import annotations

import io
import math
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageSequence, UnidentifiedImageError

from ..errors import MediaError, UserError
from .ffmpeg import Tools

MAX_FRAMES = 900
MAX_MS = 30_000
MIN_STEP_MS = 20
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _open(webp: bytes) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(webp))
        img.load()
        img.seek(0)
    except (UnidentifiedImageError, OSError, EOFError) as exc:
        raise UserError("Ese archivo no es un sticker válido.") from exc
    if img.format != "WEBP":
        raise UserError("Ese archivo no es un sticker de WhatsApp (WebP).")
    return img


def is_animated(webp: bytes) -> bool:
    return bool(getattr(_open(webp), "is_animated", False))


def sticker_to_png(webp: bytes) -> bytes:
    """Primer fotograma del sticker como PNG con transparencia."""
    out = io.BytesIO()
    _open(webp).convert("RGBA").save(out, "PNG")
    return out.getvalue()


def animated_sticker_to_mp4(tools: Tools, webp: bytes, dest: Path, *, audio: Path | None = None, min_ms: int = 0) -> Path:
    img = _open(webp)
    width, height = img.size
    frames: list[tuple[bytes, int]] = []
    for frame in ImageSequence.Iterator(img):
        if len(frames) >= MAX_FRAMES:
            break
        rgba = frame.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (0, 0, 0, 255))  # transparencia -> negro
        background.alpha_composite(rgba)
        delay = int(frame.info.get("duration") or 0)
        frames.append((background.convert("RGB").tobytes(), delay if delay > 10 else 100))
    if not frames:
        raise UserError("El sticker no tiene fotogramas.")

    animated = len(frames) > 1
    step = max(MIN_STEP_MS, math.gcd(*[d for _, d in frames])) if animated else 100
    if not animated:  # sticker estático -> video de 1 s
        frames = [(frames[0][0], 1000)]

    cmd = [
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-framerate", f"1000/{step}", "-i", "pipe:0",
    ]
    if audio:
        cmd += ["-i", str(audio)]
    cmd += ["-map", "0:v:0"]
    if audio:
        cmd += ["-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-shortest"]
    cmd += ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-preset", "veryfast",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dest)]

    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=err, creationflags=_NO_WINDOW)
        try:
            elapsed = 0
            assert proc.stdin is not None
            while True:
                for data, delay in frames:
                    for _ in range(max(1, round(delay / step))):
                        proc.stdin.write(data)
                    elapsed += delay
                    if elapsed >= MAX_MS:
                        break
                if elapsed >= max(min_ms, 0) or elapsed >= MAX_MS or not animated:
                    break
            proc.stdin.close()
            proc.wait(timeout=120)
        except (BrokenPipeError, OSError):
            pass  # ffmpeg cerró el pipe: el código de salida lo dirá
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            raise MediaError("ffmpeg timeout", "El proceso tardó demasiado y se canceló.") from exc
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        if proc.returncode != 0:
            err.seek(0)
            raise MediaError(f"ffmpeg salió con código {proc.returncode}: {err.read().decode('utf-8', 'replace')[-300:]}")
    return dest
