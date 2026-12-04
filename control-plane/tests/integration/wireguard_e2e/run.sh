#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/../../../.." && pwd)"
HEADSCALE_IMAGE="ghcr.io/juanfont/headscale@sha256:d337f1be4a9155b330aa9077bf6c82d24ff0581b8e69390ebc6d7c623bb339ce"
DEBIAN_BASE_DIGEST="debian@sha256:60eac759739651111db372c07be67863818726f754804b8707c90979bda511df"
RUN_SUFFIX="$(date -u +%Y%m%dT%H%M%SZ)-$$-$RANDOM"
PREFIX="vpsagg-wg-e2e-${RUN_SUFFIX,,}"
NETWORK="${PREFIX}-net"
HEADSCALE="${PREFIX}-headscale"
PROVIDER="${PREFIX}-provider"
CONSUMER="${PREFIX}-consumer"
HEADSCALE_VOLUME="${PREFIX}-headscale-data"
NODE_IMAGE="vpsaggregation/wireguard-e2e:${RUN_SUFFIX,,}"
WORK_DIR="$(mktemp -d -t vpsagg-wireguard-e2e.XXXXXXXX)"
OUTPUT_DIR="${1:-/tmp/${PREFIX}-evidence}"
KEEP="${VPSAGG_WIREGUARD_LAB_KEEP:-0}"

umask 077
mkdir -p "$OUTPUT_DIR"
chmod 0700 "$WORK_DIR" "$OUTPUT_DIR"

cleanup() {
    local status=$?
    if [[ "$KEEP" == "1" ]]; then
        printf 'isolated_lab_retained work_dir=%s prefix=%s exit=%s\n' "$WORK_DIR" "$PREFIX" "$status" >&2
        return
    fi
    docker rm -f "$CONSUMER" "$PROVIDER" "$HEADSCALE" >/dev/null 2>&1 || true
    docker network rm "$NETWORK" >/dev/null 2>&1 || true
    docker volume rm "$HEADSCALE_VOLUME" >/dev/null 2>&1 || true
    docker image rm "$NODE_IMAGE" >/dev/null 2>&1 || true
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT

fail() {
    printf 'wireguard_e2e_failed: %s\n' "$*" >&2
    exit 1
}

wait_for() {
    local attempts="$1"
    shift
    local delay="$1"
    shift
    local index
    for ((index = 0; index < attempts; index++)); do
        if "$@" >/dev/null 2>&1; then
            return 0
        fi
        sleep "$delay"
    done
    return 1
}

require_command() {
    command -v "$1" >/dev/null 2>&1 || fail "missing command: $1"
}

for command in docker jq python3 openssl sha256sum tcpdump timeout; do
    require_command "$command"
done
[[ -c /dev/net/tun ]] || fail "/dev/net/tun is unavailable"
[[ -x /usr/bin/tailscale && -x /usr/sbin/tailscaled ]] || fail "host Tailscale binaries are unavailable"
docker image inspect "$HEADSCALE_IMAGE" >/dev/null 2>&1 || fail "pinned Headscale image is not present"
docker image inspect "$DEBIAN_BASE_DIGEST" >/dev/null 2>&1 || fail "pinned Debian base image is not present"
docker image inspect debian:bookworm-slim --format '{{join .RepoDigests "\n"}}' \
    | grep -Fxq "$DEBIAN_BASE_DIGEST" \
    || fail "debian:bookworm-slim does not resolve to the reviewed digest"

mkdir -p \
    "$WORK_DIR/build/app" \
    "$WORK_DIR/provider/shared" \
    "$WORK_DIR/provider/state" \
    "$WORK_DIR/provider/secrets" \
    "$WORK_DIR/provider/evidence" \
    "$WORK_DIR/consumer/downloads" \
    "$WORK_DIR/consumer/evidence"
openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 1 \
    -subj '/CN=headscale' \
    -addext 'subjectAltName=DNS:headscale,IP:172.31.250.2' \
    -addext 'basicConstraints=critical,CA:TRUE' \
    -addext 'keyUsage=critical,digitalSignature,keyEncipherment,keyCertSign' \
    -addext 'extendedKeyUsage=serverAuth' \
    -keyout "$WORK_DIR/headscale.key" \
    -out "$WORK_DIR/headscale.crt" >/dev/null 2>&1
chmod 0600 "$WORK_DIR/headscale.key"
chmod 0644 "$WORK_DIR/headscale.crt"
cp "$WORK_DIR/headscale.crt" "$WORK_DIR/provider/headscale-ca.crt"
cp "$WORK_DIR/headscale.crt" "$WORK_DIR/consumer/headscale-ca.crt"
cp "$SCRIPT_DIR/Dockerfile" "$WORK_DIR/build/Dockerfile"
cp "$SCRIPT_DIR/fake_control.py" "$WORK_DIR/build/fake_control.py"
cp "$SCRIPT_DIR/localapi_proof.py" "$WORK_DIR/build/localapi_proof.py"
cp "$SCRIPT_DIR/revocation_probe.py" "$WORK_DIR/build/revocation_probe.py"
cp /usr/bin/tailscale "$WORK_DIR/build/tailscale"
cp /usr/sbin/tailscaled "$WORK_DIR/build/tailscaled"
cp "$REPO_ROOT/agent/vpsagg_data_plane.py" "$WORK_DIR/build/vpsagg_data_plane.py"
cp "$REPO_ROOT/agent/vpsagg_agent.py" "$WORK_DIR/build/vpsagg_agent.py"
cp -a "$REPO_ROOT/control-plane/app/agent" "$WORK_DIR/build/app/agent"

SOURCE_DIGEST="$({
    sha256sum "$REPO_ROOT/agent/vpsagg_data_plane.py"
    sha256sum "$REPO_ROOT/agent/vpsagg_agent.py"
    find "$REPO_ROOT/control-plane/app/agent" -type f -name '*.py' -print0 \
        | sort -z \
        | xargs -0 sha256sum
} | sha256sum | awk '{print $1}')"

