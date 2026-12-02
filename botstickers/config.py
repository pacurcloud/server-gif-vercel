"""Rutas de datos y ajustes persistentes (JSON con escritura atómica)."""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("botstickers.config")

APP_NAME = "claud-gif"
_NON_DIGITS = re.compile(r"\D")


def clean_number(value: object) -> str:
    """Deja solo dígitos: '+502 1234-5678' -> '50212345678'."""
    return _NON_DIGITS.sub("", str(value or ""))


def jid_user(jid: object) -> str:
    """Parte numérica de un JID: '5215512345678:12@s.whatsapp.net' -> '5215512345678'."""
    return clean_number(str(jid or "").split("@")[0].split(":")[0])


def valid_phone(number: str) -> bool:
    return 8 <= len(number) <= 15


def app_home() -> Path:
    """Carpeta de datos del usuario (sesión, ajustes, salida). Sobrescribible con CLAUD_GIF_HOME."""
    env = os.environ.get("CLAUD_GIF_HOME") or os.environ.get("BOTSTICKERS_HOME")
    if env:
        return Path(env).expanduser()
    if os.environ.get("CLAUD_GIF_SERVERLESS") == "1":
        return Path(tempfile.gettempdir()) / APP_NAME
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / APP_NAME


class Paths:
    """Todas las rutas del proyecto en un solo lugar."""

    def __init__(self, home: Path | None = None):
        self.home = Path(home) if home else app_home()
        self.session_dir = self.home / "session"
        self.temp_dir = self.home / "temp"
        self.logs_dir = self.home / "logs"
        self.certs_dir = self.home / "certs"
        self.settings_file = self.home / "settings.json"
        self.auth_file = self.home / "auth.json"
        self.default_output = self.home / "output"

    @property
    def session_db(self) -> Path:
        return self.session_dir / "whatsapp.db"

    def output_dir(self, settings: "Settings") -> Path:
        return Path(settings.output_dir).expanduser() if settings.output_dir else self.default_output

    def ensure(self) -> None:
        for d in (self.home, self.session_dir, self.temp_dir, self.logs_dir, self.default_output):
            d.mkdir(parents=True, exist_ok=True)
        # La sesión equivale a una llave de tu WhatsApp: solo tu usuario debe poder leerla.
        if os.name == "posix":
            try:
                os.chmod(self.session_dir, 0o700)
            except OSError:
                log.warning("No se pudieron restringir los permisos de %s", self.session_dir)


@dataclass
class Settings:
    # --- acceso ---
    owners: list[str] = field(default_factory=list)  # números extra con permisos de dueño
    allow_others: bool = False  # False = solo tú (la cuenta vinculada) y los dueños pueden usar el bot
    groups_enabled: bool = True
    private_enabled: bool = True
    allowed_groups: list[str] = field(default_factory=list)
    rate_limit_full: bool = False
    # --- stickers ---
    pack_name: str = ""
    pack_author: str | None = None  # None = nombre de quien lo pide
    owner_sticker_seconds: int = 20
    long_for_all: bool = False
    sound_sticker_native: bool = True  # #s+a: intentar el formato nativo (experimental) antes del respaldo
    # --- rendimiento / límites ---
    max_concurrent_jobs: int = 3
    max_input_mb: int = 30
    # --- #m-ga ---
    mga_max_seconds: int = 30
    mga_gif_width: int = 480
    mga_fps: int = 15
    mga_audio_voice_note: bool = True
    mga_make_gif_file: bool = True
    # --- almacenamiento ---
    output_dir: str = ""
    output_retention_days: int = 0  # 0 = no borrar nunca
    ffmpeg_dir: str = ""

    def is_owner(self, *jids: object) -> bool:
        owners = set(self.owners)
        return any(jid_user(j) in owners for j in jids if j)

    def validate(self) -> "Settings":
        def clamp(v: Any, lo: int, hi: int, default: int) -> int:
            try:
                return max(lo, min(hi, int(v)))
            except (TypeError, ValueError):
                return default

        self.owners = sorted({n for n in map(clean_number, self.owners) if valid_phone(n)})
        self.allowed_groups = [str(g) for g in self.allowed_groups if g]
        self.owner_sticker_seconds = clamp(self.owner_sticker_seconds, 5, 30, 20)
        self.max_concurrent_jobs = clamp(self.max_concurrent_jobs, 1, 8, 3)
        self.max_input_mb = clamp(self.max_input_mb, 1, 100, 30)
        self.mga_max_seconds = clamp(self.mga_max_seconds, 2, 120, 30)
        self.mga_gif_width = clamp(self.mga_gif_width, 120, 1280, 480)
        self.mga_fps = clamp(self.mga_fps, 5, 30, 15)
        self.output_retention_days = clamp(self.output_retention_days, 0, 3650, 0)
        self.pack_name = str(self.pack_name or "")[:60]
        if self.pack_author is not None:
            self.pack_author = str(self.pack_author)[:60]
        return self

    def sticker_seconds(self, owner: bool) -> int:
        if owner or self.long_for_all:
            return self.owner_sticker_seconds
        return min(self.owner_sticker_seconds, 12)


class SettingsStore:
    """Ajustes compartidos entre hilos. ``get()`` devuelve una copia (snapshot) inmutable en la práctica."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.RLock()
        self._settings = self._load()

    def _load(self) -> Settings:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            known = {f.name for f in dataclasses.fields(Settings)}
            return Settings(**{k: v for k, v in raw.items() if k in known}).validate()
        except FileNotFoundError:
            return Settings()
        except (OSError, ValueError, TypeError) as exc:
            log.warning("Ajustes ilegibles (%s); se usan los valores por defecto.", exc)
            return Settings()

    def get(self) -> Settings:
        with self._lock:
            return dataclasses.replace(
                self._settings,
                owners=list(self._settings.owners),
                allowed_groups=list(self._settings.allowed_groups),
            )

    def update(self, **changes: Any) -> Settings:
        known = {f.name for f in dataclasses.fields(Settings)}
        unknown = set(changes) - known
        if unknown:
            raise KeyError(f"Ajuste desconocido: {', '.join(sorted(unknown))}")
        with self._lock:
            for key, value in changes.items():
                setattr(self._settings, key, value)
            self._settings.validate()
            self._save()
        return self.get()

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dataclasses.asdict(self._settings), indent=2, ensure_ascii=False), encoding="utf-8")
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        os.replace(tmp, self._path)
