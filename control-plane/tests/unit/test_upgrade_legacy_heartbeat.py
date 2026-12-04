"""Tests for the recoverable generic heartbeat-only upgrade."""
from __future__ import annotations

import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from types import SimpleNamespace

import pytest

from scripts import upgrade_legacy_heartbeat_local_root as target


NODE_ID = "komari-b03c2780"


def _runner_namespace() -> dict[str, object]:
    namespace: dict[str, object] = {
        "__file__": "/managed/heartbeat-runner.py",
        "__name__": "heartbeat_runner_test",
    }
    exec(compile(target.RUNNER_SOURCE, "<heartbeat-runner>", "exec"), namespace)
    return namespace


def _service(*, bounded: bool = False) -> bytes:
    suffix = ""
    if bounded:
        suffix = (
            "TimeoutStartSec=420s\n"
            "TimeoutStopSec=15s\n"
            "KillMode=control-group\n"
        )
    return (
        "[Unit]\n"
        "Description=VPSAggregation node heartbeat\n"
        "Wants=network-online.target\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "Environment=VPSAGG_ENV_FILE=/etc/vpsagg/node.env\n"
        "ExecStart=/usr/local/bin/vpsagg-heartbeat\n"
        + suffix
    ).encode("ascii")


def _timer(interval: int = 15) -> bytes:
    return (
        "[Unit]\n"
        "Description=Run VPSAggregation node heartbeat periodically\n\n"
        "[Timer]\n"
        "OnBootSec=15s\n"
        f"OnUnitActiveSec={interval}s\n"
        "Unit=vpsagg-node.service\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    ).encode("ascii")


def _write(path: Path, payload: bytes, mode: int) -> None:
    path.write_bytes(payload)
    path.chmod(mode)
    os.chown(path, 0, 0)


def _configure_runner_paths(runner: dict[str, object], tmp_path: Path) -> dict[str, Path]:
    etc = tmp_path / "etc-vpsagg"
    binary = tmp_path / "bin"
    systemd = tmp_path / "systemd"
    state = tmp_path / "state"
    for path, mode in ((etc, 0o700), (binary, 0o755), (systemd, 0o755), (state, 0o700)):
        path.mkdir(mode=mode)
        os.chown(path, 0, 0)
    paths = {
        "env": etc / "node.env",
        "heartbeat": binary / "vpsagg-heartbeat",
        "service": systemd / "vpsagg-node.service",
        "timer": systemd / "vpsagg-node.timer",
        "state": state,
        "transaction": state / "transaction-v3.json",
        "marker": state / "result-v3.json",
    }
    runner["ENV"] = paths["env"]
    runner["HEARTBEAT_PATH"] = paths["heartbeat"]
    runner["SERVICE"] = paths["service"]
    runner["TIMER"] = paths["timer"]
    runner["STATE"] = paths["state"]
    runner["TRANSACTION"] = paths["transaction"]
    runner["MARKER"] = paths["marker"]
    return paths


def test_task_pair_is_bounded_deterministic_and_secret_free() -> None:
    launch = target.upgrade_command(NODE_ID, "launch", 1)
    attest = target.upgrade_command(NODE_ID, "attest", 1)

    assert len(launch.encode("utf-8")) <= 4000
    assert len(attest.encode("utf-8")) <= 4000
    assert target.RUNNER_SHA256 in launch
    assert target.RUNNER_NAME in launch
    assert "--proto '=https'" in launch
    assert '. "$e"' not in launch
    assert "source $e" not in launch
    assert "NODE_TOKEN=" not in launch
    assert target.task_id_for_node(NODE_ID, "launch", 1) != target.task_id_for_node(
        NODE_ID, "attest", 1
    )
    assert target.task_id_for_node(NODE_ID, "launch", 1) != target.task_id_for_node(
        NODE_ID, "launch", 2
    )
    with pytest.raises(ValueError):
        target.task_id_for_node("node/escape", "launch", 1)


def test_runner_compiles_and_never_recursively_starts_heartbeat_service() -> None:
    compile(target.RUNNER_SOURCE, "<heartbeat-upgrade-runner>", "exec")
    assert hashlib.sha256(target.RUNNER_SOURCE.encode()).hexdigest() == target.RUNNER_SHA256
    assert "transaction-v3.json" in target.RUNNER_SOURCE
    assert "restore_transaction()" in target.RUNNER_SOURCE
    assert "fcntl.LOCK_EX|fcntl.LOCK_NB" in target.RUNNER_SOURCE
    assert 'run_systemctl("daemon-reload")' in target.RUNNER_SOURCE
    assert re.search(
        r"systemctl[^\n]*(?:start|restart|enable)[^\n]*vpsagg-node",
        target.RUNNER_SOURCE,
    ) is None
    assert "systemctl start vpsagg-node.service" not in target.RUNNER_SOURCE
    assert "systemctl restart vpsagg-node.service" not in target.RUNNER_SOURCE
    assert "systemctl enable vpsagg-node" not in target.RUNNER_SOURCE
    assert "start_new_session=True" in target.RUNNER_SOURCE
    assert "os.killpg(process.pid,signal.SIGTERM)" in target.RUNNER_SOURCE
    assert "os.killpg(process.pid,signal.SIGKILL)" in target.RUNNER_SOURCE


@pytest.mark.skipif(os.geteuid() != 0, reason="runner publication requires root metadata")
def test_stage_runner_recovers_interrupted_hard_link_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bootstrap = tmp_path / "bootstrap"
    bootstrap.mkdir(mode=0o755)
    os.chown(bootstrap, 0, 0)
    monkeypatch.setattr(target, "BOOTSTRAP_DIR", bootstrap)
    final = bootstrap / target.RUNNER_NAME
    orphan = bootstrap / f".{target.RUNNER_NAME}.{'a' * 32}.tmp"
    _write(final, target.RUNNER_SOURCE.encode("utf-8"), 0o644)
    os.link(final, orphan)
    assert final.stat().st_nlink == 2

    target.stage_runner()

    assert final.read_text(encoding="utf-8") == target.RUNNER_SOURCE
    assert final.stat().st_nlink == 1
    assert not orphan.exists()


def test_attestation_is_not_queued_until_launch_is_terminal() -> None:
    source = inspect.getsource(target.queue)
    assert "session.add_all" not in source
    assert source.index('launch.status != "finished"') < source.index("session.add(attest)")
    assert source.index("node.agent_version != REQUIRED_AGENT_VERSION") < source.index(
        "session.add(attest)"
    )
    assert source.index("node.last_heartbeat_at < launch.finished_at") < source.index(
        "session.add(attest)"
    )


def test_runner_strictly_parses_managed_environment(tmp_path: Path) -> None:
    runner = _runner_namespace()
    env = tmp_path / "node.env"
    _write(
        env,
        (
            "CONTROL_PLANE_URL=https://n.fogidc.com/api\n"
            "NODE_TOKEN=vpsnode.v1.abcdefghijklmnopqrstuvwxyz012345\n"
            "NODE_API_KEY=vpsnode.v1.abcdefghijklmnopqrstuvwxyz012345\n"
            f"NODE_ID={NODE_ID}\n"
            "NODE_NAME=\u8377\u5170\\ Delux#1~backup\n"
            "NODE_REGION=NL\n"
            "NODE_IP=203.0.113.10\n"
            "NODE_PLATFORM=linux\n"
            "REMOTE_EXEC_RESULT_DIR=/etc/vpsagg/remote-exec-results\n"
        ).encode("utf-8"),
        0o600,
    )

    values = runner["parse_env"](env, NODE_ID)
    assert values["NODE_NAME"] == "\u8377\u5170 Delux#1~backup"
    assert values["CONTROL_PLANE_URL"] == "https://n.fogidc.com/api"

    legacy_payload = env.read_text(encoding="utf-8").replace(
        "REMOTE_EXEC_RESULT_DIR=/etc/vpsagg/remote-exec-results\n",
        "",
    )
    _write(env, legacy_payload.encode("utf-8"), 0o600)
    values = runner["parse_env"](env, NODE_ID)
    assert values["REMOTE_EXEC_RESULT_DIR"] == "/etc/vpsagg/remote-exec-results"

    _write(
        env,
        (
            legacy_payload
            + "REMOTE_EXEC_RESULT_DIR=/tmp/unmanaged-results\n"
        ).encode("utf-8"),
        0o600,
    )
    with pytest.raises(runner["RunnerError"], match="credential identity"):
        runner["parse_env"](env, NODE_ID)

    _write(
        env,
        (
            legacy_payload
            + "REMOTE_EXEC_RESULT_DIR=/etc/vpsagg/remote-exec-results\n"
        ).encode("utf-8"),
        0o600,
    )

    env.write_text(
        env.read_text(encoding="utf-8") + f"NODE_ID={NODE_ID}\n",
        encoding="utf-8",
    )
    with pytest.raises(runner["RunnerError"], match="key is invalid"):
        runner["parse_env"](env, NODE_ID)

    _write(
        env,
        (
            "CONTROL_PLANE_URL=https://user:pass@n.fogidc.com/api\n"
            "NODE_TOKEN=vpsnode.v1.abcdefghijklmnopqrstuvwxyz012345\n"
            "NODE_API_KEY=vpsnode.v1.abcdefghijklmnopqrstuvwxyz012345\n"
            f"NODE_ID={NODE_ID}\n"
            "NODE_NAME=NL\n"
            "NODE_REGION=NL\n"
            "NODE_IP=203.0.113.10\n"
            "NODE_PLATFORM=linux\n"
            "REMOTE_EXEC_RESULT_DIR=/etc/vpsagg/remote-exec-results\n"
        ).encode("ascii"),
        0o600,
    )
    with pytest.raises(runner["RunnerError"], match="control-plane URL"):
        runner["parse_env"](env, NODE_ID)

    _write(
        env,
        (
            "CONTROL_PLANE_URL=https://n.fogidc.com/api\n"
            "NODE_TOKEN=vpsnode.v1.abcdefghijklmnopqrstuvwxyz012345\n"
            "NODE_API_KEY=vpsnode.v1.abcdefghijklmnopqrstuvwxyz012345\n"
            f"NODE_ID={NODE_ID}\n"
            "NODE_NAME=$(id)\n"
            "NODE_REGION=NL\n"
            "NODE_IP=203.0.113.10\n"
            "NODE_PLATFORM=linux\n"
            "REMOTE_EXEC_RESULT_DIR=/etc/vpsagg/remote-exec-results\n"
        ).encode("ascii"),
        0o600,
    )
    with pytest.raises(runner["RunnerError"], match="shell syntax"):
        runner["parse_env"](env, NODE_ID)

    env.write_text(
        env.read_text().replace("NODE_NAME=$(id)", "NODE_NAME=NL") + "PATH=/usr/bin\n",
        encoding="ascii",
    )
    with pytest.raises(runner["RunnerError"], match="key is invalid"):
        runner["parse_env"](env, NODE_ID)


def test_launcher_env_parser_never_sources_or_discloses_credentials(tmp_path: Path) -> None:
    env = tmp_path / "node.env"
    token = "vpsnode.v1.abcdefghijklmnopqrstuvwxyz012345"
    _write(
        env,
        (
            "CONTROL_PLANE_URL=https://n.fogidc.com:8443/api\n"
            f"NODE_TOKEN={token}\n"
            f"NODE_API_KEY={token}\n"
            f"NODE_ID={NODE_ID}\n"
            "NODE_NAME=\u8377\u5170\\ Delux#1~backup\n"
            "NODE_REGION=NL\n"
            "NODE_IP=203.0.113.10\n"
            "NODE_PLATFORM=linux\n"
            "REMOTE_EXEC_RESULT_DIR=/etc/vpsagg/remote-exec-results\n"
        ).encode("utf-8"),
        0o600,
    )
    result = subprocess.run(
        ["python3", "-I", "-c", target._launcher_env_parser(NODE_ID), str(env), NODE_ID],
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == "https://n.fogidc.com:8443\n"
    assert token not in result.stdout + result.stderr

    legacy_payload = env.read_text(encoding="utf-8").replace(
        "REMOTE_EXEC_RESULT_DIR=/etc/vpsagg/remote-exec-results\n",
        "",
    )
    _write(env, legacy_payload.encode("utf-8"), 0o600)
    result = subprocess.run(
        ["python3", "-I", "-c", target._launcher_env_parser(NODE_ID), str(env), NODE_ID],
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == "https://n.fogidc.com:8443\n"
    assert token not in result.stdout + result.stderr

    _write(
        env,
        (legacy_payload + "REMOTE_EXEC_RESULT_DIR=/tmp/unmanaged-results\n").encode(
            "utf-8"
        ),
        0o600,
    )
    result = subprocess.run(
        ["python3", "-I", "-c", target._launcher_env_parser(NODE_ID), str(env), NODE_ID],
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 73
    assert token not in result.stdout + result.stderr

    _write(
        env,
        (
            legacy_payload
            + "REMOTE_EXEC_RESULT_DIR=/etc/vpsagg/remote-exec-results\n"
        ).encode("utf-8"),
        0o600,
    )

    env.write_text(
        env.read_text(encoding="utf-8") + f"NODE_ID={NODE_ID}\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["python3", "-I", "-c", target._launcher_env_parser(NODE_ID), str(env), NODE_ID],
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 73
    assert token not in result.stdout + result.stderr


def test_service_and_timer_validation_is_exact() -> None:
    runner = _runner_namespace()

    assert runner["target_service"](_service()) == _service(bounded=True)
    assert runner["target_service"](_service(bounded=True)) == _service(bounded=True)
    runner["validate_timer"](_timer(15))
    runner["validate_timer"](_timer(3600))

    foreign_service = _service().replace(
        b"ExecStart=/usr/local/bin/vpsagg-heartbeat\n",
        b"ExecStart=/bin/sh -c /usr/local/bin/vpsagg-heartbeat\n",
    )
    with pytest.raises(runner["RunnerError"], match="service schema"):
        runner["target_service"](foreign_service)
    with pytest.raises(runner["RunnerError"], match="timer identity"):
        runner["validate_timer"](_timer(4))
    with pytest.raises(runner["RunnerError"], match="timer identity"):
        runner["validate_timer"](
            _timer().replace(b"Unit=vpsagg-node.service", b"Unit=tailscaled.service")
        )


def test_effective_systemd_identity_rejects_dropins() -> None:
    runner = _runner_namespace()
    service = {
        "FragmentPath": str(runner["SERVICE"]),
        "DropInPaths": "",
        "Type": "oneshot",
        "Environment": "VPSAGG_ENV_FILE=/etc/vpsagg/node.env",
        "ExecStart": (
            "{ path=/usr/local/bin/vpsagg-heartbeat ; "
            "argv[]=/usr/local/bin/vpsagg-heartbeat ; ignore_errors=no ; }"
        ),
        "KillMode": "control-group",
    }
    timer = {
        "FragmentPath": str(runner["TIMER"]),
        "DropInPaths": "",
        "Unit": "vpsagg-node.service",
        "UnitFileState": "enabled",
    }
    runner["systemctl_properties"] = (
        lambda unit, _names: service if unit == "vpsagg-node.service" else timer
    )
    runner["validate_effective_units"]()
    service["DropInPaths"] = "/etc/systemd/system/vpsagg-node.service.d/override.conf"
    with pytest.raises(runner["RunnerError"], match="effective heartbeat service"):
        runner["validate_effective_units"]()
    service["DropInPaths"] = ""
    timer["UnitFileState"] = "enabled-runtime"
    with pytest.raises(runner["RunnerError"], match="effective heartbeat timer"):
        runner["validate_effective_units"]()


@pytest.mark.skipif(os.geteuid() != 0, reason="transaction recovery requires root metadata")
def test_interrupted_transaction_restores_both_files_and_reloads(tmp_path: Path) -> None:
    runner = _runner_namespace()
    paths = _configure_runner_paths(runner, tmp_path)
    old_heartbeat = b"#!/bin/sh\nexit 0\n"
    old_service = _service()
    new_service = _service(bounded=True)
    _write(paths["heartbeat"], old_heartbeat, 0o755)
    _write(paths["service"], old_service, 0o644)
    _write(paths["timer"], _timer(), 0o644)
    calls: list[tuple[object, ...]] = []
    runner["run_systemctl"] = lambda *args, **_kwargs: calls.append(args) or 0

    tx = runner["transaction_value"](
        NODE_ID,
        target.task_id_for_node(NODE_ID, "launch", 1),
        target.task_id_for_node(NODE_ID, "attest", 1),
        old_heartbeat,
        old_service,
        new_service,
    )
    runner["atomic_json"](paths["transaction"], tx)
    runner["atomic_bytes"](paths["heartbeat"], runner["HEARTBEAT"], 0o755)
    runner["atomic_bytes"](paths["service"], new_service, 0o644)

    assert runner["restore_transaction"]() is True
    assert paths["heartbeat"].read_bytes() == old_heartbeat
    assert paths["service"].read_bytes() == old_service
    assert not paths["transaction"].exists()
    assert calls == [("daemon-reload",)]


@pytest.mark.skipif(os.geteuid() != 0, reason="transaction recovery requires root metadata")
def test_interrupted_transaction_refuses_foreign_target(tmp_path: Path) -> None:
    runner = _runner_namespace()
    paths = _configure_runner_paths(runner, tmp_path)
    old_heartbeat = b"#!/bin/sh\nexit 0\n"
    old_service = _service()
    new_service = _service(bounded=True)
    _write(paths["heartbeat"], old_heartbeat, 0o755)
    _write(paths["service"], old_service, 0o644)
    _write(paths["timer"], _timer(), 0o644)
    tx = runner["transaction_value"](
        NODE_ID,
        target.task_id_for_node(NODE_ID, "launch", 1),
        target.task_id_for_node(NODE_ID, "attest", 1),
        old_heartbeat,
        old_service,
        new_service,
    )
    runner["atomic_json"](paths["transaction"], tx)
    _write(paths["heartbeat"], b"foreign heartbeat\n", 0o755)

    with pytest.raises(runner["RunnerError"], match="target drifted"):
        runner["restore_transaction"]()
    assert paths["transaction"].exists()
    assert paths["heartbeat"].read_bytes() == b"foreign heartbeat\n"


@pytest.mark.skipif(os.geteuid() != 0, reason="journal sizing requires root metadata")
def test_journal_bound_covers_maximum_accepted_heartbeat(tmp_path: Path) -> None:
    runner = _runner_namespace()
    paths = _configure_runner_paths(runner, tmp_path)
    old_heartbeat = b"x" * runner["MAX_HEARTBEAT_SIZE"]
    tx = runner["transaction_value"](
        NODE_ID,
        target.task_id_for_node(NODE_ID, "launch", 1),
        target.task_id_for_node(NODE_ID, "attest", 1),
        old_heartbeat,
        _service(),
        _service(bounded=True),
    )
    payload = runner["canonical"](tx)
    assert len(payload) < runner["MAX_JOURNAL_SIZE"]
    runner["atomic_json"](paths["transaction"], tx)
    assert runner["read_canonical_json"](
        paths["transaction"], runner["TX_FIELDS"]
    ) == tx


@pytest.mark.skipif(os.geteuid() != 0, reason="wrapper validation requires root metadata")
def test_validation_wrapper_blocks_nested_claim_and_delegates_other_curl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = _runner_namespace()
    paths = _configure_runner_paths(runner, tmp_path)
    fake_curl = tmp_path / "real-curl"
    _write(fake_curl, b"#!/bin/sh\nprintf 'real:%s\\n' \"$*\"\n", 0o755)
    monkeypatch.setattr(runner["shutil"], "which", lambda name: str(fake_curl) if name == "curl" else None)

    directory, real = runner["validation_wrapper"](NODE_ID)
    wrapper = directory / "curl"
    environment = os.environ.copy()
    environment["VPSAGG_REAL_CURL"] = real
    environment["VPSAGG_VALIDATION_NODE_ID"] = NODE_ID
    claim = subprocess.run(
        [str(wrapper), f"https://n.fogidc.com/api/nodes/{NODE_ID}/exec/claim"],
        env=environment,
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )
    health = subprocess.run(
        [str(wrapper), "https://n.fogidc.com/health"],
        env=environment,
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert claim.returncode == 0
    assert claim.stdout == "{}"
    assert health.returncode == 0
    assert health.stdout == "real:https://n.fogidc.com/health\n"
    assert paths["state"] in directory.parents


def test_attestation_requires_canonical_claim_bound_result() -> None:
    runner = _runner_namespace()
    launch_id = target.task_id_for_node(NODE_ID, "launch", 1)
    attest_id = target.task_id_for_node(NODE_ID, "attest", 1)
    marker = runner["marker_value"](
        NODE_ID,
        launch_id,
        attest_id,
        _service(bounded=True),
        _timer(),
    )
    stdout = runner["canonical"]({**marker, "attested": True}).decode("ascii")
    now = __import__("datetime").datetime.utcnow()
    task = SimpleNamespace(
        task_id=attest_id,
        node_id=NODE_ID,
        command=target.upgrade_command(NODE_ID, "attest", 1),
        timeout_seconds=target.ATTEST_TASK_TIMEOUT_SECONDS,
        created_by=target.ATTEST_TASK_CREATOR,
        managed_enrollment_id=None,
        status="finished",
        exit_code=0,
        stdout=stdout,
        stderr=None,
        error=None,
        claim_token_hash="a" * 64,
        created_at=now,
        started_at=now,
        finished_at=now,
        claim_expires_at=now + __import__("datetime").timedelta(minutes=5),
        result_digest=None,
    )
    task.result_digest = target._result_digest(task)

    assert target._parse_attestation_output(stdout, NODE_ID, 1) is not None
    assert target._attestation_succeeded(task, NODE_ID, 1)
    task.stdout = stdout.replace('"attested":true', '"attested":false')
    task.result_digest = target._result_digest(task)
    assert not target._attestation_succeeded(task, NODE_ID, 1)
    task.stdout = stdout
    task.claim_token_hash = None
    task.result_digest = target._result_digest(task)
    assert not target._attestation_succeeded(task, NODE_ID, 1)


def test_heartbeat_source_has_hard_timeout_and_read_only_tailscale_usage() -> None:
    assert target.HEARTBEAT_SOURCE.count('agent_version="bash-0.5"') == 1
    assert "timeout --signal=TERM --kill-after=5s" in target.HEARTBEAT_SOURCE
    forbidden = (
        "tailscale up",
        "tailscale down",
        "tailscale logout",
        "tailscale switch",
        "systemctl restart tailscaled",
        "/var/lib/tailscale/tailscaled.state",
    )
    assert not any(value in target.HEARTBEAT_SOURCE for value in forbidden)
    assert 'tailscale --socket="$OVERLAY_SOCKET" ip -4' in target.HEARTBEAT_SOURCE


def test_installer_service_timeout_covers_remote_work_and_reaps_children() -> None:
    service = target.INSTALL_SCRIPT.split('cat >"$SERVICE_FILE" <<EOF', 1)[1].split(
        "\nEOF", 1
    )[0]
    assert "Type=oneshot" in service
    assert "TimeoutStartSec=420s" in service
    assert "TimeoutStopSec=15s" in service
    assert "KillMode=control-group" in service
    assert target.HEARTBEAT_VALIDATION_TIMEOUT_SECONDS + 60 <= target.LAUNCH_TASK_TIMEOUT_SECONDS
    assert target.LAUNCH_TASK_TIMEOUT_SECONDS < 420
