<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { getHealth, listClients, listRelays, listRelaySessions } from '@/api/platform'
import MountainWaterArt from '@/components/MountainWaterArt.vue'
import StatTile from '@/components/StatTile.vue'
import { formatApiError, formatBytes, formatDateTime, formatMbps } from '@/utils/format'

const loading = ref(true)
const error = ref('')
const health = ref(null)
const relayData = ref({ summary: {}, policy: {}, relays: [] })
const sessions = ref([])
const clients = ref([])

const summary = computed(() => relayData.value.summary || {})
const relays = computed(() => relayData.value.relays || [])
const liveSessions = computed(() =>
  sessions.value.filter((s) => ['streaming', 'claiming', 'init'].includes(String(s.status || '').toLowerCase())),
)
const liveThroughputMbps = computed(() => {
  const fromLive = liveSessions.value.reduce((acc, s) => acc + Number(s.avg_mbps || 0), 0)
  return fromLive > 0 ? fromLive : Number(summary.value.aggregate_ewma_mbps || 0)
})

async function loadAll() {
  error.value = ''
  try {
    const [h, r, s, c] = await Promise.all([
      getHealth().catch(() => null),
      listRelays(),
      listRelaySessions({ limit: 25 }),
      listClients(),
    ])
    health.value = h
    relayData.value = r || { summary: {}, policy: {}, relays: [] }
    sessions.value = s?.sessions || []
    clients.value = c?.clients || []
  } catch (err) {
    error.value = formatApiError(err, '加载平台总览失败')
  } finally {
    loading.value = false
  }
}

