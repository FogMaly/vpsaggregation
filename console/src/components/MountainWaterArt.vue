<script setup>
defineProps({
  variant: {
    type: String,
    default: 'banner',
  },
})
</script>

<template>
  <!-- Pure minimalist mountain ridges and calm water line art (no creatures/figures) -->
  <svg
    aria-hidden="true"
    viewBox="0 0 960 180"
    preserveAspectRatio="xMidYMax slice"
    class="pointer-events-none select-none"
    :class="variant === 'login' ? 'h-full w-full' : 'h-full w-full'"
  >
    <defs>
      <linearGradient id="mw-ridge-far" x1="0%" y1="0%" x2="100%" y2="0%">
        <stop offset="0%" stop-color="currentColor" stop-opacity="0.06" />
        <stop offset="50%" stop-color="currentColor" stop-opacity="0.22" />
        <stop offset="100%" stop-color="currentColor" stop-opacity="0.06" />
      </linearGradient>
      <linearGradient id="mw-ridge-near" x1="0%" y1="0%" x2="100%" y2="0%">
        <stop offset="0%" stop-color="currentColor" stop-opacity="0.10" />
        <stop offset="45%" stop-color="currentColor" stop-opacity="0.34" />
        <stop offset="100%" stop-color="currentColor" stop-opacity="0.08" />
      </linearGradient>
      <linearGradient id="mw-water" x1="0%" y1="0%" x2="100%" y2="0%">
        <stop offset="0%" stop-color="currentColor" stop-opacity="0.04" />
        <stop offset="50%" stop-color="currentColor" stop-opacity="0.26" />
        <stop offset="100%" stop-color="currentColor" stop-opacity="0.04" />
      </linearGradient>
    </defs>

    <!-- Distant misty mountain range -->
    <path
      d="M0 128 C95 112, 165 62, 260 88 C335 108, 410 42, 520 74 C615 102, 705 52, 810 86 C875 106, 920 96, 960 90"
      fill="none"
      stroke="url(#mw-ridge-far)"
      stroke-width="1.2"
      stroke-linecap="round"
    />

    <!-- Mid mountain contour -->
    <path
      d="M0 138 C80 126, 150 96, 230 112 C320 130, 395 72, 488 94 C570 114, 650 70, 748 106 C820 132, 895 108, 960 118"
      fill="none"
      stroke="url(#mw-ridge-near)"
      stroke-width="1.4"
      stroke-linecap="round"
    />

    <!-- Near mountain silhouette ridge line -->
    <path
      d="M0 146 Q140 124 270 138 T560 132 T840 138 L960 134"
      fill="none"
      stroke="url(#mw-ridge-near)"
      stroke-width="1.1"
      stroke-linecap="round"
    />

    <!-- Calm water surface ripples -->
    <path
      d="M40 156 Q240 151 440 156 T880 155"
      fill="none"
      stroke="url(#mw-water)"
      stroke-width="1"
      stroke-linecap="round"
    />
    <path
      d="M120 165 Q340 161 560 165 T920 164"
      fill="none"
      stroke="url(#mw-water)"
      stroke-width="0.9"
      stroke-linecap="round"
      opacity="0.75"
    />
    <path
      d="M200 173 Q460 170 720 173"
      fill="none"
      stroke="url(#mw-water)"
      stroke-width="0.8"
      stroke-linecap="round"
      opacity="0.5"
    />
  </svg>
</template>
