#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${VPSAGG_AGENT_INSTALL_DIR:-/usr/local/lib/vpsaggregation-agent}"
CONFIG_DIR="${VPSAGG_AGENT_CONFIG_DIR:-/etc/vpsaggregation-agent}"
STATE_DIR="${VPSAGG_AGENT_STATE_DIR:-/var/lib/vpsaggregation-agent}"
SYSTEMD_DIR="${VPSAGG_SYSTEMD_DIR:-/etc/systemd/system}"
ENDPOINT=""
NODE_TOKEN=""
ENROLLMENT_KEY=""
NODE_TOKEN_SOURCE=""
ENROLLMENT_KEY_SOURCE=""
NODE_ID=""
NODE_NAME="$(hostname)"
REGION=""
NODE_IP=""
ROLES="worker"
CAPABILITIES=""
ALLOW_INSECURE="false"
ACTION="install"

usage() {
  printf '%s\n' \
    "Usage: sudo ./agent/install.sh --endpoint URL (--token TOKEN | --token-stdin | --token-file PATH | --enrollment-key KEY | --enrollment-key-stdin | --enrollment-key-file PATH) [options]" \
    "       sudo ./agent/install.sh --uninstall" \
    "" \
    "Options:" \
    "  -t, --token TOKEN          Per-node X-Node-Token" \
    "      --token-stdin          Read the node token privately from the terminal" \
    "      --token-file PATH      Read the node token from a protected file" \
    "  -k, --enrollment-key KEY   Shared enrollment key (CP_API_NODE_API_KEYS)" \
    "      --enrollment-key-stdin Read the enrollment key privately from the terminal" \
    "      --enrollment-key-file PATH" \
    "                             Read the enrollment key from a protected file" \
    "      --node-id ID           Stable node identifier" \
    "      --node-name NAME       Display name (defaults to hostname)" \
    "      --region CODE          Region/country code" \
    "      --ip IP                Optional public IP override" \
    "      --roles CSV            worker,compute,storage,egress,relay" \
    "      --capabilities CSV     e.g. http_range,chunked_transfer" \
    "      --insecure             Allow plain HTTP or self-signed TLS (lab only)" \
    "      --no-start             Install files without enabling the service"
}

START_SERVICE=true
while [[ $# -gt 0 ]]; do
  case "$1" in
    -e|--endpoint) ENDPOINT="${2:-}"; shift 2 ;;
    -t|--token) NODE_TOKEN="${2:-}"; NODE_TOKEN_SOURCE="arg"; shift 2 ;;
    --token-stdin) NODE_TOKEN_SOURCE="tty"; shift ;;
    --token-file) NODE_TOKEN_SOURCE="${2:-}"; shift 2 ;;
    -k|--enrollment-key) ENROLLMENT_KEY="${2:-}"; ENROLLMENT_KEY_SOURCE="arg"; shift 2 ;;
    --enrollment-key-stdin) ENROLLMENT_KEY_SOURCE="tty"; shift ;;
    --enrollment-key-file) ENROLLMENT_KEY_SOURCE="${2:-}"; shift 2 ;;
    --node-id) NODE_ID="${2:-}"; shift 2 ;;
    --node-name) NODE_NAME="${2:-}"; shift 2 ;;
    --region) REGION="${2:-}"; shift 2 ;;
    --ip) NODE_IP="${2:-}"; shift 2 ;;
    --roles) ROLES="${2:-}"; shift 2 ;;
    --capabilities) CAPABILITIES="${2:-}"; shift 2 ;;
    --insecure|--allow-insecure) ALLOW_INSECURE="true"; shift ;;
    --no-start) START_SERVICE=false; shift ;;
    --uninstall) ACTION="uninstall"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) printf 'Unknown argument: %s\n' "$1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run this installer as root." >&2
  exit 1
fi
if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is required." >&2
  exit 1
fi

if [[ "$ACTION" == "uninstall" ]]; then
  systemctl disable --now vpsaggregation-agent.service >/dev/null 2>&1 || true
  rm -f "$SYSTEMD_DIR/vpsaggregation-agent.service"
  rm -rf "$INSTALL_DIR"
  systemctl daemon-reload >/dev/null 2>&1 || true
  echo "Agent binaries and service removed; config/state were preserved."
  exit 0
fi

read_secret_from_terminal() {
  local prompt="$1"
  local value=""
  if [[ ! -r /dev/tty || ! -w /dev/tty ]]; then
    echo "A terminal is required for private credential input." >&2
    return 1
  fi
  printf '%s' "$prompt" >/dev/tty
  IFS= read -r -s value </dev/tty || {
    printf '\n' >/dev/tty
    return 1
  }
  printf '\n' >/dev/tty
  printf '%s' "$value"
}

read_secret_source() {
  local source="$1"
  local prompt="$2"
  if [[ "$source" == "tty" ]]; then
    read_secret_from_terminal "$prompt"
    return
  fi
  if [[ -z "$source" || ! -f "$source" || ! -r "$source" ]]; then
    echo "Credential file is missing or unreadable." >&2
    return 1
  fi
  local value
  value="$(<"$source")"
  printf '%s' "$value"
}

