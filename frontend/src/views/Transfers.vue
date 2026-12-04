<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  CheckmarkCircleOutline,
  CloseOutline,
  CopyOutline,
  PauseOutline,
  PlayOutline,
  RefreshOutline,
  SearchOutline,
  ShieldCheckmarkOutline,
  SwapHorizontalOutline,
  WarningOutline,
} from '@vicons/ionicons5'
import {
  applyDownloadPlanAction,
  getDownloadPlan,
  getFileManifest,
  getTransferOverview,
  listNodes,
  listPlanChunks,
  listRequestPlans,
  listResourcePools,
  retryDownloadPlan,
} from '@/api/nodes'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import ConsolePageHeader from '@/components/ConsolePageHeader.vue'
import PaginationBar from '@/components/PaginationBar.vue'
import SelectMenu from '@/components/SelectMenu.vue'
import StatCard from '@/components/StatCard.vue'
import TransferLedStrip from '@/components/TransferLedStrip.vue'
import {
  copyToClipboard,
  formatApiError,
  formatBandwidthMbps,
  formatBytes,
  formatDateTime,
  formatTimeOnly,
} from '@/utils/nodeDisplay'
import { nodeColor, setKnownNodes } from '@/utils/nodeColors'

const router = useRouter()
const loading = ref(false)
const initialLoaded = ref(false)
const loadError = ref('')
const toast = ref(null) // { message, tone: 'success' | 'error' | 'info' }
const limit = ref(50)
const nodes = ref([])
const resourcePools = ref([])
const overview = ref(emptyOverview())
const requests = ref([])
const consumerFilter = ref('')
const requestStatusFilter = ref('all')
const requestSearch = ref('')

// Task table pagination
const page = ref(1)
const pageSize = ref(8)
const TASK_PAGE_SIZES = [8, 12, 20, 50]

// Persisted chunks pagination inside detail panel
const chunkPage = ref(1)
const CHUNK_PAGE_SIZE = 10

// View mode switcher from UI studio design: A (table + drawer) | B (lanes) | C (topology + event stream)
const viewScheme = ref('A') // 'A' | 'B' | 'C'
const VIEW_SCHEMES = [
  { key: 'A', label: '表格 + 抽屉' },
  { key: 'B', label: '状态泳道' },
  { key: 'C', label: '路由拓扑' },
]

// SSE real-time state (state-change push only, zero periodic polling)
const streamState = ref('connecting') // connecting | live | reconnecting | paused | sleeping | error
const lastSyncedAt = ref('')
const lastEventSummary = ref('')
const streamUserPaused = ref(false)
const sseEvents = ref([]) // [{ id, kind, label, entityId, at }]
const flashedRequestId = ref('')

let sseEventSeq = 0
let flashTimer = null
let eventSource = null
let reconnectTimer = null
let debounceRefreshTimer = null
let toastTimer = null
let reconnectAttempts = 0
let disposed = false

// Row strips: chunk rows per plan (refetched only when plan.updated_at changes) + file names per hash
const chunksByPlan = ref({})
const fileNames = ref({})
const inFlightChunkPlans = new Set()

// Side detail panel (inspection + emergency controls: pause / resume / cancel / retry)
const selectedRequestId = ref('')
const plans = ref([])
const selectedPlan = ref(null)
const chunks = ref([])
const detailLoading = ref(false)
const detailError = ref('')
const actionLoading = ref('')
const cancelTarget = ref(null)
const copiedKey = ref('')

const EVENT_KIND_LABELS = {
  request_created: '新传输请求',
  plan_created: '生成传输计划',
  requests_reconciled: '待规划任务已调度',
  plan_claimed: '节点已领取计划',
  plan_pause: '计划已暂停',
  plan_resume: '计划已恢复',
  plan_cancel: '计划已取消',
  plan_retried: '失败计划已重试',
  plan_reported: '传输结果已回执',
  chunk_progress: '分块进度更新',
  distribution_created: '新动态分发任务',
  distribution_published: '主发已校验发布',
}

const STATUS_TABS = [
  { key: 'all', label: '全部' },
  { key: 'running', label: '传输中' },
  { key: 'pending', label: '待规划' },
  { key: 'paused', label: '已暂停' },
  { key: 'completed', label: '已完成' },
  { key: 'failed', label: '失败/取消' },
]

const metrics = computed(() => overview.value.metrics || emptyOverview().metrics)
const successRatePercent = computed(() => (
  metrics.value.success_rate === null || metrics.value.success_rate === undefined
    ? 0
    : Math.round(Number(metrics.value.success_rate) * 100)
))

// recent_plans is ordered newest-first (created_at DESC); keep the first (newest) plan per request.
const latestPlanByRequest = computed(() => {
  const map = new Map()
  for (const plan of overview.value.recent_plans || []) {
    if (plan?.request_id && !map.has(plan.request_id)) {
      map.set(plan.request_id, plan)
    }
  }
  return map
})

const nodeNameById = computed(() => new Map(nodes.value.map((node) => [node.node_id, node.name || node.node_id])))

// Distinct actual consumers seen in the current request window
const consumerSelectOptions = computed(() => {
  const ids = [...new Set(requests.value.map((request) => request.consumer_id).filter(Boolean))]
  return [
    { value: '', label: '全部接收端' },
    ...ids.map((id) => ({ value: id, label: nodeNameById.value.get(id) || id })),
  ]
})

const LIMIT_OPTIONS = [
  { value: 20, label: '拉取近 20 条' },
  { value: 50, label: '拉取近 50 条' },
  { value: 100, label: '拉取近 100 条' },
  { value: 200, label: '拉取近 200 条' },
]

const planSelectOptions = computed(() => plans.value.map((plan) => ({
  value: plan.plan_id,
  label: `${plan.plan_id} · ${planStatusLabel(plan.status)}`,
})))

const hasActiveFilters = computed(() => Boolean(
  requestStatusFilter.value !== 'all' || requestSearch.value.trim() || consumerFilter.value,
))

function effectiveStatus(request) {
  return latestPlanByRequest.value.get(request.request_id)?.status || request.status
}

function statusBucket(status) {
  if (['running', 'active'].includes(status)) return 'running'
  if (['failed', 'cancelled'].includes(status)) return 'failed'
  return status
}

const statusTabCounts = computed(() => {
  const counts = { all: 0, running: 0, pending: 0, paused: 0, completed: 0, failed: 0 }
  for (const request of requests.value) {
    if (consumerFilter.value && request.consumer_id !== consumerFilter.value) continue
    counts.all += 1
    const bucket = statusBucket(effectiveStatus(request))
    if (bucket in counts) counts[bucket] += 1
  }
  return counts
})

const visibleRequests = computed(() => {
  const query = requestSearch.value.trim().toLowerCase()
  return requests.value.filter((request) => {
    if (consumerFilter.value && request.consumer_id !== consumerFilter.value) return false
    if (requestStatusFilter.value !== 'all' && statusBucket(effectiveStatus(request)) !== requestStatusFilter.value) return false
    if (!query) return true
    return [request.request_id, request.consumer_id, request.content_hash, request.file_name || fileNames.value[request.content_hash]]
      .some((value) => String(value || '').toLowerCase().includes(query))
  })
})

const pageCount = computed(() => Math.max(1, Math.ceil(visibleRequests.value.length / pageSize.value)))
const paginatedRequests = computed(() => {
  const safePage = Math.min(page.value, pageCount.value)
  const start = (safePage - 1) * pageSize.value
  return visibleRequests.value.slice(start, start + pageSize.value)
})

const selectedRequest = computed(() => visibleRequests.value.find((item) => item.request_id === selectedRequestId.value) || null)
const planProviders = computed(() => (selectedPlan.value ? providerRecords(selectedPlan.value) : []))
const selectedSegments = computed(() => buildSegments(selectedPlan.value, chunks.value))
const selectedProgress = computed(() => progressOf(selectedPlan.value, chunks.value))
const providerBreakdown = computed(() => buildProviderBreakdown(selectedPlan.value, chunks.value))

const chunkPageCount = computed(() => Math.max(1, Math.ceil(chunks.value.length / CHUNK_PAGE_SIZE)))
const paginatedChunks = computed(() => {
  const safe = Math.min(chunkPage.value, chunkPageCount.value)
  const start = (safe - 1) * CHUNK_PAGE_SIZE
  return chunks.value.slice(start, start + CHUNK_PAGE_SIZE)
})

