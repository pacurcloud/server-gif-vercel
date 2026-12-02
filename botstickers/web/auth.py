"""Autenticación local con PBKDF2-HMAC-SHA256 + sal aleatoria y sesiones en memoria."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
from pathlib import Path

_ITERATIONS = 200_000
_MIN_PASSWORD_LEN = 4


class LocalAuthStore:
    """Almacena únicamente el hash criptográfico + sal aleatoria en ``auth.json``."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.RLock()

    def is_configured(self) -> bool:
        with self._lock:
            return self._path.is_file()

    def setup_password(self, password: str) -> None:
        pw = str(password or "")
        if len(pw) < _MIN_PASSWORD_LEN:
            raise ValueError(f"La contraseña debe tener al menos {_MIN_PASSWORD_LEN} caracteres.")
        with self._lock:
            if self._path.is_file():
                raise ValueError("La contraseña maestra ya está configurada.")
            salt = os.urandom(16)
            digest = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, _ITERATIONS)
            payload = {
                "algorithm": "pbkdf2_sha256",
                "iterations": _ITERATIONS,
                "salt": salt.hex(),
                "hash": digest.hex(),
            }
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            if os.name == "posix":
                os.chmod(tmp, 0o600)
            os.replace(tmp, self._path)

    def verify_password(self, password: str) -> bool:
        pw = str(password or "")
        if not pw:
            return False
        with self._lock:
            if not self._path.is_file():
                return False
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
                salt = bytes.fromhex(data["salt"])
                expected = bytes.fromhex(data["hash"])
                iterations = int(data.get("iterations") or _ITERATIONS)
            except (OSError, ValueError, KeyError, TypeError):
                return False
        actual = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(actual, expected)


class SessionManager:
    """Tokens de sesión efímeros en memoria (nunca se persisten en disco)."""

    def __init__(self) -> None:
        self._tokens: set[str] = set()
        self._lock = threading.Lock()

    def create(self) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._tokens.add(token)
        return token

    def is_valid(self, token: str) -> bool:
        if not token:
            return False
        with self._lock:
            return any(hmac.compare_digest(t, token) for t in self._tokens)

    def revoke(self, token: str) -> None:
        if not token:
            return
        with self._lock:
            self._tokens.discard(token)
