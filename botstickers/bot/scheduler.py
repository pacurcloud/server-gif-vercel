"""Cola de conversiones pesadas (equivalente a ``ffmpegQueue.js``).

* Máximo N trabajos simultáneos (por defecto 3).
* Máximo 30 en espera; si hay más se rechaza con ``QueueFull``.
* Los trabajos del dueño se colocan antes que los de los demás y nunca se rechazan.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Callable, Iterator, Optional

from ..errors import QueueFull

MAX_WAITING = 30


class JobGate:
    def __init__(self, max_concurrent: int = 3, max_waiting: int = MAX_WAITING):
        self._cond = threading.Condition()
        self._max_concurrent = max(1, max_concurrent)
        self._max_waiting = max_waiting
        self._active = 0
        self._waiting: list[tuple[object, bool]] = []  # (ticket, urgente)

    def set_limit(self, max_concurrent: int) -> None:
        with self._cond:
            self._max_concurrent = max(1, max_concurrent)
            self._cond.notify_all()

    @property
    def active(self) -> int:
        return self._active

    @property
    def waiting(self) -> int:
        return len(self._waiting)

    @contextmanager
    def slot(self, *, priority: bool = False, on_wait: Optional[Callable[[int], None]] = None) -> Iterator[None]:
        """``on_wait(n)`` se llama una vez si hay que esperar; ``n`` = archivos por delante."""
        ticket = object()
        notify_ahead: Optional[int] = None
        with self._cond:
            if self._active >= self._max_concurrent or self._waiting:
                if not priority and len(self._waiting) >= self._max_waiting:
                    raise QueueFull("cola llena")
                index = len(self._waiting)
                if priority:  # delante de todos los no urgentes
                    index = next((i for i, (_, urgent) in enumerate(self._waiting) if not urgent), index)
                self._waiting.insert(index, (ticket, priority))
                notify_ahead = self._active + index
            else:
                self._active += 1
                ticket = None

        if ticket is not None:
            if on_wait and notify_ahead is not None:
                try:
                    on_wait(notify_ahead)
                except Exception:  # el aviso es opcional
                    pass
            with self._cond:
                while not (self._active < self._max_concurrent and self._waiting and self._waiting[0][0] is ticket):
                    self._cond.wait()
                self._waiting.pop(0)
                self._active += 1
                self._cond.notify_all()  # el siguiente de la fila puede tener hueco también
        try:
            yield
        finally:
            with self._cond:
                self._active -= 1
                self._cond.notify_all()
