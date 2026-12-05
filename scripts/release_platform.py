#!/usr/bin/env python3
"""FogVPS Platform Production Release Script (P5+, repeatable, with auto-rollback).

Usage:
  # Dry run (read-only checks, idle gate inspection, remote compile & nginx diff preview):
  python scripts/release_platform.py --dry-run \
      --provider-bin /path/to/fognas-provider \
      --legacy-dist /path/to/legacy-dist

  # Production apply (enforces D14 idle window, D15 table archive, full backup,
  # deploys control-plane + console/ + /legacy/ + fognas-provider binary + nginx,
  # migrates Alembic to 20261205_0053, verifies health, auto-rolls back on failure):
  python scripts/release_platform.py --apply \
      --provider-bin /path/to/fognas-provider \
      --legacy-dist /path/to/legacy-dist
"""
from __future__ import annotations

import argparse
import hashlib
import io
import shlex
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMP_DIR = REPO_ROOT.parent / "temp"

DEFAULT_CONTROL_HOST = "154.40.36.86"
EXPECTED_SCHEMA_REVISION = "20261205_0053"
ROLLBACK_SCHEMA_REVISION = "20261203_0052"
DEFAULT_EXPECTED_PROVIDER_SHA256 = (
    "11fdec89c5378f4c177719ddee720dbd6aca6e716dfece0498247e15583a92ff"
)
IDLE_ACTIVITY_PATTERN = (
    r"relay-v2/(init|[^/\s?]+/(chunks-ready|complete)|transfers/[^/\s?]+/(start|heartbeat))\b"
)
EMPTY_P0_BACKUP_PATH = "/var/backups/vpsaggregation/pre-split-full-20261204T184649Z.dump"
D15_ARCHIVE_TABLES = [
    "file_manifests",
    "file_landings",
    "transfer_requests",
    "download_plans",
    "transfer_chunks",
    "transfer_reports",
    "distribution_tasks",
    "storage_connectors",
    "connector_grants",
    "transfer_strategies",
    "transfer_strategy_audit",
]

SKIP_DIR_NAMES = {
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    ".venv-win",
    "node_modules",
    ".git",
}
SKIP_SUFFIXES = {".pyc", ".pyo", ".pyd"}
TEXT_SUFFIXES = {
    ".py",
    ".ini",
    ".txt",
    ".json",
    ".js",
    ".mjs",
    ".cjs",
    ".css",
    ".html",
    ".svg",
    ".yml",
    ".yaml",
    ".toml",
    ".sh",
    ".conf",
    ".md",
    ".mako",
}

