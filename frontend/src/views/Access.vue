<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  CheckmarkCircleOutline,
  CloseOutline,
  RefreshOutline,
  SearchOutline,
  ShieldCheckmarkOutline,
  WarningOutline,
} from '@vicons/ionicons5'
import {
  getOverlayHealth,
  listNetworkIdentities,
  listOverlayNodes,
  revokeNetworkIdentity,
} from '@/api/nodes'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import ConsolePageHeader from '@/components/ConsolePageHeader.vue'
import PaginationBar from '@/components/PaginationBar.vue'
import StatCard from '@/components/StatCard.vue'
import { formatApiError, formatTimeOnly } from '@/utils/nodeDisplay'

const activeTab = ref('nodes') // nodes | identities
const loading = ref(false)
const initialLoaded = ref(false)
const errorMessage = ref('')
const toast = ref(null)
const lastSyncedAt = ref('')

const overlayHealth = ref(null)
const overlayNodes = ref([])
const identities = ref([])

// Tab 1 filters & pagination
const nodeSearch = ref('')
const nodeStateFilter = ref('all') // all | online | offline
const nodePage = ref(1)
const nodePageSize = ref(8)

// Tab 2 filters & pagination
const identitySearch = ref('')
const identityStateFilter = ref('all') // all | bound | revoked
const identityPage = ref(1)
const identityPageSize = ref(8)
const PAGE_SIZES = [8, 12, 20, 50]

const revokeTarget = ref(null)
const revokingId = ref('')
let toastTimer = null

const NODE_TABS = [
  { key: 'all', label: '全部' },
  { key: 'online', label: '在线' },
  { key: 'offline', label: '离线' },
]

const IDENTITY_TABS = [
  { key: 'all', label: '全部' },
  { key: 'bound', label: '已绑定' },
  { key: 'revoked', label: '已撤销' },
]

function showToast(message, tone = 'success') {
  toast.value = { message, tone }
  if (toastTimer) window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => { toast.value = null }, 3000)
}

const isOverlayHealthy = computed(() => ['ok', 'healthy', 'online'].includes(String(overlayHealth.value?.status || '').toLowerCase()))
const onlineOverlayCount = computed(() => overlayNodes.value.filter((n) => n.online).length)
const offlineOverlayCount = computed(() => overlayNodes.value.length - onlineOverlayCount.value)
const boundIdentityCount = computed(() => identities.value.filter((i) => i.state === 'bound').length)
const revokedIdentityCount = computed(() => identities.value.filter((i) => i.state !== 'bound').length)

const nodeTabCounts = computed(() => ({
  all: overlayNodes.value.length,
  online: onlineOverlayCount.value,
  offline: offlineOverlayCount.value,
}))

const identityTabCounts = computed(() => ({
  all: identities.value.length,
  bound: boundIdentityCount.value,
  revoked: revokedIdentityCount.value,
}))

const hasNodeFilters = computed(() => Boolean(nodeStateFilter.value !== 'all' || nodeSearch.value.trim()))
const hasIdentityFilters = computed(() => Boolean(identityStateFilter.value !== 'all' || identitySearch.value.trim()))

const filteredOverlayNodes = computed(() => {
  const q = nodeSearch.value.trim().toLowerCase()
  return overlayNodes.value.filter((node) => {
    if (nodeStateFilter.value === 'online' && !node.online) return false
    if (nodeStateFilter.value === 'offline' && node.online) return false
    if (!q) return true
    return [node.id, node.given_name, node.name, ...(node.ip_addresses || []), ...(node.tags || [])]
      .some((v) => String(v || '').toLowerCase().includes(q))
  })
})

const filteredIdentities = computed(() => {
  const q = identitySearch.value.trim().toLowerCase()
  return identities.value.filter((item) => {
    if (identityStateFilter.value === 'bound' && item.state !== 'bound') return false
    if (identityStateFilter.value === 'revoked' && item.state === 'bound') return false
    if (!q) return true
    return [item.node_id, item.provider, item.provider_node_id, item.state, ...(item.addresses || [])]
      .some((v) => String(v || '').toLowerCase().includes(q))
  })
})

const nodePageCount = computed(() => Math.max(1, Math.ceil(filteredOverlayNodes.value.length / nodePageSize.value)))
const pagedOverlayNodes = computed(() => {
  const safe = Math.min(nodePage.value, nodePageCount.value)
  const start = (safe - 1) * nodePageSize.value
  return filteredOverlayNodes.value.slice(start, start + nodePageSize.value)
})

