<script setup>
import { ref, watch } from 'vue'
import { getDistributionReadiness } from '@/api/distributions'
import DiagnosticChecks from '@/components/DiagnosticChecks.vue'
const props = defineProps({ nodeId: { type: String, required: true } })
const row = ref(null)
const checkedAt = ref('')
const error = ref('')
const loading = ref(false)
let revision = 0
async function refresh() {
  const current = ++revision
  loading.value = true
  error.value = ''
  row.value = null
  try {
    const data = await getDistributionReadiness(props.nodeId)
    if (current !== revision) return
    row.value = data.nodes[0] || null
    checkedAt.value = data.checked_at
  } catch {
    if (current === revision) error.value = '检查结果加载失败，请确认登录权限和控制面连接后重试。'
  } finally {
    if (current === revision) loading.value = false
  }
}
watch(() => props.nodeId, refresh, { immediate: true })
</script>

<template>
  <section class="ui-panel p-5" aria-label="接入与分发检查">
    <div class="mb-4 flex flex-wrap items-center justify-between gap-3">
      <div><h2 class="text-base font-semibold text-gray-950 dark:text-white">接入与分发检查</h2><p class="mt-1 text-sm text-gray-500">根据当前认证上报检查；心跳在线不等于能够传文件。</p></div>
      <button class="ui-button" :disabled="loading" @click="refresh">{{ loading ? '检查中…' : '重新检查' }}</button>
    </div>
    <p v-if="error" role="alert" class="text-sm text-red-600">{{ error }}</p>
    <template v-if="row">
      <p class="mb-3 text-sm text-gray-600 dark:text-gray-300">接收服务：{{ row.can_receive ? '已就绪' : '未就绪' }} · 主发基础条件：{{ row.relay_base_ready ? '已具备，仍需检查文件' : '未具备' }}</p>
      <DiagnosticChecks :checks="row.checks" />
      <div class="mt-4 rounded-lg border border-gray-200 p-3 text-sm dark:border-white/10">
        <p class="font-medium">最近安装回执：{{ row.installation.message }}</p>
        <p class="mt-1 text-gray-500">{{ row.installation.next_step }}</p>
        <p class="mt-1 break-all text-xs text-gray-500">安装时间（UTC）：{{ row.last_install_at || '暂无' }} · 检查时间（UTC）：{{ checkedAt }}</p>
      </div>
      <p class="mt-3 text-xs text-gray-500">磁盘基础检查按 32 MiB 文件计算。实际文件授权与候选资格请到动态分发页预检查；检查通过不代表真实 NAS 已收件。</p>
      <router-link to="/distributions" class="mt-3 inline-block text-sm text-blue-600">打开动态分发</router-link>
    </template>
  </section>
</template>
