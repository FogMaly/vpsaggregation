<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { getNodeHistory } from '@/api/nodes'
import { parseApiDate } from '@/utils/nodeDisplay'

const props = defineProps({
  nodeId: { type: String, required: true },
  hours: { type: Number, default: 24 },
})

const history = ref({ samples: [] })
const loading = ref(false)
const error = ref('')
const smooth = ref(false)
const connectBreaks = ref(true)
const selectedTaskIds = ref([])
const quarterRange = ref(false)

const TASK_COLORS = ['#0b9b79', '#2563eb', '#e11d48', '#9333ea', '#ea580c', '#0891b2', '#65a30d']

const tasks = computed(() => {
  const definitions = Array.isArray(history.value?.tasks) ? history.value.tasks : []
  const samples = visibleSamples.value
  return definitions.map((definition, index) => {
    const values = samples.map((sample) => sample.probe_results?.[String(definition.id)])
    const valid = values.filter((value) => value !== null && value !== undefined && Number.isFinite(Number(value)))
    return {
      ...definition,
      value: valid.length ? Number(valid[valid.length - 1]) : null,
      loss: values.length ? ((values.length - valid.length) / values.length) * 100 : 0,
      color: TASK_COLORS[index % TASK_COLORS.length],
      visible: selectedTaskIds.value.includes(definition.id),
    }
  })
})

const visibleSamples = computed(() => {
  const samples = Array.isArray(history.value?.samples) ? history.value.samples : []
  if (!quarterRange.value || samples.length < 4) return samples
  return samples.slice(Math.floor(samples.length * 0.75))
})

const chart = computed(() => {
  const samples = visibleSamples.value
  const width = 820
  const height = 250
  const padding = { top: 14, right: 28, bottom: 34, left: 40 }
  if (!samples.length) return { width, height, padding, latency: '', loss: '', area: '', points: [], yTicks: [] }
  const activeTasks = tasks.value.filter((task) => task.visible)
  const values = samples.flatMap((sample) => activeTasks.map((task) => {
    const rawValue = sample.probe_results?.[String(task.id)]
    return rawValue === null || rawValue === undefined ? Number.NaN : Number(rawValue)
  })).filter(Number.isFinite)
  const maxValue = Math.max(10, ...values)
  const x = (index) => padding.left + (index / Math.max(1, samples.length - 1)) * (width - padding.left - padding.right)
  const y = (value) => padding.top + (1 - Math.min(maxValue, Math.max(0, Number(value))) / maxValue) * (height - padding.top - padding.bottom)
  const series = activeTasks.map((task) => ({
    ...task,
    path: buildPath(samples, task.id, x, y),
  }))
  const points = samples.map((sample, index) => ({
    x: x(index),
    time: parseApiDate(sample.observed_at) || new Date(Number.NaN),
    rtt: sample.rtt_ms,
    loss: sample.packet_loss_pct,
  }))
  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((ratio) => ({ value: maxValue * (1 - ratio), y: padding.top + ratio * (height - padding.top - padding.bottom) }))
  return { width, height, padding, series, points, yTicks }
})

function buildPath(samples, taskId, x, y) {
  const segments = []
  let current = []
  for (let index = 0; index < samples.length; index += 1) {
    const rawValue = samples[index].probe_results?.[String(taskId)]
    const value = rawValue === null || rawValue === undefined ? Number.NaN : Number(rawValue)
    if (!Number.isFinite(value)) {
      if (!connectBreaks.value && current.length) { segments.push(current); current = [] }
      continue
    }
    current.push([x(index), y(value)])
  }
  if (current.length) segments.push(current)
  return segments.map((points) => smooth.value ? smoothPath(points) : linearPath(points)).join(' ')
}

function linearPath(points) {
  return points.map(([x, y], index) => `${index ? 'L' : 'M'} ${x.toFixed(2)} ${y.toFixed(2)}`).join(' ')
}

function smoothPath(points) {
  if (points.length < 3) return linearPath(points)
  let path = `M ${points[0][0].toFixed(2)} ${points[0][1].toFixed(2)}`
  for (let index = 1; index < points.length; index += 1) {
    const previous = points[index - 1]
    const current = points[index]
    const middle = (previous[0] + current[0]) / 2
    path += ` C ${middle.toFixed(2)} ${previous[1].toFixed(2)}, ${middle.toFixed(2)} ${current[1].toFixed(2)}, ${current[0].toFixed(2)} ${current[1].toFixed(2)}`
  }
  return path
}

function toggleAll() {
  const allVisible = tasks.value.length > 0 && selectedTaskIds.value.length === tasks.value.length
  selectedTaskIds.value = allVisible ? [] : tasks.value.map((task) => task.id)
}

function toggleTask(taskId) {
  selectedTaskIds.value = selectedTaskIds.value.includes(taskId)
    ? selectedTaskIds.value.filter((id) => id !== taskId)
    : [...selectedTaskIds.value, taskId]
}

