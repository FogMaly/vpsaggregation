<script setup>
defineProps({
  isDark: Boolean,
  editing: Object,
  formData: Object,
})

defineEmits(['close', 'save'])
</script>

<template>
  <Teleport to="body">
    <!-- 背景遮罩 - 增强模糊 -->
    <div class="fixed inset-0 z-50 flex items-center justify-center p-4 animate-fade-in">
      <div class="absolute inset-0 bg-black/70 backdrop-blur-md" @click="$emit('close')"></div>

      <!-- 磨砂玻璃卡片 -->
      <div
        :class="isDark ? 'glass-card-dark' : 'glass-card-light'"
        class="relative w-full max-w-md rounded-[10px] shadow-2xl border animate-scale-in"
        style="animation-delay: 0.1s"
      >
        <!-- 头部 -->
        <div class="flex items-center justify-between px-6 py-5 border-b border-white/10">
          <div class="flex items-center gap-3">
            <div :class="isDark ? 'bg-white/10' : 'bg-black/5'" class="w-10 h-10 rounded-lg flex items-center justify-center">
              <span class="material-symbols-outlined text-xl" :class="isDark ? 'text-white' : 'text-gray-900'">
                {{ editing ? 'edit' : 'add_circle' }}
              </span>
            </div>
            <h2 :class="isDark ? 'text-white' : 'text-gray-900'" class="text-lg font-bold">
              {{ editing ? '编辑节点' : '添加新节点' }}
            </h2>
          </div>
          <button
            @click="$emit('close')"
            :class="isDark ? 'text-white/60 hover:text-white hover:bg-white/10' : 'text-gray-400 hover:text-gray-900 hover:bg-black/5'"
            class="p-2 rounded-lg transition-all duration-200"
          >
            <span class="material-symbols-outlined">close</span>
          </button>
        </div>

        <!-- 内容 -->
        <div class="p-6 space-y-5">
          <!-- 节点名称 -->
          <div class="space-y-2">
            <label :class="isDark ? 'text-white/80' : 'text-gray-700'" class="block text-sm font-semibold">
              节点名称
            </label>
            <input
              v-model="formData.name"
              :class="isDark
                ? 'glass-input-dark text-white placeholder-white/40'
                : 'glass-input-light text-gray-900 placeholder-gray-400'"
              class="w-full px-4 py-3 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-blue-500/50 transition-all"
              placeholder="例如: 香港 HK-01"
            />
          </div>

          <!-- IP 地址 -->
          <div class="space-y-2">
            <label :class="isDark ? 'text-white/80' : 'text-gray-700'" class="block text-sm font-semibold">
              IP 地址
            </label>
            <input
              v-model="formData.ip"
              :class="isDark
                ? 'glass-input-dark text-white placeholder-white/40'
                : 'glass-input-light text-gray-900 placeholder-gray-400'"
              class="w-full px-4 py-3 rounded-lg text-sm font-mono focus:outline-none focus:ring-2 focus:ring-blue-500/50 transition-all"
              placeholder="例如: 192.168.1.100"
            />
          </div>

          <!-- 地区代码 -->
          <div class="space-y-2">
            <label :class="isDark ? 'text-white/80' : 'text-gray-700'" class="block text-sm font-semibold">
              地区代码
            </label>
            <input
              v-model="formData.region"
              :class="isDark
                ? 'glass-input-dark text-white placeholder-white/40'
                : 'glass-input-light text-gray-900 placeholder-gray-400'"
              class="w-full px-4 py-3 rounded-lg text-sm uppercase focus:outline-none focus:ring-2 focus:ring-blue-500/50 transition-all"
              placeholder="例如: HK, JP, US"
              maxlength="2"
            />
          </div>

          <!-- 备注 -->
          <div class="space-y-2">
            <label :class="isDark ? 'text-white/80' : 'text-gray-700'" class="block text-sm font-semibold">
              备注 <span :class="isDark ? 'text-white/40' : 'text-gray-400'" class="font-normal text-xs">(可选)</span>
            </label>
            <input
              v-model="formData.note"
              :class="isDark
                ? 'glass-input-dark text-white placeholder-white/40'
                : 'glass-input-light text-gray-900 placeholder-gray-400'"
              class="w-full px-4 py-3 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-blue-500/50 transition-all"
              placeholder="例如: 主力节点 / 备用服务器"
            />
          </div>
        </div>

        <!-- 底部按钮 -->
        <div class="flex justify-end gap-3 px-6 py-5 border-t border-white/10">
          <button
            @click="$emit('close')"
            :class="isDark
              ? 'glass-button-secondary-dark text-white/80 hover:text-white'
              : 'glass-button-secondary-light text-gray-700 hover:text-gray-900'"
            class="px-5 py-2.5 rounded-lg text-sm font-medium transition-all duration-200"
          >
            取消
          </button>
          <button
            @click="$emit('save')"
            :class="isDark
              ? 'glass-button-primary-dark text-white'
              : 'glass-button-primary-light text-white'"
            class="px-5 py-2.5 rounded-lg text-sm font-medium transition-all duration-200 shadow-lg"
          >
            <span class="flex items-center gap-2">
              <span class="material-symbols-outlined text-lg">{{ editing ? 'check' : 'add' }}</span>
              {{ editing ? '保存更改' : '添加节点' }}
            </span>
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
/* 磨砂玻璃卡片 - 深色 */
.glass-card-dark {
  background: rgba(23, 23, 23, 0.5);
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  border: 1px solid rgba(255, 255, 255, 0.1);
}

