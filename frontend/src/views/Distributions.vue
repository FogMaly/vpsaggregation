<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  AddOutline,
  CheckmarkCircleOutline,
  CloseOutline,
  RefreshOutline,
  SearchOutline,
  ShieldCheckmarkOutline,
  SwapHorizontalOutline,
  WarningOutline,
} from '@vicons/ionicons5'
import {
  listFileManifests,
  listNodes,
  listResourcePools,
  updateNode,
} from '@/api/nodes'
import {
  createDistribution,
  getDistributionProgress,
  getDistributionReadiness,
  listDistributions,
  previewDistribution,
} from '@/api/distributions'
import ConsolePageHeader from '@/components/ConsolePageHeader.vue'
import PaginationBar from '@/components/PaginationBar.vue'
import SelectMenu from '@/components/SelectMenu.vue'
import StatCard from '@/components/StatCard.vue'
import TransferLedStrip from '@/components/TransferLedStrip.vue'
import {
  formatApiError,
  formatBytes,
  formatDateTime,
  formatTimeOnly,
} from '@/utils/nodeDisplay'
import { nodeColor, setKnownNodes } from '@/utils/nodeColors'
import {
  NODE_TIERS,
  getNodeTierMeta,
  parseNodePolicyTags,
  serializeNodePolicyTags,
} from '@/utils/nodeBenchmark'

const router = useRouter()

const activeView = ref('scheduler') // scheduler | matrix
const loading = ref(true)
const initialLoaded = ref(false)
const refreshing = ref(false)
const pageError = ref('')
const toast = ref(null)
const lastSyncedAt = ref('')

// Real backend datasets
const rawNodes = ref([])
const readinessData = ref({ checked_at: null, nodes: [] })
const resourcePools = ref([])
const manifests = ref([])
const distributions = ref([])
const progressByTaskId = ref({})
const selectedTaskId = ref('')
const detailLoading = ref(false)
const detailError = ref('')
const savingTierNodeId = ref('')
const flashedTaskId = ref('')

// SSE real-time stream (shared transfer_event_bus: distribution_created / distribution_published / plan_*)
const streamState = ref('connecting') // connecting | live | reconnecting | sleeping | error
let eventSource = null
let reconnectTimer = null
let debounceRefreshTimer = null
let toastTimer = null
let flashTimer = null
let reconnectAttempts = 0
let disposed = false

// Queue filters & pagination
const queueSearch = ref('')
const queueStatusFilter = ref('all') // all | active | completed | failed
const queuePage = ref(1)
const queuePageSize = ref(8)
const QUEUE_PAGE_SIZES = [8, 12, 20]

// Matrix filters & pagination
const tierFilter = ref('all')
const readinessFilter = ref('all') // all | relay | receiver | blocked
const matrixSearch = ref('')
const matrixPage = ref(1)
const matrixPageSize = ref(10)
const MATRIX_PAGE_SIZES = [10, 20, 50]

// Real distribution creation + preflight modal
const showCreateModal = ref(false)
const createForm = ref({
  contentHash: '',
  sourceNodeId: '',
  consumerId: '',
  resourcePoolId: '',
})
const previewLoading = ref(false)
const createLoading = ref(false)
const previewResult = ref(null)
const createError = ref('')

const CHECK_LABELS = {
  node: '节点',
  credential: '凭证',
  heartbeat: '心跳',
  network: '私网',
  sender: '发送',
  receiver: '接收',
  publication: '发布',
  disk: '磁盘',
  file_access: '授权',
  inventory: '库存',
  scope: '范围',
  file: '文件',
  participants: '参与方',
  candidates: '候选',
}

const QUEUE_STATUS_TABS = [
  { key: 'all', label: '全部' },
  { key: 'active', label: '进行中' },
  { key: 'completed', label: '已完成' },
  { key: 'failed', label: '失败' },
]

const NODE_TIER_OPTIONS = NODE_TIERS.map((t) => ({
  value: t.level,
  label: `${t.code} ${t.name} (T${t.minTaskLevel}+)`,
}))

const READINESS_FILTER_OPTIONS = [
  { value: 'all', label: '全部就绪状态' },
  { value: 'relay', label: '中继就绪' },
  { value: 'receiver', label: '可作接收端' },
  { value: 'blocked', label: '待补齐能力' },
]

