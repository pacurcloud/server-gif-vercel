"""Límites de uso por persona y por grupo (port fiel de ``utils/rateLimit.js``).

Siempre activo: 10 comandos / 10 s por persona. Con ``full=True`` (#limite on) se suman:
separación entre comandos, conversiones pesadas, stickers por hora y tope por grupo.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

COMMAND_GAP = 1.0
HEAVY_GAP = 5.0
NOTICE_GAP = 30.0
# nombre: (ventana en s, máximo)
WINDOWS = {
    "user": (10.0, 10),
    "heavy": (60.0, 6),
    "group": (10.0, 25),
    "sticker": (3600.0, 15),
}
GAPS = {"cooldown": COMMAND_GAP, "heavyCooldown": HEAVY_GAP}
WAIT_REASONS = frozenset(GAPS)  # estos no se rechazan: el despachador espera y reintenta


@dataclass(frozen=True)
class LimitResult:
    limited: bool = False
    reason: str = ""
    remaining: int = 0  # segundos
    notify: bool = False


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: dict[str, dict[str, deque[float]]] = {name: {} for name in WINDOWS}
        self._last: dict[str, dict[str, float]] = {name: {} for name in GAPS}
        self._last_notice: dict[str, float] = {}

    def _recent(self, window: str, key: str, now: float) -> deque[float]:
        span = WINDOWS[window][0]
        dq = self._hits[window].setdefault(key, deque())
        while dq and now - dq[0] >= span:
            dq.popleft()
        return dq

    def _limited(self, reason: str, remaining: float, notice_id: str, now: float) -> LimitResult:
        notify = False
        if reason != "cooldown":
            at = self._last_notice.get(notice_id)
            if at is None or now - at >= NOTICE_GAP:
                self._last_notice[notice_id] = now
                notify = True
        return LimitResult(True, reason, max(1, int(-(-remaining // 1))), notify)

    def check(
        self,
        user_id: str,
        *,
        chat_id: str | None = None,
        is_group: bool = False,
        heavy: bool = False,
        sticker: bool = False,
        exempt: bool = False,
        full: bool = True,
    ) -> LimitResult:
        if exempt:
            return LimitResult()
        with self._lock:
            now = self._clock()
            if full:
                for reason in (("cooldown", "heavyCooldown") if heavy else ("cooldown",)):
                    at = self._last[reason].get(user_id)
                    if at is not None and now - at < GAPS[reason]:
                        return self._limited(reason, at + GAPS[reason] - now, user_id, now)

            checks: list[tuple[str, str]] = []
            if full and is_group and chat_id:
                checks.append(("group", chat_id))
            checks.append(("user", user_id))
            if full and heavy:
                checks.append(("heavy", user_id))
            if full and sticker:
                checks.append(("sticker", user_id))

            for window, key in checks:
                dq = self._recent(window, key, now)
                if len(dq) >= WINDOWS[window][1]:
                    notice = f"group:{key}" if window == "group" else user_id
                    return self._limited(window, dq[0] + WINDOWS[window][0] - now, notice, now)

            for window, key in checks:
                self._hits[window][key].append(now)
            if full:
                self._last["cooldown"][user_id] = now
                if heavy:
                    self._last["heavyCooldown"][user_id] = now
            self._prune(now)
            return LimitResult()

    def _prune(self, now: float) -> None:
        """Evita que los diccionarios crezcan sin límite en sesiones largas."""
        if len(self._last_notice) > 500:
            self._last_notice = {k: v for k, v in self._last_notice.items() if now - v < NOTICE_GAP}
        for window, table in self._hits.items():
            if len(table) > 500:
                for key in [k for k in table if not self._recent(window, k, now)]:
                    del table[key]


def limit_message(result: LimitResult) -> str:
    r = result.remaining
    return {
        "sticker": f"Llegaste al límite de {WINDOWS['sticker'][1]} stickers por hora. Podrás hacer más en {-(-r // 60)} min.",
        "group": f"El bot está recibiendo muchos comandos en este grupo. Esperen {r}s.",
        "heavy": f"Solo puedes usar {WINDOWS['heavy'][1]} conversiones por minuto. Espera {r}s.",
        "heavyCooldown": f"Espera {r}s antes de otra conversión.",
        "cooldown": f"Espera {r}s entre comandos.",
    }.get(result.reason, f"Vas muy rápido. Espera {r}s.")
