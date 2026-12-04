import { createAdminApiClient } from '@/api/auth'

const client = createAdminApiClient({ timeout: 10000 })

export async function listNodes(params = {}) {
  const { data } = await client.get('/nodes/', { params })
  return data
}

export async function getNode(nodeId) {
  const { data } = await client.get(`/nodes/${nodeId}`)
  return data
}

export async function getNodeHistory(nodeId, hours = 24) {
  const { data } = await client.get(`/nodes/${encodeURIComponent(nodeId)}/history`, { params: { hours } })
  return data
}

export async function createNode(payload) {
  const { data } = await client.post('/nodes/', payload)
  return data
}

export async function updateNode(nodeId, payload, options = {}) {
  const headers = options.idempotencyKey ? { 'Idempotency-Key': options.idempotencyKey } : undefined
  const { data } = await client.patch(`/nodes/${nodeId}`, payload, { headers })
  return data
}

export async function updateNodeControlPolicy(nodeId, payload) {
  const { data } = await client.patch(`/nodes/${nodeId}/control-policy`, payload)
  return data
}

export async function resetNodeToken(nodeId) {
  const { data } = await client.post(`/nodes/${nodeId}/token`)
  return data.token
}

export async function approveNode(nodeId) {
  const { data } = await client.post(`/nodes/${nodeId}/approve`)
  return data
}

export async function deleteNode(nodeId) {
  await client.delete(`/nodes/${nodeId}`)
}

export async function createExecTask(nodeId, payload) {
  const { data } = await client.post(`/nodes/${nodeId}/exec`, payload)
  return data
}

export async function upgradeNodeAgent(nodeId) {
  const { data } = await client.post(`/nodes/${nodeId}/upgrade-agent`)
  return data
}

export async function listExecTasks(nodeId, params = {}) {
  const { data } = await client.get(`/nodes/${nodeId}/exec`, { params })
  return data
}

export async function getProviderProfile(providerId) {
  const { data } = await client.get(`/providers/${providerId}/profile`)
  return data
}

export async function listFileManifests(params = {}) {
  const { data } = await client.get('/files/manifests', { params })
  return data
}

export async function getFileManifest(contentHash) {
  const { data } = await client.get(`/files/${encodeURIComponent(contentHash)}/manifest`)
  return data
}

export async function listFileProviders(contentHash, params = {}) {
  const { data } = await client.get(`/files/${encodeURIComponent(contentHash)}/providers`, { params })
  return data
}

export async function grantFileNodeAccess(contentHash, consumerId) {
  const { data } = await client.post(
    `/files/${encodeURIComponent(contentHash)}/access/grants`,
    { consumer_id: consumerId },
  )
  return data
}

export async function revokeFileNodeAccess(contentHash, consumerId) {
  const { data } = await client.post(
    `/files/${encodeURIComponent(contentHash)}/access/grants/${encodeURIComponent(consumerId)}/revoke`,
    {},
  )
  return data
}

export async function getStorageOverview(params = {}) {
  const { data } = await client.get('/files/storage/overview', { params })
  return data
}

export async function getStorageBackend() {
  const { data } = await client.get('/files/storage/backend')
  return data
}

export async function listRequestPlans(requestId, params = {}) {
  const { data } = await client.get(`/transfers/requests/${requestId}/plans`, { params })
  return Array.isArray(data) ? data.map(redactDownloadPlan) : []
}

export async function getTransferOverview(params = {}) {
  const { data } = await client.get('/transfers/overview', { params })
  return {
    ...data,
    recent_plans: Array.isArray(data?.recent_plans) ? data.recent_plans.map(redactDownloadPlan) : [],
  }
}

export async function retryDownloadPlan(planId) {
  const { data } = await client.post(`/transfers/plans/${planId}/retry`)
  return redactDownloadPlan(data)
}

export async function getDownloadPlan(planId) {
  const { data } = await client.get(`/transfers/plans/${encodeURIComponent(planId)}`)
  return redactDownloadPlan(data)
}

export async function listPlanChunks(planId) {
  const { data } = await client.get(`/transfers/plans/${encodeURIComponent(planId)}/chunks`)
  return data
}

export async function applyDownloadPlanAction(planId, action) {
  const { data } = await client.post(`/transfers/plans/${encodeURIComponent(planId)}/actions`, { action })
  return redactDownloadPlan(data)
}

function redactDownloadPlan(plan) {
  if (!plan || typeof plan !== 'object') return plan
  const { auth_tokens_json: _authTokens, ...safePlan } = plan
  return safePlan
}

export async function listResourcePools(params = {}) {
  const { data } = await client.get('/resource-pools/', { params })
  return data
}

export async function createResourcePool(payload) {
  const { data } = await client.post('/resource-pools/', payload)
  return data
}

