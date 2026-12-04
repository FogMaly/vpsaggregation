#!/usr/bin/env python3
"""Deploy dynamic chunk scheduling, realtime chunk progress and Provider keep-alive.

Targets, in rollout order:

  control-plane  154.40.36.86: transfer API/service/events + agent modules it serves.
  nas            Synology consumer: consumer_downloader.py only.
  provider       one overseas Provider: keep-alive provider_server.py.

Every target is checked against the file it expects to replace, backed up,
compiled, installed, restarted and verified; a failed start rolls back.  Each
run prints a diff first and changes nothing without --apply.

Uses standard OpenSSH (`ssh` / `scp`) only, never a local proxy, and carries no
secrets.  The frontend label change ships with the existing
deploy_v_fogidc_ui_and_nodes.py --skip-nodes after `npm run build`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess
import tarfile
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTROL_PLANE_FILES = [
    "control-plane/app/models/transfer.py",
    "control-plane/app/services/transfer_service.py",
    "control-plane/app/core/transfer_events.py",
    "control-plane/app/api/routes/transfers.py",
    "control-plane/app/agent/consumer_downloader.py",
    "control-plane/app/agent/provider_server.py",
]
PROVIDER_FILE = "control-plane/app/agent/provider_server.py"
NAS_CONSUMER_SOURCE = "control-plane/app/agent/consumer_downloader.py"
NAS_CONSUMER_SHA256 = "fa2f458ed38ef901c526ba0bc40144b90312e2165e34501701507d0a6c6b1e13"
# Verified NAS releases through the desktop upload rollout.
NAS_EXPECTED_SHA256 = "|".join((
    "f521b40b14e2552f35896971ec34980a324e638f34a2cc497307a5a74a294eef",
    "cf7a4f9c002a884afd6e10f79304fb38b7f2a5e6dff4a967abfda54115905339",
    "5e3ec9e6347586f9de75c6e4d98a7c514894ca85bfaafa8cfc3bf727d69e528f",
    "da19ccedcc35493024045e745f0fa08c06060fbc46bf32e3932a81d9fe86a07e",
))
PROVIDER_EXPECTED_SHA256 = "22fd64631b7562493e8f231fd02fcea18e5b1905b5d5028c15d301898b256a11"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ssh_options(args: argparse.Namespace) -> list[str]:
    options = [
        "-o", "ConnectTimeout=10",
        "-o", "ProxyCommand=none", "-o", "ProxyJump=none",
    ]
    if args.identity:
        options += ["-i", args.identity, "-o", "IdentitiesOnly=yes"]
    if args.batch:
        options += ["-o", "BatchMode=yes"]
    return options


def run_remote(args: argparse.Namespace, script: str) -> None:
    # Bytes, not text mode: Windows would turn every newline into CRLF.
    subprocess.run(
        ["ssh", "-p", str(args.port), *ssh_options(args), f"{args.user}@{args.host}", "bash -s"],
        input=script.encode("utf-8"),
        check=True,
    )


def upload(args: argparse.Namespace, files: list[str], remote_path: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        bundle = Path(tmp) / "bundle.tar.gz"
        with tarfile.open(bundle, "w:gz") as archive:
            for rel in files:
                archive.add(REPO_ROOT / rel, arcname=rel)
        subprocess.run(
            ["scp", "-P", str(args.port), *ssh_options(args), str(bundle), f"{args.user}@{args.host}:{remote_path}"],
            check=True,
        )


def stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def sudo_prefix(args: argparse.Namespace) -> str:
    return "" if args.user == "root" else "sudo -n "


def deploy_control_plane(args: argparse.Namespace) -> None:
    digests = {rel: sha256_file(REPO_ROOT / rel) for rel in CONTROL_PLANE_FILES}
    run_id = stamp()
    remote_tmp = f"/tmp/vpsagg-dynamic-chunks-{run_id}.tar.gz"
    backup_dir = f"/var/backups/vpsaggregation/pre-dynamic-chunks-{run_id}"
    upload(args, CONTROL_PLANE_FILES, remote_tmp)
    files = " ".join(shlex.quote(rel) for rel in CONTROL_PLANE_FILES)
    script = f"""set -euo pipefail
