import type { ReverseProviderRelayConfig } from "./types.js";

/**
 * Exact validation rules mirrored from control-plane/app/agent/data_endpoint_policy.py,
 * control-plane/app/agent/provider_reverse.py, and scripts/render_reverse_relay.py.
 */
export const REVERSE_RELAY_NODE_ID_RE = /^[a-z][a-z0-9-]{0,55}$/;
export const REVERSE_RELAY_HOST_RE =
  /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
export const REVERSE_RELAY_USER_RE = /^fog-r-[a-z0-9][a-z0-9-]{0,23}$/;

/** Ports reserved by Codex's Synology NAS access deployment (nas-access/README.zh-CN.md). */
export const NAS_RESERVED_RELAY_PORTS = new Set([34179, 34180, 34182, 34183]);

const ED25519_BLOB_PREFIX = [
  0x00, 0x00, 0x00, 0x0b, 0x73, 0x73, 0x68, 0x2d, 0x65, 0x64, 0x32, 0x35, 0x35, 0x31, 0x39, 0x00,
  0x00, 0x00, 0x20,
];

function decodeBase64Strict(input: string): Uint8Array {
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(input) || input.length % 4 !== 0) {
    throw new Error("SSH 公钥 Base64 编码无效");
  }
  if (typeof Buffer !== "undefined") {
    return new Uint8Array(Buffer.from(input, "base64"));
  }
  const binary = atob(input);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    out[i] = binary.charCodeAt(i);
  }
  return out;
}

/**
 * Strip optional trailing comment from an OpenSSH Ed25519 public key and verify wire framing
 * identically to scripts/render_reverse_relay.py::unadorned_ed25519_key.
 */
export function normalizeUnadornedEd25519PublicKey(raw: string): string {
  const fields = String(raw || "")
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  if (fields.length < 2 || fields[0] !== "ssh-ed25519") {
    throw new Error("需要标准的 ssh-ed25519 公钥（格式：ssh-ed25519 AAAA...）");
  }
  const blob = decodeBase64Strict(fields[1]);
  if (blob.length !== 51) {
    throw new Error("Ed25519 SSH 公钥长度无效（期望 51 字节公钥载荷）");
  }
  for (let i = 0; i < ED25519_BLOB_PREFIX.length; i += 1) {
    if (blob[i] !== ED25519_BLOB_PREFIX[i]) {
      throw new Error("Ed25519 SSH 公钥载荷头部无效");
    }
  }
  return `ssh-ed25519 ${fields[1]}`;
}

