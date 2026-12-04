<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  resetNodeToken,
  updateNodeControlPolicy,
  upgradeNodeAgent,
} from '@/api/nodes'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import NodeReconfigurePanel from '@/components/NodeReconfigurePanel.vue'
import {
  enrollmentKeyInstallCommand,
  existingNodeInstallCommand,
  existingNodeManualCommand,
  nodeInstallUrls,
  nodeMaintenanceCommand,
} from '@/utils/nodeInstall'

const props = defineProps({
  isDark: Boolean,
  node: { type: Object, required: true },
  title: { type: String, default: '节点对接' },
  description: { type: String, default: '节点 Token、控制面地址和一键安装命令。' },
  idLabel: { type: String, default: '节点 UUID' },
})

const router = useRouter()
const emit = defineEmits(['close', 'token-updated', 'node-updated'])
const copyState = ref('')
const localToken = ref(props.node.accessToken || props.node.access_token || '')
const tokenLoading = ref(false)
const tokenError = ref('')
const policyLoading = ref(false)
const policyError = ref('')
const remoteExecEnabled = ref(Boolean(props.node.remoteExecEnabled ?? props.node.remote_exec_enabled))
const autoUpdateEnabled = ref(Boolean(props.node.autoUpdateEnabled ?? props.node.auto_update_enabled))
const upgradeLoading = ref(false)
const upgradeMessage = ref('')
const confirmSpec = ref(null)
const controlPlaneOrigin = new URL(import.meta.env.BASE_URL || '/', window.location.origin).toString()
const { endpoint } = nodeInstallUrls(controlPlaneOrigin)

const nodeId = computed(() => props.node.nodeId || props.node.node_id)
const roleValue = computed(() => {
  const roles = props.node.roleTags || props.node.roles || props.node.role || 'worker'
  return Array.isArray(roles) ? roles.join(',') : String(roles)
})
const regionValue = computed(() => props.node.region && props.node.region !== '--' ? props.node.region : '')
const nodeIp = computed(() => props.node.ip || props.node.ip_address || '')
const nodeToken = computed(() => localToken.value || props.node.accessToken || props.node.access_token || '')
const missingToken = computed(() => !nodeToken.value)
const installOptions = computed(() => ({
  nodeId: nodeId.value,
  nodeName: props.node.name || nodeId.value,
  region: regionValue.value,
  roles: roleValue.value,
}))

const installCommand = computed(() => missingToken.value
  ? ''
  : existingNodeInstallCommand(controlPlaneOrigin, nodeToken.value, installOptions.value))

const enrollmentKeyCommand = computed(() => enrollmentKeyInstallCommand(controlPlaneOrigin, {
  region: regionValue.value,
  roles: roleValue.value,
}))

const manualCommand = computed(() => existingNodeManualCommand(controlPlaneOrigin, nodeToken.value, installOptions.value))

const envSnippet = computed(() => [
  `NODE_ID=${nodeId.value}`,
  `ENDPOINT=${endpoint}`,
  `TOKEN=${nodeToken.value || '<NODE_TOKEN>'}`,
  `NAME=${props.node.name || nodeId.value}`,
  `REGION=${regionValue.value || '--'}`,
  `IP=${nodeIp.value || 'auto'}`,
].join('\n'))

const statusCommand = computed(() => nodeMaintenanceCommand(controlPlaneOrigin, '--status'))
const uninstallCommand = computed(() => nodeMaintenanceCommand(controlPlaneOrigin, '--uninstall'))
const commandItems = computed(() => [
  { key: 'enroll', title: 'Enrollment Key 通用注册（新机免预建）', value: enrollmentKeyCommand.value },
  { key: 'manual', title: '分步安装', value: manualCommand.value },
  { key: 'env', title: '连接参数', value: envSnippet.value },
  { key: 'status', title: '查看 Agent 状态', value: statusCommand.value },
  { key: 'uninstall', title: '卸载 Agent', value: uninstallCommand.value },
])

function regenerateToken() {
  if (!nodeId.value) return
  confirmSpec.value = {
    title: '确认重置节点 Token？',
    message: '重置后将生成新的节点访问凭据，此前复制的旧安装命令会立即失效。',
    confirmText: '确认重置',
    type: 'danger',
    action: async () => {
      tokenLoading.value = true
      tokenError.value = ''
      try {
        localToken.value = await resetNodeToken(nodeId.value)
        emit('token-updated', { nodeId: nodeId.value, accessToken: localToken.value })
      } catch (error) {
        tokenError.value = error?.response?.data?.detail || error?.message || '重置 Token 失败'
      } finally {
        tokenLoading.value = false
      }
    },
  }
}