const streamBadge = computed(() => ({
  live: { label: '实时推送 · 已连接', classes: 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300', dot: 'bg-emerald-500', clickable: false },
  connecting: { label: '正在连接实时流', classes: 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300', dot: 'bg-blue-500', clickable: false },
  reconnecting: { label: '连接中断 · 重连中', classes: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300', dot: 'bg-amber-500', clickable: true },
  sleeping: { label: '后台休眠 · 已断开', classes: 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/10 dark:text-gray-300', dot: 'bg-gray-400', clickable: false },
  error: { label: '推送受限 · 点此重连', classes: 'border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300', dot: 'bg-rose-500', clickable: true },
}[streamState.value]))

function showToast(message, tone = 'success') {
  toast.value = { message, tone }
  if (toastTimer) window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => {
    toast.value = null
  }, 3200)
}

function triggerTaskFlash(taskId) {
  if (!taskId) return
  flashedTaskId.value = taskId
  if (flashTimer) window.clearTimeout(flashTimer)
  flashTimer = window.setTimeout(() => {
    if (flashedTaskId.value === taskId) flashedTaskId.value = ''
  }, 1200)
}

const nodeById = computed(() => new Map(rawNodes.value.map((n) => [n.node_id, n])))
const readinessById = computed(() => new Map((readinessData.value?.nodes || []).map((r) => [r.node_id, r])))
const manifestByHash = computed(() => new Map(manifests.value.map((m) => [m.content_hash, m])))

function nodeLabel(nodeId) {
  return nodeById.value.get(nodeId)?.name || nodeId || '—'
}

function taskFileName(task) {
  if (!task) return '—'
  return manifestByHash.value.get(task.content_hash)?.file_name || `${String(task.content_hash || '').slice(0, 20)}…`
}

function distStatusLabel(status) {
  return ({
    seeding: '源端灌入中继',
    publishing: '主发校验发布',
    delivering: '中继交付目标',
    completed: '已完成',
    failed: '失败',
  })[status] || status || '未知'
}

function distStatusClass(status) {
  if (['seeding', 'publishing', 'delivering'].includes(status)) {
    return 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300'
  }
  if (status === 'completed') {
    return 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300'
  }
  if (status === 'failed') {
    return 'border-red-200 bg-red-50 text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300'
  }
  return 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/[0.05] dark:text-gray-400'
}

function hopStatusLabel(status) {
  return ({
    pending: '等待调度',
    active: '待领取',
    running: '传输中',
    paused: '已暂停',
    completed: '已完成',
    failed: '失败',
    cancelled: '已取消',
  })[status] || status || '未知'
}

function checkStateClass(state) {
  if (state === 'passed') return 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300'
  if (state === 'blocked') return 'border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300'
  return 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/[0.05] dark:text-gray-400'
}

// Build real two-hop LED segments (Hop 1: source -> primary, Hop 2: primary -> consumer)
function hopsForTask(task) {
  if (!task) return []
  const cached = progressByTaskId.value[task.task_id]?.hops
  if (Array.isArray(cached) && cached.length === 2) return cached
  const seedDone = ['publishing', 'delivering', 'completed'].includes(task.status)
  const delivDone = task.status === 'completed'
  return [
    {
      stage: 'seeding',
      sender_id: task.source_node_id,
      receiver_id: task.primary_node_id,
      status: seedDone ? 'completed' : task.status === 'failed' ? 'failed' : task.status === 'seeding' ? 'running' : 'pending',
      progress_bytes: seedDone ? task.size_bytes : 0,
      total_bytes: task.size_bytes,
      completed_at: null,
    },
    {
      stage: 'delivering',
      sender_id: task.primary_node_id,
      receiver_id: task.consumer_id,
      status: delivDone ? 'completed' : task.status === 'failed' && seedDone ? 'failed' : task.status === 'delivering' ? 'running' : 'pending',
      progress_bytes: delivDone ? task.size_bytes : 0,
      total_bytes: task.size_bytes,
      completed_at: null,
    },
  ]
}

function hopLedState(hop, taskStatus) {
  if (hop.status === 'completed') return 'done'
  if (hop.status === 'failed' || hop.status === 'cancelled') return 'bad'
  if (hop.status === 'paused') return 'hold'
  if (['running', 'active'].includes(hop.status)) return 'rx'
  if (taskStatus === 'seeding' && hop.stage === 'seeding') return 'rx'
  if (taskStatus === 'delivering' && hop.stage === 'delivering') return 'rx'
  return 'idle'
}

function taskSegments(task) {
  if (!task) return []
  const hops = hopsForTask(task)
  return hops.map((hop, idx) => {
    const total = Math.max(1, Number(hop.total_bytes || task.size_bytes || 1))
    const doneBytes = Math.min(total, Number(hop.progress_bytes || 0))
    const pct = hop.status === 'completed' ? 100 : Math.min(100, (doneBytes / total) * 100)
    const state = hopLedState(hop, task.status)
    const stageTitle = idx === 0
      ? `阶段 1 · ${nodeLabel(hop.sender_id)} → ${nodeLabel(hop.receiver_id)}`
      : `阶段 2 · ${nodeLabel(hop.sender_id)} → ${nodeLabel(hop.receiver_id)}`
    return {
      key: `${task.task_id}-${hop.stage}`,
      color: nodeColor(hop.sender_id),
      share: 1,
      done: pct,
      state,
      title: stageTitle,
      rows: [
        ['阶段', idx === 0 ? '源端灌入主中继 (Seeding)' : '主中继交付目标 (Delivering)'],
        ['已传输', `${formatBytes(doneBytes)} / ${formatBytes(total)}`],
        ['状态', hopStatusLabel(hop.status)],
      ],
    }
  })
}

function taskOverallPercent(task) {
  if (!task) return 0
  if (task.status === 'completed') return 100
  const hops = hopsForTask(task)
  const total = hops.reduce((s, h) => s + Math.max(1, Number(h.total_bytes || task.size_bytes || 1)), 0)
  const done = hops.reduce((s, h) => s + (h.status === 'completed' ? Number(h.total_bytes || task.size_bytes || 0) : Number(h.progress_bytes || 0)), 0)
  return total ? Math.min(100, Math.round((done / total) * 100)) : 0
}

function parseSelectionJson(task) {
  if (!task?.selection_json) return { strategy: '—', eligible: [], rejected: [] }
  try {
    const parsed = JSON.parse(task.selection_json)
    return {
      strategy: parsed?.strategy || '—',
      eligible: Array.isArray(parsed?.eligible) ? parsed.eligible : [],
      rejected: Array.isArray(parsed?.rejected) ? parsed.rejected : [],
    }
  } catch {
    return { strategy: '—', eligible: [], rejected: [] }
  }
}

/* ---------------- Computed views & KPIs ---------------- */
const queueStatusCounts = computed(() => {
  const counts = { all: 0, active: 0, completed: 0, failed: 0 }
  for (const task of distributions.value) {
    counts.all += 1
    if (['seeding', 'publishing', 'delivering'].includes(task.status)) counts.active += 1
    else if (task.status === 'completed') counts.completed += 1
    else if (task.status === 'failed') counts.failed += 1
  }
  return counts
})

const filteredTasks = computed(() => {
  const q = queueSearch.value.trim().toLowerCase()
  return distributions.value.filter((task) => {
    if (queueStatusFilter.value === 'active' && !['seeding', 'publishing', 'delivering'].includes(task.status)) return false
    if (queueStatusFilter.value === 'completed' && task.status !== 'completed') return false
    if (queueStatusFilter.value === 'failed' && task.status !== 'failed') return false
    if (!q) return true
    return [
      task.task_id,
      task.content_hash,
      taskFileName(task),
      task.source_node_id,
      task.primary_node_id,
      task.consumer_id,
      nodeLabel(task.source_node_id),
      nodeLabel(task.primary_node_id),
      nodeLabel(task.consumer_id),
    ].some((v) => String(v || '').toLowerCase().includes(q))
  })
})

const queuePageCount = computed(() => Math.max(1, Math.ceil(filteredTasks.value.length / queuePageSize.value)))
const paginatedTasks = computed(() => {
  const safe = Math.min(queuePage.value, queuePageCount.value)
  const start = (safe - 1) * queuePageSize.value
  return filteredTasks.value.slice(start, start + queuePageSize.value)
})

const selectedTask = computed(() => distributions.value.find((t) => t.task_id === selectedTaskId.value) || null)
const selectedTaskHops = computed(() => hopsForTask(selectedTask.value))
const selectedTaskSegments = computed(() => taskSegments(selectedTask.value))
const selectedTaskPercent = computed(() => taskOverallPercent(selectedTask.value))
const selectedTaskSelection = computed(() => parseSelectionJson(selectedTask.value))

// Matrix rows combining real node records + real readiness diagnostics
const matrixRows = computed(() => rawNodes.value.map((node) => {
  const policy = parseNodePolicyTags(node.tags, node)
  const tierMeta = getNodeTierMeta(policy.tier)
  const ready = readinessById.value.get(node.node_id) || null
  const checks = ready?.checks || []
  const firstBlocker = checks.find((c) => c.state === 'blocked') || null
  return {
    node,
    policy,
    tierMeta,
    ready,
    checks,
    relayReady: Boolean(ready?.relay_base_ready),
    canReceive: Boolean(ready?.can_receive),
    firstBlocker,
  }
}))

const relayReadyCount = computed(() => matrixRows.value.filter((r) => r.relayReady).length)
const canReceiveCount = computed(() => matrixRows.value.filter((r) => r.canReceive).length)
const tierSummaryText = computed(() => {
  const c = [0, 0, 0, 0]
  for (const row of matrixRows.value) {
    const idx = Math.min(3, Math.max(0, (row.policy.tier || 1) - 1))
    c[idx] += 1
  }
  return `L1:${c[0]} · L2:${c[1]} · L3:${c[2]} · L4:${c[3]}`
})

const filteredMatrixRows = computed(() => {
  const q = matrixSearch.value.trim().toLowerCase()
  return matrixRows.value.filter((row) => {
    if (tierFilter.value !== 'all' && row.policy.tier !== Number(tierFilter.value)) return false
    if (readinessFilter.value === 'relay' && !row.relayReady) return false
    if (readinessFilter.value === 'receiver' && !row.canReceive) return false
    if (readinessFilter.value === 'blocked' && row.relayReady) return false
    if (!q) return true
    return [row.node.node_id, row.node.name, row.node.region, row.node.ip_address]
      .some((v) => String(v || '').toLowerCase().includes(q))
  })
})

const matrixPageCount = computed(() => Math.max(1, Math.ceil(filteredMatrixRows.value.length / matrixPageSize.value)))
const paginatedMatrixRows = computed(() => {
  const safe = Math.min(matrixPage.value, matrixPageCount.value)
  const start = (safe - 1) * matrixPageSize.value
  return filteredMatrixRows.value.slice(start, start + matrixPageSize.value)
})

const manifestSelectOptions = computed(() => [
  { value: '', label: manifests.value.length ? '选择已登记文件清单…' : '暂无已登记文件清单（可手动输入 sha256）' },
  ...manifests.value.map((m) => ({
    value: m.content_hash,
    label: `${m.file_name || m.content_hash.slice(0, 18)} (${formatBytes(m.size_bytes)})`,
  })),
])

const nodeSelectOptions = computed(() => [
  { value: '', label: '选择节点…' },
  ...rawNodes.value.map((n) => ({
    value: n.node_id,
    label: `${n.name || n.node_id} (${n.node_id})`,
  })),
])

const poolSelectOptions = computed(() => [
  { value: '', label: '不限资源池（全局候选）' },
  ...resourcePools.value.map((p) => ({
    value: p.pool_id,
    label: p.name || p.pool_id,
  })),
])

/* ---------------- Data loading & SSE ---------------- */
async function loadTaskProgress(taskId, { quiet = false } = {}) {
  if (!taskId) return
  if (!quiet) detailLoading.value = true
  detailError.value = ''
  try {
    const res = await getDistributionProgress(taskId)
    progressByTaskId.value = { ...progressByTaskId.value, [taskId]: res }
  } catch (err) {
    if (!quiet) detailError.value = formatApiError(err, '分发阶段进度加载失败')
  } finally {
    if (!quiet) detailLoading.value = false
  }
}

async function refreshAll({ quiet = false } = {}) {
  if (!quiet) {
    if (!initialLoaded.value) loading.value = true
    else refreshing.value = true
  }
  pageError.value = ''
  try {
    const [nodesRes, readyRes, distRes, manifestRes, poolRes] = await Promise.allSettled([
      listNodes({ limit: 1000 }),
      getDistributionReadiness(),
      listDistributions({ limit: 100 }),
      listFileManifests({ limit: 200 }),
      listResourcePools({ enabled: true, limit: 200 }),
    ])
    if (nodesRes.status === 'fulfilled' && Array.isArray(nodesRes.value)) {
      rawNodes.value = nodesRes.value
      setKnownNodes(nodesRes.value.map((n) => n.node_id))
    }
    if (readyRes.status === 'fulfilled' && readyRes.value) {
      readinessData.value = readyRes.value
    }
    if (distRes.status === 'fulfilled' && Array.isArray(distRes.value)) {
      distributions.value = distRes.value
    } else if (distRes.status === 'rejected') {
      pageError.value = formatApiError(distRes.reason, '动态分发任务列表加载失败')
    }
    if (manifestRes.status === 'fulfilled' && Array.isArray(manifestRes.value)) {
      manifests.value = manifestRes.value
    }
    if (poolRes.status === 'fulfilled' && Array.isArray(poolRes.value)) {
      resourcePools.value = poolRes.value
    }
    lastSyncedAt.value = new Date().toISOString()
    initialLoaded.value = true

    if (distributions.value.length) {
      if (!distributions.value.some((t) => t.task_id === selectedTaskId.value)) {
        selectedTaskId.value = distributions.value[0].task_id
      }
      await loadTaskProgress(selectedTaskId.value, { quiet: true })
    } else {
      selectedTaskId.value = ''
    }
  } finally {
    loading.value = false
    refreshing.value = false
  }
}

async function selectTask(task) {
  if (!task) return
  selectedTaskId.value = task.task_id
  await loadTaskProgress(task.task_id)
}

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
  if (disposed || document.hidden || reconnectTimer) return
  reconnectAttempts += 1
  const delayMs = Math.min(30000, 2000 * (2 ** Math.min(reconnectAttempts - 1, 4)))
  streamState.value = reconnectAttempts > 5 ? 'error' : 'reconnecting'
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = null
    connectStream()
  }, delayMs)
}

