"""Interfaz que debe cumplir cualquier conexión a WhatsApp.

El resto del bot solo conoce esta clase; neonize queda aislado en ``neonize_backend.py``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Callable, Optional

from ..events import EventHub
from ..models import IncomingMessage

MessageHandler = Callable[[IncomingMessage], None]


class SoundStickerUnsupported(RuntimeError):
    """El backend no puede enviar stickers con sonido nativos."""


class WhatsAppBackend(ABC):
    def __init__(self, hub: EventHub):
        self.hub = hub
        self._on_message: Optional[MessageHandler] = None

    def set_message_handler(self, handler: MessageHandler) -> None:
        self._on_message = handler

    def _deliver(self, msg: IncomingMessage) -> None:
        if self._on_message:
            self._on_message(msg)

    # --- ciclo de vida (start no bloquea; emite eventos "status", "qr" y "pairing_code" por el hub) ---
    @abstractmethod
    def start(self, *, pairing_number: str = "") -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    @abstractmethod
    def logout(self) -> None:
        """Desvincula el dispositivo y borra la sesión local."""

    # --- respuestas (siempre citando el mensaje original) ---
    @abstractmethod
    def reply_text(self, msg: IncomingMessage, text: str) -> None: ...

    @abstractmethod
    def reply_image(self, msg: IncomingMessage, path: Path, caption: str = "") -> None: ...

    @abstractmethod
    def reply_video(self, msg: IncomingMessage, path: Path, caption: str = "", *, gif_playback: bool = False) -> None: ...

    @abstractmethod
    def reply_audio(self, msg: IncomingMessage, path: Path, *, voice_note: bool = False) -> None: ...

    @abstractmethod
    def reply_sticker(self, msg: IncomingMessage, path: Path) -> None: ...

    @abstractmethod
    def reply_document(self, msg: IncomingMessage, path: Path, filename: str, caption: str = "") -> None: ...

    @abstractmethod
    def react(self, msg: IncomingMessage, emoji: str) -> None: ...

    def reply_sound_sticker(self, msg: IncomingMessage, sticker: Path, audio_path: Path, seconds: int, waveform: Optional[bytes]) -> None:
        """Sticker con sonido nativo (experimental). Los backends que no lo soporten lanzan SoundStickerUnsupported."""
        raise SoundStickerUnsupported("no soportado por este backend")

    def list_groups(self) -> list[tuple[str, str]]:
        """Devuelve [(group_jid, group_name)] de los grupos en los que participa el bot."""
        return []