docker build --pull=false --label vpsaggregation.test=wireguard-e2e \
    -t "$NODE_IMAGE" "$WORK_DIR/build" >/dev/null

docker network create --internal --subnet 172.31.250.0/24 \
    --label vpsaggregation.test=wireguard-e2e "$NETWORK" >/dev/null
[[ "$(docker network inspect "$NETWORK" --format '{{.Internal}}')" == "true" ]] \
    || fail "Docker runtime network is not internal"
docker volume create --label vpsaggregation.test=wireguard-e2e "$HEADSCALE_VOLUME" >/dev/null

docker run -d \
    --name "$HEADSCALE" \
    --hostname headscale \
    --network "$NETWORK" \
    --network-alias headscale \
    --ip 172.31.250.2 \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges:true \
    --tmpfs /var/run/headscale:rw,nosuid,nodev,noexec,mode=0770 \
    --mount "type=volume,source=$HEADSCALE_VOLUME,target=/var/lib/headscale" \
    --mount "type=bind,source=$SCRIPT_DIR/headscale.yaml,target=/etc/headscale/config.yaml,readonly" \
    --mount "type=bind,source=$SCRIPT_DIR/policy.hujson,target=/etc/headscale/policy.hujson,readonly" \
    --mount "type=bind,source=$WORK_DIR/headscale.crt,target=/run/secrets/headscale.crt,readonly" \
    --mount "type=bind,source=$WORK_DIR/headscale.key,target=/run/secrets/headscale.key,readonly" \
    "$HEADSCALE_IMAGE" serve >/dev/null

wait_for 60 0.5 docker exec "$HEADSCALE" headscale health \
    || fail "isolated Headscale did not become healthy"

USER_JSON="$(docker exec "$HEADSCALE" headscale users create wireguard-lab -o json)"
USER_ID="$(jq -r '.id // .ID // empty' <<<"$USER_JSON")"
[[ "$USER_ID" =~ ^[1-9][0-9]*$ ]] || fail "Headscale did not return a user ID"

create_auth_key() {
    local path="$1"
    local response key
    response="$(docker exec "$HEADSCALE" headscale preauthkeys create \
        --user "$USER_ID" --expiration 30m -o json)"
    key="$(jq -r '.key // .Key // empty' <<<"$response")"
    [[ -n "$key" ]] || fail "Headscale did not return a preauth key"
    printf '%s\n' "$key" >"$path"
    chmod 0600 "$path"
}

create_auth_key "$WORK_DIR/provider-authkey"
create_auth_key "$WORK_DIR/consumer-authkey"

# jq is intentionally not installed in the node image. Use Python for the
# status predicate while keeping all runtime sockets inside each container.
node_running() {
    local container="$1"
    docker exec "$container" python3 -c \
        'import json,subprocess; p=subprocess.run(["/usr/local/bin/tailscale","--socket=/run/tailscale/tailscaled.sock","status","--json"],capture_output=True,check=True); raise SystemExit(0 if json.loads(p.stdout)["BackendState"] == "Running" else 1)'
}

