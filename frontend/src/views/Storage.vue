<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  CheckmarkCircleOutline,
  CloseOutline,
  CopyOutline,
  RefreshOutline,
  SearchOutline,
  ShieldCheckmarkOutline,
  WarningOutline,
} from '@vicons/ionicons5'
import {
  createStorageConnector,
  deleteStorageConnector,
  getFileManifest,
  getStorageBackend,
  getStorageOverview,
  grantFileNodeAccess,
  listFileProviders,
  listNodes,
  listStorageConnectors,
  revokeFileNodeAccess,
  testStorageConnector,
  updateStorageConnector,
} from '@/api/nodes'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import ConsolePageHeader from '@/components/ConsolePageHeader.vue'
import PaginationBar from '@/components/PaginationBar.vue'
import SelectMenu from '@/components/SelectMenu.vue'
import StatCard from '@/components/StatCard.vue'
import {
  copyToClipboard,
  formatApiError,
  formatBandwidthMbps,
  formatBytes,
  formatDateTime,
  formatLatencyMs,
  formatTimeOnly,
} from '@/utils/nodeDisplay'
import { nodeColor, setKnownNodes } from '@/utils/nodeColors'

const activeTab = ref('overview') // overview | connectors
const toast = ref(null)
const copiedKey = ref('')
const lastSyncedAt = ref('')

let toastTimer = null

/* ---------------- Tab 1: Objects & Replicas ---------------- */
const overviewLoading = ref(false)
const overviewInitialLoaded = ref(false)
const overviewError = ref('')
const overviewLimit = ref(50)
const overview = ref({ metrics: {}, files: [] })
const storageBackend = ref({
  backend: 'internal',
  mode: 'unassigned',
  configured: false,
  credential_encryption_configured: false,
  endpoint_url: null,
  bucket: null,
  region: null,
  device_id: null,
  device_label: null,
  min_replicas: 2,
  api: 'internal',
})

const objectSearch = ref('')
const objectStateFilter = ref('all') // all | replicated | single_replica | missing
const objectNodeFilter = ref('all')
const objectPage = ref(1)
const objectPageSize = ref(8)
const PAGE_SIZES = [8, 12, 20, 50]

// Object detail & ACL side drawer
const selectedFileHash = ref('')
const detailLoading = ref(false)
const detailError = ref('')
const selectedManifest = ref(null)
const selectedProviders = ref([])
const accessPolicy = ref(null)
const accessSavingNodeId = ref('')
const accessError = ref('')
const accessConsumerId = ref('')
const providersCache = ref({})
const manifestsCache = ref({})

/* ---------------- Tab 2: External Storage Connectors ---------------- */
const connectorsLoading = ref(false)
const connectorsInitialLoaded = ref(false)
const connectorsError = ref('')
const connectors = ref([])
const nodes = ref([])
const connectorSearch = ref('')
const connectorStatusFilter = ref('all') // all | healthy | unhealthy | unknown | disabled
const connectorKindFilter = ref('all') // all | webdav | s3 | http
const connectorNodeFilter = ref('all') // all | __direct__ | <node_id>
const connectorPage = ref(1)
const connectorPageSize = ref(8)

const selectedConnectorId = ref('')
const testingConnectorId = ref('')
const togglingConnectorId = ref('')
const testResultById = ref({})

const showConnectorModal = ref(false)
const editingConnector = ref(null)
const savingConnector = ref(false)
const formError = ref('')
const credentialMode = ref('replace')
const authType = ref('none')
const connectorForm = ref(emptyConnectorForm())
const credentialForm = ref(emptyCredentialForm())
const deleteTarget = ref(null)
const deletingConnector = ref(false)

/* ---------------- Static Options ---------------- */
const LIMIT_OPTIONS = [
  { value: 20, label: '拉取近 20 条' },
  { value: 50, label: '拉取近 50 条' },
  { value: 100, label: '拉取近 100 条' },
  { value: 200, label: '拉取近 200 条' },
]

const OBJECT_STATE_TABS = [
  { key: 'all', label: '全部' },
  { key: 'replicated', label: '多副本' },
  { key: 'single_replica', label: '单副本' },
  { key: 'missing', label: '缺失' },
]

const CONNECTOR_STATUS_TABS = [
  { key: 'all', label: '全部' },
  { key: 'healthy', label: '健康' },
  { key: 'unhealthy', label: '异常' },
  { key: 'unknown', label: '未测试' },
  { key: 'disabled', label: '已停用' },
]

const CONNECTOR_KIND_FILTER_OPTIONS = [
  { value: 'all', label: '全部协议' },
  { value: 'webdav', label: 'WebDAV' },
  { value: 's3', label: 'S3 兼容' },
  { value: 'http', label: 'HTTP 只读源' },
]

const CONNECTOR_KIND_FORM_OPTIONS = [
  { value: 'webdav', label: 'WebDAV（NAS / Alist / Nextcloud）' },
  { value: 's3', label: 'S3 兼容（Garage / MinIO / R2 / AWS）' },
  { value: 'http', label: 'HTTP / HTTPS 静态源' },
]

const CREDENTIAL_MODE_OPTIONS = [
  { value: 'preserve', label: '保持现有凭据' },
  { value: 'replace', label: '替换凭据' },
  { value: 'clear', label: '清除凭据' },
]

const AUTH_TYPE_OPTIONS = computed(() => (
  connectorForm.value.kind === 's3'
    ? [
        { value: 's3_keys', label: 'Access Key / Secret Key' },
        { value: 'none', label: '免密 / 环境角色（IAM）' },
      ]
    : [
        { value: 'none', label: '无认证（公开或内网免密）' },
        { value: 'basic', label: 'Basic Auth（账号密码）' },
        { value: 'bearer', label: 'Bearer Token（令牌）' },
      ]
))

const PROBE_ERROR_LABELS = {
  credential_key_unavailable: '服务端未配置凭据加密密钥（CP_STORAGE_CREDENTIAL_KEY）',
  credentials_unreadable: '已存凭据无法用当前密钥解密，请重新录入凭据',
  configuration_error: '连接器配置参数不完整或无效',
  connector_disabled: '连接器已停用，请启用后再探测',
  timeout: '连接探测超时，请检查目标存储可达性与防火墙',
  auth_failed: '认证失败（HTTP 401/403），请核对账号密码或 Access Key',
  not_found: '目标路径或 Bucket 不存在（HTTP 404）',
  tls_error: 'TLS 证书校验失败，请检查证书链或按需关闭严格校验',
  dns_error: '域名解析失败，请核对端点主机名',
  connection_failed: '网络连接被拒绝或不可达',
}

/* ---------------- Computed State ---------------- */
const metrics = computed(() => overview.value.metrics || {})
const files = computed(() => overview.value.files || [])
const coveragePercent = computed(() => Math.round(Number(metrics.value.backup_coverage || 0) * 100))

const backendLabel = computed(() => ({
  garage: 'Garage',
  seaweedfs: 'SeaweedFS',
  minio: 'MinIO',
  s3: 'S3',
  internal: 'Internal',
})[storageBackend.value.backend] || storageBackend.value.backend || 'Internal')

const backendTarget = computed(() => (
  storageBackend.value.device_label
  || storageBackend.value.device_id
  || storageBackend.value.endpoint_url
  || '节点分布式仓库'
))

const nodeById = computed(() => new Map(nodes.value.map((node) => [node.node_id, node])))

const objectProviderOptions = computed(() => {
  const providerIds = new Set()
  for (const file of files.value) {
    for (const id of file.provider_ids || []) {
      if (id) providerIds.add(id)
    }
  }
  return [
    { value: 'all', label: '全部持有节点' },
    ...[...providerIds].map((id) => ({ value: id, label: nodeShortLabel(id) })),
  ]
})

const objectStateTabCounts = computed(() => {
  const counts = { all: 0, replicated: 0, single_replica: 0, missing: 0 }
  for (const file of files.value) {
    if (objectNodeFilter.value !== 'all' && !(file.provider_ids || []).includes(objectNodeFilter.value)) continue
    counts.all += 1
    if (file.backup_state in counts) counts[file.backup_state] += 1
  }
  return counts
})

const hasActiveObjectFilters = computed(() => Boolean(
  objectStateFilter.value !== 'all'
  || objectNodeFilter.value !== 'all'
  || objectSearch.value.trim(),
))

const visibleFiles = computed(() => {
  const query = objectSearch.value.trim().toLowerCase()
  return files.value.filter((file) => {
    if (objectNodeFilter.value !== 'all' && !(file.provider_ids || []).includes(objectNodeFilter.value)) return false
    if (objectStateFilter.value !== 'all' && file.backup_state !== objectStateFilter.value) return false
    if (!query) return true
    const providerNames = (file.provider_ids || []).map((id) => `${id} ${nodeShortLabel(id)}`).join(' ')
    return [file.file_name, file.content_hash, providerNames]
      .some((value) => String(value || '').toLowerCase().includes(query))
  })
})

const objectPageCount = computed(() => Math.max(1, Math.ceil(visibleFiles.value.length / objectPageSize.value)))
const paginatedFiles = computed(() => {
  const safePage = Math.min(objectPage.value, objectPageCount.value)
  const start = (safePage - 1) * objectPageSize.value
  return visibleFiles.value.slice(start, start + objectPageSize.value)
})

const selectedFile = computed(() => (
  visibleFiles.value.find((item) => item.content_hash === selectedFileHash.value) || null
))

const allowedNodeIds = computed(() => (accessPolicy.value?.allowed_principals || [])
  .filter((principal) => principal.startsWith('node:'))
  .map((principal) => principal.slice(5)))

const grantableNodeOptions = computed(() => nodes.value
  .filter((node) => (
    !allowedNodeIds.value.includes(node.node_id)
    && `node:${node.node_id}` !== accessPolicy.value?.owner_principal
  ))
  .map((node) => ({
    value: node.node_id,
    label: `${node.name || node.node_id} · ${node.region || '未设置区域'}`,
  })))

const isGrantingCurrentNode = computed(() => Boolean(
  accessSavingNodeId.value && accessSavingNodeId.value === accessConsumerId.value,
))

/* ---------------- Connector Computed State ---------------- */
const connectorNodeFilterOptions = computed(() => [
  { value: 'all', label: '全部绑定方式' },
  { value: '__direct__', label: '控制面直连' },
  ...nodes.value.map((node) => ({ value: node.node_id, label: node.name || node.node_id })),
])

const connectorFormNodeOptions = computed(() => [
  { value: '', label: '控制面直连（不绑定单节点）' },
  ...nodes.value.map((node) => ({
    value: node.node_id,
    label: `${node.name || node.node_id} · ${node.region || '未设置区域'}`,
  })),
])

function effectiveConnectorStatus(connector) {
  if (!connector?.enabled) return 'disabled'
  return connector.status || 'unknown'
}

const connectorStatusTabCounts = computed(() => {
  const counts = { all: 0, healthy: 0, unhealthy: 0, unknown: 0, disabled: 0 }
  for (const item of connectors.value) {
    if (connectorKindFilter.value !== 'all' && item.kind !== connectorKindFilter.value) continue
    if (connectorNodeFilter.value === '__direct__' && item.node_id) continue
    if (connectorNodeFilter.value !== 'all' && connectorNodeFilter.value !== '__direct__' && item.node_id !== connectorNodeFilter.value) continue
    counts.all += 1
    const st = effectiveConnectorStatus(item)
    if (st in counts) counts[st] += 1
  }
  return counts
})

