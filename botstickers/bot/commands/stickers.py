"""#s, #s-name, #toimg, #tomp4."""

from __future__ import annotations

import logging
import re
import secrets
import time
from pathlib import Path

from ...errors import UserError
from ...media import sticker_tools, stickers
from ...media.ffmpeg import probe
from ...media.soundsticker import extract_sticker_audio
from ...media.webp_exif import WebPError, rename_sticker
from ..context import CommandContext
from ..registry import command

log = logging.getLogger("botstickers.cmd.s+a")
_QUOTED = re.compile(r"[\"“”]([^\"“”]*)[\"“”]")


def _out(ctx: CommandContext, prefix: str, ext: str) -> Path:
    return ctx.output_dir() / f"{prefix}_{time.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(2)}{ext}"


def _parse_overlay(args: str) -> str | None:
    quoted = _QUOTED.search(args)
    text = quoted.group(1) if quoted else args
    return text.strip()[:80] or None


def _pack_and_author(ctx: CommandContext) -> tuple[str, str]:
    s = ctx.settings
    author = s.pack_author if s.pack_author is not None else (ctx.msg.sender_name or stickers.DEFAULT_AUTHOR)
    return s.pack_name or stickers.DEFAULT_PACK, author


@command("#s", "#sticker", "#stiker", description='imagen/video → sticker (#s "texto")', queued=True, sticker=True)
def sticker(ctx: CommandContext) -> None:
    media = ctx.msg.find_media(lambda m: m.is_image or m.is_video)
    if media is None:
        raise UserError('Responde a una imagen o video con "#s" (o envíalo con ese texto). Puedes añadir texto: #s "hola".')
    ctx.react("⏳")
    work = ctx.workdir()
    source = ctx.download(media, work, stem="input", default_ext=".mp4" if media.is_video else ".jpg")
    pack, author = _pack_and_author(ctx)
    data = stickers.make_sticker(
        ctx.tools, source, work,
        is_video=media.is_video,
        max_seconds=ctx.settings.sticker_seconds(ctx.owner),
        overlay_text=_parse_overlay(ctx.args),
        pack_name=pack, author=author,
    )
    out = _out(ctx, "sticker", ".webp")
    out.write_bytes(data)
    ctx.publish(out)
    ctx.backend.reply_sticker(ctx.msg, out)
    ctx.react("✅")


@command("#s-name", description='cambia paquete y autor (#s-name "paquete" "autor")')
def sticker_name(ctx: CommandContext) -> None:
    media = ctx.msg.find_media(lambda m: m.is_sticker)
    parts = _QUOTED.findall(ctx.args)
    if media is None or not parts:
        raise UserError('Responde a un sticker con: #s-name "paquete" "autor"\nSin autor: #s-name "paquete"')
    pack, author = parts[0].strip()[:60], (parts[1].strip()[:60] if len(parts) > 1 else "")
    ctx.react("⏳")
    work = ctx.workdir()
    source = ctx.download(media, work, stem="sticker", default_ext=".webp")
    try:
        data, mimetype = rename_sticker(source.read_bytes(), pack or stickers.DEFAULT_PACK, author)
    except WebPError as exc:
        raise UserError("Ese sticker no se puede modificar.") from exc
    ext = ".was" if mimetype == "application/was" else ".webp"
    out = _out(ctx, "sticker", ext)
    out.write_bytes(data)
    ctx.publish(out)
    if mimetype == "application/was":
        ctx.backend.reply_document(ctx.msg, out, out.name)
    elif media.audio is not None:
        audio_path = ctx.download(media.audio, work, stem="sticker_audio", default_ext=".ogg")
        if ctx.settings.sound_sticker_native:
            try:
                ctx.backend.reply_sound_sticker(ctx.msg, out, audio_path, max(1, media.audio.seconds or 1), None)
                return ctx.react("✅")
            except Exception as exc:
                log.warning("No se pudo reenviar sticker con sonido en #s-name (%s); respaldo.", exc)
        ctx.backend.reply_sticker(ctx.msg, out)
        ctx.backend.reply_audio(ctx.msg, audio_path, voice_note=False)
    else:
        ctx.backend.reply_sticker(ctx.msg, out)
    ctx.react("✅")


