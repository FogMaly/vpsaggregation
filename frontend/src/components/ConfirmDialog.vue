<script setup>
const props = defineProps({
  isDark: Boolean,
  title: String,
  message: String,
  confirmText: {
    type: String,
    default: '确认',
  },
  cancelText: {
    type: String,
    default: '取消',
  },
  type: {
    type: String,
    default: 'danger', // danger | warning | info
  },
})

const emit = defineEmits(['confirm', 'cancel'])

const iconMap = {
  danger: 'error',
  warning: 'warning',
  info: 'info',
}

const colorMap = {
  danger: 'text-red-400',
  warning: 'text-amber-400',
  info: 'text-blue-400',
}
</script>

<template>
  <Teleport to="body">
    <div class="fixed inset-0 z-[90] flex items-center justify-center p-4 animate-fade-in">
      <!-- 背景遮罩 -->
      <div class="absolute inset-0 bg-black/70 backdrop-blur-md" @click="$emit('cancel')"></div>

      <!-- 对话框 -->
      <div
        :class="isDark ? 'glass-card-dark' : 'glass-card-light'"
        class="relative w-full max-w-md rounded-xl shadow-2xl border animate-scale-in"
      >
        <!-- 图标 + 标题 -->
        <div class="px-6 pt-6 pb-4">
          <div class="flex items-start gap-4">
            <div :class="[
              'w-12 h-12 rounded-xl flex items-center justify-center flex-shrink-0',
              type === 'danger' ? (isDark ? 'bg-red-500/20 border border-red-500/30' : 'bg-red-50 border border-red-200') :
              type === 'warning' ? (isDark ? 'bg-amber-500/20 border border-amber-500/30' : 'bg-amber-50 border border-amber-200') :
              (isDark ? 'bg-blue-500/20 border border-blue-500/30' : 'bg-blue-50 border border-blue-200')
            ]">
              <span class="material-symbols-outlined text-2xl" :class="colorMap[type]">
                {{ iconMap[type] }}
              </span>
            </div>
            <div class="flex-1 min-w-0">
              <h3 :class="isDark ? 'text-white' : 'text-gray-900'" class="text-lg font-bold mb-2">
                {{ title }}
              </h3>
              <p :class="isDark ? 'text-white/60' : 'text-gray-600'" class="text-sm leading-relaxed">
                {{ message }}
              </p>
            </div>
          </div>
        </div>

        <!-- 按钮 -->
        <div class="flex justify-end gap-3 px-6 pb-6">
          <button
            @click="$emit('cancel')"
            :class="isDark
              ? 'bg-white/5 hover:bg-white/10 text-white/80 hover:text-white border border-white/10'
              : 'bg-black/5 hover:bg-black/10 text-gray-700 hover:text-gray-900 border border-black/10'"
            class="px-5 py-2.5 rounded-xl text-sm font-medium transition-all duration-200 backdrop-blur-sm"
          >
            {{ cancelText }}
          </button>
          <button
            @click="$emit('confirm')"
            :class="type === 'danger'
              ? (isDark ? 'bg-red-500/80 hover:bg-red-500 text-white border border-red-500/30' : 'bg-red-600 hover:bg-red-700 text-white border border-red-700')
              : type === 'warning'
                ? (isDark ? 'bg-amber-500/80 hover:bg-amber-500 text-white border border-amber-500/30' : 'bg-amber-600 hover:bg-amber-700 text-white border border-amber-700')
                : (isDark ? 'bg-blue-500/80 hover:bg-blue-500 text-white border border-blue-500/30' : 'bg-blue-600 hover:bg-blue-700 text-white border border-blue-700')"
            class="px-5 py-2.5 rounded-xl text-sm font-medium transition-all duration-200 shadow-lg backdrop-blur-sm"
          >
            {{ confirmText }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.glass-card-dark {
  background: rgba(23, 23, 23, 0.5);
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  border: 1px solid rgba(255, 255, 255, 0.1);
}

.glass-card-light {
  background: rgba(255, 255, 255, 0.5);
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  border: 1px solid rgba(0, 0, 0, 0.1);
}

@keyframes fade-in {
  from { opacity: 0; }
  to { opacity: 1; }
}

@keyframes scale-in {
  from {
    opacity: 0;
    transform: scale(0.95);
  }
  to {
    opacity: 1;
    transform: scale(1);
  }
}

.animate-fade-in {
  animation: fade-in 0.2s ease-out;
}

.animate-scale-in {
  animation: scale-in 0.3s cubic-bezier(0.16, 1, 0.3, 1);
}
</style>
