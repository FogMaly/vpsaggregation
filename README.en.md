# VPSAggregation

[中文](./README.zh-CN.md) | [English](./README.en.md)

VPSAggregation is a bidirectional link discovery, path scheduling, ingress publishing, and transport execution system for NAS + OpenWrt/OMR + multi-VPS deployments.

More precisely, it is neither a generic proxy nor a simple relay. It is a three-plane system composed of a control plane, a data plane, and a management plane:

- The control plane discovers nodes, makes decisions, schedules paths, and publishes ingress
- The data plane carries the actual upload and download traffic
- The management plane provides fallback access, configuration delivery, operations, and alerting

This repository now contains a single-controller VPSAggregation implementation:

- `control-plane/` contains the control-plane core service
- `agent/` contains the persistent node Agent and systemd installer
- `frontend/` contains the operations console
- `deploy/` contains Nginx, systemd, and optional Headscale deployment starting points

## Current Implementation Status

- The P0 code baseline is closed-loop and awaits production IdP, database-audit, SIEM/WORM, and revocation-propagation acceptance.
- P1, P2, P3, and P4 are code-complete; historical four-node Headscale canary evidence exists, while formal device enrollment has not started.
- P5 deployment and staged acceptance is in progress; see [ROADMAP.zh-CN.md](./ROADMAP.zh-CN.md).

The production control plane, Headscale `v0.29.2`, and the DNS-only 443 endpoint are deployed. Historical canary evidence proves a Japan-US direct path, a Japan-Hong Kong DERP path, and direct -> DERP -> direct recovery during a temporary UDP block. The formal enrollment, managed network-identity, and fresh data-plane inventories currently contain zero accepted devices. It does not claim acceptance of the first two production nodes, six self-hosted relays, real NAS/S3 body transfer, dual-site recovery, or 10k-node capacity.

Local acceptance has completed a three-Provider, 32-chunk transfer with 11 fallback chunks, a checkpointed worker restart and immediate reclaim, final full-hash verification, and a `completed` plan. Local Playwright inspection also reported zero failures across 10 route/viewport combinations at 1440px and 390px. These results validate the loopback repository workflow, not real devices, a real reverse proxy, or cross-region P5 deployment.

The enterprise private-network design, provider comparison, completeness boundary, Gitea-pinned local-account reference, real-tenant Provider runner, and external-Agent Skill are documented in [ENTERPRISE_NETWORK_SOLUTION.zh-CN.md](./ENTERPRISE_NETWORK_SOLUTION.zh-CN.md), [SYSTEM_COMPLETENESS.zh-CN.md](./SYSTEM_COMPLETENESS.zh-CN.md), [LOCAL_ACCOUNT_REFERENCE.zh-CN.md](./control-plane/LOCAL_ACCOUNT_REFERENCE.zh-CN.md), [PROVIDER_CONFORMANCE.zh-CN.md](./control-plane/PROVIDER_CONFORMANCE.zh-CN.md), and [vpsaggregation-ops](./skills/vpsaggregation-ops/SKILL.md).

The management console follows New API's server-side session boundary: a host-only `__Host-` HttpOnly/Secure/SameSite cookie carries the browser session, and cookie-authenticated mutations require the exact management Origin. Administrator bearer tokens are no longer persisted in `sessionStorage` or `localStorage`; explicit Bearer/API-key authentication remains available for non-browser clients.

Run the transfer check against a migrated disposable PostgreSQL/API environment whose node registry is empty:

```bash
cd control-plane
VPSAGG_CONTROL_URL=http://127.0.0.1:34113 \
VPSAGG_ADMIN_KEY=admin-e2e \
VPSAGG_ENROLLMENT_KEY=node-e2e \
.venv/bin/python scripts/verify_live_transfer.py
```

The verifier rejects non-loopback control planes and non-empty node registries. The caller must create, start, and later remove the disposable database/API; the script only cleans up the local Providers, Consumer, and temporary files it creates.

> Documentation boundary: the material from “One-line Definition” through “Recommended Repository Layout” preserves the original product target and terminology. OMR/NAT/QoS, a complete management tunnel, and the `/v1/...` examples there are not a list of currently deployed features. Treat [ARCHITECTURE.md](./ARCHITECTURE.md), the runtime sections below, and the code's `/api/...` routes as authoritative for the current implementation.

## One-line Definition

VPSAggregation is a dual-direction multi-VPS transport system where the control plane orchestrates, the data plane carries traffic directly, and the management plane remains available as fallback.

## What This Project Is

The system is built around NAS, OpenWrt/OMR, and multiple VPS nodes. The goal is not to force all traffic through a single “entry” node, but to strictly separate control from transport.

The key architectural boundaries are:

- The control plane decides, but does not move traffic
- The data plane moves traffic, but does not make policy decisions
- The management plane stays independent for repair, access, and recovery

This means an “entry” is primarily a discovery point, control point, and rendezvous point rather than a traffic relay bottleneck.

## Core Design

### Egress

Not:

`NAS -> discovery entry -> relay again`

But:

`NAS / OMR -> query control plane -> get the actual data path -> send traffic directly`

### Ingress

Not:

`external client -> discovery entry -> relay back to NAS`

But:

`external client -> query control plane -> get the current real ingress -> connect directly to the real ingress -> OMR / OpenWrt -> NAT -> NAS`

This boundary keeps the control plane out of the traffic path and makes failover, reasoning, and manual intervention easier to understand and operate.

## Project Goals

### Functional Goals

- Multi-VPS node onboarding
- Node registration and heartbeats
- Egress path scheduling
- Ingress publishing
- Primary and standby aggregation switching
- Task-pool distribution
- Ingress service mapping
- NAT / SNAT / DNAT management
- Bandwidth limiting and QoS
- Independent management channel
- Visual control console
- Manual override and audit support

### Engineering Goals

- Keep the control plane out of the traffic bottleneck
- Maintain clear node and role boundaries
- Make path decisions explainable
- Make failovers traceable
- Let the frontend show where the problem is
- Keep the system extensible for new VPS nodes, services, and ingress points

