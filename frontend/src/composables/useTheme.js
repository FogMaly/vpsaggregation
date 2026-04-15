import { useThemeStore } from '@/stores/themeStore'
import { onMounted } from 'vue'

/**
 * 主题 Composable
 * 提供便捷的主题管理接口
 */
export const useTheme = () => {
  const themeStore = useThemeStore()
  // 不在这里初始化，只在 App.vue 中初始化一次
  return themeStore
}
