<template>
  <div id="app">
    <router-view />
  </div>
</template>

<script setup>
import { onMounted } from 'vue'
import { useThemeStore } from '@/stores/themeStore'

const themeStore = useThemeStore()

// 应用启动时初始化主题
onMounted(() => {
  themeStore.initializeTheme()
})
</script>

<style>
#app {
  width: 100%;
  min-height: 100vh;
}
</style>
