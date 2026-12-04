<template>
  <div
    class="macos-lockscreen relative min-h-screen w-full overflow-hidden select-none text-white flex flex-col justify-between"
    :data-wallpaper="wallpaper"
  >
    <!-- Pure-CSS macOS Sonoma / Sequoia atmospheric wallpaper layers (zero external assets, strict CSP safe) -->
    <div class="lock-wallpaper" aria-hidden="true">
      <div class="lock-orb lock-orb-a"></div>
      <div class="lock-orb lock-orb-b"></div>
      <div class="lock-orb lock-orb-c"></div>
      <div class="lock-horizon"></div>
      <div class="lock-vignette"></div>
    </div>

    <!-- Top macOS translucent menu bar -->
    <header class="lock-menubar relative z-20 flex h-9 w-full items-center justify-between px-4 sm:px-6 text-xs font-medium text-white/90">
      <div class="flex items-center gap-2.5 min-w-0">
        <span class="inline-flex h-4 w-4 items-center justify-center rounded-full bg-white/15 ring-1 ring-white/25">
          <LockClosedOutline class="h-2.5 w-2.5 text-white" />
        </span>
        <span class="tracking-wide font-semibold truncate">VPSAggregation</span>
        <span class="hidden sm:inline text-white/45">·</span>
        <span class="hidden sm:inline text-white/65 truncate">控制面安全锁屏</span>
      </div>

      <div class="flex items-center gap-2 sm:gap-3 shrink-0">
        <button
          type="button"
          class="menubar-pill inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] text-white/85 transition hover:bg-white/15 focus-visible:outline-white/70"
          :title="`切换锁屏壁纸（当前：${wallpaperLabel}）`"
          @click="cycleWallpaper"
        >
          <ColorPaletteOutline class="h-3.5 w-3.5 text-white/80" />
          <span class="hidden sm:inline">{{ wallpaperLabel }}</span>
        </button>

        <span
          class="hidden md:inline-flex items-center gap-1.5 rounded-full bg-white/10 px-2.5 py-1 text-[11px] text-white/80 ring-1 ring-white/15"
          :title="secureOriginLabel"
        >
          <ShieldCheckmarkOutline class="h-3.5 w-3.5 text-emerald-300" />
          <span class="max-w-[160px] truncate">{{ hostLabel }}</span>
        </span>

        <span
          class="inline-flex items-center gap-1.5 rounded-full bg-white/10 px-2.5 py-1 text-[11px] text-white/85 ring-1 ring-white/15"
          role="status"
          aria-live="polite"
        >
          <span class="h-1.5 w-1.5 rounded-full" :class="statusDotClass"></span>
          <span>{{ statusText }}</span>
        </span>
      </div>
    </header>

    <!-- Main lock screen canvas: macOS Sonoma/Sequoia upper clock + lower unlock cluster -->
    <main class="relative z-10 flex flex-1 flex-col items-center justify-between px-4 py-8 sm:py-12">
      <!-- Upper clock block -->
      <section class="mt-2 sm:mt-4 flex flex-col items-center text-center" aria-label="系统时钟">
        <p class="text-base sm:text-xl font-medium tracking-wide text-white/90 drop-shadow-[0_2px_10px_rgba(0,0,0,0.35)]">
          {{ dateDisplay }}
        </p>
        <time
          :datetime="isoTime"
          class="lock-clock mt-1 text-[68px] sm:text-[94px] font-semibold leading-none tracking-[-0.03em] text-white/92"
        >
          {{ timeDisplay }}
        </time>
      </section>

      <!-- Lower unlock cluster -->
      <section class="mb-2 sm:mb-4 flex w-full max-w-[320px] flex-col items-center">
        <!-- Frosted glass avatar emblem (never displays or leaks real administrator username) -->
        <div
          class="lock-avatar relative flex h-20 w-20 items-center justify-center rounded-full shadow-[0_14px_40px_rgba(0,0,0,0.42)] ring-1 ring-white/30"
          aria-hidden="true"
        >
          <div class="lock-avatar-inner flex h-[70px] w-[70px] items-center justify-center rounded-full">
            <ShieldCheckmarkOutline v-if="initialized" class="h-8 w-8 text-white/95 drop-shadow" />
            <KeyOutline v-else class="h-8 w-8 text-white/95 drop-shadow" />
          </div>
        </div>

        <h1 class="mt-3.5 text-lg font-semibold tracking-wide text-white drop-shadow-[0_2px_8px_rgba(0,0,0,0.45)]">
          {{ initialized ? 'VPSAggregation 管理员' : '初始化管理员账号' }}
        </h1>
        <p class="mt-1 text-center text-xs text-white/70">
          {{ initialized ? '输入管理员凭据以解锁控制台' : '首次启动，请创建唯一的管理员账号与强密码' }}
        </p>

        <!-- Checking backend auth status -->
        <div
          v-if="loadingStatus"
          class="mt-6 flex items-center gap-2 rounded-full bg-white/12 px-4 py-2 text-xs text-white/85 backdrop-blur-2xl ring-1 ring-white/20"
        >
          <span class="lock-spinner h-3.5 w-3.5 rounded-full border-2 border-white/30 border-t-white"></span>
          <span>正在验证控制面状态…</span>
        </div>

        <!-- Status load error with retry -->
        <div
          v-else-if="statusOffline"
          class="mt-6 flex w-full flex-col items-center gap-3"
        >
          <p class="w-full rounded-2xl border border-red-300/30 bg-red-950/45 px-4 py-2.5 text-center text-xs text-red-100 backdrop-blur-2xl">
            {{ errorMessage || '无法连接控制面，请稍后重试。' }}
          </p>
          <button
            type="button"
            class="inline-flex items-center gap-1.5 rounded-full bg-white/18 px-4 py-2 text-xs font-medium text-white backdrop-blur-2xl ring-1 ring-white/25 transition hover:bg-white/25"
            @click="loadStatus"
          >
            <RefreshOutline class="h-3.5 w-3.5" />
            <span>重新连接</span>
          </button>
        </div>

        <!-- macOS pill unlock form -->
        <form
          v-else
          class="mt-5 w-full space-y-2.5"
          :class="{ 'macos-shake': shaking }"
          novalidate
          @submit.prevent="submit"
        >
          <!-- Username pill (strict anti-enumeration: never prefilled with real account) -->
          <div class="lock-pill-wrap relative flex items-center">
            <PersonOutline class="pointer-events-none absolute left-3.5 h-4 w-4 text-white/65" />
            <input
              ref="usernameInputRef"
              v-model.trim="username"
              type="text"
              name="username"
              autocomplete="username"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
              maxlength="64"
              required
              :disabled="formLocked"
              aria-label="管理员用户名"
              class="lock-pill w-full rounded-full py-2.5 pl-10 pr-4 text-sm text-white placeholder:text-white/55 focus:outline-none"
              placeholder="管理员账号"
              @keydown.enter.prevent="focusPassword"
            />
          </div>

          <!-- Password pill with CapsLock indicator, visibility toggle & inline macOS unlock arrow -->
          <div class="lock-pill-wrap relative flex items-center">
            <LockClosedOutline class="pointer-events-none absolute left-3.5 h-4 w-4 text-white/65" />
            <input
              ref="passwordInputRef"
              v-model="password"
              :type="showPassword ? 'text' : 'password'"
              name="password"
              :autocomplete="initialized ? 'current-password' : 'new-password'"
              maxlength="128"
              required
              :disabled="formLocked"
              aria-label="管理员密码"
              class="lock-pill w-full rounded-full py-2.5 pl-10 text-sm text-white placeholder:text-white/55 focus:outline-none"
              :class="
                initialized
                  ? (capsLockOn ? 'pr-28' : 'pr-20')
                  : (capsLockOn ? 'pr-20' : 'pr-11')
              "
              :placeholder="initialized ? '输入密码' : '设置密码（至少 8 位）'"
              @keyup="detectCapsLock"
              @keydown="detectCapsLock"
            />

            <div class="absolute right-1.5 flex items-center gap-1">
              <span
                v-if="capsLockOn"
                class="inline-flex h-6 w-6 items-center justify-center rounded-full bg-amber-400/25 text-[10px] font-bold text-amber-200 ring-1 ring-amber-300/40"
                title="大写锁定（Caps Lock）已开启"
                aria-label="大写锁定已开启"
              >
                ⇪
              </span>

              <button
                type="button"
                tabindex="-1"
                class="inline-flex h-7 w-7 items-center justify-center rounded-full text-white/70 transition hover:bg-white/15 hover:text-white"
                :aria-label="showPassword ? '隐藏密码' : '显示密码'"
                @click="showPassword = !showPassword"
              >
                <EyeOffOutline v-if="showPassword" class="h-4 w-4" />
                <EyeOutline v-else class="h-4 w-4" />
              </button>

              <!-- Classic macOS circular inline submit arrow (login mode) -->
              <button
                v-if="initialized"
                type="submit"
                :disabled="formLocked || !canSubmit"
                aria-label="解锁登录"
                class="lock-submit-circle inline-flex h-7 w-7 items-center justify-center rounded-full text-white transition"
              >
                <span
                  v-if="submitting"
                  class="lock-spinner h-3.5 w-3.5 rounded-full border-2 border-white/35 border-t-white"
                ></span>
                <ArrowForwardOutline v-else class="h-4 w-4" />
              </button>
            </div>
          </div>

          <!-- Confirm password pill (first-run initialize mode only) -->
          <div v-if="!initialized" class="lock-pill-wrap relative flex items-center">
            <KeyOutline class="pointer-events-none absolute left-3.5 h-4 w-4 text-white/65" />
            <input
              v-model="confirmPassword"
              :type="showPassword ? 'text' : 'password'"
              name="confirm_password"
              autocomplete="new-password"
              maxlength="128"
              required
              :disabled="formLocked"
              aria-label="确认密码"
              class="lock-pill w-full rounded-full py-2.5 pl-10 pr-4 text-sm text-white placeholder:text-white/55 focus:outline-none"
              placeholder="再次输入密码"
              @keyup="detectCapsLock"
            />
          </div>

          <!-- Primary submit pill for first-run setup mode -->
          <button
            v-if="!initialized"
            type="submit"
            :disabled="formLocked || !canSubmit"
            class="mt-1 inline-flex w-full items-center justify-center gap-2 rounded-full bg-white/22 px-4 py-2.5 text-sm font-medium text-white backdrop-blur-2xl ring-1 ring-white/30 transition hover:bg-white/30 disabled:opacity-45"
          >
            <span
              v-if="submitting"
              class="lock-spinner h-3.5 w-3.5 rounded-full border-2 border-white/35 border-t-white"
            ></span>
            <span>{{ submitting ? '正在初始化…' : '创建管理员并解锁' }}</span>
          </button>

          <!-- Rate-limit countdown banner -->
          <div
            v-if="lockoutSeconds > 0"
            class="rounded-2xl border border-amber-300/35 bg-amber-950/50 px-3.5 py-2 text-center text-xs text-amber-100 backdrop-blur-2xl"
            role="alert"
          >
            登录尝试过于频繁，已触发防爆破保护，请 {{ formattedLockout }} 后再试。
          </div>

          <!-- Uniform error pill -->
          <p
            v-else-if="errorMessage"
            class="rounded-2xl border border-rose-300/30 bg-rose-950/50 px-3.5 py-2 text-center text-xs text-rose-100 backdrop-blur-2xl"
            role="alert"
          >
            {{ errorMessage }}
          </p>
        </form>
      </section>
    </main>

    <!-- Bottom minimal macOS lock screen security footer -->
    <footer class="relative z-10 flex flex-col items-center justify-center gap-1 pb-5 pt-2 px-4 text-center text-[11px] text-white/55">
      <p class="flex flex-wrap items-center justify-center gap-x-2 gap-y-1">
        <span>TLS 加密会话</span>
        <span aria-hidden="true">·</span>
        <span>Argon2id 凭据校验</span>
        <span aria-hidden="true">·</span>
        <span>Redis + 边缘多层防爆破</span>
      </p>
      <p class="text-white/40">
        {{ initialized ? '按 Enter 键快速解锁' : '初始化完成后将自动进入控制面' }}
      </p>
    </footer>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowForwardOutline,
  ColorPaletteOutline,
  EyeOffOutline,
  EyeOutline,
  KeyOutline,
  LockClosedOutline,
  PersonOutline,
  RefreshOutline,
  ShieldCheckmarkOutline,
} from '@vicons/ionicons5'
import { getAdminAuthStatus, initializeAdmin, loginAdmin } from '@/api/auth'
import { sanitizeRedirectPath } from '@/utils/safeRedirect'

