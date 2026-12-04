"""Run Playwright against a disposable, TLS-enabled real application."""

from __future__ import annotations

import ipaddress
import os
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import urlopen

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


ROOT = Path(__file__).resolve().parents[4]
CONTROL = ROOT / "control-plane"
OUTPUT = ROOT / "frontend" / "test-results" / "browser-live"


def certificate(directory: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    key_path.chmod(0o600)
    return cert_path, key_path


def main() -> int:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vpsagg-browser-test-") as directory:
        temporary = Path(directory)
        cert, key = certificate(temporary)
        # Do not inherit CP_* credentials or deployment targets from the host.
        env = {name: os.environ[name] for name in ("PATH", "HOME", "LANG", "PLAYWRIGHT_BROWSERS_PATH") if name in os.environ}
        env.update({
            "VPSAGG_BROWSER_E2E": "1",
            "VPSAGG_DISABLE_ENV_FILES": "1",
            "CP_ENVIRONMENT": "test",
            "CP_DB_URL": f"sqlite+aiosqlite:///{temporary / 'browser_test.db'}",
            "CP_DB_AUTO_CREATE_SCHEMA": "true",
            "CP_API_API_KEYS": secrets.token_urlsafe(32),
            "CP_API_SECRET_KEY": secrets.token_urlsafe(48),
            "CP_REDIS_URL": "",
            "CP_PRIVILEGED_ACCESS_MODE": "single_owner",
            "CP_PRIVILEGED_ACCESS_OWNER_USERNAME": "browser-owner",
            "CP_SECURITY_AUDIT_ENABLED": "true",
            "CP_SECURITY_AUDIT_DESTINATIONS": "local",
            "VPSAGG_UI_OUTPUT": str(OUTPUT),
        })
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(128)
            base_url = f"https://127.0.0.1:{listener.getsockname()[1]}"
            env["VPSAGG_UI_BASE_URL"] = base_url
            process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "tests.integration.browser_e2e.server:app",
                 "--fd", str(listener.fileno()), "--ssl-certfile", str(cert),
                 "--ssl-keyfile", str(key), "--no-access-log", "--log-level", "critical"],
                cwd=CONTROL, env=env, pass_fds=(listener.fileno(),),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        try:
            context = ssl.create_default_context(cafile=str(cert))
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError("isolated browser API failed to start")
                try:
                    with urlopen(f"{base_url}/api/auth/status", context=context, timeout=1) as response:
                        if response.status == 200:
                            break
                except (OSError, TimeoutError):
                    time.sleep(0.1)
            else:
                raise RuntimeError("isolated browser API readiness timeout")
            result = subprocess.run(
                ["node", "scripts/test-live-backend.mjs"], cwd=ROOT / "frontend", env=env,
                timeout=150, check=False,
            )
            return result.returncode
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
