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
PREFIX="vpsagg-route-policy-${RUN_ID,,}"
UNDERLAY_NETWORK="${PREFIX}-underlay"
SITE_NETWORK="${PREFIX}-site"
POSTGRES="${PREFIX}-postgres"
REDIS="${PREFIX}-redis"
HEADSCALE="${PREFIX}-headscale"
CLIENT="${PREFIX}-client"
GATEWAY="${PREFIX}-gateway"
TARGET="${PREFIX}-target"
NODE_IMAGE="vpsaggregation/headscale-route-policy-e2e:${RUN_ID,,}"
WORK_DIR="$(mktemp -d -t vpsagg-route-policy-e2e.XXXXXXXX)"
OUTPUT_DIR="${1:-/var/tmp/vpsaggregation-evidence/headscale-route-policy-${RUN_ID}}"
KEEP="${VPSAGG_ROUTE_POLICY_LAB_KEEP:-0}"
API_PID=""
UNDERLAY_TCPDUMP_PID=""
SITE_TCPDUMP_PID=""

UNDERLAY_SUBNET="172.31.249.0/24"
CONTROL_IP="172.31.249.1"
HEADSCALE_IP="172.31.249.2"
POSTGRES_IP="172.31.249.3"
REDIS_IP="172.31.249.4"
CLIENT_IP="172.31.249.10"
GATEWAY_IP="172.31.249.11"
SITE_PREFIX="10.254.73.0/24"
GATEWAY_SITE_IP="10.254.73.10"
TARGET_IP="10.254.73.20"
CONTROL_PORT="34114"

umask 077
mkdir -p \
    "$WORK_DIR/build" \
    "$WORK_DIR/certs" \
    "$WORK_DIR/client/downloads" \
    "$WORK_DIR/client/evidence" \
    "$WORK_DIR/gateway/gateway-service" \
    "$WORK_DIR/gateway/evidence" \
    "$WORK_DIR/site/site-service" \
    "$WORK_DIR/site/evidence" \
    "$OUTPUT_DIR"
chmod 0700 \
    "$WORK_DIR" \
    "$WORK_DIR/client" \
    "$WORK_DIR/gateway" \
    "$WORK_DIR/site" \
    "$OUTPUT_DIR"

