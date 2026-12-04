import crypto from "node:crypto";
import os from "node:os";
import type {
  AccountRegisterPayload,
  CredentialBundleImport,
  ReceiverConfig,
} from "../shared/types.js";
import { type ProviderAgentPool, directJsonRequest } from "../engine/direct-http.js";
import type { ReceiverStore } from "./store.js";

function normalizeControlUrl(raw: string): string {
  const trimmed = raw.trim().replace(/\/+$/, "");
  if (!trimmed.startsWith("https://") && !trimmed.startsWith("http://")) {
    throw new Error("控制面地址必须以 https:// 或 http:// 开头");
  }
  return trimmed;
}

function buildDesktopNodeId(deviceName: string, suffix = ""): string {
  const platformTag =
    process.platform === "darwin" ? "mac" : process.platform === "win32" ? "win" : "lin";
  // Always enforce the dedicated desktop namespace (fs-win- / fs-mac- / fs-lin-)
  // so user input like "fs-cn-synology-sa6400" can NEVER collide with or hijack a NAS/VPS node.
  let slug = deviceName
    .trim()
    .toLowerCase()
    .replace(/^fs-(?:win|mac|lin|cn|us|hk|jp|sg)-/i, "")
    .replace(/^fs-/i, "")
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 32);
  if (!slug) {
    slug =
      os
        .hostname()
        .toLowerCase()
        .replace(/[^a-z0-9-]+/g, "-")
        .replace(/^-+|-+$/g, "")
        .slice(0, 24) || "desktop";
  }
  const cleanSuffix = suffix ? `-${suffix}` : "";
  return `fs-${platformTag}-${slug}${cleanSuffix}`.slice(0, 56);
}

/**
 * Mode A: Import existing node credential bundle (works immediately with current v.fogidc.com).
 */
export async function onboardWithCredentialBundle(
  store: ReceiverStore,
  pool: ProviderAgentPool,
  payload: CredentialBundleImport,
): Promise<{ config: ReceiverConfig; caFetched: boolean; note: string }> {
  const controlUrl = normalizeControlUrl(payload.controlUrl);
  const nodeId = payload.nodeId.trim();
  const nodeToken = payload.nodeToken.trim();
  if (!nodeId || !nodeToken) {
    throw new Error("节点 ID 和节点令牌 (node_token) 不能为空");
  }

  let caPath = store.loadConfig().providerCaPath;
  let caFetched = false;
  if (payload.providerCaPem && payload.providerCaPem.trim()) {
    caPath = store.saveProviderCaPem(payload.providerCaPem);
    caFetched = true;
  }

  // Verify the node token directly against /api/nodes/self (proxy-bypassed)
  const selfRes = await directJsonRequest<{ node_id?: string }>(`${controlUrl}/api/nodes/self`, {
    method: "GET",
    headers: { "X-Node-Token": nodeToken },
    timeoutMs: 15_000,
    caFilePath: caPath,
    pool,
  });
  const verifiedNodeId = (selfRes.data?.node_id || nodeId).trim();

  // Opportunistically fetch Provider CA from control plane if not provided in bundle
  if (!caFetched) {
    try {
      const caRes = await directJsonRequest<{ ca_pem?: string }>(
        `${controlUrl}/api/transfers/provider-ca`,
        {
          method: "GET",
          headers: { "X-Node-Token": nodeToken },
          timeoutMs: 10_000,
          pool,
        },
      );
      if (caRes.data?.ca_pem) {
        caPath = store.saveProviderCaPem(caRes.data.ca_pem);
        caFetched = true;
      }
    } catch {
      // Older control planes may not expose /provider-ca yet; user can paste PEM manually.
    }
  }

  const current = store.loadConfig();
  const next: ReceiverConfig = store.saveConfig({
    ...current,
    controlUrl,
    nodeId: verifiedNodeId,
    nodeToken,
    providerCaPath: caPath,
    deviceName: payload.deviceName?.trim() || verifiedNodeId,
    outputDir: payload.outputDir?.trim() || current.outputDir,
  });

  return {
    config: next,
    caFetched,
    note: caFetched
      ? `已验证节点 ${verifiedNodeId} 并同步 Provider CA 证书`
      : `已验证节点 ${verifiedNodeId}（如连接海外节点报 TLS 证书错误，请补充导入 Provider CA 证书）`,
  };
}

/**
 * Mode B: Login with control-plane admin account, register this Win/Mac device
 * as a consumer node, obtain its per-node token, and auto-sync Provider CA.
 */
