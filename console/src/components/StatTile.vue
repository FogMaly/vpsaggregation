<script setup>
defineProps({
  label: { type: String, required: true },
  value: { type: [String, Number], required: true },
  hint: { type: String, default: '' },
  tone: { type: String, default: 'default' },
})
</script>

<template>
  <div class="card flex min-w-0 flex-col justify-between p-4">
    <p class="truncate text-xs font-medium text-slate-500 dark:text-slate-400">{{ label }}</p>
    <p
      class="mt-2 truncate text-2xl font-semibold tracking-tight tabular-nums"
      :class="{
        'text-emerald-600 dark:text-emerald-400': tone === 'ok',
        'text-amber-600 dark:text-amber-400': tone === 'warn',
        'text-slate-900 dark:text-white': tone === 'default',
      }"
    >
      {{ value }}
    </p>
    <p v-if="hint" class="mt-1 truncate text-[11px] text-slate-500 dark:text-slate-400">{{ hint }}</p>
  </div>
</template>
