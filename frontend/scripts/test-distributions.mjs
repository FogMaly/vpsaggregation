import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const baseURL = process.env.VPSAGG_UI_BASE_URL || 'http://127.0.0.1:34015'
const hash = 'sha256:' + 'a'.repeat(64)
const checked = () => new Date().toISOString()
const good = key => ({ key, state: 'passed', code: null, message: '已通过', next_step: '' })
const bad = (key, code, message) => ({ key, state: 'blocked', code, message, next_step: '恢复服务后重新检查。' })
const fileUnknown = { key: 'file_access', state: 'unknown', code: 'content_not_checked', message: '尚未检查具体文件授权', next_step: '选择文件后预检查。' }
const nodes = ['source', 'vps-a', 'vps-b', 'nas'].map(id => ({ node_id: id, name: id, can_receive: true, relay_base_ready: true, checks: [good('credential'), good('network'), good('sender'), good('receiver'), good('disk'), fileUnknown], installation: { state: 'passed', message: '安装器已报告成功', next_step: '检查当前收发服务。' }, last_install_at: checked() }))
const browser = await chromium.launch({ headless: true })
let session = { authenticated: true, session_id: 'distribution-test-session', username: 'owner', role: 'platform_admin', permissions: ['account:self', 'transfer:read', 'transfer:write', 'storage:read', 'storage:write', 'resource-pool:read'], mfa: true, step_up: true, is_owner: true }
let ready = false
let failCreateOnce = false
let failFleet = false
let holdPreview = null
let tasks = []
const posts = []
const previews = []
const unexpected = []
const errors = []
function assessment(payload) {
  const eligible = ready ? ['vps-a', 'vps-b'].filter(id => !payload.exclude_node_ids.includes(id) && (!payload.resource_pool_id || id === 'vps-b')) : []
  return { checked_at: checked(), ready: !!eligible.length, size_bytes: 1024, selected_node_id: eligible[0] || null, eligible_node_ids: eligible, blockers: eligible.length ? [] : [bad('candidates', 'no_eligible_candidates', '没有合格的主发候选')], source: { node_id: 'source', name: 'source', checks: [good('inventory'), good('file_access')] }, destination: { node_id: 'nas', name: 'nas', checks: [good('receiver'), good('file_access')] }, candidates: ['vps-a', 'vps-b'].map(id => ({ node_id: id, name: id, eligible: eligible.includes(id), checks: eligible.includes(id) ? [good('sender'), good('file_access')] : [bad('sender', 'provider_status_stale', '发送服务上报已过期')] })) }
}
async function contextFor(viewport = { width: 1280, height: 900 }) {
  const context = await browser.newContext({ viewport })
  await context.route('**/api/**', async route => {
    const req = route.request()
    const { pathname } = new URL(req.url())
    const method = req.method()
    const data = req.postDataJSON()
    if (pathname === '/api/auth/session' || pathname === '/api/auth/refresh') return route.fulfill({ json: session })
    if (pathname === '/api/distributions/readiness') return route.fulfill(failFleet ? { status: 503, json: { detail: 'unavailable' } } : { json: { nodes, checked_at: checked(), file_access_checked: false } })
    if (pathname === '/api/files/manifests') return route.fulfill({ json: [{ content_hash: hash, file_name: 'example.bin', size_bytes: 1024 }] })
    if (pathname === '/api/resource-pools' || pathname === '/api/resource-pools/') return route.fulfill({ json: [{ pool_id: 'pool-b', name: '测试候选池', enabled: true }] })
    if (pathname === '/api/distributions/preview') {
      previews.push(data)
      if (holdPreview) await holdPreview
      return route.fulfill({ json: assessment(data) })
    }
    if (pathname === '/api/distributions' && method === 'GET') return route.fulfill({ json: tasks })
    if (pathname === '/api/distributions' && method === 'POST') {
      posts.push(data)
      if (failCreateOnce) { failCreateOnce = false; return route.fulfill({ status: 503, json: { detail: 'unavailable' } }) }
      const task = { task_id: 'dist-browser', source_node_id: data.source_node_id, consumer_id: data.consumer_id, primary_node_id: assessment(data).selected_node_id, content_hash: hash, size_bytes: 1024, seed_request_id: 'seed', delivery_request_id: 'delivery', status: 'seeding', error_code: null, selection_json: '{}', created_at: checked(), expires_at: checked() }
      tasks = [task]
      return route.fulfill({ status: 201, json: task })
    }
    if (/\/api\/distributions\/[^/]+\/progress$/.test(pathname)) return route.fulfill({ json: { task: tasks[0], hops: [{ stage: 'seeding', sender_id: 'source', receiver_id: tasks[0].primary_node_id, status: 'running', progress_bytes: 512, total_bytes: 1024 }, { stage: 'delivering', sender_id: tasks[0].primary_node_id, receiver_id: 'nas', status: 'pending', progress_bytes: 0, total_bytes: 1024 }] } })
    unexpected.push(`${method} ${pathname}`)
    return route.fulfill({ status: 404, json: { detail: 'unhandled' } })
  })
  await context.route('**/health', route => route.fulfill({ json: { status: 'healthy' } }))
  const page = await context.newPage()
  await page.clock.install()
  page.on('pageerror', e => errors.push(e.message))
  await page.goto(baseURL + '/distributions')
  await page.getByTestId('source').selectOption('source')
  await page.getByTestId('consumer').selectOption('nas')
  await page.getByTestId('content-hash').fill(hash)
  return { context, page }
}
try {
  const { context, page } = await contextFor()
  const submit = page.getByRole('button', { name: '创建分发任务', exact: true })
  assert.equal(await submit.isDisabled(), true)
  await page.getByRole('button', { name: '检查本次分发', exact: true }).click()
  await page.getByText('没有合格的主发候选', { exact: true }).waitFor()
  assert.equal(await submit.isDisabled(), true)
  assert.equal(posts.length, 0)
  ready = true
  await page.getByRole('button', { name: '检查本次分发', exact: true }).click()
  await page.getByText('当前可提交，预计主发：vps-a', { exact: true }).waitFor()
  assert.equal(await submit.isEnabled(), true)
  await page.getByTestId('pool').selectOption('pool-b')
  assert.equal(await submit.isDisabled(), true, 'changing pool invalidates preview')
  await page.getByRole('button', { name: '检查本次分发', exact: true }).click()
  await page.getByText('当前可提交，预计主发：vps-b', { exact: true }).waitFor()
  failCreateOnce = true
  await submit.click()
  await page.getByRole('alert').filter({ hasText: '未确认任务创建结果' }).waitFor()
  await submit.click()
  await page.getByTestId('task-detail').waitFor()
  assert.equal(posts.length, 2)
  assert.equal(posts[0].idempotency_key, posts[1].idempotency_key, 'uncertain retries reuse key')
  assert.equal(posts[1].resource_pool_id, 'pool-b')
  assert.equal('primary_node_id' in posts[1], false, 'UI cannot pin a provider')
  assert.equal(await submit.isDisabled(), true, 'successful submission cannot be repeated accidentally')
  assert.equal(await page.getByRole('progressbar', { name: '源端至主发进度' }).getAttribute('value'), '50')
  await page.getByRole('button', { name: '准备另一项任务' }).click()
  await page.getByRole('button', { name: '检查本次分发', exact: true }).click()
  await page.getByText('当前可提交，预计主发：vps-b', { exact: true }).waitFor()
  await page.screenshot({ path: '/var/tmp/vpsagg-console-20261018/desktop.png', fullPage: true })
  // Client preview expires and cannot silently authorize a later submission.
  await page.clock.fastForward(65000)
  assert.equal(await submit.isDisabled(), true)
  await context.close()

  const mobile = await contextFor({ width: 390, height: 844 })
  await mobile.page.getByRole('button', { name: '检查本次分发', exact: true }).click()
  await mobile.page.getByText('当前可提交，预计主发：vps-a', { exact: true }).waitFor()
  assert.equal(await mobile.page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
  await mobile.page.screenshot({ path: '/var/tmp/vpsagg-console-20261018/mobile.png', fullPage: true })
  failFleet = true
  await mobile.page.getByRole('button', { name: '刷新检查与任务' }).click()
  await mobile.page.getByText('接入检查加载失败，暂时无法确认节点能力。', { exact: true }).waitFor()
  assert.equal(await mobile.page.getByRole('button', { name: '创建分发任务', exact: true }).isDisabled(), true)
  await mobile.context.close()
  failFleet = false

  session = { ...session, role: 'auditor', permissions: ['account:self', 'transfer:read', 'storage:read', 'resource-pool:read'] }
  const readonly = await contextFor()
  await readonly.page.getByRole('button', { name: '检查本次分发', exact: true }).click()
  await readonly.page.getByText('当前可提交，预计主发：vps-a', { exact: true }).waitFor()
  assert.equal(await readonly.page.getByRole('button', { name: '创建分发任务', exact: true }).isDisabled(), true)
  await readonly.context.close()
  assert.deepEqual(errors, [])
  assert.deepEqual(unexpected, [])
  console.log(JSON.stringify({ passed: true, previewRequests: previews.length, createAttempts: posts.length, checks: ['blocked eligibility', 'pool invalidation', 'dynamic primary', 'idempotent retry', 'two-hop progress', 'preview expiry', 'mobile layout', 'readiness failure', 'readonly account'] }))
} finally { await browser.close() }
