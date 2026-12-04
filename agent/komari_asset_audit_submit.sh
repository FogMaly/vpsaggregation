#!/usr/bin/env bash
set -euo pipefail

CONTROL_URL="${VPSAGG_CONTROL_URL:-}"
NODE_ID="${VPSAGG_NODE_ID:-}"
NODE_TOKEN="${VPSAGG_NODE_TOKEN:-}"
SOURCE="${VPSAGG_AUDIT_SOURCE:-komari-agent}"

if [ -z "$CONTROL_URL" ] || [ -z "$NODE_ID" ] || [ -z "$NODE_TOKEN" ]; then
  echo "Usage: VPSAGG_CONTROL_URL=https://n.fogidc.com/api VPSAGG_NODE_ID=<node_id> VPSAGG_NODE_TOKEN=<token> $0" >&2
  exit 2
fi

python3 - <<'PY' "$CONTROL_URL" "$NODE_ID" "$NODE_TOKEN" "$SOURCE"
import json
import ipaddress
import platform
import socket
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

control_url, node_id, node_token, source = sys.argv[1:5]

MAX_RESPONSE_BYTES = 1024 * 1024


class RequestSecurityError(RuntimeError):
    """Raised when the audit endpoint violates the transport policy."""


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    # The request carries a node credential, so a redirect must fail closed.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _is_loopback_host(hostname):
    normalized = hostname.rstrip(".").lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def validate_control_url(value):
    """Return a normalized endpoint only if it is safe for a node token."""
    if not value or value != value.strip() or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise RequestSecurityError("control URL contains invalid whitespace or control characters")
    try:
        parsed = urllib.parse.urlsplit(value)
        # A delimiter with an empty value is still a query/fragment and is not
        # allowed because endpoint construction must remain path-only.
        if "?" in value or "#" in value or parsed.query or parsed.fragment:
            raise RequestSecurityError("control URL must not contain a query or fragment")
        if parsed.scheme.lower() not in {"https", "http"}:
            raise RequestSecurityError("control URL must use https (or loopback http)")
        if parsed.username is not None or parsed.password is not None:
            raise RequestSecurityError("control URL must not contain credentials")
        hostname = parsed.hostname
        if not hostname:
            raise RequestSecurityError("control URL must contain a hostname")
        # Force validation of malformed ports (urllib exposes this lazily).
        parsed.port
    except (ValueError, UnicodeError) as exc:
        raise RequestSecurityError("control URL is malformed") from exc
    if parsed.scheme.lower() == "http" and not _is_loopback_host(hostname):
        raise RequestSecurityError("non-loopback http control URL is not allowed")
    return value.rstrip("/")


def read_bounded(response, limit=MAX_RESPONSE_BYTES):
    headers = getattr(response, "headers", None)
    if headers is not None:
        raw_length = headers.get("Content-Length")
        if raw_length:
            try:
                if int(raw_length) > limit:
                    raise RequestSecurityError("control plane response is too large")
            except ValueError:
                # An invalid length is not trusted; the bounded read below is
                # still safe for chunked or otherwise streaming responses.
                pass
    data = response.read(limit + 1)
    if len(data) > limit:
        raise RequestSecurityError("control plane response is too large")
    return data


def _safe_message(message):
    # Do not let a server response or an exception accidentally print the
    # credential supplied on the command line.
    return str(message).replace(node_token, "***REDACTED***")


try:
    control_url = validate_control_url(control_url)
except RequestSecurityError as exc:
    print(f"refusing control URL: {_safe_message(exc)}", file=sys.stderr)
    raise SystemExit(2)
if any(ord(char) < 0x20 or ord(char) == 0x7F for char in node_token):
    print("refusing node token containing HTTP control characters", file=sys.stderr)
    raise SystemExit(2)

def run(cmd, timeout=8):
    try:
        p = subprocess.run(cmd, shell=True, text=True, capture_output=True, timeout=timeout)
        return {"exit_code": p.returncode, "stdout": p.stdout[-8000:], "stderr": p.stderr[-4000:]}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}

def redact(value):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(part in lowered for part in ("password", "passwd", "token", "secret", "key", "cookie", "authorization")):
                out[str(key)] = "***REDACTED***"
            else:
                out[str(key)] = redact(item)
        return out
    if isinstance(value, list):
        return [redact(item) for item in value[:500]]
    if isinstance(value, str):
        return value[:12000]
    return value

payload = {
    "source": source,
    "reported_at": datetime.now(timezone.utc).isoformat(),
    "summary": {
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "python": platform.python_version(),
    },
    "ports": run("ss -lntup 2>/dev/null | sed -n '1,220p'"),
    "services": run("systemctl --type=service --state=running --no-pager 2>/dev/null | sed -n '1,220p'"),
    "projects": run("for d in /opt /srv /var/www /home/web; do [ -d \"$d\" ] && find \"$d\" -maxdepth 2 -mindepth 1 -type d 2>/dev/null; done | sort | sed -n '1,260p'"),
    "domains": run("for d in /etc/nginx /home/web/conf.d /etc/caddy /etc/traefik; do [ -d \"$d\" ] && find \"$d\" -maxdepth 2 -type f 2>/dev/null; done | sort | sed -n '1,180p'"),
    "logs": {
        "recent_warnings": run("journalctl -p warning..alert --since '24 hours ago' --no-pager 2>/dev/null | tail -220", timeout=12),
    },
    "raw": {
        "ip_addr": run("ip -brief addr 2>/dev/null"),
        "routes": run("ip route 2>/dev/null"),
        "docker": run("command -v docker >/dev/null 2>&1 && docker ps --format 'table {{.Names}}\\t{{.Image}}\\t{{.Ports}}\\t{{.Status}}' || true"),
        "tailscale": run("command -v tailscale >/dev/null 2>&1 && tailscale status --json || true"),
        "disk": run("df -hT && du -sh /opt/* 2>/dev/null | sort -h | tail -50", timeout=12),
    },
    "risks": [],
}

body = json.dumps(redact(payload), ensure_ascii=False).encode("utf-8")
quoted_node_id = urllib.parse.quote(node_id, safe="")
url = control_url + f"/komari/nodes/{quoted_node_id}/asset-audit"
req = urllib.request.Request(
    url,
    data=body,
    method="POST",
    headers={
        "Content-Type": "application/json",
        "X-Node-Token": node_token,
        "User-Agent": "vpsagg-komari-asset-audit/1",
    },
)
ssl_context = ssl.create_default_context()
# Do not inherit HTTP(S)_PROXY from a host environment. A node token must only
# reach the explicitly configured control endpoint.
opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    NoRedirectHandler(),
    urllib.request.HTTPSHandler(context=ssl_context),
)
try:
    with opener.open(req, timeout=30) as resp:
        response_body = read_bounded(resp)
        print(resp.status)
        print(_safe_message(response_body.decode("utf-8", "replace")))
except urllib.error.HTTPError as exc:
    if 300 <= exc.code < 400:
        print("control plane redirect refused; node token was not forwarded", file=sys.stderr)
    else:
        try:
            read_bounded(exc, limit=64 * 1024)
        except Exception:
            pass
        print(f"control plane HTTP {exc.code} rejected the audit: {_safe_message(exc.reason)}", file=sys.stderr)
    raise SystemExit(1)
except (
    RequestSecurityError,
    urllib.error.URLError,
    TimeoutError,
    OSError,
    ValueError,
    UnicodeError,
) as exc:
    print(f"asset audit submission failed: {_safe_message(exc)}", file=sys.stderr)
    raise SystemExit(1)
PY
