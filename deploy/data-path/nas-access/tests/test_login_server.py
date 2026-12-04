"""Behaviour tests for the NAS access gate. Run: python -m pytest tests -q"""
from __future__ import annotations

import hashlib
import html
import http.client
import json
from pathlib import Path
import re
import sys
import threading
from urllib.parse import urlencode

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import login_server as ls  # noqa: E402

USER, PASSWORD = "fogmaly", "correct horse battery staple"
ORIGIN = "https://nas.fogidc.com"


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


def config(**extra):
    salt = bytes(range(16))
    return {
        "username": USER,
        "salt": salt.hex(),
        "password_hash": hashlib.scrypt(PASSWORD.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2).hex(),
        "session_key": "ab" * 32,
        **extra,
    }


class Client:
    def __init__(self, port, ip="203.0.113.7", agent="Mozilla/5.0 (Windows NT 10.0) Chrome/130.0 Edg/130.0"):
        self.port, self.ip, self.agent = port, ip, agent
        self.jar: dict[str, str] = {}

    def request(self, method, path, fields=None, origin=ORIGIN, extra=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        headers = {"X-FogNAS-Client-IP": self.ip, "User-Agent": self.agent}
        if self.jar:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.jar.items())
        body = None
        if fields is not None:
            body = urlencode(fields)
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if method == "POST" and origin is not None:
            headers["Origin"] = origin
        headers.update(extra or {})
        conn.request(method, path, body, headers)
        resp = conn.getresponse()
        for value in resp.headers.get_all("Set-Cookie") or []:
            name, _, rest = value.partition("=")
            val = rest.split(";", 1)[0]
            if "Max-Age=0" in value:
                self.jar.pop(name, None)
            else:
                self.jar[name] = val
        data = resp.read().decode("utf-8", "replace")
        conn.close()
        return resp.status, resp.headers, data

    def form_page(self, path="/_access/login"):
        status, headers, page = self.request("GET", path)
        assert status == 200, status
        token = re.search(r'name="form_token" value="([^"]+)"', page).group(1)
        return page, token

    def login(self, password=PASSWORD, remember=False, next_path=None, user=USER, **extra):
        page, token = self.form_page(f"/_access/login?next={next_path}" if next_path else "/_access/login")
        fields = {"form_token": token, "next": html.unescape(re.search(r'name="next" value="([^"]*)"', page).group(1)),
                  "username": user, "password": password, ls.HONEYPOT: ""}
        if remember:
            fields["remember"] = "1"
        fields.update(extra)
        return self.request("POST", "/_access/login", fields)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ls.time, "sleep", lambda s: None)
    started = []

    def start(clock=None, **extra):
        clock = clock or Clock()
        gate = ls.LoginGate(config(**extra), HERE, tmp_path, now=clock)
        server = ls.make_server(("127.0.0.1", 0), gate)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        started.append(server)
        return gate, server.server_address[1], clock

    yield start
    for server in started:
        server.shutdown()
        server.server_close()


def test_login_page_is_themed_and_locked_down(env):
    _, port, _ = env()
    status, headers, page = Client(port).request("GET", "/_access/login")
    assert status == 200
    assert 'class="vault-card reveal"' in page and "FogNAS" in page
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert "media-src 'self'" in headers["Content-Security-Policy"]
    assert 'name="form_token"' in page and f'name="{ls.HONEYPOT}"' in page
    assert headers["Cache-Control"] == "no-store"
    status, headers, _ = Client(port).request("GET", "/_access/login.css")
    assert status == 200 and "immutable" in headers["Cache-Control"]