start_node() {
    local container="$1"
    local hostname="$2"
    local underlay_ip="$3"
    local lab_dir="$4"
    local authkey="$5"

    cp "$authkey" "$lab_dir/.headscale-authkey"
    chmod 0600 "$lab_dir/.headscale-authkey"

    docker run -d \
        --name "$container" \
        --hostname "$hostname" \
        --network "$NETWORK" \
        --ip "$underlay_ip" \
        --cap-add NET_ADMIN \
        --cap-add NET_RAW \
        --device /dev/net/tun:/dev/net/tun \
        --security-opt no-new-privileges:true \
        --sysctl net.ipv4.conf.all.src_valid_mark=1 \
        --tmpfs /run/tailscale:rw,nosuid,nodev,noexec,mode=0755 \
        --tmpfs /var/lib/tailscale:rw,nosuid,nodev,noexec,mode=0700 \
        --mount "type=bind,source=$lab_dir,target=/lab" \
        "$NODE_IMAGE" >/dev/null
    docker exec "$container" sh -ec \
        'SSL_CERT_FILE=/lab/headscale-ca.crt /usr/local/bin/tailscaled --state=/var/lib/tailscale/tailscaled.state --socket=/run/tailscale/tailscaled.sock --port=41641 --no-logs-no-support >/lab/evidence/tailscaled.log 2>&1 & echo $! >/run/tailscale/tailscaled.pid'
    wait_for 60 0.25 docker exec "$container" test -S /run/tailscale/tailscaled.sock \
        || fail "$hostname tailscaled socket did not appear"
    docker exec "$container" /usr/local/bin/tailscale \
        --socket=/run/tailscale/tailscaled.sock up \
        --login-server=https://headscale:8443 \
        --auth-key=file:/lab/.headscale-authkey \
        --hostname="$hostname" \
        --accept-dns=false \
        --reset >/dev/null
    rm -f "$lab_dir/.headscale-authkey"
    wait_for 60 0.25 node_running "$container" \
        || fail "$hostname did not reach Tailscale Running"
}

start_node "$PROVIDER" provider-lab 172.31.250.10 \
    "$WORK_DIR/provider" "$WORK_DIR/provider-authkey"
start_node "$CONSUMER" consumer-lab 172.31.250.11 \
    "$WORK_DIR/consumer" "$WORK_DIR/consumer-authkey"
rm -f "$WORK_DIR/provider-authkey" "$WORK_DIR/consumer-authkey"

docker exec "$PROVIDER" /usr/local/bin/tailscale \
    --socket=/run/tailscale/tailscaled.sock status --json \
    >"$WORK_DIR/provider-status-initial.json"
docker exec "$CONSUMER" /usr/local/bin/tailscale \
    --socket=/run/tailscale/tailscaled.sock status --json \
    >"$WORK_DIR/consumer-status-initial.json"

PROVIDER_PEER_ID="$(jq -r '.Self.ID // empty' "$WORK_DIR/provider-status-initial.json")"
CONSUMER_PEER_ID="$(jq -r '.Self.ID // empty' "$WORK_DIR/consumer-status-initial.json")"
PROVIDER_OVERLAY_IP="$(jq -r '.Self.TailscaleIPs[] | select(startswith("100."))' "$WORK_DIR/provider-status-initial.json" | head -n1)"
CONSUMER_OVERLAY_IP="$(jq -r '.Self.TailscaleIPs[] | select(startswith("100."))' "$WORK_DIR/consumer-status-initial.json" | head -n1)"
[[ "$PROVIDER_PEER_ID" =~ ^[1-9][0-9]{0,18}$ ]] || fail "Provider LocalAPI ID is not a canonical Headscale ID"
[[ "$CONSUMER_PEER_ID" =~ ^[1-9][0-9]{0,18}$ ]] || fail "Consumer LocalAPI ID is not a canonical Headscale ID"
[[ -n "$PROVIDER_OVERLAY_IP" && -n "$CONSUMER_OVERLAY_IP" ]] || fail "Tailnet IPv4 addresses are missing"

peer_visible() {
    local container="$1"
    local peer_id="$2"
    docker exec "$container" python3 -c \
        'import json,subprocess,sys; p=subprocess.run(["/usr/local/bin/tailscale","--socket=/run/tailscale/tailscaled.sock","status","--json"],capture_output=True,check=True); peers=json.loads(p.stdout).get("Peer",{}).values(); raise SystemExit(0 if any(str(v.get("ID")) == sys.argv[1] for v in peers) else 1)' \
        "$peer_id"
}
wait_for 80 0.25 peer_visible "$PROVIDER" "$CONSUMER_PEER_ID" \
    || fail "Provider did not receive the Consumer netmap"
wait_for 80 0.25 peer_visible "$CONSUMER" "$PROVIDER_PEER_ID" \
    || fail "Consumer did not receive the Provider netmap"

