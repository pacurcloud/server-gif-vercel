"""Excepciones del bot.

``user_message`` es lo único que se le muestra a quien mandó el comando; el detalle
técnico (``str(exc)``) va solo al registro, para no filtrar rutas ni salidas de ffmpeg.
"""

from __future__ import annotations


class BotError(Exception):
    """Error base. ``user_message`` es el texto seguro para enviar por WhatsApp."""

    user_message = "Ocurrió un error al procesar el comando."

    def __init__(self, detail: str = "", user_message: str | None = None):
        super().__init__(detail or self.user_message)
        if user_message:
            self.user_message = user_message


class UserError(BotError):
    """Uso incorrecto del comando (formato, tamaño, falta de archivo...)."""

    def __init__(self, user_message: str):
        super().__init__(user_message, user_message)


class MediaError(BotError):
    """Fallo al procesar multimedia (ffmpeg, Pillow...)."""

    user_message = "No se pudo convertir el archivo. Prueba con otro video o imagen."


class QueueFull(BotError):
    user_message = "El bot está procesando muchos archivos ahora mismo. Intenta en un momento."


class MissingToolError(BotError):
    """No se encontró ffmpeg/ffprobe."""

    user_message = "Falta FFmpeg en el equipo del bot."
