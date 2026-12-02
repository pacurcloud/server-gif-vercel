"""Recibe mensajes del backend y decide si ejecutar un comando.

Orden de comprobaciones (igual que ``index.js`` del original, más el control de acceso):
filtros de chat -> mensajes viejos -> comando conocido -> duplicados -> permisos -> límite de uso
-> cola -> comando. Los errores se convierten en un ❌ y un mensaje corto; el detalle va al log.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from ..config import Paths, Settings, SettingsStore, jid_user
from ..errors import BotError, QueueFull, UserError
from ..events import EventHub
from ..media.ffmpeg import Tools
from ..models import IncomingMessage
from . import commands  # noqa: F401  (registra los comandos)
from .backend import WhatsAppBackend
from .context import BOT_PREFIX, CommandContext
from .ratelimit import WAIT_REASONS, RateLimiter, limit_message
from .registry import get_command
from .scheduler import JobGate

log = logging.getLogger("botstickers.dispatcher")

STARTUP_GRACE_S = 120  # procesa mensajes recientes recibidos mientras el bot estaba apagado
MAX_LOGGED_TEXT = 100
COOLDOWN_RETRIES = 15
MAX_HANDLED_IDS = 1000


def chat_allowed(s: Settings, msg: IncomingMessage) -> bool:
    if not msg.is_group:
        return s.private_enabled
    if not s.groups_enabled:
        return False
    return not s.allowed_groups or msg.chat_id in s.allowed_groups


class Dispatcher:
    def __init__(
        self,
        backend: WhatsAppBackend,
        store: SettingsStore,
        paths: Paths,
        tools: Tools,
        hub: EventHub,
        limiter: RateLimiter | None = None,
    ):
        self.backend, self.store, self.paths, self.tools, self.hub = backend, store, paths, tools, hub
        self.limiter = limiter or RateLimiter()
        self.gate = JobGate(store.get().max_concurrent_jobs)
        # Cada mensaje en espera ocupa un hilo; 48 > 3 simultáneos + 30 en cola + comandos ligeros.
        self._pool = ThreadPoolExecutor(max_workers=48, thread_name_prefix="cmd")
        self._handled: OrderedDict[str, None] = OrderedDict()
        self._lock = threading.Lock()
        self._started_at = time.time()
        self._closed = False
        self._paused = False

    @property
    def paused(self) -> bool:
        return self._paused

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)

    def handle(self, msg: IncomingMessage) -> None:
        """Punto de entrada (lo llama el backend desde su propio hilo; no bloquea)."""
        if not self._closed and not self._paused:
            self._pool.submit(self._safe, msg)

    def shutdown(self) -> None:
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------------
    def _safe(self, msg: IncomingMessage) -> None:
        try:
            self._process(msg)
        except Exception:
            log.exception("Error inesperado procesando un mensaje")

    def _first_time(self, key: str) -> bool:
        with self._lock:
            if key in self._handled:
                return False
            self._handled[key] = None
            if len(self._handled) > MAX_HANDLED_IDS:
                self._handled.popitem(last=False)
            return True

    def _process(self, msg: IncomingMessage) -> None:
        text = (msg.text or "").strip()
        # Las respuestas del propio bot empiezan por el prefijo: ignorarlas evita bucles.
        if not text or text.startswith(BOT_PREFIX):
            return
        if msg.chat_id == "status@broadcast" or msg.chat_id.endswith("@newsletter"):
            return
        if msg.timestamp and msg.timestamp < self._started_at - STARTUP_GRACE_S:
            return
        parts = text.split(None, 1)
        name, args = parts[0].lower(), (parts[1] if len(parts) > 1 else "")
        cmd = get_command(name)
        if cmd is None:
            return
        if msg.id and not self._first_time(f"{msg.chat_id},{int(msg.is_from_me)},{msg.id}"):
            return

        settings = self.store.get()
        owner = msg.is_from_me or settings.is_owner(msg.sender_id, msg.sender_alt)
        where = "grupo" if msg.is_group else "privado"
        shown = text.replace("\n", " ")[:MAX_LOGGED_TEXT]  # nunca se registra el número del remitente
        if not owner and (not settings.allow_others or cmd.owner_only or not chat_allowed(settings, msg)):
            log.info("Ignorado (sin permiso) [%s] %s: %s", where, msg.sender_name or "?", shown)
            return

        ctx = CommandContext(
            msg=msg, command=name,
            args=args.strip(), owner=owner, backend=self.backend, store=self.store,
            paths=self.paths, tools=self.tools, hub=self.hub,
        )
        user_key = jid_user(msg.sender_alt or msg.sender_id) or msg.sender_id
        limit = self._wait_for_limit(user_key, msg, cmd, owner, settings)
        if limit.limited:
            log.info("Límite de uso [%s] %s: %s", where, msg.sender_name or "?", shown)
            if limit.notify:
                ctx.reply(limit_message(limit))
            return

        log.info("[%s] %s: %s", where, msg.sender_name or "?", shown)
        self._emit_activity(name, where, msg.sender_name or "?", "running")
        final_state = "done"
        try:
            if cmd.queued:
                self.gate.set_limit(settings.max_concurrent_jobs)
                with self.gate.slot(priority=owner, on_wait=lambda n: self._queue_notice(ctx, n)):
                    self._emit_activity(name, where, msg.sender_name or "?", "ffmpeg")
                    cmd.handler(ctx)
            else:
                cmd.handler(ctx)
        except QueueFull:
            final_state = "queue_full"
            ctx.react("🕐")
        except UserError as exc:
            final_state = "error"
            ctx.react("❌")
            ctx.reply(exc.user_message)
        except BotError as exc:
            final_state = "error"
            log.error("Error en %s: %s", cmd.names[0], exc)
            ctx.react("❌")
            ctx.reply(exc.user_message)
        except Exception:
            final_state = "error"
            log.exception("Fallo no controlado en %s", cmd.names[0])
            ctx.react("❌")
            ctx.reply("Error al procesar el comando.")
        finally:
            self._emit_activity(name, where, msg.sender_name or "?", final_state)
            ctx.cleanup()

    def _emit_activity(self, command: str, where: str, sender: str, state: str) -> None:
        self.hub.emit("activity", {
            "command": command,
            "where": where,
            "sender": sender,
            "state": state,
            "active": self.gate.active,
            "waiting": self.gate.waiting,
        })

    def _wait_for_limit(self, user_key, msg, cmd, owner, settings):
        for _ in range(COOLDOWN_RETRIES):
            limit = self.limiter.check(
                user_key, chat_id=msg.chat_id, is_group=msg.is_group, heavy=cmd.heavy,
                sticker=cmd.sticker, exempt=owner, full=settings.rate_limit_full,
            )
            if not (limit.limited and limit.reason in WAIT_REASONS):
                return limit
            time.sleep(limit.remaining)  # separación entre comandos: se espera en vez de rechazar
        return limit

    @staticmethod
    def _queue_notice(ctx: CommandContext, ahead: int) -> None:
        ctx.reply(f"Hay {ahead} {'archivo' if ahead == 1 else 'archivos'} antes que el tuyo. Sale en un momento.")
