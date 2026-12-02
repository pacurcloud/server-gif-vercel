"""Backend de WhatsApp sobre neonize (whatsmeow). ÚNICO archivo que conoce esa librería.

Inicia sesión como *dispositivo vinculado* mediante QR, igual que WhatsApp Web: no hay servidores
intermedios, la sesión se guarda en una base SQLite local (carpeta ``session``).

AVISO: esta capa se escribió contra la documentación de neonize pero no pudo probarse con una
cuenta real durante el desarrollo. Si una versión de neonize cambia un nombre, el arreglo estará
aquí y solo aquí (el resto del bot se prueba con ``FakeBackend``).
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Optional

from ..config import Paths, clean_number, valid_phone
from ..errors import BotError
from ..events import EventHub, Status
from ..media.soundsticker import (
    StickerAudio,
    build_audio_message,
    compose_sound_sticker,
    extract_embedded_audio_bytes,
    unwrap_sound_sticker_message,
)
from ..models import IncomingMessage, MediaRef
from .backend import SoundStickerUnsupported, WhatsAppBackend

log = logging.getLogger("botstickers.neonize")

_WRAPPERS = (
    "ephemeralMessage", "viewOnceMessage", "viewOnceMessageV2", "viewOnceMessageV2Extension",
    "documentWithCaptionMessage", "editedMessage",
)
_CONTEXT_HOLDERS = ("extendedTextMessage", "videoMessage", "imageMessage", "documentMessage", "stickerMessage")


def _has(m: Any, field: str) -> bool:
    try:
        return m.HasField(field)
    except ValueError:  # el campo no existe en esta versión del protobuf
        return False


def _unwrap(m: Any) -> Any:
    for _ in range(5):
        for f in _WRAPPERS:
            if _has(m, f) and _has(getattr(m, f), "message"):
                m = getattr(m, f).message
                break
        else:
            # Si viene un audioStickerMessage (campo 134), desempaquetar el Message interno
            try:
                inner_bytes = unwrap_sound_sticker_message(m.SerializeToString())
                if inner_bytes:
                    m = type(m).FromString(inner_bytes)
                    continue
            except Exception:
                pass
            return m
    return m


def _jid(j: Any) -> str:
    user, server = getattr(j, "User", ""), getattr(j, "Server", "")
    return f"{user}@{server}" if user or server else ""


class NeonizeBackend(WhatsAppBackend):
    def __init__(self, hub: EventHub, paths: Paths):
        super().__init__(hub)
        self._paths = paths
        self._client: Any = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._pairing_number: str = ""
        self._pairing_requested = False

    # ---------------------------------------------------------------- ciclo de vida
    def start(self, *, pairing_number: str = "") -> None:
        try:
            import neonize.client  # noqa: F401
        except ImportError as exc:
            raise BotError(
                f"No se pudo importar neonize ({exc}). Ejecuta: pip install -r requirements.txt",
                "neonize no está instalado.",
            ) from exc
        cleaned = clean_number(pairing_number)
        if pairing_number and not valid_phone(cleaned):
            raise BotError("Número de teléfono inválido para vinculación.", "Ingresa un número válido con código de país (8 a 15 dígitos).")
        self._pairing_number = cleaned
        self._pairing_requested = False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="neonize", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        from neonize.client import NewClient
        from neonize.events import ConnectedEv, DisconnectedEv, LoggedOutEv, MessageEv

        try:
            db = self._paths.session_db
            try:
                client = NewClient(str(db.with_suffix("")), database=str(db))
            except TypeError:  # versiones sin el parámetro database: el nombre se usa como ruta del .db
                client = NewClient(str(db.with_suffix("")))
            self._client = client

            @client.qr
            def _on_qr(_c: Any, data: bytes) -> None:
                if self._pairing_number and not self._pairing_requested:
                    self._pairing_requested = True
                    try:
                        code = client.PairPhone(self._pairing_number, show_push_notification=True)
                        log.info("Código de vinculación generado (oculto en logs por seguridad).")
                        self.hub.emit("pairing_code", str(code))
                        self.hub.emit("status", Status.WAITING_PAIRING_CODE)
                        return
                    except Exception:
                        log.warning("No se pudo generar código de vinculación; se muestra QR como respaldo.")
                self.hub.emit("qr", data.decode("utf-8", "ignore") if isinstance(data, bytes) else str(data))
                self.hub.emit("status", Status.WAITING_QR)

            @client.event(ConnectedEv)
            def _on_connected(_c: Any, _ev: Any) -> None:
                log.info("Conectado a WhatsApp")
                self.hub.emit("status", Status.CONNECTED)

            @client.event(DisconnectedEv)
            def _on_disconnected(_c: Any, _ev: Any) -> None:
                log.warning("Conexión perdida; whatsmeow intentará reconectar solo.")
                self.hub.emit("status", Status.STARTING)

            @client.event(LoggedOutEv)
            def _on_logged_out(_c: Any, _ev: Any) -> None:
                log.error("WhatsApp cerró la sesión de este dispositivo. Hay que vincularlo otra vez.")
                self.hub.emit("status", Status.LOGGED_OUT)

            @client.event(MessageEv)
            def _on_message(_c: Any, ev: Any) -> None:
                try:
                    self._deliver(self._convert(ev))
                except Exception:
                    log.exception("No se pudo interpretar un mensaje entrante")

            client.connect()  # según la versión bloquea o no; en ambos casos esperamos al stop
            self._stop.wait()
        except Exception:
            log.exception("Fallo en la conexión con WhatsApp")
            self.hub.emit("status", Status.ERROR)

    def stop(self) -> None:
        self._stop.set()
        client, self._client = self._client, None
        if client is not None:
            try:
                client.disconnect()
            except Exception as exc:
                log.debug("disconnect(): %s", exc)

    def logout(self) -> None:
        client = self._client
        if client is not None:
            try:
                client.logout()
            except Exception as exc:
                log.warning("No se pudo cerrar la sesión en el servidor: %s", exc)
        self.stop()

    # ---------------------------------------------------------------- mensajes entrantes
    def _convert(self, ev: Any) -> IncomingMessage:
        info = ev.Info
        src = info.MessageSource
        m = _unwrap(ev.Message)
        ts = float(getattr(info, "Timestamp", 0) or 0)
        if ts > 1e12:  # milisegundos
            ts /= 1000.0

        quoted = None
        for holder in _CONTEXT_HOLDERS:
            if _has(m, holder):
                ctx = getattr(m, holder).contextInfo
                if _has(ctx, "quotedMessage"):
                    quoted = _unwrap(ctx.quotedMessage)
                    break

        text = (
            m.conversation or m.extendedTextMessage.text or m.videoMessage.caption
            or m.imageMessage.caption or m.documentMessage.caption or ""
        )
        return IncomingMessage(
            id=str(info.ID),
            chat_id=_jid(src.Chat),
            sender_id=_jid(src.Sender),
            sender_alt=_jid(getattr(src, "SenderAlt", None)) if _has(src, "SenderAlt") else "",
            sender_name=str(getattr(info, "Pushname", "") or ""),
            is_group=bool(src.IsGroup),
            is_from_me=bool(src.IsFromMe),
            text=text,
            timestamp=ts,
            media=self._media(m),
            quoted_media=self._media(quoted) if quoted is not None else None,
            raw=ev,
        )

    def _media(self, m: Any) -> Optional[MediaRef]:
        def loader() -> bytes:
            return self._client.download_any(m)

        if _has(m, "videoMessage"):
            v = m.videoMessage
            return MediaRef("video", v.mimetype, int(v.seconds), int(v.fileLength), gif_playback=bool(v.gifPlayback), loader=loader)
        if _has(m, "imageMessage"):
            i = m.imageMessage
            return MediaRef("image", i.mimetype, 0, int(i.fileLength), loader=loader)
        if _has(m, "stickerMessage"):
            s = m.stickerMessage
            audio_ref: Optional[MediaRef] = None
            try:
                audio_bytes = extract_embedded_audio_bytes(s.SerializeToString())
                if audio_bytes:
                    from neonize.proto.waE2E.WAWebProtobufsE2E_pb2 import Message as WaMessage

                    audio_msg = WaMessage.AudioMessage.FromString(audio_bytes)
                    if getattr(audio_msg, "mediaKey", b""):
                        audio_ref = MediaRef(
                            "audio",
                            audio_msg.mimetype or "audio/ogg; codecs=opus",
                            int(getattr(audio_msg, "seconds", 0) or 0),
                            int(getattr(audio_msg, "fileLength", 0) or 0),
                            loader=lambda am=audio_msg: self._client.download_any(WaMessage(audioMessage=am)),
                        )
            except Exception as exc:
                log.debug("No se pudo leer audio incrustado en sticker: %s", exc)
            return MediaRef(
                "sticker", s.mimetype or "image/webp", 0, int(s.fileLength),
                animated=bool(s.isAnimated), loader=loader, audio=audio_ref,
            )
        if _has(m, "documentMessage"):
            d = m.documentMessage
            return MediaRef("document", d.mimetype, 0, int(d.fileLength), file_name=d.fileName, loader=loader)
        if _has(m, "audioMessage"):
            a = m.audioMessage
            return MediaRef("audio", a.mimetype, int(a.seconds), int(a.fileLength), loader=loader)
        return None

    # ---------------------------------------------------------------- respuestas
    def _c(self) -> Any:
        if self._client is None:
            raise BotError("Sin conexión con WhatsApp", "El bot no está conectado.")
        return self._client

    @staticmethod
    def _chat(msg: IncomingMessage) -> Any:
        return msg.raw.Info.MessageSource.Chat

    def reply_text(self, msg: IncomingMessage, text: str) -> None:
        self._c().reply_message(text, msg.raw)

    def reply_image(self, msg: IncomingMessage, path: Path, caption: str = "") -> None:
        self._c().send_image(self._chat(msg), str(path), caption=caption or None, quoted=msg.raw)

    def reply_video(self, msg: IncomingMessage, path: Path, caption: str = "", *, gif_playback: bool = False) -> None:
        self._c().send_video(self._chat(msg), str(path), caption=caption or None, quoted=msg.raw, gifplayback=gif_playback)

    def reply_audio(self, msg: IncomingMessage, path: Path, *, voice_note: bool = False) -> None:
        self._c().send_audio(self._chat(msg), str(path), ptt=voice_note, quoted=msg.raw)

    def reply_sticker(self, msg: IncomingMessage, path: Path) -> None:
        # passthrough: enviar el WebP tal cual, conservando el EXIF de paquete/autor que ya lleva
        self._c().send_sticker(self._chat(msg), str(path), quoted=msg.raw, passthrough=True)

    def reply_document(self, msg: IncomingMessage, path: Path, filename: str, caption: str = "") -> None:
        self._c().send_document(self._chat(msg), str(path), caption=caption or None, filename=filename, quoted=msg.raw)

    def react(self, msg: IncomingMessage, emoji: str) -> None:
        c, src = self._c(), msg.raw.Info.MessageSource
        c.send_message(src.Chat, c.build_reaction(src.Chat, src.Sender, msg.id, reaction=emoji))

    def reply_sound_sticker(self, msg: IncomingMessage, sticker: Path, audio_path: Path, seconds: int, waveform: Optional[bytes]) -> None:
        """EXPERIMENTAL: sticker con audio nativo (ver ``media/soundsticker.py``)."""
        try:
            from neonize.proto.waE2E.WAWebProtobufsE2E_pb2 import Message
            from neonize.utils.enum import MediaType
        except ImportError as exc:
            raise SoundStickerUnsupported(f"esta versión de neonize no expone lo necesario: {exc}") from exc
        c = self._c()
        built = c.build_sticker_message(str(sticker), quoted=msg.raw, passthrough=True)
        upload = c.upload(audio_path.read_bytes(), MediaType.MediaAudio)
        audio_bytes = build_audio_message(upload, StickerAudio(audio_path, seconds, waveform))
        raw = compose_sound_sticker(built.stickerMessage.SerializeToString(), audio_bytes)
        c.send_message(self._chat(msg), Message.FromString(raw))

    def list_groups(self) -> list[tuple[str, str]]:
        try:
            groups = self._c().get_joined_groups() or []
        except Exception as exc:
            log.warning("No se pudo obtener la lista de grupos: %s", exc)
            return []
        out: list[tuple[str, str]] = []
        for g in groups:
            jid = _jid(getattr(g, "JID", None))
            name_obj = getattr(g, "GroupName", None)
            name = str(getattr(name_obj, "Name", "") or getattr(g, "Name", "") or "Sin nombre")
            if jid:
                out.append((jid, name))
        return sorted(out, key=lambda item: (item[1].lower(), item[0]))
