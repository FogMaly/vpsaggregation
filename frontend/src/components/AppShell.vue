<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  AppsOutline,
  CloudOutline,
  CloseOutline,
  HardwareChipOutline,
  GlobeOutline,
  GitNetworkOutline,
  LogInOutline,
  LogOutOutline,
  MenuOutline,
  MoonOutline,
  PersonCircleOutline,
  ServerOutline,
  ShieldCheckmarkOutline,
  SunnyOutline,
  SwapHorizontalOutline,
} from '@vicons/ionicons5'
import {
  ADMIN_SESSION_UPDATED_EVENT,
  clearAdminSession,
  getAdminSession,
  getAdminSessionUser,
  logoutAdmin,
} from '@/api/auth'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import { useThemeStore } from '@/stores/themeStore'
import { formatDateTime } from '@/utils/nodeDisplay'
import { FRONTEND_UPDATE_AVAILABLE_EVENT } from '@/utils/releaseRecovery'

const route = useRoute()
const router = useRouter()
const themeStore = useThemeStore()
const drawerOpen = ref(false)
const drawerPanel = ref(null)
const accountMenuRef = ref(null)
const controlPlaneState = ref('checking')
const adminSession = ref(null)
const accountMenuOpen = ref(false)
const logoutConfirmOpen = ref(false)
const logoutError = ref('')
const frontendUpdateAvailable = ref(false)
const adminUsername = computed(() => adminSession.value?.username || getAdminSessionUser() || 'admin')
const roleLabel = computed(() => '管理员')
const sessionExpiryLabel = computed(() => formatSessionTime(adminSession.value?.expires_at))
let healthTimer
let sessionTimer

const navigationGroups = [
  {
    label: '控制台',
    items: [{ label: '运行总览', to: '/', icon: AppsOutline, exact: true }],
  },
  {
    label: '基础设施',
    items: [
      { label: '节点清单', to: '/nodes', icon: ServerOutline },
      { label: '资源能力', to: '/capabilities', icon: HardwareChipOutline },
    ],
  },
  {
    label: '数据流',
    items: [
      { label: '动态分发', to: '/distributions', icon: SwapHorizontalOutline },
      { label: '任务与路由', to: '/routes', icon: SwapHorizontalOutline },
      { label: '存储连接', to: '/storage', icon: CloudOutline },
    ],
  },
  {
    label: '接入管理',
    items: [
      { label: '设备与私网', to: '/access', icon: LogInOutline },
      { label: '网络路由', to: '/network/routes', icon: GitNetworkOutline },
    ],
  },
  {
    label: '账号',
    items: [
      { label: '账号安全', to: '/account/security', icon: ShieldCheckmarkOutline },
    ],
  },
  {
    label: '设置',
    items: [
      { label: '网络域名', to: '/settings/network-domain', icon: GlobeOutline },
    ],
  },
]

const topNavigation = [
  { label: '控制台', to: '/' },
  { label: '基础设施', to: '/nodes' },
  { label: '数据流', to: '/routes' },
  { label: '接入管理', to: '/access' },
  { label: '账号安全', to: '/account/security' },
]

const allNavigationItems = navigationGroups.flatMap((group) => group.items)
const currentPageLabel = computed(() => {
  const exact = allNavigationItems.find((item) => item.exact && route.path === item.to)
  if (exact) return exact.label
  return allNavigationItems.find((item) => route.path === item.to || route.path.startsWith(`${item.to}/`))?.label || '控制台'
})

const controlPlaneStatus = computed(() => ({
  healthy: { label: '控制面在线', dot: 'bg-emerald-500' },
  offline: { label: '控制面异常', dot: 'bg-red-500' },
  checking: { label: '正在检查', dot: 'bg-amber-400' },
}[controlPlaneState.value]))

function isActive(item) {
  if (item.exact) return route.path === item.to
  return route.path === item.to || route.path.startsWith(`${item.to}/`)
}

async function openDrawer() {
  drawerOpen.value = true
  await nextTick()
  drawerPanel.value?.focus()
}

