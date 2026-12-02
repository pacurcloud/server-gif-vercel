"""Punto de entrada de claud-gif: Panel Web seguro (por defecto) o consola (--headless)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
from logging.handlers import RotatingFileHandler
from typing import Sequence

from botstickers.bot.service import BotService, default_backend_factory
from botstickers.config import Paths
from botstickers.errors import BotError
from botstickers.events import EventHub, Status
from botstickers.media.fast_core import HAS_RUST_CORE


def _configure_logging(paths: Paths, level_name: str) -> None:
    paths.ensure()
    level = getattr(logging, level_name.upper(), logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")

    root = logging.getLogger("botstickers")
    root.setLevel(level)
    if not root.handlers:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)

        file_handler = RotatingFileHandler(
            paths.logs_dir / "claud-gif.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)


def print_qr_terminal(qr_data: str) -> None:
    """Imprime el QR en terminal usando 'segno' si está disponible, o texto plano."""
    print("\nEscanea este QR en WhatsApp → Dispositivos vinculados:\n")
    try:
        import segno  # type: ignore

        segno.make(qr_data, error="L").terminal(compact=True)
    except ImportError:
        print("[QR] Instala 'segno' para verlo dibujado en terminal:")
        print(qr_data)
    print()


def print_pairing_code_terminal(code: str) -> None:
    """Muestra el código de vinculación en consola sin guardarlo en el archivo de log."""
    print("\n============================================")
    print(f"Código de vinculación: {code}")
    print("Ingrésalo en WhatsApp → Dispositivos vinculados → Vincular con número")
    print("============================================\n")


async def run_headless(service: BotService, *, demo: bool, pairing_number: str = "") -> int:
    """Ejecuta claud-gif en consola conectado a EventHub y cierra limpio con Ctrl+C / SIGTERM."""
    log = logging.getLogger("botstickers.cli")
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):
            signal.signal(sig, lambda *_args: loop.call_soon_threadsafe(stop_event.set))

    service.hub.subscribe("status", lambda st: log.info("Estado: %s", Status.LABELS.get(st, st)))
    service.hub.subscribe("qr", print_qr_terminal)
    service.hub.subscribe("pairing_code", print_pairing_code_terminal)

    log.info("Iniciando claud-gif en --headless (demo=%s, rust_core=%s)", demo, HAS_RUST_CORE)
    try:
        service.start(pairing_number=pairing_number)
    except BotError as exc:
        log.error("%s", exc.user_message)
        return 1

    log.info("Bot en ejecución en consola. Presiona Ctrl+C para detener.")
    try:
        await stop_event.wait()
    finally:
        log.info("Cerrando BotService limpiamente…")
        service.stop()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="claud-gif", description="Bot de WhatsApp para stickers y #m-ga (Web + Headless).")
    parser.add_argument("--headless", action="store_true", help="Ejecuta en consola sin panel web.")
    parser.add_argument("--pairing-number", default="", help="Número con código de país para vincular con código (modo --headless).")
    parser.add_argument("--demo", action="store_true", help="Usa FakeBackend simulado (sin WhatsApp).")
    parser.add_argument("--host", default="127.0.0.1", help="Host del panel web (por defecto: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8443, help="Puerto del panel web HTTPS (por defecto: 8443).")
    parser.add_argument("--no-https", action="store_true", help="Desactiva HTTPS local (solo recomendado detrás de proxy).")
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Nivel de registro (por defecto: INFO).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    paths = Paths()
    _configure_logging(paths, args.log_level)

    if args.demo:
        from botstickers.bot.fake_backend import FakeBackend

        def factory(hub: EventHub, _paths: Paths) -> FakeBackend:
            return FakeBackend(hub, connect_delay=2.0)
    else:
        factory = default_backend_factory

    service = BotService(paths=paths, backend_factory=factory)

    if args.headless:
        try:
            return asyncio.run(run_headless(service, demo=args.demo, pairing_number=args.pairing_number))
        except KeyboardInterrupt:
            logging.getLogger("botstickers.cli").info("Interrumpido por el usuario.")
            service.stop()
            return 0

    from botstickers.web import run_web

    use_https = not args.no_https
    logging.getLogger("botstickers.cli").info(
        "Iniciando panel web %s en %s:%d (demo=%s)",
        "HTTPS" if use_https else "HTTP",
        args.host,
        args.port,
        args.demo,
    )
    return run_web(service, host=args.host, port=args.port, demo=args.demo, use_https=use_https)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
