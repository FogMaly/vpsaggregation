<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import {
  createExecTask,
  getHealth,
  listExecTasks,
  listNodes,
  listPlatformEvents,
} from '@/api/platform'
import { formatApiError, formatDateTime, isPrimaryPlatformNode } from '@/utils/format'

const route = useRoute()

const loading = ref(true)
const running = ref(false)
const error = ref('')
const notice = ref('')

const nodes = ref([])
const selectedNodeId = ref('')
const command = ref('systemctl is-active fognas-provider || uptime')
const timeoutSeconds = ref(30)
const execTasks = ref([])
const health = ref(null)
const events = ref([])

const primaryNodes = computed(() => nodes.value.filter(isPrimaryPlatformNode))

async function loadMeta() {
  loading.value = true
  error.value = ''
  try {
    const [nList, h, ev] = await Promise.all([
      listNodes(),
      getHealth().catch(() => null),
      listPlatformEvents(40).catch(() => ({ events: [] })),
    ])
    nodes.value = nList || []
    health.value = h
    events.value = ev?.events || []
    const requested = String(route.query?.node || '').trim()
    if (requested && primaryNodes.value.some((n) => n.node_id === requested)) {
      selectedNodeId.value = requested
    } else if (!selectedNodeId.value && primaryNodes.value.length) {
      selectedNodeId.value = primaryNodes.value[0].node_id
    }
    if (selectedNodeId.value) {
      execTasks.value = await listExecTasks(selectedNodeId.value, 20).catch(() => [])
    }
  } catch (err) {
    error.value = formatApiError(err, '加载运维信息失败')
  } finally {
    loading.value = false
  }
}

watch(selectedNodeId, async (nid) => {
  if (!nid) {
    execTasks.value = []
    return
  }
  execTasks.value = await listExecTasks(nid, 20).catch(() => [])
})

async function runExec() {
  if (!selectedNodeId.value || !command.value.trim()) return
  running.value = true
  error.value = ''
  notice.value = ''
  try {
    const task = await createExecTask(selectedNodeId.value, command.value.trim(), timeoutSeconds.value)
    notice.value = `远程执行任务已入队：${task.task_id}`
    execTasks.value = await listExecTasks(selectedNodeId.value, 20)
  } catch (err) {
    error.value = formatApiError(err, '创建远程执行任务失败')
  } finally {
    running.value = false
  }
}

onMounted(loadMeta)
</script>

