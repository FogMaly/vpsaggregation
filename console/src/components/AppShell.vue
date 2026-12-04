<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { getAdminSessionUser, logoutAdmin } from '@/api/auth'
import { getHealth } from '@/api/platform'
import { useThemeStore } from '@/stores/themeStore'

const route = useRoute()
const router = useRouter()
const theme = useThemeStore()

const drawerOpen = ref(false)
const healthStatus = ref('checking')
const releaseId = ref('')
const username = computed(() => getAdminSessionUser() || 'admin')

const navItems = [
  { label: '总览', to: '/', exact: true, desc: '在线中继与实时吞吐' },
  { label: '节点', to: '/nodes', desc: '控制机、中继与 NAS' },
  { label: '流量调配', to: '/traffic', desc: '摘除恢复、会话与限速' },
  { label: 'NAS 接入', to: '/nas', desc: '指令下发、历史与互传' },
  { label: '运维', to: '/ops', desc: 'fogagent 执行与发布' },
  { label: '账户', to: '/account', desc: '密码登录与安全设置' },
]

function isActive(item) {
  if (item.exact) return route.path === item.to
  return route.path === item.to || route.path.startsWith(`${item.to}/`)
}

let timer
async function pollHealth() {
  try {
    const data = await getHealth()
    healthStatus.value = data?.status === 'healthy' ? 'healthy' : 'degraded'
    releaseId.value = data?.release?.release_id || ''
  } catch {
    healthStatus.value = 'offline'
  }
}

async function handleLogout() {
  await logoutAdmin()
  drawerOpen.value = false
  router.replace({ name: 'Login' })
}

onMounted(() => {
  pollHealth()
  timer = setInterval(pollHealth, 30000)
})

onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<template>
  <div class="flex min-h-screen w-full max-w-full overflow-x-hidden bg-[#f4f7f6] text-slate-900 dark:bg-[#0c1211] dark:text-slate-100">
    <!-- Desktop Sidebar -->
    <aside class="hidden w-56 shrink-0 flex-col border-r border-slate-200/80 bg-white dark:border-white/10 dark:bg-[#101816] lg:flex">
      <div class="flex h-14 items-center gap-2.5 border-b border-slate-200/80 px-4 dark:border-white/10">
        <span class="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-emerald-600/15 text-emerald-600 dark:bg-emerald-500/20 dark:text-emerald-400">
          <svg viewBox="0 0 24 24" class="h-4 w-4" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M3 17 L9 8 L13 13 L16.5 9 L21 17" stroke-linecap="round" stroke-linejoin="round" />
            <path d="M4 20 Q12 18 20 20" stroke-linecap="round" />
          </svg>
        </span>
        <div class="min-w-0">
          <p class="truncate text-sm font-semibold tracking-tight text-slate-900 dark:text-white">FogVPS</p>
          <p class="truncate text-[10px] text-slate-500 dark:text-slate-400">VPS 流量调配平台</p>
        </div>
      </div>

      <nav class="flex-1 space-y-1 p-3" aria-label="主导航">
        <router-link
          v-for="item in navItems"
          :key="item.to"
          :to="item.to"
          class="flex flex-col rounded-lg px-3 py-2 text-xs transition-colors"
          :class="
            isActive(item)
              ? 'bg-emerald-50 font-semibold text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300'
              : 'text-slate-600 hover:bg-slate-100/80 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-white/[0.05] dark:hover:text-white'
          "
        >
          <span>{{ item.label }}</span>
          <span class="mt-0.5 text-[10px] font-normal text-slate-400 dark:text-slate-500">{{ item.desc }}</span>
        </router-link>
      </nav>

      <div class="border-t border-slate-200/80 p-3 text-[11px] text-slate-500 dark:border-white/10 dark:text-slate-400">
        <div class="flex items-center justify-between gap-2">
          <span class="truncate">{{ username }}</span>
          <button type="button" class="text-rose-600 hover:underline dark:text-rose-400" @click="handleLogout">
            退出
          </button>
        </div>
        <p v-if="releaseId" class="mt-1 truncate font-mono text-[10px] text-slate-400 dark:text-slate-500">
          {{ releaseId }}
        </p>
      </div>
    </aside>

    <!-- Mobile Drawer -->
    <div v-if="drawerOpen" class="fixed inset-0 z-50 flex lg:hidden">
      <div class="fixed inset-0 bg-black/50 backdrop-blur-xs" @click="drawerOpen = false" />
      <aside class="relative z-10 flex w-64 max-w-[82vw] flex-col bg-white shadow-xl dark:bg-[#101816]">
        <div class="flex h-14 items-center justify-between border-b border-slate-200 px-4 dark:border-white/10">
          <span class="text-sm font-semibold text-slate-900 dark:text-white">FogVPS 平台</span>
          <button type="button" class="btn !h-8 !px-2.5" @click="drawerOpen = false">关闭</button>
        </div>
        <nav class="flex-1 space-y-1 p-3" aria-label="移动端导航">
          <router-link
            v-for="item in navItems"
            :key="item.to"
            :to="item.to"
            class="block rounded-lg px-3 py-2.5 text-sm font-medium"
            :class="
              isActive(item)
                ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300'
                : 'text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-white/[0.06]'
            "
            @click="drawerOpen = false"
          >
            {{ item.label }}
          </router-link>
        </nav>
        <div class="border-t border-slate-200 p-3 dark:border-white/10">
          <button type="button" class="btn w-full" @click="handleLogout">退出登录（{{ username }}）</button>
        </div>
      </aside>
    </div>

    <!-- Main Column -->
    <div class="flex min-w-0 flex-1 flex-col">
      <header class="sticky top-0 z-30 flex h-14 shrink-0 items-center justify-between gap-2 border-b border-slate-200/80 bg-white/90 px-3 backdrop-blur dark:border-white/10 dark:bg-[#101816]/90 sm:px-5">
        <div class="flex min-w-0 items-center gap-2">
          <button
            type="button"
            class="btn !h-8 !px-2.5 lg:hidden"
            aria-label="打开菜单"
            @click="drawerOpen = true"
          >
            菜单
          </button>
          <h1 class="truncate text-sm font-semibold text-slate-900 dark:text-white">
            {{ route.meta?.title || 'FogVPS 平台' }}
          </h1>
        </div>

        <div class="flex shrink-0 items-center gap-2">
          <span
            class="pill"
            :class="
              healthStatus === 'healthy'
                ? 'pill-ok'
                : healthStatus === 'offline'
                  ? 'pill-err'
                  : 'pill-warn'
            "
          >
            <span
              class="h-1.5 w-1.5 rounded-full"
              :class="
                healthStatus === 'healthy'
                  ? 'bg-emerald-500'
                  : healthStatus === 'offline'
                    ? 'bg-rose-500'
                    : 'bg-amber-400'
              "
            />
            <span class="hidden sm:inline">
              {{ healthStatus === 'healthy' ? '控制面正常' : healthStatus === 'offline' ? '控制面离线' : '检查中' }}
            </span>
          </span>

          <button
            type="button"
            class="btn !h-8 !px-2.5"
            :title="theme.isDark ? '切换浅色主题' : '切换深色主题'"
            @click="theme.toggleTheme()"
          >
            {{ theme.isDark ? '浅色' : '深色' }}
          </button>
        </div>
      </header>

      <main class="mx-auto w-full max-w-[1440px] min-w-0 flex-1 px-3 py-4 sm:px-5 sm:py-5">
        <slot />
      </main>
    </div>
  </div>
</template>