// Fixed-width live indicator, no pulsing: state changes never shift the header.
const streamBadge = computed(() => ({
  live: { label: '实时推送 · 已连接', classes: 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300', dot: 'bg-emerald-500', clickable: false },
  connecting: { label: '正在连接实时流', classes: 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300', dot: 'bg-blue-500', clickable: false },
  reconnecting: { label: '连接中断 · 重连中', classes: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300', dot: 'bg-amber-500', clickable: true },
  sleeping: { label: '后台休眠 · 已断开', classes: 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/10 dark:text-gray-300', dot: 'bg-gray-400', clickable: false },
  paused: { label: '实时推送已暂停', classes: 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/10 dark:text-gray-300', dot: 'bg-gray-400', clickable: true },
  error: { label: '推送受限 · 点此重连', classes: 'border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300', dot: 'bg-rose-500', clickable: true },
}[streamState.value]))

function emptyOverview() {
  return {
    metrics: {
      request_count: 0,
      planned_request_count: 0,
      pending_request_count: 0,
      completed_request_count: 0,
      plan_count: 0,
      active_plan_count: 0,
      running_plan_count: 0,
      paused_plan_count: 0,
      completed_plan_count: 0,
      failed_plan_count: 0,
      cancelled_plan_count: 0,
      success_rate: null,
      bytes_transferred: 0,
      avg_mbps: null,
    },
    failures: [],
    providers: [],
    recent_requests: [],
    recent_plans: [],
    recent_reports: [],
  }
}

const apiErrorMessage = formatApiError

function showToast(message, tone = 'success') {
  toast.value = { message, tone }
  if (toastTimer) window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => {
    toast.value = null
  }, 3000)
}

function resetFilters() {
  requestStatusFilter.value = 'all'
  requestSearch.value = ''
  consumerFilter.value = ''
  page.value = 1
}

async function copyText(text, key = 'id') {
  if (!text) return
  const ok = await copyToClipboard(text)
  if (ok) {
    copiedKey.value = key
    showToast('已复制到剪贴板', 'info')
    window.setTimeout(() => {
      if (copiedKey.value === key) copiedKey.value = ''
    }, 1500)
  } else {
    showToast('浏览器未授予剪贴板权限', 'error')
  }
}

function triggerRowFlash(requestId) {
  if (!requestId) return
  flashedRequestId.value = requestId
  if (flashTimer) window.clearTimeout(flashTimer)
  flashTimer = window.setTimeout(() => {
    if (flashedRequestId.value === requestId) flashedRequestId.value = ''
  }, 1200)
}

function recordSseEvent(kind, entityId = '') {
  const label = EVENT_KIND_LABELS[kind] || kind || '状态更新'
  sseEventSeq += 1
  const entry = {
    id: `ev-${Date.now()}-${sseEventSeq}`,
    kind: kind || 'transfer_state',
    label,
    entityId: entityId || '',
    at: new Date().toISOString(),
  }
  sseEvents.value = [entry, ...sseEvents.value].slice(0, 40)
  if (entityId) triggerRowFlash(entityId)
}

const SWIMLANE_DEFS = [
  { key: 'pending', label: '待规划' },
  { key: 'running', label: '传输中' },
  { key: 'paused', label: '已暂停' },
  { key: 'completed', label: '已完成' },
  { key: 'failed', label: '失败 / 取消' },
]

function laneRequests(laneKey) {
  return visibleRequests.value.filter((req) => {
    const st = effectiveStatus(req)
    if (laneKey === 'pending') return ['pending', 'planned', 'active'].includes(st)
    if (laneKey === 'failed') return ['failed', 'cancelled'].includes(st)
    return st === laneKey
  })
}

function rowProviderCount(request) {
  const plan = latestPlan(request.request_id)
  if (!plan) return 0
  const rows = chunksByPlan.value[plan.plan_id]?.rows
  if (rows?.length) return new Set(rows.map((c) => c.provider_id).filter(Boolean)).size
  return providerRecords(plan).length
}

const topologyProviders = computed(() => {
  if (providerBreakdown.value.length) {
    const total = providerBreakdown.value.reduce((sum, entry) => sum + Number(entry.length || 0), 0) || 1
    return providerBreakdown.value.map((entry) => ({
      id: entry.provider,
      label: nodeLabel(entry.provider),
      color: entry.color,
      sharePct: Math.max(1, Math.round((entry.length / total) * 100)),
      percent: entry.percent,
      state: entry.state,
      stateLabel: entry.stateLabel,
    }))
  }
  const list = planProviders.value
  if (!list.length) return []
  const even = Math.round(100 / list.length)
  return list.map((p) => ({
    id: p.provider_id,
    label: nodeLabel(p.provider_id),
    color: nodeColor(p.provider_id),
    sharePct: even,
    percent: selectedProgress.value,
    state: selectedPlan.value?.status === 'running' ? 'rx' : 'idle',
    stateLabel: planStatusLabel(selectedPlan.value?.status),
  }))
})

const topologySvgHeight = computed(() => Math.max(84, topologyProviders.value.length * 52))

/* ---------------- SSE stream ---------------- */
function streamUrl() {
  const base = String(import.meta.env.BASE_URL || '/').replace(/\/+$/, '')
  return `${base}/api/transfers/stream`
}

function closeStream() {
  if (reconnectTimer) {
    window.clearTimeout(reconnectTimer)
    reconnectTimer = null
  }
  if (eventSource) {
    eventSource.close()
    eventSource = null
  }
}

function scheduleReconnect() {
  if (disposed || streamUserPaused.value || document.hidden) return
  if (reconnectTimer) return
  reconnectAttempts += 1
  const delayMs = Math.min(30000, 2000 * (2 ** Math.min(reconnectAttempts - 1, 4)))
  streamState.value = reconnectAttempts > 5 ? 'error' : 'reconnecting'
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = null
    connectStream()
  }, delayMs)
}

function triggerDebouncedSync() {
  if (debounceRefreshTimer) window.clearTimeout(debounceRefreshTimer)
  debounceRefreshTimer = window.setTimeout(async () => {
    debounceRefreshTimer = null
    await refreshData({ quiet: true })
    if (selectedRequestId.value) await refreshPlanDetail(selectedPlan.value?.plan_id)
  }, 350)
}

function connectStream() {
  if (disposed || streamUserPaused.value || document.hidden) return
  closeStream()
  streamState.value = reconnectAttempts > 0 ? 'reconnecting' : 'connecting'
  try {
    const source = new EventSource(streamUrl(), { withCredentials: true })
    eventSource = source

    source.addEventListener('connected', () => {
      reconnectAttempts = 0
      streamState.value = 'live'
    })

    source.addEventListener('transfer_state', (event) => {
      reconnectAttempts = 0
      streamState.value = 'live'
      try {
        const parsed = JSON.parse(event.data || '{}')
        const label = EVENT_KIND_LABELS[parsed.kind] || parsed.kind || '状态更新'
        const target = parsed.entity_id ? ` · ${parsed.entity_id}` : ''
        lastEventSummary.value = `${label}${target}`
        recordSseEvent(parsed.kind, parsed.entity_id || '')
      } catch {
        lastEventSummary.value = '后台状态变更'
        recordSseEvent('transfer_state', '')
      }
      triggerDebouncedSync()
    })

    source.addEventListener('reconnect', () => {
      closeStream()
      reconnectAttempts = 0
      reconnectTimer = window.setTimeout(() => {
        reconnectTimer = null
        connectStream()
      }, 500)
    })

    source.onerror = () => {
      closeStream()
      scheduleReconnect()
    }
  } catch {
    streamState.value = 'error'
  }
}

function reconnectStreamNow() {
  if (!streamBadge.value.clickable) return
  streamUserPaused.value = false
  reconnectAttempts = 0
  connectStream()
  refreshData({ quiet: true })
}

function toggleStreamPause() {
  streamUserPaused.value = !streamUserPaused.value
  if (streamUserPaused.value) {
    closeStream()
    streamState.value = 'paused'
    showToast('已暂停实时推送，仍可手动同步', 'info')
  } else {
    reconnectAttempts = 0
    connectStream()
    refreshData({ quiet: true })
    showToast('已恢复实时推送', 'success')
  }
}

function handleVisibilityChange() {
  if (streamUserPaused.value) return
  if (document.hidden) {
    closeStream()
    streamState.value = 'sleeping'
  } else {
    reconnectAttempts = 0
    connectStream()
    refreshData({ quiet: true })
  }
}

/* ---------------- data loading ---------------- */
async function refreshData({ quiet = false } = {}) {
  if (!quiet) loading.value = true
  loadError.value = ''
  try {
    const data = await getTransferOverview({ limit: limit.value })
    overview.value = {
      ...emptyOverview(),
      ...(data || {}),
      metrics: { ...emptyOverview().metrics, ...(data?.metrics || {}) },
    }
    requests.value = Array.isArray(data?.recent_requests) ? data.recent_requests : []
    lastSyncedAt.value = new Date().toISOString()
    initialLoaded.value = true
    clampPage()
    ensureSelection()
    syncFileNames()
    syncRowChunks()
  } catch (error) {
    loadError.value = apiErrorMessage(error, '传输看板数据加载失败')
  } finally {
    loading.value = false
  }
}

async function loadMetadata() {
  const [nodeRes, poolRes] = await Promise.allSettled([
    listNodes({ limit: 1000 }),
    listResourcePools({ enabled: true, limit: 500 }),
  ])
  if (nodeRes.status === 'fulfilled' && Array.isArray(nodeRes.value)) {
    nodes.value = nodeRes.value
    setKnownNodes(nodeRes.value.map((node) => node.node_id))
  }
  if (poolRes.status === 'fulfilled' && Array.isArray(poolRes.value)) resourcePools.value = poolRes.value
}

async function inBatches(items, size, worker) {
  for (let index = 0; index < items.length; index += size) {
    await Promise.allSettled(items.slice(index, index + size).map(worker))
  }
}

// Fetch chunk rows only for the current page's visible plans whose updated_at changed.
async function syncRowChunks() {
  const targets = paginatedRequests.value
    .map((request) => latestPlan(request.request_id))
    .filter(Boolean)
    .filter((plan) => (
      chunksByPlan.value[plan.plan_id]?.updatedAt !== plan.updated_at
      && !inFlightChunkPlans.has(plan.plan_id)
    ))
  await inBatches(targets, 6, async (plan) => {
    inFlightChunkPlans.add(plan.plan_id)
    try {
      const rows = await listPlanChunks(plan.plan_id)
      chunksByPlan.value = { ...chunksByPlan.value, [plan.plan_id]: { updatedAt: plan.updated_at, rows: Array.isArray(rows) ? rows : [] } }
    } finally {
      inFlightChunkPlans.delete(plan.plan_id)
    }
  })
}

async function syncFileNames() {
  const missingHashes = [...new Set(
    requests.value
      .filter((request) => request.content_hash && !request.file_name && !(request.content_hash in fileNames.value))
      .map((request) => request.content_hash),
  )]
  if (!missingHashes.length) return
  await inBatches(missingHashes, 6, async (hash) => {
    let name = ''
    try {
      name = (await getFileManifest(hash))?.file_name || ''
    } finally {
      fileNames.value = { ...fileNames.value, [hash]: name }
    }
  })
}

function clampPage() {
  if (page.value > pageCount.value) page.value = pageCount.value
  if (page.value < 1) page.value = 1
}

function ensureSelection() {
  const list = paginatedRequests.value
  if (!list.length) {
    selectedRequestId.value = ''
    selectedPlan.value = null
    plans.value = []
    chunks.value = []
    return
  }
  if (!list.some((request) => request.request_id === selectedRequestId.value)) selectRequest(list[0])
}

async function selectRequest(request) {
  if (!request || request.request_id === selectedRequestId.value) return
  selectedRequestId.value = request.request_id
  chunkPage.value = 1
  detailError.value = ''
  // Hydrate immediately from cached overview + chunk rows so the detail panel never collapses or flashes on click.
  const cachedPlan = latestPlan(request.request_id)
  selectedPlan.value = cachedPlan
  plans.value = cachedPlan ? [cachedPlan] : []
  chunks.value = cachedPlan ? (chunksByPlan.value[cachedPlan.plan_id]?.rows || []) : []
  detailLoading.value = !cachedPlan
  try {
    const rows = await listRequestPlans(request.request_id, { limit: 100 })
    if (selectedRequestId.value !== request.request_id) return
    plans.value = Array.isArray(rows) ? rows : []
    if (plans.value.length) {
      const latest = plans.value[0]
      selectedPlan.value = latest
      const cached = chunksByPlan.value[latest.plan_id]
      const chunkRows = cached?.updatedAt === latest.updated_at
        ? cached.rows
        : await listPlanChunks(latest.plan_id)
      if (selectedRequestId.value !== request.request_id) return
      chunks.value = Array.isArray(chunkRows) ? chunkRows : []
      chunksByPlan.value = { ...chunksByPlan.value, [latest.plan_id]: { updatedAt: latest.updated_at, rows: chunks.value } }
    } else {
      selectedPlan.value = null
      chunks.value = []
    }
  } catch (error) {
    if (selectedRequestId.value === request.request_id) detailError.value = apiErrorMessage(error, '计划详情加载失败')
  } finally {
    if (selectedRequestId.value === request.request_id) detailLoading.value = false
  }
}

async function loadPlan(planId) {
  if (!planId) return
  const targetRequestId = selectedRequestId.value
  chunkPage.value = 1
  detailLoading.value = true
  detailError.value = ''
  try {
    const [plan, rows] = await Promise.all([getDownloadPlan(planId), listPlanChunks(planId)])
    if (selectedRequestId.value !== targetRequestId) return
    selectedPlan.value = plan
    chunks.value = Array.isArray(rows) ? rows : []
    chunksByPlan.value = { ...chunksByPlan.value, [planId]: { updatedAt: plan.updated_at, rows: chunks.value } }
  } catch (error) {
    if (selectedRequestId.value === targetRequestId) detailError.value = apiErrorMessage(error, '计划或分块加载失败')
  } finally {
    if (selectedRequestId.value === targetRequestId) detailLoading.value = false
  }
}

async function refreshPlanDetail(preferredPlanId = selectedPlan.value?.plan_id) {
  if (!selectedRequestId.value) return
  const targetRequestId = selectedRequestId.value
  detailLoading.value = true
  detailError.value = ''
  try {
    const rows = await listRequestPlans(targetRequestId, { limit: 100 })
    if (selectedRequestId.value !== targetRequestId) return
    plans.value = Array.isArray(rows) ? rows : []
    const plan = plans.value.find((item) => item.plan_id === preferredPlanId) || plans.value[0] || null
    selectedPlan.value = plan
    chunks.value = plan ? await listPlanChunks(plan.plan_id) : []
    if (plan) chunksByPlan.value = { ...chunksByPlan.value, [plan.plan_id]: { updatedAt: plan.updated_at, rows: chunks.value } }
  } catch (error) {
    if (selectedRequestId.value === targetRequestId) detailError.value = apiErrorMessage(error, '计划详情刷新失败')
  } finally {
    if (selectedRequestId.value === targetRequestId) detailLoading.value = false
  }
}

async function applyPlanAction(action) {
  if (!selectedPlan.value || actionLoading.value) return
  actionLoading.value = action
  detailError.value = ''
  try {
    const updated = await applyDownloadPlanAction(selectedPlan.value.plan_id, action)
    showToast(({ pause: '计划已暂停', resume: '计划已恢复', cancel: '计划已取消' })[action], 'success')
    cancelTarget.value = null
    await Promise.all([refreshPlanDetail(updated.plan_id), refreshData({ quiet: true })])
  } catch (error) {
    const message = apiErrorMessage(error, '计划状态更新失败')
    detailError.value = message
    showToast(message, 'error')
  } finally {
    actionLoading.value = ''
  }
}

async function retryPlan() {
  if (!selectedPlan.value || actionLoading.value) return
  actionLoading.value = 'retry'
  detailError.value = ''
  try {
    const newPlan = await retryDownloadPlan(selectedPlan.value.plan_id)
    showToast('已创建新的重试计划', 'success')
    await Promise.all([refreshPlanDetail(newPlan.plan_id), refreshData({ quiet: true })])
  } catch (error) {
    const message = apiErrorMessage(error, '失败计划重试失败')
    detailError.value = message
    showToast(message, 'error')
  } finally {
    actionLoading.value = ''
  }
}

function handlePageSizeChange(nextSize) {
  pageSize.value = nextSize
  page.value = 1
  // If user requests more rows per page than the current backend fetch window, expand limit automatically.
  if (nextSize > limit.value && metrics.value.request_count > requests.value.length) {
    limit.value = nextSize
    refreshData({ quiet: true })
  }
}

// Keyboard navigation: Up / Down switches selected task within current page
function handleKeydown(event) {
  if (cancelTarget.value) return
  const tag = event.target?.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || event.target?.isContentEditable) return
  const list = paginatedRequests.value
  if (!list.length) return
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    const currentIndex = list.findIndex((item) => item.request_id === selectedRequestId.value)
    const delta = event.key === 'ArrowDown' ? 1 : -1
    const nextIndex = currentIndex < 0 ? 0 : Math.max(0, Math.min(list.length - 1, currentIndex + delta))
    if (list[nextIndex]) selectRequest(list[nextIndex])
  }
}

