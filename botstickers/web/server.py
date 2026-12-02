"""Servidor web local seguro sobre HTTPS para claud-gif (autenticación local + control por pestaña)."""

from __future__ import annotations

import dataclasses
import json
import logging
import mimetypes
import os
import queue
import ssl
import threading
import time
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
from .auth import LocalAuthStore, SessionManager
from .certs import ensure_local_certs

log = logging.getLogger("botstickers.web")

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_COOKIE_NAME = "claud_gif_session"
HEARTBEAT_TIMEOUT_S = 6.0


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
    """Estado compartido thread-safe entre BotService/EventHub y la interfaz web."""

    def __init__(
        self,
        service: BotService,
        *,
        demo: bool = False,
        serverless: bool | None = None,
        heartbeat_timeout: float = HEARTBEAT_TIMEOUT_S,
        tab_control: bool = True,
    ):
        self.service = service
        self.demo = demo
        self.serverless = (os.environ.get("CLAUD_GIF_SERVERLESS") == "1") if serverless is None else serverless
        self.auth = LocalAuthStore(service.paths.auth_file)
        self.sessions = SessionManager()
        self.heartbeat_timeout = heartbeat_timeout
        self.tab_control = tab_control

        self._lock = threading.Lock()
        self._status = Status.DISCONNECTED
        self._qr_text = ""
        self._qr_svg = ""
        self._pairing_code = ""
        self._logs: deque[str] = deque(maxlen=300)
        self._activities: deque[dict[str, Any]] = deque(maxlen=30)
        self._queue_info: dict[str, int] = {"active": 0, "waiting": 0}
        self._clients: list[queue.Queue[dict[str, Any]]] = []
        self._last_heartbeat = time.monotonic()

        service.hub.subscribe("status", self._on_status)
        service.hub.subscribe("qr", self._on_qr)
        service.hub.subscribe("pairing_code", self._on_pairing_code)
        service.hub.subscribe("file", self._on_file)
        service.hub.subscribe("activity", self._on_activity)

    def snapshot(self, *, include_logs: bool = True) -> dict[str, Any]:
        with self._lock:
            data: dict[str, Any] = {
                "status": self._status,
                "status_label": Status.LABELS.get(self._status, self._status),
                "demo": self.demo,
                "serverless": self.serverless,
                "running": self.service.running,
                "paused": self.service.paused,
                "qr_text": self._qr_text,
                "qr_svg": self._qr_svg,
                "pairing_code": self._pairing_code,
                "queue": dict(self._queue_info),
                "activities": list(self._activities),
            }
            if include_logs:
                data["logs"] = list(self._logs)
            return data

    def record_heartbeat(self, active: bool) -> None:
        if not self.tab_control:
            return
        changed = False
        with self._lock:
            if active:
                self._last_heartbeat = time.monotonic()
                if self.service.paused:
                    self.service.set_paused(False)
                    changed = True
            else:
                if not self.service.paused:
                    self.service.set_paused(True)
                    changed = True
        if changed:
            log.info("Bot %s por estado de la pestaña.", "reanudado" if active else "pausado")
            self._broadcast({"type": "state", "data": self.snapshot(include_logs=False)})

    def check_heartbeat_timeout(self) -> None:
        if not self.tab_control:
            return
        changed = False
        with self._lock:
            if not self.service.paused and (time.monotonic() - self._last_heartbeat > self.heartbeat_timeout):
                self.service.set_paused(True)
                changed = True
        if changed:
            log.info("Bot pausado automáticamente (pestaña inactiva o cerrada).")
            self._broadcast({"type": "state", "data": self.snapshot(include_logs=False)})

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

    def _on_activity(self, info: Any) -> None:
        if not isinstance(info, dict):
            return
        entry = {
            "time": time.strftime("%H:%M:%S"),
            "command": info.get("command", ""),
            "where": info.get("where", ""),
            "sender": info.get("sender", "?"),
            "state": info.get("state", ""),
        }
        with self._lock:
            self._activities.appendleft(entry)
            self._queue_info = {
                "active": int(info.get("active", 0)),
                "waiting": int(info.get("waiting", 0)),
            }
        self._broadcast({"type": "state", "data": self.snapshot(include_logs=False)})


