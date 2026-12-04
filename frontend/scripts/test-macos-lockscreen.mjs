import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const baseURL = process.env.VPSAGG_UI_BASE_URL || 'http://127.0.0.1:4179'
const browser = await chromium.launch({ headless: true })

try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const pageErrors = []
  const externalRequests = []

  const page = await context.newPage()
  page.on('pageerror', (err) => pageErrors.push(String(err)))
  page.on('request', (req) => {
    const url = req.url()
    if (!url.startsWith(baseURL) && !url.startsWith('data:')) {
      externalRequests.push(url)
    }
  })

  let loginAttempts = 0
  let authenticated = false

  await context.route('**/health', async (route) => {
    return route.fulfill({ status: 200, json: { status: 'healthy' } })
  })

  await context.route('**/api/**', async (route) => {
    const req = route.request()
    const path = new URL(req.url()).pathname.replace(/^\/api/, '')
    if (path === '/auth/status') {
      return route.fulfill({
        status: 200,
        headers: { 'Cache-Control': 'no-store' },
        json: { initialized: true, username: null, password_login_enabled: true },
      })
    }
    if (path === '/auth/session') {
      if (authenticated) {
        return route.fulfill({
          status: 200,
          json: {
            authenticated: true,
            username: 'owner',
            role: 'platform_admin',
            auth_method: 'cookie',
            session_id: 'sess-1',
          },
        })
      }
      return route.fulfill({ status: 401, json: { detail: 'Invalid or missing credentials' } })
    }
    if (path === '/auth/login') {
      loginAttempts += 1
      const body = req.postDataJSON()
      if (loginAttempts === 1) {
        return route.fulfill({ status: 401, json: { detail: 'Invalid username or password' } })
      }
      if (loginAttempts === 2) {
        return route.fulfill({
          status: 429,
          headers: { 'Retry-After': '2' },
          json: { detail: 'Too many failed login attempts; try again later' },
        })
      }
      if (body.username === 'owner' && body.password === 'CorrectPass#1') {
        authenticated = true
        return route.fulfill({
          status: 200,
          json: {
            authenticated: true,
            token_type: 'bearer',
            access_token: 'dummy',
            username: 'owner',
            role: 'platform_admin',
            session_id: 'sess-1',
            issued_at: new Date().toISOString(),
            expires_at: new Date(Date.now() + 3600_000).toISOString(),
            expires_in: 3600,
          },
        })
      }
      return route.fulfill({ status: 401, json: { detail: 'Invalid username or password' } })
    }
    return route.fulfill({ status: 200, json: [] })
  })

  // Open with malicious open-redirect query to test redirect sanitization
  await page.goto(`${baseURL}/login?redirect=//evil.example/phish`, { waitUntil: 'networkidle' })

  // 1. Verify macOS lockscreen clock, empty username (anti-enumeration), zero external requests
  const clockText = (await page.locator('.lock-clock').textContent())?.trim() || ''
  assert.match(clockText, /^\d{2}:\d{2}$/, `Expected HH:MM clock, got "${clockText}"`)
  const userInput = page.getByLabel('管理员用户名')
  assert.equal(await userInput.inputValue(), '', 'Username must NOT be prefilled')

  // 2. Test wallpaper switcher
  const wpBtn = page.locator('.menubar-pill')
  await wpBtn.click()
  assert.equal(await page.locator('.macos-lockscreen').getAttribute('data-wallpaper'), 'sonoma')
  await wpBtn.click()
  assert.equal(await page.locator('.macos-lockscreen').getAttribute('data-wallpaper'), 'midnight')
  await wpBtn.click()
  assert.equal(await page.locator('.macos-lockscreen').getAttribute('data-wallpaper'), 'sequoia')

  // 3. Wrong password -> uniform 401 message + password cleared
  await userInput.fill('owner')
  const passInput = page.getByLabel('管理员密码')
  await passInput.fill('WrongPass')
  await page.getByRole('button', { name: '解锁登录' }).click()
  await page.getByText('管理员账号或密码不正确。').waitFor()
  assert.equal(await passInput.inputValue(), '', 'Password input must clear after failed login')

  // 4. Trigger 429 -> lockout countdown banner + disabled submit
  await passInput.fill('WrongPass2')
  await page.getByRole('button', { name: '解锁登录' }).click()
  await page.getByText(/已触发防爆破保护/).waitFor()
  assert.equal(await passInput.isDisabled(), true, 'Inputs should be locked during 429 cooldown')

  // Wait for 2s cooldown to expire
  await page.waitForTimeout(2400)
  assert.equal(await passInput.isDisabled(), false, 'Inputs should re-enable after cooldown')

  // 5. Correct login -> open-redirect sanitized to `/` (never leaves origin)
  await passInput.fill('CorrectPass#1')
  await page.getByRole('button', { name: '解锁登录' }).click()
  await page.waitForURL(`${baseURL}/`)
  assert.equal(new URL(page.url()).origin, baseURL)

  // 6. Check mobile viewport layout has no horizontal overflow
  await context.clearCookies()
  authenticated = false
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(`${baseURL}/login`, { waitUntil: 'networkidle' })
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)
  assert.equal(overflow, false, 'Mobile lockscreen must have zero horizontal overflow')

  assert.deepEqual(externalRequests, [], `Unexpected external requests: ${externalRequests.join(', ')}`)
  assert.deepEqual(pageErrors, [], `Page errors: ${pageErrors.join('; ')}`)
  console.log('macOS lockscreen Playwright UI & security checks PASSED')
} finally {
  await browser.close()
}