## Non-goals

At the current stage, the project does not aim to:

- Stitch all VPS nodes into one complex single-connection multipath design
- Let the control plane carry business traffic
- Start as a fully distributed cluster
- Automate every OpenWrt/OMR behavior from day one
- Remove all manual intervention from the first version

The current priority is simpler: observable, selectable, switchable, explainable, and operable.

## High-level Architecture

### Control Plane

Responsible for:

- Node registration
- State collection
- Path decisions
- Ingress publishing
- Failover
- Manual intervention

### Data Plane

Responsible for:

- Egress traffic transport
- Ingress traffic transport
- OMR aggregation execution
- Task-pool distribution
- NAT and service mapping
- QoS and rate limiting

### Management Plane

Responsible for:

- WireGuard management tunnels
- SSH / Web management access
- Configuration delivery
- Log collection
- Events and alerts

## Core Roles

- NAS: data source, data target, and service host
- OpenWrt / OMR: edge gateway, egress routing executor, ingress landing point, and QoS / NAT execution point
- Primary aggregation VPS: high-bandwidth primary path and primary ingress candidate
- Standby aggregation VPS: failover target for primary path and ingress
- Task-pool VPS: general-purpose distribution nodes for concurrent work
- Control-plane core: publishes decisions and ingress, but does not carry bulk traffic
- Management node: WireGuard, SSH, repair access, and last-resort system entry

## End-to-end Link Logic

### Egress

Base path:

`NAS -> OpenWrt / OMR -> choose real path from control-plane decision -> connect directly to the selected data path -> external target`

Two main classes:

- Aggregation channel: large files, long-lived connections, high-throughput sync, sustained pushing
- Distribution channel: multi-task, multi-connection, medium or small flows, scattered workloads

Typical paths:

- Aggregation: `NAS -> OMR -> primary aggregation VPS -> target`
- Distribution: `NAS -> OMR -> task-pool VPS -> target`

### Ingress

Base path:

`external client -> query control plane for current ingress -> get real ingress -> connect directly to that ingress -> OMR / OpenWrt -> NAT -> NAS`

The key point is that the control plane only tells clients where to connect now. It does not stay in the traffic path.

## Control-plane Design

The control plane is the brain of the system. Its six core duties are:

1. Manage nodes
2. Receive heartbeats
3. Judge health
4. Select egress paths
5. Publish ingress points
6. Perform failover and manual override when needed

### Control-plane Modules

- `Control API`: unified external API surface
- `Node Registry`: node identity, role, capability, region, and label management
- `Heartbeat Hub`: collects CPU, memory, RTT, packet loss, bandwidth, tunnel status, and ingress capability status
- `State Store`: persists node metadata, runtime state, path decisions, ingress publications, service mappings, and events
- `Policy Engine`: converts business rules into constraints and decision inputs
- `Path Selector`: split into `Egress Selector`, `Ingress Selector`, and `Failover Selector`
- `Ingress Publisher`: publishes current ingress information to clients
- `Event / Alert`: event recording, alerting, frontend push, and audit support

### Core APIs

Node management:

- `POST /v1/nodes/register`
- `POST /v1/nodes/heartbeat`
- `GET /v1/nodes`
- `GET /v1/nodes/{node_id}`

Egress decision:

- `POST /v1/resolve/egress`

Ingress lookup:

- `GET /v1/ingress/{service_name}`

Administrative operations:

- `POST /v1/admin/node/disable`
- `POST /v1/admin/node/enable`
- `POST /v1/admin/failover`
- `POST /v1/admin/policy/reload`

## Data-plane Design

The data plane executes what the control plane decides. Main modules include:

- `OMR Executor`
- `Egress Router`
- `Ingress Router`
- `NAT Manager`
- `QoS / Rate Limiter`
- `Aggregation Connector`
- `Task Pool Connector`

Key responsibilities:

- Send egress traffic to the correct path according to policy
- Land ingress traffic correctly on OMR / NAS
- Manage DNAT, SNAT, MASQUERADE, and service mapping in one place
- Enforce total rate limits, class-based limits, and priority scheduling

## Management-plane Design

The management plane is the safety net. Main modules include:

- `Config Distributor`
- `WG Management Tunnel`
- `Remote Admin Gateway`
- `Log Collector`
- `Alerting / Event Bus`

Its value is straightforward: even if the primary path or automation fails, there is still an independent way to access and repair the system.

## Frontend Console

The frontend is not a generic admin dashboard. It is the operating console of the system. Suggested pages:

- `Dashboard`: control-plane health, node counts, primary and standby aggregation, egress and ingress summaries, recent events
- `Topology`: control plane, OMR, primary aggregation, standby aggregation, task pool, NAS, and current path relations
- `Nodes`: health, bandwidth, RTT, packet loss, CPU / memory, current role, decision participation, and manual actions
- `Egress`: current route per traffic class, candidate scores, decision reasoning, and manual override
- `Ingress / Services`: service name, primary ingress, standby ingress, mapping target, version, switch count, and freeze / switch actions
- `Policy`: rules, match conditions, behavior, and a test tool
- `Events / Alerts`: `node_down`, `path_changed`, `ingress_rotated`, `manual_override`
- `Audit / Ops`: who changed what, which node / ingress / policy changed, and before-vs-after diffs

## Key Data Models

The most important objects in the system are:

- Node: identity, role, capability, and state for a VPS or OMR node
- Heartbeat: current runtime status of a node
- Path Decision: current primary choice, standby choice, and TTL for egress
- Ingress Publication: current primary ingress, standby ingress, version, and TTL for a service
- Service Mapping: how a public service maps to an internal NAS service
- Event: a recorded state change, switch, alert, or manual operation

## Recommended Repository Layout

Suggested target structure:

```text
vpsaggregation/
  control-plane/
  data-plane/
  management-plane/
  shared/
  frontend/
  docs/
```

Suggested finer-grained structure:

