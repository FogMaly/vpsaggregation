<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  CheckmarkCircleOutline,
  CloseOutline,
  RefreshOutline,
  SearchOutline,
  WarningOutline,
} from '@vicons/ionicons5'
import {
  approveNode,
  createNode,
  deleteNode as deleteNodeApi,
  deleteNodeCapability,
  getNode,
  listNodeCapabilities,
  listNodes,
  updateNode,
  upsertNodeCapability,
} from '@/api/nodes'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import ConsolePageHeader from '@/components/ConsolePageHeader.vue'
import FilterPopover from '@/components/FilterPopover.vue'
import KomariNodeDetailDialog from '@/components/KomariNodeDetailDialog.vue'
import NodeAccessDialog from '@/components/NodeAccessDialog.vue'
import NodeModal from '@/components/NodeModal.vue'
import PaginationBar from '@/components/PaginationBar.vue'
import RegionFlag from '@/components/RegionFlag.vue'
import RowActionMenu from '@/components/RowActionMenu.vue'
import StatCard from '@/components/StatCard.vue'
import { buildNodeCapabilityPresets, buildNodeRoleFields, NODE_RESOURCE_OPTIONS } from '@/lib/nodeCapabilityPresets'
import { getNodeTierMeta, parseNodePolicyTags } from '@/utils/nodeBenchmark'
import { getNodeEgressRestriction } from '@/utils/nodeEgressPolicy'
import { reconfigureNodeInstallCommand } from '@/utils/nodeInstall'
import {
  copyToClipboard,
  formatApiError,
  formatDiskGb,
  formatMemoryMb,
  formatTimeOnly,
  getNodeStatusMeta,
  parseApiDate,
  parseNodeTagMetadata,
} from '@/utils/nodeDisplay'

const router = useRouter()
const route = useRoute()
const nodes = ref([])
const loadingNodes = ref(false)
const loadError = ref('')
const toast = ref(null)
const lastSyncedAt = ref('')
const searchQuery = ref('')
const statusFilter = ref('all')
const typeFilter = ref('all')
const regionFilter = ref('all')
const page = ref(1)
const pageSize = ref(9)
const selectedNodeIds = ref([])
const viewMode = ref(localStorage.getItem('__vpsagg_nodes_view_v4') || 'card')
const batchMode = ref(false)
const tagMode = ref(false)
const sortById = ref(localStorage.getItem('__vpsagg_nodes_sort_id_v2') === 'true')
const sensitiveVisible = ref(localStorage.getItem('__vpsagg_nodes_sensitive') !== 'hidden')

const columnMenuOpen = ref(false)
const columnTriggerRef = ref(null)
const columnMenuRef = ref(null)
const columnMenuStyle = ref({})

const NODE_PAGE_SIZES = [9, 18, 36, 72]
const visibleColumns = ref({ id: true, type: true, capabilities: true, region: true, priority: true, response: true, heartbeat: true })

const showAddModal = ref(false)
const editingNode = ref(null)
const accessNode = ref(null)
const accessDialogMode = ref('existing')
const detailNode = ref(null)
const detailNodeLoading = ref(false)
let detailRequestId = 0
let toastTimer = null

const savingNode = ref(false)
const modalError = ref('')
const formData = ref(emptyForm())
const deleteTargets = ref([])
const deletingNodes = ref(false)
const confirmAction = ref(null) // { title, message, confirmText, type, run }
const confirmBusy = ref(false)

const copyingInstallIds = ref([])
const copiedInstallIds = ref([])
const togglingNodeIds = ref([])
const updatingPriorityIds = ref([])
const batchUpdating = ref(false)

const resourceLabelMap = Object.fromEntries(NODE_RESOURCE_OPTIONS.map((item) => [item.value, item.label]))
const columnOptions = [
  { key: 'id', label: 'ID' },
  { key: 'type', label: '类型' },
  { key: 'capabilities', label: '资源能力' },
  { key: 'region', label: '地区 / 角色' },
  { key: 'priority', label: '高级节点' },
  { key: 'response', label: '响应' },
  { key: 'heartbeat', label: '最近探测' },
]

const regions = computed(() => [...new Set(nodes.value.map((node) => node.region).filter((value) => value && value !== '--'))].sort())
const onlineNodes = computed(() => nodes.value.filter((node) => node.statusVariant === 'online').length)
const disabledNodes = computed(() => nodes.value.filter((node) => node.statusVariant === 'disabled').length)
const draftNodes = computed(() => nodes.value.filter((node) => ['draft', 'pending'].includes(node.statusVariant)).length)
const attentionNodes = computed(() => nodes.value.filter((node) => ['degraded', 'offline'].includes(node.statusVariant)).length)
const resourceCounts = computed(() => NODE_RESOURCE_OPTIONS.map((option) => ({ ...option, count: nodes.value.filter((node) => node.resourceTypes.includes(option.value)).length })))
const statusFilterOptions = [
  { value: 'all', label: '全部状态' },
  { value: 'enabled', label: '已启用' },
  { value: 'disabled', label: '已停用' },
]
const typeFilterOptions = computed(() => [
  { value: 'all', label: '全部类型', count: nodes.value.length },
  ...resourceCounts.value.map((item) => ({ value: item.value, label: item.label, count: item.count })),
])
const regionFilterOptions = computed(() => [
  { value: 'all', label: '全部地区', count: nodes.value.length },
  ...regions.value.map((region) => ({ value: region, label: region, count: nodes.value.filter((node) => node.region === region).length })),
])

const filteredNodes = computed(() => {
  const query = searchQuery.value.trim().toLowerCase()
  const result = nodes.value.filter((node) => {
    if (statusFilter.value === 'enabled' && ['disabled', 'draft'].includes(node.statusVariant)) return false
    if (statusFilter.value === 'disabled' && !['disabled', 'draft'].includes(node.statusVariant)) return false
    if (typeFilter.value !== 'all' && !node.resourceTypes.includes(typeFilter.value)) return false
    if (regionFilter.value !== 'all' && node.region !== regionFilter.value) return false
    if (!query) return true
    return [node.id, node.name, node.nodeId, node.ip, node.note, node.region, ...node.roleTags, ...node.resourceTypes]
      .some((value) => String(value || '').toLowerCase().includes(query))
  })
  if (sortById.value) return [...result].sort((left, right) => Number(left.id || 0) - Number(right.id || 0))
  return [...result].sort((left, right) => {
    const byName = String(left.name || left.nodeId || '').localeCompare(
      String(right.name || right.nodeId || ''),
      'zh-CN',
      { numeric: true, sensitivity: 'base' },
    )
    return byName || Number(left.id || 0) - Number(right.id || 0)
  })
})

const pageCount = computed(() => Math.max(1, Math.ceil(filteredNodes.value.length / pageSize.value)))
const pagedNodes = computed(() => filteredNodes.value.slice((page.value - 1) * pageSize.value, page.value * pageSize.value))
const allPageSelected = computed(() => pagedNodes.value.length > 0 && pagedNodes.value.every((node) => selectedNodeIds.value.includes(node.nodeId)))
const hasFilters = computed(() => Boolean(searchQuery.value || statusFilter.value !== 'all' || typeFilter.value !== 'all' || regionFilter.value !== 'all'))

watch([searchQuery, statusFilter, typeFilter, regionFilter], () => { page.value = 1 })
watch(viewMode, (value) => localStorage.setItem('__vpsagg_nodes_view_v4', value))
watch(sortById, (value) => localStorage.setItem('__vpsagg_nodes_sort_id_v2', String(value)))
watch(batchMode, (value) => { if (!value) selectedNodeIds.value = [] })
watch(sensitiveVisible, (value) => localStorage.setItem('__vpsagg_nodes_sensitive', value ? 'visible' : 'hidden'))
watch(pageCount, (count) => { if (page.value > count) page.value = count })

function emptyForm() {
  return { nodeId: '', name: '', ip: '', region: '', resourceTypes: ['compute'], enabled: true, priority: 0, tags: '' }
}