/* ---------------- LED strip model ---------------- */
function chunkState(planStatus, statuses) {
  const allDone = statuses.every((status) => status === 'completed')
  if (allDone) return 'done'
  if (statuses.includes('failed')) return 'bad'
  if (['paused', 'cancelled'].includes(planStatus)) return 'hold'
  if (['running', 'active'].includes(planStatus) && statuses.includes('in_progress')) return 'rx'
  return 'idle'
}

const CHUNK_STATE_LABEL = { rx: '接收中', done: '完成', hold: '已暂停', bad: '出错', idle: '等待' }

function buildSegments(plan, rows) {
  if (!plan) return []
  const ordered = [...(rows || [])].sort((a, b) => a.ordinal - b.ordinal)
  if (!ordered.length) {
    const percent = progressOf(plan, [])
    return [{
      key: `${plan.plan_id}-all`,
      color: 'var(--node-7)',
      share: 1,
      done: percent,
      state: plan.status === 'completed' ? 'done' : ['running', 'active'].includes(plan.status) ? 'rx' : ['paused', 'cancelled'].includes(plan.status) ? 'hold' : plan.status === 'failed' ? 'bad' : 'idle',
      title: '整体进度',
      rows: [['已接收', `${formatBytes(plan.progress_bytes)} / ${formatBytes(plan.requested_length)}`]],
    }]
  }
  const groups = []
  for (const chunk of ordered) {
    const last = groups[groups.length - 1]
    if (last && last.provider === chunk.provider_id) last.items.push(chunk)
    else groups.push({ provider: chunk.provider_id, items: [chunk] })
  }
  return groups.map((group, index) => {
    const length = group.items.reduce((sum, chunk) => sum + Number(chunk.length || 0), 0)
    const completed = group.items.reduce((sum, chunk) => sum + Number(chunk.bytes_completed || 0), 0)
    const start = Number(group.items[0].offset || 0)
    const state = chunkState(plan.status === 'cancelled' ? 'cancelled' : plan.status, group.items.map((chunk) => chunk.status))
    const errors = group.items.map((chunk) => chunk.error_code).filter(Boolean)
    return {
      key: `${group.provider}-${index}`,
      color: nodeColor(group.provider),
      share: Math.max(length, 1),
      done: length ? Math.min(100, (completed / length) * 100) : 0,
      state,
      title: nodeLabel(group.provider),
      rows: [
        ['区间', `${formatBytes(start)} – ${formatBytes(start + length)}`],
        ['已接收', `${formatBytes(completed)} / ${formatBytes(length)}`],
        ['分块', `${group.items.length} 块`],
        ['状态', errors.length ? `出错 · ${errors[0]}` : CHUNK_STATE_LABEL[state]],
      ],
    }
  })
}

function buildProviderBreakdown(plan, rows) {
  if (!plan || !rows?.length) return []
  const byProvider = new Map()
  for (const chunk of rows) {
    const entry = byProvider.get(chunk.provider_id) || { provider: chunk.provider_id, length: 0, completed: 0, count: 0, statuses: [], start: Infinity, end: 0, errors: [] }
    entry.length += Number(chunk.length || 0)
    entry.completed += Number(chunk.bytes_completed || 0)
    entry.count += 1
    entry.statuses.push(chunk.status)
    entry.start = Math.min(entry.start, Number(chunk.offset || 0))
    entry.end = Math.max(entry.end, Number(chunk.offset || 0) + Number(chunk.length || 0))
    if (chunk.error_code) entry.errors.push(chunk.error_code)
    byProvider.set(chunk.provider_id, entry)
  }
  return [...byProvider.values()]
    .sort((a, b) => a.start - b.start)
    .map((entry) => {
      const state = chunkState(plan.status, entry.statuses)
      return {
        ...entry,
        percent: entry.length ? Math.round((entry.completed / entry.length) * 100) : 0,
        state,
        stateLabel: entry.errors.length ? '出错' : CHUNK_STATE_LABEL[state],
        color: nodeColor(entry.provider),
      }
    })
}

function rowSegments(request) {
  const plan = latestPlan(request.request_id)
  return buildSegments(plan, chunksByPlan.value[plan?.plan_id]?.rows)
}

function progressOf(plan, rows) {
  if (!plan) return 0
  if (rows?.length) {
    const total = rows.reduce((sum, chunk) => sum + Number(chunk.length || 0), 0)
    const done = rows.reduce((sum, chunk) => sum + Number(chunk.bytes_completed || 0), 0)
    return total ? Math.min(100, Math.round((done / total) * 100)) : 0
  }
  return planProgressPercent(plan)
}

function rowProgress(request) {
  const plan = latestPlan(request.request_id)
  return progressOf(plan, chunksByPlan.value[plan?.plan_id]?.rows)
}

/* ---------------- display helpers ---------------- */
function providerRecords(plan) {
  try {
    const parsed = JSON.parse(plan?.selected_providers_json || '[]')
    if (!Array.isArray(parsed)) return []
    return parsed.filter((provider) => provider?.provider_id)
  } catch {
    return []
  }
}

function providerTransportSecurity(provider) {
  const candidates = Array.isArray(provider?.endpoint_candidates) ? provider.endpoint_candidates : []
  const values = [...new Set(candidates.map((candidate) => candidate?.transport_security).filter(Boolean))]
  if (values.includes('tls+wireguard')) return 'TLS + WireGuard'
  if (values.includes('wireguard') && values.includes('tls')) return 'WireGuard / TLS'
  if (values.includes('wireguard')) return 'WireGuard'
  if (values.includes('tls')) return 'TLS'
  if (values.includes('local')) return '本机通道'
  return '直连通道'
}

function alternateProviderCount(value) {
  try {
    const parsed = JSON.parse(value || '[]')
    return Array.isArray(parsed) ? parsed.length : 0
  } catch {
    return 0
  }
}

function nodeLabel(id) {
  return nodeNameById.value.get(id) || id || '—'
}

function requestTitle(request) {
  return request.file_name || fileNames.value[request.content_hash] || `${String(request.content_hash || '').slice(0, 16)}…`
}

function requestSize(request) {
  const plan = latestPlan(request.request_id)
  const length = plan?.requested_length || request.requested_length
  return length ? formatBytes(length) : '整文件'
}

function requestStatusLabel(status) {
  return ({ pending: '待规划', planned: '已规划', completed: '完成', cancelled: '已取消', failed: '失败' })[status] || status || '未知'
}

function planStatusLabel(status) {
  return ({ active: '待领取', running: '传输中', paused: '已暂停', completed: '完成', failed: '失败', cancelled: '已取消' })[status] || status || '未知'
}

function rowStatusLabel(request) {
  const plan = latestPlan(request.request_id)
  return plan ? planStatusLabel(plan.status) : requestStatusLabel(request.status)
}

function chunkStatusLabel(status) {
  return ({ pending: '等待', in_progress: '传输中', completed: '完成', failed: '失败' })[status] || status || '未知'
}