const WALLPAPERS = Object.freeze([
  { id: 'sequoia', label: '红杉极光' },
  { id: 'sonoma', label: '索诺玛暮色' },
  { id: 'midnight', label: '午夜深海' },
])
const WALLPAPER_STORAGE_KEY = 'vpsagg_lock_wallpaper'

const route = useRoute()
const router = useRouter()

const loadingStatus = ref(true)
const statusOffline = ref(false)
const initialized = ref(true)
const username = ref('')
const password = ref('')
const confirmPassword = ref('')
const showPassword = ref(false)
const capsLockOn = ref(false)
const submitting = ref(false)
const shaking = ref(false)
const errorMessage = ref('')
const lockoutSeconds = ref(0)
const now = ref(new Date())

const usernameInputRef = ref(null)
const passwordInputRef = ref(null)

let clockTimer = null
let lockoutTimer = null
let shakeTimer = null

function loadInitialWallpaper() {
  try {
    const saved = window.localStorage.getItem(WALLPAPER_STORAGE_KEY)
    if (WALLPAPERS.some((item) => item.id === saved)) {
      return saved
    }
  } catch {
    // Ignore storage access errors in private browsing modes.
  }
  return WALLPAPERS[0].id
}

const wallpaper = ref(loadInitialWallpaper())