const identityPageCount = computed(() => Math.max(1, Math.ceil(filteredIdentities.value.length / identityPageSize.value)))
const pagedIdentities = computed(() => {
  const safe = Math.min(identityPage.value, identityPageCount.value)
  const start = (safe - 1) * identityPageSize.value
  return filteredIdentities.value.slice(start, start + identityPageSize.value)
})

function resetNodeFilters() {
  nodeStateFilter.value = 'all'
  nodeSearch.value = ''
  nodePage.value = 1
}

function resetIdentityFilters() {
  identityStateFilter.value = 'all'
  identitySearch.value = ''
  identityPage.value = 1
}

async function refreshAll() {
  loading.value = true
  errorMessage.value = ''
  try {
    const [healthRes, nodesRes, identitiesRes] = await Promise.allSettled([
      getOverlayHealth(),
      listOverlayNodes(),
      listNetworkIdentities(),
    ])
    overlayHealth.value = healthRes.status === 'fulfilled' ? healthRes.value : { status: 'unavailable' }
    overlayNodes.value = nodesRes.status === 'fulfilled' ? (nodesRes.value?.nodes || []) : []
    identities.value = identitiesRes.status === 'fulfilled' ? (identitiesRes.value || []) : []
    initialLoaded.value = true
    lastSyncedAt.value = new Date().toISOString()
  } catch (err) {
    errorMessage.value = formatApiError(err, '加载私网状态失败。')
  } finally {
    loading.value = false
  }
}

async function confirmRevoke() {
  if (!revokeTarget.value || revokingId.value) return
  const target = revokeTarget.value
  revokingId.value = target.identity_id
  errorMessage.value = ''
  try {
    await revokeNetworkIdentity(target.identity_id)
    revokeTarget.value = null
    await refreshAll()
    showToast(`已撤销节点 ${target.node_id} 的私网身份绑定`)
  } catch (err) {
    errorMessage.value = formatApiError(err, '撤销身份失败。')
    revokeTarget.value = null
  } finally {
    revokingId.value = ''
  }
}

watch([nodeStateFilter, nodeSearch], () => { nodePage.value = 1 })
watch([identityStateFilter, identitySearch], () => { identityPage.value = 1 })

onMounted(refreshAll)
onBeforeUnmount(() => {
  if (toastTimer) window.clearTimeout(toastTimer)
})
</script>

