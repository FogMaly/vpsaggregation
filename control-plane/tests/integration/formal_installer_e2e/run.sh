#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/../../../.." && pwd)"
CONTROL_PLANE_ROOT="$REPO_ROOT/control-plane"
HEADSCALE_IMAGE="ghcr.io/juanfont/headscale@sha256:d337f1be4a9155b330aa9077bf6c82d24ff0581b8e69390ebc6d7c623bb339ce"
POSTGRES_IMAGE="postgres@sha256:3d0f7584ed7d04e27fa050d6683a74746608faf21f202be78460d679cc56461f"
REDIS_IMAGE="redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99"
DEBIAN_DIGEST="debian@sha256:60eac759739651111db372c07be67863818726f754804b8707c90979bda511df"
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$-$RANDOM"
PREFIX="vpsagg-formal-installer-${RUN_ID,,}"
NETWORK="${PREFIX}-net"
POSTGRES="${PREFIX}-postgres"
REDIS="${PREFIX}-redis"
HEADSCALE="${PREFIX}-headscale"
PROVIDER="${PREFIX}-provider"
CONSUMER="${PREFIX}-consumer"
NODE_IMAGE="vpsaggregation/formal-installer-e2e:${RUN_ID,,}"
WORK_DIR="$(mktemp -d -t vpsagg-formal-installer-e2e.XXXXXXXX)"
OUTPUT_DIR="${1:-/var/tmp/vpsaggregation-evidence/formal-installer-${RUN_ID}}"
KEEP="${VPSAGG_FORMAL_INSTALLER_LAB_KEEP:-0}"
API_PID=""
TCPDUMP_PID=""

umask 077
mkdir -p \
    "$WORK_DIR/build/app" \
    "$WORK_DIR/certs" \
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
    "$WORK_DIR" \
    "$OUTPUT_DIR" \
    "$WORK_DIR/provider" \
    "$WORK_DIR/provider/secrets" \
    "$WORK_DIR/consumer" \
    "$WORK_DIR/consumer/secrets"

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
    if [[ "$KEEP" == "1" ]]; then
        printf 'formal_installer_lab_retained work_dir=%s prefix=%s exit=%s\n' \
            "$WORK_DIR" "$PREFIX" "$status" >&2
        return
    fi
    docker rm -f "$CONSUMER" "$PROVIDER" "$HEADSCALE" "$REDIS" "$POSTGRES" \
        >/dev/null 2>&1 || true
    docker network rm "$NETWORK" >/dev/null 2>&1 || true
    docker image rm "$NODE_IMAGE" >/dev/null 2>&1 || true
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT

fail() {
    printf 'formal_installer_e2e_failed: %s\n' "$*" >&2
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
docker image inspect "$HEADSCALE_IMAGE" >/dev/null 2>&1 \
    || fail "pinned Headscale image is unavailable"
docker image inspect "$POSTGRES_IMAGE" >/dev/null 2>&1 \
    || fail "pinned PostgreSQL image is unavailable"
docker image inspect "$REDIS_IMAGE" >/dev/null 2>&1 \
    || fail "pinned Redis image is unavailable"
docker image inspect "$DEBIAN_DIGEST" >/dev/null 2>&1 \
    || fail "pinned Debian image is unavailable"

cp "$SCRIPT_DIR/Dockerfile" "$WORK_DIR/build/Dockerfile"
cp "$SCRIPT_DIR/../linux_parallel_overlay_e2e/systemctl-shim" "$WORK_DIR/build/systemctl-shim"
cp "$SCRIPT_DIR/../linux_parallel_overlay_e2e/systemd-run-shim" "$WORK_DIR/build/systemd-run-shim"
cp "$SCRIPT_DIR/journalctl-shim" "$WORK_DIR/build/journalctl-shim"
cp "$SCRIPT_DIR/../linux_parallel_overlay_e2e/dns_server.py" "$WORK_DIR/build/dns_server.py"
cp /usr/bin/tailscale "$WORK_DIR/build/tailscale"
cp /usr/sbin/tailscaled "$WORK_DIR/build/tailscaled"
cp "$CONTROL_PLANE_ROOT/app/__init__.py" "$WORK_DIR/build/app/__init__.py"
cp -a "$CONTROL_PLANE_ROOT/app/agent" "$WORK_DIR/build/app/agent"
docker build --pull=false --label vpsaggregation.test=formal-installer-e2e \
    -t "$NODE_IMAGE" "$WORK_DIR/build" >/dev/null

openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 1 \
    -subj "/CN=VPSAggregation isolated formal-installer CA" \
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

issue_certificate headscale "DNS:headscale,IP:172.31.253.2"
issue_certificate control "DNS:control,IP:172.31.253.1"
issue_certificate postgres "DNS:postgres,IP:172.31.253.3"
issue_certificate redis "DNS:redis,IP:172.31.253.4"
chmod 0644 "$WORK_DIR/certs/ca.crt"
chown 70:70 "$WORK_DIR/certs/postgres.key" "$WORK_DIR/certs/postgres.crt"
chown 999:1000 "$WORK_DIR/certs/redis.key" "$WORK_DIR/certs/redis.crt"

docker network create --internal --subnet 172.31.253.0/24 \
    --label vpsaggregation.test=formal-installer-e2e "$NETWORK" >/dev/null
[[ "$(docker network inspect "$NETWORK" --format '{{.Internal}}')" == "true" ]] \
    || fail "Docker runtime network is not internal"
NETWORK_ID="$(docker network inspect "$NETWORK" --format '{{.Id}}')"
BRIDGE="br-${NETWORK_ID:0:12}"

docker run -d \
    --name "$POSTGRES" \
    --network "$NETWORK" \
    --ip 172.31.253.3 \
    --read-only \
    --security-opt no-new-privileges:true \
    --tmpfs /var/lib/postgresql/data:rw,nosuid,nodev,mode=0700,uid=70,gid=70 \
    --tmpfs /var/run/postgresql:rw,nosuid,nodev,mode=0775,uid=70,gid=70 \
    --mount "type=bind,source=$WORK_DIR/certs/postgres.crt,target=/run/secrets/postgres.crt,readonly" \
    --mount "type=bind,source=$WORK_DIR/certs/postgres.key,target=/run/secrets/postgres.key,readonly" \
    -e POSTGRES_DB=vpsagg_full_chain \
    -e POSTGRES_USER=vpsagg_full_chain \
    -e POSTGRES_PASSWORD=isolated-full-chain-password \
    "$POSTGRES_IMAGE" \
    -c ssl=on \
    -c ssl_cert_file=/run/secrets/postgres.crt \
    -c ssl_key_file=/run/secrets/postgres.key \
    -c ssl_min_protocol_version=TLSv1.2 >/dev/null
wait_for 120 0.25 docker exec "$POSTGRES" \
    pg_isready -U vpsagg_full_chain -d vpsagg_full_chain \
    || fail "isolated PostgreSQL did not become ready"

REDIS_PASSWORD="$(openssl rand -hex 32)"
docker run -d \
    --name "$REDIS" \
    --hostname redis \
    --network "$NETWORK" \
    --network-alias redis \
    --ip 172.31.253.4 \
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
    -h 172.31.253.4 -p 6379 ping \
    || fail "isolated TLS Redis did not become ready"

docker run -d \
    --name "$HEADSCALE" \
    --hostname headscale \
    --network "$NETWORK" \
    --network-alias headscale \
    --ip 172.31.253.2 \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges:true \
    --tmpfs /var/lib/headscale:rw,nosuid,nodev,noexec,mode=0700 \
    --tmpfs /var/run/headscale:rw,nosuid,nodev,noexec,mode=0770 \
    --mount "type=bind,source=$SCRIPT_DIR/headscale.yaml,target=/etc/headscale/config.yaml,readonly" \
    --mount "type=bind,source=$SCRIPT_DIR/policy.hujson,target=/etc/headscale/policy.hujson,readonly" \
    --mount "type=bind,source=$WORK_DIR/certs/headscale.crt,target=/run/secrets/headscale.crt,readonly" \
    --mount "type=bind,source=$WORK_DIR/certs/headscale.key,target=/run/secrets/headscale.key,readonly" \
    "$HEADSCALE_IMAGE" serve >/dev/null
wait_for 120 0.25 docker exec "$HEADSCALE" headscale health \
    || fail "isolated Headscale did not become healthy"
TAG_ADMIN_JSON="$(docker exec "$HEADSCALE" headscale users create tag-admin -o json)"
TAG_ADMIN_ID="$(jq -r '.id // .ID // empty' <<<"$TAG_ADMIN_JSON")"
[[ "$TAG_ADMIN_ID" =~ ^[1-9][0-9]*$ ]] || fail "Headscale tag-admin user was not created"
HEADSCALE_API_KEY="$(docker exec "$HEADSCALE" headscale apikeys create --expiration 1h)"
[[ ${#HEADSCALE_API_KEY} -ge 32 ]] || fail "Headscale management API key was not created"

cp "$WORK_DIR/certs/ca.crt" "$WORK_DIR/provider/ca.crt"
cp "$WORK_DIR/certs/ca.crt" "$WORK_DIR/consumer/ca.crt"
chmod 0644 "$WORK_DIR/provider/ca.crt" "$WORK_DIR/consumer/ca.crt"

start_node() {
    local container="$1"
    local hostname="$2"
    local address="$3"
    local lab_dir="$4"
    printf 'nameserver %s\noptions timeout:1 attempts:2\n' "$address" \
        >"$lab_dir/upstream-resolv.conf"
    chmod 0644 "$lab_dir/upstream-resolv.conf"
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
        --mount "type=bind,source=$lab_dir/upstream-resolv.conf,target=/run/systemd/resolve/resolv.conf,readonly" \
        --mount "type=bind,source=$lab_dir/ca.crt,target=/run/secrets/lab-ca.crt,readonly" \
        --mount "type=bind,source=$lab_dir/shared,target=/srv/vpsaggregation/shared" \
        --mount "type=bind,source=$lab_dir/downloads,target=/var/lib/vpsaggregation-agent/downloads" \
        --mount "type=bind,source=$lab_dir/state,target=/var/lib/vpsaggregation-agent/data-plane" \
        "$NODE_IMAGE" >/dev/null
    docker exec "$container" sh -ec '
        /opt/vpsaggregation/dns_server.py \
          --bind "$1" \
          --record headscale=172.31.253.2 \
          --record control=172.31.253.1 \
          --record postgres=172.31.253.3 \
          --record redis=172.31.253.4 \
          >/lab/evidence/dns-upstream-server.log 2>&1 &
        echo $! >/run/lab-dns-upstream-server.pid
    ' dns-upstream "$address"
    docker exec "$container" sh -ec \
        'SSL_CERT_FILE=/lab/ca.crt /usr/local/bin/tailscaled --state=/var/lib/tailscale/tailscaled.state --socket=/run/tailscale/tailscaled.sock --port=41641 --no-logs-no-support >/lab/evidence/tailscaled.log 2>&1 & echo $! >/run/tailscale/tailscaled.pid'
    wait_for 80 0.25 docker exec "$container" \
        test -S /run/tailscale/tailscaled.sock \
        || fail "$hostname tailscaled socket did not appear"
}

start_node "$PROVIDER" formal-installer-provider 172.31.253.10 "$WORK_DIR/provider"
start_node "$CONSUMER" formal-installer-consumer 172.31.253.11 "$WORK_DIR/consumer"

DB_URL='postgresql+asyncpg://vpsagg_full_chain:isolated-full-chain-password@172.31.253.3:5432/vpsagg_full_chain?ssl=require'
BOOTSTRAP_KEY="$(openssl rand -hex 32)"
API_SECRET="$(openssl rand -hex 48)"
STORAGE_KEY="$(openssl rand -hex 32)"

common_environment=(
    env
    SSL_CERT_FILE="$WORK_DIR/certs/ca.crt"
    CP_ENVIRONMENT=test
    CP_DB_URL="$DB_URL"
    CP_DB_AUTO_CREATE_SCHEMA=false
    CP_API_HOST=172.31.253.1
    CP_API_PORT=34213
    CP_API_API_KEYS="$BOOTSTRAP_KEY"
    CP_API_NODE_API_KEYS=
    CP_API_LEGACY_NODE_REGISTRATION_ENABLED=false
    CP_API_SECRET_KEY="$API_SECRET"
    CP_API_CORS_ORIGINS='["https://172.31.253.1:34213"]'
    CP_PRIVILEGED_ACCESS_MODE=single_owner
    CP_PRIVILEGED_ACCESS_OWNER_USERNAME=owner
    CP_REDIS_URL="rediss://172.31.253.4:6379/15?ssl_cert_reqs=required&ssl_ca_certs=$WORK_DIR/certs/ca.crt"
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
    CP_OVERLAY_HEADSCALE_URL=https://172.31.253.2:8443
    CP_OVERLAY_HEADSCALE_LOGIN_URL=https://172.31.253.2:8443
    CP_OVERLAY_HEADSCALE_API_KEY="$HEADSCALE_API_KEY"
    CP_OVERLAY_HEADSCALE_CA_FILE="$WORK_DIR/certs/ca.crt"
    CP_OVERLAY_VERIFY_TLS=true
    CP_OVERLAY_ENROLLMENT_USER_ID="$TAG_ADMIN_ID"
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
        --host 172.31.253.1 \
        --port 34213 \
        --ssl-certfile "$WORK_DIR/certs/control.crt" \
        --ssl-keyfile "$WORK_DIR/certs/control.key" \
        --no-access-log
) >"$WORK_DIR/api.log" 2>&1 &
API_PID=$!
wait_for 160 0.25 curl --fail --silent --show-error \
    --cacert "$WORK_DIR/certs/ca.crt" \
    https://172.31.253.1:34213/health \
    || fail "isolated TLS control plane did not become healthy"

tcpdump -U -i "$BRIDGE" -w "$WORK_DIR/underlay.pcap" \
    net 172.31.253.0/24 >"$WORK_DIR/tcpdump.log" 2>&1 &
TCPDUMP_PID=$!
sleep 0.5

RAW_EVIDENCE="$WORK_DIR/formal-installer-raw.json"
SSL_CERT_FILE="$WORK_DIR/certs/ca.crt" \
    python3 "$SCRIPT_DIR/driver.py" \
    --control-url https://172.31.253.1:34213 \
    --bootstrap-key "$BOOTSTRAP_KEY" \
    --owner-username owner \
    --run-id "$RUN_ID" \
    --repo-root "$REPO_ROOT" \
    --provider-container "$PROVIDER" \
    --consumer-container "$CONSUMER" \
    --headscale-container "$HEADSCALE" \
    --provider-dir "$WORK_DIR/provider" \
    --consumer-dir "$WORK_DIR/consumer" \
    --overlay-socket /run/vpsaggregation-overlay/tailscaled.sock \
    --overlay-namespace vpsaggregation-overlay \
    --output "$RAW_EVIDENCE" \
    >"$WORK_DIR/driver.log" \
    || fail "formal installer control/data-chain driver failed"

kill -INT "$TCPDUMP_PID" >/dev/null 2>&1 || true
wait "$TCPDUMP_PID" >/dev/null 2>&1 || true
TCPDUMP_PID=""
[[ -s "$WORK_DIR/underlay.pcap" ]] || fail "underlay packet capture is empty"

WG_UDP="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    'udp and host 172.31.253.10 and host 172.31.253.11' 2>/dev/null | wc -l)"
CLEAR_DATA_TCP="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    'tcp port 18080 and host 172.31.253.10 and host 172.31.253.11' 2>/dev/null | wc -l)"
CONTROL_TLS="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    'tcp port 34213' 2>/dev/null | wc -l)"
HEADSCALE_TLS="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    'tcp port 8443' 2>/dev/null | wc -l)"
POSTGRES_TLS="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    'tcp port 5432' 2>/dev/null | wc -l)"
REDIS_TLS="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    'tcp port 6379' 2>/dev/null | wc -l)"
SENTINEL_MATCHES="$(LC_ALL=C grep -aF -c \
    'VPSAGG-FULL-CHAIN-PLAINTEXT-SENTINEL' "$WORK_DIR/underlay.pcap" || true)"
CONTROL_PLAINTEXT="$(LC_ALL=C grep -aE -c \
    '/api/device-enrollments|X-Node-Token|Authorization: Bearer|/agent/files/' \
    "$WORK_DIR/underlay.pcap" || true)"
[[ "$WG_UDP" -gt 0 ]] || fail "no direct WireGuard UDP was captured"
[[ "$CLEAR_DATA_TCP" -eq 0 ]] || fail "cleartext Provider TCP escaped onto the underlay"
[[ "$CONTROL_TLS" -gt 0 && "$HEADSCALE_TLS" -gt 0 && "$POSTGRES_TLS" -gt 0 && "$REDIS_TLS" -gt 0 ]] \
    || fail "one or more TLS control links were not captured"
[[ "$SENTINEL_MATCHES" -eq 0 && "$CONTROL_PLAINTEXT" -eq 0 ]] \
    || fail "plaintext control or payload material appeared in the underlay capture"

PCAP_SHA256="$(sha256sum "$WORK_DIR/underlay.pcap" | awk '{print $1}')"
EVIDENCE="$OUTPUT_DIR/formal-installer-e2e.json"
jq \
    --argjson wireguard_udp_packets "$WG_UDP" \
    --argjson cleartext_tcp_18080_packets "$CLEAR_DATA_TCP" \
    --argjson control_tls_packets "$CONTROL_TLS" \
    --argjson headscale_tls_packets "$HEADSCALE_TLS" \
    --argjson postgresql_tls_packets "$POSTGRES_TLS" \
    --argjson redis_tls_packets "$REDIS_TLS" \
    --argjson plaintext_sentinel_matches "$SENTINEL_MATCHES" \
    --argjson plaintext_control_matches "$CONTROL_PLAINTEXT" \
    --arg pcap_sha256 "$PCAP_SHA256" \
    '. + {transport_encryption:{wireguard_udp_packets:$wireguard_udp_packets,cleartext_tcp_18080_packets:$cleartext_tcp_18080_packets,control_tls_packets:$control_tls_packets,headscale_tls_packets:$headscale_tls_packets,postgresql_tls_packets:$postgresql_tls_packets,redis_tls_packets:$redis_tls_packets,plaintext_sentinel_matches:$plaintext_sentinel_matches,plaintext_control_matches:$plaintext_control_matches,pcap_sha256:$pcap_sha256,control_plane:"tls",overlay_control:"tls",database:"tls",cache:"tls",data_plane:"wireguard"}}' \
    "$RAW_EVIDENCE" >"$EVIDENCE"
chmod 0600 "$EVIDENCE"
cp "$WORK_DIR/underlay.pcap" "$OUTPUT_DIR/formal-installer-underlay.pcap"
chmod 0600 "$OUTPUT_DIR/formal-installer-underlay.pcap"
(
    cd "$OUTPUT_DIR"
    sha256sum formal-installer-e2e.json formal-installer-underlay.pcap >SHA256SUMS
    sha256sum -c SHA256SUMS
)
chmod 0600 "$OUTPUT_DIR/SHA256SUMS"

printf 'formal_installer_e2e_passed evidence=%s\n' "$EVIDENCE"