```text
control-plane/
  api/
  registry/
  heartbeat/
  selector/
  publisher/
  policy/
  events/

data-plane/
  omr-executor/
  egress-router/
  ingress-router/
  nat-manager/
  qos-manager/
  connectors/

management-plane/
  config-distributor/
  wg-manager/
  log-collector/
  alerting/

frontend/
  dashboard/
  topology/
  nodes/
  egress/
  ingress/
  policy/
  events/
  audit/

shared/
  schemas/
  enums/
  types/
  utils/
```

### Current Mapping in This Repository

The repository has moved beyond the original link-control prototype into a runnable single-controller implementation:

- `control-plane/`: FastAPI APIs, Alembic schema, node/resource/storage/transfer services, and Provider/Consumer data-plane helpers.
- `agent/`: persistent standard-library-only node Agent.
- `frontend/`: node, access, resource-pool, storage, and transfer console.
- `deploy/`: reverse-proxy, Agent systemd, Headscale, relay, gateway, and evidence assets; the current four-node Headscale canary is documented separately from undeployed templates.
- `ARCHITECTURE.md` / `ROADMAP.zh-CN.md`: current implementation boundaries and acceptance plan.

## Current Delivery Stage

The code has surpassed the original Phase/MVP draft. Node identity and resource pools, storage connectors, size-aware transfers, leases/checkpoints, Provider fallback, and the redesigned console are code-complete. The active work is P5: deploy these capabilities on real devices and validate the private network, real NAS/S3 systems, cross-region transfer, recovery, and release gates. Until that acceptance is complete, local loops and deployment templates must not be described as a production deployment.

## Getting Started

The recommended way to run the development services is the repository helper:

```bash
cp .env.example .env
# Edit .env: set the production database, admin key, enrollment key, and secrets.
scripts/vpsagg setup
VPSAGG_MIGRATION_DATABASE_URL='postgresql+asyncpg://user:pass@host/database' scripts/vpsagg migrate
scripts/vpsagg start
scripts/vpsagg status
curl -fsS http://127.0.0.1:34011/ready
```

Default ports:

- Frontend Vite: `34010`
- Backend API: `34011`

Useful commands:

```bash
scripts/vpsagg stop
scripts/vpsagg restart
scripts/vpsagg logs
scripts/vpsagg test
scripts/check all
```

`scripts/vpsagg test` and `scripts/check` set `VPSAGG_DISABLE_ENV_FILES=1`
and use a process-local test signing key, so they never load deployment values
from the repository or control-plane `.env` files. Tests may still use explicit
environment variables. PostgreSQL-only tests require an explicit disposable
`VPSAGG_TEST_DATABASE_URL` whose database name contains `test`.

The helper stores runtime PID files in `.run/` and logs in `logs/`. These are local runtime artifacts and should not be committed.

### Nginx / Reverse Proxy Deployment

The repository includes three Nginx templates:

- `deploy/nginx/vpsaggregation.conf`: production setup serving `frontend/dist` and proxying `/api/`, `/health`, and `/install-node.sh` to the backend.
- `deploy/nginx/vpsaggregation-subpath.conf`: sub-path setup such as `https://example.com/vpsagg/`.
- `deploy/nginx/vpsaggregation-dev.conf`: development setup proxying the UI to Vite and API calls to the backend.

Production example:

```bash
cd frontend
npm run build
sudo cp deploy/nginx/vpsaggregation.conf /etc/nginx/conf.d/vpsaggregation.conf
sudo nginx -t && sudo systemctl reload nginx
```

The production file is an HTTP-context `conf.d` backend fragment, not a public TLS
configuration. Put it behind a controlled TLS-terminating LB, or copy it into a
separately reviewed `listen 443 ssl` server block; allow only the LB/private
security group to reach this listener. If the LB forwards a client address,
configure `set_real_ip_from` and `real_ip_header` for its explicit CIDR in the
main Nginx configuration. Never trust `X-Forwarded-*` supplied by arbitrary
Internet clients. The template separately rate-limits normal API calls,
`/api/agent/v1/`, and the installer, and caps control-plane request bodies at
`2m`; it does not proxy file contents.

For sub-path deployment, build the frontend with a matching base and API URL:

```bash
cd frontend
VITE_BASE=/vpsagg/ VITE_API_BASE_URL=/vpsagg/api npm run build
```

Recommended backend settings behind Nginx:

- `CP_API_PROXY_HEADERS=true`
- `CP_API_FORWARDED_ALLOW_IPS=127.0.0.1`
- `CP_API_ROOT_PATH=`; set to `/vpsagg` only when the backend must be aware of the sub-path.

The Vite dev server no longer hard-codes one domain. Set `VITE_ALLOWED_HOSTS=example.com,dev.example.com` if host restrictions are needed. Frontend builds read both the repository root `.env` and `frontend/.env`, with `frontend/.env` taking precedence.

### Administrator OIDC Browser Login

When `CP_OIDC_ENABLED=true`, register an IdP redirect URI that exactly matches
`CP_OIDC_REDIRECT_URI`. Use `https://control.example.com/login/oidc/callback` for
a root deployment, or a path such as
`https://control.example.com/vpsagg/login/oidc/callback` for a sub-path build. Do
not point new deployments at `/api/auth/oidc/callback`; that GET endpoint remains
only for legacy-client migration and returns `Deprecation: true`. It now also
requires the binding cookie issued at authorization start; cookie-less callers
must migrate to the SPA POST flow.

The browser flow uses Authorization Code, PKCE, nonce, and single-use state. At
authorization start the control plane also sets a `Secure`, `HttpOnly`,
`SameSite=Lax` `__Host-` cookie. The SPA exchanges the code through POST after
the server binds that cookie to state, and the cookie is cleared after success,
failure, or an IdP cancellation. This blocks login CSRF/session swapping. OIDC
therefore requires HTTPS, and the frontend and API should use a same-origin
reverse proxy (or at least a credential-enabled same-site deployment). Each
administrator must already have an `external_subject` exactly matching the IdP
`sub`; an OIDC login never auto-provisions a privileged account.

