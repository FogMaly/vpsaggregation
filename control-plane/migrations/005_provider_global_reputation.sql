-- Provider-level global reputation profile aggregated from all content transfers.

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
