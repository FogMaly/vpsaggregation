#!/usr/bin/env python3
"""Queue and attest the fixed Linux isolated-Overlay prerequisites."""
from __future__ import annotations

import argparse
import asyncio
import ast
import base64
from datetime import datetime, timedelta
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
from uuid import uuid4

from sqlalchemy import select

if __name__ == "__main__" and os.geteuid() != 0:
    print("Linux Overlay prerequisite provisioning requires effective UID 0", file=sys.stderr)
    raise SystemExit(77)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.audit_context import (
    bind_audit_principal,
    initialize_audit_context,
    reset_audit_context,
)
from app.core.config import settings
from app.core.db import (
    async_session_factory,
    commit_with_mutation_audit,
    engine,
    prepare_database,
)
from app.core.enums import NodeStatus
from app.core.request_context import bind_request_id, reset_request_id
from app.models.remote_exec import RemoteExecTaskORM
from app.repositories.node_repo import NodeRepository
from app.repositories.remote_exec_repo import RemoteExecRepository
from scripts.onboard_managed_nodes_local_root import LocalRunnerLock, require_local_root


PROTOCOL = "linux-overlay-prerequisite/v3"
TAILSCALE_VERSION = "1.98.9"
TAILSCALE_ARCHIVE_SHA256 = (
    "11be30ad301d48f84ff52fec34f8a2f78eb3e3dee1be4e9624d19fccc8df5540"
)
TAILSCALE_ARCHIVE_SIZE = 37_101_610
TAILSCALE_CLI_SHA256 = (
    "061bdadd0d9306ff7fd4368bd5022cdbb068828631cd981ef2163454f136d4b3"
)
TAILSCALED_SHA256 = (
    "8da02a9f8fde1847982d28cfc2f1d77849b26633f2250e26f5316c3617e4db18"
)
SYSCTL_CONTENT = (
    "# Managed by VPSAggregation isolated Overlay prerequisites v3\n"
    "net.ipv4.ip_forward = 1\n"
).encode("ascii")
SYSCTL_SHA256 = hashlib.sha256(SYSCTL_CONTENT).hexdigest()
LEGACY_SYSCTL_CONTENT = (
    "# Managed by VPSAggregation isolated Overlay prerequisites v1\n"
    "net.ipv4.ip_forward = 1\n"
).encode("ascii")
LEGACY_SYSCTL_SHA256 = hashlib.sha256(LEGACY_SYSCTL_CONTENT).hexdigest()

LAUNCH_TASK_CREATOR = "system:local-root-overlay-prerequisite:v3"
# bash-0.4 returns only fixed read-only tasks through this compatibility class.
ATTEST_TASK_CREATOR = "asset-audit"
LAUNCH_TASK_TIMEOUT_SECONDS = 30
ATTEST_TASK_TIMEOUT_SECONDS = 30
LAUNCH_FETCH_MAX_SECONDS = 8
SYSTEMD_SUBMIT_TIMEOUT_SECONDS = 8
LAUNCH_TIMEOUT_MARGIN_SECONDS = 10
RUNNER_RUNTIME_MAX_SECONDS = 900
RUNNER_WORK_DEADLINE_SECONDS = 780
RUNNER_ROLLBACK_MARGIN_SECONDS = 60

BOOTSTRAP_PATH = "/_vpsaggregation/bootstrap"
BOOTSTRAP_DIR = Path("/home/web/html/vpsaggregation-bootstrap")
ARCHIVE_SOURCE = Path("/var/cache/vpsaggregation/tailscale_1.98.9_amd64.tgz")
ARCHIVE_NAME = f"tailscale-{TAILSCALE_VERSION}-{TAILSCALE_ARCHIVE_SHA256}.tgz"
REMOTE_STATE_ROOT = "/var/lib/vpsaggregation-overlay-prerequisite"
REMOTE_NODE_ENV = "/etc/vpsagg/node.env"
REMOTE_SYSCTL_CONFIG = "/etc/sysctl.d/99-vpsaggregation-overlay.conf"
NODE_ID_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
MAX_ATTEMPT = 9999


DEFAULT_SNAPSHOT_SOURCE = r'''
def default_snapshot():
    import hashlib as _h, os as _o, stat as _s
    from pathlib import Path as _P
    content, layout, processes = [], [], []
    for name in ("/var/lib/tailscale/tailscaled.state",):
        try:
            st = _o.lstat(name)
        except FileNotFoundError:
            layout.append("state|%s|absent" % name)
            content.append("state|%s|absent" % name)
            continue
        kind = "file" if _s.S_ISREG(st.st_mode) else "other"
        row = "state|%s|%s|%d|%d|%o|%d" % (name, kind, st.st_uid, st.st_gid, _s.S_IMODE(st.st_mode), st.st_nlink)
        layout.append(row)
        digest = "unreadable"
        if kind == "file" and st.st_size <= 32 * 1024 * 1024:
            try:
                digest = _h.sha256(_P(name).read_bytes()).hexdigest()
            except OSError:
                pass
        content.append(row + "|" + digest)
    for name in ("/run/tailscale/tailscaled.sock", "/run/tailscaled.sock"):
        try:
            st = _o.lstat(name)
        except FileNotFoundError:
            layout.append("socket|%s|absent" % name)
            content.append("socket|%s|absent" % name)
            continue
        kind = "socket" if _s.S_ISSOCK(st.st_mode) else "other"
        row = "socket|%s|%s|%d|%d|%o" % (name, kind, st.st_uid, st.st_gid, _s.S_IMODE(st.st_mode))
        layout.append(row)
        content.append(row + "|%d|%d" % (st.st_dev, st.st_ino))
    try:
        entries = list(_P("/proc").iterdir())
    except OSError:
        entries = []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        args = [part for part in raw.split(b"\0") if part]
        if args and args[0].rsplit(b"/", 1)[-1] == b"tailscaled":
            processes.append(_h.sha256(b"\0".join(args)).hexdigest())
    for digest in sorted(processes):
        layout.append("process|" + digest)
        content.append("process|" + digest)
    def finish(rows):
        return _h.sha256(("\n".join(sorted(rows)) + "\n").encode("ascii")).hexdigest()
    return {"content": finish(content), "layout": finish(layout), "process_count": len(processes)}
'''.strip()


class _RawTemplate(str):
    pass


def _render(template: str, values: dict[str, object]) -> str:
    for name, value in values.items():
        replacement = str(value) if isinstance(value, _RawTemplate) else repr(value)
        template = template.replace(f"@@{name}@@", replacement)
    if re.search(r"@@[A-Z0-9_]+@@", template):
        raise RuntimeError("prerequisite template contains an unresolved value")
    return template