umask 077
STAGE="$(mktemp -d)"
install_started=0
cleanup() {{
    rc=$?
    trap - EXIT
    if [ "$rc" -ne 0 ] && [ "$install_started" -eq 1 ]; then
        echo 'Reverting backend files after failed deployment' >&2
        (cd {shlex.quote(backup_dir)} && sha256sum -c SHA256SUMS) && \\
            tar -xzf {shlex.quote(backup_dir)}/backend-backup.tar.gz -C /opt/vpsaggregation && \\
            systemctl restart vpsaggregation-control-plane.service vpsaggregation-worker.service || \\
            echo 'Backend rollback requires manual verification' >&2
    fi
    rm -rf "$STAGE" {shlex.quote(remote_tmp)}
    exit "$rc"
}}
trap cleanup EXIT
tar -xzf {shlex.quote(remote_tmp)} -C "$STAGE"
VENV_PY=/opt/vpsaggregation/control-plane/.venv/bin/python
[ -x "$VENV_PY" ] || VENV_PY=/opt/vpsaggregation/venv/bin/python
"$VENV_PY" - "$STAGE" <<'PYEOF'
import hashlib, json, py_compile, sys
from pathlib import Path
expected = json.loads({json.dumps(digests)!r})
stage = Path(sys.argv[1])
for rel, want in expected.items():
    path = stage / rel
    if hashlib.sha256(path.read_bytes()).hexdigest() != want:
        raise RuntimeError(f"SHA mismatch for {{rel}}")
    py_compile.compile(str(path), doraise=True)
print(f"Verified {{len(expected)}} modules (SHA-256 + py_compile)")
PYEOF
echo "== Changes against the live files (review before --apply)"
for rel in {files}; do
    echo "--- $rel: $(diff -u "/opt/vpsaggregation/$rel" "$STAGE/$rel" | grep -cE '^[-+][^-+]' || true) changed lines"
done
if [ {int(args.show_diff)} -eq 1 ]; then
    for rel in {files}; do diff -u "/opt/vpsaggregation/$rel" "$STAGE/$rel" || true; done
fi
if [ {int(args.apply)} -ne 1 ]; then
    echo "DRY RUN: nothing installed (rerun with --apply)"
    exit 0
fi
mkdir -p {shlex.quote(backup_dir)}
chmod 0700 {shlex.quote(backup_dir)}
tar -czf {shlex.quote(backup_dir)}/backend-backup.tar.gz -C /opt/vpsaggregation {files}
(cd {shlex.quote(backup_dir)} && tar -tzf backend-backup.tar.gz >/dev/null && sha256sum backend-backup.tar.gz > SHA256SUMS)
install_started=1
for rel in {files}; do
    install -m 0644 "$STAGE/$rel" "/opt/vpsaggregation/$rel.dynamic-new"
    mv -f "/opt/vpsaggregation/$rel.dynamic-new" "/opt/vpsaggregation/$rel"
    cmp -s "$STAGE/$rel" "/opt/vpsaggregation/$rel"
done
systemctl restart vpsaggregation-control-plane.service vpsaggregation-worker.service
for attempt in $(seq 1 20); do
    curl -fsS --max-time 3 http://127.0.0.1:34011/ready >/dev/null && break
    sleep 2
done
curl -fsS --max-time 5 http://127.0.0.1:34011/ready >/dev/null
systemctl is-active vpsaggregation-control-plane.service vpsaggregation-worker.service
echo "DEPLOY_SUCCESS backup={backup_dir}"
"""
    run_remote(args, script)
    if args.apply:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"https://{args.domain}/health", timeout=10) as response:
            print("LIVE /health:", response.status, response.read().decode("utf-8"))


def deploy_provider(args: argparse.Namespace) -> None:
    run_id = stamp()
    remote_tmp = f"/tmp/fognas-provider-keepalive-{run_id}.tar.gz"
    backup_dir = f"/var/backups/fognas-provider-keepalive-{run_id}"
    want = sha256_file(REPO_ROOT / PROVIDER_FILE)
    upload(args, [PROVIDER_FILE], remote_tmp)
    sudo = sudo_prefix(args)
    script = f"""set -euo pipefail
