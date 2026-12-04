const shellUnsafePattern = /[\s"'\\$`!#&*();<>?[\]^{|}~]/

export function defaultAppOrigin() {
  if (typeof window === 'undefined') return ''
  return new URL(import.meta.env.BASE_URL || '/', window.location.origin).toString()
}

export function quoteShellArg(value) {
  const normalized = String(value).trim()
  if (!normalized) return "''"
  if (!shellUnsafePattern.test(normalized)) return normalized
  return `'${normalized.replace(/'/g, `'\\''`)}'`
}

export function nodeInstallUrls(origin = defaultAppOrigin()) {
  const configured = String(import.meta?.env?.VITE_PUBLIC_ORIGIN || '').trim()
  const baseUrl = String(configured || origin).replace(/\/+$/, '')
  return {
    endpoint: `${baseUrl}/api`,
    scriptUrl: `${baseUrl}/install-node.sh`,
    agentUrl: `${baseUrl}/install-agent.py`,
  }
}

function downloadedInstallerCommand(scriptUrl, args) {
  return `(set -e; vpsagg_installer=$(mktemp); trap 'rm -f "$vpsagg_installer"' EXIT; curl -fsSL ${quoteShellArg(scriptUrl)} -o "$vpsagg_installer"; if [ "$(id -u)" -eq 0 ]; then bash "$vpsagg_installer" ${args}; else sudo bash "$vpsagg_installer" ${args}; fi)`
}

export function existingNodeInstallArgs(origin, token, options = {}) {
  const { endpoint } = nodeInstallUrls(origin)
  const args = ['-e', endpoint]
  if (token) args.push('--token', token)
  else args.push('--token-stdin')
  if (options.nodeId) args.push('--node-id', options.nodeId)
  if (options.nodeName) args.push('--node-name', options.nodeName)
  if (options.region) args.push('--region', options.region)
  if (options.roles) args.push('--roles', options.roles)
  if (options.capabilities) args.push('--capabilities', options.capabilities)
  return args
}

export function existingNodeInstallCommand(origin, token, options = {}) {
  if (!token) return ''
  const { scriptUrl } = nodeInstallUrls(origin)
  const args = existingNodeInstallArgs(origin, token, options).map(quoteShellArg).join(' ')
  return downloadedInstallerCommand(scriptUrl, args)
}

export function existingNodeManualCommand(origin, token, options = {}) {
  if (!token) return ''
  const { scriptUrl } = nodeInstallUrls(origin)
  const args = existingNodeInstallArgs(origin, token, options).map(quoteShellArg).join(' ')
  return [
    `curl -fsSL ${quoteShellArg(scriptUrl)} -o install-node.sh &&`,
    `if [ "$(id -u)" -eq 0 ]; then bash ./install-node.sh ${args}; else sudo bash ./install-node.sh ${args}; fi`,
  ].join('\n')
}

export function enrollmentKeyInstallCommand(origin, options = {}) {
  const { endpoint, scriptUrl } = nodeInstallUrls(origin)
  const args = ['-e', endpoint]
  if (options.enrollmentKey) args.push('--enrollment-key', options.enrollmentKey)
  else args.push('--enrollment-key-stdin')
  if (options.nodeName) args.push('--node-name', options.nodeName)
  if (options.region) args.push('--region', options.region)
  if (options.roles) args.push('--roles', options.roles)
  return downloadedInstallerCommand(scriptUrl, args.map(quoteShellArg).join(' '))
}

export function nodeMaintenanceCommand(origin, action) {
  const { scriptUrl } = nodeInstallUrls(origin)
  return downloadedInstallerCommand(scriptUrl, quoteShellArg(action))
}

export function reconfigureNodeInstallCommand(origin, nodeId) {
  const id = String(nodeId || '').trim()
  if (!/^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,63}$/.test(id)) return ''
  const { endpoint, scriptUrl } = nodeInstallUrls(origin)
  const args = `-e ${quoteShellArg(endpoint)} --reconfigure --node-id ${quoteShellArg(id)}`
  return downloadedInstallerCommand(scriptUrl, args)
}

export function reconfigureNodeManualCommand(origin, nodeId) {
  const id = String(nodeId || '').trim()
  if (!/^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,63}$/.test(id)) return ''
  const { endpoint, scriptUrl } = nodeInstallUrls(origin)
  const args = `-e ${quoteShellArg(endpoint)} --reconfigure --node-id ${quoteShellArg(id)}`
  return [
    `curl -fsSL ${quoteShellArg(scriptUrl)} -o install-node.sh &&`,
    `if [ "$(id -u)" -eq 0 ]; then bash ./install-node.sh ${args}; else sudo bash ./install-node.sh ${args}; fi`,
  ].join('\n')
}
