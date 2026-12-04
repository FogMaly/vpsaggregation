import axios from 'axios'
import { createAdminApiClient } from '@/api/auth'

const api = createAdminApiClient({ timeout: 15000 })
const rootBase = import.meta.env.BASE_URL.replace(/\/$/, '')

export async function getHealth() {
  const { data } = await axios.get(`${rootBase}/health`, { timeout: 8000 })
  return data
}

// -- Relays & Traffic Orchestration -------------------------------------------

export async function listRelays() {
  const { data } = await api.get('/relays')
  return data
}

export async function updateGlobalRelayPolicy(payload) {
  const { data } = await api.patch('/relays/policy', payload)
  return data
}

export async function drainRelay(relayId, reason = '') {
  const body = reason && reason.trim() ? { reason: reason.trim() } : {}
  const { data } = await api.post(`/relays/${encodeURIComponent(relayId)}/drain`, body)
  return data
}

export async function undrainRelay(relayId) {
  const { data } = await api.post(`/relays/${encodeURIComponent(relayId)}/undrain`)
  return data
}

export async function updateRelayNodePolicy(relayId, payload) {
  const { data } = await api.patch(`/relays/${encodeURIComponent(relayId)}/policy`, payload)
  return data
}

export async function listRelaySessions(params = {}) {
  const { data } = await api.get('/relay-v2/sessions', { params })
  return data
}

export async function listRelayTransfers(params = {}) {
  const { data } = await api.get('/relay-v2/transfers', { params })
  return data
}

export async function createRelayTransfer(payload) {
  const { data } = await api.post('/relay-v2/transfers', payload)
  return data
}

export async function listPlatformEvents(limit = 50) {
  const { data } = await api.get('/relays/events', { params: { limit } })
  return data
}

// -- Clients / NAS Mutual Control ---------------------------------------------

export async function listClients() {
  const { data } = await api.get('/clients')
  return data
}

export async function listClientCommands(nodeId, limit = 50) {
  const { data } = await api.get(`/clients/${encodeURIComponent(nodeId)}/commands`, {
    params: { limit },
  })
  return data
}

export async function createClientCommand(nodeId, kind, args = {}) {
  const { data } = await api.post(`/clients/${encodeURIComponent(nodeId)}/commands`, {
    kind,
    args,
  })
  return data
}

// -- Nodes & fogagent Remote Exec ---------------------------------------------

export async function listNodes(params = {}) {
  const { data } = await api.get('/nodes/', { params: { limit: 200, ...params } })
  return data
}

export async function getNode(nodeId) {
  const { data } = await api.get(`/nodes/${encodeURIComponent(nodeId)}`)
  return data
}

export async function getNodeHistory(nodeId, hours = 24) {
  const { data } = await api.get(`/nodes/${encodeURIComponent(nodeId)}/history`, {
    params: { hours },
  })
  return data
}

export async function approveNode(nodeId) {
  const { data } = await api.post(`/nodes/${encodeURIComponent(nodeId)}/approve`)
  return data
}

export async function resetNodeToken(nodeId) {
  const { data } = await api.post(`/nodes/${encodeURIComponent(nodeId)}/token`)
  return data.token
}

export async function listExecTasks(nodeId, limit = 20) {
  const { data } = await api.get(`/nodes/${encodeURIComponent(nodeId)}/exec`, {
    params: { limit },
  })
  return data
}

export async function createExecTask(nodeId, command, timeoutSeconds = 30) {
  const { data } = await api.post(`/nodes/${encodeURIComponent(nodeId)}/exec`, {
    command,
    timeout_seconds: Number(timeoutSeconds) || 30,
  })
  return data
}