REMOTE_SCRIPT_TEMPLATE = r'''#!/usr/bin/env bash
set -euo pipefail
umask 022

APPLY=__APPLY__
STAMP=__STAMP__
PKG=__PKG__
PKG_SHA=__PKG_SHA__
PROV_SHA=__PROV_SHA__
IDLE_WINDOW_SEC=__IDLE_WINDOW_SEC__
DELETE_EMPTY_P0=__DELETE_EMPTY_P0__
EMPTY_P0_FILE=__EMPTY_P0_FILE__
TARGET_SCHEMA=__TARGET_SCHEMA__
ROLLBACK_SCHEMA=__ROLLBACK_SCHEMA__

APP=/opt/vpsaggregation/control-plane
AGENT_DIR=/opt/vpsaggregation/agent
FRONTEND_DIST=/opt/vpsaggregation/frontend/dist
CONSOLE_DIST=/opt/vpsaggregation/console/dist
PROV_BIN_DIR=/var/lib/vpsaggregation/bin
PROV_BIN="$PROV_BIN_DIR/fognas-provider"
NGINX_V_CONF=/home/web/conf.d/v.fogidc.com.conf
NGINX_DEF_CONF=/home/web/conf.d/default.conf
BACKUP_DIR="/var/backups/vpsaggregation/release-backup-$STAMP"
D15_ARCHIVE="/var/backups/vpsaggregation/archive-fognas-business-$STAMP.dump"
UNITS="vpsaggregation-control-plane.service vpsaggregation-worker.service"

WORK=$(mktemp -d /tmp/fogvps-release.XXXXXX)
INSTALLING=0
MIGRATED=0
NGINX_UPDATED=0

run_alembic() {
  local action="$1"
  local rev="$2"
  python3 - "$APP" "$action" "$rev" <<'PY'
import os, subprocess, sys
from pathlib import Path

app_dir, action, rev = sys.argv[1], sys.argv[2], sys.argv[3]
db_url = ""
for raw_line in Path("/opt/vpsaggregation/.env").read_text(encoding="utf-8").splitlines():
    line = raw_line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    if k.strip() == "CP_DB_URL":
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        db_url = v
        break
if not db_url:
    raise RuntimeError("CP_DB_URL not found in /opt/vpsaggregation/.env")

env = os.environ.copy()
env["VPSAGG_MIGRATION_DATABASE_URL"] = db_url
env["VPSAGG_DISABLE_ENV_FILES"] = "1"
env["PYTHONDONTWRITEBYTECODE"] = "1"
subprocess.run(
    [f"{app_dir}/.venv/bin/alembic", action, rev],
    cwd=app_dir,
    env=env,
    check=True,
)
PY
}

cleanup() {
  rc=$?
  trap - EXIT
  if [ "$rc" -ne 0 ] && [ "$INSTALLING" -eq 1 ]; then
    set +e
    echo "!!! RELEASE FAILED (rc=$rc) - AUTO ROLLING BACK FROM $BACKUP_DIR !!!" >&2
    if [ -d "$BACKUP_DIR" ]; then
      if [ "$MIGRATED" -eq 1 ]; then
        echo "Rolling back Alembic schema to $ROLLBACK_SCHEMA..." >&2
        run_alembic downgrade "$ROLLBACK_SCHEMA" || true
      fi
      if [ -f "$BACKUP_DIR/control-plane-prev.tar.gz" ]; then
        rm -rf "$APP/app" "$APP/alembic" "$APP/scripts"
        tar -xzf "$BACKUP_DIR/control-plane-prev.tar.gz" -C "$APP"
      fi
      if [ -f "$BACKUP_DIR/agent-prev.tar.gz" ]; then
        tar -xzf "$BACKUP_DIR/agent-prev.tar.gz" -C "$AGENT_DIR"
      fi
      if [ -f "$BACKUP_DIR/frontend-dist-prev.tar.gz" ]; then
        find "$FRONTEND_DIST" -mindepth 1 -delete
        tar -xzf "$BACKUP_DIR/frontend-dist-prev.tar.gz" -C "$FRONTEND_DIST"
      fi
      if [ "$NGINX_UPDATED" -eq 1 ]; then
        [ -f "$BACKUP_DIR/v.fogidc.com.conf.prev" ] && cp -p "$BACKUP_DIR/v.fogidc.com.conf.prev" "$NGINX_V_CONF"
        [ -f "$BACKUP_DIR/default.conf.prev" ] && cp -p "$BACKUP_DIR/default.conf.prev" "$NGINX_DEF_CONF"
        docker exec nginx nginx -t && docker exec nginx nginx -s reload || true
      fi
      systemctl restart $UNITS || true
      for i in $(seq 1 30); do
        curl --noproxy '*' -fsS --max-time 3 http://127.0.0.1:34011/ready >/dev/null 2>&1 && break
        sleep 2
      done
      if curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:34011/ready >/dev/null 2>&1; then
        echo "ROLLBACK_OK: control-plane restored and /ready is 200" >&2
      else
        echo "ROLLBACK_WARNING: /ready did not return 200 after rollback" >&2
      fi
    fi
  fi
  rm -rf -- "$WORK" "$PKG"
  exit "$rc"
}
trap cleanup EXIT

echo "=== [1/9] Verify uploaded bundle checksum & extract ==="
echo "$PKG_SHA  $PKG" | sha256sum -c --quiet
tar -xzf "$PKG" -C "$WORK"
echo "$PROV_SHA  $WORK/provider-bin/fognas-provider" | sha256sum -c --quiet
echo "BUNDLE_OK provider_sha256=$PROV_SHA"

echo "=== [2/9] Compile-check staged control-plane & agent Python files ==="
PYTHONDONTWRITEBYTECODE=1 "$APP/.venv/bin/python" -m compileall -q \
  "$WORK/control-plane/app" \
  "$WORK/control-plane/alembic" \
  "$WORK/control-plane/main.py" \
  "$WORK/control-plane/worker_main.py" \
  "$WORK/agent/vpsagg_agent.py"
# Verify staged main.py & worker_main.py import cleanly with live .venv packages
PYTHONPATH="$WORK/control-plane" VPSAGG_DISABLE_ENV_FILES=1 PYTHONDONTWRITEBYTECODE=1 \
  "$APP/.venv/bin/python" -c "import main, worker_main; print('IMPORT_CHECK_OK routes=' + str(len(main.app.routes)))"
echo "PY_COMPILE_OK"

echo "=== [3/9] D14 Idle Window Gate (last ${IDLE_WINDOW_SEC}s) ==="
python3 - "$IDLE_WINDOW_SEC" <<'PY'
import json, re, subprocess, sys, urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

window = int(sys.argv[1])
now = datetime.now(timezone.utc)
cutoff = now - timedelta(seconds=window)
pat = re.compile(__IDLE_PATTERN__)

j_out = subprocess.run(
    ["journalctl", "-u", "vpsaggregation-control-plane", "--since", f"-{window} seconds", "--no-pager"],
    capture_output=True, text=True, check=False
).stdout
j_hits = [ln for ln in j_out.splitlines() if pat.search(ln)]

log_path = Path("/home/web/log/nginx/vpsaggregation.access.log")
n_hits = []
ts_re = re.compile(r'\[(\d{2}/[A-Za-z]{3}/\d{4}:\d{2}:\d{2}:\d{2} [+-]\d{4})\]')
if log_path.is_file():
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-4000:]
    for ln in lines:
        if not pat.search(ln):
            continue
        m = ts_re.search(ln)
        if not m:
            n_hits.append(ln)
            continue
        try:
            dt = datetime.strptime(m.group(1), "%d/%b/%Y:%H:%M:%S %z").astimezone(timezone.utc)
        except ValueError:
            n_hits.append(ln)
            continue
        if dt >= cutoff:
            n_hits.append(ln)

# Live in-memory relay-v2 sessions check via local control-plane API (never touches retired download_plans)
api_key = ""
env_file = Path("/opt/vpsaggregation/.env")
if env_file.is_file():
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if s.startswith("CP_API_API_KEYS="):
            api_key = s.split("=", 1)[1].strip().strip('"').strip("'").split(",")[0].strip()
            break

terminal_states = {"landed", "completed", "failed", "cancelled", "expired"}
active_sessions = []
if not api_key:
    print(
        "ERROR: CP_API_API_KEYS missing in /opt/vpsaggregation/.env; refusing to skip live /api/relay-v2/sessions idle check",
        file=sys.stderr,
    )
    sys.exit(4)
op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
req = urllib.request.Request(
    "http://127.0.0.1:34011/api/relay-v2/sessions",
    headers={"X-API-Key": api_key},
)
try:
    with op.open(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    for sess in data.get("sessions", []):
        st = str(sess.get("status") or "").lower()
        if st not in terminal_states:
            active_sessions.append(f"{sess.get('transfer_id')}:{st}")
except Exception as exc:
    print(f"ERROR: failed to query live /api/relay-v2/sessions for idle gate: {exc}", file=sys.stderr)
    sys.exit(4)

print(f"IDLE_CHECK journal_hits={len(j_hits)} nginx_hits={len(n_hits)} active_sessions={len(active_sessions)}")
if j_hits or n_hits or active_sessions:
    for h in (j_hits + n_hits)[:5]:
        print("BUSY_SAMPLE:", h[:200], file=sys.stderr)
    if active_sessions:
        print("ACTIVE_SESSIONS:", ", ".join(active_sessions[:10]), file=sys.stderr)
    sys.exit(4)
PY

echo "=== [4/9] Prepare patched Nginx configs in staging ==="
python3 - "$NGINX_V_CONF" "$NGINX_DEF_CONF" "$WORK/v.fogidc.com.conf.new" "$WORK/default.conf.new" <<'PY'
import re, sys
from pathlib import Path

v_src = Path(sys.argv[1]).read_text(encoding="utf-8")
d_src = Path(sys.argv[2]).read_text(encoding="utf-8")

block_re = re.compile(r"\n?    # BEGIN FOGVPS_PLATFORM_ROUTES.*?    # END FOGVPS_PLATFORM_ROUTES\n?", re.S)

V_BLOCK = """
    # BEGIN FOGVPS_PLATFORM_ROUTES
    location = /install-agent.py {
        limit_except GET { deny all; }
        proxy_pass http://127.0.0.1:34011;
    }
    location ^~ /provider-bin/ {
        limit_except GET { deny all; }
        proxy_read_timeout 180s;
        proxy_pass http://127.0.0.1:34011;
    }
    location ^~ /api/provider-bin/ {
        limit_except GET { deny all; }
        proxy_read_timeout 180s;
        proxy_pass http://127.0.0.1:34011;
    }
    location = /legacy {
        return 301 /legacy/;
    }
    location ^~ /legacy/assets/ {
        try_files $uri =404;
    }
    location = /legacy/index.html {
        try_files /legacy/index.html =404;
        add_header Cache-Control "no-store, no-cache, must-revalidate" always;
        add_header Pragma "no-cache" always;
        add_header X-Content-Type-Options "nosniff" always;
        add_header Referrer-Policy "no-referrer" always;
        add_header X-Frame-Options "DENY" always;
        add_header Strict-Transport-Security "max-age=31536000" always;
        add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;
        add_header Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'" always;
    }
    location ^~ /legacy/ {
        try_files $uri $uri/ /legacy/index.html;
    }
    # END FOGVPS_PLATFORM_ROUTES
"""

D_BLOCK = """
    # BEGIN FOGVPS_PLATFORM_ROUTES
    location = /install-agent.py {
        limit_except GET { deny all; }
        proxy_pass http://127.0.0.1:34011;
    }
    location = /install-provider.sh {
        limit_except GET { deny all; }
        proxy_pass http://127.0.0.1:34011;
    }
    location = /provider-ca.crt {
        limit_except GET { deny all; }
        proxy_pass http://127.0.0.1:34011;
    }
    location ^~ /provider-bin/ {
        limit_except GET { deny all; }
        proxy_read_timeout 180s;
        proxy_pass http://127.0.0.1:34011;
    }
    location = /legacy {
        return 301 /legacy/;
    }
    location ^~ /legacy/assets/ {
        try_files $uri =404;
    }
    location ^~ /legacy/ {
        try_files $uri $uri/ /legacy/index.html;
    }
    # END FOGVPS_PLATFORM_ROUTES
"""

def inject(src: str, block: str, anchor: str) -> str:
    cleaned = block_re.sub("\n", src)
    idx = cleaned.find(anchor)
    if idx < 0:
        raise RuntimeError(f"Anchor not found in nginx config: {anchor}")
    line_end = cleaned.find("\n", idx)
    if line_end < 0:
        line_end = len(cleaned)
    return cleaned[:line_end + 1] + block.lstrip("\n") + cleaned[line_end + 1:]

v_new = inject(v_src, V_BLOCK, "location = /install-node.sh")
d_new = inject(d_src, D_BLOCK, "location = /install-node.sh")

Path(sys.argv[3]).write_text(v_new, encoding="utf-8")
Path(sys.argv[4]).write_text(d_new, encoding="utf-8")
print(f"NGINX_STAGED v_bytes={len(v_new)} d_bytes={len(d_new)}")
PY

echo "=== Current live status ==="
systemctl is-active $UNITS
CUR_SCHEMA=$(docker exec vpsaggregation-postgres psql -U postgres -d control_plane_finalshell -XqAt -c "SELECT version_num FROM alembic_version;")
echo "CURRENT_SCHEMA=$CUR_SCHEMA TARGET_SCHEMA=$TARGET_SCHEMA"
if [ "$DELETE_EMPTY_P0" -eq 1 ] && [ -f "$EMPTY_P0_FILE" ] && [ ! -s "$EMPTY_P0_FILE" ]; then
  echo "EMPTY_P0_BACKUP_FOUND=$EMPTY_P0_FILE (0 bytes, will remove on --apply)"
fi

if [ "$APPLY" -eq 0 ]; then
  echo "DRY_RUN_OK: all pre-flight checks, compile/import checks, idle window gate, and nginx staging passed."
  exit 0
fi

echo "=== [5/9] D15 Archive 11 business tables & full pre-release backup ==="
if [ "$DELETE_EMPTY_P0" -eq 1 ] && [ -f "$EMPTY_P0_FILE" ] && [ ! -s "$EMPTY_P0_FILE" ]; then
  rm -f "$EMPTY_P0_FILE"
  echo "REMOVED_EMPTY_BACKUP=$EMPTY_P0_FILE"
fi

docker exec vpsaggregation-postgres pg_dump -Fc -U postgres -d control_plane_finalshell __D15_FLAGS__ > "$D15_ARCHIVE"
chmod 600 "$D15_ARCHIVE"
test -s "$D15_ARCHIVE"
TOC_LINES=$(docker exec -i vpsaggregation-postgres pg_restore --list < "$D15_ARCHIVE" | wc -l)
D15_SHA=$(sha256sum "$D15_ARCHIVE" | awk '{print $1}')
D15_SIZE=$(stat -c %s "$D15_ARCHIVE")
echo "D15_ARCHIVE_OK path=$D15_ARCHIVE bytes=$D15_SIZE toc_lines=$TOC_LINES sha256=$D15_SHA"

install -d -m 0700 "$BACKUP_DIR"
tar -czf "$BACKUP_DIR/control-plane-prev.tar.gz" -C "$APP" --exclude='.venv' --exclude='__pycache__' .
tar -czf "$BACKUP_DIR/agent-prev.tar.gz" -C "$AGENT_DIR" .
tar -czf "$BACKUP_DIR/frontend-dist-prev.tar.gz" -C "$FRONTEND_DIST" .
cp -p "$NGINX_V_CONF" "$BACKUP_DIR/v.fogidc.com.conf.prev"
cp -p "$NGINX_DEF_CONF" "$BACKUP_DIR/default.conf.prev"
printf '%s\n' "$CUR_SCHEMA" > "$BACKUP_DIR/alembic_version.prev"
(cd "$BACKUP_DIR" && sha256sum control-plane-prev.tar.gz agent-prev.tar.gz frontend-dist-prev.tar.gz v.fogidc.com.conf.prev default.conf.prev > SHA256SUMS)
echo "BACKUP_OK dir=$BACKUP_DIR"

echo "=== [6/9] Install provider binary, control-plane code, agent, console/ & /legacy/ ==="
INSTALLING=1

# 6a. Install P4-tested fognas-provider binary at /var/lib/vpsaggregation/bin/fognas-provider
install -d -o root -g vpsaggregation -m 0755 "$PROV_BIN_DIR"
install -o root -g vpsaggregation -m 0755 "$WORK/provider-bin/fognas-provider" "${PROV_BIN}.new"
echo "$PROV_SHA  ${PROV_BIN}.new" | sha256sum -c --quiet
mv -f "${PROV_BIN}.new" "$PROV_BIN"
printf '%s  fognas-provider\n' "$PROV_SHA" > "${PROV_BIN}.sha256"
chown root:vpsaggregation "${PROV_BIN}.sha256"
chmod 0644 "${PROV_BIN}.sha256"
echo "PROVIDER_BIN_INSTALLED path=$PROV_BIN sha256=$PROV_SHA"

# 6b. Replace control-plane code cleanly (preserving .venv and .env)
rm -rf "$APP/app" "$APP/alembic" "$APP/scripts"
cp -a "$WORK/control-plane/app" "$APP/app"
cp -a "$WORK/control-plane/alembic" "$APP/alembic"
cp -a "$WORK/control-plane/scripts" "$APP/scripts"
for f in alembic.ini main.py worker_main.py requirements.txt; do
  install -o root -g root -m 0644 "$WORK/control-plane/$f" "$APP/$f"
done
chown -R root:root "$APP/app" "$APP/alembic" "$APP/scripts"
find "$APP/app" "$APP/alembic" "$APP/scripts" -type d -exec chmod 0755 {} +
find "$APP/app" "$APP/alembic" "$APP/scripts" -type f -exec chmod 0644 {} +

# 6c. Update agent script & remove retired Python data plane script
install -o root -g root -m 0755 "$WORK/agent/vpsagg_agent.py" "$AGENT_DIR/vpsagg_agent.py"
rm -f "$AGENT_DIR/vpsagg_data_plane.py"

# 6d. In-place update frontend/dist (PRESERVE mountpoint directory inode for Docker nginx bind mount!)
find "$FRONTEND_DIST" -mindepth 1 -delete
cp -a "$WORK/console-dist/." "$FRONTEND_DIST/"
install -d -m 0755 "$FRONTEND_DIST/legacy"
cp -a "$WORK/legacy-dist/." "$FRONTEND_DIST/legacy/"
chown -R root:root "$FRONTEND_DIST"
find "$FRONTEND_DIST" -type d -exec chmod 0755 {} +
find "$FRONTEND_DIST" -type f -exec chmod 0644 {} +

# Keep canonical /opt/vpsaggregation/console/dist copy as well
install -d -m 0755 "$CONSOLE_DIST"
find "$CONSOLE_DIST" -mindepth 1 -delete
cp -a "$WORK/console-dist/." "$CONSOLE_DIST/"
echo "FILES_SYNCED_OK"

echo "=== [7/9] Alembic upgrade to $TARGET_SCHEMA & D9 NAS client role ==="
run_alembic upgrade "$TARGET_SCHEMA"
MIGRATED=1
NEW_SCHEMA=$(docker exec vpsaggregation-postgres psql -U postgres -d control_plane_finalshell -XqAt -c "SELECT version_num FROM alembic_version;")
test "$NEW_SCHEMA" = "$TARGET_SCHEMA"
echo "ALEMBIC_OK version=$NEW_SCHEMA"

docker exec vpsaggregation-postgres psql -U postgres -d control_plane_finalshell -XqAt -v ON_ERROR_STOP=1 -c "
UPDATE nodes
SET roles = CASE
  WHEN COALESCE(roles, '') = '' THEN 'client'
  WHEN ',' || roles || ',' LIKE '%,client,%' THEN roles
  ELSE roles || ',client'
END
WHERE node_id = 'fs-cn-synology-sa6400';
SELECT node_id, status, role, roles FROM nodes WHERE node_id = 'fs-cn-synology-sa6400';
"

echo "=== [8/9] Apply Nginx config & reload Docker nginx ==="
NGINX_UPDATED=1
install -o root -g root -m 0644 "$WORK/v.fogidc.com.conf.new" "$NGINX_V_CONF"
install -o root -g root -m 0644 "$WORK/default.conf.new" "$NGINX_DEF_CONF"
docker exec nginx nginx -t
docker exec nginx nginx -s reload
echo "NGINX_RELOADED_OK"

echo "=== [9/9] Restart control-plane & worker + Full Health Verification ==="
systemctl restart $UNITS

READY_OK=0
for i in $(seq 1 30); do
  if curl --noproxy '*' -fsS --max-time 3 http://127.0.0.1:34011/ready >/dev/null 2>&1; then
    READY_OK=1
    break
  fi
  sleep 2
done
test "$READY_OK" -eq 1

HEALTH_JSON=$(curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:34011/health)
READY_JSON=$(curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:34011/ready)
echo "HEALTH=$HEALTH_JSON"
echo "READY=$READY_JSON"
printf '%s' "$HEALTH_JSON" | python3 -c "import json,sys; d=json.load(sys.stdin); assert d['release']['schema_revision'] == '$TARGET_SCHEMA', d"
printf '%s' "$READY_JSON" | python3 -c "import json,sys; d=json.load(sys.stdin); assert d['status'] == 'ready', d"

# Verify public HTTPS endpoints via local nginx (v.fogidc.com)
CURL_EXT=(curl --noproxy '*' -sS --max-time 15 --resolve v.fogidc.com:443:127.0.0.1)
ROOT_HTML=$("${CURL_EXT[@]}" -f https://v.fogidc.com/)
printf '%s' "$ROOT_HTML" | grep -q 'FogVPS'
echo "CHECK_CONSOLE_ROOT_OK"

LEGACY_HTML=$("${CURL_EXT[@]}" -f https://v.fogidc.com/legacy/)
printf '%s' "$LEGACY_HTML" | grep -q '/legacy/assets/'
echo "CHECK_LEGACY_ROOT_OK"

"${CURL_EXT[@]}" -f https://v.fogidc.com/install-agent.py -o "$WORK/dl_agent_1.py"
"${CURL_EXT[@]}" -f https://v.fogidc.com/api/install-agent.py -o "$WORK/dl_agent_2.py"
python3 -m py_compile "$WORK/dl_agent_1.py" "$WORK/dl_agent_2.py"
echo "CHECK_INSTALL_AGENT_OK"

INST_PROV=$("${CURL_EXT[@]}" -f https://v.fogidc.com/install-provider.sh)
printf '%s' "$INST_PROV" | grep -q -- '--disable-v1'
printf '%s' "$INST_PROV" | grep -q '/api/provider-bin/fognas-provider'
echo "CHECK_INSTALL_PROVIDER_OK"

SHA_API=$("${CURL_EXT[@]}" -f https://v.fogidc.com/api/provider-bin/fognas-provider.sha256 | awk '{print $1}')
SHA_ROOT=$("${CURL_EXT[@]}" -f https://v.fogidc.com/provider-bin/fognas-provider.sha256 | awk '{print $1}')
test "$SHA_API" = "$PROV_SHA"
test "$SHA_ROOT" = "$PROV_SHA"
"${CURL_EXT[@]}" -f https://v.fogidc.com/api/provider-bin/fognas-provider -o "$WORK/dl_provider"
echo "$PROV_SHA  $WORK/dl_provider" | sha256sum -c --quiet
echo "CHECK_PROVIDER_BIN_DOWNLOAD_OK sha256=$SHA_API"

code() { "${CURL_EXT[@]}" -o /dev/null -w '%{http_code}' "$1"; }
C_PENDING=$(code 'https://v.fogidc.com/api/relay-v2/pending?consumer_id=x&worker_id=y')
C_LEGACY_PENDING=$(code 'https://v.fogidc.com/api/desktop/relay-v2/pending?consumer_id=x&worker_id=y')
C_DEVICES=$(code 'https://v.fogidc.com/api/desktop/devices')
C_RELAYS=$(code 'https://v.fogidc.com/api/relays')
echo "STATUS_CODES pending=$C_PENDING legacy_pending=$C_LEGACY_PENDING retired_devices=$C_DEVICES relays=$C_RELAYS"
test "$C_PENDING" = "401"
test "$C_LEGACY_PENDING" = "401"
test "$C_DEVICES" = "404"
test "$C_RELAYS" = "401"

sleep 15
systemctl is-active $UNITS
if journalctl -u vpsaggregation-control-plane -u vpsaggregation-worker --since '-45 sec' --no-pager | grep -iE 'Traceback|ImportError|SyntaxError|ModuleNotFoundError'; then
  echo "ERROR: Python traceback detected in service logs after restart!" >&2
  exit 5
fi

echo "RELEASE_SUCCESS stamp=$STAMP backup=$BACKUP_DIR d15_archive=$D15_ARCHIVE provider_sha256=$PROV_SHA"
'''


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_bytes_for_tar(path: Path) -> bytes:
    raw = path.read_bytes()
    if path.suffix.lower() in TEXT_SUFFIXES or path.name in {"alembic.ini", "requirements.txt"}:
        return raw.replace(b"\r\n", b"\n")
    return raw


