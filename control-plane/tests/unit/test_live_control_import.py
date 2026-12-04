from types import SimpleNamespace

import pytest

from app.services.live_control_import_service import match_live_nodes, validate_source_tokens


def target(node_id: str, name: str, ip: str):
    return SimpleNamespace(node_id=node_id, name=name, ip_address=ip)


def source(node_id: str, name: str, ip: str, token: str):
    return {"node_id": node_id, "name": name, "ip_address": ip, "access_token": token}


def test_matches_in_identity_priority_order_without_reusing_targets():
    targets = [
        target("same-id", "Node A", "192.0.2.1"),
        target("new-b", "Node B", "192.0.2.2"),
        target("new-c", "Node C", "192.0.2.30"),
    ]
    result = match_live_nodes(
        [
            source("same-id", "renamed", "192.0.2.99", "a"),
            source("old-b", "renamed-b", "192.0.2.2", "b"),
            source("old-c", "Node C", "192.0.2.3", "c"),
        ],
        targets,
    )

    assert [match.strategy for match in result.matches] == ["node_id", "ip_address", "unique_name"]
    assert [match.target.node_id for match in result.matches] == ["same-id", "new-b", "new-c"]
    assert result.unmatched_source == []


def test_duplicate_names_are_not_used_as_identity():
    result = match_live_nodes(
        [source("old-a", "duplicate", "192.0.2.1", "a")],
        [target("new-a", "duplicate", "192.0.2.2"), target("new-b", "duplicate", "192.0.2.3")],
    )
    assert result.matches == []
    assert len(result.unmatched_source) == 1


@pytest.mark.parametrize(
    "tokens",
    [["", "b"], ["same", "same"], ["x" * 129, "b"]],
)
def test_rejects_unsafe_source_tokens(tokens):
    matches = match_live_nodes(
        [
            source("a", "A", "192.0.2.1", tokens[0]),
            source("b", "B", "192.0.2.2", tokens[1]),
        ],
        [target("a", "A", "192.0.2.1"), target("b", "B", "192.0.2.2")],
    ).matches
    with pytest.raises(ValueError):
        validate_source_tokens(matches)
