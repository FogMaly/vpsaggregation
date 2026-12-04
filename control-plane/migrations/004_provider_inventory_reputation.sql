-- Provider inventory long-term reputation scoring.

ALTER TABLE provider_inventory ADD COLUMN IF NOT EXISTS success_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE provider_inventory ADD COLUMN IF NOT EXISTS reputation_score DOUBLE PRECISION NOT NULL DEFAULT 1;
ALTER TABLE provider_inventory ADD COLUMN IF NOT EXISTS last_success_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_provider_inventory_reputation_score ON provider_inventory(reputation_score);
