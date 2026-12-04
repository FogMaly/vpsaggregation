import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const baseURL = process.env.VPSAGG_UI_BASE_URL || 'http://127.0.0.1:34012'
const browser = await chromium.launch({ headless: true })
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
  let mfaPayload = null
  let cookieMode = false
  let authenticated = false
  let raceEnabled = false
  let refreshCount = 0
  const protectedAttempts = new Map()
  await context.route('**/api/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname.replace(/^\/api/, '')
    cookieMode ||= request.headers()['x-vpsagg-session-mode'] === 'cookie'
    if (path === '/auth/status') {
      return route.fulfill({ json: { initialized: true, bootstrap_available: true, oidc_available: false } })
    }
    if (path === '/auth/login/password') {
      return route.fulfill({ json: {
        mfa_required: true,
        challenge_token: 'challenge-token-that-is-long-enough-for-review',
        challenge_expires_at: '2026-07-21T23:05:00Z',
        session: null,
      } })
    }
    if (path === '/auth/login/mfa') {
      mfaPayload = request.postDataJSON()
      authenticated = true
      return route.fulfill({ json: {
        access_token: '',
        token_type: 'bearer',
        expires_in: 43200,
        username: 'fogmaly',
        role: 'platform_admin',
        session_id: 'session-review',
        mfa: true,
        step_up: false,
      } })
    }
    if (path === '/auth/session' && authenticated) {
      return route.fulfill({ json: {
        authenticated: true,
        username: 'fogmaly',
        role: 'platform_admin',
        permissions: ['account:self'],
        session_id: 'session-review',
        mfa: true,
        step_up: false,
        auth_method: 'password_totp',
      } })
    }
    if (path === '/auth/refresh' && authenticated) {
      refreshCount += 1
      return route.fulfill({ json: {
        access_token: '',
        token_type: 'bearer',
        expires_in: 900,
        username: 'fogmaly',
        role: 'platform_admin',
        session_id: 'session-review',
        mfa: true,
        step_up: false,
      } })
    }
    if (raceEnabled && ['/resource-pools/', '/nodes/'].includes(path)) {
      const attempt = (protectedAttempts.get(path) || 0) + 1
      protectedAttempts.set(path, attempt)
      if (attempt === 1) {
        await new Promise((resolve) => setTimeout(resolve, path === '/nodes/' ? 250 : 20))
        return route.fulfill({ status: 401, json: { detail: 'Invalid or missing credentials' } })
      }
      return route.fulfill({ json: [] })
    }
    return route.fulfill({ status: 404, json: { detail: `Unhandled ${path}` } })
  })

  const page = await context.newPage()
  await page.goto(`${baseURL}/login`, { waitUntil: 'domcontentloaded' })
  await page.getByLabel('管理员用户名').fill('fogmaly')
  await page.getByLabel('管理员密码').fill('owner-password')
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.getByRole('heading', { name: '完成安全验证' }).waitFor()
  assert.equal(await page.getByText('第二验证因素（可选）').count(), 0)
  assert.equal(await page.getByText('不使用', { exact: true }).count(), 0)
  assert.equal(await page.evaluate(() => sessionStorage.getItem('__vpsagg_admin_session_token')), null)

  await page.getByLabel('6 位动态验证码').fill('123456')
  await page.getByRole('button', { name: '验证并登录' }).click()
  await page.waitForURL(`${baseURL}/`)
  assert.deepEqual(mfaPayload, {
    challenge_token: 'challenge-token-that-is-long-enough-for-review',
    totp_code: '123456',
  })
  assert.equal(await page.evaluate(() => sessionStorage.getItem('__vpsagg_admin_session_token')), null)
  assert.equal(cookieMode, true)
  assert.equal(await page.evaluate(() => localStorage.getItem('user')), null)

  raceEnabled = true
  await page.getByLabel('主导航').getByRole('link', { name: '资源能力' }).click()
  await page.getByRole('heading', { name: '资源能力', exact: true }).waitFor()
  await page.getByText('0 / 0 个资源池').waitFor()
  await new Promise((resolve) => setTimeout(resolve, 600))
  assert.equal(refreshCount, 1, 'parallel stale 401 responses must share one Refresh rotation')
  assert.equal(protectedAttempts.get('/resource-pools/'), 2)
  assert.equal(protectedAttempts.get('/nodes/'), 2)
  console.log('Login session browser checks passed')
} finally {
  await browser.close()
}
