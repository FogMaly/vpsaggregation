<script setup>
import { computed, onBeforeUnmount, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ADMIN_SESSION_EXPIRED_EVENT } from '@/api/auth'
import AppShell from '@/components/AppShell.vue'

const route = useRoute()
const router = useRouter()
const useShell = computed(() => !route.meta?.authLayout)

function handleExpired() {
  if (route.name === 'Login') return
  router.replace({
    name: 'Login',
    query: route.fullPath === '/' ? undefined : { redirect: route.fullPath },
  })
}

onMounted(() => {
  window.addEventListener(ADMIN_SESSION_EXPIRED_EVENT, handleExpired)
})

onBeforeUnmount(() => {
  window.removeEventListener(ADMIN_SESSION_EXPIRED_EVENT, handleExpired)
})
</script>

<template>
  <AppShell v-if="useShell">
    <router-view />
  </AppShell>
  <router-view v-else />
</template>
