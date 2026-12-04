import assert from 'node:assert/strict'
import { chromium } from 'playwright'


const baseURL = process.env.VPSAGG_UI_BASE_URL || 'http://127.0.0.1:34012'
let session = {
  authenticated: true,
  username: 'owner',
  role: 'platform_admin',
  permissions: ['account:self', 'approval:request', 'network:read', 'network:write'],
  session_id: 'network-routes-session',
  mfa: true,
  step_up: false,
  is_owner: true,
  privileged_approval_mode: 'single_owner',
}

let routes = [
  route('route-pending', '10.42.0.0/24', 'site-a', 'node-a', 'pending'),
  route('route-approved', '10.43.0.0/24', 'site-b', 'node-b', 'approved'),
  route('route-reject', '10.44.0.0/24', 'site-c', 'node-c', 'pending'),
  route('route-reconcile', '10.45.0.0/24', 'site-e', 'node-e', 'approved'),
  route('route-unknown', '10.46.0.0/24', 'site-d', 'node-d', 'approved'),
]

let mutations = [
  mutation('nrm-approved', 'route-approved', '10.43.0.0/24', '42', 'approved', 'completed'),
  mutation('nrm-reconcile', 'route-reconcile', '10.45.0.0/24', '45', 'approved', 'reconciliation_required'),
  mutation('nrm-unknown', 'route-unknown', '10.46.0.0/24', '46', 'approved', 'completed'),
]

let overlayNodes = [
  overlayNode('41', 'node-a', [], ['10.42.0.0/24']),
  overlayNode('42', 'node-b', ['10.43.0.0/24'], ['10.43.0.0/24']),
  overlayNode('45', 'node-e', [], ['10.45.0.0/24']),
  { id: '46', name: 'node-d', given_name: 'node-d', user_id: '1', user: 'mesh', ip_addresses: ['100.96.0.46'], online: true, last_seen: '2026-07-22T12:00:00Z', expiry: null, created_at: '2026-07-22T10:00:00Z', tags: ['tag:site-gateway'] },
]

const observed = {
  approvals: [],
  executions: [],
  stepUps: [],
  apiPaths: [],
}

function route(routeId, prefix, siteId, nodeId, state) {
  return {
    route_id: routeId,
    prefix,
    site_id: siteId,
    advertiser_node_id: nodeId,
    priority: 100,
    is_exit_route: false,
    metadata: {},
    state,
    approved_by: state === 'approved' ? 'local:owner' : null,
    approved_at: state === 'approved' ? '2026-07-22T12:00:00Z' : null,
    created_at: '2026-07-22T10:00:00Z',
    updated_at: '2026-07-22T12:00:00Z',
  }
}

function mutation(mutationId, routeId, prefix, providerNodeId, targetState, status) {
  return {
    mutation_id: mutationId,
    route_id: routeId,
    operation: targetState === 'approved' ? 'approve' : targetState,
    from_state: targetState === 'approved' ? 'pending' : 'approved',
    target_state: targetState,
    provider: providerNodeId ? 'headscale' : 'none',
    provider_node_id: providerNodeId,
    prefix,
    desired_enabled: targetState === 'approved',
    provider_required: Boolean(providerNodeId),
    status,
    actor: 'local:owner',
    idempotency_key: `route-${mutationId}`,
    provider_revision: status === 'completed' ? 'sha256:test-provider-revision' : null,
    provider_observation: status === 'completed' ? { approved_routes: targetState === 'approved' ? [prefix] : [], enabled: targetState === 'approved' } : null,
    error_code: status === 'reconciliation_required' ? 'provider_readback_mismatch' : null,
    error_message: null,
    attempts: 1,
    created_at: '2026-07-22T12:00:00Z',
    updated_at: '2026-07-22T12:00:00Z',
    provider_applied_at: null,
    completed_at: status === 'completed' ? '2026-07-22T12:00:01Z' : null,
    reconciled_at: status === 'completed' ? '2026-07-22T12:00:01Z' : null,
  }
}

function overlayNode(id, name, approvedRoutes, availableRoutes) {
  return {
    id,
    name,
    given_name: name,
    user_id: '1',
    user: 'mesh',
    ip_addresses: [`100.96.0.${id}`],
    online: true,
    last_seen: '2026-07-22T12:00:00Z',
    expiry: null,
    created_at: '2026-07-22T10:00:00Z',
    tags: ['tag:site-gateway'],
    approved_routes: approvedRoutes,
    available_routes: availableRoutes,
    subnet_routes: availableRoutes,
  }
}

function requestJSON(request) {
  const raw = request.postData()
  return raw ? JSON.parse(raw) : null
}