const wallpaperLabel = computed(
  () => WALLPAPERS.find((item) => item.id === wallpaper.value)?.label || WALLPAPERS[0].label,
)

function cycleWallpaper() {
  const index = WALLPAPERS.findIndex((item) => item.id === wallpaper.value)
  const next = WALLPAPERS[(index + 1) % WALLPAPERS.length]
  wallpaper.value = next.id
  try {
    window.localStorage.setItem(WALLPAPER_STORAGE_KEY, next.id)
  } catch {
    // Ignore storage write errors.
  }
}

const hostLabel = computed(() => {
  if (typeof window === 'undefined') return 'vps.fogidc.com'
  return window.location.host || 'vps.fogidc.com'
})

const secureOriginLabel = computed(() => {
  if (typeof window === 'undefined') return 'HTTPS 安全连接'
  return window.location.protocol === 'https:' ? 'HTTPS 加密连接' : '本地连接'
})

const statusText = computed(() => {
  if (loadingStatus.value) return '检查中'
  if (statusOffline.value) return '连接异常'
  return '安全在线'
})

const statusDotClass = computed(() => {
  if (loadingStatus.value) return 'bg-amber-300 animate-pulse'
  if (statusOffline.value) return 'bg-rose-400'
  return 'bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.75)]'
})