function triggerDebouncedSync(entityId = '') {
  if (entityId) triggerTaskFlash(entityId)
  if (debounceRefreshTimer) window.clearTimeout(debounceRefreshTimer)
  debounceRefreshTimer = window.setTimeout(() => {
    debounceRefreshTimer = null
    void refreshAll({ quiet: true })
  }, 400)
}

function connectStream() {
  if (disposed || document.hidden) return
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
      let entityId = ''
      try {
        entityId = JSON.parse(event.data || '{}')?.entity_id || ''
      } catch {
        entityId = ''
      }
      triggerDebouncedSync(entityId)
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
  reconnectAttempts = 0
  connectStream()
  void refreshAll({ quiet: true })
}

function handleVisibilityChange() {
  if (document.hidden) {
    closeStream()
    streamState.value = 'sleeping'
  } else {
    reconnectAttempts = 0
    connectStream()
    void refreshAll({ quiet: true })
  }
}

/* ---------------- Actions ---------------- */
async function updateNodeTier(row, nextTier) {
  const nodeId = row.node.node_id
  if (savingTierNodeId.value === nodeId) return
  savingTierNodeId.value = nodeId
  try {
    const nextTags = serializeNodePolicyTags(row.node.tags, {
      ...row.policy,
      tier: Number(nextTier),
    })
    const updated = await updateNode(nodeId, { tags: nextTags })
    rawNodes.value = rawNodes.value.map((n) => (n.node_id === nodeId ? { ...n, ...updated, tags: nextTags } : n))
    showToast(`已更新 ${nodeLabel(nodeId)} 节点分级为 L${nextTier}`)
  } catch (err) {
    showToast(formatApiError(err, '节点分级更新失败'), 'error')
  } finally {
    savingTierNodeId.value = ''
  }
}

function openCreateModal() {
  const defaultConsumer = rawNodes.value.find((n) => n.node_id === 'fs-cn-synology-sa6400')?.node_id
    || matrixRows.value.find((r) => r.canReceive)?.node.node_id
    || ''
  const defaultSource = matrixRows.value.find((r) => r.relayReady && r.node.node_id !== defaultConsumer)?.node.node_id
    || rawNodes.value.find((n) => n.node_id !== defaultConsumer)?.node_id
    || ''
  createForm.value = {
    contentHash: manifests.value[0]?.content_hash || '',
    sourceNodeId: defaultSource,
    consumerId: defaultConsumer,
    resourcePoolId: '',
  }
  previewResult.value = null
  createError.value = ''
  showCreateModal.value = true
}

function buildDistributionPayload() {
  const payload = {
    source_node_id: createForm.value.sourceNodeId.trim(),
    consumer_id: createForm.value.consumerId.trim(),
    content_hash: createForm.value.contentHash.trim(),
  }
  if (createForm.value.resourcePoolId) payload.resource_pool_id = createForm.value.resourcePoolId
  return payload
}

async function runPreflightPreview() {
  createError.value = ''
  const payload = buildDistributionPayload()
  if (!payload.content_hash || !payload.source_node_id || !payload.consumer_id) {
    createError.value = '请先填写文件 SHA-256 哈希、源节点与目标接收端。'
    return
  }
  previewLoading.value = true
  try {
    previewResult.value = await previewDistribution(payload)
  } catch (err) {
    const assessment = err?.response?.data?.detail?.assessment
    if (assessment) {
      previewResult.value = assessment
    } else {
      createError.value = formatApiError(err, '调度预检请求失败')
    }
  } finally {
    previewLoading.value = false
  }
}

