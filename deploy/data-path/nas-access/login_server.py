"""FogNAS NAS web access gate (山水 · 昆仑). Its HTTP listener is reachable only on loopback.

Nginx asks GET /check before proxying DSM and forwards every /_access/ page here with
X-FogNAS-Client-IP set from the real-IP module. The gate owns:
  * password sign-in with a signed, short-lived form token (CSRF) and an Origin check;
  * brute-force defence: per-source failure windows, escalating persistent bans
    (IPv6 is counted per /64), a stricter threshold while many sources fail at once,
    a honeypot field and a bounded number of concurrent password hashes;
  * remembered devices (30 days, listed and revocable) that renew the 8-hour session;
  * SSH openings: a signed-in user can open the SSH port for the current IP for a few
    hours; ssh-allow.json is applied to nftables by fognas-ssh-gate-sync.
State lives in $STATE_DIRECTORY (systemd StateDirectory=) so bans survive restarts.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import html
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
from urllib.parse import parse_qs

LOGIN_PATH = "/_access/login"
PORTAL_PATH = "/_access/"
SSH_PATH = "/_access/ssh/"
DEVICES_PATH = "/_access/devices/"
DEFAULT_ORIGINS = ("https://nas.fogidc.com", "https://nas.fogidc.com:5001")

COOKIE = "__Host-fognas-nas"
FORM_COOKIE = "__Host-fognas-form"
DEVICE_COOKIE = "__Host-fognas-device"
OUT_COOKIE = "__Host-fognas-out"     # signed out on a remembered device: no silent renewal
FORM_SECONDS = 600
SESSION_SECONDS = 8 * 3600
DEVICE_SECONDS = 30 * 86400
MAX_FORM = 4096

FAIL_WINDOW = 15 * 60          # failures counted within this window
FAIL_LIMIT = 5                 # failures from one source before a ban
GUARDED_LIMIT = 2              # ... while a distributed attack is under way
GLOBAL_WINDOW = 10 * 60
GLOBAL_LIMIT = 40              # failures from all sources that switch on guarded mode
BAN_BASE = 15 * 60             # first ban; doubles for each further ban
BAN_MAX = 24 * 3600
STRIKE_DECAY = 7 * 86400       # a source's ban history is forgotten after a clean week
POST_RATE = (10, 60)           # at most 10 sign-in posts per source per minute
MAX_DEVICES = 64
MAX_SSH_OPENINGS = 32
CST = timezone(timedelta(hours=8))

HONEYPOT = "homepage"


def log(event: str, **fields) -> None:
    detail = " ".join(f"{k}={v}" for k, v in fields.items())
    print(f"fognas-login event={event} {detail}".rstrip(), file=sys.stderr, flush=True)


def password_digest(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2)


def source_key(address: str) -> str:
    """Ban unit for a client address: the IPv4 address or the IPv6 /64."""
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError:
        return "unknown"
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def clean_ip(address: str) -> str | None:
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return str(ip)


def safe_next(target: str | None) -> str:
    if not target or len(target) > 2048 or not target.startswith("/") or target.startswith("//"):
        return PORTAL_PATH
    if "\\" in target or any(ord(c) < 0x21 or ord(c) == 0x7F for c in target):
        return PORTAL_PATH
    if target.startswith(LOGIN_PATH) or target.startswith("/_access/logout"):
        return PORTAL_PATH
    return target


def device_label(agent: str) -> str:
    agent = agent or ""
    system = next((name for pattern, name in (
        ("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"),
        ("Mac OS X", "macOS"), ("CrOS", "ChromeOS"), ("Linux", "Linux"),
    ) if pattern in agent), "未知系统")
    browser = next((name for pattern, name in (
        ("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"),
        ("Safari/", "Safari"),
    ) if pattern in agent), "浏览器")
    return f"{system} · {browser}"


def clock(ts: float) -> str:
    return datetime.fromtimestamp(ts, CST).strftime("%m-%d %H:%M")


def span(seconds: float) -> str:
    minutes = max(1, int(seconds + 59) // 60)
    if minutes < 90:
        return f"{minutes} 分钟"
    return f"{minutes // 60} 小时 {minutes % 60} 分钟" if minutes % 60 else f"{minutes // 60} 小时"


class Store:
    """A small JSON document persisted atomically; in memory when there is no directory."""

    def __init__(self, directory: Path | None, name: str):
        self.path = directory / name if directory else None
        self.lock = threading.RLock()
        self.data: dict = {}
        if self.path and self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                self.data = loaded if isinstance(loaded, dict) else {}
            except (OSError, ValueError):
                self.data = {}

    def save(self) -> None:
        if not self.path:
            return
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)


class Guard:
    """Failure windows, escalating bans and the distributed-attack switch."""

    def __init__(self, directory: Path | None, now=time.time):
        self.now = now
        self.bans = Store(directory, "bans.json")
        self.export = directory / "banned-sources.txt" if directory else None
        self.failures: dict[str, deque] = {}
        self.global_failures: deque = deque()
        self.posts: dict[str, deque] = {}
        self.lock = threading.Lock()
        self._prune()

    def _prune(self) -> None:
        t = self.now()
        with self.bans.lock:
            stale = [k for k, v in self.bans.data.items()
                     if v.get("until", 0) < t and v.get("last", 0) < t - STRIKE_DECAY]
            for k in stale:
                del self.bans.data[k]
            if stale:
                self._persist()

    def _persist(self) -> None:
        self.bans.save()
        if self.export:
            t = self.now()
            active = sorted(k for k, v in self.bans.data.items() if v.get("until", 0) > t)
            tmp = self.export.with_suffix(".tmp")
            tmp.write_text("".join(f"{k}\n" for k in active), encoding="ascii")
            os.replace(tmp, self.export)

    def banned_for(self, key: str) -> float:
        with self.bans.lock:
            entry = self.bans.data.get(key)
            return max(0.0, entry["until"] - self.now()) if entry else 0.0

    def guarded(self) -> bool:
        t = self.now()
        with self.lock:
            while self.global_failures and self.global_failures[0] <= t - GLOBAL_WINDOW:
                self.global_failures.popleft()
            return len(self.global_failures) >= GLOBAL_LIMIT

    def limit(self) -> int:
        return GUARDED_LIMIT if self.guarded() else FAIL_LIMIT

    def allow_post(self, key: str) -> bool:
        t = self.now()
        count, window = POST_RATE
        with self.lock:
            q = self.posts.setdefault(key, deque())
            while q and q[0] <= t - window:
                q.popleft()
            if len(q) >= count:
                return False
            q.append(t)
            if len(self.posts) > 8192:
                for k in [k for k, v in self.posts.items() if not v][:4096]:
                    del self.posts[k]
            return True

    def remaining(self, key: str) -> int:
        t = self.now()
        with self.lock:
            q = self.failures.get(key, deque())
            recent = sum(1 for x in q if x > t - FAIL_WINDOW)
        return max(0, self.limit() - recent)

    def fail(self, key: str, weight: int = 1) -> float:
        """Record a failure; returns the ban length if this failure triggered one."""
        t = self.now()
        limit = self.limit()
        with self.lock:
            q = self.failures.setdefault(key, deque())
            while q and q[0] <= t - FAIL_WINDOW:
                q.popleft()
            q.extend([t] * weight)
            self.global_failures.extend([t] * weight)
            tripped = len(q) >= limit
            if tripped:
                q.clear()
            if len(self.failures) > 8192:
                for k in [k for k, v in self.failures.items() if not v][:4096]:
                    del self.failures[k]
        if not tripped:
            return 0.0
        with self.bans.lock:
            entry = self.bans.data.get(key, {})
            strikes = entry.get("strikes", 0) if entry.get("last", 0) > t - STRIKE_DECAY else 0
            length = min(BAN_MAX, BAN_BASE * 2 ** strikes)
            self.bans.data[key] = {"until": t + length, "strikes": strikes + 1, "last": t}
            if len(self.bans.data) > 20000:
                oldest = sorted(self.bans.data, key=lambda k: self.bans.data[k].get("last", 0))[:5000]
                for k in oldest:
                    del self.bans.data[k]
            self._persist()
        log("ban", source=key, minutes=int(length // 60), strikes=strikes + 1, guarded=int(self.guarded()))
        return float(length)

    def succeed(self, key: str) -> None:
        with self.lock:
            self.failures.pop(key, None)


class LoginGate:
    def __init__(self, config: dict, assets: Path, state: Path | None = None, now=time.time):
        self.now = now
        self.username = config["username"].encode()
        self.salt = bytes.fromhex(config["salt"])
        self.password = bytes.fromhex(config["password_hash"])
        self.key = bytes.fromhex(config["session_key"])
        if not self.username or len(self.key) < 32 or len(self.salt) < 16 or len(self.password) != 64:
            raise ValueError("Invalid login gate credentials")
        self.origins = set(config.get("origins") or DEFAULT_ORIGINS)
        self.device_epoch = str(int(config.get("device_epoch", 1)))
        ssh = config.get("ssh") or {}
        self.ssh = ({"host": str(ssh["host"]), "port": int(ssh.get("port", 22)), "user": str(ssh.get("user", ""))}
                    if ssh.get("host") else None)
        self.ssh_hours = max(1, min(int(config.get("ssh_allow_hours", 12)), 72))
        self.layout = (assets / "login.html").read_text(encoding="utf-8")
        self.css = (assets / "login.css").read_bytes()
        self.seal = (assets / "seal.svg").read_bytes()
        poster = assets / "bg.jpg"
        video = assets / "bg.mp4"
        self.bg_poster = poster.read_bytes() if poster.exists() else b""
        self.bg_video = video.read_bytes() if video.exists() else b""
        art = assets / "shanhai.svg"
        self.art = art.read_text(encoding="utf-8").strip() if art.exists() else ""
        self.version = hashlib.sha256(
            self.css + self.seal + self.bg_poster[:4096] + self.bg_video[:4096]
        ).hexdigest()[:10]
        parts = []
        if self.bg_poster:
            parts.append(
                f'<img class="bg-poster" src="/_access/bg.jpg?v={self.version}" alt="" '
                f'decoding="async" fetchpriority="high">'
            )
        if self.bg_video:
            poster_attr = f' poster="/_access/bg.jpg?v={self.version}"' if self.bg_poster else ""
            parts.append(
                f'<video class="bg-video" autoplay muted loop playsinline preload="auto"{poster_attr}>'
                f'<source src="/_access/bg.mp4?v={self.version}" type="video/mp4">'
                f"</video>"
            )
        self.bg_media = "\n    ".join(parts)
        self.hash_slots = threading.BoundedSemaphore(2)
        self.guard = Guard(state, now)
        self.devices = Store(state, "devices.json")
        self.ssh_store = Store(state, "ssh-allow.json")

    # ---- signed tokens: purpose.expires.nonce.signature
    def issue(self, purpose: str, lifetime: int, nonce: str | None = None) -> str:
        value = f"{purpose}.{int(self.now()) + lifetime}.{nonce or secrets.token_hex(16)}"
        return value + "." + hmac.digest(self.key, value.encode("ascii"), "sha256").hex()

    def parse(self, value: str | None, purpose: str, lifetime: int) -> str | None:
        try:
            version, expires, nonce, signature = (value or "").split(".")
            current = int(self.now())
            if version != purpose or not current < int(expires) <= current + lifetime + 60:
                return None
            if not re.fullmatch(r"[0-9a-f]{32}", nonce) or len(signature) != 64:
                return None
            payload = f"{version}.{expires}.{nonce}".encode("ascii")
            if not hmac.compare_digest(hmac.digest(self.key, payload, "sha256").hex(), signature):
                return None
            return nonce
        except (ValueError, TypeError, UnicodeEncodeError):
            return None

    @staticmethod
    def cookie(header: str, name: str) -> str | None:
        try:
            morsel = SimpleCookie(header or "").get(name)
        except CookieError:
            return None
        return morsel.value if morsel else None

    def session(self, header: str) -> str | None:
        return self.parse(self.cookie(header, COOKIE), "1", SESSION_SECONDS)

    def csrf(self, session_nonce: str) -> str:
        return hmac.digest(self.key, f"csrf.{session_nonce}".encode(), "sha256").hex()[:32]

    def cookie_matches(self, header: str, name: str, purpose: str, lifetime: int, submitted=None) -> bool:
        value = self.cookie(header, name)
        if submitted is not None and (value is None or not hmac.compare_digest(value, submitted)):
            return False
        return self.parse(value, purpose, lifetime) is not None

    def verify(self, user: str, password: str) -> bool:
        digest = password_digest(password, self.salt)
        return hmac.compare_digest(self.username, user.encode()) & hmac.compare_digest(self.password, digest)

    # ---- remembered devices
    def device(self, header: str) -> str | None:
        device_id = self.parse(self.cookie(header, DEVICE_COOKIE), "d" + self.device_epoch, DEVICE_SECONDS)
        if not device_id:
            return None
        with self.devices.lock:
            entry = self.devices.data.get(device_id)
            if entry and entry.get("revoked"):
                return None
        return device_id

    def remember(self, agent: str, ip: str) -> tuple[str, str]:
        device_id = secrets.token_hex(16)
        t = self.now()
        with self.devices.lock:
            self.devices.data[device_id] = {"label": device_label(agent), "created": t, "seen": t, "ip": ip}
            self._trim_devices()
            self.devices.save()
        return device_id, self.issue("d" + self.device_epoch, DEVICE_SECONDS, device_id)

    def touch(self, device_id: str, agent: str, ip: str) -> None:
        t = self.now()
        with self.devices.lock:
            entry = self.devices.data.setdefault(device_id, {"label": device_label(agent), "created": t})
            entry.update(seen=t, ip=ip)
            self._trim_devices()
            self.devices.save()

    def _trim_devices(self) -> None:
        t = self.now()
        data = self.devices.data
        for k in [k for k, v in data.items() if v.get("seen", 0) < t - DEVICE_SECONDS]:
            del data[k]
        while len(data) > MAX_DEVICES:
            del data[min(data, key=lambda k: data[k].get("seen", 0))]

    def revoke(self, device_id: str) -> bool:
        with self.devices.lock:
            entry = self.devices.data.get(device_id)
            if not entry or entry.get("revoked"):
                return False
            entry["revoked"] = True
            entry["seen"] = self.now()
            self.devices.save()
        log("device-revoked", device=device_id[:8])
        return True

    def device_list(self) -> list[tuple[str, dict]]:
        with self.devices.lock:
            rows = [(k, dict(v)) for k, v in self.devices.data.items() if not v.get("revoked")]
        return sorted(rows, key=lambda kv: kv[1].get("seen", 0), reverse=True)

    # ---- SSH openings
    def ssh_entries(self) -> list[dict]:
        t = self.now()
        with self.ssh_store.lock:
            entries = [e for e in self.ssh_store.data.get("entries", []) if e.get("until", 0) > t]
        return sorted(entries, key=lambda e: e["until"], reverse=True)

    def _save_ssh(self, entries: list[dict]) -> None:
        self.ssh_store.data = {"entries": entries[:MAX_SSH_OPENINGS], "updated": self.now()}
        self.ssh_store.save()

    def open_ssh(self, ip: str, device_id: str | None) -> float:
        until = self.now() + self.ssh_hours * 3600
        with self.ssh_store.lock:
            entries = [e for e in self.ssh_entries() if e["ip"] != ip]
            entries.insert(0, {"ip": ip, "until": until, "device": (device_id or "")[:8]})
            self._save_ssh(entries)
        log("ssh-open", ip=ip, hours=self.ssh_hours)
        return until

    def close_ssh(self, ip: str) -> None:
        with self.ssh_store.lock:
            self._save_ssh([e for e in self.ssh_entries() if e["ip"] != ip])
        log("ssh-close", ip=ip)

    # ---- rendering
    def render(
        self,
        *,
        title: str,
        heading: str,
        tagline: str,
        body: str,
        page: str,
        stage: str = "",
        head_align: str = "is-centered",
        status_label: str = "双链路受保护",
    ) -> bytes:
        values = {
            "title": title,
            "heading": heading,
            "tagline": tagline,
            "page": page,
            "stage": stage,
            "head_align": head_align,
            "status_label": status_label,
            "version": self.version,
            "bg_media": self.bg_media,
            "art": self.art,
            "body": body,
        }
        return re.sub(r"\{\{ (\w+) \}\}", lambda m: values[m.group(1)], self.layout).encode("utf-8")


E = html.escape

ICON_USER = (
    '<svg class="input-icon" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" aria-hidden="true">'
    '<circle cx="10" cy="6.8" r="3.1"/><path d="M4.2 16.5c.9-2.8 3.2-4.2 5.8-4.2s4.9 1.4 5.8 4.2" stroke-linecap="round"/></svg>'
)
ICON_LOCK = (
    '<svg class="input-icon" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" aria-hidden="true">'
    '<rect x="4.2" y="9" width="11.6" height="8.2" rx="2.2"/><path d="M6.8 9V6.8a3.2 3.2 0 1 1 6.4 0V9" stroke-linecap="round"/></svg>'
)
ICON_DSM = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">'
    '<rect x="3" y="3.5" width="18" height="6.8" rx="2"/><rect x="3" y="13.7" width="18" height="6.8" rx="2"/>'
    '<circle cx="7.2" cy="6.9" r="1.1" fill="currentColor" stroke="none"/>'
    '<circle cx="7.2" cy="17.1" r="1.1" fill="currentColor" stroke="none"/>'
    '<path d="M11.5 6.9h5.5M11.5 17.1h5.5" stroke-linecap="round"/></svg>'
)
ICON_SSH = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">'
    '<rect x="3" y="4" width="18" height="16" rx="2.5"/>'
    '<path d="M7.5 9.5l3 2.5-3 2.5M12.5 14.5h4" stroke-linecap="round" stroke-linejoin="round"/></svg>'
)
ICON_DEVICES = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">'
    '<path d="M12 3L5 6v5.2c0 4.6 3 8.5 7 9.8 4-1.3 7-5.2 7-9.8V6l-7-3Z" stroke-linejoin="round"/>'
    '<path d="M9.2 12.1l2 2 3.8-4" stroke-linecap="round" stroke-linejoin="round"/></svg>'
)
ICON_BAN = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">'
    '<rect x="5" y="11" width="14" height="10" rx="2.5"/>'
    '<path d="M8 11V8a4 4 0 1 1 8 0v3M12 15v2.5" stroke-linecap="round"/></svg>'
)


def make_server(address, gate: LoginGate):
    class Handler(BaseHTTPRequestHandler):
        server_version = "fognas-gate"
        sys_version = ""

        def log_message(self, format, *args):
            return

        # ---- plumbing
        def client_ip(self) -> str:
            return clean_ip(self.headers.get("X-FogNAS-Client-IP", "")) or "unknown"

        def reply(self, status, body=b"", content_type="text/plain; charset=utf-8", headers=(), cache=False):
            self.send_response(status)
            self.send_header("Cache-Control", "public, max-age=86400, immutable" if cache else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'self'; img-src 'self'; media-src 'self'; "
                "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
            )
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            if body and self.command != "HEAD":
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def serve_media(self, data: bytes, content_type: str):
            total = len(data)
            if not total:
                self.reply(404)
                return
            range_header = (self.headers.get("Range") or "").strip()
            if not range_header:
                self.reply(200, data, content_type, [("Accept-Ranges", "bytes")], cache=True)
                return
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
            if not match or (not match.group(1) and not match.group(2)):
                self.reply(416, headers=[("Content-Range", f"bytes */{total}"), ("Accept-Ranges", "bytes")])
                return
            start_s, end_s = match.groups()
            if start_s:
                start = int(start_s)
                end = min(int(end_s), total - 1) if end_s else total - 1
            else:
                suffix = int(end_s)
                if suffix <= 0:
                    self.reply(416, headers=[("Content-Range", f"bytes */{total}"), ("Accept-Ranges", "bytes")])
                    return
                start = max(total - suffix, 0)
                end = total - 1
            if start >= total or start > end:
                self.reply(416, headers=[("Content-Range", f"bytes */{total}"), ("Accept-Ranges", "bytes")])
                return
            chunk = data[start : end + 1]
            self.reply(
                206,
                chunk,
                content_type,
                [("Accept-Ranges", "bytes"), ("Content-Range", f"bytes {start}-{end}/{total}")],
                cache=True,
            )

        def html(self, status, page: bytes, headers=()):
            self.reply(status, page, "text/html; charset=utf-8", headers)

        def redirect(self, path, cookies=()):
            self.reply(303, headers=[("Location", path), *[("Set-Cookie", c) for c in cookies]])

        @staticmethod
        def session_cookie(value: str | None) -> str:
            if value:
                return f"{COOKIE}={value}; Max-Age={SESSION_SECONDS}; Path=/; Secure; HttpOnly; SameSite=Lax"
            return f"{COOKIE}=; Max-Age=0; Path=/; Secure; HttpOnly; SameSite=Lax"

        @staticmethod
        def device_cookie(value: str | None) -> str:
            if value:
                return f"{DEVICE_COOKIE}={value}; Max-Age={DEVICE_SECONDS}; Path=/; Secure; HttpOnly; SameSite=Lax"
            return f"{DEVICE_COOKIE}=; Max-Age=0; Path=/; Secure; HttpOnly; SameSite=Lax"

        def route(self):
            path, _, query = self.path.partition("?")
            return path, query

        def drain(self) -> None:
            """Read the (bounded) body before any reply so early rejections never reset the socket."""
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_FORM:
                self.body = None
                self.close_connection = True
                return
            self.body = self.rfile.read(length) if length else b""

        def read_form(self, fields: int) -> dict[str, list[str]]:
            if not self.body:
                raise ValueError("Bad form length")
            if self.headers.get_content_type() != "application/x-www-form-urlencoded":
                raise ValueError("Bad form type")
            return parse_qs(self.body.decode("utf-8"), max_num_fields=fields,
                            keep_blank_values=True, strict_parsing=True)

        # ---- pages
        def login_page(self, status=200, notice="", next_path=PORTAL_PATH, headers=(), resume=False):
            token = gate.issue("form", FORM_SECONDS)
            ip = self.client_ip()
            note = f'<p class="notice" role="alert">{notice}</p>' if notice else ""
            resume_form = f"""
      <form method="post" action="{LOGIN_PATH}" class="resume">
        <input type="hidden" name="form_token" value="{token}">
        <input type="hidden" name="next" value="{E(next_path)}">
        <input type="hidden" name="resume" value="1">
        <button class="btn ghost" type="submit">以此设备继续<span class="arrow" aria-hidden="true">→</span></button>
        <p class="or">或使用密码登录</p>
      </form>""" if resume else ""
            body = f"""{resume_form}
      <form method="post" action="{LOGIN_PATH}" autocomplete="on">
        <input type="hidden" name="form_token" value="{token}">
        <input type="hidden" name="next" value="{E(next_path)}">
        {note}
        <div class="field">
          <label for="username">访问账号</label>
          <div class="input-wrap">{ICON_USER}<input id="username" name="username" autocomplete="username" autocapitalize="none" spellcheck="false" maxlength="80" placeholder="输入前置访问账号" required autofocus></div>
        </div>
        <div class="field">
          <label for="password">访问密码</label>
          <div class="input-wrap">{ICON_LOCK}<input id="password" name="password" type="password" autocomplete="current-password" maxlength="256" placeholder="输入访问密码" required></div>
        </div>
        <div class="trap" aria-hidden="true"><label for="{HONEYPOT}">主页</label>
          <input id="{HONEYPOT}" name="{HONEYPOT}" tabindex="-1" autocomplete="off"></div>
        <label class="check"><input type="checkbox" name="remember" value="1"><span>记住此设备</span><small>30 天免输</small></label>
        <button class="btn" type="submit">验证并进入<span class="arrow" aria-hidden="true">→</span></button>
      </form>
      <div class="foot">
        <span class="foot-meta">雷池 WAF · 独立认证隔离</span>
        <span class="ip-chip">来源 {E(ip)}</span>
      </div>"""
            page = gate.render(
                title="登录",
                heading="登录 FogNAS",
                tagline="群晖 SA6400 独立安全入口 · 认证后进入管理台",
                body=body,
                page="login",
                head_align="is-centered",
            )
            form_cookie = f"{FORM_COOKIE}={token}; Max-Age={FORM_SECONDS}; Path=/; Secure; HttpOnly; SameSite=Strict"
            self.html(status, page, (*headers, ("Set-Cookie", form_cookie)))

        @staticmethod
        def out_cookie(on: bool) -> str:
            return f"{OUT_COOKIE}={'1; Path=/' if on else '; Max-Age=0; Path=/'}; Secure; HttpOnly; SameSite=Lax"

        def ban_page(self, seconds: float):
            ip = self.client_ip()
            body = f"""
      <section class="ban" role="alert">
        <div class="ban-icon" aria-hidden="true">{ICON_BAN}</div>
        <h2>访问已暂时锁定</h2>
        <p>当前网络来源的失败尝试过多，安全网关已自动保护此入口。</p>
        <p>请约 <b>{span(seconds)}</b> 后重试。</p>
        <div class="ban-source"><span>当前来源</span><code>{E(ip)}</code></div>
      </section>"""
            page = gate.render(
                title="入口已锁定",
                heading="安全保护已触发",
                tagline="检测到连续异常登录尝试",
                body=body,
                page="login banned",
                head_align="is-centered",
                status_label="入口暂闭",
            )
            self.html(429, page, (("Retry-After", str(int(seconds) + 1)),))

        def portal_page(self, session_nonce: str, device_id: str | None, notice=""):
            csrf = gate.csrf(session_nonce)
            ip = self.client_ip()
            note = f'<p class="notice ok">{notice}</p>' if notice else ""
            forget = ('<button class="btn small ghost" type="submit" name="forget" value="1">退出并忘记设备</button>'
                      if device_id else "")
            body = f"""
      {note}
      <div class="portal-grid">
        <a class="gate is-primary" href="/">
          <div class="gate-top"><div class="gate-icon is-dsm">{ICON_DSM}</div><span class="role">DSM</span></div>
          <span class="name">群晖 DSM 管理台</span>
          <p>进入 SA6400 网页管理台，继续使用原群晖账号登录。</p>
          <span class="go">进入管理台 →</span>
        </a>
        <a class="gate" href="{SSH_PATH}">
          <div class="gate-top"><div class="gate-icon is-ssh">{ICON_SSH}</div><span class="role">SSH</span></div>
          <span class="name">SSH 运维通道</span>
          <p>{'为当前网络临时开通 SSH 放行，查看连接命令。' if gate.ssh else '查看国内 / 美国双链路安全跳板连接方式。'}</p>
          <span class="go">查看连接 →</span>
        </a>
        <a class="gate" href="{DEVICES_PATH}">
          <div class="gate-top"><div class="gate-icon is-dev">{ICON_DEVICES}</div><span class="role">DEVICES</span></div>
          <span class="name">信任设备管理</span>
          <p>查看已记住的 30 天免输设备，并随时一键撤销授权。</p>
          <span class="go">管理设备 →</span>
        </a>
      </div>
      <div class="foot">
        <span class="ip-chip">来源 {E(ip)}{' · 已信任此设备' if device_id else ''}</span>
        <form method="post" action="/_access/logout" class="actions">
          <input type="hidden" name="csrf" value="{csrf}">
          <button class="btn small ghost" type="submit">退出登录</button>{forget}
        </form>
      </div>"""
            page = gate.render(
                title="安全门户",
                heading="FogNAS 私有云门户",
                tagline="群晖 SA6400 · 前置认证已通过",
                body=body,
                page="portal",
                stage="wide",
                head_align="is-row",
            )
            self.html(200, page)

        def ssh_page(self, session_nonce: str, notice=""):
            csrf = gate.csrf(session_nonce)
            ip = self.client_ip()
            note = f'<p class="notice ok">{notice}</p>' if notice else ""
            if not gate.ssh:
                body = f"""
      <a class="back" href="{PORTAL_PATH}">← 返回安全门户</a>
      <h2 class="section-title">SSH 双链路跳板连接</h2>
      <p class="sub">导入管理员提供的 SSH 配置后，可在终端直接连接 <code>fognas-sa6400-cn</code>（国内主路）或 <code>fognas-sa6400-us</code>（美国备路）。跳板账号仅限端口转发，登录群晖时仍需验证你的原群晖凭据。</p>
      <pre>ssh fognas-sa6400-cn   # 国内宁波 4H8G 主跳板