const dateDisplay = computed(() => {
  const d = now.value
  const weekdays = ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六']
  return `${d.getMonth() + 1}月${d.getDate()}日 ${weekdays[d.getDay()]}`
})

const timeDisplay = computed(() => {
  const d = now.value
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  return `${hh}:${mm}`
})

const isoTime = computed(() => now.value.toISOString())

const formLocked = computed(() => submitting.value || lockoutSeconds.value > 0)

const canSubmit = computed(() => {
  if (!username.value || !password.value) return false
  if (!initialized.value && !confirmPassword.value) return false
  return true
})

const formattedLockout = computed(() => {
  const total = Math.max(0, lockoutSeconds.value)
  const mins = Math.floor(total / 60)
  const secs = total % 60
  if (mins > 0) return `${mins} 分 ${secs} 秒`
  return `${secs} 秒`
})

function startLockoutCountdown(seconds) {
  const clamped = Math.max(1, Math.min(Number.parseInt(String(seconds), 10) || 60, 3600))
  lockoutSeconds.value = clamped
  if (lockoutTimer) clearInterval(lockoutTimer)
  lockoutTimer = setInterval(() => {
    if (lockoutSeconds.value <= 1) {
      lockoutSeconds.value = 0
      clearInterval(lockoutTimer)
      lockoutTimer = null
    } else {
      lockoutSeconds.value -= 1
    }
  }, 1000)
}

