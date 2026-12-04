<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  CheckmarkCircleOutline,
  CloseOutline,
  RefreshOutline,
  WarningOutline,
} from '@vicons/ionicons5'
import {
  createResourcePool,
  deleteNodeCapability,
  deleteResourcePool,
  listNodeCapabilities,
  listNodes,
  listResourcePoolMembers,
  listResourcePools,
  removeResourcePoolMember,
  updateResourcePool,
  upsertNodeCapability,
  upsertResourcePoolMember,
} from '@/api/nodes'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import ConsolePageHeader from '@/components/ConsolePageHeader.vue'
import DataToolbar from '@/components/DataToolbar.vue'
import NodeAccessDialog from '@/components/NodeAccessDialog.vue'
import PaginationBar from '@/components/PaginationBar.vue'
import RowActionMenu from '@/components/RowActionMenu.vue'
import SelectMenu from '@/components/SelectMenu.vue'
import StatCard from '@/components/StatCard.vue'
import {
  formatApiError,
  formatBandwidthMbps,
  formatBytes,
  formatDateTime,
  formatPercent,
  formatTimeOnly,
  getNodeStatusMeta,
} from '@/utils/nodeDisplay'

const route = useRoute()
const router = useRouter()

const poolTypes = ['compute', 'storage', 'egress', 'relay', 'custom']
const poolTypeLabels = { compute: '算力', storage: '存储', egress: '出口', relay: '中继', custom: '自定义' }

const activeTab = ref(route.query.tab === 'capabilities' ? 'capabilities' : 'pools')
const pools = ref([])
const nodes = ref([])
const members = ref([])
const capabilities = ref([])
const poolMemberCounts = ref({})
const selectedPoolId = ref('')
const selectedNodeId = ref(typeof route.query.node === 'string' ? route.query.node : '')

const poolSearch = ref('')
const poolTypeFilter = ref('all')
const poolStateFilter = ref('all')
const poolViewMode = ref(localStorage.getItem('__vpsagg_pools_view') || 'table')
const poolPage = ref(1)
const poolPageSize = ref(8)

const capabilitySearch = ref('')
const capabilityTypeFilter = ref('all')
const capabilityStateFilter = ref('all')
const capabilityViewMode = ref(localStorage.getItem('__vpsagg_capabilities_view') || 'table')
const capabilityPage = ref(1)
const capabilityPageSize = ref(8)
const PAGE_SIZES = [8, 12, 20, 50]

const loading = ref(false)
const membersLoading = ref(false)
const capabilitiesLoading = ref(false)
const saving = ref(false)
const errorMessage = ref('')
const toast = ref(null)
const lastSyncedAt = ref('')
let toastTimer = null

const showPoolModal = ref(false)
const editingPool = ref(null)
const poolForm = ref(emptyPoolForm())
const showMemberModal = ref(false)
const editingMember = ref(null)
const memberForm = ref(emptyMemberForm())
const showCapabilityModal = ref(false)
const editingCapability = ref(null)
const capabilityForm = ref(emptyCapabilityForm())
const accessNode = ref(null)
const confirmation = ref(null)
const confirming = ref(false)

/* ---------------- SelectMenu Options ---------------- */
const TYPE_FILTER_OPTIONS = [
  { value: 'all', label: '全部类型' },
  ...poolTypes.map((type) => ({ value: type, label: poolTypeLabels[type] })),
]

const TYPE_FORM_OPTIONS = poolTypes.map((type) => ({
  value: type,
  label: poolTypeLabels[type],
}))

const STATE_FILTER_OPTIONS = [
  { value: 'all', label: '全部状态' },
  { value: 'enabled', label: '已启用' },
  { value: 'disabled', label: '已停用' },
]

const nodeSelectOptions = computed(() => nodes.value.map((node) => ({
  value: node.node_id,
  label: `${node.name || node.node_id} · ${node.region || '未设置区域'}`,
})))

const memberNodeOptions = computed(() => {
  if (editingMember.value) {
    return [{ value: editingMember.value.node_id, label: nodeLabel(editingMember.value.node_id) }]
  }
  return availableNodes.value.map((node) => ({
    value: node.node_id,
    label: `${node.name || node.node_id} · ${node.region || '未设置区域'}`,
  }))
})

const selectedPool = computed(() => pools.value.find((pool) => pool.pool_id === selectedPoolId.value) || null)
const selectedNode = computed(() => nodes.value.find((node) => node.node_id === selectedNodeId.value) || null)
const nodeById = computed(() => new Map(nodes.value.map((node) => [node.node_id, node])))
const enabledPoolCount = computed(() => pools.value.filter((pool) => pool.enabled).length)
const totalMemberCount = computed(() => Object.values(poolMemberCounts.value).reduce((sum, n) => sum + Number(n || 0), 0))
const totalCapabilityCount = computed(() => capabilities.value.length)
const enabledCapabilityCount = computed(() => capabilities.value.filter((item) => item.enabled).length)
const availableNodes = computed(() => nodes.value.filter((node) => !members.value.some((member) => member.node_id === node.node_id)))

const filteredPools = computed(() => {
  const query = poolSearch.value.trim().toLowerCase()
  return pools.value.filter((pool) => {
    if (poolTypeFilter.value !== 'all' && pool.pool_type !== poolTypeFilter.value) return false
    if (poolStateFilter.value === 'enabled' && !pool.enabled) return false
    if (poolStateFilter.value === 'disabled' && pool.enabled) return false
    if (!query) return true
    return [pool.name, pool.pool_id, pool.description, pool.pool_type].some((value) => String(value || '').toLowerCase().includes(query))
  })
})
const pagedPools = computed(() => filteredPools.value.slice((poolPage.value - 1) * poolPageSize.value, poolPage.value * poolPageSize.value))
const poolHasFilters = computed(() => Boolean(poolSearch.value || poolTypeFilter.value !== 'all' || poolStateFilter.value !== 'all'))

const filteredCapabilities = computed(() => {
  const query = capabilitySearch.value.trim().toLowerCase()
  return capabilities.value.filter((item) => {
    if (capabilityTypeFilter.value !== 'all' && item.capability_type !== capabilityTypeFilter.value) return false
    if (capabilityStateFilter.value === 'enabled' && !item.enabled) return false
    if (capabilityStateFilter.value === 'disabled' && item.enabled) return false
    if (!query) return true
    return [item.capability_key, item.capability_type, item.source, item.unit].some((value) => String(value || '').toLowerCase().includes(query))
  })
})
const pagedCapabilities = computed(() => filteredCapabilities.value.slice((capabilityPage.value - 1) * capabilityPageSize.value, capabilityPage.value * capabilityPageSize.value))
const capabilityHasFilters = computed(() => Boolean(capabilitySearch.value || capabilityTypeFilter.value !== 'all' || capabilityStateFilter.value !== 'all'))

watch([poolSearch, poolTypeFilter, poolStateFilter], () => { poolPage.value = 1 })
watch([capabilitySearch, capabilityTypeFilter, capabilityStateFilter], () => { capabilityPage.value = 1 })
watch(poolViewMode, (value) => localStorage.setItem('__vpsagg_pools_view', value))
watch(capabilityViewMode, (value) => localStorage.setItem('__vpsagg_capabilities_view', value))

function emptyPoolForm() {
  return { name: '', pool_type: 'compute', description: '', scheduling_weight: 100, enabled: true }
}

