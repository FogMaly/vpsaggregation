import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import path from 'path'

export default defineConfig(({ mode }) => {
  const rootEnv = loadEnv(mode, path.resolve(__dirname, '..'), '')
  const frontendEnv = loadEnv(mode, __dirname, '')
  const env = { ...rootEnv, ...frontendEnv, ...process.env }
  const viteBase = env.VITE_BASE || '/'
  const apiProxyTarget = env.VITE_API_PROXY_TARGET || `http://127.0.0.1:${env.CP_API_PORT || 34011}`
  const devAllowedHosts = env.VITE_ALLOWED_HOSTS
    ? env.VITE_ALLOWED_HOSTS.split(',').map((host) => host.trim()).filter(Boolean)
    : true

  return {
    base: viteBase,
    plugins: [vue()],
    resolve: {
      alias: {
        '@': path.resolve(__dirname, './src')
      }
    },
    build: {
      // Keep hashed chunks from the previous release so already-open tabs can
      // finish lazy imports while they learn that a new entry bundle exists.
      emptyOutDir: false,
    },
    server: {
      port: 34010,
      host: '0.0.0.0',
      allowedHosts: devAllowedHosts,
      proxy: {
        '/api': {
          target: apiProxyTarget,
          changeOrigin: true,
        },
        '/install-node.sh': {
          target: apiProxyTarget,
          changeOrigin: true,
        },
        '/install-agent.py': {
          target: apiProxyTarget,
          changeOrigin: true,
        },
        '/health': {
          target: apiProxyTarget,
          changeOrigin: true,
        },
        '/ready': {
          target: apiProxyTarget,
          changeOrigin: true,
        }
      }
    }
  }
})