def prerequisite_runner() -> str:
    template = r'''#!/usr/bin/env python3
from __future__ import annotations
import argparse, fcntl, hashlib, json, os, re, shlex, signal, ssl, stat, sys, tarfile, tempfile, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

PROTOCOL = @@PROTOCOL@@
VERSION = @@VERSION@@
ARCHIVE_SHA = @@ARCHIVE_SHA@@
ARCHIVE_SIZE = @@ARCHIVE_SIZE@@
CLI_SHA = @@CLI_SHA@@
DAEMON_SHA = @@DAEMON_SHA@@
CONFIG_BYTES = @@CONFIG_BYTES@@
CONFIG_SHA = @@CONFIG_SHA@@
LEGACY_CONFIG_BYTES = @@LEGACY_CONFIG_BYTES@@
LEGACY_CONFIG_SHA = @@LEGACY_CONFIG_SHA@@
ARCHIVE_NAME = @@ARCHIVE_NAME@@
BOOTSTRAP_PATH = @@BOOTSTRAP_PATH@@
ROOT = Path(@@ROOT@@)
NODE_ENV = Path(@@NODE_ENV@@)
CONFIG = Path(@@CONFIG@@)
IP_FORWARD = Path("/proc/sys/net/ipv4/ip_forward")
WORK_DEADLINE = @@WORK_DEADLINE@@
MANAGED_CLI = Path("/usr/local/bin/tailscale")
MANAGED_DAEMON = Path("/usr/local/bin/tailscaled")
TRANSACTION = ROOT / "transaction-v3.json"

@@SNAPSHOT_SOURCE@@

class RunnerError(RuntimeError): pass
class RunnerTerminated(RunnerError): pass

def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def secure_meta(path, mode, directory=False, size=None):
    st = os.lstat(path)
    kind = stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)
    if not kind or stat.S_ISLNK(st.st_mode) or st.st_uid != 0 or st.st_gid != 0 or stat.S_IMODE(st.st_mode) != mode or (not directory and st.st_nlink != 1) or (size is not None and st.st_size != size):
        raise RunnerError("managed path metadata drifted: %s" % path)
    return st

def ensure_dir(path, mode):
    if os.path.lexists(path):
        secure_meta(path, mode, directory=True)
    else:
        os.mkdir(path, mode)
        os.chown(path, 0, 0)
        secure_meta(path, mode, directory=True)

def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try: os.fsync(fd)
    finally: os.close(fd)

def atomic_bytes(directory, name, payload, mode, replace=True):
    fd, temporary = tempfile.mkstemp(prefix=".vpsagg-%s-v3." % name, dir=directory)
    try:
        with os.fdopen(fd, "wb", closefd=True) as target:
            target.write(payload); target.flush(); os.fchmod(target.fileno(), mode); os.fchown(target.fileno(), 0, 0); os.fsync(target.fileno())
        destination = str(Path(directory) / name)
        if replace:
            os.replace(temporary, destination)
        else:
            os.link(temporary, destination, follow_symlinks=False); os.unlink(temporary)
        sync_dir(directory)
    finally:
        try: os.unlink(temporary)
        except FileNotFoundError: pass

def canonical_json(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")

def atomic_json(directory, name, value):
    atomic_bytes(directory, name, canonical_json(value), 0o600)

def boot_id():
    value = Path("/proc/sys/kernel/random/boot_id").read_text("ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value): raise RunnerError("boot identity is invalid")
    return value

def process_start_ticks(pid):
    raw = Path("/proc/%d/stat" % pid).read_text("ascii")
    tail = raw.rsplit(")", 1)
    if len(tail) != 2: raise RunnerError("runner process identity is invalid")
    return int(tail[1].split()[19])

def marker(outcome, args, before, after, rollback_complete, cli_path="", daemon_path=""):
    return {
        "archive_sha256": ARCHIVE_SHA, "attempt": args.attempt, "boot_id": args.boot_id,
        "config_sha256": CONFIG_SHA, "default_content_after": after["content"],
        "default_content_before": before["content"], "default_layout_after": after["layout"],
        "default_layout_before": before["layout"], "default_processes_after": after["process_count"],
        "default_processes_before": before["process_count"], "format": PROTOCOL,
        "launch_task_id": args.task_id, "node_id": args.node_id, "outcome": outcome,
        "rollback_complete": bool(rollback_complete), "runner_pid": os.getpid(),
        "runner_sha256": args.spec, "runner_start_ticks": args.start_ticks,
        "tailscale_path": cli_path, "tailscale_sha256": CLI_SHA,
        "tailscale_version": VERSION, "tailscaled_path": daemon_path,
        "tailscaled_sha256": DAEMON_SHA,
    }

def parse_json_file(path, maximum=8192):
    secure_meta(path, 0o600)
    raw = path.read_bytes()
    if not raw or len(raw) > maximum: raise RunnerError("managed JSON is outside its bound")
    pairs = []
    def unique(items):
        result = {}
        for key, value in items:
            if key in result: raise RunnerError("managed JSON has duplicate fields")
            result[key] = value
        pairs.append(result); return result
    value = json.loads(raw.decode("ascii"), object_pairs_hook=unique)
    if canonical_json(value) != raw: raise RunnerError("managed JSON is not canonical")
    return value

def cleanup_temporaries(directory, prefixes):
    changed = False
    for entry in Path(directory).iterdir():
        if not any(entry.name.startswith(prefix) for prefix in prefixes): continue
        st = os.lstat(entry)
        if not stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode) or st.st_uid != 0 or st.st_gid != 0 or st.st_nlink != 1 or stat.S_IMODE(st.st_mode) not in (0o600, 0o700, 0o755):
            raise RunnerError("managed temporary metadata drifted")
        os.unlink(entry); changed = True
    if changed: sync_dir(directory)

def exact_managed(path, digest, mode):
    if not os.path.lexists(path): return True
    try: secure_meta(path, mode)
    except (OSError, RunnerError): return False
    return sha256_file(path) == digest

def restore_transaction():
    if not os.path.lexists(TRANSACTION): return True
    try:
        tx = parse_json_file(TRANSACTION)
        expected = {"archive_sha256", "cli_created", "config_created", "config_migrated_v1", "config_sha256", "daemon_created", "format", "legacy_config_sha256", "old_ip_forward", "tailscale_sha256", "tailscaled_sha256"}
        if set(tx) != expected or tx["format"] != PROTOCOL or tx["archive_sha256"] != ARCHIVE_SHA or tx["tailscale_sha256"] != CLI_SHA or tx["tailscaled_sha256"] != DAEMON_SHA or tx["config_sha256"] != CONFIG_SHA or tx["legacy_config_sha256"] != LEGACY_CONFIG_SHA or type(tx["cli_created"]) is not bool or type(tx["daemon_created"]) is not bool or type(tx["config_created"]) is not bool or type(tx["config_migrated_v1"]) is not bool or (tx["config_created"] and tx["config_migrated_v1"]) or tx["old_ip_forward"] not in ("0", "1"):
            return False
        targets = ((MANAGED_CLI, CLI_SHA, 0o755, tx["cli_created"]), (MANAGED_DAEMON, DAEMON_SHA, 0o755, tx["daemon_created"]), (CONFIG, CONFIG_SHA, 0o644, tx["config_created"]))
        for path, digest, mode, created in targets:
            if created and os.path.lexists(path) and not exact_managed(path, digest, mode): return False
        migrated_digest = None
        if tx["config_migrated_v1"]:
            if not os.path.lexists(CONFIG): return False
            secure_meta(CONFIG, 0o644)
            migrated_digest = sha256_file(CONFIG)
            if migrated_digest not in (CONFIG_SHA, LEGACY_CONFIG_SHA): return False
        changed_directories = set()
        for path, digest, mode, created in targets:
            if created and os.path.lexists(path):
                if not exact_managed(path, digest, mode): return False
                os.unlink(path); changed_directories.add(path.parent)
        for directory in changed_directories: sync_dir(directory)
        if tx["config_migrated_v1"] and migrated_digest == CONFIG_SHA:
            atomic_bytes(CONFIG.parent, CONFIG.name, LEGACY_CONFIG_BYTES, 0o644)
        cleanup_temporaries(MANAGED_CLI.parent, (".vpsagg-tailscale-v3.", ".vpsagg-tailscaled-v3."))
        cleanup_temporaries(CONFIG.parent, (".vpsagg-%s-v3." % CONFIG.name,))
        IP_FORWARD.write_text(tx["old_ip_forward"] + "\n", encoding="ascii")
        if IP_FORWARD.read_text("ascii").strip() != tx["old_ip_forward"]: return False
        os.unlink(TRANSACTION); sync_dir(ROOT); return True
    except (OSError, ValueError, RunnerError, json.JSONDecodeError):
        return False

def control_origin():
    secure_meta(NODE_ENV, 0o600)
    raw = NODE_ENV.read_text("utf-8")
    value = None
    for line in raw.splitlines():
        if line.startswith("CONTROL_PLANE_URL="):
            if value is not None: raise RunnerError("control URL is duplicated")
            parts = shlex.split(line.partition("=")[2], posix=True)
            if len(parts) != 1: raise RunnerError("control URL is invalid")
            value = parts[0]
    if value is None: raise RunnerError("control URL is unavailable")
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path != "/api":
        raise RunnerError("control URL is not an exact HTTPS API origin")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl): return None

def download_archive(target, deadline):
    url = control_origin() + BOOTSTRAP_PATH + "/" + ARCHIVE_NAME
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/octet-stream",
            "User-Agent": "VPSAggregation-Overlay/3",
        },
        method="GET",
    )
    context = ssl.create_default_context()
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), NoRedirect())
    last = None
    for attempt in range(3):
        if time.monotonic() >= deadline: raise RunnerError("artifact work deadline expired")
        fd, temporary = tempfile.mkstemp(prefix=".vpsagg-archive-v3.", dir=target.parent)
        try:
            digest, size = hashlib.sha256(), 0
            with os.fdopen(fd, "wb", closefd=True) as output, opener.open(request, timeout=20) as response:
                if response.geturl() != url or response.status != 200: raise RunnerError("artifact origin changed")
                for chunk in iter(lambda: response.read(1024 * 1024), b""):
                    size += len(chunk)
                    if size > ARCHIVE_SIZE: raise RunnerError("artifact exceeds fixed size")
                    digest.update(chunk); output.write(chunk)
                output.flush(); os.fchmod(output.fileno(), 0o600); os.fchown(output.fileno(), 0, 0); os.fsync(output.fileno())
            if size != ARCHIVE_SIZE or digest.hexdigest() != ARCHIVE_SHA: raise RunnerError("artifact digest is invalid")
            os.link(temporary, target, follow_symlinks=False); os.unlink(temporary); sync_dir(target.parent); return
        except (OSError, urllib.error.URLError, RunnerError) as exc:
            last = exc
            try: os.unlink(temporary)
            except FileNotFoundError: pass
            if attempt < 2: time.sleep(2 ** attempt)
    raise RunnerError("artifact download failed") from last

def archive_path(spec_dir, deadline):
    target = spec_dir / (ARCHIVE_SHA + ".tgz")
    if os.path.lexists(target):
        secure_meta(target, 0o600, size=ARCHIVE_SIZE)
        if sha256_file(target) != ARCHIVE_SHA: raise RunnerError("cached artifact drifted")
    else:
        download_archive(target, deadline)
    return target

def extract_member(archive, name, expected, spec_dir, temporaries):
    member = archive.getmember(name)
    if not member.isfile() or member.size <= 0 or member.size > 128 * 1024 * 1024: raise RunnerError("archive member is invalid")
    source = archive.extractfile(member)
    if source is None: raise RunnerError("archive member is unreadable")
    fd, temporary = tempfile.mkstemp(prefix=".vpsagg-extract-v3.", dir=spec_dir); temporaries.append(temporary)
    digest = hashlib.sha256()
    with os.fdopen(fd, "wb", closefd=True) as output, source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk); output.write(chunk)
        output.flush(); os.fchmod(output.fileno(), 0o600); os.fchown(output.fileno(), 0, 0); os.fsync(output.fileno())
    if digest.hexdigest() != expected: raise RunnerError("archive member digest is invalid")
    return Path(temporary)

def find_exact(name, expected):
    for parent in ("/usr/local/bin", "/usr/local/sbin", "/usr/bin", "/usr/sbin", "/bin", "/sbin"):
        path = Path(parent) / name
        if not os.path.lexists(path): continue
        secure_meta(path, 0o755)
        if sha256_file(path) != expected: raise RunnerError("the first Tailscale binary on the managed PATH is not the fixed release")
        return path
    return None

def plan_binaries():
    cli = find_exact("tailscale", CLI_SHA); daemon = find_exact("tailscaled", DAEMON_SHA)
    cli_created = cli is None; daemon_created = daemon is None
    if cli_created or daemon_created:
        if MANAGED_CLI.parent != MANAGED_DAEMON.parent: raise RunnerError("managed binary destinations diverged")
        secure_meta(MANAGED_CLI.parent, 0o755, directory=True)
    if cli_created:
        if os.path.lexists(MANAGED_CLI): raise RunnerError("managed CLI destination is occupied")
        cli = MANAGED_CLI
    if daemon_created:
        if os.path.lexists(MANAGED_DAEMON): raise RunnerError("managed daemon destination is occupied")
        daemon = MANAGED_DAEMON
    return cli, daemon, cli_created, daemon_created

def plan_config():
    if not os.path.lexists(CONFIG): return True, False
    secure_meta(CONFIG, 0o644)
    digest = sha256_file(CONFIG)
    if digest == CONFIG_SHA: return False, False
    if digest == LEGACY_CONFIG_SHA: return False, True
    raise RunnerError("a foreign forwarding configuration occupies the managed path")

def publish_binary(source, target):
    fd, temporary = tempfile.mkstemp(prefix=".vpsagg-%s-v3." % target.name, dir=target.parent)
    try:
        with os.fdopen(fd, "wb", closefd=True) as output, open(source, "rb") as input_file:
            for chunk in iter(lambda: input_file.read(1024 * 1024), b""): output.write(chunk)
            output.flush(); os.fchmod(output.fileno(), 0o755); os.fchown(output.fileno(), 0, 0); os.fsync(output.fileno())
        os.link(temporary, target, follow_symlinks=False); os.unlink(temporary); sync_dir(target.parent)
    finally:
        try: os.unlink(temporary)
        except FileNotFoundError: pass

def signal_handler(_signum, _frame): raise RunnerTerminated("runner was terminated")

def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", required=True); parser.add_argument("--attempt", required=True, type=int)
    parser.add_argument("--task-id", required=True); parser.add_argument("--node-id", required=True)
    args = parser.parse_args()
    if args.attempt < 1 or not re.fullmatch(r"[0-9a-f]{64}", args.spec) or not re.fullmatch(r"rex_[0-9a-f]{16}", args.task_id) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", args.node_id): raise RunnerError("runner identity is invalid")
    if os.geteuid() != 0 or os.uname().sysname != "Linux" or os.uname().machine != "x86_64": raise RunnerError("runner platform is invalid")
    secure_meta(Path(__file__), 0o700)
    if sha256_file(__file__) != args.spec: raise RunnerError("runner digest is invalid")
    ensure_dir(ROOT, 0o700); spec_dir = ROOT / args.spec; ensure_dir(spec_dir, 0o700)
    lock_fd = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try: fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError: os.close(lock_fd); raise RunnerError("another prerequisite runner is active") from None
    args.boot_id = boot_id(); args.start_ticks = process_start_ticks(os.getpid())
    result_path = spec_dir / "result-v3.json"; before = default_snapshot(); after = before
    temporaries = []; transaction_written = False; cli_path = daemon_path = ""
    signal.signal(signal.SIGTERM, signal_handler); signal.signal(signal.SIGINT, signal_handler); signal.signal(signal.SIGALRM, signal_handler)
    signal.alarm(WORK_DEADLINE)
    try:
        cleanup_temporaries(ROOT, (".vpsagg-transaction-v3.json-v3.",))
        cleanup_temporaries(spec_dir, (".vpsagg-result-v3.json-v3.", ".vpsagg-archive-v3.", ".vpsagg-extract-v3."))
        if not restore_transaction(): raise RunnerError("an earlier prerequisite rollback is incomplete")
        atomic_json(spec_dir, result_path.name, marker("running", args, before, before, True))
        deadline = time.monotonic() + WORK_DEADLINE
        archive_file = archive_path(spec_dir, deadline)
        with tarfile.open(archive_file, "r:gz") as archive:
            prefix = "tailscale_%s_amd64/" % VERSION
            cli_source = extract_member(archive, prefix + "tailscale", CLI_SHA, spec_dir, temporaries)
            daemon_source = extract_member(archive, prefix + "tailscaled", DAEMON_SHA, spec_dir, temporaries)
        secure_meta(CONFIG.parent, 0o755, directory=True)
        cli, daemon, cli_created, daemon_created = plan_binaries()
        config_created, config_migrated_v1 = plan_config()
        old_ip = IP_FORWARD.read_text("ascii").strip()
        if old_ip not in ("0", "1"): raise RunnerError("the forwarding state is invalid")
        tx = {"archive_sha256": ARCHIVE_SHA, "cli_created": cli_created, "config_created": config_created, "config_migrated_v1": config_migrated_v1, "config_sha256": CONFIG_SHA, "daemon_created": daemon_created, "format": PROTOCOL, "legacy_config_sha256": LEGACY_CONFIG_SHA, "old_ip_forward": old_ip, "tailscale_sha256": CLI_SHA, "tailscaled_sha256": DAEMON_SHA}
        atomic_json(ROOT, TRANSACTION.name, tx); transaction_written = True
        if cli_created: publish_binary(cli_source, cli)
        if daemon_created: publish_binary(daemon_source, daemon)
        if config_created: atomic_bytes(CONFIG.parent, CONFIG.name, CONFIG_BYTES, 0o644, replace=False)
        elif config_migrated_v1: atomic_bytes(CONFIG.parent, CONFIG.name, CONFIG_BYTES, 0o644)
        IP_FORWARD.write_text("1\n", encoding="ascii")
        secure_meta(cli, 0o755); secure_meta(daemon, 0o755); secure_meta(CONFIG, 0o644)
        if sha256_file(cli) != CLI_SHA or sha256_file(daemon) != DAEMON_SHA or sha256_file(CONFIG) != CONFIG_SHA or IP_FORWARD.read_text("ascii").strip() != "1": raise RunnerError("prerequisite readback failed")
        cli_path, daemon_path = str(cli), str(daemon)
        after = default_snapshot()
        if before["layout"] != after["layout"] or (before["process_count"] == after["process_count"] == 0 and before["content"] != after["content"]): raise RunnerError("default Tailscale state changed during prerequisite provisioning")
        atomic_json(spec_dir, result_path.name, marker("committed", args, before, after, True, cli_path, daemon_path))
        os.unlink(TRANSACTION); transaction_written = False; sync_dir(ROOT)
    except BaseException:
        rollback_complete = restore_transaction() if transaction_written or os.path.lexists(TRANSACTION) else True
        try: after = default_snapshot()
        except BaseException: after = before
        try: atomic_json(spec_dir, result_path.name, marker("failed", args, before, after, rollback_complete, cli_path, daemon_path))
        except BaseException: pass
        raise
    finally:
        signal.alarm(0)
        for temporary in temporaries:
            try: os.unlink(temporary)
            except FileNotFoundError: pass
        fcntl.flock(lock_fd, fcntl.LOCK_UN); os.close(lock_fd)

if __name__ == "__main__":
    run()
'''
    return _render(
        template,
        {
            "PROTOCOL": PROTOCOL,
            "VERSION": TAILSCALE_VERSION,
            "ARCHIVE_SHA": TAILSCALE_ARCHIVE_SHA256,
            "ARCHIVE_SIZE": TAILSCALE_ARCHIVE_SIZE,
            "CLI_SHA": TAILSCALE_CLI_SHA256,
            "DAEMON_SHA": TAILSCALED_SHA256,
            "CONFIG_BYTES": SYSCTL_CONTENT,
            "CONFIG_SHA": SYSCTL_SHA256,
            "LEGACY_CONFIG_BYTES": LEGACY_SYSCTL_CONTENT,
            "LEGACY_CONFIG_SHA": LEGACY_SYSCTL_SHA256,
            "ARCHIVE_NAME": ARCHIVE_NAME,
            "BOOTSTRAP_PATH": BOOTSTRAP_PATH,
            "ROOT": REMOTE_STATE_ROOT,
            "NODE_ENV": REMOTE_NODE_ENV,
            "CONFIG": REMOTE_SYSCTL_CONFIG,
            "WORK_DEADLINE": RUNNER_WORK_DEADLINE_SECONDS,
            "SNAPSHOT_SOURCE": _RawTemplate(DEFAULT_SNAPSHOT_SOURCE),
        },
    )


