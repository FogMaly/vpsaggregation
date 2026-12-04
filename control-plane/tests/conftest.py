"""Repository-wide pytest policy hooks.

Database tests intentionally skip when a disposable PostgreSQL URL is not
configured for a developer workstation.  CI sets
``VPSAGG_REQUIRE_DATABASE_TESTS=1`` so an accidental missing URL, connection
failure, or fixture skip cannot make the database gate look green.
"""

from __future__ import annotations

import os
from typing import Any

import pytest


_database_skips: list[str] = []


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[Any]):
    outcome = yield
    report = outcome.get_result()
    if (
        os.environ.get("VPSAGG_REQUIRE_DATABASE_TESTS") == "1"
        and report.skipped
        and item.get_closest_marker("database") is not None
    ):
        _database_skips.append(item.nodeid)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if not _database_skips:
        return
    terminal = session.config.pluginmanager.get_plugin("terminalreporter")
    if terminal is None:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        return
    terminal.write_sep("=", "database test gate")
    terminal.write_line(
        "database tests were skipped while VPSAGG_REQUIRE_DATABASE_TESTS=1:"
    )
    for nodeid in sorted(set(_database_skips)):
        terminal.write_line(f"  {nodeid}")
    session.exitstatus = pytest.ExitCode.TESTS_FAILED
