import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { chromium } from 'playwright'

const baseURL = process.env.VPSAGG_UI_BASE_URL || 'http://127.0.0.1:34012'
const previousDomain = 'old-mesh.example.com'
const desiredDomain = 'mesh.example.com'
const apiToken = 'cloudflare-contract-token-not-a-real-secret-0123456789'

const session = {
  authenticated: true,
  username: 'owner',
  role: 'platform_admin',
  permissions: ['account:self', 'approval:request', 'approval:decide', 'network:read', 'network:write'],
  session_id: 'network-domain-browser-session',
  mfa: true,
  step_up: true,
  is_owner: true,
  privileged_approval_mode: 'single_owner',
}

let status = {
  runtime_domain: 'control.example.net',
  runtime_login_url: 'https://control.example.net',
  desired_domain: previousDomain,
  dns_provider: 'cloudflare',
  state: 'draft',
  revision: 7,
  credential_configured: true,
  credential_zone: 'example.com',
  credential_hint: 'old-token-hint',
  expected_target_ips: ['198.51.100.10'],
  activation_blockers: ['域名草稿尚未激活'],
  activation: null,
  last_preflight: {
    domain: previousDomain,
    ready_for_draft: true,
    checked_at: '2026-07-22T12:00:00Z',
    checks: [
      { key: 'domain_syntax', label: '域名格式', status: 'pass', detail: '格式有效' },
    ],
  },
}

const observed = {
  approvals: [],
  draft: null,
  credential: null,
  reconciliation: null,
}

let dnsMutations = [{
  mutation_id: 'ndm_0123456789abcdef0123456789abcdef',
  domain: desiredDomain,
  zone: 'example.com',
  desired_content: '198.51.100.10',
  desired_proxied: false,
  state: 'reconciliation_required',
  error_code: 'database_commit_failed',
  attempts: 1,
  created_at: '2026-07-22T12:00:00Z',
  updated_at: '2026-07-22T12:01:00Z',
  completed_at: null,
}]

function requestJSON(request) {
  const raw = request.postData()
  return raw ? JSON.parse(raw) : null
}

function approvalResponse(payload) {
  const approvalId = payload.action === 'network_domain.draft.save'
    ? 'apr_domain_draft_01'
    : payload.action === 'network_domain.credential.replace'
      ? 'apr_domain_credential_01'
      : 'apr_domain_dns_reconcile_01'
  const response = {
    approval_id: approvalId,
    ...payload,
    payload_hash: 'c'.repeat(64),
    requester_actor: 'local:owner',
    approval_mode: 'single_owner',
    state: 'approved',
    required_approvals: 0,
    approval_count: 0,
    expires_at: '2026-07-22T13:00:00Z',
    created_at: '2026-07-22T12:00:00Z',
    approved_at: '2026-07-22T12:00:00Z',
    executed_at: null,
  }
  observed.approvals.push(response)
  return response
}

function dnsPlan() {
  return {
    domain: status.desired_domain,
    zone: 'example.com',
    record_type: 'A',
    desired_content: '198.51.100.10',
    proxied: false,
    action: 'none',
  }
}

async function installApiMock(context) {
  await context.route('**/favicon.ico', (route) => route.fulfill({ status: 204, body: '' }))
  await context.route('**/health', (route) => route.fulfill({ json: { status: 'healthy' } }))
  await context.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname.replace(/^\/api/, '')
    const method = request.method()

    if (path === '/auth/session' && method === 'GET') return route.fulfill({ json: session })
    if (path === '/network-domain' && method === 'GET') return route.fulfill({ json: status })
    if (path === '/network-domain/dns-plan' && method === 'GET') return route.fulfill({ json: dnsPlan() })
    if (path === '/network-domain/dns-mutations' && method === 'GET') return route.fulfill({ json: dnsMutations })
    if (path === '/iam/approvals' && method === 'POST') {
      return route.fulfill({ status: 202, json: approvalResponse(requestJSON(request)) })
    }
    if (path === '/network-domain/draft' && method === 'PUT') {
      observed.draft = { headers: request.headers(), payload: requestJSON(request) }
      status = {
        ...status,
        desired_domain: observed.draft.payload.domain,
        dns_provider: observed.draft.payload.dns_provider,
        state: 'draft',
        revision: 8,
        credential_configured: false,
        credential_zone: null,
        credential_hint: null,
        last_preflight: {
          domain: observed.draft.payload.domain,
          ready_for_draft: true,
          checked_at: '2026-07-22T12:10:00Z',
          checks: [
            { key: 'domain_syntax', label: '域名格式', status: 'pass', detail: '格式有效' },
          ],
        },
      }
      return route.fulfill({ json: status })
    }
    if (path === '/network-domain/cloudflare-credential' && method === 'PUT') {
      observed.credential = { headers: request.headers(), payload: requestJSON(request) }
      status = {
        ...status,
        revision: 9,
        credential_configured: true,
        credential_zone: 'example.com',
        credential_hint: 'sha256:test-hint',
      }
      return route.fulfill({ json: { zone: 'example.com', hint: 'sha256:test-hint' } })
    }
    if (path === `/network-domain/dns-mutations/${dnsMutations[0]?.mutation_id}/reconcile` && method === 'POST') {
      observed.reconciliation = { headers: request.headers() }
      dnsMutations = [{
        ...dnsMutations[0],
        state: 'completed',
        error_code: null,
        attempts: 2,
        completed_at: '2026-07-22T12:20:00Z',
      }]
      return route.fulfill({ json: dnsMutations[0] })
    }

    console.error(`Unhandled browser API request: ${method} ${path}`)
    return route.fulfill({ status: 404, json: { detail: `Unhandled ${method} ${path}` } })
  })
}