let timer
onMounted(() => {
  loadAll()
  timer = setInterval(loadAll, 10000)
})
onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<template>
  <div class="space-y-4">
    <!-- Mountain-Water Hero Banner (pure line art only) -->
    <section class="card relative overflow-hidden p-5">
      <div class="pointer-events-none absolute inset-x-0 bottom-0 h-28 text-emerald-500/45 dark:text-emerald-400/35">
        <MountainWaterArt />
      </div>
      <div class="relative z-10 flex flex-wrap items-start justify-between gap-3">
        <div class="min-w-0">
          <p class="text-xs font-medium uppercase tracking-wider text-emerald-600 dark:text-emerald-400">
            VPS Control Plane · Relay-v2 Orchestrator
          </p>
          <h2 class="mt-1 text-lg font-semibold text-slate-900 dark:text-white">
            主节点与中继流量总览
          </h2>
          <p class="mt-1 text-xs text-slate-500 dark:text-slate-400">
            聚焦控制机、17 台 Rust 中继与 NAS 客户端接入，实时掌控全局流量调度。
          </p>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <span v-if="health?.release?.schema_revision" class="pill pill-muted font-mono">
            schema {{ health.release.schema_revision }}
          </span>
          <button type="button" class="btn" :disabled="loading" @click="loadAll">
            {{ loading ? '刷新中…' : '立即刷新' }}
          </button>
        </div>
      </div>
    </section>

    <p v-if="error" role="alert" class="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300">
      {{ error }}
    </p>

    <!-- 4 Core KPI Tiles -->
    <section class="grid grid-cols-2 gap-3 lg:grid-cols-4" aria-label="核心指标">
      <StatTile
        label="中继在线数"
        :value="`${summary.online_relays ?? 0} / ${summary.total_relays ?? 0}`"
        :hint="`可调度 ${summary.schedulable_relays ?? 0} 台 · 已摘除 ${summary.drained_relays ?? 0} 台`"
        tone="ok"
      />
      <StatTile
        label="当前总吞吐"
        :value="formatMbps(liveThroughputMbps)"
        :hint="`中继聚合 EWMA ${formatMbps(summary.aggregate_ewma_mbps ?? 0)}`"
      />
      <StatTile
        label="进行中会话"
        :value="liveSessions.length"
        :hint="`近 25 条会话总计 ${sessions.length} 条`"
        :tone="liveSessions.length > 0 ? 'ok' : 'default'"
      />
      <StatTile
        label="已接入客户端 (NAS)"
        :value="`${clients.filter((c) => c.consumer_online).length} / ${clients.length}`"
        :hint="clients.some((c) => c.receive_paused) ? '存在暂停接收的客户端' : '客户端轮询正常'"
        :tone="clients.some((c) => c.receive_paused) ? 'warn' : 'default'"
      />
    </section>

    <div class="grid grid-cols-1 gap-4 xl:grid-cols-3">
      <!-- Live / Recent Sessions -->
      <section class="card min-w-0 xl:col-span-2">
        <div class="flex items-center justify-between gap-2 border-b border-slate-200/80 px-4 py-3 dark:border-white/10">
          <div class="min-w-0">
            <h3 class="text-sm font-semibold text-slate-900 dark:text-white">正在进行与近期会话</h3>
            <p class="text-[11px] text-slate-500 dark:text-slate-400">relay-v2 内存实时调度会话</p>
          </div>
          <router-link to="/traffic" class="btn !h-8">管理流量调配</router-link>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>文件 / 会话</th>
                <th>源 → 目标</th>
                <th>大小</th>
                <th>中继数</th>
                <th>速率</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-if="!sessions.length">
                <td colspan="6" class="py-8 text-center text-slate-400">当前没有活跃或近期 relay-v2 会话</td>
              </tr>
              <tr v-for="sess in sessions.slice(0, 10)" :key="sess.transfer_id">
                <td class="max-w-[200px]">
                  <p class="truncate font-medium text-slate-900 dark:text-white">{{ sess.file_name }}</p>
                  <p class="truncate font-mono text-[10px] text-slate-400">{{ sess.transfer_id }}</p>
                </td>
                <td class="whitespace-nowrap font-mono text-[11px]">
                  {{ sess.uploader_node_id || 'admin' }} → {{ sess.target_node_id }}
                </td>
                <td class="whitespace-nowrap tabular-nums">{{ formatBytes(sess.size_bytes) }}</td>
                <td class="whitespace-nowrap tabular-nums">{{ (sess.provider_ids || []).length }}</td>
                <td class="whitespace-nowrap tabular-nums">{{ sess.avg_mbps ? formatMbps(sess.avg_mbps) : '—' }}</td>
                <td>
                  <span
                    class="pill"
                    :class="
                      sess.status === 'landed'
                        ? 'pill-ok'
                        : sess.status === 'failed'
                          ? 'pill-err'
                          : 'pill-warn'
                    "
                  >
                    {{ sess.status }}
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <!-- NAS Clients Quick View -->
      <section class="card min-w-0">
        <div class="flex items-center justify-between gap-2 border-b border-slate-200/80 px-4 py-3 dark:border-white/10">
          <h3 class="text-sm font-semibold text-slate-900 dark:text-white">NAS / 客户端状态</h3>
          <router-link to="/nas" class="btn !h-8">进入控制</router-link>
        </div>
        <div class="space-y-2.5 p-4">
          <p v-if="!clients.length" class="py-6 text-center text-xs text-slate-400">暂无已注册客户端节点</p>
          <div v-for="c in clients" :key="c.node_id" class="subcard p-3">
            <div class="flex items-center justify-between gap-2">
              <div class="min-w-0">
                <p class="truncate text-xs font-semibold text-slate-900 dark:text-white">{{ c.name || c.node_id }}</p>
                <p class="truncate font-mono text-[10px] text-slate-500">{{ c.node_id }}</p>
              </div>
              <div class="flex shrink-0 items-center gap-1">
                <span v-if="c.receive_paused" class="pill pill-warn">暂停接收</span>
                <span class="pill" :class="c.consumer_online ? 'pill-ok' : 'pill-muted'">
                  {{ c.consumer_online ? '在线' : '离线' }}
                </span>
              </div>
            </div>
            <div class="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500 dark:text-slate-400">
              <span>指令通道：{{ c.command_poller_online ? '已连接' : '未轮询' }}</span>
              <span>心跳：{{ formatDateTime(c.last_consumer_poll_at || c.last_heartbeat_at) }}</span>
            </div>
          </div>
        </div>
      </section>
    </div>

    <!-- Primary Relays Quick Matrix -->
    <section class="card min-w-0">
      <div class="flex items-center justify-between gap-2 border-b border-slate-200/80 px-4 py-3 dark:border-white/10">
        <div>
          <h3 class="text-sm font-semibold text-slate-900 dark:text-white">中继节点快览</h3>
          <p class="text-[11px] text-slate-500 dark:text-slate-400">按区域展示数据面健康度、摘除态与 EWMA 吞吐</p>
        </div>
        <router-link to="/nodes" class="btn !h-8">全部主要节点</router-link>
      </div>
      <div class="grid grid-cols-1 gap-2.5 p-4 sm:grid-cols-2 lg:grid-cols-4">
        <router-link
          v-for="r in relays"
          :key="r.node_id"
          :to="`/nodes/${encodeURIComponent(r.node_id)}`"
          class="subcard block p-3 transition hover:border-emerald-500/40"
        >
          <div class="flex items-center justify-between gap-2">
            <span class="truncate font-mono text-xs font-semibold text-slate-900 dark:text-white">{{ r.node_id }}</span>
            <span
              class="pill"
              :class="
                r.effective_excluded
                  ? 'pill-warn'
                  : r.data_plane_healthy && r.heartbeat_online
                    ? 'pill-ok'
                    : 'pill-err'
              "
            >
              {{ r.effective_excluded ? '已摘除' : r.data_plane_healthy ? '可调度' : '异常' }}
            </span>
          </div>
          <div class="mt-2 flex items-center justify-between text-[11px] text-slate-500 dark:text-slate-400">
            <span>{{ r.region || '—' }}</span>
            <span class="tabular-nums">{{ r.ewma_mbps ? formatMbps(r.ewma_mbps) : '待采样' }}</span>
          </div>
          <div class="mt-1 flex items-center justify-between text-[11px] text-slate-400">
            <span>并发上限 {{ r.effective_parallelism_cap }}</span>
            <span>会话 {{ r.active_sessions }}</span>
          </div>
        </router-link>
      </div>
    </section>
  </div>
</template>
