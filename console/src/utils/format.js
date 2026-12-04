const shellUnsafePattern = /[\s"'\\$`!#&*();<>?[\]^{|}~]/

export function quoteShellArg(value) {
  const normalized = String(value).trim()
  if (!normalized) return "''"
  if (!shellUnsafePattern.test(normalized)) return normalized
  return `'${normalized.replace(/'/g, `'\\''`)}'`
}

export function defaultOrigin() {
  if (typeof window === 'undefined') return 'https://v.fogidc.com'
  const configured = String(import.meta?.env?.VITE_PUBLIC_ORIGIN || '').trim()
  return (configured || window.location.origin).replace(/\/+$/, '')
}

export function buildNodeInstallCommand(nodeId, token = '') {
  const base = defaultOrigin()
  const scriptUrl = `${base}/install-node.sh`
  const endpoint = `${base}/api`
  const args = ['-e', endpoint]
  if (token) args.push('--token', token)
  else args.push('--token-stdin')
  if (nodeId) args.push('--node-id', nodeId)
  const quoted = args.map(quoteShellArg).join(' ')
  return `curl -fsSL ${quoteShellArg(scriptUrl)} -o /tmp/install-node.sh && sudo bash /tmp/install-node.sh ${quoted}`
}

export function buildProviderInstallCommand(nodeId) {
  const base = defaultOrigin()
  const scriptUrl = `${base}/api/install-provider.sh`
  const args = ['-e', `${base}/api`, '--node-id', nodeId || '<node-id>', '--token-stdin']
  return `curl -fsSL ${quoteShellArg(scriptUrl)} -o /tmp/install-provider.sh && sudo bash /tmp/install-provider.sh ${args.map(quoteShellArg).join(' ')}`
}

export function formatApiError(error, fallback = '请求失败') {
  const detail = error?.response?.data?.detail
  if (Array.isArray(detail)) {
    return detail.map((item) => item?.msg).filter(Boolean).join('；') || fallback
  }
  if (typeof detail === 'string' && detail.trim()) return detail
  if (detail && typeof detail === 'object') {
    if (typeof detail.message === 'string' && detail.message.trim()) return detail.message
    if (typeof detail.code === 'string' && detail.code.trim()) return detail.code
  }
  return error?.message || fallback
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

export function formatBytes(bytes) {
  const n = Number(bytes)
  if (!Number.isFinite(n) || n < 0) return '—'
  if (n === 0) return '0 B'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  let idx = 0
  let v = n
  while (v >= 1024 && idx < units.length - 1) {
    v /= 1024
    idx += 1
  }
  return `${v >= 100 || idx === 0 ? v.toFixed(0) : v.toFixed(2)} ${units[idx]}`
}

export function formatMbps(mbps) {
  const n = Number(mbps)
  if (!Number.isFinite(n)) return '—'
  if (n >= 1000) return `${(n / 1000).toFixed(2)} Gbps`
  return `${n.toFixed(n >= 100 ? 0 : 1)} Mbps`
}

export function formatUptime(seconds) {
  const s = Number(seconds)
  if (!Number.isFinite(s) || s <= 0) return '—'
  const days = Math.floor(s / 86400)
  const hours = Math.floor((s % 86400) / 3600)
  return days > 0 ? `${days}天 ${hours}小时` : `${hours}小时`
}

export function nodeRoleSet(node) {
  const set = new Set()
  const addCsv = (raw) => {
    for (const tok of String(raw || '').split(',')) {
      const cleaned = tok.trim().toLowerCase()
      if (cleaned) set.add(cleaned)
    }
  }
  addCsv(node?.role)
  addCsv(node?.roles)
  return set
}

/**
 * D11: Classify nodes into the platform's primary groups (control / relay / client)
 * and exclude retired desktop/test clutter from primary views.
 */
export function classifyPrimaryNode(node) {
  const id = String(node?.node_id || '').toLowerCase()
  const roles = nodeRoleSet(node)
  const tags = String(node?.tags || '').toLowerCase()

  if (id.includes('synology') || id.includes('nas') || tags.includes('nas') || roles.has('client') || roles.has('consumer')) {
    return 'client'
  }
  if (roles.has('control') || roles.has('controller') || id.includes('control') || id === 'fs-cp-main') {
    return 'control'
  }
  if (roles.has('provider') || roles.has('relay') || roles.has('storage') || roles.has('worker') || roles.has('edge')) {
    return 'relay'
  }
  return 'other'
}

export function isPrimaryPlatformNode(node) {
  const id = String(node?.node_id || '').toLowerCase()
  if (id.includes('win-fognas') || id === 'home-win-01' || id === 'fs-cp-upload-relay') {
    return false
  }
  return classifyPrimaryNode(node) !== 'other'
}

export function nodeStatusMeta(status) {
  const s = String(status || '').trim().toLowerCase()
  if (['active', 'healthy', 'online', 'enabled'].includes(s)) {
    return { label: '在线', cls: 'pill-ok', dot: 'bg-emerald-500' }
  }
  if (['degraded', 'draining'].includes(s)) {
    return { label: '异常', cls: 'pill-warn', dot: 'bg-amber-500' }
  }
  if (['offline', 'down'].includes(s)) {
    return { label: '离线', cls: 'pill-err', dot: 'bg-rose-500' }
  }
  if (s === 'draft') {
    return { label: '待安装', cls: 'pill-muted', dot: 'bg-slate-400' }
  }
  if (s === 'disabled') {
    return { label: '已停用', cls: 'pill-muted', dot: 'bg-slate-400' }
  }
  return { label: s || '未知', cls: 'pill-muted', dot: 'bg-slate-400' }
}
