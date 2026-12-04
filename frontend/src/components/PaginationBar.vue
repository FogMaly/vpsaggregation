<script setup>
import { computed } from 'vue'
import SelectMenu from '@/components/SelectMenu.vue'

const props = defineProps({
  total: { type: Number, default: 0 },
  page: { type: Number, default: 1 },
  pageSize: { type: Number, default: 10 },
  pageSizes: { type: Array, default: () => [10, 20, 50] },
  showPageSize: { type: Boolean, default: true },
})

const emit = defineEmits(['update:page', 'update:pageSize'])

const pageCount = computed(() => Math.max(1, Math.ceil(props.total / props.pageSize)))
const start = computed(() => (props.total ? (props.page - 1) * props.pageSize + 1 : 0))
const end = computed(() => Math.min(props.total, props.page * props.pageSize))
const pageSizeOptions = computed(() => props.pageSizes.map((size) => ({ value: size, label: `${size} 条` })))
</script>

<template>
  <footer class="flex h-12 shrink-0 items-center justify-between gap-3 border-t border-gray-200 px-4 text-xs text-gray-500 dark:border-white/10 dark:text-gray-400">
    <span class="truncate tabular-nums">显示 {{ start }}–{{ end }}，共 {{ total }} 项</span>
    <div class="flex shrink-0 items-center gap-2">
      <div v-if="showPageSize" class="flex items-center gap-1.5 whitespace-nowrap">
        <span class="hidden sm:inline">每页</span>
        <SelectMenu
          :model-value="pageSize"
          :options="pageSizeOptions"
          width-class="w-[5.25rem]"
          aria-label="每页显示条数"
          prefer-upward
          @update:model-value="emit('update:pageSize', Number($event))"
        />
      </div>
      <span class="min-w-12 whitespace-nowrap text-center tabular-nums">{{ page }} / {{ pageCount }}</span>
      <button type="button" class="ui-icon-button h-8 w-8" :disabled="page <= 1" title="上一页" aria-label="上一页" @click="emit('update:page', page - 1)"><UiIcon name="chevron_back" class="h-4 w-4" /></button>
      <button type="button" class="ui-icon-button h-8 w-8" :disabled="page >= pageCount" title="下一页" aria-label="下一页" @click="emit('update:page', page + 1)"><UiIcon name="chevron_forward" class="h-4 w-4" /></button>
    </div>
  </footer>
</template>
