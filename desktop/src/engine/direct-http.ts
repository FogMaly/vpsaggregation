import fs from "node:fs";
import http from "node:http";
import https from "node:https";
import tls from "node:tls";
import { URL } from "node:url";

const USER_AGENT = "FogNAS-Desktop/0.1.0";

export class DirectHttpError extends Error {
  statusCode: number;
  bodyText: string;

  constructor(message: string, statusCode: number, bodyText = "") {
    super(message);
    this.name = "DirectHttpError";
    this.statusCode = statusCode;
    this.bodyText = bodyText;
  }
}

export interface ProviderAgentPool {
  getHttpsAgent(caFilePath?: string): https.Agent;
  getHttpAgent(): http.Agent;
  destroyAll(): void;
}

/**
 * Proxy-free HTTP/1.1 Keep-Alive agent pool.
 * Uses native `node:http` / `node:https` directly so Windows (`127.0.0.1:10808`)
 * and macOS system proxies are completely bypassed for both control plane and
 * overseas Provider TLS (`18444`) traffic.
 */
export function createDirectAgentPool(): ProviderAgentPool {
  const httpsAgents = new Map<string, { mtimeMs: number; checkedAtMs: number; agent: https.Agent }>();
  const CA_STAT_TTL_MS = 30_000;
  const httpAgent = new http.Agent({
    keepAlive: true,
    keepAliveMsecs: 10_000,
    maxSockets: 64,
    maxFreeSockets: 16,
  });

  function loadCaBundle(caFilePath?: string): string[] | undefined {
    const trimmed = (caFilePath ?? "").trim();
    if (!trimmed || !fs.existsSync(trimmed)) {
      return undefined;
    }
    const customPem = fs.readFileSync(trimmed, "utf8");
    // Combine system/Node root CAs with the FogNAS Provider CA bundle so both
    // public CA certificates (e.g. v.fogidc.com) and Provider IP-SAN certs verify.
    return [...tls.rootCertificates, customPem];
  }

  return {
    getHttpsAgent(caFilePath?: string): https.Agent {
      const key = (caFilePath ?? "").trim() || "__default__";
      const now = Date.now();
      const cached = httpsAgents.get(key);
      if (cached && now - cached.checkedAtMs < CA_STAT_TTL_MS) {
        return cached.agent;
      }
      let mtimeMs = 0;
      if (key !== "__default__" && fs.existsSync(key)) {
        try {
          mtimeMs = fs.statSync(key).mtimeMs;
        } catch {
          mtimeMs = 0;
        }
      }
      if (cached && cached.mtimeMs === mtimeMs) {
        cached.checkedAtMs = now;
        return cached.agent;
      }
      if (cached) {
        cached.agent.destroy();
      }
      const ca = loadCaBundle(caFilePath);
      const agent = new https.Agent({
        keepAlive: true,
        keepAliveMsecs: 10_000,
        maxSockets: 64,
        maxFreeSockets: 16,
        rejectUnauthorized: true,
        minVersion: "TLSv1.2",
        ...(ca ? { ca } : {}),
      });
      httpsAgents.set(key, { mtimeMs, checkedAtMs: now, agent });
      return agent;
    },

    getHttpAgent(): http.Agent {
      return httpAgent;
    },

    destroyAll(): void {
      httpAgent.destroy();
      for (const entry of httpsAgents.values()) {
        entry.agent.destroy();
      }
      httpsAgents.clear();
    },
  };
}

export interface DirectJsonOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  headers?: Record<string, string>;
  body?: unknown;
  timeoutMs?: number;
  caFilePath?: string;
  pool: ProviderAgentPool;
}

