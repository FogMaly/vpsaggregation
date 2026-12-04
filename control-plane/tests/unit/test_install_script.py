import hashlib
import json
import os
import socket
import subprocess
from pathlib import Path

from app.api.routes.install import INSTALL_SCRIPT


AGENT_INSTALL_PATH = Path(__file__).resolve().parents[3] / "agent" / "install.sh"
AGENT_INSTALL_SCRIPT = AGENT_INSTALL_PATH.read_text(encoding="utf-8")


def _bind_unix_socket(path: Path) -> None:
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))


def _linux_netns_helper_functions() -> str:
    setup = INSTALL_SCRIPT.split('setup_linux_isolated_overlay() {', 1)[1].split(
        '\n}\n\nremove_cron_entry()', 1
    )[0]
    helper = setup.split("cat <<'NETNS_HELPER'\n", 1)[1].split(
        '\nNETNS_HELPER', 1
    )[0]
    functions = helper.rsplit('\ncase "${1:-}" in', 1)[0]
    return (
        'NS_ADDRESS="${NS_ADDRESS:-198.18.248.2/30}"\n'
        'PORT_SOCKET_NAME="${PORT_SOCKET_NAME:-vpsaggregation-overlay-port.socket}"\n'
        + functions
    )


def test_rendered_installer_has_valid_bash_syntax():
    result = subprocess.run(
        ["bash", "-n"],
        input=INSTALL_SCRIPT,
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_systemd_heartbeat_has_a_hard_remote_work_deadline():
    service = INSTALL_SCRIPT.split('cat >"$SERVICE_FILE" <<EOF', 1)[1].split(
        '\nEOF', 1
    )[0]

    assert "Type=oneshot" in service
    assert "TimeoutStartSec=420s" in service
    assert "TimeoutStopSec=15s" in service
    assert "KillMode=control-group" in service


def test_linux_overlay_has_no_default_daemon_or_remote_install_fallback():
    assert 'https://tailscale.com/install.sh' not in INSTALL_SCRIPT
    assert 'tailscale_default_without_proxy' not in INSTALL_SCRIPT
    assert 'systemctl enable --now tailscaled' not in INSTALL_SCRIPT
    assert "tailscaled_unit_dependencies=$'Requires=tailscaled.service" not in INSTALL_SCRIPT
    recovery = INSTALL_SCRIPT.split(
        'recover_connected_managed_enrollment() {', 1
    )[1].split('\n}\n\nclaim_managed_node_enrollment()', 1)[0]
    linux_branch = recovery.split("if [[ \"$DETECTED_PLATFORM\" == \"linux\" ]]", 1)[1]
    assert 'tailscale --socket="$LINUX_OVERLAY_SOCKET" status --json' in linux_branch
    assert 'elif [[ "$DETECTED_PLATFORM" == "linux" ]]; then' in linux_branch


def test_linux_prebootstrap_capabilities_run_before_bootstrap_pak_request():
    approval = INSTALL_SCRIPT.split('await_device_enrollment_approval() {', 1)[1].split(
        '\n}\n\nif [[ "$ENROLLMENT_RESUME_STAGE"', 1
    )[0]
    bootstrap_call = approval.index(
        '"$ENDPOINT/device-enrollments/$DEVICE_ENROLLMENT_ID/bootstrap"'
    )
    assert approval.index('linux_site_gateway_prebootstrap_guard') < bootstrap_call
    assert approval.index('setup_linux_isolated_overlay') < bootstrap_call
    assert approval.index('verify_linux_isolated_overlay_egress') < bootstrap_call
    invocation = INSTALL_SCRIPT.split(
        'if [[ "$ENROLLMENT_RESUME_STAGE" != "identity_bound"', 1
    )[1].split('cleanup_existing_install', 1)[0]
    assert invocation.index('prebootstrap_private_network_capabilities') < invocation.index(
        'await_device_enrollment_approval'
    )


def test_linux_prebootstrap_reports_precise_failure_stage():
    preflight = INSTALL_SCRIPT.split(
        'prebootstrap_private_network_capabilities() {', 1
    )[1].split('\n}\n\nawait_device_enrollment_approval()', 1)[0]
    approval = INSTALL_SCRIPT.split('await_device_enrollment_approval() {', 1)[1].split(
        '\n}\n\nif [[ "$ENROLLMENT_RESUME_STAGE"', 1
    )[0]

    capability_message = (
        'INSTALL_FAILURE_MESSAGE="Linux isolated Overlay capability preflight failed"'
    )
    setup_message = 'INSTALL_FAILURE_MESSAGE="Linux isolated Overlay setup failed"'
    egress_message = (
        'INSTALL_FAILURE_MESSAGE="Linux isolated Overlay egress verification failed"'
    )
    bootstrap_message = 'INSTALL_FAILURE_MESSAGE="Approved device bootstrap failed"'
    assert preflight.index(capability_message) < preflight.index(
        'preflight_linux_isolated_overlay_capabilities'
    )
    assert approval.index(setup_message) < approval.index(
        'setup_linux_isolated_overlay || return 1'
    )
    assert approval.index(egress_message) < approval.index(
        'verify_linux_isolated_overlay_egress || return 1'
    )
    assert approval.index(bootstrap_message) < approval.index('bootstrap_output="$({')


def test_failed_linux_prebootstrap_never_calls_the_pak_endpoint(tmp_path: Path):
    pak_endpoint = tmp_path / 'bootstrap-endpoint.called'
    harness = f'''set -euo pipefail
ENROLLMENT_RESUME_STAGE=claimed
prebootstrap_private_network_capabilities() {{ return 1; }}
await_device_enrollment_approval() {{ : >{str(pak_endpoint)!r}; }}
if (
  if [[ "$ENROLLMENT_RESUME_STAGE" != "identity_bound" && \
    "$ENROLLMENT_RESUME_STAGE" != "overlay_joined" ]]; then
    prebootstrap_private_network_capabilities && await_device_enrollment_approval
  fi
); then
  exit 80
fi
[[ ! -e {str(pak_endpoint)!r} ]]
'''
    result = subprocess.run(
        ['bash', '-c', harness], capture_output=True, text=True, timeout=5
    )
    assert result.returncode == 0, result.stderr


def test_linux_site_gateway_is_rejected_before_bootstrap_request(tmp_path: Path):
    guard = INSTALL_SCRIPT.split('linux_site_gateway_prebootstrap_guard() {', 1)[1].split(
        '\n}\n\nprebootstrap_private_network_capabilities()', 1
    )[0]
    bootstrap_called = tmp_path / 'bootstrap.called'
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
DEVICE_REQUESTED_GROUP=site-gateway
linux_site_gateway_prebootstrap_guard() {{{guard}
}}
bootstrap() {{ : >{str(bootstrap_called)!r}; }}
if linux_site_gateway_prebootstrap_guard; then bootstrap; exit 80; fi
[[ ! -e {str(bootstrap_called)!r} ]]
'''
    result = subprocess.run(
        ['bash', '-c', harness], capture_output=True, text=True, timeout=5
    )
    assert result.returncode == 0, result.stderr
    assert 'always isolated' in result.stderr


def test_linux_logged_out_states_never_query_the_default_socket():
    preflight = INSTALL_SCRIPT.split('tailscale_control_preflight() {', 1)[1].split(
        '\n}\n\nread_overlay_runtime_identity()', 1
    )[0]
    assert 'tailscale_without_proxy status --json' in preflight
    assert 'tailscale_without_proxy debug prefs' in preflight
    assert 'tailscale status --json' not in preflight
    assert 'tailscale debug prefs' not in preflight
    assert 'backend_state in {"NeedsLogin", "NoState"}' in preflight
    assert 'prefs.get("LoggedOut") is True' in preflight


def test_linux_overlay_resolver_uses_fsync_and_atomic_replace():
    resolver = INSTALL_SCRIPT.split('prepare_linux_overlay_resolver() {', 1)[1].split(
        '\n}\n\nverify_linux_isolated_overlay_egress()', 1
    )[0]
    assert 'tempfile.mkstemp(' in resolver
    assert 'os.fsync(descriptor)' in resolver
    assert 'os.replace(temporary, target)' in resolver
    assert 'os.fsync(directory)' in resolver


def test_linux_overlay_teardown_requires_exact_units_disable_and_inactive():
    teardown = INSTALL_SCRIPT.split('teardown_linux_isolated_overlay() {', 1)[1].split(
        '\n}\n\nlinux_overlay_capabilities_present()', 1
    )[0]
    assert 'linux_overlay_services_are_authoritative' in teardown
    assert 'systemctl disable "$LINUX_OVERLAY_UNIT_NAME"' in teardown
    assert 'systemctl disable "$LINUX_OVERLAY_NETNS_UNIT_NAME"' in teardown
    assert teardown.count('linux_overlay_unit_is_inactive') >= 3
    assert '|| true' not in '\n'.join(
        line for line in teardown.splitlines() if 'systemctl disable' in line
    )


def test_linux_new_overlay_rollback_repairs_only_root_owned_transaction_state():
    setup = INSTALL_SCRIPT.split('setup_linux_isolated_overlay() {', 1)[1].split(
        '\n}\n\nremove_cron_entry()', 1
    )[0]
    rollback = setup.split('rollback_new_linux_isolated_overlay() {', 1)[1].split(
        '\n  }\n  fail_new_linux_isolated_overlay()', 1
    )[0]
    assert '[[ -f "$LINUX_OVERLAY_STATE_FILE" && ! -L "$LINUX_OVERLAY_STATE_FILE"' in rollback
    assert "stat -c '%u:%g' \"$LINUX_OVERLAY_STATE_FILE\"" in rollback
    assert 'chmod 0600 "$LINUX_OVERLAY_STATE_FILE"' in rollback
    assert rollback.index('chmod 0600 "$LINUX_OVERLAY_STATE_FILE"') < rollback.index(
        'remove_linux_overlay_owned_paths'
    )
    assert 'linux_overlay_unit_file_state_is "$LINUX_OVERLAY_UNIT_NAME" disabled' in rollback
    assert 'linux_overlay_unit_file_state_is "$LINUX_OVERLAY_PORT_SERVICE_NAME" static' in rollback


def test_linux_overlay_socket_ready_retries_transient_resource_readback(
    tmp_path: Path,
):
    helper = _linux_netns_helper_functions()
    state_file = tmp_path / 'tailscaled.state'
    socket_dir = tmp_path / 'run'
    socket_file = socket_dir / 'tailscaled.sock'
    attempts = tmp_path / 'attempts'
    socket_dir.mkdir()
    state_file.write_text('{}', encoding='ascii')
    state_file.chmod(0o600)
    _bind_unix_socket(socket_file)
    harness = f'''set -euo pipefail
UDP_PORT=41642
STATE_FILE={str(state_file)!r}
SOCKET_FILE={str(socket_file)!r}
SOCKET_GROUP=root
{helper}
verify_resources() {{
  local count=0
  [[ -f {str(attempts)!r} ]] && count="$(cat {str(attempts)!r})"
  count=$((count + 1))
  printf '%s' "$count" >{str(attempts)!r}
  [[ "$count" -ge 3 ]]
}}
socket_ready
'''
    result = subprocess.run(
        ['bash', '-c', harness], capture_output=True, text=True, timeout=5
    )
    assert result.returncode == 0, result.stderr
    assert attempts.read_text(encoding='ascii') == '3'
    assert state_file.stat().st_mode & 0o777 == 0o600
    assert socket_file.stat().st_mode & 0o777 == 0o660


def test_linux_overlay_reclaims_only_empty_claimed_managed_setup(tmp_path: Path):
    start = INSTALL_SCRIPT.index('linux_overlay_abandoned_setup_is_reclaimable() {')
    end = INSTALL_SCRIPT.index('\n}\n\nreclaim_linux_overlay_abandoned_setup()', start) + 3
    function = INSTALL_SCRIPT[start:end]
    state_file = tmp_path / 'tailscaled.state'
    state_file.write_text('{}', encoding='ascii')
    state_file.chmod(0o600)
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
MANAGED_NODE_ENROLLMENT=true
ENROLLMENT_RESUME_STAGE=claimed
LINUX_OVERLAY_MARKER={str(tmp_path / 'marker')!r}
LINUX_OVERLAY_STATE_FILE={str(state_file)!r}
LINUX_OVERLAY_SOCKET={str(tmp_path / 'tailscaled.sock')!r}
LINUX_OVERLAY_UNIT_NAME=vpsaggregation-overlay.service
LINUX_OVERLAY_NETNS_UNIT_NAME=vpsaggregation-overlay-netns.service
LINUX_OVERLAY_PORT_SOCKET_NAME=vpsaggregation-overlay-port.socket
LINUX_OVERLAY_PORT_SERVICE_NAME=vpsaggregation-overlay-port.service
linux_overlay_kernel_resource_exists() {{ return 1; }}
linux_overlay_services_are_authoritative() {{ return 0; }}
linux_overlay_unit_is_inactive() {{ return 0; }}
linux_overlay_unit_file_state_is() {{
  [[ ( "$1" == "$LINUX_OVERLAY_PORT_SERVICE_NAME" && "$2" == static ) || "$2" == disabled ]]
}}
{function}
linux_overlay_abandoned_setup_is_reclaimable
'''
    accepted = subprocess.run(
        ['bash', '-c', harness], capture_output=True, text=True, timeout=5
    )
    assert accepted.returncode == 0, accepted.stderr

    # A newline around an otherwise empty JSON store contains no identity.
    state_file.write_text(' \t{}\r\n', encoding='ascii')
    accepted_with_newline = subprocess.run(
        ['bash', '-c', harness], capture_output=True, text=True, timeout=5
    )
    assert accepted_with_newline.returncode == 0, accepted_with_newline.stderr

    state_file.write_text('{"PrivateKey":"must-not-delete"}', encoding='ascii')
    rejected = subprocess.run(
        ['bash', '-c', harness], capture_output=True, text=True, timeout=5
    )
    assert rejected.returncode != 0
    assert state_file.read_text() == '{"PrivateKey":"must-not-delete"}'
    assert 'must-not-delete' not in rejected.stdout + rejected.stderr


def test_linux_resume_egress_failure_prevents_tailscale_or_pak_use(tmp_path: Path):
    join = INSTALL_SCRIPT.split('join_private_network() {', 1)[1].split(
        '\n}\n\njoin_private_network', 1
    )[0]
    marker = tmp_path / 'overlay-netns.env'
    marker.write_text('managed\n', encoding='utf-8')
    mutation = tmp_path / 'tailscale.called'
    pak_file = tmp_path / 'pak-file'
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
ENROLLMENT_RESUME_STAGE=overlay_joined
INSTALL_FAILURE_MESSAGE=""
LINUX_ISOLATED_OVERLAY=false
LINUX_OVERLAY_EXPECTED_PEER_ID=101
LINUX_OVERLAY_MARKER={str(marker)!r}
OVERLAY_IP=100.96.0.4
OVERLAY_AUTH_KEY=one-use-pak
OVERLAY_AUTH_KEY_FILE={str(pak_file)!r}
NETWORK_ENROLLMENT_ID=nenr-test
registered_node_id=node-test
ensure_overlay_client() {{ :; }}
linux_overlay_select_existing() {{ LINUX_ISOLATED_OVERLAY=true; }}
linux_overlay_start_managed_services() {{ :; }}
verify_linux_isolated_overlay_egress() {{ return 1; }}
tailscale_without_proxy() {{ : >{str(mutation)!r}; return 1; }}
read_overlay_runtime_identity() {{ : >{str(mutation)!r}; return 1; }}
join_private_network() {{{join}
}}
if join_private_network; then exit 80; fi
[[ ! -e {str(mutation)!r} && ! -e {str(pak_file)!r} ]]
'''
    result = subprocess.run(
        ['bash', '-c', harness], capture_output=True, text=True, timeout=5
    )
    assert result.returncode == 0, result.stderr
    assert 'failed DNS/control HTTPS verification' in result.stderr


def test_linux_missing_overlay_executables_fail_without_mutation(tmp_path: Path):
    ensure = INSTALL_SCRIPT.split('ensure_overlay_client() {', 1)[1].split(
        '\n}\n\ntailscale_without_proxy()', 1
    )[0]
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    for name in ('command', 'curl', 'systemctl', 'ip'):
        path = fake_bin / name
        path.write_text(
            '#!/usr/bin/env bash\nprintf \'%s\\n\' "$0 $*" >>"$VPSAGG_TEST_CALLS"\nexit 97\n',
            encoding='utf-8',
        )
        path.chmod(0o755)
    calls = tmp_path / 'calls'
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
ensure_overlay_client() {{{ensure}
}}
if ensure_overlay_client; then exit 80; fi
'''
    result = subprocess.run(
        ['/bin/bash', '-c', harness],
        env={'PATH': '/usr/bin:/bin', 'VPSAGG_TEST_CALLS': str(calls)},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert not calls.exists()
    assert 'requires a preinstalled tailscale' in result.stderr


def test_linux_overlay_integrity_rejects_tamper_and_systemd_dropins(tmp_path: Path):
    start = INSTALL_SCRIPT.index('linux_overlay_integrity_version() {')
    end = INSTALL_SCRIPT.index('\n\nvalidate_linux_overlay_configuration()', start)
    functions = INSTALL_SCRIPT[start:end]
    helper = tmp_path / 'helper'
    netns_unit = tmp_path / 'netns.service'
    overlay_unit = tmp_path / 'overlay.service'
    port_socket = tmp_path / 'port.socket'
    port_service = tmp_path / 'port.service'
    manifest = tmp_path / 'integrity'
    for path, mode, payload in (
        (helper, 0o755, '#!/bin/sh\nexit 0\n'),
        (netns_unit, 0o644, '[Service]\nExecStart=/bin/true\n'),
        (overlay_unit, 0o644, '[Service]\nExecStart=/bin/true\n'),
        (port_socket, 0o644, '[Socket]\nListenDatagram=0.0.0.0:41642\n'),
        (port_service, 0o644, '[Service]\nExecStart=/bin/false\n'),
    ):
        path.write_text(payload, encoding='ascii')
        path.chmod(mode)
    manifest.write_text(
        'VERSION=2\nOWNER=vpsaggregation\n'
        f'HELPER_SHA256={hashlib.sha256(helper.read_bytes()).hexdigest()}\n'
        f'NETNS_UNIT_SHA256={hashlib.sha256(netns_unit.read_bytes()).hexdigest()}\n'
        f'OVERLAY_UNIT_SHA256={hashlib.sha256(overlay_unit.read_bytes()).hexdigest()}\n'
        f'PORT_SOCKET_SHA256={hashlib.sha256(port_socket.read_bytes()).hexdigest()}\n'
        f'PORT_SERVICE_SHA256={hashlib.sha256(port_service.read_bytes()).hexdigest()}\n',
        encoding='ascii',
    )
    manifest.chmod(0o600)
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    calls = tmp_path / 'systemctl.calls'
    systemctl = fake_bin / 'systemctl'
    systemctl.write_text(
        '''#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >>"$VPSAGG_TEST_CALLS"
case "$*" in
  *LoadState*) printf loaded ;;
  *FragmentPath*vpsaggregation-overlay-netns.service*) printf '%s' "$VPSAGG_NETNS_UNIT" ;;
  *FragmentPath*vpsaggregation-overlay.service*) printf '%s' "$VPSAGG_OVERLAY_UNIT" ;;
  *FragmentPath*vpsaggregation-overlay-port.socket*) printf '%s' "$VPSAGG_PORT_SOCKET" ;;
  *FragmentPath*vpsaggregation-overlay-port.service*) printf '%s' "$VPSAGG_PORT_SERVICE" ;;
  *DropInPaths*) printf '%s' "${VPSAGG_DROPINS:-}" ;;
esac
''',
        encoding='utf-8',
    )
    systemctl.chmod(0o755)
    base = f'''set -euo pipefail
LINUX_OVERLAY_INTEGRITY_FILE={str(manifest)!r}
LINUX_OVERLAY_HELPER={str(helper)!r}
LINUX_OVERLAY_NETNS_UNIT_FILE={str(netns_unit)!r}
LINUX_OVERLAY_UNIT_FILE={str(overlay_unit)!r}
LINUX_OVERLAY_PORT_SOCKET_FILE={str(port_socket)!r}
LINUX_OVERLAY_PORT_SERVICE_FILE={str(port_service)!r}
LINUX_OVERLAY_NETNS_UNIT_NAME=vpsaggregation-overlay-netns.service
LINUX_OVERLAY_UNIT_NAME=vpsaggregation-overlay.service
LINUX_OVERLAY_PORT_SOCKET_NAME=vpsaggregation-overlay-port.socket
LINUX_OVERLAY_PORT_SERVICE_NAME=vpsaggregation-overlay-port.service
{functions}
'''
    environment = {
        **os.environ,
        'PATH': f'{fake_bin}:{os.environ["PATH"]}',
        'VPSAGG_TEST_CALLS': str(calls),
        'VPSAGG_NETNS_UNIT': str(netns_unit),
        'VPSAGG_OVERLAY_UNIT': str(overlay_unit),
        'VPSAGG_PORT_SOCKET': str(port_socket),
        'VPSAGG_PORT_SERVICE': str(port_service),
    }
    valid = subprocess.run(
        ['bash', '-c', base + 'linux_overlay_services_are_authoritative\n'],
        env=environment,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert valid.returncode == 0, valid.stderr
    helper.write_text('#!/bin/sh\nexit 9\n', encoding='ascii')
    tampered = subprocess.run(
        ['bash', '-c', base + 'if linux_overlay_services_are_authoritative; then exit 80; fi\n'],
        env=environment,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert tampered.returncode == 0, tampered.stderr
    helper.write_text('#!/bin/sh\nexit 0\n', encoding='ascii')
    dropin = subprocess.run(
        ['bash', '-c', base + 'if linux_overlay_services_are_authoritative; then exit 80; fi\n'],
        env={**environment, 'VPSAGG_DROPINS': '/etc/systemd/system/foreign.conf'},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert dropin.returncode == 0, dropin.stderr


def test_heartbeat_reports_real_control_plane_latency():
    assert 'agent_version="bash-0.5"' in INSTALL_SCRIPT
    assert 'INTERVAL_SECONDS="15"' in INSTALL_SCRIPT
    assert 'control_probe_url="$control_base/health"' in INSTALL_SCRIPT
    assert "-w '%{time_total}'" in INSTALL_SCRIPT
    assert 'payload="{\\"rtt_ms\\":$control_rtt_ms' in INSTALL_SCRIPT
    assert 'payload="{\\"rtt_ms\\":1' not in INSTALL_SCRIPT


def test_existing_node_identity_is_resolved_without_a_fake_heartbeat():
    assert 'curl -sS "$candidate/nodes/self"' in INSTALL_SCRIPT
    token_resolution = INSTALL_SCRIPT.split('if [[ -z "$registered_node_id" ]]', 1)[1].split('cleanup_existing_install', 1)[0]
    assert '/nodes/heartbeat' not in token_resolution


def test_existing_node_claims_only_an_owner_prepared_managed_enrollment():
    managed = INSTALL_SCRIPT.split('claim_managed_node_enrollment() {', 1)[1].split(
        '\n}\n\nclaim_managed_node_enrollment', 1
    )[0]
    assert '"$ENDPOINT/device-enrollments/managed/claim"' in managed
    assert '--config <(node_token_curl_config)' in managed
    assert '"node_token"' not in managed
    assert '404)' in managed
    assert '409)' in managed
    assert 'cannot be safely recovered' in managed
    assert 'save_enrollment_resume' in managed
    assert 'claimed_token="$(json_field "$claim_response" claim_token)"' in managed
    assert 'DEVICE_CLAIM_TOKEN="$claimed_token"' in managed
    assert 'claim_state" != "claimed"' in managed
    assert '"terminal_resume_proof"' in managed
    assert '--data-binary @"$MANAGED_CLAIM_PAYLOAD_FILE"' in managed
    assert 'clear_enrollment_resume' not in managed
    assert 'tailscale logout' not in managed
    assert 'tailscale down' not in managed
    assert 'tailscale reset' not in managed
    assert INSTALL_SCRIPT.index('claim_managed_node_enrollment\n') < INSTALL_SCRIPT.index(
        'await_device_enrollment_approval()'
    )


def test_data_plane_waits_for_managed_overlay_and_runs_on_synology():
    systemd_branch = INSTALL_SCRIPT.rsplit('if use_systemd; then', 1)[1].split(
        'elif use_launchd; then', 1
    )[0]
    synology_branch = INSTALL_SCRIPT.rsplit('elif use_synology_rc; then', 1)[1].split(
        'elif install_cron_entry; then', 1
    )[0]
    assert 'if [[ -n "$OVERLAY_IP" ]]; then' in systemd_branch
    assert 'if ! install_data_plane; then' in systemd_branch
    assert 'if [[ -n "$OVERLAY_IP" ]]; then' in synology_branch
    assert 'if ! install_data_plane; then' in synology_branch


def test_synology_uses_rc_service_instead_of_manual_heartbeat():
    assert 'use_synology_rc()' in INSTALL_SCRIPT
    assert 'Platform: Synology DSM / rc.d service' in INSTALL_SCRIPT
    assert 'nohup "\\$0" run' in INSTALL_SCRIPT
    assert 'VPSAggregation node files were installed, but the DSM service failed to start.' in INSTALL_SCRIPT


def test_synology_rc_service_is_managed_by_status_and_uninstall():
    assert '"$SYNOLOGY_RC_FILE" status' in INSTALL_SCRIPT
    assert '"$SYNOLOGY_RC_FILE" stop' in INSTALL_SCRIPT
    assert 'rm -f "$HEARTBEAT_BIN" "$SERVICE_FILE" "$TIMER_FILE" "$LAUNCHD_PLIST" "$SYNOLOGY_RC_FILE"' in INSTALL_SCRIPT


def test_synology_installs_isolated_consumer_without_touching_personal_tailnet():
    synology_join = INSTALL_SCRIPT.split('join_private_network_synology() {', 1)[1].split(
        '\n}\n\njoin_private_network()', 1
    )[0]
    assert '--tun=userspace-networking' in synology_join
    assert '--socket="$SYNOLOGY_OVERLAY_SOCKET" login' in synology_join
    assert '--state="\\$STATE_FILE"' in synology_join
    assert '--accept-dns=false' in synology_join
    assert '--accept-routes=false' in synology_join
    assert '--shields-up=true' in synology_join
    assert 'tailscale up' not in synology_join
    assert 'tailscale status --json' not in synology_join
    assert 'personal Tailscale was untouched' in synology_join
    assert "CONTROL_TUNNEL_RC='${SYNOLOGY_CONTROL_TUNNEL_RC_FILE:-/usr/local/etc/rc.d/vpsaggregation-control-tunnel.sh}'" in synology_join
    assert 'if [ -x "\\$CONTROL_TUNNEL_RC" ]; then' in synology_join
    assert "HTTPS_PROXY='http://127.0.0.1:20808'" in synology_join
    assert 'launch_tailscaled' in synology_join
    assert '</dev/null 9>&- &' in synology_join

    data_plane = INSTALL_SCRIPT.split('install_data_plane() {', 1)[1].split(
        '\n}\n\nif use_systemd', 1
    )[0]
    assert 'data_plane_modes="consumer"' in data_plane
    assert 'Synology Consumer requires the isolated managed Headscale LocalAPI socket.' in data_plane
    assert 'VPSAGG_DP_TAILSCALE_SOCKET=' in data_plane
    assert 'VPSAGG_DP_REQUIRE_LOCALAPI_IDENTITY=' in data_plane
    assert 'Synology requires a pre-created dedicated service account' in data_plane
    assert 'if ! id -u "$DATA_PLANE_USER"' in data_plane
    assert '/var/packages/Tailscale/target/bin/tailscaled' in INSTALL_SCRIPT
    assert 'SYNOLOGY_MANAGED_TAILSCALE_BIN_DIR="${VPSAGG_SYNOLOGY_MANAGED_TAILSCALE_BIN_DIR:-/usr/local/lib/vpsaggregation-overlay/bin}"' in INSTALL_SCRIPT
    assert '-x "$managed_tailscale_bin_dir/tailscaled"' in INSTALL_SCRIPT
    assert 'Synology Consumer data must not use the DSM system partition.' in data_plane
    assert 'max(candidates)[1] + "/vpsaggregation"' in data_plane
    assert 'install -m 0700 "$synology_rc_tmp" "$DATA_PLANE_SYNOLOGY_RC_FILE"' in data_plane
    assert '    done\n    ;;\n  stop)' in data_plane
    assert '/bin/sh -n "$synology_rc_tmp"' in data_plane


def test_synology_resume_restarts_exact_managed_identity_without_login(tmp_path: Path):
    function = INSTALL_SCRIPT.split('join_private_network_synology() {', 1)[1].split(
        '\n}\n\njoin_private_network()', 1
    )[0]
    fake_bin = tmp_path / "bin"
    rc_dir = tmp_path / "rc.d"
    state_root = tmp_path / "state"
    socket_dir = tmp_path / "run"
    fake_bin.mkdir()
    rc_dir.mkdir()
    state_root.mkdir()
    socket_dir.mkdir()
    state_file = state_root / "tailscaled.state"
    state_file.write_text("managed-state", encoding="utf-8")
    status_file = tmp_path / "status.json"
    status_file.write_text(
        json.dumps(
            {
                "BackendState": "Running",
                "Self": {"ID": "101", "TailscaleIPs": ["100.96.0.4"]},
            }
        ),
        encoding="utf-8",
    )
    calls = tmp_path / "tailscale.calls"
    tailscale = fake_bin / "tailscale"
    tailscale.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >>"$VPSAGG_TEST_TAILSCALE_CALLS"
if [[ "${1:-}" == --socket=* && "${2:-}" == status && "${3:-}" == --json ]]; then
  cat "$VPSAGG_TEST_TAILSCALE_STATUS"
  exit 0
fi
if [[ "${1:-}" == --socket=* && "${2:-}" == debug && "${3:-}" == prefs ]]; then
  printf '%s\n' '{"ControlURL":"https://mesh.example.test"}'
  exit 0
fi
exit 97
""",
        encoding="utf-8",
    )
    tailscale.chmod(0o755)
    tailscaled = fake_bin / "tailscaled"
    tailscaled.write_text(
        """#!/usr/bin/env python3
import os
import signal
import socket
import sys
import time

if "--help" in sys.argv[1:]:
    print("-tun string userspace-networking -socket string -state string")
    raise SystemExit(0)
socket_path = next(value.split("=", 1)[1] for value in sys.argv[1:] if value.startswith("--socket="))
listener = socket.socket(socket.AF_UNIX)
listener.bind(socket_path)
listener.listen(1)
def stop(*_args):
    listener.close()
    raise SystemExit(0)
signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)
while True:
    time.sleep(1)
""",
        encoding="utf-8",
    )
    tailscaled.chmod(0o755)
    overlay_rc = rc_dir / "vpsaggregation-overlay.sh"
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=synology
DEVICE_REQUESTED_GROUP=storage
ENROLLMENT_RESUME_STAGE=overlay_joined
SYNOLOGY_OVERLAY_EXPECTED_PEER_ID=101
OVERLAY_IP=100.96.0.4
OVERLAY_LOGIN_SERVER=https://mesh.example.test
OVERLAY_AUTH_KEY=""
OVERLAY_AUTH_KEY_FILE=""
OVERLAY_HOSTNAME=node-synology
registered_node_id=node-synology
DEVICE_ENROLLMENT_ID=denr-synology
DATA_PLANE_USER=nobody
VPSAGG_TMP_DIR={str(tmp_path)!r}
SYNOLOGY_OVERLAY_ROOT={str(state_root)!r}
SYNOLOGY_OVERLAY_STATE_FILE={str(state_file)!r}
SYNOLOGY_OVERLAY_SOCKET_DIR={str(socket_dir)!r}
SYNOLOGY_OVERLAY_SOCKET={str(socket_dir / 'tailscaled.sock')!r}
SYNOLOGY_OVERLAY_RC_FILE={str(overlay_rc)!r}
SYNOLOGY_OVERLAY_PID_FILE={str(tmp_path / 'tailscaled.pid')!r}
SYNOLOGY_OVERLAY_LOG_FILE={str(tmp_path / 'tailscaled.log')!r}
save_enrollment_resume() {{ return 91; }}
join_private_network_synology() {{{function}
}}
join_private_network_synology
"$SYNOLOGY_OVERLAY_RC_FILE" stop
'''
    result = subprocess.run(
        ["bash", "-c", harness],
        env={
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "VPSAGG_TEST_TAILSCALE_CALLS": str(calls),
            "VPSAGG_TEST_TAILSCALE_STATUS": str(status_file),
        },
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "restored at 100.96.0.4" in result.stdout
    call_log = calls.read_text(encoding="utf-8")
    assert "status --json" in call_log
    assert "login" not in call_log
    assert 'did not return to Running state' in function


def test_connected_synology_recovery_restores_validated_control_url():
    recovery = INSTALL_SCRIPT.split('recover_connected_managed_enrollment() {', 1)[1].split(
        '\n}\n\nclaim_managed_node_enrollment()', 1
    )[0]
    assert 'debug prefs' in recovery
    assert '"$SYNOLOGY_OVERLAY_RC_FILE" start' in recovery
    assert 'connected_recovery_attempts' in recovery
    assert 'parsed_control.scheme != "https"' in recovery
    assert '"login_server": control_url.rstrip("/")' in recovery
    assert 'OVERLAY_LOGIN_SERVER="$(json_field "$recovered" login_server)"' in recovery


def test_synology_download_root_uses_strict_canonical_python_validation():
    assert 'SYNOLOGY_DOWNLOAD_ROOT_EXPLICIT="false"' in INSTALL_SCRIPT
    assert 'SYNOLOGY_DOWNLOAD_ROOT_EXPLICIT="true"' in INSTALL_SCRIPT
    assert 're.fullmatch(' in INSTALL_SCRIPT
    assert 'r"/volume[1-9][0-9]*/[A-Za-z0-9._-]+' in INSTALL_SCRIPT
    assert 'value != normalized' in INSTALL_SCRIPT
    assert 'os.path.islink(current)' in INSTALL_SCRIPT
    assert 'canonical directory below an existing /volumeN without symlink components' in INSTALL_SCRIPT


def test_synology_status_and_uninstall_manage_both_consumer_services():
    assert '"$SYNOLOGY_OVERLAY_RC_FILE" status' in INSTALL_SCRIPT
    assert '"$DATA_PLANE_SYNOLOGY_RC_FILE" status' in INSTALL_SCRIPT
    removal = INSTALL_SCRIPT.split('remove_data_plane_install() {', 1)[1].split(
        '\n}\n\nuninstall_node()', 1
    )[0]
    assert '"$DATA_PLANE_SYNOLOGY_RC_FILE" stop' in removal
    assert '"$SYNOLOGY_OVERLAY_RC_FILE" stop' in removal
    assert 'rm -rf -- "$SYNOLOGY_OVERLAY_ROOT"' in removal
    assert 'DATA_PLANE_STATE_ROOT' not in removal
    assert 'DATA_PLANE_DOWNLOAD_ROOT' not in removal


def test_installer_reports_success_and_failure_to_control_plane():
    assert '"$ENDPOINT/nodes/install-result"' in INSTALL_SCRIPT
    assert 'report_install_result "failed" "$INSTALL_SCHEDULER" "$INSTALL_FAILURE_MESSAGE"' in INSTALL_SCRIPT
    assert 'report_install_result "success" "$INSTALL_SCHEDULER" "$INSTALL_SUCCESS_MESSAGE"' in INSTALL_SCRIPT
    assert 'trap report_install_failure_on_exit EXIT' in INSTALL_SCRIPT


def test_enrollment_recovery_is_cleared_only_after_success_callback():
    callback = INSTALL_SCRIPT.split(
        'if report_install_result "success"', 1
    )[1].split("DEVICE_CLAIM_TOKEN=\"\"", 1)[0]
    success_branch = callback.split("else\n", 1)[0]
    failure_branch = callback.split("else\n", 1)[1]
    assert 'INSTALL_RESULT_REPORTED="true"' in success_branch
    assert "clear_enrollment_resume" in success_branch
    assert 'INSTALL_FAILURE_MESSAGE=' in failure_branch
    assert 'exit 1' in failure_branch
    assert "clear_enrollment_resume" not in failure_branch


def test_bash_control_channel_durably_queues_claim_bound_results():
    assert 'REMOTE_EXEC_RESULT_DIR=' in INSTALL_SCRIPT
    assert 'remote-exec-results' in INSTALL_SCRIPT
    assert 'pending_count=' in INSTALL_SCRIPT
    assert '"$pending_count" -ge 64' in INSTALL_SCRIPT
    assert '"$task_id" =~ ^rex_[0-9a-f]{16}$' in INSTALL_SCRIPT
    assert '"$timeout_seconds" -gt 300' in INSTALL_SCRIPT
    assert '--data-binary @"$result_file"' in INSTALL_SCRIPT
    assert 'mv -f -- "$result_tmp" "$result_file"' in INSTALL_SCRIPT
    assert '200|201|204|400|401|403|404|409|422' in INSTALL_SCRIPT
    remote_exec = INSTALL_SCRIPT.split('claim_url="$CONTROL_PLANE_URL/nodes/$NODE_ID/exec/claim"', 1)[1]
    assert '-d "$result_payload"' not in remote_exec


def test_missing_scheduler_is_an_install_failure():
    fallback = INSTALL_SCRIPT.rsplit('else\n  INSTALL_SCHEDULER="none"', 1)[1]
    assert 'No supported scheduler detected' in fallback
    assert 'exit 1' in fallback


def test_installer_joins_headscale_without_persisting_the_auth_key():
    assert '--overlay-login-server' in INSTALL_SCRIPT
    assert '--overlay-auth-key-stdin' in INSTALL_SCRIPT
    assert 'https://tailscale.com/install.sh' not in INSTALL_SCRIPT
    assert 'requires a preinstalled $required_command executable' in INSTALL_SCRIPT
    assert 'tailscale_without_proxy up \\' in INSTALL_SCRIPT
    assert '--auth-key="file:$OVERLAY_AUTH_KEY_FILE"' in INSTALL_SCRIPT
    assert 'mktemp "$VPSAGG_TMP_DIR/vpsagg-tailscale-auth.XXXXXX"' in INSTALL_SCRIPT
    assert 'chmod 0600 "$OVERLAY_AUTH_KEY_FILE"' in INSTALL_SCRIPT
    assert 'trap report_install_failure_on_exit EXIT' in INSTALL_SCRIPT
    assert 'rm -f -- "$OVERLAY_AUTH_KEY_FILE"' in INSTALL_SCRIPT
    assert 'ACCEPT_DNS="true"' in INSTALL_SCRIPT
    assert '--no-accept-dns' in INSTALL_SCRIPT
    assert '--accept-dns="$effective_accept_dns"' in INSTALL_SCRIPT
    assert '--shields-up=true' in INSTALL_SCRIPT
    env_file = INSTALL_SCRIPT.split('cat >"$ENV_FILE" <<EOF', 1)[1].split('EOF', 1)[0]
    assert 'OVERLAY_LOGIN_SERVER=' in env_file
    assert 'OVERLAY_IP=' in env_file
    assert 'OVERLAY_AUTH_KEY=' not in env_file


def test_managed_linux_keeps_inbound_shield_until_verified_identity_binding(tmp_path):
    join = INSTALL_SCRIPT.split('join_private_network() {', 1)[1].split(
        '\n}\n\njoin_private_network', 1
    )[0]
    release = INSTALL_SCRIPT.split('release_private_network_shields() {', 1)[1].split(
        '\n}\n\nrelease_private_network_shields', 1
    )[0]
    assert '--shields-up=true' in join
    assert 'tailscale_without_proxy set --shields-up=true' in join
    assert '"$ENROLLMENT_RESUME_STAGE" != "identity_bound"' in release
    assert 'tailscale_without_proxy set --shields-up=false' in release
    assert 'tailscale_shields_state' in release
    assert 'OVERLAY_ENROLLMENT_SHIELD_ARMED' in release
    assert INSTALL_SCRIPT.index('\nbind_network_identity\n') < INSTALL_SCRIPT.index(
        '\nwait_for_connected_overlay_settlement\n'
    ) < INSTALL_SCRIPT.index(
        '\nrelease_private_network_shields\n'
    )
    settlement = INSTALL_SCRIPT.split('wait_for_connected_overlay_settlement() {', 1)[
        1
    ].split('\n}\n\nwait_for_connected_overlay_settlement', 1)[0]
    assert settlement.count('verify_connected_overlay_checkpoint') == 2
    assert 'sleep "$OVERLAY_POLICY_SETTLE_SECONDS"' in settlement
    assert 'OVERLAY_POLICY_SETTLE_SECONDS="10"' in INSTALL_SCRIPT
    checkpoint = INSTALL_SCRIPT.split('verify_connected_overlay_checkpoint() {', 1)[
        1
    ].split('\n}\n\nwait_for_connected_overlay_settlement', 1)[0]
    assert '"$ENDPOINT/device-enrollments/self"' in checkpoint
    assert checkpoint.count('node_token_curl_config') == 2
    assert 'enrollment_claim_curl_config' not in checkpoint

    capture = tmp_path / "tailscale-set.argv"
    function = f"release_private_network_shields() {{{release}\n}}"
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
OVERLAY_IP=100.64.0.10
NETWORK_ENROLLMENT_ID=enroll-test
INSTALL_FAILURE_MESSAGE=""
OVERLAY_ENROLLMENT_SHIELD_ARMED=false
ENROLLMENT_RESUME_STAGE=overlay_joined
LINUX_ISOLATED_OVERLAY=false
tailscale_without_proxy() {{ printf '%s\\n' "$*" >>{str(capture)!r}; }}
tailscale_shields_state() {{ printf false; }}
{function}
release_private_network_shields
[[ ! -e {str(capture)!r} ]]
OVERLAY_ENROLLMENT_SHIELD_ARMED=true
if release_private_network_shields; then
  exit 80
fi
[[ ! -e {str(capture)!r} ]]
ENROLLMENT_RESUME_STAGE=identity_bound
release_private_network_shields
grep -Fx 'set --shields-up=false' {str(capture)!r} >/dev/null
'''
    result = subprocess.run(
        ["bash", "-c", harness], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_shield_release_failure_is_fail_closed(tmp_path):
    release = INSTALL_SCRIPT.split('release_private_network_shields() {', 1)[1].split(
        '\n}\n\nrelease_private_network_shields', 1
    )[0]
    function = f"release_private_network_shields() {{{release}\n}}"
    capture = tmp_path / "tailscale-set.argv"
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
OVERLAY_IP=100.64.0.10
NETWORK_ENROLLMENT_ID=enroll-test
ENROLLMENT_RESUME_STAGE=identity_bound
INSTALL_FAILURE_MESSAGE=""
OVERLAY_ENROLLMENT_SHIELD_ARMED=true
LINUX_ISOLATED_OVERLAY=false
tailscale_without_proxy() {{ printf '%s\\n' "$*" >>{str(capture)!r}; return 0; }}
tailscale_shields_state() {{ printf true; }}
{function}
if release_private_network_shields; then
  exit 81
fi
[[ "$INSTALL_FAILURE_MESSAGE" == "Private-network enrollment shield release failed" ]]
grep -Fx 'set --shields-up=false' {str(capture)!r} >/dev/null
grep -Fx 'set --shields-up=true' {str(capture)!r} >/dev/null
[[ "$OVERLAY_ENROLLMENT_SHIELD_ARMED" == "true" ]]
'''
    result = subprocess.run(
        ["bash", "-c", harness], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_managed_linux_defaults_to_preserving_dns_unless_explicitly_enabled():
    assert '--accept-dns' in INSTALL_SCRIPT
    assert '--no-accept-dns' in INSTALL_SCRIPT
    start = INSTALL_SCRIPT.index(
        '# An already controlled Linux server should not have its resolver changed'
    )
    end = INSTALL_SCRIPT.index('\n\nINSTALL_RESULT_REPORTED=', start)
    policy = INSTALL_SCRIPT[start:end]

    cases = (
        ('linux', 'true', 'false', 'true', 'false'),
        ('linux', 'true', 'true', 'true', 'true'),
        ('linux', 'false', 'false', 'true', 'true'),
        ('macos', 'true', 'false', 'true', 'true'),
    )
    for platform, managed, explicit, initial, expected in cases:
        result = subprocess.run(
            ['bash', '-c', f'''set -euo pipefail
DETECTED_PLATFORM={platform!r}
MANAGED_NODE_ENROLLMENT={managed!r}
ACCEPT_DNS_EXPLICIT={explicit!r}
ACCEPT_DNS={initial!r}
{policy}
[[ "$ACCEPT_DNS" == {expected!r} ]]
'''],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr


def test_linux_isolated_overlay_uses_a_dedicated_kernel_namespace_and_socket():
    for declaration in (
        'LINUX_OVERLAY_NETNS="${VPSAGG_LINUX_OVERLAY_NETNS:-vpsaggregation-overlay}"',
        'LINUX_OVERLAY_HOST_VETH="${VPSAGG_LINUX_OVERLAY_HOST_VETH:-vpsaggu0}"',
        'LINUX_OVERLAY_NS_VETH="${VPSAGG_LINUX_OVERLAY_NS_VETH:-underlay0}"',
        'LINUX_OVERLAY_TUN="${VPSAGG_LINUX_OVERLAY_TUN:-vpsagg0}"',
        'LINUX_OVERLAY_STATE_FILE="$LINUX_OVERLAY_ROOT/tailscaled.state"',
        'LINUX_OVERLAY_SOCKET="${VPSAGG_LINUX_OVERLAY_SOCKET:-/run/vpsaggregation-overlay/tailscaled.sock}"',
        'LINUX_OVERLAY_UNDERLAY_CIDR="198.18.248.0/30"',
        'LINUX_OVERLAY_HOST_ADDRESS="198.18.248.1/30"',
        'LINUX_OVERLAY_NS_ADDRESS="198.18.248.2/30"',
        'LINUX_OVERLAY_UDP_PORT_MIN="41642"',
        'LINUX_OVERLAY_UDP_PORT_MAX="41662"',
        'LINUX_OVERLAY_NETNS_UNIT_NAME="vpsaggregation-overlay-netns.service"',
        'LINUX_OVERLAY_UNIT_NAME="vpsaggregation-overlay.service"',
        'LINUX_OVERLAY_PORT_SOCKET_NAME="vpsaggregation-overlay-port.socket"',
        'LINUX_OVERLAY_PORT_SERVICE_NAME="vpsaggregation-overlay-port.service"',
    ):
        assert declaration in INSTALL_SCRIPT

    setup = INSTALL_SCRIPT.split('setup_linux_isolated_overlay() {', 1)[1].split(
        '\n}\n\nremove_cron_entry()', 1
    )[0]
    generated_helper = setup.split("cat <<'NETNS_HELPER'\n", 1)[1].split(
        '\nNETNS_HELPER', 1
    )[0]
    assert '${UDP_PORT:-' not in generated_helper
    missing_port = subprocess.run(
        ['bash', '-c', 'set -u\n' + generated_helper],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert missing_port.returncode != 0
    syntax = subprocess.run(
        ['bash', '-n'],
        input=generated_helper,
        text=True,
        capture_output=True,
        timeout=5,
    )
    assert syntax.returncode == 0, syntax.stderr
    for required in (
        'ip netns add "$NETNS"',
        'ip link add "$HOST_VETH" type veth peer name "$NS_VETH"',
        'ip netns exec "$NETNS" ip route add default via "$GATEWAY"',
        'POSTROUTING -s "$UNDERLAY_CIDR"',
        '--state=$LINUX_OVERLAY_STATE_FILE',
        '--socket=$LINUX_OVERLAY_SOCKET',
        '--tun=$LINUX_OVERLAY_TUN',
        '--port=$LINUX_OVERLAY_UDP_PORT',
        'NetworkNamespacePath=/run/netns/$LINUX_OVERLAY_NETNS',
        'Requires=$LINUX_OVERLAY_NETNS_UNIT_NAME',
        'Requires=$LINUX_OVERLAY_PORT_SOCKET_NAME',
        'ListenDatagram=0.0.0.0:$LINUX_OVERLAY_UDP_PORT',
        'ExecStart=$LINUX_OVERLAY_HELPER setup',
        'ExecStop=$LINUX_OVERLAY_HELPER cleanup',
        'chown root:"$SOCKET_GROUP" "$SOCKET_FILE"',
        'chmod 0660 "$SOCKET_FILE"',
    ):
        assert required in setup
    assert '--tun=userspace-networking' not in setup
    assert '--port=0' not in setup
    assert 'PORT_SOCKET_SHA256=' in setup
    assert 'PORT_SERVICE_SHA256=' in setup
    # ExecStartPost inherits NetworkNamespacePath. It must explicitly perform
    # host-resource verification from the host namespace before granting the
    # data-plane group access to the LocalAPI socket.
    assert 'ExecStartPost=' in setup
    assert '$nsenter_bin --net=/proc/1/ns/net' in setup
    assert 'BindReadOnlyPaths=$LINUX_OVERLAY_RESOLV_CONF:/etc/resolv.conf' in setup
    assert 'ip -j -d link show dev "$HOST_VETH"' in generated_helper
    assert 'ip -j -d link show dev "$NS_VETH"' in generated_helper
    assert '/sys/class/net/$HOST_VETH' not in generated_helper
    assert '/sys/class/net/$NS_VETH' not in generated_helper
    assert setup.index('systemctl enable "$LINUX_OVERLAY_UNIT_NAME"') < setup.index(
        'linux_overlay_start_managed_services'
    )
    assert '{state_file.name, "derpmap.cached.json", "files", "profile-data"}' in setup
    assert 'for path in state_dir.rglob("*")' in setup
    data_plane = INSTALL_SCRIPT.split('install_data_plane() {', 1)[1].split(
        '\n}\n\nif use_systemd', 1
    )[0]
    assert (
        'data_plane_resolver_directive="BindReadOnlyPaths=$LINUX_OVERLAY_RESOLV_CONF:/etc/resolv.conf"'
        in data_plane
    )
    assert '$data_plane_resolver_directive' in data_plane


def test_linux_overlay_udp_port_selection_skips_bind_and_foreign_nat_conflicts(
    tmp_path: Path,
):
    start = INSTALL_SCRIPT.index('linux_overlay_udp_port_available() {')
    end = INSTALL_SCRIPT.index(
        '\n\nlinux_overlay_underlay_conflict_exists()', start
    )
    functions = INSTALL_SCRIPT[start:end]

    occupied = None
    for _ in range(100):
        candidate = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        candidate.bind(('0.0.0.0', 0))
        first_port = candidate.getsockname()[1]
        if first_port > 65533:
            candidate.close()
            continue
        try:
            for probe_port in (first_port + 1, first_port + 2):
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                    probe.bind(('0.0.0.0', probe_port))
        except OSError:
            candidate.close()
            continue
        occupied = candidate
        break
    assert occupied is not None

    try:
        for target in ('DNAT', 'REDIRECT', 'NETMAP'):
            inventory = tmp_path / f'{target.lower()}.nat'
            inventory.write_text(
                f'-A PREROUTING -p udp --dport {first_port + 1} '
                f'-j {target}\n',
                encoding='ascii',
            )
            harness = f'''set -euo pipefail
LINUX_OVERLAY_UDP_PORT=""
LINUX_OVERLAY_UDP_PORT_MIN={first_port}
LINUX_OVERLAY_UDP_PORT_MAX={first_port + 2}
{functions}
iptables-save() {{ cat "$VPSAGG_TEST_NAT_INVENTORY"; }}
select_linux_overlay_udp_port
printf '%s' "$LINUX_OVERLAY_UDP_PORT"
'''
            result = subprocess.run(
                ['bash', '-c', harness],
                env={**os.environ, 'VPSAGG_TEST_NAT_INVENTORY': str(inventory)},
                capture_output=True,
                text=True,
                timeout=5,
            )
            assert result.returncode == 0, (target, result.stderr)
            assert result.stdout == str(first_port + 2), target
    finally:
        occupied.close()


def test_linux_overlay_recovery_rejects_v1_and_port_mismatch_before_start(
    tmp_path: Path,
):
    start = INSTALL_SCRIPT.index('linux_overlay_v2_marker_udp_port() {')
    end = INSTALL_SCRIPT.index('\n\noverlay_socket_path()', start)
    functions = INSTALL_SCRIPT[start:end]
    marker = tmp_path / 'overlay-netns.env'
    calls = tmp_path / 'systemctl.calls'

    def run(
        marker_version: int,
        configured_port: str,
        integrity_version: int,
    ) -> subprocess.CompletedProcess[str]:
        marker.write_text(
            f'''VERSION={marker_version}
OWNER=vpsaggregation
BOOT_ID=11111111-1111-1111-1111-111111111111
NETNS=vpsaggregation-overlay
HOST_VETH=vpsaggu0
NS_VETH=underlay0
HOST_ADDRESS=198.18.248.1/30
NS_ADDRESS=198.18.248.2/30
GATEWAY=198.18.248.1
UNDERLAY_CIDR=198.18.248.0/30
UDP_PORT=41642
ORIGINAL_IP_FORWARD=1
IP_FORWARD_CHANGED=false
NETNS_ETC_PARENT_CREATED=false
''',
            encoding='ascii',
        )
        marker.chmod(0o600)
        calls.unlink(missing_ok=True)
        harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
LINUX_ISOLATED_OVERLAY=false
LINUX_OVERLAY_UDP_PORT={configured_port!r}
LINUX_OVERLAY_MARKER={str(marker)!r}
LINUX_OVERLAY_NETNS=vpsaggregation-overlay
LINUX_OVERLAY_HOST_VETH=vpsaggu0
LINUX_OVERLAY_NS_VETH=underlay0
LINUX_OVERLAY_HOST_ADDRESS=198.18.248.1/30
LINUX_OVERLAY_NS_ADDRESS=198.18.248.2/30
LINUX_OVERLAY_GATEWAY=198.18.248.1
LINUX_OVERLAY_UNDERLAY_CIDR=198.18.248.0/30
LINUX_OVERLAY_STATE_FILE={str(tmp_path / 'state')!r}
LINUX_OVERLAY_SOCKET={str(tmp_path / 'socket')!r}
LINUX_OVERLAY_HELPER=/bin/true
LINUX_OVERLAY_INTEGRITY_FILE={str(tmp_path / 'integrity')!r}
LINUX_OVERLAY_NETNS_UNIT_FILE={str(tmp_path / 'netns.service')!r}
LINUX_OVERLAY_UNIT_FILE={str(tmp_path / 'overlay.service')!r}
LINUX_OVERLAY_PORT_SOCKET_FILE={str(tmp_path / 'port.socket')!r}
LINUX_OVERLAY_PORT_SERVICE_FILE={str(tmp_path / 'port.service')!r}
LINUX_OVERLAY_PORT_SOCKET_NAME=vpsaggregation-overlay-port.socket
LINUX_OVERLAY_NETNS_UNIT_NAME=vpsaggregation-overlay-netns.service
LINUX_OVERLAY_UNIT_NAME=vpsaggregation-overlay.service
{functions}
validate_linux_overlay_configuration() {{ return 0; }}
linux_overlay_has_managed_marker() {{ return 0; }}
linux_overlay_integrity_version() {{ printf '%s' {str(integrity_version)!r}; }}
linux_overlay_services_are_authoritative() {{ return 0; }}
verify_linux_isolated_overlay_egress() {{ return 0; }}
linux_overlay_kernel_resource_exists() {{ return 1; }}
systemctl() {{ printf '%s\n' "$*" >>{str(calls)!r}; return 0; }}
if linux_overlay_select_existing; then
  exit 80
else
  result=$?
fi
[[ "$result" == 2 && ! -e {str(calls)!r} ]]
'''
        return subprocess.run(
            ['bash', '-c', harness],
            capture_output=True,
            text=True,
            timeout=5,
        )

    legacy = run(marker_version=1, configured_port='', integrity_version=1)
    assert legacy.returncode == 0, legacy.stderr
    assert 'not a valid v2 fixed-port installation' in legacy.stderr

    legacy_integrity = run(
        marker_version=2, configured_port='', integrity_version=1
    )
    assert legacy_integrity.returncode == 0, legacy_integrity.stderr
    assert 'legacy dynamic UDP port' in legacy_integrity.stderr

    mismatched = run(marker_version=2, configured_port='41643', integrity_version=2)
    assert mismatched.returncode == 0, mismatched.stderr
    assert 'does not match the protected installation' in mismatched.stderr


def test_linux_overlay_cleanup_validates_new_tailscaled_runtime_tree():
    cleanup = INSTALL_SCRIPT.split('remove_linux_overlay_owned_paths() {', 1)[1].split(
        '\n}\n\nteardown_linux_isolated_overlay()', 1
    )[0]
    assert 'allowed.update({"derpmap.cached.json", "files", "profile-data"})' in cleanup
    assert 'for current, directory_names, file_names in os.walk(' in cleanup
    assert 'not stat.S_ISREG(metadata.st_mode)' in cleanup
    assert 'rm -rf -- "$LINUX_OVERLAY_ROOT/files" "$LINUX_OVERLAY_ROOT/profile-data"' in cleanup


def test_linux_isolated_resolver_uses_upstream_not_host_stub_and_fails_without_one(
    tmp_path: Path,
):
    start = INSTALL_SCRIPT.index('prepare_linux_overlay_resolver() {')
    end = INSTALL_SCRIPT.index('\n}\n\nverify_linux_isolated_overlay_egress()', start) + 3
    function = INSTALL_SCRIPT[start:end]
    shared_parent = tmp_path / 'shared-netns'
    shared_parent.mkdir(mode=0o711)
    unrelated = shared_parent / 'other-namespace'
    unrelated.mkdir()
    upstream = tmp_path / 'upstream-resolv.conf'
    upstream.write_text(
        'nameserver 127.0.0.53\nnameserver 9.9.9.9\n'
        'nameserver ::1\nnameserver 10.20.30.40\n',
        encoding='ascii',
    )
    host_stub = tmp_path / 'host-resolv.conf'
    host_stub.write_text('nameserver 127.0.0.53\n', encoding='ascii')
    stub_inode = host_stub.stat().st_ino
    stub_digest = hashlib.sha256(host_stub.read_bytes()).hexdigest()
    missing = tmp_path / 'missing-resolv.conf'
    netns_dir = shared_parent / 'vpsaggregation-overlay'
    resolv_conf = netns_dir / 'resolv.conf'
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
LINUX_OVERLAY_NETNS_ETC_DIR={str(netns_dir)!r}
LINUX_OVERLAY_RESOLV_CONF={str(resolv_conf)!r}
LINUX_OVERLAY_UNDERLAY_CIDR=198.18.248.0/30
LINUX_OVERLAY_RESOLVER_SOURCE_SYSTEMD={str(upstream)!r}
LINUX_OVERLAY_RESOLVER_SOURCE_NM_NO_STUB={str(missing)!r}
LINUX_OVERLAY_RESOLVER_SOURCE_NM={str(missing)!r}
LINUX_OVERLAY_RESOLVER_SOURCE_HOST={str(host_stub)!r}
LINUX_OVERLAY_NETNS_PARENT_CREATED=false
{function}
prepare_linux_overlay_resolver
'''
    result = subprocess.run(
        ['bash', '-c', harness], capture_output=True, text=True, timeout=5
    )
    assert result.returncode == 0, result.stderr
    assert shared_parent.stat().st_mode & 0o777 == 0o711
    assert unrelated.is_dir()
    assert resolv_conf.stat().st_mode & 0o777 == 0o644
    assert resolv_conf.read_text(encoding='ascii').splitlines() == [
        '# Managed by VPSAggregation Linux isolated resolver v1',
        'nameserver 9.9.9.9',
        'nameserver 10.20.30.40',
        'options timeout:2 attempts:2',
    ]
    assert host_stub.stat().st_ino == stub_inode
    assert hashlib.sha256(host_stub.read_bytes()).hexdigest() == stub_digest

    foreign_entry = netns_dir / 'foreign-runtime-file'
    foreign_entry.write_text('foreign', encoding='utf-8')
    remove_start = INSTALL_SCRIPT.index('remove_linux_overlay_owned_paths() {')
    remove_end = INSTALL_SCRIPT.index(
        '\n}\n\nteardown_linux_isolated_overlay()', remove_start
    ) + 3
    remove_function = INSTALL_SCRIPT[remove_start:remove_end]
    removal = subprocess.run(
        [
            'bash',
            '-c',
            f'''set -euo pipefail
LINUX_OVERLAY_NETNS_ETC_DIR={str(netns_dir)!r}
LINUX_OVERLAY_RESOLV_CONF={str(resolv_conf)!r}
LINUX_OVERLAY_ROOT={str(tmp_path / 'missing-state')!r}
LINUX_OVERLAY_STATE_FILE={str(tmp_path / 'missing-state/tailscaled.state')!r}
LINUX_OVERLAY_SOCKET_DIR={str(tmp_path / 'missing-run')!r}
LINUX_OVERLAY_SOCKET={str(tmp_path / 'missing-run/tailscaled.sock')!r}
{remove_function}
remove_linux_overlay_owned_paths false
''',
        ],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert removal.returncode != 0
    assert resolv_conf.is_file()
    assert foreign_entry.read_text(encoding='utf-8') == 'foreign'

    no_upstream_parent = tmp_path / 'no-upstream-parent'
    no_upstream_parent.mkdir(mode=0o755)
    no_upstream_dir = no_upstream_parent / 'vpsaggregation-overlay'
    no_upstream_resolv = no_upstream_dir / 'resolv.conf'
    no_upstream_harness = harness.replace(str(netns_dir), str(no_upstream_dir)).replace(
        str(resolv_conf), str(no_upstream_resolv)
    ).replace(str(upstream), str(host_stub))
    failed = subprocess.run(
        ['bash', '-c', no_upstream_harness],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert failed.returncode != 0
    assert 'No safe non-loopback IPv4 DNS server' in failed.stderr
    assert not no_upstream_resolv.exists()
    assert host_stub.stat().st_ino == stub_inode
    assert hashlib.sha256(host_stub.read_bytes()).hexdigest() == stub_digest


def test_linux_isolated_namespace_dns_and_https_probes_run_before_enrollment(
    tmp_path: Path,
):
    start = INSTALL_SCRIPT.index('verify_linux_isolated_overlay_egress() {')
    end = INSTALL_SCRIPT.index('\n}\n\nremove_linux_overlay_owned_paths()', start) + 3
    function = INSTALL_SCRIPT[start:end]
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    calls = tmp_path / 'ip.calls'
    proxy_seen = tmp_path / 'proxy.seen'
    fake_ip = fake_bin / 'ip'
    fake_ip.write_text(
        '''#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >>"$VPSAGG_TEST_IP_CALLS"
env | grep -Eiq '^(HTTP|HTTPS|ALL|NO)_PROXY=' && : >"$VPSAGG_TEST_PROXY_SEEN" || true
[[ "${1:-} ${2:-} ${3:-}" == 'netns exec vpsaggregation-overlay' ]] || exit 90
shift 3
case "${1:-}" in
  getent)
    [[ "$VPSAGG_TEST_MODE" != dns-fail ]] || exit 41
    printf '%s\n' '203.0.113.10 STREAM target.example.test'
    ;;
  curl)
    [[ "$*" != *' -k '* && "$*" != *'--insecure'* ]] || exit 91
    if [[ "$VPSAGG_TEST_MODE" == https-fail ]]; then
      printf 000
      exit 60
    fi
    printf 204
    ;;
  *) exit 92 ;;
esac
''',
        encoding='utf-8',
    )
    fake_ip.chmod(0o755)
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
LINUX_OVERLAY_NETNS=vpsaggregation-overlay
OVERLAY_LOGIN_SERVER=https://headscale.example.test
ENDPOINT=https://control.example.test/api
{function}
verify_linux_isolated_overlay_egress
'''
    environment = {
        **os.environ,
        'PATH': f"{fake_bin}:{os.environ['PATH']}",
        'HTTP_PROXY': 'http://proxy.invalid:8080',
        'HTTPS_PROXY': 'http://proxy.invalid:8080',
        'ALL_PROXY': 'socks5://proxy.invalid:1080',
        'NO_PROXY': '*',
        'VPSAGG_TEST_IP_CALLS': str(calls),
        'VPSAGG_TEST_PROXY_SEEN': str(proxy_seen),
    }
    success = subprocess.run(
        ['bash', '-c', harness],
        env={**environment, 'VPSAGG_TEST_MODE': 'success'},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert success.returncode == 0, success.stderr
    assert not proxy_seen.exists()
    observed = calls.read_text(encoding='utf-8').splitlines()
    assert any('getent ahostsv4 headscale.example.test' in call for call in observed)
    assert any('getent ahostsv4 control.example.test' in call for call in observed)
    assert any('curl ' in call and 'https://headscale.example.test/' in call for call in observed)
    assert any('curl ' in call and 'https://control.example.test/health' in call for call in observed)
    for mode in ('dns-fail', 'https-fail'):
        failed = subprocess.run(
            ['bash', '-c', harness],
            env={**environment, 'VPSAGG_TEST_MODE': mode},
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert failed.returncode != 0, mode


def test_linux_isolated_overlay_refuses_to_change_shared_ip_forward(tmp_path: Path):
    helper = _linux_netns_helper_functions()
    mutation = tmp_path / 'mutation'
    marker = tmp_path / 'marker'
    harness = f'''set -euo pipefail
NETNS=vpsaggregation-overlay
HOST_VETH=vpsaggu0
NS_VETH=underlay0
HOST_ADDRESS=198.18.248.1/30
NS_ADDRESS=198.18.248.2/30
GATEWAY=198.18.248.1
UNDERLAY_CIDR=198.18.248.0/30
UDP_PORT=41642
PORT_SOCKET_NAME=vpsaggregation-overlay-port.socket
MARKER={str(marker)!r}
NETNS_ETC_PARENT_CREATED=false
{helper}
netns_exists() {{ return 1; }}
host_veth_exists() {{ return 1; }}
ns_veth_on_host_exists() {{ return 1; }}
underlay_conflict_exists() {{ return 1; }}
rules_exist() {{ return 1; }}
port_reservation_is_active() {{ return 0; }}
sysctl() {{ [[ "$*" == '-n net.ipv4.ip_forward' ]] && printf 0; }}
ip() {{ : >{str(mutation)!r}; }}
setup_resources
'''
    result = subprocess.run(
        ['bash', '-c', harness], capture_output=True, text=True, timeout=5
    )
    assert result.returncode != 0
    assert 'must already be enabled' in result.stderr
    assert not mutation.exists()
    assert not marker.exists()


def test_new_linux_isolated_overlay_rolls_back_all_late_startup_failures(
    tmp_path: Path,
):
    setup_body = INSTALL_SCRIPT.split('setup_linux_isolated_overlay() {', 1)[
        1
    ].split('\n}\n\nremove_cron_entry()', 1)[0]
    setup_function = f'setup_linux_isolated_overlay() {{{setup_body}\n}}'
    remove_start = INSTALL_SCRIPT.index('remove_linux_overlay_owned_paths() {')
    remove_end = INSTALL_SCRIPT.index('\n}\n\nteardown_linux_isolated_overlay()', remove_start) + 3
    remove_function = INSTALL_SCRIPT[remove_start:remove_end]

    for phase in (
        'overlay-execstart',
        'overlay-execstartpost',
        'final-verify',
        'foreign-stale-cleanup',
    ):
        case_root = tmp_path / phase
        fake_bin = case_root / 'bin'
        fake_bin.mkdir(parents=True)
        forwarding = case_root / 'ip-forward'
        forwarding.write_text('1', encoding='utf-8')
        resource = case_root / 'netns-resource'
        nat_rule = case_root / 'nat-rule'
        active = case_root / 'overlay-active'
        port_active = case_root / 'port-active'
        calls = case_root / 'systemctl.calls'
        etc_dir = case_root / 'etc'
        state_root = case_root / 'state'
        socket_dir = case_root / 'run'
        netns_etc_dir = case_root / 'netns-etc'
        resolv_conf = netns_etc_dir / 'resolv.conf'
        marker = etc_dir / 'overlay-netns.env'
        helper = case_root / 'managed' / 'vpsaggregation-overlay-netns'
        (case_root / 'units').mkdir()
        netns_unit = case_root / 'units' / 'vpsaggregation-overlay-netns.service'
        overlay_unit = case_root / 'units' / 'vpsaggregation-overlay.service'
        state_file = state_root / 'tailscaled.state'
        socket_file = socket_dir / 'tailscaled.sock'
        host_identity = case_root / 'host-tailscale.state'
        host_identity.write_text('operator identity', encoding='utf-8')
        port_socket = case_root / 'units' / 'vpsaggregation-overlay-port.socket'
        port_service = case_root / 'units' / 'vpsaggregation-overlay-port.service'

        for command_name in (
            'ip',
            'iptables',
            'iptables-save',
            'nsenter',
            'tailscale',
            'tailscaled',
            'systemd-run',
        ):
            command_path = fake_bin / command_name
            command_path.write_text('#!/usr/bin/env bash\nexit 0\n', encoding='utf-8')
            command_path.chmod(0o755)

        fake_sysctl = fake_bin / 'sysctl'
        fake_sysctl.write_text(
            '''#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == "-n" ]]; then
  cat "$VPSAGG_TEST_FORWARDING"
  exit 0
fi
case "$*" in
  *'=1') printf 1 >"$VPSAGG_TEST_FORWARDING" ;;
  *'=0') printf 0 >"$VPSAGG_TEST_FORWARDING" ;;
  *) exit 91 ;;
esac
''',
            encoding='utf-8',
        )
        fake_sysctl.chmod(0o755)

        fake_systemctl = fake_bin / 'systemctl'
        fake_systemctl.write_text(
            '''#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >>"$VPSAGG_TEST_SYSTEMCTL_CALLS"
case "${1:-}" in
  cat) exit 1 ;;
  daemon-reload|disable) exit 0 ;;
  is-active)
    if [[ "${@: -1}" == "$VPSAGG_TEST_PORT_SOCKET_NAME" ]]; then
      [[ -e "$VPSAGG_TEST_PORT_ACTIVE" ]]
    else
      [[ -e "$VPSAGG_TEST_ACTIVE" ]]
    fi
    ;;
  stop)
    if [[ "${2:-}" == "$VPSAGG_TEST_OVERLAY_UNIT_NAME" ]]; then
      rm -f -- "$VPSAGG_TEST_ACTIVE"
    elif [[ "${2:-}" == "$VPSAGG_TEST_PORT_SOCKET_NAME" ]]; then
      rm -f -- "$VPSAGG_TEST_PORT_ACTIVE"
    elif [[ "${2:-}" == "$VPSAGG_TEST_NETNS_UNIT_NAME" ]]; then
      if [[ "$VPSAGG_TEST_PHASE" != foreign-stale-cleanup ]]; then
        rm -f -- "$VPSAGG_TEST_MARKER" "$VPSAGG_TEST_RESOURCE" "$VPSAGG_TEST_NAT_RULE"
      fi
    fi
    ;;
  enable) exit 0 ;;
  start)
    if [[ "${2:-}" == "$VPSAGG_TEST_PORT_SOCKET_NAME" ]]; then
      : >"$VPSAGG_TEST_PORT_ACTIVE"
      exit 0
    fi
    if [[ "${2:-}" == "$VPSAGG_TEST_NETNS_UNIT_NAME" ]]; then
      mkdir -p "$(dirname "$VPSAGG_TEST_MARKER")"
      printf 'owned\n' >"$VPSAGG_TEST_MARKER"
      chmod 0600 "$VPSAGG_TEST_MARKER"
      : >"$VPSAGG_TEST_RESOURCE"
      : >"$VPSAGG_TEST_NAT_RULE"
      printf 1 >"$VPSAGG_TEST_FORWARDING"
      exit 0
    fi
    case "$VPSAGG_TEST_PHASE" in
      overlay-execstart) exit 41 ;;
      foreign-stale-cleanup) exit 45 ;;
      overlay-execstartpost)
        : >"$VPSAGG_TEST_STATE_FILE"
        chmod 0600 "$VPSAGG_TEST_STATE_FILE"
        exit 42
        ;;
      final-verify)
        : >"$VPSAGG_TEST_ACTIVE"
        {
          printf '%s\n' '#!/usr/bin/env bash'
          printf '%s\n' '# Managed by VPSAggregation Linux isolated Overlay v2'
          printf '%s\n' 'case "${1:-}" in verify) exit 43 ;; cleanup|rollback) exit 44 ;; esac'
        } >"$VPSAGG_TEST_HELPER"
        chmod 0755 "$VPSAGG_TEST_HELPER"
        exit 0
        ;;
    esac
    ;;
esac
exit 0
''',
            encoding='utf-8',
        )
        fake_systemctl.chmod(0o755)

        harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
DEVICE_REQUESTED_GROUP=compute
DATA_PLANE_GROUP=root
MANAGED_NODE_ENROLLMENT=false
LINUX_ISOLATED_OVERLAY=false
LINUX_OVERLAY_NETNS=vpsaggregation-overlay
LINUX_OVERLAY_HOST_VETH=vpsaggu0
LINUX_OVERLAY_NS_VETH=underlay0
LINUX_OVERLAY_TUN=vpsagg0
LINUX_OVERLAY_UNDERLAY_CIDR=198.18.248.0/30
LINUX_OVERLAY_HOST_ADDRESS=198.18.248.1/30
LINUX_OVERLAY_NS_ADDRESS=198.18.248.2/30
LINUX_OVERLAY_GATEWAY=198.18.248.1
LINUX_OVERLAY_UDP_PORT=41642
LINUX_OVERLAY_UDP_PORT_MIN=41642
LINUX_OVERLAY_UDP_PORT_MAX=41662
LINUX_OVERLAY_ROOT={str(state_root)!r}
LINUX_OVERLAY_STATE_FILE={str(state_file)!r}
LINUX_OVERLAY_SOCKET_DIR={str(socket_dir)!r}
LINUX_OVERLAY_SOCKET={str(socket_file)!r}
LINUX_OVERLAY_NETNS_ETC_DIR={str(netns_etc_dir)!r}
LINUX_OVERLAY_RESOLV_CONF={str(resolv_conf)!r}
LINUX_OVERLAY_NETNS_PARENT_CREATED=false
    LINUX_OVERLAY_MARKER={str(marker)!r}
    LINUX_OVERLAY_INTEGRITY_FILE={str(tmp_path / 'overlay-services.sha256')!r}
LINUX_OVERLAY_INTEGRITY_FILE={str(etc_dir / 'overlay-services.sha256')!r}
LINUX_OVERLAY_HELPER={str(helper)!r}
LINUX_OVERLAY_NETNS_UNIT_FILE={str(netns_unit)!r}
LINUX_OVERLAY_UNIT_FILE={str(overlay_unit)!r}
LINUX_OVERLAY_PORT_SOCKET_FILE={str(port_socket)!r}
LINUX_OVERLAY_PORT_SERVICE_FILE={str(port_service)!r}
LINUX_OVERLAY_NETNS_UNIT_NAME=vpsaggregation-overlay-netns.service
LINUX_OVERLAY_UNIT_NAME=vpsaggregation-overlay.service
LINUX_OVERLAY_PORT_SOCKET_NAME=vpsaggregation-overlay-port.socket
LINUX_OVERLAY_PORT_SERVICE_NAME=vpsaggregation-overlay-port.service
VPSAGG_ETC_DIR={str(etc_dir)!r}
VPSAGG_TMP_DIR={str(case_root)!r}
validate_linux_overlay_configuration() {{ return 0; }}
preflight_linux_isolated_overlay_capabilities() {{ return 0; }}
select_linux_overlay_udp_port() {{ return 0; }}
linux_overlay_udp_port_reserved() {{ return 0; }}
linux_overlay_udp_nat_port_available() {{ return 0; }}
prepare_linux_overlay_resolver() {{ install -d -m 0755 "$LINUX_OVERLAY_NETNS_ETC_DIR"; printf '%s\n' '# Managed by VPSAggregation Linux isolated resolver v1' 'nameserver 1.1.1.1' 'options timeout:2 attempts:2' >"$LINUX_OVERLAY_RESOLV_CONF"; }}
verify_linux_isolated_overlay_egress() {{ return 0; }}
use_systemd() {{ return 0; }}
linux_overlay_has_managed_marker() {{ [[ -f "$LINUX_OVERLAY_MARKER" && ! -L "$LINUX_OVERLAY_MARKER" ]]; }}
linux_overlay_select_existing() {{ return 90; }}
linux_overlay_file_is_managed() {{ [[ -f "$1" ]] && grep -Fqx '# Managed by VPSAggregation Linux isolated Overlay v2' "$1"; }}
    linux_overlay_files_are_authoritative() {{ return 0; }}
    linux_overlay_services_are_authoritative() {{
      [[ "$VPSAGG_TEST_PHASE" != foreign-stale-cleanup || ! -e "$VPSAGG_TEST_RESOURCE" ]]
    }}
linux_overlay_integrity_version() {{ printf 2; }}
linux_overlay_unit_is_inactive() {{ return 0; }}
linux_overlay_start_managed_services() {{
  systemctl start "$LINUX_OVERLAY_NETNS_UNIT_NAME" || return 1
  verify_linux_isolated_overlay_egress || return 1
  systemctl start "$LINUX_OVERLAY_UNIT_NAME"
}}
linux_overlay_kernel_resource_exists() {{ [[ -e {str(resource)!r} || -e {str(nat_rule)!r} ]]; }}
{remove_function}
{setup_function}
if setup_linux_isolated_overlay; then
  exit 80
fi
[[ "$LINUX_ISOLATED_OVERLAY" == false ]]
printf 'reported=%s\n' "$INSTALL_FAILURE_MESSAGE"
'''
        environment = {
            **os.environ,
            'PATH': f"{fake_bin}:{os.environ['PATH']}",
            'VPSAGG_TEST_PHASE': phase,
            'VPSAGG_TEST_FORWARDING': str(forwarding),
            'VPSAGG_TEST_SYSTEMCTL_CALLS': str(calls),
            'VPSAGG_TEST_ACTIVE': str(active),
            'VPSAGG_TEST_MARKER': str(marker),
            'VPSAGG_TEST_RESOURCE': str(resource),
            'VPSAGG_TEST_NAT_RULE': str(nat_rule),
            'VPSAGG_TEST_STATE_FILE': str(state_file),
            'VPSAGG_TEST_SOCKET_FILE': str(socket_file),
            'VPSAGG_TEST_HELPER': str(helper),
            'VPSAGG_TEST_OVERLAY_UNIT_NAME': 'vpsaggregation-overlay.service',
            'VPSAGG_TEST_NETNS_UNIT_NAME': 'vpsaggregation-overlay-netns.service',
            'VPSAGG_TEST_PORT_SOCKET_NAME': 'vpsaggregation-overlay-port.socket',
            'VPSAGG_TEST_PORT_ACTIVE': str(port_active),
        }
        result = subprocess.run(
            ['bash', '-c', harness],
            env=environment,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, f'{phase}: {result.stderr}'
        assert 'reported=Linux isolated Overlay setup failed: ' in result.stdout
        assert len(result.stdout.strip().removeprefix('reported=')) <= 512
        if phase == 'final-verify':
            assert 'failed final state and namespace verification' in result.stdout
        assert host_identity.read_text(encoding='utf-8') == 'operator identity'
        managed_paths = (
            marker,
            resource,
            nat_rule,
            helper,
            netns_unit,
            overlay_unit,
            state_root,
            socket_dir,
            netns_etc_dir,
        )
        if phase == 'foreign-stale-cleanup':
            assert forwarding.read_text(encoding='utf-8') == '1'
            assert 'rollback was incomplete' in result.stderr
            for path in (*managed_paths, port_socket, port_service, port_active):
                assert path.exists(), f'{phase}: rollback removed {path}'
        else:
            assert forwarding.read_text(encoding='utf-8') == '1'
            for path in (
                *managed_paths,
                port_socket,
                port_service,
                active,
                port_active,
            ):
                assert not path.exists(), f'{phase}: rollback retained {path}'
        systemctl_calls = calls.read_text(encoding='utf-8').splitlines()
        if phase == 'foreign-stale-cleanup':
            assert not any(
                call.startswith(('disable ', 'stop ')) for call in systemctl_calls
            )
        else:
            for call in (
                'disable vpsaggregation-overlay.service',
                'stop vpsaggregation-overlay.service',
                'disable vpsaggregation-overlay-netns.service',
                'stop vpsaggregation-overlay-netns.service',
                'disable vpsaggregation-overlay-port.socket',
                'stop vpsaggregation-overlay-port.socket',
            ):
                assert call in systemctl_calls


def test_linux_isolated_overlay_setup_failure_restores_host_state(
    tmp_path: Path,
):
    helper = _linux_netns_helper_functions()
    marker = tmp_path / 'overlay-netns.env'
    forwarding = tmp_path / 'ip-forward'
    forwarding.write_text('1', encoding='utf-8')
    namespace = tmp_path / 'namespace.exists'
    host_veth = tmp_path / 'host-veth.exists'
    forward_rule = tmp_path / 'forward-rule.exists'
    return_rule = tmp_path / 'return-rule.exists'
    nat_rule = tmp_path / 'nat-rule.exists'
    personal_state = tmp_path / 'personal-tailscale.state'
    personal_state.write_text('untouched', encoding='utf-8')
    harness = f'''set -euo pipefail
NETNS=vpsaggregation-overlay
HOST_VETH=vpsaggu0
NS_VETH=underlay0
HOST_ADDRESS=198.18.248.1/30
NS_ADDRESS=198.18.248.2/30
GATEWAY=198.18.248.1
UNDERLAY_CIDR=198.18.248.0/30
UDP_PORT=41642
PORT_SOCKET_NAME=vpsaggregation-overlay-port.socket
MARKER={str(marker)!r}
NETNS_ETC_PARENT_CREATED=false
SOCKET_FILE={str(tmp_path / 'tailscaled.sock')!r}
SOCKET_GROUP=root
RESOLV_CONF={str(tmp_path / 'resolv.conf')!r}
{helper}
netns_exists() {{ [[ -e {str(namespace)!r} ]]; }}
host_veth_exists() {{ [[ -e {str(host_veth)!r} ]]; }}
ns_veth_on_host_exists() {{ return 1; }}
underlay_address_exists() {{ return 1; }}
underlay_route_exists() {{ return 1; }}
rules_exist() {{ return 1; }}
port_reservation_is_active() {{ return 0; }}
ip() {{
  case "$*" in
    'netns add vpsaggregation-overlay') : >{str(namespace)!r} ;;
    'link add vpsaggu0 type veth peer name underlay0') : >{str(host_veth)!r} ;;
    'netns delete vpsaggregation-overlay')
      rm -f -- {str(namespace)!r} {str(host_veth)!r}
      ;;
    'link delete vpsaggu0') rm -f -- {str(host_veth)!r} ;;
  esac
}}
iptables() {{ :; }}
sysctl() {{
  if [[ "${{1:-}}" == -n ]]; then
    cat {str(forwarding)!r}
    return 0
  fi
  case "$*" in
    *'=1') printf 1 >{str(forwarding)!r} ;;
    *'=0') printf 0 >{str(forwarding)!r} ;;
    *) return 91 ;;
  esac
}}
rule_forward() {{
  case "${{1:-}}" in
    -A|-I) : >{str(forward_rule)!r} ;;
    -C) [[ -e {str(forward_rule)!r} ]] ;;
    -D) rm -f -- {str(forward_rule)!r} ;;
  esac
}}
rule_return() {{
  case "${{1:-}}" in
    -A|-I) : >{str(return_rule)!r} ;;
    -C) [[ -e {str(return_rule)!r} ]] ;;
    -D) rm -f -- {str(return_rule)!r} ;;
  esac
}}
rule_nat() {{
  case "${{1:-}}" in
    -A|-I) : >{str(nat_rule)!r} ;;
    -C) [[ -e {str(nat_rule)!r} ]] ;;
    -D) rm -f -- {str(nat_rule)!r} ;;
  esac
}}
# Model failure after the marker and every host mutation are visible.
verify_resources() {{ return 1; }}
setup_resources
'''
    result = subprocess.run(
        ['bash', '-c', harness],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode != 0
    assert 'verification failed after setup' in result.stderr
    assert forwarding.read_text(encoding='utf-8') == '1'
    assert personal_state.read_text(encoding='utf-8') == 'untouched'
    for path in (
        marker,
        namespace,
        host_veth,
        forward_rule,
        return_rule,
        nat_rule,
    ):
        assert not path.exists(), path


def test_linux_isolated_overlay_rebuilds_a_reboot_marker_idempotently(
    tmp_path: Path,
):
    helper = _linux_netns_helper_functions()
    marker = tmp_path / 'overlay-netns.env'
    old_boot = '11111111-1111-1111-1111-111111111111'
    new_boot = '22222222-2222-2222-2222-222222222222'
    marker.write_text(
        f'''VERSION=2
OWNER=vpsaggregation
BOOT_ID={old_boot}
NETNS=vpsaggregation-overlay
HOST_VETH=vpsaggu0
NS_VETH=underlay0
HOST_ADDRESS=198.18.248.1/30
NS_ADDRESS=198.18.248.2/30
GATEWAY=198.18.248.1
UNDERLAY_CIDR=198.18.248.0/30
UDP_PORT=41642
ORIGINAL_IP_FORWARD=1
IP_FORWARD_CHANGED=false
NETNS_ETC_PARENT_CREATED=false
''',
        encoding='utf-8',
    )
    marker.chmod(0o600)
    forwarding = tmp_path / 'ip-forward'
    forwarding.write_text('1', encoding='utf-8')
    namespace = tmp_path / 'namespace.exists'
    host_veth = tmp_path / 'host-veth.exists'
    create_count = tmp_path / 'create.count'
    for name in ('forward', 'return', 'udp-inbound', 'udp-dnat', 'nat'):
        (tmp_path / f'{name}.rule').unlink(missing_ok=True)
    harness = f'''set -euo pipefail
NETNS=vpsaggregation-overlay
HOST_VETH=vpsaggu0
NS_VETH=underlay0
HOST_ADDRESS=198.18.248.1/30
NS_ADDRESS=198.18.248.2/30
GATEWAY=198.18.248.1
UNDERLAY_CIDR=198.18.248.0/30
UDP_PORT=41642
PORT_SOCKET_NAME=vpsaggregation-overlay-port.socket
MARKER={str(marker)!r}
NETNS_ETC_PARENT_CREATED=false
SOCKET_FILE={str(tmp_path / 'tailscaled.sock')!r}
SOCKET_GROUP=root
RESOLV_CONF={str(tmp_path / 'resolv.conf')!r}
{helper}
current_boot_id() {{ printf '%s' {new_boot!r}; }}
netns_exists() {{ [[ -e {str(namespace)!r} ]]; }}
host_veth_exists() {{ [[ -e {str(host_veth)!r} ]]; }}
ns_veth_on_host_exists() {{ return 1; }}
underlay_address_exists() {{ return 1; }}
underlay_route_exists() {{ [[ -e {str(host_veth)!r} ]]; }}
rules_exist() {{
  [[ -e {str(tmp_path / 'forward.rule')!r} || \
     -e {str(tmp_path / 'return.rule')!r} || \
     -e {str(tmp_path / 'nat.rule')!r} ]]
}}
port_reservation_is_active() {{ return 0; }}
ip() {{
  case "$*" in
    'netns add vpsaggregation-overlay')
      : >{str(namespace)!r}
      count="$(cat {str(create_count)!r} 2>/dev/null || printf 0)"
      printf '%s' "$((count + 1))" >{str(create_count)!r}
      ;;
    'link add vpsaggu0 type veth peer name underlay0') : >{str(host_veth)!r} ;;
    'netns delete vpsaggregation-overlay')
      rm -f -- {str(namespace)!r} {str(host_veth)!r}
      ;;
    'link delete vpsaggu0') rm -f -- {str(host_veth)!r} ;;
  esac
}}
iptables() {{ :; }}
sysctl() {{
  if [[ "${{1:-}}" == -n ]]; then
    cat {str(forwarding)!r}
    return 0
  fi
  case "$*" in
    *'=1') printf 1 >{str(forwarding)!r} ;;
    *'=0') printf 0 >{str(forwarding)!r} ;;
    *) return 91 ;;
  esac
}}
rule_forward() {{
  case "${{1:-}}" in
    -A|-I) : >{str(tmp_path / 'forward.rule')!r} ;;
    -C) [[ -e {str(tmp_path / 'forward.rule')!r} ]] ;;
    -D) rm -f -- {str(tmp_path / 'forward.rule')!r} ;;
  esac
}}
rule_return() {{
  case "${{1:-}}" in
    -A|-I) : >{str(tmp_path / 'return.rule')!r} ;;
    -C) [[ -e {str(tmp_path / 'return.rule')!r} ]] ;;
    -D) rm -f -- {str(tmp_path / 'return.rule')!r} ;;
  esac
}}
rule_udp_inbound() {{
  case "${{1:-}}" in
    -A|-I) : >{str(tmp_path / 'udp-inbound.rule')!r} ;;
    -C) [[ -e {str(tmp_path / 'udp-inbound.rule')!r} ]] ;;
    -D) rm -f -- {str(tmp_path / 'udp-inbound.rule')!r} ;;
  esac
}}
rule_udp_dnat() {{
  case "${{1:-}}" in
    -A|-I) : >{str(tmp_path / 'udp-dnat.rule')!r} ;;
    -C) [[ -e {str(tmp_path / 'udp-dnat.rule')!r} ]] ;;
    -D) rm -f -- {str(tmp_path / 'udp-dnat.rule')!r} ;;
  esac
}}
rule_nat() {{
  case "${{1:-}}" in
    -A|-I) : >{str(tmp_path / 'nat.rule')!r} ;;
    -C) [[ -e {str(tmp_path / 'nat.rule')!r} ]] ;;
    -D) rm -f -- {str(tmp_path / 'nat.rule')!r} ;;
  esac
}}
verify_resources() {{
  validate_marker && \
    [[ "$(marker_value BOOT_ID)" == {new_boot!r} ]] && \
    netns_exists && host_veth_exists && \
    [[ "$(sysctl -n net.ipv4.ip_forward)" == 1 ]] && \
    rule_forward -C && rule_return -C && rule_udp_inbound -C && \
    rule_udp_dnat -C && rule_nat -C
}}
verify_network_resources() {{ verify_resources; }}
prefix_rule_count() {{
  count=0
  for path in {str(tmp_path / 'forward.rule')!r} \
    {str(tmp_path / 'return.rule')!r} {str(tmp_path / 'udp-inbound.rule')!r} \
    {str(tmp_path / 'udp-dnat.rule')!r} {str(tmp_path / 'nat.rule')!r}; do
    [[ ! -e "$path" ]] || count=$((count + 1))
  done
  printf '%s' "$count"
}}
comment_rule_count() {{
  case "$1" in
    *-forward) [[ -e {str(tmp_path / 'forward.rule')!r} ]] && printf 1 || printf 0 ;;
    *-return) [[ -e {str(tmp_path / 'return.rule')!r} ]] && printf 1 || printf 0 ;;
    *-udp-inbound) [[ -e {str(tmp_path / 'udp-inbound.rule')!r} ]] && printf 1 || printf 0 ;;
    *-udp-dnat) [[ -e {str(tmp_path / 'udp-dnat.rule')!r} ]] && printf 1 || printf 0 ;;
    *-masquerade) [[ -e {str(tmp_path / 'nat.rule')!r} ]] && printf 1 || printf 0 ;;
    *) printf 0 ;;
  esac
}}
case "$VPSAGG_TEST_ACTION" in
  setup) setup_resources ;;
  cleanup) cleanup_resources ;;
  *) exit 90 ;;
esac
'''

    def run(action: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ['bash', '-c', harness],
            env={**os.environ, 'VPSAGG_TEST_ACTION': action},
            capture_output=True,
            text=True,
            timeout=5,
        )

    first = run('setup')
    assert first.returncode == 0, first.stderr
    assert create_count.read_text(encoding='utf-8') == '1'
    assert f'BOOT_ID={new_boot}\n' in marker.read_text(encoding='utf-8')
    second = run('setup')
    assert second.returncode == 0, second.stderr
    assert create_count.read_text(encoding='utf-8') == '1'
    cleanup = run('cleanup')
    assert cleanup.returncode == 0, cleanup.stderr
    assert forwarding.read_text(encoding='utf-8') == '1'
    for path in (
        marker,
        namespace,
        host_veth,
        tmp_path / 'forward.rule',
        tmp_path / 'return.rule',
        tmp_path / 'udp-inbound.rule',
        tmp_path / 'udp-dnat.rule',
        tmp_path / 'nat.rule',
    ):
        assert not path.exists(), path


def test_linux_isolated_overlay_rejects_underlay_address_and_route_conflicts(
    tmp_path: Path,
):
    helper = _linux_netns_helper_functions()
    parser_harness = f'''set -euo pipefail
UNDERLAY_CIDR=198.18.248.0/30
UDP_PORT=41642
{helper}
ip() {{
  if [[ "$*" == '-o -4 addr show' ]]; then
    case "$VPSAGG_TEST_CONFLICT" in
      address) printf '%s\n' '7: eth0    inet 198.18.248.2/32 scope global eth0' ;;
      outside) printf '%s\n' '7: eth0    inet 192.0.2.2/24 scope global eth0' ;;
    esac
  elif [[ "$*" == '-4 route show table all' ]]; then
    case "$VPSAGG_TEST_CONFLICT" in
      route) printf '%s\n' '198.18.248.0/29 dev eth0 proto kernel scope link' ;;
      outside) printf '%s\n' '198.51.100.0/24 dev eth0 proto kernel scope link' ;;
    esac
  fi
}}
underlay_conflict_exists
'''
    for mode, expected in (('address', 0), ('route', 0), ('outside', 1)):
        result = subprocess.run(
            ['bash', '-c', parser_harness],
            env={**os.environ, 'VPSAGG_TEST_CONFLICT': mode},
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert result.returncode == expected, (mode, result.stderr)

    mutation = tmp_path / 'network-mutation'
    marker = tmp_path / 'missing-marker'
    setup_harness = f'''set -euo pipefail
NETNS=vpsaggregation-overlay
HOST_VETH=vpsaggu0
NS_VETH=underlay0
HOST_ADDRESS=198.18.248.1/30
NS_ADDRESS=198.18.248.2/30
GATEWAY=198.18.248.1
UNDERLAY_CIDR=198.18.248.0/30
UDP_PORT=41642
MARKER={str(marker)!r}
SOCKET_FILE={str(tmp_path / 'tailscaled.sock')!r}
SOCKET_GROUP=root
{helper}
netns_exists() {{ return 1; }}
host_veth_exists() {{ return 1; }}
ns_veth_on_host_exists() {{ return 1; }}
underlay_conflict_exists() {{ return 0; }}
rules_exist() {{ return 1; }}
ip() {{ : >{str(mutation)!r}; }}
iptables() {{ : >{str(mutation)!r}; }}
iptables-save() {{ :; }}
sysctl() {{ : >{str(mutation)!r}; }}
setup_resources
'''
    refused = subprocess.run(
        ['bash', '-c', setup_harness],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert refused.returncode != 0
    assert 'same-named resources' in refused.stderr
    assert not mutation.exists()
    assert not marker.exists()


def test_linux_isolated_overlay_verifies_both_veth_peer_indexes(tmp_path: Path):
    helper = _linux_netns_helper_functions()
    marker = tmp_path / 'overlay-netns.env'
    boot_id = '33333333-3333-3333-3333-333333333333'
    marker.write_text(
        f'''VERSION=2
OWNER=vpsaggregation
BOOT_ID={boot_id}
NETNS=vpsaggregation-overlay
HOST_VETH=vpsaggu0
NS_VETH=underlay0
HOST_ADDRESS=198.18.248.1/30
NS_ADDRESS=198.18.248.2/30
GATEWAY=198.18.248.1
UNDERLAY_CIDR=198.18.248.0/30
UDP_PORT=41642
ORIGINAL_IP_FORWARD=1
IP_FORWARD_CHANGED=false
NETNS_ETC_PARENT_CREATED=false
''',
        encoding='utf-8',
    )
    marker.chmod(0o600)
    harness = f'''set -euo pipefail
NETNS=vpsaggregation-overlay
HOST_VETH=vpsaggu0
NS_VETH=underlay0
HOST_ADDRESS=198.18.248.1/30
NS_ADDRESS=198.18.248.2/30
GATEWAY=198.18.248.1
UNDERLAY_CIDR=198.18.248.0/30
UDP_PORT=41642
PORT_SOCKET_NAME=vpsaggregation-overlay-port.socket
MARKER={str(marker)!r}
NETNS_ETC_PARENT_CREATED=false
SOCKET_FILE={str(tmp_path / 'tailscaled.sock')!r}
SOCKET_GROUP=root
{helper}
verify_managed_dns() {{ return 0; }}
current_boot_id() {{ printf '%s' {boot_id!r}; }}
netns_exists() {{ return 0; }}
host_veth_exists() {{ return 0; }}
ip() {{
  case "$*" in
    '-j -d link show dev vpsaggu0')
      printf '%s\n' '[{{"ifindex":10,"link_index":20,"ifname":"vpsaggu0","linkinfo":{{"info_kind":"veth"}}}}]'
      ;;
    'netns exec vpsaggregation-overlay ip -j -d link show dev underlay0')
      printf '[{{"ifindex":20,"link_index":%s,"ifname":"underlay0","linkinfo":{{"info_kind":"veth"}}}}]\n' "$VPSAGG_TEST_NS_IFLINK"
      ;;
    '-o -4 addr show dev vpsaggu0 scope global')
      printf '%s\n' '10: vpsaggu0 inet 198.18.248.1/30 scope global vpsaggu0'
      ;;
    'netns exec vpsaggregation-overlay ip -o -4 addr show dev underlay0 scope global')
      printf '%s\n' '20: underlay0 inet 198.18.248.2/30 scope global underlay0'
      ;;
    'link show dev vpsaggu0')
      printf '%s\n' '10: vpsaggu0: <BROADCAST,MULTICAST,UP> mtu 1500'
      ;;
    'netns exec vpsaggregation-overlay ip link show dev underlay0')
      printf '%s\n' '20: underlay0: <BROADCAST,MULTICAST,UP> mtu 1500'
      ;;
        'netns exec vpsaggregation-overlay ip route show default')
          printf '%s\n' 'default via 198.18.248.1 dev underlay0 '
      ;;
    'route show exact 198.18.248.0/30')
      printf '%s\n' '198.18.248.0/30 dev vpsaggu0 proto kernel scope link src 198.18.248.1'
      ;;
    *) return 97 ;;
  esac
}}
sysctl() {{ [[ "$*" == '-n net.ipv4.ip_forward' ]] && printf 1; }}
port_reservation_is_active() {{ return 0; }}
prefix_rule_count() {{ printf 5; }}
comment_rule_count() {{ printf 1; }}
rule_forward() {{ [[ "${{1:-}}" == -C ]]; }}
rule_return() {{ [[ "${{1:-}}" == -C ]]; }}
rule_udp_inbound() {{ [[ "${{1:-}}" == -C ]]; }}
rule_udp_dnat() {{ [[ "${{1:-}}" == -C ]]; }}
rule_nat() {{ [[ "${{1:-}}" == -C ]]; }}
verify_resources
'''
    paired = subprocess.run(
        ['bash', '-c', harness],
        env={**os.environ, 'VPSAGG_TEST_NS_IFLINK': '10'},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert paired.returncode == 0, paired.stderr
    mismatched = subprocess.run(
        ['bash', '-c', harness],
        env={**os.environ, 'VPSAGG_TEST_NS_IFLINK': '11'},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert mismatched.returncode != 0


def test_linux_isolated_overlay_requires_singleton_exact_firewall_rules(
    tmp_path: Path,
):
    helper = _linux_netns_helper_functions()
    remove_rules = helper.split('remove_rules() {', 1)[1].split(
        '\n}', 1
    )[0]
    cleanup = helper.split('cleanup_resources() {', 1)[1].split(
        '\n}\n\nsocket_ready()', 1
    )[0]
    assert 'while rule_' not in remove_rules
    assert remove_rules.count('if rule_') == 5
    assert 'verify_cleanup_resources' in helper
    cleanup_body = cleanup.rsplit('\ncleanup_resources() {', 1)[1]
    assert cleanup_body.index('verify_cleanup_resources') < cleanup_body.index('remove_rules')
    assert '[[ "$(prefix_rule_count)" == \'0\' ]]' in cleanup

    inventory = tmp_path / 'iptables-save.txt'
    exact_rules = [
        '-A FORWARD -i vpsaggu0 -m comment --comment vpsaggregation-overlay-netns-forward -j ACCEPT',
        '-A FORWARD -o vpsaggu0 -m conntrack --ctstate RELATED,ESTABLISHED -m comment --comment vpsaggregation-overlay-netns-return -j ACCEPT',
        '-A FORWARD -o vpsaggu0 -p udp -d 198.18.248.2 --dport 41642 -m conntrack --ctstate NEW -m comment --comment vpsaggregation-overlay-netns-udp-inbound -j ACCEPT',
        '-A PREROUTING ! -i vpsaggu0 -p udp --dport 41642 -m addrtype --dst-type LOCAL -m comment --comment vpsaggregation-overlay-netns-udp-dnat -j DNAT --to-destination 198.18.248.2:41642',
        '-A POSTROUTING -s 198.18.248.0/30 ! -o vpsaggu0 -m comment --comment vpsaggregation-overlay-netns-masquerade -j MASQUERADE',
    ]
    harness = f'''set -euo pipefail
NETNS=vpsaggregation-overlay
HOST_VETH=vpsaggu0
NS_VETH=underlay0
NS_ADDRESS=198.18.248.2/30
UNDERLAY_CIDR=198.18.248.0/30
UDP_PORT=41642
COMMENT_PREFIX=vpsaggregation-overlay-netns
{helper}
iptables-save() {{ cat {str(inventory)!r}; }}
iptables() {{
  if [[ "$VPSAGG_TEST_FIREWALL" == malformed && "$*" == *'-i vpsaggu0'* ]]; then
    return 1
  fi
  return 0
}}
[[ "$(prefix_rule_count)" == 5 ]]
[[ "$(comment_rule_count "$COMMENT_PREFIX-forward")" == 1 ]]
[[ "$(comment_rule_count "$COMMENT_PREFIX-return")" == 1 ]]
[[ "$(comment_rule_count "$COMMENT_PREFIX-udp-inbound")" == 1 ]]
[[ "$(comment_rule_count "$COMMENT_PREFIX-udp-dnat")" == 1 ]]
[[ "$(comment_rule_count "$COMMENT_PREFIX-masquerade")" == 1 ]]
rule_forward -C >/dev/null
rule_return -C >/dev/null
rule_udp_inbound -C >/dev/null
rule_udp_dnat -C >/dev/null
rule_nat -C >/dev/null
'''

    def verify(mode: str, rules: list[str]) -> subprocess.CompletedProcess[str]:
        inventory.write_text('\n'.join(rules) + '\n', encoding='utf-8')
        return subprocess.run(
            ['bash', '-c', harness],
            env={**os.environ, 'VPSAGG_TEST_FIREWALL': mode},
            capture_output=True,
            text=True,
            timeout=5,
        )

    valid = verify('valid', exact_rules)
    assert valid.returncode == 0, valid.stderr
    duplicate = verify('duplicate', [exact_rules[0], *exact_rules])
    assert duplicate.returncode != 0
    malformed_rules = [
        exact_rules[0].replace('-j ACCEPT', '-j DROP'),
        exact_rules[1],
        exact_rules[2],
    ]
    malformed = verify('malformed', malformed_rules)
    assert malformed.returncode != 0


def test_linux_overlay_udp_port_selection_skips_socket_and_nat_claims(tmp_path: Path):
    start = INSTALL_SCRIPT.index('linux_overlay_udp_port_available() {')
    end = INSTALL_SCRIPT.index('\n\nlinux_overlay_underlay_conflict_exists()', start)
    functions = INSTALL_SCRIPT[start:end]
    assert 'nft_inventory=\'{"nftables":[]}\'' in functions
    holder = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    holder.bind(('0.0.0.0', 41642))
    inventory = tmp_path / 'iptables-save.txt'
    inventory.write_text(
        '*nat\n'
        '-A PREROUTING -j FOREIGN-NAT\n'
        '-A FOREIGN-NAT -p udp --dport 41643 -j DNAT --to-destination 10.0.0.2\n'
        '-A PREROUTING -p udp -m multiport --dports 41650:41655 -j REDIRECT\n'
        'COMMIT\n',
        encoding='ascii',
    )
    harness = f'''set -euo pipefail
LINUX_OVERLAY_UDP_PORT=""
LINUX_OVERLAY_UDP_PORT_MIN=41642
LINUX_OVERLAY_UDP_PORT_MAX=41644
{functions}
iptables-save() {{ cat {str(inventory)!r}; }}
select_linux_overlay_udp_port
[[ "$LINUX_OVERLAY_UDP_PORT" == 41644 ]]
'''
    try:
        result = subprocess.run(
            ['bash', '-c', harness], capture_output=True, text=True, timeout=5
        )
    finally:
        holder.close()
    assert result.returncode == 0, result.stderr

    explicit = harness.replace('LINUX_OVERLAY_UDP_PORT=""', 'LINUX_OVERLAY_UDP_PORT=41643')
    refused = subprocess.run(
        ['bash', '-c', explicit], capture_output=True, text=True, timeout=5
    )
    assert refused.returncode != 0
    assert 'already in use' in refused.stderr

    native_nft = tmp_path / 'nft.json'
    native_nft.write_text(
        json.dumps(
            {
                'nftables': [
                    {
                        'rule': {
                            'family': 'ip',
                            'expr': [
                                {'match': {'left': {'meta': {'key': 'l4proto'}}, 'right': 'udp'}},
                                {'match': {'left': {'payload': {'protocol': 'udp', 'field': 'dport'}}, 'right': 41644}},
                                {'dnat': {'addr': '10.0.0.3'}},
                            ],
                        }
                    }
                ]
            }
        ),
        encoding='utf-8',
    )
    native_harness = f'''set -euo pipefail
LINUX_OVERLAY_UDP_PORT=41644
LINUX_OVERLAY_UDP_PORT_MIN=41642
LINUX_OVERLAY_UDP_PORT_MAX=41644
{functions}
iptables-save() {{ cat {str(inventory)!r}; }}
nft() {{ cat {str(native_nft)!r}; }}
select_linux_overlay_udp_port
'''
    native_refused = subprocess.run(
        ['bash', '-c', native_harness], capture_output=True, text=True, timeout=5
    )
    assert native_refused.returncode != 0


def test_linux_overlay_udp_port_reservation_has_no_fallback_and_is_lifetime_bound():
    setup = INSTALL_SCRIPT.split('setup_linux_isolated_overlay() {', 1)[1].split(
        '\n}\n\nremove_cron_entry()', 1
    )[0]
    helper = setup.split("cat <<'NETNS_HELPER'\n", 1)[1].split(
        '\nNETNS_HELPER', 1
    )[0]
    assert 'UDP_PORT="${UDP_PORT:-41642}"' not in helper
    assert 'invalid isolated Overlay UDP port' in helper
    assert 'ListenDatagram=0.0.0.0:$LINUX_OVERLAY_UDP_PORT' in setup
    assert 'TriggerLimitIntervalSec=0' in setup
    reservation_start = setup.index('systemctl start "$LINUX_OVERLAY_PORT_SOCKET_NAME"')
    namespace_start = setup.index('systemctl enable "$LINUX_OVERLAY_NETNS_UNIT_NAME"')
    assert reservation_start < namespace_start
    teardown = INSTALL_SCRIPT.split('teardown_linux_isolated_overlay() {', 1)[1].split(
        '\n}\n\nlinux_overlay_capabilities_present()', 1
    )[0]
    assert teardown.index('"$LINUX_OVERLAY_HELPER" cleanup') < teardown.index(
        'systemctl stop "$LINUX_OVERLAY_PORT_SOCKET_NAME"'
    )


def test_linux_overlay_v2_marker_parser_rejects_legacy_duplicate_and_drift(
    tmp_path: Path,
):
    start = INSTALL_SCRIPT.index('linux_overlay_v2_marker_udp_port() {')
    end = INSTALL_SCRIPT.index('\n\nlinux_overlay_start_managed_services()', start)
    function = INSTALL_SCRIPT[start:end]
    marker = tmp_path / 'overlay-netns.env'

    def write_marker(version: int = 2, *, duplicate: bool = False) -> None:
        lines = [
            f'VERSION={version}', 'OWNER=vpsaggregation',
            'BOOT_ID=33333333-3333-3333-3333-333333333333',
            'NETNS=vpsaggregation-overlay', 'HOST_VETH=vpsaggu0',
            'NS_VETH=underlay0', 'HOST_ADDRESS=198.18.248.1/30',
            'NS_ADDRESS=198.18.248.2/30', 'GATEWAY=198.18.248.1',
            'UNDERLAY_CIDR=198.18.248.0/30', 'UDP_PORT=41642',
            'ORIGINAL_IP_FORWARD=1', 'IP_FORWARD_CHANGED=false',
            'NETNS_ETC_PARENT_CREATED=false',
        ]
        if duplicate:
            lines.insert(11, 'UDP_PORT=41643')
        marker.write_text('\n'.join(lines) + '\n', encoding='ascii')
        marker.chmod(0o600)

    harness = f'''set -euo pipefail
LINUX_OVERLAY_MARKER={str(marker)!r}
LINUX_OVERLAY_NETNS=vpsaggregation-overlay
LINUX_OVERLAY_HOST_VETH=vpsaggu0
LINUX_OVERLAY_NS_VETH=underlay0
LINUX_OVERLAY_HOST_ADDRESS=198.18.248.1/30
LINUX_OVERLAY_NS_ADDRESS=198.18.248.2/30
LINUX_OVERLAY_GATEWAY=198.18.248.1
LINUX_OVERLAY_UNDERLAY_CIDR=198.18.248.0/30
{function}
linux_overlay_v2_marker_udp_port
'''
    write_marker()
    valid = subprocess.run(
        ['bash', '-c', harness], capture_output=True, text=True, timeout=5
    )
    assert valid.returncode == 0 and valid.stdout == '41642', valid.stderr
    for version, duplicate in ((1, False), (2, True)):
        write_marker(version, duplicate=duplicate)
        invalid = subprocess.run(
            ['bash', '-c', harness], capture_output=True, text=True, timeout=5
        )
        assert invalid.returncode != 0


def test_linux_isolated_overlay_cleanup_accepts_missing_owned_rules_only(
    tmp_path: Path,
):
    helper = _linux_netns_helper_functions()
    inventory = tmp_path / 'iptables-save.txt'
    marker = tmp_path / 'overlay-netns.env'
    exact_rules = [
        '-A FORWARD -i vpsaggu0 -m comment --comment vpsaggregation-overlay-netns-forward -j ACCEPT',
        '-A FORWARD -o vpsaggu0 -m conntrack --ctstate RELATED,ESTABLISHED -m comment --comment vpsaggregation-overlay-netns-return -j ACCEPT',
        '-A FORWARD -o vpsaggu0 -p udp -d 198.18.248.2 --dport 41642 -m conntrack --ctstate NEW -m comment --comment vpsaggregation-overlay-netns-udp-inbound -j ACCEPT',
        '-A PREROUTING ! -i vpsaggu0 -p udp --dport 41642 -m addrtype --dst-type LOCAL -m comment --comment vpsaggregation-overlay-netns-udp-dnat -j DNAT --to-destination 198.18.248.2:41642',
        '-A POSTROUTING -s 198.18.248.0/30 ! -o vpsaggu0 -m comment --comment vpsaggregation-overlay-netns-masquerade -j MASQUERADE',
    ]
    harness = f'''set -euo pipefail
NETNS=vpsaggregation-overlay
HOST_VETH=vpsaggu0
NS_VETH=underlay0
NS_ADDRESS=198.18.248.2/30
UNDERLAY_CIDR=198.18.248.0/30
UDP_PORT=41642
PORT_SOCKET_NAME=vpsaggregation-overlay-port.socket
MARKER={str(marker)!r}
{helper}
validate_marker() {{ return 0; }}
verify_network_resources() {{ return 0; }}
host_veth_exists() {{ return 1; }}
iptables-save() {{ cat {str(inventory)!r}; }}
iptables() {{
  local -a arguments=("$@")
  local action expected temporary
  [[ "${{arguments[0]:-}}" == -w ]] && arguments=("${{arguments[@]:1}}")
  if [[ "${{arguments[0]:-}}" == -t ]]; then
    arguments=("${{arguments[@]:2}}")
  fi
  action="${{arguments[0]:-}}"
  arguments=("${{arguments[@]:1}}")
  expected="-A ${{arguments[*]}}"
  case "$action" in
    -C) grep -Fxq -- "$expected" {str(inventory)!r} ;;
    -D)
      temporary={str(tmp_path / 'iptables-save.tmp')!r}
      awk -v expected="$expected" '$0 != expected' {str(inventory)!r} >"$temporary"
      mv -f -- "$temporary" {str(inventory)!r}
      ;;
    *) return 97 ;;
  esac
}}
ip() {{ [[ "$*" == 'netns delete vpsaggregation-overlay' ]]; }}
cleanup_resources
'''

    def cleanup(rules: list[str]) -> subprocess.CompletedProcess[str]:
        inventory.write_text('\n'.join(rules) + ('\n' if rules else ''), encoding='utf-8')
        marker.write_text('owned\n', encoding='ascii')
        return subprocess.run(
            ['bash', '-c', harness],
            capture_output=True,
            text=True,
            timeout=5,
        )

    for missing_count in range(1, 5):
        partial = exact_rules[missing_count:]
        result = cleanup(partial)
        assert result.returncode == 0, (missing_count, result.stderr)
        assert inventory.read_text(encoding='utf-8') == ''
        assert not marker.exists()

    rejected = {
        'duplicate': [exact_rules[0], *exact_rules],
        'malformed': [
            exact_rules[0].replace('-j ACCEPT', '-j DROP'),
            *exact_rules[1:],
        ],
        'unknown-prefix': [
            *exact_rules,
            '-A FORWARD -m comment --comment '
            'vpsaggregation-overlay-netns-unknown -j ACCEPT',
        ],
    }
    for mode, rules in rejected.items():
        before = '\n'.join(rules) + '\n'
        result = cleanup(rules)
        assert result.returncode != 0, mode
        assert 'stale or foreign resources' in result.stderr, mode
        assert inventory.read_text(encoding='utf-8') == before, mode
        assert marker.exists(), mode


def test_linux_isolated_overlay_rejects_unowned_stale_resources_without_mutation(
    tmp_path: Path,
):
    start = INSTALL_SCRIPT.index('linux_overlay_file_is_managed() {')
    end = INSTALL_SCRIPT.index('\n\nsetup_linux_isolated_overlay() {', start)
    helpers = INSTALL_SCRIPT[start:end]
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    calls = tmp_path / 'ip.calls'
    fake_ip = fake_bin / 'ip'
    fake_ip.write_text(
        '''#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >>"$VPSAGG_TEST_IP_CALLS"
if [[ "$*" == 'netns list' ]]; then
  printf '%s\n' 'vpsaggregation-overlay (id: 7)'
  exit 0
fi
exit 97
''',
        encoding='utf-8',
    )
    fake_ip.chmod(0o755)
    marker = tmp_path / 'overlay-netns.env'
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
LINUX_ISOLATED_OVERLAY=false
LINUX_OVERLAY_NETNS=vpsaggregation-overlay
LINUX_OVERLAY_HOST_VETH=vpsaggu0
LINUX_OVERLAY_MARKER={str(marker)!r}
LINUX_OVERLAY_HELPER={str(tmp_path / 'helper')!r}
LINUX_OVERLAY_STATE_FILE={str(tmp_path / 'tailscaled.state')!r}
LINUX_OVERLAY_SOCKET={str(tmp_path / 'tailscaled.sock')!r}
LINUX_OVERLAY_NETNS_UNIT_FILE={str(tmp_path / 'netns.service')!r}
LINUX_OVERLAY_UNIT_FILE={str(tmp_path / 'overlay.service')!r}
{helpers}
if linux_overlay_select_existing; then
  exit 80
else
  result=$?
fi
[[ "$result" == 2 ]]
[[ "$LINUX_ISOLATED_OVERLAY" == false ]]
'''
    result = subprocess.run(
        ['bash', '-c', harness],
        env={
            **os.environ,
            'PATH': f"{fake_bin}:{os.environ['PATH']}",
            'VPSAGG_TEST_IP_CALLS': str(calls),
        },
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert 'Unowned or stale' in result.stderr
    assert calls.read_text(encoding='utf-8').splitlines() == ['netns list']


def test_linux_isolated_overlay_teardown_removes_only_owned_resources(
    tmp_path: Path,
):
    start = INSTALL_SCRIPT.index('linux_overlay_file_is_managed() {')
    end = INSTALL_SCRIPT.index('\n\nsetup_linux_isolated_overlay() {', start)
    helpers = INSTALL_SCRIPT[start:end]
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    systemctl_calls = tmp_path / 'systemctl.calls'
    fake_systemctl = fake_bin / 'systemctl'
    fake_systemctl.write_text(
        '''#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >>"$VPSAGG_TEST_SYSTEMCTL_CALLS"
if [[ "${1:-}" == is-active ]]; then
  exit 1
fi
''',
        encoding='utf-8',
    )
    fake_systemctl.chmod(0o755)
    fake_tailscale = fake_bin / 'tailscale'
    isolated_socket = tmp_path / 'isolated.sock'
    _bind_unix_socket(isolated_socket)
    fake_tailscale.write_text(
        '#!/usr/bin/env bash\nexit 93\n',
        encoding='utf-8',
    )
    fake_tailscale.chmod(0o755)

    marker = tmp_path / 'overlay-netns.env'
    helper = tmp_path / 'vpsaggregation-overlay-netns'
    netns_unit = tmp_path / 'vpsaggregation-overlay-netns.service'
    overlay_unit = tmp_path / 'vpsaggregation-overlay.service'
    port_socket = tmp_path / 'vpsaggregation-overlay-port.socket'
    port_service = tmp_path / 'vpsaggregation-overlay-port.service'
    integrity = tmp_path / 'teardown-integrity.sha256'
    root = tmp_path / 'state'
    socket_dir = tmp_path / 'run'
    netns_etc_dir = tmp_path / 'netns-etc'
    resolv_conf = netns_etc_dir / 'resolv.conf'
    root.mkdir(mode=0o700)
    socket_dir.mkdir()
    netns_etc_dir.mkdir(mode=0o755)
    resolv_conf.write_text(
        '# Managed by VPSAggregation Linux isolated resolver v1\n'
        'nameserver 1.1.1.1\noptions timeout:2 attempts:2\n',
        encoding='ascii',
    )
    resolv_conf.chmod(0o644)
    marker.write_text('NETNS_ETC_PARENT_CREATED=false\n', encoding='utf-8')
    for path in (netns_unit, overlay_unit, port_socket, port_service):
        path.write_text(
            '# Managed by VPSAggregation Linux isolated Overlay v2\n',
            encoding='utf-8',
        )
    helper.write_text(
        f'''#!/usr/bin/env bash
# Managed by VPSAggregation Linux isolated Overlay v2
set -euo pipefail
case "${{1:-}}" in
  verify-cleanup) exit 0 ;;
  cleanup) rm -f -- {str(marker)!r} ;;
  *) exit 2 ;;
esac
''',
        encoding='utf-8',
    )
    helper.chmod(0o755)
    integrity.write_text('VERSION=2\n', encoding='ascii')
    integrity.chmod(0o600)
    host_identity = tmp_path / 'host-tailscale.state'
    host_identity.write_text('personal identity', encoding='utf-8')
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
    LINUX_OVERLAY_NETNS=vpsaggregation-overlay
    LINUX_OVERLAY_HOST_VETH=vpsaggu0
    LINUX_OVERLAY_MARKER={str(marker)!r}
    LINUX_OVERLAY_INTEGRITY_FILE={str(integrity)!r}
    LINUX_OVERLAY_HELPER={str(helper)!r}
LINUX_OVERLAY_NETNS_UNIT_FILE={str(netns_unit)!r}
LINUX_OVERLAY_UNIT_FILE={str(overlay_unit)!r}
LINUX_OVERLAY_PORT_SOCKET_FILE={str(port_socket)!r}
LINUX_OVERLAY_PORT_SERVICE_FILE={str(port_service)!r}
LINUX_OVERLAY_UNIT_NAME=vpsaggregation-overlay.service
LINUX_OVERLAY_NETNS_UNIT_NAME=vpsaggregation-overlay-netns.service
LINUX_OVERLAY_PORT_SOCKET_NAME=vpsaggregation-overlay-port.socket
LINUX_OVERLAY_PORT_SERVICE_NAME=vpsaggregation-overlay-port.service
LINUX_OVERLAY_ROOT={str(root)!r}
LINUX_OVERLAY_STATE_FILE={str(root / 'tailscaled.state')!r}
LINUX_OVERLAY_SOCKET_DIR={str(socket_dir)!r}
LINUX_OVERLAY_SOCKET={str(socket_dir / 'tailscaled.sock')!r}
LINUX_OVERLAY_NETNS_ETC_DIR={str(netns_etc_dir)!r}
    LINUX_OVERLAY_RESOLV_CONF={str(resolv_conf)!r}
    {helpers}
    validate_linux_overlay_configuration() {{ return 0; }}
        linux_overlay_services_are_authoritative() {{ return 0; }}
        linux_overlay_integrity_version() {{ printf 2; }}
    linux_overlay_unit_is_inactive() {{ return 0; }}
    teardown_linux_isolated_overlay
'''
    result = subprocess.run(
        ['bash', '-c', harness],
        env={
            **os.environ,
            'PATH': f"{fake_bin}:{os.environ['PATH']}",
            'VPSAGG_TEST_SYSTEMCTL_CALLS': str(systemctl_calls),
        },
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert host_identity.read_text(encoding='utf-8') == 'personal identity'
    assert not marker.exists()
    assert not helper.exists()
    assert not netns_unit.exists()
    assert not overlay_unit.exists()
    assert not port_socket.exists()
    assert not port_service.exists()
    assert not root.exists()
    assert not socket_dir.exists()
    assert not netns_etc_dir.exists()
    calls = systemctl_calls.read_text(encoding='utf-8').splitlines()
    assert calls[:4] == [
        'disable vpsaggregation-overlay.service',
        'stop vpsaggregation-overlay.service',
        'disable vpsaggregation-overlay-netns.service',
        'stop vpsaggregation-overlay-netns.service',
    ]
    assert 'disable vpsaggregation-overlay-port.socket' in calls
    assert 'stop vpsaggregation-overlay-port.socket' in calls
    assert calls[-1] == 'daemon-reload'
    assert all('tailscaled' not in call for call in calls)
    for forbidden in ('tailscale logout', 'tailscale down', 'tailscale reset'):
        assert forbidden not in INSTALL_SCRIPT


def test_linux_isolated_overlay_teardown_refuses_unowned_state(
    tmp_path: Path,
):
    start = INSTALL_SCRIPT.index('linux_overlay_file_is_managed() {')
    end = INSTALL_SCRIPT.index('\n\nsetup_linux_isolated_overlay() {', start)
    helpers = INSTALL_SCRIPT[start:end]
    state_root = tmp_path / 'foreign-state'
    socket_dir = tmp_path / 'foreign-run'
    state_root.mkdir()
    socket_dir.mkdir()
    foreign_state = state_root / 'tailscaled.state'
    foreign_state.write_text('personal identity', encoding='utf-8')
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
LINUX_OVERLAY_NETNS=vpsaggregation-overlay
LINUX_OVERLAY_HOST_VETH=vpsaggu0
LINUX_OVERLAY_MARKER={str(tmp_path / 'missing-marker')!r}
LINUX_OVERLAY_HELPER={str(tmp_path / 'missing-helper')!r}
LINUX_OVERLAY_NETNS_UNIT_FILE={str(tmp_path / 'missing-netns-unit')!r}
LINUX_OVERLAY_UNIT_FILE={str(tmp_path / 'missing-overlay-unit')!r}
LINUX_OVERLAY_UNIT_NAME=vpsaggregation-overlay.service
LINUX_OVERLAY_NETNS_UNIT_NAME=vpsaggregation-overlay-netns.service
LINUX_OVERLAY_ROOT={str(state_root)!r}
LINUX_OVERLAY_STATE_FILE={str(foreign_state)!r}
LINUX_OVERLAY_SOCKET_DIR={str(socket_dir)!r}
LINUX_OVERLAY_SOCKET={str(socket_dir / 'tailscaled.sock')!r}
{helpers}
linux_overlay_kernel_resource_exists() {{ return 1; }}
if teardown_linux_isolated_overlay; then
  exit 80
fi
'''
    result = subprocess.run(
        ['bash', '-c', harness],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert 'no ownership marker' in result.stderr
    assert foreign_state.read_text(encoding='utf-8') == 'personal identity'
    assert state_root.is_dir()
    assert socket_dir.is_dir()


def test_status_reads_the_managed_socket_and_reports_overlay_without_data_plane(
    tmp_path: Path,
):
    function = INSTALL_SCRIPT.split('print_status() {', 1)[1].split(
        '\n}\n\nstop_existing_service()', 1
    )[0]
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    tailscale_calls = tmp_path / 'tailscale.calls'
    systemctl_calls = tmp_path / 'systemctl.calls'
    tailscale = fake_bin / 'tailscale'
    tailscale.write_text(
        '#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >>"$VPSAGG_TEST_TAILSCALE_CALLS"\n',
        encoding='utf-8',
    )
    tailscale.chmod(0o755)
    systemctl = fake_bin / 'systemctl'
    systemctl.write_text(
        '#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >>"$VPSAGG_TEST_SYSTEMCTL_CALLS"\n',
        encoding='utf-8',
    )
    systemctl.chmod(0o755)
    env_file = tmp_path / 'node.env'
    env_file.write_text(
        '''NODE_ID=node-test
CONTROL_PLANE_URL=https://control.example.test/api
NODE_PLATFORM=linux
NODE_NAME=node-test
NODE_TOKEN=configured-token
NODE_REGION=US
NODE_IP=192.0.2.10
OVERLAY_LOGIN_SERVER=https://mesh.example.test
OVERLAY_IP=100.96.0.4
OVERLAY_SOCKET=/run/vpsaggregation-overlay/tailscaled.sock
OVERLAY_NETNS=vpsaggregation-overlay
''',
        encoding='utf-8',
    )
    overlay_unit = tmp_path / 'vpsaggregation-overlay.service'
    overlay_unit.write_text('managed\n', encoding='utf-8')
    harness = f'''set -euo pipefail
ENV_FILE={str(env_file)!r}
DETECTED_PLATFORM=linux
DATA_PLANE_SERVICE_FILE={str(tmp_path / 'missing-data-plane.service')!r}
DATA_PLANE_SERVICE_NAME=vpsaggregation-data-plane.service
LINUX_OVERLAY_UNIT_FILE={str(overlay_unit)!r}
LINUX_OVERLAY_UNIT_NAME=vpsaggregation-overlay.service
LINUX_OVERLAY_NETNS_UNIT_NAME=vpsaggregation-overlay-netns.service
SYNOLOGY_RC_FILE={str(tmp_path / 'missing-synology-node')!r}
SYNOLOGY_OVERLAY_RC_FILE={str(tmp_path / 'missing-synology-overlay')!r}
DATA_PLANE_SYNOLOGY_RC_FILE={str(tmp_path / 'missing-synology-data')!r}
HEARTBEAT_BIN={str(tmp_path / 'missing-heartbeat')!r}
CRON_MARKER=vpsagg-node
use_systemd() {{ return 0; }}
use_launchd() {{ return 1; }}
print_status() {{{function}
}}
print_status
'''
    result = subprocess.run(
        ['bash', '-c', harness],
        env={
            **os.environ,
            'PATH': f"{fake_bin}:{os.environ['PATH']}",
            'VPSAGG_TEST_TAILSCALE_CALLS': str(tailscale_calls),
            'VPSAGG_TEST_SYSTEMCTL_CALLS': str(systemctl_calls),
        },
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert tailscale_calls.read_text(encoding='utf-8').splitlines() == [
        '--socket=/run/vpsaggregation-overlay/tailscaled.sock status',
    ]
    calls = systemctl_calls.read_text(encoding='utf-8').splitlines()
    assert '--no-pager --full status vpsagg-node.timer' in calls
    assert '--no-pager --full status vpsaggregation-overlay.service' in calls
    assert '--no-pager --full status vpsaggregation-overlay-netns.service' in calls
    assert all('tailscaled.service' not in call for call in calls)


def test_linux_tailscale_preflight_selects_isolated_overlay_for_an_active_different_controller(
    tmp_path: Path,
):
    helper_start = INSTALL_SCRIPT.index('tailscale_without_proxy() {')
    helper_end = INSTALL_SCRIPT.index('\n\njoin_private_network_synology() {', helper_start)
    helpers = INSTALL_SCRIPT[helper_start:helper_end]
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    proxy_capture = tmp_path / 'proxy.env'
    mutation_marker = tmp_path / 'tailscale-up.called'
    fake_tailscale = fake_bin / 'tailscale'
    isolated_socket = tmp_path / 'isolated.sock'
    _bind_unix_socket(isolated_socket)
    fake_tailscale.write_text(
        '''#!/usr/bin/env bash
set -euo pipefail
env | grep -Ei '^(http|https|all|no)_proxy=' >>"$VPSAGG_TEST_PROXY_CAPTURE" || true
case "${1:-} ${2:-}" in
  'status --json')
    printf '%s\n' '{"BackendState":"Running","Self":{"ID":"41","TailscaleIPs":["100.64.0.41"]}}'
    ;;
  'debug prefs')
    printf '%s\n' '{"ControlURL":"https://personal-tailnet.example.test","LoggedOut":false}'
    ;;
  up*)
    : >"$VPSAGG_TEST_MUTATION_MARKER"
    ;;
  *) exit 97 ;;
esac
''',
        encoding='utf-8',
    )
    fake_tailscale.chmod(0o755)
    environment = os.environ.copy()
    environment.update(
        {
            'PATH': f"{fake_bin}:{environment['PATH']}",
            'HTTP_PROXY': 'http://proxy.invalid:8080',
            'HTTPS_PROXY': 'http://proxy.invalid:8080',
            'ALL_PROXY': 'socks5://proxy.invalid:1080',
            'NO_PROXY': '*',
            'http_proxy': 'http://proxy.invalid:8080',
            'https_proxy': 'http://proxy.invalid:8080',
            'all_proxy': 'socks5://proxy.invalid:1080',
            'no_proxy': '*',
            'VPSAGG_TEST_PROXY_CAPTURE': str(proxy_capture),
            'VPSAGG_TEST_MUTATION_MARKER': str(mutation_marker),
        }
    )
    secret = 'test-only-preauth-key-must-not-be-logged'
    result = subprocess.run(
        ['bash', '-c', f'''set -euo pipefail
DETECTED_PLATFORM=linux
VPSAGG_TMP_DIR={str(tmp_path)!r}
OVERLAY_LOGIN_SERVER=https://managed-headscale.example.test
OVERLAY_AUTH_KEY={secret!r}
LINUX_ISOLATED_OVERLAY=false
LINUX_OVERLAY_SOCKET={str(isolated_socket)!r}
    linux_overlay_has_managed_marker() {{ return 1; }}
    setup_linux_isolated_overlay() {{
      LINUX_ISOLATED_OVERLAY=true
      echo 'Using an isolated managed Overlay.'
    }}
    ensure_overlay_client() {{ :; }}
    linux_overlay_services_are_authoritative() {{ return 0; }}
    verify_linux_isolated_overlay_egress() {{ return 0; }}
    {helpers}
    tailscale_without_proxy() {{ env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NO_PROXY -u http_proxy -u https_proxy -u all_proxy -u no_proxy tailscale "$@"; }}
    tailscale_control_preflight
[[ "$LINUX_ISOLATED_OVERLAY" == "true" ]]
'''],
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0, result.stderr
    assert secret not in result.stdout + result.stderr
    assert not mutation_marker.exists()
    assert not proxy_capture.read_text(encoding='utf-8')
    assert not list(tmp_path.glob('tailscale-preflight-*'))


def test_linux_tailscale_preflight_isolates_an_active_default_identity_even_for_the_same_controller(
    tmp_path: Path,
):
    helper_start = INSTALL_SCRIPT.index('tailscale_without_proxy() {')
    helper_end = INSTALL_SCRIPT.index('\n\njoin_private_network_synology() {', helper_start)
    helpers = INSTALL_SCRIPT[helper_start:helper_end]
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    calls = tmp_path / 'calls'
    fake_tailscale = fake_bin / 'tailscale'
    isolated_socket = tmp_path / 'isolated.sock'
    _bind_unix_socket(isolated_socket)
    fake_tailscale.write_text(
        '''#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >>"$VPSAGG_TEST_CALLS"
case "${1:-} ${2:-}" in
  'status --json')
    printf '%s\n' '{"BackendState":"Running","Self":{"ID":"42","TailscaleIPs":["100.64.0.42"]}}'
    ;;
  'debug prefs')
    printf '%s\n' '{"ControlURL":"https://mesh.example.test/","LoggedOut":false}'
    ;;
  *) exit 97 ;;
esac
''',
        encoding='utf-8',
    )
    fake_tailscale.chmod(0o755)
    environment = os.environ.copy()
    environment.update(
        {
            'PATH': f"{fake_bin}:{environment['PATH']}",
            'VPSAGG_TEST_CALLS': str(calls),
        }
    )
    result = subprocess.run(
        ['bash', '-c', f'''set -euo pipefail
DETECTED_PLATFORM=linux
VPSAGG_TMP_DIR={str(tmp_path)!r}
OVERLAY_LOGIN_SERVER=https://MESH.example.test:443
LINUX_ISOLATED_OVERLAY=false
LINUX_OVERLAY_SOCKET={str(isolated_socket)!r}
    linux_overlay_has_managed_marker() {{ return 1; }}
    setup_linux_isolated_overlay() {{ LINUX_ISOLATED_OVERLAY=true; }}
    ensure_overlay_client() {{ :; }}
    linux_overlay_services_are_authoritative() {{ return 0; }}
    verify_linux_isolated_overlay_egress() {{ return 0; }}
    {helpers}
    tailscale_without_proxy() {{ tailscale "$@"; }}
    tailscale_control_preflight
[[ "$LINUX_ISOLATED_OVERLAY" == "true" ]]
'''],
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert calls.read_text(encoding='utf-8').splitlines() == [
        'status --json',
        'debug prefs',
    ]
    assert not list(tmp_path.glob('tailscale-preflight-*'))


def test_linux_tailscale_preflight_isolates_a_fresh_needs_login_daemon(
    tmp_path: Path,
):
    helper_start = INSTALL_SCRIPT.index('tailscale_without_proxy() {')
    helper_end = INSTALL_SCRIPT.index('\n\njoin_private_network_synology() {', helper_start)
    helpers = INSTALL_SCRIPT[helper_start:helper_end]
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    fake_tailscale = fake_bin / 'tailscale'
    isolated_socket = tmp_path / 'isolated.sock'
    _bind_unix_socket(isolated_socket)
    fake_tailscale.write_text(
        '''#!/usr/bin/env bash
set -euo pipefail
case "${1:-} ${2:-}" in
  'status --json')
    printf '%s\n' '{"BackendState":"NeedsLogin"}'
    exit 1
    ;;
  'debug prefs')
    printf '%s\n' '{"ControlURL":"https://controlplane.tailscale.com","LoggedOut":false}'
    ;;
  *) exit 97 ;;
esac
''',
        encoding='utf-8',
    )
    fake_tailscale.chmod(0o755)
    environment = os.environ.copy()
    environment['PATH'] = f"{fake_bin}:{environment['PATH']}"
    result = subprocess.run(
        ['bash', '-c', f'''set -euo pipefail
DETECTED_PLATFORM=linux
VPSAGG_TMP_DIR={str(tmp_path)!r}
OVERLAY_LOGIN_SERVER=https://managed-headscale.example.test
LINUX_ISOLATED_OVERLAY=false
LINUX_OVERLAY_SOCKET={str(isolated_socket)!r}
    linux_overlay_has_managed_marker() {{ return 1; }}
    setup_linux_isolated_overlay() {{ LINUX_ISOLATED_OVERLAY=true; }}
    ensure_overlay_client() {{ :; }}
    linux_overlay_services_are_authoritative() {{ return 0; }}
    verify_linux_isolated_overlay_egress() {{ return 0; }}
    {helpers}
    tailscale_without_proxy() {{ tailscale "$@"; }}
    tailscale_control_preflight
    [[ "$LINUX_ISOLATED_OVERLAY" == "true" ]]
'''],
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert not list(tmp_path.glob('tailscale-preflight-*'))


def test_linux_join_runs_control_preflight_before_any_tailscale_up():
    join = INSTALL_SCRIPT.split('join_private_network() {', 1)[1].split(
        '\n}\n\njoin_private_network', 1
    )[0]
    assert join.index('tailscale_control_preflight') < join.index(
        'tailscale_without_proxy up --help'
    )
    assert join.index('tailscale_control_preflight') < join.index(
        'tailscale_without_proxy up \\'
    )


def test_linux_isolated_claimed_stage_recovers_running_identity_without_up_or_login(
    tmp_path: Path,
):
    join = INSTALL_SCRIPT.split('join_private_network() {', 1)[1].split(
        '\n}\n\njoin_private_network', 1
    )[0]
    calls = tmp_path / 'tailscale.calls'
    checkpoint = tmp_path / 'checkpoint'
    host_mutation = tmp_path / 'host-tailscale-mutation'
    secret = 'already-committed-one-time-pak'
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
ENROLLMENT_RESUME_STAGE=claimed
INSTALL_FAILURE_MESSAGE=""
LINUX_ISOLATED_OVERLAY=false
LINUX_OVERLAY_EXPECTED_PEER_ID=""
LINUX_OVERLAY_MARKER={str(tmp_path / 'managed-overlay-marker')!r}
OVERLAY_ENROLLMENT_SHIELD_ARMED=false
OVERLAY_LOGIN_SERVER=https://mesh.example.test
OVERLAY_HOSTNAME=node-test
OVERLAY_IP=""
OVERLAY_AUTH_KEY={secret!r}
OVERLAY_AUTH_KEY_FILE=""
ACCEPT_DNS=true
ACCEPT_SITE_ROUTES=false
DEVICE_REQUESTED_GROUP=compute
DEVICE_SITE_ID=""
OVERLAY_ADVERTISE_ROUTES=""
DEVICE_ENROLLMENT_ID=denr-test
NETWORK_ENROLLMENT_ID=nenr-test
NETWORK_BINDING_TOKEN={'b' * 40!r}
registered_node_id=node-test
VPSAGG_TMP_DIR={str(tmp_path)!r}
ensure_overlay_client() {{ :; }}
tailscale_control_preflight() {{ LINUX_ISOLATED_OVERLAY=true; }}
read_overlay_runtime_identity() {{ printf '%s' '303 100.96.0.33'; }}
tailscale_without_proxy() {{
  printf '%s\n' "$*" >>{str(calls)!r}
  case "${{1:-}}" in up|login) return 88 ;; esac
}}
tailscale_shields_state() {{ printf true; }}
tailscale() {{ : >{str(host_mutation)!r}; return 89; }}
systemctl() {{ : >{str(host_mutation)!r}; return 89; }}
save_enrollment_resume() {{
  printf '%s\n' "$ENROLLMENT_RESUME_STAGE $LINUX_OVERLAY_EXPECTED_PEER_ID $OVERLAY_IP" >{str(checkpoint)!r}
}}
join_private_network() {{{join}
}}
join_private_network
[[ "$LINUX_ISOLATED_OVERLAY" == true ]]
[[ "$ENROLLMENT_RESUME_STAGE" == overlay_joined ]]
[[ "$LINUX_OVERLAY_EXPECTED_PEER_ID" == 303 ]]
[[ "$OVERLAY_IP" == 100.96.0.33 ]]
[[ -z "$OVERLAY_AUTH_KEY" && -z "$OVERLAY_AUTH_KEY_FILE" ]]
'''
    result = subprocess.run(
        ['bash', '-c', harness],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert secret not in result.stdout + result.stderr
    assert checkpoint.read_text(encoding='utf-8').strip() == (
        'overlay_joined 303 100.96.0.33'
    )
    assert calls.read_text(encoding='utf-8').splitlines() == [
        'set --shields-up=true',
    ]
    assert not host_mutation.exists()
    assert not list(tmp_path.glob('vpsagg-tailscale-auth.*'))


def test_linux_isolated_resume_requires_owned_resources_before_touching_tailscale(
    tmp_path: Path,
):
    join = INSTALL_SCRIPT.split('join_private_network() {', 1)[1].split(
        '\n}\n\njoin_private_network', 1
    )[0]
    mutation = tmp_path / 'network-mutation'
    missing_marker = tmp_path / 'missing-overlay-marker'
    secret = 'one-time-pak-must-not-be-reused'
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
ENROLLMENT_RESUME_STAGE=overlay_joined
INSTALL_FAILURE_MESSAGE=""
LINUX_ISOLATED_OVERLAY=false
LINUX_OVERLAY_EXPECTED_PEER_ID=101
LINUX_OVERLAY_MARKER={str(missing_marker)!r}
LINUX_OVERLAY_NETNS_UNIT_NAME=vpsaggregation-overlay-netns.service
LINUX_OVERLAY_UNIT_NAME=vpsaggregation-overlay.service
OVERLAY_ENROLLMENT_SHIELD_ARMED=false
OVERLAY_IP=100.96.0.4
OVERLAY_AUTH_KEY={secret!r}
OVERLAY_AUTH_KEY_FILE=""
NETWORK_ENROLLMENT_ID=nenr-test
registered_node_id=node-test
ensure_overlay_client() {{ :; }}
linux_overlay_select_existing() {{ return 2; }}
systemctl() {{ : >{str(mutation)!r}; return 0; }}
tailscale_without_proxy() {{ : >{str(mutation)!r}; return 1; }}
tailscale_shields_state() {{ : >{str(mutation)!r}; return 1; }}
read_overlay_runtime_identity() {{ : >{str(mutation)!r}; return 1; }}
join_private_network() {{{join}
}}
if join_private_network; then
  exit 80
fi
[[ ! -e {str(mutation)!r} ]]
[[ "$OVERLAY_AUTH_KEY" == {secret!r} ]]
'''
    result = subprocess.run(
        ['bash', '-c', harness],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert secret not in result.stdout + result.stderr


def test_linux_isolated_resume_restores_exact_identity_without_reusing_pak(
    tmp_path: Path,
):
    join = INSTALL_SCRIPT.split('join_private_network() {', 1)[1].split(
        '\n}\n\njoin_private_network', 1
    )[0]
    marker = tmp_path / 'overlay-netns.env'
    marker.write_text('managed\n', encoding='utf-8')
    calls = tmp_path / 'tailscale.calls'
    systemctl_calls = tmp_path / 'systemctl.calls'
    secret = 'one-time-pak-already-consumed'
    harness = f'''set -euo pipefail
DETECTED_PLATFORM=linux
ENROLLMENT_RESUME_STAGE=overlay_joined
INSTALL_FAILURE_MESSAGE=""
LINUX_ISOLATED_OVERLAY=false
LINUX_OVERLAY_EXPECTED_PEER_ID=101
LINUX_OVERLAY_MARKER={str(marker)!r}
LINUX_OVERLAY_NETNS_UNIT_NAME=vpsaggregation-overlay-netns.service
LINUX_OVERLAY_UNIT_NAME=vpsaggregation-overlay.service
OVERLAY_ENROLLMENT_SHIELD_ARMED=false
OVERLAY_IP=100.96.0.4
OVERLAY_AUTH_KEY={secret!r}
OVERLAY_AUTH_KEY_FILE=""
NETWORK_ENROLLMENT_ID=nenr-test
registered_node_id=node-test
    ensure_overlay_client() {{ :; }}
    linux_overlay_select_existing() {{ LINUX_ISOLATED_OVERLAY=true; return 0; }}
    linux_overlay_start_managed_services() {{ return 0; }}
    verify_linux_isolated_overlay_egress() {{ return 0; }}
systemctl() {{ printf '%s\n' "$*" >>{str(systemctl_calls)!r}; }}
tailscale_without_proxy() {{ printf '%s\n' "$*" >>{str(calls)!r}; }}
tailscale_shields_state() {{ printf true; }}
read_overlay_runtime_identity() {{
  [[ "${{1:-}}" == 101 && "${{2:-}}" == 100.96.0.4 ]]
  printf '%s' '101 100.96.0.4'
}}
join_private_network() {{{join}
}}
join_private_network
[[ "$LINUX_ISOLATED_OVERLAY" == true ]]
[[ "$LINUX_OVERLAY_EXPECTED_PEER_ID" == 101 ]]
[[ "$OVERLAY_IP" == 100.96.0.4 ]]
[[ -z "$OVERLAY_AUTH_KEY" && -z "$OVERLAY_AUTH_KEY_FILE" ]]
'''
    result = subprocess.run(
        ['bash', '-c', harness],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert secret not in result.stdout + result.stderr
    assert calls.read_text(encoding='utf-8').splitlines() == [
        'set --shields-up=true',
    ]
    assert not systemctl_calls.exists()
    assert not list(tmp_path.glob('vpsagg-tailscale-auth.*'))


def test_one_time_ticket_is_claimed_before_private_network_bootstrap():
    assert '--enrollment-ticket-stdin' in INSTALL_SCRIPT
    assert "Paste one-time ticket:" in INSTALL_SCRIPT
    assert '--enrollment-name' in INSTALL_SCRIPT
    assert '--enrollment-device-type' in INSTALL_SCRIPT
    assert '"$candidate/device-enrollments/claim"' in INSTALL_SCRIPT
    assert '"$ENDPOINT/device-enrollments/$DEVICE_ENROLLMENT_ID/status"' in INSTALL_SCRIPT
    assert '"$ENDPOINT/device-enrollments/$DEVICE_ENROLLMENT_ID/bootstrap"' in INSTALL_SCRIPT
    assert '"$ENDPOINT/device-enrollments/$DEVICE_ENROLLMENT_ID/bootstrap/ack"' in INSTALL_SCRIPT
    assert 'curl_config_header "X-Enrollment-Claim" "$DEVICE_CLAIM_TOKEN"' in INSTALL_SCRIPT
    assert '--config -' in INSTALL_SCRIPT
    assert '--data-binary @-' in INSTALL_SCRIPT

    claim = INSTALL_SCRIPT.split('elif [[ -n "$ENROLLMENT_TICKET" ]]', 1)[1].split(
        'if [[ -z "$NODE_TOKEN" ]]', 1
    )[0]
    assert 'ENROLLMENT_TICKET=""' in claim
    assert 'OVERLAY_AUTH_KEY=' not in claim

    approval = INSTALL_SCRIPT.split('await_device_enrollment_approval() {', 1)[1].split(
        'cleanup_existing_install', 1
    )[0]
    assert 'enrollment_state="$(json_field "$status_response" state)"' in approval
    assert 'claimed|issued|bootstrap_issuing|bootstrap_issued) sleep 5; continue' in approval
    assert 'bootstrap_status" != "200"' in approval
    assert 'DEVICE_CLAIM_TOKEN=""' not in approval
    assert 'ack_state" == "delivery_acknowledged"' in approval
    reconciling_block = approval.split('delivery_reconciling)', 1)[1].split(';;', 1)[0]
    assert 'clear_enrollment_resume' not in reconciling_block
    assert 'approved|delivery_pending|delivery_acknowledged|connected)' in approval
    assert 'delivery_reconciling) sleep 5; continue' in approval

    after_bind = INSTALL_SCRIPT.split('\nbind_network_identity\n', 1)[1].split(
        'mkdir -p "$VPSAGG_ETC_DIR"', 1
    )[0]
    assert 'clear_enrollment_resume' not in after_bind
    finalization = INSTALL_SCRIPT.split('INSTALL_RESULT_REPORTED="true"', 1)[1].split(
        'trap - EXIT', 1
    )[0]
    assert 'clear_enrollment_resume' in finalization
    assert 'DEVICE_CLAIM_TOKEN=""' in finalization


def test_enrollment_claim_uses_explicit_approved_identity_without_platform_guessing():
    validation = INSTALL_SCRIPT.split(
        'if [[ -n "$ENROLLMENT_TICKET" || "$RESUME_ENROLLMENT" == "true" ]]', 1
    )[1].split('if [[ -n "$OVERLAY_LOGIN_SERVER"', 1)[0]
    assert 'Enrollment requires the exact approved --enrollment-name and --enrollment-device-type.' in validation
    assert 'NODE_NAME="$ENROLLMENT_EXPECTED_NAME"' in validation
    assert 'device_type not in {' in validation

    claim = INSTALL_SCRIPT.split('elif [[ -n "$ENROLLMENT_TICKET" ]]', 1)[1].split(
        'claim_status=""', 1
    )[0]
    assert 'VPSAGG_ENROLLMENT_EXPECTED_NAME="$ENROLLMENT_EXPECTED_NAME"' in claim
    assert 'VPSAGG_ENROLLMENT_EXPECTED_DEVICE_TYPE="$ENROLLMENT_EXPECTED_DEVICE_TYPE"' in claim
    assert '"name": os.environ["VPSAGG_ENROLLMENT_EXPECTED_NAME"]' in claim
    assert '"device_type": os.environ["VPSAGG_ENROLLMENT_EXPECTED_DEVICE_TYPE"]' in claim
    assert '"device_type": "nas" if' not in claim
    assert 'VPSAGG_PLATFORM=' not in claim


def test_enrollment_claim_payload_round_trips_explicit_identity(tmp_path):
    claim = INSTALL_SCRIPT.split('claim_payload="$(', 1)[1]
    python_code = claim.split("<<'PY'\n", 1)[1].split('\nPY\n)"', 1)[0]
    ticket = 'vpset.v1.' + ('t' * 43)
    harness = f"""set -euo pipefail
python3 - 3< <(printf '%s' "$VPSAGG_TEST_TICKET") <<'PY'
{python_code}
PY
"""
    result = subprocess.run(
        ['bash', '-c', harness],
        env={
            **os.environ,
            'VPSAGG_TEST_TICKET': ticket,
            'VPSAGG_ENROLLMENT_EXPECTED_NAME': 'Friendly Tokyo gateway',
            'VPSAGG_ENROLLMENT_EXPECTED_DEVICE_TYPE': 'router',
            'VPSAGG_DEVICE_FINGERPRINT': 'f' * 64,
            # The explicit approved type must win even on a Synology host.
            'VPSAGG_PLATFORM': 'synology',
        },
        text=True,
        capture_output=True,
        timeout=5,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload['ticket'] == ticket
    assert payload['name'] == 'Friendly Tokyo gateway'
    assert payload['device_type'] == 'router'
    assert payload['device_fingerprint'] == 'f' * 64


def test_enrollment_resume_contract_is_root_only_bounded_and_stage_scoped():
    assert INSTALL_SCRIPT.startswith('#!/usr/bin/env bash\nset +x\n')
    assert 'ENROLLMENT_RESUME_TTL_SECONDS="${VPSAGG_ENROLLMENT_RESUME_TTL_SECONDS:-1800}"' in INSTALL_SCRIPT
    assert '--resume-enrollment' in INSTALL_SCRIPT
    assert 'if [[ "$RESUME_ENROLLMENT" == "true" ]]; then' in INSTALL_SCRIPT
    assert 'chmod 0700 "$VPSAGG_ETC_DIR"' in INSTALL_SCRIPT
    assert 'chmod 0600 "$ENROLLMENT_RESUME_TMP_FILE"' in INSTALL_SCRIPT
    assert 'metadata.st_uid != os.geteuid()' in INSTALL_SCRIPT
    assert 'stat.S_IMODE(metadata.st_mode) & 0o077' in INSTALL_SCRIPT
    assert 'hmac.compare_digest(ticket_hash' in INSTALL_SCRIPT
    assert 'expires_at - created_at > 3600' in INSTALL_SCRIPT
    assert 'expires_at <= now and not terminal_stale_allowed' in INSTALL_SCRIPT
    assert 'payload.get("version") == 5' in INSTALL_SCRIPT
    assert 'payload.get("stage") in {"claimed", "overlay_joined"}' in INSTALL_SCRIPT
    assert 'result["resume_stale"] = expires_at <= now' in INSTALL_SCRIPT
    assert 'ALLOW_TERMINAL_STALE_RESUME="true"' in INSTALL_SCRIPT
    assert '"$ENROLLMENT_RESUME_STALE" != "true"' in INSTALL_SCRIPT
    assert 'stage not in {"claimed", "overlay_joined"}' in INSTALL_SCRIPT
    assert '"endpoint": os.environ["VPSAGG_RESUME_ENDPOINT"]' in INSTALL_SCRIPT
    assert 'API_CANDIDATES=("$ENDPOINT")' in INSTALL_SCRIPT
    assert 'stage not in {"claimed", "overlay_joined", "identity_bound"}' in INSTALL_SCRIPT
    assert 'Re-run with the same ticket within 30 minutes' in INSTALL_SCRIPT
    assert 'Protected enrollment recovery contains a revoked or mismatched node credential.' in INSTALL_SCRIPT
    resume_revalidation = INSTALL_SCRIPT.split(
        'if [[ "$ENROLLMENT_RESUMED" == "true" ]]; then', 1
    )[1].split('claim_managed_node_enrollment() {', 1)[0]
    assert '"$candidate/nodes/self"' in resume_revalidation
    assert '"$resumed_verified_id" == "$resumed_node_id"' in resume_revalidation

    resume_writer = INSTALL_SCRIPT.split('save_enrollment_resume() {', 1)[1].split(
        '\n}\n\nload_enrollment_resume()', 1
    )[0]
    assert '"node_token": node_token' in resume_writer
    assert '"claim_token": claim_token' in resume_writer
    assert '"network_enrollment_id": network_enrollment_id' in resume_writer
    assert '"binding_token": binding_token' in resume_writer
    assert 'stage == "overlay_joined"' in resume_writer
    assert 'auth_key' not in resume_writer


def test_expired_v5_claimed_checkpoint_loads_only_for_atomic_replacement(
    tmp_path: Path,
):
    json_start = INSTALL_SCRIPT.index('json_field() {')
    resume_end = INSTALL_SCRIPT.index(
        '\ntrap cleanup_enrollment_resume_temp EXIT',
        json_start,
    )
    resume_functions = INSTALL_SCRIPT[json_start:resume_end]
    etc_dir = tmp_path / 'etc'
    resume_file = etc_dir / '.device-enrollment-resume.json'
    node_token = 'node-token-stale-claimed-' + ('n' * 32)
    claim_token = 'vpsclaim.v1.' + ('c' * 43)
    harness = f"""set -euo pipefail
set +x
VPSAGG_ETC_DIR={str(etc_dir)!r}
ENROLLMENT_RESUME_FILE={str(resume_file)!r}
ENROLLMENT_RESUME_TMP_FILE=""
ENROLLMENT_RESUME_TTL_SECONDS=1800
ENROLLMENT_TICKET_HASH="$(printf 'managed-node:node-stale' | sha256sum | awk '{{print $1}}')"
ENROLLMENT_RESUMED="false"
ENROLLMENT_RESUME_STAGE="claimed"
ENROLLMENT_RESUME_STALE="false"
ALLOW_TERMINAL_STALE_RESUME="false"
DEVICE_ENROLLMENT_ID="denr-stale-claimed"
DEVICE_REQUESTED_GROUP="compute"
ACCEPT_SITE_ROUTES="false"
DEVICE_SITE_ID=""
OVERLAY_ADVERTISE_ROUTES=""
registered_node_id="node-stale"
ENDPOINT="https://mesh.example.test/api"
CONTROL_BASE="https://mesh.example.test"
API_CANDIDATES=("$ENDPOINT")
NODE_TOKEN={node_token!r}
DEVICE_CLAIM_TOKEN={claim_token!r}
OVERLAY_LOGIN_SERVER=""
OVERLAY_IP=""
SYNOLOGY_OVERLAY_EXPECTED_PEER_ID=""
LINUX_OVERLAY_EXPECTED_PEER_ID=""
NETWORK_ENROLLMENT_ID=""
NETWORK_BINDING_TOKEN=""
DETECTED_PLATFORM="linux"
LINUX_ISOLATED_OVERLAY="true"
VPSAGG_TMP_DIR={str(tmp_path)!r}
{resume_functions}
prepare_enrollment_resume_storage
save_enrollment_resume
python3 - "$ENROLLMENT_RESUME_FILE" <<'PY'
import json, os, sys, time
path = sys.argv[1]
with open(path, encoding='utf-8') as handle:
    payload = json.load(handle)
payload['created_at'] = int(time.time()) - 120
payload['expires_at'] = int(time.time()) - 60
with open(path, 'w', encoding='utf-8') as handle:
    json.dump(payload, handle, separators=(',', ':'))
os.chmod(path, 0o600)
PY
if load_enrollment_resume; then exit 81; fi
[[ -e "$ENROLLMENT_RESUME_FILE" ]]
ALLOW_TERMINAL_STALE_RESUME="true"
load_enrollment_resume
[[ "$ENROLLMENT_RESUME_STAGE" == "claimed" ]]
[[ "$ENROLLMENT_RESUME_STALE" == "true" ]]
[[ "$NODE_TOKEN" == {node_token!r} ]]
[[ "$DEVICE_CLAIM_TOKEN" == {claim_token!r} ]]
[[ -e "$ENROLLMENT_RESUME_FILE" ]]
"""
    result = subprocess.run(
        ['bash', '-x', '-c', harness],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    observable = result.stdout + result.stderr
    assert node_token not in observable
    assert claim_token not in observable


def test_terminal_v5_resume_is_replaced_atomically_only_after_new_claim(
    tmp_path: Path,
):
    json_start = INSTALL_SCRIPT.index('json_field() {')
    resume_end = INSTALL_SCRIPT.index(
        '\ntrap cleanup_enrollment_resume_temp EXIT',
        json_start,
    )
    resume_functions = INSTALL_SCRIPT[json_start:resume_end]
    claim_start = INSTALL_SCRIPT.index('claim_managed_node_enrollment() {')
    claim_end = INSTALL_SCRIPT.index(
        '\n}\n\nclaim_managed_node_enrollment',
        claim_start,
    ) + 3
    claim_function = INSTALL_SCRIPT[claim_start:claim_end]

    etc_dir = tmp_path / 'etc'
    resume_file = etc_dir / '.device-enrollment-resume.json'
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    captured_dir = tmp_path / 'captured'
    captured_dir.mkdir()
    curl = fake_bin / 'curl'
    curl.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
payload_path=""
previous=""
for argument in "$@"; do
  if [[ "$previous" == "--data-binary" && "$argument" == @* ]]; then
    payload_path="${argument#@}"
  fi
  previous="$argument"
done
[[ -n "$payload_path" && -f "$payload_path" ]]
count_file="$VPSAGG_TEST_CAPTURE_DIR/count"
count="$(cat "$count_file" 2>/dev/null || printf 0)"
count=$((count + 1))
printf '%s' "$count" >"$count_file"
cp "$payload_path" "$VPSAGG_TEST_CAPTURE_DIR/payload-$count.json"
printf '%s\n%s\n' '{"enrollment_id":"denr_replacement","claim_token":"vpsclaim.v1.replacement_claim_token_0123456789abcdef","state":"approved"}' 201
""",
        encoding='utf-8',
    )
    curl.chmod(0o755)
    mv = fake_bin / 'mv'
    mv.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
if [[ "${VPSAGG_TEST_FAIL_RESUME_RENAME:-false}" == "true" ]]; then
  exit 77
fi
exec /bin/mv "$@"
""",
        encoding='utf-8',
    )
    mv.chmod(0o755)

    old_node_token = 'node-token-current-' + ('n' * 32)
    old_claim_token = 'vpsclaim.v1.' + ('c' * 43)
    old_binding_token = 'terminal-binding-' + ('b' * 40)
    harness = f'''set -euo pipefail
set +x
ORIGINAL_PATH="$PATH"
VPSAGG_ETC_DIR={str(etc_dir)!r}
VPSAGG_TMP_DIR={str(tmp_path)!r}
ENROLLMENT_RESUME_FILE={str(resume_file)!r}
MANAGED_DEVICE_FINGERPRINT_FILE="$VPSAGG_ETC_DIR/.managed-device-fingerprint"
ENROLLMENT_RESUME_TMP_FILE=""
MANAGED_CLAIM_PAYLOAD_FILE=""
ENROLLMENT_RESUME_TTL_SECONDS=1800
ENROLLMENT_TICKET_HASH=""
ENROLLMENT_RESUMED="false"
ENROLLMENT_RESUME_STAGE="overlay_joined"
DEVICE_ENROLLMENT_ID="denr_terminal_old"
DEVICE_CLAIM_TOKEN={old_claim_token!r}
DEVICE_FINGERPRINT=""
DEVICE_REQUESTED_GROUP="storage"
ACCEPT_SITE_ROUTES="true"
DEVICE_SITE_ID=""
OVERLAY_ADVERTISE_ROUTES=""
NODE_TOKEN={old_node_token!r}
registered_node_id="node-terminal-resume"
ENDPOINT="https://control.example.test/api"
CONTROL_BASE="https://control.example.test"
API_CANDIDATES=("$ENDPOINT")
OVERLAY_LOGIN_SERVER="https://mesh.example.test"
OVERLAY_AUTH_KEY=""
OVERLAY_IP="100.64.0.90"
SYNOLOGY_OVERLAY_EXPECTED_PEER_ID=""
NETWORK_ENROLLMENT_ID="nenr_terminal_old"
NETWORK_BINDING_TOKEN={old_binding_token!r}
MANAGED_NODE_ENROLLMENT="false"
{resume_functions}
recover_connected_managed_enrollment() {{ return 1; }}
node_token_curl_config() {{ printf '%s\n' 'header = "X-Node-Token: redacted"'; }}
{claim_function}

ENROLLMENT_TICKET_HASH="$(managed_enrollment_resume_hash "$registered_node_id")"
prepare_enrollment_resume_storage
save_enrollment_resume
# Model the failed node returning after the ordinary 30-minute retry window.
# Only the managed terminal-exchange path may read this expired v5 proof.
python3 - "$ENROLLMENT_RESUME_FILE" <<'PY'
import json
import time
import sys

path = sys.argv[1]
payload = json.load(open(path, encoding="utf-8"))
payload["created_at"] = int(time.time()) - 7200
payload["expires_at"] = payload["created_at"] + 1800
with open(path, "w", encoding="utf-8") as handle:
    json.dump(payload, handle, separators=(",", ":"))
PY
chmod 0600 "$ENROLLMENT_RESUME_FILE"
old_digest="$(sha256sum "$ENROLLMENT_RESUME_FILE" | awk '{{print $1}}')"
if load_enrollment_resume; then
  exit 82
fi

PATH={str(fake_bin)!r}:$ORIGINAL_PATH
hash -r
export VPSAGG_TEST_CAPTURE_DIR={str(captured_dir)!r}
export VPSAGG_TEST_RESUME_FILE="$ENROLLMENT_RESUME_FILE"
export VPSAGG_TEST_FAIL_RESUME_RENAME=true
DEVICE_ENROLLMENT_ID=""
DEVICE_CLAIM_TOKEN=""
ENROLLMENT_RESUME_STAGE=""
NETWORK_ENROLLMENT_ID=""
NETWORK_BINDING_TOKEN=""
if claim_managed_node_enrollment; then
  exit 81
fi
[[ "$(sha256sum "$ENROLLMENT_RESUME_FILE" | awk '{{print $1}}')" == "$old_digest" ]]
[[ -z "$MANAGED_CLAIM_PAYLOAD_FILE" ]]

export VPSAGG_TEST_FAIL_RESUME_RENAME=false
DEVICE_ENROLLMENT_ID=""
DEVICE_CLAIM_TOKEN=""
ENROLLMENT_RESUME_STAGE=""
NETWORK_ENROLLMENT_ID=""
NETWORK_BINDING_TOKEN=""
claim_managed_node_enrollment
[[ -z "$MANAGED_CLAIM_PAYLOAD_FILE" ]]
python3 - "$ENROLLMENT_RESUME_FILE" "$VPSAGG_TEST_CAPTURE_DIR/payload-2.json" <<'PY'
import json
import sys

resume = json.load(open(sys.argv[1], encoding="utf-8"))
claim = json.load(open(sys.argv[2], encoding="utf-8"))
assert resume["version"] == 5
assert resume["stage"] == "claimed"
assert resume["enrollment_id"] == "denr_replacement"
assert resume["claim_token"].startswith("vpsclaim.v1.replacement_claim_token")
assert resume["network_enrollment_id"] == ""
assert resume["binding_token"] == ""
assert claim["terminal_resume_proof"] == {{
    "version": 5,
    "stage": "overlay_joined",
    "enrollment_id": "denr_terminal_old",
    "network_enrollment_id": "nenr_terminal_old",
    "binding_token": {old_binding_token!r},
}}
PY
'''
    result = subprocess.run(
        ['bash', '-c', harness],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    observable = result.stdout + result.stderr
    for secret in (old_node_token, old_claim_token, old_binding_token):
        assert secret not in observable


def test_managed_fingerprint_is_stable_private_and_rejects_symlink(tmp_path: Path):
    function = INSTALL_SCRIPT.split('managed_device_fingerprint() {', 1)[1].split(
        '\n}\n\nclear_enrollment_resume()', 1
    )[0]
    fingerprint = tmp_path / '.managed-device-fingerprint'
    harness = f"""set -euo pipefail
MANAGED_DEVICE_FINGERPRINT_FILE={str(fingerprint)!r}
managed_device_fingerprint() {{
{function}
}}
first="$(managed_device_fingerprint)"
second="$(managed_device_fingerprint)"
[[ "$first" == "$second" && "$first" =~ ^[0-9a-f]{{64}}$ ]]
[[ "$(stat -c '%a' "$MANAGED_DEVICE_FINGERPRINT_FILE")" == 600 ]]
"""
    created = subprocess.run(
        ['bash', '-c', harness],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert created.returncode == 0, created.stderr

    fingerprint.unlink()
    target = tmp_path / 'target'
    target.write_text('0' * 64, encoding='utf-8')
    target.chmod(0o600)
    fingerprint.symlink_to(target)
    rejected = subprocess.run(
        ['bash', '-c', harness],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert rejected.returncode != 0


def test_tailscale_failure_resumes_same_claim_and_success_clears_resume_without_secret_logs(
    tmp_path,
):
    json_start = INSTALL_SCRIPT.index('json_field() {')
    resume_end = INSTALL_SCRIPT.index('\ntrap cleanup_enrollment_resume_temp EXIT', json_start)
    resume_functions = INSTALL_SCRIPT[json_start:resume_end]
    cleanup_start = INSTALL_SCRIPT.index('cleanup_installer_secrets() {')
    cleanup_end = INSTALL_SCRIPT.index(
        '\n}\n\nreport_install_failure_on_exit()', cleanup_start
    ) + 3
    cleanup_function = INSTALL_SCRIPT[cleanup_start:cleanup_end]
    helper_start = INSTALL_SCRIPT.index('tailscale_without_proxy() {')
    helper_end = INSTALL_SCRIPT.index('\n\njoin_private_network_synology() {', helper_start)
    preflight_helpers = INSTALL_SCRIPT[helper_start:helper_end]
    join_start = INSTALL_SCRIPT.index('join_private_network() {')
    join_end = INSTALL_SCRIPT.index('\n}\n\njoin_private_network', join_start) + 3
    join_function = INSTALL_SCRIPT[join_start:join_end]

    secret_dir = tmp_path / 'inputs'
    secret_dir.mkdir(mode=0o700)
    secrets = {
        'ticket': 'ticket-resume-' + ('t' * 40),
        'node': 'node-token-resume-' + ('n' * 32),
        'claim': 'vpsclaim.v1.' + ('c' * 43),
        'pak': 'tskey-auth-resume-' + ('p' * 32),
        'binding': 'binding-resume-' + ('b' * 32),
    }
    input_paths = {}
    for name, value in secrets.items():
        path = secret_dir / name
        path.write_text(value, encoding='utf-8')
        path.chmod(0o600)
        input_paths[name] = path

    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    attempt_marker = tmp_path / 'tailscale-first-attempt'
    committed_marker = tmp_path / 'tailscale-committed-attempt'
    argv_capture = tmp_path / 'tailscale.argv'
    env_capture = tmp_path / 'tailscale.env'
    auth_path_capture = tmp_path / 'tailscale.auth-path'
    fake_tailscale = fake_bin / 'tailscale'
    fake_tailscale.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == "up" && "${2:-}" == "--help" ]]; then
  echo 'node authorization key; if it begins with "file:", then it is a path'
  exit 0
fi
if [[ "${1:-}" == "up" ]]; then
  printf '%s\n' "$@" >>"$VPSAGG_TEST_ARGV_CAPTURE"
  env >>"$VPSAGG_TEST_ENV_CAPTURE"
  auth_path=""
  for argument in "$@"; do
    case "$argument" in
      --auth-key=file:*) auth_path="${argument#--auth-key=file:}" ;;
      --auth-key=*) exit 90 ;;
    esac
  done
  [[ -n "$auth_path" && -f "$auth_path" ]]
  printf '%s\n' "$auth_path" >>"$VPSAGG_TEST_AUTH_PATH_CAPTURE"
  cmp -s "$auth_path" "$VPSAGG_TEST_PAK_INPUT"
  if [[ ! -e "$VPSAGG_TEST_ATTEMPT_MARKER" ]]; then
    : >"$VPSAGG_TEST_ATTEMPT_MARKER"
    exit 42
  fi
  : >"$VPSAGG_TEST_COMMITTED_MARKER"
  exit 0
fi
if [[ "${1:-}" == "status" && "${2:-}" == "--json" ]]; then
  if [[ -e "$VPSAGG_TEST_COMMITTED_MARKER" ]]; then
    printf '%s\n' '{"BackendState":"Running","Self":{"ID":"101","TailscaleIPs":["100.64.0.10"]}}'
    exit 0
  fi
  printf '%s\n' '{"BackendState":"NeedsLogin"}'
  exit 1
fi
if [[ "${1:-}" == "debug" && "${2:-}" == "prefs" ]]; then
  if [[ -e "$VPSAGG_TEST_COMMITTED_MARKER" ]]; then
    printf '%s\n' '{"ControlURL":"https://mesh.example.test","LoggedOut":false,"ShieldsUp":true}'
  else
    printf '%s\n' '{"ControlURL":"https://controlplane.tailscale.com","LoggedOut":true,"ShieldsUp":true}'
  fi
  exit 0
fi
if [[ "${1:-}" == "set" && "${2:-}" == "--shields-up=true" ]]; then
  exit 0
fi
exit 1
""",
        encoding='utf-8',
    )
    fake_tailscale.chmod(0o755)
    isolated_socket = tmp_path / 'isolated-resume.sock'
    _bind_unix_socket(isolated_socket)

    etc_dir = tmp_path / 'etc'
    resume_file = etc_dir / '.device-enrollment-resume.json'
    environment = os.environ.copy()
    environment.update(
        {
            'PATH': f"{fake_bin}:{environment['PATH']}",
            'VPSAGG_TEST_TICKET_INPUT': str(input_paths['ticket']),
            'VPSAGG_TEST_NODE_INPUT': str(input_paths['node']),
            'VPSAGG_TEST_CLAIM_INPUT': str(input_paths['claim']),
            'VPSAGG_TEST_PAK_INPUT': str(input_paths['pak']),
            'VPSAGG_TEST_BINDING_INPUT': str(input_paths['binding']),
            'VPSAGG_TEST_ATTEMPT_MARKER': str(attempt_marker),
            'VPSAGG_TEST_COMMITTED_MARKER': str(committed_marker),
            'VPSAGG_TEST_ARGV_CAPTURE': str(argv_capture),
            'VPSAGG_TEST_ENV_CAPTURE': str(env_capture),
            'VPSAGG_TEST_AUTH_PATH_CAPTURE': str(auth_path_capture),
        }
    )

    common = f"""
set -euo pipefail
set +x
VPSAGG_ETC_DIR={str(etc_dir)!r}
ENROLLMENT_RESUME_FILE={str(resume_file)!r}
ENROLLMENT_RESUME_TMP_FILE=""
ENROLLMENT_RESUME_TTL_SECONDS=1800
ENROLLMENT_TICKET_HASH=""
ENROLLMENT_RESUMED="false"
ENROLLMENT_RESUME_STAGE=""
DEVICE_ENROLLMENT_ID="denr-resume-test"
DEVICE_REQUESTED_GROUP="compute"
ACCEPT_SITE_ROUTES="true"
DEVICE_SITE_ID=""
OVERLAY_ADVERTISE_ROUTES=""
registered_node_id="node-resume-test"
ENDPOINT="https://mesh.example.test/api"
OVERLAY_AUTH_KEY_FILE=""
OVERLAY_LOGIN_SERVER="https://mesh.example.test"
OVERLAY_HOSTNAME="node-resume-test"
OVERLAY_IP=""
ACCEPT_DNS="true"
INSTALL_FAILURE_MESSAGE=""
ENROLLMENT_TICKET=""
AUTO_DISCOVERY_KEY=""
NETWORK_BINDING_TOKEN=""
NETWORK_ENROLLMENT_ID=""
VPSAGG_TMP_DIR={str(tmp_path)!r}
DETECTED_PLATFORM=linux
LINUX_ISOLATED_OVERLAY=false
    LINUX_OVERLAY_EXPECTED_PEER_ID=""
    LINUX_OVERLAY_MARKER={str(tmp_path / 'missing-linux-overlay-marker')!r}
    LINUX_OVERLAY_SOCKET={str(isolated_socket)!r}
{resume_functions}
{cleanup_function}
{preflight_helpers}
tailscale_without_proxy() {{ tailscale "$@"; }}
{join_function}
ensure_overlay_client() {{ :; }}
    linux_overlay_has_managed_marker() {{ return 1; }}
    linux_overlay_select_existing() {{ return 1; }}
    setup_linux_isolated_overlay() {{ LINUX_ISOLATED_OVERLAY=true; }}
    linux_overlay_services_are_authoritative() {{ return 0; }}
    verify_linux_isolated_overlay_egress() {{ return 0; }}
    tailscale_without_proxy() {{ tailscale "$@"; }}
systemctl() {{ :; }}
"""
    first_harness = common + """
ENROLLMENT_TICKET_HASH="$(enrollment_ticket_hash <"$VPSAGG_TEST_TICKET_INPUT")"
NODE_TOKEN="$(<"$VPSAGG_TEST_NODE_INPUT")"
DEVICE_CLAIM_TOKEN="$(<"$VPSAGG_TEST_CLAIM_INPUT")"
ENROLLMENT_RESUME_STAGE="claimed"
prepare_enrollment_resume_storage
save_enrollment_resume
OVERLAY_AUTH_KEY="$(<"$VPSAGG_TEST_PAK_INPUT")"
trap cleanup_installer_secrets EXIT
join_private_network
"""
    first = subprocess.run(
        ['bash', '-x', '-c', first_harness],
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert first.returncode == 42
    assert resume_file.is_file()
    assert resume_file.stat().st_mode & 0o777 == 0o600
    assert etc_dir.stat().st_mode & 0o777 == 0o700
    assert json.loads(resume_file.read_text(encoding='utf-8'))['accept_site_routes'] is True

    # Claimed v4 checkpoints remain readable and are upgraded on the next
    # successful save. Legacy overlay_joined checkpoints remain fail-closed
    # because they never contained the one-time binding proof.
    legacy = json.loads(resume_file.read_text(encoding='utf-8'))
    legacy['version'] = 4
    legacy.pop('network_enrollment_id')
    legacy.pop('binding_token')
    resume_file.write_text(json.dumps(legacy, separators=(',', ':')), encoding='utf-8')
    resume_file.chmod(0o600)

    for auth_path in auth_path_capture.read_text(encoding='utf-8').splitlines():
        assert not Path(auth_path).exists()

    second_harness = common + """
ENROLLMENT_TICKET_HASH="$(enrollment_ticket_hash <"$VPSAGG_TEST_TICKET_INPUT")"
NODE_TOKEN=""
DEVICE_CLAIM_TOKEN=""
load_enrollment_resume
[[ "$NODE_TOKEN" == "$(<"$VPSAGG_TEST_NODE_INPUT")" ]]
[[ "$DEVICE_CLAIM_TOKEN" == "$(<"$VPSAGG_TEST_CLAIM_INPUT")" ]]
[[ "$ACCEPT_SITE_ROUTES" == "true" ]]
OVERLAY_AUTH_KEY="$(<"$VPSAGG_TEST_PAK_INPUT")"
NETWORK_ENROLLMENT_ID="enroll-test"
NETWORK_BINDING_TOKEN="$(<"$VPSAGG_TEST_BINDING_INPUT")"
trap cleanup_installer_secrets EXIT
join_private_network
exit 43
"""
    second = subprocess.run(
        ['bash', '-x', '-c', second_harness],
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert second.returncode == 43, second.stderr
    assert resume_file.exists()
    resumed = json.loads(resume_file.read_text(encoding='utf-8'))
    assert resumed['version'] == 5
    assert resumed['stage'] == 'overlay_joined'
    assert resumed['network_enrollment_id'] == 'enroll-test'
    assert resumed['binding_token'] == input_paths['binding'].read_text(encoding='utf-8')
    assert '--accept-routes=true' in argv_capture.read_text(encoding='utf-8')

    mismatch_harness = common + """
ENROLLMENT_TICKET_HASH="$(printf 'wrong-ticket' | enrollment_ticket_hash)"
NODE_TOKEN=""
DEVICE_CLAIM_TOKEN=""
if load_enrollment_resume; then
  exit 88
fi
[[ -e "$ENROLLMENT_RESUME_FILE" ]]
"""
    mismatch = subprocess.run(
        ['bash', '-c', mismatch_harness],
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert mismatch.returncode == 0, mismatch.stderr
    assert resume_file.exists()

    third_harness = common + """
mkdir -p "$(dirname "$LINUX_OVERLAY_MARKER")"
: >"$LINUX_OVERLAY_MARKER"
ENROLLMENT_TICKET_HASH=""
NODE_TOKEN=""
DEVICE_CLAIM_TOKEN=""
load_enrollment_resume
LINUX_OVERLAY_EXPECTED_PEER_ID=101
linux_overlay_select_existing() { LINUX_ISOLATED_OVERLAY=true; return 0; }
linux_overlay_start_managed_services() { return 0; }
[[ "$ENROLLMENT_RESUME_STAGE" == "overlay_joined" ]]
[[ "$ENDPOINT" == "https://mesh.example.test/api" ]]
[[ "$NETWORK_ENROLLMENT_ID" == "enroll-test" ]]
[[ "$NETWORK_BINDING_TOKEN" == "$(<"$VPSAGG_TEST_BINDING_INPUT")" ]]
OVERLAY_AUTH_KEY="$(<"$VPSAGG_TEST_PAK_INPUT")"
trap cleanup_installer_secrets EXIT
join_private_network
ENROLLMENT_RESUME_STAGE="identity_bound"
NETWORK_BINDING_TOKEN=""
save_enrollment_resume
python3 - "$ENROLLMENT_RESUME_FILE" <<'PY'
import json
import sys
with open(sys.argv[1], encoding='utf-8') as handle:
    payload = json.load(handle)
assert payload['stage'] == 'identity_bound'
assert payload['network_enrollment_id'] == ''
assert payload['binding_token'] == ''
PY
# The real installer clears only after local files, scheduler, and reporting succeed.
clear_enrollment_resume
DEVICE_CLAIM_TOKEN=""
[[ ! -e "$ENROLLMENT_RESUME_FILE" ]]
"""
    third = subprocess.run(
        ['bash', '-x', '-c', third_harness],
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert third.returncode == 0, third.stderr
    assert not resume_file.exists()
    assert argv_capture.read_text(encoding='utf-8').splitlines().count('up') == 2

    observable = (
        first.stdout
        + first.stderr
        + second.stdout
        + second.stderr
        + third.stdout
        + third.stderr
        + argv_capture.read_text(encoding='utf-8')
        + env_capture.read_text(encoding='utf-8')
    )
    for secret in secrets.values():
        assert secret not in observable


def test_installer_rejects_ambiguous_enrollment_credentials():
    validation = INSTALL_SCRIPT.split('credential_modes=0', 1)[1].split(
        'if [[ -n "$OVERLAY_LOGIN_SERVER"', 1
    )[0]
    assert 'credential_modes" -ne 1' in validation
    assert 'Choose exactly one node-token, enrollment-ticket, auto-discovery, or resume credential source.' in validation


def test_rendered_installer_keeps_credentials_out_of_process_arguments():
    assert '--auth-key="$OVERLAY_AUTH_KEY"' not in INSTALL_SCRIPT
    assert '-H "X-Node-Token: $NODE_TOKEN"' not in INSTALL_SCRIPT
    assert 'headers+=(-H "X-Node-Token: $NODE_TOKEN")' not in INSTALL_SCRIPT
    assert '-H "X-API-Key: $AUTO_DISCOVERY_KEY"' not in INSTALL_SCRIPT
    assert 'VPSAGG_TICKET="$ENROLLMENT_TICKET"' not in INSTALL_SCRIPT
    assert '--auto-discovery-stdin' in INSTALL_SCRIPT
    assert '--auto-discovery-file PATH' in INSTALL_SCRIPT
    assert '--auto-discovery) AUTO_DISCOVERY_KEY="${2:-}"' not in INSTALL_SCRIPT
    env_file = INSTALL_SCRIPT.split('cat >"$ENV_FILE" <<EOF', 1)[1].split('EOF', 1)[0]
    assert 'AUTO_DISCOVERY_KEY' not in env_file
    assert '--config <(node_token_curl_config)' in INSTALL_SCRIPT
    heartbeat = INSTALL_SCRIPT.split('cat >"$HEARTBEAT_BIN" <<\'EOF\'', 1)[1]
    assert '--config <(curl_auth_config)' in heartbeat


def test_standalone_agent_installer_rejects_argv_credentials():
    assert '--token-stdin' in AGENT_INSTALL_SCRIPT
    assert '--token-file PATH' in AGENT_INSTALL_SCRIPT
    assert '--enrollment-key-stdin' in AGENT_INSTALL_SCRIPT
    assert '--enrollment-key-file PATH' in AGENT_INSTALL_SCRIPT
    assert '--token) NODE_TOKEN="${2:-}"' not in AGENT_INSTALL_SCRIPT
    assert '--enrollment-key) ENROLLMENT_KEY="${2:-}"' not in AGENT_INSTALL_SCRIPT
    assert 'VPSAGG_INSTALL_NODE_TOKEN="$NODE_TOKEN"' not in AGENT_INSTALL_SCRIPT
    assert 'VPSAGG_INSTALL_ENROLLMENT_KEY="$ENROLLMENT_KEY"' not in AGENT_INSTALL_SCRIPT
    assert "os.fdopen(3).read()" in AGENT_INSTALL_SCRIPT
    assert "os.fdopen(4).read()" in AGENT_INSTALL_SCRIPT


def test_linux_systemd_install_contains_verified_data_plane_and_group_modes():
    assert '"$ENDPOINT/agent/bundle.tar.gz"' in INSTALL_SCRIPT
    assert '"$ENDPOINT/agent/bundle.sha256"' in INSTALL_SCRIPT
    assert 'data-plane bundle checksum mismatch' in INSTALL_SCRIPT
    assert 'data-plane bundle contains an unsafe member' in INSTALL_SCRIPT
    assert 'content-addressed data-plane bundle' in INSTALL_SCRIPT
    assert 'not an independent signature or rollback protection' in INSTALL_SCRIPT
    assert 'signed-release data-plane bundle' not in INSTALL_SCRIPT
    assert 'expected_files = {' in INSTALL_SCRIPT
    assert '"app/agent/tailscale_localapi.py"' in INSTALL_SCRIPT
    assert '"prepare_transfer_fixture.py"' in INSTALL_SCRIPT
    assert 'DATA_PLANE_SERVICE_NAME="vpsaggregation-data-plane.service"' in INSTALL_SCRIPT
    assert 'EnvironmentFile=$DATA_PLANE_ENV_FILE' in INSTALL_SCRIPT
    assert 'systemctl enable --now "$DATA_PLANE_SERVICE_NAME"' in INSTALL_SCRIPT
    assert 'systemctl restart "$DATA_PLANE_SERVICE_NAME"' in INSTALL_SCRIPT
    assert 'service_was_active="true"' in INSTALL_SCRIPT
    assert '--property=ActiveEnterTimestampMonotonic --value' in INSTALL_SCRIPT
    assert '--property=MainPID --value' in INSTALL_SCRIPT
    assert '"$DATA_PLANE_STATE_ROOT/consumer-control-status.json"' in INSTALL_SCRIPT
    assert '"$DATA_PLANE_STATE_ROOT/data-plane-control-status.json"' in INSTALL_SCRIPT
    assert 'systemctl is-active --quiet "$DATA_PLANE_SERVICE_NAME"' in INSTALL_SCRIPT
    assert 'DEVICE_REQUESTED_GROUP" == "compute"' in INSTALL_SCRIPT
    assert 'DEVICE_REQUESTED_GROUP" == "storage"' in INSTALL_SCRIPT
    assert 'data_plane_modes="provider,consumer"' in INSTALL_SCRIPT
    assert 'DATA_PLANE_USER="vpsaggregation-data"' in INSTALL_SCRIPT
    assert 'useradd --system' in INSTALL_SCRIPT
    assert 'User=$DATA_PLANE_USER' in INSTALL_SCRIPT
    assert 'Group=$DATA_PLANE_GROUP' in INSTALL_SCRIPT
    assert "tailscale_without_proxy status --json >\"$tailscale_status_file\"" in INSTALL_SCRIPT
    assert 'VPSAGG_EXPECTED_SELF_PEER_ID' in INSTALL_SCRIPT
    assert 'VPSAGG_DP_EXPECTED_SELF_PEER_ID="$expected_self_peer_id"' in INSTALL_SCRIPT
    assert 'VPSAGG_DP_TAILSCALE_COMMAND="$data_plane_tailscale_command"' in INSTALL_SCRIPT
    assert '"VPSAGG_TAILSCALE_COMMAND": os.environ["VPSAGG_DP_TAILSCALE_COMMAND"]' in INSTALL_SCRIPT
    assert 'VPSAGG_DP_RELEASE_SHA256="$expected_digest"' in INSTALL_SCRIPT
    assert '"VPSAGG_RELEASE_SHA256": os.environ["VPSAGG_DP_RELEASE_SHA256"]' in INSTALL_SCRIPT
    assert 'runuser -u "$DATA_PLANE_USER" -- env' in INSTALL_SCRIPT
    assert 'TailscaleLocalAPI(os.environ["VPSAGG_TAILSCALE_SOCKET"], timeout=3).status(' in INSTALL_SCRIPT
    assert "tailscaled_unit_dependencies=$'Requires=tailscaled.service\\nAfter=tailscaled.service'" not in INSTALL_SCRIPT
    assert 'Linux providers must use the protected isolated Tailscale identity.' in INSTALL_SCRIPT
    assert 'ReadOnlyPaths=$DATA_PLANE_PROVIDER_ROOT' in INSTALL_SCRIPT
    assert 'ReadWritePaths=$DATA_PLANE_STATE_ROOT $DATA_PLANE_DOWNLOAD_ROOT' in INSTALL_SCRIPT
    assert 'consumer-control-status.json' in INSTALL_SCRIPT
    assert 'control-plane heartbeat ACK' in INSTALL_SCRIPT
    cleanup = INSTALL_SCRIPT.index(
        '"$DATA_PLANE_STATE_ROOT/data-plane-control-status.json"'
    )
    start = INSTALL_SCRIPT.index(
        'if [[ "$service_was_active" == "true" ]]',
        cleanup,
    )
    assert cleanup < INSTALL_SCRIPT.index('control_check_started="$(date +%s)"', cleanup)
    assert cleanup < start
    # The data-plane service receives the token through a protected file; it is
    # never interpolated into ExecStart or a curl argument.
    service = INSTALL_SCRIPT.split('cat >"$service_tmp" <<EOF', 1)[1].split(
        'EOF\n  install -m 0644 "$service_tmp"', 1
    )[0]
    assert 'VPSAGG_NODE_TOKEN' not in service
    assert 'ExecStart=$python_bin' in service
    assert 'User=root' not in service
    assert '$tailscaled_unit_dependencies' in service
    assert 'RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6' in service
    assert 'Provider listener is alive; this local health check is not encrypted peer-transfer evidence.' in INSTALL_SCRIPT
    assert 'rollback_data_plane_release() {' in INSTALL_SCRIPT
    assert 'DATA_PLANE_ROLLBACK_ARMED="true"' in INSTALL_SCRIPT
    assert 'DATA_PLANE_ROLLBACK_ARMED="false"' in INSTALL_SCRIPT
    assert 'Never leave the unverified release as `current`.' in INSTALL_SCRIPT
    assert 'systemctl restart "$DATA_PLANE_SERVICE_NAME" >/dev/null 2>&1 || \\' in INSTALL_SCRIPT
    assert 'CRITICAL: data-plane rollback did not restore' in INSTALL_SCRIPT
    static_validation = INSTALL_SCRIPT.index(
        'runuser -u "$DATA_PLANE_USER" -- env'
    )
    activation = INSTALL_SCRIPT.index(
        'mv -Tf -- "$current_link_tmp" "$DATA_PLANE_INSTALL_DIR/current"'
    )
    assert static_validation < activation
    armed = INSTALL_SCRIPT.rindex('DATA_PLANE_ROLLBACK_ARMED="true"', 0, activation)
    daemon_reload = INSTALL_SCRIPT.index('systemctl daemon-reload', activation)
    assert static_validation < armed < activation < daemon_reload
    for status_identity_field in (
        'consumer.get("release_sha256") == expected_release',
        'consumer.get("process_id") == expected_pid',
        'consumer.get("process_started_at_unix", 0)',
        'heartbeat.get("release_sha256") == expected_release',
        'heartbeat.get("process_id") == expected_pid',
        'heartbeat.get("process_started_at_unix", 0)',
        'heartbeat.get("sequence", 0)',
    ):
        assert status_identity_field in INSTALL_SCRIPT


def test_linux_isolated_data_plane_shares_the_managed_namespace_and_localapi():
    data_plane = INSTALL_SCRIPT.split('install_data_plane() {', 1)[1].split(
        '\n}\n\nif use_systemd', 1
    )[0]
    for required in (
        'tailscaled_unit_dependencies="Requires=$LINUX_OVERLAY_UNIT_NAME"',
        '"After=$LINUX_OVERLAY_UNIT_NAME"',
        'data_plane_namespace_directive="NetworkNamespacePath=/run/netns/$LINUX_OVERLAY_NETNS"',
        'data_plane_tailscale_socket="$LINUX_OVERLAY_SOCKET"',
        'data_plane_require_localapi="true"',
        'VPSAGG_DP_TAILSCALE_SOCKET="$data_plane_tailscale_socket"',
        'VPSAGG_DP_REQUIRE_LOCALAPI_IDENTITY="$data_plane_require_localapi"',
        '"VPSAGG_TAILSCALE_SOCKET": os.environ["VPSAGG_DP_TAILSCALE_SOCKET"]',
        '"VPSAGG_REQUIRE_LOCALAPI_IDENTITY": os.environ[',
        'VPSAGG_TAILSCALE_SOCKET="$data_plane_tailscale_socket"',
        '$tailscaled_unit_dependencies',
        '$data_plane_namespace_directive',
    ):
        assert required in data_plane
    assert data_plane.index(
        'data_plane_require_localapi="true"'
    ) < data_plane.index('cat >"$service_tmp" <<EOF')
    assert 'tailscale_without_proxy status --json >"$tailscale_status_file"' in data_plane
    assert 'ip netns exec "$LINUX_OVERLAY_NETNS" curl' in data_plane

    join = INSTALL_SCRIPT.split('join_private_network() {', 1)[1].split(
        '\n}\n\njoin_private_network', 1
    )[0]
    assert 'effective_accept_dns="false"' in join
    assert 'netfilter_args+=("--netfilter-mode=on")' in join
    assert '--accept-dns="$effective_accept_dns"' in join

    node_env = INSTALL_SCRIPT.split('cat >"$ENV_FILE" <<EOF', 1)[1].split(
        '\nEOF', 1
    )[0]
    assert 'OVERLAY_SOCKET=$(shell_escape "$(overlay_socket_path)")' in node_env
    assert 'OVERLAY_NETNS=' in node_env


def test_installer_derives_canonical_provider_peer_id_from_local_tailscale_status(
    tmp_path: Path,
):
    marker = 'python3 - "$tailscale_status_file" "$OVERLAY_IP" <<\'PY\'\n'
    parser = INSTALL_SCRIPT.split(marker, 1)[1].split('\nPY\n', 1)[0]
    status_file = tmp_path / "tailscale-status.json"
    valid = {
        "BackendState": "Running",
        "Self": {
            "ID": "101",
            "TailscaleIPs": ["100.96.0.4", "fd7a:115c:a1e0::4"],
        },
    }
    status_file.write_text(json.dumps(valid), encoding="utf-8")
    result = subprocess.run(
        ["python3", "-", str(status_file), "100.96.0.4"],
        input=parser,
        text=True,
        capture_output=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "101"

    for self_id, address in (
        ("nodekey:not-authoritative", "100.96.0.4"),
        ("0101", "100.96.0.4"),
        ("101", "100.96.0.5"),
    ):
        invalid = json.loads(json.dumps(valid))
        invalid["Self"]["ID"] = self_id
        status_file.write_text(json.dumps(invalid), encoding="utf-8")
        result = subprocess.run(
            ["python3", "-", str(status_file), address],
            input=parser,
            text=True,
            capture_output=True,
            timeout=5,
        )
        assert result.returncode != 0


def test_installer_status_readback_requires_current_release_pid_and_start_time(
    tmp_path: Path,
):
    marker = '"$control_check_started" "$expected_digest" "$current_main_pid" "$DETECTED_PLATFORM" <<\'PY\'\n'
    verifier = INSTALL_SCRIPT.split(marker, 1)[1].split('\nPY\n', 1)[0]
    verifier = verifier.replace("time.monotonic() + 20", "time.monotonic() + 0.05")
    verifier = verifier.replace("time.sleep(0.25)", "time.sleep(0.001)")
    status_path = tmp_path / "consumer-control-status.json"
    heartbeat_path = tmp_path / "data-plane-control-status.json"
    valid = {
        "success": True,
        "checked_at_unix": 101,
        "process_started_at_unix": 100,
        "release_sha256": "a" * 64,
        "process_id": 123,
    }
    valid_heartbeat = {**valid, "sequence": 1}

    def verify(
        payload: dict,
        heartbeat: dict | None = None,
    ) -> subprocess.CompletedProcess[str]:
        status_path.write_text(json.dumps(payload), encoding="utf-8")
        heartbeat_path.write_text(
            json.dumps(valid_heartbeat if heartbeat is None else heartbeat),
            encoding="utf-8",
        )
        return subprocess.run(
            [
                "python3",
                "-",
                str(status_path),
                str(heartbeat_path),
                "100",
                "a" * 64,
                "123",
                "linux",
            ],
            input=verifier,
            text=True,
            capture_output=True,
            timeout=2,
        )

    assert verify(valid).returncode == 0
    for replacement in (
        {"release_sha256": "b" * 64},
        {"process_id": 124},
        {"process_started_at_unix": 99},
        {"checked_at_unix": 99},
    ):
        assert verify({**valid, **replacement}).returncode != 0
    for replacement in (
        {"release_sha256": "b" * 64},
        {"process_id": 124},
        {"process_started_at_unix": 99},
        {"checked_at_unix": 99},
        {"sequence": 0},
        {"success": False},
    ):
        assert verify(valid, {**valid_heartbeat, **replacement}).returncode != 0


def test_data_plane_rollback_restores_previous_release_files_and_service(
    tmp_path: Path,
):
    function = INSTALL_SCRIPT.split('rollback_data_plane_release() {', 1)[1].split(
        '\n}\n\ncurl_config_header()', 1
    )[0]
    install_dir = tmp_path / "install"
    releases = install_dir / "releases"
    releases.mkdir(parents=True)
    old_release = releases / "old"
    new_release = releases / "new"
    old_release.mkdir()
    new_release.mkdir()
    (old_release / "vpsagg_data_plane.py").write_text("old", encoding="utf-8")
    (new_release / "vpsagg_data_plane.py").write_text("new", encoding="utf-8")
    (install_dir / "current").symlink_to("releases/new")
    etc = tmp_path / "etc"
    systemd = tmp_path / "systemd"
    bin_dir = tmp_path / "bin"
    etc.mkdir()
    systemd.mkdir()
    bin_dir.mkdir()
    env_file = etc / "data-plane.env"
    service_file = systemd / "data-plane.service"
    env_file.write_text("new-env", encoding="utf-8")
    service_file.write_text("new-unit", encoding="utf-8")
    env_backup = tmp_path / "old.env"
    service_backup = tmp_path / "old.service"
    env_backup.write_text("old-env", encoding="utf-8")
    service_backup.write_text("old-unit", encoding="utf-8")
    systemctl_log = tmp_path / "systemctl.log"
    systemctl = bin_dir / "systemctl"
    systemctl.write_text(
        '#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >>"$SYSTEMCTL_LOG"\n'
        'case "$1" in\n'
        '  is-active) exit 0 ;;\n'
        '  show) printf \'123\\n\' ;;\n'
        'esac\n',
        encoding="utf-8",
    )
    systemctl.chmod(0o755)
    harness = f'''set -euo pipefail
DATA_PLANE_INSTALL_DIR={str(install_dir)!r}
DATA_PLANE_ENV_FILE={str(env_file)!r}
DATA_PLANE_SERVICE_FILE={str(service_file)!r}
DATA_PLANE_SERVICE_NAME=vpsaggregation-data-plane.service
DATA_PLANE_ROLLBACK_ARMED=true
DATA_PLANE_ROLLBACK_HAD_RELEASE=true
DATA_PLANE_ROLLBACK_PREVIOUS_TARGET=releases/old
DATA_PLANE_ROLLBACK_HAD_ENV=true
DATA_PLANE_ROLLBACK_ENV_BACKUP={str(env_backup)!r}
DATA_PLANE_ROLLBACK_HAD_SERVICE=true
DATA_PLANE_ROLLBACK_SERVICE_BACKUP={str(service_backup)!r}
DATA_PLANE_ROLLBACK_SERVICE_WAS_ACTIVE=true
DATA_PLANE_ROLLBACK_SERVICE_WAS_ENABLED=true
DATA_PLANE_ROLLBACK_FAILED_RELEASE={str(new_release)!r}
rollback_data_plane_release() {{{function}
}}
rollback_data_plane_release
'''
    result = subprocess.run(
        ["bash", "-c", harness],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "SYSTEMCTL_LOG": str(systemctl_log),
        },
        text=True,
        capture_output=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert (install_dir / "current").readlink() == Path("releases/old")
    assert env_file.read_text(encoding="utf-8") == "old-env"
    assert service_file.read_text(encoding="utf-8") == "old-unit"
    assert not new_release.exists()
    calls = systemctl_log.read_text(encoding="utf-8")
    assert "daemon-reload" in calls
    assert "restart vpsaggregation-data-plane.service" in calls


def test_data_plane_rollback_failure_is_reported_and_keeps_failed_release(
    tmp_path: Path,
):
    function = INSTALL_SCRIPT.split('rollback_data_plane_release() {', 1)[1].split(
        '\n}\n\ncurl_config_header()', 1
    )[0]
    install_dir = tmp_path / "install"
    old_release = install_dir / "releases" / "old"
    new_release = install_dir / "releases" / "new"
    old_release.mkdir(parents=True)
    new_release.mkdir()
    (old_release / "vpsagg_data_plane.py").write_text("old", encoding="utf-8")
    (new_release / "vpsagg_data_plane.py").write_text("new", encoding="utf-8")
    (install_dir / "current").symlink_to("releases/new")
    etc = tmp_path / "etc"
    systemd = tmp_path / "systemd"
    bin_dir = tmp_path / "bin"
    etc.mkdir()
    systemd.mkdir()
    bin_dir.mkdir()
    env_file = etc / "data-plane.env"
    service_file = systemd / "data-plane.service"
    env_file.write_text("new-env", encoding="utf-8")
    service_file.write_text("new-unit", encoding="utf-8")
    env_backup = tmp_path / "old.env"
    service_backup = tmp_path / "old.service"
    env_backup.write_text("old-env", encoding="utf-8")
    service_backup.write_text("old-unit", encoding="utf-8")
    systemctl = bin_dir / "systemctl"
    systemctl.write_text(
        '#!/usr/bin/env bash\n'
        'if [[ "$1" == restart ]]; then exit 1; fi\n'
        'if [[ "$1" == is-active ]]; then exit 1; fi\n'
        'if [[ "$1" == show ]]; then printf \'0\\n\'; fi\n',
        encoding="utf-8",
    )
    systemctl.chmod(0o755)
    harness = f'''set -euo pipefail
DATA_PLANE_INSTALL_DIR={str(install_dir)!r}
DATA_PLANE_ENV_FILE={str(env_file)!r}
DATA_PLANE_SERVICE_FILE={str(service_file)!r}
DATA_PLANE_SERVICE_NAME=vpsaggregation-data-plane.service
DATA_PLANE_ROLLBACK_ARMED=true
DATA_PLANE_ROLLBACK_HAD_RELEASE=true
DATA_PLANE_ROLLBACK_PREVIOUS_TARGET=releases/old
DATA_PLANE_ROLLBACK_HAD_ENV=true
DATA_PLANE_ROLLBACK_ENV_BACKUP={str(env_backup)!r}
DATA_PLANE_ROLLBACK_HAD_SERVICE=true
DATA_PLANE_ROLLBACK_SERVICE_BACKUP={str(service_backup)!r}
DATA_PLANE_ROLLBACK_SERVICE_WAS_ACTIVE=true
DATA_PLANE_ROLLBACK_SERVICE_WAS_ENABLED=true
DATA_PLANE_ROLLBACK_FAILED_RELEASE={str(new_release)!r}
rollback_data_plane_release() {{{function}
}}
rollback_data_plane_release
'''
    result = subprocess.run(
        ["bash", "-c", harness],
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        text=True,
        capture_output=True,
        timeout=5,
    )
    assert result.returncode != 0
    assert "CRITICAL: data-plane rollback did not restore" in result.stderr
    assert new_release.exists()


def test_synology_first_install_rollback_stops_new_supervisor_before_removal(
    tmp_path: Path,
):
    function = INSTALL_SCRIPT.split('rollback_data_plane_release() {', 1)[1].split(
        '\n}\n\ncurl_config_header()', 1
    )[0]
    install_dir = tmp_path / "install"
    new_release = install_dir / "releases" / "new"
    new_release.mkdir(parents=True)
    (new_release / "vpsagg_data_plane.py").write_text("new", encoding="utf-8")
    (install_dir / "current").symlink_to("releases/new")
    env_file = tmp_path / "data-plane.env"
    env_file.write_text("unverified", encoding="utf-8")
    rc_file = tmp_path / "vpsaggregation-data-plane.sh"
    stop_marker = tmp_path / "stopped"
    pid_file = tmp_path / "supervisor.pid"
    pid_file.write_text("2147483647", encoding="utf-8")
    rc_file.write_text(
        f'''#!/usr/bin/env bash
set -euo pipefail
if [[ "${{1:-}}" == stop ]]; then
  [[ "$(readlink {str(install_dir / 'current')!r})" == releases/new ]]
  printf stopped >{str(stop_marker)!r}
  rm -f {str(pid_file)!r}
  exit 0
fi
exit 1
''',
        encoding="utf-8",
    )
    rc_file.chmod(0o700)
    harness = f'''set -euo pipefail
DATA_PLANE_INSTALL_DIR={str(install_dir)!r}
DATA_PLANE_ENV_FILE={str(env_file)!r}
DATA_PLANE_SERVICE_FILE={str(tmp_path / 'unused.service')!r}
DATA_PLANE_SERVICE_NAME=vpsaggregation-data-plane.service
DATA_PLANE_SYNOLOGY_RC_FILE={str(rc_file)!r}
DATA_PLANE_SYNOLOGY_PID_FILE={str(pid_file)!r}
DATA_PLANE_ROLLBACK_ARMED=true
DATA_PLANE_ROLLBACK_HAD_RELEASE=false
DATA_PLANE_ROLLBACK_PREVIOUS_TARGET=""
DATA_PLANE_ROLLBACK_HAD_ENV=false
DATA_PLANE_ROLLBACK_ENV_BACKUP=""
DATA_PLANE_ROLLBACK_HAD_SERVICE=false
DATA_PLANE_ROLLBACK_SERVICE_BACKUP=""
DATA_PLANE_ROLLBACK_SERVICE_WAS_ACTIVE=false
DATA_PLANE_ROLLBACK_SERVICE_WAS_ENABLED=false
DATA_PLANE_ROLLBACK_FAILED_RELEASE={str(new_release)!r}
DATA_PLANE_ROLLBACK_PLATFORM=synology
DATA_PLANE_ROLLBACK_HAD_SYNOLOGY_RC=false
DATA_PLANE_ROLLBACK_SYNOLOGY_RC_BACKUP=""
rollback_data_plane_release() {{{function}
}}
rollback_data_plane_release
'''
    result = subprocess.run(
        ["bash", "-c", harness],
        text=True,
        capture_output=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert stop_marker.read_text(encoding="utf-8") == "stopped"
    assert not rc_file.exists()
    assert not (install_dir / "current").exists()
    assert not new_release.exists()


def test_requested_group_survives_enrollment_resume_state():
    resume_writer = INSTALL_SCRIPT.split('save_enrollment_resume() {', 1)[1].split(
        '\n}\n\nload_enrollment_resume()', 1
    )[0]
    resume_loader = INSTALL_SCRIPT.split('load_enrollment_resume() {', 1)[1].split(
        '\n}\n\ntrap cleanup_enrollment_resume_temp EXIT', 1
    )[0]
    assert 'requested_group' in resume_writer
    assert 'requested_group' in resume_loader
    assert 'stage in {"overlay_joined", "identity_bound"} and not requested_group' in resume_loader
    assert '"accept_site_routes": accept_site_routes == "true"' in resume_writer
    assert 'payload["accept_site_routes"] = False' in resume_loader
    assert 'ACCEPT_SITE_ROUTES="$(json_boolean "$resume_json" accept_site_routes)"' in resume_loader


def test_site_gateway_routes_are_approved_intent_and_pending_only():
    approval = INSTALL_SCRIPT.split('await_device_enrollment_approval() {', 1)[1].split(
        '\n}\n\nif [[ "$ENROLLMENT_RESUME_STAGE"', 1
    )[0]
    assert 'enrollment_site_id="$(json_field "$status_response" site_id)"' in approval
    assert 'enrollment_routes="$(json_private_cidr_list "$status_response" advertise_routes)"' in approval
    assert 'enrollment_accept_site_routes="$(json_boolean "$status_response" accept_site_routes)"' in approval
    assert 'bootstrap_accept_site_routes="$(json_boolean "$bootstrap_response" accept_site_routes)"' in approval
    assert 'bootstrap_accept_site_routes" != "$ACCEPT_SITE_ROUTES"' in approval
    assert 'bootstrap_site_id" != "$DEVICE_SITE_ID"' in approval
    assert 'bootstrap_routes" != "$OVERLAY_ADVERTISE_ROUTES"' in approval

    join = INSTALL_SCRIPT.split('join_private_network() {', 1)[1].split(
        '\n}\n\njoin_private_network', 1
    )[0]
    assert '--advertise-routes=$OVERLAY_ADVERTISE_ROUTES' in join
    assert '--accept-routes="$ACCEPT_SITE_ROUTES"' in join
    assert '--accept-routes=true' not in join
    assert '--exit-node' not in join

    registration = INSTALL_SCRIPT.split('advertise_site_routes() {', 1)[1].split(
        '\n}\n\nadvertise_site_routes', 1
    )[0]
    assert '-X POST "$ENDPOINT/network/routes"' in registration
    assert '/state' not in registration
    assert '"is_exit_route": False' in registration
    assert 'value.get("state") not in {"pending", "approved"}' in registration
    assert 'Control-plane route read-back did not match' in registration

    parser = INSTALL_SCRIPT.split('json_private_cidr_list() {', 1)[1].split(
        '\n}\n\nenrollment_ticket_hash()', 1
    )[0]
    for required_network in (
        '10.0.0.0/8',
        '172.16.0.0/12',
        '192.168.0.0/16',
        'fc00::/7',
    ):
        assert required_network in parser
    assert '100.64.0.0/10' in parser
    assert 'fd7a:115c:a1e0::/48' in parser
    assert 'network.overlaps(item) for item in networks' in parser


def test_tailscale_receives_only_a_protected_auth_key_file(tmp_path):
    helper_start = INSTALL_SCRIPT.index('tailscale_without_proxy() {')
    helper_end = INSTALL_SCRIPT.index('\n\njoin_private_network_synology() {', helper_start)
    preflight_helpers = INSTALL_SCRIPT[helper_start:helper_end]
    start = INSTALL_SCRIPT.index("join_private_network() {")
    end = INSTALL_SCRIPT.index("\n}\n\njoin_private_network", start) + 3
    join_function = INSTALL_SCRIPT[start:end]

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    argv_capture = tmp_path / "tailscale.argv"
    auth_path_capture = tmp_path / "tailscale.auth-path"
    mode_capture = tmp_path / "tailscale.auth-mode"
    observed_capture = tmp_path / "tailscale.auth-observed"
    fake_tailscale = fake_bin / "tailscale"
    fake_tailscale.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == "up" && "${2:-}" == "--help" ]]; then
  echo 'node authorization key; if it begins with "file:", then it is a path'
  exit 0
fi
if [[ "${1:-}" == "up" ]]; then
  printf '%s\n' "$@" >"$VPSAGG_TEST_ARGV_CAPTURE"
  auth_path=""
  for argument in "$@"; do
    case "$argument" in
      --auth-key=file:*) auth_path="${argument#--auth-key=file:}" ;;
      --auth-key=*) exit 90 ;;
    esac
  done
  [[ -n "$auth_path" && -f "$auth_path" ]]
  printf '%s' "$auth_path" >"$VPSAGG_TEST_AUTH_PATH_CAPTURE"
  stat -c '%a' "$auth_path" >"$VPSAGG_TEST_MODE_CAPTURE"
  actual_hash="$(sha256sum "$auth_path" | awk '{print $1}')"
  [[ "$actual_hash" == "$VPSAGG_TEST_PAK_SHA256" ]]
  : >"$VPSAGG_TEST_OBSERVED_CAPTURE"
  exit 0
fi
if [[ "${1:-}" == "status" && "${2:-}" == "--json" ]]; then
  if [[ -e "$VPSAGG_TEST_OBSERVED_CAPTURE" ]]; then
    printf '%s\n' '{"BackendState":"Running","Self":{"ID":"101","TailscaleIPs":["100.64.0.10"]}}'
    exit 0
  fi
  printf '%s\n' '{"BackendState":"NeedsLogin"}'
  exit 1
fi
if [[ "${1:-}" == "debug" && "${2:-}" == "prefs" ]]; then
  if [[ -e "$VPSAGG_TEST_OBSERVED_CAPTURE" ]]; then
    printf '%s\n' '{"ControlURL":"https://headscale.example.test","LoggedOut":false,"ShieldsUp":true}'
  else
    printf '%s\n' '{"ControlURL":"https://controlplane.tailscale.com","LoggedOut":true,"ShieldsUp":true}'
  fi
  exit 0
fi
exit 1
""",
        encoding="utf-8",
    )
    fake_tailscale.chmod(0o755)
    isolated_socket = tmp_path / 'isolated-auth.sock'
    _bind_unix_socket(isolated_socket)

    pak = "test-only-headscale-auth-key-value"
    environment = os.environ.copy()
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "VPSAGG_TEST_PAK": pak,
            "VPSAGG_TEST_PAK_SHA256": hashlib.sha256(pak.encode()).hexdigest(),
            "VPSAGG_TEST_ARGV_CAPTURE": str(argv_capture),
            "VPSAGG_TEST_AUTH_PATH_CAPTURE": str(auth_path_capture),
            "VPSAGG_TEST_MODE_CAPTURE": str(mode_capture),
            "VPSAGG_TEST_OBSERVED_CAPTURE": str(observed_capture),
        }
    )
    harness = f"""set -euo pipefail
OVERLAY_AUTH_KEY="$VPSAGG_TEST_PAK"
unset VPSAGG_TEST_PAK
OVERLAY_AUTH_KEY_FILE=""
OVERLAY_LOGIN_SERVER="https://headscale.example.test"
OVERLAY_HOSTNAME="test-node"
OVERLAY_IP=""
DEVICE_ENROLLMENT_ID=""
DEVICE_REQUESTED_GROUP="compute"
ACCEPT_SITE_ROUTES="false"
DEVICE_SITE_ID=""
OVERLAY_ADVERTISE_ROUTES=""
ENROLLMENT_RESUME_STAGE=""
DETECTED_PLATFORM=linux
LINUX_ISOLATED_OVERLAY=false
LINUX_OVERLAY_EXPECTED_PEER_ID=""
LINUX_OVERLAY_MARKER={str(tmp_path / 'missing-linux-overlay-marker')!r}
LINUX_OVERLAY_SOCKET={str(isolated_socket)!r}
OVERLAY_ENROLLMENT_SHIELD_ARMED=false
NETWORK_ENROLLMENT_ID=""
ENDPOINT="https://headscale.example.test/api"
ACCEPT_DNS="true"
INSTALL_FAILURE_MESSAGE=""
VPSAGG_TMP_DIR={str(tmp_path)!r}
registered_node_id="test-node"
ensure_overlay_client() {{ :; }}
systemctl() {{ :; }}
    linux_overlay_has_managed_marker() {{ return 1; }}
    linux_overlay_select_existing() {{ return 1; }}
    setup_linux_isolated_overlay() {{ LINUX_ISOLATED_OVERLAY=true; }}
    linux_overlay_services_are_authoritative() {{ return 0; }}
    verify_linux_isolated_overlay_egress() {{ return 0; }}
    tailscale_without_proxy() {{ tailscale "$@"; }}
{preflight_helpers}
tailscale_without_proxy() {{ tailscale "$@"; }}
{join_function}
join_private_network
[[ -z "$OVERLAY_AUTH_KEY" && -z "$OVERLAY_AUTH_KEY_FILE" ]]
"""
    result = subprocess.run(
        ["bash", "-c", harness],
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"The file-based Tailscale enrollment harness failed: {result.stderr}"
        )
    if pak in argv_capture.read_text(encoding="utf-8"):
        raise AssertionError("Tailscale received the auth key in process arguments")
    assert mode_capture.read_text(encoding="utf-8").strip() == "600"
    assert observed_capture.exists()
    auth_path = Path(auth_path_capture.read_text(encoding="utf-8"))
    assert not auth_path.exists()


def test_rejected_argv_credentials_are_not_echoed():
    marker = "test-only-credential-marker"
    rendered = subprocess.run(
        ["bash", "-s", "--", f"--token={marker}"],
        input=INSTALL_SCRIPT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    standalone = subprocess.run(
        ["bash", str(AGENT_INSTALL_PATH), f"--token={marker}"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert rendered.returncode == 2
    assert standalone.returncode == 2
    if marker in rendered.stdout + rendered.stderr + standalone.stdout + standalone.stderr:
        raise AssertionError("A rejected argv credential was echoed")

    discovery = subprocess.run(
        ["bash", "-s", "--", f"--auto-discovery={marker}"],
        input=INSTALL_SCRIPT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert discovery.returncode == 2
    if marker in discovery.stdout + discovery.stderr:
        raise AssertionError("A rejected auto-discovery credential was echoed")


def test_abandoned_recovery_distinguishes_cleanup_from_state_check():
    function = 'reclaim_linux_overlay_abandoned_setup() {' + INSTALL_SCRIPT.split(
        'reclaim_linux_overlay_abandoned_setup() {', 1
    )[1].split('\n}\n\nteardown_linux_isolated_overlay()', 1)[0] + '\n}'
    for failure, expected in [
        ('paths', 'abandoned owned paths cleanup'),
        ('files', 'abandoned service files cleanup'),
        ('reload', 'abandoned daemon reload'),
        ('verify', 'abandoned service removal verification'),
    ]:
        harness = '''set -eu
linux_overlay_abandoned_setup_is_reclaimable() { return 0; }
remove_linux_overlay_owned_paths() { [[ "$FAILURE" != paths ]]; }
rm() { [[ "$FAILURE" != files ]]; }
systemctl() {
  if [[ "$1" == daemon-reload ]]; then [[ "$FAILURE" != reload ]];
  elif [[ "$FAILURE" == verify ]]; then echo loaded;
  else echo not-found; fi
}
LINUX_OVERLAY_UNIT_FILE=unused
LINUX_OVERLAY_NETNS_UNIT_FILE=unused
LINUX_OVERLAY_PORT_SOCKET_FILE=unused
LINUX_OVERLAY_PORT_SERVICE_FILE=unused
LINUX_OVERLAY_HELPER=unused
LINUX_OVERLAY_INTEGRITY_FILE=unused
LINUX_OVERLAY_PORT_SOCKET_NAME=unused
LINUX_OVERLAY_PORT_SERVICE_NAME=unused
LINUX_OVERLAY_NETNS_UNIT_NAME=unused
LINUX_OVERLAY_UNIT_NAME=unused
'''
        result = subprocess.run(['bash', '-c', harness + '\nFAILURE=' + failure + '\n' + function + '\nif reclaim_linux_overlay_abandoned_setup; then exit 99; fi\nprintf "%s" "$INSTALL_FAILURE_MESSAGE"'], capture_output=True, text=True, timeout=5)
        assert result.returncode == 0, result.stderr
        assert result.stdout == 'Linux isolated Overlay setup failed: ' + expected
