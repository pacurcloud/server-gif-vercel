"""#recortar: video a 1:1."""

from __future__ import annotations

from ...errors import UserError
from ...media import square
from ..context import CommandContext
from ..registry import command

USAGE = (
    "Uso: responde a un video con *#recortar [modo]* para dejarlo en 1:1\n"
    "• *#recortar* — recorta los lados (por defecto)\n"
    "• *#recortar barras* — video completo con barras negras\n"
    "• *#recortar blur* — video completo con fondo difuminado\n"
    "Envíalo como *documento* para recibirlo en alta calidad."
)


@command("#recortar", "#1:1", "#1x1", "#square", description="video → 1:1 (recortar [barras|blur])", heavy=True, usage=USAGE)
def crop_square(ctx: CommandContext) -> None:
    mode = square.parse_mode(ctx.args.split()[0] if ctx.args.split() else None)
    media = ctx.msg.find_media(lambda m: m.is_video)
    if mode is None or media is None:
        raise UserError(USAGE)
    hq = media.kind == "document"
    ctx.react("⌛")
    source = ctx.download(media, ctx.workdir(), stem="input", default_ext=".mp4")
    stem = (media.file_name.rsplit(".", 1)[0] if media.file_name else "video")[:40] or "video"
    out = ctx.output_dir() / f"{''.join(c for c in stem if c.isalnum() or c in '-_') or 'video'}_1x1.mp4"
    side = square.to_square(ctx.tools, source, out, mode, hq)
    ctx.publish(out)
    caption = f"1:1 {square.LABELS[mode]} ({side}x{side})"
    if hq:
        ctx.backend.reply_document(ctx.msg, out, out.name, caption)
    else:
        ctx.backend.reply_video(ctx.msg, out, caption)
    ctx.react("✅")