function closeDrawer() {
  drawerOpen.value = false
}

async function checkControlPlane() {
  try {
    const base = import.meta.env.BASE_URL.replace(/\/$/, '')
    const response = await fetch(`${base}/health`, { headers: { Accept: 'application/json' } })
    controlPlaneState.value = response.ok ? 'healthy' : 'offline'
  } catch {
    controlPlaneState.value = 'offline'
  }
}

async function refreshAdminSession() {
  try {
    adminSession.value = await getAdminSession()
  } catch {
    // The shared interceptor owns invalid-session redirection.
  }
}

function formatSessionTime(value) {
  return formatDateTime(value, '未知')
}

function requestLogout() {
  accountMenuOpen.value = false
  logoutError.value = ''
  logoutConfirmOpen.value = true
}

function showFrontendUpdate() {
  frontendUpdateAvailable.value = true
}

function reloadFrontend() {
  window.location.reload()
}

async function logout() {
  logoutConfirmOpen.value = false
  try {
    await logoutAdmin()
    clearAdminSession()
    await router.replace({ name: 'Login' })
  } catch (error) {
    // Do not pretend that an HttpOnly server session was revoked when the
    // request never reached the control plane. The user can retry safely.
    logoutError.value = error?.response?.status === 409
      ? '当前浏览器的会话凭据不一致，服务器已拒绝模糊退出。请刷新页面后重试。'
      : '服务器尚未确认退出。当前登录仍保留，请恢复网络后再试。'
  }
}

function onKeydown(event) {
  if (event.key === 'Escape' && drawerOpen.value) closeDrawer()
  if (event.key === 'Escape') accountMenuOpen.value = false
}

function onPointerDown(event) {
  if (accountMenuOpen.value && accountMenuRef.value && !accountMenuRef.value.contains(event.target)) {
    accountMenuOpen.value = false
  }
}

watch(() => route.fullPath, closeDrawer)
watch(() => route.fullPath, () => { accountMenuOpen.value = false })
watch(drawerOpen, (open) => {
  document.body.style.overflow = open ? 'hidden' : ''
})

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  window.addEventListener('pointerdown', onPointerDown)
  checkControlPlane()
  refreshAdminSession()
  healthTimer = window.setInterval(checkControlPlane, 30000)
  sessionTimer = window.setInterval(refreshAdminSession, 60000)
  window.addEventListener(ADMIN_SESSION_UPDATED_EVENT, refreshAdminSession)
  window.addEventListener(FRONTEND_UPDATE_AVAILABLE_EVENT, showFrontendUpdate)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('pointerdown', onPointerDown)
  window.clearInterval(healthTimer)
  window.clearInterval(sessionTimer)
  window.removeEventListener(ADMIN_SESSION_UPDATED_EVENT, refreshAdminSession)
  window.removeEventListener(FRONTEND_UPDATE_AVAILABLE_EVENT, showFrontendUpdate)
  document.body.style.overflow = ''
})
</script>

