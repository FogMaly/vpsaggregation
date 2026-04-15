import { createRouter, createWebHistory } from 'vue-router'

const routes = [
  {
    path: '/',
    name: 'Dashboard',
    component: () => import('../views/Dashboard.vue')
  },
  {
    path: '/nodes',
    name: 'Nodes',
    component: () => import('../views/Nodes.vue')
  },
  {
    path: '/access',
    name: 'Access',
    component: () => import('../views/Access.vue')
  }
]

const router = createRouter({
  history: createWebHistory(),
  routes
})

export default router
