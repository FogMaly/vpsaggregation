<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import {
  CloseOutline,
  RefreshOutline,
  SearchOutline,
  WarningOutline,
} from '@vicons/ionicons5'
import { listNodes } from '@/api/nodes'
import ConsolePageHeader from '@/components/ConsolePageHeader.vue'
import PaginationBar from '@/components/PaginationBar.vue'
import SelectMenu from '@/components/SelectMenu.vue'
import StatCard from '@/components/StatCard.vue'
import WorldNodeMap from '@/components/WorldNodeMap.vue'
import { useThemeStore } from '@/stores/themeStore'
import {
  formatApiError,
  formatBandwidthMbps,
  formatDateTime,
  formatLatencyMs,
  formatPercent,
  formatTimeOnly,
  getNodeStatusMeta,
} from '@/utils/nodeDisplay'

const themeStore = useThemeStore()
const isDark = computed(() => themeStore.isDark)

const activeView = ref('topology') // topology | table
const insightTab = ref('markets') // markets | latency | bandwidth
const nodes = ref([])
const loading = ref(false)
const loadError = ref('')
const lastSyncedAt = ref('')

// Table filters & pagination
const searchQuery = ref('')
const statusFilter = ref('all') // all | online | degraded | pending
const regionFilter = ref('all')
const page = ref(1)
const pageSize = ref(8)
const PAGE_SIZES = [8, 12, 20, 50]

const STATUS_TABS = [
  { key: 'all', label: '全部' },
  { key: 'online', label: '在线' },
  { key: 'degraded', label: '异常' },
  { key: 'pending', label: '未就绪' },
]

const totalNodes = computed(() => nodes.value.length)
const nodeRows = computed(() => nodes.value.map((node) => ({
  raw: node,
  nodeId: node.node_id || node.id,
  name: node.name || node.node_id || node.id || '未命名节点',
  region: normalizeRegion(node.region),
  status: getNodeStatusMeta(node.status, { hasHeartbeat: Boolean(node.last_heartbeat_at) }),
  bandwidthMbps: finiteOrNull(node.free_bandwidth_mbps),
  rttMs: finiteOrNull(node.rtt_ms),
  packetLossPct: finiteOrNull(node.packet_loss_pct),
  lastHeartbeatAt: node.last_heartbeat_at || '',
})))

const onlineNodes = computed(() => nodeRows.value.filter((node) => node.status.key === 'online').length)
const degradedNodes = computed(() => nodeRows.value.filter((node) => ['degraded', 'offline'].includes(node.status.key)).length)
const pendingNodes = computed(() => nodeRows.value.filter((node) => node.status.key === 'pending').length)
const uninstalledNodes = computed(() => nodeRows.value.filter((node) => node.status.key === 'draft').length)
const onlineRate = computed(() => (totalNodes.value ? formatPercent((onlineNodes.value / totalNodes.value) * 100) : '0%'))
const totalFreeBandwidth = computed(() => nodeRows.value.reduce((sum, node) => sum + Math.max(0, node.bandwidthMbps || 0), 0))

const markets = computed(() => {
  const grouped = new Map()
  nodeRows.value.forEach((node) => {
    const current = grouped.get(node.region) || { name: node.region, fullName: regionName(node.region), online: 0, total: 0 }
    current.total += 1
    if (node.status.isOnline) current.online += 1
    grouped.set(node.region, current)
  })
  return Array.from(grouped.values()).map((market) => ({
    ...market,
    percent: market.total ? Math.round((market.online / market.total) * 100) : 0,
  })).sort((a, b) => b.total - a.total)
})

const regionOptions = computed(() => [
  { value: 'all', label: '全部区域' },
  ...markets.value.map((m) => ({ value: m.name, label: `${m.name} · ${m.fullName}` })),
])

const topLatencyNodes = computed(() => nodeRows.value
  .filter((node) => node.rttMs !== null)
  .sort((a, b) => a.rttMs - b.rttMs)
  .slice(0, 10))

const topBandwidthNodes = computed(() => nodeRows.value
  .filter((node) => node.bandwidthMbps !== null && node.bandwidthMbps > 0)
  .sort((a, b) => b.bandwidthMbps - a.bandwidthMbps)
  .slice(0, 10))