<template>
  <div class="h-screen overflow-hidden bg-[#f8fafc] text-gray-950 transition-colors dark:bg-[#0d1211] dark:text-gray-100">
    <a href="#main-content" class="fixed left-4 top-3 z-[90] -translate-y-20 rounded-md bg-[#16211e] px-4 py-2 text-sm font-semibold text-white transition-transform focus:translate-y-0">跳到主要内容</a>

    <aside class="fixed bottom-0 left-0 top-10 z-50 hidden w-52 flex-col border-r border-gray-200 bg-[#fbfbfc] text-gray-900 lg:flex dark:border-white/10 dark:bg-[#111816] dark:text-gray-100" aria-label="主导航">
      <nav class="flex-1 overflow-y-auto px-2.5 py-3">
        <section v-for="group in navigationGroups" :key="group.label" class="mb-5">
          <p class="mb-1 px-2.5 text-xs font-medium text-gray-400 dark:text-[#6f837d]">{{ group.label }}</p>
          <RouterLink v-for="item in group.items" :key="item.to" :to="item.to" :aria-current="isActive(item) ? 'page' : undefined" class="relative mb-0.5 flex min-h-9 items-center gap-2.5 whitespace-nowrap rounded-md px-2.5 py-1.5 text-sm font-medium transition-colors" :class="isActive(item) ? 'bg-blue-50 text-blue-700 dark:bg-[#203a34] dark:text-[#8ce7ce]' : 'text-gray-600 hover:bg-gray-100 hover:text-gray-950 dark:text-[#a9b8b4] dark:hover:bg-[#19231f] dark:hover:text-white'">
            <span v-if="isActive(item)" class="absolute inset-y-2 left-0 w-0.5 rounded-full bg-blue-600 dark:bg-[#56d5b3]"></span>
            <component :is="item.icon" class="h-5 w-5 shrink-0" aria-hidden="true" />
            <span class="truncate">{{ item.label }}</span>
          </RouterLink>
        </section>
      </nav>

      <div class="border-t border-gray-200 p-2.5 dark:border-[#26322f]">
        <div class="mb-1 flex min-h-11 items-center gap-3 px-3 py-2">
          <PersonCircleOutline class="h-5 w-5 shrink-0 text-blue-600 dark:text-[#56d5b3]" aria-hidden="true" />
          <span class="min-w-0 flex-1">
            <span class="block truncate text-sm font-medium text-gray-900 dark:text-white">{{ adminUsername }}</span>
            <span class="block text-xs text-gray-400 dark:text-[#80938d]">{{ roleLabel }}</span>
          </span>
          <button type="button" class="flex h-8 w-8 items-center justify-center rounded-md text-gray-500 hover:bg-gray-100 hover:text-gray-950 dark:text-[#a9b8b4] dark:hover:bg-[#1d2925] dark:hover:text-white" title="退出登录" aria-label="退出登录" @click="requestLogout">
            <LogOutOutline class="h-4 w-4" aria-hidden="true" />
          </button>
        </div>
        <button type="button" role="switch" :aria-checked="themeStore.isDark" class="flex min-h-9 w-full items-center gap-2.5 rounded-md px-3 py-1.5 text-sm font-medium text-gray-600 transition-colors hover:bg-gray-100 hover:text-gray-950 dark:text-[#a9b8b4] dark:hover:bg-[#19231f] dark:hover:text-white" @click="themeStore.toggleTheme">
          <component :is="themeStore.isDark ? SunnyOutline : MoonOutline" class="h-5 w-5" aria-hidden="true" />
          <span>{{ themeStore.isDark ? '浅色模式' : '深色模式' }}</span>
        </button>
      </div>
    </aside>

    <header class="fixed inset-x-0 top-0 z-[60] flex h-10 items-center border-b border-[#dce5e2] bg-white/95 backdrop-blur dark:border-white/10 dark:bg-[#121918]/95">
      <div class="flex h-full shrink-0 items-center gap-2.5 px-2.5 lg:w-52 lg:border-r lg:border-[#dce5e2] dark:lg:border-white/10">
        <button type="button" class="ui-quiet-icon h-8 w-8 lg:hidden" aria-label="打开导航" @click="openDrawer"><MenuOutline class="h-5 w-5" /></button>
        <div class="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-blue-600 text-[10px] font-black text-white dark:bg-[#56d5b3] dark:text-[#0c1a16]">VA</div>
        <div class="hidden min-w-0 lg:block">
          <p class="truncate text-sm font-bold text-[#17201e] dark:text-white">VPSAggregation</p>
          <p class="truncate text-[10px] text-[#71807c] dark:text-gray-500">Control Plane</p>
        </div>
      </div>
      <div class="flex min-w-0 flex-1 items-center justify-between gap-3 px-2.5 sm:px-3">
        <div class="min-w-0 lg:hidden">
          <p class="truncate text-sm font-semibold text-[#17201e] dark:text-white">{{ currentPageLabel }}</p>
        </div>
        <nav class="hidden items-center gap-1 lg:flex" aria-label="顶部导航"><RouterLink v-for="item in topNavigation" :key="item.to" :to="item.to" class="whitespace-nowrap rounded-md px-2.5 py-1.5 text-sm font-medium transition-colors" :class="route.path === item.to || (item.to !== '/' && route.path.startsWith(`${item.to}/`)) ? 'bg-gray-100 text-gray-950 dark:bg-white/[0.08] dark:text-white' : 'text-gray-500 hover:bg-gray-50 hover:text-gray-950 dark:text-gray-400 dark:hover:bg-white/[0.05] dark:hover:text-white'">{{ item.label }}</RouterLink></nav>
        <div class="flex shrink-0 items-center gap-1 sm:gap-1.5">
        <div class="hidden min-h-8 shrink-0 items-center gap-2 whitespace-nowrap rounded-md border border-[#dce5e2] bg-[#f7faf9] px-2.5 text-xs text-[#52615d] sm:flex dark:border-white/10 dark:bg-white/[0.04] dark:text-gray-300">
          <span class="h-2 w-2 shrink-0 rounded-full" :class="controlPlaneStatus.dot"></span>{{ controlPlaneStatus.label }}
        </div>
        <div ref="accountMenuRef" class="relative">
          <button type="button" class="flex min-h-8 shrink-0 items-center gap-2 whitespace-nowrap rounded-md border border-emerald-200 bg-emerald-50 px-2.5 text-xs font-semibold text-emerald-800 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-300" :aria-expanded="accountMenuOpen" aria-haspopup="menu" @click="accountMenuOpen = !accountMenuOpen">
            <span class="flex h-5 w-5 items-center justify-center rounded-full bg-emerald-700 text-[10px] font-bold text-white dark:bg-emerald-300 dark:text-emerald-950">{{ adminUsername.slice(0, 1).toUpperCase() }}</span><span class="hidden md:inline">{{ adminUsername }}</span><span class="hidden text-emerald-700/70 lg:inline dark:text-emerald-200/70">· {{ roleLabel }}</span>
          </button>
          <div v-if="accountMenuOpen" class="absolute right-0 top-10 z-[80] w-72 rounded-lg border border-gray-200 bg-white p-2 shadow-xl dark:border-white/10 dark:bg-[#141c1a]" role="menu">
            <div class="px-2 py-2"><p class="truncate text-sm font-semibold">{{ adminUsername }}</p><p class="mt-0.5 text-xs text-gray-500 dark:text-gray-400">{{ roleLabel }}</p></div>
            <div class="my-1 border-t border-gray-100 dark:border-white/10"></div>
            <div class="space-y-1 px-2 py-2 text-xs text-gray-600 dark:text-gray-300"><p><span class="block text-gray-400">会话到期：{{ sessionExpiryLabel }}</span></p></div>
            <RouterLink to="/account/security" class="ui-menu-item" role="menuitem" @click="accountMenuOpen = false"><ShieldCheckmarkOutline class="h-4 w-4" />账号安全</RouterLink>
            <button type="button" class="ui-menu-item w-full text-red-600 dark:text-red-300" role="menuitem" @click="requestLogout"><LogOutOutline class="h-4 w-4" />退出登录</button>
          </div>
        </div>
          <button type="button" role="switch" :aria-checked="themeStore.isDark" :aria-label="themeStore.isDark ? '切换到浅色' : '切换到深色'" class="ui-quiet-icon h-8 w-8" @click="themeStore.toggleTheme"><component :is="themeStore.isDark ? SunnyOutline : MoonOutline" class="h-4 w-4" /></button>
        </div>
      </div>
    </header>

    <Transition name="drawer">
      <div v-if="drawerOpen" class="fixed inset-0 z-[70] lg:hidden">
        <button class="absolute inset-0 bg-black/60" type="button" aria-label="关闭导航" @click="closeDrawer"></button>
        <aside ref="drawerPanel" tabindex="-1" class="relative flex h-full w-[min(19rem,86vw)] flex-col border-r border-[#26322f] bg-[#111816] text-gray-100 outline-none" aria-label="移动端主导航">
          <div class="flex h-16 items-center justify-between border-b border-[#26322f] px-4">
            <div class="flex min-w-0 items-center gap-3"><div class="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-[#56d5b3] text-sm font-black text-[#0c1a16]">VA</div><div><p class="text-sm font-bold text-white">VPSAggregation</p><p class="text-xs text-[#80938d]">Network Control Plane</p></div></div>
            <button type="button" class="flex h-10 w-10 items-center justify-center rounded-md text-gray-300 hover:bg-white/10" aria-label="关闭导航" @click="closeDrawer"><CloseOutline class="h-6 w-6" /></button>
          </div>
          <nav class="flex-1 overflow-y-auto px-3 py-4">
            <section v-for="group in navigationGroups" :key="group.label" class="mb-5">
              <p class="mb-1.5 px-3 text-xs font-semibold text-[#6f837d]">{{ group.label }}</p>
              <RouterLink v-for="item in group.items" :key="item.to" :to="item.to" class="mb-1 flex min-h-11 items-center gap-3 rounded-md px-3 py-2.5 text-sm font-medium" :class="isActive(item) ? 'bg-[#203a34] text-[#8ce7ce]' : 'text-[#a9b8b4]'">
                <component :is="item.icon" class="h-5 w-5 shrink-0" /><span>{{ item.label }}</span>
              </RouterLink>
            </section>
          </nav>
          <div class="border-t border-[#26322f] p-3">
            <div class="flex items-center gap-3 px-3 py-2 text-sm text-white"><PersonCircleOutline class="h-5 w-5 text-[#56d5b3]" /><span class="min-w-0 flex-1"><span class="block truncate">{{ adminUsername }}</span><span class="block text-xs text-[#80938d]">{{ roleLabel }}</span></span><button type="button" class="flex h-9 w-9 items-center justify-center rounded-md hover:bg-white/10" aria-label="退出登录" @click="requestLogout"><LogOutOutline class="h-5 w-5" /></button></div>
          </div>
        </aside>
      </div>
    </Transition>

    <div class="h-screen min-h-0 pt-10 lg:pl-52"><div id="main-content" tabindex="-1" class="h-full min-h-0 overflow-auto outline-none"><slot /></div></div>
    <div v-if="logoutError" role="alert" class="fixed bottom-5 right-5 z-[90] max-w-sm rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900 shadow-lg dark:border-amber-500/30 dark:bg-amber-950/90 dark:text-amber-100">
      <p>{{ logoutError }}</p>
      <button type="button" class="mt-2 text-xs font-semibold underline" @click="logoutError = ''">知道了</button>
    </div>
    <div v-if="frontendUpdateAvailable" role="status" class="fixed bottom-5 left-1/2 z-[90] flex w-[min(92vw,34rem)] -translate-x-1/2 items-center gap-3 rounded-lg border border-blue-200 bg-white px-4 py-3 text-sm text-gray-800 shadow-xl dark:border-blue-500/30 dark:bg-[#15201d] dark:text-gray-100">
      <span class="min-w-0 flex-1">控制台已发布新版本。刷新后继续操作，登录状态会保留。</span>
      <button type="button" class="ui-primary-button shrink-0" @click="reloadFrontend">立即刷新</button>
    </div>
    <ConfirmDialog v-if="logoutConfirmOpen" title="退出当前会话？" message="退出后将清除本浏览器的登录状态，需要重新输入账号和密码登录。" confirm-text="退出登录" type="danger" @confirm="logout" @cancel="logoutConfirmOpen = false" />
  </div>
</template>

<style scoped>
.drawer-enter-active,
.drawer-leave-active { transition: opacity 160ms ease; }
.drawer-enter-from,
.drawer-leave-to { opacity: 0; }
@media (prefers-reduced-motion: reduce) {
  .drawer-enter-active,
  .drawer-leave-active { transition: none; }
}
</style>
