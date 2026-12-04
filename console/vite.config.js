import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import path from 'path'

export default defineConfig(({ mode }) => {
  const dir = import.meta.dirname
  const rootEnv = loadEnv(mode, path.resolve(dir, '..'), '')
  const consoleEnv = loadEnv(mode, dir, '')
  const env = { ...rootEnv, ...consoleEnv, ...process.env }
  const viteBase = env.VITE_BASE || '/'
  const apiProxyTarget = env.VITE_API_PROXY_TARGET || `http://127.0.0.1:${env.CP_API_PORT || 34011}`

  return {
    base: viteBase,
    plugins: [vue()],
    resolve: {
      alias: {
        '@': path.resolve(dir, './src'),
      },
    },
    build: {
      emptyOutDir: true,
    },
    server: {
      port: 34010,
      host: '0.0.0.0',
      proxy: {
        '/api': { target: apiProxyTarget, changeOrigin: true },
        '/install-node.sh': { target: apiProxyTarget, changeOrigin: true },
        '/install-agent.py': { target: apiProxyTarget, changeOrigin: true },
        '/install-provider.sh': { target: apiProxyTarget, changeOrigin: true },
        '/health': { target: apiProxyTarget, changeOrigin: true },
        '/ready': { target: apiProxyTarget, changeOrigin: true },
      },
    },
  }
})
