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
          <router-link to="/nodes" :class="isDark
            ? 'bg-white/10 backdrop-blur-sm text-white border border-white/20'
            : 'bg-black/5 backdrop-blur-sm text-gray-900 border border-black/10'"
            class="text-sm font-bold px-4 py-1.5 rounded-lg transition-all duration-300">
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
        <!-- 标题区 -->
        <div class="pt-8">
          <div class="flex items-center justify-between">
            <div>
              <h1 :class="isDark ? 'text-white' : 'text-gray-900'" class="text-4xl font-bold tracking-tight transition-colors duration-300">节点入口</h1>
              <p :class="isDark ? 'text-white/50' : 'text-gray-500'" class="mt-2 transition-colors duration-300">共 {{ filteredNodes.length }} 个节点</p>
            </div>
            <div class="flex items-center gap-3">
              <!-- 搜索 - 磨砂玻璃 -->
              <div class="relative">
                <input
                  v-model="searchQuery"
                  :class="isDark
                    ? 'glass-input-dark text-white placeholder-white/40'
                    : 'glass-input-light text-gray-900 placeholder-gray-400'"
                  class="w-72 pl-10 pr-4 py-2.5 rounded-xl text-sm focus:outline-none transition-all backdrop-blur-md"
                  placeholder="搜索节点..."
                />
                <span class="material-symbols-outlined absolute left-3.5 top-1/2 -translate-y-1/2" :class="isDark ? 'text-white/40' : 'text-gray-400'" style="font-size: 18px;">search</span>
              </div>
              <!-- 添加按钮 - 磨砂玻璃 -->
              <button @click="openAddModal()"
                :class="isDark ? 'glass-btn-primary-dark' : 'glass-btn-primary-light'"
                class="px-5 py-2.5 rounded-xl text-sm font-medium transition-all duration-200 flex items-center gap-2 shadow-lg">
                <span class="material-symbols-outlined text-lg">add</span>
                添加节点
              </button>
            </div>
          </div>
        </div>

        <!-- 统计卡片 -->
        <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
          <StatCard :isDark="isDark" title="总节点" :value="nodes.length" icon="dns" :subtitle="`在线 ${onlineNodes} · 离线 ${nodes.length - onlineNodes}`" />
          <StatCard :isDark="isDark" title="总流量" :value="totalTraffic" unit="TB" icon="data_usage" subtitle="本月使用" />
          <StatCard :isDark="isDark" title="平均负载" :value="avgLoad" icon="speed" :progress="Math.min(avgLoad * 20, 100)" :progressColor="avgLoadColor" />
          <StatCard :isDark="isDark" title="节点状态" :value="onlinePercent" unit="%" icon="check_circle" :subtitle="`${onlineNodes}/${nodes.length} 在线`" />
        </div>

        <!-- 节点表格 - 磨砂玻璃 -->
        <div :class="isDark ? 'glass-card-dark' : 'glass-card-light'" class="glass-card overflow-hidden transition-all duration-300">
          <table class="w-full">
            <thead :class="isDark ? 'bg-white/[0.02]' : 'bg-black/[0.02]'" class="border-b border-white/10">
              <tr>
                <th class="w-10 px-4 py-4"></th>
                <th :class="isDark ? 'text-white/60' : 'text-gray-500'" class="px-4 py-4 text-left text-xs font-semibold uppercase tracking-wider transition-colors duration-300">节点</th>
                <th :class="isDark ? 'text-white/60' : 'text-gray-500'" class="px-4 py-4 text-center text-xs font-semibold uppercase tracking-wider transition-colors duration-300">状态</th>
                <th :class="isDark ? 'text-white/60' : 'text-gray-500'" class="px-4 py-4 text-center text-xs font-semibold uppercase tracking-wider transition-colors duration-300">CPU</th>
                <th :class="isDark ? 'text-white/60' : 'text-gray-500'" class="px-4 py-4 text-center text-xs font-semibold uppercase tracking-wider transition-colors duration-300">内存</th>
                <th :class="isDark ? 'text-white/60' : 'text-gray-500'" class="px-4 py-4 text-center text-xs font-semibold uppercase tracking-wider transition-colors duration-300">磁盘</th>
                <th :class="isDark ? 'text-white/60' : 'text-gray-500'" class="px-4 py-4 text-center text-xs font-semibold uppercase tracking-wider transition-colors duration-300">负载</th>
                <th :class="isDark ? 'text-white/60' : 'text-gray-500'" class="px-4 py-4 text-center text-xs font-semibold uppercase tracking-wider transition-colors duration-300">到期</th>
                <th class="px-4 py-4"></th>
              </tr>
            </thead>
            <tbody :class="isDark ? 'divide-white/5' : 'divide-black/5'" class="divide-y transition-colors duration-300">
              <NodeRow
                v-for="(node, idx) in filteredNodes"
                :key="node.id"
                :node="node"
                :idx="idx"
                :isDark="isDark"
                :draggingIdx="draggingIdx"
                :dragOverIdx="dragOverIdx"
                @drag-start="onDragStart"
                @drag-over="onDragOver"
                @drop="onDrop"
                @drag-end="onDragEnd"
                @edit="editNode"
                @delete="deleteNode"
              />
            </tbody>
          </table>
          <!-- 空状态 -->
          <div v-if="filteredNodes.length === 0" class="py-14 text-center">
            <span class="material-symbols-outlined text-4xl mb-3" :class="isDark ? 'text-white/20' : 'text-gray-300'">inbox</span>
            <p :class="isDark ? 'text-white/30' : 'text-gray-400'" class="text-sm">暂无节点</p>
          </div>
        </div>
        <div class="h-12"></div>
      </div>
    </main>

    <!-- 添加/编辑弹窗 -->
    <NodeModal v-if="showAddModal" :isDark="isDark" :editing="editingNode" :formData="formData" @close="closeModal" @save="saveNode" />
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { useTheme } from '@/composables/useTheme'
import StatCard from '@/components/StatCard.vue'
import NodeRow from '@/components/NodeRow.vue'
import NodeModal from '@/components/NodeModal.vue'