const hasActiveConnectorFilters = computed(() => Boolean(
  connectorStatusFilter.value !== 'all'
  || connectorKindFilter.value !== 'all'
  || connectorNodeFilter.value !== 'all'
  || connectorSearch.value.trim(),
))

const visibleConnectors = computed(() => {
  const query = connectorSearch.value.trim().toLowerCase()
  return connectors.value.filter((connector) => {
    const st = effectiveConnectorStatus(connector)
    if (connectorStatusFilter.value !== 'all' && st !== connectorStatusFilter.value) return false
    if (connectorKindFilter.value !== 'all' && connector.kind !== connectorKindFilter.value) return false
    if (connectorNodeFilter.value === '__direct__' && connector.node_id) return false
    if (connectorNodeFilter.value !== 'all' && connectorNodeFilter.value !== '__direct__' && connector.node_id !== connectorNodeFilter.value) return false
    if (!query) return true
    return [
      connector.name,
      connector.connector_id,
      connector.endpoint_url,
      connector.bucket,
      connector.base_path,
      connector.node_id,
      nodeShortLabel(connector.node_id),
    ].some((value) => String(value || '').toLowerCase().includes(query))
  })
})

const connectorPageCount = computed(() => Math.max(1, Math.ceil(visibleConnectors.value.length / connectorPageSize.value)))
const paginatedConnectors = computed(() => {
  const safePage = Math.min(connectorPage.value, connectorPageCount.value)
  const start = (safePage - 1) * connectorPageSize.value
  return visibleConnectors.value.slice(start, start + connectorPageSize.value)
})

const selectedConnector = computed(() => (
  visibleConnectors.value.find((item) => item.connector_id === selectedConnectorId.value) || null
))

const selectedConnectorProbe = computed(() => (
  selectedConnector.value ? testResultById.value[selectedConnector.value.connector_id] || null : null
))

const healthyConnectorCount = computed(() => connectors.value.filter((item) => effectiveConnectorStatus(item) === 'healthy').length)
const unhealthyConnectorCount = computed(() => connectors.value.filter((item) => effectiveConnectorStatus(item) === 'unhealthy').length)
const unknownConnectorCount = computed(() => connectors.value.filter((item) => effectiveConnectorStatus(item) === 'unknown').length)
const enabledConnectorCount = computed(() => connectors.value.filter((item) => item.enabled).length)
const disabledConnectorCount = computed(() => connectors.value.filter((item) => !item.enabled).length)
const credentialedConnectorCount = computed(() => connectors.value.filter((item) => item.has_credentials).length)

const connectorCapacityTotal = computed(() => connectors.value.reduce(
  (total, item) => total + Number(item.capacity_total_bytes || 0),
  0,
))
const connectorCapacityAvailable = computed(() => connectors.value.reduce(
  (total, item) => total + Number(item.capacity_available_bytes || 0),
  0,
))

const isSyncing = computed(() => overviewLoading.value || connectorsLoading.value)

/* ---------------- Helpers ---------------- */
function emptyConnectorForm() {
  return {
    name: '',
    kind: 'webdav',
    endpoint_url: '',
    bucket: '',
    base_path: '',
    region: 'us-east-1',
    node_id: '',
    enabled: true,
    verify_tls: true,
  }
}

function emptyCredentialForm() {
  return {
    username: '',
    password: '',
    bearer_token: '',
    access_key_id: '',
    secret_access_key: '',
    session_token: '',
  }
}

function localizeApiError(error, fallback) {
  const raw = formatApiError(error, fallback)
  if (raw === 'Storage credential encryption is not configured') {
    return '服务端尚未配置凭据加密密钥（CP_STORAGE_CREDENTIAL_KEY），无法加密保存凭据'
  }
  if (raw === 'Storage connector conflicts with an existing connector') {
    return '连接器名称或目标端点与现有连接器冲突'
  }
  if (raw === 'Storage connector node was not found') {
    return '所选绑定节点不存在或已被移除'
  }
  if (raw === 'Invalid storage connector configuration') {
    return '连接器配置无效，请检查端点格式、Bucket 与认证参数'
  }
  return raw
}

function probeErrorMessage(code) {
  if (!code) return ''
  return PROBE_ERROR_LABELS[code] ? `${PROBE_ERROR_LABELS[code]}（${code}）` : code
}

function showToast(message, tone = 'success') {
  toast.value = { message, tone }
  if (toastTimer) window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => {
    toast.value = null
  }, 3000)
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

function shortHash(hash) {
  const text = String(hash || '')
  if (text.length <= 20) return text || '—'
  return `${text.slice(0, 10)}…${text.slice(-8)}`
}

function nodeShortLabel(nodeId) {
  if (!nodeId) return '控制面直连'
  const node = nodeById.value.get(nodeId)
  return node ? (node.name || node.node_id) : nodeId
}

function nodeLabel(nodeId) {
  if (!nodeId) return '控制面直连'
  const node = nodeById.value.get(nodeId)
  return node ? `${node.name || node.node_id} · ${node.region || '未设置区域'}` : nodeId
}

function principalLabel(principal) {
  const text = String(principal || '')
  if (!text) return '—'
  if (text.startsWith('node:')) {
    const id = text.slice(5)
    return `${nodeShortLabel(id)} (${text})`
  }
  return text
}

function connectorKindLabel(kind) {
  return ({ webdav: 'WebDAV', s3: 'S3', http: 'HTTP' })[kind] || kind || '未知'
}

function connectorStatusLabel(status) {
  return ({ healthy: '健康', unhealthy: '异常', disabled: '已停用', unknown: '未测试' })[status] || status || '未知'
}

function connectorStatusClass(status) {
  return ({
    healthy: 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300',
    unhealthy: 'border-red-200 bg-red-50 text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300',
    disabled: 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/[0.05] dark:text-gray-400',
  })[status] || 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300'
}

function backupStatusLabel(status) {
  return ({ missing: '缺失', single_replica: '单副本', replicated: '多副本' })[status] || status || '未知'
}

function backupStatusClass(status) {
  if (status === 'replicated') return connectorStatusClass('healthy')
  if (status === 'single_replica') return connectorStatusClass('unknown')
  return connectorStatusClass('unhealthy')
}

function inventoryStatusLabel(item) {
  if (item?.status === 'available') return '在线可用'
  return '暂不可用'
}

function connectorCapacity(connector) {
  if (connector?.capacity_total_bytes === null || connector?.capacity_total_bytes === undefined) return '未上报'
  if (connector.capacity_available_bytes === null || connector.capacity_available_bytes === undefined) {
    return formatBytes(connector.capacity_total_bytes)
  }
  return `${formatBytes(connector.capacity_available_bytes)} 可用 / ${formatBytes(connector.capacity_total_bytes)}`
}

const formatDate = (value) => formatDateTime(value)
const formatTime = (value) => formatTimeOnly(value)

function parseAllowedPrincipals(value) {
  try {
    const parsed = JSON.parse(value || '[]')
    return Array.isArray(parsed) ? parsed.filter((item) => typeof item === 'string') : []
  } catch {
    return []
  }
}

function resetObjectFilters() {
  objectStateFilter.value = 'all'
  objectNodeFilter.value = 'all'
  objectSearch.value = ''
  objectPage.value = 1
}

function resetConnectorFilters() {
  connectorStatusFilter.value = 'all'
  connectorKindFilter.value = 'all'
  connectorNodeFilter.value = 'all'
  connectorSearch.value = ''
  connectorPage.value = 1
}

function handleObjectPageSizeChange(size) {
  objectPageSize.value = size
  objectPage.value = 1
}

function handleConnectorPageSizeChange(size) {
  connectorPageSize.value = size
  connectorPage.value = 1
}

/* ---------------- Data Loading ---------------- */
async function selectTab(tab) {
  activeTab.value = tab
  if (tab === 'overview' && !overviewInitialLoaded.value && !overviewLoading.value) {
    await loadOverview()
  }
  if (tab === 'connectors' && !connectorsInitialLoaded.value && !connectorsLoading.value) {
    await Promise.all([loadConnectors(), loadNodes()])
  }
}

async function refreshActiveTab() {
  if (activeTab.value === 'overview') {
    await Promise.all([loadOverview(), loadNodes()])
    if (selectedFile.value) await loadFileDetail(selectedFile.value, { force: true })
  } else {
    await Promise.all([loadConnectors(), loadNodes(), loadStorageBackendOnly()])
  }
}

async function loadStorageBackendOnly() {
  try {
    const backend = await getStorageBackend()
    if (backend) storageBackend.value = { ...storageBackend.value, ...backend }
  } catch {
    // Non-blocking metadata refresh
  }
}

async function loadOverview({ quiet = false } = {}) {
  if (!quiet) overviewLoading.value = true
  overviewError.value = ''
  try {
    const [backend, data] = await Promise.all([
      getStorageBackend(),
      getStorageOverview({ limit: overviewLimit.value }),
    ])
    storageBackend.value = { ...storageBackend.value, ...(backend || {}) }
    overview.value = { metrics: data?.metrics || {}, files: Array.isArray(data?.files) ? data.files : [] }
    overviewInitialLoaded.value = true
    lastSyncedAt.value = new Date().toISOString()
    clampObjectPage()
    ensureObjectSelection()
  } catch (error) {
    overviewError.value = localizeApiError(error, '存储概览加载失败')
  } finally {
    overviewLoading.value = false
  }
}

async function loadConnectors({ quiet = false } = {}) {
  if (!quiet) connectorsLoading.value = true
  connectorsError.value = ''
  try {
    const data = await listStorageConnectors({ limit: 1000 })
    connectors.value = Array.isArray(data) ? data : []
    connectorsInitialLoaded.value = true
    lastSyncedAt.value = new Date().toISOString()
    clampConnectorPage()
    ensureConnectorSelection()
  } catch (error) {
    connectorsError.value = localizeApiError(error, '存储连接器加载失败')
  } finally {
    connectorsLoading.value = false
  }
}

async function loadNodes() {
  try {
    const data = await listNodes({ limit: 1000 })
    if (Array.isArray(data)) {
      nodes.value = data
      setKnownNodes(data.map((node) => node.node_id))
    }
  } catch (error) {
    if (!connectorsError.value && activeTab.value === 'connectors') {
      connectorsError.value = localizeApiError(error, '节点列表加载失败')
    }
  }
}

function clampObjectPage() {
  if (objectPage.value > objectPageCount.value) objectPage.value = objectPageCount.value
  if (objectPage.value < 1) objectPage.value = 1
}

function clampConnectorPage() {
  if (connectorPage.value > connectorPageCount.value) connectorPage.value = connectorPageCount.value
  if (connectorPage.value < 1) connectorPage.value = 1
}

function ensureObjectSelection() {
  const list = paginatedFiles.value
  if (!list.length) {
    selectedFileHash.value = ''
    selectedManifest.value = null
    selectedProviders.value = []
    accessPolicy.value = null
    return
  }
  if (!list.some((item) => item.content_hash === selectedFileHash.value)) {
    selectObject(list[0])
  }
}

function ensureConnectorSelection() {
  const list = paginatedConnectors.value
  if (!list.length) {
    selectedConnectorId.value = ''
    return
  }
  if (!list.some((item) => item.connector_id === selectedConnectorId.value)) {
    selectedConnectorId.value = list[0].connector_id
  }
}

