#!/usr/bin/env python3
"""Render install commands for draft nodes without printing tokens unless requested."""
from __future__ import annotations

import argparse
import json
import shlex
import sys
import urllib.request


def fetch_nodes(base_url: str) -> list[dict]:
    with urllib.request.urlopen(f"{base_url.rstrip('/')}/nodes/?limit=1000", timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def mask_token(token: str) -> str:
    if len(token) <= 10:
        return "***"
    return f"{token[:4]}***{token[-4:]}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Render VPSAggregation draft-node install commands")
    parser.add_argument("--base-url", default="http://127.0.0.1:34011", help="Control plane local API URL")
    parser.add_argument("--public-url", default="https://vps.fogidc.com", help="Public control plane URL used by VPS")
    parser.add_argument("--include-tokens", action="store_true", help="Print real node tokens")
    parser.add_argument("--status", default="draft", help="Node status to render")
    args = parser.parse_args()

    nodes = fetch_nodes(args.base_url)
    selected = [node for node in nodes if node.get("status") == args.status]
    print("#!/usr/bin/env bash")
    print(f"# Generated {len(selected)} install commands for status={args.status}")
    print("# Run each line on the matching VPS as root.")
    print("")
    for node in sorted(selected, key=lambda item: (item.get("region") or "", item.get("name") or "")):
        token = node.get("access_token") or ""
        rendered_token = token if args.include_tokens else mask_token(token)
        command = " ".join([
            "curl -fsSL",
            shlex.quote(f"{args.public_url.rstrip('/')}/install-node.sh"),
            "| sudo bash -s --",
            "-e",
            shlex.quote(f"{args.public_url.rstrip('/')}/api"),
            "-t",
            shlex.quote(rendered_token),
        ])
        print(f"# {node.get('region') or '--'} | {node.get('ip_address') or '--'} | {node.get('name')} | node_id={node['node_id']}")
        print(command)
        print("")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
