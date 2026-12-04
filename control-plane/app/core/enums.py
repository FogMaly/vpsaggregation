"""
Enum definitions for the control plane matching PostgreSQL schema.
"""
from __future__ import annotations

from enum import Enum


class NodeRole(str, Enum):
    """Role of a VPS node."""
    OMR_EDGE = "omr_edge"
    AGGREGATION_PRIMARY = "aggregation_primary"
    AGGREGATION_BACKUP = "aggregation_backup"
    TASK_POOL = "task_pool"
    INGRESS_ONLY = "ingress_only"
    MANAGEMENT = "management"


class NodeCapability(str, Enum):
    """Capabilities of a VPS node."""
    AGGREGATION = "aggregation"
    INGRESS = "ingress"
    EGRESS = "egress"
    NAT_FORWARD = "nat_forward"
    WG_MANAGEMENT = "wg_management"


class NodeStatus(str, Enum):
    """Status of a VPS node."""
    DRAFT = "draft"
    ACTIVE = "healthy"
    ENABLED = "enabled"
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    DOWN = "down"
    OFFLINE = "down"
    DRAINING = "draining"
    MAINTENANCE = "draining"
    DISABLED = "disabled"


class ServiceStatus(str, Enum):
    """Status of a service on a node."""
    UP = "up"
    DOWN = "down"
    DEGRADED = "degraded"
    UNKNOWN = "unknown"


class EventSeverity(str, Enum):
    """Severity of an event."""
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class EventType(str, Enum):
    """Types of system events."""
    NODE_UP = "node_up"
    NODE_DOWN = "node_down"
    NODE_STATUS_CHANGE = "node_status_change"
    NODE_DEGRADED = "node_degraded"
    NODE_HEALTHY = "node_healthy"
    PATH_CHANGED = "path_changed"
    INGRESS_UPDATE = "ingress_update"
    INGRESS_ROTATED = "ingress_rotated"
    MANUAL_OVERRIDE_APPLIED = "manual_override_applied"
    HEARTBEAT_TIMEOUT = "heartbeat_timeout"
    SELECTOR_NO_CANDIDATE = "selector_no_candidate"
    POLICY_EVALUATED = "policy_evaluated"
    CLEANUP_RUN = "cleanup_run"
    SYSTEM_STARTUP = "system_startup"
    SYSTEM_SHUTDOWN = "system_shutdown"
    CLIENT_COMMAND_CREATED = "client_command_created"
    CLIENT_COMMAND_FINISHED = "client_command_finished"
    CLIENT_TRANSFER_CREATED = "client_transfer_created"
    RELAY_DRAINED = "relay_drained"
    RELAY_UNDRAINED = "relay_undrained"
    RELAY_POLICY_UPDATED = "relay_policy_updated"


class Direction(str, Enum):
    """Direction of traffic."""
    EGRESS = "egress"
    INGRESS = "ingress"


class TrafficClass(str, Enum):
    """Traffic class for QoS."""
    BULK_SYNC = "bulk_sync"
    MULTI_TASK = "multi_task"
    INTERACTIVE = "interactive"
    BACKUP_JOB = "backup_job"
    REAL_TIME = "real_time"
    DEFAULT = "default"


class RuntimeStatus(str, Enum):
    """Runtime state for traffic routing entries."""
    ACTIVE = "active"
    STANDBY = "standby"
    DISABLED = "disabled"


class DecisionType(str, Enum):
    """Decision categories produced by the control plane."""
    PATH_SELECTION = "path_selection"
    FAILOVER = "failover"
    MANUAL_OVERRIDE = "manual_override"


class IngressStatus(str, Enum):
    """Publication state for ingress entries."""
    PENDING = "pending"
    PUBLISHED = "published"
    DISABLED = "disabled"
