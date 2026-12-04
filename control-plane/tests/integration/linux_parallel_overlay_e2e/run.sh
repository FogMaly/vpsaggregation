#!/usr/bin/env bash
set -Eeuo pipefail

# A destructive-by-design lab that runs only in randomly named Docker
# containers on a new internal bridge. It has no production endpoint, state,
# credential, port mapping, or Docker-wide cleanup operation.
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/../../../.." && pwd)"
CONTROL_PLANE_ROOT="$REPO_ROOT/control-plane"
FORMAL_DIR="$CONTROL_PLANE_ROOT/tests/integration/formal_installer_e2e"
HEADSCALE_IMAGE="ghcr.io/juanfont/headscale@sha256:d337f1be4a9155b330aa9077bf6c82d24ff0581b8e69390ebc6d7c623bb339ce"
POSTGRES_IMAGE="postgres@sha256:3d0f7584ed7d04e27fa050d6683a74746608faf21f202be78460d679cc56461f"
REDIS_IMAGE="redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99"
DEBIAN_DIGEST="debian@sha256:60eac759739651111db372c07be67863818726f754804b8707c90979bda511df"
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$-$RANDOM"
PREFIX="vpsagg-parallel-overlay-${RUN_ID,,}"
NETWORK="${PREFIX}-net"
POSTGRES="${PREFIX}-postgres"
REDIS="${PREFIX}-redis"
HEADSCALE_A="${PREFIX}-headscale-a"
HEADSCALE_B="${PREFIX}-headscale-b"
PROVIDER="${PREFIX}-provider"
CONSUMER="${PREFIX}-consumer"
NODE_IMAGE="vpsaggregation/linux-parallel-overlay-e2e:${RUN_ID,,}"
WORK_DIR="$(mktemp -d -t vpsagg-parallel-overlay-e2e.XXXXXXXX)"
OUTPUT_DIR="${1:-/var/tmp/vpsaggregation-evidence/linux-parallel-overlay-${RUN_ID}}"
KEEP="${VPSAGG_LINUX_PARALLEL_OVERLAY_LAB_KEEP:-0}"
API_PID=""
TCPDUMP_PID=""
PROBE_PID=""

umask 077
mkdir -p \
    "$WORK_DIR/build/app" \
    "$WORK_DIR/certs" \
    "$WORK_DIR/baseline" \
    "$WORK_DIR/provider/shared" \
    "$WORK_DIR/provider/downloads" \
    "$WORK_DIR/provider/state" \
    "$WORK_DIR/provider/evidence" \
    "$WORK_DIR/provider/secrets" \
    "$WORK_DIR/consumer/shared" \
    "$WORK_DIR/consumer/downloads" \
    "$WORK_DIR/consumer/state" \
    "$WORK_DIR/consumer/evidence" \
    "$WORK_DIR/consumer/secrets" \
    "$OUTPUT_DIR"
chmod 0700 \
    "$WORK_DIR" "$WORK_DIR/baseline" "$OUTPUT_DIR" \
    "$WORK_DIR/provider" "$WORK_DIR/provider/secrets" \
    "$WORK_DIR/consumer" "$WORK_DIR/consumer/secrets"

