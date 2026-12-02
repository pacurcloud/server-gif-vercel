"""Adaptador serverless para Vercel (proxy a worker externo o modo demo en /tmp)."""

from __future__ import annotations

import hmac
import json
import os
import tempfile
import urllib.error
import urllib.request
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..bot.fake_backend import FakeBackend
from ..bot.service import BotService
from ..config import Paths
from ..media.ffmpeg import Tools
from .server import WebState, _make_handler

_COOKIE_NAME = "claud_gif_session"
_DEMO_STATE: WebState | None = None


def _get_demo_state(token: str) -> WebState:
    global _DEMO_STATE
    if _DEMO_STATE is None or not _DEMO_STATE.sessions.is_valid(token):
        base = Path(tempfile.gettempdir()) / "claud-gif-vercel"
        paths = Paths(base)
        service = BotService(paths=paths, backend_factory=lambda hub, _p: FakeBackend(hub, connect_delay=0.0))
        service.locate_tools = lambda: Tools("ffmpeg", "ffprobe")  # type: ignore[method-assign]
        _DEMO_STATE = WebState(service, demo=True, tab_control=False)
        with _DEMO_STATE.sessions._lock:
            _DEMO_STATE.sessions._tokens.add(token)
    return _DEMO_STATE


def _proxy_to_worker(
    req_handler: BaseHTTPRequestHandler,
    worker_url: str,
    worker_token: str,
    method: str,
    path_and_query: str,
    body: bytes = b"",
) -> None:
    target = worker_url.rstrip("/") + path_and_query
    headers = {"Accept": "application/json"}
    if worker_token:
        headers["Authorization"] = f"Bearer {worker_token}"
    if body:
        headers["Content-Type"] = req_handler.headers.get("Content-Type", "application/json")
    req = urllib.request.Request(target, data=body or None, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = resp.read()
            req_handler.send_response(resp.status)
            req_handler.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
            req_handler.send_header("Content-Length", str(len(data)))
            req_handler.send_header("Cache-Control", "no-store")
            req_handler.end_headers()
            req_handler.wfile.write(data)
    except urllib.error.HTTPError as err:
        data = err.read()
        req_handler.send_response(err.code)
        req_handler.send_header("Content-Type", err.headers.get("Content-Type", "application/json"))
        req_handler.send_header("Content-Length", str(len(data)))
        req_handler.end_headers()
        req_handler.wfile.write(data)
    except Exception as exc:
        msg = json.dumps({"error": f"Worker externo no disponible: {exc}"}).encode("utf-8")
        req_handler.send_response(HTTPStatus.BAD_GATEWAY)
        req_handler.send_header("Content-Type", "application/json; charset=utf-8")
        req_handler.send_header("Content-Length", str(len(msg)))
        req_handler.end_headers()
        req_handler.wfile.write(msg)


def make_vercel_handler() -> type[BaseHTTPRequestHandler]:
    """Crea la clase ``handler(BaseHTTPRequestHandler)`` compatible con ``@vercel/python``."""

    class VercelHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def _check_config_token(self) -> str | None:
            token = os.environ.get("CLAUD_GIF_TOKEN", "").strip()
            if not token:
                msg = json.dumps({
                    "error": "CLAUD_GIF_TOKEN no está configurado en las variables de entorno de Vercel."
                }).encode("utf-8")
                self.send_response(HTTPStatus.SERVICE_UNAVAILABLE)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
                return None
            return token

        def _is_authorized(self, token: str) -> bool:
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Bearer ") and hmac.compare_digest(auth[7:].strip(), token):
                return True
            hdr = self.headers.get("X-Auth-Token", "")
            if hdr and hmac.compare_digest(hdr.strip(), token):
                return True
            raw_cookie = self.headers.get("Cookie", "")
            if raw_cookie:
                cookie = SimpleCookie()
                cookie.load(raw_cookie)
                morsel = cookie.get(_COOKIE_NAME)
                if morsel and hmac.compare_digest(morsel.value, token):
                    return True
            return False

        def _handle(self, method: str) -> None:
            token = self._check_config_token()
            if token is None:
                return

            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)

            # Manejo de ?token=... con cookie Secure en HTTPS
            if method == "GET" and parsed.path == "/" and "token" in qs:
                if hmac.compare_digest(qs["token"][0], token):
                    secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else ""
                    self.send_response(HTTPStatus.FOUND)
                    self.send_header("Location", "/")
                    self.send_header("Set-Cookie", f"{_COOKIE_NAME}={token}; HttpOnly; SameSite=Lax; Path=/{secure}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

            worker_url = os.environ.get("CLAUD_GIF_WORKER_URL", "").strip()
            worker_token = os.environ.get("CLAUD_GIF_WORKER_TOKEN", "").strip()

            # Si hay worker externo y la petición está autenticada (y es /api/*), proxiar al worker
            if worker_url and parsed.path.startswith("/api/") and parsed.path != "/api/events":
                if not self._is_authorized(token):
                    msg = json.dumps({"error": "No autorizado"}).encode("utf-8")
                    self.send_response(HTTPStatus.UNAUTHORIZED)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(msg)))
                    self.end_headers()
                    self.wfile.write(msg)
                    return
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if 0 < length <= 1_048_576 else b""
                _proxy_to_worker(self, worker_url, worker_token, method, self.path, body)
                return

            # Modo demo / interfaz estática local delegada al handler estándar
            state = _get_demo_state(token)
            local_cls = _make_handler(state)
            # Delegar invocando el método correspondiente sobre una instancia ligera
            self.__class__ = type("_BoundVercelLocalHandler", (local_cls,), {})
            getattr(self, f"do_{method}")()

        def do_GET(self) -> None:  # noqa: N802
            self._handle("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._handle("POST")

        def do_DELETE(self) -> None:  # noqa: N802
            self._handle("DELETE")

    return VercelHandler