const themeStore = useTheme()
const isDark = computed(() => themeStore.isDark)
const toggleTheme = () => themeStore.toggleTheme()

// 状态
const searchQuery = ref('')
const showAddModal = ref(false)
const editingNode = ref(null)
const draggingIdx = ref(-1)
const dragOverIdx = ref(-1)
const formData = ref({ name: '', ip: '', region: '', note: '' })

// 数据
const nodes = ref([
  { id: 1, name: '群晖', ip: '222.76.188.182', ipv6: '240e:379:220d:5510::714', region: 'CN', version: '1.1.93', note: 'NAS 存储', badges: [], isOnline: true, cpuCores: 4, cpuUsage: 23, memTotal: '8GB', memUsage: 45, diskTotal: '2TB', diskUsage: 62, load: '0.15|0.08|0.05', expiry: '2025-10-01', expiryDays: 210 },
  { id: 2, name: '香港 Happy Lv2', ip: '82.158.88.113', ipv6: '', region: 'HK', version: '1.1.93', note: '20Mbps sadidc.com', badges: [{ text: '¥88.88/年', color: 'iris' }], isOnline: true, cpuCores: 2, cpuUsage: 78, memTotal: '2GB', memUsage: 89, diskTotal: '50GB', diskUsage: 41, load: '1.85|0.95|0.72', expiry: '2025-09-01', expiryDays: 180 },
  { id: 3, name: '日本 AKi 1H1G', ip: '156.231.115.247', ipv6: '', region: 'JP', version: '1.1.93', note: '1000Mbps akile.io', badges: [], isOnline: true, cpuCores: 1, cpuUsage: 15, memTotal: '1GB', memUsage: 33, diskTotal: '20GB', diskUsage: 28, load: '0.05|0.03|0.01', expiry: '2026-02-15', expiryDays: 310 },
  { id: 4, name: '美国 Sad 8H8G', ip: '154.40.43.33', ipv6: '', region: 'US', version: '1.1.93', note: '200Mbps sadcloud', badges: [], isOnline: false, cpuCores: 8, cpuUsage: 0, memTotal: '8GB', memUsage: 0, diskTotal: '200GB', diskUsage: 0, load: '—', expiry: '2025-08-20', expiryDays: 148 },
  { id: 5, name: '韩国 Seoul BGP', ip: '185.214.103.241', ipv6: '', region: 'KR', version: '1.1.93', note: '150Mbps', badges: [], isOnline: true, cpuCores: 4, cpuUsage: 91, memTotal: '4GB', memUsage: 96, diskTotal: '100GB', diskUsage: 85, load: '3.21|2.88|2.50', expiry: '2025-07-05', expiryDays: 102 },
  { id: 6, name: '英国 VeloxMedia', ip: '185.90.62.6', ipv6: '2a06:7e00:...', region: 'GB', version: '1.1.93', note: '5Gbps 伦敦机房', badges: [], isOnline: true, cpuCores: 6, cpuUsage: 42, memTotal: '16GB', memUsage: 58, diskTotal: '500GB', diskUsage: 35, load: '0.45|0.38|0.30', expiry: '2028-03-01', expiryDays: 964 },
])

// 计算属性
const filteredNodes = computed(() => {
  if (!searchQuery.value) return nodes.value
  const q = searchQuery.value.toLowerCase()
  return nodes.value.filter(n => n.name.toLowerCase().includes(q) || n.ip.includes(q) || (n.note && n.note.toLowerCase().includes(q)))
})

const onlineNodes = computed(() => nodes.value.filter(n => n.isOnline).length)
const onlinePercent = computed(() => Math.round((onlineNodes.value / nodes.value.length) * 100))
const totalTraffic = computed(() => nodes.value.reduce((sum, n) => sum + Math.round(Math.random() * 300 + 50), 0))