@command("#toimg", description="sticker → imagen PNG")
def to_image(ctx: CommandContext) -> None:
    media = ctx.msg.find_media(lambda m: m.is_sticker)
    if media is None:
        raise UserError("Responde a un sticker con *#toimg*.")
    ctx.react("⏳")
    source = ctx.download(media, ctx.workdir(), stem="sticker", default_ext=".webp")
    webp = source.read_bytes()
    out = _out(ctx, "toimg", ".png")
    out.write_bytes(sticker_tools.sticker_to_png(webp))
    ctx.publish(out)
    animated = sticker_tools.is_animated(webp)
    ctx.backend.reply_image(ctx.msg, out, "Es un sticker animado: usa #tomp4 para el video." if animated else "")
    ctx.react("✅")


@command("#tomp4", "#s2mp4", "#stickertovideo", description="sticker animado → video", heavy=True)
def to_mp4(ctx: CommandContext) -> None:
    media = ctx.msg.find_media(lambda m: m.is_sticker)
    if media is None:
        raise UserError("Responde a un sticker animado con *#tomp4*.")
    ctx.react("⏳")
    work = ctx.workdir()
    source = ctx.download(media, work, stem="sticker", default_ext=".webp")
    audio_path: Path | None = None
    min_ms = 0
    if media.audio is not None:
        try:
            audio_path = ctx.download(media.audio, work, stem="sticker_audio", default_ext=".ogg")
            min_ms = min(30_000, (media.audio.seconds * 1000) if media.audio.seconds else 10_000)
        except Exception as exc:
            log.warning("[#tomp4] No se pudo bajar el audio del sticker: %s", exc)
            audio_path = None
    out = _out(ctx, "tomp4", ".mp4")
    sticker_tools.animated_sticker_to_mp4(ctx.tools, source.read_bytes(), out, audio=audio_path, min_ms=min_ms)
    ctx.publish(out)
    ctx.backend.reply_video(ctx.msg, out, gif_playback=audio_path is None)
    ctx.react("✅")


@command("#s+a", description="video con audio → sticker con sonido (experimental)", heavy=True, sticker=True)
def sticker_with_sound(ctx: CommandContext) -> None:
    media = ctx.msg.find_media(lambda m: m.is_video)
    if media is None:
        raise UserError('Responde a un video con "#s+a" (o envíalo con ese texto).')
    ctx.react("⏳")
    work = ctx.workdir()
    source = ctx.download(media, work, stem="input", default_ext=".mp4")
    info = probe(ctx.tools, source)
    if not info.has_video:
        raise UserError("El archivo no contiene video.")
    s = ctx.settings
    limit = s.sticker_seconds(ctx.owner)
    seconds = max(1, int(min(info.duration or limit, limit)))
    pack, author = _pack_and_author(ctx)
    # allow_shorten=False: el audio debe durar lo mismo que la animación
    data = stickers.make_sticker(
        ctx.tools, source, work, is_video=True, max_seconds=seconds,
        overlay_text=_parse_overlay(ctx.args), pack_name=pack, author=author, allow_shorten=False,
    )
    out = _out(ctx, "sticker_audio", ".webp")
    out.write_bytes(data)
    ctx.publish(out)

    audio = extract_sticker_audio(ctx.tools, source, seconds, out.with_suffix(".ogg")) if info.has_audio else None
    if audio is None:
        ctx.backend.reply_sticker(ctx.msg, out)
        ctx.reply("El video no tiene audio, va como sticker normal.")
        return ctx.react("✅")
    ctx.publish(audio.path)

    if s.sound_sticker_native:
        try:
            ctx.backend.reply_sound_sticker(ctx.msg, out, audio.path, audio.seconds, audio.waveform)
            return ctx.react("✅")
        except Exception as exc:  # formato no documentado: si falla, hay respaldo
            log.warning("Sticker con sonido nativo no disponible (%s); se envía por separado.", exc)
    ctx.backend.reply_sticker(ctx.msg, out)
    ctx.backend.reply_audio(ctx.msg, audio.path, voice_note=False)
    ctx.react("✅")
