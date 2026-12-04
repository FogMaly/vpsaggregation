<script setup>
defineProps({
  isDark: Boolean,
  title: String,
  value: [Number, String],
  unit: String,
  icon: [String, Object, Function],
  subtitle: String,
  progress: Number,
  progressColor: String,
})
</script>

<template>
  <article class="ui-panel flex h-full flex-col justify-between p-3.5 xl:p-4">
    <div class="flex items-start justify-between gap-3">
      <div class="min-w-0 flex-1">
        <p class="truncate whitespace-nowrap text-xs font-semibold text-gray-500 dark:text-gray-400" :title="title">{{ title }}</p>
        <div class="mt-2 flex min-w-0 items-baseline gap-1">
          <span class="truncate whitespace-nowrap text-2xl font-bold leading-8 text-gray-950 dark:text-white" :title="String(value ?? '')">{{ value }}</span>
          <span v-if="unit" class="shrink-0 whitespace-nowrap text-sm font-medium text-gray-500 dark:text-gray-400">{{ unit }}</span>
        </div>
      </div>
      <span class="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-gray-100 text-gray-500 dark:bg-white/[0.06] dark:text-gray-400">
        <UiIcon :name="icon" class="h-5 w-5" />
      </span>
    </div>

    <div v-if="progress !== undefined" class="mt-3 h-1.5 overflow-hidden rounded-full bg-gray-100 dark:bg-white/10">
      <div :class="progressColor" class="h-full rounded-full" :style="{ width: `${Math.max(0, Math.min(progress, 100))}%` }"></div>
    </div>

    <p
      v-if="subtitle"
      class="mt-3 truncate border-t border-gray-100 pt-2.5 text-xs leading-4 text-gray-500 dark:border-white/10 dark:text-gray-400"
      :title="subtitle"
    >
      {{ subtitle }}
    </p>
  </article>
</template>