<template>
  <div class="space-y-4">
    <p v-if="error" role="alert" class="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300">
      {{ error }}
    </p>
    <p v-if="notice" role="status" class="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-700 dark:text-emerald-300">
      {{ notice }}
    </p>

    <div class="grid grid-cols-1 gap-4 xl:grid-cols-3">
      <!-- fogagent Remote Exec -->
      <section class="card space-y-4 p-4 xl:col-span-2">
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200/80 pb-3 dark:border-white/10">
          <div>
            <h2 class="text-sm font-semibold text-slate-900 dark:text-white">fogagent 远程执行</h2>
            <p class="text-[11px] text-slate-500 dark:text-slate-400">向受管 VPS 节点下发运维命令并实时回传 stdout / stderr</p>
          </div>
          <button type="button" class="btn !h-8" :disabled="loading" @click="loadMeta">刷新</button>
        </div>

        <form class="space-y-3" @submit.prevent="runExec">
          <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <label class="block sm:col-span-2">
              <span class="mb-1 block text-xs text-slate-500">目标节点</span>
              <select v-model="selectedNodeId" class="field font-mono">
                <option v-for="n in primaryNodes" :key="n.node_id" :value="n.node_id">
                  {{ n.node_id }} ({{ n.region || n.status }})
                </option>
              </select>
            </label>
            <label class="block">
              <span class="mb-1 block text-xs text-slate-500">超时（秒，1-300）</span>
              <input v-model.number="timeoutSeconds" type="number" min="1" max="300" class="field" />
            </label>
          </div>

          <label class="block">
            <span class="mb-1 block text-xs text-slate-500">命令</span>
            <textarea
              v-model="command"
              rows="2"
              required
              class="field !h-auto py-2 font-mono text-xs"
              placeholder="例如 curl -sk https://127.0.0.1:18444/health"
            />
          </label>

          <button type="submit" :disabled="!selectedNodeId || running" class="btn-primary">
            {{ running ? '下发中…' : '下发远程执行' }}
          </button>
        </form>

        <div class="space-y-2.5">
          <p v-if="!execTasks.length" class="py-4 text-center text-xs text-slate-400">该节点暂无远程执行记录</p>
          <div v-for="task in execTasks.slice(0, 8)" :key="task.task_id" class="subcard p-3 text-xs">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span class="font-mono font-medium text-slate-900 dark:text-white">{{ task.command }}</span>
              <div class="flex items-center gap-1.5">
                <span
                  class="pill"
                  :class="
                    task.status === 'succeeded' || (task.status === 'completed' && task.exit_code === 0)
                      ? 'pill-ok'
                      : task.status === 'failed' || (task.exit_code != null && task.exit_code !== 0)
                        ? 'pill-err'
                        : 'pill-warn'
                  "
                >
                  {{ task.status }}<template v-if="task.exit_code != null"> (rc={{ task.exit_code }})</template>
                </span>
                <span class="text-[10px] text-slate-400">{{ formatDateTime(task.created_at) }}</span>
              </div>
            </div>
            <pre v-if="task.stdout" class="mt-2 max-h-32 overflow-auto rounded bg-slate-900/90 p-2 font-mono text-[11px] text-emerald-200">{{ task.stdout }}</pre>
            <pre v-if="task.stderr || task.error" class="mt-1.5 max-h-24 overflow-auto rounded bg-rose-950/70 p-2 font-mono text-[11px] text-rose-200">{{ task.stderr || task.error }}</pre>
          </div>
        </div>
      </section>

      <!-- Release Metadata -->
      <section class="card p-4">
        <h2 class="mb-3 border-b border-slate-200/80 pb-3 text-sm font-semibold text-slate-900 dark:border-white/10 dark:text-white">
          发布记录与运行证据
        </h2>
        <dl v-if="health?.release" class="space-y-2.5 text-xs">
          <div>
            <dt class="text-slate-400">Release ID</dt>
            <dd class="mt-0.5 break-all font-mono font-semibold text-emerald-600 dark:text-emerald-400">
              {{ health.release.release_id }}
            </dd>
          </div>
          <div>
            <dt class="text-slate-400">Schema Revision</dt>
            <dd class="mt-0.5 font-mono">{{ health.release.schema_revision }}</dd>
          </div>
          <div>
            <dt class="text-slate-400">Git Commit</dt>
            <dd class="mt-0.5 break-all font-mono">{{ health.release.git_commit }}</dd>
          </div>
          <div>
            <dt class="text-slate-400">进程启动时间</dt>
            <dd class="mt-0.5 font-mono">{{ formatDateTime(health.release.process_started_at) }}</dd>
          </div>
          <div>
            <dt class="text-slate-400">最近发布时间</dt>
            <dd class="mt-0.5 font-mono">{{ health.release.deployed_at }}</dd>
          </div>
          <div>
            <dt class="text-slate-400">源码指纹 (SHA-256)</dt>
            <dd class="mt-0.5 break-all font-mono text-[10px] text-slate-500">
              {{ health.release.runtime_source_sha256 }}
            </dd>
          </div>
        </dl>
        <p v-else class="text-xs text-slate-400">未获取到控制面发布证据</p>
      </section>
    </div>

    <!-- Audit / Control Events -->
    <section class="card overflow-hidden">
      <div class="border-b border-slate-200/80 px-4 py-3 dark:border-white/10">
        <h2 class="text-sm font-semibold text-slate-900 dark:text-white">平台审计与变更记录</h2>
        <p class="text-[11px] text-slate-500 dark:text-slate-400">记录中继摘除恢复、策略调整、客户端指令与互传等全部控制动作</p>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>时间</th>
              <th>事件类型</th>
              <th>发起方</th>
              <th>目标</th>
              <th>详情</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!events.length">
              <td colspan="5" class="py-8 text-center text-slate-400">暂无审计事件</td>
            </tr>
            <tr v-for="ev in events" :key="ev.event_id || ev.id">
              <td class="whitespace-nowrap text-[11px] text-slate-500">{{ formatDateTime(ev.created_at) }}</td>
              <td class="whitespace-nowrap"><span class="pill pill-muted font-mono">{{ ev.event_type }}</span></td>
              <td class="whitespace-nowrap font-mono text-[11px]">{{ ev.source }}</td>
              <td class="whitespace-nowrap font-mono text-[11px]">{{ ev.target || '—' }}</td>
              <td class="max-w-[360px] truncate font-mono text-[11px] text-slate-500">
                {{ ev.payload ? JSON.stringify(ev.payload) : '—' }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>