def test_background_media_and_byte_range_streaming(env):
    _, port, _ = env()
    c = Client(port)
    status, headers, _ = c.request("GET", "/_access/bg.jpg")
    assert status == 200 and headers["Content-Type"] == "image/jpeg"
    assert "immutable" in headers["Cache-Control"]

    # Full HEAD & partial byte-range GET for Safari/iOS HTML5 video playback
    status, headers, _ = c.request("HEAD", "/_access/bg.mp4")
    assert status == 200 and headers["Content-Type"] == "video/mp4"
    assert headers["Accept-Ranges"] == "bytes"
    total = int(headers["Content-Length"])
    assert total > 1024

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    conn.request("GET", "/_access/bg.mp4", headers={"Range": "bytes=0-1023"})
    resp = conn.getresponse()
    chunk = resp.read()
    conn.close()
    assert resp.status == 206
    assert resp.headers["Content-Range"] == f"bytes 0-1023/{total}"
    assert len(chunk) == 1024

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    conn.request("GET", "/_access/bg.mp4", headers={"Range": "bytes=-64"})
    resp = conn.getresponse()
    tail = resp.read()
    conn.close()
    assert resp.status == 206
    assert resp.headers["Content-Range"] == f"bytes {total - 64}-{total - 1}/{total}"
    assert len(tail) == 64

    status, headers, _ = c.request("GET", "/_access/bg.mp4", extra={"Range": f"bytes={total + 10}-"})
    assert status == 416 and headers["Content-Range"] == f"bytes */{total}"


def test_password_login_session_and_next(env):
    _, port, _ = env()
    c = Client(port)
    assert c.request("GET", "/check")[0] == 401
    status, headers, _ = c.login(next_path="/webapi/entry.cgi?api=SYNO.API.Info&version=1")
    assert status == 303 and headers["Location"] == "/webapi/entry.cgi?api=SYNO.API.Info&version=1"
    assert ls.COOKIE in c.jar and ls.DEVICE_COOKIE not in c.jar
    assert c.request("GET", "/check")[0] == 204
    status, _, page = c.request("GET", "/_access/")
    assert status == 200 and "群晖 DSM" in page and "SSH 运维通道" in page and "信任设备管理" in page


@pytest.mark.parametrize("target", ["//evil.example/", "/\\evil", "https://evil.example/", "/_access/login"])
def test_unsafe_next_falls_back_to_portal(env, target):
    _, port, _ = env()
    status, headers, _ = Client(port).login(next_path=target)
    assert status == 303 and headers["Location"] == "/_access/"


def test_foreign_origin_and_stale_form_rejected(env):
    _, port, _ = env()
    c = Client(port)
    _, token = c.form_page()
    fields = {"form_token": token, "next": "/_access/", "username": USER, "password": PASSWORD}
    assert c.request("POST", "/_access/login", fields, origin="https://evil.example")[0] == 403
    c.jar.pop(ls.FORM_COOKIE)
    assert c.request("POST", "/_access/login", fields)[0] == 403


def test_brute_force_ban_persists_and_escalates(env, tmp_path):
    gate, port, clock = env()
    attacker = Client(port, ip="198.51.100.9")
    for attempt in range(ls.FAIL_LIMIT - 1):
        assert attacker.login(password=f"wrong-{attempt}")[0] == 401
    status, headers, page = attacker.login(password="wrong-last")
    assert status == 429 and "访问已暂时锁定" in page and int(headers["Retry-After"]) >= ls.BAN_BASE
    # The right password is refused while banned, and other sources are unaffected.
    assert attacker.request("GET", "/_access/login")[0] == 429
    assert Client(port, ip="198.51.100.10").login()[0] == 303
    assert "198.51.100.9" in (tmp_path / "banned-sources.txt").read_text()
    assert json.loads((tmp_path / "bans.json").read_text())["198.51.100.9"]["strikes"] == 1

    # A restarted gate keeps the ban.
    _, port2, _ = env(clock=clock)
    assert Client(port2, ip="198.51.100.9").request("GET", "/_access/login")[0] == 429

    # After it expires, the next ban is twice as long.
    clock.t += ls.BAN_BASE + 1
    for attempt in range(ls.FAIL_LIMIT):
        status, headers, _ = attacker.login(password=f"again-{attempt}")
    assert status == 429 and int(headers["Retry-After"]) >= 2 * ls.BAN_BASE


