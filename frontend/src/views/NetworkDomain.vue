<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  AlertCircleOutline,
  CheckmarkCircleOutline,
  CloseOutline,
  CloudOutline,
  EyeOffOutline,
  EyeOutline,
  GlobeOutline,
  InformationCircleOutline,
  LockClosedOutline,
  RefreshOutline,
  SaveOutline,
  TimeOutline,
  WarningOutline,
} from '@vicons/ionicons5'
import ConsolePageHeader from '@/components/ConsolePageHeader.vue'
import SelectMenu from '@/components/SelectMenu.vue'
import SetupSteps from '@/components/SetupSteps.vue'
import StatCard from '@/components/StatCard.vue'
import {
  activateNetworkDomain,
  applyNetworkDomainDns,
  getNetworkDomainDnsPlan,
  getNetworkDomainStatus,
  listNetworkDomainDnsMutations,
  preflightNetworkDomain,
  reconcileNetworkDomainActivation,
  reconcileNetworkDomainDnsMutation,
  saveCloudflareCredential,
  saveNetworkDomainDraft,
} from '@/api/networkDomain'
import { getAdminSession } from '@/api/auth'
import { formatDateTime, formatTimeOnly } from '@/utils/nodeDisplay'

const activeTab = ref('draft') // draft | activation
const loading = ref(true)
const checking = ref(false)
const saving = ref(false)
const pageError = ref('')
const toast = ref(null)
const lastSyncedAt = ref('')

const status = ref(null)
const preflight = ref(null)
const form = ref({ domain: '', dns_provider: 'cloudflare' })
const session = ref(null)
const tokenForm = ref({ token: '' })
const tokenBusy = ref(false)
const tokenError = ref('')
const tokenSuccess = ref('')
const tokenAttemptState = ref('idle')
const showSecrets = ref(false)
const dnsControl = ref({ plan: null, mutations: [] })
const dnsControlBusy = ref(false)
const dnsControlError = ref('')
const dnsReconcileBusyId = ref('')
const activationBusy = ref(false)
const activationError = ref('')
const activationIdempotencyKey = ref('')
let toastTimer = null

const DNS_PROVIDER_OPTIONS = [
  { value: 'cloudflare', label: 'Cloudflare（自动写入与读回对账）' },
  { value: 'manual', label: '手工 DNS（自行维护解析记录）' },
]

function showToast(msg) {
  toast.value = msg
  if (toastTimer) window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => { toast.value = null }, 3200)
}