const statusTabCounts = computed(() => {
  const counts = { all: 0, online: 0, degraded: 0, pending: 0 }
  for (const row of nodeRows.value) {
    if (regionFilter.value !== 'all' && row.region !== regionFilter.value) continue
    counts.all += 1
    if (row.status.key === 'online') counts.online += 1
    else if (['degraded', 'offline'].includes(row.status.key)) counts.degraded += 1
    else counts.pending += 1
  }
  return counts
})

const hasFilters = computed(() => Boolean(
  statusFilter.value !== 'all' || regionFilter.value !== 'all' || searchQuery.value.trim(),
))

const filteredNodeRows = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  return nodeRows.value.filter((row) => {
    if (regionFilter.value !== 'all' && row.region !== regionFilter.value) return false
    if (statusFilter.value === 'online' && row.status.key !== 'online') return false
    if (statusFilter.value === 'degraded' && !['degraded', 'offline'].includes(row.status.key)) return false
    if (statusFilter.value === 'pending' && ['online', 'degraded', 'offline'].includes(row.status.key)) return false
    if (!q) return true
    return [row.name, row.nodeId, row.region, row.status.label].some((v) => String(v || '').toLowerCase().includes(q))
  })
})

const pageCount = computed(() => Math.max(1, Math.ceil(filteredNodeRows.value.length / pageSize.value)))
const pagedNodeRows = computed(() => {
  const safe = Math.min(page.value, pageCount.value)
  const start = (safe - 1) * pageSize.value
  return filteredNodeRows.value.slice(start, start + pageSize.value)
})

function resetFilters() {
  statusFilter.value = 'all'
  regionFilter.value = 'all'
  searchQuery.value = ''
  page.value = 1
}

