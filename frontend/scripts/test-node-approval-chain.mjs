import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import path from 'node:path'
import { chromium } from 'playwright'

const baseURL = process.env.VPSAGG_UI_BASE_URL || 'http://127.0.0.1:34012'
const nodeId = 'node-approval-test'
let nodeStatus = 'healthy'
let remoteExecEnabled = true
let autoUpdateEnabled = true
let approvalSequence = 0

const observed = {
  approvals: [],
  operations: [],
}

const session = {
  authenticated: true,
  username: 'owner',
  role: 'platform_admin',
  permissions: [
    'account:self',
    'approval:request',
    'approval:decide',
    'network:read',
    'transfer:read',
    'network:write',
    'remote-exec:write',
  ],
  session_id: 'node-approval-browser-session',
  mfa: true,
  step_up: true,
  privileged_access_mode: 'single_owner',
}

function nodeResponse() {
  return {
    id: 42,
    node_id: nodeId,
    name: 'Approval test node',
    ip_address: '198.51.100.42',
    region: 'JP',
    status: nodeStatus,
    role: 'worker',
    roles: 'compute',
    capabilities: 'compute',
    priority: 10,
    remote_exec_enabled: remoteExecEnabled,
    auto_update_enabled: autoUpdateEnabled,
    agent_version: 'bash-0.4',
    last_heartbeat_at: '2026-07-22T12:00:00Z',
    created_at: '2026-07-22T10:00:00Z',
    updated_at: '2026-07-22T12:00:00Z',
  }
}

function requestJSON(request) {
  const raw = request.postData()
  return raw ? JSON.parse(raw) : null
}

function approvalResponse(payload) {
  const approvalId = `apr_node_${++approvalSequence}`
  const response = {
    approval_id: approvalId,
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

function recordOperation(kind, request) {
  const operation = {
    kind,
    headers: request.headers(),
    payload: requestJSON(request),
  }
  observed.operations.push(operation)
  return operation
}

async function installApiMock(context) {
  await context.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname.replace(/^\/api/, '')
    const method = request.method()

    if ((path === '/auth/session' && method === 'GET') || (path === '/auth/refresh' && method === 'POST')) return route.fulfill({ json: session })
    if (path === '/distributions/readiness' && method === 'GET') {
      assert.equal(url.searchParams.get('node_id'), nodeId)
      return route.fulfill({ json: { checked_at: new Date().toISOString(), nodes: [{
        node_id: nodeId, name: 'Approval test node', can_receive: false, relay_base_ready: false,
        checks: [{ key: 'network', state: 'blocked', code: 'network_identity_unbound', message: '私网身份尚未绑定或已失效', next_step: '完成接入审批和私网安装。' }],
        installation: { state: 'blocked', message: '旧受管目录清理失败', next_step: '检查目录归属与权限，保留已有身份。' },
        last_install_at: null,
      }] } })
    }
    if (path === '/nodes/' && method === 'GET') return route.fulfill({ json: [nodeResponse()] })
    if (path === `/nodes/${nodeId}` && method === 'GET') return route.fulfill({ json: nodeResponse() })
    if (path === `/providers/${nodeId}/profile` && method === 'GET') {
      return route.fulfill({ json: { provider_id: nodeId, inventory_count: 0, available_inventory_count: 0 } })
    }
    if (path === '/iam/approvals' && method === 'POST') {
      return route.fulfill({ status: 202, json: approvalResponse(requestJSON(request)) })
    }
    if (path === `/nodes/${nodeId}/token` && method === 'POST') {
      recordOperation('token', request)
      return route.fulfill({ json: { status: 'success', token: 'vpsnode.v1.test-token' } })
    }
    if (path === `/nodes/${nodeId}/upgrade-agent` && method === 'POST') {
      recordOperation('upgrade', request)
      return route.fulfill({ status: 202, json: { task_id: 'rex_upgrade_1' } })
    }
    if (path === `/nodes/${nodeId}/control-policy` && method === 'PATCH') {
      const operation = recordOperation('control-policy', request)
      if (typeof operation.payload?.remote_exec_enabled === 'boolean') {
        remoteExecEnabled = operation.payload.remote_exec_enabled
      }
      if (typeof operation.payload?.auto_update_enabled === 'boolean') {
        autoUpdateEnabled = operation.payload.auto_update_enabled
      }
      return route.fulfill({ json: nodeResponse() })
    }
    if (path === `/nodes/${nodeId}` && method === 'PATCH') {
      const operation = recordOperation('patch', request)
      if (operation.payload?.status) nodeStatus = operation.payload.status
      return route.fulfill({ json: nodeResponse() })
    }
    if (path === `/nodes/${nodeId}` && method === 'DELETE') {
      recordOperation('delete', request)
      return route.fulfill({ status: 204, body: '' })
    }
    if (path === `/nodes/${nodeId}/exec` && method === 'POST') {
      const operation = recordOperation('exec', request)
      return route.fulfill({
        status: 201,
        json: {
          task_id: 'rex_test_1',
          node_id: nodeId,
          command: operation.payload.command,
          timeout_seconds: operation.payload.timeout_seconds,
          status: 'queued',
        },
      })
    }
    if (path === `/nodes/${nodeId}/exec` && method === 'GET') return route.fulfill({ json: [] })
    console.error(`Unhandled browser API request: ${method} ${path}`)
    return route.fulfill({ status: 404, json: { detail: `Unhandled ${method} ${path}` } })
  })
}

