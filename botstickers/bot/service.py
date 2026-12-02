"""Servicio del bot: une backend + despachador. No depende de Qt (la GUI y el modo headless lo reutilizan)."""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path
from typing import Callable

from ..config import Paths, SettingsStore
from ..errors import BotError
from ..events import EventHub, Status
from ..media.ffmpeg import Tools
from .backend import WhatsAppBackend
from .dispatcher import Dispatcher

log = logging.getLogger("botstickers.service")
BackendFactory = Callable[[EventHub, Paths], WhatsAppBackend]


def default_backend_factory(hub: EventHub, paths: Paths) -> WhatsAppBackend:
    from .neonize_backend import NeonizeBackend

    return NeonizeBackend(hub, paths)


def cleanup_old_files(root: Path, max_age_s: float) -> int:
    """Borra archivos/carpetas de ``root`` más viejos que ``max_age_s``. Devuelve cuántos."""
    removed = 0
    if not root.is_dir():
        return 0
    limit = time.time() - max_age_s
    for entry in root.iterdir():
        try:
            if entry.stat().st_mtime < limit:
                shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
                removed += 1
        except OSError as exc:
            log.debug("No se pudo borrar %s: %s", entry, exc)
    return removed


class BotService:
    def __init__(self, paths: Paths | None = None, backend_factory: BackendFactory = default_backend_factory,
                 hub: EventHub | None = None):
        self.paths = paths or Paths()
        self.paths.ensure()
        self.hub = hub or EventHub()
        self.store = SettingsStore(self.paths.settings_file)
        self._factory = backend_factory
        self.backend: WhatsAppBackend | None = None
        self.dispatcher: Dispatcher | None = None
        self.tools: Tools | None = None
        self._paused = False

    @property
    def running(self) -> bool:
        return self.backend is not None

    @property
    def paused(self) -> bool:
        return self._paused

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        if self.dispatcher is not None:
            self.dispatcher.set_paused(self._paused)

    def locate_tools(self) -> Tools:
        self.tools = Tools.locate(self.store.get().ffmpeg_dir)
        return self.tools

    def start(self, *, pairing_number: str = "") -> None:
        if self.running:
            return
        self.hub.emit("status", Status.STARTING)
        try:
            tools = self.locate_tools()
            settings = self.store.get()
            cleanup_old_files(self.paths.temp_dir, 3600)  # restos de trabajos interrumpidos
            if settings.output_retention_days:
                cleanup_old_files(self.paths.output_dir(settings), settings.output_retention_days * 86400)
            backend = self._factory(self.hub, self.paths)
            self.dispatcher = Dispatcher(backend, self.store, self.paths, tools, self.hub)
            self.dispatcher.set_paused(self._paused)
            backend.set_message_handler(self.dispatcher.handle)
            self.backend = backend
            backend.start(pairing_number=pairing_number)
        except BotError as exc:
            log.error("%s", exc)
            self._teardown()
            self.hub.emit("status", Status.ERROR)
            raise
        except Exception:
            log.exception("No se pudo iniciar el bot")
            self._teardown()
            self.hub.emit("status", Status.ERROR)
            raise

    def stop(self) -> None:
        backend = self.backend
        self._teardown()
        if backend:
            try:
                backend.stop()
            except Exception:
                log.exception("Error al detener la conexión")
        self.hub.emit("status", Status.DISCONNECTED)

    def logout(self) -> None:
        """Desvincula este dispositivo de tu WhatsApp y borra la sesión y temporales locales."""
        backend = self.backend
        self._teardown()
        if backend:
            try:
                backend.logout()
            except Exception:
                log.exception("Error al cerrar la sesión")
        for f in self.paths.session_dir.glob("whatsapp.db*"):
            f.unlink(missing_ok=True)
        cleanup_old_files(self.paths.temp_dir, 0)
        self.hub.emit("status", Status.LOGGED_OUT)

    def _teardown(self) -> None:
        if self.dispatcher:
            self.dispatcher.shutdown()
        self.dispatcher = None
        self.backend = None
