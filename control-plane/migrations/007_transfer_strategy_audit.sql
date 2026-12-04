-- Transfer strategy create/activate audit log.
CREATE TABLE IF NOT EXISTS transfer_strategy_audit (
    id BIGSERIAL PRIMARY KEY,
    audit_id VARCHAR(64) UNIQUE NOT NULL,
    action VARCHAR(32) NOT NULL,
    strategy_id VARCHAR(64),
    previous_strategy_id VARCHAR(64),
    actor VARCHAR(64) NOT NULL DEFAULT 'operator',
    detail_json TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_transfer_strategy_audit_audit_id ON transfer_strategy_audit(audit_id);
CREATE INDEX IF NOT EXISTS idx_transfer_strategy_audit_action ON transfer_strategy_audit(action);
CREATE INDEX IF NOT EXISTS idx_transfer_strategy_audit_strategy_id ON transfer_strategy_audit(strategy_id);
CREATE INDEX IF NOT EXISTS idx_transfer_strategy_audit_previous ON transfer_strategy_audit(previous_strategy_id);
