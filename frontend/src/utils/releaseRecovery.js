export const FRONTEND_UPDATE_AVAILABLE_EVENT = 'vpsagg:frontend-update-available'

const RELOAD_MARKER = '__vpsagg_frontend_chunk_reload'
const CHECK_INTERVAL_MS = 60_000
const RELOAD_LOOP_WINDOW_MS = 30_000

function currentEntryURL() {
  const entry = document.querySelector('script[type="module"][src]')
  return entry?.src ? new URL(entry.src, window.location.href).href : ''
}

function entryURLFromHTML(html) {
  const documentCopy = new DOMParser().parseFromString(html, 'text/html')
  const entry = documentCopy.querySelector('script[type="module"][src]')
  return entry?.src ? new URL(entry.src, window.location.origin).href : ''
}

export function isChunkLoadFailure(error) {
  const message = String(error?.message || error || '')
  return /dynamically imported module|module script failed|loading chunk|preload/i.test(message)
}

function announceUpdate(detail = {}) {
  window.dispatchEvent(new CustomEvent(FRONTEND_UPDATE_AVAILABLE_EVENT, { detail }))
}

function reloadAfterChunkFailure(reason) {
  let previous = null
  try {
    previous = JSON.parse(window.sessionStorage.getItem(RELOAD_MARKER) || 'null')
  } catch {
    previous = null
  }
  const now = Date.now()
  if (
    previous
    && previous.path === window.location.pathname
    && now - Number(previous.at || 0) < RELOAD_LOOP_WINDOW_MS
  ) {
    announceUpdate({ reason, automatic_reload_suppressed: true })
    return
  }
  try {
    window.sessionStorage.setItem(
      RELOAD_MARKER,
      JSON.stringify({ at: now, path: window.location.pathname }),
    )
  } catch {
    // Reload recovery does not depend on storage availability.
  }
  window.location.reload()
}

async function checkForNewEntry(loadedEntry) {
  try {
    const response = await fetch(`${import.meta.env.BASE_URL || '/'}?__vpsagg_release_check=${Date.now()}`, {
      cache: 'no-store',
      credentials: 'same-origin',
      headers: { Accept: 'text/html' },
    })
    if (!response.ok) return
    const current = entryURLFromHTML(await response.text())
    if (loadedEntry && current && current !== loadedEntry) {
      announceUpdate({ reason: 'new_entry' })
    }
  } catch {
    // A version check is advisory and must not mark the control plane offline.
  }
}

export function installFrontendReleaseRecovery(router) {
  const loadedEntry = currentEntryURL()
  const onPreloadError = (event) => {
    event.preventDefault()
    reloadAfterChunkFailure('vite_preload_error')
  }
  window.addEventListener('vite:preloadError', onPreloadError)
  router.onError((error) => {
    if (isChunkLoadFailure(error)) reloadAfterChunkFailure('router_chunk_error')
  })
  const timer = window.setInterval(
    () => void checkForNewEntry(loadedEntry),
    CHECK_INTERVAL_MS,
  )
  void checkForNewEntry(loadedEntry)
  return () => {
    window.removeEventListener('vite:preloadError', onPreloadError)
    window.clearInterval(timer)
  }
}