def test_ipv6_sources_share_their_64(env):
    _, port, _ = env()
    for n in range(ls.FAIL_LIMIT):
        status, _, _ = Client(port, ip=f"2001:db8:1:2::{n + 1}").login(password="nope")
    assert status == 429
    assert Client(port, ip="2001:db8:1:2:ffff::1").request("GET", "/_access/login")[0] == 429
    assert Client(port, ip="2001:db8:1:3::1").request("GET", "/_access/login")[0] == 200


def test_honeypot_bans_immediately(env):
    _, port, _ = env()
    bot = Client(port, ip="192.0.2.50")
    status, _, page = bot.login(**{ls.HONEYPOT: "http://spam.example"})
    assert status == 429 and "访问已暂时锁定" in page


def test_guarded_mode_lowers_the_threshold(env):
    gate, port, clock = env()
    gate.guard.global_failures.extend([clock.t] * ls.GLOBAL_LIMIT)
    c = Client(port, ip="192.0.2.77")
    assert c.login(password="x1")[0] == 401
    assert c.login(password="x2")[0] == 429


def test_unparseable_client_ip_is_one_strict_bucket(env):
    _, port, _ = env()
    for n in range(ls.FAIL_LIMIT):
        status, _, _ = Client(port, ip=f"not-an-ip-{n}").login(password="nope")
    assert status == 429


def test_remembered_device_renews_and_can_be_revoked(env):
    gate, port, clock = env()
    c = Client(port)
    assert c.login(remember=True)[0] == 303
    assert ls.DEVICE_COOKIE in c.jar
    # Session ends; the device renews it without a password.
    c.jar.pop(ls.COOKIE)
    clock.t += ls.SESSION_SECONDS + 5
    status, headers, _ = c.request("GET", "/_access/login?next=/")
    assert status == 303 and headers["Location"] == "/" and ls.COOKIE in c.jar
    status, _, page = c.request("GET", "/_access/devices/")
    assert status == 200 and "Windows · Edge" in page and "此设备" in page
    device_id = re.search(r'name="device" value="([0-9a-f]{32})"', page).group(1)
    csrf = re.search(r'name="csrf" value="([0-9a-f]{32})"', page).group(1)
    status, _, _ = c.request("POST", "/_access/devices/revoke", {"csrf": csrf, "device": device_id})
    assert status == 303 and ls.DEVICE_COOKIE not in c.jar
    assert gate.device(f"{ls.DEVICE_COOKIE}=x") is None


def test_stolen_device_cookie_after_revocation_fails(env):
    gate, port, _ = env()
    c = Client(port)
    c.login(remember=True)
    stolen = c.jar[ls.DEVICE_COOKIE]
    device_id = gate.parse(stolen, "d1", ls.DEVICE_SECONDS)
    gate.revoke(device_id)
    thief = Client(port, ip="198.51.100.200")
    thief.jar[ls.DEVICE_COOKIE] = stolen
    status, _, page = thief.request("GET", "/_access/login")
    assert status == 200 and 'name="password"' in page and "以此设备继续" not in page


def test_sign_out_on_remembered_device_offers_resume(env):
    _, port, _ = env()
    c = Client(port)
    c.login(remember=True)
    _, _, page = c.request("GET", "/_access/")
    csrf = re.search(r'name="csrf" value="([0-9a-f]{32})"', page).group(1)
    assert c.request("POST", "/_access/logout", {"csrf": csrf})[0] == 303
    assert ls.COOKIE not in c.jar and c.jar.get(ls.OUT_COOKIE) == "1" and ls.DEVICE_COOKIE in c.jar
    page, token = c.form_page()
    assert "以此设备继续" in page
    status, headers, _ = c.request("POST", "/_access/login", {"form_token": token, "next": "/_access/", "resume": "1"})
    assert status == 303 and ls.COOKIE in c.jar and ls.OUT_COOKIE not in c.jar


def test_remembered_device_can_resume_while_source_is_banned(env):
    _, port, _ = env()
    c = Client(port, ip="203.0.113.99")
    c.login(remember=True)
    c.jar.pop(ls.COOKIE)
    c.jar[ls.OUT_COOKIE] = "1"
    other = Client(port, ip="203.0.113.99")
    for n in range(ls.FAIL_LIMIT):
        other.login(password=f"bad{n}")
    page, token = c.form_page()
    status, _, _ = c.request("POST", "/_access/login", {"form_token": token, "next": "/_access/", "resume": "1"})
    assert status == 303 and ls.COOKIE in c.jar


