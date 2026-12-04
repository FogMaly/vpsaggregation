# Scoped Agent API reference

## Contents

- Environment
- Operator provisioning
- Commands
- Called endpoints
- Output contract
- Error handling
- Server-enforced authorization

## Environment

Set the control-plane base URL and exactly one credential mode. Prefer v2:

```bash
export VPSAGG_CONTROL_URL=https://control.example.com
export VPSAGG_AGENT_V2_TOKEN='short-lived-jwt-from-workload-issuer'
export VPSAGG_AGENT_V2_CERT_FILE=/run/secrets/vpsagg-agent/client.pem
export VPSAGG_AGENT_V2_KEY_FILE=/run/secrets/vpsagg-agent/client.key
# Optional private trust root and local leaf-certificate pin:
export VPSAGG_AGENT_V2_CA_FILE=/run/secrets/vpsagg-agent/ca.pem
export VPSAGG_AGENT_V2_CERT_SHA256='64-hex-expected-leaf-certificate-fingerprint'
```

`cert-files` is the default v2 transport. It requires HTTPS, checks the server
hostname and CA chain, loads the mounted client certificate/private key into a
verified `SSLContext`, and optionally checks `VPSAGG_AGENT_V2_CERT_SHA256`
against the first PEM certificate's DER SHA-256 before connecting. The expected
fingerprint is a local pin; the client never sends it as an HTTP header.

Use service-mesh mode only when a reviewed sidecar or ingress performs mTLS:

```bash
export VPSAGG_AGENT_V2_MTLS_MODE=service-mesh
```

In this mode do not set the certificate, key, expected fingerprint, or key
password variables. An optional `VPSAGG_AGENT_V2_CA_FILE` may still verify an
HTTPS sidecar/gateway endpoint. The client-to-sidecar hop may use loopback HTTP,
but `--allow-http` is still required for any non-loopback HTTP URL.

The v2 token is bound by the server to the gateway-observed mTLS certificate,
trust domain, and resource allowlist. Set `VPSAGG_AGENT_API_KEY` only for an
intentional `--api-version v1` compatibility invocation. Do not configure both
credential modes; the client never falls back from a rejected v2 request to v1.

The client does not read `.env` files. Do not put credentials in shell arguments, prompts, issue descriptions, or committed files.
It also ignores environment proxy settings and refuses HTTP redirects so credentials remain bound to the configured control-plane origin.

Optional variables:

- `VPSAGG_TIMEOUT_SECONDS`: request timeout, default `10`, allowed `1` to `60`.
- `VPSAGG_ALLOW_HTTP`: set to `true` only for a protected non-loopback v2
  service-mesh hop. Legacy v1 and `cert-files` mode reject this exception.
- `VPSAGG_AGENT_V2_MTLS_MODE`: `cert-files` (default) or explicit `service-mesh`.
- `VPSAGG_AGENT_V2_KEY_PASSWORD`: password for an encrypted mounted key; never pass it on the command line.
- `VPSAGG_AGENT_V2_CA_FILE`: regular CA bundle up to 4 MiB. Certificate and key files must each be non-empty regular files up to 1 MiB.

## Operator provisioning

Provision the short-lived workload token and mTLS identity outside the Agent
runtime. The token's `cnf.x5t#S256` claim must match the verified leaf
certificate, and its workload/trust-domain/scopes must match the server-side v2
allowlist. Mount only the caller's certificate, private key, and necessary CA;
do not give the Agent issuer signing keys or gateway credentials.

The mTLS gateway is a security boundary. It must:

1. require and validate the client certificate against the workload CA;
2. reject an absent or invalid certificate;
3. unconditionally remove every client-supplied `X-Client-Cert-SHA256` header;
4. inject exactly one lowercase SHA-256 fingerprint derived from the verified leaf certificate; and
5. reach the v2 backend only from a CIDR in `CP_AGENT_API_V2_TRUSTED_PROXY_CIDRS`.

For HAProxy 3.2 built with `USE_OPENSSL`, derive SHA-256 from the documented
`ssl_c_der` fetch and `sha2(256)` converter; do not assume an undocumented
`ssl_c_sha256` fetch exists:

