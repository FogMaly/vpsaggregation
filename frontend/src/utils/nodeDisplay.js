const STATUS_META = Object.freeze({
  draft: {
    key: 'draft',
    label: '未安装',
    isOnline: false,
    badgeClass: 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/[0.05] dark:text-gray-300',
    dotClass: 'bg-gray-400',
  },
  pending: {
    key: 'pending',
    label: '待审批',
    isOnline: false,
    badgeClass: 'border-sky-200 bg-sky-50 text-sky-700 dark:border-sky-500/30 dark:bg-sky-500/10 dark:text-sky-300',
    dotClass: 'bg-sky-500',
  },
  online: {
    key: 'online',
    label: '在线',
    isOnline: true,
    badgeClass: 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300',
    dotClass: 'bg-emerald-500',
  },
  degraded: {
    key: 'degraded',
    label: '异常',
    isOnline: false,
    badgeClass: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300',
    dotClass: 'bg-amber-500',
  },
  offline: {
    key: 'offline',
    label: '离线',
    isOnline: false,
    badgeClass: 'border-red-200 bg-red-50 text-red-700 dark:border-red-500/30 dark:bg-red-500/10 dark:text-red-300',
    dotClass: 'bg-red-500',
  },
  disabled: {
    key: 'disabled',
    label: '已停用',
    isOnline: false,
    badgeClass: 'border-gray-200 bg-gray-100 text-gray-500 dark:border-white/15 dark:bg-white/[0.05] dark:text-gray-400',
    dotClass: 'bg-gray-400',
  },
  unknown: {
    key: 'unknown',
    label: '未知',
    isOnline: false,
    badgeClass: 'border-gray-200 bg-gray-100 text-gray-600 dark:border-white/15 dark:bg-white/[0.05] dark:text-gray-300',
    dotClass: 'bg-gray-400',
  },
})

const ONLINE_STATUSES = new Set(['healthy', 'enabled', 'active', 'online'])

export function getNodeStatusMeta(status, { hasHeartbeat = false } = {}) {
  const normalized = String(status || '').trim().toLowerCase()

  if (normalized === 'draft') {
    return hasHeartbeat ? STATUS_META.pending : STATUS_META.draft
  }
  if (ONLINE_STATUSES.has(normalized)) return STATUS_META.online
  if (normalized === 'degraded') return STATUS_META.degraded
  if (normalized === 'disabled') return STATUS_META.disabled
  if (normalized === 'offline' || normalized === 'down') return STATUS_META.offline
  if (normalized === 'draining') return STATUS_META.degraded
  return STATUS_META.unknown
}

function parseSemicolonKeyValues(rawText, target) {
  for (const segment of String(rawText || '').split(';')) {
    const separatorIndex = segment.indexOf('=')
    if (separatorIndex <= 0) continue
    const key = segment.slice(0, separatorIndex).trim()
    const value = segment.slice(separatorIndex + 1).trim()
    if (key) target[key] = value
  }
}

export function parseNodeTagMetadata(rawTags) {
  const metadata = {}
  const text = String(rawTags || '').trim()
  if (!text) return metadata

  if (text.startsWith('{') && text.endsWith('}')) {
    try {
      const parsed = JSON.parse(text)
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        if (typeof parsed.legacy_tags === 'string') {
          parseSemicolonKeyValues(parsed.legacy_tags, metadata)
        }
        for (const [key, value] of Object.entries(parsed)) {
          if (key === 'legacy_tags' || value === null || value === undefined) continue
          if (['string', 'number', 'boolean'].includes(typeof value)) {
            metadata[key] = String(value)
          }
        }
        return metadata
      }
    } catch {
      // Fall through to legacy semicolon key=value format
    }
  }

  parseSemicolonKeyValues(text, metadata)
  return metadata
}

export function formatApiError(error, fallback = '请求失败') {
  const detail = error?.response?.data?.detail
  if (Array.isArray(detail)) {
    return detail.map((item) => item?.msg).filter(Boolean).join('；') || fallback
  }
  if (typeof detail === 'string' && detail.trim()) return detail
  if (detail && typeof detail === 'object' && typeof detail.message === 'string' && detail.message.trim()) {
    return detail.message
  }
  return fallback
}

