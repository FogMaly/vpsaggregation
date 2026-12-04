<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  CheckmarkCircleOutline,
  CloseOutline,
  CopyOutline,
  GitNetworkOutline,
  LockClosedOutline,
  RefreshOutline,
  SearchOutline,
  SwapHorizontalOutline,
  WarningOutline,
} from '@vicons/ionicons5'
import { getAdminSession } from '@/api/auth'
import {
  changeNetworkRouteState,
  getOverlayNodes,
  listNetworkRouteMutations,
  listNetworkRoutes,
  reconcileNetworkRouteMutation,
} from '@/api/network'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import ConsolePageHeader from '@/components/ConsolePageHeader.vue'
import PaginationBar from '@/components/PaginationBar.vue'
import StatCard from '@/components/StatCard.vue'
import { copyToClipboard, formatDateTime, formatTimeOnly, parseApiDate } from '@/utils/nodeDisplay'

const activeTab = ref('routes') // routes | mutations
const loading = ref(true)
const refreshing = ref(false)
const pageError = ref('')
const toast = ref(null)
const copiedKey = ref('')
const lastSyncedAt = ref('')

const routes = ref([])
const mutations = ref([])
const overlay = ref({ provider: '', count: 0, nodes: [] })
const overlayError = ref('')
const session = ref(null)

// Tab 1: Routes filters, pagination & Scheme A selection
const stateFilter = ref('all')
const routeSearch = ref('')
const routePage = ref(1)
const routePageSize = ref(8)
const selectedRouteId = ref('')

// Tab 2: Mutations filters & pagination
const mutationStatusFilter = ref('all')
const mutationSearch = ref('')
const mutationPage = ref(1)
const mutationPageSize = ref(8)
const PAGE_SIZES = [8, 12, 20, 50]

const action = ref(null)
const actionBusy = ref(false)
let toastTimer = null

const ROUTE_STATE_TABS = [
  { value: 'all', label: '全部' },
  { value: 'pending', label: '待审批' },
  { value: 'approved', label: '已批准' },
  { value: 'withdrawn', label: '已撤回' },
  { value: 'rejected', label: '已拒绝' },
]

const MUTATION_STATE_TABS = [
  { value: 'all', label: '全部' },
  { value: 'completed', label: '已完成' },
  { value: 'attention', label: '待恢复/失败' },
]

