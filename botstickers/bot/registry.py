"""Registro de comandos: ``@command("#nombre", "#alias")`` y búsqueda por primer token."""

from __future__ import annotations

from typing import Callable

from .context import Command, Handler

_COMMANDS: dict[str, Command] = {}


def command(
    *names: str,
    description: str = "",
    heavy: bool = False,
    queued: bool = False,
    sticker: bool = False,
    owner_only: bool = False,
    hidden: bool = False,
    usage: str | None = None,
) -> Callable[[Handler], Handler]:
    def decorator(fn: Handler) -> Handler:
        cmd = Command(tuple(n.lower() for n in names), fn, description, heavy, queued or heavy, sticker, owner_only, hidden, usage)
        for name in cmd.names:
            if name in _COMMANDS:
                raise ValueError(f"Comando duplicado: {name}")
            _COMMANDS[name] = cmd
        return fn

    return decorator


def get_command(name: str) -> Command | None:
    return _COMMANDS.get(name.lower())


def all_commands() -> list[Command]:
    seen: dict[int, Command] = {}
    for cmd in _COMMANDS.values():
        seen.setdefault(id(cmd), cmd)
    return list(seen.values())