docker exec "$CONSUMER" /usr/local/bin/tailscale \
    --socket=/run/tailscale/tailscaled.sock ping \
    --until-direct=true --timeout=3s --c=20 "$PROVIDER_OVERLAY_IP" \
    | tail -n 1 >"$WORK_DIR/direct-ping.txt"
grep -q 'via ' "$WORK_DIR/direct-ping.txt" || fail "Tailscale ping produced no path evidence"
grep -qv 'via DERP' "$WORK_DIR/direct-ping.txt" || fail "Tailscale path did not converge to direct"

openssl rand -hex 32 >"$WORK_DIR/provider/secrets/node_token"
chmod 0600 "$WORK_DIR/provider/secrets/node_token"
PYTHONPATH="$REPO_ROOT/control-plane" python3 "$SCRIPT_DIR/make_plan.py" \
    --provider-address "$PROVIDER_OVERLAY_IP" \
    --provider-peer-id "$PROVIDER_PEER_ID" \
    --consumer-peer-id "$CONSUMER_PEER_ID" \
    --node-token-file "$WORK_DIR/provider/secrets/node_token" \
    --payload "$WORK_DIR/provider/shared/payload.bin" \
    --plan "$WORK_DIR/consumer/plan.json" \
    --metadata "$WORK_DIR/metadata.json"

docker exec -d \
    -e LAB_NODE_ID=provider-lab \
    -e LAB_NODE_TOKEN_FILE=/lab/secrets/node_token \
    -e LAB_CONTROL_EVENT_FILE=/lab/evidence/control-events.jsonl \
    "$PROVIDER" python3 /opt/vpsaggregation/fake_control.py
wait_for 40 0.1 docker exec "$PROVIDER" python3 -c \
    'import socket; s=socket.create_connection(("127.0.0.1",34011),1); s.close()' \
    || fail "loopback control stub did not start"

docker exec -d \
    -e VPSAGG_CONTROL_URL=http://127.0.0.1:34011/api \
    -e VPSAGG_NODE_ID=provider-lab \
    -e VPSAGG_DATA_PLANE_MODES=provider \
    -e VPSAGG_OVERLAY_HOST="$PROVIDER_OVERLAY_IP" \
    -e VPSAGG_EXPECTED_SELF_PEER_ID="$PROVIDER_PEER_ID" \
    -e VPSAGG_PROVIDER_ROOT=/lab/shared \
    -e VPSAGG_DATA_PLANE_STATE_ROOT=/lab/state \
    -e VPSAGG_INVENTORY_INTERVAL_SECONDS=15 \
    -e VPSAGG_RELEASE_SHA256="$SOURCE_DIGEST" \
    "$PROVIDER" sh -ec \
    'export VPSAGG_NODE_TOKEN="$(cat /lab/secrets/node_token)"; exec python3 /opt/vpsaggregation/vpsagg_data_plane.py >/lab/evidence/vpsagg_data_plane.log 2>&1'

provider_health() {
    docker exec "$PROVIDER" python3 -c \
        'import urllib.request,sys; r=urllib.request.urlopen(sys.argv[1],timeout=1); raise SystemExit(0 if r.status == 200 else 1)' \
        "http://$PROVIDER_OVERLAY_IP:18080/agent/health"
}
wait_for 80 0.25 provider_health || fail "vpsagg_data_plane Provider listener did not become healthy"
wait_for 80 0.25 docker exec "$PROVIDER" test -s /lab/evidence/control-events.jsonl \
    || fail "vpsagg_data_plane did not report to the isolated control stub"

# Make every Range chunk long enough for the host-side watcher to observe a
# durable checkpoint and terminate the first Consumer between chunks.
docker exec "$PROVIDER" tc qdisc add dev tailscale0 root tbf \
    rate 8mbit burst 128kb latency 500ms

docker exec "$CONSUMER" sh -ec \
    'python3 -m app.agent.consumer_downloader /lab/plan.json --output-dir /lab/downloads --no-report --timeout 30 >/lab/evidence/interrupted-report.json 2>/lab/evidence/interrupted-consumer.log & echo $! >/lab/evidence/interrupted-consumer.pid'
wait_for 40 0.1 docker exec "$CONSUMER" test -s /lab/evidence/interrupted-consumer.pid \
    || fail "first Consumer process did not start"
FIRST_CONSUMER_PID="$(cat "$WORK_DIR/consumer/evidence/interrupted-consumer.pid")"
[[ "$FIRST_CONSUMER_PID" =~ ^[1-9][0-9]*$ ]] || fail "first Consumer PID is invalid"

