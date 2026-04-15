import { defineStore } from 'pinia'
import { ref, watch } from 'vue'

/**
 * 主题存储 - Pinia Store
 * 全局管理深色/浅色模式
 */
export const useThemeStore = defineStore('theme', () => {
  const isDark = ref(true)
  const isInitialized = ref(false)

  const applyTheme = (dark) => {
    if (typeof document === 'undefined') return
    const html = document.documentElement
    if (dark) {
      html.classList.add('dark')
    } else {
      html.classList.remove('dark')
    }
  }

  const initializeTheme = () => {
    if (isInitialized.value) return

    try {
      const stored = localStorage.getItem('__global_theme_isDark')
      if (stored !== null) {
        isDark.value = JSON.parse(stored)
      }
    } catch (error) {
      console.error('Error initializing theme:', error)
    }

    isInitialized.value = true
    applyTheme(isDark.value)
  }

  const setTheme = (dark) => {
    isDark.value = dark
    try {
      localStorage.setItem('__global_theme_isDark', JSON.stringify(dark))
    } catch (error) {
      console.error('Error saving theme:', error)
    }
    applyTheme(dark)
  }

  const toggleTheme = () => {
    setTheme(!isDark.value)
  }

  // 监听 isDark 变化
  watch(isDark, (newVal) => {
    if (isInitialized.value) {
      applyTheme(newVal)
      try {
        localStorage.setItem('__global_theme_isDark', JSON.stringify(newVal))
      } catch (error) {
        console.error('Error saving theme:', error)
      }
    }
  }, { immediate: true })

  return {
    isDark,
    isInitialized,
    initializeTheme,
    toggleTheme,
    setTheme,
    applyTheme
  }
})