export async function updateResourcePool(poolId, payload) {
  const { data } = await client.patch(`/resource-pools/${encodeURIComponent(poolId)}`, payload)
  return data
}

export async function deleteResourcePool(poolId) {
  await client.delete(`/resource-pools/${encodeURIComponent(poolId)}`)
}

export async function listResourcePoolMembers(poolId, params = {}) {
  const { data } = await client.get(`/resource-pools/${encodeURIComponent(poolId)}/members`, { params })
  return data
}

export async function upsertResourcePoolMember(poolId, nodeId, payload) {
  const { data } = await client.put(
    `/resource-pools/${encodeURIComponent(poolId)}/members/${encodeURIComponent(nodeId)}`,
    payload,
  )
  return data
}

export async function removeResourcePoolMember(poolId, nodeId) {
  await client.delete(`/resource-pools/${encodeURIComponent(poolId)}/members/${encodeURIComponent(nodeId)}`)
}

export async function listNodeCapabilities(nodeId, params = {}) {
  const { data } = await client.get(`/nodes/${encodeURIComponent(nodeId)}/capabilities`, { params })
  return data
}

export async function upsertNodeCapability(nodeId, capabilityType, capabilityKey, payload) {
  const { data } = await client.put(
    `/nodes/${encodeURIComponent(nodeId)}/capabilities/${encodeURIComponent(capabilityType)}/${encodeURIComponent(capabilityKey)}`,
    payload,
  )
  return data
}

export async function deleteNodeCapability(nodeId, capabilityType, capabilityKey) {
  await client.delete(
    `/nodes/${encodeURIComponent(nodeId)}/capabilities/${encodeURIComponent(capabilityType)}/${encodeURIComponent(capabilityKey)}`,
  )
}

export async function listStorageConnectors(params = {}) {
  const { data } = await client.get('/storage/connectors/', { params })
  return data
}

function connectorCredentialValues(credentials) {
  if (!credentials || typeof credentials !== 'object' || Array.isArray(credentials)) return {}
  const values = Object.fromEntries(
    Object.entries(credentials).filter(([, value]) => value !== null && value !== undefined && String(value).length > 0),
  )
  if ('username' in values) {
    values.username = values.username.trim()
    if (!values.username) delete values.username
  }
  return values
}

function normalizeConnectorEndpoint(value) {
  if (!value) return value
  try {
    const parsed = new URL(value)
    if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password || parsed.search || parsed.hash) {
      throw new Error('invalid-endpoint')
    }
    const path = parsed.pathname.replace(/\/+$/, '')
    return `${parsed.protocol.toLowerCase()}//${parsed.host}${path}`
  } catch {
    throw new Error('端点地址必须是无内嵌凭据、查询或片段的 HTTP(S) 地址。')
  }
}

function normalizedStorageConnectorPayload(payload) {
  const result = { ...payload }
  for (const key of ['name', 'bucket', 'region', 'node_id']) {
    if (typeof result[key] === 'string') result[key] = result[key].trim() || null
  }
  if (result.endpoint_url) result.endpoint_url = normalizeConnectorEndpoint(result.endpoint_url)
  if ('base_path' in result && result.base_path) {
    result.base_path = result.base_path.trim().replaceAll('\\', '/').split('/').filter(Boolean).join('/') || null
  }
  if (result.credentials) result.credentials = connectorCredentialValues(result.credentials)
  return result
}

export async function createStorageConnector(payload) {
  const { data } = await client.post('/storage/connectors/', normalizedStorageConnectorPayload(payload))
  return data
}

export async function updateStorageConnector(connectorId, payload) {
  const { data } = await client.patch(
    `/storage/connectors/${encodeURIComponent(connectorId)}`,
    normalizedStorageConnectorPayload(payload),
  )
  return data
}

export async function deleteStorageConnector(connectorId) {
  await client.delete(`/storage/connectors/${encodeURIComponent(connectorId)}`)
}

export async function testStorageConnector(connectorId) {
  try {
    const { data } = await client.post(`/storage/connectors/${encodeURIComponent(connectorId)}/test`)
    return data
  } catch (error) {
    const data = error?.response?.data
    if (data?.connector_id && data?.status) return data
    throw error
  }
}

export async function getOverlayHealth() {
  const { data } = await client.get('/overlay/health')
  return data
}

export async function listOverlayNodes() {
  const { data } = await client.get('/overlay/nodes')
  return data
}

export async function listNetworkIdentities(params = {}) {
  const { data } = await client.get('/network/identities', { params })
  return data
}

export async function revokeNetworkIdentity(identityId) {
  const { data } = await client.post(
    `/network/identities/${encodeURIComponent(identityId)}/revoke`,
    {},
  )
  return data
}
