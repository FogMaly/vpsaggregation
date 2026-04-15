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
          <router-link to="/" :class="isDark ? 'text-white/50 hover:text-white' : 'text-gray-500 hover:text-gray-900'" class="text-sm font-medium transition-all duration-300">
            监控中心
          </router-link>
          <router-link to="/nodes" :class="isDark ? 'text-white/50 hover:text-white' : 'text-gray-500 hover:text-gray-900'" class="text-sm font-medium transition-all duration-300">
            节点入口
          </router-link>
          <router-link to="/access" :class="isDark
            ? 'bg-white/10 backdrop-blur-sm text-white border border-white/20'
            : 'bg-black/5 backdrop-blur-sm text-gray-900 border border-black/10'"
            class="text-sm font-bold px-4 py-1.5 rounded-lg transition-all duration-300">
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
        <!-- 标题区 -->
        <div class="pt-8">
          <h1 :class="isDark ? 'text-white' : 'text-gray-900'" class="text-4xl font-bold tracking-tight transition-colors duration-300">设备接入</h1>
          <p :class="isDark ? 'text-white/50' : 'text-gray-500'" class="mt-2 transition-colors duration-300">统一管理网络中的所有设备接入请求</p>
        </div>

        <!-- 接入代码 -->
        <div :class="isDark ? 'glass-card-dark' : 'glass-card-light'" class="glass-card p-6 transition-all duration-300 animate-slide-up">
          <div class="flex items-center gap-3 mb-4">
            <div :class="isDark ? 'bg-white/10' : 'bg-black/5'" class="w-10 h-10 rounded-xl flex items-center justify-center transition-all duration-300">
              <span class="material-symbols-outlined text-xl" :class="isDark ? 'text-white' : 'text-gray-900'">key</span>
            </div>
            <div>
              <h2 :class="isDark ? 'text-white' : 'text-gray-900'" class="font-bold text-base transition-colors duration-300">接入代码</h2>
              <p :class="isDark ? 'text-white/40' : 'text-gray-400'" class="text-xs transition-colors duration-300">复制以下命令，在需要接入的设备上执行</p>
            </div>
          </div>
          <!-- 代码区 -->
          <div :class="isDark ? 'bg-black/30 border-white/10' : 'bg-black/5 border-black/10'" class="rounded-lg p-4 mb-4 border transition-colors duration-300">
            <code :class="isDark ? 'text-emerald-400/90' : 'text-emerald-600'" class="font-mono text-sm break-all select-all">
              {{ accessCode }}
            </code>
          </div>
          <!-- 操作按钮 -->
          <div class="flex items-center gap-3">
            <button @click="copyCode" class="flex items-center gap-2 px-4 py-2.5 rounded-xl text-sm font-medium transition-all duration-200"
              :class="isDark
                ? 'bg-emerald-500/20 hover:bg-emerald-500/30 text-emerald-400 border border-emerald-500/20 backdrop-blur-sm'
                : 'bg-green-50 hover:bg-green-100 text-green-700 border border-green-200'">
              <span class="material-symbols-outlined text-lg">{{ copySuccess ? 'check' : 'content_copy' }}</span>
              {{ copySuccess ? '已复制' : '复制代码' }}
            </button>
            <button @click="regenerateCode" class="flex items-center gap-2 px-4 py-2.5 rounded-xl text-sm font-medium transition-all duration-200"
              :class="isDark
                ? 'glass-btn-dark text-white/80 hover:text-white'
                : 'bg-black/5 hover:bg-black/10 text-gray-700 border border-black/10'">
              <span class="material-symbols-outlined text-lg">refresh</span>
              生成新代码
            </button>
            <button @click="shareLink" class="flex items-center gap-2 px-4 py-2.5 rounded-xl text-sm font-medium transition-all duration-200"
              :class="isDark
                ? 'glass-btn-dark text-white/80 hover:text-white'
                : 'bg-black/5 hover:bg-black/10 text-gray-700 border border-black/10'">
              <span class="material-symbols-outlined text-lg">share</span>
              分享链接
            </button>
          </div>
        </div>

        <!-- 待审批设备 -->
        <div class="transition-all duration-300 animate-slide-up" style="animation-delay: 0.05s">
          <div class="flex items-center justify-between mb-4">
            <div class="flex items-center gap-3">
              <div :class="isDark ? 'bg-amber-500/10' : 'bg-amber-50'" class="w-8 h-8 rounded-lg flex items-center justify-center transition-colors duration-300">
                <span class="material-symbols-outlined text-lg" :class="isDark ? 'text-amber-400' : 'text-amber-600'">pending</span>
              </div>
              <h2 :class="isDark ? 'text-white' : 'text-gray-900'" class="text-xl font-bold tracking-tight transition-colors duration-300">
                待审批
                <span :class="isDark ? 'text-white/40' : 'text-gray-400'" class="text-base font-normal ml-1">{{ pendingDevices.length }}</span>
              </h2>
            </div>
            <div class="flex items-center gap-2" v-if="pendingDevices.length > 0">
              <button @click="approveAll" class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-all duration-200"
                :class="isDark ? 'bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-400 border border-emerald-500/20' : 'bg-green-50 hover:bg-green-100 text-green-700 border border-green-200'">
                <span class="material-symbols-outlined text-base">check_circle</span>
                全部同意
              </button>
              <button @click="rejectAll" class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-all duration-200"
                :class="isDark ? 'bg-red-500/15 hover:bg-red-500/25 text-red-400 border border-red-500/20' : 'bg-red-50 hover:bg-red-100 text-red-700 border border-red-200'">
                <span class="material-symbols-outlined text-base">cancel</span>
                全部拒绝
              </button>
            </div>
          </div>

          <!-- 待审批列表 -->
          <div :class="isDark ? 'glass-card-dark' : 'glass-card-light'" class="glass-card overflow-hidden">
            <div v-if="pendingDevices.length > 0">
              <div
                v-for="(device, idx) in pendingDevices"
                :key="device.id"
                class="px-6 py-5 transition-all duration-200"
                :style="idx > 0 ? (isDark ? 'border-t border-white/5' : 'border-t border-black/5') : ''"
              >
                <div class="flex items-center justify-between">
                  <div class="flex items-center gap-4">
                    <div :class="isDark ? 'bg-amber-500/10 border-amber-500/20' : 'bg-amber-50 border-amber-200'" class="w-12 h-12 rounded-xl flex items-center justify-center border transition-colors duration-300">
                      <span class="material-symbols-outlined text-xl" :class="isDark ? 'text-amber-400' : 'text-amber-600'">{{ device.icon }}</span>
                    </div>
                    <div>
                      <p :class="isDark ? 'text-white' : 'text-gray-900'" class="font-semibold text-sm transition-colors duration-300">{{ device.name }}</p>
                      <div class="flex items-center gap-3 mt-1">
                        <span :class="isDark ? 'text-white/40' : 'text-gray-400'" class="font-mono text-xs transition-colors duration-300">{{ device.ip }}</span>
                        <span :class="isDark ? 'text-white/30' : 'text-gray-300'" class="text-xs">·</span>
                        <span :class="isDark ? 'text-white/40' : 'text-gray-400'" class="text-xs transition-colors duration-300">{{ device.os }}</span>
                        <span :class="isDark ? 'text-white/30' : 'text-gray-300'" class="text-xs">·</span>
                        <span :class="isDark ? 'text-white/40' : 'text-gray-400'" class="text-xs transition-colors duration-300">请求于 {{ device.time }}</span>
                      </div>
                    </div>
                  </div>
                  <div class="flex items-center gap-2">
                    <button @click="approveDevice(device.id)" class="flex items-center gap-1.5 px-4 py-2 rounded-xl text-sm font-medium transition-all duration-200"
                      :class="isDark ? 'bg-emerald-500/20 hover:bg-emerald-500/30 text-emerald-400 border border-emerald-500/30 backdrop-blur-sm' : 'bg-green-50 hover:bg-green-100 text-green-700 border border-green-200'">
                      <span class="material-symbols-outlined text-base">check</span>
                      同意
                    </button>
                    <button @click="rejectDevice(device.id)" class="flex items-center gap-1.5 px-4 py-2 rounded-xl text-sm font-medium transition-all duration-200"
                      :class="isDark ? 'bg-red-500/20 hover:bg-red-500/30 text-red-400 border border-red-500/30 backdrop-blur-sm' : 'bg-red-50 hover:bg-red-100 text-red-700 border border-red-200'">
                      <span class="material-symbols-outlined text-base">close</span>
                      拒绝
                    </button>
                  </div>
                </div>
              </div>
            </div>
            <!-- 空状态 -->
            <div v-else class="py-12 text-center">
              <span class="material-symbols-outlined text-4xl mb-3" :class="isDark ? 'text-white/15' : 'text-gray-300'">verified_user</span>
              <p :class="isDark ? 'text-white/30' : 'text-gray-400'" class="text-sm">暂无待审批设备</p>
            </div>
          </div>
        </div>

        <!-- 已接入设备 -->
        <div class="transition-all duration-300 animate-slide-up" style="animation-delay: 0.1s">
          <div class="flex items-center justify-between mb-4">
            <div class="flex items-center gap-3">
              <div :class="isDark ? 'bg-emerald-500/10' : 'bg-emerald-50'" class="w-8 h-8 rounded-lg flex items-center justify-center transition-colors duration-300">
                <span class="material-symbols-outlined text-lg" :class="isDark ? 'text-emerald-400' : 'text-emerald-600'">devices</span>
              </div>
              <h2 :class="isDark ? 'text-white' : 'text-gray-900'" class="text-xl font-bold tracking-tight transition-colors duration-300">
                已接入设备
                <span :class="isDark ? 'text-white/40' : 'text-gray-400'" class="text-base font-normal ml-1">{{ filteredDevices.length }}</span>
              </h2>
            </div>
            <div class="flex items-center gap-4">
              <!-- 筛选 -->
              <div class="flex items-center gap-1 p-1 rounded-xl" :class="isDark ? 'bg-white/5' : 'bg-black/5'">
                <button v-for="f in filters" :key="f.value" @click="statusFilter = f.value"
                  class="px-3 py-1.5 rounded-lg text-xs font-medium transition-all duration-200"
                  :class="statusFilter === f.value
                    ? (isDark ? 'bg-white/10 text-white shadow-sm' : 'bg-white text-gray-900 shadow-sm')
                    : (isDark ? 'text-white/40 hover:text-white/70' : 'text-gray-400 hover:text-gray-700')">
                  {{ f.label }}
                </button>
              </div>
              <!-- 搜索 -->
              <div class="relative">
                <input
                  v-model="searchQuery"
                  :class="isDark ? 'glass-input-dark text-white placeholder-white/40' : 'glass-input-light text-gray-900 placeholder-gray-400'"
                  class="w-52 pl-10 pr-4 py-2.5 rounded-xl text-sm focus:outline-none transition-all backdrop-blur-md"
                  placeholder="搜索设备..."
                />
                <span class="material-symbols-outlined absolute left-3.5 top-1/2 -translate-y-1/2" :class="isDark ? 'text-white/40' : 'text-gray-400'" style="font-size: 18px;">search</span>
              </div>
            </div>
          </div>

          <!-- 设备列表 -->
          <div :class="isDark ? 'glass-card-dark' : 'glass-card-light'" class="glass-card overflow-hidden">
            <div v-if="filteredDevices.length > 0">
              <div
                v-for="(device, idx) in filteredDevices"
                :key="device.id"
                class="px-6 py-4 flex items-center justify-between transition-all duration-200 group"
                :style="idx > 0 ? (isDark ? 'border-t border-white/5' : 'border-t border-black/5') : ''"
              >
                <div class="flex items-center gap-4">
                  <div :class="device.status === 'online'
                    ? (isDark ? 'bg-emerald-500/10 border-emerald-500/20 text-emerald-400' : 'bg-green-50 border-green-200 text-green-600')
                    : (isDark ? 'bg-white/5 border-white/10 text-white/30' : 'bg-gray-100 border-gray-200 text-gray-400')"
                    class="w-10 h-10 rounded-xl flex items-center justify-center border transition-all duration-300">
                    <span class="material-symbols-outlined text-lg">{{ device.icon }}</span>
                  </div>
                  <div>
                    <div class="flex items-center gap-2">
                      <p :class="isDark ? 'text-white' : 'text-gray-900'" class="font-medium text-sm transition-colors duration-300">{{ device.name }}</p>
                      <span class="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs font-medium backdrop-blur-sm"
                        :class="device.status === 'online'
                          ? (isDark ? 'bg-emerald-500/15 text-emerald-400 border border-emerald-500/20' : 'bg-green-100 text-green-700 border border-green-200')
                          : (isDark ? 'bg-white/5 text-white/40 border border-white/10' : 'bg-gray-100 text-gray-500 border border-gray-200')">
                        <span class="w-1.5 h-1.5 rounded-full" :class="device.status === 'online' ? 'bg-emerald-400 animate-glow-pulse' : 'bg-gray-400'"></span>
                        {{ device.status === 'online' ? '在线' : '离线' }}
                      </span>
                    </div>
                    <div class="flex items-center gap-3 mt-0.5">
                      <span :class="isDark ? 'text-white/40' : 'text-gray-400'" class="font-mono text-xs transition-colors duration-300">{{ device.ip }}</span>
                      <span :class="isDark ? 'text-white/30' : 'text-gray-300'" class="text-xs">·</span>
                      <span :class="isDark ? 'text-white/40' : 'text-gray-400'" class="text-xs transition-colors duration-300">最后活跃 {{ device.lastSeen }}</span>
                    </div>
                  </div>
                </div>
                <button @click="revokeDevice(device.id)" class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-all duration-200 opacity-0 group-hover:opacity-100"
                  :class="isDark ? 'bg-red-500/15 hover:bg-red-500/25 text-red-400 border border-red-500/20' : 'bg-red-50 hover:bg-red-100 text-red-700 border border-red-200'">
                  <span class="material-symbols-outlined text-base">link_off</span>
                  撤销
                </button>
              </div>
            </div>
            <!-- 空状态 -->
            <div v-else class="py-12 text-center">
              <span class="material-symbols-outlined text-4xl mb-3" :class="isDark ? 'text-white/15' : 'text-gray-300'">device_unknown</span>
              <p :class="isDark ? 'text-white/30' : 'text-gray-400'" class="text-sm">没有找到匹配的设备</p>
            </div>
          </div>

          <!-- 底部统计 -->
          <div class="flex items-center gap-6 mt-3 px-2">
            <div class="flex items-center gap-2">
              <span class="w-2 h-2 rounded-full bg-emerald-400"></span>
              <span :class="isDark ? 'text-white/50' : 'text-gray-500'" class="text-xs transition-colors duration-300">在线 {{ onlineCount }}</span>
            </div>
            <div class="flex items-center gap-2">
              <span class="w-2 h-2 rounded-full bg-gray-400"></span>
              <span :class="isDark ? 'text-white/50' : 'text-gray-500'" class="text-xs transition-colors duration-300">离线 {{ offlineCount }}</span>
            </div>
            <div class="flex items-center gap-2">
              <span class="w-2 h-2 rounded-full bg-amber-400"></span>
              <span :class="isDark ? 'text-white/50' : 'text-gray-500'" class="text-xs transition-colors duration-300">待审批 {{ pendingDevices.length }}</span>
            </div>
          </div>
        </div>

        <!-- 底部空间 -->
        <div class="h-12"></div>
      </div>
    </main>

    <!-- Toast 通知容器 -->
    <ToastContainer ref="toastContainer" />

    <!-- 确认对话框 -->
    <ConfirmDialog
      v-if="confirmDialog.show"
      :isDark="isDark"
      :title="confirmDialog.title"
      :message="confirmDialog.message"
      :type="confirmDialog.type"
      @confirm="handleConfirm"
      @cancel="handleCancel"
    />
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { useTheme } from '@/composables/useTheme'
import ToastContainer from '@/components/ToastContainer.vue'
import ConfirmDialog from '@/components/ConfirmDialog.vue'

