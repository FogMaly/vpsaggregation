<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowBackOutline,
  CheckmarkCircleOutline,
  CloseOutline,
  RefreshOutline,
  WarningOutline,
} from '@vicons/ionicons5'
import {
  approveNode,
  createExecTask,
  getNode,
  getProviderProfile,
  listExecTasks,
  updateNode,
} from '@/api/nodes'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import ConsolePageHeader from '@/components/ConsolePageHeader.vue'
import NodeReadinessPanel from '@/components/NodeReadinessPanel.vue'
import NodeReconfigurePanel from '@/components/NodeReconfigurePanel.vue'
import PaginationBar from '@/components/PaginationBar.vue'
import StatCard from '@/components/StatCard.vue'
import {
  defaultAppOrigin,
  nodeInstallUrls,
  nodeMaintenanceCommand,
  reconfigureNodeManualCommand,
} from '@/utils/nodeInstall'
import {
  copyToClipboard,
  formatApiError,
  formatDateTime,
  formatDiskGb,
  formatLoad,
  formatMemoryMb,
  formatPercent as formatSharedPercent,
  formatTimeOnly,
  formatUptime,
  getNodeStatusMeta,
  parseNodeTagMetadata,
} from '@/utils/nodeDisplay'

const route = useRoute()
const router = useRouter()

const activeTab = ref('setup') // setup | profile | exec
const node = ref(null)
const loading = ref(false)
const saving = ref(false)
const installMode = ref('staged')
const loadError = ref('')
const saveError = ref('')
const toast = ref(null)
const lastSyncedAt = ref('')

const execCommand = ref('id && whoami && hostname')
const execTimeout = ref(30)
const execTasks = ref([])
const execLoading = ref(false)
const execError = ref('')
const execPage = ref(1)
const execPageSize = ref(6)

const providerProfile = ref(null)
const profileLoading = ref(false)
const profileError = ref('')
const confirmSpec = ref(null)
let toastTimer = null

const form = ref({
  name: '',
  ip_address: '',
  region: '',
})

const origin = defaultAppOrigin()
const { endpoint } = nodeInstallUrls(origin)
const legacyMetadata = computed(() => parseNodeTagMetadata(node.value?.tags))

function showToast(message, tone = 'success') {
  toast.value = { message, tone }
  if (toastTimer) window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => { toast.value = null }, 3000)
}

const statusMeta = computed(() => getNodeStatusMeta(node.value?.status, {
  hasHeartbeat: Boolean(node.value?.last_heartbeat_at),
}))

const formatMemory = formatMemoryMb
const formatDisk = formatDiskGb
const formatDate = (value) => formatDateTime(value)
const formatPercent = (value) => formatSharedPercent(value, { ratio: true, maximumFractionDigits: 0 })

function formatScore(value) {
  if (value === null || value === undefined) return '—'
  return `${Math.round(Number(value) * 100)}`
}

const capabilityCards = computed(() => {
  const current = node.value || {}
  const cards = [
    { label: 'CPU', value: current.cpu_cores ? `${current.cpu_cores} 核` : '—', sub: current.cpu_name || '型号待上报' },
    { label: '内存', value: formatMemory(current.memory_total_mb), sub: `使用率 ${Math.round(current.memory_usage_pct || 0)}%` },
    { label: '磁盘', value: formatDisk(current.disk_total_gb), sub: `使用率 ${Math.round(current.disk_used_pct || 0)}%` },
    { label: '系统负载', value: formatLoad(current), sub: '1 / 5 / 15 分钟' },
    { label: '操作系统', value: current.os_name || '—', sub: current.kernel_version || '内核待上报' },
    { label: 'CPU 架构', value: current.architecture || '—', sub: current.virtualization ? `虚拟化 ${current.virtualization}` : '虚拟化待上报' },
    { label: '活跃连接', value: `${current.tcp_connections || 0} TCP`, sub: `${current.udp_connections || 0} UDP` },
    { label: '在线时长', value: formatUptime(current.uptime_seconds), sub: current.last_heartbeat_at ? `心跳 ${formatDate(current.last_heartbeat_at)}` : '等待心跳' },
  ]
  if (legacyMetadata.value.migration_source) {
    cards.push(
      { label: '导入备注', value: legacyMetadata.value.legacy_note || '—', sub: legacyMetadata.value.legacy_billing || '导入资料' },
      { label: '导入 IPv6', value: legacyMetadata.value.legacy_ipv6 || '—', sub: '未校验连通性' },
      { label: '到期日期', value: legacyMetadata.value.expired_at || '—', sub: '导入记录' },
      { label: '导入来源', value: legacyMetadata.value.migration_source, sub: `版本 ${legacyMetadata.value.legacy_version || '—'}` },
    )
  }
  return cards
})

