<template>
  <router-view v-if="route.meta.authLayout" />
  <AppShell v-else>
    <router-view />
  </AppShell>
  <div v-if="authState === ADMIN_AUTH_STATES.TRANSIENT_ERROR" class="fixed inset-x-3 bottom-3 z-[110] mx-auto max-w-xl rounded-md border border-amber-300 bg-amber-50 px-4 py-3 text-center text-sm font-medium text-amber-900 shadow-lg dark:border-amber-500/30 dark:bg-[#2a2112] dark:text-amber-200" role="status">
    与控制面连接暂时中断。当前页面和登录状态已保留，恢复网络后会自动重试。
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppShell from '@/components/AppShell.vue'
import {
  ADMIN_AUTH_STATES,
  ADMIN_AUTH_STATE_UPDATED_EVENT,
  ADMIN_SESSION_EXPIRED_EVENT,
  getAdminAuthState,
  refreshAdminSession,
} from '@/api/auth'
import { useThemeStore } from '@/stores/themeStore'

const route = useRoute()
const router = useRouter()
const themeStore = useThemeStore()
const authState = ref(getAdminAuthState())
themeStore.initializeTheme()

function handleSessionExpired() {
  if (route.name !== 'Login') {
    router.replace({ name: 'Login', query: { redirect: route.fullPath } })
  }
}

function handleAuthStateUpdated(event) {
  authState.value = event?.detail?.state || getAdminAuthState()
}

function retryTransientSession() {
  if (getAdminAuthState() === ADMIN_AUTH_STATES.TRANSIENT_ERROR) {
    void refreshAdminSession()
  }
}

function handleVisibilityChange() {
  if (document.visibilityState === 'visible') retryTransientSession()
}

onMounted(() => {
  window.addEventListener(ADMIN_SESSION_EXPIRED_EVENT, handleSessionExpired)
  window.addEventListener(ADMIN_AUTH_STATE_UPDATED_EVENT, handleAuthStateUpdated)
  window.addEventListener('online', retryTransientSession)
  document.addEventListener('visibilitychange', handleVisibilityChange)
})

onBeforeUnmount(() => {
  window.removeEventListener(ADMIN_SESSION_EXPIRED_EVENT, handleSessionExpired)
  window.removeEventListener(ADMIN_AUTH_STATE_UPDATED_EVENT, handleAuthStateUpdated)
  window.removeEventListener('online', retryTransientSession)
  document.removeEventListener('visibilitychange', handleVisibilityChange)
})
</script>

<style>
#app {
  width: 100%;
  min-height: 100vh;
}
</style>
