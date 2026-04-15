<template>
  <div class="w-full min-h-screen transition-colors duration-300">
    <!-- 顶部导航 - 磨砂玻璃 -->
    <header :class="isDark ? 'glass-card-dark' : 'glass-card-light'" class="fixed top-0 left-0 right-0 h-16 z-50 transition-all duration-300">
      <div class="max-w-7xl mx-auto h-full px-8 flex items-center justify-between">
        <!-- Logo -->
        <div class="flex items-center gap-3">
          <div :class="isDark
            ? 'bg-white/10 backdrop-blur-md text-white border border-white/10'
            : 'bg-black/5 backdrop-blur-md text-gray-900 border border-black/10'"
            class="w-9 h-9 rounded-xl flex items-center justify-center font-bold text-sm transition-all duration-300">
            M
          </div>
          <div>
            <p :class="isDark ? 'text-white' : 'text-gray-900'" class="text-sm font-bold transition-colors duration-300">Midnight</p>
            <p :class="isDark ? 'text-white/40' : 'text-gray-500'" class="text-xs transition-colors duration-300">VPS 监控</p>
          </div>
        </div>
        <!-- 导航 -->
        <div class="flex items-center gap-6">
          <router-link to="/" :class="isDark
            ? 'bg-white/10 backdrop-blur-sm text-white border border-white/20'
            : 'bg-black/5 backdrop-blur-sm text-gray-900 border border-black/10'"
            class="text-sm font-bold px-4 py-1.5 rounded-lg transition-all duration-300">
            监控中心
          </router-link>
          <router-link to="/nodes" :class="isDark ? 'text-white/50 hover:text-white' : 'text-gray-500 hover:text-gray-900'" class="text-sm font-medium transition-all duration-300">
            节点入口
          </router-link>
          <router-link to="/access" :class="isDark ? 'text-white/50 hover:text-white' : 'text-gray-500 hover:text-gray-900'" class="text-sm font-medium transition-all duration-300">
            设备接入
          </router-link>
        </div>
        <!-- 操作 -->
        <div class="flex items-center gap-3">
          <button @click="toggleTheme" :class="isDark
            ? 'hover:bg-white/10 text-white/60 hover:text-white border border-white/10'
            : 'hover:bg-black/5 text-gray-500 hover:text-gray-900 border border-black/10'"
            class="p-2 rounded-lg transition-all duration-300 backdrop-blur-sm">
            <span class="material-symbols-outlined">{{ isDark ? 'light_mode' : 'dark_mode' }}</span>
          </button>
          <button :class="isDark
            ? 'hover:bg-white/10 text-white/60 hover:text-white border border-white/10'
            : 'hover:bg-black/5 text-gray-500 hover:text-gray-900 border border-black/10'"
            class="p-2 rounded-lg transition-all duration-300 backdrop-blur-sm">
            <span class="material-symbols-outlined">settings</span>
          </button>
        </div>
      </div>
    </header>

    <!-- 主内容 -->
    <main class="pt-16 pb-8">
      <div class="max-w-7xl mx-auto px-8 space-y-6">
        <!-- 欢迎区 -->
        <div class="pt-8">
          <h1 :class="isDark ? 'text-white' : 'text-gray-900'" class="text-4xl font-bold tracking-tight transition-colors duration-300">监控中心</h1>
          <p :class="isDark ? 'text-white/50' : 'text-gray-500'" class="mt-2 transition-colors duration-300">全球 {{ totalNodes }} 个 VPS 节点实时监控</p>
        </div>

        <!-- 关键指标 - 磨砂玻璃统计卡 -->
        <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
          <!-- 在线节点 -->
          <div :class="isDark ? 'glass-card-dark' : 'glass-card-light'" class="glass-card p-6 transition-all duration-300 animate-slide-up group">
            <div class="flex items-start justify-between mb-3">
              <div>
                <p :class="isDark ? 'text-white/50' : 'text-gray-500'" class="text-xs font-semibold uppercase tracking-wider transition-colors duration-300">在线节点</p>
                <div class="flex items-baseline gap-1 mt-2">
                  <span :class="isDark ? 'text-white' : 'text-gray-900'" class="text-3xl font-bold tracking-tight transition-colors duration-300">{{ onlineNodes }}</span>
                  <span :class="isDark ? 'text-white/40' : 'text-gray-400'" class="text-lg font-medium">/</span>
                  <span :class="isDark ? 'text-white/40' : 'text-gray-400'" class="text-lg font-medium">{{ totalNodes }}</span>
                </div>
              </div>
              <div :class="isDark
                ? 'bg-emerald-500/10 text-emerald-400 border border-emerald-500/20'
                : 'bg-green-50 text-green-600 border border-green-200'"
                class="w-12 h-12 rounded-xl flex items-center justify-center transition-all duration-300 group-hover:scale-110 backdrop-blur-sm">
                <span class="material-symbols-outlined text-xl">check_circle</span>
              </div>
            </div>
            <div :class="isDark ? 'border-white/10 text-white/40' : 'border-black/10 text-gray-400'" class="mt-4 pt-3 border-t text-xs transition-colors duration-300">
              {{ ((onlineNodes/totalNodes)*100).toFixed(1) }}% 在线率
            </div>
          </div>

          <!-- SLA 达成 -->
          <div :class="isDark ? 'glass-card-dark' : 'glass-card-light'" class="glass-card p-6 transition-all duration-300 animate-slide-up group" style="animation-delay: 0.05s">
            <div class="flex items-start justify-between mb-3">
              <div>
                <p :class="isDark ? 'text-white/50' : 'text-gray-500'" class="text-xs font-semibold uppercase tracking-wider transition-colors duration-300">SLA 达成</p>
                <div class="flex items-baseline gap-1 mt-2">
                  <span :class="isDark ? 'text-white' : 'text-gray-900'" class="text-3xl font-bold tracking-tight transition-colors duration-300">{{ slaPercent }}</span>
                  <span :class="isDark ? 'text-white/50' : 'text-gray-400'" class="text-lg font-medium">%</span>
                </div>
              </div>
              <div :class="isDark
                ? 'bg-blue-500/10 text-blue-400 border border-blue-500/20'
                : 'bg-blue-50 text-blue-600 border border-blue-200'"
                class="w-12 h-12 rounded-xl flex items-center justify-center transition-all duration-300 group-hover:scale-110 backdrop-blur-sm">
                <span class="material-symbols-outlined text-xl">trending_up</span>
              </div>
            </div>
            <div :class="isDark ? 'border-white/10 text-emerald-400' : 'border-black/10 text-green-600'" class="mt-4 pt-3 border-t text-xs font-medium transition-colors duration-300">
              超目标 +{{ (slaPercent - 99.95).toFixed(2) }}%
            </div>
          </div>

          <!-- 系统稳定性 -->
          <div :class="isDark ? 'glass-card-dark' : 'glass-card-light'" class="glass-card p-6 transition-all duration-300 animate-slide-up group" style="animation-delay: 0.1s">
            <div class="flex items-start justify-between mb-3">
              <div>
                <p :class="isDark ? 'text-white/50' : 'text-gray-500'" class="text-xs font-semibold uppercase tracking-wider transition-colors duration-300">系统稳定性</p>
                <div class="flex items-baseline gap-1 mt-2">
                  <span :class="isDark ? 'text-white' : 'text-gray-900'" class="text-3xl font-bold tracking-tight transition-colors duration-300">{{ stabilityPercent }}</span>
                  <span :class="isDark ? 'text-white/50' : 'text-gray-400'" class="text-lg font-medium">%</span>
                </div>
              </div>
              <div :class="isDark
                ? 'bg-amber-500/10 text-amber-400 border border-amber-500/20'
                : 'bg-amber-50 text-amber-600 border border-amber-200'"
                class="w-12 h-12 rounded-xl flex items-center justify-center transition-all duration-300 group-hover:scale-110 backdrop-blur-sm">
                <span class="material-symbols-outlined text-xl">bolt</span>
              </div>
            </div>
            <div class="mt-4 pt-3">
              <div :class="isDark ? 'bg-white/10' : 'bg-black/10'" class="h-1.5 rounded-full overflow-hidden transition-colors duration-300 backdrop-blur-sm">
                <div
                  :class="stabilityPercent >= 99.9 ? (isDark ? 'bg-emerald-400' : 'bg-green-500') : stabilityPercent >= 99.5 ? (isDark ? 'bg-amber-400' : 'bg-amber-500') : (isDark ? 'bg-red-400' : 'bg-red-500')"
                  class="h-full rounded-full transition-all duration-500"
                  :style="{ width: stabilityPercent + '%' }"
                ></div>
              </div>
            </div>
          </div>

          <!-- 全球流量 -->
          <div :class="isDark ? 'glass-card-dark' : 'glass-card-light'" class="glass-card p-6 transition-all duration-300 animate-slide-up group" style="animation-delay: 0.15s">
            <div class="flex items-start justify-between mb-3">
              <div>
                <p :class="isDark ? 'text-white/50' : 'text-gray-500'" class="text-xs font-semibold uppercase tracking-wider transition-colors duration-300">全球流量</p>
                <div class="flex items-baseline gap-1 mt-2">
                  <span :class="isDark ? 'text-white' : 'text-gray-900'" class="text-3xl font-bold tracking-tight transition-colors duration-300">{{ totalTraffic }}</span>
                  <span :class="isDark ? 'text-white/50' : 'text-gray-400'" class="text-lg font-medium">TB</span>
                </div>
              </div>
              <div :class="isDark
                ? 'bg-violet-500/10 text-violet-400 border border-violet-500/20'
                : 'bg-violet-50 text-violet-600 border border-violet-200'"
                class="w-12 h-12 rounded-xl flex items-center justify-center transition-all duration-300 group-hover:scale-110 backdrop-blur-sm">
                <span class="material-symbols-outlined text-xl">router</span>
              </div>
            </div>
            <div :class="isDark ? 'border-white/10 text-white/40' : 'border-black/10 text-gray-400'" class="mt-4 pt-3 border-t text-xs transition-colors duration-300">
              当前 / 秒
            </div>
          </div>
        </div>

        <!-- 区域监控 - 磨砂玻璃 -->
        <div>
          <h2 :class="isDark ? 'text-white' : 'text-gray-900'" class="text-xl font-bold mb-4 tracking-tight transition-colors duration-300">全球区域</h2>
          <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div
              v-for="(market, idx) in markets"
              :key="market.name"
              :class="isDark ? 'glass-card-dark' : 'glass-card-light'"
              class="glass-card p-6 transition-all duration-300 animate-slide-up cursor-default"
              :style="{ animationDelay: (idx * 0.05 + 0.2) + 's' }"
            >
              <!-- 区域标题 -->
              <div class="flex items-end justify-between mb-4">
                <div>
                  <p :class="isDark ? 'text-white/30' : 'text-gray-400'" class="text-xs font-mono uppercase tracking-wider mb-1">{{ market.name }}</p>
                  <h3 :class="isDark ? 'text-white' : 'text-gray-900'" class="font-semibold transition-colors duration-300">{{ market.fullName }}</h3>
                </div>
                <span :class="isDark ? 'text-white' : 'text-gray-900'" class="text-2xl font-bold tracking-tight transition-colors duration-300">{{ market.percent }}%</span>
              </div>
              <!-- 进度条 -->
              <div :class="isDark ? 'bg-white/10' : 'bg-black/10'" class="h-2 rounded-full overflow-hidden mb-4 transition-colors duration-300 backdrop-blur-sm">
                <div
                  :class="market.percent >= 90 ? (isDark ? 'bg-emerald-400' : 'bg-green-500') : market.percent >= 70 ? (isDark ? 'bg-amber-400' : 'bg-amber-500') : (isDark ? 'bg-red-400' : 'bg-red-500')"
                  class="h-full rounded-full transition-all duration-700"
                  :style="{ width: market.percent + '%' }"
                ></div>
              </div>
              <!-- 节点数 -->
              <div class="flex items-center justify-between">
                <span :class="isDark ? 'text-white/50' : 'text-gray-500'" class="text-xs transition-colors duration-300">
                  {{ market.online }}/{{ market.total }} 节点在线
                </span>
                <!-- 在线状态灯 -->
                <span class="flex items-center gap-1.5">
                  <span class="w-2 h-2 rounded-full animate-glow-pulse" :class="market.percent >= 90 ? 'bg-emerald-400' : market.percent >= 70 ? 'bg-amber-400' : 'bg-red-400'"></span>
                  <span :class="isDark ? 'text-white/50' : 'text-gray-500'" class="text-xs">{{ market.percent >= 90 ? '优秀' : market.percent >= 70 ? '良好' : '警告' }}</span>
                </span>
              </div>
            </div>
          </div>
        </div>

        <!-- 排行榜 - 磨砂玻璃 -->
        <div class="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <!-- 节点稳定性 TOP -->
          <div>
            <h2 :class="isDark ? 'text-white' : 'text-gray-900'" class="text-xl font-bold mb-4 tracking-tight transition-colors duration-300">节点稳定性 TOP</h2>
            <div :class="isDark ? 'glass-card-dark' : 'glass-card-light'" class="glass-card overflow-hidden">
              <div
                v-for="(node, idx) in topStabilityNodes.slice(0, 8)"
                :key="node.id"
                :class="isDark ? 'hover:bg-white/5' : 'hover:bg-black/3'"
                class="px-6 py-4 flex items-center justify-between transition-all duration-200 group"
                :style="idx > 0 ? (isDark ? 'border-t border-white/5' : 'border-t border-black/5') : ''"
              >
                <div class="flex items-center gap-4">
                  <!-- 排名 -->
                  <div :class="idx < 3
                    ? (isDark ? 'bg-white/10 text-white' : 'bg-black/5 text-gray-900')
                    : (isDark ? 'bg-white/5 text-white/40' : 'bg-black/3 text-gray-400')"
                    class="w-7 h-7 rounded-lg flex items-center justify-center text-xs font-bold transition-all duration-300 backdrop-blur-sm">
                    {{ idx + 1 }}
                  </div>
                  <!-- 节点名 -->
                  <span :class="isDark ? 'text-white' : 'text-gray-900'" class="font-medium text-sm transition-colors duration-300 group-hover:translate-x-0.5">
                    {{ node.name }}
                  </span>
                </div>
                <!-- 稳定性值 -->
                <div class="flex items-center gap-3">
                  <div :class="isDark ? 'bg-white/5' : 'bg-black/5'" class="w-16 h-1 rounded-full overflow-hidden backdrop-blur-sm">
                    <div
                      :class="node.stability >= 99.9 ? (isDark ? 'bg-emerald-400' : 'bg-green-500') : node.stability >= 99.5 ? (isDark ? 'bg-amber-400' : 'bg-amber-500') : (isDark ? 'bg-red-400' : 'bg-red-500')"
                      class="h-full rounded-full transition-all duration-300"
                      :style="{ width: node.stability + '%' }"
                    ></div>
                  </div>
                  <span :class="isDark ? 'text-white' : 'text-gray-900'" class="font-mono text-sm font-semibold w-16 text-right transition-colors duration-300">
                    {{ node.stability }}%
                  </span>
                </div>
              </div>
            </div>
          </div>

          <!-- 流量承载量 TOP -->
          <div>
            <h2 :class="isDark ? 'text-white' : 'text-gray-900'" class="text-xl font-bold mb-4 tracking-tight transition-colors duration-300">流量承载量 TOP</h2>
            <div :class="isDark ? 'glass-card-dark' : 'glass-card-light'" class="glass-card overflow-hidden">
              <div
                v-for="(node, idx) in topTrafficNodes.slice(0, 8)"
                :key="node.id"
                :class="isDark ? 'hover:bg-white/5' : 'hover:bg-black/3'"
                class="px-6 py-4 flex items-center justify-between transition-all duration-200 group"
                :style="idx > 0 ? (isDark ? 'border-t border-white/5' : 'border-t border-black/5') : ''"
              >
                <div class="flex items-center gap-4">
                  <!-- 排名 -->
                  <div :class="idx < 3
                    ? (isDark ? 'bg-white/10 text-white' : 'bg-black/5 text-gray-900')
                    : (isDark ? 'bg-white/5 text-white/40' : 'bg-black/3 text-gray-400')"
                    class="w-7 h-7 rounded-lg flex items-center justify-center text-xs font-bold transition-all duration-300 backdrop-blur-sm">
                    {{ idx + 1 }}
                  </div>
                  <!-- 节点名 -->
                  <span :class="isDark ? 'text-white' : 'text-gray-900'" class="font-medium text-sm transition-colors duration-300 group-hover:translate-x-0.5">
                    {{ node.name }}
                  </span>
                </div>
                <!-- 流量值 -->
                <div class="flex items-center gap-3">
                  <div :class="isDark ? 'bg-white/5' : 'bg-black/5'" class="w-16 h-1 rounded-full overflow-hidden backdrop-blur-sm">
                    <div
                      :class="isDark ? 'bg-violet-400' : 'bg-violet-500'"
                      class="h-full rounded-full transition-all duration-300"
                      :style="{ width: (node.traffic / 500 * 100) + '%' }"
                    ></div>
                  </div>
                  <span :class="isDark ? 'text-white' : 'text-gray-900'" class="font-mono text-sm font-semibold w-14 text-right transition-colors duration-300">
                    {{ node.traffic }}<span :class="isDark ? 'text-white/40' : 'text-gray-400'">TB</span>
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- 所有节点详细表格 - 磨砂玻璃 -->
        <div>
          <h2 :class="isDark ? 'text-white' : 'text-gray-900'" class="text-xl font-bold mb-4 tracking-tight transition-colors duration-300">所有节点</h2>
          <div :class="isDark ? 'glass-card-dark' : 'glass-card-light'" class="glass-card overflow-hidden">
            <table class="w-full">
              <thead :class="isDark ? 'bg-white/[0.02]' : 'bg-black/[0.02]'">
                <tr :class="isDark ? 'border-white/10' : 'border-black/10'" class="border-b transition-colors duration-300">
                  <th :class="isDark ? 'text-white/50' : 'text-gray-500'" class="px-6 py-4 text-left text-xs font-semibold uppercase tracking-wider transition-colors duration-300">节点</th>
                  <th :class="isDark ? 'text-white/50' : 'text-gray-500'" class="px-6 py-4 text-center text-xs font-semibold uppercase tracking-wider transition-colors duration-300">稳定性</th>
                  <th :class="isDark ? 'text-white/50' : 'text-gray-500'" class="px-6 py-4 text-center text-xs font-semibold uppercase tracking-wider transition-colors duration-300">流量</th>
                  <th :class="isDark ? 'text-white/50' : 'text-gray-500'" class="px-6 py-4 text-center text-xs font-semibold uppercase tracking-wider transition-colors duration-300">延迟</th>
                  <th :class="isDark ? 'text-white/50' : 'text-gray-500'" class="px-6 py-4 text-center text-xs font-semibold uppercase tracking-wider transition-colors duration-300">SLA</th>
                  <th :class="isDark ? 'text-white/50' : 'text-gray-500'" class="px-6 py-4 text-center text-xs font-semibold uppercase tracking-wider transition-colors duration-300">状态</th>
                </tr>
              </thead>
              <tbody :class="isDark ? 'divide-white/5' : 'divide-black/5'" class="divide-y transition-colors duration-300">
                <tr
                  v-for="node in topStabilityNodes"
                  :key="node.id"
                  :class="isDark ? 'hover:bg-white/5' : 'hover:bg-black/3'"
                  class="transition-all duration-200"
                >
                  <td class="px-6 py-4">
                    <span :class="isDark ? 'text-white' : 'text-gray-900'" class="font-medium text-sm transition-colors duration-300">{{ node.name }}</span>
                  </td>
                  <td class="px-6 py-4 text-center">
                    <div class="flex items-center justify-center gap-2">
                      <div :class="isDark ? 'bg-white/10' : 'bg-black/10'" class="w-16 h-1 rounded-full overflow-hidden backdrop-blur-sm">
                        <div
                          :class="node.stability >= 99.9 ? (isDark ? 'bg-emerald-400' : 'bg-green-500') : node.stability >= 99.5 ? (isDark ? 'bg-amber-400' : 'bg-amber-500') : (isDark ? 'bg-red-400' : 'bg-red-500')"
                          class="h-full rounded-full"
                          :style="{ width: node.stability + '%' }"
                        ></div>
                      </div>
                      <span :class="isDark ? 'text-white/80' : 'text-gray-900'" class="font-mono text-xs w-12 text-right">{{ node.stability }}%</span>
                    </div>
                  </td>
                  <td :class="isDark ? 'text-white/50' : 'text-gray-500'" class="px-6 py-4 text-center font-mono text-xs transition-colors duration-300">
                    {{ (Math.random() * 400 + 100).toFixed(0) }}TB
                  </td>
                  <td :class="isDark ? 'text-white/50' : 'text-gray-500'" class="px-6 py-4 text-center font-mono text-xs transition-colors duration-300">
                    {{ (Math.random() * 50 + 10).toFixed(0) }}ms
                  </td>
                  <td class="px-6 py-4 text-center">
                    <span :class="isDark ? 'text-white' : 'text-gray-900'" class="font-mono text-xs transition-colors duration-300">{{ node.sla }}%</span>
                  </td>
                  <td class="px-6 py-4 text-center">
                    <span class="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-medium backdrop-blur-sm transition-all" :class="node.stability >= 99.8
                      ? (isDark ? 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30' : 'bg-green-100/80 text-green-700 border border-green-500/20')
                      : node.stability >= 99.5
                        ? (isDark ? 'bg-amber-500/20 text-amber-400 border border-amber-500/30' : 'bg-yellow-100/80 text-yellow-700 border border-yellow-500/20')
                        : (isDark ? 'bg-red-500/20 text-red-400 border border-red-500/30' : 'bg-red-100/80 text-red-700 border border-red-500/20')">
                      <span class="w-1.5 h-1.5 rounded-full" :class="node.stability >= 99.8 ? (isDark ? 'bg-emerald-400 animate-glow-pulse' : 'bg-green-500') : node.stability >= 99.5 ? (isDark ? 'bg-amber-400' : 'bg-yellow-500') : (isDark ? 'bg-red-400' : 'bg-red-500')"></span>
                      {{ node.stability >= 99.8 ? '正常' : node.stability >= 99.5 ? '警告' : '异常' }}
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- 底部空间 -->
        <div class="h-12"></div>
      </div>
    </main>
  </div>
</template>

<script setup>
import { ref, computed } from 'vue'
import { useTheme } from '@/composables/useTheme'

const themeStore = useTheme()
const isDark = computed(() => themeStore.isDark)
const toggleTheme = () => themeStore.toggleTheme()

const onlineNodes = ref(24)
const totalNodes = ref(28)
const slaPercent = ref(99.98)
const stabilityPercent = ref(99.9)
const totalTraffic = ref(458)

const markets = ref([
  { name: 'APAC', fullName: 'Asia Pacific', percent: 92, online: 8, total: 10 },
  { name: 'EMEA', fullName: 'Europe & Africa', percent: 88, online: 6, total: 8 },
  { name: 'AMER', fullName: 'Americas', percent: 100, online: 10, total: 10 },
])

const topStabilityNodes = ref([
  { id: 1, name: 'node-sg-01', stability: 99.95, sla: 99.98 },
  { id: 2, name: 'node-jp-02', stability: 99.92, sla: 99.95 },
  { id: 3, name: 'node-us-03', stability: 99.88, sla: 99.90 },
  { id: 4, name: 'node-de-01', stability: 99.85, sla: 99.88 },
  { id: 5, name: 'node-uk-02', stability: 99.80, sla: 99.85 },
  { id: 6, name: 'node-fr-03', stability: 99.75, sla: 99.80 },
  { id: 7, name: 'node-ca-01', stability: 99.70, sla: 99.75 },
  { id: 8, name: 'node-au-02', stability: 99.65, sla: 99.70 },
  { id: 9, name: 'node-br-01', stability: 99.50, sla: 99.60 },
  { id: 10, name: 'node-in-03', stability: 99.40, sla: 99.50 },
])

const topTrafficNodes = ref([
  { id: 1, name: 'node-us-01', traffic: 458 },
  { id: 2, name: 'node-sg-02', traffic: 445 },
  { id: 3, name: 'node-jp-01', traffic: 412 },
  { id: 4, name: 'node-de-02', traffic: 398 },
  { id: 5, name: 'node-uk-01', traffic: 385 },
  { id: 6, name: 'node-fr-01', traffic: 362 },
  { id: 7, name: 'node-ca-02', traffic: 340 },
  { id: 8, name: 'node-au-01', traffic: 318 },
  { id: 9, name: 'node-br-02', traffic: 295 },
  { id: 10, name: 'node-in-01', traffic: 272 },
])
</script>
