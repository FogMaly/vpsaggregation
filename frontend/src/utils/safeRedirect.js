/**
 * Strict same-origin relative redirect sanitizer (prevents open redirect & scheme injection).
 */
export function sanitizeRedirectPath(raw, fallback = '/') {
  if (typeof raw !== 'string') return fallback
  const trimmed = raw.trim()
  if (!trimmed || trimmed.length > 512) return fallback
  if (!trimmed.startsWith('/') || trimmed.startsWith('//') || trimmed.startsWith('/\\')) {
    return fallback
  }
  if (trimmed.includes('\\') || /[\u0000-\u001f\u007f]/.test(trimmed)) {
    return fallback
  }
  try {
    const base = typeof window !== 'undefined' && window.location?.origin
      ? window.location.origin
      : 'https://localhost'
    const resolved = new URL(trimmed, base)
    if (resolved.origin !== base) return fallback
    if (resolved.pathname === '/login' || resolved.pathname.startsWith('/login/')) {
      return fallback
    }
    return `${resolved.pathname}${resolved.search}${resolved.hash}`
  } catch {
    return fallback
  }
}