CHECKPOINT_PATH=""
FIRST_COMPLETED_COUNT=0
for ((checkpoint_poll = 0; checkpoint_poll < 2000; checkpoint_poll++)); do
    CHECKPOINT_PATH="$(find "$WORK_DIR/consumer/downloads" -maxdepth 1 -type f -name '*.checkpoint.json' -print -quit)"
    if [[ -n "$CHECKPOINT_PATH" ]] && jq -e '.version == 2 and (.completed | length) >= 1' "$CHECKPOINT_PATH" >/dev/null 2>&1; then
        FIRST_COMPLETED_COUNT="$(jq -r '.completed | length' "$CHECKPOINT_PATH")"
        break
    fi
    sleep 0.01
done
[[ -n "$CHECKPOINT_PATH" && "$FIRST_COMPLETED_COUNT" -ge 1 ]] \
    || fail "no completed Range chunk reached the durable checkpoint"
PLAN_CHUNK_COUNT="$(jq -r '.chunks_json | fromjson | length' "$WORK_DIR/consumer/plan.json")"
[[ "$PLAN_CHUNK_COUNT" -ge 3 && "$FIRST_COMPLETED_COUNT" -lt "$PLAN_CHUNK_COUNT" ]] \
    || fail "first run did not stop between Range chunks"
INTERRUPTED_AT="$(date +%s)"
docker exec "$CONSUMER" sh -ec 'kill -TERM "$1"' _ "$FIRST_CONSUMER_PID" >/dev/null 2>&1 \
    || fail "could not terminate the first Consumer process"
consumer_process_stopped() {
    docker exec "$CONSUMER" sh -ec \
        'pid="$1"; test ! -r "/proc/$pid/stat" || test "$(cut -d " " -f 3 "/proc/$pid/stat")" = Z' \
        _ "$FIRST_CONSUMER_PID"
}
wait_for 50 0.1 consumer_process_stopped \
    || fail "first Consumer remained alive after SIGTERM"
cp "$CHECKPOINT_PATH" "$WORK_DIR/checkpoint-after-interrupt.json"
PART_PATH="${CHECKPOINT_PATH%.checkpoint.json}"
[[ -f "$PART_PATH" ]] || fail "checkpoint exists without its partial file"
FINAL_OUTPUT_NAME="sha256_$(jq -r .payload_sha256 "$WORK_DIR/metadata.json")"
[[ ! -f "$WORK_DIR/consumer/downloads/$FINAL_OUTPUT_NAME" ]] \
    || fail "first Consumer unexpectedly completed the whole file"
jq -n \
    --argjson interrupted_at "$INTERRUPTED_AT" \
    --argjson process_id "$FIRST_CONSUMER_PID" \
    --arg signal "SIGTERM" \
    --argjson chunk_count "$PLAN_CHUNK_COUNT" \
    --argjson completed_chunk_count "$FIRST_COMPLETED_COUNT" \
    --argjson checkpoint "$(cat "$WORK_DIR/checkpoint-after-interrupt.json")" \
    --argjson partial_file_size "$(stat -c %s "$PART_PATH")" \
    '{actively_interrupted:true,interrupted_at:$interrupted_at,process_id:$process_id,signal:$signal,chunk_count:$chunk_count,completed_chunk_count:$completed_chunk_count,checkpoint:$checkpoint,partial_file_size:$partial_file_size}' \
    >"$WORK_DIR/interruption-facts.json"

# The plan identity, chunks, requested range and checkpoint fingerprint stay
# unchanged. Only its 60-second Provider capability is refreshed.
PYTHONPATH="$REPO_ROOT/control-plane" python3 "$SCRIPT_DIR/refresh_plan_token.py" \
    --plan "$WORK_DIR/consumer/plan.json" \
    --node-token-file "$WORK_DIR/provider/secrets/node_token" \
    --metadata "$WORK_DIR/resume-token-metadata.json"

docker exec "$PROVIDER" /usr/local/bin/tailscale \
    --socket=/run/tailscale/tailscaled.sock status --json \
    >"$WORK_DIR/provider-status-before.json"
docker exec "$CONSUMER" /usr/local/bin/tailscale \
    --socket=/run/tailscale/tailscaled.sock status --json \
    >"$WORK_DIR/consumer-status-before.json"

docker exec "$CONSUMER" sh -ec \
    'tcpdump -U -i eth0 -w /lab/evidence/underlay.pcap host 172.31.250.10 >/lab/evidence/tcpdump.log 2>&1 & echo $! >/lab/evidence/tcpdump.pid'
wait_for 40 0.1 docker exec "$CONSUMER" test -s /lab/evidence/tcpdump.pid \
    || fail "underlay packet capture did not start"
