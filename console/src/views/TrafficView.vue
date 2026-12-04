<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  drainRelay,
  listRelays,
  listRelaySessions,
  undrainRelay,
  updateGlobalRelayPolicy,
  updateRelayNodePolicy,
} from '@/api/platform'
import StatTile from '@/components/StatTile.vue'
import { formatApiError, formatBytes, formatDateTime, formatMbps } from '@/utils/format'

const loading = ref(true)
const savingPolicy = ref(false)
const busyRelay = ref('')
const error = ref('')
const notice = ref('')

const relayPayload = ref({ summary: {}, policy: {}, relays: [] })
const sessions = ref([])
const sessionFilter = ref('all')

const policyForm = ref({
  default_provider_parallelism_cap: 4,
  default_max_providers: 8,
  default_tail_mirror_ratio: 0.1,
  global_rate_limit_mbps: '',
})

const editingRelayId = ref('')
const relayPolicyForm = ref({
  relay_parallelism_cap: '',
  relay_rate_limit_mbps: '',
})

const summary = computed(() => relayPayload.value.summary || {})
const relays = computed(() => relayPayload.value.relays || [])
const visibleSessions = computed(() => {
  if (sessionFilter.value === 'live') {
    return sessions.value.filter((s) => ['streaming', 'claiming', 'init'].includes(String(s.status || '')))
  }
  return sessions.value
})

async function load() {
  error.value = ''
  try {
    const [r, s] = await Promise.all([listRelays(), listRelaySessions({ limit: 80 })])
    relayPayload.value = r || { summary: {}, policy: {}, relays: [] }
    sessions.value = s?.sessions || []
    const p = relayPayload.value.policy || {}
    policyForm.value = {
      default_provider_parallelism_cap: p.default_provider_parallelism_cap ?? 4,
      default_max_providers: p.default_max_providers ?? 8,
      default_tail_mirror_ratio: p.default_tail_mirror_ratio ?? 0.1,
      global_rate_limit_mbps: p.global_rate_limit_mbps ?? '',
    }
  } catch (err) {
    error.value = formatApiError(err, '加载流量调配数据失败')
  } finally {
    loading.value = false
  }
}

async function saveGlobalPolicy() {
  savingPolicy.value = true
  error.value = ''
  notice.value = ''
  try {
    const rateRaw = String(policyForm.value.global_rate_limit_mbps ?? '').trim()
    const payload = {
      default_provider_parallelism_cap: Number(policyForm.value.default_provider_parallelism_cap),
      default_max_providers: Number(policyForm.value.default_max_providers),
      default_tail_mirror_ratio: Number(policyForm.value.default_tail_mirror_ratio),
    }
    if (rateRaw === '') {
      payload.clear_global_rate_limit = true
    } else {
      payload.global_rate_limit_mbps = Number(rateRaw)
    }
    await updateGlobalRelayPolicy(payload)
    notice.value = '全局并发与限速策略已保存并写入审计。'
    await load()
  } catch (err) {
    error.value = formatApiError(err, '更新全局策略失败')
  } finally {
    savingPolicy.value = false
  }
}

async function toggleDrain(relay) {
  busyRelay.value = relay.node_id
  error.value = ''
  notice.value = ''
  try {
    if (relay.relay_drained) {
      await undrainRelay(relay.node_id)
      notice.value = `中继 ${relay.node_id} 已恢复调度。`
    } else {
      await drainRelay(relay.node_id, '控制台手动摘除')
      notice.value = `中继 ${relay.node_id} 已摘除，新会话不再选中。`
    }
    await load()
  } catch (err) {
    error.value = formatApiError(err, '切换中继摘除状态失败')
  } finally {
    busyRelay.value = ''
  }
}

function openRelayPolicy(relay) {
  editingRelayId.value = relay.node_id
  relayPolicyForm.value = {
    relay_parallelism_cap: relay.relay_parallelism_cap ?? '',
    relay_rate_limit_mbps: relay.relay_rate_limit_mbps ?? '',
  }
}

async function saveRelayPolicy() {
  if (!editingRelayId.value) return
  busyRelay.value = editingRelayId.value
  error.value = ''
  notice.value = ''
  try {
    const pRaw = String(relayPolicyForm.value.relay_parallelism_cap ?? '').trim()
    const rRaw = String(relayPolicyForm.value.relay_rate_limit_mbps ?? '').trim()
    await updateRelayNodePolicy(editingRelayId.value, {
      relay_parallelism_cap: pRaw === '' ? null : Number(pRaw),
      relay_rate_limit_mbps: rRaw === '' ? null : Number(rRaw),
    })
    notice.value = `中继 ${editingRelayId.value} 独立策略已更新。`
    editingRelayId.value = ''
    await load()
  } catch (err) {
    error.value = formatApiError(err, '更新单中继策略失败')
  } finally {
    busyRelay.value = ''
  }
}

