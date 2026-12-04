#!/usr/bin/env python3
"""Apply the login gate's SSH openings (and, optionally, its bans) to nftables. Runs as root.

The gate (DynamicUser) writes ssh-allow.json and bans.json into its state directory.
This rebuilds one table atomically:
  * SSH port: established flows stay up; new connections only from opened sources;
  * web port (optional, direct-HTTPS layout only): new connections from banned sources drop.
nft expires each element on its own, so an opening closes on time even if no sync runs.
Usage: fognas_ssh_gate_sync.py --ssh-port 42 [--web-port 5001] [--state DIR] [--dry-run]
"""
from __future__ import annotations

import argparse
import ipaddress
import json
from pathlib import Path
import subprocess
import sys
import time

TABLE = "fognas_ssh_gate"
MAX_TIMEOUT = 7 * 86400


def load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def elements(pairs) -> str:
    return ", ".join(f"{net} timeout {min(MAX_TIMEOUT, max(1, int(left)))}s" for net, left in pairs)


def build(
    state: Path,
    ssh_port: int,
    web_port: int | None,
    now: float,
    exempt_ifaces: tuple[str, ...] = ("lo", "tailscale0"),
) -> str:
    allow4, allow6, ban4, ban6 = [], [], [], []
    for entry in load(state / "ssh-allow.json").get("entries", []):
        try:
            ip = ipaddress.ip_address(str(entry.get("ip", "")))
            left = float(entry.get("until", 0)) - now
        except (ValueError, TypeError):
            continue
        if left > 0:
            (allow4 if ip.version == 4 else allow6).append((ip, left))
    if web_port:
        for source, entry in load(state / "bans.json").items():
            try:
                net = ipaddress.ip_network(source, strict=False)
                left = float(entry.get("until", 0)) - now
            except (ValueError, TypeError, AttributeError):
                continue
            if left > 0:
                (ban4 if net.version == 4 else ban6).append((net, left))

    def set_block(name, kind, items, interval=False):
        flags = "interval, timeout" if interval else "timeout"
        body = f"        set {name} {{ type {kind}; flags {flags};"
        if items:
            body += f" elements = {{ {elements(items)} }};"
        return body + " }\n"

    rules = [
        *(f'        iifname "{iface}" accept' for iface in exempt_ifaces if iface),
        f"        tcp dport {ssh_port} ct state established,related accept",
        f"        tcp dport {ssh_port} ip saddr @allow4 accept",
        f"        tcp dport {ssh_port} ip6 saddr @allow6 accept",
        f"        tcp dport {ssh_port} drop",
    ]
    if web_port:
        rules += [
            f"        tcp dport {web_port} ct state new ip saddr @ban4 drop",
            f"        tcp dport {web_port} ct state new ip6 saddr @ban6 drop",
        ]
    return (
        f"table inet {TABLE}\n"
        f"delete table inet {TABLE}\n"
        f"table inet {TABLE} {{\n"
        + set_block("allow4", "ipv4_addr", allow4)
        + set_block("allow6", "ipv6_addr", allow6)
        + (set_block("ban4", "ipv4_addr", ban4, True) + set_block("ban6", "ipv6_addr", ban6, True) if web_port else "")
        + "    chain input {\n        type filter hook input priority -140; policy accept;\n"
        + "\n".join(rules)
        + "\n    }\n}\n"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ssh-port", type=int, required=True)
    parser.add_argument("--web-port", type=int)
    parser.add_argument("--state", type=Path, default=Path("/var/lib/private/fognas-nas-login"))
    parser.add_argument("--exempt-ifaces", default="lo,tailscale0")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    exempt = tuple(item.strip() for item in args.exempt_ifaces.split(",") if item.strip())
    script = build(args.state, args.ssh_port, args.web_port, time.time(), exempt_ifaces=exempt)
    if args.dry_run:
        sys.stdout.write(script)
        return 0
    subprocess.run(["nft", "-c", "-f", "-"], input=script.encode(), check=True)
    subprocess.run(["nft", "-f", "-"], input=script.encode(), check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