ssh fognas-sa6400-us   # 美国 2H2G 备用跳板</pre>"""
            else:
                s = gate.ssh
                user = E(s["user"] or "你的群晖账号")
                entries = gate.ssh_entries()
                mine = next((e for e in entries if e["ip"] == ip), None)
                status = (f'<p class="notice ok">当前来源 <code>{E(ip)}</code> 已开通，至 {clock(mine["until"])}（北京时间）。</p>'
                          if mine else "")
                rows = "".join(f"""
        <li><div class="what"><b>{E(e['ip'])}{'<span class="tag">当前</span>' if e['ip'] == ip else ''}</b>
          <span>开通至 {clock(e['until'])}，剩余 {span(e['until'] - gate.now())}</span></div>
          <form method="post" action="/_access/ssh/close"><input type="hidden" name="csrf" value="{csrf}">
          <input type="hidden" name="ip" value="{E(e['ip'])}"><button class="btn small danger" type="submit">关闭</button></form></li>"""
                                for e in entries)
                body = f"""
      <a class="back" href="{PORTAL_PATH}">← 返回安全门户</a>
      <h2 class="section-title">SSH 按来源临时放行</h2>
      <p class="sub">SSH 端口默认对所有外部来源关闭。点击下方按钮仅为当前来源 IP 放行 {gate.ssh_hours} 小时，群晖仍会校验你的 SSH 密钥。</p>
      {note}{status}
      <form method="post" action="/_access/ssh/open" class="actions spaced">
        <input type="hidden" name="csrf" value="{csrf}">
        <button class="btn" type="submit">为 {E(ip)} 开通 {gate.ssh_hours} 小时<span class="arrow" aria-hidden="true">→</span></button>
      </form>
      <pre>ssh -p {s['port']} {user}@{E(s['host'])}

# ~/.ssh/config
Host fognas
    HostName {E(s['host'])}
    Port {s['port']}
    User {user}</pre>
      {'<ul class="rows">' + rows + '</ul>' if rows else '<p class="muted">目前没有开通的来源地址。</p>'}"""
            page = gate.render(
                title="SSH 通道",
                heading="SSH 运维接入",
                tagline="跳板隔离 · 最小权限端口转发",
                body=body,
                page="portal",
                stage="wide",
                head_align="is-row",
            )
            self.html(200, page)

        def devices_page(self, session_nonce: str, device_id: str | None, notice=""):
            csrf = gate.csrf(session_nonce)
            note = f'<p class="notice ok">{notice}</p>' if notice else ""
            rows = "".join(f"""
        <li><div class="what"><b>{E(v.get('label', '设备'))}{'<span class="tag">此设备</span>' if k == device_id else ''}</b>
          <span>记住于 {clock(v.get('created', 0))} · 最近活跃 {clock(v.get('seen', 0))} · {E(v.get('ip', ''))}</span></div>
          <form method="post" action="/_access/devices/revoke"><input type="hidden" name="csrf" value="{csrf}">
          <input type="hidden" name="device" value="{k}"><button class="btn small danger" type="submit">撤销</button></form></li>"""
                           for k, v in gate.device_list())
            body = f"""
      <a class="back" href="{PORTAL_PATH}">← 返回安全门户</a>
      <h2 class="section-title">已信任设备列表</h2>
      <p class="sub">登录时勾选「记住此设备」后，30 天内会话到期可自动续期；撤销后该设备需重新验证密码。国内主路与美国备路各自独立保存设备记录。</p>
      {note}
      {'<ul class="rows">' + rows + '</ul>' if rows else '<p class="muted">当前还没有已记住的信任设备。</p>'}"""
            page = gate.render(
                title="信任设备",
                heading="信任设备管理",
                tagline="30 天免输设备会话与即时撤销",
                body=body,
                page="portal",
                stage="wide",
                head_align="is-row",
            )
            self.html(200, page)

        # ---- verbs
        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            path, query = self.route()
            header = self.headers.get("Cookie", "")
            if path == "/check":
                self.reply(204 if gate.session(header) else 401)
                return
            if path == "/_access/login.css":
                self.reply(200, gate.css, "text/css; charset=utf-8", cache=True)
                return
            if path == "/_access/seal.svg":
                self.reply(200, gate.seal, "image/svg+xml", cache=True)
                return
            if path == "/_access/bg.jpg":
                if gate.bg_poster:
                    self.reply(200, gate.bg_poster, "image/jpeg", cache=True)
                else:
                    self.reply(404)
                return
            if path == "/_access/bg.mp4":
                self.serve_media(gate.bg_video, "video/mp4")
                return
            session = gate.session(header)
            device_id = gate.device(header)
            if path == LOGIN_PATH:
                target = safe_next(query[5:] if query.startswith("next=") else None)
                signed_out = gate.cookie(header, OUT_COOKIE) == "1"
                if session:
                    self.redirect(target)
                elif device_id and signed_out:
                    self.login_page(next_path=target, resume=True)
                elif device_id:
                    gate.touch(device_id, self.headers.get("User-Agent", ""), self.client_ip())
                    log("device-renew", ip=self.client_ip(), device=device_id[:8])
                    self.redirect(target, [self.session_cookie(gate.issue("1", SESSION_SECONDS))])
                else:
                    seconds = gate.guard.banned_for(source_key(self.client_ip()))
                    if seconds:
                        self.ban_page(seconds)
                    else:
                        self.login_page(next_path=target)
                return
            pages = {PORTAL_PATH: "portal", "/_access/index.html": "portal", SSH_PATH: "ssh",
                     "/_access/ssh.html": "ssh", DEVICES_PATH: "devices"}
            if path not in pages:
                self.reply(404)
                return
            if not session:
                self.redirect(f"{LOGIN_PATH}?next={path}")
                return
            kind = pages[path]
            if kind == "portal":
                self.portal_page(session, device_id)
            elif kind == "ssh":
                self.ssh_page(session)
            else:
                self.devices_page(session, device_id)

        def origin_ok(self, allow_missing: bool) -> bool:
            origin = self.headers.get("Origin")
            if origin is None or origin == "null":
                return allow_missing
            return origin in gate.origins

        def do_POST(self):
            self.drain()
            path, _ = self.route()
            if path == LOGIN_PATH:
                self.sign_in()
                return
            if path not in {"/_access/logout", "/_access/devices/revoke", "/_access/ssh/open", "/_access/ssh/close"}:
                self.reply(404)
                return
            header = self.headers.get("Cookie", "")
            session = gate.session(header)
            if not self.origin_ok(allow_missing=False):
                self.reply(403, "请从 FogNAS 页面提交。".encode())
                return
            try:
                form = self.read_form(4)
                [token] = form["csrf"]
            except (KeyError, ValueError):
                self.reply(400)
                return
            if not session or not hmac.compare_digest(token, gate.csrf(session)):
                self.redirect(LOGIN_PATH)
                return
            device_id = gate.device(header)
            if path == "/_access/logout":
                cookies = [self.session_cookie(None)]
                if form.get("forget") == ["1"] and device_id:
                    gate.revoke(device_id)
                    cookies.append(self.device_cookie(None))
                elif device_id:
                    # Signing out on a remembered device must not silently sign back in.
                    cookies.append(self.out_cookie(True))
                log("logout", ip=self.client_ip())
                self.redirect(LOGIN_PATH, cookies)
            elif path == "/_access/devices/revoke":
                target = (form.get("device") or [""])[0]
                if re.fullmatch(r"[0-9a-f]{32}", target) and gate.revoke(target):
                    cookies = [self.device_cookie(None)] if target == device_id else []
                    self.redirect(DEVICES_PATH, cookies)
                else:
                    self.devices_page(session, device_id)
            elif not gate.ssh:
                self.reply(404)
            elif path == "/_access/ssh/open":
                ip = self.client_ip()
                if ip == "unknown":
                    self.reply(400, "无法识别来源地址。".encode())
                    return
                gate.open_ssh(ip, device_id)
                self.redirect(SSH_PATH)
            else:
                target = clean_ip((form.get("ip") or [""])[0])
                if target:
                    gate.close_ssh(target)
                self.redirect(SSH_PATH)

        def sign_in(self):
            ip = self.client_ip()
            key = source_key(ip)
            if not self.origin_ok(allow_missing=True):
                self.login_page(403, "请从 FogNAS 登录页重新提交。")
                return
            seconds = gate.guard.banned_for(key)
            if seconds and not gate.device(self.headers.get("Cookie", "")):
                self.ban_page(seconds)
                return
            if not gate.guard.allow_post(key):
                self.login_page(429, "提交过于频繁，请稍候再试。", headers=(("Retry-After", "60"),))
                return
            try:
                form = self.read_form(8)
            except ValueError:
                self.login_page(400, "请填写账号和密码。")
                return
            if form.get("resume") == ["1"]:
                self.resume(form)
                return
            try:
                [user], [password] = form["username"], form["password"]
                if not (0 < len(user) <= 80 and 0 < len(password) <= 256):
                    raise ValueError("Bad field length")
            except (KeyError, ValueError):
                self.login_page(400, "请填写账号和密码。")
                return
            target = safe_next((form.get("next") or [""])[0])
            tokens = form.get("form_token", [])
            if len(tokens) != 1 or not gate.cookie_matches(
                self.headers.get("Cookie", ""), FORM_COOKIE, "form", FORM_SECONDS, tokens[0],
            ):
                self.login_page(403, "登录页已过期，请重新提交。", target)
                return
            if (form.get(HONEYPOT) or [""])[0]:
                log("honeypot", ip=ip)
                banned = gate.guard.fail(key, weight=FAIL_LIMIT)
                if banned:
                    self.ban_page(banned)
                else:
                    self.login_page(401, "账号或密码不正确。", target)
                return
            if not gate.hash_slots.acquire(timeout=3):
                self.login_page(429, "登录繁忙，请稍候再试。", target, (("Retry-After", "5"),))
                return
            try:
                verified = gate.verify(user, password)
            finally:
                gate.hash_slots.release()
            if not verified:
                banned = gate.guard.fail(key)
                log("fail", ip=ip, left=gate.guard.remaining(key))
                time.sleep(0.4 + secrets.randbelow(400) / 1000)
                if banned:
                    self.ban_page(banned)
                    return
                left = gate.guard.remaining(key)
                hint = f"还可尝试 {left} 次。" if left <= 2 else ""
                self.login_page(401, f"账号或密码不正确。{hint}", target)
                return
            gate.guard.succeed(key)
            cookies = [self.session_cookie(gate.issue("1", SESSION_SECONDS))]
            device = ""
            if form.get("remember") == ["1"]:
                device_id, value = gate.remember(self.headers.get("User-Agent", ""), ip)
                cookies.append(self.device_cookie(value))
                device = device_id[:8]
            log("login", ip=ip, remembered=device or "-")
            self.redirect(target, [*cookies, self.out_cookie(False)])

        def resume(self, form):
            header = self.headers.get("Cookie", "")
            target = safe_next((form.get("next") or [""])[0])
            tokens = form.get("form_token", [])
            device_id = gate.device(header)
            if len(tokens) != 1 or not gate.cookie_matches(header, FORM_COOKIE, "form", FORM_SECONDS, tokens[0]):
                self.login_page(403, "登录页已过期，请重新提交。", target, resume=bool(device_id))
                return
            if not device_id:
                self.login_page(401, "此设备已不在记住列表中，请使用密码登录。", target)
                return
            gate.touch(device_id, self.headers.get("User-Agent", ""), self.client_ip())
            log("device-resume", ip=self.client_ip(), device=device_id[:8])
            self.redirect(target, [self.session_cookie(gate.issue("1", SESSION_SECONDS)), self.out_cookie(False)])

    return ThreadingHTTPServer(address, Handler)


if __name__ == "__main__":
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "nas-login"
    state = Path(os.environ["STATE_DIRECTORY"]) if os.environ.get("STATE_DIRECTORY") else None
    if state:
        state.mkdir(parents=True, exist_ok=True)
    assets = Path(__file__).resolve().parent
    gate = LoginGate(json.loads(credentials.read_text(encoding="utf-8")), assets, state)
    log("start", state=state or "memory", ssh=int(bool(gate.ssh)))
    make_server(("127.0.0.1", 34184), gate).serve_forever()