PREREQUISITE_RUNNER = prerequisite_runner()
RUNNER_SHA256 = hashlib.sha256(PREREQUISITE_RUNNER.encode("utf-8")).hexdigest()
RUNNER_NAME = f"linux-overlay-prerequisite-v3-{RUNNER_SHA256}.py"
SPEC_SHA256 = RUNNER_SHA256
SYSTEMD_UNIT = f"vpsagg-overlay-prerequisite-{SPEC_SHA256[:16]}"


def _validate_timeout_budget() -> None:
    if not (
        LAUNCH_FETCH_MAX_SECONDS
        + SYSTEMD_SUBMIT_TIMEOUT_SECONDS
        + LAUNCH_TIMEOUT_MARGIN_SECONDS
        < LAUNCH_TASK_TIMEOUT_SECONDS
    ):
        raise RuntimeError("launcher timeout budget is not strictly nested")
    if not (
        RUNNER_WORK_DEADLINE_SECONDS + RUNNER_ROLLBACK_MARGIN_SECONDS
        < RUNNER_RUNTIME_MAX_SECONDS
    ):
        raise RuntimeError("runner rollback margin is not strictly nested")
    if not 1 <= ATTEST_TASK_TIMEOUT_SECONDS <= 300:
        raise RuntimeError("attestation timeout is outside the Agent envelope")


