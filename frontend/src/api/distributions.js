import { createAdminApiClient } from '@/api/auth'

const client = createAdminApiClient({ timeout: 30000 })

export const listDistributions = async (params = {}) => (
  await client.get('/distributions', { params })
).data

export const getDistributionReadiness = async (nodeId) => (
  await client.get('/distributions/readiness', { params: nodeId ? { node_id: nodeId } : {} })
).data

export const previewDistribution = async (payload) => (
  await client.post('/distributions/preview', payload)
).data

export const createDistribution = async (payload) => (
  await client.post('/distributions', payload)
).data

export const getDistribution = async (taskId) => (
  await client.get(`/distributions/${encodeURIComponent(taskId)}`)
).data

export const getDistributionProgress = async (taskId) => (
  await client.get(`/distributions/${encodeURIComponent(taskId)}/progress`)
).data