export function parseApiDate(value) {
  if (!value) return null
  const text = String(value).trim()
  if (!text) return null
  const date = new Date(/Z$|[+-]\d\d:?\d\d$/i.test(text) ? text : `${text}Z`)
  return Number.isNaN(date.getTime()) ? null : date
}

export function formatDateTime(value, fallback = '—') {
  const date = parseApiDate(value)
  return date ? date.toLocaleString('zh-CN', { hour12: false }) : fallback
}

export function formatTimeOnly(value, fallback = '—') {
  const date = parseApiDate(value)
  return date ? date.toLocaleTimeString('zh-CN', { hour12: false }) : fallback
}

export function formatUptime(seconds) {
  if (!seconds) return '—'
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  return days > 0 ? `${days} 天 ${hours} 小时` : `${hours} 小时`
}

export function formatLoad(nodeData) {
  if (!nodeData) return '—'
  const values = [nodeData.load1, nodeData.load5, nodeData.load15]
  if (values.every((value) => value === null || value === undefined)) return '—'
  return values.map((value) => Number(value || 0).toFixed(2)).join(' / ')
}

export function formatMemoryMb(mb) {
  if (!mb) return '—'
  return mb >= 1024 ? `${(mb / 1024).toFixed(mb >= 10240 ? 0 : 1)} GB` : `${Math.round(mb)} MB`
}

export function formatDiskGb(gb) {
  if (!gb) return '—'
  return gb >= 1024 ? `${(gb / 1024).toFixed(gb >= 10240 ? 0 : 1)} TB` : `${Number(gb).toFixed(gb >= 100 ? 0 : 1)} GB`
}

export async function copyToClipboard(value) {
  const text = String(value ?? '')
  if (!text) return false
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    if (typeof document === 'undefined') return false
    const textarea = document.createElement('textarea')
    textarea.value = text
    textarea.style.position = 'fixed'
    textarea.style.opacity = '0'
    document.body.appendChild(textarea)
    textarea.select()
    const copied = document.execCommand('copy')
    textarea.remove()
    return Boolean(copied)
  }
}

export function formatBandwidthMbps(value, { maximumFractionDigits = 1 } = {}) {
  if (value === null || value === undefined || value === '') return '—'
  const mbps = Number(value)
  if (!Number.isFinite(mbps)) return '—'
  if (Math.abs(mbps) >= 1000) {
    return `${formatNumber(mbps / 1000, maximumFractionDigits)} Gbps`
  }
  return `${formatNumber(mbps, maximumFractionDigits)} Mbps`
}

export function formatBytes(value, { maximumFractionDigits = 1 } = {}) {
  if (value === null || value === undefined || value === '') return '—'
  const bytes = Number(value)
  if (!Number.isFinite(bytes)) return '—'

  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB']
  let size = Math.abs(bytes)
  let unitIndex = 0
  while (size >= 1024 && unitIndex < units.length - 1) {
    size /= 1024
    unitIndex += 1
  }
  const signedSize = bytes < 0 ? -size : size
  return `${formatNumber(signedSize, maximumFractionDigits)} ${units[unitIndex]}`
}

export function formatLatencyMs(value) {
  if (value === null || value === undefined || value === '') return '—'
  const milliseconds = Number(value)
  if (!Number.isFinite(milliseconds)) return '—'
  return `${formatNumber(milliseconds, milliseconds < 10 ? 1 : 0)} ms`
}

export function formatPercent(value, { ratio = false, maximumFractionDigits = 1 } = {}) {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  if (!Number.isFinite(number)) return '—'
  return `${formatNumber(ratio ? number * 100 : number, maximumFractionDigits)}%`
}

function formatNumber(value, maximumFractionDigits) {
  return new Intl.NumberFormat('zh-CN', {
    minimumFractionDigits: 0,
    maximumFractionDigits,
  }).format(value)
}