const routeStateMeta = {
  pending: { label: '待审批', classes: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/25 dark:bg-amber-500/10 dark:text-amber-300' },
  approved: { label: '本地已批准', classes: 'border-blue-200 bg-blue-50 text-blue-800 dark:border-blue-500/25 dark:bg-blue-500/10 dark:text-blue-300' },
  withdrawn: { label: '已撤回', classes: 'border-gray-200 bg-gray-100 text-gray-700 dark:border-white/10 dark:bg-white/[0.06] dark:text-gray-300' },
  rejected: { label: '已拒绝', classes: 'border-red-200 bg-red-50 text-red-800 dark:border-red-500/25 dark:bg-red-500/10 dark:text-red-300' },
}

const mutationStateMeta = {
  pending: { label: '等待 Provider', classes: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/25 dark:bg-amber-500/10 dark:text-amber-300' },
  provider_applied: { label: 'Provider 已执行', classes: 'border-blue-200 bg-blue-50 text-blue-800 dark:border-blue-500/25 dark:bg-blue-500/10 dark:text-blue-300' },
  completed: { label: '已完成对账', classes: 'border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-300' },
  failed: { label: '执行失败', classes: 'border-red-200 bg-red-50 text-red-800 dark:border-red-500/25 dark:bg-red-500/10 dark:text-red-300' },
  reconciliation_required: { label: '需要对账', classes: 'border-red-200 bg-red-50 text-red-800 dark:border-red-500/25 dark:bg-red-500/10 dark:text-red-300' },
  superseded: { label: '已被替代', classes: 'border-gray-200 bg-gray-100 text-gray-700 dark:border-white/10 dark:bg-white/[0.06] dark:text-gray-300' },
}

function showToast(msg, tone = 'success') {
  toast.value = { message: msg, tone }
  if (toastTimer) window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => { toast.value = null }, 3000)
}

async function copyText(text, key = 'id') {
  if (!text) return
  if (await copyToClipboard(text)) {
    copiedKey.value = key
    showToast('已复制到剪贴板', 'info')
    window.setTimeout(() => { if (copiedKey.value === key) copiedKey.value = '' }, 1500)
  }
}

const latestMutationByRoute = computed(() => {
  const result = new Map()
  for (const mutation of mutations.value) {
    const current = result.get(mutation.route_id)
    const currentTime = parseApiDate(current?.updated_at)?.getTime() || 0
    const mutationTime = parseApiDate(mutation.updated_at)?.getTime() || 0
    if (!current || mutationTime >= currentTime) result.set(mutation.route_id, mutation)
  }
  return result
})

const overlayNodeById = computed(() => new Map(
  (overlay.value?.nodes || [])
    .filter((node) => node?.id != null)
    .map((node) => [String(node.id), node]),
))

const routeStateCounts = computed(() => {
  const counts = { all: routes.value.length, pending: 0, approved: 0, withdrawn: 0, rejected: 0 }
  for (const r of routes.value) {
    if (r.state in counts) counts[r.state] += 1
  }
  return counts
})

const hasRouteFilters = computed(() => Boolean(stateFilter.value !== 'all' || routeSearch.value.trim()))

const filteredRoutes = computed(() => {
  const q = routeSearch.value.trim().toLowerCase()
  return routes.value.filter((route) => {
    if (stateFilter.value !== 'all' && route.state !== stateFilter.value) return false
    if (!q) return true
    return [route.prefix, route.site_id, route.advertiser_node_id, route.approved_by]
      .some((v) => String(v || '').toLowerCase().includes(q))
  })
})

const routePageCount = computed(() => Math.max(1, Math.ceil(filteredRoutes.value.length / routePageSize.value)))
const pagedRoutes = computed(() => {
  const safe = Math.min(routePage.value, routePageCount.value)
  const start = (safe - 1) * routePageSize.value
  return filteredRoutes.value.slice(start, start + routePageSize.value)
})

const selectedRoute = computed(() => (
  filteredRoutes.value.find((r) => r.route_id === selectedRouteId.value) || pagedRoutes.value[0] || null
))

const selectedRouteMutation = computed(() => (
  selectedRoute.value ? latestMutationByRoute.value.get(selectedRoute.value.route_id) || null : null
))

const mutationStateCounts = computed(() => {
  const counts = { all: mutations.value.length, completed: 0, attention: 0 }
  for (const m of mutations.value) {
    if (m.status === 'completed') counts.completed += 1
    if (['failed', 'provider_applied', 'reconciliation_required', 'pending'].includes(m.status)) counts.attention += 1
  }
  return counts
})

const hasMutationFilters = computed(() => Boolean(mutationStatusFilter.value !== 'all' || mutationSearch.value.trim()))

const filteredMutations = computed(() => {
  const q = mutationSearch.value.trim().toLowerCase()
  return mutations.value.filter((m) => {
    if (mutationStatusFilter.value === 'completed' && m.status !== 'completed') return false
    if (mutationStatusFilter.value === 'attention' && !['failed', 'provider_applied', 'reconciliation_required', 'pending'].includes(m.status)) return false
    if (!q) return true
    return [m.mutation_id, m.prefix, m.provider_node_id, m.from_state, m.target_state]
      .some((v) => String(v || '').toLowerCase().includes(q))
  })
})

const mutationPageCount = computed(() => Math.max(1, Math.ceil(filteredMutations.value.length / mutationPageSize.value)))
const pagedMutations = computed(() => {
  const safe = Math.min(mutationPage.value, mutationPageCount.value)
  const start = (safe - 1) * mutationPageSize.value
  return filteredMutations.value.slice(start, start + mutationPageSize.value)
})

const summary = computed(() => {
  const observations = routes.value.map(providerState)
  const exitCount = routes.value.filter((r) => r.is_exit_route).length
  return {
    total: routes.value.length,
    exitCount,
    subnetCount: routes.value.length - exitCount,
    pending: routes.value.filter((route) => route.state === 'pending').length,
    effective: observations.filter((item) => item.kind === 'effective').length,
    attention: observations.filter((item) => ['drift', 'unknown', 'working'].includes(item.kind)).length,
  }
})

const canOperate = computed(() => Boolean(session.value?.authenticated))

function own(object, key) {
  return Object.prototype.hasOwnProperty.call(object || {}, key)
}

function approvedPrefixes(node) {
  if (own(node, 'approved_routes') && Array.isArray(node.approved_routes)) return node.approved_routes
  if (own(node, 'approvedRoutes') && Array.isArray(node.approvedRoutes)) return node.approvedRoutes
  return null
}

function providerState(route) {
  if (!route) return { kind: 'unknown', label: '未知', detail: '' }
  const mutation = latestMutationByRoute.value.get(route.route_id)
  if (!mutation) {
    return {
      kind: route.state === 'pending' || route.state === 'rejected' ? 'local' : 'unknown',
      label: route.state === 'pending' || route.state === 'rejected' ? '尚未下发 Provider' : '缺少 Provider 操作证据',
      detail: route.state === 'pending' || route.state === 'rejected'
        ? '本地状态不会让该前缀进入内网。'
        : '不能仅凭数据库状态判断路由已生效。',
    }
  }
  if (!mutation.provider_required) {
    return {
      kind: 'local',
      label: '无需修改 Provider',
      detail: `最近操作${mutation.status === 'completed' ? '已提交' : '尚未完成'}，没有改变已批准前缀。`,
    }
  }
  if (['pending', 'provider_applied'].includes(mutation.status)) {
    return {
      kind: 'working',
      label: mutation.status === 'provider_applied' ? '等待本地提交' : '等待 Provider 执行',
      detail: '控制链尚未形成最终读回，不视为网络已通。',
    }
  }
  if (['failed', 'reconciliation_required'].includes(mutation.status)) {
    return {
      kind: 'drift',
      label: 'Provider 状态需要对账',
      detail: mutation.error_code || '上游结果与本地状态尚未一致。',
    }
  }
  if (overlayError.value) {
    return {
      kind: 'unknown',
      label: '实时权威读回不可用',
      detail: '保留历史检查点，但当前不能确认 Headscale 状态。',
    }
  }
  const node = overlayNodeById.value.get(String(mutation.provider_node_id || ''))
  if (!node) {
    return {
      kind: 'unknown',
      label: 'Provider 节点未返回',
      detail: '不能按名称或地址猜测节点身份。',
    }
  }
  const prefixes = approvedPrefixes(node)
  if (prefixes === null) {
    return {
      kind: 'unknown',
      label: '未返回前缀级权威读回',
      detail: 'Headscale 响应没有 approved_routes，已按未确认处理。',
    }
  }
  const enabled = prefixes.includes(route.prefix)
  const desired = route.state === 'approved'
  if (enabled !== desired) {
    return {
      kind: 'drift',
      label: '本地与 Provider 不一致',
      detail: enabled ? 'Provider 仍批准该前缀。' : 'Provider 尚未批准该前缀。',
    }
  }
  return {
    kind: desired ? 'effective' : 'disabled',
    label: desired ? 'Provider 已读回批准' : 'Provider 已读回撤回',
    detail: `${node.online ? '节点在线' : '节点当前离线'} · Provider ID ${node.id}`,
  }
}

function providerClasses(kind) {
  return {
    effective: 'border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-300',
    disabled: 'border-gray-200 bg-gray-100 text-gray-700 dark:border-white/10 dark:bg-white/[0.06] dark:text-gray-300',
    local: 'border-gray-200 bg-white text-gray-700 dark:border-white/10 dark:bg-white/[0.03] dark:text-gray-300',
    working: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/25 dark:bg-amber-500/10 dark:text-amber-300',
    drift: 'border-red-200 bg-red-50 text-red-800 dark:border-red-500/25 dark:bg-red-500/10 dark:text-red-300',
    unknown: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/25 dark:bg-amber-500/10 dark:text-amber-300',
  }[kind]
}

function routeMeta(state) {
  return routeStateMeta[state] || { label: state || '未知', classes: 'border-gray-200 bg-gray-100 text-gray-700' }
}

function mutationMeta(state) {
  return mutationStateMeta[state] || { label: state || '未知', classes: 'border-gray-200 bg-gray-100 text-gray-700' }
}

const formatTime = (value) => formatDateTime(value, '尚无')

function safeError(error, fallback) {
  const detail = error?.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (error?.message) return error.message
  return fallback
}

function resetRouteFilters() {
  stateFilter.value = 'all'
  routeSearch.value = ''
  routePage.value = 1
}

function resetMutationFilters() {
  mutationStatusFilter.value = 'all'
  mutationSearch.value = ''
  mutationPage.value = 1
}

async function loadData({ quiet = false } = {}) {
  if (quiet) refreshing.value = true
  else loading.value = true
  pageError.value = ''
  overlayError.value = ''
  try {
    const [routeResult, mutationResult, sessionResult] = await Promise.all([
      listNetworkRoutes({ limit: 500 }),
      listNetworkRouteMutations({ limit: 500 }),
      getAdminSession(),
    ])
    routes.value = Array.isArray(routeResult) ? routeResult : []
    mutations.value = Array.isArray(mutationResult) ? mutationResult : []
    session.value = sessionResult
    lastSyncedAt.value = new Date().toISOString()
    if (!selectedRouteId.value && routes.value.length) {
      selectedRouteId.value = routes.value[0].route_id
    }
    try {
      const overlayResult = await getOverlayNodes()
      overlay.value = overlayResult && Array.isArray(overlayResult.nodes)
        ? overlayResult
        : { provider: '', count: 0, nodes: [] }
    } catch (error) {
      overlay.value = { provider: '', count: 0, nodes: [] }
      overlayError.value = safeError(error, 'Headscale 实时读回失败。')
    }
  } catch (error) {
    pageError.value = safeError(error, '网络路由状态读取失败。')
  } finally {
    loading.value = false
    refreshing.value = false
  }
}

function openRouteAction(route, state) {
  if (!canOperate.value) {
    pageError.value = '请先登录管理员账号。'
    return
  }
  const verb = state === 'approved' ? '批准' : state === 'withdrawn' ? '撤回' : '拒绝'
  action.value = {
    kind: 'route',
    target: route,
    state,
    type: state === 'rejected' ? 'danger' : 'warning',
    title: `${verb}路由 ${route.prefix}？`,
    detail: state === 'approved'
      ? '系统会先写入可恢复操作，再调用 Headscale 并逐前缀读回；未读回一致不会标记完成。'
      : '该操作会确保 Headscale 不再批准这个前缀；数据库状态不能代替 Provider 读回。',
    confirm: `确认${verb}`,
  }
}

function openReconcileAction(mutation) {
  if (!canOperate.value) {
    pageError.value = '请先登录管理员账号。'
    return
  }
  action.value = {
    kind: 'reconcile',
    target: mutation,
    type: 'warning',
    title: `对账操作 ${mutation.mutation_id}？`,
    detail: '系统会先读取 Headscale 当前状态，再决定完成本地提交或安全重放，不会盲目覆盖其他前缀。',
    confirm: '开始对账',
  }
}

async function executeAction() {
  if (!action.value || actionBusy.value) return
  actionBusy.value = true
  try {
    if (action.value.kind === 'route') {
      const { target, state } = action.value
      await changeNetworkRouteState(target, state)
      showToast(`路由 ${target.prefix} 已完成 Provider 读回`)
    } else {
      await reconcileNetworkRouteMutation(action.value.target)
      showToast(`路由操作 ${action.value.target.mutation_id} 已完成重新对账`)
    }
    action.value = null
    await loadData({ quiet: true })
  } catch (error) {
    pageError.value = safeError(error, '网络路由操作失败；原操作记录已保留。')
    action.value = null
  } finally {
    actionBusy.value = false
  }
}

watch([stateFilter, routeSearch], () => { routePage.value = 1 })
watch([mutationStatusFilter, mutationSearch], () => { mutationPage.value = 1 })

onMounted(loadData)
onBeforeUnmount(() => {
  if (toastTimer) window.clearTimeout(toastTimer)
})
</script>

<template>
  <div class="flex min-h-full flex-col bg-[#f8fafc] tabular-nums dark:bg-[#0d1211] xl:h-full xl:overflow-hidden">
    <ConsolePageHeader
      title="网络路由"
      description="站点前缀审批、Headscale 权威读回核验与失败对账恢复。"
    >
      <template #badges>
        <span class="ui-status border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-300">
          <LockClosedOutline class="h-3.5 w-3.5" />WireGuard 数据通道
        </span>
        <span
          v-if="overlayError"
          class="ui-status border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/25 dark:bg-amber-500/10 dark:text-amber-300"
          :title="overlayError"
        >
          Headscale 实时读回受限
        </span>
      </template>

      <template #actions>
        <span v-if="lastSyncedAt" class="hidden whitespace-nowrap text-right text-xs text-gray-500 xl:inline dark:text-gray-400">
          同步 {{ formatTimeOnly(lastSyncedAt) }}
        </span>

        <div
          class="inline-flex h-9 items-center rounded-lg border border-gray-200 bg-gray-100/80 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.05]"
          role="tablist"
          aria-label="网络路由视图切换"
        >
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'routes'"
            class="inline-flex h-8 items-center gap-1.5 rounded-md px-3 font-semibold transition-colors"
            :class="activeTab === 'routes'
              ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]'
              : 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-200'"
            @click="activeTab = 'routes'"
          >
            <span>站点路由</span>
            <span class="opacity-75">{{ routes.length }}</span>
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'mutations'"
            class="inline-flex h-8 items-center gap-1.5 rounded-md px-3 font-semibold transition-colors"
            :class="activeTab === 'mutations'
              ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]'
              : 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-200'"
            @click="activeTab = 'mutations'"
          >
            <span>操作与对账</span>
            <span class="opacity-75">{{ mutations.length }}</span>
          </button>
        </div>

        <button
          type="button"
          class="ui-button !min-h-0 h-9 px-3 text-xs"
          :disabled="loading || refreshing"
          @click="loadData({ quiet: true })"
        >
          <RefreshOutline class="h-4 w-4" :class="refreshing ? 'animate-spin' : ''" />手动同步
        </button>
      </template>
    </ConsolePageHeader>

    <main class="mx-auto flex w-full max-w-[1520px] flex-1 flex-col gap-4 px-4 py-4 sm:px-5 xl:min-h-0 xl:overflow-hidden">
      <div
        v-if="pageError"
        class="flex shrink-0 items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
        role="alert"
      >
        <span class="flex min-w-0 items-center gap-2">
          <WarningOutline class="h-4 w-4 shrink-0" />
          <span class="truncate">{{ pageError }}</span>
        </span>
        <button type="button" class="ui-icon-button h-7 w-7" aria-label="关闭错误" @click="pageError = ''">
          <CloseOutline class="h-3.5 w-3.5" />
        </button>
      </div>

      <!-- Unified 4-StatCard KPI Row -->
      <section class="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4" aria-label="路由摘要">
        <StatCard
          title="宣告路由前缀"
          :value="summary.total"
          icon="route"
          :subtitle="`站点子网 ${summary.subnetCount} · 出口路由 ${summary.exitCount}`"
        />
        <StatCard
          title="等待审批"
          :value="summary.pending"
          icon="warning"
          subtitle="未批准前缀不会进入私网转发"
        />
        <StatCard
          title="权威已生效"
          :value="summary.effective"
          icon="verified"
          subtitle="已通过 Headscale 精确读回确认"
        />
        <StatCard
          title="需确认 / 对账"
          :value="summary.attention"
          icon="swap_vert"
          :subtitle="`持久操作记录 ${mutations.length} 条`"
        />
      </section>

      <!-- ==================== TAB 1: SITE ROUTES (SCHEME A) ==================== -->
      <div
        v-if="activeTab === 'routes'"
        class="grid flex-1 grid-cols-1 gap-4 xl:min-h-0 xl:grid-cols-[minmax(0,1fr)_400px] 2xl:grid-cols-[minmax(0,1fr)_440px]"
      >
        <section class="ui-panel flex max-h-[540px] min-h-[340px] flex-col overflow-hidden xl:max-h-none xl:min-h-0" aria-labelledby="routes-table-title">
          <div class="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
            <div>
              <h2 id="routes-table-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">站点路由清单</h2>
              <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">
                匹配 {{ filteredRoutes.length }} / 共 {{ routes.length }} 条 · 批准仅在 Provider 精确读回后完成
              </p>
            </div>
            <div class="inline-flex flex-wrap rounded-md border border-gray-200 bg-gray-50 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.04]" role="tablist">
              <button
                v-for="option in ROUTE_STATE_TABS"
                :key="option.value"
                type="button"
                role="tab"
                :aria-selected="stateFilter === option.value"
                class="rounded px-2.5 py-1 font-semibold transition-colors"
                :class="stateFilter === option.value
                  ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white'
                  : 'text-gray-500 hover:text-gray-800 dark:text-gray-400'"
                @click="stateFilter = option.value"
              >
                {{ option.label }} <span class="opacity-70">{{ routeStateCounts[option.value] }}</span>
              </button>
            </div>
          </div>

          <div class="flex shrink-0 flex-wrap items-center gap-2 border-b border-gray-100 px-4 py-2.5 dark:border-white/[0.06]">
            <div class="relative">
              <SearchOutline class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
              <input
                v-model="routeSearch"
                class="ui-input !min-h-0 h-8 w-60 pl-8 pr-7 text-xs"
                placeholder="搜索网段前缀 / 站点 / 发布节点"
                aria-label="搜索站点路由"
              />
              <button
                v-if="routeSearch"
                type="button"
                class="absolute right-1.5 top-1/2 flex h-5 w-5 -translate-y-1/2 items-center justify-center rounded text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-white/10"
                aria-label="清空搜索"
                @click="routeSearch = ''"
              >
                <CloseOutline class="h-3.5 w-3.5" />
              </button>
            </div>
            <button v-if="hasRouteFilters" type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" @click="resetRouteFilters">
              清空筛选
            </button>
          </div>

          <div v-if="loading" class="flex flex-1 items-center justify-center py-12 text-xs text-gray-500">正在读取控制面与 Headscale 状态…</div>
          <div v-else-if="!pagedRoutes.length" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center">
            <GitNetworkOutline class="h-7 w-7 text-gray-400" />
            <p class="mt-2 text-sm font-medium text-gray-700 dark:text-gray-200">
              {{ routes.length ? '当前筛选下没有匹配路由' : '暂无已宣告的站点路由' }}
            </p>
            <p class="mt-1 max-w-sm text-xs text-gray-500 dark:text-gray-400">
              节点宣告子网前缀或出口路由后，将在此进入审批与权威读回流程。
            </p>
            <button v-if="hasRouteFilters" type="button" class="ui-button mt-3 min-h-8 px-3 text-xs" @click="resetRouteFilters">清空筛选</button>
          </div>
          <div v-else class="min-h-0 flex-1 overflow-auto [scrollbar-gutter:stable]">
            <table class="w-full min-w-[680px] text-left text-xs">
              <thead class="ui-table-head sticky top-0 z-10 bg-gray-50 dark:bg-[#192220]">
                <tr>
                  <th class="px-4 py-2.5">前缀 / 站点</th>
                  <th class="px-3 py-2.5">发布节点</th>
                  <th class="px-3 py-2.5">本地状态</th>
                  <th class="px-4 py-2.5">Provider 权威状态</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-gray-100 dark:divide-white/[0.06]">
                <tr
                  v-for="route in pagedRoutes"
                  :key="route.route_id"
                  class="h-14 cursor-pointer transition-colors"
                  :class="selectedRoute?.route_id === route.route_id
                    ? 'bg-blue-50/60 dark:bg-white/[0.05]'
                    : 'hover:bg-gray-50 dark:hover:bg-white/[0.025]'"
                  @click="selectedRouteId = route.route_id"
                >
                  <td class="px-4">
                    <p class="text-[13px] font-semibold text-gray-950 dark:text-white">{{ route.prefix }}</p>
                    <p class="mt-0.5 text-[11px] text-gray-500">{{ route.site_id }} · 优先级 {{ route.priority }}</p>
                  </td>
                  <td class="px-3">
                    <RouterLink :to="`/nodes/${encodeURIComponent(route.advertiser_node_id)}`" class="font-semibold text-blue-700 hover:underline dark:text-emerald-300" @click.stop>
                      {{ route.advertiser_node_id }}
                    </RouterLink>
                    <p class="mt-0.5 text-[11px] text-gray-500">{{ route.is_exit_route ? '出口路由' : '站点子网' }}</p>
                  </td>
                  <td class="px-3">
                    <span class="ui-status" :class="routeMeta(route.state).classes">{{ routeMeta(route.state).label }}</span>
                  </td>
                  <td class="px-4">
                    <span class="ui-status" :class="providerClasses(providerState(route).kind)">{{ providerState(route).label }}</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <PaginationBar
            :total="filteredRoutes.length"
            :page="routePage"
            :page-size="routePageSize"
            :page-sizes="PAGE_SIZES"
            @update:page="routePage = $event"
            @update:page-size="routePageSize = $event; routePage = 1"
          />
        </section>

        <!-- Right: Route Authority Detail Drawer -->
        <aside class="ui-panel flex max-h-[600px] min-h-[340px] flex-col overflow-hidden xl:max-h-none xl:min-h-0" aria-labelledby="route-detail-title">
          <div class="flex min-h-14 shrink-0 items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
            <div class="min-w-0">
              <h2 id="route-detail-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">权威读回详情</h2>
              <p class="mt-0.5 truncate text-xs leading-4 text-gray-500 dark:text-gray-400">
                {{ selectedRoute ? selectedRoute.route_id : '选择左侧路由查看对账证据与审批操作' }}
              </p>
            </div>
            <span v-if="selectedRoute" class="ui-status shrink-0" :class="routeMeta(selectedRoute.state).classes">
              {{ routeMeta(selectedRoute.state).label }}
            </span>
          </div>

          <div v-if="!selectedRoute" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center text-xs text-gray-500 dark:text-gray-400">
            <p>暂无选中路由</p>
            <p class="mt-1">选择左侧站点路由查看 Headscale 权威读回证据。</p>
          </div>

          <template v-else>
            <div class="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 [scrollbar-gutter:stable]">
              <div>
                <p class="text-base font-bold text-gray-950 dark:text-white">{{ selectedRoute.prefix }}</p>
                <p class="mt-0.5 text-xs text-gray-500 dark:text-gray-400">
                  {{ selectedRoute.is_exit_route ? '全局出口路由' : '站点子网宣告' }} · 站点 {{ selectedRoute.site_id }}
                </p>
              </div>

              <div class="rounded-lg border p-3 text-xs" :class="providerClasses(providerState(selectedRoute).kind)">
                <p class="font-semibold">{{ providerState(selectedRoute).label }}</p>
                <p class="mt-1 leading-5 opacity-90">{{ providerState(selectedRoute).detail }}</p>
              </div>

              <dl class="grid grid-cols-[5.5rem_minmax(0,1fr)] gap-y-2.5 text-xs leading-5">
                <dt class="text-gray-500 dark:text-gray-400">发布节点</dt>
                <dd class="truncate text-gray-800 dark:text-gray-100">{{ selectedRoute.advertiser_node_id }}</dd>
                <dt class="text-gray-500 dark:text-gray-400">路由优先级</dt>
                <dd class="text-gray-800 dark:text-gray-100">{{ selectedRoute.priority }}</dd>
                <dt class="text-gray-500 dark:text-gray-400">最近审批人</dt>
                <dd class="truncate text-gray-800 dark:text-gray-100">{{ selectedRoute.approved_by || '尚无批准人' }}</dd>
                <template v-if="selectedRouteMutation">
                  <dt class="text-gray-500 dark:text-gray-400">最近操作</dt>
                  <dd class="flex items-center gap-1.5 text-gray-800 dark:text-gray-100">
                    <span class="truncate">{{ selectedRouteMutation.mutation_id }}</span>
                    <button
                      type="button"
                      class="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded text-gray-400 hover:bg-gray-100 dark:hover:bg-white/10"
                      title="复制操作编号"
                      @click="copyText(selectedRouteMutation.mutation_id, 'mut-id')"
                    >
                      <component :is="copiedKey === 'mut-id' ? CheckmarkCircleOutline : CopyOutline" class="h-3 w-3" />
                    </button>
                  </dd>
                  <dt class="text-gray-500 dark:text-gray-400">操作状态</dt>
                  <dd><span class="ui-status" :class="mutationMeta(selectedRouteMutation.status).classes">{{ mutationMeta(selectedRouteMutation.status).label }}</span></dd>
                  <dt class="text-gray-500 dark:text-gray-400">更新时间</dt>
                  <dd class="text-gray-800 dark:text-gray-100">{{ formatTime(selectedRouteMutation.updated_at) }}</dd>
                </template>
              </dl>
            </div>

            <footer class="flex h-12 shrink-0 items-center gap-2 border-t border-gray-200 px-4 dark:border-white/10">
              <button
                v-if="selectedRoute.state !== 'approved'"
                type="button"
                class="ui-primary-button !min-h-0 h-8 px-3 text-xs"
                :disabled="!canOperate || actionBusy"
                @click="openRouteAction(selectedRoute, 'approved')"
              >
                批准前缀
              </button>
              <button
                v-if="selectedRoute.state === 'approved'"
                type="button"
                class="ui-button !min-h-0 h-8 px-3 text-xs"
                :disabled="!canOperate || actionBusy"
                @click="openRouteAction(selectedRoute, 'withdrawn')"
              >
                撤回前缀
              </button>
              <button
                v-if="selectedRoute.state === 'pending'"
                type="button"
                class="ui-button !min-h-0 h-8 px-3 text-xs text-red-600 dark:text-red-300"
                :disabled="!canOperate || actionBusy"
                @click="openRouteAction(selectedRoute, 'rejected')"
              >
                拒绝
              </button>
              <button
                v-if="selectedRouteMutation && ['failed', 'provider_applied', 'reconciliation_required'].includes(selectedRouteMutation.status)"
                type="button"
                class="ui-button ml-auto !min-h-0 h-8 px-2.5 text-xs"
                :disabled="!canOperate || actionBusy"
                @click="openReconcileAction(selectedRouteMutation)"
              >
                <SwapHorizontalOutline class="h-3.5 w-3.5" />重新对账
              </button>
            </footer>
          </template>
        </aside>
      </div>

      <!-- ==================== TAB 2: MUTATIONS & RECONCILIATION ==================== -->
      <section
        v-else
        class="ui-panel flex max-h-[560px] min-h-[340px] flex-1 flex-col overflow-hidden xl:max-h-none xl:min-h-0"
        aria-labelledby="mutations-title"
      >
        <div class="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
          <div>
            <h2 id="mutations-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">持久化操作与对账记录</h2>
            <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">
              匹配 {{ filteredMutations.length }} / 共 {{ mutations.length }} 条 · 不会因 Provider 或数据库瞬断丢失
            </p>
          </div>
          <div class="inline-flex rounded-md border border-gray-200 bg-gray-50 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.04]" role="tablist">
            <button
              v-for="tab in MUTATION_STATE_TABS"
              :key="tab.value"
              type="button"
              role="tab"
              :aria-selected="mutationStatusFilter === tab.value"
              class="rounded px-2.5 py-1 font-semibold transition-colors"
              :class="mutationStatusFilter === tab.value
                ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white'
                : 'text-gray-500 hover:text-gray-800 dark:text-gray-400'"
              @click="mutationStatusFilter = tab.value"
            >
              {{ tab.label }} <span class="opacity-70">{{ mutationStateCounts[tab.value] }}</span>
            </button>
          </div>
        </div>

        <div class="flex shrink-0 flex-wrap items-center gap-2 border-b border-gray-100 px-4 py-2.5 dark:border-white/[0.06]">
          <div class="relative">
            <SearchOutline class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
            <input
              v-model="mutationSearch"
              class="ui-input !min-h-0 h-8 w-60 pl-8 pr-7 text-xs"
              placeholder="搜索操作编号 / 网段前缀"
              aria-label="搜索路由操作记录"
            />
            <button
              v-if="mutationSearch"
              type="button"
              class="absolute right-1.5 top-1/2 flex h-5 w-5 -translate-y-1/2 items-center justify-center rounded text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-white/10"
              aria-label="清空搜索"
              @click="mutationSearch = ''"
            >
              <CloseOutline class="h-3.5 w-3.5" />
            </button>
          </div>
          <button v-if="hasMutationFilters" type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" @click="resetMutationFilters">
            清空筛选
          </button>
        </div>

        <div v-if="!pagedMutations.length" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center text-xs text-gray-500">
          <p class="text-sm font-medium text-gray-700 dark:text-gray-200">
            {{ mutations.length ? '当前筛选下没有匹配操作记录' : '尚无路由操作记录' }}
          </p>
          <button v-if="hasMutationFilters" type="button" class="ui-button mt-3 min-h-8 px-3 text-xs" @click="resetMutationFilters">清空筛选</button>
        </div>
        <div v-else class="min-h-0 flex-1 overflow-auto [scrollbar-gutter:stable]">
          <table class="w-full min-w-[760px] text-left text-xs">
            <thead class="ui-table-head sticky top-0 z-10 bg-gray-50 dark:bg-[#192220]">
              <tr>
                <th class="px-4 py-2.5">操作编号</th>
                <th class="px-3 py-2.5">前缀与状态跃迁</th>
                <th class="px-3 py-2.5">Provider / Revision</th>
                <th class="px-3 py-2.5">状态</th>
                <th class="px-3 py-2.5 text-right">更新时间</th>
                <th class="px-4 py-2.5 text-right">操作</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-gray-100 whitespace-nowrap dark:divide-white/[0.06]">
              <tr v-for="m in pagedMutations" :key="m.mutation_id" class="h-14 hover:bg-gray-50 dark:hover:bg-white/[0.025]">
                <td class="px-4 font-medium text-gray-950 dark:text-white">{{ m.mutation_id }}</td>
                <td class="px-3 text-gray-700 dark:text-gray-200">{{ m.prefix }} · {{ m.from_state }} → {{ m.target_state }}</td>
                <td class="px-3 text-gray-500 dark:text-gray-400">
                  {{ m.provider }} / {{ m.provider_node_id || '无' }} · {{ m.provider_revision || '待读回' }}
                </td>
                <td class="px-3">
                  <span class="ui-status" :class="mutationMeta(m.status).classes">{{ mutationMeta(m.status).label }}</span>
                </td>
                <td class="px-3 text-right text-gray-500 dark:text-gray-400">{{ formatTime(m.updated_at) }}</td>
                <td class="px-4 text-right">
                  <button
                    v-if="['failed', 'provider_applied', 'reconciliation_required'].includes(m.status)"
                    type="button"
                    class="ui-button !min-h-0 h-8 px-2.5 text-xs"
                    :disabled="!canOperate || actionBusy"
                    @click="openReconcileAction(m)"
                  >
                    <SwapHorizontalOutline class="h-3.5 w-3.5" />重新对账
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <PaginationBar
          :total="filteredMutations.length"
          :page="mutationPage"
          :page-size="mutationPageSize"
          :page-sizes="PAGE_SIZES"
          @update:page="mutationPage = $event"
          @update:page-size="mutationPageSize = $event; mutationPage = 1"
        />
      </section>
    </main>

    <ConfirmDialog
      v-if="action"
      :title="action.title"
      :message="action.detail"
      :confirm-text="actionBusy ? '正在执行…' : action.confirm"
      :type="action.type"
      @confirm="executeAction"
      @cancel="!actionBusy && (action = null)"
    />

    <div
      v-if="toast"
      role="status"
      class="fixed bottom-20 right-6 z-[85] flex items-center gap-2 rounded-lg border px-3.5 py-2.5 text-xs font-medium shadow-lg"
      :class="toast.tone === 'info'
        ? 'border-blue-200 bg-white text-blue-700 dark:border-blue-500/30 dark:bg-[#151d1b] dark:text-blue-300'
        : 'border-emerald-200 bg-white text-emerald-700 dark:border-emerald-500/30 dark:bg-[#151d1b] dark:text-emerald-300'"
    >
      <CheckmarkCircleOutline class="h-4 w-4 shrink-0" />
      <span>{{ toast.message }}</span>
      <button type="button" class="ml-1 opacity-60 hover:opacity-100" aria-label="关闭通知" @click="toast = null">
        <CloseOutline class="h-3.5 w-3.5" />
      </button>
    </div>
  </div>
</template>
