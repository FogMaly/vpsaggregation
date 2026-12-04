import assert from 'node:assert/strict'
import { createHmac, randomUUID } from 'node:crypto'
import { writeFile } from 'node:fs/promises'
import path from 'node:path'
import { chromium } from 'playwright'

const baseURL = process.env.VPSAGG_UI_BASE_URL
const outputDir = process.env.VPSAGG_UI_OUTPUT
if (process.env.VPSAGG_BROWSER_E2E !== '1' || !baseURL?.startsWith('https://127.0.0.1:')) {
  throw new Error('Live browser tests require the disposable local runner')
}
const password = `browser-test-${randomUUID()}`
const browser = await chromium.launch({ headless: true })
const checks = []
const context = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 1440, height: 1000 } })
const page = await context.newPage()
let status = 'failed'

async function request(url, method = 'GET', data) {
  return page.evaluate(async ({ url, method, data }) => {
    const response = await fetch(url, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-VPSAgg-Session-Mode': 'cookie' },
      body: data === undefined ? undefined : JSON.stringify(data),
    })
    return { status: response.status, body: response.status === 204 ? null : await response.json() }
  }, { url, method, data })
}

async function logout() {
  await page.getByRole('button', { name: '退出登录', exact: true }).first().click()
  await page.getByRole('alertdialog').getByRole('button', { name: '退出登录', exact: true }).click()
  await page.waitForURL((url) => url.pathname === '/login')
  assert.equal((await request('/api/auth/session')).status, 401)
}

function totp(secret) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'
  const bits = [...secret].map((letter) => alphabet.indexOf(letter).toString(2).padStart(5, '0')).join('')
  const bytes = Buffer.from(bits.match(/.{8}/g).map((byte) => Number.parseInt(byte, 2)))
  const counter = Buffer.alloc(8)
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30_000)))
  const digest = createHmac('sha1', bytes).update(counter).digest()
  return String((digest.readUInt32BE(digest[19] & 15) & 0x7fffffff) % 1_000_000).padStart(6, '0')
}

try {
  await page.goto(`${baseURL}/login?redirect=/resource-pools`)
  await page.getByRole('heading', { name: '初始化管理账号', exact: true }).waitFor()
  assert.equal((await request('/api/resource-pools/')).status, 401)
  await page.getByLabel('管理员用户名').fill('browser-owner')
  await page.getByLabel('管理员密码').fill(password)
  await page.getByLabel('确认密码').fill(password)
  await page.getByLabel('一次性引导密钥').fill(process.env.CP_API_API_KEYS)
  await page.getByRole('button', { name: '完成初始化并进入', exact: true }).click()
  await page.waitForURL((url) => url.pathname === '/capabilities')
  const session = await request('/api/auth/session')
  assert.equal(session.status, 200)
  assert.equal(session.body.is_owner, true)
  assert.equal(await page.evaluate(() => sessionStorage.getItem('__vpsagg_admin_session_token')), null)
  const cookies = await context.cookies()
  assert.equal(cookies.filter((cookie) => cookie.name.startsWith('__Host-vpsagg')).length, 2)
  assert.ok(cookies.every((cookie) => cookie.secure && cookie.httpOnly))
  checks.push('owner_initialization_and_secure_cookie_session')

  await logout()
  await page.goto(`${baseURL}/login?redirect=/resource-pools`)
  await page.getByRole('heading', { name: '登录控制台', exact: true }).waitFor()
  await page.getByLabel('管理员用户名').fill('browser-owner')
  await page.getByLabel('管理员密码').fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.waitForURL((url) => url.pathname === '/capabilities')
  checks.push('password_login_after_logout')

  await page.getByRole('button', { name: '新建资源池', exact: true }).click()
  await page.getByLabel('名称', { exact: true }).fill('Browser persistent pool')
  const poolForm = page.locator('form').filter({ has: page.getByLabel('名称', { exact: true }) })
  await poolForm.locator('select').selectOption('storage')
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await page.getByText('Browser persistent pool', { exact: true }).first().waitFor()
  await page.reload()
  await page.getByText('Browser persistent pool', { exact: true }).first().waitFor()
  const pools = await request('/api/resource-pools/')
  assert.equal(pools.status, 200)
  assert.equal(pools.body.length, 1)
  assert.equal(pools.body[0].pool_type, 'storage')
  checks.push('resource_pool_browser_create_and_persistent_read')

  const storage = {
    name: 'Browser read-only storage', kind: 'http', endpoint_url: 'https://storage.invalid',
    bucket: null, base_path: null, region: null, node_id: null, enabled: false, verify_tls: true,
    egress_allow_cidrs: [], egress_allow_hostnames: [], metadata: {}, credentials: null,
  }
  assert.equal((await request('/api/storage/connectors/', 'POST', storage)).status, 403)
  const enrollment = await request('/api/auth/mfa/totp/enroll', 'POST', { current_password: password })
  assert.equal(enrollment.status, 200)
  const confirmed = await request('/api/auth/mfa/totp/confirm', 'POST', { code: totp(enrollment.body.manual_entry_key) })
  assert.equal(confirmed.status, 200)
  assert.equal((await request('/api/auth/step-up', 'POST', { password })).status, 200)
  const { credentials, ...publicStorage } = storage
  const approval = await request('/api/iam/approvals', 'POST', {
    action: 'storage_connector.create', resource_type: 'storage_connector', resource_id: storage.name,
    payload: { ...publicStorage, auth_material_action: 'clear' },
    reason: 'Isolated live browser storage gate', idempotency_key: `browser-storage-${randomUUID()}`,
  })
  assert.equal(approval.status, 202)
  assert.equal(approval.body.state, 'approved')
  const created = await page.evaluate(async ({ storage, approvalId }) => {
    const response = await fetch('/api/storage/connectors/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Approval-ID': approvalId },
      body: JSON.stringify(storage),
    })
    return { status: response.status, body: await response.json() }
  }, { storage, approvalId: approval.body.approval_id })
  assert.equal(created.status, 201)
  assert.equal(created.body.enabled, false)
  await page.goto(`${baseURL}/storage?tab=connectors`)
  await page.getByRole('button', { name: '存储连接器', exact: true }).click()
  await page.getByText(storage.name, { exact: true }).waitFor()
  checks.push('storage_mfa_approval_create_and_browser_read')

  await logout()
  assert.equal((await request('/api/resource-pools/')).status, 401)
  checks.push('logout_revokes_protected_resource_access')
  status = 'passed'
  console.log(`Live backend browser checks passed (${checks.length})`)
} finally {
  // Only safe check names are retained; no cookies, credentials or response bodies.
  await writeFile(path.join(outputDir, 'results.json'), JSON.stringify({ kind: 'live-backend-sqlite', status, checks }, null, 2) + '\n')
  await context.close()
  await browser.close()
}
