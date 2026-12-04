#!/usr/bin/env python3
"""Emit non-secret evidence from a real tailscaled LocalAPI socket."""
from __future__ import annotations

import argparse
import json

from app.agent.tailscale_localapi import TailscaleLocalAPI


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-peer-id", required=True)
    parser.add_argument("--peer-id", required=True)
    parser.add_argument("--peer-address", required=True)
    args = parser.parse_args()

    client = TailscaleLocalAPI()
    status = client.status(expected_self_peer_id=args.self_peer_id)
    peer = client.whois(args.peer_address, expected_peer_id=args.peer_id)
    print(
        json.dumps(
            {
                "backend_state": status.backend_state,
                "self_peer_id": status.self_peer_id,
                "self_addresses": list(status.addresses),
                "peer_id": peer.peer_id,
                "peer_address": peer.address,
            },
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
