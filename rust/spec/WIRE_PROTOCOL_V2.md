# FogNAS Wire Protocol Specification (v1 Compatibility + v2 Extensions)

> Frozen reference contract for `fognas-proto`, `fognas-provider`, `fognas-consumer`, `fognas-sidecar`, and Python `control-plane`.
> All implementations MUST pass the canonical test vectors defined in Section 6.

---

## 1. Authentication Tokens (Exact Python `transfer_auth.py` Parity)

### 1.1 Transfer Capability Token (`ver = 2`)
- **Format**: `<base64url_no_pad(canonical_json)>.<base64url_no_pad(hmac_sha256)>`
- **Canonical JSON**: UTF-8, `ensure_ascii=True`, compact separators `(",", ":")`, keys sorted lexicographically (`sort_keys=True`).
- **Signature**: `HMAC-SHA256(key = node_token_utf8_bytes, msg = encoded_payload_ascii_bytes)`.
- **Max length**: 8,192 bytes.
- **Required claims (exact set; unknown or duplicate keys MUST be rejected)**:
  - `ver`: integer `2`
  - `iat`: non-negative integer Unix seconds
  - `exp`: integer Unix seconds (`1 <= exp - iat <= 60`)
  - `provider_id`: trimmed non-empty string
  - `consumer_id`: trimmed non-empty string
  - `content_hash`: `sha256:<64 lowercase hex>`
  - `plan_id`: trimmed non-empty string
  - `overlay_provider`: `"headscale"` or `"direct_https"`
  - `provider_peer_id`: canonical Headscale uint63 decimal (`1..2^63-1`) or for `direct_https` MUST equal `provider_id`
  - `consumer_peer_id`: canonical Headscale uint63 decimal or for `direct_https` MUST equal `consumer_id`
  - `range_start`: integer `0 <= range_start <= 2^63-1`
  - `range_length`: integer `0 <= range_length <= 2^63-1`, `range_start + range_length <= 2^63-1`
- **Clock skew**: `iat <= now + 15`, `exp > now`.
- **HTTP Headers on Provider Request**:
  - `Authorization: Bearer <token>`
  - `X-VPSAgg-Plan-ID: <plan_id>`
  - `X-VPSAgg-Consumer-ID: <consumer_id>`
  - `Range: bytes=<start>-<end>` (verified against `[range_start, range_start + range_length - 1]`)

### 1.2 Upload / Relay Capability Token (`ver = "upload-v1"`)
- **Format**: Same `<b64url(payload)>.<b64url(hmac_sha256)>`.
- **Allowed `op`**: `"chunk_put"`, `"chunk_get"`, `"assemble"`, `"cleanup"`, plus v2 relay ops `"relay_put"`, `"relay_get"`, `"relay_ack"`.
- **TTL**: `1 <= exp - iat <= 86400`.
- **Claims**: `ver`, `op`, `provider_id`, `upload_id`, `content_hash`, `size_bytes`, `chunk_size`, `lane_index`, `lane_count`, `iat`, `exp`.

---

## 2. Dual-Hash Integrity Contract
- **Canonical Content ID**: `sha256:<64 lowercase hex>` (100% compatible with existing control-plane DB & dedup).
- **Fast Chunk / Micro-Block Verification**:
  - v1 plans supply per-chunk `sha256` (`<64 lowercase hex>`).
  - v2 transfers & headers additionally support `X-FogNAS-Blake3: <64 lowercase hex>` and `blake3` fields in chunk descriptors.
  - Consumers compute `SHA-256` and `BLAKE3` simultaneously in a single memory pass (`DualHasher`), never re-reading disk twice.

---

## 3. Control-Plane API Contract (Consumer & Provider)
Base URL: `<control_url>/api` (HTTPS required outside loopback). Auth header: `X-Node-Token: <node_token>`.

1. `GET /transfers/plans?consumer_id=<id>&status=claimable&limit=10&worker_id=<wid>` -> `Vec<DownloadPlan>`
2. `POST /transfers/plans/{plan_id}/claim` -> body `{ worker_id, lease_seconds }` -> claimed `DownloadPlan` (`status == "running"`)
3. `GET /transfers/plans/{plan_id}` -> live plan status / lease ownership probe
4. `PUT /transfers/plans/{plan_id}/chunks/progress-batch` -> body `{ items: [ChunkProgressItem; <=256] }` (fallback to `PUT .../chunks/{chunk_id}/progress` on 404/405)
5. `POST /transfers/plans/{plan_id}/reports` -> body `TransferReportPayload` (`metadata_json` stringified JSON containing `output_path`, `library_path`, `content_hash`, `actual_hash`, `full_hash_verified`, `verification`, `chunk_count`, `range`, `providers_used`, `endpoints_used`, `scheduler.provider_rates_mbps`)
6. `PUT /nodes/self/data-plane-status` -> heartbeat every 15s (`modes`, `reported_up`, `consumer_status`, `provider_status`, `sequence`)

---

## 4. Provider Endpoints (v1 Compatible + v2 Cut-Through Relay)

