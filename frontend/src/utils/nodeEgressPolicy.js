export function getNodeEgressRestriction(node) {
  const roles = new Set(`${node.role || ''},${node.roles || ''}`.toLowerCase().split(/[,;\s]+/))
  if (roles.has('nas')) return { code: 'storage_egress_forbidden', reason: '存储终端 · 仅接收落盘' }
  if (String(node.region || '').trim().toUpperCase() === 'CN') {
    return { code: 'cn_egress_forbidden', reason: '中国境内节点禁止数据出口' }
  }

  const tags = String(node.tags || '').trim()
  let noEgress = /(?:^|[,;\s])no_egress(?:\s*[:=]\s*(?:1|true|yes|on)|(?!\s*[:=]))(?=$|[,;\s])/i.test(tags)
  if (tags.startsWith('{')) {
    try {
      noEgress = ['1', 'true', 'yes', 'on'].includes(String(JSON.parse(tags).no_egress).toLowerCase())
    } catch {
      noEgress = false
    }
  }
  if (roles.has('ingress_only') || roles.has('no_egress') || noEgress) {
    return { code: 'node_egress_forbidden', reason: '该节点禁止数据出口' }
  }
  return null
}