const providerProfileCards = computed(() => {
  const profile = providerProfile.value || {}
  const successCount = profile.success_count || 0
  const failureCount = profile.failure_count || 0
  return [
    { label: '有效信誉', value: formatScore(profile.effective_reputation_score), sub: `原始 ${formatScore(profile.reputation_score)}` },
    { label: '传输成功率', value: formatPercent(profile.success_rate), sub: `${successCount} 成功 / ${failureCount} 失败` },
    { label: '库存覆盖', value: `${profile.available_inventory_count || 0}/${profile.inventory_count || 0}`, sub: '可用 / 总库存' },
    { label: '最近失败', value: formatDate(profile.last_failure_at), sub: profile.last_success_at ? `最近成功 ${formatDate(profile.last_success_at)}` : '暂无成功记录' },
  ]
})

const nodeToken = computed(() => node.value?.access_token || '')

const accessSnippet = computed(() => {
  if (!node.value) return ''
  return [
    `NODE_ID=${node.value.node_id}`,
    `ENDPOINT=${endpoint}`,
    `TOKEN=${nodeToken.value || '<NODE_TOKEN>'}`,
    `NODE_NAME="${node.value.name}"`,
    `NODE_REGION=${node.value.region || '--'}`,
  ].join('\n')
})

const installPanels = computed(() => ([
  {
    key: 'staged',
    title: '分步手动执行',
    command: node.value ? reconfigureNodeManualCommand(origin, node.value.node_id) : '',
    desc: '先下载脚本查看内容再手动执行，适合排障场景。',
  },
  {
    key: 'verify',
    title: '运行状态校验',
    command: node.value ? nodeMaintenanceCommand(origin, '--status') : '',
    desc: '查看本机 Agent 服务运行状态与配置摘要。',
  },
]))

const activeInstallPanel = computed(() => (
  installPanels.value.find((panel) => panel.key === installMode.value) || installPanels.value[0]
))

const pagedExecTasks = computed(() => {
  const start = (execPage.value - 1) * execPageSize.value
  return execTasks.value.slice(start, start + execPageSize.value)
})

function syncForm() {
  form.value = {
    name: node.value?.name || '',
    ip_address: node.value?.ip_address || '',
    region: node.value?.region === '--' ? '' : (node.value?.region || ''),
  }
}

async function loadExecTasks() {
  if (!node.value) return
  execLoading.value = true
  execError.value = ''
  try {
    execTasks.value = await listExecTasks(node.value.node_id, { limit: 50 })
  } catch (error) {
    if (error?.response?.status === 404) {
      execTasks.value = []
    } else {
      execError.value = formatApiError(error, '执行记录加载失败')
    }
  } finally {
    execLoading.value = false
  }
}

async function loadProviderProfile() {
  if (!node.value?.node_id) return
  profileLoading.value = true
  profileError.value = ''
  try {
    providerProfile.value = await getProviderProfile(node.value.node_id)
  } catch (error) {
    providerProfile.value = null
    if (error?.response?.status !== 404) {
      profileError.value = formatApiError(error, '节点能力画像加载失败')
    }
  } finally {
    profileLoading.value = false
  }
}

