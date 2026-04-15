<script setup>
const props = defineProps({
  node: Object,
  idx: Number,
  isDark: Boolean,
  draggingIdx: Number,
  dragOverIdx: Number,
})

const emit = defineEmits(['dragStart', 'dragOver', 'drop', 'dragEnd', 'edit', 'delete'])

function getUsageColor(val, type = 'cpu') {
  const colors = {
    cpu: { low: ['bg-emerald-400/80', 'bg-green-500'], mid: ['bg-yellow-400/80', 'bg-yellow-500'], high: ['bg-red-400/80', 'bg-red-500'], threshold: [50, 80] },
    mem: { low: ['bg-emerald-400/80', 'bg-green-500'], mid: ['bg-yellow-400/80', 'bg-yellow-500'], high: ['bg-red-400/80', 'bg-red-500'], threshold: [50, 80] },
    disk: { low: ['bg-blue-400/80', 'bg-blue-500'], mid: ['bg-yellow-400/80', 'bg-yellow-500'], high: ['bg-red-400/80', 'bg-red-500'], threshold: [60, 80] },
  }
  const c = colors[type] || colors.cpu
  const idx = props.isDark ? 0 : 1
  if (val < c.threshold[0]) return c.low[idx]
  if (val < c.threshold[1]) return c.mid[idx]
  return c.high[idx]
}

function copyText(text) { navigator.clipboard?.writeText(text) }
</script>

