import http from 'node:http'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const distDir = path.resolve(__dirname, '..', 'dist')
const require = createRequire(path.resolve(__dirname, '..', '..', 'frontend', 'package.json'))
const { chromium } = require('playwright')

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
}

function createMockServer() {
  let authed = false
  let drained = false
  let commands = [
    {
      id: 'cmd-init-1',
      node_id: 'fs-cn-synology-sa6400',
      kind: 'status',
      args: {},
      status: 'done',
      created_by: 'admin',
      created_at: '2026-12-05T02:00:00Z',
      finished_at: '2026-12-05T02:00:01Z',
      result: { version: '0.1.0', active_sessions: 1, lane_cap: 12, paused_receive: false },
    },
  ]

  const nodes = [
    {
      node_id: 'fs-cp-main',
      name: '控制主机',
      region: 'US',
      ip_address: '154.40.36.86',
      status: 'active',
      role: 'control',
      roles: 'control',
      cpu_usage_pct: 12.4,
      memory_usage_pct: 38.2,
      disk_used_pct: 41.0,
      rtt_ms: 1.2,
      uptime_seconds: 864000,
      os_name: 'Debian 12',
      architecture: 'x86_64',
      agent_version: '0.2.0',
      last_heartbeat_at: '2026-12-05T03:00:00Z',
    },
    {
      node_id: 'fs-fr-ovh-rbx',
      name: 'OVH Roubaix 中继',
      region: 'FR',
      ip_address: '51.91.1.10',
      status: 'active',
      role: 'provider',
      roles: 'provider,relay',
      cpu_usage_pct: 18.0,
      memory_usage_pct: 24.5,
      disk_used_pct: 19.0,
      rtt_ms: 42.3,
      uptime_seconds: 432000,
      os_name: 'Debian 12',
      architecture: 'x86_64',
      agent_version: '0.2.0',
      last_heartbeat_at: '2026-12-05T03:00:00Z',
    },
    {
      node_id: 'fs-cn-synology-sa6400',
      name: 'Synology SA6400 NAS',
      region: 'CN',
      ip_address: '192.168.1.20',
      status: 'active',
      role: 'client',
      roles: 'client,consumer',
      tags: 'nas',
      cpu_usage_pct: 9.1,
      memory_usage_pct: 31.0,
      disk_used_pct: 58.2,
      rtt_ms: 28.5,
      uptime_seconds: 1296000,
      os_name: 'DSM 7.2',
      architecture: 'x86_64',
      agent_version: '0.2.0',
      last_heartbeat_at: '2026-12-05T03:00:00Z',
    },
  ]

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url || '/', 'http://127.0.0.1')
    const p = url.pathname

    const sendJson = (code, data, extraHeaders = {}) => {
      res.writeHead(code, { 'Content-Type': 'application/json; charset=utf-8', ...extraHeaders })
      res.end(JSON.stringify(data))
    }

    if (p === '/health') {
      return sendJson(200, {
        status: 'healthy',
        release: {
          release_id: '20261205.0053.1',
          schema_revision: '20261205_0053',
          git_commit: 'local-smoke',
          runtime_source_sha256: 'a'.repeat(64),
          process_started_at: '2026-12-05T03:00:00+00:00',
          deployed_at: '2026-12-05T03:00:00Z',
        },
      })
    }

    if (p === '/api/auth/status') {
      return sendJson(200, { initialized: true })
    }
    if (p === '/api/auth/login' && req.method === 'POST') {
      authed = true
      return sendJson(200, { authenticated: true, username: 'admin', role: 'platform_admin', session_id: 'smoke-1' })
    }
    if (p === '/api/auth/logout' && req.method === 'POST') {
      authed = false
      return sendJson(200, { ok: true })
    }
    if (p === '/api/auth/session') {
      if (!authed) return sendJson(401, { detail: 'Unauthorized' })
      return sendJson(200, { authenticated: true, username: 'admin', role: 'platform_admin', session_id: 'smoke-1' })
    }

    if (p.startsWith('/api/')) {
      if (!authed) return sendJson(401, { detail: 'Unauthorized' })
      if (p === '/api/relays') {
        return sendJson(200, {
          summary: {
            total_relays: 17,
            online_relays: 17,
            schedulable_relays: drained ? 16 : 17,
            drained_relays: drained ? 1 : 0,
            active_sessions: 1,
            aggregate_ewma_mbps: 1245.5,
          },
          policy: {
            default_provider_parallelism_cap: 4,
            default_max_providers: 8,
            default_tail_mirror_ratio: 0.1,
            global_rate_limit_mbps: null,
          },
          relays: [
            {
              node_id: 'fs-fr-ovh-rbx',
              name: 'OVH Roubaix',
              region: 'FR',
              status: 'active',
              tier: 0,
              premium: false,
              heartbeat_online: true,
              storage_pool_authorized: true,
              data_plane_healthy: true,
              provider_status: 'healthy',
              relay_drained: drained,
              env_excluded: false,
              effective_excluded: drained,
              relay_drain_reason: drained ? '控制台手动摘除' : null,
              relay_parallelism_cap: 4,
              effective_parallelism_cap: 4,
              relay_rate_limit_mbps: null,
              active_sessions: 1,
              ewma_mbps: 185.2,
            },
          ],
        })
      }
      if (p === '/api/relays/fs-fr-ovh-rbx/drain' && req.method === 'POST') {
        drained = true
        return sendJson(200, { relay_id: 'fs-fr-ovh-rbx', relay_drained: true })
      }
      if (p === '/api/relays/fs-fr-ovh-rbx/undrain' && req.method === 'POST') {
        drained = false
        return sendJson(200, { relay_id: 'fs-fr-ovh-rbx', relay_drained: false })
      }
      if (p === '/api/relays/events') {
        return sendJson(200, {
          events: [
            {
              id: 1,
              event_id: 'evt-1',
              event_type: 'client_command_finished',
              severity: 'info',
              source: 'node:fs-cn-synology-sa6400',
              target: 'cmd-init-1',
              payload: { kind: 'status', status: 'done' },
              created_at: '2026-12-05T02:00:01Z',
            },
          ],
        })
      }
      if (p === '/api/relay-v2/sessions') {
        return sendJson(200, {
          sessions: [
            {
              transfer_id: 'r2_smoke001',
              file_name: 'backup-1gib.tar',
              size_bytes: 1073741824,
              total_chunks: 128,
              uploader_node_id: 'fs-cn-synology-sa6400',
              target_node_id: 'fs-test-client-local',
              provider_ids: ['fs-fr-ovh-rbx'],
              avg_mbps: 185.2,
              status: 'streaming',
              created_at: '2026-12-05T03:00:00Z',
            },
          ],
        })
      }
      if (p === '/api/relay-v2/transfers') {
        return sendJson(200, {
          transfers: [
            {
              fetch_id: 'r2f_001',
              transfer_job_id: 'r2f_001',
              file_name: 'backup-1gib.tar',
              source_node_id: 'fs-cn-synology-sa6400',
              target_node_id: 'fs-test-client-local',
              size_bytes: 1073741824,
              status: 'sending',
            },
          ],
        })
      }
      if (p === '/api/clients') {
        return sendJson(200, {
          clients: [
            {
              node_id: 'fs-cn-synology-sa6400',
              name: 'Synology SA6400 NAS',
              is_nas: true,
              consumer_online: true,
              receive_paused: false,
              command_poller_online: true,
              last_consumer_poll_at: '2026-12-05T03:00:00Z',
              allowed_commands: ['pause_receive', 'resume_receive', 'send', 'set_limits', 'status'],
              allowed_client_actions: ['relay_drain', 'relay_undrain', 'transfer'],
              last_status_command: commands[0],
            },
          ],
        })
      }
      if (p === '/api/clients/fs-cn-synology-sa6400/commands' && req.method === 'GET') {
        return sendJson(200, commands)
      }
      if (p === '/api/clients/fs-cn-synology-sa6400/commands' && req.method === 'POST') {
        const next = {
          id: `cmd-${commands.length + 1}`,
          node_id: 'fs-cn-synology-sa6400',
          kind: 'status',
          args: {},
          status: 'queued',
          created_by: 'admin',
          created_at: '2026-12-05T03:01:00Z',
        }
        commands = [next, ...commands]
        return sendJson(201, next)
      }
      if (p === '/api/nodes/' || p === '/api/nodes') {
        return sendJson(200, nodes)
      }
      const nodeMatch = p.match(/^\/api\/nodes\/([^/]+)$/)
      if (nodeMatch) {
        const found = nodes.find((n) => n.node_id === decodeURIComponent(nodeMatch[1]))
        return found ? sendJson(200, found) : sendJson(404, { detail: 'Not found' })
      }
      if (p.endsWith('/history')) {
        return sendJson(200, { samples: [{ observed_at: '2026-12-05T03:00:00Z', rtt_ms: 42.3 }] })
      }
      if (p.endsWith('/exec') && req.method === 'GET') {
        return sendJson(200, [
          {
            task_id: 'rex-1',
            command: 'uptime',
            status: 'succeeded',
            exit_code: 0,
            stdout: '03:00:00 up 10 days, load average: 0.12, 0.15, 0.14',
            stderr: '',
            created_at: '2026-12-05T03:00:00Z',
          },
        ])
      }
      return sendJson(200, {})
    }

    // Static dist serving with SPA fallback
    const rel = p === '/' ? 'index.html' : p.replace(/^\/+/, '')
    let target = path.join(distDir, rel)
    if (!target.startsWith(distDir) || !fs.existsSync(target) || fs.statSync(target).isDirectory()) {
      target = path.join(distDir, 'index.html')
    }
    const ext = path.extname(target)
    res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream' })
    fs.createReadStream(target).pipe(res)
  })

  return server
}

