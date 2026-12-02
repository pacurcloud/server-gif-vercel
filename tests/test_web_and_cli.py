"""Pruebas para autenticación local (PBKDF2+sal), HTTPS, control por pestaña, QR/código y CLI."""

from __future__ import annotations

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
from botstickers.models import IncomingMessage
from botstickers.web.certs import ensure_local_certs
from botstickers.web.server import WebState, _make_handler


class _DummySocket:
    def __init__(self, raw_request: bytes):
        import io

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
    cookie: str = "",
) -> tuple[int, dict[str, str], bytes]:
    headers = [f"{method} {path} HTTP/1.1", "Host: 127.0.0.1:8443", "Connection: close"]
    if cookie:
        headers.append(f"Cookie: {cookie}")
    payload = b""
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers.append("Content-Type: application/json")
        headers.append(f"Content-Length: {len(payload)}")
    raw = ("\r\n".join(headers) + "\r\n\r\n").encode("utf-8") + payload
    sock = _DummySocket(raw)
    handler_cls = _make_handler(state)
    handler_cls(sock, ("127.0.0.1", 12345), None)  # type: ignore[arg-type]

    head, _, resp_body = sock.raw_response.partition(b"\r\n\r\n")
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
            ["--headless", "--demo", "--pairing-number", "50212345678", "--port", "9443", "--no-https", "--log-level", "DEBUG"]
        )
        self.assertTrue(args.headless)
        self.assertTrue(args.demo)
        self.assertTrue(args.no_https)
        self.assertEqual(args.pairing_number, "50212345678")
        self.assertEqual(args.port, 9443)
        self.assertEqual(args.log_level, "DEBUG")

    def test_self_signed_cert_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            certs_dir = Path(tmp) / "certs"
            cert, key = ensure_local_certs(certs_dir)
            self.assertTrue(cert.is_file())
            self.assertTrue(key.is_file())
            self.assertIn("BEGIN CERTIFICATE", cert.read_text(encoding="utf-8"))

    def test_local_auth_tab_heartbeat_and_pairing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp) / "home")
            service = BotService(paths=paths, backend_factory=lambda hub, _p: FakeBackend(hub, connect_delay=0.05))
            service.locate_tools = lambda: Tools("ffmpeg", "ffprobe")  # type: ignore[method-assign]
            state = WebState(service, demo=True, heartbeat_timeout=0.1)
            try:
                # 1. Estado inicial: sin contraseña configurada, /api/state -> 401 {"error": "No autorizado"}
                code, _h, body = _invoke_handler(state, "GET", "/api/auth/status")
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(body), {"configured": False, "authenticated": False})

                code, _h, body = _invoke_handler(state, "GET", "/api/state")
                self.assertEqual(code, 401)
                self.assertEqual(json.loads(body), {"error": "No autorizado"})

                # 2. Setup crea hash+sal (nunca texto plano) y emite cookie HttpOnly; Secure; SameSite=Strict
                code, hdrs, _body = _invoke_handler(state, "POST", "/api/auth/setup", body={"password": "mi_clave_segura"})
                self.assertEqual(code, 200)
                auth_raw = paths.auth_file.read_text(encoding="utf-8")
                self.assertNotIn("mi_clave_segura", auth_raw)
                self.assertIn("pbkdf2_sha256", auth_raw)
                set_cookie = hdrs.get("Set-Cookie", "")
                self.assertIn("HttpOnly", set_cookie)
                self.assertIn("Secure", set_cookie)
                self.assertIn("SameSite=Strict", set_cookie)
                session_cookie = set_cookie.split(";", 1)[0]

                # 3. Login con contraseña incorrecta -> 401; correcta -> 200
                code, _h, _b = _invoke_handler(state, "POST", "/api/auth/login", body={"password": "incorrecta"})
                self.assertEqual(code, 401)
                code, hdrs2, _b = _invoke_handler(state, "POST", "/api/auth/login", body={"password": "mi_clave_segura"})
                self.assertEqual(code, 200)
                session_cookie = hdrs2["Set-Cookie"].split(";", 1)[0]

                # 4. Vinculación por código
                code, _h, _b = _invoke_handler(
                    state, "POST", "/api/start", body={"mode": "code", "phone": "+502 1234-5678"}, cookie=session_cookie
                )
                self.assertEqual(code, 200)
                time.sleep(0.15)
                code, _h, body = _invoke_handler(state, "GET", "/api/state", cookie=session_cookie)
                self.assertEqual(json.loads(body)["status"], Status.CONNECTED)

                # 5. Control por pestaña activa (heartbeat / visibility)
                code, _h, body = _invoke_handler(
                    state, "POST", "/api/heartbeat", body={"active": False}, cookie=session_cookie
                )
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(body)["paused"])
                self.assertTrue(service.paused)
                # Mientras está pausado, el dispatcher ignora mensajes entrantes
                assert isinstance(service.backend, FakeBackend)
                service.backend.sent.clear()
                service.backend.inject(IncomingMessage(id="p1", chat_id="u@s.whatsapp.net", sender_id="u@s.whatsapp.net", is_from_me=True, text="#ayuda"))
                time.sleep(0.05)
                self.assertEqual(service.backend.sent, [])

                # Al volver a pestaña activa, reanuda
                code, _h, body = _invoke_handler(
                    state, "POST", "/api/heartbeat", body={"active": True}, cookie=session_cookie
                )
                self.assertFalse(json.loads(body)["paused"])
                self.assertFalse(service.paused)

                # Timeout sin heartbeats pausa automáticamente
                time.sleep(0.15)
                state.check_heartbeat_timeout()
                self.assertTrue(service.paused)

                # 6. Path traversal bloqueado y logout limpia sesión/temporales
                code, _h, _b = _invoke_handler(state, "GET", "/api/files/raw?path=../auth.json", cookie=session_cookie)
                self.assertEqual(code, 404)
                (paths.session_dir / "whatsapp.db").write_text("dummy", encoding="utf-8")
                code, _h, _b = _invoke_handler(state, "POST", "/api/logout", body={}, cookie=session_cookie)
                self.assertEqual(code, 200)
                self.assertFalse((paths.session_dir / "whatsapp.db").exists())
            finally:
                if service.running:
                    service.stop()


if __name__ == "__main__":
    unittest.main()