function triggerShake() {
  shaking.value = false
  if (shakeTimer) clearTimeout(shakeTimer)
  requestAnimationFrame(() => {
    shaking.value = true
    shakeTimer = setTimeout(() => {
      shaking.value = false
    }, 460)
  })
}

function detectCapsLock(event) {
  if (typeof event?.getModifierState === 'function') {
    capsLockOn.value = Boolean(event.getModifierState('CapsLock'))
  }
}

function focusPassword() {
  if (username.value) {
    passwordInputRef.value?.focus()
  }
}

function hasControlChars(value) {
  return /[\u0000-\u001f\u007f]/.test(value)
}

async function loadStatus() {
  loadingStatus.value = true
  statusOffline.value = false
  errorMessage.value = ''
  try {
    const status = await getAdminAuthStatus()
    initialized.value = Boolean(status?.initialized)
    loadingStatus.value = false
    // Strict anti-enumeration: never prefill username from unauthenticated status endpoint.
    await nextTick()
    usernameInputRef.value?.focus()
  } catch {
    statusOffline.value = true
    errorMessage.value = '无法连接控制面，请检查网络或服务状态。'
  } finally {
    loadingStatus.value = false
  }
}

async function submit() {
  if (formLocked.value) return
  errorMessage.value = ''

  if (!username.value || !password.value) {
    errorMessage.value = '请输入管理员账号与密码。'
    triggerShake()
    return
  }

  if (hasControlChars(username.value) || hasControlChars(password.value)) {
    errorMessage.value = '输入包含非法控制字符，请检查后重试。'
    triggerShake()
    return
  }

  if (!initialized.value) {
    if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]{2,63}$/.test(username.value)) {
      errorMessage.value = '用户名需为 3–64 位，仅支持字母、数字、点、下划线和连字符。'
      triggerShake()
      return
    }
    if (password.value.length < 8) {
      errorMessage.value = '管理员密码长度至少为 8 位字符。'
      triggerShake()
      return
    }
    if (password.value !== confirmPassword.value) {
      errorMessage.value = '两次输入的密码不一致。'
      triggerShake()
      return
    }
  }

  submitting.value = true
  try {
    if (initialized.value) {
      await loginAdmin({ username: username.value, password: password.value })
    } else {
      await initializeAdmin({ username: username.value, password: password.value })
    }
    password.value = ''
    confirmPassword.value = ''
    await router.replace(sanitizeRedirectPath(route.query.redirect))
  } catch (err) {
    const status = err?.response?.status
    password.value = ''
    if (status === 429) {
      const retryHeader = err?.response?.headers?.['retry-after']
      startLockoutCountdown(retryHeader || 60)
      triggerShake()
    } else if (status === 401) {
      errorMessage.value = '管理员账号或密码不正确。'
      triggerShake()
      await nextTick()
      passwordInputRef.value?.focus()
    } else if (status === 409) {
      initialized.value = true
      confirmPassword.value = ''
      errorMessage.value = '管理员账号已完成初始化，请直接登录。'
    } else if (status === 422) {
      errorMessage.value = '输入格式不符合安全校验要求，请检查后重试。'
      triggerShake()
    } else {
      errorMessage.value = '控制面暂时不可用，请稍后重试。'
      triggerShake()
    }
  } finally {
    submitting.value = false
  }
}

onMounted(() => {
  clockTimer = setInterval(() => {
    now.value = new Date()
  }, 1000)
  void loadStatus()
})

onBeforeUnmount(() => {
  if (clockTimer) clearInterval(clockTimer)
  if (lockoutTimer) clearInterval(lockoutTimer)
  if (shakeTimer) clearTimeout(shakeTimer)
})
</script>

<style scoped>
.macos-lockscreen {
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", "PingFang SC", Inter, "Segoe UI", system-ui, sans-serif;
  background-color: #090d16;
}

