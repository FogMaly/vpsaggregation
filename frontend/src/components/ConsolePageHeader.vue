<script setup>
defineProps({
  title: { type: String, required: true },
  description: { type: String, default: '' },
  bordered: { type: Boolean, default: true },
})
</script>

<template>
  <header class="shrink-0 px-4 py-3 sm:px-5" :class="bordered ? 'border-b border-gray-200 dark:border-white/10' : ''">
    <div class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
      <div class="flex min-w-0 flex-wrap items-center gap-2">
        <h1 class="shrink-0 whitespace-nowrap text-lg font-bold text-gray-950 dark:text-white">{{ title }}</h1>
        <slot name="badges" />
      </div>
      <div v-if="$slots.actions" class="flex max-w-full shrink-0 flex-wrap items-center justify-end gap-2">
        <slot name="actions" />
      </div>
    </div>
    <p
      v-if="description"
      class="mt-1.5 line-clamp-2 text-xs leading-5 text-gray-500 sm:truncate dark:text-gray-400"
      :title="description"
    >
      {{ description }}
    </p>
  </header>
</template>
