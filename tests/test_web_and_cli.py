"""Pruebas para el panel web seguro, vinculación QR/código y CLI de claud-gif."""

from __future__ import annotations

import io
import json
import tempfile
import time
import unittest
from pathlib import Path

import main as cli_main
from botstickers.bot.fake_backend import FakeBackend
from botstickers.bot.service import BotService
from botstickers.config import Paths
from botstickers.events import Status
from botstickers.media.ffmpeg import Tools
from botstickers.web.server import WebState, _make_handler


class _DummySocket:
    def __init__(self, raw_request: bytes):
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *_args, **_kwargs):
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    @property
    def raw_response(self) -> bytes:
        return self._wfile.getvalue()


def _invoke_handler(
    state: WebState,
    method: str,
    path: str,
    *,
    body: dict | None = None,
    token: str | None = "secret-test-token",
) -> tuple[int, dict[str, str], bytes]:
    headers = [f"{method} {path} HTTP/1.1", "Host: 127.0.0.1:8080", "Connection: close"]
    if token is not None:
        headers.append(f"Authorization: Bearer {token}")
    payload = b""
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers.append("Content-Type: application/json")
        headers.append(f"Content-Length: {len(payload)}")
    raw = ("\r\n".join(headers) + "\r\n\r\n").encode("utf-8") + payload
    sock = _DummySocket(raw)
    handler_cls = _make_handler(state)
    handler_cls(sock, ("127.0.0.1", 12345), None)  # type: ignore[arg-type]

    resp = sock.raw_response
    head, _, resp_body = resp.partition(b"\r\n\r\n")
    lines = head.decode("utf-8", "replace").split("\r\n")
    status_code = int(lines[0].split()[1])
    resp_headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            resp_headers[k.strip()] = v.strip()
    return status_code, resp_headers, resp_body


class TestWebAndCli(unittest.TestCase):
    def test_cli_parser_flags(self) -> None:
        args = cli_main.build_parser().parse_args(
            ["--headless", "--demo", "--pairing-number", "50212345678", "--port", "9090", "--log-level", "DEBUG"]
        )
        self.assertTrue(args.headless)
        self.assertTrue(args.demo)
        self.assertEqual(args.pairing_number, "50212345678")
        self.assertEqual(args.port, 9090)
        self.assertEqual(args.log_level, "DEBUG")

    def test_web_auth_qr_and_pairing_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp) / "home")
            service = BotService(paths=paths, backend_factory=lambda hub, _p: FakeBackend(hub, connect_delay=0.05))
            service.locate_tools = lambda: Tools("ffmpeg", "ffprobe")  # type: ignore[method-assign]
            state = WebState(service, demo=True, token="secret-test-token")
            try:
                # 1. Sin token -> 401
                code, _hdrs, _body = _invoke_handler(state, "GET", "/api/state", token=None)
                self.assertEqual(code, 401)

                # 2. ?token=... establece cookie HttpOnly y redirige a /
                code, hdrs, _body = _invoke_handler(state, "GET", "/?token=secret-test-token", token=None)
                self.assertEqual(code, 302)
                self.assertIn("claud_gif_token=secret-test-token", hdrs.get("Set-Cookie", ""))

                # 3. Vinculación por código con número inválido -> 400
                code, _hdrs, _body = _invoke_handler(state, "POST", "/api/start", body={"mode": "code", "phone": "123"})
                self.assertEqual(code, 400)

                # 4. Vinculación por código con número válido -> pairing_code -> connected
                code, _hdrs, _body = _invoke_handler(
                    state, "POST", "/api/start", body={"mode": "code", "phone": "+502 1234-5678"}
                )
                self.assertEqual(code, 200)
                code, _hdrs, body = _invoke_handler(state, "GET", "/api/state")
                st = json.loads(body.decode("utf-8"))
                self.assertIn(st["status"], (Status.WAITING_PAIRING_CODE, Status.CONNECTED))
                time.sleep(0.15)
                _code, _hdrs, body2 = _invoke_handler(state, "GET", "/api/state")
                self.assertEqual(json.loads(body2.decode("utf-8"))["status"], Status.CONNECTED)

                # 5. Logout limpia sesión y temporales
                (paths.session_dir / "whatsapp.db").write_text("dummy", encoding="utf-8")
                (paths.temp_dir / "leftover.tmp").write_text("tmp", encoding="utf-8")
                code, _hdrs, _body = _invoke_handler(state, "POST", "/api/logout", body={})
                self.assertEqual(code, 200)
                self.assertFalse((paths.session_dir / "whatsapp.db").exists())
                self.assertFalse((paths.temp_dir / "leftover.tmp").exists())

                # 6. Protección contra path traversal en /api/files/raw
                code, _hdrs, _body = _invoke_handler(state, "GET", "/api/files/raw?path=../settings.json")
                self.assertEqual(code, 404)

                # 7. Ajustes GET/POST
                code, _hdrs, body = _invoke_handler(state, "POST", "/api/settings", body={"pack_name": "ClaudPack"})
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(body.decode("utf-8"))["pack_name"], "ClaudPack")
            finally:
                if service.running:
                    service.stop()


if __name__ == "__main__":
    unittest.main()
