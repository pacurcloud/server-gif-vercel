"""Generación automática de certificado TLS autofirmado local (localhost / 127.0.0.1)."""

from __future__ import annotations

import datetime
import ipaddress
import os
import shutil
import subprocess
from pathlib import Path


def ensure_local_certs(certs_dir: Path) -> tuple[Path, Path]:
    """Devuelve ``(cert_path, key_path)``, generándolos si no existen."""
    cert_path = certs_dir / "cert.pem"
    key_path = certs_dir / "key.pem"
    if cert_path.is_file() and key_path.is_file():
        return cert_path, key_path

    certs_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(certs_dir, 0o700)

    try:
        _generate_with_cryptography(cert_path, key_path)
    except ImportError:
        _generate_with_openssl(cert_path, key_path)

    if os.name == "posix":
        os.chmod(key_path, 0o600)
    return cert_path, key_path


def _generate_with_cryptography(cert_path: Path, key_path: Path) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    san = x509.SubjectAlternativeName([
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(san, critical=False)
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _generate_with_openssl(cert_path: Path, key_path: Path) -> None:
    openssl = shutil.which("openssl")
    if not openssl:
        raise RuntimeError("Se requiere 'cryptography' u 'openssl' para generar el certificado HTTPS local.")
    cmd = [
        openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(key_path), "-out", str(cert_path), "-days", "365",
        "-subj", "/CN=localhost",
        "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
    ]
    subprocess.run(cmd, check=True, capture_output=True)