const themeStore = useTheme()
const isDark = computed(() => themeStore.isDark)
const toggleTheme = () => themeStore.toggleTheme()

// Toast 和确认对话框
const toastContainer = ref(null)
const confirmDialog = ref({
  show: false,
  title: '',
  message: '',
  type: 'danger',
  onConfirm: null,
})

function showToast(message, type = 'success') {
  toastContainer.value?.addToast(message, type)
}

function showConfirm(title, message, onConfirm, type = 'danger') {
  confirmDialog.value = { show: true, title, message, type, onConfirm }
}

function handleConfirm() {
  confirmDialog.value.onConfirm?.()
  confirmDialog.value.show = false
}

function handleCancel() {
  confirmDialog.value.show = false
}

// 接入代码
const accessCode = ref('curl -fsSL https://api.example.com/join?token=' + generateToken() + ' | bash')
const copySuccess = ref(false)

function generateToken() {
  return Array.from({ length: 32 }, () => 'abcdefghijklmnopqrstuvwxyz0123456789'[Math.floor(Math.random() * 36)]).join('')
}

async function copyCode() {
  try {
    await navigator.clipboard.writeText(accessCode.value)
    copySuccess.value = true
    showToast('接入代码已复制到剪贴板', 'success')
    setTimeout(() => { copySuccess.value = false }, 2000)
  } catch (e) {
    // fallback
    const ta = document.createElement('textarea')
    ta.value = accessCode.value
    document.body.appendChild(ta)
    ta.select()
    document.execCommand('copy')
    document.body.removeChild(ta)
    copySuccess.value = true
    showToast('接入代码已复制到剪贴板', 'success')
    setTimeout(() => { copySuccess.value = false }, 2000)
  }
}

