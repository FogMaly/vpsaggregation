"""Shared node policy for routing and serving file data."""
from __future__ import annotations

import json
import re


def node_roles(node) -> set[str]:
    raw_roles = f"{getattr(node, 'role', '') or ''},{getattr(node, 'roles', '') or ''}"
    return {role for role in re.split(r"[,;\s]+", raw_roles.lower()) if role}


_CN_EGRESS_OPT_IN_TAGS = frozenset({"allow_cn_egress"})
PRIVILEGED_NODE_TAGS = frozenset(
    {
        "allow_cn_egress",
        "upload_provider",
        "external_upload_provider",
        "reverse_relay",
        "no_egress",
    }
)


def strip_privileged_node_tags(raw_tags: str | None) -> str | None:
    """Remove admin-only authorization tags from untrusted self-registration payloads."""
    if raw_tags is None:
        return None
    text = str(raw_tags).strip()
    if not text:
        return None
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except ValueError:
            return None
        if not isinstance(parsed, dict):
            return None
        cleaned = {
            k: v
            for k, v in parsed.items()
            if str(k).strip().lower() not in PRIVILEGED_NODE_TAGS
        }
        return json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")) if cleaned else None
    kept: list[str] = []
    for raw_tok in re.split(r"[,;\s]+", text):
        tok = raw_tok.strip()
        if not tok:
            continue
        key = re.split(r"[:=]", tok, maxsplit=1)[0].strip().lower()
        if key in PRIVILEGED_NODE_TAGS:
            continue
        kept.append(tok)
    return ",".join(kept) if kept else None


def _parsed_tag_tokens(raw_tags: str) -> tuple[set[str], dict]:
    tags = str(raw_tags or "").strip().lower()
    if not tags:
        return set(), {}
    if tags.startswith("{"):
        try:
            tags_json = json.loads(tags)
        except ValueError:
            return set(), {}
        if not isinstance(tags_json, dict):
            return set(), {}
        truthy_keys = {
            str(k).strip().lower()
            for k, v in tags_json.items()
            if str(v).strip().lower() in {"1", "true", "yes", "on"}
        }
        return truthy_keys, tags_json
    tokens = {tok.strip().lower() for tok in re.split(r"[,;\s]+", tags) if tok.strip()}
    return tokens, {}


def node_egress_rejection(node) -> str | None:
    raw_tags = str(getattr(node, "tags", "") or "")
    tag_tokens, tags_json = _parsed_tag_tokens(raw_tags)

    if str(getattr(node, "region", "") or "").strip().upper() == "CN":
        if not (tag_tokens & _CN_EGRESS_OPT_IN_TAGS):
            return "cn_egress_forbidden"

    roles = node_roles(node)
    if "nas" in roles:
        return "storage_egress_forbidden"
    if roles & {"ingress_only", "no_egress"}:
        return "node_egress_forbidden"

    tags_lower = raw_tags.strip().lower()
    if tags_json:
        no_egress = str(tags_json.get("no_egress", "")).lower() in {"1", "true", "yes", "on"}
    else:
        no_egress = bool(
            re.search(
                r"(?:^|[,;\s])no_egress(?:\s*[:=]\s*(?:1|true|yes|on)|(?!\s*[:=]))(?=$|[,;\s])",
                tags_lower,
            )
        )
    return "node_egress_forbidden" if no_egress else None