.lock-wallpaper {
  position: absolute;
  inset: 0;
  overflow: hidden;
  z-index: 0;
  transition: background 0.6s ease;
}

/* Preset 1: macOS Sequoia Aurora */
.macos-lockscreen[data-wallpaper="sequoia"] .lock-wallpaper {
  background: linear-gradient(155deg, #06131f 0%, #0b2434 32%, #133b47 58%, #1d2a44 80%, #090d18 100%);
}
.macos-lockscreen[data-wallpaper="sequoia"] .lock-orb-a {
  background: radial-gradient(circle, rgba(45, 212, 191, 0.42) 0%, rgba(16, 185, 129, 0.16) 45%, transparent 72%);
}
.macos-lockscreen[data-wallpaper="sequoia"] .lock-orb-b {
  background: radial-gradient(circle, rgba(56, 189, 248, 0.36) 0%, rgba(99, 102, 241, 0.18) 48%, transparent 74%);
}
.macos-lockscreen[data-wallpaper="sequoia"] .lock-orb-c {
  background: radial-gradient(circle, rgba(244, 114, 182, 0.22) 0%, rgba(251, 146, 60, 0.12) 44%, transparent 72%);
}

/* Preset 2: macOS Sonoma Twilight */
.macos-lockscreen[data-wallpaper="sonoma"] .lock-wallpaper {
  background: linear-gradient(155deg, #160c1f 0%, #2d1436 30%, #4b1d3f 56%, #2b1e3f 82%, #0e0b16 100%);
}
.macos-lockscreen[data-wallpaper="sonoma"] .lock-orb-a {
  background: radial-gradient(circle, rgba(251, 146, 60, 0.42) 0%, rgba(244, 63, 94, 0.2) 45%, transparent 72%);
}
.macos-lockscreen[data-wallpaper="sonoma"] .lock-orb-b {
  background: radial-gradient(circle, rgba(168, 85, 247, 0.4) 0%, rgba(99, 102, 241, 0.16) 48%, transparent 74%);
}
.macos-lockscreen[data-wallpaper="sonoma"] .lock-orb-c {
  background: radial-gradient(circle, rgba(56, 189, 248, 0.24) 0%, rgba(45, 212, 191, 0.1) 46%, transparent 72%);
}

/* Preset 3: Midnight Ocean */
.macos-lockscreen[data-wallpaper="midnight"] .lock-wallpaper {
  background: linear-gradient(155deg, #050a14 0%, #0a1930 34%, #102a4c 62%, #09172a 85%, #04070e 100%);
}
.macos-lockscreen[data-wallpaper="midnight"] .lock-orb-a {
  background: radial-gradient(circle, rgba(59, 130, 246, 0.42) 0%, rgba(37, 99, 235, 0.16) 46%, transparent 72%);
}
.macos-lockscreen[data-wallpaper="midnight"] .lock-orb-b {
  background: radial-gradient(circle, rgba(14, 165, 233, 0.34) 0%, rgba(6, 182, 212, 0.14) 48%, transparent 74%);
}
.macos-lockscreen[data-wallpaper="midnight"] .lock-orb-c {
  background: radial-gradient(circle, rgba(129, 140, 248, 0.26) 0%, rgba(79, 70, 229, 0.12) 45%, transparent 72%);
}

.lock-orb {
  position: absolute;
  border-radius: 9999px;
  filter: blur(64px);
  will-change: transform;
  animation: orb-drift 20s ease-in-out infinite alternate;
}

.lock-orb-a {
  width: 62vw;
  height: 62vw;
  max-width: 780px;
  max-height: 780px;
  top: -18%;
  left: -10%;
}

.lock-orb-b {
  width: 58vw;
  height: 58vw;
  max-width: 720px;
  max-height: 720px;
  top: 12%;
  right: -14%;
  animation-delay: -6s;
  animation-duration: 24s;
}

.lock-orb-c {
  width: 54vw;
  height: 54vw;
  max-width: 680px;
  max-height: 680px;
  bottom: -24%;
  left: 22%;
  animation-delay: -11s;
  animation-duration: 28s;
}

/* Soft alpine horizon silhouette curve inspired by macOS wallpapers */
.lock-horizon {
  position: absolute;
  inset-inline: -12%;
  bottom: -26%;
  height: 54%;
  border-radius: 50% 50% 0 0 / 38% 38% 0 0;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.08) 0%, rgba(6, 10, 18, 0.42) 38%, rgba(4, 7, 14, 0.72) 100%);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.12);
  filter: blur(1px);
}