<template>
  <div class="flex min-h-full flex-col bg-[#f8fafc] tabular-nums dark:bg-[#0d1211] xl:h-full xl:overflow-hidden">
    <ConsolePageHeader
      title="设备与私网"
      description="统一管理 Headscale Overlay 控制面健康状态、私网隧道节点与控制面权威身份绑定。"
    >
      <template #badges>
        <span
          class="ui-status gap-1.5"
          :class="isOverlayHealthy
            ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300'
            : 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300'"
        >
          <span class="h-2 w-2 rounded-full" :class="isOverlayHealthy ? 'bg-emerald-500' : 'bg-amber-500'"></span>
          <span>Overlay · {{ overlayHealth?.status || '检测中' }}</span>
        </span>
      </template>

      <template #actions>
        <span v-if="lastSyncedAt" class="hidden whitespace-nowrap text-right text-xs text-gray-500 xl:inline dark:text-gray-400">
          同步 {{ formatTimeOnly(lastSyncedAt) }}
        </span>

        <div
          class="inline-flex h-9 items-center rounded-lg border border-gray-200 bg-gray-100/80 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.05]"
          role="tablist"
          aria-label="私网管理页签"
        >
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'nodes'"
            class="inline-flex h-8 items-center gap-1.5 rounded-md px-3 font-semibold transition-colors"
            :class="activeTab === 'nodes'
              ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]'
              : 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-200'"
            @click="activeTab = 'nodes'"
          >
            <span>Headscale 节点</span>
            <span class="opacity-75">{{ overlayNodes.length }}</span>
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'identities'"
            class="inline-flex h-8 items-center gap-1.5 rounded-md px-3 font-semibold transition-colors"
            :class="activeTab === 'identities'
              ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]'
              : 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-200'"
            @click="activeTab = 'identities'"
          >
            <span>已绑定身份</span>
            <span class="opacity-75">{{ identities.length }}</span>
          </button>
        </div>

        <button
          type="button"
          :disabled="loading"
          class="ui-button !min-h-0 h-9 px-3 text-xs"
          @click="refreshAll"
        >
          <RefreshOutline class="h-4 w-4" :class="loading ? 'animate-spin' : ''" />手动同步
        </button>
      </template>
    </ConsolePageHeader>

    <main class="mx-auto flex w-full max-w-[1520px] flex-1 flex-col gap-4 px-4 py-4 sm:px-5 xl:min-h-0 xl:overflow-hidden">
      <div
        v-if="errorMessage"
        role="alert"
        class="flex shrink-0 items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
      >
        <span class="flex min-w-0 items-center gap-2">
          <WarningOutline class="h-4 w-4 shrink-0" />
          <span class="truncate">{{ errorMessage }}</span>
        </span>
        <button type="button" class="ui-icon-button h-7 w-7" aria-label="关闭提示" @click="errorMessage = ''">
          <CloseOutline class="h-3.5 w-3.5" />
        </button>
      </div>

      <!-- Unified 4-StatCard KPI Row -->
      <section class="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4" aria-label="私网总览">
        <StatCard
          title="Overlay 控制面"
          :value="overlayHealth?.status || '未知'"
          icon="cloud_done"
          :subtitle="`Provider：${overlayHealth?.provider || 'headscale'}`"
        />
        <StatCard
          title="私网注册节点"
          :value="overlayNodes.length"
          icon="server"
          :subtitle="`在线 ${onlineOverlayCount} · 离线 ${offlineOverlayCount}`"
        />
        <StatCard
          title="权威绑定身份"
          :value="boundIdentityCount"
          icon="shield"
          :subtitle="`总记录 ${identities.length} · 已撤销 ${revokedIdentityCount}`"
        />
        <StatCard
          title="数据面信任边界"
          value="WireGuard"
          icon="verified"
          subtitle="撤销后立即阻断新令牌签发"
        />
      </section>

      <!-- TAB 1: Headscale Overlay Nodes -->
      <section
        v-if="activeTab === 'nodes'"
        class="ui-panel flex max-h-[560px] min-h-[340px] flex-1 flex-col overflow-hidden xl:max-h-none xl:min-h-0"
        aria-labelledby="overlay-nodes-title"
      >
        <div class="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
          <div>
            <h2 id="overlay-nodes-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">Headscale 私网节点</h2>
            <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">
              匹配 {{ filteredOverlayNodes.length }} / 共 {{ overlayNodes.length }} 台私网设备
            </p>
          </div>
          <div class="inline-flex rounded-md border border-gray-200 bg-gray-50 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.04]" role="tablist">
            <button
              v-for="tab in NODE_TABS"
              :key="tab.key"
              type="button"
              role="tab"
              :aria-selected="nodeStateFilter === tab.key"
              class="rounded px-2.5 py-1 font-semibold transition-colors"
              :class="nodeStateFilter === tab.key
                ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white'
                : 'text-gray-500 hover:text-gray-800 dark:text-gray-400'"
              @click="nodeStateFilter = tab.key"
            >
              {{ tab.label }} <span class="opacity-70">{{ nodeTabCounts[tab.key] }}</span>
            </button>
          </div>
        </div>

        <div class="flex shrink-0 flex-wrap items-center gap-2 border-b border-gray-100 px-4 py-2.5 dark:border-white/[0.06]">
          <div class="relative">
            <SearchOutline class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
            <input
              v-model="nodeSearch"
              class="ui-input !min-h-0 h-8 w-60 pl-8 pr-7 text-xs"
              placeholder="搜索节点名 / 私网 IP / 标签"
              aria-label="搜索私网节点"
            />
            <button
              v-if="nodeSearch"
              type="button"
              class="absolute right-1.5 top-1/2 flex h-5 w-5 -translate-y-1/2 items-center justify-center rounded text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-white/10"
              aria-label="清空搜索"
              @click="nodeSearch = ''"
            >
              <CloseOutline class="h-3.5 w-3.5" />
            </button>
          </div>
          <button v-if="hasNodeFilters" type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" @click="resetNodeFilters">
            清空筛选
          </button>
        </div>

        <div v-if="loading && !initialLoaded" class="flex flex-1 items-center justify-center py-12 text-xs text-gray-500">正在同步 Headscale 节点…</div>
        <div v-else-if="!pagedOverlayNodes.length" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center">
          <ShieldCheckmarkOutline class="h-7 w-7 text-gray-400" />
          <p class="mt-2 text-sm font-medium text-gray-700 dark:text-gray-200">
            {{ overlayNodes.length ? '当前筛选条件下暂无私网节点' : '暂无 Overlay 私网节点数据' }}
          </p>
          <p class="mt-1 max-w-sm text-xs text-gray-500 dark:text-gray-400">
            {{ overlayNodes.length ? '可切换在线状态标签或清空关键词筛选。' : '节点执行一键接入命令并连入 Headscale 后将自动显示在此。' }}
          </p>
          <button v-if="hasNodeFilters" type="button" class="ui-button mt-3 min-h-8 px-3 text-xs" @click="resetNodeFilters">清空筛选</button>
        </div>
        <div v-else class="min-h-0 flex-1 overflow-auto [scrollbar-gutter:stable]">
          <table class="w-full min-w-[680px] text-left text-xs">
            <thead class="ui-table-head sticky top-0 z-10 bg-gray-50 dark:bg-[#192220]">
              <tr>
                <th class="px-4 py-2.5">ID</th>
                <th class="px-3 py-2.5">设备名称</th>
                <th class="px-3 py-2.5">私网 IP 地址</th>
                <th class="px-3 py-2.5">状态</th>
                <th class="px-4 py-2.5">ACL 标签</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-gray-100 dark:divide-white/[0.06]">
              <tr v-for="node in pagedOverlayNodes" :key="node.id || node.name" class="h-14 whitespace-nowrap hover:bg-gray-50 dark:hover:bg-white/[0.025]">
                <td class="px-4 text-gray-600 dark:text-gray-300">{{ node.id || '—' }}</td>
                <td class="px-3 text-[13px] font-medium text-gray-950 dark:text-white">{{ node.given_name || node.name }}</td>
                <td class="px-3 text-gray-700 dark:text-gray-200">{{ (node.ip_addresses || []).join(', ') || '—' }}</td>
                <td class="px-3">
                  <span
                    class="ui-status"
                    :class="node.online
                      ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300'
                      : 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/[0.05] dark:text-gray-400'"
                  >
                    {{ node.online ? '在线' : '离线' }}
                  </span>
                </td>
                <td class="max-w-xs truncate px-4 text-gray-500 dark:text-gray-400">{{ (node.tags || []).join(', ') || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <PaginationBar
          :total="filteredOverlayNodes.length"
          :page="nodePage"
          :page-size="nodePageSize"
          :page-sizes="PAGE_SIZES"
          @update:page="nodePage = $event"
          @update:page-size="nodePageSize = $event; nodePage = 1"
        />
      </section>

      <!-- TAB 2: Bound Network Identities -->
      <section
        v-else
        class="ui-panel flex max-h-[560px] min-h-[340px] flex-1 flex-col overflow-hidden xl:max-h-none xl:min-h-0"
        aria-labelledby="identities-title"
      >
        <div class="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-gray-200 px-4 py-2 dark:border-white/10">
          <div>
            <h2 id="identities-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">已绑定网络身份</h2>
            <p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">
              匹配 {{ filteredIdentities.length }} / 共 {{ identities.length }} 条控制面权威身份记录
            </p>
          </div>
          <div class="inline-flex rounded-md border border-gray-200 bg-gray-50 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.04]" role="tablist">
            <button
              v-for="tab in IDENTITY_TABS"
              :key="tab.key"
              type="button"
              role="tab"
              :aria-selected="identityStateFilter === tab.key"
              class="rounded px-2.5 py-1 font-semibold transition-colors"
              :class="identityStateFilter === tab.key
                ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white'
                : 'text-gray-500 hover:text-gray-800 dark:text-gray-400'"
              @click="identityStateFilter = tab.key"
            >
              {{ tab.label }} <span class="opacity-70">{{ identityTabCounts[tab.key] }}</span>
            </button>
          </div>
        </div>

        <div class="flex shrink-0 flex-wrap items-center gap-2 border-b border-gray-100 px-4 py-2.5 dark:border-white/[0.06]">
          <div class="relative">
            <SearchOutline class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
            <input
              v-model="identitySearch"
              class="ui-input !min-h-0 h-8 w-60 pl-8 pr-7 text-xs"
              placeholder="搜索节点 ID / Provider 节点 / 地址"
              aria-label="搜索网络身份"
            />
            <button
              v-if="identitySearch"
              type="button"
              class="absolute right-1.5 top-1/2 flex h-5 w-5 -translate-y-1/2 items-center justify-center rounded text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-white/10"
              aria-label="清空搜索"
              @click="identitySearch = ''"
            >
              <CloseOutline class="h-3.5 w-3.5" />
            </button>
          </div>
          <button v-if="hasIdentityFilters" type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" @click="resetIdentityFilters">
            清空筛选
          </button>
        </div>

        <div v-if="loading && !initialLoaded" class="flex flex-1 items-center justify-center py-12 text-xs text-gray-500">正在加载网络身份…</div>
        <div v-else-if="!pagedIdentities.length" class="flex flex-1 flex-col items-center justify-center px-4 py-12 text-center">
          <ShieldCheckmarkOutline class="h-7 w-7 text-gray-400" />
          <p class="mt-2 text-sm font-medium text-gray-700 dark:text-gray-200">
            {{ identities.length ? '当前筛选条件下暂无匹配身份' : '暂无绑定的网络身份' }}
          </p>
          <p class="mt-1 max-w-sm text-xs text-gray-500 dark:text-gray-400">
            节点完成私网身份核验并与控制面绑定后，将显示权威绑定关系。
          </p>
          <button v-if="hasIdentityFilters" type="button" class="ui-button mt-3 min-h-8 px-3 text-xs" @click="resetIdentityFilters">清空筛选</button>
        </div>
        <div v-else class="min-h-0 flex-1 overflow-auto [scrollbar-gutter:stable]">
          <table class="w-full min-w-[680px] text-left text-xs">
            <thead class="ui-table-head sticky top-0 z-10 bg-gray-50 dark:bg-[#192220]">
              <tr>
                <th class="px-4 py-2.5">节点 ID</th>
                <th class="px-3 py-2.5">Provider 节点</th>
                <th class="px-3 py-2.5">分配地址</th>
                <th class="px-3 py-2.5">状态</th>
                <th class="px-4 py-2.5 text-right">操作</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-gray-100 dark:divide-white/[0.06]">
              <tr v-for="item in pagedIdentities" :key="item.identity_id" class="h-14 whitespace-nowrap hover:bg-gray-50 dark:hover:bg-white/[0.025]">
                <td class="px-4 text-[13px] font-medium text-gray-950 dark:text-white">{{ item.node_id }}</td>
                <td class="px-3 text-gray-600 dark:text-gray-300">{{ item.provider }}:{{ item.provider_node_id }}</td>
                <td class="px-3 text-gray-600 dark:text-gray-300">{{ (item.addresses || []).join(', ') || '—' }}</td>
                <td class="px-3">
                  <span
                    class="ui-status"
                    :class="item.state === 'bound'
                      ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300'
                      : 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/[0.05] dark:text-gray-400'"
                  >
                    {{ item.state === 'bound' ? '已绑定' : item.state }}
                  </span>
                </td>
                <td class="px-4 text-right">
                  <button
                    v-if="item.state === 'bound'"
                    type="button"
                    class="ui-button !min-h-0 h-8 px-2.5 text-xs text-red-600 dark:text-red-300"
                    :disabled="Boolean(revokingId)"
                    @click="revokeTarget = item"
                  >
                    {{ revokingId === item.identity_id ? '撤销中…' : '撤销绑定' }}
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <PaginationBar
          :total="filteredIdentities.length"
          :page="identityPage"
          :page-size="identityPageSize"
          :page-sizes="PAGE_SIZES"
          @update:page="identityPage = $event"
          @update:page-size="identityPageSize = $event; identityPage = 1"
        />
      </section>
    </main>

    <ConfirmDialog
      v-if="revokeTarget"
      title="确认撤销私网身份绑定？"
      :message="`撤销节点“${revokeTarget.node_id}”的网络身份后，该节点将无法继续获取新的跨节点传输授权。`"
      :confirm-text="revokingId ? '撤销中…' : '确认撤销'"
      type="danger"
      @confirm="confirmRevoke"
      @cancel="revokeTarget = null"
    />

    <div
      v-if="toast"
      role="status"
      class="fixed bottom-20 right-6 z-[85] flex items-center gap-2 rounded-lg border border-emerald-200 bg-white px-3.5 py-2.5 text-xs font-medium text-emerald-700 shadow-lg dark:border-emerald-500/30 dark:bg-[#151d1b] dark:text-emerald-300"
    >
      <CheckmarkCircleOutline class="h-4 w-4 shrink-0" />
      <span>{{ toast.message }}</span>
      <button type="button" class="ml-1 opacity-60 hover:opacity-100" aria-label="关闭通知" @click="toast = null">
        <CloseOutline class="h-3.5 w-3.5" />
      </button>
    </div>
  </div>
</template>
