"""Pruebas unitarias para el adaptador serverless de Vercel (api/index.py)."""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

import api.index as vercel_index
from tests.test_web_and_cli import _DummySocket


def _call_vercel(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    token: str | None = "vercel-secret",
    extra_headers: list[str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    headers = [f"{method} {path} HTTP/1.1", "Host: claud-gif.vercel.app", "Connection: close"]
    if token is not None:
        headers.append(f"Authorization: Bearer {token}")
    if extra_headers:
        headers.extend(extra_headers)
    payload = b""
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers.append("Content-Type: application/json")
        headers.append(f"Content-Length: {len(payload)}")
    sock = _DummySocket(("\r\n".join(headers) + "\r\n\r\n").encode("utf-8") + payload)
    vercel_index.handler(sock, ("127.0.0.1", 12345), None)  # type: ignore[arg-type]

    head, _, resp_body = sock.raw_response.partition(b"\r\n\r\n")
    lines = head.decode("utf-8", "replace").split("\r\n")
    status_code = int(lines[0].split()[1])
    resp_headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            resp_headers[k.strip()] = v.strip()
    return status_code, resp_headers, resp_body


class TestVercelServerless(unittest.TestCase):
    def test_fails_closed_without_token_env(self) -> None:
        with patch.dict(os.environ, {"CLAUD_GIF_TOKEN": "", "CLAUD_GIF_WORKER_URL": ""}, clear=False):
            code, _hdrs, _body = _call_vercel("GET", "/api/state", token="anything")
            self.assertEqual(code, 503)

    def test_auth_cookie_secure_and_demo_state(self) -> None:
        env = {"CLAUD_GIF_TOKEN": "vercel-secret", "CLAUD_GIF_WORKER_URL": "", "CLAUD_GIF_SERVERLESS": "1"}
        with patch.dict(os.environ, env, clear=False):
            # Sin token -> 401
            code, _hdrs, _body = _call_vercel("GET", "/api/state", token=None)
            self.assertEqual(code, 401)

            # ?token=... con X-Forwarded-Proto: https -> cookie Secure + HttpOnly
            code, hdrs, _body = _call_vercel(
                "GET", "/?token=vercel-secret", token=None, extra_headers=["X-Forwarded-Proto: https"]
            )
            self.assertEqual(code, 302)
            cookie = hdrs.get("Set-Cookie", "")
            self.assertIn("claud_gif_session=vercel-secret", cookie)
            self.assertIn("HttpOnly", cookie)
            self.assertIn("Secure", cookie)

            # /api/state autenticado -> serverless=True, demo=True
            code, _hdrs, body = _call_vercel("GET", "/api/state")
            self.assertEqual(code, 200)
            st = json.loads(body.decode("utf-8"))
            self.assertTrue(st["serverless"])
            self.assertTrue(st["demo"])

            # Path traversal bloqueado
            code, _hdrs, _body = _call_vercel("GET", "/api/files/raw?path=../settings.json")
            self.assertEqual(code, 404)


if __name__ == "__main__":
    unittest.main()
