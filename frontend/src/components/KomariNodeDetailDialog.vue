<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import KomariPingChart from '@/components/KomariPingChart.vue'
import NodeReconfigurePanel from '@/components/NodeReconfigurePanel.vue'
import { formatBandwidthMbps, formatBytes, formatDateTime, getNodeStatusMeta, parseNodeTagMetadata } from '@/utils/nodeDisplay'

const props = defineProps({
  node: { type: Object, required: true },
  loading: Boolean,
})

const emit = defineEmits(['close', 'edit', 'access'])
const visible = ref(false)
const closing = ref(false)
const activeSection = ref('overview')

const nodeId = computed(() => props.node.node_id || props.node.nodeId || '')
const nodeName = computed(() => props.node.name || nodeId.value || '节点详情')
const region = computed(() => props.node.region || '--')
const ipAddress = computed(() => props.node.ip_address || props.node.ip || '')
const agentVersion = computed(() => props.node.agent_version || props.node.version || '未知版本')
const tags = computed(() => parseNodeTagMetadata(props.node.tags || props.node.tagsRaw))
const status = computed(() => getNodeStatusMeta(props.node.status || props.node.statusVariant, {
  hasHeartbeat: Boolean(props.node.last_heartbeat_at || props.node.lastHeartbeatAt),
}))

const sections = [
  { id: 'overview', label: '概览', icon: 'dashboard', description: '状态和核心运行指标' },
  { id: 'hardware', label: '实例信息', icon: 'memory', description: '硬件、系统和存储' },
  { id: 'network', label: '网络探测', icon: 'monitoring', description: '延迟、丢包和探测历史' },
  { id: 'metadata', label: '节点元数据', icon: 'sell', description: '角色、能力和内部标签' },
]

const metrics = computed(() => {
  const node = props.node
  return [
    { label: '响应', value: node.rtt_ms != null ? `${Number(node.rtt_ms).toFixed(2)} ms` : '—', icon: 'speed' },
    { label: '丢包', value: node.packet_loss_pct != null ? `${Number(node.packet_loss_pct).toFixed(1)}%` : '—', icon: 'network_check' },
    { label: 'CPU 使用率', value: node.cpu_usage_pct != null ? `${Number(node.cpu_usage_pct).toFixed(1)}%` : '—', icon: 'memory' },
    { label: '内存使用率', value: node.memory_usage_pct != null ? `${Number(node.memory_usage_pct).toFixed(1)}%` : '—', icon: 'storage' },
  ]
})

const detailItems = computed(() => {
  const node = props.node
  const memoryTotalMb = Number(node.memory_total_mb || 0)
  const memoryUsed = memoryTotalMb * Number(node.memory_usage_pct || 0) / 100
  const diskTotalGb = Number(node.disk_total_gb || 0)
  const diskUsed = diskTotalGb * Number(node.disk_used_pct || 0) / 100
  const online = status.value.isOnline
  const value = (current, fallback = '不可用') => current === null || current === undefined || current === '' ? fallback : current
  return [
    { label: 'CPU', value: `${value(node.cpu_name)}${node.cpu_cores ? ` (x${node.cpu_cores})` : ''}`, wide: true },
    { label: '架构', value: value(node.architecture) },
    { label: '虚拟化', value: value(node.virtualization) },
    { label: '系统', value: value(node.os_name) },
    { label: '内存', value: online && memoryTotalMb ? `${formatBytes(memoryUsed * 1024 * 1024)} / ${formatBytes(memoryTotalMb * 1024 * 1024)}` : `不可用 / ${memoryTotalMb ? formatBytes(memoryTotalMb * 1024 * 1024) : '不可用'}` },
    { label: 'Swap', value: '未启用' },
    { label: '磁盘', value: online && diskTotalGb ? `${formatBytes(diskUsed * 1024 * 1024 * 1024)} / ${formatBytes(diskTotalGb * 1024 * 1024 * 1024)}` : `不可用 / ${diskTotalGb ? `${diskTotalGb} GB` : '不可用'}` },
    { label: '实时网络', value: online && node.free_bandwidth_mbps != null ? formatBandwidthMbps(node.free_bandwidth_mbps) : '不可用' },
    { label: '负载', value: online ? formatLoad(node) : '不可用' },
    { label: '运行时间', value: formatUptime(node.uptime_seconds) },
    { label: '最近心跳', value: formatDate(node.last_heartbeat_at || node.lastHeartbeatAt) },
  ]
})

function formatLoad(node) {
  const values = [node.load1, node.load5, node.load15]
  if (values.every((value) => value === null || value === undefined)) return '不可用'
  return values.map((value) => Number(value || 0).toFixed(2)).join(' | ')
}

function formatUptime(seconds) {
  const value = Number(seconds)
  if (!Number.isFinite(value) || value <= 0) return '不可用'
  const days = Math.floor(value / 86400)
  const hours = Math.floor((value % 86400) / 3600)
  const minutes = Math.floor((value % 3600) / 60)
  return days ? `${days} 天 ${hours} 小时` : `${hours} 小时 ${minutes} 分钟`
}