.lock-vignette {
  position: absolute;
  inset: 0;
  background: radial-gradient(circle at 50% 42%, transparent 30%, rgba(3, 6, 12, 0.48) 100%);
}

.lock-menubar {
  background: rgba(10, 14, 24, 0.28);
  backdrop-filter: blur(22px) saturate(160%);
  -webkit-backdrop-filter: blur(22px) saturate(160%);
  border-bottom: 1px solid rgba(255, 255, 255, 0.09);
}

.lock-clock {
  font-variant-numeric: tabular-nums;
  text-shadow: 0 8px 34px rgba(0, 0, 0, 0.36);
}

.lock-avatar {
  background: linear-gradient(145deg, rgba(255, 255, 255, 0.28), rgba(255, 255, 255, 0.08));
  backdrop-filter: blur(24px) saturate(180%);
  -webkit-backdrop-filter: blur(24px) saturate(180%);
}

.lock-avatar-inner {
  background: linear-gradient(160deg, rgba(255, 255, 255, 0.22), rgba(15, 23, 42, 0.45));
  box-shadow: inset 0 1px 1px rgba(255, 255, 255, 0.4);
}

.lock-pill {
  background: rgba(255, 255, 255, 0.14);
  border: 1px solid rgba(255, 255, 255, 0.24);
  backdrop-filter: blur(26px) saturate(175%);
  -webkit-backdrop-filter: blur(26px) saturate(175%);
  box-shadow:
    0 8px 26px rgba(0, 0, 0, 0.25),
    inset 0 1px 0 rgba(255, 255, 255, 0.22);
  transition: background-color 0.18s ease, border-color 0.18s ease, box-shadow 0.18s ease;
}

.lock-pill:hover:not(:disabled) {
  background: rgba(255, 255, 255, 0.18);
  border-color: rgba(255, 255, 255, 0.32);
}

.lock-pill:focus {
  background: rgba(255, 255, 255, 0.21);
  border-color: rgba(255, 255, 255, 0.52);
  box-shadow:
    0 10px 30px rgba(0, 0, 0, 0.32),
    0 0 0 3px rgba(255, 255, 255, 0.16);
}

.lock-pill:disabled {
  opacity: 0.5;
}

/* Override browser autofill white background so pill keeps frosted macOS look */
.lock-pill:-webkit-autofill,
.lock-pill:-webkit-autofill:hover,
.lock-pill:-webkit-autofill:focus {
  -webkit-text-fill-color: #ffffff;
  caret-color: #ffffff;
  transition: background-color 9999s ease-out 0s;
}

.lock-submit-circle {
  background: rgba(255, 255, 255, 0.26);
  border: 1px solid rgba(255, 255, 255, 0.36);
}

.lock-submit-circle:hover:not(:disabled) {
  background: rgba(255, 255, 255, 0.38);
}

.lock-submit-circle:disabled {
  opacity: 0.38;
}

.lock-spinner {
  animation: spin 0.8s linear infinite;
}

.macos-shake {
  animation: macos-shake 0.42s cubic-bezier(0.36, 0.07, 0.19, 0.97) both;
}

@keyframes orb-drift {
  0% {
    transform: translate3d(0, 0, 0) scale(1);
  }
  100% {
    transform: translate3d(28px, -22px, 0) scale(1.07);
  }
}

@keyframes macos-shake {
  10%, 90% { transform: translate3d(-2px, 0, 0); }
  20%, 80% { transform: translate3d(5px, 0, 0); }
  30%, 50%, 70% { transform: translate3d(-7px, 0, 0); }
  40%, 60% { transform: translate3d(7px, 0, 0); }
}

@keyframes spin {
  to { transform: rotate(360deg); }
}

@media (prefers-reduced-motion: reduce) {
  .lock-orb,
  .macos-shake {
    animation: none;
  }
}
</style>
