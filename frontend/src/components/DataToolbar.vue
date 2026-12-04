<script setup>
defineProps({
  modelValue: { type: String, default: '' },
  placeholder: { type: String, default: '筛选…' },
  resultText: { type: String, default: '' },
  viewMode: { type: String, default: 'table' },
  showViewToggle: { type: Boolean, default: true },
  loading: Boolean,
  hasFilters: Boolean,
  selectedCount: { type: Number, default: 0 },
})

const emit = defineEmits(['update:modelValue', 'update:viewMode', 'refresh', 'reset'])
</script>

<template>
  <div class="shrink-0 space-y-2 tabular-nums">
    <div v-if="selectedCount" class="flex min-h-9 flex-wrap items-center gap-2.5 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-1.5 text-xs text-emerald-800 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-300">
      <span class="font-semibold">已选择 {{ selectedCount }} 项</span>
      <slot name="selection" />
    </div>

    <div class="flex flex-wrap items-center gap-2">
      <label class="relative min-w-[14rem] sm:w-60">
        <span class="sr-only">{{ placeholder }}</span>
        <UiIcon name="search" class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-gray-400" />
        <input
          :value="modelValue"
          class="ui-input !min-h-0 h-8 w-full pl-8 pr-7 text-xs"
          :placeholder="placeholder"
          @input="emit('update:modelValue', $event.target.value)"
        />
        <button
          v-if="modelValue"
          type="button"
          class="absolute right-1.5 top-1/2 flex h-5 w-5 -translate-y-1/2 items-center justify-center rounded text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-white/10 dark:hover:text-gray-200"
          aria-label="清空搜索"
          @click="emit('update:modelValue', '')"
        >
          <UiIcon name="close" class="h-3.5 w-3.5" />
        </button>
      </label>

      <slot name="filters" />

      <button v-if="hasFilters" type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" @click="emit('reset')">
        清空筛选
      </button>

      <div class="ml-auto flex shrink-0 items-center gap-1.5">
        <span v-if="resultText" class="hidden whitespace-nowrap pr-1 text-xs text-gray-500 lg:inline dark:text-gray-400">{{ resultText }}</span>
        <button type="button" class="ui-icon-button h-8 w-8" :disabled="loading" title="刷新" aria-label="刷新" @click="emit('refresh')">
          <UiIcon name="refresh" class="h-4 w-4" :class="loading ? 'animate-spin' : ''" />
        </button>
        <div v-if="showViewToggle" class="inline-flex h-8 items-center rounded-md border border-gray-200 bg-gray-50 p-0.5 dark:border-white/15 dark:bg-white/[0.04]" aria-label="视图模式">
          <button type="button" class="flex h-7 w-7 items-center justify-center rounded text-gray-500 transition-colors" :class="viewMode === 'table' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white' : 'hover:text-gray-800 dark:hover:text-gray-200'" title="表格视图" aria-label="表格视图" @click="emit('update:viewMode', 'table')"><UiIcon name="list" class="h-4 w-4" /></button>
          <button type="button" class="flex h-7 w-7 items-center justify-center rounded text-gray-500 transition-colors" :class="viewMode === 'card' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#26322f] dark:text-white' : 'hover:text-gray-800 dark:hover:text-gray-200'" title="卡片视图" aria-label="卡片视图" @click="emit('update:viewMode', 'card')"><UiIcon name="grid" class="h-4 w-4" /></button>
        </div>
        <slot name="actions" />
      </div>
    </div>
  </div>
</template>
