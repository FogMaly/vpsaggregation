<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { geoEquirectangular, geoPath } from 'd3-geo'
import { countryCoordinates } from '@/lib/geo-limit'
import { getNodeStatusMeta } from '@/utils/nodeDisplay'

const router = useRouter()
const props = defineProps({
  isDark: Boolean,
  markets: { type: Array, default: () => [] },
  nodes: { type: Array, default: () => [] },
  totalNodes: { type: Number, default: 0 },
  onlineNodes: { type: Number, default: 0 },
})

const width = 900
const height = 500
const geoJson = ref({ features: [] })
const mapLoading = ref(true)
const mapError = ref('')
const tooltip = ref(null)
const projection = geoEquirectangular().scale(140).translate([width / 2, height / 2]).rotate([-12, 0, 0])
const pathGenerator = geoPath().projection(projection)

const filteredFeatures = computed(() => (geoJson.value.features || [])
  .filter((feature) => feature.properties?.iso_a3_eh !== ''))
const countries = computed(() => props.markets.map((market) => normalizeCountryCode(market.name)).filter(Boolean))
const countrySet = computed(() => new Set(countries.value))
const serverCounts = computed(() => props.markets.reduce((counts, market) => {
  const countryCode = normalizeCountryCode(market.name)
  if (countryCode) counts[countryCode] = Number(market.total || 0)
  return counts
}, {}))

const nodesByCountry = computed(() => {
  const grouped = new Map()
  props.nodes.forEach((node) => {
    const countryCode = normalizeCountryCode(node.region)
    const nodeId = node.node_id || node.nodeId || node.id
    if (!countryCode || !nodeId) return
    const list = grouped.get(countryCode) || []
    const status = getNodeStatusMeta(node.status, { hasHeartbeat: Boolean(node.last_heartbeat_at) })
    list.push({ id: nodeId, name: node.name || nodeId, status })
    grouped.set(countryCode, list)
  })
  return grouped
})

const extraMarkers = computed(() => countries.value
  .filter((countryCode) => !filteredFeatures.value.some((feature) => feature.properties.iso_a2_eh === countryCode))
  .map((countryCode) => {
    const coords = countryCoordinates[countryCode]
    if (!coords) return null
    const [x, y] = projection([coords.lng, coords.lat]) || [0, 0]
    return {
      code: countryCode,
      x,
      y,
      name: coords.name,
      count: serverCounts.value[countryCode] || 0,
      servers: nodesByCountry.value.get(countryCode) || [],
    }
  })
  .filter(Boolean))
const tooltipStyle = computed(() => {
  if (!tooltip.value) return {}
  const x = Math.max(width * 0.04, Math.min(width * 0.96, tooltip.value.x))
  const y = Math.max(height * 0.12, Math.min(height * 0.88, tooltip.value.y))
  return {
    left: `${(x / width) * 100}%`,
    top: `${(y / height) * 100}%`,
    transform: x > width * 0.7
      ? 'translate(calc(-100% - 12px), -50%)'
      : 'translate(12px, -50%)',
  }
})

async function loadMap() {
  mapLoading.value = true
  mapError.value = ''
  try {
    const base = import.meta.env.BASE_URL.endsWith('/') ? import.meta.env.BASE_URL : `${import.meta.env.BASE_URL}/`
    const response = await fetch(`${base}world.geo.json`, { headers: { Accept: 'application/json' } })
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const data = await response.json()
    if (data?.type !== 'FeatureCollection' || !Array.isArray(data.features)) throw new Error('Invalid GeoJSON')
    geoJson.value = data
  } catch {
    mapError.value = '世界地图数据加载失败'
  } finally {
    mapLoading.value = false
  }
}

function showCountryTooltip(feature) {
  const code = feature.properties.iso_a2_eh
  if (!countrySet.value.has(code)) {
    tooltip.value = null
    return
  }
  const [x, y] = pathGenerator.centroid(feature)
  tooltip.value = {
    x,
    y,
    country: feature.properties.name || feature.properties.name_en || code,
    count: serverCounts.value[code] || 0,
    servers: nodesByCountry.value.get(code) || [],
  }
}

function showMarkerTooltip(marker) {
  tooltip.value = { x: marker.x, y: marker.y, country: marker.name, count: marker.count, servers: marker.servers }
}

function openNode(server) {
  if (server?.id) router.push({ name: 'NodeDetail', params: { node_id: server.id } })
}