async function setControlPolicy(field, value) {
  if (!nodeId.value || policyLoading.value) return
  policyLoading.value = true
  policyError.value = ''
  try {
    const payload = { [field]: value }
    const updated = await updateNodeControlPolicy(nodeId.value, payload)
    remoteExecEnabled.value = Boolean(updated.remote_exec_enabled)
    autoUpdateEnabled.value = Boolean(updated.auto_update_enabled)
    emit('node-updated', updated)
  } catch (error) {
    policyError.value = error?.response?.data?.detail || error?.message || '更新节点控制策略失败'
  } finally {
    policyLoading.value = false
  }
}

function scheduleUpgrade() {
  if (!nodeId.value || upgradeLoading.value) return
  confirmSpec.value = {
    title: '确认灰度升级 Agent？',
    message: '节点将自动备份当前服务、升级并自检；若自检失败会自动回滚至旧版本。',
    confirmText: '确认下发升级',
    type: 'warning',
    action: async () => {
      upgradeLoading.value = true
      policyError.value = ''
      upgradeMessage.value = ''
      try {
        await upgradeNodeAgent(nodeId.value)
        upgradeMessage.value = '升级任务已排队；Agent 将在领取任务后备份、升级并自检。'
      } catch (error) {
        policyError.value = error?.response?.data?.detail || error?.message || 'Agent 升级任务下发失败'
      } finally {
        upgradeLoading.value = false
      }
    },
  }
}

async function runConfirmedAction() {
  const fn = confirmSpec.value?.action
  confirmSpec.value = null
  if (fn) await fn()
}

function handleKeydown(event) {
  if (!event.defaultPrevented && event.key === 'Escape' && !confirmSpec.value) emit('close')
}

