-- Transfer scheduling strategy versions.
CREATE TABLE IF NOT EXISTS transfer_strategies (
    id BIGSERIAL PRIMARY KEY,
    strategy_id VARCHAR(64) UNIQUE NOT NULL,
    name VARCHAR(128) NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    is_active BOOLEAN NOT NULL DEFAULT FALSE,
    weight_health FLOAT NOT NULL DEFAULT 1,
    weight_bandwidth FLOAT NOT NULL DEFAULT 1,
    weight_latency FLOAT NOT NULL DEFAULT 1,
    weight_load FLOAT NOT NULL DEFAULT 1,
    weight_reputation FLOAT NOT NULL DEFAULT 1,
    weight_priority FLOAT NOT NULL DEFAULT 1,
    source_json TEXT,
    notes TEXT,
    created_by VARCHAR(64) NOT NULL DEFAULT 'system',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    activated_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_transfer_strategies_strategy_id ON transfer_strategies(strategy_id);
CREATE INDEX IF NOT EXISTS idx_transfer_strategies_active ON transfer_strategies(is_active);
CREATE INDEX IF NOT EXISTS idx_transfer_strategies_version ON transfer_strategies(version);