function regenerateCode() {
  accessCode.value = 'curl -fsSL https://api.example.com/join?token=' + generateToken() + ' | bash'
  showToast('已生成新的接入代码', 'info')
  saveData()
}

function shareLink() {
  const link = accessCode.value.replace('curl -fsSL ', '').replace(' | bash', '')
  navigator.clipboard?.writeText(link)
  showToast('接入链接已复制到剪贴板', 'success')
}

// 待审批设备
const pendingDevices = ref([
  { id: 1, name: 'MacBook Pro M3 Max', ip: '192.168.1.100', os: 'macOS 14.2', time: '2分钟前', icon: 'laptop_mac' },
  { id: 2, name: 'Ubuntu Server 22.04', ip: '10.0.0.50', os: 'Ubuntu 22.04 LTS', time: '5分钟前', icon: 'terminal' },
  { id: 3, name: 'iPhone 15 Pro', ip: '192.168.1.105', os: 'iOS 17.3', time: '12分钟前', icon: 'smartphone' },
])

function approveDevice(id) {
  const device = pendingDevices.value.find(d => d.id === id)
  if (device) {
    connectedDevices.value.unshift({ ...device, status: 'online', lastSeen: '刚刚', id: Date.now() })
    pendingDevices.value = pendingDevices.value.filter(d => d.id !== id)
    showToast(`已同意 ${device.name} 的接入请求`, 'success')
    saveData()
  }
}