_validate_timeout_budget()


def task_id_for_node(node_id: str, phase: str = "launch", attempt: int = 1) -> str:
    if (
        phase not in {"launch", "attest"}
        or not 1 <= attempt <= MAX_ATTEMPT
        or NODE_ID_PATTERN.fullmatch(node_id) is None
    ):
        raise ValueError("invalid prerequisite task phase or attempt")
    digest = hashlib.sha256(
        f"{PROTOCOL}\0{SPEC_SHA256}\0{node_id}\0{phase}\0{attempt}".encode("utf-8")
    ).hexdigest()
    return f"rex_{digest[:16]}"


def prerequisite_command(node_id: str, attempt: int) -> str:
    task_id = task_id_for_node(node_id, "launch", attempt)
    values = {
        "runner_name": RUNNER_NAME,
        "runner_sha": RUNNER_SHA256,
        "state_root": REMOTE_STATE_ROOT,
        "node_env": REMOTE_NODE_ENV,
        "bootstrap_path": BOOTSTRAP_PATH,
        "unit": SYSTEMD_UNIT,
        "fetch_timeout": LAUNCH_FETCH_MAX_SECONDS,
        "submit_timeout": SYSTEMD_SUBMIT_TIMEOUT_SECONDS,
        "runtime": RUNNER_RUNTIME_MAX_SECONDS,
        "runner": f"{REMOTE_STATE_ROOT}/{SPEC_SHA256}/runner.py",
        "attempt": attempt,
        "task_id": task_id,
        "node_id": node_id,
    }
    quoted = {key: shlex.quote(str(value)) for key, value in values.items()}
    command = f'''set -euo pipefail
umask 077
[ "$(id -u)" -eq 0 ] && [ "$(uname -s)" = Linux ] && [ "$(uname -m)" = x86_64 ]
for c in curl sha256sum install rm mktemp stat find cut chmod chown ln systemctl systemd-run timeout python3 readlink; do command -v "$c" >/dev/null; done
env_file={quoted["node_env"]}
[ -f "$env_file" ] && [ ! -L "$env_file" ] && [ "$(stat -c %u "$env_file")" = 0 ]
[ "$(stat -c '%u:%g:%a:%h' "$env_file")" = 0:0:600:1 ]
. "$env_file"
control_url="${{CONTROL_PLANE_URL:-}}"
unset NODE_TOKEN VPSAGG_NODE_TOKEN VPSAGG_ENROLLMENT_KEY VPSAGG_API_KEY CONTROL_PLANE_URL
[[ "$control_url" =~ ^https://[A-Za-z0-9.-]+(:[0-9]{{1,5}})?/api$ ]]
origin="${{control_url%/api}}"
root={quoted["state_root"]}
spec={quoted["runner_sha"]}
spec_dir="$root/$spec"
bootstrap_path={quoted["bootstrap_path"]}
runner_name={quoted["runner_name"]}
for pair in "$root:700" "$spec_dir:700"; do
  path="${{pair%:*}}"; mode="${{pair##*:}}"
  if [ -e "$path" ] || [ -L "$path" ]; then
    [ -d "$path" ] && [ ! -L "$path" ] && [ "$(stat -c '%u:%g:%a' "$path")" = "0:0:$mode" ]
  else
    install -d -o root -g root -m "$mode" "$path"
  fi
done
runner={quoted["runner"]}
if [ -e "$runner" ] || [ -L "$runner" ]; then
  [ -f "$runner" ] && [ ! -L "$runner" ] && [ "$(stat -c '%u:%g:%a:%h' "$runner")" = 0:0:700:1 ]
  [ "$(sha256sum "$runner" | cut -d' ' -f1)" = "$spec" ]
else
  tmp=$(mktemp "$spec_dir/.runner.XXXXXX")
  cleanup() {{ rm -f -- "$tmp"; }}
  trap cleanup EXIT
  curl -fsS --proto '=https' --tlsv1.2 --connect-timeout 4 --max-time {quoted["fetch_timeout"]} "$origin$bootstrap_path/$runner_name" >"$tmp"
  [ "$(sha256sum "$tmp" | cut -d' ' -f1)" = "$spec" ]
  chmod 0700 "$tmp"; chown root:root "$tmp"
  ln "$tmp" "$runner"
  rm -f -- "$tmp"; trap - EXIT
fi
unit={quoted["unit"]}
state=$(systemctl is-active "$unit.service" 2>/dev/null || true)
case "$state" in active|activating|reloading) printf '{{"accepted":true,"already_running":true,"unit":"%s","spec_sha256":"%s"}}\n' "$unit" "$spec"; exit 0;; esac
systemctl reset-failed "$unit.service" >/dev/null 2>&1 || true
py=$(command -v python3)
[ -n "$py" ]; py=$(readlink -f "$py")
[ "${{py#/}}" != "$py" ] && [ -f "$py" ] && [ ! -L "$py" ] && [ "$(stat -c '%u:%g:%a' "$py")" = 0:0:755 ]
if ! timeout {quoted["submit_timeout"]}s systemd-run --unit="$unit" --collect --service-type=exec --property=RuntimeMaxSec={quoted["runtime"]}s --property=TimeoutStopSec=45s --property=KillMode=control-group --property=UMask=0077 --property=NoNewPrivileges=yes --property=PrivateTmp=yes --property=ProtectHome=yes "$py" -I "$runner" --spec "$spec" --attempt {quoted["attempt"]} --task-id {quoted["task_id"]} --node-id {quoted["node_id"]} >/dev/null; then
  state=$(systemctl is-active "$unit.service" 2>/dev/null || true)
  case "$state" in active|activating|reloading) :;; *) exit 75;; esac
fi
printf '{{"accepted":true,"already_running":false,"unit":"%s","spec_sha256":"%s","attempt":%s}}\n' "$unit" "$spec" {quoted["attempt"]}
'''
    if len(command.encode("utf-8")) > 4000:
        raise RuntimeError("fixed prerequisite launcher exceeds 4000 bytes")
    return command