cleanup() {
    local status=$?
    if [[ -n "$TCPDUMP_PID" ]]; then
        kill -INT "$TCPDUMP_PID" >/dev/null 2>&1 || true
        wait "$TCPDUMP_PID" >/dev/null 2>&1 || true
    fi
    if [[ -n "$API_PID" ]]; then
        kill -TERM "$API_PID" >/dev/null 2>&1 || true
        wait "$API_PID" >/dev/null 2>&1 || true
    fi
    if [[ -n "$PROBE_PID" ]]; then
        kill -TERM "$PROBE_PID" >/dev/null 2>&1 || true
        wait "$PROBE_PID" >/dev/null 2>&1 || true
    fi
    if [[ "$KEEP" == "1" ]]; then
        printf 'linux_parallel_overlay_lab_retained work_dir=%s prefix=%s exit=%s\n' \
            "$WORK_DIR" "$PREFIX" "$status" >&2
        return
    fi
    docker rm -f "$CONSUMER" "$PROVIDER" "$HEADSCALE_B" "$HEADSCALE_A" "$REDIS" "$POSTGRES" \
        >/dev/null 2>&1 || true
    docker network rm "$NETWORK" >/dev/null 2>&1 || true
    docker image rm "$NODE_IMAGE" >/dev/null 2>&1 || true
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT

fail() {
    printf 'linux_parallel_overlay_e2e_failed: %s\n' "$*" >&2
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

for command in docker jq openssl python3 sha256sum tcpdump curl; do
    command -v "$command" >/dev/null 2>&1 || fail "missing command: $command"
done
[[ -c /dev/net/tun ]] || fail "/dev/net/tun is unavailable"
[[ -x /usr/bin/tailscale && -x /usr/sbin/tailscaled ]] \
    || fail "host Tailscale binaries are unavailable"
[[ -x "$CONTROL_PLANE_ROOT/.venv/bin/python" ]] \
    || fail "control-plane virtual environment is unavailable"
for image in "$HEADSCALE_IMAGE" "$POSTGRES_IMAGE" "$REDIS_IMAGE" "$DEBIAN_DIGEST"; do
    docker image inspect "$image" >/dev/null 2>&1 || fail "pinned image is unavailable: $image"
done

INSTALL_SOURCE_SHA256="$(sha256sum "$CONTROL_PLANE_ROOT/app/api/routes/install.py" | awk '{print $1}')"
INSTALL_SCRIPT_SHA256="$(PYTHONPATH="$CONTROL_PLANE_ROOT" "$CONTROL_PLANE_ROOT/.venv/bin/python" - <<'PY'
import hashlib
from app.api.routes.install import INSTALL_SCRIPT
print(hashlib.sha256(INSTALL_SCRIPT.encode("utf-8")).hexdigest())
PY
)"
if [[ -n "${VPSAGG_EXPECTED_INSTALL_SOURCE_SHA256:-}" && \
  "$INSTALL_SOURCE_SHA256" != "$VPSAGG_EXPECTED_INSTALL_SOURCE_SHA256" ]]; then
    fail "install.py changed before the isolated E2E started"
fi
if [[ -n "${VPSAGG_EXPECTED_INSTALL_SCRIPT_SHA256:-}" && \
  "$INSTALL_SCRIPT_SHA256" != "$VPSAGG_EXPECTED_INSTALL_SCRIPT_SHA256" ]]; then
    fail "INSTALL_SCRIPT changed before the isolated E2E started"
fi

cp "$SCRIPT_DIR/Dockerfile" "$WORK_DIR/build/Dockerfile"
cp "$SCRIPT_DIR/systemctl-shim" "$WORK_DIR/build/systemctl-shim"
cp "$SCRIPT_DIR/systemd-run-shim" "$WORK_DIR/build/systemd-run-shim"
cp "$FORMAL_DIR/journalctl-shim" "$WORK_DIR/build/journalctl-shim"
cp "$SCRIPT_DIR/dns_server.py" "$WORK_DIR/build/dns_server.py"
cp /usr/bin/tailscale "$WORK_DIR/build/tailscale"
cp /usr/sbin/tailscaled "$WORK_DIR/build/tailscaled"
cp "$CONTROL_PLANE_ROOT/app/__init__.py" "$WORK_DIR/build/app/__init__.py"
cp -a "$CONTROL_PLANE_ROOT/app/agent" "$WORK_DIR/build/app/agent"
docker build --pull=false --label vpsaggregation.test=linux-parallel-overlay-e2e \
    -t "$NODE_IMAGE" "$WORK_DIR/build" >/dev/null

openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 1 \
    -subj "/CN=VPSAggregation parallel Overlay lab CA" \
    -keyout "$WORK_DIR/certs/ca.key" \
    -out "$WORK_DIR/certs/ca.crt" >/dev/null 2>&1

issue_certificate() {
    local name="$1"
    local subject_alt_name="$2"
    openssl req -newkey rsa:2048 -nodes -sha256 \
        -subj "/CN=$name" \
        -keyout "$WORK_DIR/certs/$name.key" \
        -out "$WORK_DIR/certs/$name.csr" >/dev/null 2>&1
    openssl x509 -req -sha256 -days 1 \
        -in "$WORK_DIR/certs/$name.csr" \
        -CA "$WORK_DIR/certs/ca.crt" \
        -CAkey "$WORK_DIR/certs/ca.key" \
        -CAcreateserial \
        -extfile <(printf 'subjectAltName=%s\nextendedKeyUsage=serverAuth\n' "$subject_alt_name") \
        -out "$WORK_DIR/certs/$name.crt" >/dev/null 2>&1
    chmod 0600 "$WORK_DIR/certs/$name.key"
}

issue_certificate headscale-a "DNS:headscale-a,IP:172.31.249.2"
issue_certificate headscale-b "DNS:headscale-b,IP:172.31.249.5"
issue_certificate control "DNS:control,IP:172.31.249.1"
issue_certificate postgres "DNS:postgres,IP:172.31.249.3"
issue_certificate redis "DNS:redis,IP:172.31.249.4"
chmod 0644 "$WORK_DIR/certs/ca.crt"
chown 70:70 "$WORK_DIR/certs/postgres.key" "$WORK_DIR/certs/postgres.crt"
chown 999:1000 "$WORK_DIR/certs/redis.key" "$WORK_DIR/certs/redis.crt"

docker network create --internal --subnet 172.31.249.0/24 \
    --label vpsaggregation.test=linux-parallel-overlay-e2e "$NETWORK" >/dev/null
[[ "$(docker network inspect "$NETWORK" --format '{{.Internal}}')" == "true" ]] \
    || fail "Docker runtime network is not internal"
NETWORK_ID="$(docker network inspect "$NETWORK" --format '{{.Id}}')"
BRIDGE="br-${NETWORK_ID:0:12}"

docker run -d \
    --name "$POSTGRES" \
    --network "$NETWORK" \
    --ip 172.31.249.3 \
    --read-only \
    --security-opt no-new-privileges:true \
    --tmpfs /var/lib/postgresql/data:rw,nosuid,nodev,mode=0700,uid=70,gid=70 \
    --tmpfs /var/run/postgresql:rw,nosuid,nodev,mode=0775,uid=70,gid=70 \
    --mount "type=bind,source=$WORK_DIR/certs/postgres.crt,target=/run/secrets/postgres.crt,readonly" \
    --mount "type=bind,source=$WORK_DIR/certs/postgres.key,target=/run/secrets/postgres.key,readonly" \
    -e POSTGRES_DB=vpsagg_parallel_overlay \
    -e POSTGRES_USER=vpsagg_parallel_overlay \
    -e POSTGRES_PASSWORD=isolated-parallel-overlay-password \
    "$POSTGRES_IMAGE" \
    -c ssl=on \
    -c ssl_cert_file=/run/secrets/postgres.crt \
    -c ssl_key_file=/run/secrets/postgres.key \
    -c ssl_min_protocol_version=TLSv1.2 >/dev/null
wait_for 120 0.25 docker exec "$POSTGRES" \
    pg_isready -U vpsagg_parallel_overlay -d vpsagg_parallel_overlay \
    || fail "isolated PostgreSQL did not become ready"

REDIS_PASSWORD="$(openssl rand -hex 32)"
docker run -d \
    --name "$REDIS" \
    --hostname redis \
    --network "$NETWORK" \
    --network-alias redis \
    --ip 172.31.249.4 \
    --user 999:1000 \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges:true \
    --tmpfs /data:rw,nosuid,nodev,noexec,mode=0700,uid=999,gid=1000 \
    --mount "type=bind,source=$WORK_DIR/certs/ca.crt,target=/run/secrets/ca.crt,readonly" \
    --mount "type=bind,source=$WORK_DIR/certs/redis.crt,target=/run/secrets/redis.crt,readonly" \
    --mount "type=bind,source=$WORK_DIR/certs/redis.key,target=/run/secrets/redis.key,readonly" \
    "$REDIS_IMAGE" redis-server \
    --port 0 \
    --tls-port 6379 \
    --tls-cert-file /run/secrets/redis.crt \
    --tls-key-file /run/secrets/redis.key \
    --tls-ca-cert-file /run/secrets/ca.crt \
    --tls-auth-clients no \
    --tls-protocols "TLSv1.2 TLSv1.3" \
    --requirepass "$REDIS_PASSWORD" \
    --save '' \
    --appendonly no >/dev/null
wait_for 120 0.25 docker exec \
    -e REDISCLI_AUTH="$REDIS_PASSWORD" \
    "$REDIS" redis-cli --tls --cacert /run/secrets/ca.crt \
    -h 172.31.249.4 -p 6379 ping \
    || fail "isolated TLS Redis did not become ready"

start_headscale() {
    local container="$1"
    local hostname="$2"
    local address="$3"
    docker run -d \
        --name "$container" \
        --hostname "$hostname" \
        --network "$NETWORK" \
        --network-alias "$hostname" \
        --ip "$address" \
        --read-only \
        --cap-drop ALL \
        --security-opt no-new-privileges:true \
        --tmpfs /var/lib/headscale:rw,nosuid,nodev,noexec,mode=0700 \
        --tmpfs /var/run/headscale:rw,nosuid,nodev,noexec,mode=0770 \
        --mount "type=bind,source=$WORK_DIR/headscale-$hostname.yaml,target=/etc/headscale/config.yaml,readonly" \
        --mount "type=bind,source=$FORMAL_DIR/policy.hujson,target=/etc/headscale/policy.hujson,readonly" \
        --mount "type=bind,source=$WORK_DIR/certs/$hostname.crt,target=/run/secrets/headscale.crt,readonly" \
        --mount "type=bind,source=$WORK_DIR/certs/$hostname.key,target=/run/secrets/headscale.key,readonly" \
        "$HEADSCALE_IMAGE" serve >/dev/null
    wait_for 120 0.25 docker exec "$container" headscale health \
        || fail "$hostname did not become healthy"
}

for name in headscale-a headscale-b; do
    {
        printf '%s\n' \
            "server_url: https://$name:8443" \
            'listen_addr: 0.0.0.0:8443' \
            'metrics_listen_addr: 127.0.0.1:9090' \
            'grpc_listen_addr: 127.0.0.1:50443' \
            'grpc_allow_insecure: false' \
            'tls_cert_path: /run/secrets/headscale.crt' \
            'tls_key_path: /run/secrets/headscale.key' \
            'noise:' \
            '  private_key_path: /var/lib/headscale/noise_private.key' \
            'prefixes:' \
            '  v4: 100.64.0.0/10' \
            '  v6: fd7a:115c:a1e0::/48' \
            '  allocation: sequential' \
            'database:' \
            '  type: sqlite' \
            '  sqlite:' \
            '    path: /var/lib/headscale/db.sqlite' \
            '    write_ahead_log: true' \
            'policy:' \
            '  mode: file' \
            '  path: /etc/headscale/policy.hujson' \
            'dns:' \
            '  magic_dns: false' \
            "  base_domain: $name.parallel-overlay.invalid" \
            '  override_local_dns: false' \
            '  nameservers:' \
            '    global: []' \
            '    split: {}' \
            'derp:' \
            '  server:' \
            '    enabled: true' \
            '    region_id: 997' \
            '    region_code: parallel-overlay-lab' \
            '    region_name: VPSAggregation parallel Overlay lab' \
            '    stun_listen_addr: 0.0.0.0:3478' \
            '    private_key_path: /var/lib/headscale/derp_server_private.key' \
            '    automatically_add_embedded_derp_region: true' \
            "    ipv4: $([[ "$name" == headscale-a ]] && printf '172.31.249.2' || printf '172.31.249.5')" \
            '    ipv6: "::1"' \
            '  urls: []' \
            '  paths: []' \
            '  auto_update_enabled: false' \
            'node:' \
            '  expiry: 1h' \
            '  ephemeral:' \
            '    inactivity_timeout: 30m' \
            'disable_check_updates: true' \
            'log:' \
            '  level: info' \
            '  format: text'
    } >"$WORK_DIR/headscale-$name.yaml"
done
start_headscale "$HEADSCALE_A" headscale-a 172.31.249.2
start_headscale "$HEADSCALE_B" headscale-b 172.31.249.5

HEADSCALE_A_PROVIDER_USER_JSON="$(docker exec "$HEADSCALE_A" headscale users create default-provider-a -o json)"
HEADSCALE_A_PROVIDER_USER_ID="$(jq -r '.id // .ID // empty' <<<"$HEADSCALE_A_PROVIDER_USER_JSON")"
HEADSCALE_A_CONSUMER_USER_JSON="$(docker exec "$HEADSCALE_A" headscale users create default-consumer-a -o json)"
HEADSCALE_A_CONSUMER_USER_ID="$(jq -r '.id // .ID // empty' <<<"$HEADSCALE_A_CONSUMER_USER_JSON")"
[[ "$HEADSCALE_A_PROVIDER_USER_ID" =~ ^[1-9][0-9]*$ && \
  "$HEADSCALE_A_CONSUMER_USER_ID" =~ ^[1-9][0-9]*$ ]] \
    || fail "Headscale A users were not created"
HEADSCALE_B_USER_JSON="$(docker exec "$HEADSCALE_B" headscale users create tag-admin -o json)"
HEADSCALE_B_USER_ID="$(jq -r '.id // .ID // empty' <<<"$HEADSCALE_B_USER_JSON")"
[[ "$HEADSCALE_B_USER_ID" =~ ^[1-9][0-9]*$ ]] || fail "Headscale B tag-admin user was not created"
HEADSCALE_B_API_KEY="$(docker exec "$HEADSCALE_B" headscale apikeys create --expiration 1h)"
[[ ${#HEADSCALE_B_API_KEY} -ge 32 ]] || fail "Headscale B management API key was not created"

create_a_auth_key() {
    local destination="$1"
    local user_id="$2"
    local response key
    response="$(docker exec "$HEADSCALE_A" headscale preauthkeys create \
        --user "$user_id" --expiration 30m -o json)"
    key="$(jq -r '.key // .Key // empty' <<<"$response")"
    [[ -n "$key" ]] || fail "Headscale A did not return a preauth key"
    printf '%s\n' "$key" >"$destination"
    chmod 0600 "$destination"
}

create_a_auth_key "$WORK_DIR/provider-a-authkey" "$HEADSCALE_A_PROVIDER_USER_ID"
create_a_auth_key "$WORK_DIR/consumer-a-authkey" "$HEADSCALE_A_CONSUMER_USER_ID"
cp "$WORK_DIR/certs/ca.crt" "$WORK_DIR/provider/ca.crt"
cp "$WORK_DIR/certs/ca.crt" "$WORK_DIR/consumer/ca.crt"
chmod 0644 "$WORK_DIR/provider/ca.crt" "$WORK_DIR/consumer/ca.crt"
printf '%s\n' 'nameserver 127.0.0.53' 'options edns0 trust-ad' >"$WORK_DIR/provider/stub-resolv.conf"
printf '%s\n' 'nameserver 127.0.0.53' 'options edns0 trust-ad' >"$WORK_DIR/consumer/stub-resolv.conf"
printf '%s\n' 'nameserver 172.31.249.10' >"$WORK_DIR/provider/upstream-resolv.conf"
printf '%s\n' 'nameserver 172.31.249.11' >"$WORK_DIR/consumer/upstream-resolv.conf"
chmod 0644 \
    "$WORK_DIR/provider/stub-resolv.conf" "$WORK_DIR/consumer/stub-resolv.conf" \
    "$WORK_DIR/provider/upstream-resolv.conf" "$WORK_DIR/consumer/upstream-resolv.conf"

start_node() {
    local container="$1"
    local hostname="$2"
    local address="$3"
    local lab_dir="$4"
    local authkey="$5"
    cp "$authkey" "$lab_dir/.headscale-a-authkey"
    chmod 0600 "$lab_dir/.headscale-a-authkey"
    docker run -d \
        --name "$container" \
        --hostname "$hostname" \
        --network "$NETWORK" \
        --ip "$address" \
        --privileged \
        --device /dev/net/tun:/dev/net/tun \
        --security-opt apparmor=unconfined \
        --sysctl net.ipv4.conf.all.src_valid_mark=1 \
        --tmpfs /run/tailscale:rw,nosuid,nodev,noexec,mode=0755 \
        --tmpfs /var/lib/tailscale:rw,nosuid,nodev,noexec,mode=0700 \
        --mount "type=bind,source=$lab_dir,target=/lab" \
        --mount "type=bind,source=$lab_dir/stub-resolv.conf,target=/etc/resolv.conf,readonly" \
        --mount "type=bind,source=$lab_dir/upstream-resolv.conf,target=/run/systemd/resolve/resolv.conf,readonly" \
        --mount "type=bind,source=$lab_dir/ca.crt,target=/run/secrets/lab-ca.crt,readonly" \
        --mount "type=bind,source=$lab_dir/shared,target=/srv/vpsaggregation/shared" \
        --mount "type=bind,source=$lab_dir/downloads,target=/var/lib/vpsaggregation-agent/downloads" \
        --mount "type=bind,source=$lab_dir/state,target=/var/lib/vpsaggregation-agent/data-plane" \
        "$NODE_IMAGE" >/dev/null
    docker exec "$container" sh -ec '
        /opt/vpsaggregation/dns_server.py \
          --bind 127.0.0.53 \
          --record headscale-a=172.31.249.2 \
          --record headscale-b=172.31.249.5 \
          --record control=172.31.249.1 \
          --record postgres=172.31.249.3 \
          --record redis=172.31.249.4 \
          >/lab/evidence/dns-stub-server.log 2>&1 &
        echo $! >/run/lab-dns-stub-server.pid
    '
    docker exec "$container" sh -ec '
        /opt/vpsaggregation/dns_server.py \
          --bind "$1" \
          --record headscale-a=172.31.249.2 \
          --record headscale-b=172.31.249.5 \
          --record control=172.31.249.1 \
          --record postgres=172.31.249.3 \
          --record redis=172.31.249.4 \
          >/lab/evidence/dns-upstream-server.log 2>&1 &
        echo $! >/run/lab-dns-upstream-server.pid
    ' dns-upstream "$address"
    wait_for 40 0.1 docker exec "$container" getent ahostsv4 headscale-a \
        || fail "$hostname local systemd-resolved stub model did not resolve"
    docker exec "$container" sh -ec \
        'SSL_CERT_FILE=/lab/ca.crt /usr/local/bin/tailscaled --state=/var/lib/tailscale/tailscaled.state --socket=/run/tailscale/tailscaled.sock --port=41641 --no-logs-no-support >/lab/evidence/default-tailscaled.log 2>&1 & echo $! >/run/tailscale/tailscaled.pid'
    wait_for 80 0.25 docker exec "$container" test -S /run/tailscale/tailscaled.sock \
        || fail "$hostname default tailscaled socket did not appear"
    docker exec "$container" /usr/local/bin/tailscale \
        --socket=/run/tailscale/tailscaled.sock up \
        --login-server=https://headscale-a:8443 \
        --auth-key=file:/lab/.headscale-a-authkey \
        --hostname="$hostname-default-a" \
        --accept-dns=false \
        --reset >/dev/null
    rm -f "$lab_dir/.headscale-a-authkey"
    wait_for 80 0.25 docker exec "$container" python3 -c \
        'import json,subprocess; p=subprocess.run(["/usr/local/bin/tailscale","--socket=/run/tailscale/tailscaled.sock","status","--json"],capture_output=True,check=True); raise SystemExit(0 if json.loads(p.stdout).get("BackendState") == "Running" else 1)' \
        || fail "$hostname default Tailscale did not reach Running"
}

start_node "$PROVIDER" parallel-provider 172.31.249.10 "$WORK_DIR/provider" "$WORK_DIR/provider-a-authkey"
start_node "$CONSUMER" parallel-consumer 172.31.249.11 "$WORK_DIR/consumer" "$WORK_DIR/consumer-a-authkey"
rm -f "$WORK_DIR/provider-a-authkey" "$WORK_DIR/consumer-a-authkey"

wait_default_stable() {
    local container="$1"
    docker exec -i "$container" python3 - <<'PY'
import hashlib
import json
import subprocess
import time

previous = None
stable = 0
deadline = time.monotonic() + 45
while time.monotonic() < deadline:
    status = json.loads(subprocess.run(
        ["tailscale", "--socket=/run/tailscale/tailscaled.sock", "status", "--json"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout)
    prefs = json.loads(subprocess.run(
        ["tailscale", "--socket=/run/tailscale/tailscaled.sock", "debug", "prefs"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout)
    route = subprocess.run(
        ["ip", "-o", "route", "show", "table", "52"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    state_hash = hashlib.sha256(open("/var/lib/tailscale/tailscaled.state", "rb").read()).hexdigest()
    value = (status.get("BackendState"), status.get("Self", {}).get("ID"), prefs.get("ControlURL"), route, state_hash)
    stable = stable + 1 if value == previous else 0
    if stable >= 5 and value[0] == "Running" and value[1] and value[2]:
        raise SystemExit(0)
    previous = value
    time.sleep(0.5)
raise SystemExit(1)
PY
}
wait_default_stable "$PROVIDER" || fail "Provider default Tailnet did not settle"
wait_default_stable "$CONSUMER" || fail "Consumer default Tailnet did not settle"

python3 "$SCRIPT_DIR/verify_parallel_overlay.py" baseline \
    --baseline-dir "$WORK_DIR/baseline" \
    --container "provider=$PROVIDER" --container "consumer=$CONSUMER" \
    >"$WORK_DIR/baseline-public.json" \
    || fail "could not record default Tailscale preservation baseline"

PYTHONPATH="$CONTROL_PLANE_ROOT" "$CONTROL_PLANE_ROOT/.venv/bin/python" \
    "$SCRIPT_DIR/render_setup_harness.py" \
    >"$WORK_DIR/provider/setup-prefix.sh"
chmod 0700 "$WORK_DIR/provider/setup-prefix.sh"

python3 "$SCRIPT_DIR/https_probe_server.py" \
    --bind 172.31.249.1 \
    --port 34213 \
    --cert "$WORK_DIR/certs/control.crt" \
    --key "$WORK_DIR/certs/control.key" \
    >"$WORK_DIR/https-probe.log" 2>&1 &
PROBE_PID=$!
wait_for 80 0.1 curl --fail --silent --show-error \
    --cacert "$WORK_DIR/certs/ca.crt" \
    https://172.31.249.1:34213/health \
    || fail "short-lived namespace HTTPS probe did not start"

assert_managed_setup_absent() {
    local container="$1"
    local original_forward="$2"
    docker exec "$container" sh -ec '
        ! ip netns list | awk '\''{print $1}'\'' | grep -Fxq vpsaggregation-overlay
        ! ip link show dev vpsaggu0 >/dev/null 2>&1
        ! ip link show dev underlay0 >/dev/null 2>&1
        ! iptables-save | grep -Fq vpsaggregation-overlay-netns
        test ! -e /etc/vpsagg/overlay-netns.env
        test ! -e /etc/netns/vpsaggregation-overlay
        test ! -e /var/lib/vpsaggregation-overlay
        test ! -e /run/vpsaggregation-overlay
        test ! -e /usr/local/libexec/vpsaggregation-overlay-netns
        test ! -e /etc/systemd/system/vpsaggregation-overlay-netns.service
        test ! -e /etc/systemd/system/vpsaggregation-overlay.service
        test ! -e /etc/systemd/system/vpsaggregation-overlay-port.socket
        test ! -e /etc/systemd/system/vpsaggregation-overlay-port.service
        ! systemctl is-enabled vpsaggregation-overlay-netns.service >/dev/null 2>&1
        ! systemctl is-enabled vpsaggregation-overlay.service >/dev/null 2>&1
        ! systemctl is-enabled vpsaggregation-overlay-port.socket >/dev/null 2>&1
        ! systemctl is-active --quiet vpsaggregation-overlay-port.socket
        test "$(sysctl -n net.ipv4.ip_forward)" = "$1"
    ' parallel-overlay-absence "$original_forward"
}

ORIGINAL_PROVIDER_IP_FORWARD="$(docker exec "$PROVIDER" sysctl -n net.ipv4.ip_forward)"
[[ "$ORIGINAL_PROVIDER_IP_FORWARD" =~ ^[01]$ ]] || fail "could not capture node forwarding state"
for failure_mode in start post final; do
    if ! docker exec \
        -e SSL_CERT_FILE=/lab/ca.crt \
        -e VPSAGG_TEST_OVERLAY_FAILURE="$failure_mode" \
        "$PROVIDER" bash -ec '
            source /lab/setup-prefix.sh
            DETECTED_PLATFORM=linux
            DEVICE_REQUESTED_GROUP=storage
            VPSAGG_TMP_DIR=/tmp
            OVERLAY_LOGIN_SERVER=https://headscale-b:8443
            ENDPOINT=https://control:34213/api
            if setup_linux_isolated_overlay; then
                exit 80
            fi
        '; then
        # The focused harness itself returns zero only when the injected
        # setup failure was observed and handled by the production function.
        fail "isolated Overlay $failure_mode failure harness did not complete"
    fi
    assert_managed_setup_absent "$PROVIDER" "$ORIGINAL_PROVIDER_IP_FORWARD" \
        || fail "isolated Overlay $failure_mode failure left managed resources"
    python3 "$SCRIPT_DIR/verify_parallel_overlay.py" check \
        --baseline-dir "$WORK_DIR/baseline" \
        --stage "after_${failure_mode}_failure" \
        --container "provider=$PROVIDER" --container "consumer=$CONSUMER" \
        >"$WORK_DIR/default-after-$failure_mode-failure.json" \
        || fail "isolated Overlay $failure_mode failure changed the default daemon"
done

# Prove the failed transaction is immediately retryable with the same exact
# setup bytes, then cleanly tear that unlogged managed daemon down before the
# formal enrollment starts.
docker exec -e SSL_CERT_FILE=/lab/ca.crt "$PROVIDER" bash -ec '
    source /lab/setup-prefix.sh
    DETECTED_PLATFORM=linux
    DEVICE_REQUESTED_GROUP=storage
    VPSAGG_TMP_DIR=/tmp
    OVERLAY_LOGIN_SERVER=https://headscale-b:8443
    ENDPOINT=https://control:34213/api
    setup_linux_isolated_overlay
    "$LINUX_OVERLAY_HELPER" verify
    ip netns exec "$LINUX_OVERLAY_NETNS" ip link show dev "$LINUX_OVERLAY_TUN" >/dev/null
    initial_overlay_pid="$(systemctl show --property=MainPID --value "$LINUX_OVERLAY_UNIT_NAME")"
    initial_state_hash="$(sha256sum "$LINUX_OVERLAY_STATE_FILE" | awk '\''{print $1}'\'')"
    initial_helper_hash="$(sha256sum "$LINUX_OVERLAY_HELPER" | awk '\''{print $1}'\'')"
    initial_netns_unit_hash="$(sha256sum "$LINUX_OVERLAY_NETNS_UNIT_FILE" | awk '\''{print $1}'\'')"
    initial_overlay_unit_hash="$(sha256sum "$LINUX_OVERLAY_UNIT_FILE" | awk '\''{print $1}'\'')"
    initial_port_socket_hash="$(sha256sum "$LINUX_OVERLAY_PORT_SOCKET_FILE" | awk '\''{print $1}'\'')"
    initial_port_service_hash="$(sha256sum "$LINUX_OVERLAY_PORT_SERVICE_FILE" | awk '\''{print $1}'\'')"
    setup_linux_isolated_overlay
    test "$(systemctl show --property=MainPID --value "$LINUX_OVERLAY_UNIT_NAME")" = "$initial_overlay_pid"
    test "$(sha256sum "$LINUX_OVERLAY_STATE_FILE" | awk '\''{print $1}'\'')" = "$initial_state_hash"
    test "$(sha256sum "$LINUX_OVERLAY_HELPER" | awk '\''{print $1}'\'')" = "$initial_helper_hash"
    test "$(sha256sum "$LINUX_OVERLAY_NETNS_UNIT_FILE" | awk '\''{print $1}'\'')" = "$initial_netns_unit_hash"
    test "$(sha256sum "$LINUX_OVERLAY_UNIT_FILE" | awk '\''{print $1}'\'')" = "$initial_overlay_unit_hash"
    test "$(sha256sum "$LINUX_OVERLAY_PORT_SOCKET_FILE" | awk '\''{print $1}'\'')" = "$initial_port_socket_hash"
    test "$(sha256sum "$LINUX_OVERLAY_PORT_SERVICE_FILE" | awk '\''{print $1}'\'')" = "$initial_port_service_hash"
    systemctl is-active --quiet "$LINUX_OVERLAY_PORT_SOCKET_NAME"
    teardown_linux_isolated_overlay
' || fail "clean retry after injected Overlay failures did not succeed"
assert_managed_setup_absent "$PROVIDER" "$ORIGINAL_PROVIDER_IP_FORWARD" \
    || fail "clean retry teardown left managed resources"
python3 "$SCRIPT_DIR/verify_parallel_overlay.py" check \
    --baseline-dir "$WORK_DIR/baseline" \
    --stage after_failure_retry_cleanup \
    --container "provider=$PROVIDER" --container "consumer=$CONSUMER" \
    >"$WORK_DIR/default-after-failure-retry.json" \
    || fail "clean retry changed the default daemon"

kill -TERM "$PROBE_PID" >/dev/null 2>&1 || true
wait "$PROBE_PID" >/dev/null 2>&1 || true
PROBE_PID=""

DB_URL='postgresql+asyncpg://vpsagg_parallel_overlay:isolated-parallel-overlay-password@172.31.249.3:5432/vpsagg_parallel_overlay?ssl=require'
BOOTSTRAP_KEY="$(openssl rand -hex 32)"
API_SECRET="$(openssl rand -hex 48)"
STORAGE_KEY="$(openssl rand -hex 32)"
common_environment=(
    env
    SSL_CERT_FILE="$WORK_DIR/certs/ca.crt"
    CP_ENVIRONMENT=test
    CP_DB_URL="$DB_URL"
    CP_DB_AUTO_CREATE_SCHEMA=false
    CP_API_HOST=172.31.249.1
    CP_API_PORT=34213
    CP_API_API_KEYS="$BOOTSTRAP_KEY"
    CP_API_NODE_API_KEYS=
    CP_API_LEGACY_NODE_REGISTRATION_ENABLED=false
    CP_API_SECRET_KEY="$API_SECRET"
    CP_API_CORS_ORIGINS='["https://172.31.249.1:34213"]'
    CP_PRIVILEGED_ACCESS_MODE=single_owner
    CP_PRIVILEGED_ACCESS_OWNER_USERNAME=owner
    CP_REDIS_URL="rediss://172.31.249.4:6379/15?ssl_cert_reqs=required&ssl_ca_certs=$WORK_DIR/certs/ca.crt"
    CP_REDIS_PASSWORD="$REDIS_PASSWORD"
    CP_HEALTH_REDIS_REQUIRED=true
    CP_REMOTE_EXEC_ENABLED=false
    CP_STORAGE_CREDENTIAL_KEY="$STORAGE_KEY"
    CP_TRANSFER_PRIMARY_PROVIDER_IDS=
    CP_TRANSFER_FALLBACK_PROVIDER_IDS=
    CP_TRANSFER_REQUIRE_CONFIGURED_PRIMARY=false
    CP_NETWORK_DOMAIN_AUTOMATION_ENABLED=false
    CP_NETWORK_DOMAIN_EXPECTED_TARGET_IPS='[]'
    CP_OVERLAY_PROVIDER=headscale
    CP_OVERLAY_HEADSCALE_URL=https://172.31.249.5:8443
    CP_OVERLAY_HEADSCALE_LOGIN_URL=https://headscale-b:8443
    CP_OVERLAY_HEADSCALE_API_KEY="$HEADSCALE_B_API_KEY"
    CP_OVERLAY_HEADSCALE_CA_FILE="$WORK_DIR/certs/ca.crt"
    CP_OVERLAY_VERIFY_TLS=true
    CP_OVERLAY_ENROLLMENT_USER_ID="$HEADSCALE_B_USER_ID"
    CP_OVERLAY_POLICY_MODE=file
    CP_SECURITY_AUDIT_ENABLED=true
    CP_SECURITY_AUDIT_DESTINATIONS=
    CP_BACKGROUND_HEALTH_INTERVAL_SECONDS=10
    CP_BACKGROUND_OVERLAY_CONTROL_HEALTH_INTERVAL_SECONDS=5
)
(
    cd "$CONTROL_PLANE_ROOT"
    VPSAGG_MIGRATION_DATABASE_URL="$DB_URL" \
        "${common_environment[@]}" .venv/bin/alembic upgrade head \
        >"$WORK_DIR/migration.log" 2>&1
) || fail "isolated PostgreSQL migrations failed"
(
    cd "$CONTROL_PLANE_ROOT"
    exec "${common_environment[@]}" .venv/bin/python -m uvicorn main:app \
        --host 172.31.249.1 \
        --port 34213 \
        --ssl-certfile "$WORK_DIR/certs/control.crt" \
        --ssl-keyfile "$WORK_DIR/certs/control.key" \
        --no-access-log
) >"$WORK_DIR/api.log" 2>&1 &
API_PID=$!
wait_for 160 0.25 curl --fail --silent --show-error \
    --cacert "$WORK_DIR/certs/ca.crt" \
    https://172.31.249.1:34213/health \
    || fail "isolated TLS control plane did not become healthy"

tcpdump -U -i "$BRIDGE" -w "$WORK_DIR/underlay.pcap" \
    net 172.31.249.0/24 >"$WORK_DIR/tcpdump.log" 2>&1 &
TCPDUMP_PID=$!
sleep 0.5
docker exec "$PROVIDER" curl --silent --show-error --max-time 10 \
    --cacert /lab/ca.crt -o /dev/null https://headscale-a:8443/ \
    || fail "could not produce Headscale A TLS capture evidence"
docker exec "$PROVIDER" curl --silent --show-error --max-time 10 \
    --cacert /lab/ca.crt -o /dev/null https://headscale-b:8443/ \
    || fail "could not produce Headscale B TLS capture evidence"

RAW_EVIDENCE="$WORK_DIR/parallel-overlay-raw.json"
SSL_CERT_FILE="$WORK_DIR/certs/ca.crt" \
VPSAGG_PARALLEL_BASELINE_DIR="$WORK_DIR/baseline" \
VPSAGG_PARALLEL_CONTAINERS="provider=$PROVIDER consumer=$CONSUMER" \
VPSAGG_PARALLEL_VERIFIER="$SCRIPT_DIR/verify_parallel_overlay.py" \
VPSAGG_MANAGED_EVIDENCE_PATH="$WORK_DIR/managed-before-revocation.json" \
python3 "$FORMAL_DIR/driver.py" \
    --control-url https://172.31.249.1:34213 \
    --bootstrap-key "$BOOTSTRAP_KEY" \
    --owner-username owner \
    --run-id "$RUN_ID" \
    --repo-root "$REPO_ROOT" \
    --provider-container "$PROVIDER" \
    --consumer-container "$CONSUMER" \
    --headscale-container "$HEADSCALE_B" \
    --provider-dir "$WORK_DIR/provider" \
    --consumer-dir "$WORK_DIR/consumer" \
    --overlay-socket /run/vpsaggregation-overlay/tailscaled.sock \
    --overlay-namespace vpsaggregation-overlay \
    --preservation-probe "$SCRIPT_DIR/preservation_probe.py" \
    --installer-hook "$SCRIPT_DIR/installer_hook.py" \
    --lifecycle-probe "$SCRIPT_DIR/managed_probe.py" \
    --output "$RAW_EVIDENCE" \
    >"$WORK_DIR/driver.log" \
    || fail "parallel Overlay formal installer control/data-chain driver failed"

[[ -s "$WORK_DIR/managed-before-revocation.json" ]] \
    || fail "managed namespace/identity/data-plane evidence was not captured before revocation"
python3 "$SCRIPT_DIR/verify_parallel_overlay.py" check \
    --baseline-dir "$WORK_DIR/baseline" \
    --stage before_uninstall \
    --container "provider=$PROVIDER" --container "consumer=$CONSUMER" \
    >"$WORK_DIR/default-before-uninstall.json" \
    || fail "default Tailscale changed before uninstall"

for container in "$PROVIDER" "$CONSUMER"; do
    docker exec "$container" bash /lab/install-node.sh --uninstall \
        >"$WORK_DIR/${container}.uninstall.log" 2>&1 \
        || fail "managed uninstall failed for $container"
done

python3 "$SCRIPT_DIR/verify_parallel_overlay.py" absence \
    --container "provider=$PROVIDER" --container "consumer=$CONSUMER" \
    >"$WORK_DIR/managed-after-uninstall.json" \
    || fail "managed Overlay uninstall left resources behind"
python3 "$SCRIPT_DIR/verify_parallel_overlay.py" check \
    --baseline-dir "$WORK_DIR/baseline" \
    --stage after_uninstall \
    --container "provider=$PROVIDER" --container "consumer=$CONSUMER" \
    >"$WORK_DIR/default-after-uninstall.json" \
    || fail "uninstall changed default Tailscale"

kill -INT "$TCPDUMP_PID" >/dev/null 2>&1 || true
wait "$TCPDUMP_PID" >/dev/null 2>&1 || true
TCPDUMP_PID=""
[[ -s "$WORK_DIR/underlay.pcap" ]] || fail "underlay packet capture is empty"

WG_UDP="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    'udp and host 172.31.249.10 and host 172.31.249.11' 2>/dev/null | wc -l)"
MANAGED_PROVIDER_PORT="$(jq -r '.managed_daemons.provider.underlay_endpoints[] | select(startswith("172.31.249.10:")) | split(":")[-1]' "$WORK_DIR/managed-before-revocation.json" | head -n 1)"
MANAGED_CONSUMER_PORT="$(jq -r '.managed_daemons.consumer.underlay_endpoints[] | select(startswith("172.31.249.11:")) | split(":")[-1]' "$WORK_DIR/managed-before-revocation.json" | head -n 1)"
[[ "$MANAGED_PROVIDER_PORT" =~ ^[1-9][0-9]{0,4}$ && "$MANAGED_PROVIDER_PORT" -le 65535 ]] \
    || fail "managed Provider did not expose a canonical underlay UDP port"
[[ "$MANAGED_CONSUMER_PORT" =~ ^[1-9][0-9]{0,4}$ && "$MANAGED_CONSUMER_PORT" -le 65535 ]] \
    || fail "managed Consumer did not expose a canonical underlay UDP port"
MANAGED_WG_UDP="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    "udp and ((src host 172.31.249.10 and src port $MANAGED_PROVIDER_PORT and dst host 172.31.249.11 and dst port $MANAGED_CONSUMER_PORT) or (src host 172.31.249.11 and src port $MANAGED_CONSUMER_PORT and dst host 172.31.249.10 and dst port $MANAGED_PROVIDER_PORT))" \
    2>/dev/null | wc -l)"
MANAGED_WG_UDP_BYTES="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    "udp and ((src host 172.31.249.10 and src port $MANAGED_PROVIDER_PORT and dst host 172.31.249.11 and dst port $MANAGED_CONSUMER_PORT) or (src host 172.31.249.11 and src port $MANAGED_CONSUMER_PORT and dst host 172.31.249.10 and dst port $MANAGED_PROVIDER_PORT))" \
    2>/dev/null | awk '/UDP, length [0-9]+$/ {sum += $NF} END {print sum + 0}')"
CLEAR_DATA_TCP="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    'tcp port 18080 and host 172.31.249.10 and host 172.31.249.11' 2>/dev/null | wc -l)"
CONTROL_TLS="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" 'tcp port 34213' 2>/dev/null | wc -l)"
HEADSCALE_A_TLS="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" 'tcp port 8443 and host 172.31.249.2' 2>/dev/null | wc -l)"
HEADSCALE_B_TLS="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" 'tcp port 8443 and host 172.31.249.5' 2>/dev/null | wc -l)"
POSTGRES_TLS="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" 'tcp port 5432' 2>/dev/null | wc -l)"
REDIS_TLS="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" 'tcp port 6379' 2>/dev/null | wc -l)"
SENTINEL_MATCHES="$(LC_ALL=C grep -aF -c 'VPSAGG-FULL-CHAIN-PLAINTEXT-SENTINEL' "$WORK_DIR/underlay.pcap" || true)"
CONTROL_PLAINTEXT="$(LC_ALL=C grep -aE -c '/api/device-enrollments|X-Node-Token|Authorization: Bearer|/agent/files/' "$WORK_DIR/underlay.pcap" || true)"
[[ "$WG_UDP" -gt 0 ]] || fail "no WireGuard UDP was captured"
[[ "$MANAGED_WG_UDP" -gt 500 ]] || fail "managed-B WireGuard packet volume was too small on its exact ports"
[[ "$MANAGED_WG_UDP_BYTES" -ge 33554569 ]] \
    || fail "managed-B WireGuard UDP payload volume did not cover the transferred file"
[[ "$CLEAR_DATA_TCP" -eq 0 ]] || fail "cleartext Provider TCP escaped onto the underlay"
[[ "$CONTROL_TLS" -gt 0 && "$HEADSCALE_A_TLS" -gt 0 && "$HEADSCALE_B_TLS" -gt 0 && "$POSTGRES_TLS" -gt 0 && "$REDIS_TLS" -gt 0 ]] \
    || fail "one or more required TLS control links were not captured"
[[ "$SENTINEL_MATCHES" -eq 0 && "$CONTROL_PLAINTEXT" -eq 0 ]] \
    || fail "plaintext control or payload material appeared in the underlay capture"

PCAP_SHA256="$(sha256sum "$WORK_DIR/underlay.pcap" | awk '{print $1}')"
[[ "$(sha256sum "$CONTROL_PLANE_ROOT/app/api/routes/install.py" | awk '{print $1}')" == "$INSTALL_SOURCE_SHA256" ]] \
    || fail "install.py changed during the isolated E2E"
[[ "$(PYTHONPATH="$CONTROL_PLANE_ROOT" "$CONTROL_PLANE_ROOT/.venv/bin/python" - <<'PY'
import hashlib
from app.api.routes.install import INSTALL_SCRIPT
print(hashlib.sha256(INSTALL_SCRIPT.encode("utf-8")).hexdigest())
PY
)" == "$INSTALL_SCRIPT_SHA256" ]] || fail "INSTALL_SCRIPT changed during the isolated E2E"
EVIDENCE="$OUTPUT_DIR/linux-parallel-overlay-e2e.json"
jq \
    --slurpfile baseline "$WORK_DIR/baseline-public.json" \
    --slurpfile start_failure "$WORK_DIR/default-after-start-failure.json" \
    --slurpfile post_failure "$WORK_DIR/default-after-post-failure.json" \
    --slurpfile final_failure "$WORK_DIR/default-after-final-failure.json" \
    --slurpfile failure_retry "$WORK_DIR/default-after-failure-retry.json" \
    --slurpfile managed "$WORK_DIR/managed-before-revocation.json" \
    --slurpfile before_uninstall "$WORK_DIR/default-before-uninstall.json" \
    --slurpfile removed "$WORK_DIR/managed-after-uninstall.json" \
    --slurpfile after_uninstall "$WORK_DIR/default-after-uninstall.json" \
    --argjson wireguard_udp_packets "$WG_UDP" \
    --argjson managed_wireguard_udp_packets "$MANAGED_WG_UDP" \
    --argjson managed_wireguard_udp_payload_bytes "$MANAGED_WG_UDP_BYTES" \
    --argjson managed_provider_udp_port "$MANAGED_PROVIDER_PORT" \
    --argjson managed_consumer_udp_port "$MANAGED_CONSUMER_PORT" \
    --argjson cleartext_tcp_18080_packets "$CLEAR_DATA_TCP" \
    --argjson control_tls_packets "$CONTROL_TLS" \
    --argjson headscale_a_tls_packets "$HEADSCALE_A_TLS" \
    --argjson headscale_b_tls_packets "$HEADSCALE_B_TLS" \
    --argjson postgresql_tls_packets "$POSTGRES_TLS" \
    --argjson redis_tls_packets "$REDIS_TLS" \
    --argjson plaintext_sentinel_matches "$SENTINEL_MATCHES" \
    --argjson plaintext_control_matches "$CONTROL_PLAINTEXT" \
    --arg pcap_sha256 "$PCAP_SHA256" \
    --arg install_source_sha256 "$INSTALL_SOURCE_SHA256" \
    --arg install_script_sha256 "$INSTALL_SCRIPT_SHA256" \
    '. + {
      schema:"vpsaggregation.linux-parallel-overlay-e2e.v1",
      parallel_overlay:{
        isolation:"two ephemeral Headscale controllers; default daemon on A and managed kernel netns daemon on B",
        baseline_default:($baseline[0]),
        transaction_failure_recovery:{
          exec_start_failure_default:($start_failure[0]),
          exec_start_post_failure_default:($post_failure[0]),
          final_helper_verify_failure_default:($final_failure[0]),
          clean_retry_and_cleanup_default:($failure_retry[0]),
          managed_resources_removed_after_each_failure:true,
          ip_forward_restored:true,
          retry_succeeded:true,
          existing_marker_recovery_preserved_pid_state_and_units:true
        },
        managed_before_revocation:($managed[0]),
        default_before_uninstall:($before_uninstall[0]),
        managed_after_uninstall:($removed[0]),
        default_after_uninstall:($after_uninstall[0]),
        default_preserved:true,
        uninstall_preserved_default:true,
        namespace:"vpsaggregation-overlay",
        tun:"vpsagg0",
        default_tun:"tailscale0",
        policy_table:"52"
      },
      tested_installer:{
        install_py_sha256:$install_source_sha256,
        install_script_sha256:$install_script_sha256,
        bytes_unchanged_during_run:true
      },
      transport_encryption:{
        wireguard_udp_packets:$wireguard_udp_packets,
        managed_wireguard_udp_packets:$managed_wireguard_udp_packets,
        managed_wireguard_udp_payload_bytes:$managed_wireguard_udp_payload_bytes,
        managed_provider_udp_port:$managed_provider_udp_port,
        managed_consumer_udp_port:$managed_consumer_udp_port,
        cleartext_tcp_18080_packets:$cleartext_tcp_18080_packets,
        control_tls_packets:$control_tls_packets,
        headscale_a_tls_packets:$headscale_a_tls_packets,
        headscale_b_tls_packets:$headscale_b_tls_packets,
        postgresql_tls_packets:$postgresql_tls_packets,
        redis_tls_packets:$redis_tls_packets,
        plaintext_sentinel_matches:$plaintext_sentinel_matches,
        plaintext_control_matches:$plaintext_control_matches,
        pcap_sha256:$pcap_sha256,
        data_plane:"wireguard"
      }
    }' \
    "$RAW_EVIDENCE" >"$EVIDENCE"
chmod 0600 "$EVIDENCE"
cp "$WORK_DIR/underlay.pcap" "$OUTPUT_DIR/linux-parallel-overlay-underlay.pcap"
chmod 0600 "$OUTPUT_DIR/linux-parallel-overlay-underlay.pcap"
(
    cd "$OUTPUT_DIR"
    sha256sum linux-parallel-overlay-e2e.json linux-parallel-overlay-underlay.pcap >SHA256SUMS
    sha256sum -c SHA256SUMS
)
chmod 0600 "$OUTPUT_DIR/SHA256SUMS"
printf 'linux_parallel_overlay_e2e_passed evidence=%s\n' "$EVIDENCE"