export async function onboardWithAccountLogin(
  store: ReceiverStore,
  pool: ProviderAgentPool,
  payload: AccountRegisterPayload,
): Promise<{ config: ReceiverConfig; caFetched: boolean; note: string }> {
  const controlUrl = normalizeControlUrl(payload.controlUrl);
  const username = payload.username.trim();
  const password = payload.password;
  if (!username || !password) {
    throw new Error("请输入控制面管理员用户名和密码");
  }

  // 1. Authenticate admin session to get short-lived Bearer JWT
  const loginRes = await directJsonRequest<{ access_token?: string }>(
    `${controlUrl}/api/auth/login`,
    {
      method: "POST",
      body: { username, password },
      timeoutMs: 15_000,
      pool,
    },
  );
  const adminToken = loginRes.data?.access_token?.trim();
  if (!adminToken) {
    throw new Error("登录成功但未返回访问令牌");
  }

  const deviceName = payload.deviceName.trim() || store.loadConfig().deviceName;
  let nodeId = buildDesktopNodeId(deviceName);
  const osLabel =
    process.platform === "darwin"
      ? `macOS ${os.release()}`
      : process.platform === "win32"
        ? `Windows ${os.release()}`
        : `${os.type()} ${os.release()}`;

  const registerOne = async (candidateNodeId: string): Promise<string> => {
    const regRes = await directJsonRequest<{
      node_id?: string;
      access_token?: string;
      node_token?: string;
      token?: string;
    }>(`${controlUrl}/api/nodes/`, {
      method: "POST",
      headers: { Authorization: `Bearer ${adminToken}` },
      body: {
        node_id: candidateNodeId,
        name: deviceName,
        ip_address: "127.0.0.1",
        region: payload.region?.trim() || "cn-desktop",
        role: "consumer",
        roles: "consumer",
        capabilities: "http_range_consumer,direct_https,dynamic_chunk_reassignment",
        os_name: osLabel,
        architecture: process.arch,
        cpu_cores: os.cpus().length,
        memory_total_mb: Math.round(os.totalmem() / (1024 * 1024)),
        agent_version: "fognas-desktop-0.1.0",
        tags: `desktop,${process.platform},${process.arch}`,
        priority: 0,
      },
      timeoutMs: 15_000,
      pool,
    });
    return (regRes.data?.access_token || regRes.data?.node_token || regRes.data?.token || "").trim();
  };

  // 2. Register node as consumer; on 409 Conflict allocate a fresh suffixed desktop ID
  // instead of resetting an existing node's token (never kicks an existing NAS/PC offline).
  let nodeToken = "";
  try {
    nodeToken = await registerOne(nodeId);
  } catch (err) {
    const msg = (err as Error).message;
    if (msg.includes("409")) {
      nodeId = buildDesktopNodeId(deviceName, crypto.randomBytes(2).toString("hex"));
      nodeToken = await registerOne(nodeId);
    } else {
      throw err;
    }
  }

  if (!nodeToken) {
    throw new Error("控制面未返回节点令牌，请检查管理员权限或改用凭证包导入");
  }

  // 3. Auto-sync Provider CA bundle (or use manually provided PEM)
  let caPath = store.loadConfig().providerCaPath;
  let caFetched = false;
  if (payload.providerCaPem && payload.providerCaPem.trim()) {
    caPath = store.saveProviderCaPem(payload.providerCaPem);
    caFetched = true;
  } else {
    try {
      const caRes = await directJsonRequest<{ ca_pem?: string }>(
        `${controlUrl}/api/transfers/provider-ca`,
        {
          method: "GET",
          headers: { Authorization: `Bearer ${adminToken}` },
          timeoutMs: 10_000,
          pool,
        },
      );
      if (caRes.data?.ca_pem) {
        caPath = store.saveProviderCaPem(caRes.data.ca_pem);
        caFetched = true;
      }
    } catch {
      // Control plane may not yet have CP_TRANSFER_PROVIDER_CA_FILE configured
    }
  }

  const current = store.loadConfig();
  const next: ReceiverConfig = store.saveConfig({
    ...current,
    controlUrl,
    nodeId,
    nodeToken,
    providerCaPath: caPath,
    deviceName,
    outputDir: payload.outputDir?.trim() || current.outputDir,
  });

  return {
    config: next,
    caFetched,
    note: caFetched
      ? `已自动注册设备 ${nodeId} 并同步 Provider CA 证书`
      : `已自动注册设备 ${nodeId}（控制面未配置自动下发 Provider CA，可在设置中粘贴 CA PEM）`,
  };
}