### Manual Frontend Start

```bash
cd frontend
npm install
npm run dev
```

### Manual Backend Start

```bash
cd control-plane
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export VPSAGG_MIGRATION_DATABASE_URL='postgresql+asyncpg://user:pass@host/database'
alembic upgrade head
python main.py
```

Run the `alembic upgrade head` command above directly only for an empty database or one already managed by Alembic. For an existing prototype database, first take a PostgreSQL backup, then run `python scripts/check_schema.py` with the same explicit URL. Use the recognized schema state to choose the stamp point described in the [migration guide](./control-plane/alembic/README.md), and only then upgrade to `head`. Never apply the baseline upgrade or a stamp blindly to an unknown schema.

## Configuration

Copy `.env.example` to `.env` and adjust for your environment:

- `CP_DB_URL`
- `CP_ENVIRONMENT`: defaults to `production`; only explicit development/test environments retain empty-key compatibility.
- `CP_DB_AUTO_CREATE_SCHEMA`: local prototype compatibility only. Production must keep it false and run Alembic before startup.
- `CP_REDIS_URL`
- `CP_REDIS_PASSWORD`
- `CP_API_SECRET_KEY`: compatibility root for legacy JWT, Refresh, TOTP, and recovery-code material. Keep it stable during rotation. New deployments should configure independent `CP_API_JWT_SIGNING_KEYS`, `CP_API_REFRESH_HMAC_KEYS`, `CP_API_MFA_ENCRYPTION_KEYS`, and `CP_API_RECOVERY_HMAC_KEYS` rings with their own active key IDs; the legacy key remains read-only compatibility material.
- `CP_API_ACCESS_TOKEN_MINUTES` / `CP_API_REFRESH_TOKEN_DAYS` / `CP_API_SESSION_IDLE_DAYS`: browsers receive a 15-minute HttpOnly access cookie backed by a database device session with a default seven-day idle deadline and a 30-day absolute deadline. Refresh updates activity but never slides the absolute expiry.
- `CP_API_REFRESH_REPLAY_WINDOW_SECONDS`: every refresh rotates; the immediately previous generation has a 30-second concurrency grace period, and replay after that window revokes the device session.
- `CP_API_SESSION_ACTIVE_LIMIT` / `CP_API_SESSION_ISSUANCE_LIMIT` / `CP_API_SESSION_ISSUANCE_WINDOW_HOURS`: default to 10 active device sessions and 30 issuances per 24 hours, enforced atomically across replicas by locking the account row.
- `CP_API_LOGIN_RATE_LIMIT_REDIS_ENABLED`: set true in production. A Redis Lua budget is shared across API replicas and login fails closed if the shared store is unavailable.
- `CP_API_PASSWORD_ARGON2_*` / `CP_API_PASSWORD_HASH_CONCURRENCY`: new passwords use Argon2id; a valid legacy scrypt login transparently rehashes the password. Benchmark memory cost on the smallest control-plane VPS and keep hashing concurrency bounded.
- `CP_API_WEBAUTHN_RP_ID` / `CP_API_WEBAUTHN_ORIGINS`: bind WebAuthn to the exact HTTPS management origin. This deployment uses `vps.fogidc.com` / `https://vps.fogidc.com`, not the Headscale node endpoint `n.fogmaly.top`. Keep phishing-resistant step-up enforcement off until the Owner has enrolled and tested both a daily and an offline backup key.
- `CP_API_API_KEYS`: comma-separated administrator API keys. One is required as the one-time browser bootstrap credential; the keys remain available for automation afterward.
- `CP_API_NODE_API_KEYS`: legacy registration and explicitly node-scoped Provider keys. Production defaults to `CP_API_LEGACY_NODE_REGISTRATION_ENABLED=false`; new devices must use a ten-minute, one-use ticket issued by the console.
- `CP_NODE_CREDENTIAL_HMAC_KEY` / `CP_NODE_CREDENTIAL_ACTIVE_VERSION`: independent key and rotation version for node-token lookup/signing. The database stores only a keyed digest (and encrypted legacy material during migration); a node token is returned only at registration or reset. Keep the HMAC key stable and back it up separately. Resetting a provider token also requires updating that Provider's local secret before transfer signing resumes.
- `CP_AGENT_API_CLIENTS`: production digest-only Agent credential registry. Each entry binds `credential_id`, stable `agent_id`, `owner`, `audience`, `scopes`, status, and optional expiry. `CP_AGENT_API_KEYS` is a local compatibility bridge and is rejected by production startup when the Agent API is enabled.
- `CP_AGENT_API_REQUESTS_PER_MINUTE` / `CP_AGENT_API_INTENTS_PER_HOUR`: in-process per-credential budgets for legacy v1; add a shared gateway limiter with multiple workers. v2 uses its separate `CP_AGENT_API_V2_*` database-atomic shared budgets.
- `CP_AGENT_API_V2_*`: preferred workload API configuration: short-lived RS256/ES256 JWTs, public JWKS, a verified mTLS certificate fingerprint injected only by an exact trusted proxy CIDR, trust-domain/resource allowlists, database-atomic request/intent budgets, and hash-only revocable jtis. The gateway must strip any client-supplied fingerprint header before injecting its verified value.
- `CP_ENTERPRISE_ACCESS_*`: SCIM bearer digest, authoritative posture issuer/HMAC registry, Connector grant signing key, and Connector bearer digests. Grants live for at most 60 seconds and are single-use.
- `CP_REMOTE_EXEC_ENABLED`: defaults to false. Remote root-command routes only exist when explicitly enabled.
- `CP_API_PORT`
- `CP_API_HOST`
- `CP_OVERLAY_PROVIDER` / `CP_OVERLAY_HEADSCALE_URL` / `CP_OVERLAY_HEADSCALE_API_KEY`: optional Headscale management adapter. It defaults to `disabled`; setting it does not deploy Headscale or join nodes.
- `CP_TRANSFER_PLAN_TTL_SECONDS`: download-plan TTL, default 300 seconds.
- `CP_TRANSFER_TOKEN_TTL_SECONDS`: short-lived Provider data-plane token TTL; hard-capped at 60 seconds to bound revocation propagation.
- `CP_TRANSFER_DIRECT_MAX_BYTES` / `CP_TRANSFER_MULTI_SOURCE_MIN_BYTES`: default complete-direct and multi-source Range thresholds, 8 MiB / 64 MiB.
- `CP_TRANSFER_MIN_CHUNK_BYTES` / `CP_TRANSFER_MAX_CHUNK_BYTES` / `CP_TRANSFER_TARGET_CHUNK_COUNT`: chunk-size bounds and target count.
- `CP_TRANSFER_MAX_PROVIDERS` / `CP_TRANSFER_MAX_PARALLELISM`: per-plan Provider and concurrency limits.
- `CP_TRANSFER_RATE_POLICY_ENABLED`: enables evidence-based link scheduling by default. A request's `max_parallelism` is only an upper bound; relay and unknown links start at one stream, while direct/LAN paths are promoted only with fresh healthy telemetry and repeated successful samples.
- `CP_TRANSFER_LINK_HISTORY_DAYS` / `CP_TRANSFER_LINK_HISTORY_REPORT_LIMIT` / `CP_TRANSFER_LINK_OBSERVATION_MAX_AGE_SECONDS`: terminal-history window, bounded report count, and maximum age for point-in-time link telemetry (defaults: 30 days, 500 reports, and 900 seconds).
- `CP_TRANSFER_LINK_BANDWIDTH_HEADROOM_RATIO` / `CP_TRANSFER_LINK_FAILURE_RATE_THRESHOLD` / `CP_TRANSFER_LINK_MIN_PARALLEL_SAMPLES`: effective-rate headroom, circuit threshold, and sample count needed for a concurrency promotion (defaults: 0.85, 0.25, and 2). The rate budget is a scheduling envelope, not shaping, reserved capacity, or a QoS guarantee.
- `CP_TRANSFER_LINK_TRANSPORT_HALF_OPEN_SECONDS`: wait before entering single-stream-only HTTPS half-open probing after the HTTPS transport circuit opens; default 900 seconds, allowed range 60–86400. A newer failure restarts the timer, while successful evidence remains single-stream until the history closes the circuit. There is not yet a database lease across control-plane replicas, so production should either keep plan creation on one replica or accept simultaneous single-stream probes from separate replicas.
- `CP_TRANSFER_PRIMARY_PROVIDER_IDS` / `CP_TRANSFER_FALLBACK_PROVIDER_IDS`: optional comma-separated, order-preserving Provider scheduling lists. An ID in the primary list may own initial chunks only after the existing identity, inventory, and data-plane hard gates pass and at least 32 MiB of successful goodput on one observed transport is fresh within 15 minutes. IDs in the fallback list are written only to `alternate_provider_ids`; they are not promoted merely because no primary qualifies. An ID present in both lists makes planning fail closed, preventing an emergency sender from being promoted by configuration error. The Consumer enforces each persisted Provider cap across transports, so simultaneous primary failures cannot transfer the primary's concurrency to one fallback.
- `CP_TRANSFER_REQUIRE_CONFIGURED_PRIMARY`: defaults to `false`, preserving legacy multi-Provider planning when the lists are not enabled. When set to `true`, an ordinary large request remains `pending` if no configured primary has qualifying evidence; a fallback never becomes the sole primary. Bootstrap evidence requires an explicit `link_canary=true` in `constraints_json` plus a region or resource-pool constraint that resolves the hard-gated set to one Provider. A canary must explicitly request no more than 32 MiB and set `max_parallelism` to 1. It bypasses only the prior-goodput requirement: the fresh Consumer probe must be successful with less than 2% loss, while bound identities, healthy verified Provider data plane, and current inventory remain mandatory. High RTT, jitter, or prior transport failures keep this bounded remeasurement single-stream but do not block it.
- `CP_TRANSFER_LEASE_SECONDS` / `CP_TRANSFER_CHUNK_MAX_ATTEMPTS` / `CP_TRANSFER_PLAN_MAX_ATTEMPTS`: lease and retry budgets.
- `CP_TRANSFER_PROVIDER_COOLDOWN_BASE_SECONDS` / `CP_TRANSFER_PROVIDER_COOLDOWN_MAX_SECONDS`: base/max cooldown after provider failures.
- `CP_TRANSFER_PROVIDER_COOLDOWN_EXPONENT_CAP`: exponential backoff cap for repeated failures.
- `CP_TRANSFER_PROVIDER_REPUTATION_INITIAL_SCORE`, `CP_TRANSFER_PROVIDER_REPUTATION_SUCCESS_BOOST`, `CP_TRANSFER_PROVIDER_REPUTATION_FAILURE_PENALTY`: provider initial reputation, success boost, and failure penalty.
- `CP_TRANSFER_PROVIDER_GLOBAL_REPUTATION_WEIGHT`: share of the provider-level global profile in the blended reputation score, default 0.50.
- `CP_TRANSFER_PROVIDER_REPUTATION_RECOVERY_WINDOW_SECONDS`: window for low reputation to recover toward the initial score, default 86400 seconds.
- `CP_TRANSFER_WEIGHT_HEALTH_SCORE`, `CP_TRANSFER_WEIGHT_FREE_BANDWIDTH`, `CP_TRANSFER_WEIGHT_LATENCY`, `CP_TRANSFER_WEIGHT_LOAD`, `CP_TRANSFER_WEIGHT_REPUTATION`, `CP_TRANSFER_WEIGHT_MANUAL_PRIORITY`: file-provider scheduling score weights.
- `CP_HEALTH_REDIS_REQUIRED`: make Redis a required readiness dependency; the database is always required.
- `CP_BACKGROUND_ENABLED`: enable node-timeout, remote-task timeout, and cleanup workers. Remote tasks close after their own execution timeout plus a 30-second result grace period. In-process workers disable themselves when `CP_API_WORKERS>1` until a distributed lease is implemented.
- `CP_STORAGE_CREDENTIAL_KEY`: independent Fernet key for connector secrets; required before storing credentials in production.

