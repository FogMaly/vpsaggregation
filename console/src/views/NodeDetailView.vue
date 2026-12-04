<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { approveNode, getNode, getNodeHistory } from '@/api/platform'
import {
  buildNodeInstallCommand,
  buildProviderInstallCommand,
  classifyPrimaryNode,
  formatApiError,
  formatDateTime,
  formatUptime,
  nodeStatusMeta,
} from '@/utils/format'

const route = useRoute()
const nodeId = computed(() => String(route.params.nodeId || ''))
const loading = ref(true)
const error = ref('')
const notice = ref('')
const node = ref(null)
const history = ref([])

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [n, h] = await Promise.all([
      getNode(nodeId.value),
      getNodeHistory(nodeId.value, 24).catch(() => ({ samples: [] })),
    ])
    node.value = n
    history.value = h?.samples || []
  } catch (err) {
    error.value = formatApiError(err, '加载节点详情失败')
  } finally {
    loading.value = false
  }
}

async function handleApprove() {
  notice.value = ''
  error.value = ''
  try {
    node.value = await approveNode(nodeId.value)
    notice.value = '节点已审批上线。'
  } catch (err) {
    error.value = formatApiError(err, '审批节点失败')
  }
}

onMounted(load)
</script>

<template>
  <div class="space-y-4">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <router-link to="/nodes" class="btn !h-8">← 返回节点</router-link>
        <h2 class="text-base font-semibold text-slate-900 dark:text-white">
          {{ node?.name || nodeId }}
        </h2>
        <span v-if="node" class="pill" :class="nodeStatusMeta(node.status).cls">
          {{ nodeStatusMeta(node.status).label }}
        </span>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <button
          v-if="node && node.status === 'draft'"
          type="button"
          class="btn-primary !h-8"
          @click="handleApprove"
        >
          审批上线
        </button>
        <router-link :to="{ path: '/ops', query: { node: nodeId } }" class="btn !h-8">
          fogagent 执行
        </router-link>
        <button type="button" class="btn !h-8" :disabled="loading" @click="load">刷新</button>
      </div>
    </div>

    <p v-if="error" role="alert" class="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300">
      {{ error }}
    </p>
    <p v-if="notice" role="status" class="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-700 dark:text-emerald-300">
      {{ notice }}
    </p>

    <div v-if="node" class="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <section class="card p-4">
        <h3 class="mb-3 text-sm font-semibold text-slate-900 dark:text-white">基础信息</h3>
        <dl class="grid grid-cols-2 gap-x-4 gap-y-2.5 text-xs">
          <div>
            <dt class="text-slate-400">Node ID</dt>
            <dd class="mt-0.5 break-all font-mono font-medium">{{ node.node_id }}</dd>
          </div>
          <div>
            <dt class="text-slate-400">归类</dt>
            <dd class="mt-0.5 font-medium">{{ classifyPrimaryNode(node) }}</dd>
          </div>
          <div>
            <dt class="text-slate-400">地区</dt>
            <dd class="mt-0.5">{{ node.region || '—' }}</dd>
          </div>
          <div>
            <dt class="text-slate-400">IP 地址</dt>
            <dd class="mt-0.5 font-mono">{{ node.ip_address || '—' }}</dd>
          </div>
          <div>
            <dt class="text-slate-400">角色 (roles)</dt>
            <dd class="mt-0.5 break-all font-mono">{{ node.roles || node.role || '—' }}</dd>
          </div>
          <div>
            <dt class="text-slate-400">Agent 版本</dt>
            <dd class="mt-0.5 font-mono">{{ node.agent_version || '—' }}</dd>
          </div>
          <div>
            <dt class="text-slate-400">系统 / 架构</dt>
            <dd class="mt-0.5">{{ [node.os_name, node.architecture].filter(Boolean).join(' · ') || '—' }}</dd>
          </div>
          <div>
            <dt class="text-slate-400">运行时长</dt>
            <dd class="mt-0.5">{{ formatUptime(node.uptime_seconds) }}</dd>
          </div>
          <div class="col-span-2">
            <dt class="text-slate-400">标签与策略 (tags)</dt>
            <dd class="mt-0.5 break-all font-mono text-[11px]">{{ node.tags || '默认开放策略' }}</dd>
          </div>
        </dl>
      </section>

      <section class="card p-4">
        <h3 class="mb-3 text-sm font-semibold text-slate-900 dark:text-white">实时遥测</h3>
        <div class="grid grid-cols-2 gap-3 text-xs">
          <div class="subcard p-3">
            <p class="text-slate-400">CPU 使用率</p>
            <p class="mt-1 text-lg font-semibold tabular-nums">
              {{ node.cpu_usage_pct != null ? `${Number(node.cpu_usage_pct).toFixed(1)}%` : '—' }}
            </p>
          </div>
          <div class="subcard p-3">
            <p class="text-slate-400">内存使用率</p>
            <p class="mt-1 text-lg font-semibold tabular-nums">
              {{ node.memory_usage_pct != null ? `${Number(node.memory_usage_pct).toFixed(1)}%` : '—' }}
            </p>
          </div>
          <div class="subcard p-3">
            <p class="text-slate-400">磁盘占用</p>
            <p class="mt-1 text-lg font-semibold tabular-nums">
              {{ node.disk_used_pct != null ? `${Number(node.disk_used_pct).toFixed(1)}%` : '—' }}
            </p>
          </div>
          <div class="subcard p-3">
            <p class="text-slate-400">RTT / 空闲带宽</p>
            <p class="mt-1 text-lg font-semibold tabular-nums">
              {{ node.rtt_ms != null ? `${Number(node.rtt_ms).toFixed(1)} ms` : '—' }}
            </p>
          </div>
        </div>
        <p class="mt-3 text-[11px] text-slate-400">
          最近心跳：{{ formatDateTime(node.last_heartbeat_at) }} · 24h 采样点：{{ history.length }}
        </p>
      </section>
    </div>

    <section v-if="node" class="card p-4">
      <h3 class="mb-2 text-sm font-semibold text-slate-900 dark:text-white">部署命令（token 通过 stdin 安全传入）</h3>
      <div class="space-y-2.5 text-xs">
        <div>
          <p class="mb-1 text-slate-500">Node Agent：</p>
          <pre class="subcard overflow-x-auto p-3 font-mono text-[11px]">{{ buildNodeInstallCommand(node.node_id) }}</pre>
        </div>
        <div v-if="classifyPrimaryNode(node) === 'relay'">
          <p class="mb-1 text-slate-500">Rust 中继 Provider：</p>
          <pre class="subcard overflow-x-auto p-3 font-mono text-[11px]">{{ buildProviderInstallCommand(node.node_id) }}</pre>
        </div>
      </div>
    </section>
  </div>
</template>
