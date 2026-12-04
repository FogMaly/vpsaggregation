<script setup>
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { LockClosedOutline, ShieldCheckmarkOutline } from '@vicons/ionicons5'
import { changeAdminPassword, getAdminSessionUser } from '@/api/auth'
import ConsolePageHeader from '@/components/ConsolePageHeader.vue'
import StatCard from '@/components/StatCard.vue'
import { formatApiError } from '@/utils/nodeDisplay'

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
  if (newPassword.value !== confirmPassword.value) {
    errorMessage.value = '两次输入的新密码不一致。'
    return
  }
  saving.value = true
  try {
    await changeAdminPassword(currentPassword.value, newPassword.value)
    successMessage.value = '密码已修改，正在跳转登录页…'
    await router.replace({ name: 'Login' })
  } catch (err) {
    errorMessage.value = formatApiError(err, '密码修改失败。')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="flex min-h-full flex-col bg-[#f8fafc] tabular-nums dark:bg-[#0d1211] xl:h-full xl:overflow-hidden">
    <ConsolePageHeader
      title="账号安全"
      description="管理当前单管理员登录凭据；修改成功后现有 HttpOnly 会话立即吊销并要求重新登录。"
    >
      <template #badges>
        <span class="ui-status border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300">
          <ShieldCheckmarkOutline class="h-3.5 w-3.5" />{{ username }}
        </span>
      </template>
    </ConsolePageHeader>

    <main class="mx-auto flex w-full max-w-[1520px] flex-1 flex-col gap-4 px-4 py-4 sm:px-5 xl:min-h-0 xl:overflow-hidden">
      <section class="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4" aria-label="账号安全摘要">
        <StatCard title="当前登录身份" :value="username" icon="shield" subtitle="控制面最高权限管理员" />
        <StatCard title="会话存储机制" value="HttpOnly" icon="key" subtitle="Cookie 隔离保护，防 XSS 读取" />
        <StatCard title="密码长度基线" value="≥ 8 位" icon="verified" subtitle="服务端 Argon2 / PBKDF2 慢哈希" />
        <StatCard title="改密生效策略" value="即时吊销" icon="swap_vert" subtitle="改密后自动失效旧会话" />
      </section>

      <div class="grid flex-1 grid-cols-1 gap-4 xl:min-h-0 xl:grid-cols-[minmax(0,560px)_minmax(0,1fr)]">
        <section class="ui-panel flex flex-col overflow-hidden" aria-labelledby="pwd-form-title">
          <div class="flex min-h-14 shrink-0 items-center justify-between border-b border-gray-200 px-5 dark:border-white/10">
            <div>
              <h2 id="pwd-form-title" class="text-sm font-semibold text-gray-950 dark:text-white">修改管理员登录密码</h2>
              <p class="mt-0.5 text-xs text-gray-500 dark:text-gray-400">当前账号：{{ username }}</p>
            </div>
          </div>

          <form class="space-y-4 p-5" @submit.prevent="submitPasswordChange">
            <label class="block">
              <span class="mb-1.5 block text-xs font-semibold text-gray-700 dark:text-gray-200">当前密码</span>
              <input
                v-model="currentPassword"
                type="password"
                autocomplete="current-password"
                required
                class="ui-input !min-h-0 h-9 w-full text-xs"
              />
            </label>
            <label class="block">
              <span class="mb-1.5 block text-xs font-semibold text-gray-700 dark:text-gray-200">新密码（至少 8 位）</span>
              <input
                v-model="newPassword"
                type="password"
                autocomplete="new-password"
                minlength="8"
                required
                class="ui-input !min-h-0 h-9 w-full text-xs"
              />
            </label>
            <label class="block">
              <span class="mb-1.5 block text-xs font-semibold text-gray-700 dark:text-gray-200">确认新密码</span>
              <input
                v-model="confirmPassword"
                type="password"
                autocomplete="new-password"
                minlength="8"
                required
                class="ui-input !min-h-0 h-9 w-full text-xs"
              />
            </label>

            <p v-if="errorMessage" role="alert" class="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300">
              {{ errorMessage }}
            </p>
            <p v-if="successMessage" role="status" class="rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300">
              {{ successMessage }}
            </p>

            <div class="pt-1">
              <button type="submit" :disabled="saving" class="ui-primary-button !min-h-0 h-9 px-4 text-xs">
                <LockClosedOutline class="h-4 w-4" />{{ saving ? '保存中…' : '修改密码' }}
              </button>
            </div>
          </form>
        </section>

        <aside class="ui-panel flex flex-col overflow-hidden" aria-labelledby="sec-guide-title">
          <div class="flex min-h-14 shrink-0 items-center border-b border-gray-200 px-5 dark:border-white/10">
            <div>
              <h2 id="sec-guide-title" class="text-sm font-semibold text-gray-950 dark:text-white">凭据与会话安全准则</h2>
              <p class="mt-0.5 text-xs text-gray-500 dark:text-gray-400">控制面认证与节点数据面令牌相互独立</p>
            </div>
          </div>
          <div class="space-y-3 p-5 text-xs leading-6 text-gray-600 dark:text-gray-300">
            <div class="ui-subpanel p-3.5">
              <p class="font-semibold text-gray-950 dark:text-white">1. 管理员会话与节点凭据分离</p>
              <p class="mt-1 text-gray-500 dark:text-gray-400">修改管理员登录密码只会使浏览器管理会话失效，不会中断已接入 VPS / NAS 节点的正常心跳与正在执行的传输计划。</p>
            </div>
            <div class="ui-subpanel p-3.5">
              <p class="font-semibold text-gray-950 dark:text-white">2. 外部存储与 DNS 凭据 Write-only 保护</p>
              <p class="mt-1 text-gray-500 dark:text-gray-400">存储连接器密钥及 Cloudflare API Token 由服务端独立密钥加密入库，任何管理接口均不会回传明文。</p>
            </div>
          </div>
        </aside>
      </div>
    </main>
  </div>
</template>
