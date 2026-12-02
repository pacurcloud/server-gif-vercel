"""Servidor web local seguro para claud-gif (Codespaces / localhost)."""

from __future__ import annotations

import dataclasses
import hmac
import json
import logging
import mimetypes
import os
import queue
import secrets
import threading
from collections import deque
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..bot.service import BotService
from ..config import clean_number, valid_phone
from ..errors import BotError
from ..events import Status

log = logging.getLogger("botstickers.web")

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_COOKIE_NAME = "claud_gif_token"

_LOGIN_HTML = """<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>claud-gif — Acceso</title>
<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
form{background:#1e293b;border:1px solid #334155;border-radius:12px;padding:24px;width:340px}
input{width:100%;padding:10px;border-radius:8px;border:1px solid #334155;background:#0f172a;color:#e2e8f0;margin:12px 0;box-sizing:border-box}
button{width:100%;padding:10px;border:none;border-radius:8px;background:#38bdf8;color:#082f49;font-weight:700;cursor:pointer}</style></head>
<body><form method="get" action="/">
<h2 style="margin-top:0">claud-gif</h2>
<p style="color:#94a3b8;font-size:14px">Ingresa el token de acceso mostrado en la consola:</p>
<input type="password" name="token" placeholder="Token de acceso" required autofocus>
<button type="submit">Entrar</button>
</form></body></html>"""


def _qr_svg_data_uri(data: str) -> str:
    if not data:
        return ""
    try:
        import segno

        return segno.make(data, error="L").svg_data_uri(scale=6, border=2)
    except Exception:
        return ""


def _human_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"


class _WebLogHandler(logging.Handler):
    def __init__(self, state: "WebState"):
        super().__init__()
        self._state = state
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._state.push_log(self.format(record))
        except Exception:
            self.handleError(record)


