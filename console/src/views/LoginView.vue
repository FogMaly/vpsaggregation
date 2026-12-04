<script setup>
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { getAdminAuthStatus, initializeAdmin, loginAdmin } from '@/api/auth'
import MountainWaterArt from '@/components/MountainWaterArt.vue'
import { formatApiError } from '@/utils/format'
import { sanitizeRedirectPath } from '@/utils/safeRedirect'

const route = useRoute()
const router = useRouter()

const loadingStatus = ref(true)
const initialized = ref(true)
const username = ref('')
const password = ref('')
const confirmPassword = ref('')
const submitting = ref(false)
const errorMessage = ref('')

async function loadAuthStatus() {
  loadingStatus.value = true
  errorMessage.value = ''
  try {
    const data = await getAdminAuthStatus()
    initialized.value = data?.initialized !== false
  } catch (err) {
    errorMessage.value = formatApiError(err, '无法连接控制面，请确认服务在线。')
  } finally {
    loadingStatus.value = false
  }
}

async function handleSubmit() {
  errorMessage.value = ''
  if (!username.value.trim() || !password.value) {
    errorMessage.value = '请输入管理员账号和密码。'
    return
  }
  if (!initialized.value && password.value !== confirmPassword.value) {
    errorMessage.value = '两次输入的密码不一致。'
    return
  }
  submitting.value = true
  try {
    if (initialized.value) {
      await loginAdmin({ username: username.value.trim(), password: password.value })
    } else {
      await initializeAdmin({ username: username.value.trim(), password: password.value })
    }
    const target = sanitizeRedirectPath(route.query?.redirect, '/')
    await router.replace(target)
  } catch (err) {
    errorMessage.value = formatApiError(err, '登录失败，请检查账号和密码。')
  } finally {
    submitting.value = false
  }
}

onMounted(loadAuthStatus)
</script>

<template>
  <div class="relative flex min-h-screen w-full max-w-full flex-col justify-between overflow-hidden bg-[#0c1211] px-4 py-8 text-slate-100">
    <!-- Pure mountain-water line art backdrop (no creatures/figures) -->
    <div class="pointer-events-none absolute inset-x-0 bottom-0 h-56 text-emerald-300/60">
      <MountainWaterArt variant="login" />
    </div>

    <div class="relative z-10 mx-auto flex w-full max-w-sm flex-1 flex-col justify-center">
      <div class="rounded-2xl border border-white/10 bg-[#131c1a]/90 p-6 shadow-2xl backdrop-blur">
        <div class="mb-6 text-center">
          <div class="mx-auto mb-3 flex h-11 w-11 items-center justify-center rounded-xl bg-emerald-500/15 text-emerald-400 ring-1 ring-emerald-400/25">
            <svg viewBox="0 0 24 24" class="h-5 w-5" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M3 17 L9 8 L13 13 L16.5 9 L21 17" stroke-linecap="round" stroke-linejoin="round" />
              <path d="M4 20 Q12 18 20 20" stroke-linecap="round" />
            </svg>
          </div>
          <h1 class="text-lg font-semibold text-white">
            {{ initialized ? 'FogVPS 平台登录' : '初始化平台管理员' }}
          </h1>
          <p class="mt-1 text-xs text-slate-400">
            {{ initialized ? 'VPS 节点运维、中继生命周期与 relay-v2 流量调配' : '首次启动，请创建唯一的管理员密码凭据' }}
          </p>
        </div>

        <div v-if="loadingStatus" class="py-6 text-center text-xs text-slate-400">
          正在检查控制面状态…
        </div>

        <form v-else class="space-y-3.5" @submit.prevent="handleSubmit">
          <label class="block">
            <span class="mb-1 block text-xs font-medium text-slate-300">管理员账号</span>
            <input
              v-model.trim="username"
              type="text"
              autocomplete="username"
              required
              placeholder="输入管理员用户名"
              class="field"
            />
          </label>

          <label class="block">
            <span class="mb-1 block text-xs font-medium text-slate-300">密码</span>
            <input
              v-model="password"
              type="password"
              :autocomplete="initialized ? 'current-password' : 'new-password'"
              required
              placeholder="输入管理员密码"
              class="field"
            />
          </label>

          <label v-if="!initialized" class="block">
            <span class="mb-1 block text-xs font-medium text-slate-300">确认密码</span>
            <input
              v-model="confirmPassword"
              type="password"
              autocomplete="new-password"
              required
              placeholder="再次输入密码"
              class="field"
            />
          </label>

          <p
            v-if="errorMessage"
            role="alert"
            class="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200"
          >
            {{ errorMessage }}
          </p>

          <button type="submit" :disabled="submitting" class="btn-primary mt-2 h-10 w-full text-sm">
            {{ submitting ? '正在验证…' : initialized ? '密码登录' : '创建管理员并进入' }}
          </button>
        </form>
      </div>
    </div>

    <footer class="relative z-10 mt-6 text-center text-[11px] text-slate-500">
      FogVPS 控制面 · 密码认证已保留 · 仅限授权管理员访问
    </footer>
  </div>
</template>