function approvalFor(action) {
  const approval = observed.approvals.find((item) => item.action === action)
  assert.ok(approval, `missing ${action} approval`)
  assert.equal(approval.approval_mode, 'single_owner')
  assert.equal(approval.state, 'approved')
  assert.equal(approval.resource_type, 'network_domain')
  return approval
}

const browser = await chromium.launch({ headless: true })
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1100 }, colorScheme: 'light' })
  await installApiMock(context)
  const page = await context.newPage()
  page.on('console', (message) => {
    if (message.type() === 'error') console.error(`browser console: ${message.text()}`)
  })
  page.on('response', (response) => {
    if (response.status() >= 400) console.error(`browser response: ${response.status()} ${response.url()}`)
  })
  page.on('pageerror', (error) => console.error(`browser page error: ${error.message}`))

  await page.goto(`${baseURL}/settings/network-domain`, { waitUntil: 'domcontentloaded' })
  await page.getByRole('heading', { name: '网络域名', exact: true }).waitFor()

  await page.getByLabel('Headscale 公网域名').fill(desiredDomain)
  await page.getByRole('button', { name: '保存草稿' }).click()
  await page.getByText('草稿已保存。此操作没有修改 DNS、证书或现有设备。', { exact: true }).waitFor()

  const draftApproval = approvalFor('network_domain.draft.save')
  assert.equal(draftApproval.approval_id, 'apr_domain_draft_01')
  assert.equal(draftApproval.resource_id, previousDomain)
  assert.deepEqual(draftApproval.payload, {
    expected_revision: 7,
    previous_domain: previousDomain,
    previous_dns_provider: 'cloudflare',
    previous_state: 'draft',
    domain: desiredDomain,
    dns_provider: 'cloudflare',
    clears_credential: true,
  })
  assert.equal(draftApproval.expires_in_seconds, 900)
  assert.match(draftApproval.idempotency_key, /^domain-draft-/)
  assert.deepEqual(observed.draft.payload, {
    domain: desiredDomain,
    dns_provider: 'cloudflare',
    expected_revision: 7,
  })
  assert.equal(observed.draft.headers['x-approval-id'], draftApproval.approval_id)
  assert.match(observed.draft.headers['idempotency-key'], /^domain-draft-execute-/)

  await page.getByLabel('Cloudflare API Token').fill(apiToken)
  await page.getByRole('button', { name: '验证并安全保存' }).click()
  await page.getByText(/已验证并加密保存。Zone：example\.com/).waitFor()

  const credentialApproval = approvalFor('network_domain.credential.replace')
  const expectedTokenHash = createHash('sha256').update(apiToken).digest('hex')
  assert.equal(credentialApproval.approval_id, 'apr_domain_credential_01')
  assert.equal(credentialApproval.resource_id, desiredDomain)
  assert.deepEqual(credentialApproval.payload, {
    domain: desiredDomain,
    expected_revision: 8,
    auth_material_sha256: expectedTokenHash,
  })
  assert.equal(credentialApproval.expires_in_seconds, 900)
  assert.match(credentialApproval.idempotency_key, /^domain-credential-/)
  assert.equal(JSON.stringify(credentialApproval).includes(apiToken), false)
  assert.deepEqual(observed.credential.payload, {
    api_token: apiToken,
    domain: desiredDomain,
    expected_revision: 8,
    auth_material_sha256: expectedTokenHash,
  })
  assert.equal(observed.credential.headers['x-approval-id'], credentialApproval.approval_id)
  assert.match(observed.credential.headers['idempotency-key'], /^domain-credential-execute-/)
  assert.equal(await page.getByLabel('Cloudflare API Token').inputValue(), '')
  assert.equal((await page.locator('body').innerText()).includes(apiToken), false)

  await page.getByRole('button', { name: '本人确认并恢复' }).click()
  await page.getByText(/DNS 操作已从 Cloudflare 权威状态读回并恢复/).waitFor()
  const reconciliationApproval = observed.approvals.find((item) => item.action === 'network_domain.dns.reconcile')
  assert.ok(reconciliationApproval, 'missing network_domain.dns.reconcile approval')
  assert.equal(reconciliationApproval.approval_id, 'apr_domain_dns_reconcile_01')
  assert.equal(reconciliationApproval.resource_type, 'network_domain_dns_mutation')
  assert.equal(reconciliationApproval.resource_id, 'ndm_0123456789abcdef0123456789abcdef')
  assert.deepEqual(reconciliationApproval.payload, {
    mutation_id: 'ndm_0123456789abcdef0123456789abcdef',
    domain: desiredDomain,
    zone: 'example.com',
    record_type: 'A',
    content: '198.51.100.10',
    proxied: false,
  })
  assert.equal(reconciliationApproval.expires_in_seconds, 900)
  assert.match(reconciliationApproval.idempotency_key, /^dns-reconcile-approval-/)
  assert.equal(observed.reconciliation.headers['x-approval-id'], reconciliationApproval.approval_id)
  await page.getByText('已完成', { exact: true }).waitFor()

  await context.close()
} finally {
  await browser.close()
}

console.log('Network domain approval browser checks passed')