function formatTaskValue(task) {
  if (task.value === null || task.value === undefined) return '不可用'
  return `${Number(task.value).toFixed(1)} ms | ${Number(task.loss || 0).toFixed(1)}%`
}

function timeLabel(date) {
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
}

async function loadHistory() {
  loading.value = true
  error.value = ''
  try {
    history.value = await getNodeHistory(props.nodeId, props.hours)
    const taskIds = (history.value?.tasks || []).map((task) => task.id)
    selectedTaskIds.value = selectedTaskIds.value.filter((id) => taskIds.includes(id))
    if (!selectedTaskIds.value.length) selectedTaskIds.value = taskIds
  } catch (requestError) {
    error.value = requestError?.response?.data?.detail || '延迟历史加载失败'
  } finally {
    loading.value = false
  }
}

watch(() => [props.nodeId, props.hours], loadHistory)
onMounted(loadHistory)
</script>

<template>
  <div class="relative flex min-h-[28rem] flex-col gap-4 tabular-nums">
    <div v-if="loading" class="absolute inset-0 z-10 flex items-center justify-center rounded-lg bg-white/75 backdrop-blur dark:bg-[#151b1a]/75"><UiIcon name="progress_activity" class="mr-2 h-5 w-5 animate-spin" />正在加载历史数据</div>
    <div v-if="error" class="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-500/20 dark:bg-red-500/10 dark:text-red-300">{{ error }}</div>

    <section class="rounded-lg border border-gray-200/90 bg-white/55 p-2 shadow-sm dark:border-white/15 dark:bg-white/[0.035]">
      <div class="flex flex-wrap items-center justify-center gap-2">
        <button v-for="task in tasks" :key="task.id" type="button" class="rounded-md px-3 py-1.5 text-center text-xs outline outline-2 transition-all" :class="task.visible ? 'bg-white dark:bg-white/10' : 'bg-transparent opacity-50 outline-transparent'" :style="task.visible ? { outlineColor: task.color, boxShadow: `0 0 8px ${task.color}55` } : {}" @click="toggleTask(task.id)">
          <span class="block font-semibold">{{ task.name }}</span><span class="mt-0.5 block">{{ formatTaskValue(task) }}</span>
        </button>
      </div>
    </section>

    <section class="flex min-h-0 flex-1 flex-col rounded-lg border border-gray-200/90 bg-white/55 shadow-sm dark:border-white/15 dark:bg-white/[0.035]">
      <header class="flex flex-wrap items-center justify-between gap-3 border-b border-gray-200/80 px-4 py-3 text-xs dark:border-white/10">
        <div class="flex flex-wrap gap-4">
          <label class="flex items-center gap-2"><input v-model="smooth" type="checkbox" />平滑</label>
          <label class="flex items-center gap-2"><input v-model="connectBreaks" type="checkbox" />连接断点</label>
        </div>
        <div class="flex gap-2">
          <button type="button" class="ui-button min-h-8 px-2.5 text-xs" @click="toggleAll"><UiIcon name="eye" class="h-3.5 w-3.5" />{{ selectedTaskIds.length === tasks.length ? '隐藏全部' : '显示全部' }}</button>
          <button type="button" class="ui-button min-h-8 px-2.5 text-xs" @click="quarterRange = !quarterRange"><UiIcon :name="quarterRange ? 'refresh' : 'trending_up'" class="h-3.5 w-3.5" />{{ quarterRange ? '重置范围' : '最近 1/4' }}</button>
        </div>
      </header>

      <div v-if="!visibleSamples.length" class="flex min-h-80 flex-1 items-center justify-center text-sm text-gray-500 dark:text-gray-400">暂无历史数据，新的 Agent 心跳会自动开始采样</div>
      <div v-else class="min-h-80 flex-1 overflow-hidden p-3">
        <svg :viewBox="`0 0 ${chart.width} ${chart.height}`" class="h-full min-h-72 w-full" role="img" aria-label="节点延迟与丢包历史图">
          <g v-for="tick in chart.yTicks" :key="tick.y"><line :x1="chart.padding.left" :x2="chart.width - chart.padding.right" :y1="tick.y" :y2="tick.y" stroke="currentColor" stroke-dasharray="2 4" class="text-gray-200 dark:text-white/10" /><text x="4" :y="tick.y + 4" class="fill-gray-400 text-[10px]">{{ tick.value.toFixed(0) }}</text></g>
          <path v-for="series in chart.series" :key="series.id" :d="series.path" fill="none" :stroke="series.color" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
          <text v-if="chart.points.length" :x="chart.padding.left" :y="chart.height - 8" class="fill-gray-400 text-[10px]">{{ timeLabel(chart.points[0].time) }}</text>
          <text v-if="chart.points.length" :x="chart.width - chart.padding.right" :y="chart.height - 8" text-anchor="end" class="fill-gray-400 text-[10px]">{{ timeLabel(chart.points[chart.points.length - 1].time) }}</text>
        </svg>
      </div>
    </section>
  </div>
</template>