### External Agent credentials

New production integrations should use Agent API v2. The workload issuer signs a token valid for at most five minutes with a unique `jti`, `scope`, `trust_domain`, and `cnf.x5t#S256`. `CP_AGENT_API_V2_WORKLOADS` maps its subject to allowed certificate fingerprints, scopes, and per-resource allowlists. The Skill defaults to v2 and requires `VPSAGG_AGENT_V2_TOKEN`, `VPSAGG_AGENT_V2_CERT_FILE`, and `VPSAGG_AGENT_V2_KEY_FILE`; a CA bundle and a locally checked `VPSAGG_AGENT_V2_CERT_SHA256` pin are optional. The client establishes real mTLS and never sends the internal fingerprint header. A trusted gateway must remove any external copy of that header and inject SHA-256 derived from the verified leaf certificate; [`deploy/haproxy/agent-api-v2.cfg`](./deploy/haproxy/agent-api-v2.cfg) is the dedicated-entry template. A v2 failure never falls back to v1. Revoking a jti also requires recent MFA step-up and an independent approval; the workload table stores only the jti SHA-256 and the approval table stores only a keyed-HMAC pseudonym.

The digest-only key procedure below is for explicit `--api-version v1` compatibility:

Do not store a plaintext external-Agent key in the server configuration. This offline command generates a high-entropy key, a 90-day expiry, and a complete digest-only registry entry. Put the first line only in the caller's secret manager and the second line in server-side `CP_AGENT_API_CLIENTS`; do not commit or paste either output into tickets or chat.