APP=/opt/fognas-provider/app/agent
STAGE="$(mktemp -d)"
install_started=0
cleanup() {{
    rc=$?
    trap - EXIT
    if [ "$rc" -ne 0 ] && [ "$install_started" -eq 1 ]; then
        echo "ROLLBACK $(hostname): Provider deployment verification failed" >&2
        {sudo}install -o root -g root -m 0644 {shlex.quote(backup_dir)}/provider_server.py "$APP/provider_server.py" && \\
            {sudo}systemctl restart fognas-provider.service || echo 'Provider rollback requires manual verification' >&2
    fi
    rm -rf "$STAGE" {shlex.quote(remote_tmp)}
    exit "$rc"
}}
trap cleanup EXIT
tar -xzf {shlex.quote(remote_tmp)} -C "$STAGE"
NEW="$STAGE/{PROVIDER_FILE}"
[ "$(sha256sum "$NEW" | cut -d' ' -f1)" = {want} ]
live="$(sha256sum "$APP/provider_server.py" | cut -d' ' -f1)"
if [ "$live" = {want} ]; then echo "ALREADY_CURRENT $(hostname)"; exit 0; fi
if [ "$live" != {PROVIDER_EXPECTED_SHA256} ]; then
    echo "ABORT: $(hostname) runs an unexpected provider_server.py ($live)"; exit 3
fi
python3 -m py_compile "$NEW"
if [ {int(args.apply)} -ne 1 ]; then echo "DRY RUN OK $(hostname)"; exit 0; fi
{sudo}install -d -m 0700 {shlex.quote(backup_dir)}
{sudo}cp -p "$APP/provider_server.py" {shlex.quote(backup_dir)}/provider_server.py
install_started=1
{sudo}install -o root -g root -m 0644 "$NEW" "$APP/provider_server.py"
{sudo}rm -rf "$APP/__pycache__"
{sudo}systemctl restart fognas-provider.service
# The Provider synchronizes its inventory before it listens.
up=0
for attempt in $(seq 1 30); do
    if python3 -c 'import socket; socket.create_connection(("127.0.0.1", 18180), 2).close()' 2>/dev/null; then up=1; break; fi
    sleep 2
done
if [ "$up" -ne 1 ] || ! systemctl is-active --quiet fognas-provider.service; then
    echo "Provider listener failed to start" >&2
    exit 4
fi
python3 - <<'PYEOF'
import socket
with socket.create_connection(("127.0.0.1", 18180), timeout=5) as conn:
    conn.sendall(b"HEAD /agent/files/probe HTTP/1.1\\r\\nHost: probe\\r\\nRange: bytes=0-0\\r\\n\\r\\n")
    status = conn.recv(4096).decode("latin-1").split("\\r\\n")[0]
assert status.startswith("HTTP/1.1 401"), status
print("probe:", status)
PYEOF
systemctl is-active fognas-provider.service fognas-provider-tls.service
echo "DEPLOY_SUCCESS $(hostname) backup={backup_dir}"
"""
    run_remote(args, script)


def deploy_nas(args: argparse.Namespace) -> None:
    run_id = stamp()
    remote_tmp = f"/tmp/vpsagg-nas-consumer-{run_id}.tar.gz"
    backup_dir = f"/var/backups/vpsaggregation-nas/pre-dynamic-chunks-{run_id}"
    want = sha256_file(REPO_ROOT / NAS_CONSUMER_SOURCE)
    if want != NAS_CONSUMER_SHA256:
        raise SystemExit(f"{NAS_CONSUMER_SOURCE} changed ({want}); re-vet it before deploying")
    upload(args, [NAS_CONSUMER_SOURCE], remote_tmp)
    sudo = sudo_prefix(args)
    app_root = shlex.quote(args.app_root) if args.app_root else '""'
    script = f"""set -euo pipefail
