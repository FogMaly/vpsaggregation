/**
 * 背景管理器 - 控制视频/图片背景
 * 参考 PurCarte 主题的背景系统
 */

class BackgroundManager {
  constructor() {
    this.videoElement = null
    this.imageElement = null
    this.containerElement = null
    this.currentType = 'none' // 'none', 'image', 'video'
  }

  /**
   * 初始化背景管理器
   */
  init() {
    if (typeof document === 'undefined') return

    this.videoElement = document.getElementById('video-background')
    this.imageElement = document.getElementById('image-background')
    this.containerElement = document.getElementById('background-container')

    // 从 localStorage 加载配置
    this.loadConfig()
  }

  /**
   * 设置图片背景
   * @param {string} url - 图片 URL
   */
  setImageBackground(url) {
    if (!this.imageElement) return

    this.currentType = 'image'
    this.imageElement.style.backgroundImage = `url(${url})`
    this.imageElement.style.display = 'block'

    if (this.videoElement) {
      this.videoElement.style.display = 'none'
      this.videoElement.pause()
      this.videoElement.src = ''
    }

    this.saveConfig()
  }

  /**
   * 设置视频背景
   * @param {string} url - 视频 URL
   */
  setVideoBackground(url) {
    if (!this.videoElement) return

    this.currentType = 'video'
    this.videoElement.src = url
    this.videoElement.style.display = 'block'
    this.videoElement.play().catch(err => {
      console.warn('视频自动播放失败:', err)
    })

    if (this.imageElement) {
      this.imageElement.style.display = 'none'
      this.imageElement.style.backgroundImage = ''
    }

    this.saveConfig()
  }

  /**
   * 清除背景
   */
  clearBackground() {
    this.currentType = 'none'

    if (this.videoElement) {
      this.videoElement.style.display = 'none'
      this.videoElement.pause()
      this.videoElement.src = ''
    }

    if (this.imageElement) {
      this.imageElement.style.display = 'none'
      this.imageElement.style.backgroundImage = ''
    }

    this.saveConfig()
  }

  /**
   * 保存配置到 localStorage
   */
  saveConfig() {
    try {
      const config = {
        type: this.currentType,
        imageUrl: this.currentType === 'image' ? this.imageElement?.style.backgroundImage : '',
        videoUrl: this.currentType === 'video' ? this.videoElement?.src : ''
      }
      localStorage.setItem('__background_config', JSON.stringify(config))
    } catch (error) {
      console.error('保存背景配置失败:', error)
    }
  }

  /**
   * 从 localStorage 加载配置
   */
  loadConfig() {
    try {
      const stored = localStorage.getItem('__background_config')
      if (!stored) return

      const config = JSON.parse(stored)

      if (config.type === 'image' && config.imageUrl) {
        const url = config.imageUrl.match(/url\(['"]?(.+?)['"]?\)/)?.[1]
        if (url) this.setImageBackground(url)
      } else if (config.type === 'video' && config.videoUrl) {
        this.setVideoBackground(config.videoUrl)
      }
    } catch (error) {
      console.error('加载背景配置失败:', error)
    }
  }

  /**
   * 获取当前背景类型
   */
  getCurrentType() {
    return this.currentType
  }
}

// 导出单例
export const backgroundManager = new BackgroundManager()

// 在 DOM 加载完成后自动初始化
if (typeof window !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      backgroundManager.init()
    })
  } else {
    backgroundManager.init()
  }
}