export async function directJsonRequest<T = unknown>(
  rawUrl: string,
  options: DirectJsonOptions,
): Promise<{ statusCode: number; data: T; headers: http.IncomingHttpHeaders }> {
  const parsed = new URL(rawUrl);
  const isHttps = parsed.protocol === "https:";
  if (!isHttps && parsed.protocol !== "http:") {
    throw new Error(`Unsupported URL protocol: ${parsed.protocol}`);
  }
  const method = options.method ?? "GET";
  const payload =
    options.body !== undefined ? Buffer.from(JSON.stringify(options.body), "utf8") : null;
  const timeoutMs = options.timeoutMs ?? 20_000;

  return new Promise((resolve, reject) => {
    const reqHeaders: Record<string, string> = {
      Accept: "application/json",
      "User-Agent": USER_AGENT,
      ...(options.headers ?? {}),
    };
    if (payload) {
      reqHeaders["Content-Type"] = "application/json";
      reqHeaders["Content-Length"] = String(payload.byteLength);
    }

    const reqOptions: https.RequestOptions = {
      protocol: parsed.protocol,
      hostname: parsed.hostname,
      port: parsed.port || (isHttps ? 443 : 80),
      path: `${parsed.pathname}${parsed.search}`,
      method,
      headers: reqHeaders,
      timeout: timeoutMs,
      agent: isHttps
        ? options.pool.getHttpsAgent(options.caFilePath)
        : options.pool.getHttpAgent(),
    };

    const req = (isHttps ? https.request : http.request)(reqOptions, (res) => {
      const chunks: Buffer[] = [];
      let total = 0;
      const maxBytes = 16 * 1024 * 1024;
      res.on("data", (chunk: Buffer) => {
        total += chunk.byteLength;
        if (total > maxBytes) {
          res.destroy(new Error("Control-plane response exceeded 16 MiB limit"));
          return;
        }
        chunks.push(chunk);
      });
      res.on("end", () => {
        const text = Buffer.concat(chunks).toString("utf8");
        const statusCode = res.statusCode ?? 500;
        if (statusCode >= 400) {
          let detail = text.slice(0, 300);
          try {
            const parsedErr = JSON.parse(text) as { detail?: unknown };
            if (typeof parsedErr.detail === "string") {
              detail = parsedErr.detail;
            }
          } catch {
            // keep raw text
          }
          reject(new DirectHttpError(`HTTP ${statusCode}: ${detail}`, statusCode, text));
          return;
        }
        if (!text.trim()) {
          resolve({ statusCode, data: {} as T, headers: res.headers });
          return;
        }
        try {
          resolve({ statusCode, data: JSON.parse(text) as T, headers: res.headers });
        } catch (err) {
          reject(
            new Error(
              `Invalid JSON from ${parsed.pathname}: ${(err as Error).message} (${text.slice(0, 120)})`,
            ),
          );
        }
      });
    });

    req.on("timeout", () => {
      req.destroy(new Error(`Request timed out after ${timeoutMs}ms (${parsed.pathname})`));
    });
    req.on("error", reject);
    if (payload) req.write(payload);
    req.end();
  });
}

export interface DirectBinaryRangeOptions {
  method?: "GET" | "HEAD";
  headers: Record<string, string>;
  timeoutMs: number;
  caFilePath?: string;
  pool: ProviderAgentPool;
  signal?: AbortSignal;
  expectedLength?: number;
}

/**
 * Direct proxy-free HTTP/1.1 Keep-Alive Range fetch against overseas Providers.
 */
export async function directBinaryRequest(
  rawUrl: string,
  options: DirectBinaryRangeOptions,
): Promise<{ statusCode: number; headers: http.IncomingHttpHeaders; body: Buffer }> {
  const parsed = new URL(rawUrl);
  const isHttps = parsed.protocol === "https:";
  if (!isHttps && parsed.protocol !== "http:") {
    throw new Error(`Unsupported Provider URL protocol: ${parsed.protocol}`);
  }

  return new Promise((resolve, reject) => {
    if (options.signal?.aborted) {
      reject(new Error("aborted"));
      return;
    }

    const reqOptions: https.RequestOptions = {
      protocol: parsed.protocol,
      hostname: parsed.hostname,
      port: parsed.port || (isHttps ? 443 : 80),
      path: `${parsed.pathname}${parsed.search}`,
      method: options.method ?? "GET",
      headers: {
        "Accept-Encoding": "identity",
        Connection: "keep-alive",
        "User-Agent": USER_AGENT,
        ...options.headers,
      },
      timeout: options.timeoutMs,
      agent: isHttps
        ? options.pool.getHttpsAgent(options.caFilePath)
        : options.pool.getHttpAgent(),
    };

    let settled = false;
    const finish = (err: Error | null, value?: { statusCode: number; headers: http.IncomingHttpHeaders; body: Buffer }) => {
      if (settled) return;
      settled = true;
      options.signal?.removeEventListener("abort", onAbort);
      if (err) reject(err);
      else if (value) resolve(value);
    };

    const req = (isHttps ? https.request : http.request)(reqOptions, (res) => {
      const statusCode = res.statusCode ?? 500;
      if (options.method === "HEAD") {
        res.resume();
        res.on("end", () => finish(null, { statusCode, headers: res.headers, body: Buffer.alloc(0) }));
        return;
      }
      const chunks: Buffer[] = [];
      let total = 0;
      const limit = options.expectedLength !== undefined ? options.expectedLength + 65536 : 64 * 1024 * 1024;
      res.on("data", (buf: Buffer) => {
        total += buf.byteLength;
        if (total > limit) {
          res.destroy(new Error(`Provider response exceeded expected size (${limit})`));
          return;
        }
        chunks.push(buf);
      });
      res.on("aborted", () => {
        finish(new Error("Provider stream aborted before completion"));
      });
      res.on("error", (err) => finish(err));
      res.on("end", () => {
        if (statusCode >= 400) {
          const text = Buffer.concat(chunks).toString("utf8").slice(0, 200);
          finish(new DirectHttpError(`Provider HTTP ${statusCode}: ${text}`, statusCode, text));
          return;
        }
        finish(null, { statusCode, headers: res.headers, body: Buffer.concat(chunks) });
      });
    });

    const onAbort = () => {
      req.destroy(new Error("aborted"));
      finish(new Error("aborted"));
    };
    options.signal?.addEventListener("abort", onAbort, { once: true });

    req.on("timeout", () => {
      req.destroy(new Error(`Provider request timed out (${options.timeoutMs}ms)`));
    });
    req.on("error", (err) => finish(err));
    req.end();
  });
}