def _add_file_to_tar(
    tar: tarfile.TarFile,
    src: Path,
    arcname: str,
    *,
    mode: int = 0o644,
    raw_binary: bool = False,
) -> None:
    data = src.read_bytes() if raw_binary else _normalize_bytes_for_tar(src)
    info = tarfile.TarInfo(arcname)
    info.size = len(data)
    info.mode = mode
    info.mtime = int(src.stat().st_mtime)
    tar.addfile(info, io.BytesIO(data))


def _add_tree_to_tar(tar: tarfile.TarFile, root: Path, prefix: str) -> int:
    count = 0
    for item in sorted(root.rglob("*")):
        rel = item.relative_to(root)
        if any(part in SKIP_DIR_NAMES for part in rel.parts):
            continue
        if any(part.startswith(".env") for part in rel.parts):
            continue
        if item.is_dir():
            continue
        if item.suffix.lower() in SKIP_SUFFIXES:
            continue
        arcname = f"{prefix}/{rel.as_posix()}"
        mode = 0o755 if item.suffix.lower() == ".sh" else 0o644
        _add_file_to_tar(tar, item, arcname, mode=mode)
        count += 1
    return count


def build_release_bundle(
    *,
    bundle_path: Path,
    console_dist: Path,
    legacy_dist: Path,
    provider_bin: Path,
) -> dict[str, object]:
    cp_root = REPO_ROOT / "control-plane"
    agent_file = REPO_ROOT / "agent" / "vpsagg_agent.py"

    for required in (
        cp_root / "app",
        cp_root / "alembic",
        cp_root / "main.py",
        cp_root / "worker_main.py",
        agent_file,
    ):
        if not required.exists():
            raise FileNotFoundError(f"Required repo artifact missing: {required}")
    if not (console_dist / "index.html").is_file():
        raise FileNotFoundError(f"console/dist/index.html missing at {console_dist}")
    if not (legacy_dist / "index.html").is_file():
        raise FileNotFoundError(f"legacy-dist/index.html missing at {legacy_dist}")
    if not provider_bin.is_file():
        raise FileNotFoundError(f"fognas-provider binary missing at {provider_bin}")

    legacy_html = (legacy_dist / "index.html").read_text(encoding="utf-8")
    if "/legacy/assets/" not in legacy_html:
        raise ValueError(f"legacy-dist/index.html does not reference /legacy/assets/: {legacy_dist}")

    console_html = (console_dist / "index.html").read_text(encoding="utf-8")
    if "FogVPS" not in console_html:
        raise ValueError(f"console/dist/index.html does not look like FogVPS console: {console_dist}")

    provider_sha = sha256_file(provider_bin)
    counts: dict[str, int] = {}
    with tarfile.open(bundle_path, "w:gz") as tar:
        counts["cp_app"] = _add_tree_to_tar(tar, cp_root / "app", "control-plane/app")
        counts["cp_alembic"] = _add_tree_to_tar(tar, cp_root / "alembic", "control-plane/alembic")
        counts["cp_scripts"] = _add_tree_to_tar(tar, cp_root / "scripts", "control-plane/scripts")
        for top_file in ("alembic.ini", "main.py", "worker_main.py", "requirements.txt"):
            _add_file_to_tar(tar, cp_root / top_file, f"control-plane/{top_file}")
        _add_file_to_tar(tar, agent_file, "agent/vpsagg_agent.py", mode=0o755)
        counts["console_dist"] = _add_tree_to_tar(tar, console_dist, "console-dist")
        counts["legacy_dist"] = _add_tree_to_tar(tar, legacy_dist, "legacy-dist")
        _add_file_to_tar(tar, provider_bin, "provider-bin/fognas-provider", mode=0o755, raw_binary=True)

    return {
        "bundle_sha256": sha256_file(bundle_path),
        "bundle_bytes": bundle_path.stat().st_size,
        "provider_sha256": provider_sha,
        "provider_bytes": provider_bin.stat().st_size,
        "counts": counts,
    }


