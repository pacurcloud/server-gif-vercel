"""Localización y ejecución segura de ffmpeg/ffprobe.

Seguridad: nunca se usa ``shell=True`` y los argumentos van como lista, de modo que
un nombre de archivo o un texto de usuario no puede inyectar comandos. Toda llamada
tiene timeout.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from ..errors import MediaError, MissingToolError

log = logging.getLogger("botstickers.ffmpeg")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
DEFAULT_TIMEOUT = 120.0


def _find(name: str, extra_dir: str) -> str | None:
    exe = name + (".exe" if sys.platform == "win32" else "")
    env_dir = os.environ.get("FFMPEG_PATH")
    for base in filter(None, (extra_dir, env_dir)):
        base_path = Path(base).expanduser()
        for candidate in (base_path / exe, base_path / "bin" / exe):
            if candidate.is_file():
                return str(candidate)
    return shutil.which(name)


@dataclass(frozen=True)
class Tools:
    ffmpeg: str
    ffprobe: str

    @classmethod
    def locate(cls, extra_dir: str = "") -> "Tools":
        ffmpeg, ffprobe = _find("ffmpeg", extra_dir), _find("ffprobe", extra_dir)
        if not ffmpeg or not ffprobe:
            missing = " y ".join(n for n, p in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe)) if not p)
            raise MissingToolError(
                f"No se encontró {missing}. Instala FFmpeg (incluye ffprobe) y asegúrate de que esté en el PATH, "
                "o indica su carpeta en Ajustes."
            )
        return cls(ffmpeg, ffprobe)


def run_ffmpeg(
    tools: Tools,
    args: Sequence[object],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    cwd: Path | None = None,
) -> None:
    cmd = [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *map(str, args)]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, timeout=timeout, cwd=cwd, creationflags=_NO_WINDOW, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaError("ffmpeg timeout", "El proceso tardó demasiado y se canceló.") from exc
    except OSError as exc:
        raise MediaError(f"No se pudo ejecutar ffmpeg: {exc}") from exc
    if proc.returncode != 0:
        tail = " | ".join(proc.stderr.decode("utf-8", "replace").strip().splitlines()[-3:])
        raise MediaError(f"ffmpeg salió con código {proc.returncode}: {tail}")


@dataclass(frozen=True)
class MediaInfo:
    duration: float
    width: int
    height: int
    fps: float
    has_video: bool
    has_audio: bool
    vcodec: str = ""
    acodec: str = ""


def _fps(value: str | None) -> float:
    try:
        num, _, den = (value or "0").partition("/")
        return float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe(tools: Tools, path: Path) -> MediaInfo:
    cmd = [
        tools.ffprobe, "-v", "error", "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height,avg_frame_rate,r_frame_rate",
        "-of", "json", str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=30, creationflags=_NO_WINDOW, check=False)
        data = json.loads(proc.stdout or b"{}")
    except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
        raise MediaError(f"ffprobe falló: {exc}", "No se pudo leer el archivo. ¿Es un video válido?") from exc
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    try:
        duration = float((data.get("format") or {}).get("duration") or 0)
    except ValueError:
        duration = 0.0
    fps = _fps((video or {}).get("avg_frame_rate")) or _fps((video or {}).get("r_frame_rate"))
    return MediaInfo(
        duration=duration,
        width=int((video or {}).get("width") or 0),
        height=int((video or {}).get("height") or 0),
        fps=fps,
        has_video=video is not None,
        has_audio=audio is not None,
        vcodec=(video or {}).get("codec_name", ""),
        acodec=(audio or {}).get("codec_name", ""),
    )
