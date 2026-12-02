"""Contexto que recibe cada comando: todo lo que necesita, y nada más."""

from __future__ import annotations

import logging
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from ..config import Paths, Settings, SettingsStore
from ..errors import UserError
from ..events import EventHub
from ..media.fast_core import prevalidate_media_file
from ..media.ffmpeg import Tools
from ..models import IncomingMessage, MediaRef, extension_for
from .backend import WhatsAppBackend

log = logging.getLogger("botstickers.cmd")

BOT_PREFIX = "*[bot]*"


@dataclass
class CommandContext:
    msg: IncomingMessage
    command: str
    args: str
    owner: bool
    backend: WhatsAppBackend
    store: SettingsStore
    paths: Paths
    tools: Tools
    hub: EventHub
    _workdirs: list[Path] = field(default_factory=list)

    @property
    def settings(self) -> Settings:
        return self.store.get()

    # --- mensajes ---
    def reply(self, text: str) -> None:
        self.backend.reply_text(self.msg, f"{BOT_PREFIX} {text}")

    def react(self, emoji: str) -> None:
        try:
            self.backend.react(self.msg, emoji)
        except Exception as exc:  # una reacción fallida nunca debe romper el comando
            log.debug("No se pudo reaccionar: %s", exc)

    # --- archivos ---
    def workdir(self) -> Path:
        """Carpeta temporal privada del comando (se borra sola al terminar)."""
        d = Path(tempfile.mkdtemp(prefix="job_", dir=self.paths.temp_dir))
        self._workdirs.append(d)
        return d

    def output_dir(self) -> Path:
        d = self.paths.output_dir(self.settings)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def publish(self, path: Path) -> None:
        """Avisa a la interfaz de que hay un archivo nuevo en la carpeta de salida."""
        self.hub.emit("file", Path(path))

    def download(self, media: MediaRef, dest_dir: Path, *, stem: str = "input", default_ext: str = ".bin") -> Path:
        """Descarga un adjunto validando el tamaño (declarado y real)."""
        limit = self.settings.max_input_mb * 1024 * 1024
        if media.size and media.size > limit:
            raise UserError(f"El archivo pesa {media.size / 1048576:.1f} MB. Máximo {limit // 1048576} MB.")
        data = media.download()
        if not data:
            raise UserError("No se pudo descargar el archivo. Reenvíalo e inténtalo otra vez.")
        if len(data) > limit:
            raise UserError(f"El archivo pesa {len(data) / 1048576:.1f} MB. Máximo {limit // 1048576} MB.")
        dest = dest_dir / f"{stem}{extension_for(media.mime, default_ext)}"
        dest.write_bytes(data)
        if media.kind in ("image", "video", "sticker", "audio"):
            ok, detail, _size = prevalidate_media_file(dest, max_bytes=limit)
            if not ok and detail != "Cabecera multimedia no reconocida.":
                raise UserError(f"Archivo inválido: {detail}")
        return dest

    def cleanup(self) -> None:
        for d in self._workdirs:
            shutil.rmtree(d, ignore_errors=True)
        self._workdirs.clear()


Handler = Callable[[CommandContext], None]


@dataclass(frozen=True)
class Command:
    names: tuple[str, ...]
    handler: Handler
    description: str = ""
    heavy: bool = False  # conversión pesada: cuenta en el límite "heavy" (y siempre pasa por la cola)
    queued: bool = False  # pasa por la cola de trabajos aunque no cuente como pesada
    sticker: bool = False  # cuenta en el límite de stickers por hora
    owner_only: bool = False
    hidden: bool = False  # no aparece en #ayuda
    usage: Optional[str] = None
