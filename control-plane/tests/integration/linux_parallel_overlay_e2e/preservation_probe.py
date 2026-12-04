#!/usr/bin/env python3
"""Driver callback that checks the operator-owned default Overlay in the lab."""
from __future__ import annotations

import os
import subprocess
import sys


def main() -> int:
    if len(sys.argv) != 2:
        return 2
    baseline_dir = os.environ.get("VPSAGG_PARALLEL_BASELINE_DIR", "")
    containers = os.environ.get("VPSAGG_PARALLEL_CONTAINERS", "").split()
    verifier = os.environ.get("VPSAGG_PARALLEL_VERIFIER", "")
    if not baseline_dir or not containers or not verifier:
        return 2
    command = [
        sys.executable,
        verifier,
        "check",
        "--baseline-dir",
        baseline_dir,
        "--stage",
        sys.argv[1],
    ]
    for container in containers:
        command.extend(["--container", container])
    completed = subprocess.run(command, check=False)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
