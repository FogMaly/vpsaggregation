import { createAdminApiClient } from '@/api/auth'

const client = createAdminApiClient({ timeout: 15000 })
const routeStates = new Set(['approved', 'withdrawn', 'rejected'])

export async function listNetworkRoutes(params = {}) {
  const { data } = await client.get('/network/routes', { params })
  return data
}

export async function listNetworkRouteMutations(params = {}) {
  const { data } = await client.get('/network/route-mutations', { params })
  return data
}

export async function getOverlayNodes() {
  const { data } = await client.get('/overlay/nodes')
  return data
}

export async function changeNetworkRouteState(route, state) {
  const routeId = String(route?.route_id || '').trim()
  if (!routeId || !routeStates.has(state)) {
    throw new Error('网络路由操作参数无效，未发送。')
  }
  const { data } = await client.post(
    `/network/routes/${encodeURIComponent(routeId)}/state`,
    { state },
    { timeout: 35000 },
  )
  return data
}

export async function reconcileNetworkRouteMutation(mutation) {
  const mutationId = String(mutation?.mutation_id || '').trim()
  if (!mutationId) throw new Error('路由对账操作缺少目标，未发送。')
  const { data } = await client.post(
    `/network/route-mutations/${encodeURIComponent(mutationId)}/reconcile`,
    null,
    { timeout: 35000 },
  )
  return data
}
