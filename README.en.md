# FogLink

[中文](./README.zh-CN.md) | [English](./README.en.md)

FogLink is a bidirectional link discovery, path scheduling, ingress publishing, and transport execution system for NAS + OpenWrt/OMR + multi-VPS deployments.

More precisely, it is neither a generic proxy nor a simple relay. It is a three-plane system composed of a control plane, a data plane, and a management plane:

- The control plane discovers nodes, makes decisions, schedules paths, and publishes ingress
- The data plane carries the actual upload and download traffic
- The management plane provides fallback access, configuration delivery, operations, and alerting

This repository currently contains an early FogLink prototype:

- `control-plane/` maps to the control-plane core service, currently described as `FogBroker`
- `frontend/` maps to the management console prototype

## One-line Definition

FogLink is a dual-direction multi-VPS transport system where the control plane orchestrates, the data plane carries traffic directly, and the management plane remains available as fallback.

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

## Naming

- Project: `FogLink`
- Control plane: `FogBroker`
- Edge execution endpoint: `FogEdge`
- VPS node endpoint: `FogNode`
- Generic status / control agent: `FogAgent`

These names are currently documentation-level terminology. The codebase has not yet been fully renamed to match them.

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

## FogBroker Design

FogBroker is the brain of the system. Its six core duties are:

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
foglink/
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

This repository is still in prototype form. The current directories roughly map to the target structure like this:

- `control-plane/`: FogBroker prototype
- `frontend/`: management console prototype
- `docs/`: not populated yet, good place for PRDs, architecture docs, and ops docs

## Suggested Development Order

### Phase 1: Minimum Control-plane Loop

Build first:

- Node Registry
- Heartbeat
- State Store
- Path Selector
- Ingress Publisher
- Control API

Target:

- Nodes can register
- Node state is visible
- Egress decisions are returned
- Ingress lookup works

### Phase 2: Egress Loop

Build next:

- OMR Executor
- Egress Router
- Aggregation Connector
- Task Pool Connector

Target:

- NAS egress can use different links according to control-plane decisions

### Phase 3: Ingress Loop

Build next:

- Ingress Router
- NAT Manager
- Service mapping
- Direct ingress-to-NAS path logic

Target:

- External clients can look up ingress and reach NAS services

### Phase 4: QoS + Failover

Build next:

- QoS / Rate Limiter
- Failover Selector
- Event Bus
- Alerting

Target:

- Rate limiting works
- Automatic switching works
- Observability is clear

### Phase 5: Frontend and Operations

Build last:

- Dashboard
- Topology
- Audit
- Better management tunnel handling
- Automated configuration delivery

## MVP

A practical minimum viable version should include only:

### Control Plane

- Node registration
- Heartbeat
- Egress resolution
- Ingress publishing

### Data Plane

- OMR execution
- Egress routing
- Ingress NAT mapping

### Management Plane

- WireGuard
- Basic logging

### Frontend

- Dashboard
- Nodes
- Egress
- Ingress
- Events

That is already enough to run the system, observe it, and start tuning it.

## Getting Started

### Frontend

```bash
cd frontend
npm install
npm run dev
```

### Backend

```bash
cd control-plane
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

## Configuration

Copy `.env.example` to `.env` and adjust for your environment:

- `CP_DB_URL`
- `CP_REDIS_URL`
- `CP_REDIS_PASSWORD`
- `CP_API_SECRET_KEY`
- `CP_API_PORT`
- `CP_API_HOST`

## Most Important Next Steps

The most natural near-term priorities are:

- Improve the control-plane backend
- Build node state collection
- Implement egress decisions
- Implement ingress publishing
- Build the Dashboard / Nodes / Egress / Ingress frontend pages

After that, it will make sense to turn this README into formal PRD and architecture documents.
