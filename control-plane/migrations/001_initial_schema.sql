-- ============================================================
-- Control Plane Database Migration
-- Version: 001_initial_schema
-- Description: Initial schema for VPS aggregation control plane
-- ============================================================

-- -------------------------------------------------------
-- 1. Enums
-- -------------------------------------------------------

CREATE TYPE node_role AS ENUM (
    'omr_edge',
    'aggregation_primary',
    'aggregation_backup',
    'task_pool',
    'ingress_only',
    'management'
);

CREATE TYPE node_capability AS ENUM (
    'aggregation',
    'ingress',
    'egress',
    'nat_forward',
    'wg_management'
);

CREATE TYPE node_status AS ENUM (
    'enabled',
    'healthy',
    'degraded',
    'down',
    'draining',
    'disabled'
);

CREATE TYPE service_status AS ENUM (
    'up',
    'down',
    'degraded',
    'unknown'
);

CREATE TYPE event_severity AS ENUM (
    'info',
    'warning',
    'error',
    'critical'
);

CREATE TYPE event_type AS ENUM (
    'node_up',
    'node_down',
    'node_degraded',
    'node_healthy',
    'path_changed',
    'ingress_rotated',
    'manual_override_applied',
    'heartbeat_timeout',
    'selector_no_candidate',
    'policy_evaluated',
    'system_startup',
    'system_shutdown'
);

CREATE TYPE direction AS ENUM (
    'egress',
    'ingress'
);

CREATE TYPE traffic_class AS ENUM (
    'bulk_sync',
    'multi_task',
    'interactive',
    'backup_job',
    'real_time',
    'default'
);

-- -------------------------------------------------------
-- 2. nodes — Node registry (static information)
-- -------------------------------------------------------

CREATE TABLE nodes (
    node_id          VARCHAR(128) PRIMARY KEY,
    role             node_role     NOT NULL,
    public_ip        INET,
    private_ip       INET,
    region           VARCHAR(64)  NOT NULL,
    tags             TEXT[]        DEFAULT '{}',
    capabilities     node_capability[] DEFAULT '{}',
    bandwidth_up_mbps   INTEGER,
    bandwidth_down_mbps INTEGER,
    metadata         JSONB         DEFAULT '{}',
    created_at       TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_nodes_role        ON nodes(role);
CREATE INDEX idx_nodes_region      ON nodes(region);
CREATE INDEX idx_nodes_status     ON nodes(status);
CREATE INDEX idx_nodes_tags        ON nodes USING GIN(tags);

ALTER TABLE nodes ADD COLUMN status node_status NOT NULL DEFAULT 'enabled';


-- -------------------------------------------------------
-- 3. node_runtime — Latest runtime state snapshot
-- -------------------------------------------------------

CREATE TABLE node_runtime (
    node_id         VARCHAR(128) PRIMARY KEY REFERENCES nodes(node_id) ON DELETE CASCADE,

    -- Heartbeat fields
    last_heartbeat  TIMESTAMPTZ,
    heartbeat_count  BIGINT        DEFAULT 0,

    -- System resources
    cpu_pct         NUMERIC(5,2),
    mem_pct         NUMERIC(5,2),
    disk_pct        NUMERIC(5,2),

    -- Network
    rtt_ms          NUMERIC(10,3),
    packet_loss_pct NUMERIC(6,3),
    up_mbps_used    NUMERIC(12,3),
    down_mbps_used  NUMERIC(12,3),

    -- Derived health
    health_score    SMALLINT      DEFAULT 100,  -- 0–100
    degraded_reasons TEXT[]       DEFAULT '{}',

    -- Aggregated service status (JSONB map of service_name -> status)
    services_status JSONB         DEFAULT '{}',

    -- Timestamps
    updated_at      TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_runtime_health    ON node_runtime(health_score);
CREATE INDEX idx_runtime_alive     ON node_runtime(last_heartbeat);


-- -------------------------------------------------------
-- 4. node_heartbeats — Heartbeat history (time-series)
-- -------------------------------------------------------

CREATE TABLE node_heartbeats (
    id              BIGSERIAL PRIMARY KEY,
    node_id         VARCHAR(128) NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    ts              TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    -- System
    cpu_pct         NUMERIC(5,2),
    mem_pct         NUMERIC(5,2),

    -- Network
    up_mbps_used    NUMERIC(12,3),
    down_mbps_used  NUMERIC(12,3),
    packet_loss_pct NUMERIC(6,3),
    rtt_ms          NUMERIC(10,3),

    -- Services
    aggregation_tunnel service_status,
    ingress_port_map   service_status,
    wg_mgmt            service_status,

    -- Raw payload
    payload           JSONB
);

-- Partition by month for time-series efficiency
CREATE INDEX idx_hb_node_ts  ON node_heartbeats(node_id, ts DESC);
CREATE INDEX idx_hb_ts        ON node_heartbeats(ts DESC);


-- -------------------------------------------------------
-- 5. services — Service definitions
-- -------------------------------------------------------

CREATE TABLE services (
    service_id      VARCHAR(128) PRIMARY KEY,
    service_name    VARCHAR(128) UNIQUE NOT NULL,
    description     TEXT,
    protocol        VARCHAR(16)   NOT NULL,  -- tcp, udp
    internal_port   INTEGER,
    traffic_class   traffic_class NOT NULL DEFAULT 'default',
    metadata        JSONB         DEFAULT '{}',
    created_at      TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_services_name    ON services(service_name);
CREATE INDEX idx_services_class  ON services(traffic_class);


-- -------------------------------------------------------
-- 6. service_ingress_mappings — Which nodes can serve which services
-- -------------------------------------------------------

CREATE TABLE service_ingress_mappings (
    id              BIGSERIAL PRIMARY KEY,
    service_name    VARCHAR(128) NOT NULL REFERENCES services(service_name) ON DELETE CASCADE,
    node_id         VARCHAR(128) NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    priority        SMALLINT     NOT NULL DEFAULT 100,  -- lower = higher priority
    enabled         BOOLEAN      NOT NULL DEFAULT TRUE,
    metadata        JSONB         DEFAULT '{}',
    created_at      TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ   NOT NULL DEFAULT NOW(),

    UNIQUE(service_name, node_id)
);

CREATE INDEX idx_sim_service  ON service_ingress_mappings(service_name);
CREATE INDEX idx_sim_node     ON service_ingress_mappings(node_id);
CREATE INDEX idx_sim_enabled  ON service_ingress_mappings(enabled) WHERE enabled = TRUE;


-- -------------------------------------------------------
-- 7. published_ingress — Current published ingress entries
-- -------------------------------------------------------

CREATE TABLE published_ingress (
    id              BIGSERIAL PRIMARY KEY,
    service_name    VARCHAR(128) NOT NULL,
    node_id         VARCHAR(128) NOT NULL,
    host            VARCHAR(256) NOT NULL,
    port            INTEGER      NOT NULL,
    protocol        VARCHAR(16)  NOT NULL DEFAULT 'tcp',
    is_primary      BOOLEAN      NOT NULL DEFAULT FALSE,
    version         INTEGER      NOT NULL DEFAULT 1,
    ttl_seconds     INTEGER      NOT NULL DEFAULT 120,
    signature       VARCHAR(512),
    metadata        JSONB        DEFAULT '{}',
    published_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    expires_at      TIMESTAMPTZ  NOT NULL DEFAULT (NOW() + INTERVAL '120 seconds')
);

CREATE INDEX idx_pi_service    ON published_ingress(service_name);
CREATE INDEX idx_pi_expires    ON published_ingress(expires_at);
CREATE UNIQUE INDEX idx_pi_service_primary ON published_ingress(service_name, is_primary) WHERE is_primary = TRUE;


-- -------------------------------------------------------
-- 8. path_decisions — Decision audit log
-- -------------------------------------------------------

CREATE TABLE path_decisions (
    decision_id     VARCHAR(64) PRIMARY KEY,
    node_id         VARCHAR(128) NOT NULL,  -- requester node
    direction       direction   NOT NULL,

    -- Input
    traffic_class   traffic_class,
    target_region   VARCHAR(64),
    target_tags     TEXT[],
    service_name    VARCHAR(128),

    -- Output
    selected_node   VARCHAR(128),
    backup_nodes    TEXT[]      DEFAULT '{}',
    path_type       VARCHAR(32),
    ttl_seconds     INTEGER,

    -- Decision metadata
    reason          JSONB        DEFAULT '{}',
    policy_matched  VARCHAR(128),
    scores          JSONB        DEFAULT '{}',

    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_pd_node_ts    ON path_decisions(node_id, created_at DESC);
CREATE INDEX idx_pd_direction  ON path_decisions(direction);
CREATE INDEX idx_pd_created     ON path_decisions(created_at DESC);


-- -------------------------------------------------------
-- 9. policy_rules — Policy rules
-- -------------------------------------------------------

CREATE TABLE policy_rules (
    rule_id         VARCHAR(128) PRIMARY KEY,
    name            VARCHAR(256) NOT NULL,
    description     TEXT,
    direction       direction   NOT NULL,
    priority        SMALLINT    NOT NULL DEFAULT 100,  -- lower = higher priority

    -- Match conditions (JSONB)
    match           JSONB        NOT NULL DEFAULT '{}',

    -- Action (JSONB)
    action          JSONB        NOT NULL DEFAULT '{}',

    enabled         BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_pr_direction  ON policy_rules(direction);
CREATE INDEX idx_pr_priority   ON policy_rules(priority);
CREATE INDEX idx_pr_enabled    ON policy_rules(enabled) WHERE enabled = TRUE;


-- -------------------------------------------------------
-- 10. events — Event log
-- -------------------------------------------------------

CREATE TABLE events (
    event_id        VARCHAR(64) PRIMARY KEY,
    type            event_type    NOT NULL,
    severity        event_severity NOT NULL DEFAULT 'info',
    node_id         VARCHAR(128),
    service_name    VARCHAR(128),
    decision_id     VARCHAR(64),

    message         TEXT          NOT NULL,
    payload         JSONB         DEFAULT '{}',

    created_at      TIMESTAMPTZ    NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_events_type     ON events(type);
CREATE INDEX idx_events_node_ts   ON events(node_id, created_at DESC);
CREATE INDEX idx_events_severity  ON events(severity);
CREATE INDEX idx_events_created   ON events(created_at DESC);


-- -------------------------------------------------------
-- 11. node_state_history — Node status transitions
-- -------------------------------------------------------

CREATE TABLE node_state_history (
    id              BIGSERIAL PRIMARY KEY,
    node_id         VARCHAR(128) NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    from_status     node_status,
    to_status       node_status  NOT NULL,
    reason          TEXT,
    triggered_by    VARCHAR(64),  -- 'system', 'admin', 'api'
    created_at      TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_nsh_node_ts  ON node_state_history(node_id, created_at DESC);


-- -------------------------------------------------------
-- 12. manual_overrides — Admin manual overrides
-- -------------------------------------------------------

CREATE TABLE manual_overrides (
    id              BIGSERIAL PRIMARY KEY,
    node_id         VARCHAR(128),
    service_name    VARCHAR(128),
    override_type   VARCHAR(32)  NOT NULL,  -- 'disable_node', 'force_primary', 'force_egress', 'blacklist'
    override_value  JSONB        NOT NULL DEFAULT '{}',
    reason          TEXT,
    admin_id        VARCHAR(128),
    expires_at      TIMESTAMPTZ,
    active          BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_mo_active     ON manual_overrides(active) WHERE active = TRUE;
CREATE INDEX idx_mo_node       ON manual_overrides(node_id) WHERE node_id IS NOT NULL;
CREATE INDEX idx_mo_service    ON manual_overrides(service_name) WHERE service_name IS NOT NULL;


-- ============================================================
-- Auto-update updated_at trigger
-- ============================================================

CREATE OR REPLACE FUNCTION update_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER tr_nodes_updated_at       BEFORE UPDATE ON nodes                  FOR EACH ROW EXECUTE FUNCTION update_updated_at();
CREATE TRIGGER tr_services_updated_at    BEFORE UPDATE ON services               FOR EACH ROW EXECUTE FUNCTION update_updated_at();
CREATE TRIGGER tr_sim_updated_at          BEFORE UPDATE ON service_ingress_mappings FOR EACH ROW EXECUTE FUNCTION update_updated_at();
CREATE TRIGGER tr_policy_updated_at      BEFORE UPDATE ON policy_rules           FOR EACH ROW EXECUTE FUNCTION update_updated_at();


-- ============================================================
-- Cleanup: Remove expired published ingress
-- ============================================================

CREATE OR REPLACE FUNCTION cleanup_expired_ingress()
RETURNS INTEGER AS $$
DECLARE
    deleted_count INTEGER;
BEGIN
    WITH deleted AS (
        DELETE FROM published_ingress
        WHERE expires_at < NOW()
        RETURNING id
    )
    SELECT COUNT(*) INTO deleted_count FROM deleted;
    RETURN deleted_count;
END;
$$ LANGUAGE plpgsql;


-- ============================================================
-- Cleanup: Remove expired manual overrides
-- ============================================================

CREATE OR REPLACE FUNCTION cleanup_expired_overrides()
RETURNS INTEGER AS $$
DECLARE
    deleted_count INTEGER;
BEGIN
    UPDATE manual_overrides
    SET active = FALSE
    WHERE expires_at IS NOT NULL
      AND expires_at < NOW()
      AND active = TRUE;

    GET DIAGNOSTICS deleted_count = ROW_COUNT;
    RETURN deleted_count;
END;
$$ LANGUAGE plpgsql;


-- ============================================================
-- Default data: minimal policy rules
-- ============================================================

INSERT INTO policy_rules (rule_id, name, description, direction, priority, match, action, enabled) VALUES
(
    'default_egress_aggregation',
    'Default: prefer aggregation for all egress',
    'Fallback rule when no specific rule matches',
    'egress',
    999,
    '{"traffic_class": "default"}',
    '{"preferred_roles": ["aggregation_primary", "aggregation_backup"], "fallback_roles": ["task_pool"]}',
    TRUE
),
(
    'default_ingress_aggregation',
    'Default: ingress only from aggregation-capable nodes',
    'Fallback rule for ingress',
    'ingress',
    999,
    '{}',
    '{"required_capabilities": ["ingress"]}',
    TRUE
);
