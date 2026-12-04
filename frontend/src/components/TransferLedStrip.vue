<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

/*
 * IDM-style multi-node progress rendered as thin light tubes.
 * One tube per segment (a byte range owned by one node). The lit part is what
 * that node has delivered. Receiving tubes glow; finished tubes stay lit but
 * steady; nothing blinks.
 *
 * segment: { key, color, share, done (0-100), state: 'rx'|'done'|'hold'|'bad'|'idle',
 *            title, rows: [[label, value], ...] }
 */
const props = defineProps({
  segments: { type: Array, default: () => [] },
  size: { type: String, default: 'sm' }, // sm (lists) | lg (detail)
})

const tip = ref(null)
const strip = ref(null)
const stripWidth = ref(0)
let resizeObserver = null

// Pick the roomiest spacing whose minimum segment widths still fit the strip.
// A crowded plan (hundreds of chunks in a narrow table cell) collapses into one
// continuous bar instead of spilling over the neighbouring columns.
const density = computed(() => {
  const count = props.segments.length
  const fits = (gap, minWidth) => count * minWidth + (count - 1) * gap <= stripWidth.value
  if (count <= 18 && (!stripWidth.value || fits(props.size === 'lg' ? 5 : 4, 4))) return 'normal'
  if (!stripWidth.value || fits(1, 2)) return 'tight'
  return 'dense'
})

onMounted(() => {
  if (typeof ResizeObserver === 'undefined' || !strip.value) return
  resizeObserver = new ResizeObserver(([entry]) => { stripWidth.value = entry.contentRect.width })
  resizeObserver.observe(strip.value)
})
onBeforeUnmount(() => resizeObserver?.disconnect())

function showTip(event, segment) {
  if (!segment.title) return
  const rect = event.currentTarget.getBoundingClientRect()
  const x = Math.min(window.innerWidth - 130, Math.max(130, event.clientX))
  const below = rect.top < 150
  tip.value = {
    segment,
    style: {
      left: `${x}px`,
      top: below ? `${rect.bottom + 4}px` : `${rect.top - 4}px`,
      transform: below ? 'translateX(-50%)' : 'translate(-50%, -100%)',
    },
  }
}

function moveTip(event) {
  if (!tip.value) return
  const x = Math.min(window.innerWidth - 130, Math.max(130, event.clientX))
  tip.value = { ...tip.value, style: { ...tip.value.style, left: `${x}px` } }
}
</script>

<template>
  <div
    ref="strip"
    class="led"
    :class="[size === 'lg' ? 'led-lg' : 'led-sm', `led-${density}`]"
    role="img"
    :aria-label="segments.length ? `${segments.length} 段分块进度` : '尚未分块'"
  >
    <template v-if="segments.length">
      <div
        v-for="segment in segments"
        :key="segment.key"
        class="led-seg"
        :class="`is-${segment.state}`"
        :style="{ flexGrow: segment.share, '--c': segment.color }"
        @mouseenter="showTip($event, segment)"
        @mousemove="moveTip"
        @mouseleave="tip = null"
      >
        <div class="led-fill" :style="{ width: `${segment.done}%` }"></div>
      </div>
    </template>
    <div v-else class="led-seg is-empty"></div>

    <Teleport to="body">
      <div v-if="tip" class="led-tip" :style="tip.style">
        <div class="led-tip-head">
          <span class="led-tip-dot" :style="{ background: tip.segment.color }"></span>
          <span class="truncate">{{ tip.segment.title }}</span>
          <span class="ml-auto tabular-nums text-gray-500 dark:text-gray-400">{{ Math.round(tip.segment.done) }}%</span>
        </div>
        <div v-for="[label, value] in tip.segment.rows || []" :key="label" class="led-tip-row">
          <span>{{ label }}</span><b class="tabular-nums">{{ value }}</b>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.led {
  display: flex;
  align-items: center;
  width: 100%;
  min-width: 0;
}
.led-sm { height: 3px; gap: 4px; }
.led-lg { height: 4px; gap: 5px; }
.led-tight { gap: 1px; }
.led-dense { gap: 0; }

/* 12px invisible hit area around a 3-4px tube so hovering is easy */
.led-seg {
  position: relative;
  align-self: stretch;
  flex-basis: 0;
  min-width: 4px;
  margin: -6px 0;
  padding: 6px 0;
  cursor: default;
}
.led-seg::before {
  content: "";
  position: absolute;
  inset: 6px 0;
  border-radius: 999px;
  background: color-mix(in srgb, var(--c) var(--led-unlit), transparent);
}
.led-tight .led-seg { min-width: 2px; }
.led-dense .led-seg { min-width: 0; }
.led-dense .led-seg::before,
.led-dense .led-fill { border-radius: 1px; }
.led-seg.is-empty { flex: 1; }
.led-seg.is-empty::before { background: var(--led-empty); }

.led-fill {
  position: absolute;
  left: 0;
  top: 6px;
  bottom: 6px;
  border-radius: 999px;
  background: var(--c);
  transition: width 0.6s cubic-bezier(0.22, 1, 0.36, 1);
}
/* glow only while actively receiving, with a hot leading end */
.is-rx .led-fill {
  box-shadow:
    0 0 6px color-mix(in srgb, var(--c) var(--led-glow), transparent),
    0 0 14px color-mix(in srgb, var(--c) var(--led-glow2), transparent);
}
.is-rx .led-fill::after {
  content: "";
  position: absolute;
  right: 0;
  top: 0;
  bottom: 0;
  width: min(14px, 45%);
  border-radius: 999px;
  background: linear-gradient(90deg, transparent, color-mix(in srgb, #fff 85%, var(--c)));
}
.is-hold .led-fill { opacity: var(--led-hold); }
.is-bad::before { background: color-mix(in srgb, #ef4444 40%, transparent); }
.is-bad .led-fill::after {
  content: "";
  position: absolute;
  right: 0;
  top: 0;
  bottom: 0;
  width: min(14px, 45%);
  border-radius: 999px;
  background: linear-gradient(90deg, transparent, #ef4444);
  box-shadow: 0 0 8px rgba(239, 68, 68, 0.6);
}
.led-seg:hover::before,
.led-seg:hover .led-fill { filter: brightness(1.3); }

.led-tip {
  position: fixed;
  z-index: 120;
  pointer-events: none;
  min-width: 210px;
  padding: 9px 12px;
  border-radius: 8px;
  border: 1px solid rgb(229 231 235);
  background: #fff;
  box-shadow: 0 12px 32px rgba(15, 23, 42, 0.14);
  font-size: 11px;
  color: rgb(75 85 99);
}
:global(html.dark .led-tip) {
  border-color: rgba(255, 255, 255, 0.14);
  background: #151d1b;
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.5);
  color: rgb(156 163 175);
}
.led-tip-head {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 5px;
  font-size: 12px;
  font-weight: 700;
  color: rgb(3 7 18);
}
:global(html.dark .led-tip-head) { color: #fff; }
.led-tip-dot { width: 8px; height: 8px; border-radius: 999px; flex-shrink: 0; }
.led-tip-row { display: flex; justify-content: space-between; gap: 16px; line-height: 1.75; }
.led-tip-row b { font-weight: 600; color: rgb(17 24 39); }
:global(html.dark .led-tip-row b) { color: rgb(229 231 235); }
</style>