async function acceptNextDialog(page, action) {
  page.once('dialog', (dialog) => dialog.accept())
  await action()
}

function approvalForOperation(operation) {
  const approvalId = operation.headers['x-approval-id']
  assert.ok(approvalId, `${operation.kind} omitted X-Approval-ID`)
  assert.ok(operation.headers['idempotency-key'], `${operation.kind} omitted Idempotency-Key`)
  const approval = observed.approvals.find((item) => item.approval_id === approvalId)
  assert.ok(approval, `${operation.kind} used an unknown approval`)
  assert.equal(approval.approval_mode, 'single_owner')
  assert.equal(approval.state, 'approved')
  assert.equal(approval.resource_type, 'node')
  assert.equal(approval.resource_id, nodeId)
  return approval
}

const browser = await chromium.launch({ headless: true })
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
  await context.addInitScript(() => {
    window.__copiedNodeCommand = ''
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: async value => { window.__copiedNodeCommand = value } }, configurable: true })
  })
  await installApiMock(context)
  const page = await context.newPage()
  page.on('console', (message) => {
    if (message.type() === 'error') console.error(`browser console: ${message.text()}`)
  })
  page.on('pageerror', (error) => console.error(`browser page error: ${error.message}`))

  await page.goto(`${baseURL}/nodes`, { waitUntil: 'domcontentloaded' })
  try {
    await page.getByRole('heading', { name: '节点清单' }).waitFor({ timeout: 10000 })
  } catch (error) {
    console.error(`browser URL: ${page.url()}`)
    console.error(`browser body: ${(await page.locator('body').innerText()).slice(0, 2000)}`)
    throw error
  }
  const nodeCard = page.locator('article').filter({ hasText: 'Approval test node' }).first()
  await nodeCard.getByTitle('复制重新配置命令').click()
  assert.match(await page.evaluate(() => window.__copiedNodeCommand), new RegExp(`--reconfigure --node-id ${nodeId}`))
  assert.equal(observed.operations.length, 0, 'Copying a reconnect command must not rotate the credential')
  assert.equal(observed.approvals.length, 0)
  await nodeCard.getByTitle('查看节点详情').click()
  const drawer = page.getByRole('dialog', { name: 'Approval test node', exact: true })
  await drawer.getByRole('heading', { name: '一键重新配置' }).waitFor()
  await drawer.getByRole('button', { name: '复制重新配置命令' }).click()
  assert.match(await page.evaluate(() => window.__copiedNodeCommand), new RegExp(`--reconfigure --node-id ${nodeId}`))
  if (process.env.VPSAGG_UI_OUTPUT) {
    await mkdir(process.env.VPSAGG_UI_OUTPUT, { recursive: true })
    await page.screenshot({ path: path.join(process.env.VPSAGG_UI_OUTPUT, 'node-reconfigure-desktop.png') })
    await page.setViewportSize({ width: 390, height: 844 })
    assert.ok(await drawer.evaluate(element => element.scrollWidth <= element.clientWidth + 1))
    await page.screenshot({ path: path.join(process.env.VPSAGG_UI_OUTPUT, 'node-reconfigure-mobile.png') })
    await page.setViewportSize({ width: 1440, height: 1000 })
  }
  await page.keyboard.press('Escape')
  await drawer.waitFor({ state: 'hidden' })
  await nodeCard.getByLabel('更多操作').click()
  await page.getByRole('button', { name: '节点接入', exact: true }).click()
  const accessDialog = page.getByRole('dialog', { name: /节点对接/ })
  await accessDialog.waitFor()
  await accessDialog.getByRole('button', { name: '复制重新配置命令' }).click()
  assert.match(await page.evaluate(() => window.__copiedNodeCommand), new RegExp(`--reconfigure --node-id ${nodeId}`))
  assert.equal(observed.operations.length, 0)

  await acceptNextDialog(page, () => accessDialog.getByRole('button', { name: '重置并显示一次' }).click())
  await accessDialog.getByText('vpsnode.v1.test-token', { exact: true }).waitFor()
  await acceptNextDialog(page, () => accessDialog.getByRole('button', { name: '灰度升级 Agent' }).click())
  await accessDialog.getByText(/升级任务已排队/).waitFor()
  await accessDialog.getByRole('checkbox', { name: /远程命令/ }).uncheck()
  await accessDialog.getByRole('checkbox', { name: /自动升级/ }).uncheck()
  for (let attempt = 0; attempt < 40 && observed.operations.filter((item) => item.kind === 'control-policy').length < 2; attempt += 1) {
    await page.waitForTimeout(25)
  }
  await accessDialog.getByLabel('关闭').click()

  await acceptNextDialog(page, () => nodeCard.getByTitle('停用节点').click())
  await page.getByText('Approval test node 已停用', { exact: true }).waitFor()

  const disabledCard = page.locator('article').filter({ hasText: 'Approval test node' }).first()
  await disabledCard.getByLabel('更多操作').click()
  await page.getByRole('button', { name: '删除节点', exact: true }).click()
  const deleteDialog = page.getByRole('alertdialog', { name: '删除节点' })
  await deleteDialog.getByRole('button', { name: '确认删除' }).click()
  await page.getByText('已删除 1 个节点', { exact: true }).waitFor()

  nodeStatus = 'healthy'
  const detailPage = await context.newPage()
  await detailPage.goto(`${baseURL}/nodes/${nodeId}`, { waitUntil: 'domcontentloaded' })
  await detailPage.getByRole('heading', { name: 'Root 远程执行' }).waitFor()
  await detailPage.getByRole('heading', { name: '节点重新配置' }).waitFor()
  await detailPage.getByRole('button', { name: '复制命令', exact: true }).click()
  assert.match(await detailPage.evaluate(() => window.__copiedNodeCommand), new RegExp(`--reconfigure --node-id ${nodeId}`))
  await detailPage.getByRole('heading', { name: '接入与分发检查' }).waitFor()
  await detailPage.getByText('私网身份尚未绑定或已失效', { exact: true }).waitFor()
  await detailPage.getByText('最近安装回执：旧受管目录清理失败', { exact: true }).waitFor()
  const command = 'id && printf approval-contract'
  await detailPage.getByPlaceholder(/例如: id/).fill(command)
  await detailPage.locator('input[type="number"][min="1"][max="300"]').fill('47')
  await acceptNextDialog(detailPage, () => detailPage.getByRole('button', { name: '下发 root 执行' }).click())
  await detailPage.getByText(/命令已下发/).waitFor()

  assert.deepEqual(
    observed.approvals.map((item) => item.action),
    [
      'node.token.reset',
      'remote_exec.upgrade_agent',
      'node.control_policy.update',
      'node.control_policy.update',
      'node.disable',
      'node.delete',
      'remote_exec.create',
    ],
  )

  for (const operation of observed.operations) {
    const approval = approvalForOperation(operation)
    if (operation.kind === 'token') {
      assert.equal(approval.action, 'node.token.reset')
      assert.deepEqual(approval.payload, {})
    } else if (operation.kind === 'upgrade') {
      assert.equal(approval.action, 'remote_exec.upgrade_agent')
      assert.deepEqual(approval.payload, {})
    } else if (operation.kind === 'control-policy') {
      assert.equal(approval.action, 'node.control_policy.update')
      assert.deepEqual(approval.payload, operation.payload)
      assert.equal(Object.keys(operation.payload).length, 1)
      assert.equal(Object.values(operation.payload)[0], false)
    } else if (operation.kind === 'patch') {
      assert.equal(approval.action, 'node.disable')
      assert.deepEqual(approval.payload, operation.payload)
      assert.deepEqual(operation.payload, { status: 'disabled' })
    } else if (operation.kind === 'delete') {
      assert.equal(approval.action, 'node.delete')
      assert.deepEqual(approval.payload, {})
    } else if (operation.kind === 'exec') {
      assert.equal(approval.action, 'remote_exec.create')
      assert.deepEqual(approval.payload, operation.payload)
      assert.deepEqual(operation.payload, { command, timeout_seconds: 47 })
    }
  }

  assert.equal(observed.operations.length, 7)
  console.log('Node privileged approval chain checks passed')
  await context.close()
} finally {
  await browser.close()
}
