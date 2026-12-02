"""Pruebas unitarias para las funciones portadas de BotStickers-main."""

from __future__ import annotations

import io
import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

from botstickers.bot import commands  # noqa: F401
from botstickers.bot.context import CommandContext
from botstickers.bot.fake_backend import FakeBackend
from botstickers.bot.registry import get_command
from botstickers.config import Paths, SettingsStore
from botstickers.events import EventHub
from botstickers.media.ffmpeg import Tools
from botstickers.media.soundsticker import (
    compose_sound_sticker,
    extract_embedded_audio_bytes,
    ogg_opus_duration,
    unwrap_sound_sticker_message,
)
from botstickers.media.webp_exif import read_pack_info, rename_sticker
from botstickers.models import IncomingMessage


def _make_was_zip(pack: str, publisher: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("01.webp", b"RIFF\x00\x00\x00\x00WEBP")
        meta = {"sticker-pack-name": pack, "sticker-pack-publisher": publisher}
        zf.writestr("overridden_metadata.json", json.dumps(meta))
    return buf.getvalue()


def _make_webp_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (32, 32), (255, 0, 0, 255)).save(buf, "WEBP")
    return buf.getvalue()


class TestPortedFeatures(unittest.TestCase):
    def test_rename_was_and_webp(self) -> None:
        was = _make_was_zip("OldPack", "OldAuthor")
        renamed_was, mime_was = rename_sticker(was, "NuevoPack", "NuevoAutor")
        self.assertEqual(mime_was, "application/was")
        with zipfile.ZipFile(io.BytesIO(renamed_was), "r") as zf:
            meta = json.loads(zf.read("overridden_metadata.json").decode("utf-8"))
            self.assertEqual(meta["sticker-pack-name"], "NuevoPack")
            self.assertEqual(meta["sticker-pack-publisher"], "NuevoAutor")

        webp = _make_webp_bytes()
        renamed_webp, mime_webp = rename_sticker(webp, "PackWebP", "AutorWebP")
        self.assertEqual(mime_webp, "image/webp")
        info = read_pack_info(renamed_webp)
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info["sticker-pack-name"], "PackWebP")
        self.assertEqual(info["sticker-pack-publisher"], "AutorWebP")

    def test_sound_sticker_unwrap_and_ogg_duration(self) -> None:
        raw_msg = compose_sound_sticker(b"\x0a\x03abc", b"\x12\x04opus")
        inner = unwrap_sound_sticker_message(raw_msg)
        self.assertIsNotNone(inner)
        assert inner is not None
        # inner es Message{stickerMessage(26): ...}; parseamos campo 26
        from botstickers.media.soundsticker import MESSAGE_STICKER, parse_fields

        sticker_bytes = next(v for f, w, v in parse_fields(inner) if f == MESSAGE_STICKER and w == 2)
        audio_bytes = extract_embedded_audio_bytes(sticker_bytes)
        self.assertEqual(audio_bytes, b"\x12\x04opus")

        # Ogg/Opus duración sintética: pre_skip=312, granule=48000*2 + 312 -> 2.0 s
        opus_head = bytearray(b"OpusHead" + b"\x00" * 10)
        struct.pack_into("<H", opus_head, 10, 312)
        oggs = bytearray(b"OggS" + b"\x00" * 20)
        struct.pack_into("<Q", oggs, 6, 48000 * 2 + 312)
        dur = ogg_opus_duration(bytes(opus_head) + bytes(oggs))
        self.assertAlmostEqual(dur or 0.0, 2.0, places=3)

    def test_owner_group_management_and_duration_suffix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp) / "home")
            paths.ensure()
            hub = EventHub()
            store = SettingsStore(paths.settings_file)
            backend = FakeBackend(hub)
            backend.groups = [("111@g.us", "Grupo Alpha"), ("222@g.us", "Grupo Beta")]
            tools = Tools("ffmpeg", "ffprobe")

            def run(cmd_name: str, args: str = "", *, group_id: str | None = None) -> list[str]:
                backend.sent.clear()
                msg = IncomingMessage(
                    id="1",
                    chat_id=group_id or "owner@s.whatsapp.net",
                    sender_id="owner@s.whatsapp.net",
                    is_group=bool(group_id),
                    is_from_me=True,
                    text=f"{cmd_name} {args}".strip(),
                )
                ctx = CommandContext(
                    msg=msg, command=cmd_name, args=args, owner=True,
                    backend=backend, store=store, paths=paths, tools=tools, hub=hub,
                )
                cmd = get_command(cmd_name)
                assert cmd is not None
                cmd.handler(ctx)
                return backend.texts()

            texts = run("#listagrupos")
            self.assertTrue(any("Grupo Alpha" in t and "Grupo Beta" in t for t in texts))

            run("#permitir", "1")
            self.assertEqual(store.get().allowed_groups, ["111@g.us"])

            texts = run("#listagrupos")
            self.assertTrue(any("Grupo Alpha ✅" in t for t in texts))

            run("#quitar", "1")
            self.assertEqual(store.get().allowed_groups, [])

            run("#duración", "15s")
            self.assertEqual(store.get().owner_sticker_seconds, 15)


if __name__ == "__main__":
    unittest.main()
