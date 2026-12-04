<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import RegionFlag from '@/components/RegionFlag.vue'

const props = defineProps({
  modelValue: { type: String, default: 'all' },
  title: { type: String, required: true },
  options: { type: Array, default: () => [] },
  showFlags: Boolean,
})

const emit = defineEmits(['update:modelValue'])
const open = ref(false)
const triggerRef = ref(null)
const menuRef = ref(null)
const menuStyle = ref({})
const selected = computed(() => props.options.find((option) => option.value === props.modelValue))

function updatePosition() {
  const trigger = triggerRef.value
  if (!trigger) return
  const rect = trigger.getBoundingClientRect()
  const width = Math.max(rect.width, 208)
  const estimatedHeight = Math.min(props.options.length, 8) * 32 + 36
  const spaceBelow = window.innerHeight - rect.bottom
  const openUpward = spaceBelow < estimatedHeight + 12 && rect.top > spaceBelow
  const left = Math.min(window.innerWidth - width - 8, Math.max(8, rect.left))
  menuStyle.value = openUpward
    ? { left: `${left}px`, bottom: `${window.innerHeight - rect.top + 4}px`, minWidth: `${width}px` }
    : { left: `${left}px`, top: `${rect.bottom + 4}px`, minWidth: `${width}px` }
}

async function toggle() {
  open.value = !open.value
  if (open.value) {
    await nextTick()
    updatePosition()
  }
}

function choose(value) {
  emit('update:modelValue', value)
  open.value = false
}

function handleOutside(event) {
  if (!open.value) return
  if (triggerRef.value?.contains(event.target) || menuRef.value?.contains(event.target)) return
  open.value = false
}

function handleKeydown(event) {
  if (open.value && event.key === 'Escape') {
    event.preventDefault()
    open.value = false
    triggerRef.value?.focus()
  }
}

function handleViewportChange() {
  if (open.value) updatePosition()
}

onMounted(() => {
  document.addEventListener('pointerdown', handleOutside)
  document.addEventListener('keydown', handleKeydown)
  window.addEventListener('resize', handleViewportChange)
  window.addEventListener('scroll', handleViewportChange, true)
})

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', handleOutside)
  document.removeEventListener('keydown', handleKeydown)
  window.removeEventListener('resize', handleViewportChange)
  window.removeEventListener('scroll', handleViewportChange, true)
})
</script>

<template>
  <div class="inline-flex tabular-nums">
    <button
      ref="triggerRef"
      type="button"
      class="inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md border border-gray-200 bg-white px-2.5 text-xs font-medium text-gray-700 transition-colors hover:border-gray-300 hover:bg-gray-50 dark:border-white/15 dark:bg-[#0d1211] dark:text-gray-200 dark:hover:border-white/25 dark:hover:bg-white/[0.06]"
      :aria-expanded="open"
      @click="toggle"
    >
      <span class="text-gray-400">{{ title }}</span>
      <span class="text-gray-300 dark:text-gray-600">·</span>
      <RegionFlag v-if="showFlags && modelValue !== 'all'" :region="modelValue" />
      <span v-else class="font-semibold text-gray-800 dark:text-gray-100">{{ selected?.label || '全部' }}</span>
      <svg class="h-3.5 w-3.5 shrink-0 text-gray-400 transition-transform" :class="open ? 'rotate-180' : ''" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
        <path fill-rule="evenodd" d="M5.23 7.21a.75.75 0 011.06.02L10 11.168l3.71-3.938a.75.75 0 111.08 1.04l-4.25 4.5a.75.75 0 01-1.08 0l-4.25-4.5a.75.75 0 01.02-1.06z" clip-rule="evenodd" />
      </svg>
    </button>

    <Teleport to="body">
      <div
        v-if="open"
        ref="menuRef"
        class="fixed z-[130] max-h-64 overflow-y-auto rounded-lg border border-gray-200 bg-white p-1.5 text-xs tabular-nums shadow-xl dark:border-white/15 dark:bg-[#151d1b] dark:shadow-[0_14px_36px_rgba(0,0,0,0.55)]"
        :style="menuStyle"
      >
        <p class="px-2 py-1 text-[11px] font-semibold text-gray-400">{{ title }}</p>
        <button
          v-for="option in options"
          :key="option.value"
          type="button"
          class="flex h-8 w-full items-center gap-2 rounded-md px-2 text-left transition-colors"
          :class="option.value === modelValue
            ? 'bg-blue-50 font-semibold text-blue-700 dark:bg-[#203a34] dark:text-[#8ce7ce]'
            : 'text-gray-700 hover:bg-gray-100 dark:text-gray-200 dark:hover:bg-white/[0.07]'"
          @click="choose(option.value)"
        >
          <RegionFlag v-if="showFlags && option.value !== 'all'" :region="option.value" />
          <span v-else class="min-w-0 flex-1 truncate">{{ option.label }}</span>
          <span v-if="option.count != null" class="ml-auto text-[11px] opacity-70">{{ option.count }}</span>
          <span v-if="option.value === modelValue" class="shrink-0 text-[11px]">✓</span>
        </button>
      </div>
    </Teleport>
  </div>
</template>