export interface DirectBinaryUploadOptions {
  method?: "PUT" | "POST";
  headers?: Record<string, string>;
  body: Buffer;
  timeoutMs?: number;
  caFilePath?: string;
  pool: ProviderAgentPool;
  signal?: AbortSignal;
}

export async function directBinaryUpload<T = unknown>(
  rawUrl: string,
  options: DirectBinaryUploadOptions,
): Promise<{ statusCode: number; data: T }> {
  const parsed = new URL(rawUrl);
  const isHttps = parsed.protocol === "https:";
  if (!isHttps && parsed.protocol !== "http:") {
    throw new Error(`Unsupported upload URL protocol: ${parsed.protocol}`);
  }
  if (options.signal?.aborted) {
    throw new Error("aborted");
  }
  const timeoutMs = options.timeoutMs ?? 60_000;

  return new Promise((resolve, reject) => {
    const reqOptions: https.RequestOptions = {
      protocol: parsed.protocol,
      hostname: parsed.hostname,
      port: parsed.port || (isHttps ? 443 : 80),
      path: `${parsed.pathname}${parsed.search}`,
      method: options.method ?? "PUT",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/octet-stream",
        "Content-Length": String(options.body.byteLength),
        "User-Agent": USER_AGENT,
        ...(options.headers ?? {}),
      },
      timeout: timeoutMs,
      agent: isHttps
        ? options.pool.getHttpsAgent(options.caFilePath)
        : options.pool.getHttpAgent(),
    };

    let settled = false;
    const finish = (err: Error | null, value?: { statusCode: number; data: T }) => {
      if (settled) return;
      settled = true;
      options.signal?.removeEventListener("abort", onAbort);
      if (err) reject(err);
      else if (value) resolve(value);
    };

    const req = (isHttps ? https.request : http.request)(reqOptions, (res) => {
      const chunks: Buffer[] = [];
      res.on("data", (c: Buffer) => chunks.push(c));
      res.on("error", (err) => finish(err));
      res.on("end", () => {
        const text = Buffer.concat(chunks).toString("utf8");
        const statusCode = res.statusCode ?? 500;
        if (statusCode >= 400) {
          let detail = text.slice(0, 300);
          try {
            const parsedErr = JSON.parse(text) as { detail?: unknown };
            if (typeof parsedErr.detail === "string") detail = parsedErr.detail;
          } catch {
            // ignore
          }
          finish(new DirectHttpError(`Upload HTTP ${statusCode}: ${detail}`, statusCode, text));
          return;
        }
        try {
          finish(null, { statusCode, data: (text.trim() ? JSON.parse(text) : {}) as T });
        } catch (err) {
          finish(new Error(`Invalid JSON from upload endpoint: ${(err as Error).message}`));
        }
      });
    });

    const onAbort = () => {
      req.destroy(new Error("aborted"));
      finish(new Error("aborted"));
    };
    options.signal?.addEventListener("abort", onAbort, { once: true });

    req.on("timeout", () => {
      req.destroy(new Error(`Upload chunk timed out after ${timeoutMs}ms`));
    });
    req.on("error", (err) => finish(err));
    req.end(options.body);
  });
}
