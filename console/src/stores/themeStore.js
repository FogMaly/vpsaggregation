import { defineStore } from 'pinia'
import { ref, watch } from 'vue'

export const useThemeStore = defineStore('theme', () => {
  const isDark = ref(true)
  const isInitialized = ref(false)
  const storageKey = '__fogvps_console_theme_dark'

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
    } catch {
      // Ignore storage errors
    }
    isInitialized.value = true
    applyTheme(isDark.value)
  }

  const toggleTheme = () => {
    isDark.value = !isDark.value
  }

  watch(isDark, (val) => {
    if (!isInitialized.value) return
    applyTheme(val)
    try {
      localStorage.setItem(storageKey, JSON.stringify(val))
    } catch {
      // Ignore storage errors
    }
  })

  return { isDark, isInitialized, initializeTheme, toggleTheme }
})
