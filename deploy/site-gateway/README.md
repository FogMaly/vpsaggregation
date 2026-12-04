# Site gateway HA example

Run this template once on each of two independent Linux gateway hosts. The two
instances deliberately advertise the exact same site CIDRs, allowing
Tailscale/Headscale clients to fail over without a shared virtual IP. Place the
hosts on different hypervisors, power feeds, switches, and upstream links.

The example pair is `site-a-gw1` and `site-a-gw2`; both advertise
`10.42.0.0/16,10.43.0.0/24`. Replace those documentation values only after
checking them against all site, Overlay, cloud VPC, and client-local CIDRs. Do
not add `0.0.0.0/0` or `::/0` unless this pair has separately been approved as
Exit Nodes.

## Host prerequisites

- A dedicated Linux host with `/dev/net/tun`, IP forwarding, current patches,
  synchronized time, and a route to every advertised LAN.
- A rootful container runtime (or an equivalent delegated network capability);
  rootless Docker cannot provide the kernel tunnel and forwarding contract used
  by this example.
- Host firewall rules that allow forwarding only between `tailscale0` and the
  approved site CIDRs. Keep management and untrusted IoT VLANs separated.
- A reviewed, immutable Tailscale image version compatible with the chosen
  Headscale release.
- One unique, short-lived, one-time pre-auth key for each gateway. Store it in
  the external file named by `TAILSCALE_AUTHKEY_FILE`; never commit it or put
  the key itself in an environment variable.

Review and install `sysctl.example.conf` through the host's configuration
management, then load the `tun` module. The Compose service intentionally does
not mutate host sysctls or load kernel modules.

## Bring up the pair

On each gateway, place the matching environment file outside the repository,
replace placeholders, and run:

```bash
docker compose --env-file /etc/vpsaggregation/site-gateway/node.env config --quiet
docker compose --env-file /etc/vpsaggregation/site-gateway/node.env up -d
```

The auth key is read through a Compose secret path and `TS_AUTH_ONCE=true`
prevents forced re-authentication after state is established. The named state
volume contains a node identity: protect it and never copy it between the two
gateways. Remove the auth-key file after successful enrollment.

Approve both nodes' identical routes in Headscale manually after checking each
provider node ID and exact CIDR. Approval is deliberately outside this template:
the repository ACL has no enabled auto-approver, and this Compose service does
not call VPSAggregation or Headscale route APIs. A separately reviewed,
narrowly scoped auto-approver for `tag:site-gateway` is an optional future
operation only after conflict detection, audit, and provider read-back are in
place. Confirm that the tag owner cannot advertise arbitrary prefixes and that
both nodes appear as separate identities.

This template runs Tailscale/containerboot only. It does not install the
VPSAggregation Agent, bind a `network_identity`, or publish route telemetry.
Record the binding and the Headscale `approvedRoutes` read-back in the control
plane/change system separately; a local `network_routes.state=approved` record
must not be treated as effective until provider publish succeeds.

## Health, metrics, and failover

Containerboot publishes `/healthz` and `/metrics` on host loopback port 9002.
The health endpoint confirms that the node has a tailnet address; it does not
prove LAN reachability. Use `prometheus.scrape.example.yaml` from a node-local
collector, and add an end-to-end probe from an authorized tailnet client to a
noncritical LAN target.

Before production acceptance:

1. Verify the advertised route and LAN service through each gateway separately.
2. Keep a continuous probe running, stop one gateway in a change window, and
   measure convergence for new flows. The design target is no more than 30
   seconds, but only measured evidence supports an SLA.
3. Restore the first gateway, wait for stability, then repeat with the second.
4. Verify that overlapping or unauthorized routes remain pending/rejected and
   that loss of both gateways produces an explicit alert.

Existing TCP sessions may reset during path change; applications and file
transfers still need retry/checkpoint behavior. The repository's synthetic
loopback validator never stops these containers and cannot certify real route
convergence.
