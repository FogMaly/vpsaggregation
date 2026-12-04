#!/usr/bin/env python3
"""Capture managed namespace evidence before the Consumer is revoked."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


def main() -> int:
    if len(sys.argv) != 2:
        return 2
    stage = sys.argv[1]
    if stage != "after_all_install":
        return 0
    verifier = os.environ.get("VPSAGG_PARALLEL_VERIFIER", "")
    output = Path(os.environ.get("VPSAGG_MANAGED_EVIDENCE_PATH", ""))
    containers = os.environ.get("VPSAGG_PARALLEL_CONTAINERS", "").split()
    if not verifier or not str(output) or len(containers) != 2:
        return 2
    command = [
        sys.executable,
        verifier,
        "managed",
        "--expected-control",
        "https://headscale-b:8443",
        "--dns-name",
        "headscale-b",
        "--https-url",
        "https://control:34213/health",
        "--ca-file",
        "/lab/ca.crt",
    ]
    for container in containers:
        command.extend(["--container", container])
    completed = subprocess.run(command, capture_output=True, text=True, timeout=120)
    if completed.returncode != 0:
        sys.stderr.write(completed.stderr or completed.stdout)
        return completed.returncode
    output.write_text(completed.stdout, encoding="utf-8")
    os.chmod(output, 0o600)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
