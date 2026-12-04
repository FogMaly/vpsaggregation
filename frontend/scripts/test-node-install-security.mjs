import {
  enrollmentTicketInstallCommand,
  existingNodeInstallCommand,
  existingNodeManualCommand,
  reconfigureNodeInstallCommand,
  reconfigureNodeManualCommand,
  nodeMaintenanceCommand,
} from '../src/utils/nodeInstall.js'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, writeFileSync, readdirSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'

const origin = 'https://console.example.test'
const secrets = {
  node: 'test-node-credential-value',
  ticket: 'test-one-time-ticket-value',
  pak: 'test-headscale-pak-value',
  binding: 'test-binding-token-value',
}
const options = {
  nodeId: 'node-test',
  overlayLoginServer: 'https://headscale.example.test',
  overlayAuthKey: secrets.pak,
  networkEnrollmentId: 'enrollment-test',
  networkBindingToken: secrets.binding,
}
const enrollmentOptions = {
  expectedName: 'Tokyo API server $(touch /tmp/must-not-run)',
  expectedDeviceType: 'linux',
}

const commands = [
  existingNodeInstallCommand(origin, secrets.node, options),
  existingNodeManualCommand(origin, secrets.node, options),
  enrollmentTicketInstallCommand(origin, enrollmentOptions),
  reconfigureNodeInstallCommand(origin, 'node-existing'),
]

for (const command of commands) {
  for (const secret of Object.values(secrets)) {
    if (command.includes(secret)) throw new Error('An install command exposed a credential')
  }
}

if (!commands[0].includes('--token-stdin')) throw new Error('Node token prompt is missing')
if (!commands[0].includes('--overlay-auth-key-stdin')) throw new Error('PAK prompt is missing')
if (!commands[0].includes('--network-binding-token-stdin')) throw new Error('Binding-token prompt is missing')
if (!commands[2].includes('--enrollment-ticket-stdin')) throw new Error('Ticket prompt is missing')
if (!commands[2].includes('--enrollment-name')) throw new Error('Expected enrollment name is missing')
if (!commands[2].includes('--enrollment-device-type linux')) throw new Error('Expected enrollment type is missing')
if (!commands[2].includes("'Tokyo API server $(touch /tmp/must-not-run)'")) {
  throw new Error('Expected enrollment name was not shell quoted')
}

console.log('Install command credential checks passed')

if (!commands[3].includes('--reconfigure --node-id node-existing')) throw new Error('Reconnect identity binding is missing')
if (reconfigureNodeInstallCommand(origin, 'node;touch /tmp/unsafe') !== '') throw new Error('Unsafe node ID was accepted')

// Execute the generated shell, with an inert installer and controlled download.
// Neither real credentials nor host services are involved.
const directory = mkdtempSync(path.join(tmpdir(), 'vpsagg-command-test-'))
try {
  const payload = path.join(directory, 'payload')
  writeFileSync(payload, '#!/bin/bash\nprintf "installer-argument:%s\\n" "$@"\n')
  const reconnect = reconfigureNodeInstallCommand(`${origin}/panel/`, 'node-existing')
  const variants = [...commands, reconnect,
    reconfigureNodeManualCommand(origin, 'node-existing'),
    nodeMaintenanceCommand(origin, '--status')]
  let cases = 0
  for (const command of variants) {
    for (const uid of ['0', '1000']) {
      for (const downloadFails of [false, true]) {
        const harness = `
curl() { cp "$VPSAGG_TEST_PAYLOAD" "$4"; ${downloadFails ? 'return 22' : 'return 0'}; }
id() { printf '%s\\n' '${uid}'; }
sudo() { printf 'sudo-invoked\\n' >&2; "$@"; }
${command}
`
        const result = spawnSync('/bin/bash', ['-c', harness], {
          cwd: directory, encoding: 'utf8',
          env: { ...process.env, TMPDIR: directory, VPSAGG_TEST_PAYLOAD: payload },
        })
        if (downloadFails) {
          assert.equal(result.status, 22)
          assert.equal(result.stdout, '')
          assert.equal(result.stderr, '')
        } else {
          assert.equal(result.status, 0, result.stderr)
          assert.match(result.stdout, /installer-argument:/)
          assert.equal(result.stderr.includes('sudo-invoked'), uid !== '0')
          if (command.includes('--reconfigure')) {
            assert.match(result.stdout, /installer-argument:--node-id\ninstaller-argument:node-existing/)
            assert.ok(!result.stdout.includes('--token-stdin'))
          }
          if (command === reconnect) assert.match(result.stdout, /https:\/\/console.example.test\/panel\/api/)
        }
        assert.deepEqual(readdirSync(directory).filter(name => name.startsWith('tmp.')), [])
        cases++
      }
    }
  }
  console.log(`Generated shell execution checks passed (${cases})`)
} finally {
  rmSync(directory, { recursive: true, force: true })
}