def render_remote_script(
    *,
    apply: bool,
    stamp: str,
    remote_pkg: str,
    pkg_sha256: str,
    provider_sha256: str,
    idle_window_seconds: int,
    delete_empty_p0_backup: bool,
) -> str:
    d15_flags = " ".join(f"-t {shlex.quote(t)}" for t in D15_ARCHIVE_TABLES)
    replacements = {
        "__APPLY__": "1" if apply else "0",
        "__STAMP__": shlex.quote(stamp),
        "__PKG__": shlex.quote(remote_pkg),
        "__PKG_SHA__": shlex.quote(pkg_sha256),
        "__PROV_SHA__": shlex.quote(provider_sha256),
        "__IDLE_WINDOW_SEC__": str(int(idle_window_seconds)),
        "__DELETE_EMPTY_P0__": "1" if delete_empty_p0_backup else "0",
        "__EMPTY_P0_FILE__": shlex.quote(EMPTY_P0_BACKUP_PATH),
        "__TARGET_SCHEMA__": shlex.quote(EXPECTED_SCHEMA_REVISION),
        "__ROLLBACK_SCHEMA__": shlex.quote(ROLLBACK_SCHEMA_REVISION),
        "__D15_FLAGS__": d15_flags,
        "__IDLE_PATTERN__": repr(IDLE_ACTIVITY_PATTERN),
    }
    script = REMOTE_SCRIPT_TEMPLATE
    for k, v in replacements.items():
        script = script.replace(k, v)
    return script


