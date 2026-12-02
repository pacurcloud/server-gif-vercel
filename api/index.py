"""Punto de entrada serverless para Vercel (@vercel/python)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("CLAUD_GIF_SERVERLESS", "1")

from botstickers.web.serverless import make_vercel_handler  # noqa: E402

handler = make_vercel_handler()
