import os
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess

import pytest

from app.api.routes.install import INSTALL_SCRIPT


@pytest.mark.parametrize('case', ['valid', 'wrong_id', 'wrong_origin', 'public_file', 'symlink', 'duplicate', 'missing', 'shell_text'])
def test_reconfigure_reads_only_matching_protected_local_identity(tmp_path: Path, case):
    if os.geteuid() != 0:
        pytest.skip('valid installer configuration must be root-owned')
    config = tmp_path / 'node.env'
    marker = tmp_path / 'must-not-execute'
    content = "NODE_ID=node-test\nNODE_TOKEN=test-private-credential\nCONTROL_PLANE_URL=https://control.example/api\n"
    if case == 'duplicate':
        content += 'NODE_ID=another-node\n'
    if case == 'shell_text':
        content += f'UNRELATED=$(touch {marker})\n'
    config.write_text(content)
    config.chmod(0o644 if case == 'public_file' else 0o600)
    if case == 'symlink':
        target = tmp_path / 'actual.env'
        config.rename(target)
        config.symlink_to(target)
    if case == 'missing':
        config.unlink()
    function = 'load_existing_node_configuration() {' + INSTALL_SCRIPT.split('load_existing_node_configuration() {', 1)[1].split('\n}\n', 1)[0] + '\n}'
    script = f'''set -euo pipefail
ENV_FILE={str(config)!r}
ENDPOINT={'https://other.example/api' if case == 'wrong_origin' else 'https://control.example/api'!r}
NODE_ID={'other-node' if case == 'wrong_id' else 'node-test'!r}
{function}
load_existing_node_configuration
[[ "$NODE_ID" == node-test && "$NODE_TOKEN" == test-private-credential ]]
'''
    result = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=10)
    assert (result.returncode == 0) == (case in {'valid', 'shell_text'})
    assert 'test-private-credential' not in result.stdout + result.stderr
    assert not marker.exists()


@pytest.mark.parametrize('case', ['live', 'expired', 'wrong_node', 'wrong_ticket', 'bootstrap', 'revoked', 'missing_field', 'http_error'])
def test_stale_checkpoint_requires_authoritative_live_prebootstrap_claim(tmp_path: Path, case):
    value = {
        'enrollment_id': 'denr-original', 'node_id': 'node-original',
        'claim_method': 'managed_node', 'state': 'approved',
        'expires_at': (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        **dict.fromkeys(('provider', 'provider_node_id', 'network_enrollment_id', 'identity_id', 'bootstrap_issued_at', 'connected_at', 'revoked_at', 'error_code')),
    }
    if case == 'expired':
        value['expires_at'] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    if case == 'wrong_node':
        value['node_id'] = 'different-node'
    if case == 'wrong_ticket':
        value['enrollment_id'] = 'different-ticket'
    if case == 'bootstrap':
        value['bootstrap_issued_at'] = datetime.now(timezone.utc).isoformat()
    if case == 'revoked':
        value['state'] = 'expired'
    if case == 'missing_field':
        del value['identity_id']
    response = tmp_path / 'response.json'
    response.write_text(json.dumps(value))
    marker = tmp_path / 'checkpoint-saved'
    function = 'refresh_live_managed_checkpoint() {' + INSTALL_SCRIPT.split('refresh_live_managed_checkpoint() {', 1)[1].split('\n}\n', 1)[0] + '\n}'
    script = f'''set -euo pipefail
ENROLLMENT_RESUME_STAGE=claimed
ENROLLMENT_RESUME_STALE=true
VPSAGG_TMP_DIR={str(tmp_path)!r}
DEVICE_ENROLLMENT_ID=denr-original
registered_node_id=node-original
ENDPOINT=https://control.example/api
enrollment_claim_curl_config() {{ :; }}
curl() {{
  while [[ "$#" -gt 0 ]]; do
    if [[ "$1" == -o ]]; then cp {str(response)!r} "$2"; shift; fi
    shift
  done
  printf {'403' if case == 'http_error' else '200'}
}}
save_enrollment_resume() {{ touch {str(marker)!r}; }}
{function}
refresh_live_managed_checkpoint
[[ "$ENROLLMENT_RESUME_STALE" == false ]]
'''
    result = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=10)
    assert (result.returncode == 0) == (case == 'live'), result.stderr
    assert marker.exists() == (case == 'live')
    assert not list(tmp_path.glob('live-claim.*'))