function showNotice(message, tone = 'success', duration = 3000) {
  toast.value = { message, tone }
  if (toastTimer) window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => { toast.value = null }, duration)
}

function formatLastSeen(value) {
  if (!value) return '从未'
  const parsed = parseApiDate(value)
  if (!parsed) return '未知'
  const seconds = Math.max(0, Math.round((Date.now() - parsed.getTime()) / 1000))
  if (seconds < 60) return `${seconds} 秒前`
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`
  return `${Math.floor(seconds / 86400)} 天前`
}

function parseResourceTypes(node) {
  const source = `${node.roles || ''},${node.capabilities || ''}`.toLowerCase()
  return NODE_RESOURCE_OPTIONS.map((option) => option.value).filter((value) => source.split(/[;,\s]+/).includes(value))
}

function mapNodeFromApi(node) {
  const statusMeta = getNodeStatusMeta(node.status, { hasHeartbeat: Boolean(node.last_heartbeat_at) })
  const tags = parseNodeTagMetadata(node.tags)
  const policy = parseNodePolicyTags(node.tags, node)
  const hasExplicitTier = policy.rawExtra?.tier !== undefined && policy.rawExtra?.tier !== null && policy.rawExtra?.tier !== ''
  const roleTags = String(node.roles || node.role || 'worker').split(',').map((value) => value.trim()).filter(Boolean)
  const resourceTypes = parseResourceTypes(node)
  return {
    id: node.id,
    nodeId: node.node_id,
    policyTierMeta: hasExplicitTier ? getNodeTierMeta(policy.tier) : null,
    isUnlimitedTraffic: policy.isUnlimitedTraffic,
    accessToken: node.access_token || '',
    remoteExecEnabled: Boolean(node.remote_exec_enabled),
    autoUpdateEnabled: Boolean(node.auto_update_enabled),
    desiredAgentVersion: node.desired_agent_version || '',
    installStatus: node.last_install_status || '',
    installScheduler: node.last_install_scheduler || '',
    installMessage: node.last_install_message || '',
    installAt: node.last_install_at || '',
    name: node.name || node.node_id,
    ip: node.ip_address || '',
    region: node.region || '--',
    statusRaw: String(node.status || ''),
    statusLabel: statusMeta.label,
    statusVariant: statusMeta.key,
    statusBadgeClass: statusMeta.badgeClass,
    statusDotClass: statusMeta.dotClass,
    platform: node.os_name || node.platform || '',
    version: node.agent_version || tags.legacy_version || (statusMeta.key === 'draft' ? '未安装' : '已接入'),
    note: tags.legacy_note || '',
    billing: tags.legacy_billing || '',
    tagsRaw: node.tags || '',
    lastHeartbeatAt: node.last_heartbeat_at || '',
    cpuCores: node.cpu_cores || 0,
    cpuUsage: Math.round(node.cpu_usage_pct || 0),
    memTotal: formatMemoryMb(node.memory_total_mb),
    memUsage: Math.round(node.memory_usage_pct || 0),
    diskTotal: formatDiskGb(node.disk_total_gb),
    diskUsage: Math.round(node.disk_used_pct || 0),
    rtt: node.rtt_ms == null ? null : Math.round(node.rtt_ms),
    loss: node.packet_loss_pct == null ? null : Number(node.packet_loss_pct).toFixed(1),
    bandwidth: node.free_bandwidth_mbps == null ? null : Math.round(node.free_bandwidth_mbps),
    roleTags,
    egressRestriction: getNodeEgressRestriction(node),
    resourceTypes,
    priority: Number(node.priority || 0),
    expiry: tags.expired_at || '—',
  }
}

function responseClass(node) {
  if (node.rtt == null) return 'border-gray-200 bg-gray-50 text-gray-500 dark:border-white/10 dark:bg-white/[0.04] dark:text-gray-400'
  if (node.rtt <= 100) return 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-300'
  if (node.rtt <= 250) return 'border-amber-200 bg-amber-50 text-amber-700 dark:border-amber-500/25 dark:bg-amber-500/10 dark:text-amber-300'
  return 'border-red-200 bg-red-50 text-red-700 dark:border-red-500/25 dark:bg-red-500/10 dark:text-red-300'
}

function responseTextClass(node) {
  if (node.rtt == null) return 'text-gray-400 dark:text-gray-500'
  if (node.rtt <= 100) return 'text-emerald-600 dark:text-emerald-400'
  if (node.rtt <= 250) return 'text-amber-600 dark:text-amber-400'
  return 'text-red-600 dark:text-red-400'
}

function resourceSummary(node) {
  return [node.cpuCores ? `${node.cpuCores}C` : '—', node.memTotal, node.diskTotal]
}

function capabilityTone(type) {
  return ({
    compute: 'text-blue-600 dark:text-blue-400',
    storage: 'text-emerald-600 dark:text-emerald-400',
    egress: 'text-amber-600 dark:text-amber-400',
    relay: 'text-cyan-700 dark:text-cyan-400',
  })[type] || 'text-gray-500 dark:text-gray-400'
}

function cardRoleTags(node) {
  return node.roleTags.filter((item) => item !== 'worker' && !node.resourceTypes.includes(item))
}

function nodeTypeMeta(node) {
  const platform = String(node.platform || '').toLowerCase()
  if (node.roleTags.includes('nas')) {
    return { label: 'NAS · 存储节点', detail: '仅接收落盘', iconUrl: '/node-types/nas.svg' }
  }
  if (node.roleTags.includes('data')) {
    return { label: '数据节点', detail: '传输节点', iconUrl: '/node-types/vps.svg' }
  }
  if (platform.includes('synology') || platform.includes('qnap') || platform.includes('nas')) {
    return { label: 'NAS', detail: '存储节点', iconUrl: '/node-types/nas.svg' }
  }
  if (platform.includes('windows')) {
    return { label: 'VPS', detail: 'Windows', iconUrl: '/node-types/windows.svg' }
  }
  if (platform.includes('mac') || platform.includes('darwin')) {
    return { label: 'VPS', detail: 'macOS', iconUrl: '/node-types/macos.svg' }
  }
  return { label: 'VPS', detail: platform || 'Linux', iconUrl: '/node-types/vps.svg' }
}

async function fetchNodes() {
  loadingNodes.value = true
  loadError.value = ''
  try {
    const response = await listNodes({ limit: 1000 })
    nodes.value = (Array.isArray(response) ? response : []).map(mapNodeFromApi)
    lastSyncedAt.value = new Date().toISOString()
    selectedNodeIds.value = selectedNodeIds.value.filter((id) => nodes.value.some((node) => node.nodeId === id))
    const requestedAccessNode = String(route.query.access || '').trim()
    if (requestedAccessNode && !accessNode.value) {
      const target = nodes.value.find((node) => node.nodeId === requestedAccessNode)
      if (target) {
        openAccess(target)
        const nextQuery = { ...route.query }
        delete nextQuery.access
        router.replace({ path: route.path, query: nextQuery })
      }
    }
  } catch (error) {
    loadError.value = formatApiError(error, '节点列表加载失败')
  } finally {
    loadingNodes.value = false
  }
}

function toggleNode(nodeId) {
  selectedNodeIds.value = selectedNodeIds.value.includes(nodeId)
    ? selectedNodeIds.value.filter((id) => id !== nodeId)
    : [...selectedNodeIds.value, nodeId]
}

function togglePage() {
  const ids = pagedNodes.value.map((node) => node.nodeId)
  selectedNodeIds.value = allPageSelected.value
    ? selectedNodeIds.value.filter((id) => !ids.includes(id))
    : [...new Set([...selectedNodeIds.value, ...ids])]
}

function resetFilters() {
  searchQuery.value = ''
  statusFilter.value = 'all'
  typeFilter.value = 'all'
  regionFilter.value = 'all'
}

function openAddModal() {
  editingNode.value = null
  modalError.value = ''
  formData.value = emptyForm()
  showAddModal.value = true
}

function editNode(node) {
  editingNode.value = node
  modalError.value = ''
  formData.value = {
    nodeId: node.nodeId,
    name: node.name,
    ip: node.ip || '',
    region: node.region === '--' ? '' : node.region,
    resourceTypes: [...node.resourceTypes],
    enabled: node.statusVariant !== 'disabled',
    priority: node.priority,
    tags: node.tagsRaw,
  }
  showAddModal.value = true
}

async function openNode(node) {
  const requestId = ++detailRequestId
  detailNode.value = node
  detailNodeLoading.value = true
  try {
    const detail = await getNode(node.nodeId)
    if (requestId === detailRequestId) detailNode.value = detail
  } catch {
    // Keep snapshot
  } finally {
    if (requestId === detailRequestId) detailNodeLoading.value = false
  }
}

function closeNodeDetail() {
  detailRequestId += 1
  detailNode.value = null
  detailNodeLoading.value = false
}

function handleDetailEdit(node) {
  closeNodeDetail()
  editNode(mapNodeFromApi(node))
}

function handleDetailAccess(node) {
  closeNodeDetail()
  openAccess(mapNodeFromApi(node))
}

function openAccess(node, mode = 'existing') {
  accessDialogMode.value = mode
  accessNode.value = node
}

function openCapabilities(node) {
  detailNode.value = null
  router.push({ path: '/capabilities', query: { tab: 'capabilities', node: node.nodeId } })
}

function requestDelete(targets) {
  deleteTargets.value = targets
}

async function confirmDelete() {
  const targets = [...deleteTargets.value]
  if (!targets.length) return
  deletingNodes.value = true
  const results = await Promise.allSettled(targets.map(async (node) => {
    await deleteNodeApi(node.nodeId)
  }))
  const removedIds = targets.filter((_, index) => results[index].status === 'fulfilled').map((node) => node.nodeId)
  nodes.value = nodes.value.filter((node) => !removedIds.includes(node.nodeId))
  selectedNodeIds.value = selectedNodeIds.value.filter((id) => !removedIds.includes(id))
  deleteTargets.value = []
  deletingNodes.value = false
  const firstFailure = results.find((result) => result.status === 'rejected')?.reason
  const failureDetail = firstFailure?.response?.data?.detail || firstFailure?.message
  showNotice(
    results.length === removedIds.length
      ? `已删除 ${removedIds.length} 个节点`
      : `已删除 ${removedIds.length} 个节点，${results.length - removedIds.length} 个失败${failureDetail ? `：${failureDetail}` : ''}`,
    results.length === removedIds.length ? 'success' : 'warning',
  )
}

function closeModal() {
  if (savingNode.value) return
  showAddModal.value = false
  editingNode.value = null
  modalError.value = ''
}

function openAccessFromEditor() {
  const node = editingNode.value
  closeModal()
  if (node) openAccess(node)
}

async function syncCapabilityRecords(nodeId, resourceTypes) {
  const selectedPresets = buildNodeCapabilityPresets(resourceTypes)
  const selectedTypes = new Set(resourceTypes)
  const operations = selectedPresets.map((preset) => upsertNodeCapability(nodeId, preset.capabilityType, preset.capabilityKey, preset.payload))
  try {
    const existing = await listNodeCapabilities(nodeId, { limit: 200 })
    for (const capability of Array.isArray(existing) ? existing : []) {
      if (NODE_RESOURCE_OPTIONS.some((option) => option.value === capability.capability_type) && !selectedTypes.has(capability.capability_type)) {
        operations.push(deleteNodeCapability(nodeId, capability.capability_type, capability.capability_key))
      }
    }
  } catch {
    // Role fields remain authoritative
  }
  return Promise.allSettled(operations)
}

async function executeSaveNode() {
  const name = formData.value.name.trim()
  const creating = !editingNode.value
  const roleFields = buildNodeRoleFields(formData.value.resourceTypes)
  savingNode.value = true
  modalError.value = ''
  try {
    const common = {
      name,
      roles: roleFields.roles,
      capabilities: roleFields.capabilities,
      priority: Number(formData.value.priority || 0),
      tags: formData.value.tags || null,
    }
    let saved
    if (creating) {
      saved = await createNode(common)
    } else {
      const target = editingNode.value
      const updatePayload = {
        ...common,
        ip_address: formData.value.ip.trim() || '',
        region: formData.value.region.trim().toUpperCase() || '--',
      }
      const disabling = !formData.value.enabled && target.statusVariant !== 'disabled'
      const enabling = formData.value.enabled && target.statusVariant === 'disabled'
      if (disabling) {
        updatePayload.status = 'disabled'
        saved = await updateNode(target.nodeId, updatePayload)
      } else {
        saved = await updateNode(target.nodeId, updatePayload)
        if (enabling) saved = await approveNode(target.nodeId)
      }
    }
    const capabilityResults = await syncCapabilityRecords(saved.node_id, roleFields.resourceTypes)
    const failures = capabilityResults.filter((result) => result.status === 'rejected').length
    await fetchNodes()
    showAddModal.value = false
    editingNode.value = null
    if (creating) {
      let detail = saved
      try {
        const fetched = await getNode(saved.node_id)
        detail = { ...fetched, access_token: saved.access_token }
      } catch { /* fallback */ }
      openAccess(mapNodeFromApi(detail), 'created')
    }
    showNotice(failures ? `节点已保存，${failures} 项能力记录同步失败` : '节点配置已保存', failures ? 'warning' : 'success')
  } catch (error) {
    modalError.value = formatApiError(error, '保存失败')
  } finally {
    savingNode.value = false
  }
}

async function saveNode() {
  const name = formData.value.name.trim()
  if (!name) return void (modalError.value = '请填写节点名称')
  if (!formData.value.resourceTypes.length) return void (modalError.value = '至少选择一种资源能力')
  if (editingNode.value) {
    const target = editingNode.value
    const disabling = !formData.value.enabled && target.statusVariant !== 'disabled'
    const enabling = formData.value.enabled && target.statusVariant === 'disabled'
    if (disabling || enabling) {
      confirmAction.value = {
        title: `确认${disabling ? '停用' : '启用'}节点？`,
        message: `将${disabling ? '停用' : '启用'}节点“${target.name || target.nodeId}”并保存当前编辑内容。`,
        confirmText: disabling ? '确认停用' : '确认启用',
        type: disabling ? 'warning' : 'info',
        run: executeSaveNode,
      }
      return
    }
  }
  await executeSaveNode()
}

function toggleNodeStatus(node) {
  if (togglingNodeIds.value.includes(node.nodeId)) return
  const enabling = node.statusVariant === 'disabled' || node.statusVariant === 'draft'
  confirmAction.value = {
    title: `确认${enabling ? '启用' : '停用'}节点？`,
    message: enabling
      ? `启用后节点“${node.name || node.nodeId}”将恢复参与资源池与分块传输调度。`
      : `停用后节点“${node.name || node.nodeId}”将继续保持心跳，但暂停参与新传输任务调度。`,
    confirmText: enabling ? '确认启用' : '确认停用',
    type: enabling ? 'info' : 'warning',
    run: async () => {
      togglingNodeIds.value.push(node.nodeId)
      try {
        if (enabling) await approveNode(node.nodeId)
        else await updateNode(node.nodeId, { status: 'disabled' })
        await fetchNodes()
        showNotice(`${node.name} 已${enabling ? '启用' : '停用'}`)
      } catch (error) {
        showNotice(formatApiError(error, error?.message || '状态更新失败'), 'warning')
      } finally {
        togglingNodeIds.value = togglingNodeIds.value.filter((id) => id !== node.nodeId)
      }
    },
  }
}

const PREMIUM_NODE_PRIORITY = 100

function isPremiumNode(node) {
  return Number(node?.priority || 0) > 0
}

async function togglePremiumNode(node) {
  if (!node || updatingPriorityIds.value.includes(node.nodeId)) return
  const nextIsPremium = !isPremiumNode(node)
  const nextValue = nextIsPremium ? PREMIUM_NODE_PRIORITY : 0
  updatingPriorityIds.value.push(node.nodeId)
  try {
    const payload = { priority: nextValue }
    const rawTags = String(node.tagsRaw || '').trim()
    if (rawTags.startsWith('{') && rawTags.endsWith('}')) {
      try {
        const parsed = JSON.parse(rawTags)
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed) && 'tier' in parsed) {
          parsed.tier = nextIsPremium ? Math.max(3, Number(parsed.tier) || 3) : 1
          payload.tags = JSON.stringify(parsed)
        }
      } catch {
        // Preserve unparseable tags as-is; backend honors priority > 0 fail-closed
      }
    }
    const updated = await updateNode(node.nodeId, payload)
    node.priority = nextValue
    if (payload.tags !== undefined) {
      node.tagsRaw = updated?.tags ?? payload.tags
      const policy = parseNodePolicyTags(node.tagsRaw, { ...node, priority: nextValue })
      node.policyTierMeta = getNodeTierMeta(policy.tier)
    }
    showNotice(
      nextIsPremium
        ? `${node.name} 已设为高级节点（常规同步与 relay-v2 默认不使用）`
        : `${node.name} 已切换为普通节点`,
    )
  } catch (error) {
    showNotice(formatApiError(error, '高级节点状态切换失败'), 'warning')
  } finally {
    updatingPriorityIds.value = updatingPriorityIds.value.filter((id) => id !== node.nodeId)
  }
}

async function copyInstallCommand(node) {
  if (copyingInstallIds.value.includes(node.nodeId)) return
  copyingInstallIds.value.push(node.nodeId)
  try {
    const command = reconfigureNodeInstallCommand(undefined, node.nodeId)
    if (!command) throw new Error('节点 ID 无效，请刷新后重试')
    const ok = await copyToClipboard(command)
    if (!ok) throw new Error('复制安装命令失败')
    copiedInstallIds.value = [...new Set([...copiedInstallIds.value, node.nodeId])]
    showNotice(`${node.name} 的重新配置命令已复制`)
    window.setTimeout(() => {
      copiedInstallIds.value = copiedInstallIds.value.filter((id) => id !== node.nodeId)
    }, 1800)
  } catch (error) {
    showNotice(formatApiError(error, error?.message || '复制安装命令失败'), 'warning')
  } finally {
    copyingInstallIds.value = copyingInstallIds.value.filter((id) => id !== node.nodeId)
  }
}

function batchSetStatus(status) {
  const selected = nodes.value.filter((node) => selectedNodeIds.value.includes(node.nodeId))
  const disabling = status === 'disabled'
  const targets = selected.filter((node) => (disabling ? node.statusVariant !== 'disabled' : node.statusVariant === 'disabled'))
  if (!targets.length) return
  confirmAction.value = {
    title: `确认批量${disabling ? '停用' : '启用'} ${targets.length} 个节点？`,
    message: `将批量${disabling ? '停用' : '启用'}当前选中的 ${targets.length} 台节点。`,
    confirmText: disabling ? '批量停用' : '批量启用',
    type: disabling ? 'warning' : 'info',
    run: async () => {
      batchUpdating.value = true
      const results = await Promise.allSettled(targets.map(async (node) => (
        disabling ? updateNode(node.nodeId, { status: 'disabled' }) : approveNode(node.nodeId)
      )))
      batchUpdating.value = false
      selectedNodeIds.value = []
      await fetchNodes()
      const failures = results.filter((result) => result.status === 'rejected').length
      showNotice(failures ? `批量更新完成，${failures} 个失败` : `已更新 ${targets.length} 个节点`, failures ? 'warning' : 'success')
    },
  }
}

async function runConfirmAction() {
  if (!confirmAction.value?.run || confirmBusy.value) return
  confirmBusy.value = true
  const fn = confirmAction.value.run
  confirmAction.value = null
  try {
    await fn()
  } finally {
    confirmBusy.value = false
  }
}

function joinPrivateNetwork(_targets, { clearSelection = false } = {}) {
  if (clearSelection) selectedNodeIds.value = []
  router.push({ name: 'Access' })
}

function batchJoinPrivateNetwork() {
  const targets = nodes.value.filter((node) => selectedNodeIds.value.includes(node.nodeId))
  return joinPrivateNetwork(targets, { clearSelection: true })
}

function joinAllPrivateNetwork() {
  return joinPrivateNetwork([...nodes.value])
}

function handleAccessTokenUpdated({ nodeId, accessToken }) {
  nodes.value = nodes.value.map((node) => (node.nodeId === nodeId ? { ...node, accessToken } : node))
}

function handleAccessNodeUpdated(updated) {
  nodes.value = nodes.value.map((node) => (node.nodeId === updated.node_id ? mapNodeFromApi(updated) : node))
  if (accessNode.value?.nodeId === updated.node_id) accessNode.value = mapNodeFromApi(updated)
}

async function toggleColumnMenu() {
  columnMenuOpen.value = !columnMenuOpen.value
  if (columnMenuOpen.value && columnTriggerRef.value) {
    await nextTick()
    const rect = columnTriggerRef.value.getBoundingClientRect()
    const width = 176
    columnMenuStyle.value = {
      top: `${rect.bottom + 4}px`,
      left: `${Math.max(8, Math.min(window.innerWidth - width - 8, rect.right - width))}px`,
      width: `${width}px`,
    }
  }
}

function onPointerDown(event) {
  if (
    columnMenuOpen.value
    && !columnTriggerRef.value?.contains(event.target)
    && !columnMenuRef.value?.contains(event.target)
  ) {
    columnMenuOpen.value = false
  }
}

onMounted(() => {
  window.addEventListener('pointerdown', onPointerDown)
  if (window.matchMedia('(max-width: 639px)').matches) viewMode.value = 'card'
  fetchNodes()
})

onBeforeUnmount(() => {
  window.removeEventListener('pointerdown', onPointerDown)
  if (toastTimer) window.clearTimeout(toastTimer)
})
</script>

<template>
  <div class="flex min-h-full flex-col bg-[#f8fafc] tabular-nums dark:bg-[#0d1211] xl:h-full xl:overflow-hidden">
    <ConsolePageHeader
      title="节点清单"
      description="统一管理 VPS 与 NAS 节点的身份接入、资源能力角色、高级节点标记与实时心跳状态。"
    >
      <template #badges>
        <span class="ui-status border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300">
          在线 {{ onlineNodes }} / {{ nodes.length }}
        </span>
      </template>

      <template #actions>
        <span v-if="lastSyncedAt" class="hidden whitespace-nowrap text-right text-xs text-gray-500 xl:inline dark:text-gray-400">
          同步 {{ formatTimeOnly(lastSyncedAt) }}
        </span>

        <button
          type="button"
          role="switch"
          :aria-checked="batchMode"
          class="ui-button !min-h-0 h-9 gap-2 px-3 text-xs"
          @click="batchMode = !batchMode"
        >
          <UiIcon name="fact_check" class="h-4 w-4 text-gray-500" />
          <span class="hidden sm:inline">批量操作</span>
          <span class="relative h-4 w-7 rounded-full transition-colors" :class="batchMode ? 'bg-emerald-600' : 'bg-gray-300 dark:bg-white/20'">
            <span class="absolute top-0.5 h-3 w-3 rounded-full bg-white shadow-sm transition-all" :class="batchMode ? 'left-3.5' : 'left-0.5'"></span>
          </span>
        </button>

        <button
          type="button"
          role="switch"
          :aria-checked="tagMode"
          class="ui-button hidden !min-h-0 h-9 gap-2 px-3 text-xs sm:inline-flex"
          @click="tagMode = !tagMode"
        >
          <UiIcon name="difference" class="h-4 w-4 text-gray-500" />
          <span>标签模式</span>
          <span class="relative h-4 w-7 rounded-full transition-colors" :class="tagMode ? 'bg-emerald-600' : 'bg-gray-300 dark:bg-white/20'">
            <span class="absolute top-0.5 h-3 w-3 rounded-full bg-white shadow-sm transition-all" :class="tagMode ? 'left-3.5' : 'left-0.5'"></span>
          </span>
        </button>

        <button
          type="button"
          class="ui-primary-button !min-h-0 h-9 px-3 text-xs"
          @click="openAddModal"
        >
          <UiIcon name="add" class="h-4 w-4" />添加节点
        </button>

        <button
          type="button"
          class="ui-button !min-h-0 h-9 px-3 text-xs"
          :disabled="loadingNodes"
          @click="fetchNodes"
        >
          <RefreshOutline class="h-4 w-4" :class="loadingNodes ? 'animate-spin' : ''" />手动同步
        </button>

        <RowActionMenu button-class="!min-h-0 h-9 w-9" v-slot="{ close }">
          <button class="ui-menu-item" @click="close(); sortById = !sortById">
            <UiIcon name="swap_vert" class="h-4 w-4" />{{ sortById ? '按名称排序' : '按 ID 排序' }}
          </button>
          <button class="ui-menu-item" :disabled="batchUpdating" @click="close(); joinAllPrivateNetwork()">
            <UiIcon name="shield" class="h-4 w-4" />全部加入内网
          </button>
          <button class="ui-menu-item" @click="close(); sensitiveVisible = !sensitiveVisible">
            <UiIcon :name="sensitiveVisible ? 'key' : 'eye'" class="h-4 w-4" />{{ sensitiveVisible ? '隐藏敏感信息' : '显示敏感信息' }}
          </button>
        </RowActionMenu>
      </template>
    </ConsolePageHeader>

    <main class="mx-auto flex w-full max-w-[1520px] flex-1 flex-col gap-4 px-4 py-4 sm:px-5 xl:min-h-0 xl:overflow-hidden">
      <div
        v-if="loadError"
        class="flex shrink-0 items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
        role="alert"
      >
        <span class="flex min-w-0 items-center gap-2">
          <WarningOutline class="h-4 w-4 shrink-0" />
          <span class="truncate">{{ loadError }}</span>
        </span>
        <button type="button" class="ui-icon-button h-7 w-7" aria-label="关闭提示" @click="loadError = ''">
          <CloseOutline class="h-3.5 w-3.5" />
        </button>
      </div>

      <!-- Unified 4-StatCard KPI Row -->
      <section class="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4" aria-label="节点清单摘要">
        <StatCard
          title="纳管节点"
          :value="nodes.length"
          icon="server"
          :subtitle="`覆盖 ${regions.length} 个地理区域`"
        />
        <StatCard
          title="在线健康"
          :value="onlineNodes"
          icon="cloud_done"
          :subtitle="`已停用 ${disabledNodes} 台`"
        />
        <StatCard
          title="异常 / 离线"
          :value="attentionNodes"
          icon="warning"
          :subtitle="attentionNodes ? '建议检查心跳与网络连通性' : '当前无异常告警节点'"
        />
        <StatCard
          title="待安装 / 审批"
          :value="draftNodes"
          icon="key"
          subtitle="一键生成注册命令快速纳管"
        />
      </section>

      <!-- Main Height-Capped Panel -->
      <section class="ui-panel flex max-h-[600px] min-h-[360px] flex-1 flex-col overflow-hidden xl:max-h-none xl:min-h-0" aria-label="节点数据">
        <!-- Batch Selection Bar -->
        <div
          v-if="batchMode && selectedNodeIds.length"
          class="flex shrink-0 flex-wrap items-center gap-2 border-b border-emerald-200 bg-emerald-50 px-4 py-2 text-xs text-emerald-800 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-300"
        >
          <span class="mr-1 font-semibold">已选择 {{ selectedNodeIds.length }} 项</span>
          <button type="button" class="ui-button !min-h-0 h-7 px-2.5 text-xs" :disabled="batchUpdating" @click="batchJoinPrivateNetwork"><UiIcon name="shield" class="h-3.5 w-3.5" />加入内网</button>
          <button type="button" class="ui-button !min-h-0 h-7 px-2.5 text-xs" :disabled="batchUpdating" @click="batchSetStatus('healthy')"><UiIcon name="play" class="h-3.5 w-3.5" />启用</button>
          <button type="button" class="ui-button !min-h-0 h-7 px-2.5 text-xs" :disabled="batchUpdating" @click="batchSetStatus('disabled')"><UiIcon name="pause" class="h-3.5 w-3.5" />停用</button>
          <button type="button" class="ui-button !min-h-0 h-7 px-2.5 text-xs text-red-600 dark:text-red-300" :disabled="batchUpdating" @click="requestDelete(nodes.filter((node) => selectedNodeIds.includes(node.nodeId)))"><UiIcon name="delete" class="h-3.5 w-3.5" />删除</button>
          <button type="button" class="ml-auto text-xs underline" @click="selectedNodeIds = []">清除选择</button>
        </div>

        <!-- Unified h-8 Filter Toolbar -->
        <div class="flex shrink-0 flex-wrap items-center gap-2 border-b border-gray-200 px-4 py-2.5 dark:border-white/10">
          <div class="relative w-full sm:w-60">
            <SearchOutline class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
            <input
              v-model="searchQuery"
              class="ui-input !min-h-0 h-8 w-full pl-8 pr-7 text-xs"
              placeholder="搜索名称 / ID / IP / 备注…"
              aria-label="筛选节点"
            />
            <button
              v-if="searchQuery"
              type="button"
              class="absolute right-1.5 top-1/2 flex h-5 w-5 -translate-y-1/2 items-center justify-center rounded text-gray-400 hover:bg-gray-100 dark:hover:bg-white/10"
              aria-label="清空搜索"
              @click="searchQuery = ''"
            >
              <CloseOutline class="h-3.5 w-3.5" />
            </button>
          </div>

          <FilterPopover v-model="statusFilter" title="状态" :options="statusFilterOptions" />
          <FilterPopover v-model="typeFilter" title="类型" :options="typeFilterOptions" />
          <FilterPopover v-model="regionFilter" title="地区" :options="regionFilterOptions" show-flags />

          <button v-if="hasFilters" type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" @click="resetFilters">
            清空筛选
          </button>

          <div class="ml-auto flex items-center gap-1.5">
            <span class="hidden pr-1 text-xs text-gray-500 lg:inline dark:text-gray-400">
              匹配 {{ filteredNodes.length }} / {{ nodes.length }} 台
            </span>

            <button
              type="button"
              class="ui-icon-button h-8 w-8"
              :title="sensitiveVisible ? '隐藏敏感信息' : '显示敏感信息'"
              :aria-label="sensitiveVisible ? '隐藏敏感信息' : '显示敏感信息'"
              @click="sensitiveVisible = !sensitiveVisible"
            >
              <UiIcon :name="sensitiveVisible ? 'eye' : 'key'" class="h-4 w-4" />
            </button>

            <button
              v-if="viewMode === 'table'"
              ref="columnTriggerRef"
              type="button"
              class="ui-icon-button h-8 w-8"
              title="配置显示列"
              aria-label="配置显示列"
              @click="toggleColumnMenu"
            >
              <UiIcon name="grid" class="h-4 w-4" />
            </button>

            <div class="inline-flex h-8 items-center rounded-md border border-gray-200 bg-gray-50 p-0.5 dark:border-white/15 dark:bg-white/[0.04]">
              <button
                type="button"
                class="flex h-7 w-7 items-center justify-center rounded text-gray-500 transition-colors"
                :class="viewMode === 'card' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white' : 'hover:text-gray-800 dark:hover:text-gray-200'"
                title="卡片模式"
                aria-label="卡片模式"
                @click="viewMode = 'card'"
              >
                <UiIcon name="grid" class="h-4 w-4" />
              </button>
              <button
                type="button"
                class="flex h-7 w-7 items-center justify-center rounded text-gray-500 transition-colors"
                :class="viewMode === 'table' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white' : 'hover:text-gray-800 dark:hover:text-gray-200'"
                title="表格模式"
                aria-label="表格模式"
                @click="viewMode = 'table'"
              >
                <UiIcon name="list" class="h-4 w-4" />
              </button>
            </div>
          </div>
        </div>

        <div v-if="loadingNodes && !nodes.length" class="flex flex-1 items-center justify-center text-xs text-gray-500">
          <UiIcon name="progress_activity" class="mr-2 h-4 w-4 animate-spin" />正在加载节点…
        </div>
        <div v-else-if="!filteredNodes.length" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center">
          <UiIcon name="inbox" class="h-7 w-7 text-gray-400" />
          <p class="mt-2 text-sm font-semibold text-gray-700 dark:text-gray-200">没有匹配节点</p>
          <p class="mt-1 text-xs text-gray-500">调整筛选条件，或添加新的节点。</p>
          <button v-if="hasFilters" type="button" class="ui-button mt-3 min-h-8 px-3 text-xs" @click="resetFilters">清空筛选</button>
        </div>

        <!-- Table View -->
        <div v-else-if="viewMode === 'table'" class="min-h-0 flex-1 overflow-auto [scrollbar-gutter:stable]">
          <table class="w-full min-w-[960px] table-fixed text-left text-xs xl:min-w-0">
            <thead class="ui-table-head sticky top-0 z-20 bg-gray-50 dark:bg-[#192220]">
              <tr>
                <th v-if="batchMode" class="w-9 px-3 py-2.5"><input type="checkbox" :checked="allPageSelected" @change="togglePage" /></th>
                <th v-if="visibleColumns.id" class="w-12 px-3 py-2.5">ID</th>
                <th class="w-48 px-3 py-2.5">名称 / 地址</th>
                <th v-if="visibleColumns.type" class="w-20 px-3 py-2.5">类型</th>
                <th class="w-24 px-3 py-2.5">状态</th>
                <th v-if="visibleColumns.capabilities" class="w-36 px-3 py-2.5">资源能力</th>
                <th v-if="visibleColumns.region" class="w-36 px-3 py-2.5">地区 / 角色</th>
                <th v-if="visibleColumns.priority" class="w-28 px-3 py-2.5 text-center">高级节点</th>
                <th v-if="visibleColumns.response" class="w-20 px-3 py-2.5">响应</th>
                <th v-if="visibleColumns.heartbeat" class="w-24 px-3 py-2.5">最近探测</th>
                <th class="sticky right-0 z-10 w-32 border-l border-gray-200 bg-gray-50 px-3 py-2.5 text-center dark:border-white/10 dark:bg-[#192220]">操作</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-gray-100 dark:divide-white/[0.06]">
              <tr
                v-for="node in pagedNodes"
                :key="node.nodeId"
                class="group h-14 cursor-pointer transition-colors hover:bg-gray-50 dark:hover:bg-white/[0.025]"
                :class="[{ 'bg-blue-50/60 dark:bg-white/[0.05]': selectedNodeIds.includes(node.nodeId), 'opacity-60': node.statusVariant === 'disabled' }]"
                @click="openNode(node)"
              >
                <td v-if="batchMode" class="px-3 py-2" @click.stop><input type="checkbox" :checked="selectedNodeIds.includes(node.nodeId)" @change="toggleNode(node.nodeId)" /></td>
                <td v-if="visibleColumns.id" class="px-3 py-2"><span class="rounded border border-gray-200 bg-gray-50 px-1.5 py-0.5 text-xs text-gray-600 dark:border-white/10 dark:bg-white/[0.04] dark:text-gray-300">{{ sensitiveVisible ? node.id : '••' }}</span></td>
                <td class="px-3 py-2">
                  <div class="min-w-0">
                    <div class="flex min-w-0 items-center gap-2">
                      <button class="truncate text-left text-[13px] font-medium text-gray-950 hover:underline dark:text-white" @click.stop="editNode(node)">{{ sensitiveVisible ? node.name : '••••••' }}</button>
                      <span v-if="node.version" class="shrink-0 rounded border border-gray-200 px-1.5 py-0.5 text-[10px] text-gray-500 dark:border-white/10">{{ node.version }}</span>
                    </div>
                    <p class="mt-0.5 truncate text-[11px] text-gray-500">
                      <span>{{ sensitiveVisible ? (node.ip || node.nodeId) : '••••••••' }}</span>
                      <span v-if="node.note" class="text-gray-400"> · {{ sensitiveVisible ? node.note : '••••' }}</span>
                    </p>
                  </div>
                </td>
                <td v-if="visibleColumns.type" class="px-3 py-2"><span class="flex min-w-0 items-center gap-2" :title="nodeTypeMeta(node).detail"><img :src="nodeTypeMeta(node).iconUrl" alt="" class="h-5 w-5 shrink-0" /><span class="truncate font-medium text-gray-800 dark:text-gray-100">{{ nodeTypeMeta(node).label }}</span></span></td>
                <td class="px-3 py-2">
                  <span class="ui-status whitespace-nowrap" :class="node.statusBadgeClass"><span class="h-1.5 w-1.5 rounded-full bg-current opacity-75"></span>{{ node.statusLabel }}</span>
                </td>
                <td v-if="visibleColumns.capabilities" class="px-3 py-2">
                  <div class="flex min-w-0 items-center gap-1 overflow-hidden">
                    <span v-for="type in node.resourceTypes.slice(0, 3)" :key="type" class="shrink-0 rounded border border-gray-200 bg-gray-50 px-1.5 py-0.5 text-[11px] text-gray-600 dark:border-white/10 dark:bg-white/[0.04] dark:text-gray-300">{{ resourceLabelMap[type] || type }}</span>
                    <span v-if="node.resourceTypes.length > 3" class="shrink-0 text-gray-400">+{{ node.resourceTypes.length - 3 }}</span>
                    <span v-if="!node.resourceTypes.length" class="text-gray-400">—</span>
                  </div>
                </td>
                <td v-if="visibleColumns.region" class="px-3 py-2">
                  <div class="flex min-w-0 flex-wrap items-center gap-1">
                    <span class="rounded border border-blue-200 bg-blue-50 px-1.5 py-0.5 text-[11px] font-medium text-blue-700 dark:border-blue-500/25 dark:bg-blue-500/10 dark:text-blue-300"><RegionFlag :region="node.region" /></span>
                    <span v-if="node.policyTierMeta" class="rounded border px-1.5 py-0.5 text-[10px] font-semibold" :class="node.policyTierMeta.badgeClass">{{ node.policyTierMeta.code }}</span>
                    <span v-if="node.isUnlimitedTraffic" class="rounded border border-emerald-200 bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/15 dark:text-emerald-300">无限流量</span>
                    <span v-if="node.egressRestriction" :title="node.egressRestriction.reason" class="rounded bg-amber-100 px-1.5 py-0.5 text-[11px] text-amber-800 dark:bg-amber-900/40 dark:text-amber-200">禁数据出口</span>
                    <span v-for="role in node.roleTags.filter((item) => item !== 'worker').slice(0, 2)" :key="role" class="max-w-20 truncate rounded border border-gray-200 bg-gray-50 px-1.5 py-0.5 text-[11px] text-gray-600 dark:border-white/10 dark:bg-white/[0.04] dark:text-gray-300">{{ role }}</span>
                  </div>
                </td>
                <td v-if="visibleColumns.priority" class="px-3 py-2 text-center" @click.stop>
                  <button
                    type="button"
                    role="switch"
                    :aria-checked="isPremiumNode(node)"
                    :disabled="updatingPriorityIds.includes(node.nodeId)"
                    class="premium-badge-btn inline-flex h-7 min-w-[92px] items-center justify-center gap-1.5 whitespace-nowrap rounded-md px-2.5 text-xs font-semibold transition-all disabled:opacity-60"
                    :class="isPremiumNode(node) ? 'is-premium' : 'is-normal'"
                    :title="isPremiumNode(node) ? '点击取消高级节点（恢复常规调度）' : '点击设为高级节点（常规同步与 relay-v2 默认不使用）'"
                    @click="togglePremiumNode(node)"
                  >
                    <svg class="h-3.5 w-3.5 shrink-0" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
                      <path v-if="isPremiumNode(node)" d="M8 0.8L9.85 6.15L15.2 8L9.85 9.85L8 15.2L6.15 9.85L0.8 8L6.15 6.15L8 0.8Z" />
                      <path v-else d="M8 2L9.45 6.55L14 8L9.45 9.45L8 14L6.55 9.45L2 8L6.55 6.55L8 2Z" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round" />
                    </svg>
                    <span>{{ updatingPriorityIds.includes(node.nodeId) ? '切换中…' : (isPremiumNode(node) ? '高级节点' : '普通节点') }}</span>
                  </button>
                </td>
                <td v-if="visibleColumns.response" class="px-3 py-2"><span class="ui-status whitespace-nowrap" :class="responseClass(node)">{{ node.rtt == null ? '—' : `${node.rtt} ms` }}</span></td>
                <td v-if="visibleColumns.heartbeat" class="px-3 py-2"><span class="whitespace-nowrap font-medium text-gray-600 dark:text-gray-200">{{ formatLastSeen(node.lastHeartbeatAt) }}</span></td>
                <td class="sticky right-0 border-l border-gray-200 bg-white px-3 py-2 group-hover:bg-gray-50 dark:border-white/10 dark:bg-[#151d1b] dark:group-hover:bg-[#18211f]" @click.stop>
                  <div class="flex items-center justify-center gap-1">
                    <button type="button" class="ui-icon-button h-7 w-7 border-transparent bg-transparent" title="编辑" @click="editNode(node)"><UiIcon name="edit" class="h-4 w-4" /></button>
                    <button type="button" class="ui-icon-button h-7 w-7 border-transparent bg-transparent" :disabled="copyingInstallIds.includes(node.nodeId)" :title="copiedInstallIds.includes(node.nodeId) ? '已复制' : '复制重新配置命令'" @click="copyInstallCommand(node)"><UiIcon :name="copiedInstallIds.includes(node.nodeId) ? 'check' : 'content_copy'" class="h-4 w-4" :class="copiedInstallIds.includes(node.nodeId) ? 'text-emerald-600 dark:text-emerald-300' : ''" /></button>
                    <button type="button" class="ui-icon-button h-7 w-7 border-transparent bg-transparent" :class="node.statusVariant === 'disabled' ? 'text-emerald-600 dark:text-emerald-300' : 'text-red-600 dark:text-red-300'" :disabled="togglingNodeIds.includes(node.nodeId)" :title="node.statusVariant === 'disabled' || node.statusVariant === 'draft' ? '启用' : '停用'" @click="toggleNodeStatus(node)"><UiIcon :name="node.statusVariant === 'disabled' ? 'play' : 'pause'" class="h-4 w-4" /></button>
                    <RowActionMenu button-class="h-7 w-7 border-transparent bg-transparent" v-slot="{ close }">
                      <button class="ui-menu-item" @click="close(); openNode(node)"><UiIcon name="eye" class="h-4 w-4" />查看详情</button>
                      <button class="ui-menu-item" @click="close(); openAccess(node)"><UiIcon name="terminal" class="h-4 w-4" />节点接入</button>
                      <button class="ui-menu-item" @click="close(); openCapabilities(node)"><UiIcon name="memory" class="h-4 w-4" />管理能力</button>
                      <button class="ui-menu-item text-red-600 dark:text-red-300" @click="close(); requestDelete([node])"><UiIcon name="delete" class="h-4 w-4" />删除节点</button>
                    </RowActionMenu>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- Card View -->
        <div v-else class="min-h-0 flex-1 overflow-y-auto p-4 [scrollbar-gutter:stable]">
          <div class="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
            <article
              v-for="node in pagedNodes"
              :key="node.nodeId"
              class="flex min-h-[180px] min-w-0 cursor-pointer flex-col rounded-xl border border-gray-200 bg-white p-3.5 transition-colors hover:border-gray-300 dark:border-white/10 dark:bg-[#151b1a] dark:hover:border-white/20"
              :class="{ 'opacity-65': node.statusVariant === 'disabled', 'ring-2 ring-blue-500/30': selectedNodeIds.includes(node.nodeId) }"
              @click="openNode(node)"
            >
              <div class="flex min-w-0 items-center justify-between gap-2">
                <div class="flex min-w-0 items-center gap-2">
                  <input v-if="batchMode" type="checkbox" :checked="selectedNodeIds.includes(node.nodeId)" class="h-4 w-4 shrink-0" @click.stop @change="toggleNode(node.nodeId)" />
                  <img :src="nodeTypeMeta(node).iconUrl" alt="" class="h-5 w-5 shrink-0" />
                  <span class="truncate text-xs text-gray-600 dark:text-gray-300">{{ nodeTypeMeta(node).label }}</span>
                  <span v-if="node.egressRestriction" :title="node.egressRestriction.reason" class="shrink-0 rounded bg-amber-100 px-1 py-0.5 text-[10px] text-amber-800 dark:bg-amber-900/40 dark:text-amber-200">禁数据出口</span>
                  <span class="h-1.5 w-1.5 shrink-0 rounded-full" :class="node.statusDotClass" :title="node.statusLabel"></span>
                  <span class="truncate text-[11px] font-medium text-gray-500 dark:text-gray-400">{{ node.statusLabel }}</span>
                </div>
                <div class="flex shrink-0 items-center gap-0.5" @click.stop>
                  <button type="button" class="ui-icon-button h-7 w-7 border-transparent bg-transparent" title="查看节点详情" @click="openNode(node)"><UiIcon name="speed" class="h-4 w-4" /></button>
                  <button type="button" class="ui-icon-button h-7 w-7 border-transparent bg-transparent" :disabled="copyingInstallIds.includes(node.nodeId)" :title="copiedInstallIds.includes(node.nodeId) ? '已复制' : '复制重新配置命令'" @click="copyInstallCommand(node)"><UiIcon :name="copiedInstallIds.includes(node.nodeId) ? 'check' : 'content_copy'" class="h-4 w-4" :class="copiedInstallIds.includes(node.nodeId) ? 'text-emerald-600' : ''" /></button>
                  <button type="button" class="ui-icon-button h-7 w-7 border-transparent bg-transparent" :class="node.statusVariant === 'disabled' ? 'text-emerald-600' : 'text-red-500'" :disabled="togglingNodeIds.includes(node.nodeId) || node.statusVariant === 'draft'" :title="node.statusVariant === 'disabled' ? '启用节点' : '停用节点'" @click="toggleNodeStatus(node)"><UiIcon :name="node.statusVariant === 'disabled' ? 'play' : 'pause'" class="h-4 w-4" /></button>
                  <RowActionMenu button-class="h-7 w-7 border-transparent bg-transparent" v-slot="{ close }">
                    <button class="ui-menu-item" @click="close(); editNode(node)"><UiIcon name="edit" class="h-4 w-4" />编辑节点</button>
                    <button class="ui-menu-item" @click="close(); openAccess(node)"><UiIcon name="terminal" class="h-4 w-4" />节点接入</button>
                    <button class="ui-menu-item" @click="close(); openCapabilities(node)"><UiIcon name="memory" class="h-4 w-4" />管理能力</button>
                    <button class="ui-menu-item text-red-600 dark:text-red-300" @click="close(); requestDelete([node])"><UiIcon name="delete" class="h-4 w-4" />删除节点</button>
                  </RowActionMenu>
                </div>
              </div>

              <div class="mt-2.5 flex min-w-0 flex-1 flex-col items-stretch justify-between gap-3 sm:flex-row sm:items-start sm:gap-4">
                <div class="flex min-w-0 flex-1 flex-col gap-2.5 overflow-hidden">
                  <div class="min-w-0">
                    <p class="text-[11px] font-medium text-gray-400">#{{ sensitiveVisible ? node.id : '••' }}</p>
                    <button class="mt-0.5 block max-w-full truncate text-left text-sm font-semibold text-gray-950 hover:underline dark:text-white" @click.stop="editNode(node)">{{ sensitiveVisible ? node.name : '••••••' }}</button>
                    <p class="mt-0.5 truncate text-xs text-gray-500">{{ sensitiveVisible ? (node.note || node.ip || node.nodeId) : '••••••••' }}</p>
                  </div>
                  <div class="min-w-0">
                    <p class="mb-0.5 text-[11px] font-medium text-gray-400">资源配置</p>
                    <div class="flex min-w-0 items-center gap-2 text-xs text-gray-600 dark:text-gray-300"><span v-for="item in resourceSummary(node)" :key="item" class="truncate">{{ item }}</span></div>
                  </div>
                </div>
                <div class="grid w-full shrink-0 grid-cols-2 gap-x-3 gap-y-1 sm:w-[168px]">
                  <span class="text-[11px] font-medium text-gray-400">高级节点</span>
                  <span class="text-[11px] font-medium text-gray-400">可用带宽</span>
                  <button
                    type="button"
                    role="switch"
                    :aria-checked="isPremiumNode(node)"
                    :disabled="updatingPriorityIds.includes(node.nodeId)"
                    class="premium-badge-btn inline-flex h-7 w-full items-center justify-center gap-1 whitespace-nowrap rounded-md px-2 text-xs font-semibold transition-all disabled:opacity-60"
                    :class="isPremiumNode(node) ? 'is-premium' : 'is-normal'"
                    @click.stop="togglePremiumNode(node)"
                  >
                    <svg class="h-3.5 w-3.5 shrink-0" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
                      <path v-if="isPremiumNode(node)" d="M8 0.8L9.85 6.15L15.2 8L9.85 9.85L8 15.2L6.15 9.85L0.8 8L6.15 6.15L8 0.8Z" />
                      <path v-else d="M8 2L9.45 6.55L14 8L9.45 9.45L8 14L6.55 9.45L2 8L6.55 6.55L8 2Z" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round" />
                    </svg>
                    <span>{{ updatingPriorityIds.includes(node.nodeId) ? '切换中…' : (isPremiumNode(node) ? '高级节点' : '普通节点') }}</span>
                  </button>
                  <span class="flex h-7 items-center justify-center whitespace-nowrap rounded-full border border-gray-200 px-2 text-xs dark:border-white/10">{{ node.bandwidth ? `${node.bandwidth}M` : '—' }}</span>
                  <span class="mt-1 text-[11px] font-medium text-gray-400">响应</span>
                  <span class="mt-1 text-[11px] font-medium text-gray-400">最近探测</span>
                  <span class="truncate text-xs font-semibold" :class="responseTextClass(node)">{{ node.rtt == null ? '—' : `${node.rtt} ms` }}</span>
                  <span class="truncate text-xs text-gray-600 dark:text-gray-300">{{ formatLastSeen(node.lastHeartbeatAt) }}</span>
                </div>
              </div>

              <div class="mt-2.5 flex min-h-5 flex-wrap items-center gap-x-3 gap-y-1 text-xs">
                <span v-if="node.installStatus" class="font-medium" :class="node.installStatus === 'success' ? 'text-emerald-600 dark:text-emerald-400' : 'text-red-600 dark:text-red-400'">安装{{ node.installStatus === 'success' ? '成功' : '失败' }}</span>
                <span class="font-medium text-blue-600 dark:text-blue-400"><RegionFlag :region="node.region" /></span>
                <span v-if="node.policyTierMeta" class="rounded border px-1.5 py-0.5 text-[10px] font-semibold" :class="node.policyTierMeta.badgeClass">{{ node.policyTierMeta.code }}</span>
                <span v-if="node.isUnlimitedTraffic" class="rounded border border-emerald-200 bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/15 dark:text-emerald-300">无限流量</span>
                <span v-for="role in cardRoleTags(node).slice(0, tagMode ? 3 : 1)" :key="role" class="font-medium text-amber-600 dark:text-amber-400">{{ role }}</span>
                <span v-for="type in node.resourceTypes.slice(0, tagMode ? 5 : 3)" :key="type" class="font-medium" :class="capabilityTone(type)">{{ resourceLabelMap[type] || type }}</span>
                <span v-if="tagMode && node.version" class="text-gray-400">{{ node.version }}</span>
              </div>
            </article>
          </div>
        </div>

        <PaginationBar
          :total="filteredNodes.length"
          :page="page"
          :page-size="pageSize"
          :page-sizes="NODE_PAGE_SIZES"
          @update:page="page = $event"
          @update:page-size="pageSize = $event; page = 1"
        />
      </section>
    </main>

    <!-- Teleported Column Visibility Menu -->
    <Teleport to="body">
      <div
        v-if="columnMenuOpen"
        ref="columnMenuRef"
        class="fixed z-[130] rounded-lg border border-gray-200 bg-white p-2 text-xs shadow-xl dark:border-white/15 dark:bg-[#151d1b]"
        :style="columnMenuStyle"
      >
        <p class="px-2 pb-1.5 text-[11px] font-semibold text-gray-400">表格显示列</p>
        <label
          v-for="column in columnOptions"
          :key="column.key"
          class="flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-gray-700 hover:bg-gray-100 dark:text-gray-200 dark:hover:bg-white/[0.06]"
        >
          <input v-model="visibleColumns[column.key]" type="checkbox" class="rounded" />
          <span>{{ column.label }}</span>
        </label>
      </div>
    </Teleport>

    <NodeModal v-if="showAddModal" :mode="editingNode ? 'edit' : 'create'" :formData="formData" :saving="savingNode" :error="modalError" @close="closeModal" @save="saveNode" @access="openAccessFromEditor" />
    <KomariNodeDetailDialog v-if="detailNode" :node="detailNode" :loading="detailNodeLoading" @close="closeNodeDetail" @edit="handleDetailEdit" @access="handleDetailAccess" />
    <NodeAccessDialog v-if="accessNode" :node="accessNode" :title="accessDialogMode === 'created' ? '节点创建成功' : '节点对接'" :description="accessDialogMode === 'created' ? '在新节点上执行下面的一键命令，完成安装后等待首次心跳。' : '节点 Token、控制面地址和安装命令。'" @close="accessNode = null" @token-updated="handleAccessTokenUpdated" @node-updated="handleAccessNodeUpdated" />

    <ConfirmDialog
      v-if="deleteTargets.length"
      title="删除节点"
      :message="deleteTargets.length === 1 ? `确认删除“${deleteTargets[0].name}”？关联资源池成员和能力记录也会删除。` : `确认删除选中的 ${deleteTargets.length} 个节点？关联成员和能力记录也会删除。`"
      :confirm-text="deletingNodes ? '删除中…' : '确认删除'"
      type="danger"
      @confirm="confirmDelete"
      @cancel="deleteTargets = []"
    />

    <ConfirmDialog
      v-if="confirmAction"
      :title="confirmAction.title"
      :message="confirmAction.message"
      :confirm-text="confirmBusy ? '处理中…' : confirmAction.confirmText"
      :type="confirmAction.type"
      @confirm="runConfirmAction"
      @cancel="!confirmBusy && (confirmAction = null)"
    />

    <div
      v-if="toast"
      role="status"
      class="fixed bottom-20 right-6 z-[85] flex items-center gap-2 rounded-lg border px-3.5 py-2.5 text-xs font-medium shadow-lg"
      :class="toast.tone === 'warning'
        ? 'border-amber-200 bg-white text-amber-800 dark:border-amber-500/30 dark:bg-[#151d1b] dark:text-amber-300'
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