export function suggestReverseRelayUser(nodeId: string): string {
  const cleaned = String(nodeId || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .replace(/^fog-r-/, "");
  const body = (cleaned || "win01").slice(0, 24).replace(/-+$/, "") || "win01";
  const candidate = `fog-r-${body}`;
  return REVERSE_RELAY_USER_RE.test(candidate) ? candidate : "fog-r-win01";
}

export function suggestReverseRelayNodeId(rawNodeId: string): string {
  const cleaned = String(rawNodeId || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/^-+|-+$/g, "");
  const normalized = /^[a-z]/.test(cleaned) ? cleaned.slice(0, 56) : `win-${cleaned || "home-01"}`.slice(0, 56);
  return REVERSE_RELAY_NODE_ID_RE.test(normalized) ? normalized : "home-win-01";
}

export interface NormalizeReverseRelayInput {
  controlUrl: string;
  nodeId: string;
  relayOrigin: string;
  sshHost: string;
  sshUser: string;
  sshPort: number;
  remotePort: number;
}

export function normalizeReverseRelayConfig(input: NormalizeReverseRelayInput): ReverseProviderRelayConfig {
  const controlUrl = String(input.controlUrl || "")
    .trim()
    .replace(/\/+$/, "");
  if (!controlUrl.startsWith("https://") || /[\s?#]/.test(controlUrl)) {
    throw new Error("反向中继要求控制面使用合法的 https:// 地址（如 https://v.fogidc.com）");
  }

  const nodeId = String(input.nodeId || "").trim();
  if (!REVERSE_RELAY_NODE_ID_RE.test(nodeId)) {
    throw new Error("节点标识须以小写字母开头，仅含小写字母、数字和连字符（最长 56 字符），例如 home-win-01");
  }

  const relayOrigin = String(input.relayOrigin || "")
    .trim()
    .toLowerCase()
    .replace(/\/+$/, "");
  if (!relayOrigin.startsWith("https://") || !REVERSE_RELAY_HOST_RE.test(relayOrigin.slice(8))) {
    throw new Error("中继 HTTPS 域名必须为规范的小写 https:// 域名（无端口与路径），例如 https://nas.fogidc.com");
  }

  const sshHost = String(input.sshHost || "")
    .trim()
    .toLowerCase();
  if (!REVERSE_RELAY_HOST_RE.test(sshHost)) {
    throw new Error("中继 SSH 主机须填写规范域名（不能填裸 IP），例如 nas.fogidc.com 或 relay.fogidc.com");
  }

  const sshUser = String(input.sshUser || "").trim();
  if (!REVERSE_RELAY_USER_RE.test(sshUser)) {
    throw new Error("中继 SSH 账号必须符合 fog-r-<名称> 格式（仅含小写字母、数字与连字符）");
  }

  const sshPort = Number(input.sshPort);
  if (!Number.isInteger(sshPort) || sshPort < 1 || sshPort > 65535) {
    throw new Error("SSH 端口必须是 1–65535 之间的整数");
  }

  const remotePort = Number(input.remotePort);
  if (!Number.isInteger(remotePort) || remotePort < 1024 || remotePort > 65535) {
    throw new Error("远端回环转发端口必须是 1024–65535 之间的整数");
  }
  if (NAS_RESERVED_RELAY_PORTS.has(remotePort)) {
    throw new Error(`端口 ${remotePort} 已被群晖独立入口占用（34179/34180/34182/34183），请改用其他端口如 34201`);
  }

  return {
    control_url: controlUrl,
    node_id: nodeId,
    relay_origin: relayOrigin,
    ssh_host: sshHost,
    ssh_user: sshUser,
    ssh_port: sshPort,
    remote_port: remotePort,
  };
}

export function normalizeKnownHostsText(raw: string): string {
  const lines = String(raw || "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0 && !line.startsWith("#"));
  for (const line of lines) {
    if (/[\0\r\n]/.test(line)) {
      throw new Error("known_hosts 包含非法控制字符");
    }
    const parts = line.split(/\s+/);
    if (parts.length < 3) {
      throw new Error(`known_hosts 行格式无效（应为 "<主机名> <密钥类型> <公钥>"）：${line.slice(0, 60)}`);
    }
  }
  return lines.length > 0 ? `${lines.join("\n")}\n` : "";
}

export interface ReverseRelayRosterSnippetInput {
  relayOrigin: string;
  nodeId: string;
  sshUser: string;
  remotePort: number;
  publicKey?: string;
  allowUpload?: boolean;
  originIp?: string;
  safelineIp?: string;
  originPort?: number;
}

/**
 * Generates the exact JSON roster accepted by `python scripts/render_reverse_relay.py roster.json outdir`.
 */
export function buildReverseRelayRosterJson(input: ReverseRelayRosterSnippetInput): string {
  const origin = String(input.relayOrigin || "https://nas.fogidc.com")
    .trim()
    .toLowerCase()
    .replace(/\/+$/, "");
  let cleanKey = "ssh-ed25519 <请先点击生成本机密钥>";
  if (input.publicKey && input.publicKey.trim()) {
    try {
      cleanKey = normalizeUnadornedEd25519PublicKey(input.publicKey);
    } catch {
      cleanKey = input.publicKey.trim();
    }
  }
  const roster = {
    origin,
    origin_ip: input.originIp || "172.17.0.1",
    safeline_ip: input.safelineIp || "172.17.0.2",
    origin_port: input.originPort || 34181,
    nodes: [
      {
        node_id: input.nodeId || "home-win-01",
        ssh_user: input.sshUser || "fog-r-win01",
        remote_port: Number(input.remotePort) || 34201,
        public_key: cleanKey,
        allow_upload: Boolean(input.allowUpload),
      },
    ],
  };
  return JSON.stringify(roster, null, 2);
}

export interface NasSshJumpConfigInput {
  nasUser?: string;
  jumpKeyPath?: string;
  nasKeyPath?: string;
  cnRelayHost?: string;
  usRelayHost?: string;
  sshPort?: number;
}

/**
 * Generates the operator `~/.ssh/config` snippet matching deploy/data-path/nas-access/README.zh-CN.md & ssh.html.
 */
export function buildNasSshJumpConfig(input: NasSshJumpConfigInput = {}): string {
  const nasUser = (input.nasUser || "<你的群晖账号>").trim() || "<你的群晖账号>";
  const jumpKey = (input.jumpKeyPath || "~/.ssh/id_ed25519_fognas_jump").trim();
  const nasKey = (input.nasKeyPath || "~/.ssh/id_ed25519").trim();
  const cnHost = (input.cnRelayHost || "140.210.12.189").trim();
  const usHost = (input.usRelayHost || "104.224.159.15").trim();
  const sshPort = Number(input.sshPort) || 22;

  return [
    "# FogNAS 群晖 SA6400 独立 SSH 跳板配置（与 deploy/data-path/nas-access 保持一致）",
    "# 使用方式：ssh fognas-sa6400-cn（国内 4H8G 主路）或 ssh fognas-sa6400-us（美国 2H2G 备路）",
    "",
    "Host fognas-jump-cn",
    `    HostName ${cnHost}`,
    `    Port ${sshPort}`,
    "    User fog-j-sa6400",
    `    IdentityFile ${jumpKey}`,
    "    IdentitiesOnly yes",
    "    StrictHostKeyChecking yes",
    "",
    "Host fognas-sa6400-cn",
    "    ProxyJump fognas-jump-cn",
    "    HostName 127.0.0.1",
    "    Port 34183",
    "    HostKeyAlias fognas-sa6400-internal",
    `    User ${nasUser}`,
    `    IdentityFile ${nasKey}`,
    "    IdentitiesOnly yes",
    "    StrictHostKeyChecking yes",
    "",
    "Host fognas-jump-us",
    `    HostName ${usHost}`,
    `    Port ${sshPort}`,
    "    User fog-j-sa6400",
    `    IdentityFile ${jumpKey}`,
    "    IdentitiesOnly yes",
    "    StrictHostKeyChecking yes",
    "",
    "Host fognas-sa6400-us",
    "    ProxyJump fognas-jump-us",
    "    HostName 127.0.0.1",
    "    Port 34183",
    "    HostKeyAlias fognas-sa6400-internal",
    `    User ${nasUser}`,
    `    IdentityFile ${nasKey}`,
    "    IdentitiesOnly yes",
    "    StrictHostKeyChecking yes",
  ].join("\n");
}