function requestSubmitExecTask() {
  if (!node.value || !execCommand.value.trim()) return
  const timeoutSeconds = Number(execTimeout.value)
  if (!Number.isInteger(timeoutSeconds) || timeoutSeconds < 1 || timeoutSeconds > 300) {
    execError.value = '超时时间必须是 1–300 秒的整数'
    return
  }
  confirmSpec.value = {
    title: '确认下发 Root 远程命令？',
    message: `将在节点“${node.value.name}”上以 root 身份执行命令：${execCommand.value.slice(0, 80)}`,
    confirmText: '确认执行',
    type: 'danger',
    run: async () => {
      execLoading.value = true
      execError.value = ''
      try {
        await createExecTask(node.value.node_id, {
          command: execCommand.value,
          timeout_seconds: timeoutSeconds,
        })
        await loadExecTasks()
        showToast('远程命令已下发，等待 Agent 下次心跳领取')
      } catch (error) {
        execError.value = formatApiError(error, error?.message || '命令下发失败')
      } finally {
        execLoading.value = false
      }
    },
  }
}

function execStatusLabel(status) {
  return ({ queued: '排队中', running: '执行中', finished: '已完成' })[status] || status
}

function execStatusClass(status) {
  if (status === 'finished') return 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-300'
  if (status === 'running') return 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/25 dark:bg-blue-500/10 dark:text-blue-300'
  return 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/25 dark:bg-amber-500/10 dark:text-amber-300'
}

async function fetchNode() {
  loading.value = true
  loadError.value = ''
  try {
    node.value = await getNode(route.params.node_id)
    lastSyncedAt.value = new Date().toISOString()
    syncForm()
    await Promise.all([loadProviderProfile(), loadExecTasks()])
  } catch (error) {
    loadError.value = formatApiError(error, '节点详情加载失败')
  } finally {
    loading.value = false
  }
}

async function saveDraft() {
  if (!form.value.name.trim()) {
    saveError.value = '节点名称不能为空'
    return
  }
  saving.value = true
  saveError.value = ''
  try {
    node.value = await updateNode(route.params.node_id, {
      name: form.value.name.trim(),
      ip_address: form.value.ip_address.trim() || '',
      region: form.value.region.trim() || '--',
    })
    syncForm()
    showToast('节点基础信息已保存')
  } catch (error) {
    saveError.value = formatApiError(error, '保存失败')
  } finally {
    saving.value = false
  }
}

function requestMarkInstalled() {
  if (!form.value.ip_address.trim() || !form.value.region.trim()) {
    saveError.value = '标记为已接入前，请先填写 IP 地址与地区代码'
    return
  }
  confirmSpec.value = {
    title: '确认启用并标记节点已接入？',
    message: `将保存 IP 与地区配置，并批准节点“${node.value?.name || route.params.node_id}”正式参与调度。`,
    confirmText: '确认启用',
    type: 'info',
    run: async () => {
      saving.value = true
      saveError.value = ''
      try {
        await updateNode(route.params.node_id, {
          name: form.value.name.trim(),
          ip_address: form.value.ip_address.trim(),
          region: form.value.region.trim().toUpperCase(),
        })
        node.value = await approveNode(route.params.node_id)
        syncForm()
        showToast('节点已启用并标记为已接入')
      } catch (error) {
        saveError.value = formatApiError(error, error?.message || '启用节点失败')
      } finally {
        saving.value = false
      }
    },
  }
}

async function runConfirmSpec() {
  const fn = confirmSpec.value?.run
  confirmSpec.value = null
  if (fn) await fn()
}

async function copyText(text) {
  if (!text) return
  const ok = await copyToClipboard(text)
  showToast(ok ? '已复制到剪贴板' : '复制失败，请手动选中复制', ok ? 'success' : 'error')
}

onMounted(fetchNode)
onBeforeUnmount(() => {
  if (toastTimer) window.clearTimeout(toastTimer)
})
</script>

