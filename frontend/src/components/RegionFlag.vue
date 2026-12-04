<script setup>
import { computed } from 'vue'
import auFlag from 'flag-icons/flags/4x3/au.svg'
import caFlag from 'flag-icons/flags/4x3/ca.svg'
import cnFlag from 'flag-icons/flags/4x3/cn.svg'
import deFlag from 'flag-icons/flags/4x3/de.svg'
import frFlag from 'flag-icons/flags/4x3/fr.svg'
import gbFlag from 'flag-icons/flags/4x3/gb.svg'
import hkFlag from 'flag-icons/flags/4x3/hk.svg'
import jpFlag from 'flag-icons/flags/4x3/jp.svg'
import krFlag from 'flag-icons/flags/4x3/kr.svg'
import nlFlag from 'flag-icons/flags/4x3/nl.svg'
import ruFlag from 'flag-icons/flags/4x3/ru.svg'
import sgFlag from 'flag-icons/flags/4x3/sg.svg'
import twFlag from 'flag-icons/flags/4x3/tw.svg'
import usFlag from 'flag-icons/flags/4x3/us.svg'
import vnFlag from 'flag-icons/flags/4x3/vn.svg'

const props = defineProps({
  region: { type: String, default: '' },
})

const rawRegion = computed(() => String(props.region || '').trim().toUpperCase())
const normalizedCode = computed(() => {
  if (!rawRegion.value || rawRegion.value === '--') return ''
  return ({ UK: 'GB' })[rawRegion.value] || rawRegion.value
})
const flagAssets = {
  AU: auFlag,
  CA: caFlag,
  CN: cnFlag,
  DE: deFlag,
  FR: frFlag,
  GB: gbFlag,
  HK: hkFlag,
  JP: jpFlag,
  KR: krFlag,
  NL: nlFlag,
  RU: ruFlag,
  SG: sgFlag,
  TW: twFlag,
  US: usFlag,
  VN: vnFlag,
}
const flagSrc = computed(() => flagAssets[normalizedCode.value] || '')
const label = computed(() => rawRegion.value && rawRegion.value !== '--' ? rawRegion.value : 'N/A')
</script>

<template>
  <span class="inline-flex items-center gap-1.5 whitespace-nowrap">
    <img v-if="flagSrc" :src="flagSrc" alt="" class="h-3.5 w-5 shrink-0 rounded-[2px] object-cover shadow-[0_0_0_1px_rgba(15,23,42,0.12)]" />
    <span>{{ label }}</span>
  </span>
</template>
