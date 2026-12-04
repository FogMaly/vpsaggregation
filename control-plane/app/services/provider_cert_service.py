"""Private-CA X.509 certificate issuance for FogNAS external transport providers.

Security invariants:
- The node generates its own private key locally and submits only a PEM CSR.
- SAN entries are NEVER copied blindly from the untrusted CSR; they are bound
  authoritatively to the node's registered IP address in the control plane
  (plus optional admin-approved DNS names on admin-only routes).
- The CA private key is never exposed over any API endpoint.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import ipaddress
from pathlib import Path
import re
from typing import Iterable, Optional

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_DNS_LABEL_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
_NODE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
MAX_CSR_BYTES = 16 * 1024


class ProviderCertificateError(RuntimeError):
    """Structured error raised when provider CSR signing fails."""

    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class IssuedProviderCertificate:
    node_id: str
    certificate_pem: str
    ca_certificate_pem: str
    san_ips: tuple[str, ...]
    san_dns: tuple[str, ...]
    serial_hex: str
    not_before: datetime
    not_after: datetime


def load_ca_certificate_pem(ca_cert_path: str | Path) -> str:
    """Read and validate the configured Provider CA public certificate PEM."""
    raw_path = str(ca_cert_path or "").strip()
    if not raw_path:
        raise ProviderCertificateError(
            "provider_ca_unconfigured",
            "CP_TRANSFER_PROVIDER_CA_FILE is not configured on the control plane",
            status_code=503,
        )
    path = Path(raw_path)
    if not path.is_file():
        raise ProviderCertificateError(
            "provider_ca_missing",
            "Configured Provider CA certificate file does not exist",
            status_code=503,
        )
    data = path.read_bytes()
    try:
        cert = x509.load_pem_x509_certificate(data)
    except Exception as exc:
        raise ProviderCertificateError(
            "provider_ca_invalid",
            "Configured Provider CA file is not a valid PEM X.509 certificate",
            status_code=503,
        ) from exc
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


def _validate_public_key(public_key) -> None:
    if isinstance(public_key, rsa.RSAPublicKey):
        if public_key.key_size < 2048:
            raise ProviderCertificateError(
                "csr_weak_key",
                "RSA CSR key size must be at least 2048 bits",
                status_code=422,
            )
        return
    if isinstance(public_key, ec.EllipticCurvePublicKey):
        if public_key.curve.name not in {"secp256r1", "secp384r1"}:
            raise ProviderCertificateError(
                "csr_unsupported_curve",
                "ECDSA CSR must use P-256 (secp256r1) or P-384 (secp384r1)",
                status_code=422,
            )
        return
    if isinstance(public_key, ed25519.Ed25519PublicKey):
        return
    raise ProviderCertificateError(
        "csr_unsupported_key",
        "Unsupported CSR public key algorithm; use ECDSA P-256, Ed25519, or RSA >= 2048",
        status_code=422,
    )


def _normalize_san_entries(
    *,
    registered_ip: str,
    extra_dns_names: Iterable[str] = (),
    allow_non_global_ip: bool = False,
) -> tuple[list[ipaddress.IPv4Address | ipaddress.IPv6Address], list[str]]:
    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    dns_names: list[str] = []
    raw_host = str(registered_ip or "").strip().strip("[]")
    if raw_host:
        try:
            parsed_ip = ipaddress.ip_address(raw_host)
        except ValueError:
            lowered = raw_host.rstrip(".").lower()
            if not _DNS_LABEL_RE.fullmatch(lowered):
                raise ProviderCertificateError(
                    "node_address_invalid",
                    "Node registered ip_address is neither a valid IP nor FQDN",
                    status_code=409,
                )
            dns_names.append(lowered)
        else:
            if parsed_ip.is_unspecified or parsed_ip.is_multicast or parsed_ip.is_link_local:
                raise ProviderCertificateError(
                    "node_ip_forbidden",
                    "Cannot issue a Provider TLS certificate for an unspecified, multicast, or link-local IP",
                    status_code=409,
                )
            if not allow_non_global_ip and (parsed_ip.is_loopback or parsed_ip.is_private):
                raise ProviderCertificateError(
                    "node_ip_non_public",
                    "Public-IP Provider certificates require a globally routable IP address",
                    status_code=409,
                )
            ips.append(parsed_ip)

    seen_dns = set(dns_names)
    for raw_dns in extra_dns_names:
        candidate = str(raw_dns or "").strip().rstrip(".").lower()
        if not candidate:
            continue
        if not _DNS_LABEL_RE.fullmatch(candidate):
            raise ProviderCertificateError(
                "invalid_dns_name",
                f"Invalid DNS SAN hostname: {candidate!r}",
                status_code=422,
            )
        if candidate not in seen_dns:
            seen_dns.add(candidate)
            dns_names.append(candidate)

    if not ips and not dns_names:
        raise ProviderCertificateError(
            "san_required",
            "Node has no registered public IP or approved DNS hostname for certificate SAN",
            status_code=409,
        )
    return ips, dns_names


def sign_provider_csr(
    csr_pem: str,
    *,
    node_id: str,
    registered_ip: str,
    ca_cert_path: str | Path,
    ca_key_path: str | Path,
    extra_dns_names: Iterable[str] = (),
    validity_days: int = 365,
    allow_non_global_ip: bool = False,
    now: Optional[datetime] = None,
) -> IssuedProviderCertificate:
    """Validate a node's PEM CSR and sign a ServerAuth certificate under the FogNAS Provider CA."""
    clean_node_id = str(node_id or "").strip()
    if not _NODE_ID_RE.fullmatch(clean_node_id):
        raise ProviderCertificateError("invalid_node_id", "Invalid node_id format", status_code=422)

    raw_csr = str(csr_pem or "").strip()
    if not raw_csr or len(raw_csr.encode("utf-8")) > MAX_CSR_BYTES:
        raise ProviderCertificateError("invalid_csr", "CSR PEM is missing or oversized", status_code=422)

    ca_pem = load_ca_certificate_pem(ca_cert_path)
    raw_key_path = str(ca_key_path or "").strip()
    if not raw_key_path or not Path(raw_key_path).is_file():
        raise ProviderCertificateError(
            "provider_ca_key_unconfigured",
            "Online CA signing is disabled (CP_TRANSFER_PROVIDER_CA_KEY_FILE not configured); "
            "issue the certificate offline with control-plane/scripts/issue_provider_cert.py",
            status_code=503,
        )

    try:
        csr = x509.load_pem_x509_csr(raw_csr.encode("utf-8"))
    except Exception as exc:
        raise ProviderCertificateError("invalid_csr", "Failed to parse PEM CSR", status_code=422) from exc

    if not csr.is_signature_valid:
        raise ProviderCertificateError("invalid_csr_signature", "CSR signature is invalid", status_code=422)

    public_key = csr.public_key()
    _validate_public_key(public_key)

    san_ips, san_dns = _normalize_san_entries(
        registered_ip=registered_ip,
        extra_dns_names=extra_dns_names,
        allow_non_global_ip=allow_non_global_ip,
    )

    ca_cert = x509.load_pem_x509_certificate(ca_pem.encode("ascii"))
    try:
        ca_key = serialization.load_pem_private_key(Path(raw_key_path).read_bytes(), password=None)
    except Exception as exc:
        raise ProviderCertificateError(
            "provider_ca_key_invalid",
            "Unable to load configured Provider CA private key",
            status_code=503,
        ) from exc

    utc_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    bounded_days = max(7, min(int(validity_days), 825))
    not_before = utc_now - timedelta(minutes=5)
    not_after = utc_now + timedelta(days=bounded_days)

    san_entries: list[x509.GeneralName] = [x509.IPAddress(ip) for ip in san_ips] + [
        x509.DNSName(dns) for dns in san_dns
    ]

    key_encipherment = isinstance(public_key, rsa.RSAPublicKey)
    builder = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name(
                [
                    x509.NameAttribute(NameOID.ORGANIZATION_NAME, "FogNAS"),
                    x509.NameAttribute(NameOID.COMMON_NAME, clean_node_id),
                ]
            )
        )
        .issuer_name(ca_cert.subject)
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=key_encipherment,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_cert.public_key()),
            critical=False,
        )
    )

    sign_hash = None if isinstance(ca_key, ed25519.Ed25519PrivateKey) else hashes.SHA256()
    signed = builder.sign(private_key=ca_key, algorithm=sign_hash)
    cert_pem = signed.public_bytes(serialization.Encoding.PEM).decode("ascii")

    return IssuedProviderCertificate(
        node_id=clean_node_id,
        certificate_pem=cert_pem,
        ca_certificate_pem=ca_pem,
        san_ips=tuple(str(ip) for ip in san_ips),
        san_dns=tuple(san_dns),
        serial_hex=format(signed.serial_number, "x"),
        not_before=not_before,
        not_after=not_after,
    )
