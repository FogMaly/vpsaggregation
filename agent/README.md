# VPSAggregation Node Agent

The node agent is the persistent data collector and node identity used by the
controller. It is intentionally standard-library-only and supports Python 3.9+
on Linux VPS, NAS, and gateway hosts.

It provides:

- one-time enrollment with an enrollment key and locally persisted node token;
- scoped `X-Node-Token` heartbeats without storing an administrator key;
- CPU, memory, disk, load, uptime, connection, OS, and virtualization metrics;
- Tailscale/WireGuard overlay discovery from `tailscale status --json`;
- normalized compute, storage, overlay-network, and agent capabilities;
- bounded request timeouts, exponential retry, and graceful systemd shutdown.

## Install

The controller UI generates the preferred complete install command at
`/access` and `/enroll`. The managed installer handles node enrollment,
private-network identity, heartbeat, and the authorized data-plane services.
Use this flow for a controller-side file source or a relay VPS. Installing the
controller alone does not install a source Agent or publish local files.

For a controller-side source, create an approved Linux enrollment in the
storage group and run its generated command on the controller host. The
controller group alone does not enable file sending. The default managed
export directory is `/srv/vpsaggregation/shared`; files must be accessible to
the data-plane service and appear in its authenticated inventory before they
can be distributed. File access grants remain a separate authorization step.

The default network mode is split tunnel: Tailscale addresses and accepted
subnet routes use the private overlay, while normal Internet traffic keeps the
device's existing default route. An exit node is used only when the installer
is explicitly passed `--exit-node`. The Agent reports `split_tunnel` or
`exit_node` in its Tailscale capability record.

The checked-out installer below installs the heartbeat/inventory Agent for
development or a separately prepared deployment. It does not provision the
managed private-network and file-sending services, so it is not sufficient
for dynamic distribution acceptance:

Run from a checked-out release on the target node:

```bash
sudo ./agent/install.sh \
  --endpoint https://controller.example.com/api \
  --enrollment-key-stdin \
  --node-id uk-edge-01 \
  --node-name 'UK Edge 01' \
  --region GB \
  --roles worker,egress \
  --capabilities http_range
```

The new node starts in `draft`; approve it in the controller before it becomes
eligible for scheduling. Enrollment credentials are never sent after the first
registration. The per-node token is written to
`/var/lib/vpsaggregation-agent/state.json` with mode `0600`.

Enter the credential at the private terminal prompt; do not place it in the
command line. For an existing node, use `--token-stdin` or `--token-file PATH`
instead of the enrollment-key option. Configuration for this checked-out
installer lives in
`/etc/vpsaggregation-agent/config.json`. Validate locally with:

```bash
/usr/local/lib/vpsaggregation-agent/vpsagg_agent.py \
  --config /etc/vpsaggregation-agent/config.json \
  --print-inventory
```

Non-loopback endpoints must use HTTPS. Redirects and environment proxies are
disabled so `X-Node-Token` cannot be replayed to another origin. The
`allow_insecure_transport`/`VPSAGG_ALLOW_INSECURE_TRANSPORT` override is only
for an isolated lab; it is required before disabling TLS verification and must
never be enabled in production.