def main() -> int:
    ap = argparse.ArgumentParser(description="FogVPS Platform Production Release Script")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Validate without modifying production")
    mode.add_argument("--apply", action="store_true", help="Deploy to production with backup & auto-rollback")
    ap.add_argument("--host", default=DEFAULT_CONTROL_HOST, help="Control plane host")
    ap.add_argument("--console-dist", type=Path, default=REPO_ROOT / "console" / "dist")
    ap.add_argument("--legacy-dist", type=Path, required=True, help="Pre-built legacy frontend dist (VITE_BASE=/legacy/)")
    ap.add_argument("--provider-bin", type=Path, required=True, help="P4-verified static linux-x86_64-musl fognas-provider binary")
    ap.add_argument(
        "--expected-provider-sha256",
        default=DEFAULT_EXPECTED_PROVIDER_SHA256,
        help="Strict SHA-256 digest that --provider-bin must match (pass empty string to skip pin)",
    )
    ap.add_argument("--idle-window-seconds", type=int, default=180, help="D14 idle window gate in seconds (default 180)")
    ap.add_argument("--keep-empty-p0-backup", action="store_true", help="Do not delete 0-byte leftover P0 backup")
    args = ap.parse_args()

    if not args.provider_bin.is_file():
        print(f"ERROR: provider binary not found: {args.provider_bin}", file=sys.stderr)
        return 2
    actual_provider_sha = sha256_file(args.provider_bin)
    if args.expected_provider_sha256 and actual_provider_sha.lower() != args.expected_provider_sha256.lower():
        print(
            f"ERROR: provider binary SHA-256 mismatch!\n"
            f"  expected: {args.expected_provider_sha256}\n"
            f"  actual:   {actual_provider_sha}",
            file=sys.stderr,
        )
        return 2

    sys.path.insert(0, str(TEMP_DIR))
    import paramiko
    from fognas_network_stage import connect, remote

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    remote_pkg = f"/tmp/fogvps-release-{stamp}.tar.gz"

    with tempfile.TemporaryDirectory() as tmp:
        bundle_path = Path(tmp) / f"fogvps-release-{stamp}.tar.gz"
        meta = build_release_bundle(
            bundle_path=bundle_path,
            console_dist=args.console_dist,
            legacy_dist=args.legacy_dist,
            provider_bin=args.provider_bin,
        )
        print(
            f"LOCAL_BUNDLE_READY bytes={meta['bundle_bytes']} sha256={meta['bundle_sha256']} "
            f"provider_sha256={meta['provider_sha256']} counts={meta['counts']}"
        )

        script = render_remote_script(
            apply=args.apply,
            stamp=stamp,
            remote_pkg=remote_pkg,
            pkg_sha256=str(meta["bundle_sha256"]),
            provider_sha256=str(meta["provider_sha256"]),
            idle_window_seconds=args.idle_window_seconds,
            delete_empty_p0_backup=not args.keep_empty_p0_backup,
        )

        transport, _ = connect(args.host)
        with transport:
            with paramiko.SFTPClient.from_transport(transport) as sftp:
                sftp.put(str(bundle_path), remote_pkg)
                sftp.chmod(remote_pkg, 0o600)
            out = remote(transport, "bash -s", script.encode("utf-8"), timeout=600)
            print(out.decode("utf-8", errors="replace"), end="")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