function approvalResponse(payload) {
  const response = {
    approval_id: `apr-${observed.approvals.length + 1}`,
    ...payload,
    payload_hash: 'a'.repeat(64),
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

function updateRouteState(routeId, state, request) {
  const payload = requestJSON(request)
  const target = routes.find((item) => item.route_id === routeId)
  assert.ok(target, `unknown route ${routeId}`)
  target.state = state
  target.approved_by = state === 'approved' ? 'local:owner' : null
  target.approved_at = state === 'approved' ? '2026-07-22T12:05:00Z' : null
  target.updated_at = '2026-07-22T12:05:00Z'

  const providerNodeId = routeId === 'route-pending' ? '41' : routeId === 'route-approved' ? '42' : ''
  const nextMutation = mutation(`nrm-${routeId}-${state}`, routeId, target.prefix, providerNodeId, state, 'completed')
  nextMutation.idempotency_key = payload.idempotency_key
  mutations = [nextMutation, ...mutations.filter((item) => item.route_id !== routeId)]
  const node = overlayNodes.find((item) => item.id === providerNodeId)
  if (node && Array.isArray(node.approved_routes)) {
    node.approved_routes = state === 'approved'
      ? [...new Set([...node.approved_routes, target.prefix])]
      : node.approved_routes.filter((prefix) => prefix !== target.prefix)
  }
  return target
}

async function installApiMock(context) {
  await context.route('**/favicon.ico', (routeHandler) => routeHandler.fulfill({ status: 204, body: '' }))
  await context.route('**/health', (routeHandler) => routeHandler.fulfill({ json: { status: 'healthy' } }))
  await context.route('**/api/**', async (routeHandler) => {
    const request = routeHandler.request()
    const url = new URL(request.url())
    if (!url.pathname.startsWith('/api/')) return routeHandler.continue()
    const path = url.pathname.replace(/^\/api/, '')
    const method = request.method()
    observed.apiPaths.push(`${method} ${path}`)

    if (path === '/auth/session' && method === 'GET') return routeHandler.fulfill({ json: session })
    if (path === '/auth/step-up' && method === 'POST') {
      const payload = requestJSON(request)
      observed.stepUps.push(payload)
      if (payload?.password !== 'correct horse battery staple') return routeHandler.fulfill({ status: 401, json: { detail: 'Invalid password' } })
      session = { ...session, step_up: true, step_up_expires_at: '2026-07-22T12:15:00Z' }
      return routeHandler.fulfill({ json: session })
    }
    if (path === '/network/routes' && method === 'GET') return routeHandler.fulfill({ json: routes })
    if (path === '/network/route-mutations' && method === 'GET') return routeHandler.fulfill({ json: mutations })
    if (path === '/overlay/nodes' && method === 'GET') return routeHandler.fulfill({ json: { provider: 'headscale', count: overlayNodes.length, nodes: overlayNodes } })
    if (path === '/iam/approvals' && method === 'POST') return routeHandler.fulfill({ status: 202, json: approvalResponse(requestJSON(request)) })

    const routeStateMatch = path.match(/^\/network\/routes\/([^/]+)\/state$/)
    if (routeStateMatch && method === 'POST') {
      const routeId = decodeURIComponent(routeStateMatch[1])
      const payload = requestJSON(request)
      observed.executions.push({ kind: 'state', routeId, payload, headers: request.headers() })
      return routeHandler.fulfill({ json: updateRouteState(routeId, payload.state, request) })
    }

    const reconcileMatch = path.match(/^\/network\/route-mutations\/([^/]+)\/reconcile$/)
    if (reconcileMatch && method === 'POST') {
      const mutationId = decodeURIComponent(reconcileMatch[1])
      observed.executions.push({ kind: 'reconcile', mutationId, payload: requestJSON(request), headers: request.headers() })
      const target = mutations.find((item) => item.mutation_id === mutationId)
      assert.ok(target, `unknown mutation ${mutationId}`)
      target.status = 'completed'
      target.provider_revision = 'sha256:reconciled'
      target.provider_observation = { approved_routes: [target.prefix], enabled: true }
      target.error_code = null
      target.updated_at = '2026-07-22T12:06:00Z'
      const node = overlayNodes.find((item) => item.id === target.provider_node_id)
      if (node) node.approved_routes = [target.prefix]
      return routeHandler.fulfill({ json: target })
    }

    console.error(`Unhandled browser API request: ${method} ${path}`)
    return routeHandler.fulfill({ status: 404, json: { detail: `Unhandled ${method} ${path}` } })
  })
}

function assertApprovalExecution(action, resourceType, resourceId) {
  const approval = observed.approvals.find((item) => item.action === action && item.resource_id === resourceId)
  assert.ok(approval, `missing approval ${action} ${resourceId}`)
  assert.equal(approval.approval_mode, 'single_owner')
  assert.equal(approval.state, 'approved')
  assert.equal(approval.resource_type, resourceType)
  assert.match(approval.idempotency_key, /-approval-/)
  const execution = action === 'route.reconcile'
    ? observed.executions.find((item) => item.kind === 'reconcile' && item.mutationId === resourceId)
    : observed.executions.find((item) => item.kind === 'state' && item.routeId === resourceId)
  assert.ok(execution, `missing execution ${resourceId}`)
  assert.equal(execution.headers['x-approval-id'], approval.approval_id)
  return { approval, execution }
}

const browser = await chromium.launch({ headless: true })
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1050 }, colorScheme: 'light' })
  await installApiMock(context)
  const page = await context.newPage()
  page.on('pageerror', (error) => console.error(`browser page error: ${error.message}`))

  await page.goto(`${baseURL}/network/routes`, { waitUntil: 'domcontentloaded' })
  await page.getByRole('heading', { name: '网络路由', exact: true }).waitFor()
  await page.getByText('Provider 已读回批准', { exact: true }).first().waitFor()
  await page.getByText('未返回前缀级权威读回', { exact: true }).first().waitFor()

  const pendingRow = page.getByRole('row').filter({ hasText: '10.42.0.0/24' })
  await pendingRow.getByRole('button', { name: '批准', exact: true }).click()
  await page.getByLabel('当前管理员密码').fill('correct horse battery staple')
  await page.getByRole('alertdialog').getByRole('button', { name: '批准', exact: true }).click()
  await page.getByText('路由 10.42.0.0/24 已完成 Provider 读回。', { exact: true }).waitFor()
  assert.deepEqual(observed.stepUps, [{ password: 'correct horse battery staple' }])

  const approvedRow = page.getByRole('row').filter({ hasText: '10.43.0.0/24' })
  await approvedRow.getByRole('button', { name: '撤回', exact: true }).click()
  await page.getByRole('alertdialog').getByRole('button', { name: '撤回', exact: true }).click()
  await page.getByText('路由 10.43.0.0/24 已完成 Provider 读回。', { exact: true }).waitFor()

  const rejectRow = page.getByRole('row').filter({ hasText: '10.44.0.0/24' })
  await rejectRow.getByRole('button', { name: '拒绝', exact: true }).click()
  await page.getByRole('alertdialog').getByRole('button', { name: '拒绝', exact: true }).click()
  await page.getByText('路由 10.44.0.0/24 已完成 Provider 读回。', { exact: true }).waitFor()

  const reconcileItem = page.locator('li').filter({ hasText: 'nrm-reconcile' })
  await reconcileItem.getByRole('button', { name: '本人确认并对账', exact: true }).click()
  await page.getByRole('alertdialog').getByRole('button', { name: '开始对账', exact: true }).click()
  await page.getByText('路由操作 nrm-reconcile 已完成重新对账。', { exact: true }).waitFor()

  for (const [routeId, state] of [['route-pending', 'approved'], ['route-approved', 'withdrawn'], ['route-reject', 'rejected']]) {
    const { approval, execution } = assertApprovalExecution('route.state.change', 'network_route', routeId)
    assert.deepEqual(approval.payload, execution.payload)
    assert.equal(execution.payload.state, state)
    assert.match(execution.payload.idempotency_key, /^route-(approved|withdrawn|rejected)-execute-/)
    assert.equal(execution.headers['idempotency-key'], undefined)
  }
  const reconciliation = assertApprovalExecution('route.reconcile', 'route_mutation', 'nrm-reconcile')
  assert.deepEqual(reconciliation.approval.payload, {})
  assert.equal(reconciliation.execution.payload, null)
  assert.equal(observed.apiPaths.some((value) => value === 'GET /routes'), false, 'network page must not call the legacy transfer route')
  await context.close()

  const mobileContext = await browser.newContext({ viewport: { width: 390, height: 844 }, colorScheme: 'dark' })
  await installApiMock(mobileContext)
  const mobilePage = await mobileContext.newPage()
  await mobilePage.goto(`${baseURL}/network/routes`, { waitUntil: 'domcontentloaded' })
  await mobilePage.getByRole('heading', { name: '网络路由', exact: true }).waitFor()
  const overflow = await mobilePage.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
  assert.ok(overflow <= 1, `mobile route page overflowed horizontally by ${overflow}px`)
  await mobileContext.close()
} finally {
  await browser.close()
}

console.log('Network route approval and read-back browser checks passed')
