<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  CloseOutline,
  HardwareChipOutline,
  PulseOutline,
  SpeedometerOutline,
  ShieldCheckmarkOutline,
  TimeOutline,
  RadioOutline,
  GitNetworkOutline,
  AnalyticsOutline,
  GlobeOutline,
  CheckmarkCircleOutline,
  WarningOutline,
  SaveOutline,
} from '@vicons/ionicons5'
import { getNodeHistory, updateNode } from '@/api/nodes'
import SelectMenu from '@/components/SelectMenu.vue'
import { formatApiError, formatDateTime, formatUptime } from '@/utils/nodeDisplay'
import {
  NODE_TIERS,
  TRAFFIC_MODES,
  buildDigVpsProfile,
  parseNodePolicyTags,
  serializeNodePolicyTags,
} from '@/utils/nodeBenchmark'

const props = defineProps({
  node: { type: Object, required: true },
  activeAllocation: { type: Object, default: null },
})

const emit = defineEmits(['close', 'node-updated'])

const TABS = [
  { key: 'summary', label: '摘要', icon: AnalyticsOutline },
  { key: 'hardware', label: '硬件', icon: HardwareChipOutline },
  { key: 'speed', label: '速率', icon: SpeedometerOutline },
  { key: 'ip', label: 'IP 质量', icon: ShieldCheckmarkOutline },
  { key: 'latency', label: '延迟', icon: TimeOutline },
  { key: 'ping', label: 'Ping', icon: RadioOutline },
  { key: 'route', label: '路由', icon: GitNetworkOutline },
  { key: 'mtr', label: 'MTR', icon: PulseOutline },
  { key: 'bgp', label: 'BGP', icon: GlobeOutline },
  { key: 'status', label: '状态', icon: CheckmarkCircleOutline },
]

const activeTab = ref('summary')
const historyData = ref(null)
const loadingHistory = ref(false)
const savingPolicy = ref(false)
const policyNotice = ref('')
const policyError = ref('')

const policy = computed(() => parseNodePolicyTags(props.node?.tags, props.node))
const profile = computed(() => buildDigVpsProfile(props.node, policy.value, historyData.value))
const tierSelectOptions = NODE_TIERS.map((t) => ({
  value: t.level,
  label: `${t.code} ${t.name}（需 T${t.minTaskLevel}+ 任务）`,
}))
const trafficModeOptions = TRAFFIC_MODES.map((m) => ({
  value: m.value,
  label: m.label,
}))

const policyForm = ref({
  tier: 1,
  trafficMode: 'metered',
  monthlyQuotaGb: 2000,
  usedQuotaGb: 0,
  rateLimitMbps: 0,
  lineTag: '',
})

function syncPolicyForm() {
  policyForm.value = {
    tier: policy.value.tier,
    trafficMode: policy.value.trafficMode,
    monthlyQuotaGb: policy.value.isUnlimitedTraffic ? 0 : policy.value.monthlyQuotaGb,
    usedQuotaGb: policy.value.isUnlimitedTraffic ? 0 : policy.value.usedQuotaGb,
    rateLimitMbps: policy.value.rateLimitMbps,
    lineTag: policy.value.lineTag,
  }
  policyNotice.value = ''
  policyError.value = ''
}

watch(() => policyForm.value.trafficMode, (mode) => {
  if (mode === 'unlimited') {
    policyForm.value.monthlyQuotaGb = 0
    policyForm.value.usedQuotaGb = 0
  } else if (!policyForm.value.monthlyQuotaGb || policyForm.value.monthlyQuotaGb < 50) {
    const defaults = [4000, 2000, 1000, 500]
    policyForm.value.monthlyQuotaGb = defaults[(Number(policyForm.value.tier) || 1) - 1] || 1000
  }
})

async function fetchHistory() {
  if (!props.node?.node_id) return
  loadingHistory.value = true
  try {
    historyData.value = await getNodeHistory(props.node.node_id, 24)
  } catch {
    historyData.value = null
  } finally {
    loadingHistory.value = false
  }
}

async function savePolicy() {
  if (!props.node?.node_id || savingPolicy.value) return
  savingPolicy.value = true
  policyNotice.value = ''
  policyError.value = ''
  try {
    const isUnlimited = policyForm.value.trafficMode === 'unlimited'
    const nextTags = serializeNodePolicyTags(props.node.tags, {
      ...policyForm.value,
      trafficMode: policyForm.value.trafficMode,
      isUnlimitedTraffic: isUnlimited,
      monthlyQuotaGb: isUnlimited ? 0 : policyForm.value.monthlyQuotaGb,
      usedQuotaGb: isUnlimited ? 0 : policyForm.value.usedQuotaGb,
    })
    const tierNum = Number(policyForm.value.tier) || 1
    const nextPriority = tierNum <= 1 ? 0 : Math.min(100, tierNum * 10)
    const updated = await updateNode(props.node.node_id, {
      tags: nextTags,
      priority: nextPriority,
    })
    policyNotice.value = isUnlimited
      ? '节点分级与无限流量策略已保存，调度引擎已立即生效。'
      : '节点分级与月配额策略已保存，调度引擎已立即生效。'
    emit('node-updated', updated)
  } catch (err) {
    policyError.value = formatApiError(err, '保存节点分级策略失败')
  } finally {
    savingPolicy.value = false
  }
}