def _attestation_python(node_id: str, attempt: int) -> str:
    launch_task_id = task_id_for_node(node_id, "launch", attempt)
    expected_output = attestation_output(node_id, attempt)
    template = r'''from __future__ import annotations
import hashlib, json, os, re, stat
from pathlib import Path
PROTOCOL=@@PROTOCOL@@; SPEC=@@SPEC@@; ROOT=Path(@@ROOT@@); CONFIG=Path(@@CONFIG@@)
CONFIG_SHA=@@CONFIG_SHA@@; CLI_SHA=@@CLI_SHA@@; DAEMON_SHA=@@DAEMON_SHA@@
NODE=@@NODE@@; ATTEMPT=@@ATTEMPT@@; LAUNCH_TASK=@@LAUNCH_TASK@@; OUTPUT=@@OUTPUT@@
@@SNAPSHOT_SOURCE@@
def fail(message): raise RuntimeError(message)
def meta(path, mode, directory=False):
    st=os.lstat(path); good=stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)
    if not good or stat.S_ISLNK(st.st_mode) or st.st_uid or st.st_gid or stat.S_IMODE(st.st_mode)!=mode or (not directory and st.st_nlink!=1): fail("unsafe metadata")
    return st
def digest(path):
    value=hashlib.sha256()
    with open(path,"rb") as source:
        for chunk in iter(lambda:source.read(1048576),b""): value.update(chunk)
    return value.hexdigest()
def unique(items):
    value={}
    for key,item in items:
        if key in value: fail("duplicate marker field")
        value[key]=item
    return value
meta(ROOT,0o700,True); spec_dir=ROOT/SPEC; meta(spec_dir,0o700,True)
if os.path.lexists(ROOT/"transaction-v3.json"): fail("transaction remains")
result=spec_dir/"result-v3.json"; result_meta=meta(result,0o600)
if not 0<result_meta.st_size<=8192: fail("marker bound")
raw=result.read_bytes()
marker=json.loads(raw.decode("ascii"),object_pairs_hook=unique)
if raw!=(json.dumps(marker,sort_keys=True,separators=(",",":"),ensure_ascii=True)+"\n").encode("ascii"): fail("marker canonical form")
fixed={"format":PROTOCOL,"outcome":"committed","runner_sha256":SPEC,"archive_sha256":@@ARCHIVE_SHA@@,"tailscale_sha256":CLI_SHA,"tailscaled_sha256":DAEMON_SHA,"config_sha256":CONFIG_SHA,"tailscale_version":@@VERSION@@,"node_id":NODE,"attempt":ATTEMPT,"launch_task_id":LAUNCH_TASK,"rollback_complete":True}
dynamic={"boot_id","default_content_after","default_content_before","default_layout_after","default_layout_before","default_processes_after","default_processes_before","runner_pid","runner_start_ticks","tailscale_path","tailscaled_path"}
if set(marker)!=set(fixed)|dynamic: fail("marker schema")
for key,value in fixed.items():
    if marker.get(key)!=value or type(marker.get(key)) is not type(value): fail("marker identity")
boot=Path("/proc/sys/kernel/random/boot_id").read_text("ascii").strip()
if marker.get("boot_id")!=boot: fail("stale boot marker")
pid=marker.get("runner_pid"); ticks=marker.get("runner_start_ticks")
if type(pid) is not int or type(ticks) is not int or pid<1 or ticks<1: fail("runner identity")
try:
    process=Path("/proc/%d/stat"%pid).read_text("ascii").rsplit(")",1)[1].split()
    if int(process[19])==ticks and process[0] not in ("Z","X"): fail("runner remains active")
except FileNotFoundError: pass
runner=spec_dir/"runner.py"; meta(runner,0o700)
if digest(runner)!=SPEC: fail("runner drift")
for key,expected in (("tailscale_path",CLI_SHA),("tailscaled_path",DAEMON_SHA)):
    path=Path(marker.get(key,""))
    if not path.is_absolute(): fail("binary path")
    meta(path,0o755)
    if digest(path)!=expected: fail("binary digest")
meta(CONFIG,0o644)
if digest(CONFIG)!=CONFIG_SHA or Path("/proc/sys/net/ipv4/ip_forward").read_text("ascii").strip()!="1": fail("forwarding drift")
for name in ("default_content_before","default_content_after","default_layout_before","default_layout_after"):
    if not re.fullmatch(r"[0-9a-f]{64}",marker.get(name,"")): fail("snapshot identity")
if type(marker.get("default_processes_before")) is not int or type(marker.get("default_processes_after")) is not int or marker["default_processes_before"]<0 or marker["default_processes_after"]<0: fail("snapshot process count")
if marker["default_layout_before"]!=marker["default_layout_after"]: fail("default layout changed")
if marker.get("default_processes_before")==marker.get("default_processes_after")==0 and marker["default_content_before"]!=marker["default_content_after"]: fail("default state changed")
current=default_snapshot()
if current["layout"]!=marker["default_layout_after"]: fail("default state/socket layout drift")
print(OUTPUT,end="")
'''
    return _render(
        template,
        {
            "PROTOCOL": PROTOCOL,
            "SPEC": SPEC_SHA256,
            "ROOT": REMOTE_STATE_ROOT,
            "CONFIG": REMOTE_SYSCTL_CONFIG,
            "CONFIG_SHA": SYSCTL_SHA256,
            "CLI_SHA": TAILSCALE_CLI_SHA256,
            "DAEMON_SHA": TAILSCALED_SHA256,
            "NODE": node_id,
            "ATTEMPT": attempt,
            "LAUNCH_TASK": launch_task_id,
            "OUTPUT": expected_output,
            "SNAPSHOT_SOURCE": _RawTemplate(DEFAULT_SNAPSHOT_SOURCE),
            "ARCHIVE_SHA": TAILSCALE_ARCHIVE_SHA256,
            "VERSION": TAILSCALE_VERSION,
        },
    )


