-- Provider inventory failure memory and cooldown.

ALTER TABLE provider_inventory ADD COLUMN IF NOT EXISTS failure_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE provider_inventory ADD COLUMN IF NOT EXISTS last_failure_at TIMESTAMPTZ;
ALTER TABLE provider_inventory ADD COLUMN IF NOT EXISTS cooldown_until TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_provider_inventory_cooldown_until ON provider_inventory(cooldown_until);