function formatDate(value) {
  return formatDateTime(value, '不可用')
}

function scrollToSection(id) {
  activeSection.value = id
  document.getElementById(`komari-node-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

function close() {
  if (closing.value) return
  closing.value = true
  visible.value = false
  window.setTimeout(() => emit('close'), 220)
}

function handleKeydown(event) {
  if (!event.defaultPrevented && event.key === 'Escape') close()
}

onMounted(() => {
  window.addEventListener('keydown', handleKeydown)
  document.body.style.overflow = 'hidden'
  window.requestAnimationFrame(() => { visible.value = true })
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  document.body.style.overflow = ''
})
</script>

<template>
  <Teleport to="body">
    <div class="fixed inset-0 z-[90] bg-gray-950/35 tabular-nums backdrop-blur-[1px] transition-opacity duration-200" :class="visible && !closing ? 'opacity-100' : 'opacity-0'" role="presentation" @click.self="close">
      <aside class="ml-auto flex h-full w-full max-w-[54rem] flex-col border-l border-gray-200 bg-white shadow-[-18px_0_48px_rgba(15,23,42,0.16)] transition-transform duration-200 dark:border-white/10 dark:bg-[#111716]" :class="visible && !closing ? 'translate-x-0' : 'translate-x-full'" role="dialog" aria-modal="true" aria-labelledby="komari-node-title">
        <header class="flex shrink-0 items-start justify-between gap-4 border-b border-gray-200 bg-white/95 px-5 py-4 backdrop-blur sm:px-6 dark:border-white/10 dark:bg-[#111716]/95">
          <div class="flex min-w-0 items-start gap-3">
            <span class="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-blue-50 text-blue-600 dark:bg-blue-500/10 dark:text-blue-300"><UiIcon name="server" class="h-5 w-5" /></span>
            <div class="min-w-0">
              <div class="flex min-w-0 flex-wrap items-center gap-2"><h2 id="komari-node-title" class="truncate text-base font-semibold text-gray-950 dark:text-white">{{ nodeName }}</h2><span class="ui-status" :class="status.isOnline ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-300' : 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/10 dark:bg-white/[0.05] dark:text-gray-300'">{{ status.label }}</span></div>
              <p class="mt-1 truncate text-xs text-gray-500 dark:text-gray-400">{{ nodeId }} · {{ region }}<span v-if="ipAddress"> · {{ ipAddress }}</span></p>
            </div>
          </div>
          <div class="flex shrink-0 items-center gap-1.5"><button type="button" class="ui-button min-h-8 px-2.5 text-xs" @click="emit('edit', node)"><UiIcon name="edit" class="h-3.5 w-3.5" />编辑</button><button type="button" class="ui-icon-button h-8 w-8" title="关闭" aria-label="关闭" @click="close"><UiIcon name="close" class="h-4 w-4" /></button></div>
        </header>

        <div class="flex min-h-0 flex-1">
          <nav class="hidden w-52 shrink-0 flex-col gap-1 border-r border-gray-200 px-3 py-4 lg:flex dark:border-white/10" aria-label="节点详情导航">
            <button v-for="section in sections" :key="section.id" type="button" class="flex items-start gap-2 rounded-md px-2.5 py-2 text-left transition-colors" :class="activeSection === section.id ? 'bg-gray-100 text-blue-700 dark:bg-white/[0.07] dark:text-blue-300' : 'text-gray-500 hover:bg-gray-50 hover:text-gray-950 dark:text-gray-400 dark:hover:bg-white/[0.04] dark:hover:text-white'" @click="scrollToSection(section.id)"><UiIcon :name="section.icon" class="mt-0.5 h-4 w-4 shrink-0" /><span class="min-w-0"><span class="block text-sm font-medium">{{ section.label }}</span><span class="mt-0.5 block truncate text-[11px] text-gray-400">{{ section.description }}</span></span></button>
          </nav>

          <div class="min-h-0 flex-1 overflow-y-auto" @scroll="(event) => { if (event.target.scrollTop > 260) activeSection = 'network' }">
            <div class="flex gap-1 overflow-x-auto border-b border-gray-200 px-4 py-2 lg:hidden dark:border-white/10"><button v-for="section in sections" :key="section.id" type="button" class="shrink-0 rounded-md px-2.5 py-1.5 text-xs" :class="activeSection === section.id ? 'bg-blue-50 text-blue-700 dark:bg-blue-500/10 dark:text-blue-300' : 'text-gray-500'" @click="scrollToSection(section.id)">{{ section.label }}</button></div>
            <div class="mx-auto max-w-3xl px-5 py-5 sm:px-7">
              <div v-if="loading" class="mb-4 flex items-center gap-2 border-l-2 border-blue-500 bg-blue-50 px-3 py-2.5 text-sm text-blue-700 dark:bg-blue-500/10 dark:text-blue-300"><UiIcon name="progress_activity" class="h-4 w-4 animate-spin" />正在刷新节点信息</div>

              <NodeReconfigurePanel :node-id="nodeId" class="mb-5" />

              <section id="komari-node-overview" class="scroll-mt-5 border-b border-gray-200 pb-6 dark:border-white/10">
                <div class="mb-4"><h3 class="text-sm font-semibold text-gray-950 dark:text-white">运行概览</h3><p class="mt-1 text-xs text-gray-500 dark:text-gray-400">与 NewAPI 渠道详情一致，先查看当前状态和关键指标。</p></div>
                <div class="grid grid-cols-2 gap-3 sm:grid-cols-4"><div v-for="metric in metrics" :key="metric.label" class="rounded-md border border-gray-200 bg-gray-50/80 px-3 py-3 dark:border-white/10 dark:bg-white/[0.03]"><div class="flex items-center gap-1.5 text-xs text-gray-500 dark:text-gray-400"><UiIcon :name="metric.icon" class="h-3.5 w-3.5" />{{ metric.label }}</div><p class="mt-2 text-sm font-semibold text-gray-950 dark:text-white">{{ metric.value }}</p></div></div>
                <div class="mt-4 grid grid-cols-2 gap-x-5 gap-y-3 text-sm sm:grid-cols-3"><div><p class="text-xs text-gray-500 dark:text-gray-400">Agent</p><p class="mt-1 text-gray-900 dark:text-gray-100">{{ agentVersion }}</p></div><div><p class="text-xs text-gray-500 dark:text-gray-400">节点 ID</p><p class="mt-1 truncate text-gray-900 dark:text-gray-100">{{ nodeId }}</p></div><div><p class="text-xs text-gray-500 dark:text-gray-400">最近心跳</p><p class="mt-1 text-gray-900 dark:text-gray-100">{{ formatDate(node.last_heartbeat_at || node.lastHeartbeatAt) }}</p></div></div>
              </section>

              <section id="komari-node-hardware" class="scroll-mt-5 border-b border-gray-200 py-6 dark:border-white/10"><div class="mb-4"><h3 class="text-sm font-semibold text-gray-950 dark:text-white">实例信息</h3><p class="mt-1 text-xs text-gray-500 dark:text-gray-400">硬件、系统、内存和磁盘信息。</p></div><div class="grid grid-cols-2 gap-x-5 gap-y-4 text-sm sm:grid-cols-3"><div v-for="item in detailItems" :key="item.label" :class="item.wide ? 'sm:col-span-2' : ''"><p class="text-xs text-gray-500 dark:text-gray-400">{{ item.label }}</p><p class="mt-1 break-words text-gray-950 dark:text-gray-100">{{ item.value }}</p></div></div></section>

              <section id="komari-node-network" class="scroll-mt-5 border-b border-gray-200 py-6 dark:border-white/10"><div class="mb-4"><h3 class="text-sm font-semibold text-gray-950 dark:text-white">网络探测</h3><p class="mt-1 text-xs text-gray-500 dark:text-gray-400">查看最近 24 小时探测结果，并按目标切换曲线。</p></div><KomariPingChart :node-id="nodeId" :hours="24" /></section>

              <section id="komari-node-metadata" class="scroll-mt-5 py-6"><div class="mb-4"><h3 class="text-sm font-semibold text-gray-950 dark:text-white">节点元数据</h3><p class="mt-1 text-xs text-gray-500 dark:text-gray-400">资源角色、能力标签和迁移来源。</p></div><div class="grid gap-4 sm:grid-cols-2"><div><p class="text-xs text-gray-500 dark:text-gray-400">角色</p><div class="mt-2 flex flex-wrap gap-1.5"><span v-for="role in String(node.roles || node.role || 'worker').split(',').map((value) => value.trim()).filter(Boolean)" :key="role" class="rounded-md border border-gray-200 bg-gray-50 px-2 py-1 text-xs dark:border-white/10 dark:bg-white/[0.04]">{{ role }}</span></div></div><div><p class="text-xs text-gray-500 dark:text-gray-400">内部标签</p><p class="mt-2 break-words text-xs text-gray-700 dark:text-gray-300">{{ node.tags || node.tagsRaw || '未设置' }}</p></div></div></section>
            </div>
          </div>
        </div>

        <footer class="flex shrink-0 items-center justify-between gap-3 border-t border-gray-200 bg-white/95 px-5 py-3 backdrop-blur sm:px-6 dark:border-white/10 dark:bg-[#111716]/95"><span class="hidden text-xs text-gray-400 sm:block">数据以最近一次心跳为准</span><div class="ml-auto flex items-center gap-2"><button type="button" class="ui-button min-h-9 px-3" @click="emit('access', node)"><UiIcon name="terminal" class="h-4 w-4" />节点接入</button><button type="button" class="ui-primary-button min-h-9 px-3" @click="emit('edit', node)"><UiIcon name="edit" class="h-4 w-4" />编辑节点</button></div></footer>
      </aside>
    </div>
  </Teleport>
</template>
