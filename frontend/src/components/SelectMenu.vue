<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

const props = defineProps({
  modelValue: { type: [String, Number], default: '' },
  options: { type: Array, default: () => [] }, // [{ value, label }]
  placeholder: { type: String, default: '请选择' },
  ariaLabel: { type: String, default: '' },
  widthClass: { type: String, default: 'w-32' },
  sizeClass: { type: String, default: 'h-8 text-xs' },
  preferUpward: { type: Boolean, default: false },
  disabled: { type: Boolean, default: false },
})

const emit = defineEmits(['update:modelValue', 'change'])

const open = ref(false)
const triggerRef = ref(null)
const menuRef = ref(null)
const menuStyle = ref({})

const selectedLabel = computed(() => {
  const found = props.options.find((opt) => opt.value === props.modelValue)
  return found ? found.label : props.placeholder
})

function updatePosition() {
  const trigger = triggerRef.value
  if (!trigger) return
  const rect = trigger.getBoundingClientRect()
  const estimatedHeight = Math.min(props.options.length, 8) * 30 + 10
  const spaceBelow = window.innerHeight - rect.bottom
  const spaceAbove = rect.top
  const openUpward = props.preferUpward
    ? spaceAbove >= estimatedHeight + 10 || spaceAbove > spaceBelow
    : spaceBelow < estimatedHeight + 10 && spaceAbove > spaceBelow

  const width = rect.width
  const left = Math.min(window.innerWidth - width - 8, Math.max(8, rect.left))

  menuStyle.value = openUpward
    ? { left: `${left}px`, bottom: `${window.innerHeight - rect.top + 4}px`, width: `${width}px` }
    : { left: `${left}px`, top: `${rect.bottom + 4}px`, width: `${width}px` }
}

async function toggle() {
  if (props.disabled) return
  open.value = !open.value
  if (open.value) {
    await nextTick()
    updatePosition()
  }
}

function close() {
  open.value = false
}

function choose(value) {
  close()
  if (value !== props.modelValue) {
    emit('update:modelValue', value)
    emit('change', value)
  }
}

function onPointerDown(event) {
  if (!open.value) return
  if (triggerRef.value?.contains(event.target) || menuRef.value?.contains(event.target)) return
  close()
}

function onKeydown(event) {
  if (open.value && event.key === 'Escape') {
    event.preventDefault()
    close()
    triggerRef.value?.focus()
  }
}

function onViewportChange() {
  if (open.value) updatePosition()
}

onMounted(() => {
  document.addEventListener('pointerdown', onPointerDown)
  document.addEventListener('keydown', onKeydown)
  window.addEventListener('resize', onViewportChange)
  window.addEventListener('scroll', onViewportChange, true)
})

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onPointerDown)
  document.removeEventListener('keydown', onKeydown)
  window.removeEventListener('resize', onViewportChange)
  window.removeEventListener('scroll', onViewportChange, true)
})
</script>

<template>
  <div class="inline-flex">
    <button
      ref="triggerRef"
      type="button"
      :disabled="disabled"
      class="inline-flex items-center justify-between gap-1.5 rounded-md border border-gray-200 bg-white px-2.5 font-medium text-gray-700 transition-colors hover:border-gray-300 hover:bg-gray-50 focus-visible:border-blue-500 disabled:cursor-not-allowed disabled:opacity-55 dark:border-white/15 dark:bg-[#0d1211] dark:text-gray-200 dark:hover:border-white/25 dark:hover:bg-white/[0.06]"
      :class="[widthClass, sizeClass]"
      aria-haspopup="listbox"
      :aria-expanded="open"
      :aria-label="ariaLabel || placeholder"
      @click="toggle"
    >
      <span class="min-w-0 truncate tabular-nums">{{ selectedLabel }}</span>
      <svg class="h-3.5 w-3.5 shrink-0 text-gray-400 transition-transform" :class="open ? 'rotate-180' : ''" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
        <path fill-rule="evenodd" d="M5.23 7.21a.75.75 0 011.06.02L10 11.168l3.71-3.938a.75.75 0 111.08 1.04l-4.25 4.5a.75.75 0 01-1.08 0l-4.25-4.5a.75.75 0 01.02-1.06z" clip-rule="evenodd" />
      </svg>
    </button>

    <Teleport to="body">
      <ul
        v-if="open"
        ref="menuRef"
        role="listbox"
        :aria-label="ariaLabel || placeholder"
        class="fixed z-[130] max-h-60 overflow-y-auto rounded-lg border border-gray-200 bg-white p-1 text-xs shadow-xl dark:border-white/15 dark:bg-[#151d1b] dark:shadow-[0_14px_36px_rgba(0,0,0,0.55)]"
        :style="menuStyle"
      >
        <li v-for="option in options" :key="String(option.value)" role="option" :aria-selected="option.value === modelValue">
          <button
            type="button"
            class="flex h-7 w-full items-center justify-between gap-2 rounded-md px-1.5 text-left transition-colors"
            :class="option.value === modelValue
              ? 'bg-blue-50 font-semibold text-blue-700 dark:bg-[#203a34] dark:text-[#8ce7ce]'
              : 'text-gray-700 hover:bg-gray-100 dark:text-gray-200 dark:hover:bg-white/[0.07]'"
            @click="choose(option.value)"
          >
            <span class="min-w-0 truncate tabular-nums">{{ option.label }}</span>
            <span v-if="option.value === modelValue" class="shrink-0 text-[11px]">✓</span>
          </button>
        </li>
      </ul>
    </Teleport>
  </div>
</template>
