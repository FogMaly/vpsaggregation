# Resource pools and structured node capabilities

Revision `20260714_0003` introduces a normalized scheduling inventory while
leaving the legacy `nodes.roles`, `nodes.capabilities`, and `nodes.tags` text
fields unchanged. The two representations are intentionally independent in
this first phase so existing agents and provider selection continue to work.

Supported resource types are `compute`, `storage`, `egress`, `relay`, and
`custom`.

## Administrator API

The following routes require `X-API-Key` with a key from `CP_API_API_KEYS`:

- `POST /resource-pools/`
- `GET /resource-pools/`
- `GET /resource-pools/{pool_id}`
- `PATCH /resource-pools/{pool_id}`
- `DELETE /resource-pools/{pool_id}`
- `GET /resource-pools/{pool_id}/members`
- `PUT /resource-pools/{pool_id}/members/{node_id}`
- `DELETE /resource-pools/{pool_id}/members/{node_id}`

Pool membership is idempotent. Repeating the `PUT` updates the node priority,
allocation ratio, enabled state, and metadata without creating a duplicate row.

## Node capability API

An administrator may operate on any node. An agent using `X-Node-Token` may
only operate on the node bound to that token:

- `GET /nodes/{node_id}/capabilities`
- `PUT /nodes/{node_id}/capabilities/{capability_type}/{capability_key}`
- `DELETE /nodes/{node_id}/capabilities/{capability_type}/{capability_key}`

The `PUT` body accepts `capacity_value`, `available_value`, `unit`, `enabled`,
`source`, `attributes`, and `observed_at`. `available_value` cannot exceed
`capacity_value` when both are supplied. A repeated `PUT` for the same
`node_id`, type, and key updates that capability.

Example agent report:

```json
{
  "capacity_value": 1099511627776,
  "available_value": 824633720832,
  "unit": "bytes",
  "enabled": true,
  "source": "agent",
  "attributes": {
    "mount": "/srv/storage",
    "backend": "nas"
  },
  "observed_at": "2026-07-14T02:30:00Z"
}
```

Both root routes and their `/api` aliases are registered. FastAPI publishes the
request and response schemas, enum values, query filters, and both security
schemes in the generated OpenAPI document.
