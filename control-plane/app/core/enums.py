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
    ENABLED = "enabled"
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    DOWN = "down"
    DRAINING = "draining"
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
    NODE_DEGRADED = "node_degraded"
    NODE_HEALTHY = "node_healthy"
    PATH_CHANGED = "path_changed"
    INGRESS_ROTATED = "ingress_rotated"
    MANUAL_OVERRIDE_APPLIED = "manual_override_applied"
    HEARTBEAT_TIMEOUT = "heartbeat_timeout"
    SELECTOR_NO_CANDIDATE = "selector_no_candidate"
    POLICY_EVALUATED = "policy_evaluated"
    SYSTEM_STARTUP = "system_startup"
    SYSTEM_SHUTDOWN = "system_shutdown"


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


# Legacy aliases for backward compatibility
RuntimeStatus = NodeStatus
DecisionType = EventType
IngressStatus = NodeStatus
