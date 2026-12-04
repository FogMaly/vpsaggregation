"""Orthogonal node traffic-mode (unlimited vs metered) and tier (L1-L4) policy."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Literal

TrafficMode = Literal["unlimited", "metered", "unknown"]

_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSY_VALUES = frozenset({"0", "false", "no", "off"})
_UNLIMITED_MODE_VALUES = frozenset({"unlimited", "unmetered", "infinite"})
_METERED_MODE_VALUES = frozenset({"metered", "limited", "quota", "capped"})
_LEGACY_COLON_KEYS = {
    "tier": "tier",
    "line": "line_tag",
    "quota": "monthly_quota_gb",
    "used_quota": "used_quota_gb",
    "rate": "rate_limit_mbps",
    "traffic_mode": "traffic_mode",
    "unlimited_traffic": "unlimited_traffic",
    "monthly_quota_gb": "monthly_quota_gb",
    "used_quota_gb": "used_quota_gb",
    "traffic_limit_bytes": "traffic_limit_bytes",
}
_COLON_PAIR_RE = re.compile(
    r"^(tier|line|quota|used_quota|rate|traffic_mode|unlimited_traffic|"
    r"monthly_quota_gb|used_quota_gb|traffic_limit_bytes)\s*:\s*(.+)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class NodeTierPolicy:
    """Parsed orthogonal node tier and traffic-quota policy."""

    tier: int = 1
    traffic_mode: TrafficMode = "unknown"
    monthly_quota_gb: float | None = None
    used_quota_gb: float = 0.0
    quota_exhausted: bool = False


def _clamp_tier(value: int) -> int:
    return max(1, min(4, value))


def _parse_tier_int(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return _clamp_tier(raw)
    if isinstance(raw, float):
        if not math.isfinite(raw):
            return None
        return _clamp_tier(int(raw))
    text = str(raw).strip()
    if not text:
        return None
    if text[0] in {"L", "l", "T", "t"} and len(text) > 1:
        text = text[1:].strip()
    try:
        return _clamp_tier(int(text))
    except ValueError:
        try:
            num = float(text)
            if math.isfinite(num):
                return _clamp_tier(int(num))
        except ValueError:
            return None
    return None


def _parse_non_negative_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        num = float(raw)
        return num if math.isfinite(num) and num >= 0.0 else None
    text = str(raw).strip()
    if not text:
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    return num if math.isfinite(num) and num >= 0.0 else None


def _parse_optional_bool(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int):
        if raw == 1:
            return True
        if raw == 0:
            return False
        return None
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if text in _TRUTHY_VALUES:
        return True
    if text in _FALSY_VALUES:
        return False
    return None


def _parse_kv_text(text: str) -> tuple[dict[str, Any], set[str]]:
    parsed: dict[str, Any] = {}
    bare_flags: set[str] = set()
    if not text:
        return parsed, bare_flags

    segments: list[str] = []
    for chunk in re.split(r"[;,\n]+", text):
        chunk = chunk.strip()
        if not chunk:
            continue
        if chunk.count("=") > 1 and ":" not in chunk:
            segments.extend(part.strip() for part in chunk.split() if part.strip())
        else:
            segments.append(chunk)

    for segment in segments:
        if "=" in segment:
            key, value = segment.split("=", 1)
            norm_key = key.strip().lower()
            if norm_key:
                parsed[norm_key] = value.strip()
            continue
        colon_match = _COLON_PAIR_RE.match(segment)
        if colon_match:
            raw_key = colon_match.group(1).strip().lower()
            mapped_key = _LEGACY_COLON_KEYS.get(raw_key, raw_key)
            parsed.setdefault(mapped_key, colon_match.group(2).strip())
            continue
        for token in segment.split():
            lowered = token.strip().lower()
            if lowered:
                bare_flags.add(lowered)

    return parsed, bare_flags


def parse_node_tags(raw_tags: str | dict[str, Any] | None) -> tuple[dict[str, Any], set[str]]:
    """Parse node.tags across JSON, semicolon KV, and legacy colon KV formats."""
    if raw_tags is None:
        return {}, set()
    if isinstance(raw_tags, dict):
        merged: dict[str, Any] = {}
        bare_flags: set[str] = set()
        legacy = raw_tags.get("legacy_tags")
        if isinstance(legacy, str) and legacy.strip():
            legacy_parsed, legacy_flags = _parse_kv_text(legacy.strip())
            merged.update(legacy_parsed)
            bare_flags.update(legacy_flags)
        for key, value in raw_tags.items():
            if key == "legacy_tags":
                continue
            merged[str(key).strip().lower()] = value
        return merged, bare_flags

    text = str(raw_tags).strip()
    if not text:
        return {}, set()

    if text.startswith("{") and text.endswith("}"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return parse_node_tags(obj)
        except ValueError:
            pass

    return _parse_kv_text(text)


def parse_node_tier_policy(node_or_tags: Any) -> NodeTierPolicy:
    """Extract orthogonal node tier (L1-L4) and traffic-mode policy from a node or raw tags."""
    if node_or_tags is None or isinstance(node_or_tags, (str, dict)):
        raw_tags = node_or_tags
        raw_priority = None
    else:
        raw_tags = getattr(node_or_tags, "tags", None)
        raw_priority = getattr(node_or_tags, "priority", None)

    parsed, bare_flags = parse_node_tags(raw_tags)

    parsed_tier = _parse_tier_int(parsed.get("tier"))
    tier = parsed_tier if parsed_tier is not None else 1

    priority_val = 0
    if raw_priority is not None and not isinstance(raw_priority, bool):
        try:
            priority_val = int(raw_priority)
        except (TypeError, ValueError):
            priority_val = 0
    if priority_val > 0 and tier <= 1:
        # Console "高级节点" toggle sets node.priority > 0 (100 for premium toggle, 20+ for benchmark L2+).
        # Treat any priority > 0 node as at least L2 (or L3 when priority >= 100) so routine T1 / relay-v2
        # traffic never routes through premium nodes even when tags omit tier or carry legacy tier=1.
        tier = 3 if priority_val >= 100 else 2

    monthly_quota_gb = _parse_non_negative_float(
        parsed.get("monthly_quota_gb")
        if "monthly_quota_gb" in parsed
        else parsed.get("quota")
    )
    traffic_limit_bytes = _parse_non_negative_float(parsed.get("traffic_limit_bytes"))
    if monthly_quota_gb is None and traffic_limit_bytes is not None:
        monthly_quota_gb = (
            0.0 if traffic_limit_bytes == 0.0 else traffic_limit_bytes / float(1024**3)
        )

    used_quota_gb = _parse_non_negative_float(parsed.get("used_quota_gb"))
    if used_quota_gb is None:
        used_quota_gb = 0.0

    traffic_mode: TrafficMode = "unknown"
    explicit_mode_raw = parsed.get("traffic_mode")
    if explicit_mode_raw is not None:
        normalized_mode = str(explicit_mode_raw).strip().lower()
        if normalized_mode in _UNLIMITED_MODE_VALUES:
            traffic_mode = "unlimited"
        elif normalized_mode in _METERED_MODE_VALUES:
            traffic_mode = "metered"

    if traffic_mode == "unknown" and "unlimited_traffic" in parsed:
        explicit_unlimited = _parse_optional_bool(parsed.get("unlimited_traffic"))
        if explicit_unlimited is True:
            traffic_mode = "unlimited"
        elif explicit_unlimited is False:
            traffic_mode = "metered"

    if traffic_mode == "unknown":
        if bare_flags & {"unlimited", "unlimited_traffic", "unmetered"}:
            traffic_mode = "unlimited"
        elif monthly_quota_gb is not None:
            traffic_mode = "unlimited" if monthly_quota_gb == 0.0 else "metered"
        elif traffic_limit_bytes is not None:
            traffic_mode = "unlimited" if traffic_limit_bytes == 0.0 else "metered"

    quota_exhausted = (
        traffic_mode == "metered"
        and monthly_quota_gb is not None
        and monthly_quota_gb > 0.0
        and used_quota_gb >= monthly_quota_gb
    )

    return NodeTierPolicy(
        tier=tier,
        traffic_mode=traffic_mode,
        monthly_quota_gb=monthly_quota_gb,
        used_quota_gb=used_quota_gb,
        quota_exhausted=quota_exhausted,
    )


def is_premium_node(node_or_tags: Any, policy: NodeTierPolicy | None = None) -> bool:
    """Return True when a node is marked as 高级节点 (priority > 0) or higher tier (L2-L4)."""
    eff = policy if policy is not None else parse_node_tier_policy(node_or_tags)
    if eff.tier > 1:
        return True
    if node_or_tags is None or isinstance(node_or_tags, (str, dict)):
        return False
    raw_priority = getattr(node_or_tags, "priority", None)
    if raw_priority is None or isinstance(raw_priority, bool):
        return False
    try:
        return int(raw_priority) > 0
    except (TypeError, ValueError):
        return False


def resolve_request_max_node_tier(
    request_priority: int = 0,
    constraints: dict[str, Any] | None = None,
) -> int:
    """Resolve the maximum allowed node tier (1..4) fail-closed from constraints or priority."""
    if isinstance(constraints, dict):
        explicit_levels: list[int] = []
        for key in ("max_node_tier", "task_level"):
            if key in constraints and constraints[key] is not None:
                parsed_level = _parse_tier_int(constraints[key])
                # Fail-closed to T1 if an explicit constraint key is malformed.
                explicit_levels.append(parsed_level if parsed_level is not None else 1)
        if explicit_levels:
            return min(explicit_levels)

    priority_value = 0
    if request_priority is not None and not isinstance(request_priority, bool):
        try:
            priority_value = int(request_priority)
        except (TypeError, ValueError):
            priority_value = 0

    if priority_value >= 95:
        return 4
    if priority_value >= 80:
        return 3
    if priority_value >= 50:
        return 2
    return 1
