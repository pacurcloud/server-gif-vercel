"""Bus de eventos mínimo y thread-safe entre el núcleo del bot y la interfaz."""

from __future__ import annotations

import logging
import threading
from collections import defaultdict
from typing import Callable

log = logging.getLogger("botstickers")


class Status:
    DISCONNECTED = "disconnected"
    STARTING = "starting"
    WAITING_QR = "waiting_qr"
    WAITING_PAIRING_CODE = "waiting_pairing_code"
    CONNECTED = "connected"
    LOGGED_OUT = "logged_out"
    ERROR = "error"

    LABELS = {
        DISCONNECTED: "Desconectado",
        STARTING: "Iniciando…",
        WAITING_QR: "Esperando que escanees el QR",
        WAITING_PAIRING_CODE: "Esperando código de vinculación",
        CONNECTED: "Conectado",
        LOGGED_OUT: "Sesión cerrada",
        ERROR: "Error",
    }


class EventHub:
    """Eventos: ``status`` (str), ``qr`` (str), ``pairing_code`` (str), ``file`` (Path)."""

    def __init__(self) -> None:
        self._subs: dict[str, list[Callable[..., None]]] = defaultdict(list)
        self._lock = threading.Lock()

    def subscribe(self, event: str, callback: Callable[..., None]) -> None:
        with self._lock:
            self._subs[event].append(callback)

    def emit(self, event: str, *args: object) -> None:
        with self._lock:
            callbacks = list(self._subs[event])
        for cb in callbacks:
            try:
                cb(*args)
            except Exception:  # un suscriptor roto no debe tumbar al emisor
                log.exception("Error en un suscriptor del evento %r", event)