async function run() {
  if (!fs.existsSync(path.join(distDir, 'index.html'))) {
    throw new Error(`dist/index.html missing at ${distDir}; run npm run build first`)
  }
  const server = createMockServer()
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  const { port } = server.address()
  const baseUrl = `http://127.0.0.1:${port}`

  const browser = await chromium.launch({ headless: true })
  const viewports = [
    { name: 'desktop-1440', width: 1440, height: 900 },
    { name: 'mobile-390', width: 390, height: 844 },
  ]
  const authedRoutes = [
    { path: '/', expectText: '主节点与中继流量总览' },
    { path: '/nodes', expectText: 'OVH Roubaix' },
    { path: '/nodes/fs-fr-ovh-rbx', expectText: '实时遥测' },
    { path: '/traffic', expectText: '全局并发与限速策略' },
    { path: '/nas', expectText: 'Synology SA6400 NAS' },
    { path: '/ops', expectText: 'fogagent 远程执行' },
    { path: '/account', expectText: '修改管理员密码' },
  ]

  const failures = []
  try {
    for (const vp of viewports) {
      await fetch(`${baseUrl}/api/auth/logout`, { method: 'POST' })
      const ctx = await browser.newContext({ viewport: { width: vp.width, height: vp.height } })
      const page = await ctx.newPage()
      const consoleErrors = []
      const pageErrors = []
      let loggedIn = false
      page.on('console', (msg) => {
        if (msg.type() !== 'error') return
        const txt = msg.text()
        // Expected unauthenticated /api/auth/session probe returns 401 on /login
        if (!loggedIn && txt.includes('status of 401')) return
        consoleErrors.push(txt)
      })
      page.on('pageerror', (err) => pageErrors.push(String(err)))

      // 1. Check /login unauthenticated
      await page.goto(`${baseUrl}/login`, { waitUntil: 'networkidle' })
      await page.waitForSelector('button[type="submit"]')
      const loginOverflow = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      }))
      console.log(
        `[${vp.name}] /login scrollWidth=${loginOverflow.scrollWidth} innerWidth=${loginOverflow.innerWidth}`,
      )
      if (loginOverflow.scrollWidth > loginOverflow.innerWidth) {
        failures.push(`[${vp.name}] /login horizontal overflow: ${JSON.stringify(loginOverflow)}`)
      }

      // 2. Log in via password form
      await page.fill('input[autocomplete="username"]', 'admin')
      await page.fill('input[type="password"]', 'test-pass-1234')
      await Promise.all([
        page.waitForURL((u) => new URL(u).pathname === '/'),
        page.click('button[type="submit"]'),
      ])
      loggedIn = true

      // 3. Visit every authenticated route
      for (const route of authedRoutes) {
        await page.goto(`${baseUrl}${route.path}`, { waitUntil: 'networkidle' })
        await page.waitForFunction(
          (text) => document.body && document.body.innerText.includes(text),
          route.expectText,
          { timeout: 8000 },
        )
        // Exercise live interactive controls on /traffic and /nas
        if (route.path === '/traffic') {
          await page.click('button:has-text("摘除")')
          await page.waitForSelector('button:has-text("恢复调度")')
          await page.click('button:has-text("恢复调度")')
          await page.waitForSelector('button:has-text("摘除")')
        }
        if (route.path === '/nas') {
          await page.click('button:has-text("获取状态")')
          await page.waitForFunction(() => document.body.innerText.includes('已下发指令 status'))
        }
        const metrics = await page.evaluate(() => ({
          scrollWidth: document.documentElement.scrollWidth,
          innerWidth: window.innerWidth,
          bodyLen: (document.body?.innerText || '').trim().length,
        }))
        console.log(
          `[${vp.name}] ${route.path} OK (len=${metrics.bodyLen}, scrollWidth=${metrics.scrollWidth}, innerWidth=${metrics.innerWidth})`,
        )
        if (metrics.scrollWidth > metrics.innerWidth) {
          failures.push(`[${vp.name}] ${route.path} horizontal overflow: ${JSON.stringify(metrics)}`)
        }
      }

      if (consoleErrors.length) failures.push(`[${vp.name}] console errors: ${consoleErrors.join('; ')}`)
      if (pageErrors.length) failures.push(`[${vp.name}] page errors: ${pageErrors.join('; ')}`)
      await ctx.close()
    }
  } finally {
    await browser.close()
    server.close()
  }

  if (failures.length) {
    console.error('PLAYWRIGHT SMOKE FAILURES:\n' + failures.join('\n'))
    process.exit(1)
  }
  console.log('PLAYWRIGHT_SMOKE_ALL_OK (1440px & 390px, 8 routes x 2 viewports = 16 checks passed)')
}

run().catch((err) => {
  console.error(err)
  process.exit(1)
})
