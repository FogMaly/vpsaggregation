"""Match nodes from a live legacy VPSAggregation control plane.

This module deliberately handles identity matching only.  The caller decides
which fields may be copied; in particular, stale heartbeat timestamps are not
treated as proof that a node is connected to the destination control plane.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable

from app.models.node import NodeORM


@dataclass(frozen=True)
class LiveNodeMatch:
    source: dict[str, Any]
    target: NodeORM
    strategy: str


@dataclass(frozen=True)
class LiveNodeMatchResult:
    matches: list[LiveNodeMatch]
    unmatched_source: list[dict[str, Any]]


def match_live_nodes(
    source_nodes: Iterable[dict[str, Any]],
    target_nodes: Iterable[NodeORM],
) -> LiveNodeMatchResult:
    """Match each source once using node id, IP, then an unambiguous name."""
    sources = list(source_nodes)
    targets = list(target_nodes)
    source_name_counts = Counter(_text(node.get("name")) for node in sources)
    target_name_counts = Counter(_text(node.name) for node in targets)

    available = {id(node): node for node in targets}
    matches: list[LiveNodeMatch] = []
    unmatched: list[dict[str, Any]] = []

    for source in sources:
        candidate = _unique_target(
            available.values(), "node_id", _text(source.get("node_id"))
        )
        strategy = "node_id"
        if candidate is None:
            candidate = _unique_target(
                available.values(), "ip_address", _text(source.get("ip_address"))
            )
            strategy = "ip_address"
        if candidate is None:
            name = _text(source.get("name"))
            if name and source_name_counts[name] == 1 and target_name_counts[name] == 1:
                candidate = _unique_target(available.values(), "name", name)
            strategy = "unique_name"

        if candidate is None:
            unmatched.append(source)
            continue
        matches.append(LiveNodeMatch(source=source, target=candidate, strategy=strategy))
        available.pop(id(candidate), None)

    return LiveNodeMatchResult(matches=matches, unmatched_source=unmatched)


def validate_source_tokens(matches: Iterable[LiveNodeMatch]) -> None:
    """Reject missing, oversized, or duplicate source node tokens."""
    tokens = [_text(match.source.get("access_token")) for match in matches]
    if any(not token for token in tokens):
        raise ValueError("every matched source node must have an access token")
    if any(len(token) > 128 for token in tokens):
        raise ValueError("source node access token exceeds the database limit")
    if len(tokens) != len(set(tokens)):
        raise ValueError("source node access tokens must be unique")


def _unique_target(nodes: Iterable[NodeORM], field: str, value: str) -> NodeORM | None:
    if not value:
        return None
    found = [node for node in nodes if _text(getattr(node, field, "")) == value]
    return found[0] if len(found) == 1 else None


def _text(value: Any) -> str:
    return str(value or "").strip()