function emptyMemberForm() {
  return { node_id: '', priority: 0, allocation_ratio: 1, enabled: true, metadata: {} }
}

function emptyCapabilityForm() {
  return { capability_type: 'compute', capability_key: '', capacity_value: '', available_value: '', unit: '', enabled: true, source: 'manual', attributes_json: '{}' }
}

const apiError = formatApiError

function setSuccess(message) {
  toast.value = message
  if (toastTimer) window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => { toast.value = null }, 3000)
}

function nodeLabel(nodeId) {
  const node = nodeById.value.get(nodeId)
  return node ? `${node.name || node.node_id} · ${node.region || '未设置区域'}` : nodeId
}

function statusMeta(node) {
  return getNodeStatusMeta(node?.status, { hasHeartbeat: Boolean(node?.last_heartbeat_at) })
}

function poolTypeTone(type) {
  return ({
    compute: 'bg-violet-50 text-violet-700 dark:bg-violet-500/10 dark:text-violet-300',
    storage: 'bg-blue-50 text-blue-700 dark:bg-blue-500/10 dark:text-blue-300',
    egress: 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300',
    relay: 'bg-cyan-50 text-cyan-700 dark:bg-cyan-500/10 dark:text-cyan-300',
    custom: 'bg-gray-100 text-gray-700 dark:bg-white/[0.06] dark:text-gray-300',
  })[type]
}

function capabilityIcon(type) {
  return ({ compute: 'memory', storage: 'database', egress: 'speed', relay: 'hub', custom: 'difference' })[type] || 'difference'
}

function capabilityValue(item) {
  const capacity = formatCapabilityMetric(item.capacity_value, item.unit)
  const available = formatCapabilityMetric(item.available_value, item.unit)
  if (item.capacity_value != null && item.available_value != null) return `${available} 可用 / ${capacity}`
  if (item.capacity_value != null) return `${capacity} 容量`
  if (item.available_value != null) return `${available} 可用`
  return '未提供数值'
}

function formatCapabilityMetric(value, unit) {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  if (!Number.isFinite(number)) return '—'
  const normalizedUnit = String(unit || '').trim()
  const lower = normalizedUnit.toLowerCase()
  const byteFactor = { b: 1, byte: 1, bytes: 1, kib: 1024, mib: 1024 ** 2, gib: 1024 ** 3, tib: 1024 ** 4, pib: 1024 ** 5 }[lower]
  if (byteFactor) return formatBytes(number * byteFactor)
  const bandwidthFactor = { bps: 1 / 1_000_000, kbps: 1 / 1_000, mbps: 1, gbps: 1000, tbps: 1_000_000 }[lower]
  if (bandwidthFactor) return formatBandwidthMbps(number * bandwidthFactor, { maximumFractionDigits: 2 })
  if (['%', 'percent', 'percentage'].includes(lower)) return formatPercent(number)
  if (lower === 'ratio') return formatPercent(number, { ratio: true })
  const formatted = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format(number)
  return normalizedUnit ? `${formatted} ${normalizedUnit}` : formatted
}

function capabilityPercent(item) {
  const capacity = Number(item.capacity_value)
  const available = Number(item.available_value)
  if (!Number.isFinite(capacity) || capacity <= 0 || !Number.isFinite(available)) return null
  return Math.max(0, Math.min(100, Math.round((available / capacity) * 100)))
}

const formatDate = (value) => (value ? formatDateTime(value, '未知') : '未观察')

function applyRouteSelection() {
  if (route.query.tab === 'capabilities') activeTab.value = 'capabilities'
  if (typeof route.query.node === 'string' && nodes.value.some((node) => node.node_id === route.query.node)) selectedNodeId.value = route.query.node
}

async function loadOverview() {
  loading.value = true
  errorMessage.value = ''
  try {
    const [poolRows, nodeRows] = await Promise.all([listResourcePools({ limit: 1000 }), listNodes({ limit: 1000 })])
    pools.value = Array.isArray(poolRows) ? poolRows : []
    nodes.value = Array.isArray(nodeRows) ? nodeRows : []
    lastSyncedAt.value = new Date().toISOString()
    applyRouteSelection()
    if (!selectedPoolId.value || !pools.value.some((pool) => pool.pool_id === selectedPoolId.value)) selectedPoolId.value = pools.value[0]?.pool_id || ''
    if (!selectedNodeId.value || !nodes.value.some((node) => node.node_id === selectedNodeId.value)) selectedNodeId.value = nodes.value[0]?.node_id || ''
    await Promise.all([loadMemberCounts(), selectedNodeId.value ? loadCapabilities() : Promise.resolve()])
  } catch (error) {
    errorMessage.value = apiError(error, '资源池与节点数据加载失败')
  } finally {
    loading.value = false
  }
}

async function loadMemberCounts() {
  if (!selectedPoolId.value) members.value = []
  const entries = await Promise.all(pools.value.map(async (pool) => {
    try {
      const rows = await listResourcePoolMembers(pool.pool_id, { limit: 1000 })
      const safeRows = Array.isArray(rows) ? rows : []
      if (pool.pool_id === selectedPoolId.value) members.value = safeRows
      return [pool.pool_id, safeRows.length]
    } catch {
      if (pool.pool_id === selectedPoolId.value) members.value = []
      return [pool.pool_id, 0]
    }
  }))
  poolMemberCounts.value = Object.fromEntries(entries)
}

async function selectPool(poolId) {
  selectedPoolId.value = poolId
  await loadMembers()
}

async function loadMembers() {
  if (!selectedPoolId.value) { members.value = []; return }
  membersLoading.value = true
  try {
    members.value = await listResourcePoolMembers(selectedPoolId.value, { limit: 1000 })
    poolMemberCounts.value = { ...poolMemberCounts.value, [selectedPoolId.value]: members.value.length }
  } catch (error) {
    members.value = []
    errorMessage.value = apiError(error, '资源池成员加载失败')
  } finally {
    membersLoading.value = false
  }
}

async function selectNode(nextId) {
  if (nextId !== undefined) selectedNodeId.value = nextId
  capabilityPage.value = 1
  await router.replace({ query: { ...route.query, tab: 'capabilities', node: selectedNodeId.value || undefined } })
  await loadCapabilities()
}

function openNodeAccess() {
  if (selectedNode.value) accessNode.value = selectedNode.value
}

function handleAccessTokenUpdated({ nodeId, accessToken }) {
  nodes.value = nodes.value.map((node) => (node.node_id === nodeId ? { ...node, access_token: accessToken } : node))
  if (accessNode.value?.node_id === nodeId) accessNode.value = { ...accessNode.value, access_token: accessToken }
}

function handleAccessNodeUpdated(updated) {
  nodes.value = nodes.value.map((node) => (node.node_id === updated.node_id ? updated : node))
  if (accessNode.value?.node_id === updated.node_id) accessNode.value = updated
}

async function loadCapabilities() {
  if (!selectedNodeId.value) { capabilities.value = []; return }
  capabilitiesLoading.value = true
  errorMessage.value = ''
  try {
    const rows = await listNodeCapabilities(selectedNodeId.value, { limit: 1000 })
    capabilities.value = Array.isArray(rows) ? rows : []
  } catch (error) {
    capabilities.value = []
    errorMessage.value = apiError(error, '节点能力加载失败')
  } finally {
    capabilitiesLoading.value = false
  }
}

