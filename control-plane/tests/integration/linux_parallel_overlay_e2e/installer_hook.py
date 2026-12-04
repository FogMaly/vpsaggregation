#!/usr/bin/env python3
"""Check that the isolated Linux namespace exists before one-use PAK delivery."""
from __future__ import annotations

import json
import subprocess
import sys


def _exists(container: str, path: str) -> bool:
    return subprocess.run(
        ["docker", "exec", container, "test", "-e", path],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0


def main() -> int:
    if len(sys.argv) != 4:
        return 2
    milestone, role, container = sys.argv[1:]
    # Both callbacks occur before Owner approval. The installer is intentionally
    # waiting and cannot create the namespace yet; the production script's
    # ordering test proves setup occurs after approval and before bootstrap.
    if milestone in {"started", "claimed"}:
        return 0

    namespace_exists = subprocess.run(
        [
            "docker",
            "exec",
            container,
            "sh",
            "-ec",
            "ip netns list | awk '{print $1}' | grep -Fxq vpsaggregation-overlay",
        ],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0
    marker_exists = _exists(container, "/etc/vpsagg/overlay-netns.env")
    port_socket_active = subprocess.run(
        [
            "docker",
            "exec",
            container,
            "systemctl",
            "is-active",
            "vpsaggregation-overlay-port.socket",
        ],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0

    if milestone != "finished":
        print(
            json.dumps(
                {
                    "error": "unsupported formal installer milestone",
                    "milestone": milestone,
                    "role": role,
                }
            ),
            file=sys.stderr,
        )
        return 2

    if not namespace_exists or not marker_exists or not port_socket_active:
        print(
            json.dumps(
                {
                    "error": "managed namespace was not ready before bootstrap delivery",
                    "milestone": milestone,
                    "role": role,
                    "namespace_exists": namespace_exists,
                    "marker_exists": marker_exists,
                    "port_socket_active": port_socket_active,
                }
            ),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
