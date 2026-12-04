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
    component: () => import('@/views/LoginView.vue'),
    meta: { authLayout: true, public: true, title: '登录' },
  },
  {
    path: '/',
    name: 'Overview',
    component: () => import('@/views/OverviewView.vue'),
    meta: { title: '运行总览' },
  },
  {
    path: '/nodes',
    name: 'Nodes',
    component: () => import('@/views/NodesView.vue'),
    meta: { title: '主要节点' },
  },
  {
    path: '/nodes/:nodeId',
    name: 'NodeDetail',
    component: () => import('@/views/NodeDetailView.vue'),
    meta: { title: '节点详情' },
  },
  {
    path: '/traffic',
    name: 'Traffic',
    component: () => import('@/views/TrafficView.vue'),
    meta: { title: '流量调配' },
  },
  {
    path: '/nas',
    name: 'Nas',
    component: () => import('@/views/NasView.vue'),
    meta: { title: 'NAS 接入' },
  },
  {
    path: '/ops',
    name: 'Ops',
    component: () => import('@/views/OpsView.vue'),
    meta: { title: '运维中心' },
  },
  {
    path: '/account',
    name: 'Account',
    component: () => import('@/views/AccountView.vue'),
    meta: { title: '账户安全' },
  },
  {
    path: '/:pathMatch(.*)*',
    redirect: '/',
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
