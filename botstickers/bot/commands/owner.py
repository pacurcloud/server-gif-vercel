"""Comandos de administración (solo dueño) y #ayuda."""

from __future__ import annotations

import re

from ...errors import UserError
from ...media.stickers import DEFAULT_PACK
from ..context import CommandContext
from ..registry import all_commands, command

_QUOTED = re.compile(r"[\"“”]([^\"“”]*)[\"“”]")


def _toggle(ctx: CommandContext, field: str, label: str) -> None:
    arg = ctx.args.strip().lower()
    if arg not in ("on", "off"):
        current = "activado" if getattr(ctx.settings, field) else "desactivado"
        raise UserError(f"{label}: {current}. Usa *{ctx.command} on* o *{ctx.command} off*.")
    ctx.store.update(**{field: arg == "on"})
    ctx.reply(f"{label}: {'activado' if arg == 'on' else 'desactivado'}.")


@command("#grupos", description="on/off: funcionar en grupos", owner_only=True)
def groups(ctx: CommandContext) -> None:
    _toggle(ctx, "groups_enabled", "Grupos")


@command("#privado", description="on/off: funcionar en chats privados", owner_only=True)
def private(ctx: CommandContext) -> None:
    _toggle(ctx, "private_enabled", "Chats privados")


@command("#limite", description="on/off: límites de uso para todos", owner_only=True)
def limit(ctx: CommandContext) -> None:
    _toggle(ctx, "rate_limit_full", "Límites de uso")


@command("#publico", description="on/off: permitir que otros contactos usen el bot", owner_only=True)
def public(ctx: CommandContext) -> None:
    _toggle(ctx, "allow_others", "Acceso para otros contactos")


@command("#paquete", description='#paquete "nombre" ["autor"] | reset', owner_only=True)
def pack(ctx: CommandContext) -> None:
    if ctx.args.strip().lower() == "reset":
        ctx.store.update(pack_name="", pack_author=None)
        return ctx.reply(f"Paquete restablecido ({DEFAULT_PACK}, autor = quien pide el sticker).")
    parts = _QUOTED.findall(ctx.args)
    if not parts or not parts[0].strip():
        raise UserError('Uso: #paquete "nombre" "autor"  |  #paquete "nombre" +n  |  #paquete "nombre"  |  #paquete reset')
    name = parts[0].strip()
    rest = _QUOTED.sub("", ctx.args).strip().lower()
    author = parts[1].strip() if len(parts) > 1 else (None if rest == "+n" else "")
    ctx.store.update(pack_name=name, pack_author=author)
    shown = "el nombre de quien pide el sticker" if author is None else (f'"{author}"' if author else "ninguno")
    ctx.reply(f'Paquete: "{name}". Autor: {shown}.')


@command("#duracion", "#duración", description="#duracion [5-30 | todos on/off]", owner_only=True)
def duration(ctx: CommandContext) -> None:
    words = ctx.args.lower().split()
    if not words:
        s = ctx.settings
        return ctx.reply(f"Stickers de video: dueño {s.owner_sticker_seconds} s, usuarios {s.sticker_seconds(False)} s.")
    if words[0] == "todos" and len(words) > 1 and words[1] in ("on", "off"):
        ctx.store.update(long_for_all=words[1] == "on")
        return ctx.reply(f"Duración larga para todos: {'activada' if words[1] == 'on' else 'desactivada (12 s)'}.")
    raw_num = words[0][:-1] if words[0].endswith("s") else words[0]
    if raw_num.isdigit() and 5 <= int(raw_num) <= 30:
        ctx.store.update(owner_sticker_seconds=int(raw_num))
        return ctx.reply(f"Stickers de video del dueño: {raw_num} s.")
    raise UserError("Uso: #duracion  |  #duracion <5-30>  |  #duracion todos on|off")


@command("#listagrupos", description="lista los grupos del bot", owner_only=True)
def list_groups(ctx: CommandContext) -> None:
    groups = ctx.backend.list_groups()
    if not groups:
        return ctx.reply("El bot no está en ningún grupo (o el backend no expone la lista).")
    allowed = set(ctx.settings.allowed_groups)
    lines = [
        f"{i}. {name}{' ✅' if jid in allowed else ''}"
        for i, (jid, name) in enumerate(groups, start=1)
    ]
    if not ctx.settings.groups_enabled:
        footer = 'Ahora el bot no funciona en ningún grupo. Usa "#grupos on" para encenderlo.'
    elif allowed:
        footer = '✅ = el bot funciona ahí. Usa "#permitir <número>" o "#quitar <número>".'
    else:
        footer = 'El bot funciona en todos los grupos. Usa "#permitir <número>" para elegir en cuáles.'
    ctx.reply(f"Grupos donde está el bot:\n" + "\n".join(lines) + f"\n\n{footer}")


def _pick_group(ctx: CommandContext, cmd_name: str) -> tuple[str, str]:
    arg = ctx.args.strip()
    groups = ctx.backend.list_groups()
    if not arg:
        if not ctx.msg.is_group:
            raise UserError(f'Escribe el número del grupo, por ejemplo "{cmd_name} 1". Usa "#listagrupos" para ver la lista.')
        found = next(((jid, name) for jid, name in groups if jid == ctx.msg.chat_id), None)
        return found or (ctx.msg.chat_id, "este grupo")
    if not arg.isdigit() or not (1 <= int(arg) <= len(groups)):
        raise UserError('No hay un grupo con ese número. Usa "#listagrupos" para ver la lista.')
    return groups[int(arg) - 1]


@command("#permitir", description="permite un grupo por número", owner_only=True)
def permit_group(ctx: CommandContext) -> None:
    jid, name = _pick_group(ctx, "#permitir")
    allowed = list(ctx.settings.allowed_groups)
    if jid in allowed:
        return ctx.reply(f'"{name}" ya estaba permitido.')
    first = not allowed
    allowed.append(jid)
    ctx.store.update(allowed_groups=allowed)
    if first:
        ctx.reply(f'Listo, ahora el bot solo funciona en "{name}". En los otros grupos ya no va a funcionar.')
    else:
        ctx.reply(f'Listo, el bot también funciona en "{name}".')


@command("#quitar", description="quita un grupo permitido por número", owner_only=True)
def remove_group(ctx: CommandContext) -> None:
    jid, name = _pick_group(ctx, "#quitar")
    allowed = list(ctx.settings.allowed_groups)
    if jid not in allowed:
        return ctx.reply(f'"{name}" no estaba en los grupos permitidos.')
    allowed.remove(jid)
    ctx.store.update(allowed_groups=allowed)
    if allowed:
        ctx.reply(f'Listo, el bot ya no funciona en "{name}".')
    else:
        ctx.reply(f'Listo, quité "{name}". Ya no hay grupos elegidos, así que funciona en todos.')


@command("#ayuda", "#menu", "#help", description="lista de comandos")
def help_(ctx: CommandContext) -> None:
    lines = ["Comandos:"]
    for cmd in sorted(all_commands(), key=lambda c: c.names[0]):
        if cmd.hidden or (cmd.owner_only and not ctx.owner):
            continue
        lines.append(f"• *{cmd.names[0]}* — {cmd.description}" if cmd.description else f"• *{cmd.names[0]}*")
    ctx.reply("\n".join(lines))
