-- File transfer MVP: participant roles, file manifests, provider inventory, transfer plans.

ALTER TABLE nodes ADD COLUMN IF NOT EXISTS roles TEXT;
ALTER TABLE nodes ADD COLUMN IF NOT EXISTS capabilities TEXT;

CREATE TABLE IF NOT EXISTS file_manifests (
    id                BIGSERIAL PRIMARY KEY,
    content_hash      VARCHAR(128) UNIQUE NOT NULL,
    size_bytes        BIGINT NOT NULL,
    file_name         VARCHAR(256),
    mime_type         VARCHAR(128),
    chunk_size        INTEGER,
    chunk_hashes_json TEXT,
    created_by        VARCHAR(64) NOT NULL DEFAULT 'system',
    metadata_json     TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_file_manifests_content_hash ON file_manifests(content_hash);
CREATE INDEX IF NOT EXISTS idx_file_manifests_file_name ON file_manifests(file_name);

CREATE TABLE IF NOT EXISTS provider_inventory (
    id                    BIGSERIAL PRIMARY KEY,
    inventory_id          VARCHAR(64) UNIQUE NOT NULL,
    provider_id           VARCHAR(64) NOT NULL,
    content_hash          VARCHAR(128) NOT NULL,
    available_chunks_json TEXT,
    protocols             VARCHAR(256) NOT NULL DEFAULT 'http_range',
    endpoint_hint         VARCHAR(512),
    max_bandwidth_mbps    DOUBLE PRECISION,
    current_load          DOUBLE PRECISION NOT NULL DEFAULT 0,
    failure_count         INTEGER NOT NULL DEFAULT 0,
    success_count         INTEGER NOT NULL DEFAULT 0,
    reputation_score      DOUBLE PRECISION NOT NULL DEFAULT 1,
    last_failure_at       TIMESTAMPTZ,
    last_success_at       TIMESTAMPTZ,
    cooldown_until        TIMESTAMPTZ,
    status                VARCHAR(32) NOT NULL DEFAULT 'available',
    metadata_json         TEXT,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at            TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_provider_inventory_provider_content ON provider_inventory(provider_id, content_hash);
CREATE INDEX IF NOT EXISTS idx_provider_inventory_inventory_id ON provider_inventory(inventory_id);
CREATE INDEX IF NOT EXISTS idx_provider_inventory_provider_id ON provider_inventory(provider_id);
CREATE INDEX IF NOT EXISTS idx_provider_inventory_content_hash ON provider_inventory(content_hash);
CREATE INDEX IF NOT EXISTS idx_provider_inventory_status ON provider_inventory(status);
CREATE INDEX IF NOT EXISTS idx_provider_inventory_expires_at ON provider_inventory(expires_at);
CREATE INDEX IF NOT EXISTS idx_provider_inventory_cooldown_until ON provider_inventory(cooldown_until);
CREATE INDEX IF NOT EXISTS idx_provider_inventory_reputation_score ON provider_inventory(reputation_score);

CREATE TABLE IF NOT EXISTS provider_reputation (
    id               BIGSERIAL PRIMARY KEY,
    provider_id      VARCHAR(64) UNIQUE NOT NULL,
    success_count    INTEGER NOT NULL DEFAULT 0,
    failure_count    INTEGER NOT NULL DEFAULT 0,
    reputation_score DOUBLE PRECISION NOT NULL DEFAULT 1,
    last_success_at  TIMESTAMPTZ,
    last_failure_at  TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_provider_reputation_provider_id ON provider_reputation(provider_id);
CREATE INDEX IF NOT EXISTS idx_provider_reputation_score ON provider_reputation(reputation_score);

CREATE TABLE IF NOT EXISTS transfer_requests (
    id               BIGSERIAL PRIMARY KEY,
    request_id       VARCHAR(64) UNIQUE NOT NULL,
    consumer_id      VARCHAR(64) NOT NULL,
    content_hash     VARCHAR(128) NOT NULL,
    constraints_json TEXT,
    status           VARCHAR(32) NOT NULL DEFAULT 'pending',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at       TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_transfer_requests_request_id ON transfer_requests(request_id);
CREATE INDEX IF NOT EXISTS idx_transfer_requests_consumer_id ON transfer_requests(consumer_id);
CREATE INDEX IF NOT EXISTS idx_transfer_requests_content_hash ON transfer_requests(content_hash);
CREATE INDEX IF NOT EXISTS idx_transfer_requests_status ON transfer_requests(status);

CREATE TABLE IF NOT EXISTS download_plans (
    id                      BIGSERIAL PRIMARY KEY,
    plan_id                 VARCHAR(64) UNIQUE NOT NULL,
    request_id              VARCHAR(64) NOT NULL,
    consumer_id             VARCHAR(64) NOT NULL,
    content_hash            VARCHAR(128) NOT NULL,
    strategy                VARCHAR(64) NOT NULL DEFAULT 'single_provider',
    selected_providers_json TEXT NOT NULL,
    chunks_json             TEXT,
    auth_tokens_json        TEXT,
    reason                  TEXT,
    status                  VARCHAR(32) NOT NULL DEFAULT 'active',
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at              TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_download_plans_plan_id ON download_plans(plan_id);
CREATE INDEX IF NOT EXISTS idx_download_plans_request_id ON download_plans(request_id);
CREATE INDEX IF NOT EXISTS idx_download_plans_consumer_id ON download_plans(consumer_id);
CREATE INDEX IF NOT EXISTS idx_download_plans_content_hash ON download_plans(content_hash);
CREATE INDEX IF NOT EXISTS idx_download_plans_status ON download_plans(status);

CREATE TABLE IF NOT EXISTS transfer_reports (
    id                BIGSERIAL PRIMARY KEY,
    report_id         VARCHAR(64) UNIQUE NOT NULL,
    plan_id           VARCHAR(64) NOT NULL,
    participant_id    VARCHAR(64) NOT NULL,
    bytes_transferred BIGINT NOT NULL DEFAULT 0,
    duration_ms       INTEGER,
    avg_mbps          DOUBLE PRECISION,
    success           BOOLEAN NOT NULL DEFAULT FALSE,
    error_code        VARCHAR(128),
    metadata_json     TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_transfer_reports_report_id ON transfer_reports(report_id);
CREATE INDEX IF NOT EXISTS idx_transfer_reports_plan_id ON transfer_reports(plan_id);
CREATE INDEX IF NOT EXISTS idx_transfer_reports_participant_id ON transfer_reports(participant_id);
