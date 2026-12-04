<script setup>
import { CheckmarkOutline, LockClosedOutline } from '@vicons/ionicons5'

defineProps({
  items: { type: Array, required: true },
})
</script>

<template>
  <ol class="grid grid-cols-4 overflow-hidden rounded-xl border border-gray-200 bg-white shadow-sm dark:border-white/10 dark:bg-[#121918]" aria-label="配置进度">
    <li v-for="(item, index) in items" :key="item.key" class="relative flex min-h-[4.75rem] min-w-0 flex-col items-center justify-center gap-1 border-r border-gray-100 px-1.5 py-2 text-center last:border-r-0 sm:min-h-[4.5rem] sm:flex-row sm:justify-start sm:gap-3 sm:px-3 sm:text-left lg:px-4 dark:border-white/[0.07]">
      <span class="flex h-7 w-7 shrink-0 items-center justify-center rounded-full border text-[11px] font-bold sm:h-8 sm:w-8 sm:text-xs" :class="{
        'border-emerald-600 bg-emerald-600 text-white dark:border-emerald-400 dark:bg-emerald-400 dark:text-[#0d1613]': item.status === 'complete',
        'border-blue-600 bg-blue-600 text-white ring-4 ring-blue-100 dark:border-[#56d5b3] dark:bg-[#56d5b3] dark:text-[#0d1613] dark:ring-[#56d5b3]/10': item.status === 'current',
        'border-amber-300 bg-amber-50 text-amber-700 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-300': item.status === 'blocked',
        'border-gray-200 bg-gray-50 text-gray-400 dark:border-white/10 dark:bg-white/[0.04] dark:text-gray-500': !['complete', 'current', 'blocked'].includes(item.status),
      }">
        <CheckmarkOutline v-if="item.status === 'complete'" class="h-4 w-4" />
        <LockClosedOutline v-else-if="item.status === 'blocked'" class="h-3.5 w-3.5" />
        <span v-else>{{ index + 1 }}</span>
      </span>
      <span class="min-w-0">
        <span class="block truncate text-[11px] font-semibold sm:text-xs lg:text-sm" :class="item.status === 'pending' ? 'text-gray-500 dark:text-gray-400' : 'text-gray-950 dark:text-white'">{{ item.label }}</span>
        <span class="mt-0.5 hidden truncate text-xs text-gray-500 lg:block dark:text-gray-400">{{ item.description }}</span>
      </span>
      <span v-if="item.status === 'current'" class="absolute inset-x-0 bottom-0 h-0.5 bg-blue-600 dark:bg-[#56d5b3]"></span>
    </li>
  </ol>
</template>
