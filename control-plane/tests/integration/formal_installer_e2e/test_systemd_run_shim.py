from __future__ import annotations

import subprocess
from pathlib import Path


FORMAL_DIR = Path(__file__).resolve().parent
SHARED_SHIM = (
    FORMAL_DIR.parent / "linux_parallel_overlay_e2e" / "systemd-run-shim"
)


def test_formal_harness_installs_the_shared_systemd_run_shim() -> None:
    run_script = (FORMAL_DIR / "run.sh").read_text(encoding="utf-8")
    dockerfile = (FORMAL_DIR / "Dockerfile").read_text(encoding="utf-8")

    assert (
        'cp "$SCRIPT_DIR/../linux_parallel_overlay_e2e/systemd-run-shim" '
        '"$WORK_DIR/build/systemd-run-shim"'
    ) in run_script
    assert "COPY systemd-run-shim /usr/local/bin/systemd-run" in dockerfile
    assert "/usr/local/bin/systemd-run" in dockerfile


def test_shared_systemd_run_shim_executes_the_overlay_capability_probe() -> None:
    result = subprocess.run(
        [
            SHARED_SHIM,
            "--wait",
            "--pipe",
            "--quiet",
            "--property=Type=oneshot",
            "-p",
            "NetworkNamespacePath=/proc/1/ns/net",
            "/bin/sh",
            "-c",
            "printf systemd-run-shim-ok",
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    assert result.stdout == "systemd-run-shim-ok"
    assert result.stderr == ""


def test_shared_systemd_run_shim_rejects_an_empty_command() -> None:
    result = subprocess.run(
        [SHARED_SHIM, "--wait", "--pipe", "--quiet"],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr == ""
