<script setup>
defineProps({ checks: { type: Array, default: () => [] } })
const labels = { node: '节点状态', credential: '节点身份', heartbeat: '近期心跳', network: '私网身份', sender: '发送服务', receiver: '接收服务', publication: '接收后发布', disk: '可用磁盘', file_access: '文件授权', inventory: '源文件副本', participants: '参与节点', file: '源文件', candidates: '主发候选', scope: '参与范围' }
</script>

<template>
  <ul class="grid gap-2 sm:grid-cols-2" aria-label="逐项检查结果">
    <li v-for="item in checks" :key="item.key" class="rounded-lg border p-3 text-sm" :class="item.state === 'passed' ? 'border-emerald-200 bg-emerald-50/50 dark:border-emerald-800 dark:bg-emerald-950/20' : item.state === 'blocked' ? 'border-amber-200 bg-amber-50/50 dark:border-amber-800 dark:bg-amber-950/20' : 'border-gray-200 dark:border-white/10'">
      <p class="font-medium text-gray-900 dark:text-gray-100">{{ labels[item.key] || item.key }} · {{ { passed: '通过', blocked: '未通过', unknown: '待检查' }[item.state] || '待检查' }}</p>
      <p class="mt-1 text-gray-600 dark:text-gray-300">{{ item.message }}</p>
      <p v-if="item.next_step" class="mt-1 text-xs leading-5 text-gray-500 dark:text-gray-400">{{ item.next_step }}</p>
    </li>
  </ul>
</template>
