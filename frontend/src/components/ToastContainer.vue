<script setup>
import { ref } from 'vue'
import Toast from './Toast.vue'

const toasts = ref([])
let toastId = 0

function addToast(message, type = 'success', duration = 3000) {
  const id = toastId++
  toasts.value.push({ id, message, type, duration })
}

function removeToast(id) {
  toasts.value = toasts.value.filter(t => t.id !== id)
}

// 暴露方法给外部调用
defineExpose({ addToast })
</script>

<template>
  <Teleport to="body">
    <div class="fixed top-4 right-4 z-[100] flex flex-col gap-3 pointer-events-none">
      <div v-for="toast in toasts" :key="toast.id" class="pointer-events-auto">
        <Toast
          :message="toast.message"
          :type="toast.type"
          :duration="toast.duration"
          :isDark="true"
          @close="removeToast(toast.id)"
        />
      </div>
    </div>
  </Teleport>
</template>
