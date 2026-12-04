<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { NODE_RESOURCE_OPTIONS } from '@/lib/nodeCapabilityPresets'

const props = defineProps({
  mode: { type: String, default: 'create' },
  formData: { type: Object, required: true },
  saving: Boolean,
  error: { type: String, default: '' },
})

const emit = defineEmits(['close', 'save', 'access'])
const isCreate = computed(() => props.mode === 'create')
const activeSection = ref('basic')
const sections = [
  { id: 'basic', label: '基础信息', icon: 'server' },
  { id: 'connection', label: '接入配置', icon: 'key' },
  { id: 'capabilities', label: '资源能力', icon: 'memory' },
  { id: 'routing', label: '调度设置', icon: 'route' },
]

function scrollToSection(id) {
  activeSection.value = id
  document.getElementById(`node-editor-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

function handleKeydown(event) {
  if (!event.defaultPrevented && event.key === 'Escape' && !props.saving) emit('close')
}

onMounted(() => window.addEventListener('keydown', handleKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', handleKeydown))
</script>

<template>
  <Teleport to="body">
    <div class="fixed inset-0 z-[80] bg-gray-950/35 tabular-nums backdrop-blur-[1px]" role="presentation" @click.self="!saving && emit('close')">
      <aside class="ml-auto flex h-full w-full max-w-5xl flex-col border-l border-gray-200 bg-white shadow-[-16px_0_40px_rgba(15,23,42,0.12)] dark:border-white/10 dark:bg-[#111716]" role="dialog" aria-modal="true" aria-labelledby="node-editor-title">
        <header class="flex shrink-0 items-start justify-between gap-4 px-5 pb-3 pt-4 sm:px-6">
          <div class="flex min-w-0 items-start gap-3">
            <span class="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-gray-100 dark:bg-white/[0.06]"><img src="/node-types/vps.svg" alt="" class="h-6 w-6" /></span>
            <div class="min-w-0">
              <div class="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1">
                <h2 id="node-editor-title" class="truncate text-base font-semibold text-gray-950 dark:text-white">{{ isCreate ? '创建节点' : '编辑节点' }}</h2>
                <span class="text-xs text-gray-400">VPS / NAS</span>
              </div>
              <p class="mt-1 max-w-xl text-xs leading-5 text-gray-500 dark:text-gray-400">{{ isCreate ? '建立节点身份并配置初始能力，创建后生成一键安装命令。' : `更新 ${formData.name || formData.nodeId} 的身份、能力和调度配置。` }}</p>
            </div>
          </div>
          <div class="flex shrink-0 items-center gap-1.5">
            <button v-if="!isCreate" type="button" class="ui-icon-button h-8 w-8" title="节点接入" aria-label="节点接入" :disabled="saving" @click="emit('access')"><UiIcon name="terminal" class="h-4 w-4" /></button>
            <button type="button" class="ui-icon-button h-8 w-8" title="关闭" aria-label="关闭" @click="emit('close')"><UiIcon name="close" class="h-4 w-4" /></button>
          </div>
        </header>

        <nav class="flex shrink-0 items-center gap-5 overflow-x-auto border-b border-gray-200 px-5 sm:px-6 lg:hidden dark:border-white/10" aria-label="编辑区段">
          <button v-for="section in sections" :key="section.id" type="button" class="relative flex h-11 shrink-0 items-center gap-1.5 text-sm font-medium transition-colors" :class="activeSection === section.id ? 'text-blue-600 dark:text-blue-300' : 'text-gray-500 hover:text-gray-950 dark:text-gray-400 dark:hover:text-white'" @click="scrollToSection(section.id)">
            <UiIcon :name="section.icon" class="h-4 w-4" />{{ section.label }}
            <span v-if="activeSection === section.id" class="absolute inset-x-0 bottom-0 h-0.5 bg-blue-600 dark:bg-blue-400"></span>
          </button>
        </nav>

        <form id="node-editor-form" class="min-h-0 flex-1 overflow-hidden" @submit.prevent="emit('save')">
          <div class="grid h-full min-h-0 lg:grid-cols-[13rem_minmax(0,1fr)]">
            <nav class="hidden min-h-0 flex-col border-r border-gray-200 bg-gray-50/70 p-3 lg:flex dark:border-white/10 dark:bg-white/[0.025]" aria-label="节点编辑导航">
              <div class="px-2 pb-3 pt-1">
                <p class="text-[11px] font-semibold text-gray-400">节点配置</p>
                <p class="mt-1 truncate text-xs text-gray-500">{{ formData.name || '新节点' }}</p>
              </div>
              <button v-for="section in sections" :key="section.id" type="button" class="mb-1 flex min-h-10 items-center gap-2 rounded-md px-2.5 text-left text-sm font-medium transition-colors" :class="activeSection === section.id ? 'bg-white text-gray-950 shadow-sm ring-1 ring-gray-200 dark:bg-white/[0.08] dark:text-white dark:ring-white/10' : 'text-gray-500 hover:bg-white/70 hover:text-gray-950 dark:text-gray-400 dark:hover:bg-white/[0.05] dark:hover:text-white'" @click="scrollToSection(section.id)">
                <UiIcon :name="section.icon" class="h-4 w-4 shrink-0" />
                <span>{{ section.label }}</span>
                <UiIcon v-if="activeSection === section.id" name="chevron_forward" class="ml-auto h-3.5 w-3.5" />
              </button>
              <div class="mt-auto border-t border-gray-200 px-2 pt-3 text-xs text-gray-400 dark:border-white/10">
                已选择 {{ formData.resourceTypes.length }} 项资源能力
              </div>
            </nav>
            <div class="min-h-0 overflow-y-auto">
              <div class="mx-auto max-w-3xl">
            <section id="node-editor-basic" class="scroll-mt-4 border-b border-gray-200 px-5 py-6 sm:px-8 dark:border-white/10">
              <div class="mb-5"><div class="flex items-center gap-2"><UiIcon name="server" class="h-4 w-4 text-blue-600 dark:text-blue-300" /><h3 class="text-sm font-semibold text-gray-950 dark:text-white">基础信息</h3></div><p class="mt-1 pl-6 text-xs text-gray-500">名称、节点类型和可用状态。</p></div>
              <div class="grid gap-4 sm:grid-cols-2">
                <label class="block"><span class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-300">节点类型</span><div class="flex h-10 items-center gap-2 border-b border-gray-200 px-1 text-sm dark:border-white/10"><img src="/node-types/vps.svg" alt="" class="h-5 w-5" /><span>VPS / NAS 节点</span></div></label>
                <label class="block"><span class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-300">名称 *</span><input v-model="formData.name" class="ui-input w-full" placeholder="例如：香港 HK-01" autofocus /></label>
              </div>
              <div v-if="!isCreate" class="mt-5 flex items-center justify-between gap-5 border-t border-gray-100 pt-4 dark:border-white/[0.07]">
                <span><span class="block text-sm font-medium">启用节点</span><span class="mt-0.5 block text-xs text-gray-500">停用后继续接收心跳，但不会参与任务和流量调度。</span></span>
                <button type="button" role="switch" :aria-checked="formData.enabled" class="relative h-5 w-9 shrink-0 rounded-full transition-colors" :class="formData.enabled ? 'bg-blue-600' : 'bg-gray-300 dark:bg-gray-600'" @click="formData.enabled = !formData.enabled"><span class="absolute top-0.5 h-4 w-4 rounded-full bg-white shadow-sm transition-transform" :class="formData.enabled ? 'translate-x-[18px]' : 'translate-x-0.5'"></span></button>
              </div>
            </section>

            <section id="node-editor-connection" class="scroll-mt-4 border-b border-gray-200 px-5 py-6 sm:px-8 dark:border-white/10">
              <div class="mb-5"><div class="flex items-center gap-2"><UiIcon name="key" class="h-4 w-4 text-violet-600 dark:text-violet-300" /><h3 class="text-sm font-semibold text-gray-950 dark:text-white">接入配置</h3></div><p class="mt-1 pl-6 text-xs text-gray-500">节点身份、连接地址和物理地区。</p></div>
              <template v-if="!isCreate">
                <label class="block"><span class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-300">节点 ID</span><div class="flex h-10 items-center justify-between gap-3 border-b border-gray-200 px-1 dark:border-white/10"><span class="truncate text-sm">{{ formData.nodeId }}</span><span class="shrink-0 text-xs text-gray-400">只读</span></div></label>
                <div class="mt-4 grid gap-4 sm:grid-cols-2">
                  <label class="block"><span class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-300">IP 地址</span><input v-model="formData.ip" class="ui-input w-full" placeholder="由 Agent 自动探测" /></label>
                  <label class="block"><span class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-300">地区代码</span><input v-model="formData.region" class="ui-input w-full uppercase" maxlength="8" placeholder="HK / JP / US" /></label>
                </div>
              </template>
              <p v-else class="border-l-2 border-blue-500 pl-3 text-sm leading-6 text-gray-600 dark:text-gray-300">创建完成后自动生成节点 ID、独立 Token 和一键安装命令。</p>
            </section>

            <section id="node-editor-capabilities" class="scroll-mt-4 border-b border-gray-200 px-5 py-6 sm:px-8 dark:border-white/10">
              <div class="mb-4"><div class="flex items-center gap-2"><UiIcon name="memory" class="h-4 w-4 text-emerald-600 dark:text-emerald-300" /><h3 class="text-sm font-semibold text-gray-950 dark:text-white">资源能力</h3></div><p class="mt-1 pl-6 text-xs text-gray-500">决定节点可以进入的资源池和调度候选集。</p></div>
              <div class="grid border-y border-gray-200 sm:grid-cols-2 dark:border-white/10">
                <label v-for="option in NODE_RESOURCE_OPTIONS" :key="option.value" class="group flex min-h-16 cursor-pointer items-center gap-3 border-b border-gray-100 px-2 py-3 transition-colors sm:odd:border-r dark:border-white/[0.07]" :class="formData.resourceTypes.includes(option.value) ? 'bg-blue-50/60 dark:bg-blue-500/10' : 'hover:bg-gray-50 dark:hover:bg-white/[0.03]'">
                  <input v-model="formData.resourceTypes" type="checkbox" :value="option.value" class="h-4 w-4 accent-blue-600" />
                  <span class="min-w-0"><span class="flex items-center gap-1.5 text-sm font-medium"><UiIcon :name="option.icon" class="h-4 w-4 text-gray-500" />{{ option.label }}</span><span class="mt-0.5 block truncate text-xs text-gray-500">{{ option.description }}</span></span>
                </label>
              </div>
            </section>

            <section id="node-editor-routing" class="scroll-mt-4 px-5 py-6 sm:px-8">
              <div class="mb-5"><div class="flex items-center gap-2"><UiIcon name="route" class="h-4 w-4 text-amber-600 dark:text-amber-300" /><h3 class="text-sm font-semibold text-gray-950 dark:text-white">调度设置</h3></div><p class="mt-1 pl-6 text-xs text-gray-500">控制候选顺序并保留节点内部元数据。</p></div>
              <div class="grid gap-4 sm:grid-cols-[12rem_minmax(0,1fr)]">
                <div class="block">
                  <span class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-300">高级节点</span>
                  <button
                    type="button"
                    role="switch"
                    :aria-checked="Number(formData.priority || 0) > 0"
                    class="premium-badge-btn flex h-10 w-full items-center justify-between rounded-md px-3 text-xs font-semibold transition-all"
                    :class="Number(formData.priority || 0) > 0 ? 'is-premium' : 'is-normal'"
                    @click="formData.priority = Number(formData.priority || 0) > 0 ? 0 : 100"
                  >
                    <span class="inline-flex items-center gap-1.5">
                      <svg class="h-3.5 w-3.5 shrink-0" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
                        <path v-if="Number(formData.priority || 0) > 0" d="M8 0.8L9.85 6.15L15.2 8L9.85 9.85L8 15.2L6.15 9.85L0.8 8L6.15 6.15L8 0.8Z" />
                        <path v-else d="M8 2L9.45 6.55L14 8L9.45 9.45L8 14L6.55 9.45L2 8L6.55 6.55L8 2Z" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round" />
                      </svg>
                      {{ Number(formData.priority || 0) > 0 ? '高级节点' : '普通节点' }}
                    </span>
                    <span class="text-[11px] opacity-80">{{ Number(formData.priority || 0) > 0 ? '点击取消' : '点击开启' }}</span>
                  </button>
                  <span class="mt-1.5 block text-xs text-gray-400">开启后标记为高级节点，常规同步与 relay-v2 默认不使用，仅高优任务显式解锁。</span>
                </div>
                <label class="block"><span class="mb-1.5 block text-xs font-medium text-gray-600 dark:text-gray-300">内部标签</span><textarea v-model="formData.tags" rows="4" class="ui-input w-full resize-y py-2 font-mono text-xs" placeholder="key=value ; key=value"></textarea><span class="mt-1.5 block text-xs text-gray-400">用于迁移来源、流量额度和账期等内部元数据。</span></label>
              </div>
              <p v-if="error" class="mt-5 border-l-2 border-red-500 bg-red-50 px-3 py-2.5 text-sm text-red-700 dark:bg-red-500/10 dark:text-red-300" role="alert">{{ error }}</p>
            </section>
              </div>
            </div>
          </div>
        </form>

        <footer class="flex shrink-0 items-center justify-between gap-3 border-t border-gray-200 bg-white px-5 py-3 sm:px-6 dark:border-white/10 dark:bg-[#111716]">
          <span class="hidden text-xs text-gray-400 sm:block">带 * 的字段为必填项</span>
          <div class="ml-auto flex items-center gap-2">
            <button type="button" class="ui-button !min-h-0 h-9 px-3 text-xs" :disabled="saving" @click="emit('close')">取消</button>
            <button type="submit" form="node-editor-form" class="ui-primary-button !min-h-0 h-9 min-w-24 px-3.5 text-xs" :disabled="saving">
              <UiIcon :name="saving ? 'progress_activity' : 'check'" class="h-4 w-4" :class="saving ? 'animate-spin' : ''" />{{ saving ? '保存中…' : (isCreate ? '创建节点' : '保存更改') }}
            </button>
          </div>
        </footer>
      </aside>
    </div>
  </Teleport>
</template>
