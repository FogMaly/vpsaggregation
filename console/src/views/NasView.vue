<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  createClientCommand,
  createRelayTransfer,
  listClientCommands,
  listClients,
  listRelayTransfers,
} from '@/api/platform'
import { formatApiError, formatBytes, formatDateTime } from '@/utils/format'

const loading = ref(true)
const error = ref('')
const notice = ref('')
const dispatching = ref(false)
const sendingTransfer = ref(false)

const clients = ref([])
const selectedNodeId = ref('')
const commands = ref([])
const transfers = ref([])

const limitsForm = ref({ max_sessions: 4, lane_cap: 12 })
const sendCmdForm = ref({ target_node_id: '', path: '', target_folder: '' })
const transferForm = ref({ source_node_id: '', target_node_id: '', source_path: '', target_folder: '' })

const selectedClient = computed(
  () => clients.value.find((c) => c.node_id === selectedNodeId.value) || null,
)

async function loadOverview() {
  error.value = ''
  try {
    const [cRes, tRes] = await Promise.all([listClients(), listRelayTransfers({ limit: 50 })])
    clients.value = cRes?.clients || []
    transfers.value = tRes?.transfers || []
    if (!selectedNodeId.value && clients.value.length) {
      selectedNodeId.value = clients.value[0].node_id
    }
    if (!transferForm.value.source_node_id && clients.value.length) {
      transferForm.value.source_node_id = clients.value[0].node_id
    }
    if (!transferForm.value.target_node_id && clients.value.length > 1) {
      transferForm.value.target_node_id = clients.value[1].node_id
    }
    if (selectedNodeId.value) {
      commands.value = await listClientCommands(selectedNodeId.value, 50)
    }
  } catch (err) {
    error.value = formatApiError(err, '加载 NAS 客户端状态失败')
  } finally {
    loading.value = false
  }
}

watch(selectedNodeId, async (nid) => {
  if (!nid) {
    commands.value = []
    return
  }
  try {
    commands.value = await listClientCommands(nid, 50)
  } catch {
    // Keep existing list on transient error
  }
})

async function dispatch(kind, args = {}) {
  if (!selectedNodeId.value) return
  dispatching.value = true
  error.value = ''
  notice.value = ''
  try {
    const cmd = await createClientCommand(selectedNodeId.value, kind, args)
    notice.value = `已下发指令 ${kind}（ID: ${cmd.id}），等待客户端长轮询执行。`
    commands.value = await listClientCommands(selectedNodeId.value, 50)
  } catch (err) {
    error.value = formatApiError(err, `下发 ${kind} 指令失败`)
  } finally {
    dispatching.value = false
  }
}

async function submitSetLimits() {
  await dispatch('set_limits', {
    max_sessions: Number(limitsForm.value.max_sessions),
    lane_cap: Number(limitsForm.value.lane_cap),
  })
}

async function submitSendCommand() {
  const args = {
    target_node_id: sendCmdForm.value.target_node_id.trim(),
    path: sendCmdForm.value.path.trim(),
  }
  if (sendCmdForm.value.target_folder.trim()) {
    args.target_folder = sendCmdForm.value.target_folder.trim()
  }
  await dispatch('send', args)
}

async function submitTransfer() {
  sendingTransfer.value = true
  error.value = ''
  notice.value = ''
  try {
    const payload = {
      source_node_id: transferForm.value.source_node_id.trim(),
      target_node_id: transferForm.value.target_node_id.trim(),
      source_path: transferForm.value.source_path.trim(),
    }
    if (transferForm.value.target_folder.trim()) {
      payload.target_folder = transferForm.value.target_folder.trim()
    }
    const created = await createRelayTransfer(payload)
    notice.value = `互传任务已创建：${created.transfer_job_id || created.fetch_id}`
    transferForm.value.source_path = ''
    await loadOverview()
  } catch (err) {
    error.value = formatApiError(err, '创建客户端互传任务失败')
  } finally {
    sendingTransfer.value = false
  }
}