/* 磨砂玻璃卡片 - 浅色 */
.glass-card-light {
  background: rgba(255, 255, 255, 0.5);
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  border: 1px solid rgba(0, 0, 0, 0.1);
}

/* 磨砂玻璃输入框 - 深色 */
.glass-input-dark {
  background: rgba(255, 255, 255, 0.05);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid rgba(255, 255, 255, 0.1);
}

.glass-input-dark:hover {
  background: rgba(255, 255, 255, 0.08);
  border-color: rgba(255, 255, 255, 0.15);
}

.glass-input-dark:focus {
  background: rgba(255, 255, 255, 0.1);
  border-color: rgba(59, 130, 246, 0.5);
}

/* 磨砂玻璃输入框 - 浅色 */
.glass-input-light {
  background: rgba(255, 255, 255, 0.6);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid rgba(0, 0, 0, 0.1);
}

.glass-input-light:hover {
  background: rgba(255, 255, 255, 0.75);
  border-color: rgba(0, 0, 0, 0.15);
}

.glass-input-light:focus {
  background: rgba(255, 255, 255, 0.85);
  border-color: rgba(59, 130, 246, 0.5);
}

/* 主按钮 - 深色 */
.glass-button-primary-dark {
  background: linear-gradient(135deg, rgba(59, 130, 246, 0.9), rgba(37, 99, 235, 0.9));
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid rgba(59, 130, 246, 0.3);
}

.glass-button-primary-dark:hover {
  background: linear-gradient(135deg, rgba(59, 130, 246, 1), rgba(37, 99, 235, 1));
  transform: translateY(-1px);
  box-shadow: 0 10px 25px rgba(59, 130, 246, 0.3);
}

/* 主按钮 - 浅色 */
.glass-button-primary-light {
  background: linear-gradient(135deg, rgba(37, 99, 235, 0.95), rgba(29, 78, 216, 0.95));
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid rgba(37, 99, 235, 0.3);
}

.glass-button-primary-light:hover {
  background: linear-gradient(135deg, rgba(37, 99, 235, 1), rgba(29, 78, 216, 1));
  transform: translateY(-1px);
  box-shadow: 0 10px 25px rgba(37, 99, 235, 0.3);
}

/* 次要按钮 - 深色 */
.glass-button-secondary-dark {
  background: rgba(255, 255, 255, 0.05);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid rgba(255, 255, 255, 0.1);
}

.glass-button-secondary-dark:hover {
  background: rgba(255, 255, 255, 0.1);
  border-color: rgba(255, 255, 255, 0.2);
}

/* 次要按钮 - 浅色 */
.glass-button-secondary-light {
  background: rgba(0, 0, 0, 0.03);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid rgba(0, 0, 0, 0.1);
}

.glass-button-secondary-light:hover {
  background: rgba(0, 0, 0, 0.06);
  border-color: rgba(0, 0, 0, 0.15);
}

/* 动画 */
@keyframes fade-in {
  from {
    opacity: 0;
  }
  to {
    opacity: 1;
  }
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