function statusClass(status) {
  if (['planned', 'active', 'running'].includes(status)) return 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300'
  if (['completed', 'healthy'].includes(status)) return 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300'
  if (['failed'].includes(status)) return 'border-red-200 bg-red-50 text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300'
  if (['paused', 'pending', 'in_progress'].includes(status)) return 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300'
  return 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/[0.05] dark:text-gray-400'
}

function requestRange(request) {
  const offset = Number(request.requested_offset || 0)
  if (request.requested_length === null || request.requested_length === undefined) return `${formatBytes(offset)} 起至结尾`
  return `${formatBytes(offset)} + ${formatBytes(request.requested_length)}`
}

function planProgressPercent(plan) {
  const total = Number(plan?.requested_length || plan?.total_bytes || 0)
  if (!total) return plan?.status === 'completed' ? 100 : 0
  return Math.max(0, Math.min(100, Math.round((Number(plan.progress_bytes || 0) / total) * 100)))
}

function chunkProgressPercent(chunk) {
  const total = Number(chunk?.length || 0)
  if (!total) return chunk?.status === 'completed' ? 100 : 0
  return Math.max(0, Math.min(100, Math.round((Number(chunk.bytes_completed || 0) / total) * 100)))
}

function latestPlan(requestId) {
  return latestPlanByRequest.value.get(requestId) || null
}

const formatDate = (value) => formatDateTime(value)
const formatTime = (value) => formatTimeOnly(value)

function lastUpdate(request) {
  const plan = latestPlan(request.request_id)
  return formatTime(plan?.updated_at || request.updated_at)
}

function requestResourcePoolId(request) {
  if (!request?.constraints_json) return ''
  try {
    return JSON.parse(request.constraints_json)?.resource_pool_id || ''
  } catch {
    return ''
  }
}

function resourcePoolLabel(poolId) {
  if (!poolId) return '全局可用节点'
  const pool = resourcePools.value.find((item) => item.pool_id === poolId)
  return pool?.name || poolId
}

watch([requestStatusFilter, requestSearch, consumerFilter], () => {
  page.value = 1
})

watch(() => paginatedRequests.value.map((request) => request.request_id).join('|'), () => {
  clampPage()
  ensureSelection()
  syncFileNames()
  syncRowChunks()
})

onMounted(async () => {
  document.addEventListener('visibilitychange', handleVisibilityChange)
  window.addEventListener('keydown', handleKeydown)
  await Promise.all([refreshData(), loadMetadata()])
  connectStream()
})

onBeforeUnmount(() => {
  disposed = true
  document.removeEventListener('visibilitychange', handleVisibilityChange)
  window.removeEventListener('keydown', handleKeydown)
  if (debounceRefreshTimer) window.clearTimeout(debounceRefreshTimer)
  if (toastTimer) window.clearTimeout(toastTimer)
  if (flashTimer) window.clearTimeout(flashTimer)
  closeStream()
})
</script>

