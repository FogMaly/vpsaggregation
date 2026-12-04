"""
Lightweight node agent bootstrap script and agent distribution endpoints.

Replaces the legacy 7,100-line enterprise enrollment installer with a clean
direct flow:
  - Register a new node using an enrollment key (CP_API_NODE_API_KEYS), or
  - Connect an existing node using its per-node X-Node-Token, or
  - Reconfigure/upgrade an already-installed node (including migrating legacy
    /etc/vpsagg/node.env hosts automatically).
"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from app.core.config import settings
from app.services.provider_cert_service import ProviderCertificateError, load_ca_certificate_pem

router = APIRouter(tags=["install"])


def _locate_agent_script() -> Path:
    configured = os.environ.get("VPSAGG_AGENT_SCRIPT_PATH", "").strip()
    candidates = []
    if configured:
        candidates.append(Path(configured))
    # control-plane/app/api/routes/install.py -> repo root is 5 levels up
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "agent" / "vpsagg_agent.py"
        if candidate.is_file():
            return candidate
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("agent/vpsagg_agent.py not found")


INSTALL_SCRIPT = r'''#!/usr/bin/env bash
set -euo pipefail

ENDPOINT=""
NODE_TOKEN=""
ENROLLMENT_KEY=""
NODE_TOKEN_SOURCE=""
ENROLLMENT_KEY_SOURCE=""
NODE_ID=""
NODE_NAME="$(hostname 2>/dev/null || echo vpsagg-node)"
REGION=""
NODE_IP=""
ROLES="worker"
CAPABILITIES=""
INTERVAL_SECONDS="15"
ALLOW_INSECURE="false"
RECONFIGURE="false"
START_SERVICE="true"
PURGE="false"
ACTION="install"
PLATFORM="${VPSAGG_PLATFORM:-auto}"

INSTALL_DIR="${VPSAGG_AGENT_INSTALL_DIR:-/usr/local/lib/vpsaggregation-agent}"
CONFIG_DIR="${VPSAGG_AGENT_CONFIG_DIR:-/etc/vpsaggregation-agent}"
STATE_DIR="${VPSAGG_AGENT_STATE_DIR:-/var/lib/vpsaggregation-agent}"
SYSTEMD_DIR="${VPSAGG_SYSTEMD_DIR:-/etc/systemd/system}"
LAUNCHD_DIR="${VPSAGG_LAUNCHD_DIR:-/Library/LaunchDaemons}"
SYNOLOGY_RC_DIR="${VPSAGG_SYNOLOGY_RC_DIR:-/usr/local/etc/rc.d}"

AGENT_BIN="$INSTALL_DIR/vpsagg_agent.py"
CONFIG_FILE="$CONFIG_DIR/config.json"
STATE_FILE="$STATE_DIR/state.json"
SYSTEMD_UNIT="$SYSTEMD_DIR/vpsaggregation-agent.service"
LAUNCHD_PLIST="$LAUNCHD_DIR/com.vpsaggregation.agent.plist"
SYNOLOGY_RC="$SYNOLOGY_RC_DIR/vpsaggregation-agent.sh"
SYNOLOGY_PID="/var/run/vpsaggregation-agent.pid"
SYNOLOGY_LOG="/var/log/vpsaggregation-agent.log"

# Legacy paths (for clean migration & uninstall)
LEGACY_ENV="/etc/vpsagg/node.env"
LEGACY_HEARTBEAT="/usr/local/bin/vpsagg-heartbeat"
LEGACY_SERVICE="$SYSTEMD_DIR/vpsagg-node.service"
LEGACY_TIMER="$SYSTEMD_DIR/vpsagg-node.timer"
LEGACY_SYNOLOGY_RC="$SYNOLOGY_RC_DIR/vpsagg-node.sh"
LEGACY_LAUNCHD_PLIST="$LAUNCHD_DIR/com.vpsaggregation.node.plist"

usage() {
  cat <<'EOF'
VPSAggregation Node Agent Installer (direct enrollment_key / X-Node-Token)

Usage:
  Register a new node with an enrollment key:
    bash install-node.sh -e https://control-plane/api --enrollment-key <KEY> [options]
    bash install-node.sh -e https://control-plane/api --enrollment-key-stdin [options]

  Connect a pre-created node with its X-Node-Token:
    bash install-node.sh -e https://control-plane/api --token <TOKEN> [options]
    bash install-node.sh -e https://control-plane/api --token-stdin [options]

  Upgrade / reconfigure an existing node (reuses local token, migrates legacy bash agent):
    bash install-node.sh [-e https://control-plane/api] --reconfigure [--node-id ID]

  Maintenance:
    bash install-node.sh --status
    bash install-node.sh --uninstall [--purge]

Options:
  -e, --endpoint URL           Control-plane URL (e.g. https://n.example.com/api)
  -t, --token TOKEN            Per-node X-Node-Token
      --token-stdin            Read X-Node-Token privately from terminal
      --token-file PATH        Read X-Node-Token from a file
  -k, --enrollment-key KEY     Shared node enrollment key (CP_API_NODE_API_KEYS)
      --enrollment-key-stdin   Read enrollment key privately from terminal
      --enrollment-key-file P  Read enrollment key from a file
      --node-id ID             Optional stable node_id
      --node-name NAME         Display name (default: hostname)
      --region CODE            Region/country code (e.g. HK, JP, US)
      --ip IP                  Optional public IP address override
      --roles CSV              Comma-separated roles (default: worker)
      --capabilities CSV       Comma-separated capabilities
  -i, --interval SECONDS       Heartbeat interval seconds (default: 15)
      --reconfigure            Reuse existing token/state and reinstall agent
      --insecure               Allow plain HTTP or self-signed TLS (lab only)
      --platform NAME          auto | linux | macos | synology
      --no-start               Install files without starting the service
      --status                 Print local agent status
      --uninstall              Stop and remove the agent service/binary
      --purge                  With --uninstall, also delete config and state
  -h, --help                   Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -e|--endpoint) ENDPOINT="${2:-}"; shift 2 ;;
    -t|--token) NODE_TOKEN="${2:-}"; NODE_TOKEN_SOURCE="arg"; shift 2 ;;
    --token-stdin) NODE_TOKEN_SOURCE="tty"; shift ;;
    --token-file) NODE_TOKEN_SOURCE="${2:-}"; shift 2 ;;
    -k|--enrollment-key) ENROLLMENT_KEY="${2:-}"; ENROLLMENT_KEY_SOURCE="arg"; shift 2 ;;
    --enrollment-key-stdin|--auto-discovery-stdin) ENROLLMENT_KEY_SOURCE="tty"; shift ;;
    --enrollment-key-file|--auto-discovery-file) ENROLLMENT_KEY_SOURCE="${2:-}"; shift 2 ;;
    --node-id) NODE_ID="${2:-}"; shift 2 ;;
    --node-name) NODE_NAME="${2:-}"; shift 2 ;;
    --region) REGION="${2:-}"; shift 2 ;;
    --ip) NODE_IP="${2:-}"; shift 2 ;;
    --roles) ROLES="${2:-}"; shift 2 ;;
    --capabilities) CAPABILITIES="${2:-}"; shift 2 ;;
    -i|--interval) INTERVAL_SECONDS="${2:-15}"; shift 2 ;;
    --reconfigure) RECONFIGURE="true"; shift ;;
    --insecure|--allow-insecure) ALLOW_INSECURE="true"; shift ;;
    --platform) PLATFORM="${2:-auto}"; shift 2 ;;
    --no-start) START_SERVICE="false"; shift ;;
    --status) ACTION="status"; shift ;;
    --uninstall) ACTION="uninstall"; shift ;;
    --purge) PURGE="true"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

detect_platform() {
  local raw
  raw="$(printf '%s' "$PLATFORM" | tr '[:upper:]' '[:lower:]')"
  if [[ "$raw" != "auto" && -n "$raw" ]]; then
    printf '%s' "$raw"
    return
  fi
  if [[ -f /etc.defaults/VERSION ]] && grep -qi 'synology\|dsm' /etc.defaults/VERSION 2>/dev/null; then
    printf 'synology'
  elif [[ "$(uname -s 2>/dev/null || echo Linux)" == "Darwin" ]]; then
    printf 'macos'
  else
    printf 'linux'
  fi
}

DETECTED_PLATFORM="$(detect_platform)"

use_systemd() {
  [[ "$DETECTED_PLATFORM" == "linux" ]] && command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]
}

use_launchd() {
  [[ "$DETECTED_PLATFORM" == "macos" ]] && command -v launchctl >/dev/null 2>&1
}

use_synology_rc() {
  [[ "$DETECTED_PLATFORM" == "synology" ]]
}

normalize_endpoint() {
  local raw="${1%/}"
  if [[ "$raw" != */api ]]; then
    raw="$raw/api"
  fi
  printf '%s' "$raw"
}

read_secret_tty() {
  local prompt="$1"
  local value=""
  if [[ ! -r /dev/tty || ! -w /dev/tty ]]; then
    echo "A terminal (/dev/tty) is required for interactive secret input." >&2
    return 1
  fi
  printf '%s' "$prompt" >/dev/tty
  IFS= read -r -s value </dev/tty || { printf '\n' >/dev/tty; return 1; }
  printf '\n' >/dev/tty
  printf '%s' "$value"
}

read_secret_file() {
  local path="$1"
  if [[ -z "$path" || ! -f "$path" || ! -r "$path" ]]; then
    echo "Credential file missing or unreadable: $path" >&2
    return 1
  fi
  tr -d '\r\n' <"$path"
}

show_status() {
  echo "=== VPSAggregation Node Agent Status ==="
  echo "Platform: $DETECTED_PLATFORM"
  if [[ -x "$AGENT_BIN" ]]; then
    echo "Agent binary: $AGENT_BIN ($("$AGENT_BIN" --version 2>/dev/null || echo unknown))"
  else
    echo "Agent binary: not installed"
  fi
  if [[ -f "$CONFIG_FILE" ]]; then
    python3 - "$CONFIG_FILE" "$STATE_FILE" <<'PY'
import json, sys
from pathlib import Path
cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
st = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")) if Path(sys.argv[2]).is_file() else {}
print(f"Endpoint: {cfg.get('endpoint', '')}")
print(f"Node ID:  {st.get('node_id') or cfg.get('node_id') or '(pending)'}")
print(f"Name:     {cfg.get('node_name', '')}")
print(f"Region:   {cfg.get('region') or '--'}")
print(f"Token:    {'present' if (st.get('node_token') or cfg.get('node_token')) else 'missing'}")
print(f"Last HB:  {st.get('last_heartbeat_at') or 'never'}")
PY
  elif [[ -f "$LEGACY_ENV" ]]; then
    echo "Legacy config found at $LEGACY_ENV (run with --reconfigure to migrate)."
  else
    echo "Config: not found"
  fi
  if use_systemd; then
    systemctl --no-pager --full status vpsaggregation-agent.service 2>/dev/null || echo "systemd service: inactive"
  elif use_synology_rc; then
    if [[ -x "$SYNOLOGY_RC" ]]; then "$SYNOLOGY_RC" status || true; else echo "Synology rc service: not installed"; fi
  elif use_launchd; then
    launchctl print system/com.vpsaggregation.agent >/dev/null 2>&1 && echo "launchd service: loaded" || echo "launchd service: not loaded"
  fi
}

stop_legacy_services() {
  if use_systemd; then
    systemctl disable --now vpsagg-node.timer vpsagg-node.service >/dev/null 2>&1 || true
    rm -f "$LEGACY_TIMER" "$LEGACY_SERVICE"
  fi
  if [[ -x "$LEGACY_SYNOLOGY_RC" ]]; then
    "$LEGACY_SYNOLOGY_RC" stop >/dev/null 2>&1 || true
    rm -f "$LEGACY_SYNOLOGY_RC"
  fi
  if use_launchd && [[ -f "$LEGACY_LAUNCHD_PLIST" ]]; then
    launchctl bootout system "$LEGACY_LAUNCHD_PLIST" >/dev/null 2>&1 || true
    rm -f "$LEGACY_LAUNCHD_PLIST"
  fi
  rm -f "$LEGACY_HEARTBEAT"
}

do_uninstall() {
  if [[ "$(id -u)" -ne 0 ]]; then
    echo "Run --uninstall as root." >&2
    exit 1
  fi
  if use_systemd; then
    systemctl disable --now vpsaggregation-agent.service >/dev/null 2>&1 || true
    rm -f "$SYSTEMD_UNIT"
  fi
  if use_synology_rc && [[ -x "$SYNOLOGY_RC" ]]; then
    "$SYNOLOGY_RC" stop >/dev/null 2>&1 || true
    rm -f "$SYNOLOGY_RC" "$SYNOLOGY_PID"
  fi
  if use_launchd && [[ -f "$LAUNCHD_PLIST" ]]; then
    launchctl bootout system "$LAUNCHD_PLIST" >/dev/null 2>&1 || true
    rm -f "$LAUNCHD_PLIST"
  fi
  stop_legacy_services
  if use_systemd; then
    systemctl daemon-reload >/dev/null 2>&1 || true
  fi
  rm -rf "$INSTALL_DIR"
  if [[ "$PURGE" == "true" ]]; then
    rm -rf "$CONFIG_DIR" "$STATE_DIR"
    echo "VPSAggregation agent uninstalled (including config and state)."
  else
    echo "VPSAggregation agent uninstalled (config and state preserved; pass --purge to remove)."
  fi
}

if [[ "$ACTION" == "status" ]]; then
  show_status
  exit 0
fi

if [[ "$ACTION" == "uninstall" ]]; then
  do_uninstall
  exit 0
fi

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run this installer as root (or via sudo)." >&2
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 (3.9+) is required to run the VPSAggregation agent." >&2
  exit 1
fi
if ! command -v curl >/dev/null 2>&1; then
  echo "curl is required." >&2
  exit 1
fi

# Resolve reconfigure / legacy migration
if [[ "$RECONFIGURE" == "true" ]]; then
  if [[ -f "$CONFIG_FILE" ]]; then
    eval "$(python3 - "$CONFIG_FILE" "$STATE_FILE" <<'PY'
import json, shlex, sys
from pathlib import Path
cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
st = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")) if Path(sys.argv[2]).is_file() else {}
def emit(k, v):
    if v:
        print(f"{k}={shlex.quote(str(v))}")
emit("EXISTING_ENDPOINT", cfg.get("endpoint", ""))
emit("EXISTING_TOKEN", st.get("node_token") or cfg.get("node_token") or "")
emit("EXISTING_NODE_ID", st.get("node_id") or cfg.get("node_id") or "")
emit("EXISTING_NODE_NAME", cfg.get("node_name", ""))
emit("EXISTING_REGION", cfg.get("region", ""))
emit("EXISTING_ROLES", ",".join(cfg.get("roles", [])) if isinstance(cfg.get("roles"), list) else cfg.get("roles", ""))
emit("EXISTING_CAPABILITIES", ",".join(cfg.get("capabilities", [])) if isinstance(cfg.get("capabilities"), list) else cfg.get("capabilities", ""))
emit("EXISTING_INTERVAL", cfg.get("interval_seconds", ""))
emit("EXISTING_INSECURE", "true" if cfg.get("allow_insecure_transport") else "false")
PY
)"
    [[ -z "$ENDPOINT" && -n "${EXISTING_ENDPOINT:-}" ]] && ENDPOINT="$EXISTING_ENDPOINT"
    [[ -z "$NODE_TOKEN" && -n "${EXISTING_TOKEN:-}" ]] && NODE_TOKEN="$EXISTING_TOKEN"
    [[ -n "$NODE_ID" && -n "${EXISTING_NODE_ID:-}" && "$NODE_ID" != "$EXISTING_NODE_ID" ]] && {
      echo "Refusing reconfigure: local node_id ($EXISTING_NODE_ID) does not match --node-id ($NODE_ID)." >&2
      exit 1
    }
    [[ -z "$NODE_ID" && -n "${EXISTING_NODE_ID:-}" ]] && NODE_ID="$EXISTING_NODE_ID"
    [[ -n "${EXISTING_NODE_NAME:-}" ]] && NODE_NAME="$EXISTING_NODE_NAME"
    [[ -z "$REGION" && -n "${EXISTING_REGION:-}" ]] && REGION="$EXISTING_REGION"
    [[ -n "${EXISTING_ROLES:-}" ]] && ROLES="$EXISTING_ROLES"
    [[ -n "${EXISTING_CAPABILITIES:-}" ]] && CAPABILITIES="$EXISTING_CAPABILITIES"
    [[ -n "${EXISTING_INTERVAL:-}" ]] && INTERVAL_SECONDS="$EXISTING_INTERVAL"
    [[ "${EXISTING_INSECURE:-false}" == "true" ]] && ALLOW_INSECURE="true"
  elif [[ -f "$LEGACY_ENV" ]]; then
    echo "Migrating legacy node identity from $LEGACY_ENV ..."
    # shellcheck disable=SC1090
    . "$LEGACY_ENV"
    [[ -z "$ENDPOINT" && -n "${CONTROL_PLANE_URL:-}" ]] && ENDPOINT="$CONTROL_PLANE_URL"
    [[ -z "$NODE_TOKEN" && -n "${NODE_TOKEN:-}" ]] && NODE_TOKEN="$NODE_TOKEN"
    [[ -n "$NODE_ID" && -n "${NODE_ID:-}" ]] && true
    [[ -z "$NODE_ID" && -n "${NODE_ID:-}" ]] && true
    [[ -z "$REGION" && -n "${NODE_REGION:-}" && "${NODE_REGION:-}" != "--" ]] && REGION="$NODE_REGION"
    [[ -n "${NODE_NAME:-}" ]] && NODE_NAME="$NODE_NAME"
    [[ -n "${INTERVAL_SECONDS:-}" ]] && INTERVAL_SECONDS="$INTERVAL_SECONDS"
  else
    echo "No existing agent config found ($CONFIG_FILE or $LEGACY_ENV). Pass --enrollment-key or --token instead." >&2
    exit 1
  fi
fi

# Read credentials if requested via tty/file
if [[ "$NODE_TOKEN_SOURCE" == "tty" ]]; then
  NODE_TOKEN="$(read_secret_tty 'Paste X-Node-Token: ')"
elif [[ -n "$NODE_TOKEN_SOURCE" && "$NODE_TOKEN_SOURCE" != "arg" ]]; then
  NODE_TOKEN="$(read_secret_file "$NODE_TOKEN_SOURCE")"
fi

if [[ "$ENROLLMENT_KEY_SOURCE" == "tty" ]]; then
  ENROLLMENT_KEY="$(read_secret_tty 'Paste Enrollment Key: ')"
elif [[ -n "$ENROLLMENT_KEY_SOURCE" && "$ENROLLMENT_KEY_SOURCE" != "arg" ]]; then
  ENROLLMENT_KEY="$(read_secret_file "$ENROLLMENT_KEY_SOURCE")"
fi

if [[ -z "$ENDPOINT" ]]; then
  echo "Error: --endpoint (-e) is required." >&2
  usage >&2
  exit 2
fi
if [[ -z "$NODE_TOKEN" && -z "$ENROLLMENT_KEY" ]]; then
  echo "Error: provide either --enrollment-key / --enrollment-key-stdin or --token / --token-stdin." >&2
  usage >&2
  exit 2
fi

ENDPOINT="$(normalize_endpoint "$ENDPOINT")"
CONTROL_BASE="${ENDPOINT%/api}"
AGENT_DOWNLOAD_URL="$CONTROL_BASE/install-agent.py"

CURL_OPTS=(-fsSL --connect-timeout 10 --max-time 30)
if [[ "$ALLOW_INSECURE" == "true" ]]; then
  CURL_OPTS+=(-k)
fi

echo "Downloading VPSAggregation agent from $AGENT_DOWNLOAD_URL ..."
install -d -m 0755 "$INSTALL_DIR"
install -d -m 0700 "$CONFIG_DIR" "$STATE_DIR"

TMP_AGENT="$(mktemp "$INSTALL_DIR/.vpsagg_agent.XXXXXX")"
trap 'rm -f "$TMP_AGENT"' EXIT
if ! curl "${CURL_OPTS[@]}" "$AGENT_DOWNLOAD_URL" -o "$TMP_AGENT"; then
  echo "Failed to download agent from $AGENT_DOWNLOAD_URL" >&2
  exit 1
fi
if ! python3 -m py_compile "$TMP_AGENT" 2>/dev/null; then
  echo "Downloaded agent failed syntax validation." >&2
  exit 1
fi
chmod 0755 "$TMP_AGENT"
mv -f "$TMP_AGENT" "$AGENT_BIN"
trap - EXIT

echo "Writing agent config to $CONFIG_FILE ..."
VPSAGG_CFG_ENDPOINT="$ENDPOINT" \
VPSAGG_CFG_NODE_ID="$NODE_ID" \
VPSAGG_CFG_NODE_NAME="$NODE_NAME" \
VPSAGG_CFG_REGION="$REGION" \
VPSAGG_CFG_IP="$NODE_IP" \
VPSAGG_CFG_ROLES="$ROLES" \
VPSAGG_CFG_CAPABILITIES="$CAPABILITIES" \
VPSAGG_CFG_INTERVAL="$INTERVAL_SECONDS" \
VPSAGG_CFG_STATE_PATH="$STATE_FILE" \
VPSAGG_CFG_INSECURE="$ALLOW_INSECURE" \
python3 - "$CONFIG_FILE" 3< <(printf '%s' "$NODE_TOKEN") 4< <(printf '%s' "$ENROLLMENT_KEY") <<'PY'
import json, os, sys

def csv(name):
    return [item.strip() for item in os.environ.get(name, "").split(",") if item.strip()]

insecure = os.environ.get("VPSAGG_CFG_INSECURE", "false").lower() == "true"
try:
    interval = max(5, int(float(os.environ.get("VPSAGG_CFG_INTERVAL", "15"))))
except ValueError:
    interval = 15

cfg = {
    "endpoint": os.environ["VPSAGG_CFG_ENDPOINT"],
    "node_token": os.fdopen(3).read().strip(),
    "enrollment_key": os.fdopen(4).read().strip(),
    "node_id": os.environ.get("VPSAGG_CFG_NODE_ID", "").strip(),
    "node_name": os.environ.get("VPSAGG_CFG_NODE_NAME", "").strip(),
    "region": os.environ.get("VPSAGG_CFG_REGION", "").strip().upper(),
    "ip_address": os.environ.get("VPSAGG_CFG_IP", "").strip(),
    "roles": csv("VPSAGG_CFG_ROLES") or ["worker"],
    "capabilities": csv("VPSAGG_CFG_CAPABILITIES"),
    "state_path": os.environ["VPSAGG_CFG_STATE_PATH"],
    "interval_seconds": interval,
    "capability_sync_seconds": max(60, interval),
    "request_timeout_seconds": 10,
    "verify_tls": not insecure,
    "allow_insecure_transport": insecure,
}
tmp = sys.argv[1] + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(cfg, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
os.chmod(tmp, 0o600)
os.replace(tmp, sys.argv[1])
PY

echo "Verifying registration & initial heartbeat ..."
if ! "$AGENT_BIN" --config "$CONFIG_FILE" --once; then
  echo "Initial registration or heartbeat failed. Check endpoint, enrollment key / token, and network." >&2
  exit 1
fi

# Scrub enrollment_key from config.json once state.json holds the per-node X-Node-Token
python3 - "$CONFIG_FILE" "$STATE_FILE" <<'PY'
import json, os, sys
from pathlib import Path

cfg_path = Path(sys.argv[1])
st_path = Path(sys.argv[2])
if st_path.is_file():
    st = json.loads(st_path.read_text(encoding="utf-8"))
    if st.get("node_token"):
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        changed = False
        if cfg.get("enrollment_key"):
            cfg["enrollment_key"] = ""
            changed = True
        if st.get("node_id") and not cfg.get("node_id"):
            cfg["node_id"] = st["node_id"]
            changed = True
        if changed:
            tmp = str(cfg_path) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(cfg, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, cfg_path)
PY

stop_legacy_services

PYTHON_BIN="$(command -v python3)"
SCHEDULER="none"

if use_systemd; then
  SCHEDULER="systemd"
  cat >"$SYSTEMD_UNIT" <<EOF
[Unit]
Description=VPSAggregation Node Agent
Wants=network-online.target
After=network-online.target tailscaled.service

[Service]
Type=simple
User=root
Group=root
UMask=0077
ExecStart=$PYTHON_BIN $AGENT_BIN --config $CONFIG_FILE
Restart=on-failure
RestartSec=5s
TimeoutStopSec=20s

[Install]
WantedBy=multi-user.target
EOF
  chmod 0644 "$SYSTEMD_UNIT"
  systemctl daemon-reload
  if [[ "$START_SERVICE" == "true" ]]; then
    systemctl enable --now vpsaggregation-agent.service
    systemctl restart vpsaggregation-agent.service
  fi
elif use_launchd; then
  SCHEDULER="launchd"
  mkdir -p "$LAUNCHD_DIR"
  cat >"$LAUNCHD_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.vpsaggregation.agent</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON_BIN</string>
    <string>$AGENT_BIN</string>
    <string>--config</string>
    <string>$CONFIG_FILE</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>/var/log/vpsaggregation-agent.log</string>
  <key>StandardErrorPath</key><string>/var/log/vpsaggregation-agent.err</string>
</dict>
</plist>
EOF
  chmod 0644 "$LAUNCHD_PLIST"
  if [[ "$START_SERVICE" == "true" ]]; then
    launchctl bootout system "$LAUNCHD_PLIST" >/dev/null 2>&1 || true
    launchctl bootstrap system "$LAUNCHD_PLIST" >/dev/null 2>&1 || launchctl load -w "$LAUNCHD_PLIST"
  fi
elif use_synology_rc; then
  SCHEDULER="synology-rc"
  mkdir -p "$SYNOLOGY_RC_DIR"
  cat >"$SYNOLOGY_RC" <<EOF
#!/bin/sh
PYTHON_BIN='$PYTHON_BIN'
AGENT_BIN='$AGENT_BIN'
CONFIG_FILE='$CONFIG_FILE'
PID_FILE='$SYNOLOGY_PID'
LOG_FILE='$SYNOLOGY_LOG'

is_running() {
  [ -s "\$PID_FILE" ] || return 1
  pid="\$(cat "\$PID_FILE" 2>/dev/null)"
  [ -n "\$pid" ] && kill -0 "\$pid" 2>/dev/null
}

case "\${1:-}" in
  start)
    if is_running; then exit 0; fi
    rm -f "\$PID_FILE"
    nohup "\$PYTHON_BIN" "\$AGENT_BIN" --config "\$CONFIG_FILE" >>"\$LOG_FILE" 2>&1 </dev/null &
    echo "\$!" >"\$PID_FILE"
    chmod 0600 "\$PID_FILE"
    ;;
  stop)
    if is_running; then
      kill "\$(cat "\$PID_FILE")" 2>/dev/null || true
    fi
    rm -f "\$PID_FILE"
    ;;
  restart) "\$0" stop; sleep 1; "\$0" start ;;
  status)
    if is_running; then
      echo "VPSAggregation agent running (PID \$(cat "\$PID_FILE"))"
      exit 0
    fi
    echo "VPSAggregation agent not running"
    exit 1
    ;;
  *) echo "Usage: \$0 {start|stop|restart|status}" >&2; exit 2 ;;
esac
EOF
  chmod 0755 "$SYNOLOGY_RC"
  if [[ "$START_SERVICE" == "true" ]]; then
    "$SYNOLOGY_RC" restart
  fi
else
  SCHEDULER="background"
  if [[ "$START_SERVICE" == "true" ]]; then
    nohup "$PYTHON_BIN" "$AGENT_BIN" --config "$CONFIG_FILE" >>/var/log/vpsaggregation-agent.log 2>&1 </dev/null &
  fi
fi

"$AGENT_BIN" --config "$CONFIG_FILE" \
  --report-install-result success \
  --scheduler "$SCHEDULER" \
  --install-message "Agent installed and started ($SCHEDULER)" || true

REGISTERED_ID="$(python3 -c 'import json; print(json.load(open("'"$STATE_FILE"'")).get("node_id",""))' 2>/dev/null || true)"
echo "=== VPSAggregation Node Agent Installed ==="
echo "Node ID:   ${REGISTERED_ID:-$NODE_ID}"
echo "Endpoint:  $ENDPOINT"
echo "Scheduler: $SCHEDULER"
echo "Status:    curl -fsSL $CONTROL_BASE/install-node.sh | sudo bash -s -- --status"
'''


_PROVIDER_AGENT_ALLOWLIST = frozenset(
    {
        "__init__.py",
        "data_endpoint_policy.py",
        "provider_reverse.py",
        "provider_runtime.py",
        "provider_server.py",
        "provider_sync.py",
        "tailscale_localapi.py",
        "transfer_auth.py",
    }
)


def _locate_provider_agent_module(filename: str) -> Path:
    if filename not in _PROVIDER_AGENT_ALLOWLIST:
        raise FileNotFoundError(filename)
    here = Path(__file__).resolve()
    agent_dir = here.parents[2] / "agent"
    candidate = agent_dir / filename
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(f"app/agent/{filename} not found")


PROVIDER_INSTALL_SCRIPT = r'''#!/usr/bin/env bash
set -euo pipefail

ENDPOINT=""
NODE_ID=""
NODE_TOKEN=""
NODE_TOKEN_SOURCE=""
PUBLIC_HOST=""
TLS_PORT="18444"
BIND_PORT="18180"
PROVIDER_ROOT="/srv/fognas-provider"
CERT_SOURCE=""
KEY_SOURCE=""
CA_SOURCE=""
REGION=""
NODE_NAME="$(hostname 2>/dev/null || echo fognas-provider)"
ENROLLMENT_KEY=""
ENROLLMENT_KEY_SOURCE=""
TAGS="external_provider"
ALLOW_UPLOAD_OPT_IN="false"
START_SERVICE="true"
ACTION="install"

APP_ROOT="${FOGNAS_PROVIDER_APP_ROOT:-/opt/fognas-provider}"
ETC_DIR="${FOGNAS_PROVIDER_ETC_DIR:-/etc/fognas-provider}"
SYSTEMD_DIR="${VPSAGG_SYSTEMD_DIR:-/etc/systemd/system}"
AGENT_CONFIG_FILE="${VPSAGG_AGENT_CONFIG_DIR:-/etc/vpsaggregation-agent}/config.json"
AGENT_STATE_FILE="${VPSAGG_AGENT_STATE_DIR:-/var/lib/vpsaggregation-agent}/state.json"

ENV_FILE="$ETC_DIR/provider.env"
TLS_ENV_FILE="$ETC_DIR/tls.env"
CERT_FILE="$ETC_DIR/server.crt"
KEY_FILE="$ETC_DIR/server.key"
CA_FILE="$ETC_DIR/ca.crt"
PROVIDER_USER="${FOGNAS_PROVIDER_USER:-fognas-provider}"
TLS_USER="${FOGNAS_TLS_USER:-fognas-tls}"
PROVIDER_UNIT="$SYSTEMD_DIR/fognas-provider.service"
TLS_UNIT="$SYSTEMD_DIR/fognas-provider-tls.service"

usage() {
  cat <<'EOF'
FogNAS Public-IP External Transport Node Installer (direct_https, zero Tailscale)

Usage:
  Install on a Linux host that already has /etc/vpsaggregation-agent/config.json:
    bash install-provider.sh -e https://v.fogidc.com/api --public-host <IP_OR_DOMAIN> \
      --cert /path/server.crt --key /path/server.key [--ca-file /path/ca.crt]

  Or register + install in one step using an enrollment key or per-node token:
    bash install-provider.sh -e https://v.fogidc.com/api --token-stdin --node-id <ID> \
      --public-host <IP_OR_DOMAIN> --cert /path/server.crt --key /path/server.key

Options:
  -e, --endpoint URL           Control-plane URL (e.g. https://v.fogidc.com/api)
      --node-id ID             Node ID (auto-read from vpsaggregation-agent state if omitted)
  -t, --token TOKEN            Per-node X-Node-Token
      --token-stdin            Read X-Node-Token privately from terminal
      --token-file PATH        Read X-Node-Token from a file
  -k, --enrollment-key KEY     Optional enrollment key to install heartbeat agent first
      --enrollment-key-stdin   Read enrollment key privately from terminal
      --public-host HOST       Public IP or DNS hostname reachable on --tls-port
      --tls-port PORT          Public HTTPS port (default: 18444)
      --bind-port PORT         Loopback HTTP port (default: 18180)
      --root DIR               Export & upload staging directory (default: /srv/fognas-provider)
      --cert PATH              Path to TLS certificate PEM (installed to /etc/fognas-provider/server.crt)
      --key PATH               Path to TLS private key PEM (installed to /etc/fognas-provider/server.key)
      --ca-file PATH           Optional FogNAS private CA PEM (installed to /etc/fognas-provider/ca.crt)
      --region CODE            Region code when registering a new node (e.g. JP, US, HK, CN)
      --node-name NAME         Display name when registering a new node
      --allow-upload           Tag node with upload_provider so CN/home nodes may join direct upload
      --no-start               Install files without starting systemd services
      --status                 Print provider runtime and TLS gateway status
      --uninstall              Stop and remove fognas-provider systemd services (preserves data root)
  -h, --help                   Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -e|--endpoint) ENDPOINT="${2:-}"; shift 2 ;;
    --node-id) NODE_ID="${2:-}"; shift 2 ;;
    -t|--token) NODE_TOKEN="${2:-}"; NODE_TOKEN_SOURCE="arg"; shift 2 ;;
    --token-stdin) NODE_TOKEN_SOURCE="tty"; shift ;;
    --token-file) NODE_TOKEN_SOURCE="${2:-}"; shift 2 ;;
    -k|--enrollment-key) ENROLLMENT_KEY="${2:-}"; ENROLLMENT_KEY_SOURCE="arg"; shift 2 ;;
    --enrollment-key-stdin) ENROLLMENT_KEY_SOURCE="tty"; shift ;;
    --public-host) PUBLIC_HOST="${2:-}"; shift 2 ;;
    --tls-port) TLS_PORT="${2:-18444}"; shift 2 ;;
    --bind-port) BIND_PORT="${2:-18180}"; shift 2 ;;
    --root) PROVIDER_ROOT="${2:-/srv/fognas-provider}"; shift 2 ;;
    --cert) CERT_SOURCE="${2:-}"; shift 2 ;;
    --key) KEY_SOURCE="${2:-}"; shift 2 ;;
    --ca-file) CA_SOURCE="${2:-}"; shift 2 ;;
    --region) REGION="${2:-}"; shift 2 ;;
    --node-name) NODE_NAME="${2:-}"; shift 2 ;;
    --allow-upload) ALLOW_UPLOAD_OPT_IN="true"; shift ;;
    --no-start) START_SERVICE="false"; shift ;;
    --status) ACTION="status"; shift ;;
    --uninstall) ACTION="uninstall"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

normalize_endpoint() {
  local raw="${1%/}"
  if [[ "$raw" != */api ]]; then
    raw="$raw/api"
  fi
  printf '%s' "$raw"
}

read_secret_tty() {
  local prompt="$1"
  local value=""
  if [[ ! -r /dev/tty || ! -w /dev/tty ]]; then
    echo "A terminal (/dev/tty) is required for interactive secret input." >&2
    return 1
  fi
  printf '%s' "$prompt" >/dev/tty
  IFS= read -r -s value </dev/tty || { printf '\n' >/dev/tty; return 1; }
  printf '\n' >/dev/tty
  printf '%s' "$value"
}

read_secret_file() {
  local path="$1"
  if [[ -z "$path" || ! -f "$path" || ! -r "$path" ]]; then
    echo "Credential file missing or unreadable: $path" >&2
    return 1
  fi
  tr -d '\r\n' <"$path"
}

show_status() {
  echo "=== FogNAS External Transport Provider Status ==="
  echo "App root:  $APP_ROOT"
  echo "Env file:  $ENV_FILE ($(test -f "$ENV_FILE" && echo present || echo missing))"
  echo "TLS cert:  $CERT_FILE ($(test -f "$CERT_FILE" && echo present || echo missing))"
  if command -v systemctl >/dev/null 2>&1; then
    systemctl is-active fognas-provider.service || true
    systemctl is-active fognas-provider-tls.service || true
  fi
  if curl --noproxy '*' -fsS --max-time 3 "http://127.0.0.1:${BIND_PORT}/agent/health" >/dev/null 2>&1; then
    echo "Loopback health: OK (127.0.0.1:${BIND_PORT})"
  else
    echo "Loopback health: UNREACHABLE (127.0.0.1:${BIND_PORT})"
  fi
}

uninstall_provider() {
  if command -v systemctl >/dev/null 2>&1; then
    systemctl disable --now fognas-provider-tls.service fognas-provider.service >/dev/null 2>&1 || true
  fi
  rm -f "$PROVIDER_UNIT" "$TLS_UNIT"
  if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload >/dev/null 2>&1 || true
  fi
  rm -rf "$APP_ROOT"
  echo "FogNAS provider services removed (data root preserved at $PROVIDER_ROOT)."
}

if [[ "$ACTION" == "status" ]]; then
  show_status
  exit 0
fi

if [[ "$ACTION" == "uninstall" ]]; then
  uninstall_provider
  exit 0
fi

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Please run install-provider.sh as root (sudo)." >&2
  exit 1
fi

command -v python3 >/dev/null 2>&1 || { echo "python3 (3.9+) is required." >&2; exit 1; }
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
  echo "python3 3.9 or newer is required (found $(python3 -V 2>&1))." >&2
  exit 1
fi
command -v curl >/dev/null 2>&1 || { echo "curl is required." >&2; exit 1; }

if [[ "$NODE_TOKEN_SOURCE" == "tty" ]]; then
  NODE_TOKEN="$(read_secret_tty 'Enter per-node X-Node-Token: ')"
elif [[ -n "$NODE_TOKEN_SOURCE" && "$NODE_TOKEN_SOURCE" != "arg" ]]; then
  NODE_TOKEN="$(read_secret_file "$NODE_TOKEN_SOURCE")"
fi

if [[ "$ENROLLMENT_KEY_SOURCE" == "tty" ]]; then
  ENROLLMENT_KEY="$(read_secret_tty 'Enter enrollment key: ')"
fi

# Read existing agent config/state if present to reuse endpoint, node_id, and node_token
if [[ -f "$AGENT_CONFIG_FILE" || -f "$AGENT_STATE_FILE" ]]; then
  read -r EXISTING_ENDPOINT EXISTING_NODE_ID EXISTING_TOKEN < <(
    python3 - "$AGENT_CONFIG_FILE" "$AGENT_STATE_FILE" <<'PY'
import json, sys
from pathlib import Path
cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")) if Path(sys.argv[1]).is_file() else {}
st = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")) if Path(sys.argv[2]).is_file() else {}
print(
    (cfg.get("endpoint") or "").strip() or "-",
    (st.get("node_id") or cfg.get("node_id") or "").strip() or "-",
    (st.get("node_token") or cfg.get("node_token") or "").strip() or "-",
)
PY
  )
  [[ -z "$ENDPOINT" && "$EXISTING_ENDPOINT" != "-" ]] && ENDPOINT="$EXISTING_ENDPOINT"
  [[ -z "$NODE_ID" && "$EXISTING_NODE_ID" != "-" ]] && NODE_ID="$EXISTING_NODE_ID"
  [[ -z "$NODE_TOKEN" && "$EXISTING_TOKEN" != "-" ]] && NODE_TOKEN="$EXISTING_TOKEN"
fi

if [[ -z "$ENDPOINT" ]]; then
  echo "ERROR: --endpoint is required (e.g. https://v.fogidc.com/api)." >&2
  exit 2
fi

ENDPOINT="$(normalize_endpoint "$ENDPOINT")"
CONTROL_BASE="${ENDPOINT%/api}"

# Optional: register/install the heartbeat agent first when enrollment key is supplied
if [[ -n "$ENROLLMENT_KEY" && -z "$NODE_TOKEN" ]]; then
  TMP_AGENT_INSTALLER="$(mktemp /tmp/fognas-install-node.XXXXXX.sh)"
  trap 'rm -f "$TMP_AGENT_INSTALLER"' EXIT
  curl --noproxy '*' -fsSL "$CONTROL_BASE/install-node.sh" -o "$TMP_AGENT_INSTALLER"
  chmod 0700 "$TMP_AGENT_INSTALLER"
  KEY_TMP="$(mktemp /tmp/fognas-enroll-key.XXXXXX)"
  chmod 0600 "$KEY_TMP"
  printf '%s' "$ENROLLMENT_KEY" >"$KEY_TMP"
  AGENT_ARGS=(-e "$ENDPOINT" --enrollment-key-file "$KEY_TMP" --roles "provider" --node-name "$NODE_NAME")
  [[ -n "$NODE_ID" ]] && AGENT_ARGS+=(--node-id "$NODE_ID")
  [[ -n "$REGION" ]] && AGENT_ARGS+=(--region "$REGION")
  [[ -n "$PUBLIC_HOST" ]] && AGENT_ARGS+=(--ip "$PUBLIC_HOST")
  bash "$TMP_AGENT_INSTALLER" "${AGENT_ARGS[@]}"
  rm -f "$KEY_TMP" "$TMP_AGENT_INSTALLER"
  read -r NODE_ID NODE_TOKEN < <(
    python3 - "$AGENT_CONFIG_FILE" "$AGENT_STATE_FILE" <<'PY'
import json, sys
from pathlib import Path
cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")) if Path(sys.argv[1]).is_file() else {}
st = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")) if Path(sys.argv[2]).is_file() else {}
print((st.get("node_id") or cfg.get("node_id") or "").strip(), (st.get("node_token") or cfg.get("node_token") or "").strip())
PY
  )
fi

if [[ -z "$NODE_ID" || -z "$NODE_TOKEN" ]]; then
  echo "ERROR: Both --node-id and --token (or an already-enrolled /etc/vpsaggregation-agent) are required." >&2
  exit 2
fi

if [[ -z "$PUBLIC_HOST" ]]; then
  echo "ERROR: --public-host <PUBLIC_IP_OR_DOMAIN> is required for public-IP direct_https mode." >&2
  exit 2
fi

if [[ "$PUBLIC_HOST" == *:* && "$PUBLIC_HOST" != \[*\] ]]; then
  ENDPOINT_BASE="https://[${PUBLIC_HOST}]:${TLS_PORT}"
else
  ENDPOINT_BASE="https://${PUBLIC_HOST}:${TLS_PORT}"
fi

umask 077

ensure_system_user() {
  local user_name="$1"
  local nologin_shell="/usr/sbin/nologin"
  [[ -x "$nologin_shell" ]] || nologin_shell="/sbin/nologin"
  [[ -x "$nologin_shell" ]] || nologin_shell="/bin/false"
  if ! id -u "$user_name" >/dev/null 2>&1; then
    if command -v useradd >/dev/null 2>&1; then
      useradd --system --no-create-home --shell "$nologin_shell" --user-group "$user_name"
    elif command -v adduser >/dev/null 2>&1; then
      adduser --system --no-create-home --group --shell "$nologin_shell" "$user_name"
    else
      echo "ERROR: Cannot create unprivileged user '$user_name' (useradd/adduser missing)." >&2
      exit 6
    fi
  fi
}

ensure_system_user "$PROVIDER_USER"
ensure_system_user "$TLS_USER"

install -d -m 0755 "$APP_ROOT/app/agent"
install -d -m 0755 "$ETC_DIR"
install -d -o "$PROVIDER_USER" -g "$PROVIDER_USER" -m 0750 "$PROVIDER_ROOT"

STAGE_DIR="$(mktemp -d /tmp/fognas-provider-stage.XXXXXX)"
trap 'rm -rf "$STAGE_DIR"' EXIT

if [[ -n "$CA_SOURCE" ]]; then
  install -o root -g root -m 0644 "$CA_SOURCE" "$CA_FILE"
elif [[ ! -f "$CA_FILE" ]]; then
  if curl --noproxy '*' -fsSL "$CONTROL_BASE/provider-ca.crt" -o "$STAGE_DIR/ca.crt" 2>/dev/null; then
    install -o root -g root -m 0644 "$STAGE_DIR/ca.crt" "$CA_FILE"
  fi
fi

if [[ -n "$CERT_SOURCE" ]]; then
  install -o root -g root -m 0644 "$CERT_SOURCE" "$CERT_FILE"
fi
if [[ -n "$KEY_SOURCE" ]]; then
  install -o root -g "$TLS_USER" -m 0640 "$KEY_SOURCE" "$KEY_FILE"
fi

if [[ ! -f "$CERT_FILE" || ! -f "$KEY_FILE" ]]; then
  command -v openssl >/dev/null 2>&1 || {
    echo "ERROR: openssl is required to generate a local private key and CSR automatically." >&2
    exit 3
  }
  echo "Generating local ECDSA P-256 key and requesting FogNAS Private-CA certificate..."
  openssl ecparam -name prime256v1 -genkey -noout -out "$STAGE_DIR/server.key"
  chmod 0600 "$STAGE_DIR/server.key"
  openssl req -new -key "$STAGE_DIR/server.key" -subj "/O=FogNAS/CN=${NODE_ID}" -out "$STAGE_DIR/server.csr"

  CURL_AUTH_CFG="$STAGE_DIR/curl-auth.cfg"
  install -m 0600 /dev/null "$CURL_AUTH_CFG"
  printf 'header = "X-Node-Token: %s"\n' "$NODE_TOKEN" >"$CURL_AUTH_CFG"

  python3 - "$STAGE_DIR/server.csr" "$STAGE_DIR/csr-payload.json" <<'PY'
import json, sys
from pathlib import Path
csr = Path(sys.argv[1]).read_text(encoding="utf-8")
Path(sys.argv[2]).write_text(json.dumps({"csr_pem": csr}), encoding="utf-8")
PY

  HTTP_CODE="$(
    curl --noproxy '*' -sS --max-time 20 \
      --config "$CURL_AUTH_CFG" \
      -H "Content-Type: application/json" \
      --data-binary @"$STAGE_DIR/csr-payload.json" \
      -o "$STAGE_DIR/cert-resp.json" \
      -w '%{http_code}' \
      "$ENDPOINT/nodes/self/provider-certificate" || echo "000"
  )"
  rm -f "$CURL_AUTH_CFG"

  if [[ "$HTTP_CODE" != "200" ]]; then
    echo "ERROR: Automatic certificate signing failed (HTTP ${HTTP_CODE})." >&2
    if [[ "$HTTP_CODE" == "403" ]]; then
      echo "Hint: First add node '${NODE_ID}' to an enabled 'storage' resource pool on ${CONTROL_BASE}, then re-run." >&2
    elif [[ "$HTTP_CODE" == "503" ]]; then
      echo "Hint: Online CA signing is disabled on the control plane; issue certs offline with control-plane/scripts/issue_provider_cert.py and pass --cert / --key." >&2
    fi
    cat "$STAGE_DIR/cert-resp.json" >&2 || true
    echo "" >&2
    exit 3
  fi

  python3 - "$STAGE_DIR/cert-resp.json" "$STAGE_DIR/server.crt" "$STAGE_DIR/ca.crt" <<'PY'
import json, sys
from pathlib import Path
data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
Path(sys.argv[2]).write_text(data["certificate_pem"], encoding="utf-8")
Path(sys.argv[3]).write_text(data["ca_certificate_pem"], encoding="utf-8")
PY
  openssl verify -CAfile "$STAGE_DIR/ca.crt" "$STAGE_DIR/server.crt" >/dev/null
  install -o root -g root -m 0644 "$STAGE_DIR/ca.crt" "$CA_FILE"
  install -o root -g root -m 0644 "$STAGE_DIR/server.crt" "$CERT_FILE"
  install -o root -g "$TLS_USER" -m 0640 "$STAGE_DIR/server.key" "$KEY_FILE"
fi

# Ensure strict ownership on pre-existing key/cert even on reconfigure
chown root:"$TLS_USER" "$KEY_FILE"
chmod 0640 "$KEY_FILE"
chown root:root "$CERT_FILE"
chmod 0644 "$CERT_FILE"

MODULES=(
  "__init__.py"
  "data_endpoint_policy.py"
  "provider_runtime.py"
  "provider_server.py"
  "provider_sync.py"
  "tailscale_localapi.py"
  "transfer_auth.py"
)

printf '' >"$APP_ROOT/app/__init__.py"
chmod 0644 "$APP_ROOT/app/__init__.py"
for mod in "${MODULES[@]}"; do
  curl --noproxy '*' -fsSL "$CONTROL_BASE/provider-agent/$mod" -o "$STAGE_DIR/$mod"
  python3 -m py_compile "$STAGE_DIR/$mod"
  install -o root -g root -m 0644 "$STAGE_DIR/$mod" "$APP_ROOT/app/agent/$mod"
done

# Provider runtime env (contains X-Node-Token; readable ONLY by root and fognas-provider)
cat >"$ENV_FILE" <<EOF
VPSAGG_DATA_PLANE_MODES=provider
VPSAGG_CONTROL_URL=$ENDPOINT
VPSAGG_NODE_ID=$NODE_ID
VPSAGG_NODE_TOKEN=$NODE_TOKEN
VPSAGG_PROVIDER_ROOT=$PROVIDER_ROOT
VPSAGG_PROVIDER_ENDPOINT=$ENDPOINT_BASE
VPSAGG_PROVIDER_BIND_HOST=127.0.0.1
VPSAGG_PROVIDER_BIND_PORT=$BIND_PORT
EOF
if [[ -f "$CA_FILE" ]]; then
  echo "VPSAGG_PROVIDER_CA_FILE=$CA_FILE" >>"$ENV_FILE"
fi
chown root:"$PROVIDER_USER" "$ENV_FILE"
chmod 0640 "$ENV_FILE"

# TLS proxy env (contains ZERO node token; readable ONLY by root and fognas-tls)
cat >"$TLS_ENV_FILE" <<EOF
VPSAGG_PROVIDER_BIND_HOST=127.0.0.1
VPSAGG_PROVIDER_BIND_PORT=$BIND_PORT
VPSAGG_TLS_LISTEN_HOST=0.0.0.0
VPSAGG_TLS_LISTEN_PORT=$TLS_PORT
VPSAGG_TLS_CERT_FILE=$CERT_FILE
VPSAGG_TLS_KEY_FILE=$KEY_FILE
EOF
chown root:"$TLS_USER" "$TLS_ENV_FILE"
chmod 0640 "$TLS_ENV_FILE"

cat >"$PROVIDER_UNIT" <<EOF
[Unit]
Description=FogNAS External Transport Provider (direct_https loopback)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$PROVIDER_USER
Group=$PROVIDER_USER
WorkingDirectory=$APP_ROOT
Environment=PYTHONPATH=$APP_ROOT
EnvironmentFile=$ENV_FILE
ExecStart=/usr/bin/python3 -m app.agent.provider_runtime serve
Restart=always
RestartSec=3s
TimeoutStopSec=15s
NoNewPrivileges=true
PrivateTmp=true
PrivateDevices=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=$PROVIDER_ROOT
InaccessiblePaths=$KEY_FILE $TLS_ENV_FILE
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
CapabilityBoundingSet=
AmbientCapabilities=
UMask=0077
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
EOF

cat >"$TLS_UNIT" <<EOF
[Unit]
Description=FogNAS External Transport Provider TLS Gateway (:${TLS_PORT})
After=fognas-provider.service network-online.target
Wants=fognas-provider.service

[Service]
Type=simple
User=$TLS_USER
Group=$TLS_USER
WorkingDirectory=$APP_ROOT
Environment=PYTHONPATH=$APP_ROOT
EnvironmentFile=$TLS_ENV_FILE
ExecStart=/usr/bin/python3 -m app.agent.provider_runtime tls-proxy
Restart=always
RestartSec=3s
TimeoutStopSec=15s
NoNewPrivileges=true
PrivateTmp=true
PrivateDevices=true
ProtectHome=true
ProtectSystem=strict
InaccessiblePaths=$ENV_FILE $PROVIDER_ROOT
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
CapabilityBoundingSet=
AmbientCapabilities=
UMask=0077
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
EOF

chmod 0644 "$PROVIDER_UNIT" "$TLS_UNIT"

if [[ "$START_SERVICE" == "true" ]] && command -v systemctl >/dev/null 2>&1; then
  systemctl daemon-reload
  systemctl enable --now fognas-provider.service fognas-provider-tls.service
  systemctl restart fognas-provider.service fognas-provider-tls.service

  READY="false"
  V1_ENABLED="true"
  for _ in $(seq 1 20); do
    HEALTH_JSON="$(curl --noproxy '*' -fsS --max-time 3 "http://127.0.0.1:${BIND_PORT}/agent/health" 2>/dev/null || true)"
    if [[ -n "$HEALTH_JSON" ]] && printf '%s' "$HEALTH_JSON" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d.get("upload_capable") is True or d.get("relay_v2") is True' 2>/dev/null; then
      if printf '%s' "$HEALTH_JSON" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d.get("upload_capable") is False' 2>/dev/null; then
        V1_ENABLED="false"
      fi
      READY="true"
      break
    fi
    sleep 1
  done
  if [[ "$READY" != "true" ]]; then
    echo "ERROR: fognas-provider failed local health check on 127.0.0.1:${BIND_PORT}" >&2
    exit 4
  fi
  PROBE_CODE="$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' --max-time 5 "http://127.0.0.1:${BIND_PORT}/agent/files/probe" || true)"
  if [[ "$V1_ENABLED" == "false" ]]; then
    if [[ "$PROBE_CODE" != "410" ]]; then
      echo "ERROR: expected HTTP 410 on retired v1 probe (--disable-v1), got ${PROBE_CODE}" >&2
      exit 5
    fi
    R2_PROBE_CODE="$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' --max-time 5 "http://127.0.0.1:${BIND_PORT}/agent/v2/relay/probe/chunks/0" || true)"
    if [[ "$R2_PROBE_CODE" != "401" ]]; then
      echo "ERROR: expected HTTP 401 on unauthenticated relay-v2 probe, got ${R2_PROBE_CODE}" >&2
      exit 5
    fi
  elif [[ "$PROBE_CODE" != "401" ]]; then
    echo "ERROR: expected HTTP 401 on unauthenticated probe, got ${PROBE_CODE}" >&2
    exit 5
  fi
fi

echo "=== FogNAS External Transport Provider Installed ==="
echo "Node ID:       $NODE_ID"
echo "Public URL:    $ENDPOINT_BASE"
echo "Data root:     $PROVIDER_ROOT (owner: $PROVIDER_USER)"
echo "TLS gateway:   :$TLS_PORT (owner: $TLS_USER, isolated from node token)"
echo "Next step:     Ensure node '$NODE_ID' is enabled in a 'storage' resource pool on $CONTROL_BASE."
if [[ "$ALLOW_UPLOAD_OPT_IN" == "true" ]]; then
  echo "Upload opt-in: Have an administrator add tag 'upload_provider' (plus 'allow_cn_egress' for CN nodes) via PATCH /api/nodes/${NODE_ID}."
fi
'''


@router.get("/provider-ca.crt")
@router.get("/api/provider-ca.crt", include_in_schema=False)
async def download_provider_ca_cert() -> Response:
    """Serve the public FogNAS Provider CA certificate (never exposes CA private key)."""
    try:
        pem = load_ca_certificate_pem(settings.transfer.provider_ca_file)
    except ProviderCertificateError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)}) from None
    return Response(
        content=pem,
        media_type="application/x-pem-file; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/install-provider.sh")
@router.get("/api/install-provider.sh", include_in_schema=False)
async def install_provider_script() -> Response:
    """Return the Linux public-IP external transport provider installer (direct_https)."""
    return Response(
        content=PROVIDER_INSTALL_SCRIPT,
        media_type="text/x-shellscript; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/provider-agent/{filename}")
@router.get("/api/provider-agent/{filename}", include_in_schema=False)
async def download_provider_agent_module(filename: str) -> Response:
    """Serve strictly allowlisted stdlib provider agent modules for node bootstrap."""
    try:
        mod_path = _locate_provider_agent_module(filename)
        content = mod_path.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError) as exc:
        raise HTTPException(status_code=404, detail="Provider agent module not found") from exc
    return Response(
        content=content,
        media_type="text/x-python; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/install-node.sh")
@router.get("/api/install-node.sh", include_in_schema=False)
async def install_node_script() -> Response:
    """Return the simplified Linux/macOS/Synology one-command node installer."""
    return Response(
        content=INSTALL_SCRIPT,
        media_type="text/x-shellscript; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/install-agent.py")
@router.get("/api/install-agent.py", include_in_schema=False)
async def install_agent_script() -> Response:
    """Serve the standard-library-only Python node agent directly."""
    try:
        agent_path = _locate_agent_script()
        content = agent_path.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError) as exc:
        raise HTTPException(status_code=503, detail="Agent script unavailable") from exc
    return Response(
        content=content,
        media_type="text/x-python; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )
