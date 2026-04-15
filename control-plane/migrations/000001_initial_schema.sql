-- ================================================================
-- Control Plane - Core Enums
-- ================================================================
-- Extension for UUID generation
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- ================================================================
-- Table: nodes
-- Core node registry - the single source of truth for all nodes
-- ================================================================
CREATE TABLE nodes (
    node_id VARCHAR(64) PRIMARY KEY,
    role VARCHAR(32) NOT NULL CHECK (role IN (
        'omr_edge',
        'aggregation_primary',
        'aggregation_backup',
        'task_pool',
        'ingress_only',
        'management'
    )),
    public_ip INET,
    private_ip INET,
    region VARCHAR(32) NOT NULL,
    country VARCHAR(2),
    tags TEXT[] DEFAULT '{}',
    capabilities TEXT[] DEFAULT '{}' CHECK (
        capabilities <@ ARRAY['aggregation','ingress','egress','nat_forward','wg_management']::TEXT[]
    ),
    bandwidth_up_mbps INTEGER,
    bandwidth_down_mbps INTEGER,
    --wg endpoint info
    wg_public_key VARCHAR(44),
    wg_endpoint VARCHAR(255),
    wg_port INTEGER,
    -- management tunnel info
    mgmt_tunnel_local VARCHAR(255),
    mgmt_tunnel_remote VARCHAR(255),
    -- metadata
    description TEXT,
    status VARCHAR(16) NOT NULL DEFAULT 'enabled' CHECK (status IN (
        'enabled', 'disabled'
    )),
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_nodes_role ON nodes(role);
CREATE INDEX idx_nodes_region ON nodes(region);
CREATE INDEX idx_nodes_status ON nodes(status);
CREATE INDEX idx_nodes_tags ON nodes USING GIN(tags);
CREATE INDEX idx_nodes_capabilities ON nodes USING GIN(capabilities);

-- ================================================================
-- Table: node_runtime
-- Live runtime state for each node, updated by heartbeats
-- ================================================================
CREATE TABLE node_runtime (
    node_id VARCHAR(64) PRIMARY KEY REFERENCES nodes(node_id) ON DELETE CASCADE,
    -- health state machine: healthy | degraded | down | draining
    health_state VARCHAR(16) NOT NULL DEFAULT 'down' CHECK (health_state IN (
        'healthy', 'degraded', 'down', 'draining'
    )),
    health_score INTEGER NOT NULL DEFAULT 0 CHECK (health_score >= 0 AND health_score <= 100),
    degraded_reasons TEXT[] DEFAULT '{}',
    -- system metrics
    cpu_pct NUMERIC(5,2) DEFAULT 0,
    mem_pct NUMERIC(5,2) DEFAULT 0,
    disk_pct NUMERIC(5,2),
    -- network metrics
    net_up_mbps NUMERIC(10,2) DEFAULT 0,
    net_down_mbps NUMERIC(10,2) DEFAULT 0,
    packet_loss_pct NUMERIC(5,2) DEFAULT 0,
    rtt_ms NUMERIC(8,2) DEFAULT 0,
    -- service states
    svc_aggregation_tunnel VARCHAR(16) DEFAULT 'unknown',
    svc_ingress_port_map VARCHAR(16) DEFAULT 'unknown',
    svc_wg_mgmt VARCHAR(16) DEFAULT 'unknown',
    svc_nat_forward VARCHAR(16) DEFAULT 'unknown',
    -- counters
    heartbeat_count INTEGER DEFAULT 0,
    consecutive_failures INTEGER DEFAULT 0,
    last_heartbeat_at TIMESTAMPTZ,
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_runtime_health ON node_runtime(health_state);
CREATE INDEX idx_runtime_score ON node_runtime(health_score DESC);
CREATE INDEX idx_runtime_last_seen ON node_runtime(last_seen_at);

-- ================================================================
-- Table: node_heartbeats
-- Heartbeat history for auditing, debugging, analytics
-- ================================================================
CREATE TABLE node_heartbeats (
    id BIGSERIAL PRIMARY KEY,
    node_id VARCHAR(64) NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- system
    cpu_pct NUMERIC(5,2),
    mem_pct NUMERIC(5,2),
    disk_pct NUMERIC(5,2),
    -- network
    net_up_mbps NUMERIC(10,2),
    net_down_mbps NUMERIC(10,2),
    packet_loss_pct NUMERIC(5,2),
    rtt_ms NUMERIC(8,2),
    -- services
    svc_aggregation_tunnel VARCHAR(16),
    svc_ingress_port_map VARCHAR(16),
    svc_wg_mgmt VARCHAR(16),
    svc_nat_forward VARCHAR(16),
    -- extra
    extra JSONB DEFAULT '{}'
);

CREATE INDEX idx_hb_node_ts ON node_heartbeats(node_id, ts DESC);
CREATE INDEX idx_hb_ts ON node_heartbeats(ts DESC);

-- Partition by month for efficient retention
-- Note: pg_partman can manage this, or simple range partitions
CREATE OR REPLACE FUNCTION create_heartbeat_partition()
RETURNS TRIGGER AS $$
DECLARE
    partition_date DATE;
    partition_name TEXT;
BEGIN
    partition_date := DATE_TRUNC('month', NEW.ts);
    partition_name := 'node_heartbeats_' || TO_CHAR(partition_date, 'YYYY_MM');
    EXECUTE format(
        'CREATE TABLE IF NOT EXISTS %I PARTITION OF node_heartbeats FOR VALUES FROM (%L) TO (%L)',
        partition_name, partition_date, partition_date + INTERVAL '1 month'
    );
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ================================================================
-- Table: service_mappings
-- Maps services (NAS instances) to their ingress configurations
-- ================================================================
CREATE TABLE service_mappings (
    service_name VARCHAR(64) PRIMARY KEY,
    description TEXT,
    -- which ingress capabilities are required
    required_capabilities TEXT[] DEFAULT '{"ingress"}',
    preferred_tags TEXT[] DEFAULT '{}',
    preferred_roles TEXT[] DEFAULT '{}',
    -- constraints
    max_load_pct INTEGER DEFAULT 90,
    min_health_score INTEGER DEFAULT 50,
    -- ports/protocols
    protocol VARCHAR(8) NOT NULL DEFAULT 'tcp',
    port_hint INTEGER,  -- preferred port
    port_range_min INTEGER,
    port_range_max INTEGER,
    -- how many backup entries to publish
    backup_count INTEGER DEFAULT 2,
    -- stability: min interval between ingress switches
    min_switch_interval_seconds INTEGER DEFAULT 60,
    -- metadata
    metadata JSONB DEFAULT '{}',
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_svc_enabled ON service_mappings(enabled);

-- ================================================================
-- Table: published_ingress
-- Current published ingress entries (active, authoritative state)
-- ================================================================
CREATE TABLE published_ingress (
    id BIGSERIAL PRIMARY KEY,
    service_name VARCHAR(64) NOT NULL REFERENCES service_mappings(service_name) ON DELETE CASCADE,
    node_id VARCHAR(64) NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    -- the public-facing host/domain clients should use
    public_host VARCHAR(255) NOT NULL,
    -- actual port on the node
    port INTEGER NOT NULL,
    protocol VARCHAR(8) NOT NULL DEFAULT 'tcp',
    -- priority: 0 = primary, >0 = backups
    priority INTEGER NOT NULL DEFAULT 0,
    -- timing
    ttl_seconds INTEGER NOT NULL DEFAULT 120,
    published_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    -- optional: signed token for verification
    token_hash VARCHAR(64),
    UNIQUE (service_name, node_id)
);

CREATE INDEX idx_pi_service ON published_ingress(service_name, priority);
CREATE INDEX idx_pi_node ON published_ingress(node_id);
CREATE INDEX idx_pi_expires ON published_ingress(expires_at);

-- ================================================================
-- Table: path_decisions
-- All egress/ingress path decisions for auditing and analysis
-- ================================================================
CREATE TABLE path_decisions (
    decision_id VARCHAR(64) PRIMARY KEY DEFAULT 'dec_' || SUBSTR(uuid_generate_v4()::TEXT, 1, 8),
    direction VARCHAR(8) NOT NULL CHECK (direction IN ('egress', 'ingress')),
    -- traffic/service info
    traffic_class VARCHAR(32),
    service_name VARCHAR(64),
    source_node_id VARCHAR(64),
    target_region VARCHAR(32),
    target_tags TEXT[],
    -- selected nodes
    selected_node VARCHAR(64) REFERENCES nodes(node_id),
    backup_nodes TEXT[] DEFAULT '{}',
    -- path info
    path_type VARCHAR(32),
    -- timing
    ttl_seconds INTEGER NOT NULL DEFAULT 60,
    decided_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ,
    -- decision quality
    selected_health_score INTEGER,
    selected_rtt_ms NUMERIC(8,2),
    selected_load_pct INTEGER,
    matched_policy_id VARCHAR(64),
    decision_score NUMERIC(6,2),
    -- hints
    hints JSONB DEFAULT '{}'
);

CREATE INDEX idx_pd_direction ON path_decisions(direction);
CREATE INDEX idx_pd_source ON path_decisions(source_node_id);
CREATE INDEX idx_pd_selected ON path_decisions(selected_node);
CREATE INDEX idx_pd_time ON path_decisions(decided_at DESC);
CREATE INDEX idx_pd_service ON path_decisions(service_name);

-- ================================================================
-- Table: policy_rules
-- Egress and ingress policy rules
-- ================================================================
CREATE TABLE policy_rules (
    rule_id VARCHAR(64) PRIMARY KEY,
    priority INTEGER NOT NULL DEFAULT 100 CHECK (priority >= 0),
    direction VARCHAR(8) NOT NULL CHECK (direction IN ('egress', 'ingress', 'both')),
    -- matching conditions
    match JSONB NOT NULL DEFAULT '{}',
    -- actions
    action JSONB NOT NULL DEFAULT '{}',
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    description TEXT,
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_policy_direction ON policy_rules(direction);
CREATE INDEX idx_policy_priority ON policy_rules(priority DESC);
CREATE INDEX idx_policy_enabled ON policy_rules(enabled);

-- ================================================================
-- Table: events
-- System events, alerts, state changes
-- ================================================================
CREATE TABLE events (
    event_id BIGSERIAL PRIMARY KEY,
    event_type VARCHAR(64) NOT NULL,
    severity VARCHAR(8) NOT NULL CHECK (severity IN (
        'debug', 'info', 'warning', 'error', 'critical'
    )),
    node_id VARCHAR(64) REFERENCES nodes(node_id) ON DELETE SET NULL,
    service_name VARCHAR(64),
    -- event specifics
    message TEXT NOT NULL,
    details JSONB DEFAULT '{}',
    ts TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_event_type ON events(event_type);
CREATE INDEX idx_event_node ON events(node_id);
CREATE INDEX idx_event_ts ON events(ts DESC);
CREATE INDEX idx_event_severity ON events(severity);

-- ================================================================
-- Table: manual_overrides
-- Admin manual interventions that persist and override auto logic
-- ================================================================
CREATE TABLE manual_overrides (
    override_id VARCHAR(64) PRIMARY KEY DEFAULT 'ovr_' || SUBSTR(uuid_generate_v4()::TEXT, 1, 8),
    target_type VARCHAR(32) NOT NULL CHECK (target_type IN (
        'node', 'service', 'ingress', 'egress'
    )),
    target_id VARCHAR(64) NOT NULL,
    action VARCHAR(32) NOT NULL CHECK (action IN (
        'disable_node', 'enable_node', 'force_primary', 'force_backup',
        'set_preference', 'clear_override'
    )),
    value JSONB DEFAULT '{}',
    reason TEXT,
    applied_by VARCHAR(64) DEFAULT 'admin',
    expires_at TIMESTAMPTZ,
    cleared_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_override_active ON manual_overrides(target_type, target_id)
    WHERE cleared_at IS NULL;
CREATE INDEX idx_override_expires ON manual_overrides(expires_at)
    WHERE expires_at IS NOT NULL AND cleared_at IS NULL;

-- ================================================================
-- Table: alert_rules
-- Configurable alert thresholds
-- ================================================================
CREATE TABLE alert_rules (
    rule_id VARCHAR(64) PRIMARY KEY,
    name VARCHAR(128) NOT NULL,
    metric VARCHAR(32) NOT NULL,
    condition VARCHAR(8) NOT NULL CHECK (condition IN ('gt', 'lt', 'eq', 'gte', 'lte')),
    threshold NUMERIC(10,4) NOT NULL,
    window_seconds INTEGER NOT NULL DEFAULT 60,
    severity VARCHAR(8) NOT NULL DEFAULT 'warning',
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    cooldown_seconds INTEGER NOT NULL DEFAULT 300,
    last_triggered_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_alert_enabled ON alert_rules(enabled);

-- ================================================================
-- Triggers & Helpers
-- ================================================================

-- Auto-update updated_at
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER t_nodes_updated_at BEFORE UPDATE ON nodes
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE TRIGGER t_svc_updated_at BEFORE UPDATE ON service_mappings
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE TRIGGER t_policy_updated_at BEFORE UPDATE ON policy_rules
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Record events on node state changes
CREATE OR REPLACE FUNCTION record_node_event()
RETURNS TRIGGER AS $$
BEGIN
    IF OLD.health_state IS DISTINCT FROM NEW.health_state THEN
        INSERT INTO events (event_type, severity, node_id, message, details)
        VALUES (
            'node_health_state_changed',
            CASE WHEN NEW.health_state = 'down' THEN 'error'
                 WHEN NEW.health_state = 'degraded' THEN 'warning'
                 WHEN NEW.health_state = 'healthy' THEN 'info'
                 ELSE 'info' END,
            NEW.node_id,
            format('Node %s health state: %s -> %s', NEW.node_id, OLD.health_state, NEW.health_state),
            jsonb_build_object(
                'old_state', OLD.health_state,
                'new_state', NEW.health_state,
                'health_score', NEW.health_score,
                'degraded_reasons', NEW.degraded_reasons
            )
        );
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER t_runtime_state_change AFTER UPDATE ON node_runtime
    FOR EACH ROW EXECUTE FUNCTION record_node_event();

-- ================================================================
-- Seed data: default policy rules
-- ================================================================
INSERT INTO policy_rules (rule_id, priority, direction, match, action, description) VALUES
(
    'default_egress_aggregation',
    50,
    'egress',
    '{"traffic_class": "bulk_sync"}',
    '{"preferred_roles": ["aggregation_primary", "aggregation_backup"], "fallback_roles": ["task_pool"]}',
    'bulk_sync traffic prefers aggregation nodes'
),
(
    'default_egress_realtime',
    80,
    'egress',
    '{"traffic_class": "realtime"}',
    '{"preferred_roles": ["aggregation_primary"], "fallback_roles": ["aggregation_backup"], "max_rtt_ms": 100}',
    'realtime traffic needs lowest latency'
),
(
    'default_ingress_nas',
    100,
    'ingress',
    '{"service_name_pattern": "^nas_"}',
    '{"required_capabilities": ["ingress"], "max_load_pct": 80}',
    'NAS services need ingress capability'
),
(
    'default_region_affinity',
    30,
    'egress',
    '{"target_region": "japan"}',
    '{"preferred_tags": ["asia"], "fallback_tags": []}',
    'Traffic to Japan prefers Asia-region nodes'
),
(
    'default_ingress_stability',
    200,
    'ingress',
    '{}',
    '{"min_switch_interval_seconds": 60}',
    'Global: minimum 60s between ingress switches for stability'
);

-- ================================================================
-- Seed data: default alert rules
-- ================================================================
INSERT INTO alert_rules (rule_id, name, metric, condition, threshold, severity, description) VALUES
('alert_node_down', 'Node Down', 'health_state', 'eq', 0, 'critical', 'Node reported down'),
('alert_high_cpu', 'High CPU', 'cpu_pct', 'gt', 90, 'warning', 'CPU usage above 90%'),
('alert_high_mem', 'High Memory', 'mem_pct', 'gt', 90, 'warning', 'Memory usage above 90%'),
('alert_high_packet_loss', 'Packet Loss', 'packet_loss_pct', 'gt', 5, 'warning', 'Packet loss above 5%'),
('alert_high_rtt', 'High Latency', 'rtt_ms', 'gt', 500, 'warning', 'RTT above 500ms'),
('alert_low_health_score', 'Low Health Score', 'health_score', 'lt', 50, 'warning', 'Health score below 50');
