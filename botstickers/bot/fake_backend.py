"""Backend simulado: sirve para pruebas automáticas y para probar la GUI sin WhatsApp (``--demo``)."""

from __future__ import annotations

import secrets
import threading
from pathlib import Path

from ..events import EventHub, Status
from ..models import IncomingMessage
from .backend import SoundStickerUnsupported, WhatsAppBackend


class FakeBackend(WhatsAppBackend):
    def __init__(self, hub: EventHub, *, connect_delay: float = 0.0):
        super().__init__(hub)
        self.connect_delay = connect_delay
        self.sent: list[tuple] = []  # (tipo, mensaje, datos...)
        self.groups: list[tuple[str, str]] = []  # (jid, nombre)
        self._timer: threading.Timer | None = None

    def start(self, *, pairing_number: str = "") -> None:
        self.hub.emit("status", Status.STARTING)
        if pairing_number:
            self.hub.emit("pairing_code", "CLAU-DGIF")
            self.hub.emit("status", Status.WAITING_PAIRING_CODE)
        else:
            self.hub.emit("qr", f"2@DEMO-{secrets.token_hex(24)},{secrets.token_hex(16)},1")
            self.hub.emit("status", Status.WAITING_QR)
        self._timer = threading.Timer(self.connect_delay, lambda: self.hub.emit("status", Status.CONNECTED))
        self._timer.daemon = True
        self._timer.start()

    def stop(self) -> None:
        if self._timer:
            self._timer.cancel()
        self.hub.emit("status", Status.DISCONNECTED)

    def logout(self) -> None:
        self.stop()
        self.hub.emit("status", Status.LOGGED_OUT)

    def inject(self, msg: IncomingMessage) -> None:
        """Simula la llegada de un mensaje."""
        self._deliver(msg)

    def reply_text(self, msg: IncomingMessage, text: str) -> None:
        self.sent.append(("text", msg, text))

    def reply_image(self, msg: IncomingMessage, path: Path, caption: str = "") -> None:
        self.sent.append(("image", msg, Path(path), caption))

    def reply_video(self, msg: IncomingMessage, path: Path, caption: str = "", *, gif_playback: bool = False) -> None:
        self.sent.append(("video", msg, Path(path), gif_playback))

    def reply_audio(self, msg: IncomingMessage, path: Path, *, voice_note: bool = False) -> None:
        self.sent.append(("audio", msg, Path(path), voice_note))

    def reply_sticker(self, msg: IncomingMessage, path: Path) -> None:
        self.sent.append(("sticker", msg, Path(path)))

    def reply_document(self, msg: IncomingMessage, path: Path, filename: str, caption: str = "") -> None:
        self.sent.append(("document", msg, Path(path), filename))

    def react(self, msg: IncomingMessage, emoji: str) -> None:
        self.sent.append(("react", msg, emoji))

    supports_sound_sticker = True

    def reply_sound_sticker(self, msg, sticker, audio_path, seconds, waveform) -> None:
        if not self.supports_sound_sticker:
            raise SoundStickerUnsupported("simulado")
        self.sent.append(("sound_sticker", msg, Path(sticker), Path(audio_path), seconds))

    def list_groups(self) -> list[tuple[str, str]]:
        return sorted(self.groups, key=lambda g: (g[1].lower(), g[0]))

    # --- ayudas para las pruebas ---
    def kinds(self) -> list[str]:
        return [s[0] for s in self.sent]

    def texts(self) -> list[str]:
        return [s[2] for s in self.sent if s[0] == "text"]

    def reactions(self) -> list[str]:
        return [s[2] for s in self.sent if s[0] == "react"]