def attestation_output(node_id: str, attempt: int) -> str:
    return json.dumps(
        {
            "attempt": attempt,
            "attested": True,
            "node_id": node_id,
            "spec_sha256": SPEC_SHA256,
        },
        sort_keys=True,
        separators=(",", ":"),
    ) + "\n"


RESULT_MARKER_DYNAMIC_FIELDS = frozenset(
    {
        "boot_id",
        "default_content_after",
        "default_content_before",
        "default_layout_after",
        "default_layout_before",
        "default_processes_after",
        "default_processes_before",
        "runner_pid",
        "runner_start_ticks",
        "tailscale_path",
        "tailscaled_path",
    }
)


def _validate_marker_payload(
    payload: bytes,
    *,
    node_id: str,
    attempt: int,
    boot_id: str,
) -> dict[str, object]:
    if not payload or len(payload) > 8192:
        raise ValueError("result marker is outside its size bound")

    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("result marker contains a duplicate field")
            result[key] = value
        return result

    try:
        marker = json.loads(payload.decode("ascii"), object_pairs_hook=unique)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("result marker is not canonical JSON") from exc
    if not isinstance(marker, dict) or (
        json.dumps(marker, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        + "\n"
    ).encode("ascii") != payload:
        raise ValueError("result marker is not canonical JSON")
    fixed: dict[str, object] = {
        "archive_sha256": TAILSCALE_ARCHIVE_SHA256,
        "attempt": attempt,
        "boot_id": boot_id,
        "config_sha256": SYSCTL_SHA256,
        "format": PROTOCOL,
        "launch_task_id": task_id_for_node(node_id, "launch", attempt),
        "node_id": node_id,
        "outcome": "committed",
        "rollback_complete": True,
        "runner_sha256": SPEC_SHA256,
        "tailscale_sha256": TAILSCALE_CLI_SHA256,
        "tailscale_version": TAILSCALE_VERSION,
        "tailscaled_sha256": TAILSCALED_SHA256,
    }
    expected_fields = set(fixed) | RESULT_MARKER_DYNAMIC_FIELDS
    if set(marker) != expected_fields:
        raise ValueError("result marker schema is invalid")
    for key, expected in fixed.items():
        if marker[key] != expected or type(marker[key]) is not type(expected):
            raise ValueError("result marker identity is invalid")
    for key in (
        "default_content_after",
        "default_content_before",
        "default_layout_after",
        "default_layout_before",
    ):
        if not isinstance(marker[key], str) or not re.fullmatch(
            r"[0-9a-f]{64}", marker[key]
        ):
            raise ValueError("result marker snapshot is invalid")
    for key in (
        "default_processes_after",
        "default_processes_before",
        "runner_pid",
        "runner_start_ticks",
    ):
        if type(marker[key]) is not int or int(marker[key]) < (1 if key.startswith("runner_") else 0):
            raise ValueError("result marker integer is invalid")
    for key in ("tailscale_path", "tailscaled_path"):
        if not isinstance(marker[key], str) or not marker[key].startswith("/"):
            raise ValueError("result marker binary path is invalid")
    if marker["default_layout_before"] != marker["default_layout_after"]:
        raise ValueError("default Tailscale layout changed")
    if (
        marker["default_processes_before"]
        == marker["default_processes_after"]
        == 0
        and marker["default_content_before"] != marker["default_content_after"]
    ):
        raise ValueError("inactive default Tailscale state changed")
    return marker


def attestation_command(node_id: str, attempt: int) -> str:
    source = _attestation_python(node_id, attempt)
    payload = base64.b64encode(gzip.compress(source.encode("utf-8"), mtime=0)).decode("ascii")
    command = (
        "set -eu\n"
        "command -v python3 >/dev/null\n"
        "python3 -I - <<'VPSAGG_ATTEST'\n"
        "import base64,gzip\n"
        f"exec(compile(gzip.decompress(base64.b64decode({payload!r})),"
        "'<vpsagg-overlay-attestation>','exec'))\n"
        "VPSAGG_ATTEST\n"
    )
    if len(command.encode("utf-8")) > 4000:
        raise RuntimeError("fixed prerequisite attestation exceeds 4000 bytes")
    return command


def _assert_read_only_attestation(source: str) -> None:
    tree = ast.parse(source)
    forbidden_imports = {"subprocess"}
    forbidden_calls = {
        "write_bytes", "write_text", "unlink", "rename", "replace",
        "remove", "mkdir", "makedirs", "rmdir", "system", "popen",
    }
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = {alias.name.split(".", 1)[0] for alias in node.names}
            if names & forbidden_imports:
                raise RuntimeError("attestation imports a process API")
        if isinstance(node, ast.Call):
            name = None
            if isinstance(node.func, ast.Name):
                name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                name = node.func.attr
            if name in forbidden_calls:
                raise RuntimeError("attestation contains a filesystem mutation API")
            if name == "open":
                mode = None
                if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                    mode = node.args[1].value
                for keyword in node.keywords:
                    if keyword.arg == "mode" and isinstance(keyword.value, ast.Constant):
                        mode = keyword.value.value
                if mode is not None and any(marker in str(mode) for marker in "wax+"):
                    raise RuntimeError("attestation opens a file for mutation")


_assert_read_only_attestation(_attestation_python("node-review", 1))


def command_for_phase(node_id: str, phase: str, attempt: int) -> str:
    return (
        prerequisite_command(node_id, attempt)
        if phase == "launch"
        else attestation_command(node_id, attempt)
    )


def timeout_for_phase(phase: str) -> int:
    return LAUNCH_TASK_TIMEOUT_SECONDS if phase == "launch" else ATTEST_TASK_TIMEOUT_SECONDS


def creator_for_phase(phase: str) -> str:
    return LAUNCH_TASK_CREATOR if phase == "launch" else ATTEST_TASK_CREATOR


def _task_matches(
    task: RemoteExecTaskORM,
    node_id: str,
    phase: str = "launch",
    attempt: int = 1,
) -> bool:
    return bool(
        task.task_id == task_id_for_node(node_id, phase, attempt)
        and task.node_id == node_id
        and task.command == command_for_phase(node_id, phase, attempt)
        and task.timeout_seconds == timeout_for_phase(phase)
        and task.created_by == creator_for_phase(phase)
        and task.managed_enrollment_id is None
    )


def _attestation_succeeded(task: RemoteExecTaskORM, node_id: str, attempt: int) -> bool:
    output = attestation_output(node_id, attempt)
    expected_digest = hashlib.sha256(
        json.dumps(
            {"error": None, "exit_code": 0, "stderr": None, "stdout": output},
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return bool(
        _task_matches(task, node_id, "attest", attempt)
        and task.status == "finished"
        and task.exit_code == 0
        and task.stdout == output
        and not task.stderr
        and not task.error
        and task.result_digest == expected_digest
        and isinstance(task.claim_token_hash, str)
        and re.fullmatch(r"[0-9a-f]{64}", task.claim_token_hash)
        and task.started_at is not None
        and task.finished_at is not None
        and task.claim_expires_at is not None
        and task.created_at <= task.started_at <= task.finished_at
        and task.claim_expires_at > task.finished_at
    )


def _task_result(
    task: RemoteExecTaskORM,
    node_id: str,
    phase: str,
    attempt: int,
) -> dict[str, object]:
    result: dict[str, object] = {
        "task_id": task.task_id,
        "phase": phase,
        "attempt": attempt,
        "status": task.status,
        "exit_code": task.exit_code,
        "attested": _attestation_succeeded(task, node_id, attempt) if phase == "attest" else False,
    }
    if task.status == "finished" and (
        task.exit_code != 0 or (phase == "attest" and not result["attested"])
    ):
        result["retry_attempt"] = attempt + 1
    return result


def _read_authoritative_payload(
    path: Path,
    expected_sha256: str,
    *,
    expected_size: int | None = None,
) -> bytes:
    descriptor = os.open(
        path,
        os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
    )
    try:
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != 0
            or metadata.st_gid != 0
            or stat.S_IMODE(metadata.st_mode) != 0o644
            or metadata.st_nlink != 1
            or (expected_size is not None and metadata.st_size != expected_size)
        ):
            raise RuntimeError("bootstrap source is not authoritative")
        digest = hashlib.sha256()
        chunks: list[bytes] = []
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
            digest.update(chunk)
        payload = b"".join(chunks)
        if digest.hexdigest() != expected_sha256:
            raise RuntimeError("bootstrap source digest is invalid")
        return payload
    finally:
        os.close(descriptor)


def _open_bootstrap_directory() -> int:
    descriptor = os.open(
        BOOTSTRAP_DIR,
        os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
    )
    metadata = os.fstat(descriptor)
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != 0
        or metadata.st_gid != 0
        or stat.S_IMODE(metadata.st_mode) != 0o755
    ):
        os.close(descriptor)
        raise RuntimeError("bootstrap artifact directory is not authoritative")
    return descriptor


def _stage_payload(
    directory_fd: int,
    name: str,
    payload: bytes,
    expected_sha256: str,
) -> None:
    try:
        existing = os.open(
            name,
            os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory_fd,
        )
    except FileNotFoundError:
        existing = None
    if existing is not None:
        try:
            metadata = os.fstat(existing)
            digest = hashlib.sha256()
            for chunk in iter(lambda: os.read(existing, 1024 * 1024), b""):
                digest.update(chunk)
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_uid != 0
                or metadata.st_gid != 0
                or stat.S_IMODE(metadata.st_mode) != 0o644
                or metadata.st_nlink != 1
                or digest.hexdigest() != expected_sha256
            ):
                raise RuntimeError("staged bootstrap artifact identity drifted")
            return
        finally:
            os.close(existing)
    temporary = f".{name}.{uuid4().hex}.tmp"
    descriptor = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
        dir_fd=directory_fd,
    )
    try:
        view = memoryview(payload)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("short bootstrap artifact write")
            view = view[written:]
        os.fchmod(descriptor, 0o644)
        os.fchown(descriptor, 0, 0)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    try:
        if hashlib.sha256(payload).hexdigest() != expected_sha256:
            raise RuntimeError("bootstrap payload digest is invalid")
        os.link(
            temporary,
            name,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
            follow_symlinks=False,
        )
        os.unlink(temporary, dir_fd=directory_fd)
        os.fsync(directory_fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory_fd)
        except FileNotFoundError:
            pass