sleep 0.5

timeout 60s docker exec "$CONSUMER" python3 -m app.agent.consumer_downloader \
    /lab/plan.json \
    --output-dir /lab/downloads \
    --no-report \
    --timeout 30 >"$WORK_DIR/report.json" \
    || fail "consumer_downloader did not complete successfully"

docker exec "$CONSUMER" sh -ec \
    'kill -INT "$(cat /lab/evidence/tcpdump.pid)" 2>/dev/null || true; sleep 1; test -s /lab/evidence/underlay.pcap' \
    || fail "tcpdump did not flush a packet capture"

docker exec "$PROVIDER" /usr/local/bin/tailscale \
    --socket=/run/tailscale/tailscaled.sock status --json \
    >"$WORK_DIR/provider-status-after.json"
docker exec "$CONSUMER" /usr/local/bin/tailscale \
    --socket=/run/tailscale/tailscaled.sock status --json \
    >"$WORK_DIR/consumer-status-after.json"
docker exec "$PROVIDER" python3 /opt/vpsaggregation/localapi_proof.py \
    --self-peer-id "$PROVIDER_PEER_ID" \
    --peer-id "$CONSUMER_PEER_ID" \
    --peer-address "$CONSUMER_OVERLAY_IP" \
    >"$WORK_DIR/provider-localapi.json"
docker exec "$CONSUMER" python3 /opt/vpsaggregation/localapi_proof.py \
    --self-peer-id "$CONSUMER_PEER_ID" \
    --peer-id "$PROVIDER_PEER_ID" \
    --peer-address "$PROVIDER_OVERLAY_IP" \
    >"$WORK_DIR/consumer-localapi.json"
docker exec "$HEADSCALE" headscale nodes list -o json >"$WORK_DIR/headscale-nodes.json"

# Issue one more fresh capability, then expire and delete the Consumer while
# that capability remains valid. Revocation is authoritative once the Consumer
# LocalAPI leaves Running and the Provider WireGuard peer is absent/expired.
# LocalAPI whois can retain a non-authoritative display cache after that point,
# so it is deliberately not used as the revocation gate.
PYTHONPATH="$REPO_ROOT/control-plane" python3 "$SCRIPT_DIR/refresh_plan_token.py" \
    --plan "$WORK_DIR/consumer/plan.json" \
    --node-token-file "$WORK_DIR/provider/secrets/node_token" \
    --metadata "$WORK_DIR/revoke-token-metadata.json"
REVOKE_STARTED_AT="$(date +%s)"
consumer_identity_not_running() {
    docker exec "$CONSUMER" python3 -c \
        'import json,subprocess; p=subprocess.run(["/usr/local/bin/tailscale","--socket=/run/tailscale/tailscaled.sock","status","--json"],capture_output=True,check=True); raise SystemExit(0 if json.loads(p.stdout).get("BackendState") != "Running" else 1)'
}
provider_peer_authority_removed() {
    docker exec "$PROVIDER" python3 -c \
        'import json,subprocess,sys; p=subprocess.run(["/usr/local/bin/tailscale","--socket=/run/tailscale/tailscaled.sock","status","--json"],capture_output=True,check=True); peers=(json.loads(p.stdout).get("Peer") or {}).values(); peer=next((item for item in peers if str(item.get("ID")) == sys.argv[1]),None); raise SystemExit(0 if peer is None or peer.get("Expired") is True else 1)' \
        "$CONSUMER_PEER_ID"
}
docker exec "$HEADSCALE" headscale nodes expire \
    --identifier "$CONSUMER_PEER_ID" >/dev/null
wait_for 200 0.1 consumer_identity_not_running \
    || fail "expired Consumer LocalAPI remained Running"
wait_for 200 0.1 provider_peer_authority_removed \
    || fail "Provider retained active WireGuard authority for the expired Consumer"
docker exec "$HEADSCALE" headscale nodes delete \
    --identifier "$CONSUMER_PEER_ID" --force >/dev/null
REVOKE_PROPAGATED_AT="$(date +%s)"
docker exec "$PROVIDER" /usr/local/bin/tailscale \
    --socket=/run/tailscale/tailscaled.sock status --json \
    >"$WORK_DIR/provider-status-after-revoke.json"
docker exec "$CONSUMER" /usr/local/bin/tailscale \
    --socket=/run/tailscale/tailscaled.sock status --json \
    >"$WORK_DIR/consumer-status-after-revoke.json"
docker exec "$HEADSCALE" headscale nodes list -o json \
    >"$WORK_DIR/headscale-nodes-after-revoke.json"
