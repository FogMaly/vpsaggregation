#!/usr/bin/env python3
"""Roll out the FogNAS desktop cloud drive backend and its Nginx locations.

Targets (control plane 154.40.36.86):

  control-plane  Install the control-plane modules below, restart
                 vpsaggregation-control-plane and vpsaggregation-worker, and
                 check /health and /ready.  Files are backed up first and
                 restored (with a restart) if any step fails.  Settings come
                 from the systemd drop-ins (CP_TRANSFER_DESKTOP_UPLOAD_DIR,
                 CP_TRANSFER_DESKTOP_UPLOAD_PUBLIC_BASE_URL,
                 CP_TRANSFER_PROVIDER_CA_FILE); the script only checks that
                 they are present and never edits .env.
  nginx          Make sure /home/web/conf.d/v.fogidc.com.conf routes
                 /api/desktop/uploads/ (32m bodies, no request buffering) and
                 /api/desktop/blob/ (no response buffering) with 600 s
                 timeouts.  Nginx runs in the `nginx` Docker container, so the
                 check and reload run there; a failed check restores the file.

Dry run by default: nothing changes remotely unless --apply is passed.
"""
from __future__ import annotations

import argparse
import shlex
import subprocess
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

CONTROL_PLANE_FILES = [
    "control-plane/app/core/config.py",
    "control-plane/app/models/transfer.py",
    "control-plane/app/services/transfer_service.py",
    "control-plane/app/services/node_service.py",
    "control-plane/app/services/desktop_upload_service.py",
    "control-plane/app/api/__init__.py",
    "control-plane/app/api/routes/transfers.py",
    "control-plane/app/api/routes/desktop.py",
    "control-plane/app/workers/__init__.py",
    "control-plane/app/agent/transfer_auth.py",
    "control-plane/app/agent/provider_server.py",
    "control-plane/app/agent/consumer_downloader.py",
]
SERVICES = ["vpsaggregation-control-plane.service", "vpsaggregation-worker.service"]
REQUIRED_ENV = [
    "CP_TRANSFER_DESKTOP_UPLOAD_DIR",
    "CP_TRANSFER_DESKTOP_UPLOAD_PUBLIC_BASE_URL",
    "CP_TRANSFER_PROVIDER_CA_FILE",
]
API_BASE = "http://127.0.0.1:34011"

NGINX_LIVE_CONF = "/home/web/conf.d/v.fogidc.com.conf"
NGINX_CONTAINER = "nginx"
NGINX_MARKER_START = "# BEGIN FOGNAS_DESKTOP_UPLOAD"
NGINX_MARKER_END = "# END FOGNAS_DESKTOP_UPLOAD"
# The server block already sets the shared proxy headers; these locations only
# change body size, buffering and timeouts for the two desktop paths.
NGINX_LOCATION_BLOCK = f"""    {NGINX_MARKER_START}
    location ^~ /api/desktop/uploads/ {{
        proxy_pass http://127.0.0.1:34011;
        client_max_body_size 32m;
        proxy_request_buffering off;
        proxy_buffering off;
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
    }}

    location ^~ /api/desktop/blob/ {{
        proxy_pass http://127.0.0.1:34011;
        proxy_buffering off;
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
    }}
    {NGINX_MARKER_END}
"""


def stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def ssh_options(args: argparse.Namespace) -> list[str]:
    options = [
        "-o", "ConnectTimeout=10",
        "-o", "ProxyCommand=none",
        "-o", "ProxyJump=none",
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


def patch_nginx_config_text(original: str, upstream_target: str | None = None) -> str:
    """Return the config with the desktop locations, or unchanged if present.

    Locations already routed for both desktop paths (marked or added by hand)
    count as current, so the patch never creates a duplicate location.
    """
    block = NGINX_LOCATION_BLOCK
    if upstream_target:
        block = block.replace("http://127.0.0.1:34011", upstream_target.rstrip("/"))
    if NGINX_MARKER_START in original and NGINX_MARKER_END in original:
        before, _, rest = original.partition(NGINX_MARKER_START)
        _, _, after = rest.partition(NGINX_MARKER_END)
        before = before.rstrip(" ")
        if not before.endswith("\n"):
            before += "\n"
        return before + block + "\n" + after.lstrip("\r\n")
    if "location ^~ /api/desktop/uploads/" in original and "location ^~ /api/desktop/blob/" in original:
        return original
    idx = original.find("location /api/")
    if idx < 0:
        raise ValueError("`location /api/` not found in the Nginx config")
    line_start = original.rfind("\n", 0, idx)
    insert_at = 0 if line_start < 0 else line_start + 1
    return original[:insert_at] + block + "\n" + original[insert_at:]


def deploy_nginx(args: argparse.Namespace) -> None:
    run_id = stamp()
    tmp_new = f"/tmp/v.fogidc.com.conf.new.{run_id}"
    backup = f"/var/backups/vpsaggregation/pre-desktop-nginx-{run_id}.conf"
    # The patch function is shipped verbatim so dry run and apply use the code
    # that the local tests exercise.
    import inspect

    helper = "\n".join(
        [
            "from __future__ import annotations",
            "import re, sys",
            "from pathlib import Path",
            f"NGINX_LOCATION_BLOCK = {NGINX_LOCATION_BLOCK!r}",
            f"NGINX_MARKER_START = {NGINX_MARKER_START!r}",
            f"NGINX_MARKER_END = {NGINX_MARKER_END!r}",
            inspect.getsource(patch_nginx_config_text),
            f"conf = Path({args.nginx_conf!r})",
            'orig = conf.read_text(encoding="utf-8")',
            r'm = re.search(r"location\s+/api/\s*\{[^}]*proxy_pass\s+(https?://[^/;\s]+)", orig, re.S)',
            "updated = patch_nginx_config_text(orig, m.group(1) if m else None)",
            "if updated == orig:",
            '    print("NGINX_ALREADY_CURRENT")',
            "    sys.exit(0)",
            f'Path({tmp_new!r}).write_text(updated, encoding="utf-8")',
            'print("NGINX_PATCH_PREPARED")',
        ]
    )
    nginx = f"docker exec {NGINX_CONTAINER} nginx"
    script = f"""set -euo pipefail
CONF={shlex.quote(args.nginx_conf)}
BACKUP={shlex.quote(backup)}
TMP_NEW={shlex.quote(tmp_new)}
[ -f "$CONF" ] || {{ echo "ABORT: Nginx config not found: $CONF"; exit 2; }}
{nginx} -t
python3 - <<'PY'
{helper}
PY
grep -nA7 -E 'location \\^~ /api/desktop/(uploads|blob)/' "$CONF" || true
[ -f "$TMP_NEW" ] || exit 0
diff -u "$CONF" "$TMP_NEW" || true
if [ {int(args.apply)} -ne 1 ]; then rm -f "$TMP_NEW"; echo "DRY RUN OK"; exit 0; fi
install -d -m 0700 /var/backups/vpsaggregation
cp -p "$CONF" "$BACKUP"
rollback() {{
    rc=$?
    trap - EXIT
    if [ "$rc" -ne 0 ]; then
        echo "ROLLBACK: restoring $CONF from $BACKUP" >&2
        cp -p "$BACKUP" "$CONF" && {nginx} -t && {nginx} -s reload || echo 'Nginx rollback needs manual check' >&2
    fi
    rm -f "$TMP_NEW"
    exit "$rc"
}}
trap rollback EXIT
# Rewrite in place: the container sees the file through a bind mount.
cat "$TMP_NEW" > "$CONF"
{nginx} -t
{nginx} -s reload
echo "NGINX_DEPLOY_SUCCESS backup=$BACKUP"
"""
    run_remote(args, script)


def deploy_control_plane(args: argparse.Namespace) -> None:
    run_id = stamp()
    remote_tmp = f"/tmp/fognas-desktop-cp-{run_id}.tar.gz"
    backup_dir = f"/var/backups/vpsaggregation/pre-desktop-cp-{run_id}"
    upload(args, CONTROL_PLANE_FILES, remote_tmp)
    file_list = " ".join(shlex.quote(item) for item in CONTROL_PLANE_FILES)
    services = " ".join(SERVICES)
    required_env = " ".join(REQUIRED_ENV)
    script = f"""set -euo pipefail
ROOT={shlex.quote(args.app_root)}
STAGE="$(mktemp -d)"
BACKUP={shlex.quote(backup_dir)}
install_started=0
wait_ready() {{
    for _ in $(seq 1 30); do
        if curl -fsS --noproxy '*' {API_BASE}/health >/dev/null 2>&1 \\
            && curl -fsS --noproxy '*' {API_BASE}/ready >/dev/null 2>&1; then
            return 0
        fi
        sleep 2
    done
    return 1
}}
cleanup() {{
    rc=$?
    trap - EXIT
    if [ "$rc" -ne 0 ] && [ "$install_started" -eq 1 ]; then
        echo "ROLLBACK: restoring control-plane files from $BACKUP" >&2
        for rel in {file_list}; do
            if [ -f "$BACKUP/$rel" ]; then install -m 0644 "$BACKUP/$rel" "$ROOT/$rel"; fi
        done
        systemctl restart {services} && wait_ready || echo 'Control-plane rollback needs manual check' >&2
    fi
    rm -rf "$STAGE" {shlex.quote(remote_tmp)}
    exit "$rc"
}}
trap cleanup EXIT
tar -xzf {shlex.quote(remote_tmp)} -C "$STAGE"
for unit in {services}; do
    systemctl cat "$unit" >/dev/null || {{ echo "ABORT: $unit not installed"; exit 2; }}
done
env_now="$(systemctl show -p Environment vpsaggregation-control-plane.service)"
for key in {required_env}; do
    echo "$env_now" | grep -q "$key=" || {{ echo "ABORT: $key missing from vpsaggregation-control-plane drop-ins"; exit 2; }}
done
PY="$ROOT/control-plane/.venv/bin/python"
changed=""
for rel in {file_list}; do
    "$PY" -m py_compile "$STAGE/$rel"
    if [ ! -f "$ROOT/$rel" ]; then
        echo "NEW: $rel"; changed="$changed $rel"
    elif ! cmp -s "$ROOT/$rel" "$STAGE/$rel"; then
        echo "CHANGED: $rel"; changed="$changed $rel"
    fi
done
if [ -z "$changed" ]; then echo "ALREADY_CURRENT"; exit 0; fi
# Import the staged tree before touching the live one.
STAGE_ROOT="$(mktemp -d)"
cp -a "$ROOT/control-plane/app" "$ROOT/control-plane/main.py" "$STAGE_ROOT/"
mkdir -p "$STAGE_ROOT/alembic" && cp -a "$ROOT/control-plane/alembic/versions" "$STAGE_ROOT/alembic/"
for rel in $changed; do install -D -m 0644 "$STAGE/$rel" "$STAGE_ROOT/${{rel#control-plane/}}"; done
(cd "$STAGE_ROOT" && VPSAGG_DISABLE_ENV_FILES=1 PYTHONDONTWRITEBYTECODE=1 "$PY" -c 'import app.api.routes.desktop, app.services.node_service, app.workers; print("import OK")')
rm -rf "$STAGE_ROOT"
if [ {int(args.apply)} -ne 1 ]; then echo "DRY RUN OK"; exit 0; fi
install -d -m 0700 "$BACKUP"
for rel in $changed; do
    if [ -f "$ROOT/$rel" ]; then install -D -m 0644 "$ROOT/$rel" "$BACKUP/$rel"; fi
done
install_started=1
for rel in $changed; do
    install -D -m 0644 "$STAGE/$rel" "$ROOT/$rel"
done
systemctl restart {services}
wait_ready || {{ echo 'Control plane did not become ready' >&2; journalctl -u vpsaggregation-control-plane -n 30 --no-pager || true; exit 4; }}
for unit in {services}; do systemctl is-active --quiet "$unit" || {{ echo "$unit not active" >&2; exit 4; }}; done
echo "CONTROL_PLANE_DEPLOY_SUCCESS backup=$BACKUP"
"""
    run_remote(args, script)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", choices=["control-plane", "nginx"])
    parser.add_argument("--host", default="154.40.36.86")
    parser.add_argument("--user", default="root")
    parser.add_argument("--port", type=int, default=22)
    parser.add_argument("--identity", default="")
    parser.add_argument("--batch", action="store_true", help="non-interactive SSH (BatchMode=yes)")
    parser.add_argument("--apply", action="store_true", help="install; without it only verify and diff")
    parser.add_argument("--app-root", default="/opt/vpsaggregation")
    parser.add_argument("--nginx-conf", default=NGINX_LIVE_CONF)
    args = parser.parse_args()
    if args.user != "root":
        parser.error("the control plane is managed as root")
    {"control-plane": deploy_control_plane, "nginx": deploy_nginx}[args.target](args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
