<script setup>
import { onBeforeUnmount, onMounted } from 'vue'

defineProps({
  isDark: Boolean,
  title: String,
  message: String,
  confirmText: { type: String, default: '确认' },
  cancelText: { type: String, default: '取消' },
  type: { type: String, default: 'danger' },
})

const emit = defineEmits(['confirm', 'cancel'])

function handleKeydown(event) {
  if (event.key === 'Escape') emit('cancel')
}

onMounted(() => window.addEventListener('keydown', handleKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', handleKeydown))

const iconMap = {
  danger: 'error',
  warning: 'warning',
  info: 'info',
}

const iconTone = {
  danger: 'bg-red-50 text-red-700 dark:bg-red-500/10 dark:text-red-300',
  warning: 'bg-amber-50 text-amber-700 dark:bg-amber-500/10 dark:text-amber-300',
  info: 'bg-blue-50 text-blue-700 dark:bg-blue-500/10 dark:text-blue-300',
}
</script>

<template>
  <Teleport to="body">
    <div class="fixed inset-0 z-[90] flex items-center justify-center bg-black/60 p-4" role="presentation" @click.self="$emit('cancel')">
      <section class="ui-panel w-full max-w-md p-5" role="alertdialog" aria-modal="true" :aria-labelledby="`confirm-title-${type}`" aria-describedby="confirm-message">
        <div class="flex items-start gap-3">
          <span :class="iconTone[type]" class="flex h-9 w-9 shrink-0 items-center justify-center rounded-md">
            <UiIcon :name="iconMap[type]" class="h-5 w-5" />
          </span>
          <div class="min-w-0">
            <h3 :id="`confirm-title-${type}`" class="text-base font-semibold text-gray-950 dark:text-white">{{ title }}</h3>
            <p id="confirm-message" class="mt-1 text-sm leading-6 text-gray-600 dark:text-gray-400">{{ message }}</p>
          </div>
        </div>
        <div class="mt-5 flex justify-end gap-2">
          <button type="button" class="ui-button" @click="$emit('cancel')">{{ cancelText }}</button>
          <button type="button" :class="type === 'danger' ? 'ui-danger-button' : 'ui-primary-button'" @click="$emit('confirm')">{{ confirmText }}</button>
        </div>
      </section>
    </div>
  </Teleport>
</template>