credential_sources=0
[[ -n "$NODE_TOKEN_SOURCE" ]] && credential_sources=$((credential_sources + 1))
[[ -n "$ENROLLMENT_KEY_SOURCE" ]] && credential_sources=$((credential_sources + 1))
if [[ -z "$ENDPOINT" || "$credential_sources" -ne 1 ]]; then
  usage >&2
  exit 2
fi
if [[ "$NODE_TOKEN_SOURCE" == "tty" ]]; then
  NODE_TOKEN="$(read_secret_source "tty" 'Paste node token: ')"
elif [[ -n "$NODE_TOKEN_SOURCE" && "$NODE_TOKEN_SOURCE" != "arg" ]]; then
  NODE_TOKEN="$(read_secret_source "$NODE_TOKEN_SOURCE" 'Paste node token: ')"
fi
if [[ "$ENROLLMENT_KEY_SOURCE" == "tty" ]]; then
  ENROLLMENT_KEY="$(read_secret_source "tty" 'Paste enrollment key: ')"
elif [[ -n "$ENROLLMENT_KEY_SOURCE" && "$ENROLLMENT_KEY_SOURCE" != "arg" ]]; then
  ENROLLMENT_KEY="$(read_secret_source "$ENROLLMENT_KEY_SOURCE" 'Paste enrollment key: ')"
fi
if [[ -z "$NODE_TOKEN" && -z "$ENROLLMENT_KEY" ]]; then
  echo "Credential input was empty." >&2
  exit 2
fi
if [[ "$NODE_TOKEN" == *$'\r'* || "$NODE_TOKEN" == *$'\n'* || "$ENROLLMENT_KEY" == *$'\r'* || "$ENROLLMENT_KEY" == *$'\n'* ]]; then
  echo "Credential input contains unsupported control characters." >&2
  exit 2
fi
if [[ ! -f "$SOURCE_DIR/vpsagg_agent.py" ]]; then
  echo "vpsagg_agent.py is missing next to the installer." >&2
  exit 1
fi

install -d -m 0755 "$INSTALL_DIR" "$CONFIG_DIR"
install -d -m 0700 "$STATE_DIR"
install -m 0755 "$SOURCE_DIR/vpsagg_agent.py" "$INSTALL_DIR/vpsagg_agent.py"
install -m 0644 "$SOURCE_DIR/../deploy/systemd/vpsaggregation-agent.service" "$SYSTEMD_DIR/vpsaggregation-agent.service"

if [[ -e "$CONFIG_DIR/config.json" ]]; then
  cp -a "$CONFIG_DIR/config.json" "$CONFIG_DIR/config.json.bak"
fi

VPSAGG_INSTALL_ENDPOINT="$ENDPOINT" \
VPSAGG_INSTALL_NODE_ID="$NODE_ID" \
VPSAGG_INSTALL_NODE_NAME="$NODE_NAME" \
VPSAGG_INSTALL_REGION="$REGION" \
VPSAGG_INSTALL_IP="$NODE_IP" \
VPSAGG_INSTALL_ROLES="$ROLES" \
VPSAGG_INSTALL_CAPABILITIES="$CAPABILITIES" \
VPSAGG_INSTALL_INSECURE="$ALLOW_INSECURE" \
python3 - "$CONFIG_DIR/config.json" 3< <(printf '%s' "$NODE_TOKEN") 4< <(printf '%s' "$ENROLLMENT_KEY") <<'PY'
import json
import os
import sys

def csv(name):
    return [item.strip() for item in os.environ.get(name, "").split(",") if item.strip()]

insecure = os.environ.get("VPSAGG_INSTALL_INSECURE", "false").lower() == "true"
config = {
    "endpoint": os.environ["VPSAGG_INSTALL_ENDPOINT"],
    "node_token": os.fdopen(3).read(),
    "enrollment_key": os.fdopen(4).read(),
    "node_id": os.environ.get("VPSAGG_INSTALL_NODE_ID", ""),
    "node_name": os.environ.get("VPSAGG_INSTALL_NODE_NAME", ""),
    "region": os.environ.get("VPSAGG_INSTALL_REGION", ""),
    "ip_address": os.environ.get("VPSAGG_INSTALL_IP", ""),
    "roles": csv("VPSAGG_INSTALL_ROLES") or ["worker"],
    "capabilities": csv("VPSAGG_INSTALL_CAPABILITIES"),
    "state_path": "/var/lib/vpsaggregation-agent/state.json",
    "interval_seconds": 15,
    "capability_sync_seconds": 60,
    "verify_tls": not insecure,
    "allow_insecure_transport": insecure,
}
with open(sys.argv[1], "w", encoding="utf-8") as handle:
    json.dump(config, handle, indent=2)
    handle.write("\n")
os.chmod(sys.argv[1], 0o600)
PY

systemctl daemon-reload
if [[ "$START_SERVICE" == "true" ]]; then
  systemctl enable --now vpsaggregation-agent.service
  systemctl --no-pager --full status vpsaggregation-agent.service || true
else
  echo "Installed. Start with: systemctl enable --now vpsaggregation-agent.service"
fi