let timer
onMounted(() => {
  loadOverview()
  timer = setInterval(loadOverview, 8000)
})
onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<template>
  <div class="space-y-4">
    <p v-if="error" role="alert" class="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300">
      {{ error }}
    </p>
    <p v-if="notice" role="status" class="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-700 dark:text-emerald-300">
      {{ notice }}
    </p>

    <!-- Registered Clients Cards -->
    <section class="card p-4">
      <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 class="text-sm font-semibold text-slate-900 dark:text-white">已接入客户端（NAS 优先）</h2>
          <p class="text-[11px] text-slate-500 dark:text-slate-400">基于现有节点身份与 token 双向互控，策略通过 nodes.tags 动态限定</p>
        </div>
        <button type="button" class="btn !h-8" :disabled="loading" @click="loadOverview">刷新</button>
      </div>

      <p v-if="!clients.length" class="py-6 text-center text-xs text-slate-400">暂无带 client 角色的客户端节点</p>

      <div class="grid grid-cols-1 gap-3 md:grid-cols-2">
        <button
          v-for="c in clients"
          :key="c.node_id"
          type="button"
          class="subcard p-3.5 text-left transition"
          :class="selectedNodeId === c.node_id ? '!border-emerald-500 ring-1 ring-emerald-500/30' : 'hover:border-slate-300 dark:hover:border-white/25'"
          @click="selectedNodeId = c.node_id"
        >
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="min-w-0">
              <p class="truncate text-sm font-semibold text-slate-900 dark:text-white">{{ c.name || c.node_id }}</p>
              <p class="truncate font-mono text-[11px] text-slate-500">{{ c.node_id }}</p>
            </div>
            <div class="flex flex-wrap items-center gap-1">
              <span v-if="c.is_nas" class="pill pill-muted">NAS</span>
              <span v-if="c.receive_paused" class="pill pill-warn">已暂停接收</span>
              <span class="pill" :class="c.consumer_online ? 'pill-ok' : 'pill-err'">
                {{ c.consumer_online ? 'Consumer 在线' : 'Consumer 离线' }}
              </span>
              <span class="pill" :class="c.command_poller_online ? 'pill-ok' : 'pill-muted'">
                {{ c.command_poller_online ? '指令就绪' : '未轮询指令' }}
              </span>
            </div>
          </div>

          <div v-if="c.last_status_command?.result" class="mt-2.5 grid grid-cols-3 gap-2 rounded-md bg-white/70 p-2 text-[11px] dark:bg-black/20">
            <div>
              <span class="text-slate-400">版本</span>
              <p class="font-mono font-medium">{{ c.last_status_command.result.version || '—' }}</p>
            </div>
            <div>
              <span class="text-slate-400">活跃会话</span>
              <p class="tabular-nums font-medium">{{ c.last_status_command.result.active_sessions ?? 0 }}</p>
            </div>
            <div>
              <span class="text-slate-400">通道上限</span>
              <p class="tabular-nums font-medium">{{ c.last_status_command.result.lane_cap ?? '—' }}</p>
            </div>
          </div>

          <div class="mt-2 flex flex-wrap gap-1 text-[10px] text-slate-400">
            <span>允许指令：{{ (c.allowed_commands || []).join(', ') || '无' }}</span>
          </div>
        </button>
      </div>
    </section>

    <!-- Command Dispatch + Client-to-Client Transfer -->
    <div class="grid grid-cols-1 gap-4 xl:grid-cols-2">
      <!-- Platform -> Client Commands -->
      <section class="card space-y-4 p-4">
        <div class="border-b border-slate-200/80 pb-3 dark:border-white/10">
          <h2 class="text-sm font-semibold text-slate-900 dark:text-white">
            平台 → 客户端指令下发
            <span v-if="selectedClient" class="ml-1 font-mono text-xs text-emerald-600 dark:text-emerald-400">
              {{ selectedClient.node_id }}
            </span>
          </h2>
          <p class="text-[11px] text-slate-500 dark:text-slate-400">支持 status / pause_receive / resume_receive / set_limits / send，全部写入 events 审计</p>
        </div>

        <div class="flex flex-wrap gap-2">
          <button type="button" class="btn-primary" :disabled="!selectedNodeId || dispatching" @click="dispatch('status')">
            获取状态 (status)
          </button>
          <button type="button" class="btn-warn" :disabled="!selectedNodeId || dispatching" @click="dispatch('pause_receive')">
            暂停接收 (pause_receive)
          </button>
          <button type="button" class="btn" :disabled="!selectedNodeId || dispatching" @click="dispatch('resume_receive')">
            恢复接收 (resume_receive)
          </button>
        </div>

        <form class="subcard grid grid-cols-1 gap-2.5 p-3 sm:grid-cols-3" @submit.prevent="submitSetLimits">
          <label class="block">
            <span class="mb-1 block text-[11px] text-slate-500">max_sessions (1-32)</span>
            <input v-model.number="limitsForm.max_sessions" type="number" min="1" max="32" required class="field !h-8" />
          </label>
          <label class="block">
            <span class="mb-1 block text-[11px] text-slate-500">lane_cap (1-16)</span>
            <input v-model.number="limitsForm.lane_cap" type="number" min="1" max="16" required class="field !h-8" />
          </label>
          <div class="flex items-end">
            <button type="submit" :disabled="!selectedNodeId || dispatching" class="btn w-full !h-8">
              下发 set_limits
            </button>
          </div>
        </form>

        <form class="subcard space-y-2.5 p-3" @submit.prevent="submitSendCommand">
          <p class="text-xs font-medium text-slate-700 dark:text-slate-200">通过指令触发发送 (send)</p>
          <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <input v-model="sendCmdForm.target_node_id" type="text" required placeholder="目标客户端 node_id" class="field !h-8 font-mono" />
            <input v-model="sendCmdForm.target_folder" type="text" placeholder="目标子目录（可选）" class="field !h-8" />
          </div>
          <div class="flex flex-col gap-2 sm:flex-row">
            <input v-model="sendCmdForm.path" type="text" required placeholder="源端绝对路径，例如 /volume1/fognas/a.bin" class="field !h-8 flex-1 font-mono" />
            <button type="submit" :disabled="!selectedNodeId || dispatching" class="btn !h-8">下发 send</button>
          </div>
        </form>
      </section>

      <!-- Direct D7 Client-to-Client Transfer -->
      <section class="card space-y-4 p-4">
        <div class="border-b border-slate-200/80 pb-3 dark:border-white/10">
          <h2 class="text-sm font-semibold text-slate-900 dark:text-white">客户端互传（D7 · relay-v2）</h2>
          <p class="text-[11px] text-slate-500 dark:text-slate-400">直接下发源客户端 → 中继矩阵 → 目标客户端流式传输任务</p>
        </div>

        <form class="space-y-3" @submit.prevent="submitTransfer">
          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label class="block">
              <span class="mb-1 block text-xs text-slate-500">源客户端 (source_node_id)</span>
              <input v-model="transferForm.source_node_id" type="text" required placeholder="例如 fs-cn-synology-sa6400" class="field font-mono" />
            </label>
            <label class="block">
              <span class="mb-1 block text-xs text-slate-500">目标客户端 (target_node_id)</span>
              <input v-model="transferForm.target_node_id" type="text" required placeholder="例如 fs-test-client-local" class="field font-mono" />
            </label>
          </div>
          <label class="block">
            <span class="mb-1 block text-xs text-slate-500">源端文件路径 (source_path)</span>
            <input v-model="transferForm.source_path" type="text" required placeholder="/volume1/fognas/sample.bin" class="field font-mono" />
          </label>
          <div class="flex flex-col gap-2 sm:flex-row">
            <input v-model="transferForm.target_folder" type="text" placeholder="目标子目录（可选）" class="field flex-1" />
            <button type="submit" :disabled="sendingTransfer" class="btn-primary">
              {{ sendingTransfer ? '提交中…' : '发起客户端互传' }}
            </button>
          </div>
        </form>

        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>任务 / 文件</th>
                <th>源 → 目标</th>
                <th>大小</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-if="!transfers.length">
                <td colspan="4" class="py-5 text-center text-slate-400">暂无互传记录</td>
              </tr>
              <tr v-for="t in transfers.slice(0, 8)" :key="t.transfer_job_id || t.fetch_id">
                <td class="max-w-[160px]">
                  <p class="truncate font-medium">{{ t.file_name || '—' }}</p>
                  <p class="truncate font-mono text-[10px] text-slate-400">{{ t.transfer_job_id || t.fetch_id }}</p>
                </td>
                <td class="whitespace-nowrap font-mono text-[11px]">{{ t.source_node_id }} → {{ t.target_node_id }}</td>
                <td class="whitespace-nowrap tabular-nums">{{ t.size_bytes ? formatBytes(t.size_bytes) : '待源端探测' }}</td>
                <td>
                  <span class="pill" :class="t.status === 'landed' ? 'pill-ok' : t.status === 'failed' ? 'pill-err' : 'pill-warn'">
                    {{ t.status }}
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>

    <!-- Command History -->
    <section class="card overflow-hidden">
      <div class="border-b border-slate-200/80 px-4 py-3 dark:border-white/10">
        <h2 class="text-sm font-semibold text-slate-900 dark:text-white">
          指令执行历史 {{ selectedNodeId ? `· ${selectedNodeId}` : '' }}
        </h2>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>指令</th>
              <th>参数</th>
              <th>状态</th>
              <th>创建 / 完成时间</th>
              <th>返回结果</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!commands.length">
              <td colspan="5" class="py-8 text-center text-slate-400">暂无指令记录</td>
            </tr>
            <tr v-for="cmd in commands" :key="cmd.id">
              <td class="whitespace-nowrap">
                <p class="font-mono font-semibold text-slate-900 dark:text-white">{{ cmd.kind }}</p>
                <p class="font-mono text-[10px] text-slate-400">{{ cmd.id }}</p>
              </td>
              <td class="max-w-[200px] font-mono text-[11px] text-slate-500">
                <span class="block truncate">{{ JSON.stringify(cmd.args || {}) }}</span>
              </td>
              <td class="whitespace-nowrap">
                <span
                  class="pill"
                  :class="
                    cmd.status === 'done'
                      ? 'pill-ok'
                      : cmd.status === 'failed' || cmd.status === 'expired'
                        ? 'pill-err'
                        : 'pill-warn'
                  "
                >
                  {{ cmd.status }}
                </span>
              </td>
              <td class="whitespace-nowrap text-[11px] text-slate-500">
                <p>{{ formatDateTime(cmd.created_at) }}</p>
                <p v-if="cmd.finished_at" class="text-[10px] text-slate-400">完成：{{ formatDateTime(cmd.finished_at) }}</p>
              </td>
              <td class="max-w-[360px]">
                <pre v-if="cmd.result" class="max-h-24 overflow-auto rounded bg-slate-100 p-1.5 font-mono text-[10px] dark:bg-black/30">{{ JSON.stringify(cmd.result, null, 2) }}</pre>
                <span v-else class="text-slate-400">—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>