```bash
python3 - <<'PY'
from datetime import datetime, timedelta, timezone
import hashlib
import json
import secrets

key = "vpsa." + secrets.token_urlsafe(32)
entry = {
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
print("VPSAGG_AGENT_API_KEY=" + key)
print("CP_AGENT_API_CLIENTS=" + json.dumps([entry], separators=(",", ":")))
PY
```

Remove `diagnosis:propose` and `intent:propose` for a read-only caller. For v1, set `CP_AGENT_API_ENABLED=true`, pass `--api-version v1`, and use `VPSAGG_AGENT_API_KEY`. During rotation, keep the same `agent_id`, add a new `credential_id` and key, validate during a short overlap, then set the old entry's `status` to `revoked`; operations created before rotation remain visible to that stable Agent identity.

## Console Initialization And Login

After upgrading the database to Alembic `20260723_0046`, the first console visit opens the initialization screen. Create the sole Owner with a username, a password of at least 12 characters, and one configured `CP_API_API_KEYS` value as the bootstrap credential. The server stores an Argon2id password hash and transparently upgrades a valid legacy scrypt hash. Device sessions expire after seven idle days by default and never exceed the 30-day absolute limit; refresh rotation restores the 15-minute access cookie.

Initialization can succeed only once. This deployment retains `fogmaly` as the sole highest-privilege Owner and exposes no second-administrator creation UI. Later console visits validate the server-side HttpOnly session cookie and redirect to the standalone login screen when the session is missing, idle/absolutely expired, or explicitly logged out. Browser JavaScript cannot read the administrator bearer and does not persist it in Web Storage. Administrator API keys remain available for automation and recovery; they are not the normal browser password. Node enrollment keys cannot log in to the console.

Authentication includes status/initialization, two-phase password + TOTP/recovery/WebAuthn login, rotating refresh, session inventory/revocation, and WebAuthn registration/step-up endpoints under `/api/auth`.

## Storage Boundaries

`CP_STORAGE_BACKEND`, endpoint, bucket, and replica settings describe Storage-page status; they do not create a connector automatically. The administrator registry supports `webdav`, `s3`, and read-only `http` metadata, encrypted credentials, and connectivity/capacity probes. The management API never proxies bodies. A separate executor supports streaming WebDAV/S3 PUT and GET, Range resume, exact-length checks, atomic output, and SHA-256 verification; HTTP connectors remain probe-only.

Production probes require an `https` endpoint with certificate verification enabled. Before opening a connection, the probe resolves the logical hostname once, rejects the complete answer set if any address is unauthorized, and connects to one validated IP while retaining the logical HTTP `Host` and TLS SNI. Globally routable addresses are allowed by default. A non-global address requires both an exact `egress_allow_hostnames` entry and a matching `egress_allow_cidrs` entry; hostname wildcards are not accepted. Loopback, link-local, multicast, unspecified, IPv4-mapped variants of blocked IPv4 addresses, and cloud metadata destinations remain denied even when an allowlist is broad.

Before storing a password, bearer token, or S3 key in production, generate an independent Fernet key and keep it stable in secret storage:

```bash
cd control-plane
.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

Set the result as `CP_STORAGE_CREDENTIAL_KEY`; do not reuse `CP_API_SECRET_KEY`. Administrator endpoints accept either an automation `X-API-Key`, an explicit compatibility Bearer, or the browser HttpOnly session. Connector responses expose only `has_credentials`. Relevant endpoints are:

- `POST/GET /api/storage/connectors/`
- `GET/PATCH/DELETE /api/storage/connectors/{connector_id}`
- `POST /api/storage/connectors/{connector_id}/test`

Real body acceptance requires an explicit evidence mode. The following command PUTs a payload, resumes a ranged GET from a seeded partial file, verifies length and SHA-256, then requires DELETE permission and a missing-object read-back. `--real` requires verified HTTPS and the real network stack/system resolver; it rejects loopback, placeholder hosts, injected transports/resolvers, and `--keep-object`. Emitted JSON excludes credentials, endpoint URLs, and object keys:

```bash
cd control-plane
.venv/bin/python scripts/verify_storage_connector_data.py \
  --connector-id storage_xxxxxxxxxxxxxxxx \
  --real
