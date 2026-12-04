import { defineStore } from 'pinia'
import { ref, watch } from 'vue'

/**
 * 主题存储 - Pinia Store
 * 全局管理深色/浅色模式（默认与 index.html 的 dark 类保持一致，避免首屏闪烁）
 */
export const useThemeStore = defineStore('theme', () => {
  const isDark = ref(true)
  const isInitialized = ref(false)
  const storageKey = '__vpsagg_theme_v2_isDark'

  const applyTheme = (dark) => {
    if (typeof document === 'undefined') return
    document.documentElement.classList.toggle('dark', Boolean(dark))
  }

  const initializeTheme = () => {
    if (isInitialized.value) return
    try {
      const stored = localStorage.getItem(storageKey)
      if (stored !== null) {
        isDark.value = Boolean(JSON.parse(stored))
      }
    } catch (error) {
      console.error('Error initializing theme:', error)
    }
    isInitialized.value = true
    applyTheme(isDark.value)
  }

  const setTheme = (dark) => {
    isDark.value = Boolean(dark)
  }

  const toggleTheme = () => {
    isDark.value = !isDark.value
  }

  watch(isDark, (newVal) => {
    if (!isInitialized.value) return
    applyTheme(newVal)
    try {
      localStorage.setItem(storageKey, JSON.stringify(newVal))
    } catch (error) {
      console.error('Error saving theme:', error)
    }
  })

  return {
    isDark,
    isInitialized,
    initializeTheme,
    toggleTheme,
    setTheme,
    applyTheme,
  }
})
