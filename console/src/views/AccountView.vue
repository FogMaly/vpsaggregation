<script setup>
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { changeAdminPassword, getAdminSessionUser, logoutAdmin } from '@/api/auth'
import { formatApiError } from '@/utils/format'

const router = useRouter()
const username = computed(() => getAdminSessionUser() || 'admin')
const currentPassword = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
const saving = ref(false)
const errorMessage = ref('')
const successMessage = ref('')

async function submitPasswordChange() {
  errorMessage.value = ''
  successMessage.value = ''
  if (newPassword.value.length < 8) {
    errorMessage.value = '新密码长度至少 8 位。'
    return
  }
  if (newPassword.value !== confirmPassword.value) {
    errorMessage.value = '两次输入的新密码不一致。'
    return
  }
  saving.value = true
  try {
    await changeAdminPassword(currentPassword.value, newPassword.value)
    successMessage.value = '密码已更新，旧会话已吊销，正在跳转登录页…'
    await router.replace({ name: 'Login' })
  } catch (err) {
    errorMessage.value = formatApiError(err, '修改密码失败。')
  } finally {
    saving.value = false
  }
}

async function handleLogout() {
  await logoutAdmin()
  await router.replace({ name: 'Login' })
}
</script>

<template>
  <div class="grid grid-cols-1 gap-4 lg:grid-cols-2">
    <section class="card p-5">
      <div class="border-b border-slate-200/80 pb-3 dark:border-white/10">
        <h2 class="text-sm font-semibold text-slate-900 dark:text-white">修改管理员密码</h2>
        <p class="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
          当前账号：<span class="font-mono font-semibold">{{ username }}</span> · 密码登录始终保留
        </p>
      </div>

      <form class="mt-4 space-y-3.5" @submit.prevent="submitPasswordChange">
        <label class="block">
          <span class="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300">当前密码</span>
          <input v-model="currentPassword" type="password" autocomplete="current-password" required class="field" />
        </label>
        <label class="block">
          <span class="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300">新密码（至少 8 位）</span>
          <input v-model="newPassword" type="password" autocomplete="new-password" minlength="8" required class="field" />
        </label>
        <label class="block">
          <span class="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300">确认新密码</span>
          <input v-model="confirmPassword" type="password" autocomplete="new-password" minlength="8" required class="field" />
        </label>

        <p v-if="errorMessage" role="alert" class="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
          {{ errorMessage }}
        </p>
        <p v-if="successMessage" role="status" class="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300">
          {{ successMessage }}
        </p>

        <div class="flex flex-wrap items-center gap-2 pt-1">
          <button type="submit" :disabled="saving" class="btn-primary">
            {{ saving ? '保存中…' : '保存新密码' }}
          </button>
          <button type="button" class="btn" @click="handleLogout">退出当前会话</button>
        </div>
      </form>
    </section>

    <section class="card space-y-3 p-5 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
      <h2 class="border-b border-slate-200/80 pb-3 text-sm font-semibold text-slate-900 dark:border-white/10 dark:text-white">
        身份与凭据边界说明
      </h2>
      <div class="subcard p-3.5">
        <p class="font-semibold text-slate-900 dark:text-white">1. 管理员会话与节点 Token 完全隔离</p>
        <p class="mt-1 text-slate-500 dark:text-slate-400">
          修改管理员登录密码仅使浏览器 HttpOnly Cookie 会话失效，不会影响任何 VPS 中继节点或 NAS 客户端（fs-cn-synology-sa6400）的长期运行与令牌。
        </p>
      </div>
      <div class="subcard p-3.5">
        <p class="font-semibold text-slate-900 dark:text-white">2. 密码认证永久保留</p>
        <p class="mt-1 text-slate-500 dark:text-slate-400">
          平台面板保留标准管理员账号密码登录；旧版界面在发布后通过 /legacy/ 保留 14 天用于对照回退。
        </p>
      </div>
    </section>
  </div>
</template>