```haproxy
http-request deny deny_status 401 unless { ssl_c_used } { ssl_c_verify 0 }
http-request del-header X-Client-Cert-SHA256
http-request set-header X-Client-Cert-SHA256 %[ssl_c_der,sha2(256),hex,lower]
```

Pin and test the exact HAProxy version and keep the backend off all untrusted
networks. Do not copy a request header into the assertion, and do not accept a
fingerprint supplied by the external Agent. Verify the deployment against the
official HAProxy references for
[`ssl_c_der`](https://docs.haproxy.org/3.2/configuration.html#7.3.4-ssl_c_der)
and [`sha2`](https://docs.haproxy.org/3.2/configuration.html#7.3.1-sha2).

### Legacy v1 provisioning

For an explicitly selected v1 caller, generate a high-entropy key once, give
the raw value only to the caller's secret manager, and put only its SHA-256
digest in the server registry:

```bash
python3 - <<'PY'
from datetime import datetime, timedelta, timezone
import hashlib
import json
import secrets

key = "vpsa." + secrets.token_urlsafe(32)
client = {
    "credential_id": "ops-2026q3",
    "agent_id": "network-ops",
    "owner": "platform-team",
    "audience": "vpsaggregation-agent-v1",
    "scopes": [
        "health:read", "network:read", "transfer:read", "operation:read",
        "diagnosis:propose", "intent:propose",
    ],
    "key_sha256": hashlib.sha256(key.encode()).hexdigest(),
    "expires_at": (datetime.now(timezone.utc) + timedelta(days=90))
        .replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    "status": "active",
}
print("caller secret: VPSAGG_AGENT_API_KEY=" + key)
print("server secret: CP_AGENT_API_CLIENTS=" + json.dumps([client], separators=(",", ":")))
PY
```

Also set `CP_AGENT_API_ENABLED=true` on the server. Remove proposal scopes for a read-only caller. To rotate, keep `agent_id` stable, add a new `credential_id` and digest, then mark the old entry `revoked` after a short overlap. Never let an Agent provision, activate, or rotate its own credential.

## Commands

```text
identity                     inspect the v2 workload identity and allowlist
nodes [--status S]           list nodes and their bounded operational fields,
                             optionally filtered by status/region
      [--region R] [--limit N]
node NODE_ID                 get one node
onboarding [--node-id ID]    correlate node and Overlay identity views without
           [--limit N]       reading enrollment credentials
health / overlay             v1 compatibility mode only
identities [--node-id ID]    list network identities for all or one node
           [--limit N]
links [--source-node-id ID]  list links for all or one source node
      [--limit N]
routes [--state S]           list routes, optionally filtered by route state
       [--limit N]
route ROUTE_ID               get one exact route by stable ID (v2 only)
relays [--limit N]           list relay regions
services [--trust-domain D]  list services, optionally filtered by trust domain
         [--limit N]
policies [--limit N]         list policy revisions
network                      get all six network surfaces for broad diagnosis only
pools [--type T]             list resource pools
      [--enabled BOOL] [--limit N]
transfers [--limit N]        get transfer overview and recent activity
ingress                      list published ingress records
decisions [--type T]         list recent decisions
          [--limit N]
operation OPERATION_ID       read one operation owned by this Agent identity
diagnose ...                 submit a bounded diagnosis intent
propose-route ROUTE_ID ...   submit a route-state proposal
propose-policy FILE ...      submit a policy-candidate proposal
snapshot                     v1 compatibility mode only
```

Global flags:

- `--url`: overrides `VPSAGG_CONTROL_URL`; URLs must not contain credentials, query strings, or fragments.
- `--api-version`: `v2` by default; `v1` must be selected explicitly and never receives fallback traffic.
- `--v2-mtls-mode`: `cert-files` by default; `service-mesh` is an explicit opt-in.
- `--timeout`: overrides the request timeout.
- `--allow-http`: explicitly permits non-loopback HTTP.
- `--compact`: emits compact JSON.

## Called endpoints

| Command | Method and path | Authentication |
| --- | --- | --- |
| `identity` | `GET /api/agent/v2/identity` | workload JWT + mTLS |
| `nodes` / `node` | `GET /api/agent/v2/nodes[/{node_id}]` | workload JWT + mTLS; allowlisted |
| `onboarding` | bounded composite of the allowlisted `nodes` and `network/identities` GETs | workload JWT + mTLS; no enrollment routes |
| `identities` | `GET /api/agent/v2/network/identities[/{identity_id}]` | workload JWT + mTLS; allowlisted |
| `links` | `GET /api/agent/v2/network/links[/{link_id}]` | workload JWT + mTLS; allowlisted |
| `routes` / `route` | `GET /api/agent/v2/network/routes[/{route_id}]` | workload JWT + mTLS; allowlisted |
| `relays` / `services` / `policies` | corresponding `/api/agent/v2/network/*` paths | workload JWT + mTLS; trust-domain bound |
| `operation` | `GET /api/agent/v2/operations/{operation_id}` | workload JWT + mTLS; owner only |
| `diagnose` | `POST /api/agent/v2/diagnoses` | workload JWT + mTLS; pending operation only |
| `propose-route` / `propose-policy` | `POST /api/agent/v2/intents` | workload JWT + mTLS; independent approval required |

The legacy v1 paths remain available only when v1 is explicitly selected. A
cross-trust-domain v2 list returns an empty filtered set; a single-resource
request fails closed. Neither result authorizes probing adjacent resources.
The exact `route ROUTE_ID` command has no v1 contract and is rejected locally;
the client does not invent `/api/agent/v1/network/routes/{route_id}`.
There is currently no v2 `health`, `ready`, `overlay`, `resource-pools`,
`transfers`, `ingress`, `decisions`, or broad `snapshot` response contract. The
client rejects those commands locally in v2 mode; it does not call root
unauthenticated health endpoints or silently retry them with a v1 key.

The script contains an allowlist of GET paths and exactly two POST paths. It does not accept an arbitrary URL path or HTTP method, and it has no approve/cancel method.

Administrator device-enrollment routes are intentionally outside this allowlist. Do not call `/api/device-enrollments`, its `claim`, `bootstrap`, approval, or revoke actions, even if a user supplies a ticket or asks the Agent to construct the URL manually. The raw ticket, claim token, node token, Headscale pre-auth key, and identity binding token are credentials, not diagnostic data. Diagnose onboarding only from the allowlisted, redacted node and network-identity views.

The `onboarding` command is deliberately a local composite, not a new
privileged endpoint. It reads a node (or bounded node list) and the matching
network-identity view, then reports the two responses plus
`enrollment_credentials.exposed=false`. It must not be extended to include
ticket state, bootstrap payloads, PAK IDs, node tokens, or raw installation
messages.

Every POST command requires `--confirm-submit`, an 8-128 character idempotency key, and a reason. Reusing the same key with the same payload returns the original operation; reusing it for different parameters returns `409`.

`propose-route` accepts a stable `ROUTE_ID` and a state of `approved`, `rejected`, or `withdrawn`. It does not create a route and does not accept a CIDR as the target. Resolve a requested prefix with `routes`, then re-read the selected resource with v2 `route ROUTE_ID` before drafting a proposal. “Enable” maps to `approved` only for an unambiguous existing route.

The exact v2 route response also includes the latest durable authority summary:
`provider`, `provider_node_id`, `authority_status`, `authority_revision`,
`authority_observation`, `authority_observed_at`, and `authority_actor`.
Collection responses may leave these fields null to keep large reads bounded.
The workload-scoped `authority_observation` contains only the selected route's
boolean `enabled` result; it never exposes other prefixes carried by the same
Provider node.
Only `authority_status=completed` with an observation matching the requested
prefix/state is evidence that a Provider mutation was read back; the
background reconciler may record `authority_actor=system:route-authority-reconciler`
when it repairs out-of-band drift.

Drafting is local reporting, not an API operation. Show the normalized target, parameters, reason, risk, validation, and rollback, then stop without running `propose-route` or adding `--confirm-submit`. Only a later explicit request to submit that exact normalized proposal authorizes the POST, which still creates a pending approval-bound operation rather than executing the route change.

Policy files use the control plane's default-deny source schema. They may contain only `name`, `groups`, `tag_owners`, `rules`, and optional `notes`; every referenced `group:` and `tag:` requires an explicit definition. For example:

```json
{
  "name": "web-readers",
  "groups": {"group:operators": ["operator@example.com"]},
  "tag_owners": {"tag:web": ["group:operators"]},
  "rules": [
    {
      "subjects": ["group:operators"],
      "destinations": ["tag:web"],
      "ports": ["tcp:443"]
    }
  ]
}
```

## Output contract

Successful single-surface commands emit the decoded API JSON. Composite commands emit an object keyed by surface:

```json
{
  "health": {"ok": true, "status": 200, "data": {"status": "healthy"}},
  "ready": {"ok": false, "status": 503, "error": "service_unavailable"}
}
```

The client exits:

- `0` when all requested surfaces succeed;
- `1` when a request fails, a composite result is partial, or the response is invalid;
- `2` for invalid arguments, missing configuration, or an unsafe URL.

Explicit v1 `snapshot` deliberately retains successful data when one optional component fails.

## Read-model limitations

- `nodes` exposes the primary `role`, health/metric fields, Agent version, and the `remote_exec_enabled` / `auto_update_enabled` flags. It omits the raw node `roles` and `capabilities` strings, so it cannot enumerate every advertised capability or prove scheduler eligibility.
- `trust_domain` filters network services. It does not establish a node's authoritative trust-domain membership; correlation is limited to service `target_node_id` values.
- `nodes --status healthy` proves only the returned node status at the response time.
- `transfers` is an aggregate/recent-activity overview. Its provider entries may describe prior plans, and compatibility mode may synthesize entries from nodes. It does not expose content/request-specific available inventory, protocol support, expiry, cooldown, rejection reasons, constraints, or enabled pool membership. File-transfer scheduler eligibility therefore cannot be proven through this Agent API.
- `pools` returns pool definitions but not members or node capabilities. Do not infer eligibility from an enabled pool alone.

## Error handling

- `401`: credential is missing, expired, or invalid. Do not retry repeatedly.
- `403`: the identity is authenticated but not allowed.
- `404`: endpoint is absent or a feature such as remote execution is deliberately disabled.
- `422`: filters or identifiers are invalid.
- `409`: an idempotency key was reused differently, a revision is stale, or the requested transition conflicts.
- `502`: an upstream provider such as Headscale is unavailable or returned an invalid response.
- `503`: a component is disabled/not configured, or readiness dependencies are unhealthy.
- `504`: an upstream provider timed out.

The script returns normalized error codes and bounded API detail. It never prints request headers or credential values.
After a `403`, explain the missing scope for that requested surface and stop that branch. Do not enumerate adjacent endpoints or out-of-scope resources.

## Server-enforced authorization

Both Agent API versions are disabled by default and independently enabled. v2
verifies a short-lived OAuth JWT and matches its certificate confirmation claim
to the fingerprint asserted by a trusted mTLS proxy. The application accepts
that assertion only from exact configured proxy CIDRs, so the backend must not
be reachable directly. The external client deliberately has no option to emit
the trusted-proxy fingerprint header.

Legacy v1 uses the digest-only `CP_AGENT_API_CLIENTS` registry (stable
`agent_id`, owner, audience, per-key scopes, expiry/revocation, and request
budgets) and `X-Agent-API-Key`. Administrator, browser, and node credentials are
rejected. `CP_AGENT_API_KEYS` is only a local compatibility bridge and is
rejected by production startup when v1 is enabled.

The read response models omit node and transfer tokens, installation messages, provider endpoints, upstream cryptographic fields, request constraints, metadata, and raw readiness errors. Operation responses include their non-secret idempotency key and validated intent so the requester can correlate approval. Continue to apply source restrictions, short rotation intervals, rate limits, and audit logging at the API gateway.