def _make_handler(state: WebState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def _session_token(self) -> str:
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                return auth[7:].strip()
            hdr = self.headers.get("X-Auth-Token", "")
            if hdr:
                return hdr.strip()
            raw_cookie = self.headers.get("Cookie", "")
            if raw_cookie:
                cookie = SimpleCookie()
                cookie.load(raw_cookie)
                morsel = cookie.get(_COOKIE_NAME)
                if morsel:
                    return morsel.value
            return ""

        def _is_authorized(self) -> bool:
            return state.sessions.is_valid(self._session_token())

        def _cookie_header(self, token: str, *, max_age: int | None = None) -> str:
            age = f"; Max-Age={max_age}" if max_age is not None else ""
            return f"{_COOKIE_NAME}={token}; HttpOnly; Secure; SameSite=Strict; Path=/{age}"

        def _send_json(self, code: int, payload: Any, extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, code: int, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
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

            if parsed.path == "/":
                html = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
                self._send_html(HTTPStatus.OK, html)
                return

            if parsed.path == "/api/auth/status":
                self._send_json(HTTPStatus.OK, {
                    "configured": state.auth.is_configured(),
                    "authenticated": self._is_authorized(),
                })
                return

            if not self._is_authorized():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "No autorizado"})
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
            parsed = urlparse(self.path)

            if parsed.path == "/api/auth/setup":
                body = self._read_json_body()
                try:
                    state.auth.setup_password(str(body.get("password") or ""))
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                session = state.sessions.create()
                state.record_heartbeat(True)
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True},
                    extra_headers={"Set-Cookie": self._cookie_header(session)},
                )
                return

            if parsed.path == "/api/auth/login":
                if not state.auth.is_configured():
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Primero crea una contraseña maestra."})
                    return
                body = self._read_json_body()
                if not state.auth.verify_password(str(body.get("password") or "")):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Contraseña incorrecta."})
                    return
                session = state.sessions.create()
                state.record_heartbeat(True)
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True},
                    extra_headers={"Set-Cookie": self._cookie_header(session)},
                )
                return

            if parsed.path == "/api/auth/logout":
                state.sessions.revoke(self._session_token())
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True},
                    extra_headers={"Set-Cookie": self._cookie_header("", max_age=0)},
                )
                return

            if not self._is_authorized():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "No autorizado"})
                return

            if parsed.path == "/api/heartbeat":
                try:
                    body = self._read_json_body()
                except Exception:
                    body = {}
                active = bool(body.get("active", True))
                state.record_heartbeat(active)
                self._send_json(HTTPStatus.OK, {"ok": True, "paused": state.service.paused})
                return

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
                    state.record_heartbeat(True)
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
    """Contenedor del servidor HTTPS local + watchdog de pestaña activa."""

    def __init__(
        self,
        service: BotService,
        *,
        host: str = "127.0.0.1",
        port: int = 8443,
        demo: bool = False,
        use_https: bool = True,
        heartbeat_timeout: float = HEARTBEAT_TIMEOUT_S,
    ):
        self.state = WebState(service, demo=demo, heartbeat_timeout=heartbeat_timeout)
        self.httpd = ThreadingHTTPServer((host, port), _make_handler(self.state))
        self.httpd.daemon_threads = True
        self.use_https = use_https
        if use_https:
            cert_path, key_path = ensure_local_certs(service.paths.certs_dir)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
            self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)

        self.host = host
        self.port = self.httpd.server_address[1]
        self._stop_watchdog = threading.Event()
        self._watchdog = threading.Thread(target=self._run_watchdog, name="tab-watchdog", daemon=True)
        self._watchdog.start()

        self._log_handler = _WebLogHandler(self.state)
        self._logger = logging.getLogger("botstickers")
        if self._logger.level == logging.NOTSET:
            self._logger.setLevel(logging.INFO)
        self._logger.addHandler(self._log_handler)

    def _run_watchdog(self) -> None:
        while not self._stop_watchdog.wait(1.0):
            self.state.check_heartbeat_timeout()

    def serve_forever(self) -> None:
        self.httpd.serve_forever()

    def close(self) -> None:
        self._stop_watchdog.set()
        self._logger.removeHandler(self._log_handler)
        self.httpd.shutdown()
        self.httpd.server_close()
        if self.state.service.running:
            self.state.service.stop()


def run_web(
    service: BotService,
    *,
    host: str = "127.0.0.1",
    port: int = 8443,
    demo: bool = False,
    use_https: bool = True,
) -> int:
    server = WebPanelServer(service, host=host, port=port, demo=demo, use_https=use_https)
    scheme = "https" if use_https else "http"
    print(f"\nPanel web seguro de claud-gif en: {scheme}://{host}:{server.port}/")
    if use_https:
        print("Nota: al ser un certificado local autofirmado, acepta el aviso del navegador la primera vez.\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("Cerrando panel web por interrupción del usuario…")
    finally:
        server.close()
    return 0