function rejectDevice(id) {
  const device = pendingDevices.value.find(d => d.id === id)
  if (!device) return

  showConfirm(
    '拒绝接入请求',
    `确定要拒绝 ${device.name} 的接入请求吗？此操作无法撤销。`,
    () => {
      pendingDevices.value = pendingDevices.value.filter(d => d.id !== id)
      showToast(`已拒绝 ${device.name} 的接入请求`, 'warning')
      saveData()
    },
    'warning'
  )
}

function approveAll() {
  if (pendingDevices.value.length === 0) return

  showConfirm(
    '批量同意接入',
    `确定要同意全部 ${pendingDevices.value.length} 个设备的接入请求吗？`,
    () => {
      const count = pendingDevices.value.length
      pendingDevices.value.forEach(d => {
        connectedDevices.value.unshift({ ...d, status: 'online', lastSeen: '刚刚', id: Date.now() + Math.random() })
      })
      pendingDevices.value = []
      showToast(`已同意 ${count} 个设备的接入请求`, 'success')
      saveData()
    },
    'info'
  )
}

function rejectAll() {
  if (pendingDevices.value.length === 0) return

  showConfirm(
    '批量拒绝接入',
    `确定要拒绝全部 ${pendingDevices.value.length} 个设备的接入请求吗？此操作无法撤销。`,
    () => {
      const count = pendingDevices.value.length
      pendingDevices.value = []
      showToast(`已拒绝 ${count} 个设备的接入请求`, 'warning')
      saveData()
    },
    'warning'
  )
}