const stateMeta = computed(() => ({
  not_configured: { label: '尚未配置', classes: 'border-gray-200 bg-gray-100 text-gray-700 dark:border-white/15 dark:bg-white/10 dark:text-gray-300' },
  draft: { label: '草稿', classes: 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300' },
  dns_pending: { label: '等待 DNS', classes: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300' },
  dns_applied: { label: 'DNS 已确认', classes: 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300' },
  certificate_pending: { label: '等待证书', classes: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300' },
  tls_ready: { label: 'TLS 已确认', classes: 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300' },
  headscale_ready: { label: 'Headscale 已确认', classes: 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300' },
  canary: { label: '单节点验证', classes: 'border-violet-200 bg-violet-50 text-violet-700 dark:border-violet-500/30 dark:bg-violet-500/10 dark:text-violet-300' },
  active: { label: '已生效', classes: 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300' },
  reconciliation_required: { label: '需要人工处理', classes: 'border-red-200 bg-red-50 text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300' },
}[status.value?.state] || { label: status.value?.state || '未知', classes: 'border-gray-200 bg-gray-100 text-gray-700' }))

const canSave = computed(() => form.value.domain.trim().length >= 3 && !saving.value && !checking.value)
const shownChecks = computed(() => preflight.value?.checks || status.value?.last_preflight?.checks || [])
const shownCheckedAt = computed(() => preflight.value?.checked_at || status.value?.last_preflight?.checked_at)
const passedCheckCount = computed(() => shownChecks.value.filter((c) => c.status === 'pass').length)

const canActivate = computed(() => (
  Boolean(session.value?.authenticated)
  && status.value?.credential_configured
  && dnsControl.value.plan?.action === 'none'
  && status.value?.state !== 'active'
  && !activationBusy.value
))

const flowSteps = computed(() => {
  const hasDraft = Boolean(status.value?.desired_domain)
  const checks = shownChecks.value
  const checksReady = checks.length > 0 && !checks.some((item) => item.status === 'fail')
  const hasCredential = form.value.dns_provider === 'manual' || Boolean(status.value?.credential_configured)
  const active = status.value?.state === 'active'
  return [
    { key: 'domain', label: '域名草稿', description: hasDraft ? status.value.desired_domain : '填写专用子域名', status: hasDraft ? 'complete' : 'current' },
    { key: 'preflight', label: '环境预检', description: 'DNS、443 与证书', status: checksReady ? 'complete' : hasDraft ? 'current' : 'pending' },
    { key: 'credential', label: 'DNS 授权', description: form.value.dns_provider === 'manual' ? '手工管理' : 'Cloudflare 最小权限', status: hasCredential ? 'complete' : !checksReady ? 'pending' : 'current' },
    { key: 'activation', label: '安全生效', description: 'DNS → TLS → Headscale', status: active ? 'complete' : hasCredential ? 'current' : 'pending' },
  ]
})

function errorMessage(error, fallback) {
  const detail = error?.response?.data?.detail
  if (Array.isArray(detail)) return '域名格式不正确，请检查后重试。'
  if (typeof detail === 'string' && detail) return detail
  if (detail && typeof detail === 'object' && typeof detail.message === 'string') return detail.message
  if (error?.response?.status === 403) return '当前账号没有网络配置权限。'
  return fallback
}

function cloudflareCredentialError(error) {
  const detail = error?.response?.data?.detail
  if (error?.response?.status === 401) return '登录会话已失效，请重新登录后再提交。'
  if (error?.response?.status === 403) return '当前账号无权提交 Cloudflare 凭据。'
  if (error?.response?.status === 503) return '服务器暂时无法加密保存凭据，Token 未保存。'
  if (detail === 'Cloudflare rejected the token or its Zone Read permission') {
    return 'Cloudflare 拒绝了这个 Token。请确认 Token 仍有效，并拥有当前域名所在 Zone 的 Zone Read 权限。'
  }
  if (detail === 'Token is not active or cannot read the selected domain zone') {
    return 'Token 有效范围不包含当前域名所在的 Zone，或 Token 已失效。请把资源范围设为 v.fogidc.com 所在的 Zone。'
  }
  if (detail === 'Cloudflare credential verification is unavailable') {
    return '暂时无法连接 Cloudflare 官方 API，Token 未保存，请稍后重试。'
  }
  if (detail === 'network domain draft changed during token verification') {
    return '验证期间域名草稿发生了变化，Token 未保存，请刷新页面后重试。'
  }
  if (typeof detail === 'string' && detail) return `Token 未保存：${detail}`
  if (!error?.response) return '没有收到服务器响应，Token 未保存。'
  return 'Cloudflare Token 验证失败，Token 未保存。'
}

function checkIcon(check) {
  if (check.status === 'pass') return CheckmarkCircleOutline
  if (check.status === 'fail') return AlertCircleOutline
  if (check.status === 'manual') return InformationCircleOutline
  return TimeOutline
}

function checkClasses(check) {
  return {
    pass: 'border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-300',
    fail: 'border-red-200 bg-red-50 text-red-800 dark:border-red-500/25 dark:bg-red-500/10 dark:text-red-300',
    manual: 'border-blue-200 bg-blue-50 text-blue-800 dark:border-blue-500/25 dark:bg-blue-500/10 dark:text-blue-300',
    pending: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/25 dark:bg-amber-500/10 dark:text-amber-300',
  }[check.status]
}

const formatTime = (value) => formatDateTime(value, '尚未检查')

async function loadStatus() {
  loading.value = true
  pageError.value = ''
  try {
    const [domainStatus, adminSession] = await Promise.all([
      getNetworkDomainStatus(),
      getAdminSession(),
    ])
    status.value = domainStatus
    session.value = adminSession
    lastSyncedAt.value = new Date().toISOString()
    form.value = {
      domain: status.value?.desired_domain || '',
      dns_provider: status.value?.dns_provider || 'cloudflare',
    }
    if (status.value?.credential_configured) await refreshDnsControl()
  } catch (error) {
    pageError.value = errorMessage(error, '网络域名状态读取失败。')
  } finally {
    loading.value = false
  }
}

async function saveToken() {
  tokenError.value = ''
  tokenSuccess.value = ''
  if (!tokenForm.value.token || tokenForm.value.token.length < 20) {
    tokenAttemptState.value = 'local_blocked'
    tokenError.value = '请输入完整的 Cloudflare API Token。Token 尚未提交。'
    return
  }
  tokenBusy.value = true
  tokenAttemptState.value = 'verifying'
  try {
    const result = await saveCloudflareCredential(tokenForm.value.token, status.value)
    tokenForm.value = { token: '' }
    showSecrets.value = false
    status.value = await getNetworkDomainStatus()
    await refreshDnsControl()
    tokenAttemptState.value = 'saved'
    tokenSuccess.value = `已验证并加密保存。Zone：${result.zone}，指纹：${result.hint}`
    showToast('Cloudflare API Token 已验证并加密保存')
  } catch (error) {
    tokenAttemptState.value = 'rejected'
    tokenError.value = cloudflareCredentialError(error)
  } finally {
    tokenBusy.value = false
  }
}

async function refreshDnsControl() {
  if (!status.value?.credential_configured) return
  dnsControlBusy.value = true
  dnsControlError.value = ''
  try {
    const [plan, mutations] = await Promise.all([
      getNetworkDomainDnsPlan(),
      listNetworkDomainDnsMutations(),
    ])
    dnsControl.value.plan = plan
    dnsControl.value.mutations = Array.isArray(mutations) ? mutations : []
  } catch (error) {
    dnsControlError.value = errorMessage(error, '无法读取 Cloudflare DNS 当前状态。')
  } finally {
    dnsControlBusy.value = false
  }
}

async function applyDnsNow() {
  dnsControlBusy.value = true
  dnsControlError.value = ''
  try {
    const mutation = await applyNetworkDomainDns(`dns-apply-${Date.now()}-${crypto.randomUUID()}`)
    showToast(`DNS 已写入并读回确认（${mutation.mutation_id}）`)
    await refreshDnsControl()
  } catch (error) {
    dnsControlError.value = errorMessage(error, 'DNS 写入失败，系统未继续域名切换。')
  } finally {
    dnsControlBusy.value = false
  }
}

async function reconcileDnsMutation(mutationId) {
  dnsControlBusy.value = true
  dnsReconcileBusyId.value = mutationId
  dnsControlError.value = ''
  try {
    const result = await reconcileNetworkDomainDnsMutation(mutationId)
    showToast(`DNS 操作已从 Cloudflare 权威读回恢复（${result.mutation_id}）`)
    await refreshDnsControl()
  } catch (error) {
    dnsControlError.value = errorMessage(error, 'DNS 对账仍未完成；系统已保留原始操作。')
    try { await refreshDnsControl() } catch { /* retain */ }
  } finally {
    dnsReconcileBusyId.value = ''
    dnsControlBusy.value = false
  }
}

async function activateDomainNow() {
  activationBusy.value = true
  activationError.value = ''
  try {
    if (!activationIdempotencyKey.value) {
      activationIdempotencyKey.value = `domain-activate-${Date.now()}-${crypto.randomUUID()}`
    }
    const result = await activateNetworkDomain(activationIdempotencyKey.value)
    status.value = await getNetworkDomainStatus()
    showToast(`域名已按 DNS → TLS → Headscale 顺序激活（${result.activation_id}）`)
  } catch (error) {
    activationError.value = errorMessage(error, '域名激活失败；已停止后续步骤，请查看当前对账状态。')
    try { status.value = await getNetworkDomainStatus() } catch { /* retain */ }
  } finally {
    activationBusy.value = false
  }
}

async function reconcileDomainActivation() {
  activationBusy.value = true
  activationError.value = ''
  try {
    const current = await getNetworkDomainStatus()
    const result = await reconcileNetworkDomainActivation(current.activation.activation_id)
    status.value = await getNetworkDomainStatus()
    showToast(`域名对账恢复完成（${result.activation_id}）`)
  } catch (error) {
    activationError.value = errorMessage(error, '域名对账失败；状态和检查点已经保留。')
    try { status.value = await getNetworkDomainStatus() } catch { /* retain */ }
  } finally {
    activationBusy.value = false
  }
}

async function runPreflight() {
  checking.value = true
  pageError.value = ''
  preflight.value = null
  try {
    preflight.value = await preflightNetworkDomain({
      domain: form.value.domain.trim(),
      dns_provider: form.value.dns_provider,
    })
    showToast(preflight.value.ready_for_draft ? '预检通过，可安全保存草稿' : '预检发现风险项，请查看下方证据')
  } catch (error) {
    pageError.value = errorMessage(error, '域名预检失败。')
  } finally {
    checking.value = false
  }
}

async function saveDraft() {
  saving.value = true
  pageError.value = ''
  try {
    status.value = await saveNetworkDomainDraft({
      domain: form.value.domain.trim(),
      dns_provider: form.value.dns_provider,
    }, status.value)
    preflight.value = status.value.last_preflight
    showToast('域名草稿已保存，现有设备连接不受影响')
  } catch (error) {
    pageError.value = errorMessage(error, '草稿保存失败。')
  } finally {
    saving.value = false
  }
}

onMounted(loadStatus)
onBeforeUnmount(() => {
  if (toastTimer) window.clearTimeout(toastTimer)
})
</script>

<template>
  <div class="flex min-h-full flex-col bg-[#f8fafc] tabular-nums dark:bg-[#0d1211] xl:h-full xl:overflow-hidden">
    <ConsolePageHeader
      title="网络域名"
      description="检查并保存期望域名；正式启用前按 DNS、证书与 Headscale 顺序核验。"
    >
      <template #badges>
        <span v-if="status" class="ui-status" :class="stateMeta.classes">{{ stateMeta.label }}</span>
      </template>

      <template #actions>
        <span v-if="lastSyncedAt" class="hidden whitespace-nowrap text-right text-xs text-gray-500 xl:inline dark:text-gray-400">
          同步 {{ formatTimeOnly(lastSyncedAt) }}
        </span>

        <div
          class="inline-flex h-9 items-center rounded-lg border border-gray-200 bg-gray-100/80 p-0.5 text-xs dark:border-white/10 dark:bg-white/[0.05]"
          role="tablist"
          aria-label="域名配置视图切换"
        >
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'draft'"
            class="inline-flex h-8 items-center rounded-md px-3 font-semibold transition-colors"
            :class="activeTab === 'draft' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]' : 'text-gray-600 hover:text-gray-900 dark:text-gray-400'"
            @click="activeTab = 'draft'"
          >
            域名草稿与预检
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'activation'"
            class="inline-flex h-8 items-center rounded-md px-3 font-semibold transition-colors"
            :class="activeTab === 'activation' ? 'bg-white text-gray-950 shadow-sm dark:bg-[#203a34] dark:text-[#8ce7ce]' : 'text-gray-600 hover:text-gray-900 dark:text-gray-400'"
            @click="activeTab = 'activation'"
          >
            DNS 授权与激活
          </button>
        </div>

        <button type="button" class="ui-button !min-h-0 h-9 px-3 text-xs" :disabled="loading" @click="loadStatus">
          <RefreshOutline class="h-4 w-4" :class="loading ? 'animate-spin' : ''" />手动同步
        </button>
      </template>
    </ConsolePageHeader>

    <main class="mx-auto flex w-full max-w-[1520px] flex-1 flex-col gap-4 px-4 py-4 sm:px-5 xl:min-h-0 xl:overflow-hidden">
      <div
        v-if="pageError"
        class="flex shrink-0 items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300"
        role="alert"
      >
        <span class="flex min-w-0 items-center gap-2">
          <WarningOutline class="h-4 w-4 shrink-0" />
          <span class="truncate">{{ pageError }}</span>
        </span>
        <button type="button" class="ui-icon-button h-7 w-7" aria-label="关闭提示" @click="pageError = ''">
          <CloseOutline class="h-3.5 w-3.5" />
        </button>
      </div>

      <!-- Unified 4-StatCard KPI Row -->
      <section class="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4" aria-label="网络域名状态">
        <StatCard
          title="当前运行域名"
          :value="status?.runtime_domain || '未读取'"
          icon="cloud_done"
          subtitle="已连接设备不受草稿修改影响"
        />
        <StatCard
          title="目标切换域名"
          :value="status?.desired_domain || '尚未填写'"
          icon="route"
          :subtitle="`阶段：${stateMeta.label}`"
        />
        <StatCard
          title="DNS 凭据状态"
          :value="status?.credential_configured ? '已加密保存' : '等待授权'"
          icon="key"
          :subtitle="status?.credential_zone || 'Write-only 最小权限 Token'"
        />
        <StatCard
          title="环境预检证据"
          :value="shownChecks.length ? `${passedCheckCount} / ${shownChecks.length}` : '待检查'"
          icon="verified"
          :subtitle="`检查时间：${formatTime(shownCheckedAt)}`"
        />
      </section>

      <div class="shrink-0">
        <SetupSteps :items="flowSteps" />
      </div>

      <!-- ==================== TAB 1: DRAFT & PREFLIGHT ==================== -->
      <div
        v-if="activeTab === 'draft'"
        class="grid flex-1 grid-cols-1 gap-4 xl:min-h-0 xl:grid-cols-[minmax(0,1fr)_420px]"
      >
        <section class="ui-panel flex flex-col overflow-hidden">
          <div class="flex min-h-14 shrink-0 items-center justify-between border-b border-gray-200 px-5 dark:border-white/10">
            <div class="flex items-center gap-2.5">
              <GlobeOutline class="h-4 w-4 text-blue-600 dark:text-blue-400" />
              <div>
                <h2 class="text-sm font-semibold text-gray-950 dark:text-white">域名与 DNS 服务商配置</h2>
                <p class="text-xs text-gray-500">推荐使用专用子域名（例如 mesh.example.com），revision {{ status?.revision || '-' }}</p>
              </div>
            </div>
          </div>

          <div class="min-h-0 flex-1 space-y-4 overflow-y-auto p-5 [scrollbar-gutter:stable]">
            <form class="space-y-4" @submit.prevent="runPreflight">
              <div class="grid gap-4 sm:grid-cols-2">
                <label class="block text-xs font-medium">
                  <span class="mb-1.5 block text-gray-700 dark:text-gray-200">Headscale 公网域名</span>
                  <input
                    v-model="form.domain"
                    type="text"
                    inputmode="url"
                    autocomplete="off"
                    spellcheck="false"
                    placeholder="mesh.example.com"
                    class="ui-input !min-h-0 h-8 w-full text-xs"
                    maxlength="253"
                  />
                </label>
                <div class="block text-xs font-medium">
                  <span class="mb-1.5 block text-gray-700 dark:text-gray-200">DNS 管理方式</span>
                  <SelectMenu
                    v-model="form.dns_provider"
                    :options="DNS_PROVIDER_OPTIONS"
                    aria-label="DNS 管理方式"
                    class="flex w-full"
                    width-class="w-full"
                  />
                </div>
              </div>
              <p class="text-xs text-gray-500 dark:text-gray-400">只填纯域名，不要携带 https://、端口号或路径。</p>

              <div v-if="form.dns_provider === 'cloudflare'" class="rounded-lg border border-blue-200 bg-blue-50 p-3 text-xs leading-5 text-blue-900 dark:border-blue-500/25 dark:bg-blue-500/10 dark:text-blue-200">
                草稿阶段无需提交 Token。正式启用时仅接受该 Zone 的 <b>Zone Read + DNS Edit</b> 最小权限 Token，且记录固定为 <b>DNS only（灰云）</b>。
              </div>

              <div class="flex flex-wrap gap-2">
                <button type="submit" class="ui-primary-button !min-h-0 h-8 px-3.5 text-xs" :disabled="!canSave">
                  <RefreshOutline class="h-3.5 w-3.5" :class="checking ? 'animate-spin' : ''" />
                  {{ checking ? '正在真实检查…' : '检查 DNS 与 443' }}
                </button>
                <button type="button" class="ui-button !min-h-0 h-8 px-3.5 text-xs" :disabled="!canSave" @click="saveDraft">
                  <SaveOutline class="h-3.5 w-3.5" />{{ saving ? '正在保存…' : '保存草稿' }}
                </button>
              </div>
            </form>

            <div class="border-t border-gray-200 pt-4 dark:border-white/10">
              <h3 class="mb-2.5 text-xs font-semibold text-gray-700 dark:text-gray-300">环境预检核验项</h3>
              <div v-if="!shownChecks.length" class="rounded-md border border-dashed border-gray-200 py-8 text-center text-xs text-gray-500 dark:border-white/10">
                填写域名后点击「检查 DNS 与 443」生成实时核验报告。
              </div>
              <div v-else class="grid gap-2.5 sm:grid-cols-2">
                <article v-for="check in shownChecks" :key="check.key" class="rounded-lg border p-3" :class="checkClasses(check)">
                  <div class="flex items-center gap-2">
                    <component :is="checkIcon(check)" class="h-4 w-4 shrink-0" />
                    <h4 class="text-xs font-bold">{{ check.label }}</h4>
                  </div>
                  <p class="mt-1.5 text-xs leading-5 opacity-90">{{ check.detail }}</p>
                </article>
              </div>
            </div>
          </div>
        </section>

        <aside class="ui-panel flex flex-col overflow-hidden">
          <div class="flex min-h-14 shrink-0 items-center border-b border-gray-200 px-5 dark:border-white/10">
            <div>
              <h2 class="text-sm font-semibold text-gray-950 dark:text-white">运行门禁与安全切换步骤</h2>
              <p class="text-xs text-gray-500">任何一步未读回一致都会立即阻断切换</p>
            </div>
          </div>

          <div class="min-h-0 flex-1 space-y-4 overflow-y-auto p-5 text-xs [scrollbar-gutter:stable]">
            <div class="ui-subpanel p-3.5">
              <p class="flex items-center gap-1.5 font-semibold text-gray-950 dark:text-white">
                <CloudOutline class="h-4 w-4 text-blue-600 dark:text-blue-400" />当前运行登录地址
              </p>
              <p class="mt-1.5 break-all font-medium text-gray-800 dark:text-gray-200">{{ status?.runtime_login_url || '尚未从运行配置读取到地址' }}</p>
            </div>

            <div v-if="(status?.activation_blockers || []).length" class="ui-subpanel p-3.5">
              <p class="flex items-center gap-1.5 font-semibold text-gray-950 dark:text-white">
                <LockClosedOutline class="h-4 w-4 text-amber-600 dark:text-amber-400" />启用前待解除门禁
              </p>
              <ul class="mt-2 space-y-1.5 leading-5 text-gray-600 dark:text-gray-300">
                <li v-for="blocker in status.activation_blockers" :key="blocker" class="flex gap-2">
                  <span class="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500"></span>
                  <span>{{ blocker }}</span>
                </li>
              </ul>
            </div>

            <div class="space-y-2">
              <p class="font-semibold text-gray-700 dark:text-gray-300">四段零中断切换准则</p>
              <div class="ui-subpanel p-3"><b class="text-gray-950 dark:text-white">1. 创建 DNS + 证书</b><p class="mt-0.5 text-gray-500">仅操作选定 Zone 与固定模板</p></div>
              <div class="ui-subpanel p-3"><b class="text-gray-950 dark:text-white">2. 单节点试跑</b><p class="mt-0.5 text-gray-500">先验证登录、直连与 DERP 回退</p></div>
              <div class="ui-subpanel p-3"><b class="text-gray-950 dark:text-white">3. 逐台平滑迁移</b><p class="mt-0.5 text-gray-500">旧地址保留至全部节点通过核验</p></div>
            </div>
          </div>

          <footer class="flex h-12 shrink-0 items-center justify-end border-t border-gray-200 px-4 dark:border-white/10">
            <button type="button" class="ui-primary-button !min-h-0 h-8 px-3 text-xs" @click="activeTab = 'activation'">
              前往 DNS 授权与激活
            </button>
          </footer>
        </aside>
      </div>

      <!-- ==================== TAB 2: CLOUDFLARE AUTH & ACTIVATION ==================== -->
      <div v-else class="min-h-0 flex-1 space-y-4 overflow-y-auto [scrollbar-gutter:stable]">
        <section v-if="form.dns_provider === 'cloudflare'" class="ui-panel p-5">
          <div class="mb-4 flex flex-wrap items-center justify-between gap-2 border-b border-gray-200 pb-3.5 dark:border-white/10">
            <div>
              <h2 class="flex items-center gap-2 text-sm font-semibold text-gray-950 dark:text-white">
                <LockClosedOutline class="h-4 w-4 text-blue-600 dark:text-blue-400" />Cloudflare 最小权限授权
              </h2>
              <p class="mt-0.5 text-xs text-gray-500">Token 仅提交一次，验证 Zone 后加密入库，永不回显。</p>
            </div>
            <span v-if="status?.credential_configured" class="ui-status border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300">
              已保存 {{ status.credential_hint }}
            </span>
          </div>

          <div v-if="!status?.desired_domain" class="rounded-lg border border-blue-200 bg-blue-50 p-3.5 text-xs text-blue-900 dark:border-blue-500/25 dark:bg-blue-500/10 dark:text-blue-200">
            请先在「域名草稿与预检」页签保存期望域名草稿，Token 将自动与该域名所属 Cloudflare Zone 绑定校验。
          </div>
          <form v-else class="space-y-3.5" @submit.prevent="saveToken">
            <p class="text-xs text-gray-500">{{ { idle: '本页尚未提交新 Token', local_blocked: '尚未发送到服务器', verifying: '正在连接 Cloudflare 官方接口验证…', rejected: '验证未通过，未保存', saved: '验证通过，已安全加密保存' }[tokenAttemptState] }}</p>
            <p v-if="tokenError" class="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-800 dark:border-red-500/25 dark:bg-red-500/10 dark:text-red-300">{{ tokenError }}</p>
            <p v-if="tokenSuccess" class="rounded-md border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-800 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-300">{{ tokenSuccess }}</p>
            <label class="block max-w-xl text-xs font-medium">
              <span class="mb-1.5 block text-gray-700 dark:text-gray-200">Cloudflare API Token</span>
              <span class="relative block">
                <input v-model="tokenForm.token" :type="showSecrets ? 'text' : 'password'" autocomplete="off" class="ui-input !min-h-0 h-8 w-full pr-10 text-xs" placeholder="在此粘贴最小权限 Token" />
                <button type="button" class="absolute inset-y-0 right-0 flex w-9 items-center justify-center text-gray-500" aria-label="显示或隐藏令牌" @click="showSecrets = !showSecrets">
                  <component :is="showSecrets ? EyeOffOutline : EyeOutline" class="h-4 w-4" />
                </button>
              </span>
            </label>
            <button type="submit" class="ui-primary-button !min-h-0 h-8 px-3.5 text-xs" :disabled="tokenBusy || !tokenForm.token">
              <LockClosedOutline class="h-3.5 w-3.5" />{{ tokenBusy ? '验证并加密中…' : '验证并安全保存' }}
            </button>
          </form>
        </section>

        <div v-if="status?.credential_configured" class="grid gap-4 lg:grid-cols-2">
          <section class="ui-panel p-5">
            <div class="mb-3.5 flex items-center justify-between border-b border-gray-200 pb-3 dark:border-white/10">
              <div>
                <h2 class="text-sm font-semibold text-gray-950 dark:text-white">系统直接控制 DNS</h2>
                <p class="mt-0.5 text-xs text-gray-500">强制写入 DNS-only A 记录并立即读回确认。</p>
              </div>
              <button type="button" class="ui-button !min-h-0 h-8 px-2.5 text-xs" :disabled="dnsControlBusy" @click="refreshDnsControl">
                <RefreshOutline class="h-3.5 w-3.5" />刷新计划
              </button>
            </div>
            <p v-if="dnsControlError" class="mb-3 rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-800 dark:border-red-500/25 dark:bg-red-500/10 dark:text-red-300">{{ dnsControlError }}</p>
            <div v-if="dnsControl.plan" class="grid gap-2.5 sm:grid-cols-3">
              <div class="ui-subpanel p-3"><p class="text-xs text-gray-500">域名记录</p><p class="mt-1 break-all text-xs font-bold">{{ dnsControl.plan.domain }}</p></div>
              <div class="ui-subpanel p-3"><p class="text-xs text-gray-500">目标地址</p><p class="mt-1 text-xs font-bold">{{ dnsControl.plan.desired_content }}</p></div>
              <div class="ui-subpanel p-3"><p class="text-xs text-gray-500">计划动作</p><p class="mt-1 text-xs font-bold">{{ { create: '创建 A 记录', update: '修正 A 记录', none: '已经一致', reconciliation_required: '需要人工处理' }[dnsControl.plan.action] }}</p></div>
            </div>
            <div v-if="dnsControl.plan && dnsControl.plan.action !== 'none'" class="mt-3 rounded-lg border border-amber-200 bg-amber-50 p-3.5 text-xs dark:border-amber-500/25 dark:bg-amber-500/10">
              <p class="font-semibold text-amber-950 dark:text-amber-200">需要写入或修正 Cloudflare A 记录</p>
              <button type="button" class="ui-primary-button mt-2.5 !min-h-0 h-8 px-3 text-xs" :disabled="dnsControlBusy" @click="applyDnsNow">立即写入并读回</button>
            </div>
            <div v-if="dnsControl.mutations.length" class="mt-4 space-y-2 border-t border-gray-200 pt-3.5 dark:border-white/10">
              <p class="text-xs font-semibold text-gray-600 dark:text-gray-300">最近 DNS 操作记录</p>
              <div v-for="m in dnsControl.mutations.slice(0, 4)" :key="m.mutation_id" class="ui-subpanel flex items-center justify-between gap-2 p-2.5 text-xs">
                <div class="min-w-0">
                  <p class="truncate font-semibold">{{ m.mutation_id }}</p>
                  <p class="truncate text-[11px] text-gray-500">{{ m.domain }} → {{ m.desired_content }} · 尝试 {{ m.attempts }} 次</p>
                </div>
                <button
                  v-if="['pending', 'provider_applied', 'reconciliation_required'].includes(m.state)"
                  type="button"
                  class="ui-button !min-h-0 h-7 shrink-0 px-2.5 text-xs"
                  :disabled="dnsControlBusy"
                  @click="reconcileDnsMutation(m.mutation_id)"
                >
                  {{ dnsReconcileBusyId === m.mutation_id ? '读回中…' : '重新读回' }}
                </button>
              </div>
            </div>
          </section>

          <section class="ui-panel p-5">
            <div class="mb-3.5 border-b border-gray-200 pb-3 dark:border-white/10">
              <h2 class="flex items-center gap-2 text-sm font-semibold text-gray-950 dark:text-white">
                <CheckmarkCircleOutline class="h-4 w-4 text-emerald-600 dark:text-emerald-400" />三段权威核验并激活域名
              </h2>
              <p class="mt-0.5 text-xs text-gray-500">按 DNS-only → TLS SNI → Headscale 认证接口顺序读回。</p>
            </div>
            <p v-if="activationError" class="mb-3 rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-800 dark:border-red-500/25 dark:bg-red-500/10 dark:text-red-300">{{ activationError }}</p>
            <div v-if="status?.activation" class="mb-3 grid gap-2.5 sm:grid-cols-3">
              <div class="ui-subpanel p-3"><p class="text-xs text-gray-500">操作编号</p><p class="mt-1 truncate text-xs font-bold">{{ status.activation.activation_id }}</p></div>
              <div class="ui-subpanel p-3"><p class="text-xs text-gray-500">检查点</p><p class="mt-1 text-xs font-bold">{{ status.activation.state }} · {{ status.activation.stage }}</p></div>
              <div class="ui-subpanel p-3"><p class="text-xs text-gray-500">错误码</p><p class="mt-1 text-xs font-bold">{{ status.activation.error_code || '无' }}</p></div>
            </div>
            <div v-if="status?.state === 'active'" class="rounded-lg border border-emerald-200 bg-emerald-50 p-3.5 text-xs text-emerald-900 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-300">
              域名已完成三段权威读回并正式生效。
            </div>
            <div v-else-if="dnsControl.plan?.action !== 'none'" class="rounded-lg border border-amber-200 bg-amber-50 p-3.5 text-xs text-amber-900 dark:border-amber-500/25 dark:bg-amber-500/10 dark:text-amber-200">
              请先在左侧将 Cloudflare DNS 计划更新至「已经一致」，随后即可执行激活核验。
            </div>
            <div v-else class="rounded-lg border border-blue-200 bg-blue-50 p-3.5 text-xs dark:border-blue-500/25 dark:bg-blue-500/10">
              <p class="font-semibold text-blue-950 dark:text-blue-200">准备就绪，可执行三段链路验证</p>
              <button
                v-if="status?.activation?.state === 'reconciliation_required'"
                type="button"
                class="ui-primary-button mt-2.5 !min-h-0 h-8 px-3.5 text-xs"
                :disabled="!canActivate"
                @click="reconcileDomainActivation"
              >
                {{ activationBusy ? '重新读回中…' : '重试对账激活' }}
              </button>
              <button
                v-else
                type="button"
                class="ui-primary-button mt-2.5 !min-h-0 h-8 px-3.5 text-xs"
                :disabled="!canActivate"
                @click="activateDomainNow"
              >
                <LockClosedOutline class="h-3.5 w-3.5" />{{ activationBusy ? '逐项验证中…' : '立即验证并激活' }}
              </button>
            </div>
          </section>
        </div>
      </div>
    </main>

    <div
      v-if="toast"
      role="status"
      class="fixed bottom-20 right-6 z-[85] flex items-center gap-2 rounded-lg border border-emerald-200 bg-white px-3.5 py-2.5 text-xs font-medium text-emerald-700 shadow-lg dark:border-emerald-500/30 dark:bg-[#151d1b] dark:text-emerald-300"
    >
      <CheckmarkCircleOutline class="h-4 w-4 shrink-0" />
      <span>{{ toast }}</span>
      <button type="button" class="ml-1 opacity-60 hover:opacity-100" aria-label="关闭通知" @click="toast = null">
        <CloseOutline class="h-3.5 w-3.5" />
      </button>
    </div>
  </div>
</template>