SERVICE=vpsaggregation-nas-consumer.service
STAGE="$(mktemp -d)"
install_started=0
cleanup() {{
    rc=$?
    trap - EXIT
    if [ "$rc" -ne 0 ] && [ "$install_started" -eq 1 ]; then
        echo 'ROLLBACK: consumer startup verification failed' >&2
        {sudo}cp -p {shlex.quote(backup_dir)}/consumer_downloader.py "$TARGET" && \\
            {sudo}systemctl restart "$SERVICE" || echo 'Consumer rollback requires manual verification' >&2
    fi
    rm -rf "$STAGE" {shlex.quote(remote_tmp)}
    exit "$rc"
}}
trap cleanup EXIT
tar -xzf {shlex.quote(remote_tmp)} -C "$STAGE"
NEW="$STAGE/{NAS_CONSUMER_SOURCE}"
[ "$(sha256sum "$NEW" | cut -d' ' -f1)" = {want} ]
ROOT={app_root}
if [ -z "$ROOT" ]; then
    # The live module is whichever copy holds the release this replaces.
    for dir in $(systemctl show -p WorkingDirectory "$SERVICE" | sed -n 's/^WorkingDirectory=//p') \\
               $(systemctl show -p ExecStart "$SERVICE" | sed -n 's/^ExecStart=//p' | grep -oE '/[^ ;]+' | xargs -r -n1 dirname | sort -u); do
        for candidate in "$dir" "$dir/.." "$dir/../.."; do
            file="$candidate/app/agent/consumer_downloader.py"
            if [ -f "$file" ] && sha256sum "$file" | grep -qE '^({NAS_EXPECTED_SHA256}|{want}) '; then
                ROOT="$(cd "$candidate" && pwd)"; break 2
            fi
        done
    done
fi
[ -n "$ROOT" ] || {{ echo "ABORT: cannot find the consumer app; pass --app-root"; systemctl cat $SERVICE; exit 3; }}
TARGET="$ROOT/app/agent/consumer_downloader.py"
live="$(sha256sum "$TARGET" | cut -d' ' -f1)"
if [ "$live" = {want} ]; then echo "ALREADY_CURRENT $TARGET"; exit 0; fi
echo "$live" | grep -qE '^({NAS_EXPECTED_SHA256})$' || {{ echo "ABORT: unexpected $TARGET ($live)"; exit 3; }}
PY="$(systemctl show -p ExecStart "$SERVICE" | sed -n 's/^ExecStart=//p' | grep -oE '/[^ ;]*python[0-9.]*' | head -n1)"
[ -n "$PY" ] || PY=python3
"$PY" -c 'import sys; print("consumer python", sys.version.split()[0])'
"$PY" -m py_compile "$NEW"
echo "target=$TARGET"
if [ {int(args.apply)} -ne 1 ]; then echo "DRY RUN OK"; exit 0; fi
{sudo}install -d -m 0700 {shlex.quote(backup_dir)}
{sudo}cp -p "$TARGET" {shlex.quote(backup_dir)}/consumer_downloader.py
install_started=1
{sudo}install -m 0644 "$NEW" "$TARGET.dynamic-new"
{sudo}mv -f "$TARGET.dynamic-new" "$TARGET"
{sudo}rm -rf "$ROOT/app/agent/__pycache__"
{sudo}systemctl restart $SERVICE
sleep 5
if ! systemctl is-active --quiet $SERVICE; then
    echo 'Consumer did not stay up' >&2
    {sudo}journalctl -u $SERVICE -n 30 --no-pager || true
    exit 4
fi
(cd "$ROOT" && "$PY" -c 'import app.agent.consumer_downloader as m; assert hasattr(m, "_ProviderLanes") and hasattr(m, "_split_point") and hasattr(m, "sanitize_output_filename"); print("import OK")')
systemctl is-active $SERVICE
echo "DEPLOY_SUCCESS backup={backup_dir}"
"""
    run_remote(args, script)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", choices=["control-plane", "nas", "provider"])
    parser.add_argument("--host", required=True)
    parser.add_argument("--user", default="root")
    parser.add_argument("--port", type=int, default=22)
    parser.add_argument("--identity", default="")
    parser.add_argument("--batch", action="store_true", help="non-interactive SSH (BatchMode=yes)")
    parser.add_argument("--apply", action="store_true", help="install; without it only verify and diff")
    parser.add_argument("--show-diff", action="store_true", help="control-plane: print full diffs")
    parser.add_argument("--app-root", default="", help="nas: directory that contains app/agent")
    parser.add_argument("--domain", default="v.fogidc.com")
    args = parser.parse_args()
    {"control-plane": deploy_control_plane, "nas": deploy_nas, "provider": deploy_provider}[args.target](args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