async function selectObject(file) {
  if (!file) return
  if (file.content_hash === selectedFileHash.value && accessPolicy.value) return
  selectedFileHash.value = file.content_hash
  accessConsumerId.value = ''
  accessError.value = ''
  await loadFileDetail(file)
}

async function loadFileDetail(file, { force = false } = {}) {
  if (!file?.content_hash) return
  const hash = file.content_hash
  detailError.value = ''

  const cachedManifest = !force ? manifestsCache.value[hash] : null
  const cachedProviders = !force ? providersCache.value[hash] : null
  if (cachedManifest) {
    selectedManifest.value = cachedManifest
    accessPolicy.value = buildPolicyFromManifest(cachedManifest)
  } else {
    selectedManifest.value = null
    accessPolicy.value = null
  }
  selectedProviders.value = cachedProviders || []
  detailLoading.value = !(cachedManifest && cachedProviders)

  try {
    const [manifestRes, providersRes] = await Promise.all([
      getFileManifest(hash),
      listFileProviders(hash, { limit: 200 }),
    ])
    if (selectedFileHash.value !== hash) return
    const rows = Array.isArray(providersRes) ? providersRes : []
    manifestsCache.value = { ...manifestsCache.value, [hash]: manifestRes }
    providersCache.value = { ...providersCache.value, [hash]: rows }
    selectedManifest.value = manifestRes
    selectedProviders.value = rows
    accessPolicy.value = buildPolicyFromManifest(manifestRes)
  } catch (error) {
    if (selectedFileHash.value === hash) {
      detailError.value = localizeApiError(error, '对象副本与权限信息加载失败')
    }
  } finally {
    if (selectedFileHash.value === hash) detailLoading.value = false
  }
}

function buildPolicyFromManifest(manifest) {
  if (!manifest) return null
  return {
    content_hash: manifest.content_hash,
    owner_principal: manifest.owner_principal,
    trust_domain: manifest.trust_domain,
    allowed_principals: parseAllowedPrincipals(manifest.allowed_principals_json),
    updated_at: manifest.updated_at,
  }
}

async function mutateFileAccess(action, consumerId) {
  if (!accessPolicy.value || accessSavingNodeId.value) return
  if (!consumerId) {
    accessError.value = '请先选择同信任域目标节点'
    return
  }
  accessSavingNodeId.value = consumerId
  accessError.value = ''
  const hash = accessPolicy.value.content_hash
  try {
    const next = action === 'grant'
      ? await grantFileNodeAccess(hash, consumerId)
      : await revokeFileNodeAccess(hash, consumerId)
    accessPolicy.value = next
    if (manifestsCache.value[hash]) {
      manifestsCache.value = {
        ...manifestsCache.value,
        [hash]: {
          ...manifestsCache.value[hash],
          allowed_principals_json: JSON.stringify(next.allowed_principals || []),
          updated_at: next.updated_at,
        },
      }
    }
    accessConsumerId.value = ''
    showToast(action === 'grant' ? `已授权 ${nodeShortLabel(consumerId)} 读取对象` : `已撤销 ${nodeShortLabel(consumerId)} 的读取授权`)
  } catch (error) {
    accessError.value = localizeApiError(error, error?.message || '对象授权更新失败')
  } finally {
    accessSavingNodeId.value = ''
  }
}

/* ---------------- Connector Actions ---------------- */
function selectConnector(connector) {
  if (!connector) return
  selectedConnectorId.value = connector.connector_id
}

function openCreateConnector() {
  editingConnector.value = null
  connectorForm.value = emptyConnectorForm()
  credentialForm.value = emptyCredentialForm()
  credentialMode.value = 'replace'
  authType.value = 'none'
  formError.value = ''
  showConnectorModal.value = true
}

function openEditConnector(connector) {
  if (!connector) return
  editingConnector.value = connector
  connectorForm.value = {
    name: connector.name || '',
    kind: connector.kind || 'webdav',
    endpoint_url: connector.endpoint_url || '',
    bucket: connector.bucket || '',
    base_path: connector.base_path || '',
    region: connector.region || 'us-east-1',
    node_id: connector.node_id || '',
    enabled: Boolean(connector.enabled),
    verify_tls: Boolean(connector.verify_tls),
  }
  credentialForm.value = emptyCredentialForm()
  credentialMode.value = 'preserve'
  authType.value = connector.kind === 's3' ? 's3_keys' : (connector.has_credentials ? 'basic' : 'none')
  formError.value = ''
  showConnectorModal.value = true
}

function closeConnectorModal(force = false) {
  if (savingConnector.value && force !== true) return
  showConnectorModal.value = false
  editingConnector.value = null
  connectorForm.value = emptyConnectorForm()
  credentialForm.value = emptyCredentialForm()
  formError.value = ''
}

function handleKindChange() {
  authType.value = connectorForm.value.kind === 's3' ? 's3_keys' : 'none'
  if (editingConnector.value && connectorForm.value.kind !== editingConnector.value.kind) {
    credentialMode.value = 'replace'
  }
  credentialForm.value = emptyCredentialForm()
}

function buildCredentials() {
  if (authType.value === 'none') return {}
  const credentials = credentialForm.value
  if (connectorForm.value.kind === 's3') {
    return {
      access_key_id: credentials.access_key_id.trim(),
      secret_access_key: credentials.secret_access_key,
      ...(credentials.session_token ? { session_token: credentials.session_token } : {}),
    }
  }
  if (authType.value === 'basic') {
    return {
      username: credentials.username.trim(),
      password: credentials.password,
    }
  }
  if (authType.value === 'bearer') return { bearer_token: credentials.bearer_token }
  return {}
}

function validateConnectorForm() {
  const form = connectorForm.value
  if (!form.name.trim()) return '连接器名称不能为空'
  if (!form.endpoint_url.trim()) return '端点地址不能为空'
  if (form.kind === 's3' && !form.bucket.trim()) return 'S3 连接器必须填写 Bucket 名称'
  const replacing = !editingConnector.value || credentialMode.value === 'replace'
  if (!replacing || authType.value === 'none') return ''
  if (!storageBackend.value.credential_encryption_configured) {
    return '服务端尚未配置凭据加密密钥（CP_STORAGE_CREDENTIAL_KEY），请配置密钥或改用免密模式'
  }
  if (form.kind === 's3' && (!credentialForm.value.access_key_id.trim() || !credentialForm.value.secret_access_key)) {
    return 'S3 密钥认证需要填写 Access Key ID 和 Secret Access Key'
  }
  if (authType.value === 'basic' && (!credentialForm.value.username.trim() || !credentialForm.value.password)) {
    return 'Basic Auth 需要同时填写用户名和密码'
  }
  if (authType.value === 'bearer' && !credentialForm.value.bearer_token) {
    return 'Bearer Token 不能为空'
  }
  return ''
}

async function saveConnector() {
  formError.value = validateConnectorForm()
  if (formError.value) return

  savingConnector.value = true
  const form = connectorForm.value
  const payload = {
    name: form.name.trim(),
    kind: form.kind,
    endpoint_url: form.endpoint_url.trim(),
    bucket: form.kind === 's3' ? form.bucket.trim() : null,
    base_path: form.base_path.trim() || null,
    region: form.kind === 's3' ? (form.region.trim() || 'us-east-1') : null,
    node_id: form.node_id || null,
    enabled: Boolean(form.enabled),
    verify_tls: Boolean(form.verify_tls),
  }
  if (!editingConnector.value) {
    payload.metadata = {}
    const built = buildCredentials()
    if (Object.keys(built).length) payload.credentials = built
  } else if (credentialMode.value === 'replace') {
    const built = buildCredentials()
    payload.credentials = Object.keys(built).length ? built : null
  } else if (credentialMode.value === 'clear') {
    payload.credentials = null
  }

  try {
    const saved = editingConnector.value
      ? await updateStorageConnector(editingConnector.value.connector_id, payload)
      : await createStorageConnector(payload)
    const isEdit = Boolean(editingConnector.value)
    closeConnectorModal(true)
    activeTab.value = 'connectors'
    await loadConnectors({ quiet: true })
    if (saved?.connector_id) selectedConnectorId.value = saved.connector_id
    showToast(isEdit ? '存储连接器已更新' : '存储连接器已创建')
  } catch (error) {
    formError.value = localizeApiError(error, error?.message || '连接器保存失败')
  } finally {
    savingConnector.value = false
  }
}

async function runConnectorTest(connector) {
  if (!connector || testingConnectorId.value) return
  testingConnectorId.value = connector.connector_id
  connectorsError.value = ''
  try {
    const result = await testStorageConnector(connector.connector_id)
    testResultById.value = { ...testResultById.value, [connector.connector_id]: result }
    await loadConnectors({ quiet: true })
    selectedConnectorId.value = connector.connector_id
    if (result?.status === 'healthy') {
      showToast(`${connector.name} 探测健康 · ${formatLatencyMs(result.latency_ms)}`)
    } else {
      showToast(`${connector.name} 探测异常：${probeErrorMessage(result?.error_code || '未知异常')}`, 'error')
    }
  } catch (error) {
    connectorsError.value = localizeApiError(error, '连接器探测失败')
  } finally {
    testingConnectorId.value = ''
  }
}

async function toggleConnector(connector, enabled) {
  if (!connector || togglingConnectorId.value) return
  togglingConnectorId.value = connector.connector_id
  connectorsError.value = ''
  try {
    await updateStorageConnector(connector.connector_id, { enabled })
    await loadConnectors({ quiet: true })
    selectedConnectorId.value = connector.connector_id
    showToast(enabled ? `已启用 ${connector.name}` : `已停用 ${connector.name}`)
  } catch (error) {
    connectorsError.value = localizeApiError(error, '连接器状态更新失败')
  } finally {
    togglingConnectorId.value = ''
  }
}

async function confirmDeleteConnector() {
  if (!deleteTarget.value || deletingConnector.value) return
  deletingConnector.value = true
  connectorsError.value = ''
  try {
    const target = deleteTarget.value
    await deleteStorageConnector(target.connector_id)
    deleteTarget.value = null
    await loadConnectors({ quiet: true })
    showToast(`已删除连接器 ${target.name}`)
  } catch (error) {
    connectorsError.value = localizeApiError(error, '连接器删除失败')
    deleteTarget.value = null
  } finally {
    deletingConnector.value = false
  }
}

/* ---------------- Keyboard Navigation ---------------- */
function handleKeydown(event) {
  if (event.defaultPrevented) return
  if (event.key === 'Escape' && showConnectorModal.value && !deleteTarget.value) {
    event.preventDefault()
    closeConnectorModal()
    return
  }
  if (showConnectorModal.value || deleteTarget.value) return
  const tag = event.target?.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || event.target?.isContentEditable) return
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return

  if (activeTab.value === 'overview') {
    const list = paginatedFiles.value
    if (!list.length) return
    event.preventDefault()
    const currentIndex = list.findIndex((item) => item.content_hash === selectedFileHash.value)
    const delta = event.key === 'ArrowDown' ? 1 : -1
    const nextIndex = currentIndex < 0 ? 0 : Math.max(0, Math.min(list.length - 1, currentIndex + delta))
    selectObject(list[nextIndex])
  } else {
    const list = paginatedConnectors.value
    if (!list.length) return
    event.preventDefault()
    const currentIndex = list.findIndex((item) => item.connector_id === selectedConnectorId.value)
    const delta = event.key === 'ArrowDown' ? 1 : -1
    const nextIndex = currentIndex < 0 ? 0 : Math.max(0, Math.min(list.length - 1, currentIndex + delta))
    selectConnector(list[nextIndex])
  }
}