def stage_bootstrap_artifacts() -> None:
    archive_payload = _read_authoritative_payload(
        ARCHIVE_SOURCE,
        TAILSCALE_ARCHIVE_SHA256,
        expected_size=TAILSCALE_ARCHIVE_SIZE,
    )
    runner_payload = PREREQUISITE_RUNNER.encode("utf-8")
    directory_fd = _open_bootstrap_directory()
    try:
        _stage_payload(
            directory_fd,
            ARCHIVE_NAME,
            archive_payload,
            TAILSCALE_ARCHIVE_SHA256,
        )
        _stage_payload(
            directory_fd,
            RUNNER_NAME,
            runner_payload,
            RUNNER_SHA256,
        )
    finally:
        os.close(directory_fd)


async def queue(node_id: str, phase: str = "launch", attempt: int = 1) -> dict[str, object]:
    async with async_session_factory() as session:
        repository = RemoteExecRepository(session)
        await repository.lock_managed_onboarding_gate()
        node = await NodeRepository(session).get_by_node_id_for_update(node_id)
        now = datetime.utcnow()
        status = str(
            getattr(getattr(node, "status", None), "value", getattr(node, "status", ""))
        )
        if not (
            node is not None
            and status
            in {
                NodeStatus.ENABLED.value,
                NodeStatus.HEALTHY.value,
                NodeStatus.DEGRADED.value,
            }
            and (settings.remote_exec.enabled or phase == "attest")
            and node.remote_exec_enabled
            and (node.auto_update_enabled or phase == "attest")
            and node.access_token_hash
            and node.access_token_revoked_at is None
            and node.last_heartbeat_at is not None
            and node.last_heartbeat_at
            > now - timedelta(seconds=settings.heartbeat.timeout_seconds)
        ):
            raise RuntimeError("node is not eligible for prerequisite work")
        task_id = task_id_for_node(node_id, phase, attempt)
        existing = (
            await session.execute(
                select(RemoteExecTaskORM)
                .where(RemoteExecTaskORM.task_id == task_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if existing is not None:
            if not _task_matches(existing, node_id, phase, attempt):
                raise RuntimeError("prerequisite task identity drifted")
            return _task_result(existing, node_id, phase, attempt)
        other_queued = await session.scalar(
            select(RemoteExecTaskORM.task_id)
            .where(
                RemoteExecTaskORM.node_id == node_id,
                RemoteExecTaskORM.status.in_(("queued", "running")),
            )
            .limit(1)
        )
        if other_queued is not None:
            raise RuntimeError("node already has queued or running remote work")
        task = RemoteExecTaskORM(
            task_id=task_id,
            node_id=node_id,
            command=command_for_phase(node_id, phase, attempt),
            status="queued",
            timeout_seconds=timeout_for_phase(phase),
            created_by=creator_for_phase(phase),
            managed_enrollment_id=None,
        )
        session.add(task)
        await session.flush()
        await commit_with_mutation_audit(session)
        return _task_result(task, node_id, phase, attempt)


async def run() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--node-id", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--execute", action="store_true", help="launch the detached writer")
    mode.add_argument("--attest", action="store_true", help="queue the read-only completion gate")
    parser.add_argument("--attempt", type=int, default=1)
    args = parser.parse_args()
    if not 1 <= args.attempt <= MAX_ATTEMPT:
        parser.error(f"--attempt must be between 1 and {MAX_ATTEMPT}")
    if NODE_ID_PATTERN.fullmatch(args.node_id) is None:
        parser.error("--node-id is outside the managed node identity format")
    require_local_root()
    await prepare_database()
    phase = "attest" if args.attest else "launch"
    request_token = bind_request_id(f"req_overlay_prerequisite_{phase}_{uuid4().hex}")
    audit_tokens = initialize_audit_context(
        "POST", f"/internal/managed-node-onboarding/linux-overlay-prerequisite/{phase}"
    )
    bind_audit_principal(
        LAUNCH_TASK_CREATOR,
        "local_root",
        roles=("platform_admin", "system"),
    )
    try:
        with LocalRunnerLock():
            if phase == "launch":
                stage_bootstrap_artifacts()
            result = await queue(args.node_id, phase, args.attempt)
        print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    finally:
        reset_audit_context(audit_tokens)
        reset_request_id(request_token)
        await engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