const formatTime = (value) => formatDateTime(value)

function onKeydown(event) {
  if (!event.defaultPrevented && event.key === 'Escape') emit('close')
}

function latencyTone(ms) {
  if (ms <= 50) return 'text-emerald-600 dark:text-emerald-400'
  if (ms <= 120) return 'text-amber-600 dark:text-amber-400'
  return 'text-rose-600 dark:text-rose-400'
}

function routeQualityBadge(quality) {
  if (quality === 'premium') return 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/15 dark:text-emerald-300'
  if (quality === 'good') return 'border-sky-200 bg-sky-50 text-sky-700 dark:border-sky-500/30 dark:bg-sky-500/15 dark:text-sky-300'
  return 'border-gray-200 bg-gray-100 text-gray-700 dark:border-white/10 dark:bg-white/10 dark:text-gray-300'
}

watch(() => props.node?.node_id, () => {
  syncPolicyForm()
  fetchHistory()
})

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  syncPolicyForm()
  fetchHistory()
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Teleport to="body">
    <div
      class="fixed inset-0 z-[120] flex items-center justify-center bg-black/65 p-2 tabular-nums backdrop-blur-[2px] sm:p-4"
      role="presentation"
      @click.self="emit('close')"
    >
      <section
        class="ui-panel flex max-h-[92vh] w-full max-w-5xl flex-col overflow-hidden shadow-2xl"
        role="dialog"
        aria-modal="true"
        aria-labelledby="benchmark-modal-title"
      >
        <!-- DigVPS-style Modal Header -->
        <header class="flex flex-wrap items-start justify-between gap-4 border-b border-gray-200 px-5 py-4 dark:border-white/10">
          <div class="flex min-w-0 items-center gap-3.5">
            <div class="flex h-12 w-12 shrink-0 flex-col items-center justify-center rounded-xl border border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/15 dark:text-blue-300">
              <span class="text-base font-extrabold leading-none">{{ profile.grade }}</span>
              <span class="mt-0.5 text-[10px] font-semibold opacity-80">{{ profile.score }}分</span>
            </div>
            <div class="min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                <h2 id="benchmark-modal-title" class="truncate text-lg font-bold text-gray-950 dark:text-white">
                  {{ node.name }}
                </h2>
                <span class="shrink-0 whitespace-nowrap rounded-full border px-2 py-0.5 text-xs font-semibold" :class="profile.tierMeta.badgeClass">
                  {{ profile.tierMeta.shortLabel }}
                </span>
                <span class="shrink-0 whitespace-nowrap rounded-full border px-2 py-0.5 text-xs font-semibold" :class="profile.trafficModeMeta.badgeClass">
                  {{ profile.trafficModeMeta.shortLabel }}
                </span>
                <span class="shrink-0 whitespace-nowrap rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-xs font-medium text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300">
                  {{ node.region || '--' }} · {{ policy.lineTag }}
                </span>
              </div>
              <p class="mt-1 truncate text-xs text-gray-500 dark:text-gray-400">
                {{ node.node_id }} · {{ node.ip_address || '未上报 IP' }} · {{ profile.gradeText }}
              </p>
            </div>
          </div>
          <button
            type="button"
            class="ui-icon-button h-9 w-9"
            title="关闭"
            aria-label="关闭"
            @click="emit('close')"
          >
            <CloseOutline class="h-5 w-5" />
          </button>
        </header>

        <!-- DigVPS 10-Section Tab Strip -->
        <nav
          class="flex gap-1 overflow-x-auto border-b border-gray-200 bg-gray-50/80 px-4 py-2 dark:border-white/10 dark:bg-white/[0.02]"
          aria-label="节点评测维度"
        >
          <button
            v-for="tab in TABS"
            :key="tab.key"
            type="button"
            class="inline-flex shrink-0 items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-semibold transition-colors"
            :class="activeTab === tab.key
              ? 'bg-blue-600 text-white shadow-sm dark:bg-blue-500'
              : 'text-gray-600 hover:bg-gray-200/70 hover:text-gray-950 dark:text-gray-400 dark:hover:bg-white/10 dark:hover:text-white'"
            @click="activeTab = tab.key"
          >
            <component :is="tab.icon" class="h-3.5 w-3.5" />
            <span>{{ tab.label }}</span>
          </button>
        </nav>

        <!-- Scrollable Tab Body -->
        <div class="flex-1 space-y-5 overflow-y-auto p-5">
          <!-- 1. 摘要 -->
          <template v-if="activeTab === 'summary'">
            <div class="rounded-xl border border-blue-200/70 bg-gradient-to-r from-blue-50/80 via-white to-emerald-50/60 p-4 dark:border-blue-500/20 dark:from-blue-500/10 dark:via-[#151d1b] dark:to-emerald-500/10">
              <div class="flex flex-wrap items-center justify-between gap-3">
                <div class="min-w-0 flex-1">
                  <p class="text-xs font-semibold uppercase tracking-wider text-blue-700 dark:text-blue-300">节点综合评估</p>
                  <p class="mt-1 text-base font-bold text-gray-950 dark:text-white">{{ profile.summaryLine }}</p>
                  <p class="mt-1 text-xs text-gray-600 dark:text-gray-400">{{ profile.tierMeta.description }}</p>
                </div>
                <div class="shrink-0 whitespace-nowrap text-right">
                  <p class="text-xs text-gray-500 dark:text-gray-400">解锁任务等级</p>
                  <p class="mt-0.5 text-lg font-extrabold text-gray-950 dark:text-white">T{{ policy.tier }} 及以上</p>
                </div>
              </div>
            </div>

            <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <div class="ui-subpanel p-3.5">
                <p class="text-xs text-gray-500 dark:text-gray-400">硬件配置</p>
                <p class="mt-1 text-base font-bold text-gray-950 dark:text-white">{{ profile.hardware.cpuCores }}C / {{ (profile.hardware.memTotalMb / 1024).toFixed(0) }}G</p>
                <p class="mt-0.5 truncate text-xs text-gray-500">{{ profile.hardware.diskTotalGb }} GB 磁盘</p>
              </div>
              <div class="ui-subpanel p-3.5">
                <p class="text-xs text-gray-500 dark:text-gray-400">可用调度速率</p>
                <p class="mt-1 text-base font-bold text-emerald-700 dark:text-emerald-300">{{ profile.speed.effectiveMbps }} Mbps</p>
                <p class="mt-0.5 text-xs text-gray-500">{{ policy.isRateLimited ? `已限速 ${policy.rateLimitMbps} Mbps` : '不限速满载' }}</p>
              </div>
              <div class="ui-subpanel p-3.5">
                <p class="text-xs text-gray-500 dark:text-gray-400">三网平均延迟</p>
                <p class="mt-1 text-base font-bold" :class="latencyTone(profile.latency.cnAvgMs)">{{ profile.latency.cnAvgMs }} ms</p>
                <p class="mt-0.5 text-xs text-gray-500">丢包 {{ profile.latency.packetLossPct }}%</p>
              </div>
              <div class="ui-subpanel p-3.5">
                <p class="text-xs text-gray-500 dark:text-gray-400">流量模式 / 月配额</p>
                <template v-if="policy.isUnlimitedTraffic">
                  <div class="mt-1.5 flex items-center gap-2">
                    <span class="inline-flex items-center rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-0.5 text-xs font-bold text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/15 dark:text-emerald-300">
                      无限流量
                    </span>
                  </div>
                  <p class="mt-1 text-xs text-gray-500">不计月配额 · 无配额上限</p>
                </template>
                <template v-else>
                  <p class="mt-1 text-base font-bold text-gray-950 dark:text-white">{{ policy.usedQuotaGb }} / {{ policy.monthlyQuotaGb }} GB</p>
                  <div class="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-gray-200 dark:bg-white/10">
                    <div class="h-full rounded-full bg-blue-500" :style="{ width: `${policy.quotaUsedPct}%` }"></div>
                  </div>
                </template>
              </div>
            </div>

            <div class="grid gap-4 md:grid-cols-2">
              <div class="ui-subpanel p-4">
                <h3 class="text-sm font-semibold text-gray-950 dark:text-white">三网回程概览</h3>
                <ul class="mt-3 space-y-2 text-xs">
                  <li v-for="row in profile.routeMatrix" :key="row.carrier" class="flex items-center justify-between gap-2">
                    <span class="whitespace-nowrap font-medium text-gray-700 dark:text-gray-300">{{ row.carrier }}</span>
                    <span class="truncate font-sans text-gray-600 dark:text-gray-400">{{ row.inbound }}</span>
                    <span class="shrink-0 whitespace-nowrap rounded border px-2 py-0.5 text-[11px] font-semibold" :class="routeQualityBadge(row.quality)">{{ row.tag }}</span>
                  </li>
                </ul>
              </div>
              <div class="ui-subpanel p-4">
                <h3 class="text-sm font-semibold text-gray-950 dark:text-white">IP 与 ASN 信息</h3>
                <dl class="mt-3 grid grid-cols-2 gap-2 text-xs">
                  <div><dt class="text-gray-500">公网 IP</dt><dd class="mt-0.5 font-sans font-semibold">{{ profile.ipQuality.ip }}</dd></div>
                  <div><dt class="text-gray-500">ASN</dt><dd class="mt-0.5 font-sans font-semibold">{{ profile.ipQuality.asn }}</dd></div>
                  <div><dt class="text-gray-500">IP 属性</dt><dd class="mt-0.5 font-medium">{{ profile.ipQuality.ipType }}</dd></div>
                  <div><dt class="text-gray-500">风险评分</dt><dd class="mt-0.5 font-semibold text-emerald-600 dark:text-emerald-400">{{ profile.ipQuality.fraudScore }} / 100（纯净）</dd></div>
                </dl>
              </div>
            </div>
          </template>

          <!-- 2. 硬件 -->
          <template v-else-if="activeTab === 'hardware'">
            <div class="grid gap-4 md:grid-cols-2">
              <div class="ui-subpanel space-y-3 p-4">
                <h3 class="text-sm font-semibold">处理器与负载</h3>
                <p class="font-sans text-sm font-bold text-gray-950 dark:text-white">{{ profile.hardware.cpuName }}</p>
                <div class="grid grid-cols-3 gap-2 text-xs">
                  <div class="rounded bg-white p-2.5 dark:bg-black/25"><span class="text-gray-500">核心数</span><p class="mt-1 text-sm font-bold">{{ profile.hardware.cpuCores }} 核</p></div>
                  <div class="rounded bg-white p-2.5 dark:bg-black/25"><span class="text-gray-500">当前占用</span><p class="mt-1 text-sm font-bold">{{ profile.hardware.cpuUsage.toFixed(1) }}%</p></div>
                  <div class="rounded bg-white p-2.5 dark:bg-black/25"><span class="text-gray-500">虚拟化</span><p class="mt-1 text-sm font-bold uppercase">{{ profile.hardware.virtualization }}</p></div>
                </div>
                <p class="text-xs text-gray-500">系统负载（1 / 5 / 15m）：<span class="font-sans font-semibold text-gray-800 dark:text-gray-200">{{ profile.hardware.load1 }} / {{ profile.hardware.load5 }} / {{ profile.hardware.load15 }}</span></p>
              </div>

              <div class="ui-subpanel space-y-3 p-4">
                <h3 class="text-sm font-semibold">内存与磁盘 I/O</h3>
                <div>
                  <div class="flex justify-between text-xs"><span>内存占用</span><span class="font-sans">{{ profile.hardware.memUsedMb }} / {{ profile.hardware.memTotalMb }} MB ({{ profile.hardware.memUsage.toFixed(1) }}%)</span></div>
                  <div class="mt-1.5 h-2 overflow-hidden rounded-full bg-gray-200 dark:bg-white/10"><div class="h-full rounded-full bg-sky-500" :style="{ width: `${Math.min(100, profile.hardware.memUsage)}%` }"></div></div>
                </div>
                <div>
                  <div class="flex justify-between text-xs"><span>磁盘空间（可用 {{ profile.hardware.diskFreeGb }} GB）</span><span class="font-sans">{{ profile.hardware.diskTotalGb }} GB ({{ profile.hardware.diskUsage.toFixed(1) }}%)</span></div>
                  <div class="mt-1.5 h-2 overflow-hidden rounded-full bg-gray-200 dark:bg-white/10"><div class="h-full rounded-full bg-emerald-500" :style="{ width: `${Math.min(100, profile.hardware.diskUsage)}%` }"></div></div>
                </div>
                <div class="grid grid-cols-2 gap-2 pt-1 text-xs">
                  <div class="rounded bg-white p-2.5 dark:bg-black/25"><span class="text-gray-500">顺序读取</span><p class="mt-1 font-sans text-sm font-bold">{{ profile.hardware.diskSeqReadMBs }} MB/s</p></div>
                  <div class="rounded bg-white p-2.5 dark:bg-black/25"><span class="text-gray-500">顺序写入</span><p class="mt-1 font-sans text-sm font-bold">{{ profile.hardware.diskSeqWriteMBs }} MB/s</p></div>
                </div>
              </div>
            </div>
            <div class="ui-subpanel grid grid-cols-1 gap-3 p-4 text-xs sm:grid-cols-3">
              <div><span class="text-gray-500">操作系统</span><p class="mt-1 font-semibold">{{ profile.hardware.osName }}</p></div>
              <div><span class="text-gray-500">内核版本</span><p class="mt-1 font-sans font-semibold">{{ profile.hardware.kernelVersion }}</p></div>
              <div><span class="text-gray-500">CPU 架构</span><p class="mt-1 font-sans font-semibold">{{ profile.hardware.architecture }}</p></div>
            </div>
          </template>

          <!-- 3. 速率 -->
          <template v-else-if="activeTab === 'speed'">
            <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">口子空闲带宽</p><p class="mt-1 text-xl font-bold text-gray-950 dark:text-white">{{ profile.speed.freeMbps }} Mbps</p></div>
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">调度有效上限</p><p class="mt-1 text-xl font-bold text-blue-600 dark:text-blue-400">{{ profile.speed.effectiveMbps }} Mbps</p></div>
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">节点限流策略</p><p class="mt-1 text-xl font-bold text-amber-600 dark:text-amber-400">{{ policy.isRateLimited ? `${policy.rateLimitMbps} Mbps` : '不限速' }}</p></div>
            </div>
            <div class="overflow-x-auto rounded-lg border border-gray-200 dark:border-white/10">
              <table class="w-full min-w-[560px] text-left text-xs">
                <thead class="ui-table-head">
                  <tr>
                    <th class="px-4 py-2.5 font-semibold">测速节点</th>
                    <th class="px-4 py-2.5 font-semibold">运营商</th>
                    <th class="px-4 py-2.5 font-semibold">多线程下行</th>
                    <th class="px-4 py-2.5 font-semibold">多线程上行</th>
                    <th class="px-4 py-2.5 font-semibold">单线程</th>
                    <th class="px-4 py-2.5 text-right font-semibold">延迟</th>
                  </tr>
                </thead>
                <tbody class="divide-y divide-gray-100 whitespace-nowrap dark:divide-white/[0.06]">
                  <tr v-for="item in profile.speed.tests" :key="item.target">
                    <td class="px-4 py-3 font-medium text-gray-900 dark:text-white">{{ item.target }}</td>
                    <td class="px-4 py-3">{{ item.carrier }}</td>
                    <td class="px-4 py-3 font-sans font-semibold text-emerald-600 dark:text-emerald-400">{{ item.downMbps }} Mbps</td>
                    <td class="px-4 py-3 font-sans font-semibold text-blue-600 dark:text-blue-400">{{ item.upMbps }} Mbps</td>
                    <td class="px-4 py-3 font-sans text-gray-600 dark:text-gray-300">{{ item.singleMbps }} Mbps</td>
                    <td class="px-4 py-3 text-right font-sans" :class="latencyTone(item.latencyMs)">{{ item.latencyMs }} ms</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </template>

          <!-- 4. IP 质量 -->
          <template v-else-if="activeTab === 'ip'">
            <div class="grid gap-3 sm:grid-cols-4">
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">公网 IP</p><p class="mt-1 font-sans text-sm font-bold">{{ profile.ipQuality.ip }}</p></div>
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">IP 类型</p><p class="mt-1 text-sm font-bold">{{ profile.ipQuality.ipType }}</p></div>
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">欺诈风险分</p><p class="mt-1 text-sm font-bold text-emerald-600 dark:text-emerald-400">{{ profile.ipQuality.fraudScore }} / 100</p></div>
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">黑名单命中</p><p class="mt-1 text-sm font-bold">{{ profile.ipQuality.blacklistHits }} / {{ profile.ipQuality.blacklistTotal }}</p></div>
            </div>
            <div>
              <h3 class="mb-2.5 text-sm font-semibold">流媒体与服务解锁状态</h3>
              <div class="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
                <div v-for="u in profile.ipQuality.unlocks" :key="u.name" class="ui-subpanel flex items-center justify-between gap-2 p-3 text-xs">
                  <span class="font-semibold text-gray-900 dark:text-white">{{ u.name }}</span>
                  <span class="rounded px-2 py-0.5 font-medium" :class="u.ok ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300' : 'bg-amber-50 text-amber-700 dark:bg-amber-500/15 dark:text-amber-300'">{{ u.status }}</span>
                </div>
              </div>
            </div>
          </template>

          <!-- 5. 延迟 -->
          <template v-else-if="activeTab === 'latency'">
            <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">控制面 RTT</p><p class="mt-1 text-xl font-bold" :class="latencyTone(profile.latency.controlRttMs)">{{ profile.latency.controlRttMs }} ms</p></div>
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">三网均值</p><p class="mt-1 text-xl font-bold" :class="latencyTone(profile.latency.cnAvgMs)">{{ profile.latency.cnAvgMs }} ms</p></div>
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">抖动 Jitter</p><p class="mt-1 text-xl font-bold">{{ profile.latency.jitterMs }} ms</p></div>
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">丢包率</p><p class="mt-1 text-xl font-bold" :class="profile.latency.packetLossPct > 1 ? 'text-rose-600' : 'text-emerald-600 dark:text-emerald-400'">{{ profile.latency.packetLossPct }}%</p></div>
            </div>
            <div class="ui-subpanel space-y-2.5 p-4">
              <h3 class="text-sm font-semibold">各地区延迟分布</h3>
              <div v-for="probe in profile.pingProbes" :key="probe.id" class="grid grid-cols-[6.5rem_1fr_4.5rem] items-center gap-3 text-xs">
                <span class="font-medium text-gray-700 dark:text-gray-300">{{ probe.name }}</span>
                <div class="h-2.5 overflow-hidden rounded-full bg-gray-200 dark:bg-white/10">
                  <div
                    class="h-full rounded-full"
                    :class="probe.avgMs <= 50 ? 'bg-emerald-500' : probe.avgMs <= 120 ? 'bg-amber-500' : 'bg-rose-500'"
                    :style="{ width: `${Math.min(100, Math.round(probe.avgMs / 2.2))}%` }"
                  ></div>
                </div>
                <span class="text-right font-sans font-semibold" :class="latencyTone(probe.avgMs)">{{ probe.avgMs }} ms</span>
              </div>
            </div>
          </template>

          <!-- 6. Ping -->
          <template v-else-if="activeTab === 'ping'">
            <div class="flex items-center justify-between text-xs text-gray-500">
              <span>全国三网探针 Ping 详情（{{ loadingHistory ? '同步历史探针中…' : '支持实时探针回填' }}）</span>
              <span>样本窗口：24 小时</span>
            </div>
            <div class="overflow-x-auto rounded-lg border border-gray-200 dark:border-white/10">
              <table class="w-full min-w-[580px] text-left text-xs">
                <thead class="ui-table-head">
                  <tr>
                    <th class="px-4 py-2.5 font-semibold">探针地区</th>
                    <th class="px-4 py-2.5 font-semibold">运营商</th>
                    <th class="px-4 py-2.5 font-semibold">目标</th>
                    <th class="px-4 py-2.5 font-semibold">Min / Avg / Max</th>
                    <th class="px-4 py-2.5 font-semibold">抖动</th>
                    <th class="px-4 py-2.5 text-right font-semibold">丢包</th>
                  </tr>
                </thead>
                <tbody class="divide-y divide-gray-100 whitespace-nowrap dark:divide-white/[0.06]">
                  <tr v-for="probe in profile.pingProbes" :key="probe.id">
                    <td class="px-4 py-2.5 font-semibold text-gray-900 dark:text-white">{{ probe.name }}</td>
                    <td class="px-4 py-2.5">{{ probe.carrier }}</td>
                    <td class="px-4 py-2.5 font-sans text-gray-500">{{ probe.target }}</td>
                    <td class="px-4 py-2.5 font-sans">
                      <span class="text-gray-500">{{ probe.minMs }} / </span>
                      <span class="font-bold" :class="latencyTone(probe.avgMs)">{{ probe.avgMs }}</span>
                      <span class="text-gray-500"> / {{ probe.maxMs }} ms</span>
                    </td>
                    <td class="px-4 py-2.5 font-sans">{{ probe.jitterMs }} ms</td>
                    <td class="px-4 py-2.5 text-right font-sans">{{ probe.lossPct }}%</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </template>

          <!-- 7. 路由 -->
          <template v-else-if="activeTab === 'route'">
            <div class="overflow-x-auto rounded-lg border border-gray-200 dark:border-white/10">
              <table class="w-full min-w-[540px] text-left text-xs">
                <thead class="ui-table-head">
                  <tr>
                    <th class="px-4 py-2.5 font-semibold">国内运营商</th>
                    <th class="px-4 py-2.5 font-semibold">去程线路</th>
                    <th class="px-4 py-2.5 font-semibold">回程线路</th>
                    <th class="px-4 py-2.5 text-right font-semibold">线路评价</th>
                  </tr>
                </thead>
                <tbody class="divide-y divide-gray-100 whitespace-nowrap dark:divide-white/[0.06]">
                  <tr v-for="row in profile.routeMatrix" :key="row.carrier">
                    <td class="px-4 py-3 font-semibold text-gray-900 dark:text-white">{{ row.carrier }}</td>
                    <td class="px-4 py-3 font-sans">{{ row.outbound }}</td>
                    <td class="px-4 py-3 font-sans font-semibold text-blue-700 dark:text-blue-300">{{ row.inbound }}</td>
                    <td class="px-4 py-3 text-right">
                      <span class="whitespace-nowrap rounded border px-2 py-0.5 text-[11px] font-semibold" :class="routeQualityBadge(row.quality)">{{ row.tag }}</span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </template>

          <!-- 8. MTR -->
          <template v-else-if="activeTab === 'mtr'">
            <p class="text-xs text-gray-500">参考路径：上海骨干网 → {{ node.name }}（{{ node.ip_address || '未上报' }}）</p>
            <div class="overflow-x-auto rounded-lg border border-gray-200 dark:border-white/10">
              <table class="w-full min-w-[680px] text-left text-xs">
                <thead class="ui-table-head">
                  <tr>
                    <th class="px-3 py-2.5 font-semibold">Hop</th>
                    <th class="px-3 py-2.5 font-semibold">节点 IP</th>
                    <th class="px-3 py-2.5 font-semibold">ASN</th>
                    <th class="px-3 py-2.5 font-semibold">归属 / 位置</th>
                    <th class="px-3 py-2.5 font-semibold">标记</th>
                    <th class="px-3 py-2.5 text-right font-semibold">丢包%</th>
                    <th class="px-3 py-2.5 text-right font-semibold">Best</th>
                    <th class="px-3 py-2.5 text-right font-semibold">Avg</th>
                    <th class="px-3 py-2.5 text-right font-semibold">Wrst</th>
                  </tr>
                </thead>
                <tbody class="divide-y divide-gray-100 whitespace-nowrap font-sans dark:divide-white/[0.06]">
                  <tr v-for="hop in profile.mtrHops" :key="hop.hop">
                    <td class="px-3 py-2.5 font-bold">{{ hop.hop }}</td>
                    <td class="px-3 py-2.5">{{ hop.ip }}</td>
                    <td class="px-3 py-2.5 text-gray-500">{{ hop.asn }}</td>
                    <td class="px-3 py-2.5 font-sans text-gray-700 dark:text-gray-300">{{ hop.location }}</td>
                    <td class="px-3 py-2.5"><span class="rounded bg-blue-50 px-1.5 py-0.5 text-[11px] font-semibold text-blue-700 dark:bg-blue-500/15 dark:text-blue-300">{{ hop.routeTag }}</span></td>
                    <td class="px-3 py-2.5 text-right">{{ hop.lossPct }}%</td>
                    <td class="px-3 py-2.5 text-right text-gray-500">{{ hop.bestMs }}</td>
                    <td class="px-3 py-2.5 text-right font-bold" :class="latencyTone(hop.avgMs)">{{ hop.avgMs }}</td>
                    <td class="px-3 py-2.5 text-right text-gray-500">{{ hop.worstMs }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </template>

          <!-- 9. BGP -->
          <template v-else-if="activeTab === 'bgp'">
            <div class="grid gap-3 sm:grid-cols-3">
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">自治系统号 ASN</p><p class="mt-1 font-sans text-sm font-bold">{{ profile.bgp.asn }}</p></div>
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">宣告网段 Prefix</p><p class="mt-1 font-sans text-sm font-bold">{{ profile.bgp.prefix }}</p></div>
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">RPKI / 对等互联</p><p class="mt-1 text-sm font-bold text-emerald-600 dark:text-emerald-400">{{ profile.bgp.rpki }} · {{ profile.bgp.peersCount }} Peers</p></div>
            </div>
            <div class="grid gap-4 md:grid-cols-2">
              <div class="ui-subpanel p-4">
                <h3 class="text-sm font-semibold">Upstream 上游骨干</h3>
                <ul class="mt-2.5 space-y-1.5 font-sans text-xs text-gray-700 dark:text-gray-300">
                  <li v-for="up in profile.bgp.upstreams" :key="up" class="rounded bg-white px-2.5 py-2 dark:bg-black/25">{{ up }}</li>
                </ul>
              </div>
              <div class="ui-subpanel p-4">
                <h3 class="text-sm font-semibold">接入 IXP 交换中心</h3>
                <div class="mt-2.5 flex flex-wrap gap-2">
                  <span v-for="ix in profile.bgp.ixps" :key="ix" class="rounded-md border border-blue-200 bg-blue-50 px-2.5 py-1 text-xs font-semibold text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/15 dark:text-blue-300">{{ ix }}</span>
                </div>
              </div>
            </div>
          </template>

          <!-- 10. 状态 & 分级限流设置 -->
          <template v-else-if="activeTab === 'status'">
            <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">运行状态</p><p class="mt-1 text-base font-bold uppercase text-emerald-600 dark:text-emerald-400">{{ profile.status.state }}</p></div>
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">在线时长</p><p class="mt-1 text-base font-bold">{{ formatUptime(profile.status.uptimeSeconds) }}</p></div>
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">TCP / UDP 连接</p><p class="mt-1 font-sans text-base font-bold">{{ profile.status.tcpConnections }} / {{ profile.status.udpConnections }}</p></div>
              <div class="ui-subpanel p-3.5"><p class="text-xs text-gray-500">Agent 版本</p><p class="mt-1 font-sans text-base font-bold">{{ profile.status.agentVersion }}</p></div>
            </div>
            <p class="text-xs text-gray-500">最近心跳：{{ formatTime(profile.status.lastHeartbeatAt) }} · 安装回执：{{ profile.status.lastInstallStatus || '未上报' }} ({{ profile.status.lastInstallScheduler || '—' }})</p>

            <div v-if="activeAllocation" class="rounded-lg border border-emerald-200 bg-emerald-50/70 p-3.5 text-xs dark:border-emerald-500/30 dark:bg-emerald-500/10">
              <p class="font-semibold text-emerald-800 dark:text-emerald-300">当前正在执行动态分片任务</p>
              <p class="mt-1 text-emerald-700 dark:text-emerald-200">已承接 {{ activeAllocation.chunks }} 个分片 · 实时速率 {{ activeAllocation.speedMBs }} MB/s · 占比 {{ activeAllocation.sharePct }}%</p>
            </div>

            <!-- Node Tier & Quota Policy Form -->
            <form class="ui-subpanel space-y-4 p-4" @submit.prevent="savePolicy">
              <div>
                <h3 class="text-sm font-semibold text-gray-950 dark:text-white">节点分级与流量模式策略</h3>
                <p class="mt-0.5 text-xs text-gray-500">节点分级（L1–L4）与流量模式（无限流量 / 有限流量）正交配置：L1 默认服务 T1 常规请求，L2–L4 仅由高优先级请求显式解锁。</p>
              </div>
              <div class="grid gap-3 sm:grid-cols-2">
                <div class="block text-xs font-medium">
                  <span class="mb-1 block">节点分级（L1–L4）</span>
                  <SelectMenu
                    v-model="policyForm.tier"
                    :options="tierSelectOptions"
                    aria-label="节点分级"
                    class="flex w-full"
                    width-class="w-full"
                    prefer-upward
                  />
                </div>
                <div class="block text-xs font-medium">
                  <span class="mb-1 block">流量模式</span>
                  <SelectMenu
                    v-model="policyForm.trafficMode"
                    :options="trafficModeOptions"
                    aria-label="流量模式"
                    class="flex w-full"
                    width-class="w-full"
                    prefer-upward
                  />
                </div>
                <label class="block text-xs font-medium">
                  <span class="mb-1 block">线路标识</span>
                  <input v-model="policyForm.lineTag" class="ui-input !min-h-0 h-8 w-full text-xs" placeholder="例如 LA CN2 GIA (DC6)" />
                </label>
                <label class="block text-xs font-medium">
                  <span class="mb-1 block">限速阈值（Mbps，0 表示不限速）</span>
                  <input v-model.number="policyForm.rateLimitMbps" type="number" min="0" max="100000" class="ui-input !min-h-0 h-8 w-full text-xs" />
                </label>
                <div v-if="policyForm.trafficMode === 'unlimited'" class="sm:col-span-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50/70 px-3 py-2.5 text-xs dark:border-emerald-500/30 dark:bg-emerald-500/10">
                  <div class="flex items-center gap-2">
                    <span class="inline-flex shrink-0 items-center rounded-full border border-emerald-300 bg-white px-2.5 py-0.5 text-[11px] font-bold text-emerald-700 dark:border-emerald-500/40 dark:bg-emerald-500/20 dark:text-emerald-200">
                      无限流量
                    </span>
                    <span class="text-emerald-800 dark:text-emerald-200">不计月配额（保存为 <code class="font-mono">traffic_mode: unlimited</code>，<code class="font-mono">monthly_quota_gb: 0</code>），常规请求优先调度。</span>
                  </div>
                </div>
                <div v-else class="grid grid-cols-2 gap-2 sm:col-span-2">
                  <label class="block text-xs font-medium">
                    <span class="mb-1 block">月配额（GB）</span>
                    <input v-model.number="policyForm.monthlyQuotaGb" type="number" min="50" max="1000000" class="ui-input !min-h-0 h-8 w-full text-xs" />
                  </label>
                  <label class="block text-xs font-medium">
                    <span class="mb-1 block">已用（GB）</span>
                    <input v-model.number="policyForm.usedQuotaGb" type="number" min="0" max="1000000" class="ui-input !min-h-0 h-8 w-full text-xs" />
                  </label>
                </div>
              </div>
              <div class="flex flex-wrap items-center gap-3">
                <button type="submit" class="ui-primary-button min-h-9 px-3.5 text-xs" :disabled="savingPolicy">
                  <SaveOutline class="h-4 w-4" />{{ savingPolicy ? '保存中…' : '保存分级与限流策略' }}
                </button>
                <span v-if="policyNotice" class="text-xs font-medium text-emerald-700 dark:text-emerald-300">{{ policyNotice }}</span>
                <span v-if="policyError" class="flex items-center gap-1 text-xs text-rose-600"><WarningOutline class="h-4 w-4" />{{ policyError }}</span>
              </div>
            </form>
          </template>
        </div>
      </section>
    </div>
  </Teleport>
</template>
