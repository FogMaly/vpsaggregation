<script setup>
defineProps({
  isDark: Boolean,
  title: String,
  value: [Number, String],
  unit: String,
  icon: String,
  subtitle: String,
  progress: Number,
  progressColor: String,
})
</script>

<template>
  <div :class="isDark ? 'glass-card-dark' : 'glass-card-light'" class="glass-card p-6 transition-all duration-300 animate-slide-up group">
    <div class="flex items-start justify-between mb-3">
      <div class="flex-1">
        <!-- 标题 -->
        <p :class="isDark ? 'text-white/60' : 'text-gray-500'" class="text-sm font-semibold uppercase tracking-wider transition-colors duration-300">
          {{ title }}
        </p>
        <!-- 数值 -->
        <div class="flex items-baseline gap-1 mt-3">
          <span :class="isDark ? 'text-white' : 'text-gray-900'" class="text-3xl font-bold tracking-tight transition-colors duration-300">
            {{ value }}
          </span>
          <span v-if="unit" :class="isDark ? 'text-white/50' : 'text-gray-400'" class="text-lg font-medium transition-colors duration-300">
            {{ unit }}
          </span>
        </div>
      </div>
      <!-- 图标 -->
      <div
        :class="isDark ? 'bg-white/5 text-white/40' : 'bg-black/5 text-gray-400'"
        class="w-12 h-12 rounded-xl flex items-center justify-center transition-all duration-300 group-hover:scale-110 group-hover:shadow-lg"
      >
        <span class="material-symbols-outlined" style="font-size: 24px;">{{ icon }}</span>
      </div>
    </div>

    <!-- 进度条 -->
    <div v-if="progress !== undefined" class="mt-3">
      <div :class="isDark ? 'bg-white/10' : 'bg-black/10'" class="h-1.5 rounded-full overflow-hidden transition-colors duration-300">
        <div
          :class="progressColor"
          class="h-full rounded-full transition-all duration-500"
          :style="{ width: Math.min(progress, 100) + '%' }"
        ></div>
      </div>
    </div>

    <!-- 底部文字 -->
    <div v-if="subtitle" :class="isDark ? 'border-white/10 text-white/40' : 'border-black/10 text-gray-400'" class="mt-4 pt-3 border-t text-xs transition-colors duration-300">
      {{ subtitle }}
    </div>
  </div>
</template>

<style scoped>
.glass-card {
  @apply cursor-default;
}

.glass-card:hover {
  transform: translateY(-2px);
}
</style>