if jq -e --arg id "$CONSUMER_PEER_ID" '.[] | select((.id | tostring) == $id)' \
    "$WORK_DIR/headscale-nodes-after-revoke.json" >/dev/null; then
    fail "Consumer identity still exists in Headscale after delete"
fi

provider_success_file_requests() {
    grep -Ec '"(HEAD|GET) /agent/files/[^ ]+ HTTP/1\.1" (200|206) ' \
        "$WORK_DIR/provider/evidence/vpsagg_data_plane.log" 2>/dev/null || true
}
PROVIDER_SUCCESS_BEFORE_REVOKE_PROBE="$(provider_success_file_requests)"
docker exec "$CONSUMER" python3 /opt/vpsaggregation/revocation_probe.py \
    --plan /lab/plan.json >"$WORK_DIR/revocation-probe.json" \
    || fail "revoked Consumer obtained an authorized HEAD or GET"
PROVIDER_SUCCESS_AFTER_REVOKE_PROBE="$(provider_success_file_requests)"
[[ "$PROVIDER_SUCCESS_AFTER_REVOKE_PROBE" -eq "$PROVIDER_SUCCESS_BEFORE_REVOKE_PROBE" ]] \
    || fail "Provider emitted an additional successful file response after revoke"

jq -n \
    --argjson revoke_started_at "$REVOKE_STARTED_AT" \
    --argjson revoke_propagated_at "$REVOKE_PROPAGATED_AT" \
    --argjson provider_success_before "$PROVIDER_SUCCESS_BEFORE_REVOKE_PROBE" \
    --argjson provider_success_after "$PROVIDER_SUCCESS_AFTER_REVOKE_PROBE" \
    --arg consumer_backend_state "$(jq -r .BackendState "$WORK_DIR/consumer-status-after-revoke.json")" \
    --argjson provider_peer_authority_removed true \
    --argjson token "$(cat "$WORK_DIR/revoke-token-metadata.json")" \
    --argjson probe "$(cat "$WORK_DIR/revocation-probe.json")" \
    '{headscale_consumer_deleted:true,consumer_backend_state:$consumer_backend_state,provider_peer_authority_removed:$provider_peer_authority_removed,revoke_started_at:$revoke_started_at,revoke_propagated_at:$revoke_propagated_at,propagation_seconds:($revoke_propagated_at-$revoke_started_at),provider_success_file_requests_before_probe:$provider_success_before,provider_success_file_requests_after_probe:$provider_success_after,token:$token,probe:$probe}' \
    >"$WORK_DIR/revocation-facts.json"

PCAP="$WORK_DIR/consumer/evidence/underlay.pcap"
[[ -s "$PCAP" ]] || fail "underlay pcap is empty"
UDP_PACKETS="$(tcpdump -nn -r "$PCAP" "udp and host 172.31.250.10" 2>/dev/null | wc -l)"
CLEAR_TCP_PACKETS="$(tcpdump -nn -r "$PCAP" "tcp port 18080 and host 172.31.250.10" 2>/dev/null | wc -l)"
SENTINEL_MATCHES="$(LC_ALL=C grep -aF -c 'VPSAGG-WIREGUARD-E2E-PLAINTEXT-SENTINEL' "$PCAP" || true)"
[[ "$UDP_PACKETS" -gt 0 ]] || fail "no encrypted direct UDP packets were captured"
[[ "$CLEAR_TCP_PACKETS" -eq 0 ]] || fail "cleartext TCP/18080 escaped onto eth0"
[[ "$SENTINEL_MATCHES" -eq 0 ]] || fail "plaintext payload sentinel appeared on the underlay"
PCAP_SHA256="$(sha256sum "$PCAP" | awk '{print $1}')"
EVIDENCE_PCAP="$OUTPUT_DIR/underlay-wireguard.pcap"
cp "$PCAP" "$EVIDENCE_PCAP"
chmod 0600 "$EVIDENCE_PCAP"

PAYLOAD_SHA256="$(jq -r .payload_sha256 "$WORK_DIR/metadata.json")"
DOWNLOAD="$WORK_DIR/consumer/downloads/sha256_${PAYLOAD_SHA256}"
[[ -f "$DOWNLOAD" ]] || fail "content-addressed Consumer output is missing"

jq -n \
    --argjson underlay_udp_packets "$UDP_PACKETS" \
    --argjson cleartext_tcp_18080_packets "$CLEAR_TCP_PACKETS" \
    --argjson plaintext_sentinel_matches "$SENTINEL_MATCHES" \
    --arg pcap_sha256 "$PCAP_SHA256" \
    --arg pcap_path "$EVIDENCE_PCAP" \
    '{underlay_udp_packets:$underlay_udp_packets,cleartext_tcp_18080_packets:$cleartext_tcp_18080_packets,plaintext_sentinel_matches:$plaintext_sentinel_matches,pcap_sha256:$pcap_sha256,pcap_path:$pcap_path}' \
    >"$WORK_DIR/pcap-facts.json"