### 4.1 v1 Standard Endpoints (100% Backward Compatible)
- `GET /agent/health` -> `{ status: "ok", upload_capable: true, engine: "fognas-provider-rs", relay_v2: true, node_id?, instance? }`
- `GET /agent/manifest` -> Bearer static/node token -> `Vec<FileManifest>`
- `HEAD /agent/files/{content_hash}` & `GET /agent/files/{content_hash}` -> v2 transfer token + `Range` support + mid-stream expiry cutoff
- `PUT /agent/uploads/{upload_id}/chunks/{chunk_idx}` -> `upload-v1` (`chunk_put`) + `X-Chunk-SHA256` + optional `X-FogNAS-Blake3`
- `GET /agent/uploads/{upload_id}/chunks/{chunk_idx}` -> `upload-v1` (`chunk_get`)
- `POST /agent/uploads/{upload_id}/assemble` -> `upload-v1` (`assemble`) -> single-pass streaming assembly + inline catalog chunk hashing
- `DELETE /agent/uploads/{upload_id}` & `DELETE /agent/uploads/replicas/{content_hash}` -> `upload-v1` (`cleanup`)

### 4.2 v2 Cut-Through Micro-Chunk Relay Endpoints
- `PUT /agent/v2/relay/{transfer_id}/chunks/{chunk_idx}`
  - Auth: `Authorization: Bearer <upload_token(op="relay_put" | "chunk_put")>`
  - Headers: `X-Chunk-SHA256` (optional), `X-FogNAS-Blake3` (optional), `X-Relay-TTL-Seconds` (default 300, max 3600)
  - Storage: Bounded in-memory ring buffer (default 128 MiB) with automatic spill to `<root>/.fognas_relay/` when full; wakes any long-polling consumers immediately via `tokio::sync::Notify`.
  - Response: `{ transfer_id, chunk_index, bytes_written, sha256, blake3, storage_tier: "ram" | "disk" }`
- `GET /agent/v2/relay/{transfer_id}/chunks/{chunk_idx}?wait_ms=<0..30000>`
  - Auth: `Authorization: Bearer <transfer_token | upload_token(op="relay_get" | "chunk_get")>`
  - Behavior: If chunk is already present, streams immediately with `X-Chunk-SHA256` and `X-FogNAS-Blake3`. If not yet arrived and `wait_ms > 0`, awaits arrival notification up to `wait_ms` before returning `404` (enabling zero-delay cut-through pipelining!).
- `DELETE /agent/v2/relay/{transfer_id}/chunks/{chunk_idx}` (or `DELETE /agent/v2/relay/{transfer_id}`)
  - Immediate eviction once consumer commits & verifies the chunk, freeing RAM/disk instantly.

---

## 5. FGMB v1 — FogNAS Micro-Bundle Streaming Binary Format

Used to pack many small files (`<= 2 MiB`) into 16–32 MiB contiguous streaming bundles with zero seek required during encode or unpack.

All multi-byte integers are **little-endian**.

```
+-------------------------------------------------------------------+
| Header (16 bytes)                                                 |
|   magic:         [u8; 4] = b"FGMB"                                |
|   version:       u16     = 1                                      |
|   flags:         u16     = 0 (reserved)                           |
|   entry_count:   u32     = N (number of file entries)             |
|   reserved:      u32     = 0                                      |
+-------------------------------------------------------------------+
| Entry 0 .. Entry N-1 (repeated N times):                          |
|   path_len:      u16     (1..=1024, UTF-8 normalized POSIX path)  |
|   entry_flags:   u16     (bits 0..2: 0 = raw/store, 1 = lz4_prepended) |
|   raw_len:       u64     (uncompressed byte length)               |
|   wire_len:      u64     (payload byte length on wire)            |
|   mtime_unix:    i64     (seconds since Unix epoch)               |
|   blake3:        [u8;32] (BLAKE3 of uncompressed bytes)           |
|   sha256:        [u8;32] (SHA-256 of uncompressed bytes)          |
|   rel_path:      [u8; path_len] (safe relative path, no leading /)|
|   payload:       [u8; wire_len]                                   |
+-------------------------------------------------------------------+
| Trailer (44 bytes)                                                |
|   total_entries: u32     = N (cross-check against header)         |
|   total_raw_len: u64     (sum of all raw_len)                     |
|   bundle_blake3: [u8;32] (BLAKE3 over Header + all Entry bytes)   |
|   end_magic:     [u8; 4] = b"BMGF"                                |
+-------------------------------------------------------------------+
```

Safety invariants enforced by decoder:
- `rel_path` MUST NOT start with `/`, `~`, `.`, `@`, `#`, MUST NOT contain `..`, `\`, NUL, or control chars, and MUST sanitize every segment identically to `fognas-storage`.
- Decoder streams entry-by-entry with bounded memory (`<= 256 KiB` scratch buffer), verifying `blake3` and `sha256` per entry and `bundle_blake3` at trailer before atomic promotion.

---

## 6. Canonical Cross-Language Test Vectors

### Vector 1: Transfer Token v2 (`direct_https`)
- `node_token`: `"test-node-secret-key-2026"`
- `provider_id`: `"fs-jp-tok-1"`
- `consumer_id`: `"fs-cn-synology-sa6400"`
- `content_hash`: `"sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"`
- `plan_id`: `"plan_001"`
- `overlay_provider`: `"direct_https"`
- `provider_peer_id`: `"fs-jp-tok-1"`
- `consumer_peer_id`: `"fs-cn-synology-sa6400"`
- `iat`: `1700000000`, `exp`: `1700000060`
- `range_start`: `0`, `range_length`: `8388608`
- Canonical JSON MUST serialize with sorted keys and compact separators `(",", ":")` and produce identical Base64URL + HMAC-SHA256 output across Python `transfer_auth.issue_transfer_token` and Rust `fognas_proto::auth::issue_transfer_token`.
