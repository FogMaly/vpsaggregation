<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

defineProps({
  buttonClass: {
    type: String,
    default: 'h-8 w-8 border-transparent bg-transparent',
  },
})

const open = ref(false)
const root = ref(null)
const trigger = ref(null)
const menu = ref(null)
const menuStyle = ref({ visibility: 'hidden' })

function updatePosition() {
  if (!open.value || !trigger.value || !menu.value) return
  const anchor = trigger.value.getBoundingClientRect()
  const floating = menu.value.getBoundingClientRect()
  const gutter = 8
  const gap = 4
  const width = Math.max(floating.width, 144)
  const height = floating.height
  const left = Math.min(
    window.innerWidth - width - gutter,
    Math.max(gutter, anchor.right - width),
  )
  const openAbove = anchor.bottom + gap + height > window.innerHeight - gutter
    && anchor.top - gap - height >= gutter
  const top = openAbove
    ? anchor.top - gap - height
    : Math.min(anchor.bottom + gap, window.innerHeight - height - gutter)
  menuStyle.value = {
    left: `${Math.round(left)}px`,
    top: `${Math.round(Math.max(gutter, top))}px`,
    maxHeight: `${Math.max(96, window.innerHeight - gutter * 2)}px`,
    visibility: 'visible',
  }
}

function toggle() {
  if (open.value) {
    close()
    return
  }
  open.value = true
  menuStyle.value = { visibility: 'hidden' }
  nextTick(updatePosition)
}

function close() {
  open.value = false
  menuStyle.value = { visibility: 'hidden' }
}

function handleOutside(event) {
  if (
    open.value
    && !root.value?.contains(event.target)
    && !menu.value?.contains(event.target)
  ) close()
}

function handleKeydown(event) {
  if (event.key === 'Escape') close()
}

function handleViewportChange() {
  if (open.value) updatePosition()
}

onMounted(() => {
  document.addEventListener('click', handleOutside)
  window.addEventListener('keydown', handleKeydown)
  window.addEventListener('resize', handleViewportChange)
  window.addEventListener('scroll', handleViewportChange, true)
})

onBeforeUnmount(() => {
  document.removeEventListener('click', handleOutside)
  window.removeEventListener('keydown', handleKeydown)
  window.removeEventListener('resize', handleViewportChange)
  window.removeEventListener('scroll', handleViewportChange, true)
})
</script>

<template>
  <div ref="root" class="relative inline-flex" @click.stop>
    <button ref="trigger" type="button" class="ui-icon-button" :class="buttonClass" title="更多操作" aria-label="更多操作" :aria-expanded="open" @click="toggle">
      <UiIcon name="ellipsis" class="h-4 w-4" />
    </button>
    <Teleport to="body">
      <div v-if="open" ref="menu" class="fixed z-[120] min-w-36 overflow-y-auto rounded-md border border-[#d7e2df] bg-white p-1 shadow-lg dark:border-white/10 dark:bg-[#18211f]" :style="menuStyle" role="menu" @click.stop>
        <slot :close="close" />
      </div>
    </Teleport>
  </div>
</template>
