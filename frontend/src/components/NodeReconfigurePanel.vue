<script setup>
import { computed, ref } from 'vue'
import { copyToClipboard } from '@/utils/nodeDisplay'
import { reconfigureNodeInstallCommand } from '@/utils/nodeInstall'

const props = defineProps({ nodeId: { type: String, required: true } })
const command = computed(() => reconfigureNodeInstallCommand(undefined, props.nodeId))
const copied = ref(false)
const error = ref('')

async function copy() {
  error.value = ''
  copied.value = false
  const ok = await copyToClipboard(command.value)
  if (ok) copied.value = true
  else error.value = '复制失败，请选中下方命令手动复制。'
}
</script>

<template>
  <section class="ui-subpanel min-w-0 space-y-3 p-4" data-testid="node-reconfigure">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h3 class="text-sm font-semibold">一键重新配置</h3>
      <button type="button" class="ui-button min-h-9 px-3 text-xs" :disabled="!command" @click="copy">{{ copied ? '已复制重新配置命令' : '复制重新配置命令' }}</button>
    </div>
    <p class="text-xs leading-6 text-gray-500 dark:text-gray-400">在此节点自己的终端执行，复用本机 `/etc/vpsaggregation-agent/config.json`（或自动迁移旧版 `/etc/vpsagg/node.env`）中的 Token。无需先重置 Token。</p>
    <pre class="max-w-full overflow-x-auto whitespace-pre-wrap break-all text-xs leading-6 text-emerald-700 dark:text-emerald-300"><code>{{ command }}</code></pre>
    <p class="text-xs leading-6 text-gray-500 dark:text-gray-400">若本机身份文件丢失或 Token 已重置，请使用上方「重置并显示一次」后的安装命令，或使用 Enrollment Key 重新注册。</p>
    <p v-if="error" role="alert" class="text-xs text-red-600">{{ error }}</p>
  </section>
</template>