def test_authenticated_posts_need_origin_and_csrf(env):
    _, port, _ = env(ssh={"host": "nas.fogidc.com", "port": 42, "user": USER})
    c = Client(port)
    c.login()
    assert c.request("POST", "/_access/ssh/open", {"csrf": "0" * 32}, origin=None)[0] == 403
    status, headers, _ = c.request("POST", "/_access/ssh/open", {"csrf": "0" * 32})
    assert status == 303 and headers["Location"] == "/_access/login"
    assert c.request("GET", "/check")[0] == 204


def test_ssh_opening_writes_allow_list(env, tmp_path):
    gate, port, clock = env(ssh={"host": "nas.fogidc.com", "port": 42, "user": USER}, ssh_allow_hours=6)
    c = Client(port, ip="203.0.113.44")
    c.login()
    _, _, page = c.request("GET", "/_access/ssh/")
    assert "ssh -p 42 fogmaly@nas.fogidc.com" in page
    csrf = re.search(r'name="csrf" value="([0-9a-f]{32})"', page).group(1)
    assert c.request("POST", "/_access/ssh/open", {"csrf": csrf})[0] == 303
    entries = json.loads((tmp_path / "ssh-allow.json").read_text())["entries"]
    assert entries[0]["ip"] == "203.0.113.44" and entries[0]["until"] == clock.t + 6 * 3600
    _, _, page = c.request("GET", "/_access/ssh/")
    assert "已开通" in page
    assert c.request("POST", "/_access/ssh/close", {"csrf": csrf, "ip": "203.0.113.44"})[0] == 303
    assert json.loads((tmp_path / "ssh-allow.json").read_text())["entries"] == []


def test_ssh_endpoints_absent_without_config(env):
    _, port, _ = env()
    c = Client(port)
    c.login()
    _, _, page = c.request("GET", "/_access/ssh/")
    assert "fognas-sa6400-cn" in page
    csrf = re.search(r'name="csrf" value="([0-9a-f]{32})"', c.request("GET", "/_access/")[2]).group(1)
    assert c.request("POST", "/_access/ssh/open", {"csrf": csrf})[0] == 404


def test_portal_pages_require_a_session(env):
    _, port, _ = env()
    for path in ("/_access/", "/_access/ssh/", "/_access/devices/"):
        status, headers, _ = Client(port).request("GET", path)
        assert status == 303 and headers["Location"] == f"/_access/login?next={path}"
    assert Client(port).request("GET", "/_access/nope")[0] == 404


def test_ssh_gate_sync_builds_an_atomic_table(tmp_path):
    import fognas_ssh_gate_sync as sync
    (tmp_path / "ssh-allow.json").write_text(json.dumps({"entries": [
        {"ip": "203.0.113.44", "until": 13_600}, {"ip": "2001:db8::5", "until": 10_600},
        {"ip": "198.51.100.1", "until": 9_000}, {"ip": "bogus", "until": 2_000_000}]}))
    (tmp_path / "bans.json").write_text(json.dumps({
        "192.0.2.9": {"until": 10_900}, "2001:db8:1:2::/64": {"until": 11_800}, "192.0.2.10": {"until": 5}}))
    script = sync.build(tmp_path, 42, 5001, now=10_000)
    assert script.startswith("table inet fognas_ssh_gate\ndelete table inet fognas_ssh_gate\n")
    assert "203.0.113.44 timeout 3600s" in script and "2001:db8::5 timeout 600s" in script
    assert "198.51.100.1" not in script and "bogus" not in script
    assert "192.0.2.9/32 timeout 900s" in script and "2001:db8:1:2::/64 timeout 1800s" in script
    assert "192.0.2.10" not in script
    assert script.index("ct state established,related accept") < script.index("tcp dport 42 drop")
    assert "dport 5001" not in sync.build(tmp_path, 42, None, now=10_000)
