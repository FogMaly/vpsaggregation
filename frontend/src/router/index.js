import { createRouter, createWebHistory } from 'vue-router'
import {
  ADMIN_AUTH_STATES,
  bootstrapAdminSession,
  getAdminAuthState,
} from '@/api/auth'
import { sanitizeRedirectPath } from '@/utils/safeRedirect'

const routes = [
  {
    path: '/login',
    name: 'Login',
    component: () => import('../views/Login.vue'),
    meta: { authLayout: true, public: true },
  },
  {
    path: '/',
    name: 'Dashboard',
    component: () => import('../views/Dashboard.vue'),
  },
  {
    path: '/nodes',
    name: 'Nodes',
    component: () => import('../views/Nodes.vue'),
  },
  {
    path: '/nodes/:node_id',
    name: 'NodeDetail',
    component: () => import('../views/NodeDetail.vue'),
  },
  {
    path: '/user-access',
    redirect: '/access',
  },
  {
    path: '/users',
    redirect: '/access',
  },
  {
    path: '/consumers',
    redirect: '/access',
  },
  {
    path: '/capabilities',
    name: 'Capabilities',
    component: () => import('../views/ResourcePools.vue'),
  },
  {
    path: '/resource-pools',
    redirect: '/capabilities',
  },
  {
    path: '/providers',
    redirect: '/storage',
  },
  {
    path: '/routes',
    name: 'Routes',
    component: () => import('../views/Transfers.vue'),
  },
  {
    path: '/distributions',
    name: 'Distributions',
    component: () => import('../views/Distributions.vue'),
  },
  {
    path: '/transfers',
    redirect: '/routes',
  },
  {
    path: '/storage',
    name: 'Storage',
    component: () => import('../views/Storage.vue'),
  },
  {
    path: '/access',
    name: 'Access',
    component: () => import('../views/Access.vue'),
  },
  {
    path: '/network/routes',
    name: 'NetworkRoutes',
    component: () => import('../views/NetworkRoutes.vue'),
  },
  {
    path: '/account/security',
    name: 'AccountSecurity',
    component: () => import('../views/AccountSecurity.vue'),
  },
  {
    path: '/settings/network-domain',
    name: 'NetworkDomain',
    component: () => import('../views/NetworkDomain.vue'),
  },
]

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes,
})

async function resolveAuthState() {
  const current = getAdminAuthState()
  if ([ADMIN_AUTH_STATES.AUTHENTICATED, ADMIN_AUTH_STATES.ANONYMOUS].includes(current)) {
    return current
  }
  const outcome = await bootstrapAdminSession()
  if (outcome.kind === 'authenticated') return ADMIN_AUTH_STATES.AUTHENTICATED
  if (outcome.kind === 'anonymous') return ADMIN_AUTH_STATES.ANONYMOUS
  return ADMIN_AUTH_STATES.TRANSIENT_ERROR
}

router.beforeEach(async (to) => {
  const state = await resolveAuthState()
  if (to.meta.public) {
    if (state === ADMIN_AUTH_STATES.AUTHENTICATED) {
      return sanitizeRedirectPath(to.query.redirect)
    }
    return true
  }

  if (state === ADMIN_AUTH_STATES.ANONYMOUS) {
    return {
      name: 'Login',
      query: to.fullPath === '/' ? undefined : { redirect: to.fullPath },
    }
  }
  return true
})

export default router