function finiteOrNull(value) {
  if (value === null || value === undefined || value === '') return null
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

function formatPacketLoss(value) {
  return value === null ? '—' : formatPercent(value)
}

function formatDate(value) {
  return value ? formatDateTime(value, '未知') : '从未'
}

function normalizeRegion(region) {
  if (!region || region === '--') return 'UNSET'
  const value = String(region).trim().toUpperCase()
  const compact = value.replace(/[\s-]+/g, '')
  const underscored = value.replace(/[\s-]+/g, '_')
  const aliases = {
    USA: 'US', UNITED_STATES: 'US', UNITEDSTATES: 'US', AMERICA: 'US',
    UK: 'GB', UNITED_KINGDOM: 'GB', UNITEDKINGDOM: 'GB', ENGLAND: 'GB',
    HONGKONG: 'HK', HONG_KONG: 'HK', SINGAPORE: 'SG', JAPAN: 'JP',
  }
  return aliases[underscored] || aliases[compact] || value
}

function regionName(region) {
  return ({
    HK: '中国香港', JP: '日本', US: '美国', GB: '英国',
    SG: '新加坡', EU: '欧洲', DE: '德国', UNSET: '未设置区域',
  })[region] || region
}

async function fetchDashboard() {
  loading.value = true
  loadError.value = ''
  try {
    nodes.value = await listNodes({ limit: 1000 })
    lastSyncedAt.value = new Date().toISOString()
  } catch (error) {
    loadError.value = formatApiError(error, '节点总览加载失败')
  } finally {
    loading.value = false
  }
}

watch([statusFilter, regionFilter, searchQuery], () => { page.value = 1 })

onMounted(fetchDashboard)
</script>

<template>
  <div class="flex min-h-full flex-col bg-[#f8fafc] tabular-nums dark:bg-[#0d1211] xl:h-full xl:overflow-hidden">
    <ConsolePageHeader
      title="运行总览"
      :description="`当前纳管 ${totalNodes} 台节点，拓扑与关键运行指标以最近一次心跳为准。`"
    >
      <template #badges>
        <span class="ui-status gap-1.5 border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300">
          <span class="h-2 w-2 rounded-full bg-emerald-500"></span>
          <span>在线率 {{ onlineRate }}</span>
        </span>
      </template>

      <template #actions>
        <span v-if="lastSyncedAt" class="hidden whitespace-nowrap text-right text-xs text-gray-500 xl:inline dark:text-gray-400">
          同步 {{ formatTimeOnly(lastSyncedAt) }}
        </span>

        <div
          class="inline-flex h-9 items-center rounded-lg border border-gray-200 bg-gray-100/80 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.05]"
          role="tablist"
          aria-label="运行总览视图切换"
        >
          <button
            type="button"
            role="tab"
            :aria-selected="activeView === 'topology'"
            class="inline-flex h-8 items-center gap-1.5 rounded-md px-3 font-semibold transition-colors"
            :class="activeView === 'topology'
              ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]'
              : 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-200'"
            @click="activeView = 'topology'"
          >
            <span>全球拓扑与排行</span>
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeView === 'table'"
            class="inline-flex h-8 items-center gap-1.5 rounded-md px-3 font-semibold transition-colors"
            :class="activeView === 'table'
              ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]'
              : 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-200'"
            @click="activeView = 'table'"
          >
            <span>节点快照列表</span>
            <span class="opacity-75">{{ totalNodes }}</span>
          </button>
        </div>

        <button
          type="button"
          :disabled="loading"
          class="ui-button !min-h-0 h-9 px-3 text-xs"
          @click="fetchDashboard"
        >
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
        <button type="button" class="ui-icon-button h-7 w-7" aria-label="关闭错误" @click="loadError = ''">
          <CloseOutline class="h-3.5 w-3.5" />
        </button>
      </div>

      <!-- Unified 4-StatCard KPI Row -->
      <section class="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4" aria-label="节点关键指标">
        <StatCard
          title="在线节点"
          :value="`${onlineNodes} / ${totalNodes}`"
          icon="cloud_done"
          :subtitle="`${onlineRate} 当前在线服务中`"
        />
        <StatCard
          title="异常 / 离线"
          :value="degradedNodes"
          icon="warning"
          :subtitle="degradedNodes ? '需排查心跳延迟或服务负载' : '当前全部活跃节点健康'"
        />
        <StatCard
          title="未就绪节点"
          :value="pendingNodes + uninstalledNodes"
          icon="server"
          :subtitle="`待审批 ${pendingNodes} · 未安装 ${uninstalledNodes}`"
        />
        <StatCard
          title="空闲带宽合计"
          :value="formatBandwidthMbps(totalFreeBandwidth)"
          icon="speed"
          subtitle="按各在线节点上报空闲带宽汇总"
        />
      </section>

      <!-- ==================== VIEW 1: TOPOLOGY + RANKING DRAWER ==================== -->
      <div
        v-if="activeView === 'topology'"
        class="grid flex-1 grid-cols-1 gap-4 xl:min-h-0 xl:grid-cols-[minmax(0,1fr)_420px] 2xl:grid-cols-[minmax(0,1fr)_460px]"
      >
        <div class="flex max-h-[540px] min-h-[340px] flex-col xl:max-h-none xl:min-h-0">
          <WorldNodeMap
            :isDark="isDark"
            :markets="markets"
            :nodes="nodes"
            :totalNodes="totalNodes"
            :onlineNodes="onlineNodes"
          />
        </div>

        <aside class="ui-panel flex max-h-[540px] min-h-[340px] flex-col overflow-hidden xl:max-h-none xl:min-h-0" aria-label="区域与性能排行">
          <div class="flex min-h-14 shrink-0 items-center justify-between gap-2 border-b border-gray-200 px-4 py-2 dark:border-white/10">
            <div>
              <h2 class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">质量与覆盖洞察</h2>
              <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">区域健康度与实时探针排行</p>
            </div>
            <div class="inline-flex rounded-md border border-gray-200 bg-gray-50 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.04]" role="tablist">
              <button
                type="button"
                role="tab"
                :aria-selected="insightTab === 'markets'"
                class="rounded px-2.5 py-1 font-semibold transition-colors"
                :class="insightTab === 'markets' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white' : 'text-gray-500 dark:text-gray-400'"
                @click="insightTab = 'markets'"
              >
                区域 {{ markets.length }}
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="insightTab === 'latency'"
                class="rounded px-2.5 py-1 font-semibold transition-colors"
                :class="insightTab === 'latency' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white' : 'text-gray-500 dark:text-gray-400'"
                @click="insightTab = 'latency'"
              >
                低延迟
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="insightTab === 'bandwidth'"
                class="rounded px-2.5 py-1 font-semibold transition-colors"
                :class="insightTab === 'bandwidth' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white' : 'text-gray-500 dark:text-gray-400'"
                @click="insightTab = 'bandwidth'"
              >
                高带宽
              </button>
            </div>
          </div>

          <div class="min-h-0 flex-1 overflow-y-auto [scrollbar-gutter:stable]">
            <template v-if="insightTab === 'markets'">
              <div v-if="markets.length" class="divide-y divide-gray-100 dark:divide-white/[0.06]">
                <div v-for="market in markets" :key="market.name" class="flex items-center justify-between gap-3 px-4 py-3 text-xs">
                  <div class="min-w-0">
                    <p class="truncate text-[13px] font-semibold text-gray-950 dark:text-white">{{ market.fullName }}</p>
                    <p class="mt-0.5 text-gray-500 dark:text-gray-400">{{ market.name }} · {{ market.online }} / {{ market.total }} 在线</p>
                  </div>
                  <div class="flex shrink-0 items-center gap-2.5">
                    <div class="h-1.5 w-20 overflow-hidden rounded-full bg-gray-200 dark:bg-white/10">
                      <div
                        class="h-full rounded-full"
                        :class="market.percent === 100 ? 'bg-emerald-500' : market.percent > 0 ? 'bg-amber-500' : 'bg-red-500'"
                        :style="{ width: `${market.percent}%` }"
                      ></div>
                    </div>
                    <span
                      class="w-10 text-right font-semibold"
                      :class="market.percent === 100 ? 'text-emerald-600 dark:text-emerald-400' : market.percent > 0 ? 'text-amber-600 dark:text-amber-400' : 'text-red-600 dark:text-red-400'"
                    >
                      {{ market.percent }}%
                    </span>
                  </div>
                </div>
              </div>
              <p v-else class="px-4 py-12 text-center text-xs text-gray-500">暂无区域上报</p>
            </template>

            <template v-else-if="insightTab === 'latency'">
              <div v-if="topLatencyNodes.length" class="divide-y divide-gray-100 dark:divide-white/[0.06]">
                <RouterLink
                  v-for="node in topLatencyNodes"
                  :key="node.nodeId"
                  :to="`/nodes/${node.nodeId}`"
                  class="flex items-center justify-between gap-3 px-4 py-3 text-xs transition-colors hover:bg-gray-50 dark:hover:bg-white/[0.025]"
                >
                  <div class="min-w-0">
                    <p class="truncate text-[13px] font-medium text-gray-950 dark:text-white">{{ node.name }}</p>
                    <p class="mt-0.5 text-gray-500">{{ node.region }} · {{ node.status.label }}</p>
                  </div>
                  <span class="shrink-0 font-semibold text-emerald-600 dark:text-emerald-400">{{ formatLatencyMs(node.rttMs) }}</span>
                </RouterLink>
              </div>
              <p v-else class="px-4 py-12 text-center text-xs text-gray-500">暂无 RTT 上报</p>
            </template>

            <template v-else>
              <div v-if="topBandwidthNodes.length" class="divide-y divide-gray-100 dark:divide-white/[0.06]">
                <RouterLink
                  v-for="node in topBandwidthNodes"
                  :key="node.nodeId"
                  :to="`/nodes/${node.nodeId}`"
                  class="flex items-center justify-between gap-3 px-4 py-3 text-xs transition-colors hover:bg-gray-50 dark:hover:bg-white/[0.025]"
                >
                  <div class="min-w-0">
                    <p class="truncate text-[13px] font-medium text-gray-950 dark:text-white">{{ node.name }}</p>
                    <p class="mt-0.5 text-gray-500">{{ node.region }} · {{ node.status.label }}</p>
                  </div>
                  <span class="shrink-0 font-semibold text-blue-600 dark:text-blue-400">{{ formatBandwidthMbps(node.bandwidthMbps) }}</span>
                </RouterLink>
              </div>
              <p v-else class="px-4 py-12 text-center text-xs text-gray-500">暂无空闲带宽上报</p>
            </template>
          </div>

          <footer class="flex h-12 shrink-0 items-center justify-between border-t border-gray-200 px-4 text-xs text-gray-500 dark:border-white/10 dark:text-gray-400">
            <span>覆盖 {{ markets.length }} 个区域</span>
            <button type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" @click="activeView = 'table'">
              查看全部节点表格
            </button>
          </footer>
        </aside>
      </div>

      <!-- ==================== VIEW 2: ALL NODES SNAPSHOT TABLE ==================== -->
      <section
        v-else
        class="ui-panel flex max-h-[560px] min-h-[340px] flex-1 flex-col overflow-hidden xl:max-h-none xl:min-h-0"
        aria-labelledby="all-nodes-title"
      >
        <div class="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
          <div>
            <h2 id="all-nodes-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">全部节点运行快照</h2>
            <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">
              匹配 {{ filteredNodeRows.length }} / 共 {{ totalNodes }} 台 · 保持原始心跳语义
            </p>
          </div>
          <div class="inline-flex flex-wrap rounded-md border border-gray-200 bg-gray-50 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.04]" role="tablist">
            <button
              v-for="tab in STATUS_TABS"
              :key="tab.key"
              type="button"
              role="tab"
              :aria-selected="statusFilter === tab.key"
              class="rounded px-2.5 py-1 font-semibold transition-colors"
              :class="statusFilter === tab.key
                ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white'
                : 'text-gray-500 hover:text-gray-800 dark:text-gray-400'"
              @click="statusFilter = tab.key"
            >
              {{ tab.label }} <span class="opacity-70">{{ statusTabCounts[tab.key] }}</span>
            </button>
          </div>
        </div>

        <div class="flex shrink-0 flex-wrap items-center gap-2 border-b border-gray-100 px-4 py-2.5 dark:border-white/[0.06]">
          <div class="relative">
            <SearchOutline class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
            <input
              v-model="searchQuery"
              class="ui-input !min-h-0 h-8 w-56 pl-8 pr-7 text-xs"
              placeholder="搜索节点名称 / ID / 区域"
              aria-label="搜索节点快照"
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

          <SelectMenu
            v-model="regionFilter"
            :options="regionOptions"
            width-class="w-40"
            aria-label="按区域筛选"
          />

          <button v-if="hasFilters" type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" @click="resetFilters">
            清空筛选
          </button>
        </div>

        <div v-if="!pagedNodeRows.length" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center text-xs text-gray-500">
          <p class="text-sm font-medium text-gray-700 dark:text-gray-200">{{ loading ? '正在加载节点…' : '暂无匹配节点' }}</p>
          <button v-if="hasFilters" type="button" class="ui-button mt-3 min-h-8 px-3 text-xs" @click="resetFilters">清空筛选</button>
        </div>
        <div v-else class="min-h-0 flex-1 overflow-auto [scrollbar-gutter:stable]">
          <table class="w-full min-w-[780px] text-left text-xs">
            <thead class="ui-table-head sticky top-0 z-10 bg-gray-50 dark:bg-[#192220]">
              <tr>
                <th class="px-4 py-2.5">节点 / 区域</th>
                <th class="px-3 py-2.5">状态</th>
                <th class="px-3 py-2.5 text-right">空闲带宽</th>
                <th class="px-3 py-2.5 text-right">延迟</th>
                <th class="px-3 py-2.5 text-right">丢包</th>
                <th class="px-4 py-2.5 text-right">最近心跳</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-gray-100 whitespace-nowrap dark:divide-white/[0.06]">
              <tr v-for="node in pagedNodeRows" :key="node.nodeId" class="h-14 transition-colors hover:bg-gray-50 dark:hover:bg-white/[0.025]">
                <td class="px-4">
                  <RouterLink :to="`/nodes/${node.nodeId}`" class="text-[13px] font-medium text-gray-950 hover:underline dark:text-white">{{ node.name }}</RouterLink>
                  <p class="mt-0.5 text-[11px] text-gray-500">{{ node.region }} · {{ node.nodeId }}</p>
                </td>
                <td class="px-3">
                  <span :class="node.status.badgeClass" class="ui-status gap-1.5">
                    <span :class="node.status.dotClass" class="h-1.5 w-1.5 rounded-full"></span>
                    {{ node.status.label }}
                  </span>
                </td>
                <td class="px-3 text-right font-medium text-gray-700 dark:text-gray-200">{{ formatBandwidthMbps(node.bandwidthMbps) }}</td>
                <td class="px-3 text-right text-gray-700 dark:text-gray-200">{{ formatLatencyMs(node.rttMs) }}</td>
                <td class="px-3 text-right text-gray-700 dark:text-gray-200">{{ formatPacketLoss(node.packetLossPct) }}</td>
                <td class="px-4 text-right text-gray-500 dark:text-gray-400">{{ formatDate(node.lastHeartbeatAt) }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <PaginationBar
          :total="filteredNodeRows.length"
          :page="page"
          :page-size="pageSize"
          :page-sizes="PAGE_SIZES"
          @update:page="page = $event"
          @update:page-size="pageSize = $event; page = 1"
        />
      </section>
    </main>
  </div>
</template>
