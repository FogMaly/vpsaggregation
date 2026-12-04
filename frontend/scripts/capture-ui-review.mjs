import { chromium } from 'playwright'
import { mkdir } from 'node:fs/promises'

const baseURL = process.env.VPSAGG_UI_BASE_URL || 'http://127.0.0.1:34012'
const outputDir = process.env.VPSAGG_UI_OUTPUT || '/tmp/vpsagg-ui-review'
await mkdir(outputDir, { recursive: true })

const session = {
  authenticated: true,
  username: 'fogmaly',
  role: 'platform_admin',
  is_owner: true,
  privileged_approval_mode: 'single_owner',
  permissions: ['account:self', 'network:read', 'network:write'],
  session_id: 'review-session',
  mfa: true,
  step_up: false,
}
const domainStatus = {
  runtime_domain: 'control.old-example.net',
  runtime_login_url: 'https://control.old-example.net:8443',
  desired_domain: 'mesh.example.com',
  dns_provider: 'cloudflare',
  state: 'draft',
  revision: 3,
  automation_available: false,
  expected_target_ips: ['203.0.113.10'],
  credential_configured: true,
  credential_hint: '...A1b2',
  credential_zone: 'example.com',
  credential_saved_at: '2026-07-19T22:00:00Z',
  activation_blockers: ['受限权限部署助手尚未启用', '正式启用仍需唯一所有者完成 MFA、近期验证和本人确认'],
  updated_at: '2026-07-19T22:00:00Z',
  last_preflight: {
    domain: 'mesh.example.com',
    checked_at: '2026-07-19T22:00:00Z',
    addresses: ['203.0.113.10'],
    ready_for_draft: true,
    checks: [
      { key: 'domain_syntax', label: '域名格式', status: 'pass', detail: '域名格式可用于 DNS 和 TLS' },
      { key: 'dns_resolves', label: 'DNS 解析', status: 'pending', detail: '等待创建 A/AAAA 记录' },
      { key: 'public_target', label: '公网目标', status: 'pending', detail: '等待 DNS 记录' },
      { key: 'target_matches', label: '目标 VPS', status: 'pending', detail: '应指向控制面目标 203.0.113.10' },
      { key: 'tls_443', label: 'HTTPS / 443', status: 'pending', detail: 'DNS 指向公网目标后才能验证证书' },
      { key: 'cloudflare_proxy', label: 'Cloudflare 代理', status: 'manual', detail: '记录必须使用 DNS only（灰云）' },
    ],
  },
}

async function preparePage(browser, viewport, sessionOverride = {}) {
  const context = await browser.newContext({ viewport, colorScheme: 'light' })
  await context.route('**/api/auth/session', (route) => route.fulfill({
    json: { ...session, ...sessionOverride },
  }))
  await context.route('**/api/network-domain', (route) => route.fulfill({ json: domainStatus }))
  await context.route('**/api/network-domain/dns-plan', (route) => route.fulfill({
    json: {
      domain: 'mesh.example.com', zone: 'example.com', record_type: 'A',
      desired_content: '203.0.113.10', desired_proxied: false,
      observed: [], action: 'create', ready: true,
    },
  }))
  await context.route('**/api/network-domain/dns-mutations', (route) => route.fulfill({ json: [] }))
  await context.route('**/api/auth/mfa/totp/enroll', (route) => route.fulfill({
    json: {
      manual_entry_key: 'JBSWY3DPEHPK3PXPJBSWY3DP',
      provisioning_uri: 'otpauth://totp/VPSAggregation%3Aadmin?secret=JBSWY3DPEHPK3PXPJBSWY3DP&issuer=VPSAggregation&algorithm=SHA1&digits=6&period=30',
      expires_at: '2026-07-19T23:00:00Z',
    },
  }))
  return { context, page: await context.newPage() }
}

const browser = await chromium.launch({ headless: true })
try {
  for (const [label, viewport] of [
    ['desktop', { width: 1440, height: 1050 }],
    ['mobile', { width: 390, height: 844 }],
  ]) {
    const network = await preparePage(browser, viewport)
    await network.page.goto(`${baseURL}/settings/network-domain`, { waitUntil: 'domcontentloaded' })
    await network.page.getByRole('heading', { name: '网络域名', exact: true }).waitFor()
    await network.page.screenshot({ path: `${outputDir}/network-domain-${label}.png`, fullPage: true })
    await network.page.getByRole('heading', { name: 'Cloudflare 最小权限授权' }).scrollIntoViewIfNeeded()
    await network.page.screenshot({ path: `${outputDir}/network-credential-${label}.png` })
    await network.page.getByRole('heading', { name: '系统直接控制 DNS' }).scrollIntoViewIfNeeded()
    await network.page.screenshot({ path: `${outputDir}/network-dns-control-${label}.png` })
    await network.context.close()

    const account = await preparePage(browser, viewport)
    await account.page.goto(`${baseURL}/account/security`, { waitUntil: 'domcontentloaded' })
    await account.page.getByRole('heading', { name: '账号安全', exact: true }).waitFor()
    await account.page.screenshot({ path: `${outputDir}/account-security-${label}.png`, fullPage: true })
    await account.context.close()

    const enrollment = await preparePage(browser, viewport, { mfa: false, step_up: false })
    await enrollment.page.goto(`${baseURL}/account/security`, { waitUntil: 'domcontentloaded' })
    await enrollment.page.getByRole('heading', { name: '账号安全', exact: true }).waitFor()
    await enrollment.page.getByLabel('当前密码').first().fill('review-password')
    await enrollment.page.getByRole('button', { name: '设置验证器' }).click()
    await enrollment.page.getByAltText('用于设置双重验证的二维码').waitFor()
    await enrollment.page.screenshot({ path: `${outputDir}/account-enrollment-${label}.png`, fullPage: true })
    await enrollment.context.close()
  }
} finally {
  await browser.close()
}

console.log(outputDir)
