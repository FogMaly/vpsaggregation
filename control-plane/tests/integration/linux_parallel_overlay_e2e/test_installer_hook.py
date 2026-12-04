from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace


HOOK_PATH = Path(__file__).with_name("installer_hook.py")
SPEC = importlib.util.spec_from_file_location("parallel_overlay_installer_hook", HOOK_PATH)
assert SPEC is not None and SPEC.loader is not None
HOOK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HOOK)


def _result(returncode: int) -> SimpleNamespace:
    return SimpleNamespace(returncode=returncode)


def test_finished_accepts_owned_ready_namespace(monkeypatch):
    monkeypatch.setattr(HOOK.sys, "argv", [str(HOOK_PATH), "finished", "provider", "node"])
    monkeypatch.setattr(HOOK, "_exists", lambda _container, _path: True)
    monkeypatch.setattr(HOOK.subprocess, "run", lambda *_args, **_kwargs: _result(0))

    assert HOOK.main() == 0


def test_finished_rejects_missing_namespace_or_marker(monkeypatch):
    monkeypatch.setattr(HOOK.sys, "argv", [str(HOOK_PATH), "finished", "provider", "node"])
    monkeypatch.setattr(HOOK, "_exists", lambda _container, _path: False)
    monkeypatch.setattr(HOOK.subprocess, "run", lambda *_args, **_kwargs: _result(0))

    assert HOOK.main() == 1


def test_preapproval_milestones_do_not_require_namespace(monkeypatch):
    monkeypatch.setattr(HOOK, "_exists", lambda *_args: (_ for _ in ()).throw(AssertionError))
    monkeypatch.setattr(
        HOOK.subprocess,
        "run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError),
    )
    for milestone in ("started", "claimed"):
        monkeypatch.setattr(
            HOOK.sys,
            "argv",
            [str(HOOK_PATH), milestone, "provider", "node"],
        )
        assert HOOK.main() == 0
