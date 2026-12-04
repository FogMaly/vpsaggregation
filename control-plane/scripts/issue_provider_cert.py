#!/usr/bin/env python3
"""Offline FogNAS Private-CA certificate issuer for external transport providers.

Use this tool when the Provider CA private key (`ca.key`) is kept offline rather
than placed on the control-plane host. Supports either signing an existing CSR
or generating a fresh ECDSA P-256 keypair + signed certificate locally.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

CONTROL_PLANE_ROOT = Path(__file__).resolve().parents[1]
if str(CONTROL_PLANE_ROOT) not in sys.path:
    sys.path.insert(0, str(CONTROL_PLANE_ROOT))

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.services.provider_cert_service import sign_provider_csr


def main() -> int:
    parser = argparse.ArgumentParser(description="Issue a FogNAS Provider TLS certificate offline")
    parser.add_argument("--ca-cert", required=True, type=Path, help="Path to FogNAS Provider CA certificate PEM")
    parser.add_argument("--ca-key", required=True, type=Path, help="Path to FogNAS Provider CA private key PEM")
    parser.add_argument("--node-id", required=True, help="Canonical provider node_id")
    parser.add_argument("--ip", default="", help="Registered public IP address for IP SAN")
    parser.add_argument("--dns", action="append", default=[], help="Optional DNS SAN hostname (repeatable)")
    parser.add_argument("--csr", type=Path, default=None, help="Existing CSR PEM to sign (if omitted, generates EC P-256 key)")
    parser.add_argument("--out-cert", required=True, type=Path, help="Output path for signed server.crt")
    parser.add_argument("--out-key", type=Path, default=None, help="Output path for generated server.key (when --csr omitted)")
    parser.add_argument("--days", type=int, default=365, help="Certificate validity in days (7-825)")
    parser.add_argument("--allow-private-ip", action="store_true", help="Allow private/loopback IP SAN for lab use")
    args = parser.parse_args()

    if args.csr is not None:
        csr_pem = args.csr.read_text(encoding="utf-8")
    else:
        if args.out_key is None:
            parser.error("--out-key is required when --csr is not supplied")
        key = ec.generate_private_key(ec.SECP256R1())
        csr = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, args.node_id)]))
            .sign(key, hashes.SHA256())
        )
        csr_pem = csr.public_bytes(serialization.Encoding.PEM).decode("ascii")
        args.out_key.parent.mkdir(parents=True, exist_ok=True)
        args.out_key.write_bytes(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        try:
            args.out_key.chmod(0o600)
        except OSError:
            pass

    issued = sign_provider_csr(
        csr_pem,
        node_id=args.node_id,
        registered_ip=args.ip,
        extra_dns_names=args.dns,
        ca_cert_path=args.ca_cert,
        ca_key_path=args.ca_key,
        validity_days=args.days,
        allow_non_global_ip=args.allow_private_ip,
    )
    args.out_cert.parent.mkdir(parents=True, exist_ok=True)
    args.out_cert.write_text(issued.certificate_pem, encoding="utf-8")
    print(
        f"Issued cert node_id={issued.node_id} serial={issued.serial_hex} "
        f"ips={list(issued.san_ips)} dns={list(issued.san_dns)} "
        f"not_after={issued.not_after.isoformat()}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