onMounted(() => window.addEventListener('keydown', handleKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', handleKeydown))

function openEnrollmentCenter() {
  emit('close')
  router.push({ name: 'Access' })
}

async function copyText(value, label) {
  if (!value) return
  try {
    await navigator.clipboard.writeText(value)
  } catch {
    const textarea = document.createElement('textarea')
    textarea.value = value
    document.body.appendChild(textarea)
    textarea.select()
    document.execCommand('copy')
    textarea.remove()
  }
  copyState.value = label
  window.setTimeout(() => { copyState.value = '' }, 1800)
}

</script>

<template>
  <Teleport to="body">
    <div class="fixed inset-0 z-[110] flex items-center justify-center bg-black/60 p-3 tabular-nums sm:p-4" role="presentation" @click.self="emit('close')">
      <section class="ui-panel flex max-h-[92vh] w-full max-w-4xl flex-col overflow-hidden" role="dialog" aria-modal="true" aria-labelledby="node-access-title">
        <header class="flex items-start justify-between gap-4 border-b border-gray-200 px-4 py-4 sm:px-5 dark:border-white/10">
          <div class="min-w-0">
            <h2 id="node-access-title" class="truncate text-base font-semibold text-gray-950 dark:text-white">{{ title }} · {{ node.name }}</h2>
            <p class="mt-1 text-xs text-gray-500 dark:text-gray-400">{{ description }}</p>
          </div>
          <button type="button" class="ui-icon-button h-8 w-8" title="关闭" aria-label="关闭" @click="emit('close')"><UiIcon name="close" class="h-4 w-4" /></button>
        </header>

        <div class="space-y-5 overflow-y-auto p-4 sm:p-5">
          <dl class="grid grid-cols-1 gap-x-5 gap-y-3 border-b border-gray-200 pb-5 text-sm sm:grid-cols-3 dark:border-white/10">
            <div><dt class="text-xs text-gray-500 dark:text-gray-400">{{ idLabel }}</dt><dd class="mt-1 break-all text-gray-900 dark:text-gray-100">{{ nodeId }}</dd></div>
            <div><dt class="text-xs text-gray-500 dark:text-gray-400">API Endpoint</dt><dd class="mt-1 break-all text-gray-900 dark:text-gray-100">{{ endpoint }}</dd></div>
            <div><dt class="text-xs text-gray-500 dark:text-gray-400">地区 / IP</dt><dd class="mt-1 text-gray-900 dark:text-gray-100">{{ regionValue || '—' }} / {{ nodeIp || '自动探测' }}</dd></div>
          </dl>

          <section>
            <div><h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">节点控制策略</h3><p class="mt-1 text-xs text-gray-500 dark:text-gray-400">按节点单独授权；全局开关只作为紧急总闸。</p></div>
            <div class="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label class="ui-subpanel flex items-start justify-between gap-3 p-3">
                <span><span class="block text-sm font-medium">远程命令</span><span class="mt-1 block text-xs text-gray-500 dark:text-gray-400">允许该节点领取 root 运维任务。</span></span>
                <input type="checkbox" :checked="remoteExecEnabled" :disabled="policyLoading" @change="setControlPolicy('remote_exec_enabled', $event.target.checked)" />
              </label>
              <label class="ui-subpanel flex items-start justify-between gap-3 p-3">
                <span><span class="block text-sm font-medium">自动升级</span><span class="mt-1 block text-xs text-gray-500 dark:text-gray-400">允许该节点执行带备份和失败回滚的 Agent 灰度升级。</span></span>
                <input type="checkbox" :checked="autoUpdateEnabled" :disabled="policyLoading" @change="setControlPolicy('auto_update_enabled', $event.target.checked)" />
              </label>
            </div>
            <div class="mt-3 flex flex-wrap items-center gap-3">
              <button type="button" class="ui-button min-h-9 px-3 text-xs" :disabled="policyLoading || upgradeLoading || !remoteExecEnabled || !autoUpdateEnabled" @click="scheduleUpgrade">{{ upgradeLoading ? '下发中…' : '灰度升级 Agent' }}</button>
              <span class="text-xs text-gray-500 dark:text-gray-400">当前版本：{{ node.agentVersion || node.agent_version || node.version || '未上报' }} · 目标：0.4.0</span>
            </div>
            <p v-if="policyError" class="mt-2 text-xs text-red-600 dark:text-red-300" role="alert">{{ policyError }}</p>
            <p v-if="upgradeMessage" class="mt-2 text-xs text-emerald-700 dark:text-emerald-300">{{ upgradeMessage }}</p>
          </section>

          <section>
            <div class="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
              <div><h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">节点 Token</h3><p class="mt-1 text-xs text-gray-500 dark:text-gray-400">Token 仅在创建或重置后显示一次；重置会让旧命令立即失效。</p></div>
              <div class="flex flex-wrap gap-2">
                <button type="button" class="ui-button min-h-9 px-2.5 text-xs text-red-600 dark:text-red-300" :disabled="tokenLoading" @click="regenerateToken">{{ tokenLoading ? '处理中…' : '重置并显示一次' }}</button>
                <button type="button" class="ui-button min-h-9 px-2.5 text-xs" :disabled="missingToken" @click="copyText(nodeToken, 'token')"><UiIcon :name="copyState === 'token' ? 'check' : 'content_copy'" class="h-3.5 w-3.5" />{{ copyState === 'token' ? '已复制' : '复制' }}</button>
              </div>
            </div>
            <pre class="ui-subpanel mt-3 overflow-x-auto p-3 text-xs text-emerald-700 dark:text-emerald-300"><code>{{ nodeToken || 'Token 已隐藏；原设备请使用下方一键重新配置。' }}</code></pre>
            <p v-if="tokenError" class="mt-2 text-xs text-red-600 dark:text-red-300" role="alert">{{ tokenError }}</p>
          </section>

          <NodeReconfigurePanel :node-id="nodeId" />

          <section class="border-t border-gray-200 pt-5 dark:border-white/10">
            <div class="mb-2 flex items-center justify-between gap-3">
              <div><h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">Agent 安装命令</h3><p class="mt-1 text-xs text-gray-500 dark:text-gray-400">使用节点 Token 直接注册并连接控制面。</p></div>
              <div class="flex flex-wrap justify-end gap-2"><button type="button" class="ui-button min-h-9 px-2.5 text-xs" @click="openEnrollmentCenter"><UiIcon name="shield" class="h-3.5 w-3.5" />私网状态</button><button type="button" class="ui-button min-h-9 px-2.5 text-xs" :disabled="missingToken" @click="copyText(installCommand, 'install')"><UiIcon :name="copyState === 'install' ? 'check' : 'content_copy'" class="h-3.5 w-3.5" />{{ copyState === 'install' ? '已复制' : '复制 Agent 命令' }}</button></div>
            </div>
            <pre class="ui-subpanel overflow-x-auto p-3 text-xs leading-6 text-emerald-700 dark:text-emerald-300"><code>{{ installCommand || '缺少 Token，暂时不能生成安装命令。' }}</code></pre>
          </section>

          <div class="grid grid-cols-1 gap-4 border-t border-gray-200 pt-5 lg:grid-cols-2 dark:border-white/10">
            <section v-for="command in commandItems" :key="command.key" class="min-w-0">
              <div class="mb-2 flex items-center justify-between gap-3"><h3 class="text-xs font-medium text-gray-600 dark:text-gray-300">{{ command.title }}</h3><button type="button" class="text-xs font-medium text-emerald-700 hover:underline disabled:opacity-40 dark:text-emerald-300" :disabled="!command.value" @click="copyText(command.value, command.key)">{{ copyState === command.key ? '已复制' : '复制' }}</button></div>
              <pre class="ui-subpanel max-h-32 overflow-auto p-3 text-xs leading-5 text-gray-700 dark:text-gray-300"><code>{{ command.value || '缺少 Token' }}</code></pre>
            </section>
          </div>
        </div>
      </section>
    </div>
    <ConfirmDialog
      v-if="confirmSpec"
      :title="confirmSpec.title"
      :message="confirmSpec.message"
      :confirm-text="confirmSpec.confirmText"
      :type="confirmSpec.type"
      @confirm="runConfirmedAction"
      @cancel="confirmSpec = null"
    />
  </Teleport>
</template>