```

Use `--local` only for an isolated non-production acceptance run. Both modes retain DNS pinning, full answer-set validation, redirect rejection, and SSRF controls. The executor's existence does not claim that a real NAS or S3 service is already connected, and connectors are not yet injected into normal transfer plans.

## Persistent Node Agent

New deployments should use the persistent Agent under `agent/`. It depends only on the Python 3.9+ standard library, exchanges an enrollment key for a per-node `X-Node-Token`, then sends heartbeats and normalized capabilities with that token. It can observe `tailscale status --json`, but does not install Tailscale, join a tailnet, or change firewall rules.

```bash
sudo ./agent/install.sh \
  --endpoint 'https://control.example.com/api' \
  --enrollment-key '<one CP_API_NODE_API_KEYS enrollment key>' \
  --node-id 'uk-edge-01' \
  --node-name 'UK Edge 01' \
  --region GB \
  --roles worker,egress \
  --capabilities http_range,chunked_transfer

systemctl status vpsaggregation-agent.service
/usr/local/lib/vpsaggregation-agent/vpsagg_agent.py \
  --config /etc/vpsaggregation-agent/config.json \
  --print-inventory
```

Configuration is stored in `/etc/vpsaggregation-agent/config.json`; enrollment state and the node token are stored with mode `0600` in `/var/lib/vpsaggregation-agent/state.json`. New nodes remain `draft` until an administrator approves them. Pass `--token '<per-node-token>'` instead of `--enrollment-key` for an existing node. `sudo ./agent/install.sh --uninstall` removes the service and binaries but preserves config/state for operator review.

`GET /install-node.sh` remains as a compatibility timer-based installer. It is not the persistent `vpsaggregation-agent.service`; do not mix the two local state layouts on a new deployment. The Access page only accepts the node enrollment key; administrator actions use the authenticated browser session. Before any Linux `tailscale up`, the installer disables proxy variables and reads the local `status --json` and `debug prefs`. An authenticated identity whose `ControlURL` differs from the requested Headscale controller, or an ambiguous local state, fails closed before a one-use PAK is consumed or network preferences are changed; the same normalized controller remains eligible for idempotent install and protected recovery. Existing-node managed enrollment defaults to `--accept-dns=false` so the server resolver is preserved. An Owner must pass `--accept-dns` explicitly to opt into managed Overlay DNS. Bounded observations use temporary mode-`0600` files and are never written to normal output.

One-time device bootstrap uses two-phase credential delivery. After Headscale
returns a PAK, the controller commits claim-bound `fernet:v1` envelopes for the
PAK and identity-binding token in `delivery_pending` before constructing the
HTTP response. A lost response can therefore be replayed by the same
high-entropy claim without creating another PAK. The installer explicitly ACKs
a complete response, but the enrollment is complete only after authoritative
Provider read-back and identity binding. An expired, unbound delivery is
verified-revoked together with any node that consumed its PAK; while the
original claim/approval lifetime remains valid, the ticket returns to
`approved` for a safe new attempt. Plaintext claims, derived Fernet keys,
plaintext PAKs, and plaintext binding tokens are never persisted or emitted to
audit evidence.

## Provider and Consumer Data Plane

Run these commands from `control-plane/` after installing `.venv` dependencies.

All secrets in the commands are placeholders. For a production service, inject `VPSAGG_NODE_TOKEN` / `VPSAGG_NODE_API_KEY` from a mode-`0600` systemd `EnvironmentFile` or a secret manager instead of putting real values in the repository, normal logs, or shell history. The matching CLI options read those environment variables when omitted.

A production Provider should use its node ID and per-node token to verify short-lived HMAC plan tokens. The server now refuses to start without authentication unless it is explicitly bound to loopback with `--allow-unauthenticated-loopback`. Static `--token` bearer auth remains for isolated tests only; never place an administrator key on a Provider.

```bash
cd control-plane
.venv/bin/python -m app.agent.provider_server \
  --root /srv/vpsagg/shared \
  --host "$(tailscale ip -4 | head -n 1)" \
  --port 18080 \
  --node-id provider-uk-01 \
  --node-token '<provider X-Node-Token>' \
  --expected-self-peer-id '<Headscale Self.ID from tailscale status>'
```

The Provider scans its root at startup and serves files by SHA-256. A cleartext HTTP listener may bind only to loopback or a literal Overlay IP; a public endpoint must use a TLS reverse proxy in front of the loopback Provider. Register its manifests and inventory with the controller:

```bash
.venv/bin/python -m app.agent.provider_sync \
  --root /srv/vpsagg/shared \
  --control-url https://control.example.com/api \
  --provider-id provider-uk-01 \
  --endpoint-base http://100.64.0.10:18080 \
  --node-token '<provider X-Node-Token>' \
  --max-bandwidth-mbps 500 \
  --pretty