TAILSCALE_VERSION="$(/usr/bin/tailscale version | head -n1)"
HEADSCALE_VERSION="$(docker exec "$HEADSCALE" headscale version | head -n1 | awk '{print $3}')"
NODE_IMAGE_ID="$(docker image inspect "$NODE_IMAGE" --format '{{.Id}}')"
jq -n \
    --arg headscale_version "$HEADSCALE_VERSION" \
    --arg headscale_image "$HEADSCALE_IMAGE" \
    --arg tailscale_version "$TAILSCALE_VERSION" \
    --arg tailscale_cli_sha256 "$(sha256sum /usr/bin/tailscale | awk '{print $1}')" \
    --arg tailscaled_sha256 "$(sha256sum /usr/sbin/tailscaled | awk '{print $1}')" \
    --arg node_image_id "$NODE_IMAGE_ID" \
    --arg source_digest "$SOURCE_DIGEST" \
    --arg data_plane_version "$(PYTHONPATH="$REPO_ROOT/control-plane" python3 "$REPO_ROOT/agent/vpsagg_data_plane.py" --version)" \
    '{headscale_version:$headscale_version,headscale_image:$headscale_image,tailscale_version:$tailscale_version,tailscale_cli_sha256:$tailscale_cli_sha256,tailscaled_sha256:$tailscaled_sha256,node_image_id:$node_image_id,source_digest:$source_digest,data_plane_version:$data_plane_version}' \
    >"$WORK_DIR/software.json"

jq -n \
    --arg provider_peer_id "$PROVIDER_PEER_ID" \
    --arg consumer_peer_id "$CONSUMER_PEER_ID" \
    --arg provider_overlay_address "$PROVIDER_OVERLAY_IP" \
    --arg consumer_overlay_address "$CONSUMER_OVERLAY_IP" \
    --arg provider_underlay_address "172.31.250.10" \
    --arg consumer_underlay_address "172.31.250.11" \
    '{network_internal:true,provider_peer_id:$provider_peer_id,consumer_peer_id:$consumer_peer_id,provider_overlay_address:$provider_overlay_address,consumer_overlay_address:$consumer_overlay_address,provider_underlay_address:$provider_underlay_address,consumer_underlay_address:$consumer_underlay_address}' \
    >"$WORK_DIR/topology.json"

EVIDENCE="$OUTPUT_DIR/wireguard-resume-revoke-e2e.json"
EVIDENCE_SHA256="$(python3 "$SCRIPT_DIR/verify_evidence.py" \
    --report "$WORK_DIR/report.json" \
    --plan "$WORK_DIR/consumer/plan.json" \
    --metadata "$WORK_DIR/metadata.json" \
    --download "$DOWNLOAD" \
    --provider-localapi "$WORK_DIR/provider-localapi.json" \
    --consumer-localapi "$WORK_DIR/consumer-localapi.json" \
    --provider-status-before "$WORK_DIR/provider-status-before.json" \
    --provider-status-after "$WORK_DIR/provider-status-after.json" \
    --consumer-status-before "$WORK_DIR/consumer-status-before.json" \
    --consumer-status-after "$WORK_DIR/consumer-status-after.json" \
    --headscale-nodes "$WORK_DIR/headscale-nodes.json" \
    --control-events "$WORK_DIR/provider/evidence/control-events.jsonl" \
    --pcap-facts "$WORK_DIR/pcap-facts.json" \
    --software "$WORK_DIR/software.json" \
    --topology "$WORK_DIR/topology.json" \
    --direct-ping "$WORK_DIR/direct-ping.txt" \
    --interruption "$WORK_DIR/interruption-facts.json" \
    --resume-token-metadata "$WORK_DIR/resume-token-metadata.json" \
    --revocation "$WORK_DIR/revocation-facts.json" \
    --output "$EVIDENCE")"

rm -f "$WORK_DIR/provider/secrets/node_token" "$WORK_DIR/consumer/plan.json"
(cd "$OUTPUT_DIR" && sha256sum \
    wireguard-resume-revoke-e2e.json \
    underlay-wireguard.pcap \
    >SHA256SUMS)
chmod 0600 "$OUTPUT_DIR/SHA256SUMS"
printf 'wireguard_e2e_passed evidence=%s sha256=%s\n' "$EVIDENCE" "$EVIDENCE_SHA256"