cleanup() {
    local status=$?
    if [[ -n "$UNDERLAY_TCPDUMP_PID" ]]; then
        kill -INT "$UNDERLAY_TCPDUMP_PID" >/dev/null 2>&1 || true
        wait "$UNDERLAY_TCPDUMP_PID" >/dev/null 2>&1 || true
    fi
    if [[ -n "$SITE_TCPDUMP_PID" ]]; then
        kill -INT "$SITE_TCPDUMP_PID" >/dev/null 2>&1 || true
        wait "$SITE_TCPDUMP_PID" >/dev/null 2>&1 || true
    fi
    if [[ -n "$API_PID" ]]; then
        kill -TERM "$API_PID" >/dev/null 2>&1 || true
        wait "$API_PID" >/dev/null 2>&1 || true
    fi
    if [[ "$KEEP" == "1" ]]; then
        printf 'route_policy_lab_retained work_dir=%s prefix=%s exit=%s\n' \
            "$WORK_DIR" "$PREFIX" "$status" >&2
        return
    fi
    docker rm -f \
        "$TARGET" "$GATEWAY" "$CLIENT" "$HEADSCALE" "$REDIS" "$POSTGRES" \
        >/dev/null 2>&1 || true
    docker network rm "$SITE_NETWORK" "$UNDERLAY_NETWORK" >/dev/null 2>&1 || true
    docker image rm "$NODE_IMAGE" >/dev/null 2>&1 || true
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT

fail() {
    printf 'headscale_route_policy_e2e_failed: %s\n' "$*" >&2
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

for command in docker jq openssl python3 sha256sum tcpdump curl dd; do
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
cp "$SCRIPT_DIR/https_server.py" "$WORK_DIR/build/https_server.py"
cp "$SCRIPT_DIR/../full_chain_e2e/node_enroll.py" "$WORK_DIR/build/node_enroll.py"
cp /usr/bin/tailscale "$WORK_DIR/build/tailscale"
cp /usr/sbin/tailscaled "$WORK_DIR/build/tailscaled"
docker build --pull=false --label vpsaggregation.test=headscale-route-policy-e2e \
    -t "$NODE_IMAGE" "$WORK_DIR/build" >/dev/null

openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 1 \
    -subj "/CN=VPSAggregation isolated route policy CA" \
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

issue_certificate headscale "DNS:headscale,IP:$HEADSCALE_IP"
issue_certificate control "DNS:control,IP:$CONTROL_IP"
issue_certificate postgres "DNS:postgres,IP:$POSTGRES_IP"
issue_certificate redis "DNS:redis,IP:$REDIS_IP"
issue_certificate gateway-service "DNS:gateway.route.invalid"
issue_certificate target-service "DNS:target.site.invalid"
chmod 0644 "$WORK_DIR/certs/ca.crt"
chown 70:70 "$WORK_DIR/certs/postgres.key" "$WORK_DIR/certs/postgres.crt"
chown 999:1000 "$WORK_DIR/certs/redis.key" "$WORK_DIR/certs/redis.crt"

cp "$WORK_DIR/certs/ca.crt" "$WORK_DIR/client/ca.crt"
cp "$WORK_DIR/certs/ca.crt" "$WORK_DIR/gateway/ca.crt"
cp "$WORK_DIR/certs/ca.crt" "$WORK_DIR/site/ca.crt"
cp "$WORK_DIR/certs/gateway-service.crt" "$WORK_DIR/gateway/gateway.crt"
cp "$WORK_DIR/certs/gateway-service.key" "$WORK_DIR/gateway/gateway.key"
cp "$WORK_DIR/certs/target-service.crt" "$WORK_DIR/site/target.crt"
cp "$WORK_DIR/certs/target-service.key" "$WORK_DIR/site/target.key"
chmod 0600 "$WORK_DIR/gateway/gateway.key" "$WORK_DIR/site/target.key"
chmod 0644 \
    "$WORK_DIR/client/ca.crt" \
    "$WORK_DIR/gateway/ca.crt" \
    "$WORK_DIR/site/ca.crt" \
    "$WORK_DIR/gateway/gateway.crt" \
    "$WORK_DIR/site/target.crt"

dd if=/dev/urandom of="$WORK_DIR/gateway/gateway-service/payload.bin" \
    bs=1M count=8 status=none
printf 'VPSAGG-ROUTE-DIRECT-PLAINTEXT-SENTINEL' \
    | dd of="$WORK_DIR/gateway/gateway-service/payload.bin" \
        bs=1 conv=notrunc status=none
dd if=/dev/urandom of="$WORK_DIR/site/site-service/payload.bin" \
    bs=1M count=12 status=none
printf 'VPSAGG-ROUTE-SUBNET-PLAINTEXT-SENTINEL' \
    | dd of="$WORK_DIR/site/site-service/payload.bin" \
        bs=1 conv=notrunc status=none
chmod 0600 \
    "$WORK_DIR/gateway/gateway-service/payload.bin" \
    "$WORK_DIR/site/site-service/payload.bin"

docker network create --internal --subnet "$UNDERLAY_SUBNET" \
    --label vpsaggregation.test=headscale-route-policy-e2e \
    "$UNDERLAY_NETWORK" >/dev/null
docker network create --internal --subnet "$SITE_PREFIX" \
    --label vpsaggregation.test=headscale-route-policy-e2e \
    "$SITE_NETWORK" >/dev/null
[[ "$(docker network inspect "$UNDERLAY_NETWORK" --format '{{.Internal}}')" == "true" ]] \
    || fail "Docker underlay network is not internal"
[[ "$(docker network inspect "$SITE_NETWORK" --format '{{.Internal}}')" == "true" ]] \
    || fail "Docker site network is not internal"
UNDERLAY_NETWORK_ID="$(docker network inspect "$UNDERLAY_NETWORK" --format '{{.Id}}')"
SITE_NETWORK_ID="$(docker network inspect "$SITE_NETWORK" --format '{{.Id}}')"
UNDERLAY_BRIDGE="br-${UNDERLAY_NETWORK_ID:0:12}"
SITE_BRIDGE="br-${SITE_NETWORK_ID:0:12}"

docker run -d \
    --name "$POSTGRES" \
    --hostname postgres \
    --network "$UNDERLAY_NETWORK" \
    --network-alias postgres \
    --ip "$POSTGRES_IP" \
    --read-only \
    --security-opt no-new-privileges:true \
    --tmpfs /var/lib/postgresql/data:rw,nosuid,nodev,mode=0700,uid=70,gid=70 \
    --tmpfs /var/run/postgresql:rw,nosuid,nodev,mode=0775,uid=70,gid=70 \
    --mount "type=bind,source=$WORK_DIR/certs/postgres.crt,target=/run/secrets/postgres.crt,readonly" \
    --mount "type=bind,source=$WORK_DIR/certs/postgres.key,target=/run/secrets/postgres.key,readonly" \
    -e POSTGRES_DB=vpsagg_route_policy \
    -e POSTGRES_USER=vpsagg_route_policy \
    -e POSTGRES_PASSWORD=isolated-route-policy-password \
    "$POSTGRES_IMAGE" \
    -c ssl=on \
    -c ssl_cert_file=/run/secrets/postgres.crt \
    -c ssl_key_file=/run/secrets/postgres.key \
    -c ssl_min_protocol_version=TLSv1.2 >/dev/null
wait_for 120 0.25 docker exec "$POSTGRES" \
    pg_isready -U vpsagg_route_policy -d vpsagg_route_policy \
    || fail "isolated PostgreSQL did not become ready"

REDIS_PASSWORD="$(openssl rand -hex 32)"
docker run -d \
    --name "$REDIS" \
    --hostname redis \
    --network "$UNDERLAY_NETWORK" \
    --network-alias redis \
    --ip "$REDIS_IP" \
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
    -h "$REDIS_IP" -p 6379 ping \
    || fail "isolated TLS Redis did not become ready"

docker run -d \
    --name "$HEADSCALE" \
    --hostname headscale \
    --network "$UNDERLAY_NETWORK" \
    --network-alias headscale \
    --ip "$HEADSCALE_IP" \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges:true \
    --tmpfs /var/lib/headscale:rw,nosuid,nodev,noexec,mode=0700 \
    --tmpfs /var/run/headscale:rw,nosuid,nodev,noexec,mode=0770 \
    --mount "type=bind,source=$SCRIPT_DIR/headscale.yaml,target=/etc/headscale/config.yaml,readonly" \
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

start_node() {
    local container="$1"
    local hostname="$2"
    local address="$3"
    local lab_dir="$4"
    shift 4
    docker run -d \
        --name "$container" \
        --hostname "$hostname" \
        --network "$UNDERLAY_NETWORK" \
        --ip "$address" \
        --cap-drop ALL \
        --cap-add NET_ADMIN \
        --cap-add NET_RAW \
        --device /dev/net/tun:/dev/net/tun \
        --security-opt no-new-privileges:true \
        --sysctl net.ipv4.conf.all.src_valid_mark=1 \
        "$@" \
        --tmpfs /run/tailscale:rw,nosuid,nodev,noexec,mode=0755 \
        --tmpfs /var/lib/tailscale:rw,nosuid,nodev,noexec,mode=0700 \
        --mount "type=bind,source=$lab_dir,target=/lab" \
        "$NODE_IMAGE" >/dev/null
    docker exec "$container" sh -ec \
        'SSL_CERT_FILE=/lab/ca.crt /usr/local/bin/tailscaled --state=/var/lib/tailscale/tailscaled.state --socket=/run/tailscale/tailscaled.sock --port=41641 --no-logs-no-support >/lab/evidence/tailscaled.log 2>&1 & echo $! >/run/tailscale/tailscaled.pid'
    wait_for 80 0.25 docker exec "$container" \
        test -S /run/tailscale/tailscaled.sock \
        || fail "$hostname tailscaled socket did not appear"
}

start_node "$CLIENT" route-policy-client "$CLIENT_IP" "$WORK_DIR/client"
start_node "$GATEWAY" route-policy-gateway "$GATEWAY_IP" "$WORK_DIR/gateway" \
    --sysctl net.ipv4.ip_forward=1
docker network connect --ip "$GATEWAY_SITE_IP" "$SITE_NETWORK" "$GATEWAY"

docker run -d \
    --name "$TARGET" \
    --hostname site-target \
    --network "$SITE_NETWORK" \
    --ip "$TARGET_IP" \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges:true \
    --mount "type=bind,source=$WORK_DIR/site,target=/lab" \
    "$NODE_IMAGE" \
    python3 /opt/vpsaggregation/https_server.py \
        --port 19443 \
        --root /lab/site-service \
        --cert /lab/target.crt \
        --key /lab/target.key >/dev/null

docker exec -d "$GATEWAY" \
    python3 /opt/vpsaggregation/https_server.py \
        --port 18443 \
        --root /lab/gateway-service \
        --cert /lab/gateway.crt \
        --key /lab/gateway.key
wait_for 80 0.25 docker exec "$GATEWAY" curl --fail --silent \
    --cacert /lab/ca.crt \
    --resolve gateway.route.invalid:18443:127.0.0.1 \
    https://gateway.route.invalid:18443/payload.bin \
    --output /dev/null \
    || fail "gateway TLS service did not become ready"
wait_for 80 0.25 docker exec "$TARGET" curl --fail --silent \
    --cacert /lab/ca.crt \
    --resolve target.site.invalid:19443:127.0.0.1 \
    https://target.site.invalid:19443/payload.bin \
    --output /dev/null \
    || fail "site target TLS service did not become ready"

DB_URL="postgresql+asyncpg://vpsagg_route_policy:isolated-route-policy-password@$POSTGRES_IP:5432/vpsagg_route_policy?ssl=require"
BOOTSTRAP_KEY="$(openssl rand -hex 32)"
API_SECRET="$(openssl rand -hex 48)"
STORAGE_KEY="$(openssl rand -hex 32)"

common_environment=(
    env
    SSL_CERT_FILE="$WORK_DIR/certs/ca.crt"
    CP_ENVIRONMENT=test
    CP_DB_URL="$DB_URL"
    CP_DB_AUTO_CREATE_SCHEMA=false
    CP_API_HOST="$CONTROL_IP"
    CP_API_PORT="$CONTROL_PORT"
    CP_API_API_KEYS="$BOOTSTRAP_KEY"
    CP_API_NODE_API_KEYS=
    CP_API_LEGACY_NODE_REGISTRATION_ENABLED=false
    CP_API_SECRET_KEY="$API_SECRET"
    CP_API_CORS_ORIGINS="[\"https://$CONTROL_IP:$CONTROL_PORT\"]"
    CP_PRIVILEGED_ACCESS_MODE=single_owner
    CP_PRIVILEGED_ACCESS_OWNER_USERNAME=owner
    CP_REDIS_URL="rediss://$REDIS_IP:6379/14?ssl_cert_reqs=required&ssl_ca_certs=$WORK_DIR/certs/ca.crt"
    CP_REDIS_PASSWORD="$REDIS_PASSWORD"
    CP_HEALTH_REDIS_REQUIRED=true
    CP_REMOTE_EXEC_ENABLED=false
    CP_STORAGE_CREDENTIAL_KEY="$STORAGE_KEY"
    CP_NETWORK_DOMAIN_AUTOMATION_ENABLED=false
    CP_NETWORK_DOMAIN_EXPECTED_TARGET_IPS='[]'
    CP_OVERLAY_PROVIDER=headscale
    CP_OVERLAY_HEADSCALE_URL="https://$HEADSCALE_IP:8443"
    CP_OVERLAY_HEADSCALE_LOGIN_URL="https://$HEADSCALE_IP:8443"
    CP_OVERLAY_HEADSCALE_API_KEY="$HEADSCALE_API_KEY"
    CP_OVERLAY_HEADSCALE_CA_FILE="$WORK_DIR/certs/ca.crt"
    CP_OVERLAY_VERIFY_TLS=true
    CP_OVERLAY_ENROLLMENT_USER_ID="$TAG_ADMIN_ID"
    CP_OVERLAY_POLICY_MODE=database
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
        --host "$CONTROL_IP" \
        --port "$CONTROL_PORT" \
        --ssl-certfile "$WORK_DIR/certs/control.crt" \
        --ssl-keyfile "$WORK_DIR/certs/control.key" \
        --no-access-log
) >"$WORK_DIR/api.log" 2>&1 &
API_PID=$!
wait_for 160 0.25 curl --fail --silent --show-error \
    --cacert "$WORK_DIR/certs/ca.crt" \
    "https://$CONTROL_IP:$CONTROL_PORT/health" \
    || fail "isolated TLS control plane did not become healthy"

tcpdump -U -i "$UNDERLAY_BRIDGE" -w "$WORK_DIR/underlay.pcap" \
    net "$UNDERLAY_SUBNET" >"$WORK_DIR/tcpdump-underlay.log" 2>&1 &
UNDERLAY_TCPDUMP_PID=$!
tcpdump -U -i "$SITE_BRIDGE" -w "$WORK_DIR/site.pcap" \
    net "$SITE_PREFIX" >"$WORK_DIR/tcpdump-site.log" 2>&1 &
SITE_TCPDUMP_PID=$!
sleep 0.5

RAW_EVIDENCE="$WORK_DIR/headscale-route-policy-raw.json"
SSL_CERT_FILE="$WORK_DIR/certs/ca.crt" \
    python3 "$SCRIPT_DIR/driver.py" \
    --control-url "https://$CONTROL_IP:$CONTROL_PORT" \
    --bootstrap-key "$BOOTSTRAP_KEY" \
    --owner-username owner \
    --run-id "$RUN_ID" \
    --client-container "$CLIENT" \
    --gateway-container "$GATEWAY" \
    --headscale-container "$HEADSCALE" \
    --client-dir "$WORK_DIR/client" \
    --gateway-dir "$WORK_DIR/gateway" \
    --gateway-payload "$WORK_DIR/gateway/gateway-service/payload.bin" \
    --site-payload "$WORK_DIR/site/site-service/payload.bin" \
    --site-id route-policy-site \
    --route-prefix "$SITE_PREFIX" \
    --target-ip "$TARGET_IP" \
    --output "$RAW_EVIDENCE" \
    >"$WORK_DIR/driver.log" \
    || fail "route and policy control/data-chain driver failed"

kill -INT "$UNDERLAY_TCPDUMP_PID" >/dev/null 2>&1 || true
wait "$UNDERLAY_TCPDUMP_PID" >/dev/null 2>&1 || true
UNDERLAY_TCPDUMP_PID=""
kill -INT "$SITE_TCPDUMP_PID" >/dev/null 2>&1 || true
wait "$SITE_TCPDUMP_PID" >/dev/null 2>&1 || true
SITE_TCPDUMP_PID=""
[[ -s "$WORK_DIR/underlay.pcap" ]] || fail "underlay packet capture is empty"
[[ -s "$WORK_DIR/site.pcap" ]] || fail "site packet capture is empty"

WG_UDP="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    "udp and host $CLIENT_IP and host $GATEWAY_IP" 2>/dev/null | wc -l)"
UNDERLAY_DIRECT_18443="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    "tcp port 18443 and host $CLIENT_IP and host $GATEWAY_IP" 2>/dev/null | wc -l)"
UNDERLAY_DIRECT_19443="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    "tcp port 19443 and host $CLIENT_IP" 2>/dev/null | wc -l)"
SITE_TLS="$(tcpdump -nn -r "$WORK_DIR/site.pcap" \
    "tcp port 19443 and host $GATEWAY_SITE_IP and host $TARGET_IP" 2>/dev/null | wc -l)"
CONTROL_TLS="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    "tcp port $CONTROL_PORT" 2>/dev/null | wc -l)"
HEADSCALE_TLS="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    'tcp port 8443' 2>/dev/null | wc -l)"
POSTGRES_TLS="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    'tcp port 5432' 2>/dev/null | wc -l)"
REDIS_TLS="$(tcpdump -nn -r "$WORK_DIR/underlay.pcap" \
    'tcp port 6379' 2>/dev/null | wc -l)"
UNDERLAY_SENTINELS="$(LC_ALL=C grep -aE -c \
    'VPSAGG-ROUTE-(DIRECT|SUBNET)-PLAINTEXT-SENTINEL' \
    "$WORK_DIR/underlay.pcap" || true)"
SITE_SENTINELS="$(LC_ALL=C grep -aE -c \
    'VPSAGG-ROUTE-(DIRECT|SUBNET)-PLAINTEXT-SENTINEL' \
    "$WORK_DIR/site.pcap" || true)"
UNDERLAY_HTTP="$(LC_ALL=C grep -aF -c 'GET /payload.bin' \
    "$WORK_DIR/underlay.pcap" || true)"
SITE_HTTP="$(LC_ALL=C grep -aF -c 'GET /payload.bin' \
    "$WORK_DIR/site.pcap" || true)"

[[ "$WG_UDP" -gt 0 ]] || fail "no direct WireGuard UDP was captured"
[[ "$UNDERLAY_DIRECT_18443" -eq 0 && "$UNDERLAY_DIRECT_19443" -eq 0 ]] \
    || fail "clear application TCP escaped onto the Overlay underlay"
[[ "$SITE_TLS" -gt 0 ]] || fail "no routed site TLS traffic was captured"
[[ "$CONTROL_TLS" -gt 0 && "$HEADSCALE_TLS" -gt 0 ]] \
    || fail "control plane or Headscale TLS traffic was not captured"
[[ "$POSTGRES_TLS" -gt 0 && "$REDIS_TLS" -gt 0 ]] \
    || fail "PostgreSQL or Redis TLS traffic was not captured"
[[ "$UNDERLAY_SENTINELS" -eq 0 && "$SITE_SENTINELS" -eq 0 ]] \
    || fail "payload plaintext appeared in a packet capture"
[[ "$UNDERLAY_HTTP" -eq 0 && "$SITE_HTTP" -eq 0 ]] \
    || fail "HTTP request plaintext appeared in a packet capture"

UNDERLAY_SHA256="$(sha256sum "$WORK_DIR/underlay.pcap" | awk '{print $1}')"
SITE_SHA256="$(sha256sum "$WORK_DIR/site.pcap" | awk '{print $1}')"
EVIDENCE="$OUTPUT_DIR/headscale-route-policy-e2e.json"
jq \
    --argjson wireguard_udp_packets "$WG_UDP" \
    --argjson underlay_direct_tcp_18443_packets "$UNDERLAY_DIRECT_18443" \
    --argjson underlay_direct_tcp_19443_packets "$UNDERLAY_DIRECT_19443" \
    --argjson site_tls_packets "$SITE_TLS" \
    --argjson control_tls_packets "$CONTROL_TLS" \
    --argjson headscale_tls_packets "$HEADSCALE_TLS" \
    --argjson postgresql_tls_packets "$POSTGRES_TLS" \
    --argjson redis_tls_packets "$REDIS_TLS" \
    --argjson underlay_plaintext_sentinel_matches "$UNDERLAY_SENTINELS" \
    --argjson site_plaintext_sentinel_matches "$SITE_SENTINELS" \
    --argjson underlay_http_plaintext_matches "$UNDERLAY_HTTP" \
    --argjson site_http_plaintext_matches "$SITE_HTTP" \
    --arg underlay_pcap_sha256 "$UNDERLAY_SHA256" \
    --arg site_pcap_sha256 "$SITE_SHA256" \
    '. + {transport_encryption:{wireguard_udp_packets:$wireguard_udp_packets,underlay_direct_tcp_18443_packets:$underlay_direct_tcp_18443_packets,underlay_direct_tcp_19443_packets:$underlay_direct_tcp_19443_packets,site_tls_packets:$site_tls_packets,control_tls_packets:$control_tls_packets,headscale_tls_packets:$headscale_tls_packets,postgresql_tls_packets:$postgresql_tls_packets,redis_tls_packets:$redis_tls_packets,underlay_plaintext_sentinel_matches:$underlay_plaintext_sentinel_matches,site_plaintext_sentinel_matches:$site_plaintext_sentinel_matches,underlay_http_plaintext_matches:$underlay_http_plaintext_matches,site_http_plaintext_matches:$site_http_plaintext_matches,underlay_pcap_sha256:$underlay_pcap_sha256,site_pcap_sha256:$site_pcap_sha256,control_plane:"tls",overlay_control:"tls",database:"tls",cache:"tls",overlay_data_plane:"wireguard",site_application:"tls-1.2-or-newer"}}' \
    "$RAW_EVIDENCE" >"$EVIDENCE"
chmod 0600 "$EVIDENCE"
cp "$WORK_DIR/underlay.pcap" "$OUTPUT_DIR/headscale-route-policy-underlay.pcap"
cp "$WORK_DIR/site.pcap" "$OUTPUT_DIR/headscale-route-policy-site.pcap"
cp "$WORK_DIR/api.log" "$OUTPUT_DIR/api.log"
cp "$WORK_DIR/driver.log" "$OUTPUT_DIR/driver.log"
chmod 0600 \
    "$OUTPUT_DIR/headscale-route-policy-underlay.pcap" \
    "$OUTPUT_DIR/headscale-route-policy-site.pcap" \
    "$OUTPUT_DIR/api.log" \
    "$OUTPUT_DIR/driver.log"
(
    cd "$OUTPUT_DIR"
    sha256sum \
        headscale-route-policy-e2e.json \
        headscale-route-policy-underlay.pcap \
        headscale-route-policy-site.pcap \
        api.log \
        driver.log \
        >SHA256SUMS
    sha256sum -c SHA256SUMS
)
chmod 0600 "$OUTPUT_DIR/SHA256SUMS"

printf 'headscale_route_policy_e2e_passed evidence=%s\n' "$EVIDENCE"