function normalizeCountryCode(region) {
  if (!region || region === '--' || region === 'UNSET') return ''
  const value = String(region).trim().toUpperCase()
  const compact = value.replace(/[\s-]+/g, '')
  const underscored = value.replace(/[\s-]+/g, '_')
  const aliases = {
    USA: 'US',
    UNITED_STATES: 'US',
    UNITEDSTATES: 'US',
    AMERICA: 'US',
    UK: 'GB',
    UNITED_KINGDOM: 'GB',
    UNITEDKINGDOM: 'GB',
    ENGLAND: 'GB',
    HONGKONG: 'HK',
    HONG_KONG: 'HK',
    SINGAPORE: 'SG',
    JAPAN: 'JP',
  }
  return aliases[underscored] || aliases[compact] || value
}

onMounted(loadMap)
</script>

<template>
  <section class="ui-panel flex h-full flex-col overflow-hidden tabular-nums" aria-labelledby="map-title">
    <header class="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-2 border-b border-gray-200 px-4 py-2 dark:border-white/10">
      <div><h2 id="map-title" class="text-sm font-semibold leading-5 text-gray-950 dark:text-white">全球节点分布</h2><p class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">{{ countries.length }} 个区域 · {{ onlineNodes }} / {{ totalNodes }} 在线</p></div>
      <div class="flex items-center gap-4 text-xs text-gray-500 dark:text-gray-400"><span class="inline-flex items-center gap-1.5"><span class="h-2 w-2 rounded-full bg-emerald-500"></span>在线区域</span><span class="inline-flex items-center gap-1.5"><span class="h-2 w-2 rounded-full bg-gray-300 dark:bg-gray-600"></span>无节点</span></div>
    </header>
    <div class="relative min-h-[240px] flex-1 w-full bg-gray-50 dark:bg-[#0d1117]" @mouseleave="tooltip = null">
      <div v-if="mapLoading" class="absolute inset-0 flex items-center justify-center text-sm text-gray-500 dark:text-gray-400">正在加载地图…</div>
      <div v-else-if="mapError" class="absolute inset-0 flex flex-col items-center justify-center gap-2 text-sm text-gray-500 dark:text-gray-400"><span>{{ mapError }}</span><button type="button" class="font-medium text-emerald-700 hover:underline dark:text-emerald-300" @click="loadMap">重试</button></div>
      <svg v-else :viewBox="`0 0 ${width} ${height}`" xmlns="http://www.w3.org/2000/svg" class="h-full w-full" role="img" aria-label="世界节点分布图">
        <rect :width="width" :height="height" fill="transparent" @mouseenter="tooltip = null" />
        <path v-for="(feature, index) in filteredFeatures" :key="`${feature.properties.iso_a2_eh}-${index}`" :d="pathGenerator(feature) || ''" :class="countrySet.has(feature.properties.iso_a2_eh) ? 'cursor-pointer fill-emerald-600 hover:fill-emerald-500 dark:fill-emerald-800 dark:hover:fill-emerald-700' : 'fill-gray-200 stroke-gray-300 dark:fill-gray-800 dark:stroke-gray-700'" stroke-width="0.5" @mouseenter="showCountryTooltip(feature)" />
        <g v-for="marker in extraMarkers" :key="marker.code" class="cursor-pointer" @mouseenter="showMarkerTooltip(marker)"><circle :cx="marker.x" :cy="marker.y" r="4" class="fill-emerald-600 stroke-white dark:fill-emerald-500 dark:stroke-gray-950" /></g>
      </svg>

      <div v-if="tooltip" class="absolute z-10 hidden min-w-40 max-w-64 rounded-md border border-gray-200 bg-white p-2 text-sm lg:block dark:border-white/15 dark:bg-[#11161d]" :style="tooltipStyle" @mouseenter.stop>
        <p class="font-medium text-gray-950 dark:text-white">{{ tooltip.country === 'China' ? 'Mainland China' : tooltip.country }}</p>
        <p class="mt-0.5 text-xs text-gray-500 dark:text-gray-400">{{ tooltip.count }} 个节点</p>
        <div v-if="tooltip.servers.length" class="mt-2 max-h-40 space-y-1 overflow-y-auto border-t border-gray-100 pt-2 dark:border-white/10"><button v-for="server in tooltip.servers" :key="server.id" type="button" class="flex w-full items-center gap-2 rounded px-1 py-1 text-left text-xs text-gray-600 hover:bg-gray-50 hover:text-gray-950 dark:text-gray-400 dark:hover:bg-white/[0.05] dark:hover:text-white" @click="openNode(server)"><span class="h-1.5 w-1.5 shrink-0 rounded-full" :class="server.status.isOnline ? 'bg-emerald-500' : server.status.key === 'degraded' ? 'bg-amber-500' : 'bg-gray-400'"></span><span class="truncate">{{ server.name }}</span><span class="ml-auto shrink-0 text-gray-400">{{ server.status.label }}</span></button></div>
      </div>
    </div>
  </section>
</template>
