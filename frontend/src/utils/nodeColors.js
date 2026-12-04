import { ref } from 'vue'

/*
 * Node colour identity.
 * A colour belongs to a NODE, never to a task: the same node renders with the
 * same colour in every task, table, strip and chart. Colours are CSS variables
 * (--node-0 … --node-7, defined in main.css) so light / dark themes swap the
 * whole palette at once without re-rendering.
 */
const SLOT_COUNT = 8
const knownNodeIds = ref([])

export function setKnownNodes(ids = []) {
  knownNodeIds.value = [...new Set(ids.filter(Boolean))].sort()
}

function hashSlot(id) {
  let h = 0
  for (const ch of String(id)) h = (h * 31 + ch.charCodeAt(0)) >>> 0
  return h % SLOT_COUNT
}

export function nodeColorSlot(id) {
  const index = knownNodeIds.value.indexOf(id)
  return index >= 0 && index < SLOT_COUNT ? index : hashSlot(id || '')
}

export function nodeColor(id) {
  return `var(--node-${nodeColorSlot(id)})`
}
