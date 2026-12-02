"""Modelos independientes de la librería de WhatsApp."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

_EXT_BY_MIME = {
    "video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm", "video/3gpp": ".3gp",
    "video/x-msvideo": ".avi", "video/mpeg": ".mpeg", "video/x-matroska": ".mkv",
    "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png", "image/gif": ".gif",
    "image/webp": ".webp", "image/bmp": ".bmp",
}


def extension_for(mimetype: str, default: str) -> str:
    return _EXT_BY_MIME.get(mimetype.split(";")[0].strip().lower(), default)


@dataclass
class MediaRef:
    """Referencia perezosa a un archivo multimedia de un mensaje (se descarga solo si hace falta)."""

    kind: str  # image | video | sticker | audio | document
    mimetype: str = ""
    seconds: int = 0
    size: int = 0  # bytes declarados por WhatsApp (0 = desconocido)
    animated: bool = False
    gif_playback: bool = False
    file_name: str = ""
    loader: Optional[Callable[[], bytes]] = field(default=None, repr=False, compare=False)
    audio: Optional["MediaRef"] = field(default=None, repr=False, compare=False)  # audio de sticker con sonido (#s+a)

    @property
    def mime(self) -> str:
        return self.mimetype.split(";")[0].strip().lower()

    @property
    def is_video(self) -> bool:
        return self.kind == "video" or (self.kind == "document" and self.mime.startswith("video/"))

    @property
    def is_image(self) -> bool:
        return self.kind == "image" or (self.kind == "document" and self.mime.startswith("image/"))

    @property
    def is_sticker(self) -> bool:
        return self.kind == "sticker"

    def download(self) -> bytes:
        if self.loader is None:
            raise RuntimeError("Este adjunto no tiene descargador asociado.")
        return self.loader()


@dataclass
class IncomingMessage:
    id: str
    chat_id: str
    sender_id: str
    sender_alt: str = ""  # número real cuando WhatsApp oculta el remitente tras un LID
    sender_name: str = ""
    is_group: bool = False
    is_from_me: bool = False
    text: str = ""
    timestamp: float = 0.0  # segundos Unix; 0 = desconocido
    media: Optional[MediaRef] = None  # adjunto del propio mensaje
    quoted_media: Optional[MediaRef] = None  # adjunto del mensaje al que responde
    raw: Any = field(default=None, repr=False, compare=False)  # objeto original del backend

    def find_media(self, *predicates: Callable[[MediaRef], bool]) -> Optional[MediaRef]:
        """Primer adjunto (propio y luego citado) que cumpla algún predicado."""
        for candidate in (self.media, self.quoted_media):
            if candidate and any(p(candidate) for p in predicates):
                return candidate
        return None
