import axios from 'axios'

export const ADMIN_SESSION_EXPIRED_EVENT = 'vpsagg:admin-session-expired'
export const ADMIN_SESSION_UPDATED_EVENT = 'vpsagg:admin-session-updated'
export const ADMIN_AUTH_STATE_UPDATED_EVENT = 'vpsagg:admin-auth-state-updated'
export const ADMIN_AUTH_STATES = Object.freeze({
  UNKNOWN: 'unknown',
  CHECKING: 'checking',
  AUTHENTICATED: 'authenticated',
  ANONYMOUS: 'anonymous',
  TRANSIENT_ERROR: 'transient_error',
})

const ADMIN_CLIENT_INSTALLED = Symbol('vpsaggAdminInterceptorsInstalled')
const apiBaseURL = import.meta.env.VITE_API_BASE_URL || `${import.meta.env.BASE_URL.replace(/\/$/, '')}/api`
const authClient = axios.create({
  baseURL: apiBaseURL,
  timeout: 10000,
  withCredentials: true,
})

let authState = ADMIN_AUTH_STATES.UNKNOWN
let sessionAuthenticated = false
let sessionUsername = ''
let sessionId = ''
let sessionReadPromise = null

function dispatchWindowEvent(name, detail) {
  if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent(name, { detail }))
}

function updateAuthState(state) {
  authState = state
  dispatchWindowEvent(ADMIN_AUTH_STATE_UPDATED_EVENT, {
    state,
    has_session: Boolean(sessionAuthenticated),
  })
}

function normalizeSession(payload) {
  if (!payload || typeof payload !== 'object' || payload.authenticated === false) return null
  const username = String(payload.username || '').trim()
  if (!username) return null
  return {
    authenticated: true,
    username,
    role: payload.role || 'platform_admin',
    auth_method: payload.auth_method || 'cookie',
    session_id: payload.session_id || 'active',
    issued_at: payload.issued_at || null,
    expires_at: payload.expires_at || null,
  }
}

function acceptAdminSession(payload, { notify = false } = {}) {
  const session = normalizeSession(payload)
  if (!session) throw new Error('Invalid administrator session payload')
  sessionAuthenticated = true
  sessionUsername = session.username
  sessionId = session.session_id
  updateAuthState(ADMIN_AUTH_STATES.AUTHENTICATED)
  if (notify) dispatchWindowEvent(ADMIN_SESSION_UPDATED_EVENT, { session_id: sessionId })
  return session
}

function makeAnonymous({ expired = false } = {}) {
  sessionAuthenticated = false
  sessionUsername = ''
  sessionId = ''
  updateAuthState(ADMIN_AUTH_STATES.ANONYMOUS)
  if (expired) dispatchWindowEvent(ADMIN_SESSION_EXPIRED_EVENT, {})
}

export function getAdminAuthState() {
  return authState
}

export function getAdminSessionUser() {
  return sessionUsername
}

export function hasAdminSession() {
  return sessionAuthenticated
}

export function setAdminSession(payload) {
  return acceptAdminSession(payload, { notify: true })
}

export function clearAdminSession() {
  makeAnonymous({ expired: false })
}

export function notifyAdminSessionExpired() {
  makeAnonymous({ expired: true })
}

export async function bootstrapAdminSession() {
  if (authState === ADMIN_AUTH_STATES.UNKNOWN) {
    updateAuthState(ADMIN_AUTH_STATES.CHECKING)
  }
  try {
    const session = await getAdminSession()
    return { kind: 'authenticated', session }
  } catch (error) {
    if (error?.response?.status === 401) {
      makeAnonymous({ expired: false })
      return { kind: 'anonymous' }
    }
    updateAuthState(ADMIN_AUTH_STATES.TRANSIENT_ERROR)
    return { kind: 'transient_error', error }
  }
}

export const refreshAdminSession = bootstrapAdminSession

export function installAdminApiInterceptors(client) {
  if (!client || client[ADMIN_CLIENT_INSTALLED]) return client
  client[ADMIN_CLIENT_INSTALLED] = true
  client.defaults.withCredentials = true
  client.interceptors.response.use(
    (response) => response,
    (error) => {
      if (error?.response?.status === 401) {
        const hadSession = sessionAuthenticated
        makeAnonymous({ expired: hadSession })
      }
      return Promise.reject(error)
    },
  )
  return client
}

export function createAdminApiClient(options = {}) {
  const client = axios.create({
    baseURL: apiBaseURL,
    timeout: 10000,
    withCredentials: true,
    ...options,
  })
  return installAdminApiInterceptors(client)
}

export async function getAdminAuthStatus() {
  const { data } = await authClient.get('/auth/status')
  return data
}

export async function initializeAdmin(payload) {
  const { data } = await authClient.post('/auth/initialize', payload)
  return acceptAdminSession(data, { notify: true })
}

export async function loginAdmin(payload) {
  const { data } = await authClient.post('/auth/login', payload)
  return acceptAdminSession(data, { notify: true })
}

export async function getAdminSession() {
  if (sessionReadPromise) return sessionReadPromise
  sessionReadPromise = (async () => {
    try {
      const { data } = await authClient.get('/auth/session')
      return acceptAdminSession(data)
    } finally {
      sessionReadPromise = null
    }
  })()
  return sessionReadPromise
}

export async function changeAdminPassword(currentPassword, newPassword) {
  const { data } = await authClient.post('/auth/change-password', {
    current_password: currentPassword,
    new_password: newPassword,
  })
  makeAnonymous({ expired: false })
  return data
}

export async function logoutAdmin() {
  try {
    await authClient.post('/auth/logout')
  } finally {
    makeAnonymous({ expired: false })
  }
}

export async function verifyAdminSession() {
  try {
    await getAdminSession()
    return true
  } catch (error) {
    if (error?.response?.status === 401) return false
    throw error
  }
}