<template>
  <div class="flex min-h-full flex-col bg-[#f8fafc] tabular-nums dark:bg-[#0d1211] xl:h-full xl:overflow-hidden">
    <ConsolePageHeader
      title="任务与路由看板"
      description="多节点分块聚合监控；后台状态变更通过 SSE 即时推送（零定时轮询），保留暂停 / 恢复 / 取消 / 重试应急控制。"
    >
      <template #badges>
        <button
          type="button"
          class="ui-status max-w-[13rem] justify-center gap-1.5"
          :class="[streamBadge.classes, streamBadge.clickable ? 'cursor-pointer hover:brightness-105' : 'cursor-default']"
          :title="lastEventSummary ? `最近推送：${lastEventSummary}` : '等待后台状态变更'"
          @click="reconnectStreamNow"
        >
          <span class="h-2 w-2 shrink-0 rounded-full" :class="streamBadge.dot"></span>
          <span class="truncate">{{ streamBadge.label }}</span>
        </button>
      </template>
      <template #actions>
        <div
          class="inline-flex h-9 items-center rounded-md border border-gray-200 bg-gray-100 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.04]"
          role="tablist"
          aria-label="看板视图切换"
        >
          <button
            v-for="scheme in VIEW_SCHEMES"
            :key="scheme.key"
            type="button"
            role="tab"
            :aria-selected="viewScheme === scheme.key"
            class="h-full rounded px-2.5 font-semibold whitespace-nowrap transition-colors"
            :class="viewScheme === scheme.key
              ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white'
              : 'text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200'"
            @click="viewScheme = scheme.key"
          >
            {{ scheme.label }}
          </button>
        </div>

        <span class="hidden whitespace-nowrap text-right text-xs text-gray-500 2xl:inline dark:text-gray-400">同步 {{ formatTime(lastSyncedAt) }}</span>
        <button type="button" class="ui-button !min-h-0 h-9 w-[7.25rem] px-3 text-xs" @click="toggleStreamPause">
          <component :is="streamUserPaused ? PlayOutline : PauseOutline" class="h-4 w-4" />
          {{ streamUserPaused ? '恢复推送' : '暂停推送' }}
        </button>
        <button type="button" class="ui-button !min-h-0 h-9 px-3 text-xs" :disabled="loading" @click="refreshData()">
          <RefreshOutline class="h-4 w-4" :class="loading ? 'animate-spin' : ''" />手动同步
        </button>
      </template>
    </ConsolePageHeader>

    <main class="mx-auto flex w-full max-w-[1520px] flex-1 flex-col gap-4 px-4 py-4 sm:px-5 xl:min-h-0 xl:overflow-hidden">
      <!-- Recoverable error banner -->
      <div
        v-if="loadError"
        class="flex shrink-0 items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
        role="alert"
      >
        <span class="flex min-w-0 items-center gap-2">
          <WarningOutline class="h-4 w-4 shrink-0" />
          <span class="truncate">{{ loadError }}</span>
        </span>
        <div class="flex shrink-0 items-center gap-2">
          <button type="button" class="ui-button min-h-7 px-2.5 text-xs" @click="refreshData()">重试</button>
          <button type="button" class="ui-icon-button h-7 w-7" aria-label="关闭提示" @click="loadError = ''">
            <CloseOutline class="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      <!-- KPI Summary -->
      <section class="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4" aria-label="传输看板摘要">
        <StatCard
          title="传输请求"
          :value="metrics.request_count"
          icon="receipt_long"
          :subtitle="`待规划 ${metrics.pending_request_count} · 已规划 ${metrics.planned_request_count} · 完成 ${metrics.completed_request_count}`"
        />
        <StatCard
          title="活跃计划"
          :value="metrics.active_plan_count"
          icon="route"
          :subtitle="`运行 ${metrics.running_plan_count} · 暂停 ${metrics.paused_plan_count} · 失败 ${metrics.failed_plan_count} · 取消 ${metrics.cancelled_plan_count}`"
        />
        <StatCard
          title="传输成功率"
          :value="successRatePercent"
          unit="%"
          icon="verified"
          :subtitle="metrics.report_count ? `成功 ${metrics.success_report_count ?? 0} / 总回执 ${metrics.report_count}` : '等待节点回执统计'"
        />
        <StatCard
          title="累计已传输"
          :value="formatBytes(metrics.bytes_transferred)"
          icon="speed"
          :subtitle="metrics.avg_mbps === null || metrics.avg_mbps === undefined ? '平均吞吐待上报' : formatBandwidthMbps(metrics.avg_mbps)"
        />
      </section>

      <!-- Scheme A: height-capped 2-column workspace -->
      <div v-if="viewScheme === 'A'" class="grid flex-1 grid-cols-1 gap-4 xl:min-h-0 xl:grid-cols-[minmax(0,1fr)_400px] 2xl:grid-cols-[minmax(0,1fr)_440px]">
        <!-- Left: Task list with capped height + pagination -->
        <section class="ui-panel flex max-h-[540px] min-h-[340px] flex-col overflow-hidden xl:max-h-none xl:min-h-0" aria-labelledby="requests-title">
          <div class="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
            <div class="min-w-0">
              <div class="flex items-center gap-2">
                <h2 id="requests-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">传输任务</h2>
                <span v-if="lastEventSummary" class="hidden max-w-[14rem] truncate rounded bg-gray-100 px-2 py-0.5 text-[11px] text-gray-600 md:inline dark:bg-white/[0.06] dark:text-gray-300" :title="lastEventSummary">
                  最近推送：{{ lastEventSummary }}
                </span>
              </div>
              <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">
                匹配 {{ visibleRequests.length }} / 已拉取 {{ requests.length }} 条 · 方向键 ↑/↓ 可切换任务
              </p>
            </div>
            <div class="inline-flex flex-wrap rounded-md border border-gray-200 bg-gray-50 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.04]" role="tablist" aria-label="状态筛选">
              <button
                v-for="tab in STATUS_TABS"
                :key="tab.key"
                type="button"
                role="tab"
                :aria-selected="requestStatusFilter === tab.key"
                class="rounded px-2.5 py-1 font-semibold transition-colors"
                :class="requestStatusFilter === tab.key
                  ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white'
                  : 'text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200'"
                @click="requestStatusFilter = tab.key"
              >
                {{ tab.label }} <span class="opacity-70">{{ statusTabCounts[tab.key] }}</span>
              </button>
            </div>
          </div>

          <!-- Filter & fetch-limit toolbar: all controls locked to exact h-8 (32px) -->
          <div class="flex shrink-0 flex-wrap items-center gap-2 border-b border-gray-100 px-4 py-2.5 dark:border-white/[0.06]">
            <div class="relative">
              <SearchOutline class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
              <input
                v-model="requestSearch"
                class="ui-input !min-h-0 h-8 w-56 pl-8 pr-7 text-xs"
                placeholder="搜索文件名 / 请求 ID / 接收端"
                aria-label="搜索传输任务"
              />
              <button
                v-if="requestSearch"
                type="button"
                class="absolute right-1.5 top-1/2 flex h-5 w-5 -translate-y-1/2 items-center justify-center rounded text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-white/10 dark:hover:text-gray-200"
                aria-label="清空搜索"
                @click="requestSearch = ''"
              >
                <CloseOutline class="h-3.5 w-3.5" />
              </button>
            </div>

            <SelectMenu
              v-model="consumerFilter"
              :options="consumerSelectOptions"
              width-class="w-36"
              aria-label="按接收端筛选"
            />

            <SelectMenu
              v-model="limit"
              :options="LIMIT_OPTIONS"
              width-class="w-32"
              aria-label="后端拉取上限"
              @change="refreshData()"
            />

            <button v-if="hasActiveFilters" type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" @click="resetFilters">
              清空筛选
            </button>
          </div>

          <!-- Skeleton initial load -->
          <div v-if="loading && !initialLoaded" class="min-h-0 flex-1 divide-y divide-gray-100 overflow-hidden px-4 dark:divide-white/[0.06]" aria-busy="true">
            <div v-for="n in 6" :key="n" class="flex h-14 items-center gap-4">
              <div class="w-[31%] space-y-1.5">
                <div class="h-3.5 w-4/5 rounded bg-gray-200 dark:bg-white/10"></div>
                <div class="h-2.5 w-1/2 rounded bg-gray-100 dark:bg-white/[0.06]"></div>
              </div>
              <div class="h-3 w-[14%] rounded bg-gray-100 dark:bg-white/[0.06]"></div>
              <div class="h-5 w-14 rounded-full bg-gray-100 dark:bg-white/[0.06]"></div>
              <div class="h-1.5 flex-1 rounded-full bg-gray-100 dark:bg-white/[0.06]"></div>
              <div class="h-3 w-14 rounded bg-gray-100 dark:bg-white/[0.06]"></div>
            </div>
          </div>

          <!-- Empty: no requests at all vs filtered empty -->
          <div v-else-if="!visibleRequests.length" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center">
            <SwapHorizontalOutline class="h-7 w-7 text-gray-400" />
            <p class="mt-2 text-sm font-medium text-gray-700 dark:text-gray-200">
              {{ requests.length ? '当前筛选条件下暂无匹配任务' : '暂无传输任务' }}
            </p>
            <p class="mt-1 max-w-sm text-xs text-gray-500 dark:text-gray-400">
              {{ requests.length ? '可以调整状态标签、搜索关键词或接收端筛选条件。' : '后台产生新的分发或传输状态变化时，会通过 SSE 自动实时显现。' }}
            </p>
            <div class="mt-4 flex items-center gap-2">
              <button v-if="hasActiveFilters" type="button" class="ui-primary-button min-h-8 px-3 text-xs" @click="resetFilters">清空筛选</button>
              <button v-if="!requests.length" type="button" class="ui-primary-button min-h-8 px-3 text-xs" @click="router.push('/distributions')">前往动态分发</button>
              <button type="button" class="ui-button min-h-8 px-3 text-xs" :disabled="loading" @click="refreshData()">手动同步</button>
            </div>
          </div>

          <!-- Task table -->
          <div v-else class="min-h-0 flex-1 overflow-auto [scrollbar-gutter:stable]">
            <table class="w-full min-w-[680px] table-fixed text-left text-xs xl:min-w-0">
              <colgroup>
                <col class="w-[31%]" />
                <col class="w-[15%]" />
                <col class="w-[12%]" />
                <col class="w-[28%]" />
                <col class="w-[14%]" />
              </colgroup>
              <thead class="ui-table-head sticky top-0 z-10 bg-gray-50 dark:bg-[#192220]">
                <tr>
                  <th class="px-4 py-2.5">文件 / 请求</th>
                  <th class="px-3 py-2.5">接收端</th>
                  <th class="px-3 py-2.5">状态</th>
                  <th class="px-3 py-2.5">分块进度</th>
                  <th class="px-4 py-2.5 text-right">最近更新</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-gray-100 dark:divide-white/[0.06]">
                <tr
                  v-for="request in paginatedRequests"
                  :key="request.request_id"
                  tabindex="0"
                  :aria-selected="request.request_id === selectedRequestId"
                  class="h-14 cursor-pointer outline-none transition-colors focus-visible:bg-blue-50/70 dark:focus-visible:bg-white/[0.07]"
                  :class="[
                    request.request_id === selectedRequestId
                      ? 'bg-blue-50/60 dark:bg-white/[0.05]'
                      : 'hover:bg-gray-50 dark:hover:bg-white/[0.025]',
                    { 'transfer-row-flash': request.request_id === flashedRequestId },
                  ]"
                  @click="selectRequest(request)"
                  @keydown.enter.prevent="selectRequest(request)"
                  @keydown.space.prevent="selectRequest(request)"
                >
                  <td class="px-4">
                    <p class="truncate text-[13px] font-medium leading-5 text-gray-950 dark:text-gray-100" :title="requestTitle(request)">{{ requestTitle(request) }}</p>
                    <p class="mt-0.5 truncate text-[11.5px] leading-4 text-gray-500 dark:text-gray-400">{{ request.request_id }} · {{ requestSize(request) }}</p>
                  </td>
                  <td class="truncate px-3 text-gray-700 dark:text-gray-200" :title="request.consumer_id">{{ nodeLabel(request.consumer_id) }}</td>
                  <td class="px-3">
                    <span class="ui-status whitespace-nowrap" :class="statusClass(effectiveStatus(request))">{{ rowStatusLabel(request) }}</span>
                  </td>
                  <td class="px-3">
                    <div class="flex items-center gap-3">
                      <div class="min-w-0 flex-1"><TransferLedStrip :segments="rowSegments(request)" size="sm" /></div>
                      <span class="w-10 shrink-0 text-right font-semibold text-gray-700 dark:text-gray-200">{{ rowProgress(request) }}%</span>
                    </div>
                  </td>
                  <td class="whitespace-nowrap px-4 text-right text-gray-500 dark:text-gray-400">{{ lastUpdate(request) }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <!-- Pinned Pagination Bar -->
          <PaginationBar
            :total="visibleRequests.length"
            :page="page"
            :page-size="pageSize"
            :page-sizes="TASK_PAGE_SIZES"
            @update:page="page = $event"
            @update:page-size="handlePageSizeChange"
          />
        </section>

        <!-- Right: Height-capped detail panel with aligned h-14 header + h-12 action footer -->
        <aside class="ui-panel flex max-h-[600px] min-h-[340px] flex-col overflow-hidden xl:max-h-none xl:min-h-0" aria-labelledby="plan-detail-title">
          <div class="flex min-h-14 shrink-0 items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
            <div class="min-w-0">
              <h2 id="plan-detail-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">计划详情</h2>
              <p class="mt-0.5 truncate text-xs leading-4 text-gray-500 dark:text-gray-400">
                {{ selectedPlan ? selectedPlan.plan_id : '分块进度与应急控制' }}
              </p>
            </div>
            <span v-if="selectedRequest" class="ui-status shrink-0" :class="statusClass(effectiveStatus(selectedRequest))">{{ rowStatusLabel(selectedRequest) }}</span>
          </div>

          <!-- Detail skeleton during first load -->
          <div v-if="loading && !initialLoaded" class="flex-1 space-y-4 p-4" aria-busy="true">
            <div class="space-y-2">
              <div class="h-4 w-3/4 rounded bg-gray-200 dark:bg-white/10"></div>
              <div class="h-3 w-1/3 rounded bg-gray-100 dark:bg-white/[0.06]"></div>
            </div>
            <div class="h-2 w-full rounded-full bg-gray-100 dark:bg-white/[0.06]"></div>
            <div class="space-y-2.5 pt-2">
              <div v-for="n in 5" :key="n" class="h-3.5 w-full rounded bg-gray-100 dark:bg-white/[0.06]"></div>
            </div>
          </div>

          <!-- Empty detail -->
          <div v-else-if="!selectedRequest" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center text-xs text-gray-500 dark:text-gray-400">
            <p>暂无选中任务</p>
            <p class="mt-1">选择左侧任务即可查看节点分块进度与应急控制。</p>
          </div>

          <!-- Scrollable detail body -->
          <template v-else>
            <div class="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 [scrollbar-gutter:stable]">
              <div
                v-if="detailError"
                class="flex items-center justify-between gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
                role="alert"
              >
                <span class="min-w-0 truncate">{{ detailError }}</span>
                <div class="flex shrink-0 items-center gap-1.5">
                  <button type="button" class="underline" @click="refreshPlanDetail()">重试</button>
                  <button type="button" aria-label="关闭错误提示" @click="detailError = ''"><CloseOutline class="h-3.5 w-3.5" /></button>
                </div>
              </div>

              <div class="min-w-0">
                <p class="truncate text-sm font-semibold leading-5 text-gray-950 dark:text-white" :title="requestTitle(selectedRequest)">{{ requestTitle(selectedRequest) }}</p>
                <div class="mt-0.5 flex items-center gap-1.5 text-xs text-gray-500 dark:text-gray-400">
                  <span class="truncate">{{ selectedRequest.request_id }}</span>
                  <button
                    type="button"
                    class="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-white/10 dark:hover:text-gray-200"
                    title="复制请求 ID"
                    aria-label="复制请求 ID"
                    @click="copyText(selectedRequest.request_id, 'req')"
                  >
                    <component :is="copiedKey === 'req' ? CheckmarkCircleOutline : CopyOutline" class="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>

              <div>
                <div class="mb-2 flex items-center justify-between text-xs text-gray-500 dark:text-gray-400">
                  <span>{{ selectedPlan ? `${formatBytes(selectedPlan.progress_bytes)} / ${formatBytes(selectedPlan.requested_length)}` : requestSize(selectedRequest) }}</span>
                  <span class="font-semibold text-gray-800 dark:text-gray-100">{{ selectedProgress }}%</span>
                </div>
                <TransferLedStrip :segments="selectedSegments" size="lg" />
              </div>

              <dl class="grid grid-cols-[5.5rem_minmax(0,1fr)] gap-y-2 text-xs leading-5">
                <dt class="text-gray-500 dark:text-gray-400">接收端</dt><dd class="truncate text-gray-800 dark:text-gray-100">{{ nodeLabel(selectedRequest.consumer_id) }}</dd>
                <dt class="text-gray-500 dark:text-gray-400">调度资源池</dt><dd class="truncate text-gray-800 dark:text-gray-100">{{ resourcePoolLabel(requestResourcePoolId(selectedRequest)) }}</dd>
                <dt class="text-gray-500 dark:text-gray-400">字节范围</dt><dd class="text-gray-800 dark:text-gray-100">{{ requestRange(selectedRequest) }}</dd>
                <dt class="text-gray-500 dark:text-gray-400">优先级 / 并发</dt><dd class="text-gray-800 dark:text-gray-100">{{ selectedRequest.priority }} / {{ selectedRequest.max_parallelism || '自动' }}</dd>
                <template v-if="selectedPlan">
                  <dt class="text-gray-500 dark:text-gray-400">策略</dt><dd class="truncate text-gray-800 dark:text-gray-100">{{ selectedPlan.strategy }} · 分块 {{ formatBytes(selectedPlan.chunk_size) }}</dd>
                  <dt class="text-gray-500 dark:text-gray-400">领取 / 尝试</dt><dd class="truncate text-gray-800 dark:text-gray-100">{{ selectedPlan.claimed_by || '—' }} · {{ selectedPlan.attempt_count }}/{{ selectedPlan.max_attempts }}</dd>
                  <dt class="text-gray-500 dark:text-gray-400">最近更新</dt><dd class="text-gray-800 dark:text-gray-100">{{ formatDate(selectedPlan.updated_at) }}</dd>
                </template>
              </dl>

              <SelectMenu
                v-if="plans.length > 1"
                :model-value="selectedPlan?.plan_id || ''"
                :options="planSelectOptions"
                width-class="w-full"
                aria-label="选择执行计划"
                @update:model-value="loadPlan($event)"
              />

              <div v-if="detailLoading && !selectedPlan" class="py-6 text-center text-xs text-gray-500">正在加载计划详情…</div>
              <div v-else-if="!selectedPlan" class="rounded-md border border-dashed border-gray-200 px-3 py-4 text-center text-xs text-gray-500 dark:border-white/10">此请求尚未生成执行计划，等待调度器分配节点分块。</div>
              <template v-else>
                <!-- Capped per-node breakdown: flush right rail matching 30% & 5 节点 -->
                <section v-if="providerBreakdown.length" aria-labelledby="breakdown-title">
                  <div class="mb-1 flex items-center justify-between">
                    <h3 id="breakdown-title" class="text-xs font-semibold text-gray-500 dark:text-gray-400">节点分块明细</h3>
                    <span class="text-[11px] text-gray-400">{{ providerBreakdown.length }} 节点</span>
                  </div>
                  <ul class="divide-y divide-gray-100 text-xs dark:divide-white/[0.06]">
                    <li v-for="entry in providerBreakdown" :key="entry.provider" class="py-2">
                      <div class="flex items-center gap-2 leading-5">
                        <span class="h-2 w-2 shrink-0 rounded-full" :style="{ background: entry.color }"></span>
                        <span class="min-w-0 flex-1 truncate font-medium text-gray-800 dark:text-gray-100" :title="entry.provider">{{ nodeLabel(entry.provider) }}</span>
                        <span class="w-10 shrink-0 text-right font-semibold text-gray-800 dark:text-gray-100">{{ entry.percent }}%</span>
                        <span
                          class="w-12 shrink-0 whitespace-nowrap text-right"
                          :class="entry.state === 'bad' || entry.errors.length ? 'text-red-600 dark:text-red-400' : entry.state === 'done' ? 'text-emerald-600 dark:text-emerald-400' : 'text-gray-500 dark:text-gray-400'"
                        >{{ entry.stateLabel }}</span>
                      </div>
                      <p class="mt-0.5 pl-4 text-[11.5px] leading-4 text-gray-500 dark:text-gray-400">
                        {{ formatBytes(entry.completed) }} / {{ formatBytes(entry.length) }} · {{ entry.count }} 块<span v-if="entry.errors.length" class="text-red-500"> · {{ entry.errors[0] }}</span>
                      </p>
                    </li>
                  </ul>
                </section>

                <section v-if="planProviders.length" aria-labelledby="plan-providers-title">
                  <h3 id="plan-providers-title" class="mb-2 text-xs font-semibold text-gray-500 dark:text-gray-400">传输通道</h3>
                  <div class="flex flex-wrap gap-1.5">
                    <span v-for="provider in planProviders" :key="provider.provider_id" class="ui-status gap-1.5 border-gray-200 bg-gray-50 text-gray-700 dark:border-white/10 dark:bg-white/[0.04] dark:text-gray-200">
                      <span class="h-2 w-2 rounded-full" :style="{ background: nodeColor(provider.provider_id) }"></span>
                      <span>{{ nodeLabel(provider.provider_id) }}</span>
                      <ShieldCheckmarkOutline class="h-3.5 w-3.5 text-gray-400" />
                      <span class="text-[11px] font-medium text-gray-500 dark:text-gray-400">{{ providerTransportSecurity(provider) }}</span>
                    </span>
                  </div>
                  <p v-if="selectedPlan.reason" class="mt-2 text-xs leading-5 text-gray-500 dark:text-gray-400">{{ selectedPlan.reason }}</p>
                </section>

                <!-- Paginated & height-capped chunk list -->
                <details class="group rounded-md border border-gray-200 dark:border-white/10">
                  <summary class="flex cursor-pointer items-center justify-between px-3 py-2 text-xs font-semibold text-gray-600 dark:text-gray-300">
                    <span>全部持久化分块 <span class="text-gray-400">{{ chunks.length }}</span></span>
                    <span class="text-gray-400 group-open:rotate-180">▾</span>
                  </summary>
                  <div class="border-t border-gray-200 dark:border-white/10">
                    <div class="max-h-56 overflow-auto">
                      <table class="w-full table-fixed text-left text-xs">
                        <thead class="ui-table-head sticky top-0 bg-gray-50 dark:bg-[#192220]">
                          <tr>
                            <th class="w-11 px-3 py-2">#</th>
                            <th class="px-2 py-2">节点</th>
                            <th class="w-12 px-2 py-2 text-right">进度</th>
                            <th class="w-24 px-2 py-2">状态</th>
                            <th class="w-12 px-3 py-2 text-right">尝试</th>
                          </tr>
                        </thead>
                        <tbody class="divide-y divide-gray-100 dark:divide-white/[0.06]">
                          <tr v-for="chunk in paginatedChunks" :key="chunk.chunk_id">
                            <td class="px-3 py-1.5 text-gray-500 dark:text-gray-400">{{ chunk.ordinal }}</td>
                            <td class="max-w-0 px-2 py-1.5">
                              <span class="flex min-w-0 items-center gap-1.5">
                                <span class="h-1.5 w-1.5 shrink-0 rounded-full" :style="{ background: nodeColor(chunk.provider_id) }"></span>
                                <span class="truncate">{{ nodeLabel(chunk.provider_id) }}</span>
                                <span v-if="alternateProviderCount(chunk.alternate_provider_ids_json)" class="shrink-0 text-gray-400">+{{ alternateProviderCount(chunk.alternate_provider_ids_json) }}</span>
                              </span>
                            </td>
                            <td class="px-2 py-1.5 text-right">{{ chunkProgressPercent(chunk) }}%</td>
                            <td class="truncate px-2 py-1.5" :class="chunk.status === 'failed' ? 'text-red-600 dark:text-red-400' : ''" :title="chunk.error_message || chunk.error_code || undefined">
                              {{ chunkStatusLabel(chunk.status) }}<span v-if="chunk.error_code"> · {{ chunk.error_code }}</span>
                            </td>
                            <td class="px-3 py-1.5 text-right text-gray-500 dark:text-gray-400">{{ chunk.attempt_count }}/{{ chunk.max_attempts }}</td>
                          </tr>
                        </tbody>
                      </table>
                    </div>
                    <div v-if="chunkPageCount > 1" class="flex items-center justify-between border-t border-gray-100 px-3 py-1.5 text-[11px] text-gray-500 dark:border-white/[0.06] dark:text-gray-400">
                      <span>第 {{ chunkPage }} / {{ chunkPageCount }} 页</span>
                      <div class="flex items-center gap-1">
                        <button type="button" class="ui-button min-h-6 px-2 text-[11px]" :disabled="chunkPage <= 1" @click="chunkPage -= 1">上一页</button>
                        <button type="button" class="ui-button min-h-6 px-2 text-[11px]" :disabled="chunkPage >= chunkPageCount" @click="chunkPage += 1">下一页</button>
                      </div>
                    </div>
                  </div>
                </details>
              </template>
            </div>

            <!-- Pinned footer action bar: exact h-12 matching PaginationBar -->
            <footer class="flex h-12 shrink-0 items-center gap-2 border-t border-gray-200 px-4 dark:border-white/10">
              <template v-if="selectedPlan">
                <button v-if="['active', 'running'].includes(selectedPlan.status)" type="button" class="ui-button !min-h-0 h-8 px-3 text-xs" :disabled="Boolean(actionLoading)" @click="applyPlanAction('pause')">
                  <PauseOutline class="h-4 w-4" />{{ actionLoading === 'pause' ? '暂停中…' : '暂停' }}
                </button>
                <button v-if="selectedPlan.status === 'paused'" type="button" class="ui-primary-button !min-h-0 h-8 px-3 text-xs" :disabled="Boolean(actionLoading)" @click="applyPlanAction('resume')">
                  <PlayOutline class="h-4 w-4" />{{ actionLoading === 'resume' ? '恢复中…' : '恢复' }}
                </button>
                <button v-if="selectedPlan.status === 'failed'" type="button" class="ui-primary-button !min-h-0 h-8 px-3 text-xs" :disabled="Boolean(actionLoading)" @click="retryPlan">
                  <RefreshOutline class="h-4 w-4" :class="actionLoading === 'retry' ? 'animate-spin' : ''" />{{ actionLoading === 'retry' ? '重试中…' : '重试' }}
                </button>
                <button v-if="!['completed', 'cancelled'].includes(selectedPlan.status)" type="button" class="ui-button !min-h-0 h-8 px-3 text-xs text-red-600 dark:text-red-300" :disabled="Boolean(actionLoading)" @click="cancelTarget = selectedPlan">
                  <CloseOutline class="h-4 w-4" />{{ actionLoading === 'cancel' ? '取消中…' : '取消' }}
                </button>
                <span v-if="['completed', 'cancelled'].includes(selectedPlan.status)" class="text-xs text-gray-500 dark:text-gray-400">
                  {{ selectedPlan.status === 'completed' ? '计划已交付完成' : '计划已终止' }}
                </span>
              </template>
              <span v-else class="text-xs text-gray-500 dark:text-gray-400">等待生成执行计划</span>
              <button type="button" class="ui-icon-button ml-auto h-8 w-8" :disabled="detailLoading" title="刷新计划详情" aria-label="刷新计划详情" @click="refreshPlanDetail()">
                <RefreshOutline class="h-4 w-4" :class="detailLoading ? 'animate-spin' : ''" />
              </button>
            </footer>
          </template>
        </aside>
      </div>

      <!-- Scheme B: 5-column status swimlanes + pinned bottom detail bar -->
      <div v-else-if="viewScheme === 'B'" class="flex min-h-0 flex-1 flex-col gap-3 xl:overflow-hidden">
        <div class="grid min-h-0 flex-1 grid-cols-1 gap-2.5 md:grid-cols-3 xl:grid-cols-5">
          <section
            v-for="lane in SWIMLANE_DEFS"
            :key="lane.key"
            class="flex min-h-[220px] flex-col overflow-hidden rounded-lg border border-gray-200 bg-gray-100/75 dark:border-white/10 dark:bg-[#111716] xl:min-h-0"
          >
            <header class="flex h-10 shrink-0 items-center justify-between border-b border-gray-200 px-3 text-xs font-semibold text-gray-800 dark:border-white/10 dark:text-gray-100">
              <span>{{ lane.label }}</span>
              <span class="rounded-full bg-gray-200/80 px-2 py-0.5 text-[11px] font-semibold text-gray-700 dark:bg-white/10 dark:text-gray-200">
                {{ laneRequests(lane.key).length }}
              </span>
            </header>
            <div class="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto p-2 [scrollbar-gutter:stable]">
              <button
                v-for="req in laneRequests(lane.key)"
                :key="req.request_id"
                type="button"
                class="flex h-[104px] shrink-0 flex-col justify-between rounded-lg border bg-white p-2.5 text-left transition-colors dark:bg-[#151d1b]"
                :class="[
                  req.request_id === selectedRequestId
                    ? 'border-blue-500 ring-1 ring-blue-500/30 dark:border-blue-400'
                    : 'border-gray-200 hover:border-gray-300 dark:border-white/10 dark:hover:border-white/25',
                  { 'transfer-row-flash': req.request_id === flashedRequestId },
                ]"
                @click="selectRequest(req)"
              >
                <div class="min-w-0">
                  <p class="truncate text-xs font-semibold text-gray-950 dark:text-gray-100" :title="requestTitle(req)">{{ requestTitle(req) }}</p>
                  <p class="mt-0.5 truncate text-[11px] text-gray-500 dark:text-gray-400">{{ requestSize(req) }} → {{ nodeLabel(req.consumer_id) }}</p>
                </div>
                <div class="space-y-1.5">
                  <div class="flex items-center justify-between text-[11px] text-gray-500 dark:text-gray-400">
                    <span>{{ rowProviderCount(req) }} 条线路</span>
                    <span class="font-semibold text-gray-800 dark:text-gray-200">{{ rowProgress(req) }}%</span>
                  </div>
                  <TransferLedStrip :segments="rowSegments(req)" size="sm" />
                </div>
              </button>
              <div v-if="!laneRequests(lane.key).length" class="flex flex-1 items-center justify-center py-6 text-xs text-gray-400 dark:text-gray-500">
                暂无
              </div>
            </div>
          </section>
        </div>

        <section class="ui-panel flex shrink-0 flex-col overflow-hidden xl:h-[236px]">
          <header class="flex min-h-11 shrink-0 flex-wrap items-center justify-between gap-2 border-b border-gray-200 px-4 py-1.5 dark:border-white/10">
            <div class="flex min-w-0 items-center gap-2">
              <strong class="truncate text-xs font-semibold text-gray-950 dark:text-white">
                {{ selectedRequest ? requestTitle(selectedRequest) : '请选择任意泳道卡片查看详情' }}
              </strong>
              <span v-if="selectedRequest" class="ui-status shrink-0" :class="statusClass(effectiveStatus(selectedRequest))">{{ rowStatusLabel(selectedRequest) }}</span>
            </div>
            <div v-if="selectedPlan" class="flex items-center gap-1.5">
              <button v-if="['active', 'running'].includes(selectedPlan.status)" type="button" class="ui-button !min-h-0 h-7 px-2.5 text-xs" :disabled="Boolean(actionLoading)" @click="applyPlanAction('pause')">
                <PauseOutline class="h-3.5 w-3.5" />暂停
              </button>
              <button v-if="selectedPlan.status === 'paused'" type="button" class="ui-primary-button !min-h-0 h-7 px-2.5 text-xs" :disabled="Boolean(actionLoading)" @click="applyPlanAction('resume')">
                <PlayOutline class="h-3.5 w-3.5" />恢复
              </button>
              <button v-if="selectedPlan.status === 'failed'" type="button" class="ui-primary-button !min-h-0 h-7 px-2.5 text-xs" :disabled="Boolean(actionLoading)" @click="retryPlan">
                <RefreshOutline class="h-3.5 w-3.5" />重试
              </button>
              <button v-if="!['completed', 'cancelled'].includes(selectedPlan.status)" type="button" class="ui-button !min-h-0 h-7 px-2.5 text-xs text-red-600 dark:text-red-300" :disabled="Boolean(actionLoading)" @click="cancelTarget = selectedPlan">
                <CloseOutline class="h-3.5 w-3.5" />取消
              </button>
            </div>
          </header>
          <div v-if="selectedRequest" class="grid min-h-0 flex-1 grid-cols-1 gap-4 overflow-y-auto px-4 py-3 [scrollbar-gutter:stable] lg:grid-cols-[minmax(0,3fr)_minmax(0,1fr)]">
            <div class="min-w-0 space-y-2.5">
              <div class="flex items-center justify-between text-xs text-gray-500 dark:text-gray-400">
                <span>{{ selectedPlan ? `${formatBytes(selectedPlan.progress_bytes)} / ${formatBytes(selectedPlan.requested_length)}` : requestSize(selectedRequest) }}</span>
                <span class="font-semibold text-gray-800 dark:text-gray-100">{{ selectedProgress }}%</span>
              </div>
              <TransferLedStrip :segments="selectedSegments" size="lg" />
              <div v-if="providerBreakdown.length" class="overflow-x-auto">
                <table class="w-full text-left text-[11px]">
                  <thead class="text-gray-500 dark:text-gray-400">
                    <tr class="border-b border-gray-200 dark:border-white/10">
                      <th class="py-1 pr-2 font-semibold">节点</th>
                      <th class="px-2 py-1 font-semibold">字节区间</th>
                      <th class="px-2 py-1 text-right font-semibold">已收 / 总计</th>
                      <th class="px-2 py-1 text-right font-semibold">进度</th>
                      <th class="py-1 pl-2 text-right font-semibold">状态</th>
                    </tr>
                  </thead>
                  <tbody class="divide-y divide-gray-100 dark:divide-white/[0.06]">
                    <tr v-for="entry in providerBreakdown" :key="entry.provider">
                      <td class="py-1.5 pr-2 font-medium text-gray-800 dark:text-gray-100">
                        <span class="inline-flex items-center gap-1.5">
                          <span class="h-2.5 w-2.5 shrink-0 rounded-sm" :style="{ background: entry.color }"></span>
                          <span class="truncate">{{ nodeLabel(entry.provider) }}</span>
                        </span>
                      </td>
                      <td class="px-2 py-1.5 font-mono text-gray-500 dark:text-gray-400">{{ formatBytes(entry.start) }} – {{ formatBytes(entry.end) }}</td>
                      <td class="px-2 py-1.5 text-right font-mono text-gray-700 dark:text-gray-200">{{ formatBytes(entry.completed) }} / {{ formatBytes(entry.length) }}</td>
                      <td class="px-2 py-1.5 text-right font-mono font-semibold text-gray-900 dark:text-white">{{ entry.percent }}%</td>
                      <td class="py-1.5 pl-2 text-right" :class="entry.state === 'bad' ? 'text-red-600 dark:text-red-400' : entry.state === 'done' ? 'text-emerald-600 dark:text-emerald-400' : 'text-gray-500 dark:text-gray-400'">{{ entry.stateLabel }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <p v-else class="text-xs text-gray-500 dark:text-gray-400">尚未生成执行计划，等待调度器分配节点分块。</p>
            </div>
            <dl class="grid grid-cols-[4.5rem_minmax(0,1fr)] content-start gap-y-2 text-xs">
              <dt class="text-gray-500 dark:text-gray-400">接收端</dt><dd class="truncate font-mono text-gray-800 dark:text-gray-100">{{ nodeLabel(selectedRequest.consumer_id) }}</dd>
              <dt class="text-gray-500 dark:text-gray-400">调度池</dt><dd class="truncate text-gray-800 dark:text-gray-100">{{ resourcePoolLabel(requestResourcePoolId(selectedRequest)) }}</dd>
              <dt class="text-gray-500 dark:text-gray-400">请求 ID</dt><dd class="truncate font-mono text-gray-800 dark:text-gray-100">{{ selectedRequest.request_id }}</dd>
              <dt class="text-gray-500 dark:text-gray-400">最近更新</dt><dd class="font-mono text-gray-800 dark:text-gray-100">{{ lastUpdate(selectedRequest) }}</dd>
            </dl>
          </div>
          <div v-else class="flex flex-1 items-center justify-center p-6 text-xs text-gray-500 dark:text-gray-400">
            当前暂无任务，后台状态变更时将通过 SSE 自动推送显示。
          </div>
        </section>
      </div>

      <!-- Scheme C: 3-column route topology + live SSE event stream -->
      <div v-else class="grid min-h-0 flex-1 grid-cols-1 gap-3 xl:grid-cols-[280px_minmax(0,1fr)_260px]">
        <!-- Left: compact task selector -->
        <section class="ui-panel flex max-h-[360px] flex-col overflow-hidden xl:max-h-none xl:min-h-0">
          <header class="flex h-11 shrink-0 items-center justify-between border-b border-gray-200 px-3.5 text-xs font-semibold text-gray-950 dark:border-white/10 dark:text-white">
            <span>传输任务</span>
            <span class="rounded-full bg-gray-100 px-2 py-0.5 text-[11px] text-gray-600 dark:bg-white/10 dark:text-gray-300">{{ visibleRequests.length }}</span>
          </header>
          <div class="min-h-0 flex-1 divide-y divide-gray-100 overflow-y-auto [scrollbar-gutter:stable] dark:divide-white/[0.06]">
            <button
              v-for="req in visibleRequests"
              :key="req.request_id"
              type="button"
              class="flex h-[62px] w-full flex-col justify-center gap-1.5 px-3 text-left transition-colors"
              :class="[
                req.request_id === selectedRequestId
                  ? 'bg-blue-50/70 dark:bg-white/[0.06]'
                  : 'hover:bg-gray-50 dark:hover:bg-white/[0.03]',
                { 'transfer-row-flash': req.request_id === flashedRequestId },
              ]"
              @click="selectRequest(req)"
            >
              <div class="flex items-center justify-between gap-2">
                <span class="truncate text-xs font-semibold text-gray-900 dark:text-gray-100" :title="requestTitle(req)">{{ requestTitle(req) }}</span>
                <span class="ui-status shrink-0 !px-1.5 !py-0 !text-[10px]" :class="statusClass(effectiveStatus(req))">{{ rowStatusLabel(req) }}</span>
              </div>
              <div class="flex items-center gap-2">
                <div class="min-w-0 flex-1"><TransferLedStrip :segments="rowSegments(req)" size="sm" /></div>
                <span class="w-9 shrink-0 text-right font-mono text-[11px] font-semibold text-gray-600 dark:text-gray-300">{{ rowProgress(req) }}%</span>
              </div>
            </button>
            <div v-if="!visibleRequests.length" class="flex h-40 items-center justify-center px-4 text-center text-xs text-gray-400">
              暂无任务
            </div>
          </div>
        </section>

        <!-- Center: Provider -> SVG Bezier -> Consumer sink topology + large LED strip + breakdown -->
        <section class="ui-panel flex min-h-[380px] flex-col overflow-hidden xl:min-h-0">
          <header class="flex min-h-11 shrink-0 flex-wrap items-center justify-between gap-2 border-b border-gray-200 px-4 py-1.5 dark:border-white/10">
            <div class="min-w-0">
              <strong class="truncate text-xs font-semibold text-gray-950 dark:text-white">
                {{ selectedRequest ? requestTitle(selectedRequest) : '路由聚合拓扑' }}
              </strong>
              <span v-if="selectedRequest" class="ml-2 text-[11px] text-gray-500 dark:text-gray-400">
                {{ requestSize(selectedRequest) }} · {{ resourcePoolLabel(requestResourcePoolId(selectedRequest)) }}
              </span>
            </div>
            <div v-if="selectedPlan" class="flex items-center gap-1.5">
              <button v-if="['active', 'running'].includes(selectedPlan.status)" type="button" class="ui-button !min-h-0 h-7 px-2.5 text-xs" :disabled="Boolean(actionLoading)" @click="applyPlanAction('pause')">
                <PauseOutline class="h-3.5 w-3.5" />暂停
              </button>
              <button v-if="selectedPlan.status === 'paused'" type="button" class="ui-primary-button !min-h-0 h-7 px-2.5 text-xs" :disabled="Boolean(actionLoading)" @click="applyPlanAction('resume')">
                <PlayOutline class="h-3.5 w-3.5" />恢复
              </button>
              <button v-if="selectedPlan.status === 'failed'" type="button" class="ui-primary-button !min-h-0 h-7 px-2.5 text-xs" :disabled="Boolean(actionLoading)" @click="retryPlan">
                <RefreshOutline class="h-3.5 w-3.5" />重试
              </button>
              <button v-if="!['completed', 'cancelled'].includes(selectedPlan.status)" type="button" class="ui-button !min-h-0 h-7 px-2.5 text-xs text-red-600 dark:text-red-300" :disabled="Boolean(actionLoading)" @click="cancelTarget = selectedPlan">
                <CloseOutline class="h-3.5 w-3.5" />取消
              </button>
            </div>
          </header>

          <div v-if="selectedRequest" class="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 [scrollbar-gutter:stable]">
            <!-- Topology Diagram: Providers -> SVG Bezier Curves -> Consumer Sink -->
            <div class="grid grid-cols-1 items-center gap-3 rounded-lg border border-gray-200 bg-gray-50/70 p-4 dark:border-white/10 dark:bg-[#0f1614] md:grid-cols-[minmax(0,1fr)_72px_188px] md:gap-0">
              <div class="space-y-2">
                <div
                  v-for="prov in topologyProviders"
                  :key="prov.id"
                  class="flex h-11 items-center justify-between gap-2 rounded-lg border border-gray-200 bg-white px-3 dark:border-white/10 dark:bg-[#151d1b]"
                >
                  <div class="flex min-w-0 items-center gap-2.5">
                    <span class="h-5 w-1 shrink-0 rounded-full" :style="{ background: prov.color }"></span>
                    <span class="truncate text-xs font-semibold text-gray-900 dark:text-gray-100" :title="prov.id">{{ prov.label }}</span>
                  </div>
                  <div class="flex shrink-0 items-center gap-2 font-mono text-[11px] text-gray-500 dark:text-gray-400">
                    <span>权重 {{ prov.sharePct }}%</span>
                    <span class="font-semibold text-gray-900 dark:text-gray-100">{{ prov.percent }}%</span>
                  </div>
                </div>
                <div v-if="!topologyProviders.length" class="rounded-lg border border-dashed border-gray-300 px-3 py-5 text-center text-xs text-gray-500 dark:border-white/15 dark:text-gray-400">
                  等待调度器分配 Provider 线路
                </div>
              </div>

              <svg
                v-if="topologyProviders.length"
                class="mx-auto hidden md:block"
                width="72"
                :height="topologySvgHeight"
                :viewBox="`0 0 72 ${topologySvgHeight}`"
                aria-hidden="true"
              >
                <path
                  v-for="(prov, idx) in topologyProviders"
                  :key="`curve-${prov.id}`"
                  :d="`M 0 ${22 + idx * 52} C 36 ${22 + idx * 52}, 36 ${topologySvgHeight / 2}, 72 ${topologySvgHeight / 2}`"
                  :stroke="prov.color"
                  :stroke-opacity="prov.state === 'rx' ? '0.85' : '0.45'"
                  fill="none"
                  :stroke-width="prov.state === 'rx' ? '2' : '1.5'"
                />
              </svg>
              <div v-else class="hidden md:block"></div>

              <div class="flex h-[124px] flex-col items-center justify-center gap-1 rounded-xl border border-gray-300 bg-white px-3 text-center shadow-sm dark:border-white/20 dark:bg-[#151d1b]">
                <span class="text-[11px] text-gray-500 dark:text-gray-400">接收端</span>
                <strong class="max-w-full truncate font-mono text-xs font-bold text-gray-950 dark:text-white" :title="selectedRequest.consumer_id">
                  {{ nodeLabel(selectedRequest.consumer_id) }}
                </strong>
                <span class="font-mono text-2xl font-bold text-emerald-600 dark:text-emerald-400">{{ selectedProgress }}%</span>
                <span class="text-[11px] text-gray-500 dark:text-gray-400">
                  {{ topologyProviders.length ? `${topologyProviders.length} 路聚合` : '待规划' }}
                </span>
              </div>
            </div>

            <!-- Large LED strip + connection breakdown table -->
            <div class="space-y-2.5">
              <div class="flex items-center justify-between text-xs">
                <span class="font-semibold text-gray-600 dark:text-gray-300">分块进度（每段一个节点，发光 = 接收中）</span>
                <span class="font-mono text-gray-500 dark:text-gray-400">
                  {{ selectedPlan ? `${formatBytes(selectedPlan.progress_bytes)} / ${formatBytes(selectedPlan.requested_length)}` : requestSize(selectedRequest) }}
                </span>
              </div>
              <TransferLedStrip :segments="selectedSegments" size="lg" />

              <div v-if="providerBreakdown.length" class="overflow-x-auto pt-1">
                <table class="w-full text-left text-[11px]">
                  <thead class="text-gray-500 dark:text-gray-400">
                    <tr class="border-b border-gray-200 dark:border-white/10">
                      <th class="py-1.5 pr-2 font-semibold">节点</th>
                      <th class="px-2 py-1.5 font-semibold">区间</th>
                      <th class="px-2 py-1.5 text-right font-semibold">已收 / 分配</th>
                      <th class="px-2 py-1.5 text-right font-semibold">进度</th>
                      <th class="py-1.5 pl-2 text-right font-semibold">状态</th>
                    </tr>
                  </thead>
                  <tbody class="divide-y divide-gray-100 dark:divide-white/[0.06]">
                    <tr v-for="entry in providerBreakdown" :key="entry.provider">
                      <td class="py-1.5 pr-2 font-medium text-gray-800 dark:text-gray-100">
                        <span class="inline-flex items-center gap-1.5">
                          <span class="h-2.5 w-2.5 shrink-0 rounded-sm" :style="{ background: entry.color }"></span>
                          <span class="truncate">{{ nodeLabel(entry.provider) }}</span>
                        </span>
                      </td>
                      <td class="px-2 py-1.5 font-mono text-gray-500 dark:text-gray-400">{{ formatBytes(entry.start) }} – {{ formatBytes(entry.end) }}</td>
                      <td class="px-2 py-1.5 text-right font-mono text-gray-700 dark:text-gray-200">{{ formatBytes(entry.completed) }} / {{ formatBytes(entry.length) }}</td>
                      <td class="px-2 py-1.5 text-right font-mono font-semibold text-gray-900 dark:text-white">{{ entry.percent }}%</td>
                      <td class="py-1.5 pl-2 text-right" :class="entry.state === 'bad' ? 'text-red-600 dark:text-red-400' : entry.state === 'done' ? 'text-emerald-600 dark:text-emerald-400' : 'text-gray-500 dark:text-gray-400'">{{ entry.stateLabel }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          </div>
          <div v-else class="flex flex-1 items-center justify-center p-8 text-xs text-gray-500 dark:text-gray-400">
            请选择左侧任务查看多源路由拓扑。
          </div>
        </section>

        <!-- Right: live SSE event stream -->
        <section class="ui-panel flex max-h-[320px] flex-col overflow-hidden xl:max-h-none xl:min-h-0">
          <header class="flex h-11 shrink-0 items-center justify-between border-b border-gray-200 px-3.5 text-xs font-semibold text-gray-950 dark:border-white/10 dark:text-white">
            <span>状态事件流</span>
            <span class="inline-flex items-center gap-1.5 rounded-full border border-gray-200 px-2 py-0.5 text-[10px] font-medium text-gray-600 dark:border-white/15 dark:text-gray-300">
              <span class="h-1.5 w-1.5 rounded-full" :class="streamBadge.dot"></span>SSE
            </span>
          </header>
          <div class="min-h-0 flex-1 divide-y divide-gray-100 overflow-y-auto [scrollbar-gutter:stable] dark:divide-white/[0.06]">
            <div v-for="ev in sseEvents" :key="ev.id" class="flex h-[54px] flex-col justify-center gap-0.5 px-3.5">
              <div class="flex items-center justify-between gap-2 text-xs">
                <strong class="truncate font-semibold text-gray-800 dark:text-gray-100">{{ ev.label }}</strong>
                <span class="shrink-0 font-mono text-[11px] text-gray-400">{{ formatTime(ev.at) }}</span>
              </div>
              <span class="truncate font-mono text-[11px] text-gray-500 dark:text-gray-400">{{ ev.entityId || ev.kind }}</span>
            </div>
            <div v-if="!sseEvents.length" class="flex h-40 flex-col items-center justify-center px-4 text-center text-xs text-gray-400">
              <p>等待后台 SSE 状态推送</p>
              <p class="mt-1 text-[11px]">仅在任务状态变更时原地推送</p>
            </div>
          </div>
        </section>
      </div>
    </main>

    <!-- Floating toast: never shifts page layout -->
    <div
      v-if="toast"
      role="status"
      class="fixed bottom-5 right-5 z-[85] flex items-center gap-2 rounded-lg border px-3.5 py-2.5 text-xs font-medium shadow-lg"
      :class="toast.tone === 'error'
        ? 'border-red-200 bg-white text-red-700 dark:border-red-500/30 dark:bg-[#151d1b] dark:text-red-300'
        : toast.tone === 'info'
          ? 'border-blue-200 bg-white text-blue-700 dark:border-blue-500/30 dark:bg-[#151d1b] dark:text-blue-300'
          : 'border-emerald-200 bg-white text-emerald-700 dark:border-emerald-500/30 dark:bg-[#151d1b] dark:text-emerald-300'"
    >
      <component :is="toast.tone === 'error' ? WarningOutline : CheckmarkCircleOutline" class="h-4 w-4 shrink-0" />
      <span>{{ toast.message }}</span>
      <button type="button" class="ml-1 opacity-60 hover:opacity-100" aria-label="关闭通知" @click="toast = null">
        <CloseOutline class="h-3.5 w-3.5" />
      </button>
    </div>

    <ConfirmDialog
      v-if="cancelTarget"
      title="确认取消此传输计划？"
      :message="`取消后计划 ${cancelTarget.plan_id} 将停止分配新分块，已连接节点会终止续传。`"
      confirm-text="确认取消计划"
      type="danger"
      @cancel="cancelTarget = null"
      @confirm="applyPlanAction('cancel')"
    />
  </div>
</template>

<style scoped>
@keyframes transfer-row-flash {
  0% {
    background-color: rgba(59, 130, 246, 0.16);
  }
  100% {
    background-color: transparent;
  }
}

.transfer-row-flash {
  animation: transfer-row-flash 1.2s ease-out;
}

@media (prefers-reduced-motion: reduce) {
  .transfer-row-flash {
    animation: none;
  }
}
</style>
