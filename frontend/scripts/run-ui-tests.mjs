import { execFile } from 'node:child_process'
import { mkdir, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'
import { preview } from 'vite'

const frontendDir = fileURLToPath(new URL('..', import.meta.url))
const outputDir = path.resolve(process.env.VPSAGG_UI_OUTPUT || path.join(frontendDir, 'test-results/browser'))
const run = promisify(execFile)
const scripts = [
  'test-node-install-security.mjs',
  'test-login-session.mjs',
  'test-account-collaboration.mjs',
  'test-access-enrollment.mjs',
  'test-network-domain-approval.mjs',
  'test-network-routes-approval.mjs',
  'test-node-approval-chain.mjs',
]

await mkdir(outputDir, { recursive: true })
// The API fixtures live in each browser script.  Disable the deployment Vite
// config so a missed fixture can never be proxied into a running control plane.
const server = await preview({
  configFile: false,
  root: frontendDir,
  preview: { host: '127.0.0.1', port: 0, strictPort: true },
})
const address = server.httpServer.address()
assertAddress(address)
const baseURL = `http://127.0.0.1:${address.port}`
const results = []

try {
  for (const script of scripts) {
    const startedAt = Date.now()
    let status = 'passed'
    let output = ''
    try {
      const result = await run(process.execPath, [path.join(frontendDir, 'scripts', script)], {
        cwd: frontendDir,
        env: { ...process.env, VPSAGG_UI_BASE_URL: baseURL, VPSAGG_UI_OUTPUT: outputDir },
        timeout: 120_000,
        maxBuffer: 4 * 1024 * 1024,
      })
      output = result.stdout + result.stderr
    } catch (error) {
      status = 'failed'
      output = `${error.stdout || ''}${error.stderr || ''}\n${error.message}\n`
      process.exitCode = 1
    }
    await writeFile(path.join(outputDir, `${script}.log`), output)
    results.push({ script, status, duration_ms: Date.now() - startedAt })
    console.log(`${status.toUpperCase()} ${script}`)
    if (status === 'failed') console.error(output)
  }
} finally {
  await writeFile(path.join(outputDir, 'results.json'), JSON.stringify({
    kind: 'fixture-backed-browser-contracts',
    results,
  }, null, 2) + '\n')
  await new Promise((resolve, reject) => server.httpServer.close((error) => error ? reject(error) : resolve()))
}

function assertAddress(address) {
  if (!address || typeof address === 'string') throw new Error('UI preview did not bind a TCP port')
}
