#!/usr/bin/env python3
"""Render the exact installer prefix containing the Linux netns lifecycle."""
from __future__ import annotations

import sys

from app.api.routes.install import INSTALL_SCRIPT


def main() -> int:
    marker = "\n\nremove_cron_entry() {"
    if marker not in INSTALL_SCRIPT:
        return 1
    prefix = INSTALL_SCRIPT.split(marker, 1)[0]
    if "setup_linux_isolated_overlay() {" not in prefix:
        return 1
    if "teardown_linux_isolated_overlay() {" not in prefix:
        return 1
    sys.stdout.write(prefix)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
