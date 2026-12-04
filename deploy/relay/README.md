# Regional DERP relay template

This directory is a production-oriented starting point for six dedicated relay
hosts: two meshed nodes in Tokyo (region 910), two in Frankfurt (region 911),
and two in America (region 912). Replace every `.example.net` name and every RFC
documentation IP in `derp-map.example.json` before deployment. Keep region IDs
unique across all custom maps (the 900-999 range is reserved for end-user DERP
deployments).

Place the America pair in separate North American facilities or providers (for
example, west/east) when the traffic profile justifies it; the example keeps
them in one DERP region so clients retain the normal intra-region mesh fallback.

DERP carries encrypted WireGuard packets only when peers cannot connect
directly. It must not sit behind an HTTP reverse proxy or a global load
balancer. Give every node a dedicated public IPv4 address, preferably IPv6 as
well, and allow inbound TCP 80/443 plus UDP 3478. Do not rate-limit STUN.
The Compose example assumes a rootful Linux container runtime because it uses
host networking and binds privileged ports with a narrowly scoped capability.

## Per-host preparation

1. Select a reviewed Tailscale release tag and a Go build image new enough for
   that release. The default Go 1.26.5 image is only a starting point; never
   build `latest`, and ideally pin both base images by digest.
   If `DERPER_IMAGE` is supplied instead of building locally, it must contain
   both `derper` and `derpprobe` from the same Tailscale release.
2. Point the hostname at the dedicated host addresses. Install a public TLS
   chain as `<hostname>.crt` and its key as `<hostname>.key` in the directory
   referenced by `DERP_CERT_DIR`. The key must be readable by UID 65532. Manual
   certificate renewal requires a controlled container restart.
3. Generate one 32-byte mesh PSK per region in the external secret store. Both
   nodes in a region use the same file; never put it in this repository:

   ```bash
   umask 077
   openssl rand -hex 32 > /etc/vpsaggregation/derper/mesh-psk
   chown 65532:65532 /etc/vpsaggregation/derper/mesh-psk
   chmod 0400 /etc/vpsaggregation/derper/mesh-psk
   ```

   UID 65532 is the unprivileged account inside the relay image. Apply the same
   ownership/readability rule to the TLS private key without making either file
   group- or world-readable.

4. Replace the example map values and install the same reviewed map at the path
   in `DERP_MAP_FILE`. Keep each region's two `-mesh-with` values reciprocal.
5. Set `HEADSCALE_VERIFY_URL` to Headscale's HTTPS `/verify` endpoint. The
   template fails closed if admission verification is unavailable.
6. Copy the matching node environment example outside the repository, replace
   placeholders, and validate before starting:

   ```bash
   docker compose --env-file /etc/vpsaggregation/derper/node.env config --quiet
   docker compose --env-file /etc/vpsaggregation/derper/node.env build
   docker compose --env-file /etc/vpsaggregation/derper/node.env \
     --profile monitoring up -d
   ```

The service uses host networking so that the public TCP and UDP endpoints map
directly to the dedicated host. It runs as an unprivileged UID with only
`NET_BIND_SERVICE`, uses a read-only root filesystem, and stores its generated
node identity in a per-host named volume. Never clone that volume to another
relay node.

## Headscale map

Mount the reviewed `derp-map.json` read-only into the Headscale container and
add it under `derp.paths`. The example is JSON (and therefore also valid YAML),
which lets the same file be consumed by Headscale and `derpprobe`. Keep the
public Tailscale map during canary rollout;
remove it only after clients in every site pass direct and fallback tests.

```yaml
derp:
  server:
    enabled: false
  urls:
    - https://controlplane.tailscale.com/derpmap/default
  paths:
    - /etc/headscale/derp-map.json
```

Check the published map with `tailscale debug derp-map`, each region with
`tailscale debug derp vpsagg-tokyo`, `vpsagg-frankfurt`, and `vpsagg-america`,
and NAT discovery with `tailscale netcheck`. These are read-only checks.

## Health and metrics

The container health check requests `/derp/latency-check` over loopback while
preserving TLS SNI. The optional `derpprobe` profile continuously checks TLS,
STUN, and intra-region mesh behavior. Its `/healthz` only proves that the probe
process is serving; inspect the probe metrics/results to establish TLS, STUN,
and mesh health. It exposes `/healthz` and Prometheus `/debug/varz` on loopback
port 8030. DERP itself exposes Prometheus-compatible `/debug/varz`, which is
restricted by DERP to loopback/Tailscale sources.

Use `prometheus.scrape.example.yaml` from a node-local collector after replacing
`tls_config.server_name`. Load `prometheus-alerts.example.yaml` and add alerts
for the concrete derpprobe metric names in the pinned release. The sample
`up` alerts cover scrape/process availability only; they do not prove relay
capacity, throughput, overload, or end-to-end client reachability. Do not expose
debug endpoints publicly. Enable bandwidth probes only during a bounded test;
`DERPPROBE_BW_INTERVAL` defaults to `0s`.

Roll out one node, verify it, then add its peer to the map. During upgrades,
drain and upgrade one node at a time. A successful synthetic check does not
establish a production capacity or SLA claim.
