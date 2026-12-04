from __future__ import annotations

import os
import signal
import socket
import subprocess
from pathlib import Path


SHIM = Path(__file__).with_name("systemctl-shim")


def test_timer_supervisor_runs_and_stops_oneshot(tmp_path: Path):
    state_dir = tmp_path / "run/vpsagg-systemctl"
    unit_dir = tmp_path / "etc/systemd/system"
    bin_dir = tmp_path / "bin"
    state_dir.mkdir(parents=True)
    unit_dir.mkdir(parents=True)
    bin_dir.mkdir()
    installed_shim = bin_dir / "systemctl"
    installed_shim.symlink_to(SHIM)
    heartbeat = tmp_path / "heartbeat"
    calls = tmp_path / "heartbeat.calls"
    heartbeat.write_text(
        f"#!/usr/bin/env bash\nprintf 'beat\\n' >>{str(calls)!r}\n",
        encoding="ascii",
    )
    heartbeat.chmod(0o755)
    (unit_dir / "vpsagg-node.service").write_text(
        f"[Service]\nEnvironment=VPSAGG_ENV_FILE=/tmp/test\nExecStart={heartbeat}\n",
        encoding="ascii",
    )
    (unit_dir / "vpsagg-node.timer").write_text(
        "[Timer]\nOnUnitActiveSec=1s\nUnit=vpsagg-node.service\n",
        encoding="ascii",
    )
    source = SHIM.read_text(encoding="utf-8")
    source = source.replace("STATE_DIR=/run/vpsagg-systemctl", f"STATE_DIR={state_dir}")
    source = source.replace("UNIT_DIR=/etc/systemd/system", f"UNIT_DIR={unit_dir}")
    installed_shim.unlink()
    installed_shim.write_text(source, encoding="utf-8")
    installed_shim.chmod(0o755)

    subprocess.run([installed_shim, "start", "vpsagg-node.timer"], check=True)
    try:
        subprocess.run(
            [
                "bash",
                "-ec",
                f"for _ in {{1..80}}; do test \"$(wc -l <{str(calls)!r} 2>/dev/null || true)\" -ge 2 && exit 0; sleep .05; done; exit 1",
            ],
            check=True,
            timeout=5,
        )
        subprocess.run([installed_shim, "is-active", "vpsagg-node.timer"], check=True)
    finally:
        subprocess.run([installed_shim, "stop", "vpsagg-node.timer"], check=True)
    stopped_count = calls.read_text(encoding="ascii").count("beat\n")
    subprocess.run(["sleep", "1.2"], check=True)
    assert calls.read_text(encoding="ascii").count("beat\n") == stopped_count


def test_udp_reservation_survives_installer_session_hup(tmp_path: Path):
    state_dir = tmp_path / "run/vpsagg-systemctl"
    unit_dir = tmp_path / "etc/systemd/system"
    bin_dir = tmp_path / "bin"
    state_dir.mkdir(parents=True)
    unit_dir.mkdir(parents=True)
    bin_dir.mkdir()
    installed_shim = bin_dir / "systemctl"
    installed_shim.symlink_to(SHIM)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    (unit_dir / "vpsaggregation-overlay-port.socket").write_text(
        "[Socket]\n"
        f"ListenDatagram=0.0.0.0:{port}\n",
        encoding="ascii",
    )
    source = SHIM.read_text(encoding="utf-8")
    source = source.replace("STATE_DIR=/run/vpsagg-systemctl", f"STATE_DIR={state_dir}")
    source = source.replace("UNIT_DIR=/etc/systemd/system", f"UNIT_DIR={unit_dir}")
    installed_shim.unlink()
    installed_shim.write_text(source, encoding="utf-8")
    installed_shim.chmod(0o755)

    subprocess.run([installed_shim, "start", "vpsaggregation-overlay-port.socket"], check=True)
    # `key_for` uses `tr -c` and deliberately leaves a separator underscore.
    supervisor_file = state_dir / "vpsaggregation-overlay-port.socket_.supervisor"
    supervisor = int(supervisor_file.read_text(encoding="ascii").strip())
    try:
        subprocess.run([installed_shim, "is-active", "vpsaggregation-overlay-port.socket"], check=True)
        os.kill(supervisor, signal.SIGHUP)
        subprocess.run(["sleep", "0.15"], check=True)
        subprocess.run([installed_shim, "is-active", "vpsaggregation-overlay-port.socket"], check=True)
    finally:
        subprocess.run([installed_shim, "stop", "vpsaggregation-overlay-port.socket"], check=True)
