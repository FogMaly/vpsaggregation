from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

from scripts import provision_linux_overlay_prerequisites_local_root as target


NODE_ID = "komari-b03c2780"


def _canonical_marker(*, attempt: int = 1, boot_id: str = "01234567-89ab-cdef-0123-456789abcdef") -> bytes:
    marker = {
        "archive_sha256": target.TAILSCALE_ARCHIVE_SHA256,
        "attempt": attempt,
        "boot_id": boot_id,
        "config_sha256": target.SYSCTL_SHA256,
        "default_content_after": "1" * 64,
        "default_content_before": "1" * 64,
        "default_layout_after": "2" * 64,
        "default_layout_before": "2" * 64,
        "default_processes_after": 0,
        "default_processes_before": 0,
        "format": target.PROTOCOL,
        "launch_task_id": target.task_id_for_node(NODE_ID, "launch", attempt),
        "node_id": NODE_ID,
        "outcome": "committed",
        "rollback_complete": True,
        "runner_pid": 123,
        "runner_sha256": target.SPEC_SHA256,
        "runner_start_ticks": 456,
        "tailscale_path": "/usr/local/bin/tailscale",
        "tailscale_sha256": target.TAILSCALE_CLI_SHA256,
        "tailscale_version": target.TAILSCALE_VERSION,
        "tailscaled_path": "/usr/local/bin/tailscaled",
        "tailscaled_sha256": target.TAILSCALED_SHA256,
    }
    return (
        json.dumps(marker, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        + "\n"
    ).encode("ascii")


def _finished_attestation_task(attempt: int = 1) -> SimpleNamespace:
    output = target.attestation_output(NODE_ID, attempt)
    values = {"error": None, "exit_code": 0, "stderr": None, "stdout": output}
    digest = hashlib.sha256(
        json.dumps(
            values,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    from datetime import datetime, timedelta

    created = datetime.utcnow()
    started = created + timedelta(seconds=1)
    finished = started + timedelta(seconds=1)
    return SimpleNamespace(
        task_id=target.task_id_for_node(NODE_ID, "attest", attempt),
        node_id=NODE_ID,
        command=target.attestation_command(NODE_ID, attempt),
        timeout_seconds=target.ATTEST_TASK_TIMEOUT_SECONDS,
        created_by=target.ATTEST_TASK_CREATOR,
        managed_enrollment_id=None,
        status="finished",
        exit_code=0,
        stdout=output,
        stderr=None,
        error=None,
        result_digest=digest,
        claim_token_hash="a" * 64,
        created_at=created,
        started_at=started,
        finished_at=finished,
        claim_expires_at=finished + timedelta(minutes=5),
    )


def _runner_namespace() -> dict[str, object]:
    namespace: dict[str, object] = {
        "__file__": "/managed/runner.py",
        "__name__": "vpsagg_runner_test",
    }
    exec(compile(target.PREREQUISITE_RUNNER, "<runner-test>", "exec"), namespace)
    return namespace


def test_timeout_budgets_are_strictly_nested_and_commands_are_bounded() -> None:
    target._validate_timeout_budget()
    assert (
        target.LAUNCH_FETCH_MAX_SECONDS
        + target.SYSTEMD_SUBMIT_TIMEOUT_SECONDS
        + target.LAUNCH_TIMEOUT_MARGIN_SECONDS
        < target.LAUNCH_TASK_TIMEOUT_SECONDS
    )
    assert (
        target.RUNNER_WORK_DEADLINE_SECONDS + target.RUNNER_ROLLBACK_MARGIN_SECONDS
        < target.RUNNER_RUNTIME_MAX_SECONDS
    )

    launch = target.prerequisite_command(NODE_ID, 1)
    attest = target.attestation_command(NODE_ID, 1)
    assert len(launch.encode("utf-8")) <= 4000
    assert len(attest.encode("utf-8")) <= 4000
    maximum_identity = "Az09_.:-" * 8
    assert len(
        target.prerequisite_command(maximum_identity, target.MAX_ATTEMPT).encode()
    ) <= 4000
    assert len(
        target.attestation_command(maximum_identity, target.MAX_ATTEMPT).encode()
    ) <= 4000
    assert "--collect" in launch
    assert "--service-type=exec" in launch
    assert f"RuntimeMaxSec={target.RUNNER_RUNTIME_MAX_SECONDS}s" in launch
    assert "--wait" not in launch
    assert 'mktemp "$spec_dir/.runner.XXXXXX"' in launch
    assert "/tmp/vpsagg-overlay-prerequisite" not in launch


def test_invalid_timeout_envelopes_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(target, "LAUNCH_TIMEOUT_MARGIN_SECONDS", 14)
    with pytest.raises(RuntimeError, match="launcher timeout budget"):
        target._validate_timeout_budget()

    monkeypatch.setattr(target, "LAUNCH_TIMEOUT_MARGIN_SECONDS", 10)
    monkeypatch.setattr(target, "RUNNER_WORK_DEADLINE_SECONDS", 840)
    with pytest.raises(RuntimeError, match="rollback margin"):
        target._validate_timeout_budget()


def test_task_identity_is_stable_and_scoped_by_phase_attempt_and_spec() -> None:
    expected = "rex_" + hashlib.sha256(
        "\0".join(
            (target.PROTOCOL, target.SPEC_SHA256, NODE_ID, "launch", "1")
        ).encode()
    ).hexdigest()[:16]
    assert target.task_id_for_node(NODE_ID, "launch", 1) == expected
    assert target.task_id_for_node(NODE_ID, "launch", 1) == expected
    identities = {
        target.task_id_for_node(NODE_ID, "launch", 1),
        target.task_id_for_node(NODE_ID, "launch", 2),
        target.task_id_for_node(NODE_ID, "attest", 1),
        target.task_id_for_node("node-b", "launch", 1),
    }
    assert len(identities) == 4
    assert target.creator_for_phase("launch") != "asset-audit"
    assert target.creator_for_phase("attest") == "asset-audit"
    with pytest.raises(ValueError):
        target.task_id_for_node("node/escape", "launch", 1)
    with pytest.raises(ValueError):
        target.task_id_for_node(NODE_ID, "launch", target.MAX_ATTEMPT + 1)


def test_task_match_and_attestation_gate_are_idempotent_and_exact() -> None:
    task = _finished_attestation_task()
    assert target._task_matches(task, NODE_ID, "attest", 1)
    assert target._attestation_succeeded(task, NODE_ID, 1)
    assert target._task_result(task, NODE_ID, "attest", 1)["attested"] is True

    task.stdout += "unexpected\n"
    assert not target._attestation_succeeded(task, NODE_ID, 1)
    task = _finished_attestation_task()
    task.result_digest = "0" * 64
    assert not target._attestation_succeeded(task, NODE_ID, 1)
    task = _finished_attestation_task()
    task.claim_expires_at = task.finished_at
    assert not target._attestation_succeeded(task, NODE_ID, 1)


def test_attestation_is_pure_python_read_only_and_has_no_system_manager() -> None:
    source = target._attestation_python(NODE_ID, 1)
    target._assert_read_only_attestation(source)
    compile(source, "<attestation-test>", "exec")
    assert "subprocess" not in source
    assert "systemctl" not in source
    assert "os.system" not in source
    assert "write_text" not in source
    assert "write_bytes" not in source
    assert "transaction-v3.json" in source
    assert "object_pairs_hook=unique" in source


def test_runner_is_pinned_and_never_starts_default_tailscaled() -> None:
    compile(target.PREREQUISITE_RUNNER, "<runner-test>", "exec")
    assert hashlib.sha256(target.PREREQUISITE_RUNNER.encode()).hexdigest() == target.RUNNER_SHA256
    assert "pkgs.tailscale.com" not in target.PREREQUISITE_RUNNER
    assert "systemctl" not in target.PREREQUISITE_RUNNER
    assert "tailscale up" not in target.PREREQUISITE_RUNNER
    assert "tailscale down" not in target.PREREQUISITE_RUNNER
    assert "transaction-v3.json" in target.PREREQUISITE_RUNNER
    assert "fcntl.LOCK_EX | fcntl.LOCK_NB" in target.PREREQUISITE_RUNNER
    assert "default_snapshot()" in target.PREREQUISITE_RUNNER
    assert "the existing Tailscale pair is incomplete" not in target.PREREQUISITE_RUNNER
    assert target.PREREQUISITE_RUNNER.index(
        'atomic_json(spec_dir, result_path.name, marker("committed"'
    ) < target.PREREQUISITE_RUNNER.index(
        "os.unlink(TRANSACTION); transaction_written = False"
    )

    tree = ast.parse(target.PREREQUISITE_RUNNER)
    marker_function = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "marker"
    )
    marker_literal = next(node for node in ast.walk(marker_function) if isinstance(node, ast.Dict))
    marker_keys = [key.value for key in marker_literal.keys if isinstance(key, ast.Constant)]
    assert len(marker_keys) == len(set(marker_keys))


def test_archive_download_uses_fixed_binary_request_headers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner = _runner_namespace()
    payload = b"fixed archive payload"
    url = "https://control.example/_vpsaggregation/bootstrap/fixed.tgz"
    requests = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def geturl(self):
            return url

        def read(self, _size):
            if getattr(self, "consumed", False):
                return b""
            self.consumed = True
            return payload

    class Opener:
        def open(self, request, *, timeout):
            requests.append((request, timeout))
            return Response()

    runner["ARCHIVE_NAME"] = "fixed.tgz"
    runner["ARCHIVE_SIZE"] = len(payload)
    runner["ARCHIVE_SHA"] = hashlib.sha256(payload).hexdigest()
    runner["control_origin"] = lambda: "https://control.example"
    runner["sync_dir"] = lambda _path: None
    monkeypatch.setattr(runner["os"], "fchown", lambda *_args: None)
    monkeypatch.setattr(
        runner["urllib"].request,
        "build_opener",
        lambda *_handlers: Opener(),
    )

    destination = tmp_path / "archive.tgz"
    runner["download_archive"](destination, runner["time"].monotonic() + 30)

    assert destination.read_bytes() == payload
    assert len(requests) == 1
    request, timeout = requests[0]
    assert isinstance(request, runner["urllib"].request.Request)
    assert request.full_url == url
    assert request.get_method() == "GET"
    assert request.get_header("Accept") == "application/octet-stream"
    assert request.get_header("User-agent") == "VPSAggregation-Overlay/3"
    assert request.get_header("Range") is None
    assert timeout == 20


def test_legacy_v1_configuration_identity_is_exact() -> None:
    assert target.LEGACY_SYSCTL_CONTENT == (
        b"# Managed by VPSAggregation isolated Overlay prerequisites v1\n"
        b"net.ipv4.ip_forward = 1\n"
    )
    assert target.LEGACY_SYSCTL_SHA256 == hashlib.sha256(
        target.LEGACY_SYSCTL_CONTENT
    ).hexdigest()


@pytest.mark.skipif(os.geteuid() != 0, reason="runner planning requires root metadata")
def test_runner_plans_exact_v1_and_incomplete_binary_leftovers(tmp_path: Path) -> None:
    runner = _runner_namespace()
    binary_root = tmp_path / "bin"
    config_root = tmp_path / "sysctl"
    binary_root.mkdir(mode=0o755)
    config_root.mkdir(mode=0o755)
    cli = binary_root / "tailscale"
    daemon = binary_root / "tailscaled"
    cli.write_bytes(b"fixed cli")
    cli.chmod(0o755)
    config = config_root / "99-vpsaggregation-overlay.conf"
    config.write_bytes(runner["LEGACY_CONFIG_BYTES"])
    config.chmod(0o644)

    runner["MANAGED_CLI"] = cli
    runner["MANAGED_DAEMON"] = daemon
    runner["CONFIG"] = config
    runner["CLI_SHA"] = hashlib.sha256(b"fixed cli").hexdigest()
    runner["find_exact"] = lambda name, _digest: cli if name == "tailscale" else None

    planned_cli, planned_daemon, cli_created, daemon_created = runner[
        "plan_binaries"
    ]()
    assert planned_cli == cli
    assert planned_daemon == daemon
    assert cli_created is False
    assert daemon_created is True
    assert runner["plan_config"]() == (False, True)

    config.write_bytes(runner["CONFIG_BYTES"])
    assert runner["plan_config"]() == (False, False)
    config.write_bytes(b"foreign configuration\n")
    with pytest.raises(runner["RunnerError"], match="foreign forwarding"):
        runner["plan_config"]()


@pytest.mark.skipif(os.geteuid() != 0, reason="runner recovery requires root metadata")
def test_runner_reconciles_a_crashed_transaction_atomically(tmp_path: Path) -> None:
    runner = _runner_namespace()
    state_root = tmp_path / "state"
    binary_root = tmp_path / "bin"
    config_root = tmp_path / "sysctl"
    for directory in (state_root, binary_root, config_root):
        directory.mkdir(mode=0o700 if directory == state_root else 0o755)
    cli = binary_root / "tailscale"
    daemon = binary_root / "tailscaled"
    config = config_root / "99-vpsaggregation-overlay.conf"
    ip_forward = tmp_path / "ip_forward"
    payloads = {
        cli: b"fixed cli",
        daemon: b"fixed daemon",
        config: b"fixed config\n",
    }
    for path, payload in payloads.items():
        path.write_bytes(payload)
        path.chmod(0o644 if path == config else 0o755)
    ip_forward.write_text("1\n", encoding="ascii")

    runner["ROOT"] = state_root
    runner["TRANSACTION"] = state_root / "transaction-v3.json"
    runner["MANAGED_CLI"] = cli
    runner["MANAGED_DAEMON"] = daemon
    runner["CONFIG"] = config
    runner["IP_FORWARD"] = ip_forward
    runner["CLI_SHA"] = hashlib.sha256(payloads[cli]).hexdigest()
    runner["DAEMON_SHA"] = hashlib.sha256(payloads[daemon]).hexdigest()
    runner["CONFIG_SHA"] = hashlib.sha256(payloads[config]).hexdigest()
    transaction = {
        "archive_sha256": runner["ARCHIVE_SHA"],
        "cli_created": True,
        "config_created": True,
        "config_migrated_v1": False,
        "config_sha256": runner["CONFIG_SHA"],
        "daemon_created": True,
        "format": runner["PROTOCOL"],
        "legacy_config_sha256": runner["LEGACY_CONFIG_SHA"],
        "old_ip_forward": "0",
        "tailscale_sha256": runner["CLI_SHA"],
        "tailscaled_sha256": runner["DAEMON_SHA"],
    }
    runner["atomic_json"](state_root, "transaction-v3.json", transaction)

    assert runner["restore_transaction"]() is True
    assert not cli.exists()
    assert not daemon.exists()
    assert not config.exists()
    assert not (state_root / "transaction-v3.json").exists()
    assert ip_forward.read_text(encoding="ascii") == "0\n"


@pytest.mark.skipif(os.geteuid() != 0, reason="runner recovery requires root metadata")
def test_runner_keeps_transaction_when_rollback_identity_drifted(tmp_path: Path) -> None:
    runner = _runner_namespace()
    state_root = tmp_path / "state"
    binary_root = tmp_path / "bin"
    config_root = tmp_path / "sysctl"
    state_root.mkdir(mode=0o700)
    binary_root.mkdir(mode=0o755)
    config_root.mkdir(mode=0o755)
    cli = binary_root / "tailscale"
    daemon = binary_root / "tailscaled"
    config = config_root / "99-vpsaggregation-overlay.conf"
    cli.write_bytes(b"fixed cli")
    daemon.write_bytes(b"fixed daemon")
    config.write_bytes(b"foreign replacement")
    cli.chmod(0o755)
    daemon.chmod(0o755)
    config.chmod(0o644)
    ip_forward = tmp_path / "ip_forward"
    ip_forward.write_text("1\n", encoding="ascii")

    runner["ROOT"] = state_root
    runner["TRANSACTION"] = state_root / "transaction-v3.json"
    runner["MANAGED_CLI"] = cli
    runner["MANAGED_DAEMON"] = daemon
    runner["CONFIG"] = config
    runner["IP_FORWARD"] = ip_forward
    runner["CLI_SHA"] = hashlib.sha256(b"fixed cli").hexdigest()
    runner["DAEMON_SHA"] = hashlib.sha256(b"fixed daemon").hexdigest()
    runner["CONFIG_SHA"] = hashlib.sha256(b"expected config\n").hexdigest()
    transaction = {
        "archive_sha256": runner["ARCHIVE_SHA"],
        "cli_created": True,
        "config_created": True,
        "config_migrated_v1": False,
        "config_sha256": runner["CONFIG_SHA"],
        "daemon_created": True,
        "format": runner["PROTOCOL"],
        "legacy_config_sha256": runner["LEGACY_CONFIG_SHA"],
        "old_ip_forward": "0",
        "tailscale_sha256": runner["CLI_SHA"],
        "tailscaled_sha256": runner["DAEMON_SHA"],
    }
    runner["atomic_json"](state_root, "transaction-v3.json", transaction)

    assert runner["restore_transaction"]() is False
    assert cli.read_bytes() == b"fixed cli"
    assert daemon.read_bytes() == b"fixed daemon"
    assert config.read_bytes() == b"foreign replacement"
    assert (state_root / "transaction-v3.json").exists()
    assert ip_forward.read_text(encoding="ascii") == "1\n"


@pytest.mark.skipif(os.geteuid() != 0, reason="runner recovery requires root metadata")
@pytest.mark.parametrize("config_was_replaced", [False, True])
def test_runner_rolls_back_an_interrupted_v1_config_migration(
    tmp_path: Path,
    config_was_replaced: bool,
) -> None:
    runner = _runner_namespace()
    state_root = tmp_path / "state"
    binary_root = tmp_path / "bin"
    config_root = tmp_path / "sysctl"
    state_root.mkdir(mode=0o700)
    binary_root.mkdir(mode=0o755)
    config_root.mkdir(mode=0o755)
    cli = binary_root / "tailscale"
    daemon = binary_root / "tailscaled"
    config = config_root / "99-vpsaggregation-overlay.conf"
    config.write_bytes(
        runner["CONFIG_BYTES"]
        if config_was_replaced
        else runner["LEGACY_CONFIG_BYTES"]
    )
    config.chmod(0o644)
    ip_forward = tmp_path / "ip_forward"
    ip_forward.write_text("1\n", encoding="ascii")

    runner["ROOT"] = state_root
    runner["TRANSACTION"] = state_root / "transaction-v3.json"
    runner["MANAGED_CLI"] = cli
    runner["MANAGED_DAEMON"] = daemon
    runner["CONFIG"] = config
    runner["IP_FORWARD"] = ip_forward
    transaction = {
        "archive_sha256": runner["ARCHIVE_SHA"],
        "cli_created": False,
        "config_created": False,
        "config_migrated_v1": True,
        "config_sha256": runner["CONFIG_SHA"],
        "daemon_created": False,
        "format": runner["PROTOCOL"],
        "legacy_config_sha256": runner["LEGACY_CONFIG_SHA"],
        "old_ip_forward": "0",
        "tailscale_sha256": runner["CLI_SHA"],
        "tailscaled_sha256": runner["DAEMON_SHA"],
    }
    runner["atomic_json"](state_root, "transaction-v3.json", transaction)

    assert runner["restore_transaction"]() is True
    assert config.read_bytes() == runner["LEGACY_CONFIG_BYTES"]
    assert not (state_root / "transaction-v3.json").exists()
    assert ip_forward.read_text(encoding="ascii") == "0\n"


def test_marker_parser_rejects_noncanonical_duplicate_unknown_and_stale_evidence() -> None:
    boot_id = "01234567-89ab-cdef-0123-456789abcdef"
    payload = _canonical_marker(boot_id=boot_id)
    marker = target._validate_marker_payload(
        payload,
        node_id=NODE_ID,
        attempt=1,
        boot_id=boot_id,
    )
    assert marker["outcome"] == "committed"

    noncanonical = json.dumps(json.loads(payload), indent=2).encode("ascii")
    with pytest.raises(ValueError, match="canonical"):
        target._validate_marker_payload(
            noncanonical,
            node_id=NODE_ID,
            attempt=1,
            boot_id=boot_id,
        )
    duplicate = payload[:-2] + b',"outcome":"committed"}\n'
    with pytest.raises(ValueError, match="duplicate"):
        target._validate_marker_payload(
            duplicate,
            node_id=NODE_ID,
            attempt=1,
            boot_id=boot_id,
        )

    for key, value in (
        ("outcome", "failed"),
        ("rollback_complete", False),
        ("attempt", True),
        ("boot_id", "fedcba98-7654-3210-fedc-ba9876543210"),
    ):
        changed = json.loads(payload)
        changed[key] = value
        changed_payload = (
            json.dumps(changed, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode("ascii")
        with pytest.raises(ValueError):
            target._validate_marker_payload(
                changed_payload,
                node_id=NODE_ID,
                attempt=1,
                boot_id=boot_id,
            )


def test_runner_committed_marker_matches_the_attestation_contract() -> None:
    boot_id = "01234567-89ab-cdef-0123-456789abcdef"
    runner = _runner_namespace()
    args = SimpleNamespace(
        attempt=1,
        boot_id=boot_id,
        node_id=NODE_ID,
        spec=target.SPEC_SHA256,
        start_ticks=456,
        task_id=target.task_id_for_node(NODE_ID, "launch", 1),
    )
    snapshot = {"content": "1" * 64, "layout": "2" * 64, "process_count": 0}
    marker = runner["marker"](
        "committed",
        args,
        snapshot,
        snapshot,
        True,
        "/usr/local/bin/tailscale",
        "/usr/local/bin/tailscaled",
    )
    payload = runner["canonical_json"](marker)
    observed = target._validate_marker_payload(
        payload,
        node_id=NODE_ID,
        attempt=1,
        boot_id=boot_id,
    )
    assert observed["launch_task_id"] == args.task_id


def test_marker_parser_rejects_layout_and_inactive_state_drift() -> None:
    boot_id = "01234567-89ab-cdef-0123-456789abcdef"
    marker = json.loads(_canonical_marker(boot_id=boot_id))
    marker["default_layout_after"] = "3" * 64
    payload = (json.dumps(marker, sort_keys=True, separators=(",", ":")) + "\n").encode()
    with pytest.raises(ValueError, match="layout changed"):
        target._validate_marker_payload(payload, node_id=NODE_ID, attempt=1, boot_id=boot_id)

    marker = json.loads(_canonical_marker(boot_id=boot_id))
    marker["default_content_after"] = "4" * 64
    payload = (json.dumps(marker, sort_keys=True, separators=(",", ":")) + "\n").encode()
    with pytest.raises(ValueError, match="inactive default"):
        target._validate_marker_payload(payload, node_id=NODE_ID, attempt=1, boot_id=boot_id)


def test_authoritative_source_rejects_symlink_without_following(tmp_path: Path) -> None:
    payload = b"fixed artifact"
    victim = tmp_path / "victim"
    victim.write_bytes(payload)
    victim.chmod(0o644)
    link = tmp_path / "source"
    link.symlink_to(victim)
    with pytest.raises(OSError):
        target._read_authoritative_payload(link, hashlib.sha256(payload).hexdigest())
    assert victim.read_bytes() == payload


def test_bootstrap_directory_rejects_symlink(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    directory = tmp_path / "real"
    directory.mkdir(mode=0o755)
    link = tmp_path / "bootstrap"
    link.symlink_to(directory, target_is_directory=True)
    monkeypatch.setattr(target, "BOOTSTRAP_DIR", link)
    with pytest.raises(OSError):
        target._open_bootstrap_directory()


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo"])
def test_staging_rejects_unsafe_existing_destinations(tmp_path: Path, kind: str) -> None:
    payload = b"fixed runner"
    digest = hashlib.sha256(payload).hexdigest()
    directory_fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        destination = tmp_path / "artifact"
        victim = tmp_path / "victim"
        victim.write_bytes(b"do not change")
        victim.chmod(0o644)
        if kind == "symlink":
            destination.symlink_to(victim)
        elif kind == "hardlink":
            os.link(victim, destination)
        else:
            os.mkfifo(destination, 0o644)
        with pytest.raises((OSError, RuntimeError)):
            target._stage_payload(directory_fd, destination.name, payload, digest)
        assert victim.read_bytes() == b"do not change"
    finally:
        os.close(directory_fd)


def test_staging_no_replace_race_never_overwrites_victim(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    payload = b"fixed runner"
    digest = hashlib.sha256(payload).hexdigest()
    directory_fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    original_link = target.os.link

    def racing_link(source, destination, **kwargs):
        victim_fd = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o644,
            dir_fd=kwargs["dst_dir_fd"],
        )
        os.write(victim_fd, b"racing victim")
        os.close(victim_fd)
        return original_link(source, destination, **kwargs)

    monkeypatch.setattr(target.os, "link", racing_link)
    try:
        with pytest.raises(FileExistsError):
            target._stage_payload(directory_fd, "artifact", payload, digest)
        assert (tmp_path / "artifact").read_bytes() == b"racing victim"
        assert not list(tmp_path.glob(".artifact.*.tmp"))
    finally:
        os.close(directory_fd)


@pytest.mark.skipif(os.geteuid() != 0, reason="authoritative staging requires root ownership")
def test_authoritative_source_path_rebind_keeps_opened_inode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    original_payload = b"a" * (1024 * 1024 + 17)
    source = tmp_path / "source"
    source.write_bytes(original_payload)
    source.chmod(0o644)
    replacement = tmp_path / "replacement"
    replacement.write_bytes(b"malicious")
    replacement.chmod(0o644)
    original_read = target.os.read
    replaced = False

    def racing_read(descriptor: int, size: int) -> bytes:
        nonlocal replaced
        if not replaced:
            replaced = True
            os.replace(replacement, source)
        return original_read(descriptor, size)

    monkeypatch.setattr(target.os, "read", racing_read)
    observed = target._read_authoritative_payload(
        source,
        hashlib.sha256(original_payload).hexdigest(),
        expected_size=len(original_payload),
    )
    assert observed == original_payload
    assert source.read_bytes() == b"malicious"


@pytest.mark.skipif(os.geteuid() != 0, reason="authoritative staging requires root ownership")
def test_staging_publishes_once_with_root_owned_single_link(tmp_path: Path) -> None:
    payload = b"fixed runner"
    digest = hashlib.sha256(payload).hexdigest()
    directory_fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        target._stage_payload(directory_fd, "artifact", payload, digest)
        target._stage_payload(directory_fd, "artifact", payload, digest)
    finally:
        os.close(directory_fd)
    destination = tmp_path / "artifact"
    metadata = destination.lstat()
    assert destination.read_bytes() == payload
    assert metadata.st_uid == metadata.st_gid == 0
    assert stat.S_IMODE(metadata.st_mode) == 0o644
    assert metadata.st_nlink == 1