function generateIdempotencyKey() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `dist-ui-${crypto.randomUUID()}`
  }
  return `dist-ui-${Date.now()}`
}

async function submitCreateDistribution() {
  createError.value = ''
  const payload = buildDistributionPayload()
  if (!payload.content_hash || !payload.source_node_id || !payload.consumer_id) {
    createError.value = '请先填写文件 SHA-256 哈希、源节点与目标接收端。'
    return
  }
  createLoading.value = true
  try {
    const created = await createDistribution({
      ...payload,
      idempotency_key: generateIdempotencyKey(),
    })
    showCreateModal.value = false
    showToast(`已创建分发任务 ${created.task_id}，主中继：${nodeLabel(created.primary_node_id)}`)
    await refreshAll({ quiet: true })
    selectedTaskId.value = created.task_id
    await loadTaskProgress(created.task_id, { quiet: true })
    triggerTaskFlash(created.task_id)
  } catch (err) {
    const assessment = err?.response?.data?.detail?.assessment
    if (assessment) {
      previewResult.value = assessment
      createError.value = '预检未通过，请查看下方阻塞项并补齐节点能力后重试。'
    } else {
      createError.value = formatApiError(err, '创建动态分发任务失败')
    }
  } finally {
    createLoading.value = false
  }
}

watch([queueStatusFilter, queueSearch], () => { queuePage.value = 1 })
watch([tierFilter, readinessFilter, matrixSearch], () => { matrixPage.value = 1 })

onMounted(async () => {
  document.addEventListener('visibilitychange', handleVisibilityChange)
  await refreshAll()
  connectStream()
})

onBeforeUnmount(() => {
  disposed = true
  document.removeEventListener('visibilitychange', handleVisibilityChange)
  if (debounceRefreshTimer) window.clearTimeout(debounceRefreshTimer)
  if (toastTimer) window.clearTimeout(toastTimer)
  if (flashTimer) window.clearTimeout(flashTimer)
  closeStream()
})
</script>