let timer
onMounted(() => {
  load()
  timer = setInterval(load, 10000)
})
onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<template>
  <div class="space-y-4">
    <section class="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <StatTile label="中继总数" :value="summary.total_relays ?? 0" :hint="`在线 ${summary.online_relays ?? 0} 台`" />
      <StatTile label="可调度中继" :value="summary.schedulable_relays ?? 0" hint="排除摘除与异常节点" tone="ok" />
      <StatTile label="已摘除" :value="summary.drained_relays ?? 0" hint="DB 摘除 + 环境变量排除" :tone="(summary.drained_relays ?? 0) > 0 ? 'warn' : 'default'" />
      <StatTile label="活跃会话" :value="summary.active_sessions ?? 0" :hint="`聚合 EWMA ${formatMbps(summary.aggregate_ewma_mbps ?? 0)}`" />
    </section>

    <p v-if="error" role="alert" class="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300">
      {{ error }}
    </p>
    <p v-if="notice" role="status" class="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-700 dark:text-emerald-300">
      {{ notice }}
    </p>

    <!-- Global Concurrency & Rate Policy -->
    <section class="card p-4">
      <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 class="text-sm font-semibold text-slate-900 dark:text-white">全局并发与限速策略</h2>
          <p class="text-[11px] text-slate-500 dark:text-slate-400">控制新创建 relay-v2 会话的默认并行度、最多中继数、尾块双镜像比例及总限速</p>
        </div>
        <button type="button" class="btn !h-8" :disabled="loading" @click="load">刷新</button>
      </div>
      <form class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5" @submit.prevent="saveGlobalPolicy">
        <label class="block">
          <span class="mb-1 block text-[11px] text-slate-500">单中继默认并行度 (1-16)</span>
          <input v-model.number="policyForm.default_provider_parallelism_cap" type="number" min="1" max="16" required class="field" />
        </label>
        <label class="block">
          <span class="mb-1 block text-[11px] text-slate-500">单会话最多中继数 (1-32)</span>
          <input v-model.number="policyForm.default_max_providers" type="number" min="1" max="32" required class="field" />
        </label>
        <label class="block">
          <span class="mb-1 block text-[11px] text-slate-500">尾块镜像比例 (0-0.25)</span>
          <input v-model.number="policyForm.default_tail_mirror_ratio" type="number" min="0" max="0.25" step="0.01" required class="field" />
        </label>
        <label class="block">
          <span class="mb-1 block text-[11px] text-slate-500">全局限速 Mbps（留空不限）</span>
          <input v-model="policyForm.global_rate_limit_mbps" type="number" min="1" step="10" placeholder="不限" class="field" />
        </label>
        <div class="flex items-end">
          <button type="submit" :disabled="savingPolicy" class="btn-primary w-full">
            {{ savingPolicy ? '保存中…' : '应用策略' }}
          </button>
        </div>
      </form>
    </section>

    <!-- Relay Health, Drain & Per-Relay Policy -->
    <section class="card overflow-hidden">
      <div class="border-b border-slate-200/80 px-4 py-3 dark:border-white/10">
        <h2 class="text-sm font-semibold text-slate-900 dark:text-white">中继状态与一键摘除 / 恢复</h2>
        <p class="text-[11px] text-slate-500 dark:text-slate-400">摘除状态落库持久化（替代旧环境变量），立即从后续 relay-v2 路由中移除</p>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>中继节点</th>
              <th>地区</th>
              <th>健康 / 调度</th>
              <th>EWMA 吞吐</th>
              <th>活跃会话</th>
              <th>并发 / 限速</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!relays.length">
              <td colspan="7" class="py-8 text-center text-slate-400">暂无中继节点</td>
            </tr>
            <tr v-for="r in relays" :key="r.node_id">
              <td class="whitespace-nowrap">
                <router-link :to="`/nodes/${encodeURIComponent(r.node_id)}`" class="font-mono font-semibold text-emerald-700 hover:underline dark:text-emerald-400">
                  {{ r.node_id }}
                </router-link>
                <p v-if="r.relay_drain_reason" class="text-[10px] text-amber-600 dark:text-amber-400">
                  {{ r.relay_drain_reason }}
                </p>
              </td>
              <td class="whitespace-nowrap">{{ r.region || '—' }}</td>
              <td class="whitespace-nowrap">
                <div class="flex flex-wrap items-center gap-1">
                  <span class="pill" :class="r.data_plane_healthy ? 'pill-ok' : 'pill-err'">
                    {{ r.data_plane_healthy ? '数据面正常' : r.provider_status || '异常' }}
                  </span>
                  <span v-if="r.relay_drained" class="pill pill-warn">已摘除</span>
                  <span v-else-if="r.env_excluded" class="pill pill-warn">ENV 排除</span>
                  <span v-if="r.premium" class="pill pill-muted">T{{ r.tier }}</span>
                </div>
              </td>
              <td class="whitespace-nowrap tabular-nums">
                {{ r.ewma_mbps != null ? formatMbps(r.ewma_mbps) : '—' }}
              </td>
              <td class="whitespace-nowrap tabular-nums">{{ r.active_sessions }}</td>
              <td class="whitespace-nowrap tabular-nums">
                {{ r.effective_parallelism_cap }} 通道
                <span class="text-slate-400">·</span>
                {{ r.relay_rate_limit_mbps ? formatMbps(r.relay_rate_limit_mbps) : '不限' }}
              </td>
              <td class="whitespace-nowrap">
                <div class="flex items-center gap-1.5">
                  <button
                    type="button"
                    :disabled="busyRelay === r.node_id"
                    :class="r.relay_drained ? 'btn-primary !h-7 !px-2.5' : 'btn-warn !h-7 !px-2.5'"
                    @click="toggleDrain(r)"
                  >
                    {{ r.relay_drained ? '恢复调度' : '摘除' }}
                  </button>
                  <button type="button" class="btn !h-7 !px-2" @click="openRelayPolicy(r)">限速</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Per-Relay Policy Editor Modal -->
    <div v-if="editingRelayId" class="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
      <form class="card w-full max-w-md space-y-3 p-5" @submit.prevent="saveRelayPolicy">
        <div class="flex items-center justify-between border-b border-slate-200 pb-2.5 dark:border-white/10">
          <h3 class="text-sm font-semibold">中继独立策略 · {{ editingRelayId }}</h3>
          <button type="button" class="btn !h-7 !px-2" @click="editingRelayId = ''">关闭</button>
        </div>
        <label class="block">
          <span class="mb-1 block text-xs text-slate-500">并行通道上限 (1-16，留空继承全局)</span>
          <input v-model="relayPolicyForm.relay_parallelism_cap" type="number" min="1" max="16" placeholder="继承全局" class="field" />
        </label>
        <label class="block">
          <span class="mb-1 block text-xs text-slate-500">单节点限速 Mbps（留空不限）</span>
          <input v-model="relayPolicyForm.relay_rate_limit_mbps" type="number" min="1" step="10" placeholder="不限" class="field" />
        </label>
        <div class="flex justify-end gap-2 pt-1">
          <button type="button" class="btn" @click="editingRelayId = ''">取消</button>
          <button type="submit" :disabled="busyRelay === editingRelayId" class="btn-primary">保存</button>
        </div>
      </form>
    </div>

    <!-- Relay-v2 Sessions List -->
    <section class="card overflow-hidden">
      <div class="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200/80 px-4 py-3 dark:border-white/10">
        <div>
          <h2 class="text-sm font-semibold text-slate-900 dark:text-white">relay-v2 会话列表</h2>
          <p class="text-[11px] text-slate-500 dark:text-slate-400">查看实时流式传输及近期会话的中继分配情况</p>
        </div>
        <div class="flex items-center gap-1.5">
          <button
            type="button"
            class="btn !h-7 !px-2.5"
            :class="sessionFilter === 'all' ? '!border-emerald-500 !bg-emerald-500/15 !text-emerald-700 dark:!text-emerald-300' : ''"
            @click="sessionFilter = 'all'"
          >
            全部 ({{ sessions.length }})
          </button>
          <button
            type="button"
            class="btn !h-7 !px-2.5"
            :class="sessionFilter === 'live' ? '!border-emerald-500 !bg-emerald-500/15 !text-emerald-700 dark:!text-emerald-300' : ''"
            @click="sessionFilter = 'live'"
          >
            进行中
          </button>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>会话 / 文件</th>
              <th>源 → 目标</th>
              <th>大小 / 分块</th>
              <th>分配中继</th>
              <th>平均速率</th>
              <th>状态</th>
              <th>创建时间</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!visibleSessions.length">
              <td colspan="7" class="py-8 text-center text-slate-400">暂无符合条件的会话</td>
            </tr>
            <tr v-for="s in visibleSessions" :key="s.transfer_id">
              <td class="max-w-[210px]">
                <p class="truncate font-medium text-slate-900 dark:text-white">{{ s.file_name }}</p>
                <p class="truncate font-mono text-[10px] text-slate-400">{{ s.transfer_id }}</p>
              </td>
              <td class="whitespace-nowrap font-mono text-[11px]">
                {{ s.uploader_node_id || 'admin' }} → {{ s.target_node_id }}
              </td>
              <td class="whitespace-nowrap tabular-nums">
                {{ formatBytes(s.size_bytes) }} · {{ s.total_chunks }} 块
              </td>
              <td class="max-w-[240px]">
                <div class="flex flex-wrap gap-1">
                  <span v-for="pid in (s.provider_ids || [])" :key="pid" class="pill pill-muted font-mono !text-[10px]">
                    {{ pid }}
                  </span>
                </div>
              </td>
              <td class="whitespace-nowrap tabular-nums">{{ s.avg_mbps ? formatMbps(s.avg_mbps) : '—' }}</td>
              <td>
                <span
                  class="pill"
                  :class="s.status === 'landed' ? 'pill-ok' : s.status === 'failed' ? 'pill-err' : 'pill-warn'"
                >
                  {{ s.status }}
                </span>
              </td>
              <td class="whitespace-nowrap text-[11px] text-slate-500">{{ formatDateTime(s.created_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>