<template>
  <div class="flex min-h-full flex-col bg-[#f8fafc] tabular-nums dark:bg-[#0d1211] xl:h-full xl:overflow-hidden">
    <ConsolePageHeader
      :title="node?.name || '节点详情'"
      description="单节点接入配置、实时硬件与信誉画像及 Root 远程运维任务。"
    >
      <template #badges>
        <span v-if="node" class="ui-status gap-1.5" :class="statusMeta.badgeClass">
          <span class="h-2 w-2 rounded-full" :class="statusMeta.dotClass"></span>
          <span>{{ statusMeta.label }}</span>
        </span>
        <span v-if="node?.agent_version" class="ui-status border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/[0.05] dark:text-gray-300">
          Agent {{ node.agent_version }}
        </span>
      </template>

      <template #actions>
        <span v-if="lastSyncedAt" class="hidden whitespace-nowrap text-right text-xs text-gray-500 xl:inline dark:text-gray-400">
          同步 {{ formatTimeOnly(lastSyncedAt) }}
        </span>

        <div
          class="inline-flex h-9 items-center rounded-lg border border-gray-200 bg-gray-100/80 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.05]"
          role="tablist"
          aria-label="节点详情页签"
        >
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'setup'"
            class="inline-flex h-8 items-center rounded-md px-3 font-semibold transition-colors"
            :class="activeTab === 'setup' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]' : 'text-gray-600 hover:text-gray-900 dark:text-gray-400'"
            @click="activeTab = 'setup'"
          >
            接入与配置
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'profile'"
            class="inline-flex h-8 items-center rounded-md px-3 font-semibold transition-colors"
            :class="activeTab === 'profile' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]' : 'text-gray-600 hover:text-gray-900 dark:text-gray-400'"
            @click="activeTab = 'profile'"
          >
            硬件与画像
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'exec'"
            class="inline-flex h-8 items-center gap-1.5 rounded-md px-3 font-semibold transition-colors"
            :class="activeTab === 'exec' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]' : 'text-gray-600 hover:text-gray-900 dark:text-gray-400'"
            @click="activeTab = 'exec'"
          >
            <span>远程执行</span>
            <span class="opacity-75">{{ execTasks.length }}</span>
          </button>
        </div>

        <button type="button" class="ui-button !min-h-0 h-9 px-3 text-xs" @click="router.push('/nodes')">
          <ArrowBackOutline class="h-4 w-4" />返回列表
        </button>

        <button type="button" class="ui-button !min-h-0 h-9 px-3 text-xs" :disabled="loading" @click="fetchNode">
          <RefreshOutline class="h-4 w-4" :class="loading ? 'animate-spin' : ''" />手动同步
        </button>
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

      <div v-if="loading && !node" class="flex flex-1 items-center justify-center text-xs text-gray-500">
        正在加载节点详情…
      </div>

      <template v-else-if="node">
        <!-- Unified 4-StatCard KPI Row -->
        <section class="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4" aria-label="节点概览指标">
          <StatCard
            title="节点区域 / IP"
            :value="node.region || '--'"
            icon="server"
            :subtitle="node.ip_address || node.node_id"
          />
          <StatCard
            title="硬件规格"
            :value="node.cpu_cores ? `${node.cpu_cores}C / ${formatMemory(node.memory_total_mb)}` : '待上报'"
            icon="memory"
            :subtitle="`磁盘 ${formatDisk(node.disk_total_gb)} · 负载 ${formatLoad(node)}`"
          />
          <StatCard
            title="供给有效信誉"
            :value="providerProfile ? formatScore(providerProfile.effective_reputation_score) : '—'"
            icon="verified"
            :subtitle="providerProfile ? `库存 ${providerProfile.available_inventory_count || 0}/${providerProfile.inventory_count || 0}` : '完成副本上报后生成'"
          />
          <StatCard
            title="在线与心跳"
            :value="formatUptime(node.uptime_seconds)"
            icon="cloud_done"
            :subtitle="node.last_heartbeat_at ? `最近心跳 ${formatDate(node.last_heartbeat_at)}` : '等待首次心跳'"
          />
        </section>

        <!-- TAB 1: SETUP & ACCESS -->
        <div v-if="activeTab === 'setup'" class="min-h-0 flex-1 space-y-4 overflow-y-auto [scrollbar-gutter:stable]">
          <NodeReadinessPanel :node-id="node.node_id" />

          <div class="grid grid-cols-1 gap-4 xl:grid-cols-3">
            <section class="ui-panel p-4">
              <div class="mb-3 flex items-center justify-between">
                <div>
                  <h2 class="text-sm font-semibold text-gray-950 dark:text-white">接入环境变量</h2>
                  <p class="mt-0.5 text-xs text-gray-500">节点身份与控制面 API 端点。</p>
                </div>
                <button type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" @click="copyText(accessSnippet)">复制参数</button>
              </div>
              <pre class="ui-subpanel overflow-auto p-3 font-mono text-xs leading-6 text-emerald-700 dark:text-emerald-300"><code>{{ accessSnippet }}</code></pre>
            </section>

            <section class="ui-panel p-4">
              <div class="mb-3">
                <h2 class="text-sm font-semibold text-gray-950 dark:text-white">重新配置与运行校验</h2>
                <p class="mt-0.5 text-xs text-gray-500">在原设备复用本机身份恢复或检验服务状态。</p>
              </div>
              <NodeReconfigurePanel :node-id="node.node_id" />
              <div class="mt-3 flex flex-wrap gap-1.5">
                <button
                  v-for="panel in installPanels"
                  :key="panel.key"
                  type="button"
                  class="rounded-md border px-2.5 py-1 text-xs font-medium transition-colors"
                  :class="installMode === panel.key
                    ? 'border-blue-500/40 bg-blue-50 text-blue-700 dark:bg-blue-500/15 dark:text-blue-300'
                    : 'border-gray-200 text-gray-600 hover:bg-gray-50 dark:border-white/10 dark:text-gray-400'"
                  @click="installMode = panel.key"
                >
                  {{ panel.title }}
                </button>
              </div>
              <pre class="ui-subpanel mt-2.5 overflow-auto p-3 font-mono text-xs leading-5 text-sky-700 dark:text-sky-300"><code>{{ activeInstallPanel.command }}</code></pre>
              <div class="mt-2.5 flex items-center justify-between gap-2">
                <span class="text-xs text-gray-500">{{ activeInstallPanel.desc }}</span>
                <button type="button" class="ui-button !min-h-0 h-8 shrink-0 px-2.5 text-xs" @click="copyText(activeInstallPanel.command)">复制命令</button>
              </div>
            </section>

            <section class="ui-panel p-4">
              <div class="mb-3">
                <h2 class="text-sm font-semibold text-gray-950 dark:text-white">基础接入信息维护</h2>
                <p class="mt-0.5 text-xs text-gray-500">核对或回填节点名称、公网 IP 与地区代码。</p>
              </div>
              <div class="space-y-3">
                <label class="block text-xs font-medium">
                  <span class="mb-1 block text-gray-600 dark:text-gray-400">节点名称</span>
                  <input v-model="form.name" class="ui-input !min-h-0 h-8 w-full text-xs" />
                </label>
                <label class="block text-xs font-medium">
                  <span class="mb-1 block text-gray-600 dark:text-gray-400">IP 地址</span>
                  <input v-model="form.ip_address" class="ui-input !min-h-0 h-8 w-full text-xs" placeholder="例如: 1.2.3.4" />
                </label>
                <label class="block text-xs font-medium">
                  <span class="mb-1 block text-gray-600 dark:text-gray-400">地区代码</span>
                  <input v-model="form.region" class="ui-input !min-h-0 h-8 w-full text-xs uppercase" placeholder="HK / JP / US" />
                </label>
              </div>
              <p v-if="saveError" class="mt-2.5 text-xs text-red-600 dark:text-red-300">{{ saveError }}</p>
              <div class="mt-4 flex flex-wrap gap-2">
                <button type="button" class="ui-button !min-h-0 h-8 px-3 text-xs" :disabled="saving" @click="saveDraft">
                  {{ saving ? '保存中…' : '仅保存信息' }}
                </button>
                <button type="button" class="ui-primary-button !min-h-0 h-8 px-3 text-xs" :disabled="saving" @click="requestMarkInstalled">
                  {{ saving ? '提交中…' : '标记为已接入' }}
                </button>
              </div>
            </section>
          </div>
        </div>

        <!-- TAB 2: HARDWARE & PROVIDER PROFILE -->
        <div v-else-if="activeTab === 'profile'" class="min-h-0 flex-1 space-y-4 overflow-y-auto [scrollbar-gutter:stable]">
          <section class="ui-panel p-4">
            <div class="mb-3 flex items-center justify-between">
              <div>
                <h2 class="text-sm font-semibold text-gray-950 dark:text-white">实时硬件与系统能力</h2>
                <p class="mt-0.5 text-xs text-gray-500">由节点 Agent 心跳自动采集上报。</p>
              </div>
            </div>
            <div class="grid grid-cols-2 gap-3 md:grid-cols-4">
              <div v-for="item in capabilityCards" :key="item.label" class="ui-subpanel p-3.5">
                <p class="text-xs text-gray-500 dark:text-gray-400">{{ item.label }}</p>
                <p class="mt-1.5 text-sm font-bold text-gray-950 dark:text-white">{{ item.value }}</p>
                <p v-if="item.sub" class="mt-0.5 truncate text-xs text-gray-500">{{ item.sub }}</p>
              </div>
            </div>
          </section>

          <section class="ui-panel p-4">
            <div class="mb-3 flex items-center justify-between">
              <div>
                <h2 class="text-sm font-semibold text-gray-950 dark:text-white">供给节点信誉画像</h2>
                <p class="mt-0.5 text-xs text-gray-500">基于历史分块回执统计的有效信誉与库存覆盖。</p>
              </div>
              <button type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" :disabled="profileLoading" @click="loadProviderProfile">
                {{ profileLoading ? '刷新中…' : '刷新画像' }}
              </button>
            </div>
            <div v-if="providerProfile" class="space-y-3">
              <div class="grid grid-cols-2 gap-3 md:grid-cols-4">
                <div v-for="item in providerProfileCards" :key="item.label" class="ui-subpanel p-3.5">
                  <p class="text-xs text-gray-500 dark:text-gray-400">{{ item.label }}</p>
                  <p class="mt-1.5 text-sm font-bold text-gray-950 dark:text-white">{{ item.value }}</p>
                  <p v-if="item.sub" class="mt-0.5 truncate text-xs text-gray-500">{{ item.sub }}</p>
                </div>
              </div>
              <p class="rounded-md border border-blue-200 bg-blue-50 px-3.5 py-2.5 text-xs text-blue-800 dark:border-blue-500/25 dark:bg-blue-500/10 dark:text-blue-200">
                {{ providerProfile.reason || '等待更多传输回执形成精细画像。' }}
              </p>
            </div>
            <p v-else class="rounded-md border border-dashed border-gray-200 py-8 text-center text-xs text-gray-500 dark:border-white/10">
              {{ profileError || '暂无供给能力画像；节点上报文件副本或完成分块传输后将自动生成。' }}
            </p>
          </section>
        </div>

        <!-- TAB 3: ROOT REMOTE EXEC -->
        <section
          v-else
          class="ui-panel flex max-h-[560px] min-h-[340px] flex-1 flex-col overflow-hidden xl:max-h-none xl:min-h-0"
          aria-labelledby="exec-title"
        >
          <div class="flex min-h-14 shrink-0 items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
            <div>
              <h2 id="exec-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">Root 远程命令执行</h2>
              <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">由目标节点 Agent 拉取执行并回传 stdout / stderr / exit code</p>
            </div>
            <button type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" :disabled="execLoading" @click="loadExecTasks">
              {{ execLoading ? '同步中…' : '刷新结果' }}
            </button>
          </div>

          <div class="shrink-0 border-b border-gray-100 p-4 dark:border-white/[0.06]">
            <div class="grid grid-cols-1 gap-3 lg:grid-cols-[1fr_200px]">
              <textarea
                v-model="execCommand"
                class="ui-input min-h-20 p-3 font-mono text-xs"
                placeholder="例如: id && systemctl status nginx --no-pager"
              ></textarea>
              <div class="flex flex-col justify-between gap-2">
                <label class="block text-xs font-medium">
                  <span class="mb-1 block text-gray-500">超时秒数 (1–300s)</span>
                  <input v-model.number="execTimeout" class="ui-input !min-h-0 h-8 w-full text-xs" type="number" min="1" max="300" />
                </label>
                <button
                  type="button"
                  :disabled="execLoading || !execCommand.trim()"
                  class="ui-danger-button !min-h-0 h-8 w-full text-xs"
                  @click="requestSubmitExecTask"
                >
                  下发 Root 执行
                </button>
              </div>
            </div>
            <p v-if="execError" class="mt-2 text-xs text-red-600 dark:text-red-300">{{ execError }}</p>
          </div>

          <div v-if="!pagedExecTasks.length" class="flex flex-1 items-center justify-center py-12 text-xs text-gray-500">
            暂无远程执行记录
          </div>
          <div v-else class="min-h-0 flex-1 space-y-3 overflow-y-auto p-4 [scrollbar-gutter:stable]">
            <div v-for="task in pagedExecTasks" :key="task.task_id" class="ui-subpanel p-3.5">
              <div class="mb-2.5 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <p class="break-all font-mono text-xs font-semibold text-gray-900 dark:text-white">{{ task.command }}</p>
                  <p class="mt-0.5 text-[11px] text-gray-500">{{ task.task_id }} · exit {{ task.exit_code ?? '—' }}</p>
                </div>
                <span :class="execStatusClass(task.status)" class="ui-status">{{ execStatusLabel(task.status) }}</span>
              </div>
              <div class="grid grid-cols-1 gap-2.5 lg:grid-cols-2">
                <pre class="max-h-40 overflow-auto rounded border border-gray-200 bg-white p-2.5 font-mono text-xs whitespace-pre-wrap text-emerald-700 dark:border-white/10 dark:bg-black/35 dark:text-emerald-200"><code>{{ task.stdout || 'stdout 为空' }}</code></pre>
                <pre class="max-h-40 overflow-auto rounded border border-gray-200 bg-white p-2.5 font-mono text-xs whitespace-pre-wrap text-red-700 dark:border-white/10 dark:bg-black/35 dark:text-red-200"><code>{{ task.stderr || task.error || 'stderr 为空' }}</code></pre>
              </div>
            </div>
          </div>

          <PaginationBar
            :total="execTasks.length"
            :page="execPage"
            :page-size="execPageSize"
            :page-sizes="[6, 12, 24]"
            @update:page="execPage = $event"
            @update:page-size="execPageSize = $event; execPage = 1"
          />
        </section>
      </template>
    </main>

    <ConfirmDialog
      v-if="confirmSpec"
      :title="confirmSpec.title"
      :message="confirmSpec.message"
      :confirm-text="confirmSpec.confirmText"
      :type="confirmSpec.type"
      @confirm="runConfirmSpec"
      @cancel="confirmSpec = null"
    />

    <div
      v-if="toast"
      role="status"
      class="fixed bottom-20 right-6 z-[85] flex items-center gap-2 rounded-lg border px-3.5 py-2.5 text-xs font-medium shadow-lg"
      :class="toast.tone === 'error'
        ? 'border-red-200 bg-white text-red-700 dark:border-red-500/30 dark:bg-[#151d1b] dark:text-red-300'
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