/* ---------------- Watchers & Lifecycle ---------------- */
watch([objectStateFilter, objectNodeFilter, objectSearch], () => {
  objectPage.value = 1
})

watch(() => paginatedFiles.value.map((item) => item.content_hash).join('|'), () => {
  clampObjectPage()
  ensureObjectSelection()
})

watch([connectorStatusFilter, connectorKindFilter, connectorNodeFilter, connectorSearch], () => {
  connectorPage.value = 1
})

watch(() => paginatedConnectors.value.map((item) => item.connector_id).join('|'), () => {
  clampConnectorPage()
  ensureConnectorSelection()
})

onMounted(async () => {
  window.addEventListener('keydown', handleKeydown)
  await Promise.all([loadOverview(), loadConnectors(), loadNodes()])
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  if (toastTimer) window.clearTimeout(toastTimer)
})
</script>

<template>
  <div class="flex min-h-full flex-col bg-[#f8fafc] tabular-nums dark:bg-[#0d1211] xl:h-full xl:overflow-hidden">
    <ConsolePageHeader
      title="存储连接"
      description="对象副本状态与外部存储连接器。"
    >
      <template #badges>
        <span
          class="ui-status gap-1.5"
          :class="storageBackend.configured
            ? connectorStatusClass('healthy')
            : 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/[0.06] dark:text-gray-300'"
          :title="storageBackend.configured ? `已配置对象存储后端：${backendTarget}` : '当前使用节点本地分布式副本存储，控制面不落盘文件内容'"
        >
          <span class="h-2 w-2 shrink-0 rounded-full" :class="storageBackend.configured ? 'bg-emerald-500' : 'bg-teal-500'"></span>
          <span class="truncate">
            {{ storageBackend.configured ? `${backendLabel} · ${backendTarget}` : `${backendLabel} · 节点副本模式 (≥${storageBackend.min_replicas || 2})` }}
          </span>
        </span>
        <span
          v-if="!storageBackend.credential_encryption_configured"
          class="ui-status border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300"
          title="服务端未注入 CP_STORAGE_CREDENTIAL_KEY，仅可创建免密存储连接器"
        >
          凭据加密未配置
        </span>
      </template>

      <template #actions>
        <span v-if="lastSyncedAt" class="hidden whitespace-nowrap text-right text-xs text-gray-500 xl:inline dark:text-gray-400">
          同步 {{ formatTime(lastSyncedAt) }}
        </span>

        <div
          class="inline-flex h-9 items-center rounded-lg border border-gray-200 bg-gray-100/80 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.05]"
          role="tablist"
          aria-label="存储连接视图切换"
        >
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'overview'"
            class="inline-flex h-8 items-center gap-1.5 rounded-md px-3 font-semibold transition-colors"
            :class="activeTab === 'overview'
              ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]'
              : 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-200'"
            @click="selectTab('overview')"
          >
            <span>对象与副本</span>
            <span class="opacity-75">{{ metrics.file_count ?? files.length }}</span>
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'connectors'"
            class="inline-flex h-8 items-center gap-1.5 rounded-md px-3 font-semibold transition-colors"
            :class="activeTab === 'connectors'
              ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]'
              : 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-200'"
            @click="selectTab('connectors')"
          >
            <span>存储连接器</span>
            <span class="opacity-75">{{ connectors.length }}</span>
          </button>
        </div>

        <button
          v-if="activeTab === 'connectors'"
          type="button"
          class="ui-primary-button !min-h-0 h-9 px-3 text-xs"
          @click="openCreateConnector"
        >
          <UiIcon name="add" class="h-4 w-4" />新建连接器
        </button>

        <button
          type="button"
          class="ui-button !min-h-0 h-9 px-3 text-xs"
          :disabled="isSyncing"
          @click="refreshActiveTab"
        >
          <RefreshOutline class="h-4 w-4" :class="isSyncing ? 'animate-spin' : ''" />手动同步
        </button>
      </template>
    </ConsolePageHeader>

    <main class="mx-auto flex w-full max-w-[1520px] flex-1 flex-col gap-4 px-4 py-4 sm:px-5 xl:min-h-0 xl:overflow-hidden">
      <!-- ==================== TAB 1: OBJECTS & REPLICAS ==================== -->
      <template v-if="activeTab === 'overview'">
        <div
          v-if="overviewError"
          class="flex shrink-0 items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
          role="alert"
        >
          <span class="flex min-w-0 items-center gap-2">
            <WarningOutline class="h-4 w-4 shrink-0" />
            <span class="truncate">{{ overviewError }}</span>
          </span>
          <div class="flex shrink-0 items-center gap-2">
            <button type="button" class="ui-button min-h-7 px-2.5 text-xs" @click="loadOverview()">重试</button>
            <button type="button" class="ui-icon-button h-7 w-7" aria-label="关闭提示" @click="overviewError = ''">
              <CloseOutline class="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        <section class="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4" aria-label="对象副本概览">
          <StatCard
            title="存储对象"
            :value="metrics.file_count || 0"
            icon="archive"
            :subtitle="`多副本 ${metrics.replicated_file_count || 0} · 单副本 ${metrics.single_replica_count || 0} · 缺失 ${metrics.missing_backup_count || 0}`"
          />
          <StatCard
            title="对象总容量"
            :value="formatBytes(metrics.total_size_bytes || 0)"
            icon="database"
            :subtitle="`在线副本 ${metrics.available_inventory_count || 0} / 登记库存 ${metrics.inventory_count || 0}`"
          />
          <StatCard
            title="副本覆盖率"
            :value="coveragePercent"
            unit="%"
            icon="cloud_done"
            :subtitle="`存储节点 ${metrics.storage_node_count || 0} 台 · 目标 ≥${storageBackend.min_replicas || 2} 副本`"
          />
          <StatCard
            title="累计已传输"
            :value="formatBytes(metrics.bytes_transferred || 0)"
            icon="swap_vert"
            :subtitle="storageBackend.configured ? `后端 ${backendLabel} · ${backendTarget}` : `后端 ${backendLabel} · 控制面零落盘中转`"
          />
        </section>

        <div class="grid flex-1 grid-cols-1 gap-4 xl:min-h-0 xl:grid-cols-[minmax(0,1fr)_400px] 2xl:grid-cols-[minmax(0,1fr)_440px]">
          <!-- Left: Height-capped object table -->
          <section class="ui-panel flex max-h-[540px] min-h-[340px] flex-col overflow-hidden xl:max-h-none xl:min-h-0" aria-labelledby="objects-title">
            <div class="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
              <div class="min-w-0">
                <h2 id="objects-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">对象与副本清单</h2>
                <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">
                  匹配 {{ visibleFiles.length }} / 已拉取 {{ files.length }} 项 · 方向键 ↑/↓ 可切换对象
                </p>
              </div>

              <div class="inline-flex flex-wrap rounded-md border border-gray-200 bg-gray-50 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.04]" role="tablist" aria-label="副本状态筛选">
                <button
                  v-for="tab in OBJECT_STATE_TABS"
                  :key="tab.key"
                  type="button"
                  role="tab"
                  :aria-selected="objectStateFilter === tab.key"
                  class="rounded px-2.5 py-1 font-semibold transition-colors"
                  :class="objectStateFilter === tab.key
                    ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white'
                    : 'text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200'"
                  @click="objectStateFilter = tab.key"
                >
                  {{ tab.label }} <span class="opacity-70">{{ objectStateTabCounts[tab.key] }}</span>
                </button>
              </div>
            </div>

            <!-- Filter toolbar: every control locked to h-8 (32px) -->
            <div class="flex shrink-0 flex-wrap items-center gap-2 border-b border-gray-100 px-4 py-2.5 dark:border-white/[0.06]">
              <div class="relative">
                <SearchOutline class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
                <input
                  v-model="objectSearch"
                  class="ui-input !min-h-0 h-8 w-56 pl-8 pr-7 text-xs"
                  placeholder="搜索文件名 / SHA-256 / 节点"
                  aria-label="搜索存储对象"
                />
                <button
                  v-if="objectSearch"
                  type="button"
                  class="absolute right-1.5 top-1/2 flex h-5 w-5 -translate-y-1/2 items-center justify-center rounded text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-white/10 dark:hover:text-gray-200"
                  aria-label="清空对象搜索"
                  @click="objectSearch = ''"
                >
                  <CloseOutline class="h-3.5 w-3.5" />
                </button>
              </div>

              <SelectMenu
                v-model="objectNodeFilter"
                :options="objectProviderOptions"
                width-class="w-36"
                aria-label="按持有副本节点筛选"
              />

              <SelectMenu
                v-model="overviewLimit"
                :options="LIMIT_OPTIONS"
                width-class="w-32"
                aria-label="对象拉取上限"
                @change="loadOverview()"
              />

              <button
                v-if="hasActiveObjectFilters"
                type="button"
                class="ui-button !min-h-0 h-8 px-2.5 text-xs"
                @click="resetObjectFilters"
              >
                清空筛选
              </button>
            </div>

            <!-- Skeleton -->
            <div v-if="overviewLoading && !overviewInitialLoaded" class="min-h-0 flex-1 divide-y divide-gray-100 overflow-hidden px-4 dark:divide-white/[0.06]" aria-busy="true">
              <div v-for="n in 6" :key="n" class="flex h-14 items-center gap-4">
                <div class="w-[34%] space-y-1.5">
                  <div class="h-3.5 w-4/5 rounded bg-gray-200 dark:bg-white/10"></div>
                  <div class="h-2.5 w-1/2 rounded bg-gray-100 dark:bg-white/[0.06]"></div>
                </div>
                <div class="h-3 w-[12%] rounded bg-gray-100 dark:bg-white/[0.06]"></div>
                <div class="h-5 flex-1 rounded bg-gray-100 dark:bg-white/[0.06]"></div>
                <div class="h-5 w-16 rounded-full bg-gray-100 dark:bg-white/[0.06]"></div>
                <div class="h-3 w-14 rounded bg-gray-100 dark:bg-white/[0.06]"></div>
              </div>
            </div>

            <!-- Empty -->
            <div v-else-if="!visibleFiles.length" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center">
              <UiIcon name="archive" class="h-7 w-7 text-gray-400" />
              <p class="mt-2 text-sm font-medium text-gray-700 dark:text-gray-200">
                {{ files.length ? '当前筛选条件下暂无匹配对象' : '暂无已登记对象清单' }}
              </p>
              <p class="mt-1 max-w-sm text-xs text-gray-500 dark:text-gray-400">
                {{ files.length ? '可切换副本状态标签、清空搜索词或调整节点筛选条件。' : '节点发布文件清单或完成动态分发后，将在此汇总各节点副本健康状态。' }}
              </p>
              <div class="mt-4 flex items-center gap-2">
                <button v-if="hasActiveObjectFilters" type="button" class="ui-primary-button min-h-8 px-3 text-xs" @click="resetObjectFilters">清空筛选</button>
                <button type="button" class="ui-button min-h-8 px-3 text-xs" :disabled="overviewLoading" @click="loadOverview()">手动同步</button>
              </div>
            </div>

            <!-- Object table -->
            <div v-else class="min-h-0 flex-1 overflow-auto [scrollbar-gutter:stable]">
              <table class="w-full min-w-[700px] table-fixed text-left text-xs xl:min-w-0">
                <colgroup>
                  <col class="w-[30%]" />
                  <col class="w-[11%]" />
                  <col class="w-[30%]" />
                  <col class="w-[15%]" />
                  <col class="w-[14%]" />
                </colgroup>
                <thead class="ui-table-head sticky top-0 z-10 bg-gray-50 dark:bg-[#192220]">
                  <tr>
                    <th class="px-4 py-2.5">对象 / SHA-256</th>
                    <th class="px-3 py-2.5 text-right">大小</th>
                    <th class="px-3 py-2.5">持有副本节点</th>
                    <th class="px-3 py-2.5">副本状态</th>
                    <th class="px-4 py-2.5 text-right">最近更新</th>
                  </tr>
                </thead>
                <tbody class="divide-y divide-gray-100 dark:divide-white/[0.06]">
                  <tr
                    v-for="file in paginatedFiles"
                    :key="file.content_hash"
                    tabindex="0"
                    :aria-selected="file.content_hash === selectedFileHash"
                    class="h-14 cursor-pointer outline-none transition-colors focus-visible:bg-blue-50/70 dark:focus-visible:bg-white/[0.07]"
                    :class="file.content_hash === selectedFileHash
                      ? 'bg-blue-50/60 dark:bg-white/[0.05]'
                      : 'hover:bg-gray-50 dark:hover:bg-white/[0.025]'"
                    @click="selectObject(file)"
                    @keydown.enter.prevent="selectObject(file)"
                    @keydown.space.prevent="selectObject(file)"
                  >
                    <td class="px-4">
                      <p class="truncate text-[13px] font-medium leading-5 text-gray-950 dark:text-gray-100" :title="file.file_name || file.content_hash">
                        {{ file.file_name || shortHash(file.content_hash) }}
                      </p>
                      <div class="mt-0.5 flex items-center gap-1 text-[11.5px] leading-4 text-gray-500 dark:text-gray-400">
                        <span class="truncate" :title="file.content_hash">{{ shortHash(file.content_hash) }}</span>
                        <button
                          type="button"
                          class="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded text-gray-400 hover:bg-gray-200/70 hover:text-gray-700 dark:hover:bg-white/10 dark:hover:text-gray-200"
                          title="复制完整 SHA-256"
                          aria-label="复制完整 SHA-256"
                          @click.stop="copyText(file.content_hash, `row-${file.content_hash}`)"
                        >
                          <component :is="copiedKey === `row-${file.content_hash}` ? CheckmarkCircleOutline : CopyOutline" class="h-3 w-3" />
                        </button>
                      </div>
                    </td>

                    <td class="whitespace-nowrap px-3 text-right font-medium text-gray-700 dark:text-gray-200">
                      {{ formatBytes(file.size_bytes) }}
                    </td>

                    <td class="px-3">
                      <div v-if="(file.provider_ids || []).length" class="flex min-w-0 items-center gap-1.5 overflow-hidden">
                        <span
                          v-for="providerId in file.provider_ids.slice(0, 2)"
                          :key="providerId"
                          class="inline-flex min-w-0 max-w-[7.5rem] items-center gap-1.5 rounded border border-gray-200 bg-gray-50 px-1.5 py-0.5 text-[11px] font-medium text-gray-700 dark:border-white/10 dark:bg-white/[0.04] dark:text-gray-200"
                          :title="nodeLabel(providerId)"
                        >
                          <span class="h-1.5 w-1.5 shrink-0 rounded-full" :style="{ background: nodeColor(providerId) }"></span>
                          <span class="truncate">{{ nodeShortLabel(providerId) }}</span>
                        </span>
                        <span v-if="file.provider_ids.length > 2" class="shrink-0 whitespace-nowrap text-[11px] font-semibold text-gray-500 dark:text-gray-400">
                          +{{ file.provider_ids.length - 2 }}
                        </span>
                      </div>
                      <span v-else class="whitespace-nowrap text-gray-400 dark:text-gray-500">暂无在线副本</span>
                    </td>

                    <td class="whitespace-nowrap px-3">
                      <div class="flex items-center gap-2">
                        <span class="ui-status whitespace-nowrap" :class="backupStatusClass(file.backup_state)">
                          {{ backupStatusLabel(file.backup_state) }}
                        </span>
                        <span class="whitespace-nowrap text-gray-500 dark:text-gray-400">
                          {{ file.available_replica_count || 0 }}/{{ file.replica_count || 0 }}
                        </span>
                      </div>
                    </td>

                    <td class="whitespace-nowrap px-4 text-right text-gray-500 dark:text-gray-400" :title="formatDate(file.last_seen_at)">
                      {{ formatTime(file.last_seen_at) }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>

            <PaginationBar
              :total="visibleFiles.length"
              :page="objectPage"
              :page-size="objectPageSize"
              :page-sizes="PAGE_SIZES"
              @update:page="objectPage = $event"
              @update:page-size="handleObjectPageSizeChange"
            />
          </section>

          <!-- Right: Object Replica & Access Drawer -->
          <aside class="ui-panel flex max-h-[600px] min-h-[340px] flex-col overflow-hidden xl:max-h-none xl:min-h-0" aria-labelledby="object-detail-title">
            <div class="flex min-h-14 shrink-0 items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
              <div class="min-w-0">
                <h2 id="object-detail-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">副本与共享详情</h2>
                <p class="mt-0.5 truncate text-xs leading-4 text-gray-500 dark:text-gray-400">
                  {{ selectedFile ? shortHash(selectedFile.content_hash) : '持有节点明细与跨设备访问授权' }}
                </p>
              </div>
              <span v-if="selectedFile" class="ui-status shrink-0" :class="backupStatusClass(selectedFile.backup_state)">
                {{ backupStatusLabel(selectedFile.backup_state) }}
              </span>
            </div>

            <!-- Skeleton -->
            <div v-if="overviewLoading && !overviewInitialLoaded" class="flex-1 space-y-4 p-4" aria-busy="true">
              <div class="space-y-2">
                <div class="h-4 w-3/4 rounded bg-gray-200 dark:bg-white/10"></div>
                <div class="h-3 w-1/2 rounded bg-gray-100 dark:bg-white/[0.06]"></div>
              </div>
              <div class="space-y-2.5 pt-2">
                <div v-for="n in 5" :key="n" class="h-3.5 w-full rounded bg-gray-100 dark:bg-white/[0.06]"></div>
              </div>
            </div>

            <!-- Empty selection -->
            <div v-else-if="!selectedFile" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center text-xs text-gray-500 dark:text-gray-400">
              <p>暂无选中对象</p>
              <p class="mt-1">点击左侧任一对象即可查看副本分布与节点读取授权。</p>
            </div>

            <!-- Drawer Body -->
            <template v-else>
              <div class="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 [scrollbar-gutter:stable]">
                <div
                  v-if="detailError"
                  class="flex items-center justify-between gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
                  role="alert"
                >
                  <span class="min-w-0 truncate">{{ detailError }}</span>
                  <div class="flex shrink-0 items-center gap-1.5">
                    <button type="button" class="underline" @click="loadFileDetail(selectedFile, { force: true })">重试</button>
                    <button type="button" aria-label="关闭错误" @click="detailError = ''"><CloseOutline class="h-3.5 w-3.5" /></button>
                  </div>
                </div>

                <!-- File identity -->
                <div class="min-w-0">
                  <p class="truncate text-sm font-semibold leading-5 text-gray-950 dark:text-white" :title="selectedFile.file_name || selectedFile.content_hash">
                    {{ selectedFile.file_name || shortHash(selectedFile.content_hash) }}
                  </p>
                  <div class="mt-0.5 flex items-center gap-1.5 text-xs text-gray-500 dark:text-gray-400">
                    <span class="truncate" :title="selectedFile.content_hash">{{ selectedFile.content_hash }}</span>
                    <button
                      type="button"
                      class="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-white/10 dark:hover:text-gray-200"
                      title="复制完整 SHA-256"
                      aria-label="复制完整 SHA-256"
                      @click="copyText(selectedFile.content_hash, 'detail-hash')"
                    >
                      <component :is="copiedKey === 'detail-hash' ? CheckmarkCircleOutline : CopyOutline" class="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>

                <!-- Metadata grid -->
                <dl class="grid grid-cols-[5.5rem_minmax(0,1fr)] gap-y-2 text-xs leading-5">
                  <dt class="text-gray-500 dark:text-gray-400">对象大小</dt>
                  <dd class="text-gray-800 dark:text-gray-100">
                    {{ formatBytes(selectedFile.size_bytes) }}
                    <span v-if="selectedManifest?.chunk_size" class="text-gray-500 dark:text-gray-400">
                      · 分块 {{ formatBytes(selectedManifest.chunk_size) }}<template v-if="selectedFile.size_bytes">（{{ Math.max(1, Math.ceil(selectedFile.size_bytes / selectedManifest.chunk_size)) }} 块）</template>
                    </span>
                  </dd>
                  <dt class="text-gray-500 dark:text-gray-400">可用副本</dt>
                  <dd class="text-gray-800 dark:text-gray-100">
                    {{ selectedFile.available_replica_count || 0 }} / {{ selectedFile.replica_count || 0 }}（目标 ≥{{ storageBackend.min_replicas || 2 }}）
                  </dd>
                  <dt class="text-gray-500 dark:text-gray-400">所有者</dt>
                  <dd class="truncate text-gray-800 dark:text-gray-100" :title="accessPolicy?.owner_principal || ''">
                    {{ principalLabel(accessPolicy?.owner_principal) }}
                  </dd>
                  <dt class="text-gray-500 dark:text-gray-400">信任域</dt>
                  <dd class="truncate text-gray-800 dark:text-gray-100">{{ accessPolicy?.trust_domain || 'default' }}</dd>
                  <dt class="text-gray-500 dark:text-gray-400">最近更新</dt>
                  <dd class="text-gray-800 dark:text-gray-100">{{ formatDate(selectedFile.last_seen_at) }}</dd>
                </dl>

                <!-- Replica Providers Section -->
                <section class="border-t border-gray-100 pt-3.5 dark:border-white/[0.06]" aria-labelledby="replica-nodes-title">
                  <div class="mb-2 flex items-center justify-between">
                    <h3 id="replica-nodes-title" class="text-xs font-semibold text-gray-600 dark:text-gray-300">持有副本节点</h3>
                    <span class="text-[11px] text-gray-400">{{ selectedProviders.length }} 条库存记录</span>
                  </div>

                  <div v-if="detailLoading && !selectedProviders.length" class="py-4 text-center text-xs text-gray-500 dark:text-gray-400">
                    正在查询副本节点…
                  </div>
                  <div
                    v-else-if="!selectedProviders.length"
                    class="rounded-md border border-dashed border-gray-200 px-3 py-4 text-center text-xs text-gray-500 dark:border-white/10 dark:text-gray-400"
                  >
                    尚无节点登记该对象副本库存，等待源节点上报或完成首次分发。
                  </div>
                  <ul v-else class="divide-y divide-gray-100 rounded-md border border-gray-200 px-3 text-xs dark:divide-white/[0.06] dark:border-white/10">
                    <li v-for="inv in selectedProviders" :key="inv.inventory_id" class="py-2.5">
                      <div class="flex items-center gap-2 leading-5">
                        <span class="h-2 w-2 shrink-0 rounded-full" :style="{ background: nodeColor(inv.provider_id) }"></span>
                        <span class="min-w-0 flex-1 truncate font-medium text-gray-900 dark:text-gray-100" :title="nodeLabel(inv.provider_id)">
                          {{ nodeLabel(inv.provider_id) }}
                        </span>
                        <span
                          class="ui-status shrink-0"
                          :class="inv.status === 'available' ? connectorStatusClass('healthy') : connectorStatusClass('unhealthy')"
                        >
                          {{ inventoryStatusLabel(inv) }}
                        </span>
                      </div>
                      <p class="mt-0.5 pl-4 text-[11.5px] leading-4 text-gray-500 dark:text-gray-400">
                        {{ inv.protocols || 'http_range' }}
                        <span v-if="inv.max_bandwidth_mbps"> · 上限 {{ formatBandwidthMbps(inv.max_bandwidth_mbps) }}</span>
                        <span> · 信誉 {{ Math.round(Number(inv.reputation_score ?? 1) * 100) }}%</span>
                        <span> · {{ formatTime(inv.updated_at) }}</span>
                        <span v-if="inv.unavailable_reason" class="text-red-500"> · {{ inv.unavailable_reason }}</span>
                      </p>
                    </li>
                  </ul>
                </section>

                <!-- Cross-node Read Access ACL Section -->
                <section class="space-y-3 border-t border-gray-100 pt-3.5 dark:border-white/[0.06]" aria-labelledby="acl-section-title">
                  <div class="flex items-start justify-between gap-2">
                    <div>
                      <h3 id="acl-section-title" class="text-xs font-semibold text-gray-600 dark:text-gray-300">跨设备读取授权</h3>
                      <p class="mt-0.5 text-[11.5px] leading-4 text-gray-500 dark:text-gray-400">
                        撤销后不再签发新传输令牌，已签发令牌最多 60 秒失效。
                      </p>
                    </div>
                    <span class="ui-status shrink-0 border-gray-200 bg-gray-50 text-gray-600 dark:border-white/10 dark:bg-white/[0.04] dark:text-gray-300">
                      {{ allowedNodeIds.length }} 台已授权
                    </span>
                  </div>

                  <div
                    v-if="accessError"
                    class="flex items-center justify-between gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
                    role="alert"
                  >
                    <span class="min-w-0 break-words">{{ accessError }}</span>
                    <button type="button" class="shrink-0" aria-label="关闭授权提示" @click="accessError = ''">
                      <CloseOutline class="h-3.5 w-3.5" />
                    </button>
                  </div>

                  <div
                    v-if="!allowedNodeIds.length"
                    class="rounded-md border border-dashed border-gray-200 px-3 py-3.5 text-center text-xs text-gray-500 dark:border-white/10 dark:text-gray-400"
                  >
                    当前仅对象所有者可读取
                  </div>
                  <ul v-else class="divide-y divide-gray-100 rounded-md border border-gray-200 dark:divide-white/[0.06] dark:border-white/10">
                    <li v-for="nodeId in allowedNodeIds" :key="nodeId" class="flex items-center justify-between gap-2 px-3 py-2">
                      <div class="min-w-0">
                        <p class="truncate text-xs font-medium text-gray-900 dark:text-white">{{ nodeLabel(nodeId) }}</p>
                        <p class="truncate text-[11px] text-gray-500 dark:text-gray-400">{{ nodeId }}</p>
                      </div>
                      <button
                        type="button"
                        class="ui-button !min-h-0 h-7 shrink-0 px-2.5 text-xs text-red-600 dark:text-red-300"
                        :disabled="Boolean(accessSavingNodeId)"
                        @click="mutateFileAccess('revoke', nodeId)"
                      >
                        {{ accessSavingNodeId === nodeId ? '撤销中…' : '撤销' }}
                      </button>
                    </li>
                  </ul>

                  <div class="flex items-center gap-2 pt-0.5">
                    <SelectMenu
                      v-model="accessConsumerId"
                      :options="grantableNodeOptions"
                      placeholder="选择同信任域目标节点…"
                      aria-label="选择允许读取的节点"
                      class="min-w-0 flex-1"
                      width-class="w-full"
                      prefer-upward
                    />
                    <button
                      type="button"
                      class="ui-primary-button !min-h-0 h-8 shrink-0 px-3 text-xs"
                      :disabled="!accessPolicy || !accessConsumerId || Boolean(accessSavingNodeId)"
                      @click="mutateFileAccess('grant', accessConsumerId)"
                    >
                      <UiIcon name="share" class="h-3.5 w-3.5" />
                      {{ isGrantingCurrentNode ? '授权中…' : '允许读取' }}
                    </button>
                  </div>
                </section>
              </div>

              <!-- Pinned h-12 footer matching PaginationBar -->
              <footer class="flex h-12 shrink-0 items-center gap-2 border-t border-gray-200 px-4 text-xs text-gray-500 dark:border-white/10 dark:text-gray-400">
                <ShieldCheckmarkOutline class="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                <span class="truncate">端到端分块哈希校验 · 控制面零落盘</span>
                <button
                  type="button"
                  class="ui-icon-button ml-auto h-8 w-8"
                  :disabled="detailLoading"
                  title="刷新对象副本与权限"
                  aria-label="刷新对象副本与权限"
                  @click="loadFileDetail(selectedFile, { force: true })"
                >
                  <RefreshOutline class="h-4 w-4" :class="detailLoading ? 'animate-spin' : ''" />
                </button>
              </footer>
            </template>
          </aside>
        </div>
      </template>

      <!-- ==================== TAB 2: STORAGE CONNECTORS ==================== -->
      <template v-else>
        <div
          v-if="connectorsError"
          class="flex shrink-0 items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
          role="alert"
        >
          <span class="flex min-w-0 items-center gap-2">
            <WarningOutline class="h-4 w-4 shrink-0" />
            <span class="truncate">{{ connectorsError }}</span>
          </span>
          <div class="flex shrink-0 items-center gap-2">
            <button type="button" class="ui-button min-h-7 px-2.5 text-xs" @click="loadConnectors()">重试</button>
            <button type="button" class="ui-icon-button h-7 w-7" aria-label="关闭错误提示" @click="connectorsError = ''">
              <CloseOutline class="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        <section class="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4" aria-label="连接器摘要">
          <StatCard
            title="外部连接器"
            :value="connectors.length"
            icon="storage"
            :subtitle="`已启用 ${enabledConnectorCount} · 已停用 ${disabledConnectorCount}`"
          />
          <StatCard
            title="健康连接器"
            :value="healthyConnectorCount"
            icon="cloud_done"
            :subtitle="`异常 ${unhealthyConnectorCount} · 未测试 ${unknownConnectorCount}`"
          />
          <StatCard
            title="可用外部容量"
            :value="formatBytes(connectorCapacityAvailable)"
            icon="database"
            :subtitle="connectorCapacityTotal ? `汇总总容量 ${formatBytes(connectorCapacityTotal)}` : '探测支持容量的存储后上报'"
          />
          <StatCard
            title="凭据加密保护"
            :value="storageBackend.credential_encryption_configured ? '已启用' : '未配置'"
            icon="key"
            :subtitle="storageBackend.credential_encryption_configured ? `Write-only 加密 · ${credentialedConnectorCount} 个含凭据` : '需注入 CP_STORAGE_CREDENTIAL_KEY'"
          />
        </section>

        <div class="grid flex-1 grid-cols-1 gap-4 xl:min-h-0 xl:grid-cols-[minmax(0,1fr)_400px] 2xl:grid-cols-[minmax(0,1fr)_440px]">
          <!-- Left: Height-capped Connectors Table -->
          <section class="ui-panel flex max-h-[540px] min-h-[340px] flex-col overflow-hidden xl:max-h-none xl:min-h-0" aria-labelledby="connectors-title">
            <div class="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
              <div class="min-w-0">
                <h2 id="connectors-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">存储连接器列表</h2>
                <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">
                  匹配 {{ visibleConnectors.length }} / 共 {{ connectors.length }} 条 · 支持 WebDAV / S3 / HTTP
                </p>
              </div>

              <div class="inline-flex flex-wrap rounded-md border border-gray-200 bg-gray-50 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.04]" role="tablist" aria-label="连接器健康筛选">
                <button
                  v-for="tab in CONNECTOR_STATUS_TABS"
                  :key="tab.key"
                  type="button"
                  role="tab"
                  :aria-selected="connectorStatusFilter === tab.key"
                  class="rounded px-2.5 py-1 font-semibold transition-colors"
                  :class="connectorStatusFilter === tab.key
                    ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white'
                    : 'text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200'"
                  @click="connectorStatusFilter = tab.key"
                >
                  {{ tab.label }} <span class="opacity-70">{{ connectorStatusTabCounts[tab.key] }}</span>
                </button>
              </div>
            </div>

            <!-- Filter toolbar: exact h-8 (32px) across all items -->
            <div class="flex shrink-0 flex-wrap items-center gap-2 border-b border-gray-100 px-4 py-2.5 dark:border-white/[0.06]">
              <div class="relative">
                <SearchOutline class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
                <input
                  v-model="connectorSearch"
                  class="ui-input !min-h-0 h-8 w-56 pl-8 pr-7 text-xs"
                  placeholder="搜索名称 / 端点 / Bucket / ID"
                  aria-label="搜索存储连接器"
                />
                <button
                  v-if="connectorSearch"
                  type="button"
                  class="absolute right-1.5 top-1/2 flex h-5 w-5 -translate-y-1/2 items-center justify-center rounded text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-white/10 dark:hover:text-gray-200"
                  aria-label="清空连接器搜索"
                  @click="connectorSearch = ''"
                >
                  <CloseOutline class="h-3.5 w-3.5" />
                </button>
              </div>

              <SelectMenu
                v-model="connectorKindFilter"
                :options="CONNECTOR_KIND_FILTER_OPTIONS"
                width-class="w-32"
                aria-label="按协议筛选"
              />

              <SelectMenu
                v-model="connectorNodeFilter"
                :options="connectorNodeFilterOptions"
                width-class="w-40"
                aria-label="按绑定节点筛选"
              />

              <button
                v-if="hasActiveConnectorFilters"
                type="button"
                class="ui-button !min-h-0 h-8 px-2.5 text-xs"
                @click="resetConnectorFilters"
              >
                清空筛选
              </button>
            </div>

            <!-- Skeleton -->
            <div v-if="connectorsLoading && !connectorsInitialLoaded" class="min-h-0 flex-1 divide-y divide-gray-100 overflow-hidden px-4 dark:divide-white/[0.06]" aria-busy="true">
              <div v-for="n in 5" :key="n" class="flex h-14 items-center gap-4">
                <div class="w-[32%] space-y-1.5">
                  <div class="h-3.5 w-3/4 rounded bg-gray-200 dark:bg-white/10"></div>
                  <div class="h-2.5 w-2/3 rounded bg-gray-100 dark:bg-white/[0.06]"></div>
                </div>
                <div class="h-4 w-[18%] rounded bg-gray-100 dark:bg-white/[0.06]"></div>
                <div class="h-4 w-[18%] rounded bg-gray-100 dark:bg-white/[0.06]"></div>
                <div class="h-5 w-16 rounded-full bg-gray-100 dark:bg-white/[0.06]"></div>
                <div class="h-3 flex-1 rounded bg-gray-100 dark:bg-white/[0.06]"></div>
              </div>
            </div>

            <!-- Empty -->
            <div v-else-if="!visibleConnectors.length" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center">
              <UiIcon name="storage" class="h-7 w-7 text-gray-400" />
              <p class="mt-2 text-sm font-medium text-gray-700 dark:text-gray-200">
                {{ connectors.length ? '当前筛选条件下暂无匹配连接器' : '尚未添加外部存储连接器' }}
              </p>
              <p class="mt-1 max-w-sm text-xs text-gray-500 dark:text-gray-400">
                {{ connectors.length ? '可切换状态标签或清空协议、节点筛选条件。' : '支持接入群晖 / 威联通 WebDAV、Garage / MinIO / R2 S3 以及 HTTP 静态源。' }}
              </p>
              <div class="mt-4 flex items-center gap-2">
                <button v-if="hasActiveConnectorFilters" type="button" class="ui-button min-h-8 px-3 text-xs" @click="resetConnectorFilters">清空筛选</button>
                <button type="button" class="ui-primary-button min-h-8 px-3 text-xs" @click="openCreateConnector">
                  <UiIcon name="add" class="h-4 w-4" />新建连接器
                </button>
              </div>
            </div>

            <!-- Connectors Table -->
            <div v-else class="min-h-0 flex-1 overflow-auto [scrollbar-gutter:stable]">
              <table class="w-full min-w-[700px] table-fixed text-left text-xs xl:min-w-0">
                <colgroup>
                  <col class="w-[32%]" />
                  <col class="w-[18%]" />
                  <col class="w-[18%]" />
                  <col class="w-[18%]" />
                  <col class="w-[14%]" />
                </colgroup>
                <thead class="ui-table-head sticky top-0 z-10 bg-gray-50 dark:bg-[#192220]">
                  <tr>
                    <th class="px-4 py-2.5">连接器 / 端点</th>
                    <th class="px-3 py-2.5">协议 / 位置</th>
                    <th class="px-3 py-2.5">绑定节点</th>
                    <th class="px-3 py-2.5">状态 / 延迟</th>
                    <th class="px-4 py-2.5 text-right">最近探测</th>
                  </tr>
                </thead>
                <tbody class="divide-y divide-gray-100 dark:divide-white/[0.06]">
                  <tr
                    v-for="connector in paginatedConnectors"
                    :key="connector.connector_id"
                    tabindex="0"
                    :aria-selected="connector.connector_id === selectedConnectorId"
                    class="h-14 cursor-pointer outline-none transition-colors focus-visible:bg-blue-50/70 dark:focus-visible:bg-white/[0.07]"
                    :class="connector.connector_id === selectedConnectorId
                      ? 'bg-blue-50/60 dark:bg-white/[0.05]'
                      : 'hover:bg-gray-50 dark:hover:bg-white/[0.025]'"
                    @click="selectConnector(connector)"
                    @keydown.enter.prevent="selectConnector(connector)"
                    @keydown.space.prevent="selectConnector(connector)"
                  >
                    <td class="px-4">
                      <div class="flex items-center gap-1.5">
                        <p class="truncate text-[13px] font-medium leading-5 text-gray-950 dark:text-gray-100" :title="connector.name">
                          {{ connector.name }}
                        </p>
                        <UiIcon
                          v-if="connector.has_credentials"
                          name="key"
                          class="h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400"
                          title="已保存加密凭据"
                        />
                      </div>
                      <p class="mt-0.5 truncate text-[11.5px] leading-4 text-gray-500 dark:text-gray-400" :title="connector.endpoint_url">
                        {{ connector.endpoint_url }}
                      </p>
                    </td>

                    <td class="px-3">
                      <span class="inline-flex whitespace-nowrap rounded border border-gray-200 bg-gray-50 px-1.5 py-0.5 text-[11px] font-semibold text-gray-700 dark:border-white/10 dark:bg-white/[0.04] dark:text-gray-200">
                        {{ connectorKindLabel(connector.kind) }}
                      </span>
                      <p class="mt-0.5 truncate text-[11.5px] text-gray-500 dark:text-gray-400" :title="connector.bucket || connector.base_path || '根路径'">
                        {{ connector.bucket || connector.base_path || '根路径' }}
                      </p>
                    </td>

                    <td class="px-3">
                      <div class="flex items-center gap-1.5 overflow-hidden">
                        <span
                          class="h-2 w-2 shrink-0 rounded-full"
                          :style="{ background: connector.node_id ? nodeColor(connector.node_id) : '#64748b' }"
                        ></span>
                        <span class="truncate text-gray-700 dark:text-gray-200" :title="nodeLabel(connector.node_id)">
                          {{ nodeShortLabel(connector.node_id) }}
                        </span>
                      </div>
                    </td>

                    <td class="whitespace-nowrap px-3">
                      <div class="flex items-center gap-2">
                        <span class="ui-status whitespace-nowrap" :class="connectorStatusClass(effectiveConnectorStatus(connector))">
                          {{ connectorStatusLabel(effectiveConnectorStatus(connector)) }}
                        </span>
                        <span class="truncate text-gray-500 dark:text-gray-400">
                          {{ formatLatencyMs(connector.last_latency_ms) }}
                        </span>
                      </div>
                    </td>

                    <td class="whitespace-nowrap px-4 text-right text-gray-500 dark:text-gray-400" :title="formatDate(connector.last_checked_at)">
                      {{ connector.last_checked_at ? formatTime(connector.last_checked_at) : '未探测' }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>

            <PaginationBar
              :total="visibleConnectors.length"
              :page="connectorPage"
              :page-size="connectorPageSize"
              :page-sizes="PAGE_SIZES"
              @update:page="connectorPage = $event"
              @update:page-size="handleConnectorPageSizeChange"
            />
          </section>

          <!-- Right: Connector Detail & Quick Actions Drawer -->
          <aside class="ui-panel flex max-h-[600px] min-h-[340px] flex-col overflow-hidden xl:max-h-none xl:min-h-0" aria-labelledby="connector-detail-title">
            <div class="flex min-h-14 shrink-0 items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
              <div class="min-w-0">
                <h2 id="connector-detail-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">连接器详情</h2>
                <p class="mt-0.5 truncate text-xs leading-4 text-gray-500 dark:text-gray-400">
                  {{ selectedConnector ? selectedConnector.connector_id : '配置参数与连通性探测' }}
                </p>
              </div>
              <span
                v-if="selectedConnector"
                class="ui-status shrink-0"
                :class="connectorStatusClass(effectiveConnectorStatus(selectedConnector))"
              >
                {{ connectorStatusLabel(effectiveConnectorStatus(selectedConnector)) }}
              </span>
            </div>

            <div v-if="!selectedConnector" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center text-xs text-gray-500 dark:text-gray-400">
              <p>暂无选中连接器</p>
              <p class="mt-1">选择左侧连接器或新建连接器以测试外部存储可达性。</p>
            </div>

            <template v-else>
              <div class="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 [scrollbar-gutter:stable]">
                <div class="min-w-0">
                  <div class="flex items-center gap-2">
                    <p class="truncate text-sm font-semibold leading-5 text-gray-950 dark:text-white" :title="selectedConnector.name">
                      {{ selectedConnector.name }}
                    </p>
                    <span class="rounded border border-gray-200 bg-gray-50 px-1.5 py-0.5 text-[11px] font-semibold text-gray-700 dark:border-white/10 dark:bg-white/[0.04] dark:text-gray-200">
                      {{ connectorKindLabel(selectedConnector.kind) }}
                    </span>
                  </div>
                  <div class="mt-1 flex items-center gap-1.5 text-xs text-gray-500 dark:text-gray-400">
                    <span class="truncate" :title="selectedConnector.endpoint_url">{{ selectedConnector.endpoint_url }}</span>
                    <button
                      type="button"
                      class="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-white/10 dark:hover:text-gray-200"
                      title="复制端点地址"
                      aria-label="复制端点地址"
                      @click="copyText(selectedConnector.endpoint_url, 'conn-url')"
                    >
                      <component :is="copiedKey === 'conn-url' ? CheckmarkCircleOutline : CopyOutline" class="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>

                <!-- Probe error / latest probe banner -->
                <div
                  v-if="selectedConnector.last_error_code"
                  class="rounded-md border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
                >
                  <p class="font-semibold">最近探测异常</p>
                  <p class="mt-0.5 leading-5">{{ probeErrorMessage(selectedConnector.last_error_code) }}</p>
                </div>
                <div
                  v-else-if="selectedConnectorProbe && selectedConnectorProbe.status === 'healthy'"
                  class="rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2.5 text-xs text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300"
                >
                  最近一次实时探测通过 · 响应延迟 {{ formatLatencyMs(selectedConnectorProbe.latency_ms) }}
                </div>

                <dl class="grid grid-cols-[5.5rem_minmax(0,1fr)] gap-y-2.5 text-xs leading-5">
                  <dt class="text-gray-500 dark:text-gray-400">连接器 ID</dt>
                  <dd class="flex items-center gap-1.5 text-gray-800 dark:text-gray-100">
                    <span class="truncate">{{ selectedConnector.connector_id }}</span>
                    <button
                      type="button"
                      class="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-white/10 dark:hover:text-gray-200"
                      title="复制连接器 ID"
                      aria-label="复制连接器 ID"
                      @click="copyText(selectedConnector.connector_id, 'conn-id')"
                    >
                      <component :is="copiedKey === 'conn-id' ? CheckmarkCircleOutline : CopyOutline" class="h-3 w-3" />
                    </button>
                  </dd>

                  <dt class="text-gray-500 dark:text-gray-400">绑定节点</dt>
                  <dd class="truncate text-gray-800 dark:text-gray-100" :title="nodeLabel(selectedConnector.node_id)">
                    {{ nodeLabel(selectedConnector.node_id) }}
                  </dd>

                  <template v-if="selectedConnector.kind === 's3'">
                    <dt class="text-gray-500 dark:text-gray-400">Bucket</dt>
                    <dd class="truncate text-gray-800 dark:text-gray-100">{{ selectedConnector.bucket || '—' }}</dd>
                    <dt class="text-gray-500 dark:text-gray-400">区域</dt>
                    <dd class="truncate text-gray-800 dark:text-gray-100">{{ selectedConnector.region || '—' }}</dd>
                  </template>

                  <dt class="text-gray-500 dark:text-gray-400">基础路径</dt>
                  <dd class="truncate text-gray-800 dark:text-gray-100">{{ selectedConnector.base_path || '根路径 (/)' }}</dd>

                  <dt class="text-gray-500 dark:text-gray-400">TLS 证书</dt>
                  <dd class="text-gray-800 dark:text-gray-100">{{ selectedConnector.verify_tls ? '严格校验' : '跳过证书校验' }}</dd>

                  <dt class="text-gray-500 dark:text-gray-400">凭据状态</dt>
                  <dd class="text-gray-800 dark:text-gray-100">
                    {{ selectedConnector.has_credentials ? '已保存加密凭据（Write-only）' : '无保存凭据（免密访问）' }}
                  </dd>

                  <dt class="text-gray-500 dark:text-gray-400">存储容量</dt>
                  <dd class="truncate text-gray-800 dark:text-gray-100">{{ connectorCapacity(selectedConnector) }}</dd>

                  <dt class="text-gray-500 dark:text-gray-400">探测延迟</dt>
                  <dd class="text-gray-800 dark:text-gray-100">{{ formatLatencyMs(selectedConnector.last_latency_ms) }}</dd>

                  <dt class="text-gray-500 dark:text-gray-400">最后探测</dt>
                  <dd class="text-gray-800 dark:text-gray-100">{{ formatDate(selectedConnector.last_checked_at) }}</dd>

                  <dt class="text-gray-500 dark:text-gray-400">更新时间</dt>
                  <dd class="text-gray-800 dark:text-gray-100">{{ formatDate(selectedConnector.updated_at) }}</dd>
                </dl>
              </div>

              <!-- Pinned h-12 footer matching PaginationBar -->
              <footer class="flex h-12 shrink-0 items-center gap-2 border-t border-gray-200 px-4 dark:border-white/10">
                <button
                  type="button"
                  class="ui-primary-button !min-h-0 h-8 px-3 text-xs"
                  :disabled="testingConnectorId === selectedConnector.connector_id || !selectedConnector.enabled"
                  @click="runConnectorTest(selectedConnector)"
                >
                  <UiIcon name="bolt" class="h-3.5 w-3.5" />
                  {{ testingConnectorId === selectedConnector.connector_id ? '探测中…' : '探测连通' }}
                </button>

                <button
                  type="button"
                  class="ui-button !min-h-0 h-8 px-2.5 text-xs"
                  :disabled="togglingConnectorId === selectedConnector.connector_id"
                  @click="toggleConnector(selectedConnector, !selectedConnector.enabled)"
                >
                  {{ selectedConnector.enabled ? '停用' : '启用' }}
                </button>

                <button
                  type="button"
                  class="ui-button !min-h-0 h-8 px-2.5 text-xs"
                  @click="openEditConnector(selectedConnector)"
                >
                  <UiIcon name="edit" class="h-3.5 w-3.5" />编辑
                </button>

                <button
                  type="button"
                  class="ui-icon-button ml-auto h-8 w-8 text-red-600 dark:text-red-300"
                  title="删除连接器"
                  aria-label="删除连接器"
                  @click="deleteTarget = selectedConnector"
                >
                  <UiIcon name="delete" class="h-4 w-4" />
                </button>
              </footer>
            </template>
          </aside>
        </div>
      </template>
    </main>

    <!-- ==================== CREATE / EDIT CONNECTOR MODAL ==================== -->
    <Teleport to="body">
      <div
        v-if="showConnectorModal"
        class="fixed inset-0 z-[80] flex items-center justify-center bg-black/60 p-4 tabular-nums"
        role="presentation"
        @click.self="closeConnectorModal"
      >
        <section
          class="ui-panel flex max-h-[calc(100vh-2rem)] w-full max-w-2xl flex-col overflow-hidden"
          role="dialog"
          aria-modal="true"
          aria-labelledby="connector-modal-title"
        >
          <header class="flex h-14 shrink-0 items-center justify-between border-b border-gray-200 px-4 sm:px-5 dark:border-white/10">
            <div class="min-w-0">
              <h2 id="connector-modal-title" class="truncate text-sm font-semibold text-gray-950 dark:text-white">
                {{ editingConnector ? '编辑存储连接器' : '新建存储连接器' }}
              </h2>
              <p class="mt-0.5 truncate text-xs text-gray-500 dark:text-gray-400">
                {{ editingConnector ? editingConnector.connector_id : '仅登记元数据与加密凭据，控制面不代理文件流量' }}
              </p>
            </div>
            <button type="button" class="ui-icon-button h-8 w-8" title="关闭" aria-label="关闭" @click="closeConnectorModal">
              <UiIcon name="close" class="h-4 w-4" />
            </button>
          </header>

          <form class="space-y-4 overflow-y-auto p-4 sm:p-5" @submit.prevent="saveConnector">
            <div
              v-if="formError"
              class="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
              role="alert"
            >
              {{ formError }}
            </div>

            <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div>
                <label for="conn-name" class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">连接器名称</label>
                <input
                  id="conn-name"
                  v-model="connectorForm.name"
                  class="ui-input !min-h-0 h-8 w-full text-xs"
                  maxlength="128"
                  placeholder="例如：HK-NAS-WebDAV / Garage-S3"
                  required
                />
              </div>
              <div>
                <span class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">协议类型</span>
                <SelectMenu
                  v-model="connectorForm.kind"
                  :options="CONNECTOR_KIND_FORM_OPTIONS"
                  aria-label="连接器协议类型"
                  class="flex w-full"
                  width-class="w-full"
                  @change="handleKindChange"
                />
              </div>
            </div>

            <div>
              <label for="conn-endpoint" class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">端点地址（HTTP / HTTPS）</label>
              <input
                id="conn-endpoint"
                v-model="connectorForm.endpoint_url"
                class="ui-input !min-h-0 h-8 w-full text-xs"
                type="url"
                placeholder="https://storage.example.com"
                required
              />
            </div>

            <!-- Symmetric 2-column grid (4 items for S3, 2 items for WebDAV/HTTP: zero orphan gaps) -->
            <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div v-if="connectorForm.kind === 's3'">
                <label for="conn-bucket" class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">Bucket 名称</label>
                <input
                  id="conn-bucket"
                  v-model="connectorForm.bucket"
                  class="ui-input !min-h-0 h-8 w-full text-xs"
                  placeholder="fognas-archive"
                  required
                />
              </div>
              <div v-if="connectorForm.kind === 's3'">
                <label for="conn-region" class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">区域（Region）</label>
                <input
                  id="conn-region"
                  v-model="connectorForm.region"
                  class="ui-input !min-h-0 h-8 w-full text-xs"
                  placeholder="us-east-1 / auto"
                />
              </div>
              <div>
                <label for="conn-base-path" class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">基础路径（可选）</label>
                <input
                  id="conn-base-path"
                  v-model="connectorForm.base_path"
                  class="ui-input !min-h-0 h-8 w-full text-xs"
                  placeholder="backups/prod"
                />
              </div>
              <div>
                <span class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">绑定节点（可选）</span>
                <SelectMenu
                  v-model="connectorForm.node_id"
                  :options="connectorFormNodeOptions"
                  aria-label="绑定存储节点"
                  class="flex w-full"
                  width-class="w-full"
                />
              </div>
            </div>

            <div class="flex flex-wrap gap-x-6 gap-y-2 border-t border-gray-200 pt-3.5 text-xs text-gray-700 dark:border-white/10 dark:text-gray-300">
              <label class="inline-flex cursor-pointer items-center gap-2">
                <input v-model="connectorForm.enabled" type="checkbox" class="h-4 w-4 rounded border-gray-300 text-emerald-600 focus:ring-emerald-600" />
                <span>创建后立即启用</span>
              </label>
              <label class="inline-flex cursor-pointer items-center gap-2">
                <input v-model="connectorForm.verify_tls" type="checkbox" class="h-4 w-4 rounded border-gray-300 text-emerald-600 focus:ring-emerald-600" />
                <span>严格校验 TLS 证书</span>
              </label>
            </div>

            <!-- Write-only Credentials Section -->
            <section class="border-t border-gray-200 pt-3.5 dark:border-white/10" aria-labelledby="credentials-title">
              <div class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <div>
                  <h3 id="credentials-title" class="text-xs font-semibold text-gray-950 dark:text-white">访问凭据（Write-only 加密存储）</h3>
                  <p class="mt-0.5 text-[11.5px] text-gray-500 dark:text-gray-400">凭据经 Fernet 加密入库后永不回传前端。</p>
                </div>
                <div v-if="editingConnector" class="sm:w-44">
                  <SelectMenu
                    v-model="credentialMode"
                    :options="CREDENTIAL_MODE_OPTIONS"
                    aria-label="凭据变更模式"
                    class="flex w-full"
                    width-class="w-full"
                  />
                </div>
              </div>

              <div v-if="!editingConnector || credentialMode === 'replace'" class="mt-3.5 space-y-3.5">
                <div class="sm:max-w-xs">
                  <span class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">认证方式</span>
                  <SelectMenu
                    v-model="authType"
                    :options="AUTH_TYPE_OPTIONS"
                    aria-label="认证方式"
                    class="flex w-full"
                    width-class="w-full"
                    @change="credentialForm = emptyCredentialForm()"
                  />
                </div>

                <div
                  v-if="authType !== 'none' && !storageBackend.credential_encryption_configured"
                  class="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300"
                >
                  当前控制面未配置 <code>CP_STORAGE_CREDENTIAL_KEY</code>，加密凭据无法保存；请先配置密钥或改选“无认证”。
                </div>

                <div v-if="connectorForm.kind === 's3' && authType === 's3_keys'" class="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
                  <div>
                    <label for="cred-ak" class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">Access Key ID</label>
                    <input id="cred-ak" v-model="credentialForm.access_key_id" class="ui-input !min-h-0 h-8 w-full text-xs" type="password" autocomplete="new-password" />
                  </div>
                  <div>
                    <label for="cred-sk" class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">Secret Access Key</label>
                    <input id="cred-sk" v-model="credentialForm.secret_access_key" class="ui-input !min-h-0 h-8 w-full text-xs" type="password" autocomplete="new-password" />
                  </div>
                  <div class="sm:col-span-2">
                    <label for="cred-st" class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">Session Token（可选）</label>
                    <input id="cred-st" v-model="credentialForm.session_token" class="ui-input !min-h-0 h-8 w-full text-xs" type="password" autocomplete="new-password" />
                  </div>
                </div>

                <div v-else-if="authType === 'basic'" class="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
                  <div>
                    <label for="cred-user" class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">用户名</label>
                    <input id="cred-user" v-model="credentialForm.username" class="ui-input !min-h-0 h-8 w-full text-xs" autocomplete="off" />
                  </div>
                  <div>
                    <label for="cred-pass" class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">密码</label>
                    <input id="cred-pass" v-model="credentialForm.password" class="ui-input !min-h-0 h-8 w-full text-xs" type="password" autocomplete="new-password" />
                  </div>
                </div>

                <div v-else-if="authType === 'bearer'">
                  <label for="cred-token" class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-400">Bearer Token</label>
                  <input id="cred-token" v-model="credentialForm.bearer_token" class="ui-input !min-h-0 h-8 w-full text-xs" type="password" autocomplete="new-password" />
                </div>
              </div>

              <p v-else-if="credentialMode === 'clear'" class="mt-3 text-xs text-amber-700 dark:text-amber-300">
                保存后将永久擦除服务端已加密的访问凭据。
              </p>
              <p v-else class="mt-3 text-xs text-gray-500 dark:text-gray-400">
                本次保存将原样保留服务端已加密的凭据。
              </p>
            </section>

            <footer class="flex justify-end gap-2 border-t border-gray-200 pt-3.5 dark:border-white/10">
              <button type="button" class="ui-button !min-h-0 h-8 px-3 text-xs" @click="closeConnectorModal">取消</button>
              <button type="submit" class="ui-primary-button !min-h-0 h-8 px-3.5 text-xs" :disabled="savingConnector">
                {{ savingConnector ? '保存中…' : (editingConnector ? '保存修改' : '创建连接器') }}
              </button>
            </footer>
          </form>
        </section>
      </div>
    </Teleport>

    <!-- Floating Toast -->
    <div
      v-if="toast"
      role="status"
      class="fixed bottom-20 right-6 z-[85] flex items-center gap-2 rounded-lg border px-3.5 py-2.5 text-xs font-medium shadow-lg"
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

    <!-- Delete Confirmation -->
    <ConfirmDialog
      v-if="deleteTarget"
      title="删除存储连接器"
      :message="`确认删除“${deleteTarget.name}”？服务端保存的加密凭据也会一并擦除，此操作不会删除外部存储中的实际文件。`"
      :confirm-text="deletingConnector ? '删除中…' : '确认删除'"
      type="danger"
      @confirm="confirmDeleteConnector"
      @cancel="deleteTarget = null"
    />
  </div>
</template>