// 已接入设备
const connectedDevices = ref([
  { id: 4, name: 'MacBook-Air-M2', ip: '192.168.1.101', status: 'online', lastSeen: '刚刚', icon: 'laptop_mac' },
  { id: 5, name: 'iPhone-15', ip: '192.168.1.102', status: 'online', lastSeen: '3分钟前', icon: 'smartphone' },
  { id: 6, name: 'Ubuntu-VM-01', ip: '10.0.0.10', status: 'online', lastSeen: '刚刚', icon: 'terminal' },
  { id: 7, name: 'Windows-Desktop', ip: '192.168.1.110', status: 'online', lastSeen: '10分钟前', icon: 'desktop_windows' },
  { id: 8, name: 'Raspberry-Pi-4', ip: '10.0.0.20', status: 'online', lastSeen: '5分钟前', icon: 'memory' },
  { id: 9, name: 'iPad-Pro', ip: '192.168.1.115', status: 'offline', lastSeen: '2小时前', icon: 'tablet_mac' },
  { id: 10, name: 'Android-Phone', ip: '192.168.1.120', status: 'online', lastSeen: '1分钟前', icon: 'smartphone' },
  { id: 11, name: 'Synology-NAS', ip: '10.0.0.30', status: 'online', lastSeen: '刚刚', icon: 'storage' },
  { id: 12, name: 'Work-Laptop', ip: '192.168.1.130', status: 'offline', lastSeen: '1天前', icon: 'laptop' },
  { id: 13, name: 'Hackintosh', ip: '192.168.1.140', status: 'offline', lastSeen: '3天前', icon: 'desktop_mac' },
  { id: 14, name: 'Steam-Deck', ip: '192.168.1.150', status: 'online', lastSeen: '30分钟前', icon: 'gamepad' },
])