async function setTab(tab) {
  activeTab.value = tab
  await router.replace({ query: tab === 'capabilities' ? { ...route.query, tab, node: selectedNodeId.value || undefined } : {} })
}

function resetPoolFilters() {
  poolSearch.value = ''; poolTypeFilter.value = 'all'; poolStateFilter.value = 'all'
}

function resetCapabilityFilters() {
  capabilitySearch.value = ''; capabilityTypeFilter.value = 'all'; capabilityStateFilter.value = 'all'
}

function openCreatePool() {
  editingPool.value = null
  poolForm.value = emptyPoolForm()
  showPoolModal.value = true
}

function openEditPool(pool) {
  editingPool.value = pool
  poolForm.value = { name: pool.name, pool_type: pool.pool_type, description: pool.description || '', scheduling_weight: pool.scheduling_weight, enabled: pool.enabled }
  showPoolModal.value = true
}

async function savePool() {
  if (!poolForm.value.name.trim()) { errorMessage.value = '资源池名称不能为空'; return }
  saving.value = true
  try {
    const payload = { name: poolForm.value.name.trim(), pool_type: poolForm.value.pool_type, description: poolForm.value.description.trim() || null, scheduling_weight: Number(poolForm.value.scheduling_weight), enabled: Boolean(poolForm.value.enabled) }
    const saved = editingPool.value ? await updateResourcePool(editingPool.value.pool_id, payload) : await createResourcePool({ ...payload, metadata: {} })
    showPoolModal.value = false
    selectedPoolId.value = saved.pool_id
    setSuccess(editingPool.value ? '资源池已更新' : '资源池已创建')
    await loadOverview()
  } catch (error) {
    errorMessage.value = apiError(error, '资源池保存失败')
  } finally { saving.value = false }
}

async function togglePool(pool) {
  try {
    const updated = await updateResourcePool(pool.pool_id, { enabled: !pool.enabled })
    pools.value = pools.value.map((item) => (item.pool_id === pool.pool_id ? updated : item))
    setSuccess(pool.enabled ? '资源池已停用' : '资源池已启用')
  } catch (error) { errorMessage.value = apiError(error, '资源池状态更新失败') }
}

function requestPoolDelete(pool) {
  askConfirm('删除资源池', `确认删除“${pool.name}”？成员关系会一并移除，节点不会被删除。`, async () => {
    await deleteResourcePool(pool.pool_id)
    if (selectedPoolId.value === pool.pool_id) selectedPoolId.value = ''
    setSuccess('资源池已删除')
    await loadOverview()
  })
}

function openAddMember() {
  editingMember.value = null
  memberForm.value = { ...emptyMemberForm(), node_id: availableNodes.value[0]?.node_id || '' }
  showMemberModal.value = true
}

function openEditMember(member) {
  editingMember.value = member
  memberForm.value = { node_id: member.node_id, priority: member.priority, allocation_ratio: member.allocation_ratio, enabled: member.enabled, metadata: member.metadata || {} }
  showMemberModal.value = true
}

async function saveMember() {
  if (!selectedPool.value || !memberForm.value.node_id) return
  saving.value = true
  try {
    await upsertResourcePoolMember(selectedPool.value.pool_id, memberForm.value.node_id, { priority: Number(memberForm.value.priority), allocation_ratio: Number(memberForm.value.allocation_ratio), enabled: Boolean(memberForm.value.enabled), metadata: memberForm.value.metadata || {} })
    showMemberModal.value = false
    setSuccess(editingMember.value ? '成员策略已更新' : '节点已加入资源池')
    await loadMembers()
  } catch (error) { errorMessage.value = apiError(error, '成员保存失败') }
  finally { saving.value = false }
}

function requestMemberDelete(member) {
  askConfirm('移出资源池', `确认将“${nodeLabel(member.node_id)}”移出当前资源池？`, async () => {
    await removeResourcePoolMember(selectedPool.value.pool_id, member.node_id)
    setSuccess('节点已移出资源池')
    await loadMembers()
  })
}

function openCreateCapability() {
  editingCapability.value = null
  capabilityForm.value = emptyCapabilityForm()
  showCapabilityModal.value = true
}

function openEditCapability(item) {
  editingCapability.value = item
  capabilityForm.value = {
    capability_type: item.capability_type,
    capability_key: item.capability_key,
    capacity_value: item.capacity_value ?? '',
    available_value: item.available_value ?? '',
    unit: item.unit || '',
    enabled: item.enabled,
    source: item.source || 'manual',
    attributes_json: JSON.stringify(item.attributes || {}, null, 2),
  }
  showCapabilityModal.value = true
}

function capabilityPayload(item, enabled = item.enabled) {
  return { capacity_value: item.capacity_value, available_value: item.available_value, unit: item.unit, enabled, source: item.source, attributes: item.attributes || {}, observed_at: item.observed_at }
}

async function toggleCapability(item) {
  try {
    await upsertNodeCapability(item.node_id, item.capability_type, item.capability_key, capabilityPayload(item, !item.enabled))
    setSuccess(item.enabled ? '能力已停用' : '能力已启用')
    await loadCapabilities()
  } catch (error) { errorMessage.value = apiError(error, '能力状态更新失败') }
}

async function saveCapability() {
  if (!selectedNodeId.value || !capabilityForm.value.capability_key.trim()) return
  let attributes
  try { attributes = JSON.parse(capabilityForm.value.attributes_json || '{}') }
  catch { errorMessage.value = '扩展属性必须是有效 JSON'; return }
  const numberOrNull = (value) => (value === '' || value === null ? null : Number(value))
  saving.value = true
  try {
    await upsertNodeCapability(selectedNodeId.value, capabilityForm.value.capability_type, capabilityForm.value.capability_key.trim(), {
      capacity_value: numberOrNull(capabilityForm.value.capacity_value),
      available_value: numberOrNull(capabilityForm.value.available_value),
      unit: capabilityForm.value.unit.trim() || null,
      enabled: Boolean(capabilityForm.value.enabled),
      source: capabilityForm.value.source.trim() || 'manual',
      attributes,
      observed_at: new Date().toISOString(),
    })
    showCapabilityModal.value = false
    setSuccess(editingCapability.value ? '能力已更新' : '能力已创建')
    await loadCapabilities()
  } catch (error) { errorMessage.value = apiError(error, '能力保存失败') }
  finally { saving.value = false }
}

function requestCapabilityDelete(item) {
  askConfirm('删除节点能力', `确认删除“${poolTypeLabels[item.capability_type]} / ${item.capability_key}”？`, async () => {
    await deleteNodeCapability(item.node_id, item.capability_type, item.capability_key)
    setSuccess('能力已删除')
    await loadCapabilities()
  })
}

function askConfirm(title, message, action) {
  confirmation.value = { title, message, action }
}

async function runConfirm() {
  if (!confirmation.value?.action) return
  confirming.value = true
  try { await confirmation.value.action(); confirmation.value = null }
  catch (error) { errorMessage.value = apiError(error, '操作失败') }
  finally { confirming.value = false }
}

function handleKeydown(event) {
  if (event.defaultPrevented || saving.value || confirmation.value) return
  if (event.key === 'Escape') {
    if (showCapabilityModal.value) showCapabilityModal.value = false
    else if (showMemberModal.value) showMemberModal.value = false
    else if (showPoolModal.value) showPoolModal.value = false
  }
}

onMounted(() => {
  window.addEventListener('keydown', handleKeydown)
  loadOverview()
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  if (toastTimer) window.clearTimeout(toastTimer)
})
</script>