const avgLoad = computed(() => {
  const onlineLoadNodes = nodes.value.filter(n => n.isOnline && n.load !== '—')
  if (!onlineLoadNodes.length) return 0
  const avg = onlineLoadNodes.reduce((sum, n) => {
    const parts = n.load.split('|')
    return sum + parseFloat(parts[0]?.trim() || '0')
  }, 0) / onlineLoadNodes.length
  return parseFloat(avg.toFixed(2))
})

const avgLoadColor = computed(() => {
  const val = avgLoad.value
  if (isNaN(val) || val === 0) return isDark.value ? 'bg-slate-400' : 'bg-gray-400'
  if (val < 0.5) return isDark.value ? 'bg-emerald-400' : 'bg-green-500'
  if (val < 1.0) return isDark.value ? 'bg-yellow-400' : 'bg-yellow-500'
  return isDark.value ? 'bg-red-400' : 'bg-red-500'
})

// 颜色函数
function getUsageColor(val, type = 'default') {
  const colors = {
    cpu: { low: ['bg-emerald-400', 'bg-green-500'], mid: ['bg-yellow-400', 'bg-yellow-500'], high: ['bg-red-400', 'bg-red-500'], threshold: [50, 80] },
    mem: { low: ['bg-emerald-400', 'bg-green-500'], mid: ['bg-yellow-400', 'bg-yellow-500'], high: ['bg-red-400', 'bg-red-500'], threshold: [50, 80] },
    disk: { low: ['bg-blue-400', 'bg-blue-500'], mid: ['bg-yellow-400', 'bg-yellow-500'], high: ['bg-red-400', 'bg-red-500'], threshold: [60, 80] },
  }
  const c = colors[type] || colors.cpu
  const idx = isDark.value ? 0 : 1
  if (val < c.threshold[0]) return c.low[idx]
  if (val < c.threshold[1]) return c.mid[idx]
  return c.high[idx]
}

// 拖拽
const isDragging = ref(false)
const isDragOver = ref(false)

function onDragStart(idx) { draggingIdx.value = idx; isDragging.value = true }
function onDragOver(idx) { dragOverIdx.value = idx; isDragOver.value = true }
function onDrop(idx) {
  if (draggingIdx.value !== -1 && draggingIdx.value !== idx) {
    const item = nodes.value[draggingIdx.value]
    nodes.value.splice(draggingIdx.value, 1)
    nodes.value.splice(idx > draggingIdx.value ? idx - 1 : idx, 0, item)
    saveNodesOrder()
  }
  onDragEnd()
}
function onDragEnd() { draggingIdx.value = -1; dragOverIdx.value = -1; isDragging.value = false; isDragOver.value = false }

// 持久化
function saveNodesOrder() {
  try { localStorage.setItem('__nodes_order', JSON.stringify(nodes.value.map(n => n.id))) } catch (e) { console.error(e) }
}
function loadNodesOrder() {
  try {
    const stored = localStorage.getItem('__nodes_order')
    if (stored) nodes.value.sort((a, b) => JSON.parse(stored).indexOf(a.id) - JSON.parse(stored).indexOf(b.id))
  } catch (e) { console.error(e) }
}

// 节点操作
function openAddModal() { editingNode.value = null; formData.value = { name: '', ip: '', region: '', note: '' }; showAddModal.value = true }
function editNode(node) {
  editingNode.value = node
  formData.value = { name: node.name, ip: node.ip, region: node.region, note: node.note || '' }
  showAddModal.value = true
}
function deleteNode(id) { if (confirm('确定删除此节点?')) nodes.value = nodes.value.filter(n => n.id !== id) }
function closeModal() { showAddModal.value = false; editingNode.value = null; formData.value = { name: '', ip: '', region: '', note: '' } }
function saveNode() {
  if (!formData.value.name || !formData.value.ip) return
  if (editingNode.value) {
    const i = nodes.value.findIndex(n => n.id === editingNode.value.id)
    if (i > -1) nodes.value[i] = { ...nodes.value[i], ...formData.value }
  } else {
    nodes.value.push({ id: Date.now(), ...formData.value, ipv6: '', version: '1.1.93', badges: [], isOnline: true, cpuCores: 2, cpuUsage: Math.round(Math.random() * 50 + 10), memTotal: '4GB', memUsage: Math.round(Math.random() * 40 + 20), diskTotal: '50GB', diskUsage: Math.round(Math.random() * 50 + 10), load: '0.50|0.30|0.20', expiry: '2026-01-01', expiryDays: 365 })
  }
  closeModal()
}

onMounted(() => { loadNodesOrder() })

// 导出给子组件使用
defineExpose({ getUsageColor, copyText: (text) => navigator.clipboard?.writeText(text) })
</script>

<style scoped>
.stat-card { @apply border rounded-lg p-6 hover:shadow-md transition-all duration-300; }
</style>