class WebState:
    """Estado compartido thread-safe entre BotService/EventHub y los clientes SSE."""

    def __init__(self, service: BotService, *, demo: bool = False, token: str = "", serverless: bool | None = None):
        self.service = service
        self.demo = demo
        self.token = token or secrets.token_urlsafe(24)
        self.serverless = (os.environ.get("CLAUD_GIF_SERVERLESS") == "1") if serverless is None else serverless
        self._lock = threading.Lock()
        self._status = Status.DISCONNECTED
        self._qr_text = ""
        self._qr_svg = ""
        self._pairing_code = ""
        self._logs: deque[str] = deque(maxlen=300)
        self._clients: list[queue.Queue[dict[str, Any]]] = []

        service.hub.subscribe("status", self._on_status)
        service.hub.subscribe("qr", self._on_qr)
        service.hub.subscribe("pairing_code", self._on_pairing_code)
        service.hub.subscribe("file", self._on_file)

    def snapshot(self, *, include_logs: bool = True) -> dict[str, Any]:
        with self._lock:
            data: dict[str, Any] = {
                "status": self._status,
                "status_label": Status.LABELS.get(self._status, self._status),
                "demo": self.demo,
                "serverless": self.serverless,
                "running": self.service.running,
                "qr_text": self._qr_text,
                "qr_svg": self._qr_svg,
                "pairing_code": self._pairing_code,
            }
            if include_logs:
                data["logs"] = list(self._logs)
            return data

    def subscribe_sse(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=100)
        with self._lock:
            self._clients.append(q)
        return q

    def unsubscribe_sse(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._clients:
                self._clients.remove(q)

    def _broadcast(self, event: dict[str, Any]) -> None:
        with self._lock:
            clients = list(self._clients)
        for q in clients:
            try:
                q.put_nowait(event)
            except queue.Full:
                pass

    def push_log(self, line: str) -> None:
        with self._lock:
            self._logs.append(line)
        self._broadcast({"type": "log", "line": line})

    def _on_status(self, status: str) -> None:
        with self._lock:
            self._status = status
            if status in (Status.CONNECTED, Status.DISCONNECTED, Status.LOGGED_OUT, Status.ERROR, Status.STARTING):
                self._qr_text = ""
                self._qr_svg = ""
                self._pairing_code = ""
        self._broadcast({"type": "state", "data": self.snapshot(include_logs=False)})

    def _on_qr(self, data: str) -> None:
        svg = _qr_svg_data_uri(data)
        with self._lock:
            self._qr_text = data
            self._qr_svg = svg
            self._pairing_code = ""
        self._broadcast({"type": "state", "data": self.snapshot(include_logs=False)})

    def _on_pairing_code(self, code: str) -> None:
        with self._lock:
            self._pairing_code = code
            self._qr_text = ""
            self._qr_svg = ""
        self._broadcast({"type": "state", "data": self.snapshot(include_logs=False)})

    def _on_file(self, path: object) -> None:
        self._broadcast({"type": "file", "path": str(path)})


def _make_handler(state: WebState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # No imprimir peticiones HTTP con query/cookies en stdout.
            pass

        def _is_authorized(self) -> bool:
            token = state.token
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

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, code: int, html: str, extra_headers: dict[str, str] | None = None) -> None:
            body = html.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 1_048_576:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def _resolve_output_file(self, rel: str) -> Path | None:
            if not rel:
                return None
            out_root = state.service.paths.output_dir(state.service.store.get()).resolve()
            candidate = (out_root / rel).resolve()
            if candidate == out_root or out_root not in candidate.parents:
                return None
            return candidate

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)

            # Si viene ?token=... en '/', validar, guardar cookie HttpOnly y redirigir a '/'
            if parsed.path == "/" and "token" in qs:
                provided = qs["token"][0]
                if hmac.compare_digest(provided, state.token):
                    self.send_response(HTTPStatus.FOUND)
                    self.send_header("Location", "/")
                    self.send_header("Set-Cookie", f"{_COOKIE_NAME}={state.token}; HttpOnly; SameSite=Lax; Path=/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._send_html(HTTPStatus.UNAUTHORIZED, _LOGIN_HTML)
                return

            if not self._is_authorized():
                if parsed.path.startswith("/api/"):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "No autorizado"})
                else:
                    self._send_html(HTTPStatus.UNAUTHORIZED, _LOGIN_HTML)
                return

            if parsed.path == "/":
                html = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
                self._send_html(HTTPStatus.OK, html)
                return

            if parsed.path == "/api/state":
                self._send_json(HTTPStatus.OK, state.snapshot(include_logs=True))
                return

            if parsed.path == "/api/events":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                q = state.subscribe_sse()
                try:
                    while True:
                        try:
                            event = q.get(timeout=15)
                            payload = f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")
                        except queue.Empty:
                            payload = b": keepalive\n\n"
                        self.wfile.write(payload)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    state.unsubscribe_sse(q)
                return

            if parsed.path == "/api/files":
                out_dir = state.service.paths.output_dir(state.service.store.get())
                files = []
                if out_dir.is_dir():
                    entries = [p for p in out_dir.rglob("*") if p.is_file()]
                    entries.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                    for p in entries[:200]:
                        rel = p.relative_to(out_dir).as_posix()
                        files.append({
                            "rel": rel,
                            "name": p.name,
                            "ext": p.suffix,
                            "size_label": _human_size(p.stat().st_size),
                        })
                self._send_json(HTTPStatus.OK, {"files": files})
                return

            if parsed.path == "/api/files/raw":
                rel = (qs.get("path") or [""])[0]
                target = self._resolve_output_file(rel)
                if target is None or not target.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Archivo no encontrado"})
                    return
                mime, _ = mimetypes.guess_type(target.name)
                data = target.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime or "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(data)
                return

            if parsed.path == "/api/settings":
                self._send_json(HTTPStatus.OK, dataclasses.asdict(state.service.store.get()))
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Ruta no encontrada"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._is_authorized():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "No autorizado"})
                return
            parsed = urlparse(self.path)

            if parsed.path == "/api/start":
                body = self._read_json_body()
                mode = str(body.get("mode") or "qr")
                phone = ""
                if mode == "code":
                    phone = clean_number(body.get("phone") or "")
                    if not valid_phone(phone):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Ingresa un número válido con código de país (8 a 15 dígitos)."})
                        return
                try:
                    state.service.start(pairing_number=phone)
                except BotError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": exc.user_message})
                    return
                except Exception as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if parsed.path == "/api/stop":
                state.service.stop()
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if parsed.path == "/api/logout":
                state.service.logout()
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if parsed.path == "/api/settings":
                body = self._read_json_body()
                try:
                    updated = state.service.store.update(**body)
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, dataclasses.asdict(updated))
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Ruta no encontrada"})

        def do_DELETE(self) -> None:  # noqa: N802
            if not self._is_authorized():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "No autorizado"})
                return
            parsed = urlparse(self.path)
            if parsed.path == "/api/files/raw":
                qs = parse_qs(parsed.query)
                rel = (qs.get("path") or [""])[0]
                target = self._resolve_output_file(rel)
                if target is None or not target.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Archivo no encontrado"})
                    return
                target.unlink(missing_ok=True)
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Ruta no encontrada"})

    return Handler


class WebPanelServer:
    """Contenedor del servidor HTTP + handler de logs para el panel web."""

    def __init__(self, service: BotService, *, host: str = "127.0.0.1", port: int = 8080, demo: bool = False, token: str = ""):
        self.state = WebState(service, demo=demo, token=token)
        self.httpd = ThreadingHTTPServer((host, port), _make_handler(self.state))
        self.httpd.daemon_threads = True
        self.host = host
        self.port = self.httpd.server_address[1]
        self._log_handler = _WebLogHandler(self.state)
        self._logger = logging.getLogger("botstickers")
        if self._logger.level == logging.NOTSET:
            self._logger.setLevel(logging.INFO)
        self._logger.addHandler(self._log_handler)

    def serve_forever(self) -> None:
        self.httpd.serve_forever()

    def close(self) -> None:
        self._logger.removeHandler(self._log_handler)
        self.httpd.shutdown()
        self.httpd.server_close()
        if self.state.service.running:
            self.state.service.stop()


def run_web(service: BotService, *, host: str = "127.0.0.1", port: int = 8080, demo: bool = False, token: str = "") -> int:
    server = WebPanelServer(service, host=host, port=port, demo=demo, token=token)
    url = f"http://{host}:{server.port}/?token={server.state.token}"
    print(f"\nPanel web de claud-gif listo en: http://{host}:{server.port}/")
    print(f"Token de acceso: {server.state.token}")
    print(f"Acceso directo (local / puerto reenviado): {url}\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("Cerrando panel web por interrupción del usuario…")
    finally:
        server.close()
    return 0