function revokeDevice(id) {
  const device = connectedDevices.value.find(d => d.id === id)
  if (!device) return

  showConfirm(
    '撤销设备接入',
    `确定要撤销 ${device.name} 的接入权限吗？设备将无法继续访问网络。`,
    () => {
      connectedDevices.value = connectedDevices.value.filter(d => d.id !== id)
      showToast(`已撤销 ${device.name} 的接入权限`, 'warning')
      saveData()
    },
    'danger'
  )
}

// 搜索和筛选
const searchQuery = ref('')
const statusFilter = ref('all')

const filters = [
  { label: '全部', value: 'all' },
  { label: '在线', value: 'online' },
  { label: '离线', value: 'offline' },
]

const filteredDevices = computed(() => {
  let list = connectedDevices.value
  if (statusFilter.value !== 'all') {
    list = list.filter(d => d.status === statusFilter.value)
  }
  if (searchQuery.value) {
    const q = searchQuery.value.toLowerCase()
    list = list.filter(d =>
      d.name.toLowerCase().includes(q) ||
      d.ip.includes(q) ||
      d.os?.toLowerCase().includes(q)
    )
  }
  return list
})

const onlineCount = computed(() => connectedDevices.value.filter(d => d.status === 'online').length)
const offlineCount = computed(() => connectedDevices.value.filter(d => d.status === 'offline').length)

// LocalStorage 持久化
const STORAGE_KEY = '__access_data'

function saveData() {
  try {
    const data = {
      accessCode: accessCode.value,
      pendingDevices: pendingDevices.value,
      connectedDevices: connectedDevices.value,
      timestamp: Date.now(),
    }
    localStorage.setItem(STORAGE_KEY, JSON.stringify(data))
  } catch (e) {
    console.error('保存数据失败:', e)
  }
}

function loadData() {
  try {
    const stored = localStorage.getItem(STORAGE_KEY)
    if (stored) {
      const data = JSON.parse(stored)
      accessCode.value = data.accessCode || accessCode.value
      pendingDevices.value = data.pendingDevices || pendingDevices.value
      connectedDevices.value = data.connectedDevices || connectedDevices.value
    }
  } catch (e) {
    console.error('加载数据失败:', e)
  }
}

onMounted(() => {
  loadData()
})
</script>

<style scoped>
/* 磨砂玻璃基础样式 */
.glass-card-dark {
  background: rgba(23, 23, 23, 0.5);
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  border: 1px solid rgba(255, 255, 255, 0.1);
}

.glass-card-light {
  background: rgba(255, 255, 255, 0.5);
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  border: 1px solid rgba(0, 0, 0, 0.1);
}

.glass-card {
  border-radius: 10px;
}

.glass-input-dark {
  background: rgba(255, 255, 255, 0.05) !important;
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid rgba(255, 255, 255, 0.1) !important;
}

.glass-input-dark:focus {
  background: rgba(255, 255, 255, 0.1) !important;
  border-color: rgba(59, 130, 246, 0.5) !important;
}

.glass-input-light {
  background: rgba(255, 255, 255, 0.6) !important;
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid rgba(0, 0, 0, 0.1) !important;
}

.glass-input-light:focus {
  background: rgba(255, 255, 255, 0.85) !important;
  border-color: rgba(59, 130, 246, 0.5) !important;
}

.glass-btn-dark {
  background: rgba(255, 255, 255, 0.08) !important;
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid rgba(255, 255, 255, 0.12) !important;
}

.glass-btn-dark:hover {
  background: rgba(255, 255, 255, 0.12) !important;
  border-color: rgba(255, 255, 255, 0.2) !important;
}

/* 动画 */
@keyframes slideUp {
  from { opacity: 0; transform: translateY(10px); }
  to { opacity: 1; transform: translateY(0); }
}

.animate-slide-up {
  animation: slideUp 0.3s ease-out;
}

@keyframes glowPulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.6; }
}

.animate-glow-pulse {
  animation: glowPulse 2s ease-in-out infinite;
}
</style>
