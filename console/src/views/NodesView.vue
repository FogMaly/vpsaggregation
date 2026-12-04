<script setup>
import { computed, onMounted, ref } from 'vue'
import { listNodes } from '@/api/platform'
import {
  buildNodeInstallCommand,
  buildProviderInstallCommand,
  classifyPrimaryNode,
  formatApiError,
  formatDateTime,
  isPrimaryPlatformNode,
  nodeStatusMeta,
} from '@/utils/format'

const loading = ref(true)
const error = ref('')
const nodes = ref([])
const activeGroup = ref('all')
const query = ref('')
const showInstallModal = ref(false)
const installNodeId = ref('')
const copiedKey = ref('')

const primaryNodes = computed(() => nodes.value.filter(isPrimaryPlatformNode))

const counts = computed(() => {
  const res = { all: primaryNodes.value.length, control: 0, relay: 0, client: 0 }
  for (const n of primaryNodes.value) {
    const g = classifyPrimaryNode(n)
    if (res[g] !== undefined) res[g] += 1
  }
  return res
})

const filteredNodes = computed(() => {
  const q = query.value.trim().toLowerCase()
  return primaryNodes.value.filter((n) => {
    const grp = classifyPrimaryNode(n)
    if (activeGroup.value !== 'all' && grp !== activeGroup.value) return false
    if (!q) return true
    return [n.node_id, n.name, n.region, n.ip_address, n.roles, n.tags]
      .filter(Boolean)
      .some((v) => String(v).toLowerCase().includes(q))
  })
})

function groupLabel(node) {
  const g = classifyPrimaryNode(node)
  if (g === 'control') return '控制机'
  if (g === 'client') return 'NAS / 客户端'
  return '中继节点'
}