```

The production installer runs the standard-library bundle as the isolated, no-login `vpsaggregation-data` user. The Provider root is read-only in the systemd sandbox; only state and download roots are writable. Installation does not succeed until the Consumer has authenticated to the control plane with its node token. Compute/storage nodes continuously refresh manifests and inventory and withdraw removed files; controller/relay/site-gateway nodes run only the Consumer. Credential-bearing control requests disable proxies and redirects and reject cleartext remote HTTP. `X-API-Key` remains only as a compatibility CLI path. The default `overlay` mode binds a literal Overlay address and protects the HTTP hop with WireGuard. The new, default-off `token_tls_gateway` mode is loopback-only and supports Provider-terminated TLS through two reverse-tunnel relays; it still requires a dynamic node token, an explicitly managed tailscaled socket, and a Provider peer read-back before every request. That alternative currently consists of code and deployment templates only: it has not been deployed or accepted with a new real 1 GiB run. See the [Chinese GB-primary iteration plan](./GB_PRIMARY_LINK_ITERATION_20260726.zh-CN.md), [historical HK-link baseline](./TRANSFER_LINK_ITERATION_20260726.zh-CN.md), and [reverse-tunnel deployment plan](./deploy/data-path/README.zh-CN.md).

`provider_server` itself serves HTTP only. Put it behind a TLS reverse proxy when the endpoint crosses the public Internet; a private HTTP endpoint is appropriate only inside an accepted encrypted private network.

`/agent/health` returns only minimal liveness and no file count. `/agent/manifest` and file `HEAD/GET` require authentication. Dynamic transfer tokens authorize one content object; management access to the manifest uses the Provider credential and must still remain behind an accepted private network or TLS reverse-proxy ACL.

When synchronizing a remote `/agent/manifest`, use a separate `--manifest-token` (or `VPSAGG_PROVIDER_MANIFEST_TOKEN`) rather than an administrator credential. That request also disables proxies and redirects and caps the response at 16 MiB.

Run the Consumer worker with its own node token. `--worker-id` must remain stable across service restarts, and `--output-dir` must refer to the same persistent directory:

```bash
cd control-plane
.venv/bin/python -m app.agent.consumer_worker \
  --control-url https://control.example.com \
  --consumer-id consumer-uk-01 \
  --node-token '<consumer X-Node-Token>' \
  --worker-id 'consumer-uk-01:primary' \
  --output-dir /var/lib/vpsaggregation/downloads \
  --lease-seconds 60 \
  --interval 5 \
  --pretty
```

With the same stable worker ID, a restarted worker immediately sees and renews its own still-running lease without incrementing the attempt count. A different worker ID must wait for lease expiry. The worker renews leases and Provider tokens and probes for pause/cancel every 0.5–2 seconds. Pause preserves the `.part` file and atomic checkpoint; after a control-plane resume, only missing chunks are fetched. Cancel stops new chunk work but does not automatically delete local temporary files.

Current integrity and compatibility boundaries:

- A complete file of `<= 8 MiB` uses a single Provider plain GET. Larger files and partial ranges use strict HTTP Range; multi-source plans download chunks concurrently.
- Range responses must be `206` with an exact `Content-Range` and `Content-Length`, and must not be content-encoded. Each chunk tries its primary Provider and then selected alternates.
- During the same read used for the whole-file SHA-256, the standard Provider publishes adaptive `4–32 MiB` chunk hashes (up to 4096 chunks). Plans prefer those boundaries, so a recovered checkpoint is reread and hash-verified before a chunk is skipped. Old manifests without chunk hashes can still complete a whole-file transfer under the final SHA-256, but their checkpoint chunks are fetched again instead of being trusted by length.
- A Provider reopens every catalog entry with `O_NOFOLLOW` and verifies device/inode/size/ctime before sending it. A file replaced by a symlink or another inode after inventory refresh is rejected. Consumer `.part` and checkpoint files also reject symlinks and use plan-isolated staging names.
- HMAC tokens bind provider, consumer, content hash, plan ID, and expiry. The Provider also requires matching plan/consumer scope headers. This fallback is chunk fallback among selected Providers; it does not mean a relay data plane is deployed.
- A complete assembled file is always checked against its SHA-256. A partial range reaches `chunk_hashes` verification only when every planned chunk has a hash; if any chunk hash is absent, verification is only `length_only`. A whole-file hash cannot verify a partial range.
- Current chunked plans use `.part` plus an atomic checkpoint, and hashed completed chunks are revalidated on recovery. A compatibility legacy `whole_file` plan uses a plain GET and has no chunk-level checkpoint, so interruption restarts it from byte zero.

## Current Next Steps

P5 deployment and staged acceptance is now the priority:

The production process now reports release `20260729.0048.14` with schema `20260727_0048 (head)`. Database, Redis, and Headscale control checks are up, and the reconciliation workers are running. External security-audit delivery is disabled in the current deployment, so readiness does not include a SIEM/WORM check. `fogmaly` is the sole Owner, TOTP is present, all six legacy device sessions were backfilled without changing password or Refresh digests, four independent v2 key rings now serve JWT, Refresh, TOTP, and recovery codes, and WebAuthn is bound exactly to `https://vps.fogidc.com`. The password remains legacy scrypt until the next valid login transparently upgrades it to Argon2id. No security key is enrolled yet, so phishing-resistant enforcement remains off. The backup and same-data PostgreSQL restore/migration rehearsal performed for the 0046 account-security release passed; see the [0046 production evidence](./control-plane/AUTH_HARDENING_RELEASE_20260724.zh-CN.md).

Formal device tickets, network enrollments, managed network identities, and five-minute fresh data-plane status remain zero. The persisted `n.fogmaly.top` domain remains a draft even though DNS/TLS/Headscale read-back is healthy. The Owner should next enroll and test a daily and an offline backup security key, enable WebAuthn enforcement for high-risk actions, and then issue the first device ticket from the console.

The 0043 data-plane gate has a strict control-plane rollout boundary: drain and
stop every 0042 API process, run `alembic upgrade 20260722_0043`, verify schema
and readiness, start only 0043 API processes, and only then roll Agents. 0042
and 0043 control planes must not overlap. The compatibility cutoff applies only
to the Agent rollout; migration first withdraws legacy available inventory and
the current runtime must redeclare it with a complete generation.

- Have the sole owner approve and enroll the first formal Linux VPS, then verify ticket -> claim -> identity bind -> delivery ACK -> connected and revoke propagation.
- Enroll a second VPS and validate real WireGuard payload transfer, strict Range, checkpoint resume, SHA-256, and direct/DERP path switching before deploying the six self-hosted relay targets.
- Validate credentials, capacity, and error behavior against a real NAS WebDAV endpoint and a real S3-compatible backend. Code completion does not mean those systems are already connected.
- Validate large-file transfer, Provider fallback, worker restart recovery, and final hash across at least two real Providers and one Consumer, including cross-region paths.
- Complete backup/migration gates, alerts, Agent upgrade/rollback, and desktop/mobile acceptance.

Long-term compute scheduling, shared code, a real relay/NAT fallback data plane, multi-controller operation, and advanced storage remain roadmap work.
