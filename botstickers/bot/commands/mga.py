"""#m-ga: video MP4 -> GIF animado + audio."""

from __future__ import annotations

from ...errors import UserError
from ...media.gifaudio import GifAudioOptions, process_video
from ..context import CommandContext
from ..registry import command

USAGE = (
    "Manda un video MP4 con el comando *#m-ga* (o responde a un video con él).\n"
    "• *#m-ga* — GIF en bucle + el audio como mensaje aparte (por defecto)\n"
    "• *#m-ga video* — un solo MP4 conservando el sonido\n"
    "• *#m-ga gif* — solo el GIF, sin audio"
)
MODES = ("pack", "video", "gif")


@command("#m-ga", "#mga", description="MP4 → GIF con audio (#m-ga [video|gif])", heavy=True, usage=USAGE)
def m_ga(ctx: CommandContext) -> None:
    words = ctx.args.split()
    mode = words[0].lower() if words else "pack"
    if mode not in MODES:
        raise UserError(USAGE)
    media = ctx.msg.find_media(lambda m: m.is_video)
    if media is None:
        raise UserError(USAGE)

    s = ctx.settings
    ctx.react("⏳")
    source = ctx.download(media, ctx.workdir(), stem="input", default_ext=".mp4")
    opts = GifAudioOptions(
        max_seconds=s.mga_max_seconds,
        width=s.mga_gif_width,
        fps=s.mga_fps,
        make_gif=s.mga_make_gif_file and mode != "video",
        make_loop=mode != "video",
        make_audio=mode == "pack",
    )
    result = process_video(ctx.tools, source, ctx.output_dir(), opts)
    for f in result.files:
        ctx.publish(f)

    backend, msg = ctx.backend, ctx.msg
    if mode == "video":
        backend.reply_video(msg, result.sound_video, gif_playback=False)
    else:
        assert result.loop_video is not None
        backend.reply_video(msg, result.loop_video, gif_playback=True)  # WhatsApp lo muestra como GIF
        if mode == "pack":
            if result.audio:
                backend.reply_audio(msg, result.audio, voice_note=s.mga_audio_voice_note)
            else:
                ctx.reply("El video no tiene audio, solo envío el GIF.")
    if result.info.duration > result.seconds + 0.5:
        ctx.reply(f"El video se recortó a los primeros {int(result.seconds)} s.")
    ctx.react("✅")