async function copyText(key, text) {
  try {
    await navigator.clipboard.writeText(text)
    copiedKey.value = key
    setTimeout(() => {
      if (copiedKey.value === key) copiedKey.value = ''
    }, 1800)
  } catch {
    // Clipboard blocked
  }
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    nodes.value = await listNodes()
  } catch (err) {
    error.value = formatApiError(err, '获取节点列表失败')
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="space-y-4">
    <section class="card p-4">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="flex flex-wrap items-center gap-1.5">
          <button
            v-for="tab in [
              { id: 'all', label: `全部 (${counts.all})` },
              { id: 'relay', label: `中继 (${counts.relay})` },
              { id: 'client', label: `NAS / 客户端 (${counts.client})` },
              { id: 'control', label: `控制机 (${counts.control})` },
            ]"
            :key="tab.id"
            type="button"
            class="btn !h-8"
            :class="activeGroup === tab.id ? '!border-emerald-500 !bg-emerald-500/15 !text-emerald-700 dark:!text-emerald-300' : ''"
            @click="activeGroup = tab.id"
          >
            {{ tab.label }}
          </button>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <input
            v-model="query"
            type="search"
            placeholder="搜索节点 ID / 地区 / IP"
            class="field !h-8 w-48 sm:w-56"
          />
          <button
            type="button"
            class="btn-primary !h-8"
            @click="
              installNodeId = '';
              showInstallModal = true
            "
          >
            安装命令
          </button>
          <button type="button" class="btn !h-8" :disabled="loading" @click="load">刷新</button>
        </div>
      </div>
    </section>

    <p v-if="error" role="alert" class="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300">
      {{ error }}
    </p>

    <section class="card overflow-hidden">
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>节点</th>
              <th>类型</th>
              <th>状态</th>
              <th>地区 / IP</th>
              <th>CPU / 内存 / 磁盘</th>
              <th>RTT</th>
              <th>最近心跳</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!loading && !filteredNodes.length">
              <td colspan="8" class="py-10 text-center text-slate-400">没有匹配的主要节点</td>
            </tr>
            <tr v-for="n in filteredNodes" :key="n.node_id">
              <td class="max-w-[200px]">
                <router-link
                  :to="`/nodes/${encodeURIComponent(n.node_id)}`"
                  class="block truncate font-semibold text-emerald-700 hover:underline dark:text-emerald-400"
                >
                  {{ n.name || n.node_id }}
                </router-link>
                <span class="block truncate font-mono text-[10px] text-slate-400">{{ n.node_id }}</span>
              </td>
              <td>
                <span class="pill pill-muted">{{ groupLabel(n) }}</span>
              </td>
              <td>
                <span class="pill" :class="nodeStatusMeta(n.status).cls">
                  <span class="h-1.5 w-1.5 rounded-full" :class="nodeStatusMeta(n.status).dot" />
                  {{ nodeStatusMeta(n.status).label }}
                </span>
              </td>
              <td class="whitespace-nowrap">
                <p>{{ n.region || '—' }}</p>
                <p class="font-mono text-[10px] text-slate-400">{{ n.ip_address || '—' }}</p>
              </td>
              <td class="whitespace-nowrap tabular-nums">
                {{ n.cpu_usage_pct != null ? `${Number(n.cpu_usage_pct).toFixed(0)}%` : '—' }} /
                {{ n.memory_usage_pct != null ? `${Number(n.memory_usage_pct).toFixed(0)}%` : '—' }} /
                {{ n.disk_used_pct != null ? `${Number(n.disk_used_pct).toFixed(0)}%` : '—' }}
              </td>
              <td class="whitespace-nowrap tabular-nums">
                {{ n.rtt_ms != null ? `${Number(n.rtt_ms).toFixed(1)} ms` : '—' }}
              </td>
              <td class="whitespace-nowrap text-[11px] text-slate-500">
                {{ formatDateTime(n.last_heartbeat_at) }}
              </td>
              <td class="whitespace-nowrap">
                <div class="flex items-center gap-1.5">
                  <router-link :to="`/nodes/${encodeURIComponent(n.node_id)}`" class="btn !h-7 !px-2">
                    详情
                  </router-link>
                  <button
                    type="button"
                    class="btn !h-7 !px-2"
                    @click="
                      installNodeId = n.node_id;
                      showInstallModal = true
                    "
                  >
                    脚本
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Install Commands Modal -->
    <div v-if="showInstallModal" class="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
      <div class="card w-full max-w-2xl p-5">
        <div class="flex items-center justify-between border-b border-slate-200 pb-3 dark:border-white/10">
          <h3 class="text-sm font-semibold text-slate-900 dark:text-white">
            节点与 Rust 中继安装命令（D12）
          </h3>
          <button type="button" class="btn !h-7 !px-2.5" @click="showInstallModal = false">关闭</button>
        </div>
        <div class="mt-4 space-y-4 text-xs">
          <label class="block">
            <span class="mb-1 block font-medium text-slate-600 dark:text-slate-300">节点 ID</span>
            <input v-model.trim="installNodeId" type="text" placeholder="例如 fs-fr-ovh-rbx" class="field font-mono" />
          </label>

          <div>
            <div class="mb-1 flex items-center justify-between">
              <span class="font-medium text-slate-700 dark:text-slate-200">1. 安装 fogagent（通过 /api/install-agent.py）</span>
              <button
                type="button"
                class="btn !h-7 !px-2"
                @click="copyText('node', buildNodeInstallCommand(installNodeId))"
              >
                {{ copiedKey === 'node' ? '已复制' : '复制' }}
              </button>
            </div>
            <pre class="subcard overflow-x-auto p-3 font-mono text-[11px] leading-relaxed">{{ buildNodeInstallCommand(installNodeId) }}</pre>
          </div>

          <div>
            <div class="mb-1 flex items-center justify-between">
              <span class="font-medium text-slate-700 dark:text-slate-200">2. 安装 Rust 中继（直接校验 sha256 + --disable-v1 + TLS）</span>
              <button
                type="button"
                class="btn !h-7 !px-2"
                @click="copyText('provider', buildProviderInstallCommand(installNodeId))"
              >
                {{ copiedKey === 'provider' ? '已复制' : '复制' }}
              </button>
            </div>
            <pre class="subcard overflow-x-auto p-3 font-mono text-[11px] leading-relaxed">{{ buildProviderInstallCommand(installNodeId) }}</pre>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