<template>
  <div class="flex min-h-full flex-col bg-[#f8fafc] tabular-nums dark:bg-[#0d1211] xl:h-full xl:overflow-hidden">
    <ConsolePageHeader
      title="资源能力"
      description="定义节点可提供的算力、存储、出口与中继能力，以及各调度池的节点配额权重。"
    >
      <template #badges>
        <span class="ui-status border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-300">
          启用 {{ enabledPoolCount }} / {{ pools.length }} 池
        </span>
      </template>

      <template #actions>
        <span v-if="lastSyncedAt" class="hidden whitespace-nowrap text-right text-xs text-gray-500 xl:inline dark:text-gray-400">
          同步 {{ formatTimeOnly(lastSyncedAt) }}
        </span>

        <div
          class="inline-flex h-9 items-center rounded-lg border border-gray-200 bg-gray-100/80 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.05]"
          role="tablist"
          aria-label="资源能力视图切换"
        >
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'pools'"
            class="inline-flex h-8 items-center gap-1.5 rounded-md px-3 font-semibold transition-colors"
            :class="activeTab === 'pools'
              ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]'
              : 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-200'"
            @click="setTab('pools')"
          >
            <span>资源池</span>
            <span class="opacity-75">{{ pools.length }}</span>
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'capabilities'"
            class="inline-flex h-8 items-center gap-1.5 rounded-md px-3 font-semibold transition-colors"
            :class="activeTab === 'capabilities'
              ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]'
              : 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-200'"
            @click="setTab('capabilities')"
          >
            <span>节点能力</span>
            <span class="opacity-75">{{ totalCapabilityCount }}</span>
          </button>
        </div>

        <button
          v-if="activeTab === 'pools'"
          type="button"
          class="ui-primary-button !min-h-0 h-9 px-3 text-xs"
          @click="openCreatePool"
        >
          <UiIcon name="add" class="h-4 w-4" />新建资源池
        </button>
        <template v-else>
          <button
            type="button"
            class="ui-button !min-h-0 h-9 px-3 text-xs"
            :disabled="!selectedNodeId"
            @click="openNodeAccess"
          >
            <UiIcon name="terminal" class="h-4 w-4" />节点接入
          </button>
          <button
            type="button"
            class="ui-primary-button !min-h-0 h-9 px-3 text-xs"
            :disabled="!selectedNodeId"
            @click="openCreateCapability"
          >
            <UiIcon name="add" class="h-4 w-4" />新增能力
          </button>
        </template>

        <button
          type="button"
          class="ui-button !min-h-0 h-9 px-3 text-xs"
          :disabled="loading || capabilitiesLoading"
          @click="activeTab === 'pools' ? loadOverview() : loadCapabilities()"
        >
          <RefreshOutline class="h-4 w-4" :class="loading || capabilitiesLoading ? 'animate-spin' : ''" />手动同步
        </button>
      </template>
    </ConsolePageHeader>

    <main class="mx-auto flex w-full max-w-[1520px] flex-1 flex-col gap-4 px-4 py-4 sm:px-5 xl:min-h-0 xl:overflow-hidden">
      <div
        v-if="errorMessage"
        class="flex shrink-0 items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
        role="alert"
      >
        <span class="flex min-w-0 items-center gap-2">
          <WarningOutline class="h-4 w-4 shrink-0" />
          <span class="truncate">{{ errorMessage }}</span>
        </span>
        <button type="button" class="ui-icon-button h-7 w-7" aria-label="关闭错误" @click="errorMessage = ''">
          <CloseOutline class="h-3.5 w-3.5" />
        </button>
      </div>

      <!-- Unified 4-StatCard KPI Row -->
      <section class="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4" aria-label="资源能力摘要">
        <StatCard
          title="调度资源池"
          :value="pools.length"
          icon="archive"
          :subtitle="`启用 ${enabledPoolCount} · 停用 ${pools.length - enabledPoolCount}`"
        />
        <StatCard
          title="池内成员绑定"
          :value="totalMemberCount"
          icon="hub"
          :subtitle="`候选设备池共 ${nodes.length} 台节点`"
        />
        <StatCard
          title="当前节点能力"
          :value="totalCapabilityCount"
          icon="memory"
          :subtitle="selectedNode ? `${selectedNode.name} · 启用 ${enabledCapabilityCount}` : '选择节点查看申报能力'"
        />
        <StatCard
          title="调度策略准则"
          value="能力门控"
          icon="verified"
          subtitle="启用且有余量时参与智能选路"
        />
      </section>

      <!-- ==================== TAB 1: RESOURCE POOLS (SCHEME A) ==================== -->
      <div
        v-if="activeTab === 'pools'"
        class="grid flex-1 grid-cols-1 gap-4 xl:min-h-0 xl:grid-cols-[minmax(0,1fr)_400px] 2xl:grid-cols-[minmax(0,1fr)_440px]"
      >
        <section class="ui-panel flex max-h-[540px] min-h-[340px] flex-col overflow-hidden xl:max-h-none xl:min-h-0" aria-labelledby="pools-panel-title">
          <div class="flex min-h-14 shrink-0 items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
            <div>
              <h2 id="pools-panel-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">资源池清单</h2>
              <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">
                匹配 {{ filteredPools.length }} / 共 {{ pools.length }} 个资源池 · 点击查看成员配额
              </p>
            </div>
          </div>

          <div class="border-b border-gray-100 px-4 py-2.5 dark:border-white/[0.06]">
            <DataToolbar
              v-model="poolSearch"
              v-model:view-mode="poolViewMode"
              placeholder="搜索资源池名称 / ID / 说明…"
              :loading="loading"
              :has-filters="poolHasFilters"
              @refresh="loadOverview"
              @reset="resetPoolFilters"
            >
              <template #filters>
                <SelectMenu v-model="poolTypeFilter" :options="TYPE_FILTER_OPTIONS" width-class="w-32" aria-label="资源池类型" />
                <SelectMenu v-model="poolStateFilter" :options="STATE_FILTER_OPTIONS" width-class="w-32" aria-label="资源池状态" />
              </template>
            </DataToolbar>
          </div>

          <div v-if="loading && !pools.length" class="flex flex-1 items-center justify-center text-xs text-gray-500">
            <UiIcon name="progress_activity" class="mr-2 h-4 w-4 animate-spin" />正在加载资源池…
          </div>
          <div v-else-if="!filteredPools.length" class="flex flex-1 flex-col items-center justify-center py-12 text-center">
            <UiIcon name="archive" class="h-7 w-7 text-gray-400" />
            <p class="mt-2 text-sm font-semibold text-gray-700 dark:text-gray-200">暂无匹配资源池</p>
            <p class="mt-1 text-xs text-gray-500">新建资源池后再分配参与调度的节点。</p>
          </div>
          <div v-else-if="poolViewMode === 'table'" class="min-h-0 flex-1 overflow-auto [scrollbar-gutter:stable]">
            <table class="w-full min-w-[680px] text-left text-xs">
              <thead class="ui-table-head sticky top-0 z-10 bg-gray-50 dark:bg-[#192220]">
                <tr>
                  <th class="px-4 py-2.5">资源池</th>
                  <th class="px-3 py-2.5">类型</th>
                  <th class="px-3 py-2.5 text-right">成员</th>
                  <th class="px-3 py-2.5 text-right">调度权重</th>
                  <th class="px-3 py-2.5">状态</th>
                  <th class="w-12 px-3 py-2.5"></th>
                </tr>
              </thead>
              <tbody class="divide-y divide-gray-100 dark:divide-white/[0.06]">
                <tr
                  v-for="pool in pagedPools"
                  :key="pool.pool_id"
                  class="h-14 cursor-pointer transition-colors"
                  :class="selectedPoolId === pool.pool_id ? 'bg-blue-50/60 dark:bg-white/[0.05]' : 'hover:bg-gray-50 dark:hover:bg-white/[0.025]'"
                  @click="selectPool(pool.pool_id)"
                >
                  <td class="px-4">
                    <p class="text-[13px] font-semibold text-gray-950 dark:text-white">{{ pool.name }}</p>
                    <p class="mt-0.5 max-w-md truncate text-[11px] text-gray-500">{{ pool.pool_id }} · {{ pool.description || '未填写说明' }}</p>
                  </td>
                  <td class="px-3 whitespace-nowrap">
                    <span class="inline-flex items-center whitespace-nowrap rounded-md px-2 py-0.5 text-xs font-medium" :class="poolTypeTone(pool.pool_type)">
                      <UiIcon :name="capabilityIcon(pool.pool_type)" class="mr-1.5 h-3.5 w-3.5 shrink-0" />{{ poolTypeLabels[pool.pool_type] }}
                    </span>
                  </td>
                  <td class="px-3 text-right font-medium whitespace-nowrap text-gray-700 dark:text-gray-200">{{ poolMemberCounts[pool.pool_id] || 0 }}</td>
                  <td class="px-3 text-right whitespace-nowrap text-gray-700 dark:text-gray-200">{{ pool.scheduling_weight }}</td>
                  <td class="px-3">
                    <span class="ui-status" :class="pool.enabled ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300' : 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/[0.05] dark:text-gray-400'">
                      {{ pool.enabled ? '启用' : '停用' }}
                    </span>
                  </td>
                  <td class="px-3" @click.stop>
                    <RowActionMenu v-slot="{ close }">
                      <button class="ui-menu-item" @click="close(); selectPool(pool.pool_id)">查看成员</button>
                      <button class="ui-menu-item" @click="close(); togglePool(pool)">{{ pool.enabled ? '停用资源池' : '启用资源池' }}</button>
                      <button class="ui-menu-item" @click="close(); openEditPool(pool)">编辑资源池</button>
                      <button class="ui-menu-item text-red-600 dark:text-red-300" @click="close(); requestPoolDelete(pool)">删除资源池</button>
                    </RowActionMenu>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-else class="min-h-0 flex-1 overflow-y-auto p-4 [scrollbar-gutter:stable]">
            <div class="grid grid-cols-1 gap-3 md:grid-cols-2">
              <article
                v-for="pool in pagedPools"
                :key="pool.pool_id"
                class="cursor-pointer rounded-lg border border-gray-200 bg-white p-4 dark:border-white/10 dark:bg-[#151d1b]"
                :class="selectedPoolId === pool.pool_id ? 'ring-2 ring-blue-500/30' : ''"
                @click="selectPool(pool.pool_id)"
              >
                <div class="flex items-start justify-between gap-3">
                  <span class="inline-flex items-center rounded-md px-2 py-0.5 text-xs font-medium" :class="poolTypeTone(pool.pool_type)">
                    <UiIcon :name="capabilityIcon(pool.pool_type)" class="mr-1.5 h-3.5 w-3.5" />{{ poolTypeLabels[pool.pool_type] }}
                  </span>
                  <RowActionMenu v-slot="{ close }">
                    <button class="ui-menu-item" @click="close(); openEditPool(pool)">编辑资源池</button>
                    <button class="ui-menu-item" @click="close(); togglePool(pool)">{{ pool.enabled ? '停用' : '启用' }}</button>
                    <button class="ui-menu-item text-red-600" @click="close(); requestPoolDelete(pool)">删除</button>
                  </RowActionMenu>
                </div>
                <h3 class="mt-2.5 text-sm font-semibold text-gray-950 dark:text-white">{{ pool.name }}</h3>
                <p class="mt-1 line-clamp-2 min-h-9 text-xs leading-5 text-gray-500">{{ pool.description || '未填写说明' }}</p>
                <div class="mt-3 grid grid-cols-3 border-t border-gray-100 pt-2.5 text-center text-xs dark:border-white/10">
                  <div><p class="text-gray-400">成员</p><p class="mt-0.5 text-sm font-semibold">{{ poolMemberCounts[pool.pool_id] || 0 }}</p></div>
                  <div><p class="text-gray-400">权重</p><p class="mt-0.5 text-sm font-semibold">{{ pool.scheduling_weight }}</p></div>
                  <div><p class="text-gray-400">状态</p><p class="mt-0.5 text-sm font-semibold" :class="pool.enabled ? 'text-emerald-600 dark:text-emerald-400' : 'text-gray-500'">{{ pool.enabled ? '启用' : '停用' }}</p></div>
                </div>
              </article>
            </div>
          </div>

          <PaginationBar
            :total="filteredPools.length"
            :page="poolPage"
            :page-size="poolPageSize"
            :page-sizes="PAGE_SIZES"
            @update:page="poolPage = $event"
            @update:page-size="poolPageSize = $event; poolPage = 1"
          />
        </section>

        <!-- Right: Pool Members Drawer -->
        <aside class="ui-panel flex max-h-[600px] min-h-[340px] flex-col overflow-hidden xl:max-h-none xl:min-h-0" aria-labelledby="pool-members-title">
          <div class="flex min-h-14 shrink-0 items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
            <div class="min-w-0">
              <h2 id="pool-members-title" class="truncate text-sm font-semibold leading-5 text-gray-950 dark:text-white">
                {{ selectedPool ? selectedPool.name : '池内成员策略' }}
              </h2>
              <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">
                {{ selectedPool ? `${members.length} 个成员 · 分配比例与优先级` : '选择资源池查看成员' }}
              </p>
            </div>
            <button
              v-if="selectedPool"
              type="button"
              class="ui-primary-button !min-h-0 h-8 shrink-0 px-2.5 text-xs"
              :disabled="!availableNodes.length"
              @click="openAddMember"
            >
              <UiIcon name="add" class="h-3.5 w-3.5" />分配节点
            </button>
          </div>

          <div v-if="!selectedPool" class="flex flex-1 items-center justify-center px-4 text-xs text-gray-500">
            选择左侧资源池以管理成员节点与配额比例
          </div>
          <template v-else>
            <div v-if="membersLoading" class="flex flex-1 items-center justify-center px-4 text-xs text-gray-500">正在加载成员…</div>
            <div v-else-if="!members.length" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center">
              <UiIcon name="person_add" class="h-7 w-7 text-gray-400" />
              <p class="mt-2 text-sm font-medium text-gray-700 dark:text-gray-200">尚未分配节点</p>
              <button v-if="availableNodes.length" type="button" class="ui-button mt-3 min-h-8 px-3 text-xs" @click="openAddMember">分配第一个节点</button>
            </div>
            <ul v-else class="min-h-0 flex-1 divide-y divide-gray-100 overflow-y-auto px-4 [scrollbar-gutter:stable] dark:divide-white/[0.06]">
              <li v-for="member in members" :key="member.node_id" class="py-3">
                <div class="flex items-start justify-between gap-2">
                  <div class="min-w-0">
                    <p class="truncate text-[13px] font-medium text-gray-950 dark:text-white">{{ nodeById.get(member.node_id)?.name || member.node_id }}</p>
                    <p class="mt-0.5 text-xs text-gray-500">{{ nodeById.get(member.node_id)?.region || '—' }} · 优先级 {{ member.priority }}</p>
                  </div>
                  <RowActionMenu v-slot="{ close }">
                    <button class="ui-menu-item" @click="close(); openEditMember(member)">编辑策略</button>
                    <button class="ui-menu-item text-red-600 dark:text-red-300" @click="close(); requestMemberDelete(member)">移出资源池</button>
                  </RowActionMenu>
                </div>
                <div class="mt-2.5 flex items-center gap-2.5">
                  <div class="h-1.5 flex-1 overflow-hidden rounded-full bg-gray-200 dark:bg-white/10">
                    <div class="h-full rounded-full bg-emerald-500" :style="{ width: `${Math.round(member.allocation_ratio * 100)}%` }"></div>
                  </div>
                  <span class="w-10 text-right text-xs font-medium text-gray-600 dark:text-gray-300">{{ Math.round(member.allocation_ratio * 100) }}%</span>
                  <span class="ui-status" :class="member.enabled ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300' : 'border-gray-200 bg-gray-100 text-gray-500 dark:border-white/15 dark:bg-white/[0.05]'">
                    {{ member.enabled ? '参与' : '暂停' }}
                  </span>
                </div>
              </li>
            </ul>

            <footer class="flex h-12 shrink-0 items-center justify-between border-t border-gray-200 px-4 text-xs text-gray-500 dark:border-white/10 dark:text-gray-400">
              <span>可继续分配节点：{{ availableNodes.length }} 台</span>
              <button type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" @click="openEditPool(selectedPool)">
                编辑池属性
              </button>
            </footer>
          </template>
        </aside>
      </div>

      <!-- ==================== TAB 2: NODE CAPABILITIES ==================== -->
      <section
        v-else
        class="ui-panel flex max-h-[560px] min-h-[340px] flex-1 flex-col overflow-hidden xl:max-h-none xl:min-h-0"
        aria-labelledby="capabilities-panel-title"
      >
        <div class="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
          <div>
            <h2 id="capabilities-panel-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">单节点能力明细</h2>
            <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">
              匹配 {{ filteredCapabilities.length }} / 共 {{ totalCapabilityCount }} 条能力（已启用 {{ enabledCapabilityCount }} 条）
            </p>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <SelectMenu
              :model-value="selectedNodeId"
              :options="nodeSelectOptions"
              placeholder="选择节点…"
              width-class="w-60"
              aria-label="选择节点"
              @update:model-value="selectNode($event)"
            />
            <span v-if="selectedNode" class="ui-status" :class="statusMeta(selectedNode).badgeClass">
              {{ statusMeta(selectedNode).label }}
            </span>
          </div>
        </div>

        <div class="border-b border-gray-100 px-4 py-2.5 dark:border-white/[0.06]">
          <DataToolbar
            v-model="capabilitySearch"
            v-model:view-mode="capabilityViewMode"
            placeholder="搜索能力名称 / 来源 / 单位…"
            :loading="capabilitiesLoading"
            :has-filters="capabilityHasFilters"
            @refresh="loadCapabilities"
            @reset="resetCapabilityFilters"
          >
            <template #filters>
              <SelectMenu v-model="capabilityTypeFilter" :options="TYPE_FILTER_OPTIONS" width-class="w-32" aria-label="能力类型" />
              <SelectMenu v-model="capabilityStateFilter" :options="STATE_FILTER_OPTIONS" width-class="w-32" aria-label="能力状态" />
            </template>
          </DataToolbar>
        </div>

        <div v-if="capabilitiesLoading && !capabilities.length" class="flex flex-1 items-center justify-center text-xs text-gray-500">
          <UiIcon name="progress_activity" class="mr-2 h-4 w-4 animate-spin" />正在加载节点能力…
        </div>
        <div v-else-if="!filteredCapabilities.length" class="flex flex-1 flex-col items-center justify-center py-12 text-center">
          <UiIcon name="memory" class="h-7 w-7 text-gray-400" />
          <p class="mt-2 text-sm font-semibold text-gray-700 dark:text-gray-200">{{ selectedNodeId ? '暂无匹配能力' : '请先选择节点' }}</p>
          <p class="mt-1 text-xs text-gray-500">能力启用后才能作为资源池与分块选路依据。</p>
          <div v-if="selectedNodeId && !capabilities.length" class="mt-4 flex flex-wrap justify-center gap-2">
            <button type="button" class="ui-button !min-h-0 h-8 px-3 text-xs" @click="openNodeAccess"><UiIcon name="terminal" class="h-3.5 w-3.5" />节点接入</button>
            <button type="button" class="ui-primary-button !min-h-0 h-8 px-3 text-xs" @click="openCreateCapability"><UiIcon name="add" class="h-3.5 w-3.5" />新增能力</button>
          </div>
        </div>
        <div v-else-if="capabilityViewMode === 'table'" class="min-h-0 flex-1 overflow-auto [scrollbar-gutter:stable]">
          <table class="w-full min-w-[820px] text-left text-xs">
            <thead class="ui-table-head sticky top-0 z-10 bg-gray-50 dark:bg-[#192220]">
              <tr>
                <th class="px-4 py-2.5">能力 Key</th>
                <th class="px-3 py-2.5">类型</th>
                <th class="px-3 py-2.5">容量 / 可用</th>
                <th class="px-3 py-2.5">来源 / 观察时间</th>
                <th class="px-3 py-2.5">状态</th>
                <th class="w-12 px-3 py-2.5"></th>
              </tr>
            </thead>
            <tbody class="divide-y divide-gray-100 dark:divide-white/[0.06]">
              <tr v-for="item in pagedCapabilities" :key="`${item.capability_type}:${item.capability_key}`" class="h-14 hover:bg-gray-50 dark:hover:bg-white/[0.025]">
                <td class="px-4">
                  <div class="flex items-center gap-2.5">
                    <span class="flex h-8 w-8 shrink-0 items-center justify-center rounded-md" :class="poolTypeTone(item.capability_type)">
                      <UiIcon :name="capabilityIcon(item.capability_type)" class="h-4 w-4" />
                    </span>
                    <div>
                      <p class="text-[13px] font-semibold text-gray-950 dark:text-white">{{ item.capability_key }}</p>
                      <p class="mt-0.5 text-[11px] text-gray-500">{{ item.node_id }}</p>
                    </div>
                  </div>
                </td>
                <td class="px-3 whitespace-nowrap">
                  <span class="inline-flex whitespace-nowrap rounded-md px-2 py-0.5 text-xs font-medium" :class="poolTypeTone(item.capability_type)">{{ poolTypeLabels[item.capability_type] }}</span>
                </td>
                <td class="px-3 whitespace-nowrap">
                  <p class="font-medium text-gray-800 dark:text-gray-200">{{ capabilityValue(item) }}</p>
                  <div v-if="capabilityPercent(item) !== null" class="mt-1.5 flex items-center gap-2">
                    <div class="h-1.5 w-28 overflow-hidden rounded-full bg-gray-200 dark:bg-white/10">
                      <div class="h-full rounded-full bg-emerald-500" :style="{ width: `${capabilityPercent(item)}%` }"></div>
                    </div>
                    <span class="text-[11px] text-gray-500">{{ capabilityPercent(item) }}%</span>
                  </div>
                </td>
                <td class="px-3 whitespace-nowrap">
                  <p class="font-medium text-gray-700 dark:text-gray-200">{{ item.source }}</p>
                  <p class="mt-0.5 text-[11px] text-gray-500">{{ formatDate(item.observed_at) }}</p>
                </td>
                <td class="px-3">
                  <button
                    type="button"
                    role="switch"
                    :aria-checked="item.enabled"
                    class="ui-status cursor-pointer"
                    :class="item.enabled ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300' : 'border-gray-200 bg-gray-100 text-gray-500 dark:border-white/15 dark:bg-white/[0.05]'"
                    @click="toggleCapability(item)"
                  >
                    {{ item.enabled ? '已启用' : '已停用' }}
                  </button>
                </td>
                <td class="px-3">
                  <RowActionMenu v-slot="{ close }">
                    <button class="ui-menu-item" @click="close(); toggleCapability(item)">{{ item.enabled ? '停用能力' : '启用能力' }}</button>
                    <button class="ui-menu-item" @click="close(); openEditCapability(item)">编辑能力</button>
                    <button class="ui-menu-item text-red-600 dark:text-red-300" @click="close(); requestCapabilityDelete(item)">删除能力</button>
                  </RowActionMenu>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-else class="min-h-0 flex-1 overflow-y-auto p-4 [scrollbar-gutter:stable]">
          <div class="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
            <article
              v-for="item in pagedCapabilities"
              :key="`${item.capability_type}:${item.capability_key}`"
              class="rounded-lg border border-gray-200 bg-white p-4 dark:border-white/10 dark:bg-[#151d1b]"
            >
              <div class="flex items-start justify-between">
                <span class="flex h-8 w-8 items-center justify-center rounded-md" :class="poolTypeTone(item.capability_type)">
                  <UiIcon :name="capabilityIcon(item.capability_type)" class="h-4 w-4" />
                </span>
                <RowActionMenu v-slot="{ close }">
                  <button class="ui-menu-item" @click="close(); toggleCapability(item)">{{ item.enabled ? '停用' : '启用' }}</button>
                  <button class="ui-menu-item" @click="close(); openEditCapability(item)">编辑</button>
                  <button class="ui-menu-item text-red-600" @click="close(); requestCapabilityDelete(item)">删除</button>
                </RowActionMenu>
              </div>
              <h3 class="mt-2.5 text-sm font-semibold text-gray-950 dark:text-white">{{ item.capability_key }}</h3>
              <p class="mt-0.5 text-xs text-gray-500">{{ poolTypeLabels[item.capability_type] }} · {{ item.source }}</p>
              <p class="mt-3 text-sm font-semibold text-gray-800 dark:text-gray-100">{{ capabilityValue(item) }}</p>
              <div v-if="capabilityPercent(item) !== null" class="mt-2.5 h-1.5 overflow-hidden rounded-full bg-gray-200 dark:bg-white/10">
                <div class="h-full rounded-full bg-emerald-500" :style="{ width: `${capabilityPercent(item)}%` }"></div>
              </div>
              <div class="mt-3 flex items-center justify-between border-t border-gray-100 pt-2.5 dark:border-white/10">
                <span class="text-xs text-gray-500">{{ formatDate(item.observed_at) }}</span>
                <button class="ui-status" :class="item.enabled ? 'border-emerald-200 bg-emerald-50 text-emerald-700' : 'border-gray-200 bg-gray-100 text-gray-500'" @click="toggleCapability(item)">
                  {{ item.enabled ? '已启用' : '已停用' }}
                </button>
              </div>
            </article>
          </div>
        </div>

        <PaginationBar
          :total="filteredCapabilities.length"
          :page="capabilityPage"
          :page-size="capabilityPageSize"
          :page-sizes="PAGE_SIZES"
          @update:page="capabilityPage = $event"
          @update:page-size="capabilityPageSize = $event; capabilityPage = 1"
        />
      </section>
    </main>

    <!-- Modals with SelectMenu & 0px h-8 alignment -->
    <Teleport to="body">
      <div v-if="showPoolModal" class="fixed inset-0 z-[80] flex items-center justify-center bg-black/60 p-4 tabular-nums" @click.self="showPoolModal = false">
        <section class="ui-panel w-full max-w-xl overflow-hidden" role="dialog" aria-modal="true">
          <header class="flex h-14 items-center justify-between border-b border-gray-200 px-5 dark:border-white/10">
            <h2 class="text-sm font-semibold text-gray-950 dark:text-white">{{ editingPool ? '编辑资源池' : '新建资源池' }}</h2>
            <button type="button" class="ui-icon-button h-8 w-8" aria-label="关闭" @click="showPoolModal = false"><UiIcon name="close" class="h-4 w-4" /></button>
          </header>
          <form class="space-y-4 p-5" @submit.prevent="savePool">
            <label class="block text-xs font-medium">
              <span class="mb-1.5 block text-gray-600 dark:text-gray-400">名称</span>
              <input v-model="poolForm.name" class="ui-input !min-h-0 h-8 w-full text-xs" maxlength="128" required />
            </label>
            <div class="grid gap-4 sm:grid-cols-2">
              <div class="block text-xs font-medium">
                <span class="mb-1.5 block text-gray-600 dark:text-gray-400">类型</span>
                <SelectMenu v-model="poolForm.pool_type" :options="TYPE_FORM_OPTIONS" class="flex w-full" width-class="w-full" aria-label="资源池类型" />
              </div>
              <label class="block text-xs font-medium">
                <span class="mb-1.5 block text-gray-600 dark:text-gray-400">调度权重</span>
                <input v-model.number="poolForm.scheduling_weight" class="ui-input !min-h-0 h-8 w-full text-xs" type="number" min="1" max="1000" required />
              </label>
            </div>
            <label class="block text-xs font-medium">
              <span class="mb-1.5 block text-gray-600 dark:text-gray-400">说明</span>
              <textarea v-model="poolForm.description" class="ui-input min-h-20 w-full py-2 text-xs"></textarea>
            </label>
            <label class="flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300">
              <input v-model="poolForm.enabled" type="checkbox" class="rounded" />启用资源池
            </label>
            <footer class="flex justify-end gap-2 border-t border-gray-200 pt-3.5 dark:border-white/10">
              <button type="button" class="ui-button !min-h-0 h-8 px-3 text-xs" @click="showPoolModal = false">取消</button>
              <button type="submit" class="ui-primary-button !min-h-0 h-8 px-3.5 text-xs" :disabled="saving">{{ saving ? '保存中…' : '保存' }}</button>
            </footer>
          </form>
        </section>
      </div>

      <div v-if="showMemberModal" class="fixed inset-0 z-[80] flex items-center justify-center bg-black/60 p-4 tabular-nums" @click.self="showMemberModal = false">
        <section class="ui-panel w-full max-w-lg overflow-hidden" role="dialog" aria-modal="true">
          <header class="flex h-14 items-center justify-between border-b border-gray-200 px-5 dark:border-white/10">
            <h2 class="text-sm font-semibold text-gray-950 dark:text-white">{{ editingMember ? '编辑成员策略' : '分配节点' }}</h2>
            <button type="button" class="ui-icon-button h-8 w-8" aria-label="关闭" @click="showMemberModal = false"><UiIcon name="close" class="h-4 w-4" /></button>
          </header>
          <form class="space-y-4 p-5" @submit.prevent="saveMember">
            <div class="block text-xs font-medium">
              <span class="mb-1.5 block text-gray-600 dark:text-gray-400">节点</span>
              <SelectMenu
                v-model="memberForm.node_id"
                :options="memberNodeOptions"
                :disabled="Boolean(editingMember)"
                placeholder="选择可分配节点…"
                class="flex w-full"
                width-class="w-full"
                aria-label="选择节点"
              />
            </div>
            <div class="grid gap-4 sm:grid-cols-2">
              <label class="block text-xs font-medium">
                <span class="mb-1.5 block text-gray-600 dark:text-gray-400">优先级</span>
                <input v-model.number="memberForm.priority" class="ui-input !min-h-0 h-8 w-full text-xs" type="number" min="-1000" max="1000" />
              </label>
              <label class="block text-xs font-medium">
                <span class="mb-1.5 block text-gray-600 dark:text-gray-400">分配比例 (0–1)</span>
                <input v-model.number="memberForm.allocation_ratio" class="ui-input !min-h-0 h-8 w-full text-xs" type="number" min="0" max="1" step="0.01" />
              </label>
            </div>
            <label class="flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300">
              <input v-model="memberForm.enabled" type="checkbox" class="rounded" />允许参与调度
            </label>
            <footer class="flex justify-end gap-2 border-t border-gray-200 pt-3.5 dark:border-white/10">
              <button type="button" class="ui-button !min-h-0 h-8 px-3 text-xs" @click="showMemberModal = false">取消</button>
              <button type="submit" class="ui-primary-button !min-h-0 h-8 px-3.5 text-xs" :disabled="saving || !memberForm.node_id">{{ saving ? '保存中…' : '保存' }}</button>
            </footer>
          </form>
        </section>
      </div>

      <div v-if="showCapabilityModal" class="fixed inset-0 z-[80] flex items-center justify-center bg-black/60 p-4 tabular-nums" @click.self="showCapabilityModal = false">
        <section class="ui-panel flex max-h-[calc(100vh-2rem)] w-full max-w-2xl flex-col overflow-hidden" role="dialog" aria-modal="true">
          <header class="flex h-14 shrink-0 items-center justify-between border-b border-gray-200 px-5 dark:border-white/10">
            <div>
              <h2 class="text-sm font-semibold text-gray-950 dark:text-white">{{ editingCapability ? '编辑节点能力' : '新增节点能力' }}</h2>
              <p class="mt-0.5 text-xs text-gray-500">{{ selectedNode?.name || selectedNodeId }}</p>
            </div>
            <button type="button" class="ui-icon-button h-8 w-8" aria-label="关闭" @click="showCapabilityModal = false"><UiIcon name="close" class="h-4 w-4" /></button>
          </header>
          <form class="space-y-4 overflow-y-auto p-5" @submit.prevent="saveCapability">
            <div class="grid gap-4 sm:grid-cols-2">
              <div class="block text-xs font-medium">
                <span class="mb-1.5 block text-gray-600 dark:text-gray-400">能力类型</span>
                <SelectMenu
                  v-model="capabilityForm.capability_type"
                  :options="TYPE_FORM_OPTIONS"
                  :disabled="Boolean(editingCapability)"
                  class="flex w-full"
                  width-class="w-full"
                  aria-label="能力类型"
                />
              </div>
              <label class="block text-xs font-medium">
                <span class="mb-1.5 block text-gray-600 dark:text-gray-400">能力 Key</span>
                <input v-model="capabilityForm.capability_key" class="ui-input !min-h-0 h-8 w-full text-xs" pattern="[A-Za-z0-9][A-Za-z0-9_.:]*" maxlength="64" :disabled="Boolean(editingCapability)" required />
              </label>
            </div>
            <div class="grid gap-4 sm:grid-cols-3">
              <label class="block text-xs font-medium"><span class="mb-1.5 block text-gray-600 dark:text-gray-400">总容量</span><input v-model="capabilityForm.capacity_value" class="ui-input !min-h-0 h-8 w-full text-xs" type="number" min="0" step="any" /></label>
              <label class="block text-xs font-medium"><span class="mb-1.5 block text-gray-600 dark:text-gray-400">可用容量</span><input v-model="capabilityForm.available_value" class="ui-input !min-h-0 h-8 w-full text-xs" type="number" min="0" step="any" /></label>
              <label class="block text-xs font-medium"><span class="mb-1.5 block text-gray-600 dark:text-gray-400">单位</span><input v-model="capabilityForm.unit" class="ui-input !min-h-0 h-8 w-full text-xs" placeholder="cores / GiB / Mbps" maxlength="32" /></label>
            </div>
            <div class="grid gap-4 sm:grid-cols-2">
              <label class="block text-xs font-medium"><span class="mb-1.5 block text-gray-600 dark:text-gray-400">来源</span><input v-model="capabilityForm.source" class="ui-input !min-h-0 h-8 w-full text-xs" maxlength="64" required /></label>
              <label class="flex items-end gap-2 pb-1.5 text-xs text-gray-700 dark:text-gray-300"><input v-model="capabilityForm.enabled" type="checkbox" class="rounded" />启用并允许调度使用</label>
            </div>
            <label class="block text-xs font-medium">
              <span class="mb-1.5 block text-gray-600 dark:text-gray-400">扩展属性 JSON</span>
              <textarea v-model="capabilityForm.attributes_json" class="ui-input min-h-24 w-full py-2 font-mono text-xs"></textarea>
            </label>
            <footer class="flex justify-end gap-2 border-t border-gray-200 pt-3.5 dark:border-white/10">
              <button type="button" class="ui-button !min-h-0 h-8 px-3 text-xs" @click="showCapabilityModal = false">取消</button>
              <button type="submit" class="ui-primary-button !min-h-0 h-8 px-3.5 text-xs" :disabled="saving">{{ saving ? '保存中…' : '保存能力' }}</button>
            </footer>
          </form>
        </section>
      </div>
    </Teleport>

    <ConfirmDialog v-if="confirmation" :title="confirmation.title" :message="confirmation.message" :confirm-text="confirming ? '处理中…' : '确认'" type="danger" @confirm="runConfirm" @cancel="confirmation = null" />
    <NodeAccessDialog
      v-if="accessNode"
      :node="accessNode"
      title="资源能力 Agent 接入"
      description="安装 Agent 后，节点会自动上报 CPU、内存、磁盘、网络和中继能力。"
      @close="accessNode = null"
      @token-updated="handleAccessTokenUpdated"
      @node-updated="handleAccessNodeUpdated"
    />

    <div
      v-if="toast"
      role="status"
      class="fixed bottom-20 right-6 z-[85] flex items-center gap-2 rounded-lg border border-emerald-200 bg-white px-3.5 py-2.5 text-xs font-medium text-emerald-700 shadow-lg dark:border-emerald-500/30 dark:bg-[#151d1b] dark:text-emerald-300"
    >
      <CheckmarkCircleOutline class="h-4 w-4 shrink-0" />
      <span>{{ toast }}</span>
      <button type="button" class="ml-1 opacity-60 hover:opacity-100" aria-label="关闭通知" @click="toast = null">
        <CloseOutline class="h-3.5 w-3.5" />
      </button>
    </div>
  </div>
</template>
