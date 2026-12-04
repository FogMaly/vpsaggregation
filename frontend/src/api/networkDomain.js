import { createAdminApiClient } from '@/api/auth'

const client = createAdminApiClient({ timeout: 12000 })

async function sha256Hex(value) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value))
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, '0')).join('')
}

export async function getNetworkDomainStatus() {
  const { data } = await client.get('/network-domain')
  return data
}

export async function preflightNetworkDomain(payload) {
  const { data } = await client.post('/network-domain/preflight', payload)
  return data
}

export async function saveNetworkDomainDraft(payload, currentStatus) {
  const expectedRevision = currentStatus?.revision ?? null
  const { data } = await client.put('/network-domain/draft', {
    ...payload,
    expected_revision: expectedRevision,
  })
  return data
}

export async function saveCloudflareCredential(apiToken, currentStatus) {
  if (!currentStatus?.desired_domain || !currentStatus?.revision) {
    throw new Error('请先保存 Cloudflare 域名草稿。')
  }
  const authMaterialSha256 = await sha256Hex(apiToken)
  const { data } = await client.put('/network-domain/cloudflare-credential', {
    api_token: apiToken,
    domain: currentStatus.desired_domain,
    expected_revision: currentStatus.revision,
    auth_material_sha256: authMaterialSha256,
  })
  return data
}

export async function getNetworkDomainDnsPlan() {
  const { data } = await client.get('/network-domain/dns-plan')
  return data
}

export async function applyNetworkDomainDns(idempotencyKey = `dns-${Date.now()}`) {
  const { data } = await client.post('/network-domain/dns-apply', {
    idempotency_key: idempotencyKey,
  })
  return data
}

export async function listNetworkDomainDnsMutations() {
  const { data } = await client.get('/network-domain/dns-mutations')
  return data
}

export async function reconcileNetworkDomainDnsMutation(mutationId) {
  const { data } = await client.post(
    `/network-domain/dns-mutations/${encodeURIComponent(mutationId)}/reconcile`,
    null,
    { timeout: 35000 },
  )
  return data
}

export async function activateNetworkDomain(idempotencyKey = `act-${Date.now()}`) {
  const { data } = await client.post(
    '/network-domain/activate',
    { idempotency_key: idempotencyKey },
    { timeout: 35000 },
  )
  return data
}

export async function reconcileNetworkDomainActivation(activationId) {
  const { data } = await client.post(
    `/network-domain/activations/${encodeURIComponent(activationId)}/reconcile`,
    null,
    { timeout: 35000 },
  )
  return data
}
