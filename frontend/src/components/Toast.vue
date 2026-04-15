<script setup>
import { ref, computed, onMounted } from 'vue'

const props = defineProps({
  message: String,
  type: {
    type: String,
    default: 'success', // success | error | warning | info
  },
  duration: {
    type: Number,
    default: 3000,
  },
  isDark: Boolean,
})

const emit = defineEmits(['close'])

const visible = ref(false)

const iconMap = {
  success: 'check_circle',
  error: 'error',
  warning: 'warning',
  info: 'info',
}

const colorMap = computed(() => ({
  success: props.isDark
    ? 'bg-emerald-500/20 text-emerald-400 border-emerald-500/30'
    : 'bg-green-50 text-green-700 border-green-200',
  error: props.isDark
    ? 'bg-red-500/20 text-red-400 border-red-500/30'
    : 'bg-red-50 text-red-700 border-red-200',
  warning: props.isDark
    ? 'bg-amber-500/20 text-amber-400 border-amber-500/30'
    : 'bg-amber-50 text-amber-700 border-amber-200',
  info: props.isDark
    ? 'bg-blue-500/20 text-blue-400 border-blue-500/30'
    : 'bg-blue-50 text-blue-700 border-blue-200',
}))

onMounted(() => {
  visible.value = true
  if (props.duration > 0) {
    setTimeout(() => {
      visible.value = false
      setTimeout(() => emit('close'), 300)
    }, props.duration)
  }
})

function close() {
  visible.value = false
  setTimeout(() => emit('close'), 300)
}
</script>

<template>
  <div
    :class="[
      'toast-item',
      visible ? 'toast-enter' : 'toast-leave',
      isDark ? 'glass-card-dark' : 'glass-card-light',
      colorMap[type]
    ]"
    class="flex items-center gap-3 px-4 py-3 rounded-xl border backdrop-blur-md shadow-lg min-w-[320px] max-w-md"
  >
    <div class="flex-shrink-0">
      <span class="material-symbols-outlined text-xl">{{ iconMap[type] }}</span>
    </div>
    <p class="flex-1 text-sm font-medium">{{ message }}</p>
    <button @click="close" class="flex-shrink-0 opacity-60 hover:opacity-100 transition-opacity">
      <span class="material-symbols-outlined text-lg">close</span>
    </button>
  </div>
</template>

<style scoped>
.glass-card-dark {
  background: rgba(23, 23, 23, 0.8) !important;
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
}

.glass-card-light {
  background: rgba(255, 255, 255, 0.8) !important;
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
}

.toast-item {
  transition: all 0.3s cubic-bezier(0.16, 1, 0.3, 1);
}

.toast-enter {
  animation: slideInRight 0.3s cubic-bezier(0.16, 1, 0.3, 1);
}

.toast-leave {
  animation: slideOutRight 0.3s cubic-bezier(0.16, 1, 0.3, 1);
  opacity: 0;
  transform: translateX(100%);
}

@keyframes slideInRight {
  from {
    opacity: 0;
    transform: translateX(100%);
  }
  to {
    opacity: 1;
    transform: translateX(0);
  }
}

@keyframes slideOutRight {
  from {
    opacity: 1;
    transform: translateX(0);
  }
  to {
    opacity: 0;
    transform: translateX(100%);
  }
}
</style>