<template>
  <tr
    draggable="true"
    @dragstart="emit('dragStart', idx)"
    @dragover.prevent="emit('dragOver', idx)"
    @drop="emit('drop', idx)"
    @dragend="emit('dragEnd')"
    :class="[
      props.isDark
        ? 'glass-table-row-dark'
        : 'glass-table-row-light',
      draggingIdx === idx ? 'opacity-50 scale-[1.01]' : '',
      dragOverIdx === idx && draggingIdx !== idx
        ? (props.isDark ? 'bg-white/5' : 'bg-black/5')
        : '',
      !node.isOnline
        ? (props.isDark ? 'striped-bg-red-translucent-diagonal' : 'bg-red-50/50')
        : ''
    ]"
    class="transition-all duration-200 ease-out select-none rounded-lg"
  >
    <!-- 拖拽指示 -->
    <td class="px-4 py-4 w-10">
      <span :class="props.isDark ? 'text-white/30' : 'text-gray-300'" class="material-symbols-outlined cursor-grab" style="font-size: 18px;">drag_indicator</span>
    </td>

    <!-- 节点信息 -->
    <td class="px-4 py-4">
      <div class="flex items-center gap-3">
        <!-- 地区标签 -->
        <div :class="props.isDark
          ? 'bg-white/10 text-white border border-white/10'
          : 'bg-black/5 text-gray-700 border border-black/5'"
          class="w-9 h-9 rounded-lg flex items-center justify-center text-xs font-bold flex-shrink-0 backdrop-blur-sm transition-all">
          {{ node.region.toUpperCase() }}
        </div>
        <div class="min-w-0">
          <div class="flex items-center gap-2">
            <span class="font-semibold text-sm" :class="props.isDark ? 'text-white' : 'text-gray-900'">{{ node.name }}</span>
            <span :class="props.isDark ? 'text-white/30' : 'text-gray-400'" class="text-xs">·</span>
            <span class="text-xs font-mono" :class="props.isDark ? 'text-white/40' : 'text-gray-500'">{{ node.version }}</span>
          </div>
          <div class="flex items-center gap-2 mt-0.5">
            <span class="text-xs font-mono" :class="props.isDark ? 'text-white/50' : 'text-gray-400'">{{ node.ip }}</span>
            <button @click="copyText(node.ip)" :class="props.isDark ? 'text-white/30 hover:text-white/60' : 'text-gray-300 hover:text-gray-500'" class="transition-colors" title="复制IP">
              <span class="material-symbols-outlined" style="font-size: 14px;">content_copy</span>
            </button>
          </div>
          <span v-if="node.note" class="text-xs mt-0.5 block" :class="props.isDark ? 'text-white/40' : 'text-gray-400'" style="max-width: 200px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">{{ node.note }}</span>
        </div>
      </div>
    </td>

    <!-- 状态 -->
    <td class="px-4 py-4 text-center">
      <span class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium backdrop-blur-sm transition-all" :class="node.isOnline
        ? (props.isDark ? 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30' : 'bg-green-100/80 text-green-700 border border-green-500/20')
        : (props.isDark ? 'bg-red-500/20 text-red-400 border border-red-500/30' : 'bg-red-100/80 text-red-700 border border-red-500/20')">
        <span class="w-1.5 h-1.5 rounded-full" :class="node.isOnline ? 'bg-emerald-400 animate-glow-pulse' : 'bg-red-400'"></span>
        {{ node.isOnline ? '在线' : '离线' }}
      </span>
    </td>

    <!-- CPU -->
    <td class="px-4 py-4 text-center">
      <div class="flex flex-col items-center gap-1">
        <span class="text-xs font-mono" :class="props.isDark ? 'text-white/80' : 'text-gray-900'">{{ node.cpuCores }}核</span>
        <div class="w-16 h-1.5 rounded-full overflow-hidden backdrop-blur-sm" :class="props.isDark ? 'bg-white/10' : 'bg-black/10'">
          <div class="h-full rounded-full transition-all duration-300" :class="getUsageColor(node.cpuUsage, 'cpu')" :style="{ width: node.cpuUsage + '%' }"></div>
        </div>
        <span class="text-xs font-mono" :class="props.isDark ? 'text-white/50' : 'text-gray-500'">{{ node.cpuUsage }}%</span>
      </div>
    </td>

    <!-- 内存 -->
    <td class="px-4 py-4 text-center">
      <div class="flex flex-col items-center gap-1">
        <span class="text-xs font-mono" :class="props.isDark ? 'text-white/80' : 'text-gray-900'">{{ node.memTotal }}</span>
        <div class="w-16 h-1.5 rounded-full overflow-hidden backdrop-blur-sm" :class="props.isDark ? 'bg-white/10' : 'bg-black/10'">
          <div class="h-full rounded-full transition-all duration-300" :class="getUsageColor(node.memUsage, 'mem')" :style="{ width: node.memUsage + '%' }"></div>
        </div>
        <span class="text-xs font-mono" :class="props.isDark ? 'text-white/50' : 'text-gray-500'">{{ node.memUsage }}%</span>
      </div>
    </td>

    <!-- 磁盘 -->
    <td class="px-4 py-4 text-center">
      <div class="flex flex-col items-center gap-1">
        <span class="text-xs font-mono" :class="props.isDark ? 'text-white/80' : 'text-gray-900'">{{ node.diskTotal }}</span>
        <div class="w-16 h-1.5 rounded-full overflow-hidden backdrop-blur-sm" :class="props.isDark ? 'bg-white/10' : 'bg-black/10'">
          <div class="h-full rounded-full transition-all duration-300" :class="getUsageColor(node.diskUsage, 'disk')" :style="{ width: node.diskUsage + '%' }"></div>
        </div>
        <span class="text-xs font-mono" :class="props.isDark ? 'text-white/50' : 'text-gray-500'">{{ node.diskUsage }}%</span>
      </div>
    </td>

    <!-- 负载 -->
    <td class="px-4 py-4 text-center">
      <div class="flex flex-col items-center gap-0.5">
        <span v-for="(loadVal, li) in node.load.split('|')" :key="li" class="text-xs font-mono" :class="props.isDark ? 'text-white/50' : 'text-gray-500'">{{ loadVal.trim() }}</span>
      </div>
    </td>

    <!-- 到期 -->
    <td class="px-4 py-4 text-center">
      <div class="flex flex-col items-center gap-1">
        <span class="text-xs" :class="props.isDark ? 'text-white/50' : 'text-gray-500'">{{ node.expiry }}</span>
        <span v-if="node.expiryDays !== undefined" class="text-xs px-2 py-0.5 rounded-full font-medium backdrop-blur-sm transition-all"
          :class="node.expiryDays > 30
            ? (props.isDark ? 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30' : 'bg-green-100/80 text-green-700 border border-green-500/20')
            : node.expiryDays > 7
              ? (props.isDark ? 'bg-yellow-500/20 text-yellow-400 border border-yellow-500/30' : 'bg-yellow-100/80 text-yellow-700 border border-yellow-500/20')
              : (props.isDark ? 'bg-red-500/20 text-red-400 border border-red-500/30' : 'bg-red-100/80 text-red-700 border border-red-500/20')">
          {{ node.expiryDays }}天
        </span>
      </div>
    </td>

    <!-- 操作 -->
    <td class="px-4 py-4 text-right">
      <div class="flex items-center justify-end gap-1 opacity-40 hover:opacity-100 transition-all duration-200" @mousedown.stop @touchstart.stop>
        <button @click.stop="emit('edit', node)" :class="props.isDark ? 'hover:bg-white/10 text-white/50 hover:text-white' : 'hover:bg-black/5 text-gray-400 hover:text-gray-700'" class="p-1.5 rounded-lg transition-colors backdrop-blur-sm" title="编辑">
          <span class="material-symbols-outlined" style="font-size: 16px;">edit</span>
        </button>
        <button @click.stop="emit('delete', node.id)" :class="props.isDark ? 'hover:bg-red-500/20 text-red-400/50 hover:text-red-400' : 'hover:bg-red-50 text-red-400/50 hover:text-red-600'" class="p-1.5 rounded-lg transition-colors backdrop-blur-sm" title="删除">
          <span class="material-symbols-outlined" style="font-size: 16px;">delete</span>
        </button>
      </div>
    </td>
  </tr>
</template>
