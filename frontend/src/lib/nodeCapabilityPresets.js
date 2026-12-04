export const NODE_RESOURCE_OPTIONS = [
  { value: 'compute', label: '计算', icon: 'memory', description: 'CPU 与内存任务' },
  { value: 'storage', label: '存储', icon: 'database', description: '磁盘、NAS 与对象存储' },
  { value: 'egress', label: '出口', icon: 'speed', description: '公网带宽与区域出口' },
  { value: 'relay', label: '中继', icon: 'hub', description: '私网转发与链路中继' },
]

const RESOURCE_VALUES = new Set(NODE_RESOURCE_OPTIONS.map((item) => item.value))

const CAPABILITY_PRESETS = {
  compute: {
    capabilityType: 'compute',
    capabilityKey: 'cpu',
    attributes: { resource_role: 'compute' },
  },
  storage: {
    capabilityType: 'storage',
    capabilityKey: 'root',
    attributes: { resource_role: 'storage', path: '/' },
  },
  egress: {
    capabilityType: 'egress',
    capabilityKey: 'network',
    attributes: { resource_role: 'egress', direction: 'egress' },
  },
  relay: {
    capabilityType: 'relay',
    capabilityKey: 'wireguard',
    attributes: { resource_role: 'relay', transport: 'wireguard' },
  },
}

export function normalizeNodeResourceTypes(values) {
  return [...new Set((Array.isArray(values) ? values : []).filter((value) => RESOURCE_VALUES.has(value)))]
}

export function buildNodeRoleFields(values) {
  const resourceTypes = normalizeNodeResourceTypes(values)
  return {
    resourceTypes,
    roles: ['worker', ...resourceTypes].join(','),
    capabilities: resourceTypes.join(','),
  }
}

export function buildNodeCapabilityPresets(values) {
  return normalizeNodeResourceTypes(values).map((resourceType) => {
    const preset = CAPABILITY_PRESETS[resourceType]
    return {
      ...preset,
      payload: {
        enabled: true,
        source: 'onboarding-selection',
        attributes: {
          ...preset.attributes,
          configured_from: 'node-create',
          awaiting_agent_observation: true,
        },
      },
    }
  })
}