<template>
  <div class="flex min-h-full flex-col bg-[#f8fafc] tabular-nums dark:bg-[#0d1211] xl:h-full xl:overflow-hidden">
    <ConsolePageHeader
      title="动态分发"
      description="真实双跳受管分发控制面：按节点就绪门禁与资源池预检选择主中继，通过 SSE 实时同步分发进度。"
    >
      <template #badges>
        <button
          type="button"
          class="ui-status max-w-[13rem] justify-center gap-1.5"
          :class="[streamBadge.classes, streamBadge.clickable ? 'cursor-pointer hover:brightness-105' : 'cursor-default']"
          @click="reconnectStreamNow"
        >
          <span class="h-2 w-2 shrink-0 rounded-full" :class="streamBadge.dot"></span>
          <span class="truncate">{{ streamBadge.label }}</span>
        </button>
      </template>
      <template #actions>
        <span class="hidden whitespace-nowrap text-xs text-gray-500 2xl:inline dark:text-gray-400">同步 {{ formatTimeOnly(lastSyncedAt) }}</span>
        <div class="inline-flex h-9 items-center rounded-md border border-gray-200 bg-gray-100 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.04]" role="tablist" aria-label="视图切换">
          <button
            type="button"
            role="tab"
            :aria-selected="activeView === 'scheduler'"
            class="h-full rounded px-2.5 font-semibold whitespace-nowrap transition-colors"
            :class="activeView === 'scheduler' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white' : 'text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200'"
            @click="activeView = 'scheduler'"
          >
            分发调度台 <span class="opacity-70">{{ distributions.length }}</span>
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeView === 'matrix'"
            class="h-full rounded px-2.5 font-semibold whitespace-nowrap transition-colors"
            :class="activeView === 'matrix' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white' : 'text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200'"
            @click="activeView = 'matrix'"
          >
            节点就绪矩阵 <span class="opacity-70">{{ rawNodes.length }}</span>
          </button>
        </div>
        <button type="button" class="ui-primary-button !min-h-0 h-9 px-3 text-xs" @click="openCreateModal">
          <AddOutline class="h-4 w-4" />新建分发任务
        </button>
        <button type="button" class="ui-button !min-h-0 h-9 px-3 text-xs" :disabled="refreshing" @click="refreshAll()">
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
        <button type="button" class="ui-button !min-h-0 h-7 px-2.5 text-xs" @click="refreshAll()">重试</button>
      </div>

      <!-- Real KPI Summary -->
      <section class="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4" aria-label="动态分发概览">
        <StatCard
          title="分发任务"
          :value="distributions.length"
          unit="项"
          icon="route"
          :subtitle="`进行中 ${queueStatusCounts.active} · 完成 ${queueStatusCounts.completed} · 失败 ${queueStatusCounts.failed}`"
        />
        <StatCard
          title="中继就绪节点"
          :value="relayReadyCount"
          unit="台"
          icon="verified_user"
          :subtitle="`可接收 ${canReceiveCount} 台 / 总计 ${rawNodes.length} 台`"
        />
        <StatCard
          title="节点分级池分布"
          :value="rawNodes.length"
          unit="台"
          icon="dns"
          :subtitle="tierSummaryText"
        />
        <StatCard
          title="已登记文件清单"
          :value="manifests.length"
          unit="个"
          icon="inventory_2"
          :subtitle="readinessData.checked_at ? `最近检查 ${formatTimeOnly(readinessData.checked_at)}` : '等待控制面返回'"
        />
      </section>

      <!-- View 1: Real Distribution Scheduler -->
      <div v-if="activeView === 'scheduler'" class="grid flex-1 grid-cols-1 gap-4 xl:min-h-0 xl:grid-cols-[minmax(0,1fr)_520px] 2xl:grid-cols-[minmax(0,1fr)_560px]">
        <!-- Left: Real Persisted Distribution Queue -->
        <section class="ui-panel flex max-h-[540px] min-h-[340px] flex-col overflow-hidden xl:max-h-none xl:min-h-0" aria-labelledby="dist-queue-title">
          <div class="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
            <div class="min-w-0">
              <h2 id="dist-queue-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">受管分发队列</h2>
              <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">
                匹配 {{ filteredTasks.length }} / 共 {{ distributions.length }} 项持久化任务
              </p>
            </div>
            <div class="inline-flex rounded-md border border-gray-200 bg-gray-50 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.04]" role="tablist" aria-label="状态筛选">
              <button
                v-for="tab in QUEUE_STATUS_TABS"
                :key="tab.key"
                type="button"
                role="tab"
                :aria-selected="queueStatusFilter === tab.key"
                class="rounded px-2.5 py-1 font-semibold transition-colors"
                :class="queueStatusFilter === tab.key ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white' : 'text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200'"
                @click="queueStatusFilter = tab.key"
              >
                {{ tab.label }} <span class="opacity-70">{{ queueStatusCounts[tab.key] }}</span>
              </button>
            </div>
          </div>

          <div class="flex shrink-0 items-center gap-2 border-b border-gray-100 px-4 py-2.5 dark:border-white/[0.06]">
            <div class="relative flex-1">
              <SearchOutline class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
              <input
                v-model="queueSearch"
                class="ui-input !min-h-0 h-8 w-full pl-8 pr-7 text-xs"
                placeholder="搜索文件名 / 任务 ID / 节点名称 / SHA-256"
                aria-label="搜索分发任务"
              />
              <button
                v-if="queueSearch"
                type="button"
                class="absolute right-1.5 top-1/2 flex h-5 w-5 -translate-y-1/2 items-center justify-center rounded text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-white/10 dark:hover:text-gray-200"
                aria-label="清空搜索"
                @click="queueSearch = ''"
              >
                <CloseOutline class="h-3.5 w-3.5" />
              </button>
            </div>
          </div>

          <div v-if="loading && !initialLoaded" class="min-h-0 flex-1 divide-y divide-gray-100 p-4 dark:divide-white/[0.06]">
            <div v-for="n in 4" :key="n" class="space-y-2 py-3.5">
              <div class="h-3.5 w-2/3 rounded bg-gray-200 dark:bg-white/10"></div>
              <div class="h-2.5 w-1/2 rounded bg-gray-100 dark:bg-white/[0.06]"></div>
              <div class="h-1.5 w-full rounded-full bg-gray-100 dark:bg-white/[0.06]"></div>
            </div>
          </div>

          <div v-else-if="!filteredTasks.length" class="flex flex-1 flex-col items-center justify-center px-6 py-12 text-center">
            <SwapHorizontalOutline class="h-8 w-8 text-gray-400" />
            <p class="mt-2 text-sm font-medium text-gray-800 dark:text-gray-100">
              {{ distributions.length ? '当前筛选条件下暂无匹配任务' : '暂无受管分发任务' }}
            </p>
            <p class="mt-1 max-w-sm text-xs leading-5 text-gray-500 dark:text-gray-400">
              {{ distributions.length ? '可调整状态筛选或清空搜索关键词。' : '点击「新建分发任务」执行真实调度预检，或先在右侧与「节点就绪矩阵」核对收发能力。' }}
            </p>
            <div class="mt-4 flex items-center gap-2">
              <button type="button" class="ui-primary-button !min-h-0 h-8 px-3 text-xs" @click="openCreateModal">
                <AddOutline class="h-3.5 w-3.5" />新建分发任务
              </button>
              <button type="button" class="ui-button !min-h-0 h-8 px-3 text-xs" @click="activeView = 'matrix'">
                查看节点就绪矩阵
              </button>
            </div>
          </div>

          <div v-else class="min-h-0 flex-1 divide-y divide-gray-100 overflow-y-auto [scrollbar-gutter:stable] dark:divide-white/[0.06]">
            <button
              v-for="task in paginatedTasks"
              :key="task.task_id"
              type="button"
              class="flex w-full flex-col gap-2 px-4 py-3 text-left transition-colors"
              :class="[
                task.task_id === selectedTaskId ? 'bg-blue-50/60 dark:bg-white/[0.05]' : 'hover:bg-gray-50 dark:hover:bg-white/[0.025]',
                { 'dist-row-flash': task.task_id === flashedTaskId },
              ]"
              @click="selectTask(task)"
            >
              <div class="flex items-center justify-between gap-2">
                <p class="min-w-0 truncate text-[13px] font-semibold text-gray-950 dark:text-white" :title="taskFileName(task)">
                  {{ taskFileName(task) }}
                </p>
                <span class="ui-status shrink-0 whitespace-nowrap" :class="distStatusClass(task.status)">
                  {{ distStatusLabel(task.status) }}
                </span>
              </div>
              <div class="flex items-center justify-between gap-2 text-[11px] text-gray-500 dark:text-gray-400">
                <span class="truncate">
                  {{ formatBytes(task.size_bytes) }} · {{ nodeLabel(task.source_node_id) }} → {{ nodeLabel(task.primary_node_id) }} → {{ nodeLabel(task.consumer_id) }}
                </span>
                <span class="shrink-0 font-mono font-semibold text-gray-800 dark:text-gray-200">{{ taskOverallPercent(task) }}%</span>
              </div>
              <TransferLedStrip :segments="taskSegments(task)" size="sm" />
            </button>
          </div>

          <PaginationBar
            :total="filteredTasks.length"
            :page="queuePage"
            :page-size="queuePageSize"
            :page-sizes="QUEUE_PAGE_SIZES"
            @update:page="queuePage = $event"
            @update:page-size="queuePageSize = $event; queuePage = 1"
          />
        </section>

        <!-- Right: Selected Task Real 2-Hop Topology & LED Progress OR Production Readiness Overview -->
        <aside class="ui-panel flex max-h-[640px] min-h-[340px] flex-col overflow-hidden xl:max-h-none xl:min-h-0">
          <template v-if="selectedTask">
            <header class="flex min-h-14 shrink-0 items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
              <div class="min-w-0">
                <h2 class="truncate text-sm font-semibold leading-5 text-gray-950 dark:text-white" :title="taskFileName(selectedTask)">
                  {{ taskFileName(selectedTask) }}
                </h2>
                <p class="mt-0.5 truncate font-mono text-[11px] text-gray-500 dark:text-gray-400">
                  {{ selectedTask.task_id }} · {{ formatBytes(selectedTask.size_bytes) }}
                </p>
              </div>
              <span class="ui-status shrink-0" :class="distStatusClass(selectedTask.status)">
                {{ distStatusLabel(selectedTask.status) }}
              </span>
            </header>

            <div class="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 [scrollbar-gutter:stable]">
              <div
                v-if="detailError"
                class="flex items-center justify-between gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
              >
                <span class="truncate">{{ detailError }}</span>
                <button type="button" class="underline" @click="loadTaskProgress(selectedTask.task_id)">重试</button>
              </div>

              <!-- Multi-hop LED Strip + Real 3-Node SVG Bezier Topology -->
              <div class="space-y-3 rounded-lg border border-gray-200 bg-gray-50/70 p-3.5 dark:border-white/10 dark:bg-[#0f1614]">
                <div class="flex items-center justify-between text-xs">
                  <span class="font-semibold text-gray-700 dark:text-gray-200">双跳 LED 分段进度（悬停查看阶段详情）</span>
                  <span class="font-mono font-bold text-gray-900 dark:text-white">{{ selectedTaskPercent }}%</span>
                </div>
                <TransferLedStrip :segments="selectedTaskSegments" size="lg" />

                <!-- Source -> SVG Curve -> Primary Relay -> SVG Curve -> Consumer -->
                <div class="grid grid-cols-1 items-center gap-2 pt-1 md:grid-cols-[minmax(0,1fr)_36px_minmax(0,1fr)_36px_minmax(0,1fr)] md:gap-0">
                  <div class="rounded-lg border border-gray-200 bg-white px-2.5 py-2 dark:border-white/10 dark:bg-[#151d1b]">
                    <div class="flex items-center gap-1.5 text-[10px] text-gray-500 dark:text-gray-400">
                      <span class="h-3 w-1 rounded-full" :style="{ background: nodeColor(selectedTask.source_node_id) }"></span>
                      <span>源端</span>
                    </div>
                    <p class="mt-0.5 truncate text-xs font-semibold text-gray-950 dark:text-white" :title="selectedTask.source_node_id">
                      {{ nodeLabel(selectedTask.source_node_id) }}
                    </p>
                  </div>

                  <svg class="mx-auto hidden md:block" width="36" height="36" viewBox="0 0 36 36" aria-hidden="true">
                    <path
                      d="M 0 18 C 14 18, 22 18, 36 18"
                      :stroke="nodeColor(selectedTask.source_node_id)"
                      stroke-width="2"
                      :stroke-opacity="selectedTaskHops[0]?.status === 'completed' || selectedTask.status === 'seeding' ? '0.9' : '0.4'"
                      fill="none"
                    />
                  </svg>

                  <div class="rounded-lg border border-gray-200 bg-white px-2.5 py-2 dark:border-white/10 dark:bg-[#151d1b]">
                    <div class="flex items-center gap-1.5 text-[10px] text-gray-500 dark:text-gray-400">
                      <span class="h-3 w-1 rounded-full" :style="{ background: nodeColor(selectedTask.primary_node_id) }"></span>
                      <span>主中继</span>
                    </div>
                    <p class="mt-0.5 truncate text-xs font-semibold text-gray-950 dark:text-white" :title="selectedTask.primary_node_id">
                      {{ nodeLabel(selectedTask.primary_node_id) }}
                    </p>
                  </div>

                  <svg class="mx-auto hidden md:block" width="36" height="36" viewBox="0 0 36 36" aria-hidden="true">
                    <path
                      d="M 0 18 C 14 18, 22 18, 36 18"
                      :stroke="nodeColor(selectedTask.primary_node_id)"
                      stroke-width="2"
                      :stroke-opacity="selectedTaskHops[1]?.status === 'completed' || selectedTask.status === 'delivering' ? '0.9' : '0.4'"
                      fill="none"
                    />
                  </svg>

                  <div class="rounded-lg border border-gray-300 bg-white px-2.5 py-2 dark:border-white/20 dark:bg-[#151d1b]">
                    <div class="flex items-center justify-between text-[10px] text-gray-500 dark:text-gray-400">
                      <span>接收端</span>
                      <span class="font-mono font-bold text-emerald-600 dark:text-emerald-400">{{ selectedTaskPercent }}%</span>
                    </div>
                    <p class="mt-0.5 truncate text-xs font-semibold text-gray-950 dark:text-white" :title="selectedTask.consumer_id">
                      {{ nodeLabel(selectedTask.consumer_id) }}
                    </p>
                  </div>
                </div>
              </div>

              <!-- Real Two-Hop Progress Breakdown -->
              <section class="space-y-2">
                <h3 class="text-xs font-semibold text-gray-500 dark:text-gray-400">阶段执行明细</h3>
                <div class="divide-y divide-gray-100 rounded-lg border border-gray-200 dark:divide-white/[0.06] dark:border-white/10">
                  <div v-for="(hop, idx) in selectedTaskHops" :key="hop.stage" class="flex items-center justify-between gap-3 px-3 py-2.5 text-xs">
                    <div class="min-w-0">
                      <p class="font-semibold text-gray-900 dark:text-gray-100">
                        {{ idx === 0 ? '阶段 1 · 源端灌入主中继' : '阶段 2 · 主中继交付接收端' }}
                      </p>
                      <p class="mt-0.5 truncate text-[11px] text-gray-500 dark:text-gray-400">
                        {{ nodeLabel(hop.sender_id) }} → {{ nodeLabel(hop.receiver_id) }}
                      </p>
                    </div>
                    <div class="shrink-0 text-right">
                      <p class="font-mono font-semibold text-gray-900 dark:text-white">
                        {{ formatBytes(hop.progress_bytes) }} / {{ formatBytes(hop.total_bytes) }}
                      </p>
                      <p class="mt-0.5 text-[11px] text-gray-500 dark:text-gray-400">
                        {{ hopStatusLabel(hop.status) }}<span v-if="hop.completed_at"> · {{ formatTimeOnly(hop.completed_at) }}</span>
                      </p>
                    </div>
                  </div>
                </div>
              </section>

              <!-- Metadata -->
              <dl class="grid grid-cols-[5.5rem_minmax(0,1fr)] gap-y-1.5 text-xs">
                <dt class="text-gray-500 dark:text-gray-400">内容哈希</dt>
                <dd class="truncate font-mono text-gray-800 dark:text-gray-200" :title="selectedTask.content_hash">{{ selectedTask.content_hash }}</dd>
                <dt class="text-gray-500 dark:text-gray-400">调度策略</dt>
                <dd class="font-mono text-gray-800 dark:text-gray-200">{{ selectedTaskSelection.strategy }}</dd>
                <dt class="text-gray-500 dark:text-gray-400">创建时间</dt>
                <dd class="text-gray-800 dark:text-gray-200">{{ formatDateTime(selectedTask.created_at) }}</dd>
                <dt class="text-gray-500 dark:text-gray-400">过期时间</dt>
                <dd class="text-gray-800 dark:text-gray-200">{{ formatDateTime(selectedTask.expires_at) }}</dd>
                <template v-if="selectedTask.error_code">
                  <dt class="text-red-600 dark:text-red-400">错误码</dt>
                  <dd class="font-mono text-red-600 dark:text-red-400">{{ selectedTask.error_code }}</dd>
                </template>
              </dl>

              <!-- Real Candidate Selection Audit -->
              <section v-if="selectedTaskSelection.eligible.length || selectedTaskSelection.rejected.length" class="space-y-2">
                <h3 class="text-xs font-semibold text-gray-500 dark:text-gray-400">主中继候选审计</h3>
                <div v-if="selectedTaskSelection.eligible.length" class="flex flex-wrap gap-1.5">
                  <span
                    v-for="nid in selectedTaskSelection.eligible"
                    :key="`el-${nid}`"
                    class="ui-status border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300"
                  >
                    <span class="h-1.5 w-1.5 rounded-full" :style="{ background: nodeColor(nid) }"></span>
                    {{ nodeLabel(nid) }}
                  </span>
                </div>
                <div v-if="selectedTaskSelection.rejected.length" class="max-h-32 overflow-y-auto rounded-md border border-gray-200 p-2 text-[11px] text-gray-600 dark:border-white/10 dark:text-gray-400">
                  <div v-for="rej in selectedTaskSelection.rejected" :key="`rej-${rej.node_id}`" class="flex items-center justify-between gap-2 py-0.5">
                    <span class="truncate">{{ nodeLabel(rej.node_id) }}</span>
                    <span class="shrink-0 font-mono text-gray-500">{{ rej.reason }}</span>
                  </div>
                </div>
              </section>
            </div>

            <footer class="flex h-12 shrink-0 items-center justify-between border-t border-gray-200 px-4 dark:border-white/10">
              <button type="button" class="ui-button !min-h-0 h-8 px-3 text-xs" @click="router.push('/routes')">
                在任务与路由看板查看计划
              </button>
              <button type="button" class="ui-icon-button h-8 w-8" :disabled="detailLoading" title="刷新阶段进度" aria-label="刷新阶段进度" @click="loadTaskProgress(selectedTask.task_id)">
                <RefreshOutline class="h-4 w-4" :class="detailLoading ? 'animate-spin' : ''" />
              </button>
            </footer>
          </template>

          <!-- Real Production Readiness Panel when 0 tasks exist yet -->
          <template v-else>
            <header class="flex min-h-14 shrink-0 items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
              <div class="min-w-0">
                <h2 class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">节点分发就绪实时诊断</h2>
                <p class="mt-0.5 text-xs text-gray-500 dark:text-gray-400">
                  来自控制面真实门禁检查（中继就绪 {{ relayReadyCount }} / 可接收 {{ canReceiveCount }}）
                </p>
              </div>
              <ShieldCheckmarkOutline class="h-5 w-5 shrink-0 text-emerald-500" />
            </header>
            <div class="min-h-0 flex-1 divide-y divide-gray-100 overflow-y-auto p-3 [scrollbar-gutter:stable] dark:divide-white/[0.06]">
              <div v-for="row in matrixRows.slice(0, 12)" :key="row.node.node_id" class="space-y-1.5 py-2.5">
                <div class="flex items-center justify-between gap-2">
                  <button
                    type="button"
                    class="flex min-w-0 items-center gap-2 text-left hover:underline"
                    @click="router.push(`/nodes/${encodeURIComponent(row.node.node_id)}`)"
                  >
                    <span class="h-2.5 w-2.5 shrink-0 rounded-full" :style="{ background: nodeColor(row.node.node_id) }"></span>
                    <span class="truncate text-xs font-semibold text-gray-900 dark:text-gray-100">{{ row.node.name || row.node.node_id }}</span>
                  </button>
                  <span
                    class="ui-status shrink-0 !text-[10px]"
                    :class="row.relayReady
                      ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300'
                      : row.canReceive
                        ? 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300'
                        : 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300'"
                  >
                    {{ row.relayReady ? '中继就绪' : row.canReceive ? '可接收' : '待补齐' }}
                  </span>
                </div>
                <div class="flex flex-wrap gap-1">
                  <span
                    v-for="chk in row.checks"
                    :key="chk.key"
                    class="rounded border px-1.5 py-0.5 text-[10px] font-medium"
                    :class="checkStateClass(chk.state)"
                    :title="`${CHECK_LABELS[chk.key] || chk.key}：${chk.message}${chk.next_step ? '（' + chk.next_step + '）' : ''}`"
                  >
                    {{ CHECK_LABELS[chk.key] || chk.key }}
                  </span>
                </div>
                <p v-if="row.firstBlocker" class="truncate text-[11px] text-gray-500 dark:text-gray-400" :title="row.firstBlocker.next_step">
                  {{ row.firstBlocker.message }} · {{ row.firstBlocker.next_step }}
                </p>
              </div>
              <div v-if="!matrixRows.length" class="flex h-40 items-center justify-center text-xs text-gray-400">
                暂无已注册节点
              </div>
            </div>
            <footer class="flex h-12 shrink-0 items-center justify-between border-t border-gray-200 px-4 dark:border-white/10">
              <span class="text-xs text-gray-500 dark:text-gray-400">共 {{ rawNodes.length }} 台节点</span>
              <button type="button" class="ui-button !min-h-0 h-8 px-3 text-xs" @click="activeView = 'matrix'">
                查看全部节点矩阵
              </button>
            </footer>
          </template>
        </aside>
      </div>

      <!-- View 2: Real Node Readiness & L1-L4 Tier Matrix -->
      <section v-else class="ui-panel flex min-h-0 flex-1 flex-col overflow-hidden" aria-labelledby="matrix-title">
        <div class="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
          <div class="min-w-0">
            <h2 id="matrix-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">节点就绪与分级矩阵</h2>
            <p class="mt-0.5 text-xs text-gray-500 dark:text-gray-400">
              匹配 {{ filteredMatrixRows.length }} / 共 {{ matrixRows.length }} 台 · 点击节点名称可进入真实节点遥测详情页
            </p>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <div class="relative">
              <SearchOutline class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
              <input v-model="matrixSearch" class="ui-input !min-h-0 h-8 w-48 pl-8 pr-3 text-xs" placeholder="搜索节点 / 区域 / IP" />
            </div>
            <SelectMenu v-model="readinessFilter" :options="READINESS_FILTER_OPTIONS" width-class="w-36" aria-label="按就绪状态筛选" />
            <div class="inline-flex rounded-md border border-gray-200 bg-gray-50 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.04]">
              <button
                v-for="t in ['all', '1', '2', '3', '4']"
                :key="t"
                type="button"
                class="rounded px-2 py-1 font-semibold transition-colors"
                :class="tierFilter === t ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white' : 'text-gray-500 hover:text-gray-800 dark:text-gray-400'"
                @click="tierFilter = t"
              >
                {{ t === 'all' ? '全部' : `L${t}` }}
              </button>
            </div>
          </div>
        </div>

        <div class="min-h-0 flex-1 overflow-auto [scrollbar-gutter:stable]">
          <table class="w-full min-w-[920px] table-fixed text-left text-xs">
            <colgroup>
              <col class="w-[22%]" />
              <col class="w-[15%]" />
              <col class="w-[12%]" />
              <col class="w-[26%]" />
              <col class="w-[25%]" />
            </colgroup>
            <thead class="ui-table-head sticky top-0 z-10 bg-gray-50 dark:bg-[#192220]">
              <tr>
                <th class="px-4 py-2.5">节点</th>
                <th class="px-3 py-2.5">分级策略 (L1–L4)</th>
                <th class="px-3 py-2.5">就绪状态</th>
                <th class="px-3 py-2.5">门禁检查明细</th>
                <th class="px-4 py-2.5">首要阻塞诊断</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-gray-100 dark:divide-white/[0.06]">
              <tr v-for="row in paginatedMatrixRows" :key="row.node.node_id" class="h-14 hover:bg-gray-50 dark:hover:bg-white/[0.025]">
                <td class="px-4">
                  <button
                    type="button"
                    class="flex max-w-full items-center gap-2 text-left hover:underline"
                    @click="router.push(`/nodes/${encodeURIComponent(row.node.node_id)}`)"
                  >
                    <span class="h-2.5 w-2.5 shrink-0 rounded-full" :style="{ background: nodeColor(row.node.node_id) }"></span>
                    <div class="min-w-0">
                      <p class="truncate font-semibold text-gray-950 dark:text-white">{{ row.node.name || row.node.node_id }}</p>
                      <p class="truncate font-mono text-[11px] text-gray-500 dark:text-gray-400">{{ row.node.node_id }} · {{ row.node.region || '—' }}</p>
                    </div>
                  </button>
                </td>
                <td class="px-3">
                  <SelectMenu
                    :model-value="row.policy.tier"
                    :options="NODE_TIER_OPTIONS"
                    :disabled="savingTierNodeId === row.node.node_id"
                    width-class="w-full"
                    aria-label="调整节点分级"
                    @update:model-value="updateNodeTier(row, $event)"
                  />
                </td>
                <td class="px-3">
                  <span
                    class="ui-status whitespace-nowrap"
                    :class="row.relayReady
                      ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300'
                      : row.canReceive
                        ? 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300'
                        : 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300'"
                  >
                    {{ row.relayReady ? '中继就绪' : row.canReceive ? '仅可接收' : '未就绪' }}
                  </span>
                </td>
                <td class="px-3">
                  <div class="flex flex-wrap gap-1">
                    <span
                      v-for="chk in row.checks"
                      :key="chk.key"
                      class="rounded border px-1.5 py-0.5 text-[10px] font-medium"
                      :class="checkStateClass(chk.state)"
                      :title="`${CHECK_LABELS[chk.key] || chk.key}：${chk.message}${chk.next_step ? '（' + chk.next_step + '）' : ''}`"
                    >
                      {{ CHECK_LABELS[chk.key] || chk.key }}
                    </span>
                  </div>
                </td>
                <td class="px-4">
                  <template v-if="row.firstBlocker">
                    <p class="truncate text-gray-700 dark:text-gray-200" :title="`${row.firstBlocker.message} — ${row.firstBlocker.next_step}`">
                      {{ row.firstBlocker.message }}
                    </p>
                    <p v-if="row.firstBlocker.next_step" class="truncate text-[11px] text-gray-500 dark:text-gray-400">
                      {{ row.firstBlocker.next_step }}
                    </p>
                  </template>
                  <span v-else-if="row.checks.length" class="text-emerald-600 dark:text-emerald-400">全部门禁已通过</span>
                  <span v-else class="text-gray-400 dark:text-gray-500">等待就绪检查上报</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <PaginationBar
          :total="filteredMatrixRows.length"
          :page="matrixPage"
          :page-size="matrixPageSize"
          :page-sizes="MATRIX_PAGE_SIZES"
          @update:page="matrixPage = $event"
          @update:page-size="matrixPageSize = $event; matrixPage = 1"
        />
      </section>
    </main>

    <!-- Real Create & Preflight Distribution Modal -->
    <div
      v-if="showCreateModal"
      class="fixed inset-0 z-[90] flex items-center justify-center bg-black/55 p-4 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-labelledby="create-dist-title"
    >
      <div class="ui-panel flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden">
        <header class="flex h-12 shrink-0 items-center justify-between border-b border-gray-200 px-4 dark:border-white/10">
          <h2 id="create-dist-title" class="text-sm font-semibold text-gray-950 dark:text-white">新建动态分发任务（真实控制面预检）</h2>
          <button type="button" class="ui-icon-button h-8 w-8" aria-label="关闭弹窗" @click="showCreateModal = false">
            <CloseOutline class="h-4 w-4" />
          </button>
        </header>

        <div class="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 [scrollbar-gutter:stable]">
          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div class="sm:col-span-2">
              <label class="mb-1 block text-xs font-semibold text-gray-700 dark:text-gray-200">选择已登记文件清单</label>
              <SelectMenu v-model="createForm.contentHash" :options="manifestSelectOptions" width-class="w-full" />
              <input
                v-model="createForm.contentHash"
                class="ui-input mt-2 !min-h-0 h-8 w-full font-mono text-xs"
                placeholder="或输入 sha256:64位十六进制哈希"
              />
            </div>

            <div>
              <label class="mb-1 block text-xs font-semibold text-gray-700 dark:text-gray-200">源节点 (Source)</label>
              <SelectMenu v-model="createForm.sourceNodeId" :options="nodeSelectOptions" width-class="w-full" />
            </div>

            <div>
              <label class="mb-1 block text-xs font-semibold text-gray-700 dark:text-gray-200">目标接收端 (Consumer)</label>
              <SelectMenu v-model="createForm.consumerId" :options="nodeSelectOptions" width-class="w-full" />
            </div>

            <div class="sm:col-span-2">
              <label class="mb-1 block text-xs font-semibold text-gray-700 dark:text-gray-200">中继候选资源池（可选）</label>
              <SelectMenu v-model="createForm.resourcePoolId" :options="poolSelectOptions" width-class="w-full" />
            </div>
          </div>

          <div
            v-if="createError"
            class="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
          >
            {{ createError }}
          </div>

          <!-- Real Preflight Preview Result -->
          <div v-if="previewResult" class="space-y-3 rounded-lg border border-gray-200 bg-gray-50/70 p-3.5 text-xs dark:border-white/10 dark:bg-[#0f1614]">
            <div class="flex items-center justify-between gap-2">
              <span class="font-semibold" :class="previewResult.ready ? 'text-emerald-600 dark:text-emerald-400' : 'text-amber-700 dark:text-amber-300'">
                {{ previewResult.ready ? `预检通过 · 选定主中继：${nodeLabel(previewResult.selected_node_id)}` : '预检未就绪 · 请按以下诊断项处理' }}
              </span>
              <span v-if="previewResult.size_bytes" class="font-mono text-gray-500">{{ formatBytes(previewResult.size_bytes) }}</span>
            </div>

            <div v-if="previewResult.blockers?.length" class="space-y-1">
              <p class="font-semibold text-rose-600 dark:text-rose-400">阻塞项</p>
              <div v-for="b in previewResult.blockers" :key="b.key + b.code" class="rounded bg-rose-50 px-2.5 py-1.5 text-rose-700 dark:bg-rose-500/10 dark:text-rose-300">
                <strong>{{ b.message }}</strong> — {{ b.next_step }}
              </div>
            </div>

            <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <div v-for="role in ['source', 'destination']" :key="role" class="rounded border border-gray-200 bg-white p-2.5 dark:border-white/10 dark:bg-[#151d1b]">
                <p class="font-semibold text-gray-800 dark:text-gray-100">
                  {{ role === 'source' ? '源端检查' : '目标端检查' }} · {{ previewResult[role]?.name || previewResult[role]?.node_id }}
                </p>
                <ul class="mt-1.5 space-y-1 text-[11px]">
                  <li v-for="c in previewResult[role]?.checks || []" :key="c.key" class="flex items-start justify-between gap-2">
                    <span class="text-gray-500">{{ CHECK_LABELS[c.key] || c.key }}</span>
                    <span :class="c.state === 'passed' ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'">{{ c.message }}</span>
                  </li>
                </ul>
              </div>
            </div>
          </div>
        </div>

        <footer class="flex h-12 shrink-0 items-center justify-end gap-2 border-t border-gray-200 px-4 dark:border-white/10">
          <button type="button" class="ui-button !min-h-0 h-8 px-3 text-xs" @click="showCreateModal = false">取消</button>
          <button type="button" class="ui-button !min-h-0 h-8 px-3 text-xs" :disabled="previewLoading" @click="runPreflightPreview">
            {{ previewLoading ? '预检中…' : '执行调度预检' }}
          </button>
          <button type="button" class="ui-primary-button !min-h-0 h-8 px-3 text-xs" :disabled="createLoading" @click="submitCreateDistribution">
            {{ createLoading ? '提交中…' : '提交分发任务' }}
          </button>
        </footer>
      </div>
    </div>

    <!-- Floating toast -->
    <div
      v-if="toast"
      role="status"
      class="fixed bottom-5 right-5 z-[95] flex items-center gap-2 rounded-lg border px-3.5 py-2.5 text-xs font-medium shadow-lg"
      :class="toast.tone === 'error'
        ? 'border-red-200 bg-white text-red-700 dark:border-red-500/30 dark:bg-[#151d1b] dark:text-red-300'
        : 'border-emerald-200 bg-white text-emerald-700 dark:border-emerald-500/30 dark:bg-[#151d1b] dark:text-emerald-300'"
    >
      <component :is="toast.tone === 'error' ? WarningOutline : CheckmarkCircleOutline" class="h-4 w-4 shrink-0" />
      <span>{{ toast.message }}</span>
      <button type="button" class="ml-1 opacity-60 hover:opacity-100" aria-label="关闭通知" @click="toast = null">
        <CloseOutline class="h-3.5 w-3.5" />
      </button>
    </div>
  </div>
</template>

<style scoped>
@keyframes dist-row-flash {
  0% {
    background-color: rgba(59, 130, 246, 0.16);
  }
  100% {
    background-color: transparent;
  }
}

.dist-row-flash {
  animation: dist-row-flash 1.2s ease-out;
}

@media (prefers-reduced-motion: reduce) {
  .dist-row-flash {
    animation: none;
  }
}
</style>
