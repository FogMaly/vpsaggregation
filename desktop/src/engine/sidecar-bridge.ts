import { spawn, type ChildProcess } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import readline from "node:readline";

export interface SidecarUploadFileSpec {
  local_path: string;
  rel_path: string;
  target_folder?: string;
  target_volume?: string;
  target_account?: string;
}

export interface SidecarUploadBatchRequest {
  control_url: string;
  node_token: string;
  target_node_id: string;
  provider_ca_path?: string;
  enable_micro_bundles?: boolean;
  small_file_threshold_bytes?: number;
  target_bundle_bytes?: number;
  max_concurrent_uploads?: number;
  chunk_concurrency_per_file?: number;
  files: SidecarUploadFileSpec[];
}

export interface SidecarUploadTaskSnapshot {
  task_id: string;
  display_name: string;
  is_micro_bundle: boolean;
  bundled_file_count: number;
  status: string;
  total_bytes: number;
  done_bytes: number;
  speed_mbps: number;
  mode: string | null;
  content_hash: string | null;
  error: string | null;
}

export interface SidecarFetchRequest {
  control_url: string;
  node_id: string;
  node_token: string;
  content_hash: string;
  output_dir: string;
  provider_ca_path?: string;
  source_node_id?: string;
}

export interface SidecarFetchSnapshot {
  task_id: string;
  fetch_id: string | null;
  content_hash: string;
  file_name: string;
  /** requesting | waiting_source | receiving | completed | failed | cancelled */
  status: string;
  total_bytes: number;
  done_bytes: number;
  speed_mbps: number;
  saved_path: string | null;
  error: string | null;
}

export interface SidecarBundlePreview {
  bundle_count: number;
  bundled_file_count: number;
  standalone_file_count: number;
  bundles: Array<{
    file_count: number;
    total_raw_bytes: number;
    target_volume: string | null;
    target_account: string | null;
    sample_paths: string[];
  }>;
}

export interface SidecarHealth {
  ok: boolean;
  engine: string;
  version: string;
  tracked_tasks: number;
}

interface ReadyHandshake {
  ready: boolean;
  engine: string;
  host: string;
  port: number;
  token: string;
}

/** Locate the compiled Rust `fognas-sidecar` executable across bundled and dev workspace paths. */
export function resolveSidecarBinaryPath(explicitPath?: string): string | null {
  const exeName = process.platform === "win32" ? "fognas-sidecar.exe" : "fognas-sidecar";
  const candidates: string[] = [];

  if (explicitPath && explicitPath.trim()) {
    candidates.push(path.resolve(explicitPath.trim()));
  }
  if (process.env.FOGNAS_SIDECAR_BIN && process.env.FOGNAS_SIDECAR_BIN.trim()) {
    candidates.push(path.resolve(process.env.FOGNAS_SIDECAR_BIN.trim()));
  }

  // Packaged beside fognasd.cjs / electron-main.cjs
  const cwd = process.cwd();
  candidates.push(path.join(cwd, "dist", "desktop", "bin", exeName));
  candidates.push(path.join(cwd, "bin", exeName));
  // Dev workspace cargo release build
  candidates.push(path.resolve(cwd, "..", "rust", "target", "release", exeName));
  candidates.push(path.resolve(cwd, "rust", "target", "release", exeName));

  if (typeof __dirname === "string") {
    candidates.push(path.join(__dirname, "bin", exeName));
    candidates.push(path.resolve(__dirname, "..", "..", "..", "rust", "target", "release", exeName));
  }

  for (const cand of candidates) {
    try {
      if (fs.existsSync(cand) && fs.statSync(cand).isFile()) {
        return cand;
      }
    } catch {
      // ignore
    }
  }
  return null;
}

function loopbackJsonRequest<T>(
  baseUrl: string,
  token: string,
  method: "GET" | "POST",
  urlPath: string,
  body?: unknown,
  timeoutMs = 600_000,
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const parsed = new URL(urlPath, baseUrl);
    const payload = body === undefined ? null : Buffer.from(JSON.stringify(body), "utf8");
    const req = http.request(
      {
        hostname: parsed.hostname,
        port: Number(parsed.port),
        path: `${parsed.pathname}${parsed.search}`,
        method,
        // 0 = no idle timeout (long batches reply only when finished; sidecar death closes the socket)
        ...(timeoutMs > 0 ? { timeout: timeoutMs } : {}),
        headers: {
          Accept: "application/json",
          "X-Sidecar-Token": token,
          ...(payload
            ? {
                "Content-Type": "application/json",
                "Content-Length": String(payload.byteLength),
              }
            : {}),
        },
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on("data", (c: Buffer) => chunks.push(c));
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          const code = res.statusCode ?? 0;
          if (code < 200 || code >= 300) {
            reject(new Error(`fognas-sidecar ${method} ${urlPath} failed: HTTP ${code} ${text.slice(0, 200)}`));
            return;
          }
          try {
            resolve(JSON.parse(text) as T);
          } catch (err) {
            reject(new Error(`fognas-sidecar returned invalid JSON: ${(err as Error).message}`));
          }
        });
      },
    );
    req.on("error", reject);
    req.on("timeout", () => {
      req.destroy(new Error(`fognas-sidecar request timed out after ${timeoutMs}ms`));
    });
    if (payload) req.write(payload);
    req.end();
  });
}

/**
 * Manages a single local `fognas-sidecar` child process bound to loopback (`127.0.0.1:0`)
 * with per-session random authentication token and automatic clean teardown.
 */
export class FogNasSidecarBridge {
  private readonly binaryPath: string | null;
  private child: ChildProcess | null = null;
  private endpoint: { baseUrl: string; token: string } | null = null;
  private starting: Promise<{ baseUrl: string; token: string }> | null = null;
  private disposed = false;

  constructor(explicitBinaryPath?: string) {
    this.binaryPath = resolveSidecarBinaryPath(explicitBinaryPath);
  }

  isAvailable(): boolean {
    return !this.disposed && Boolean(this.binaryPath);
  }

  getBinaryPath(): string | null {
    return this.binaryPath;
  }

  async ensureStarted(): Promise<{ baseUrl: string; token: string }> {
    if (this.disposed) {
      throw new Error("fognas-sidecar bridge has been shut down");
    }
    if (this.endpoint && this.child && !this.child.killed && this.child.exitCode === null) {
      return this.endpoint;
    }
    if (this.starting) {
      return this.starting;
    }
    if (!this.binaryPath) {
      throw new Error("fognas-sidecar binary not found");
    }

    const binPath = this.binaryPath;
    this.starting = new Promise<{ baseUrl: string; token: string }>((resolve, reject) => {
      const token = crypto.randomBytes(24).toString("hex");
      const proc = spawn(binPath, ["--host", "127.0.0.1", "--port", "0"], {
        env: {
          ...process.env,
          FOGNAS_SIDECAR_TOKEN: token,
          RUST_LOG: process.env.FOGNAS_SIDECAR_LOG || "fognas_sidecar=warn",
        },
        stdio: ["ignore", "pipe", "pipe"],
        windowsHide: true,
      });

      this.child = proc;
      // Drain stderr so a chatty/panicking sidecar can never block on a full pipe.
      proc.stderr?.resume();
      let settled = false;
      const timer = setTimeout(() => {
        if (!settled) {
          settled = true;
          proc.kill();
          reject(new Error("fognas-sidecar failed to emit ready handshake within 6s"));
        }
      }, 6_000);

      const rl = readline.createInterface({ input: proc.stdout });
      rl.on("line", (line) => {
        const trimmed = line.trim();
        if (!trimmed.startsWith("{")) return;
        try {
          const parsed = JSON.parse(trimmed) as ReadyHandshake;
          if (parsed.ready && parsed.port > 0 && parsed.token) {
            if (!settled) {
              settled = true;
              clearTimeout(timer);
              const ep = {
                baseUrl: `http://${parsed.host}:${parsed.port}`,
                token: parsed.token,
              };
              this.endpoint = ep;
              resolve(ep);
            }
          }
        } catch {
          // ignore non-handshake lines
        }
      });

      proc.once("error", (err) => {
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          reject(err);
        }
      });

      proc.once("exit", (code, signal) => {
        this.endpoint = null;
        if (this.child === proc) {
          this.child = null;
        }
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          reject(new Error(`fognas-sidecar exited early (code=${code}, signal=${signal})`));
        }
      });
    }).finally(() => {
      this.starting = null;
    });

    return this.starting;
  }

  async health(): Promise<SidecarHealth> {
    const ep = await this.ensureStarted();
    return loopbackJsonRequest<SidecarHealth>(ep.baseUrl, ep.token, "GET", "/health", undefined, 5_000);
  }

  async planBundles(
    files: SidecarUploadFileSpec[],
    options?: { smallFileThresholdBytes?: number; targetBundleBytes?: number },
  ): Promise<SidecarBundlePreview> {
    const ep = await this.ensureStarted();
    return loopbackJsonRequest<SidecarBundlePreview>(
      ep.baseUrl,
      ep.token,
      "POST",
      "/api/v1/uploads/plan-bundles",
      {
        files,
        ...(options?.smallFileThresholdBytes
          ? { small_file_threshold_bytes: options.smallFileThresholdBytes }
          : {}),
        ...(options?.targetBundleBytes
          ? { target_bundle_bytes: options.targetBundleBytes }
          : {}),
      },
      15_000,
    );
  }

  async uploadBatch(req: SidecarUploadBatchRequest): Promise<SidecarUploadTaskSnapshot[]> {
    const ep = await this.ensureStarted();
    return loopbackJsonRequest<SidecarUploadTaskSnapshot[]>(
      ep.baseUrl,
      ep.token,
      "POST",
      "/api/v1/uploads/batch",
      req,
      0,
    );
  }

  async listTasks(): Promise<SidecarUploadTaskSnapshot[]> {
    const ep = await this.ensureStarted();
    return loopbackJsonRequest<SidecarUploadTaskSnapshot[]>(
      ep.baseUrl,
      ep.token,
      "GET",
      "/api/v1/tasks",
      undefined,
      5_000,
    );
  }

  /** Cancel one sidecar upload task; the batch call then reports it as cancelled. */
  async cancelTask(taskId: string): Promise<boolean> {
    const ep = await this.ensureStarted();
    const res = await loopbackJsonRequest<{ ok: boolean }>(
      ep.baseUrl,
      ep.token,
      "POST",
      `/api/v1/uploads/cancel/${encodeURIComponent(taskId)}`,
      undefined,
      5_000,
    );
    return Boolean(res?.ok);
  }

  /**
   * Download a file the storage device (NAS) holds onto this device over relay-v2 (fetch).
   * Resolves when it is saved, failed or cancelled; progress is on `listFetches()`.
   */
  async fetchFile(req: SidecarFetchRequest): Promise<SidecarFetchSnapshot> {
    const ep = await this.ensureStarted();
    return loopbackJsonRequest<SidecarFetchSnapshot>(ep.baseUrl, ep.token, "POST", "/api/v1/fetches", req, 0);
  }

  async listFetches(): Promise<SidecarFetchSnapshot[]> {
    const ep = await this.ensureStarted();
    return loopbackJsonRequest<SidecarFetchSnapshot[]>(ep.baseUrl, ep.token, "GET", "/api/v1/fetches", undefined, 5_000);
  }

  async cancelFetch(taskId: string): Promise<boolean> {
    const ep = await this.ensureStarted();
    const res = await loopbackJsonRequest<{ ok: boolean }>(
      ep.baseUrl,
      ep.token,
      "POST",
      `/api/v1/fetches/cancel/${encodeURIComponent(taskId)}`,
      undefined,
      5_000,
    );
    return Boolean(res?.ok);
  }

  async stop(): Promise<void> {
    this.disposed = true;
    await this.terminate();
  }

  /** Kill the running sidecar (aborting its in-flight uploads) but allow a later restart. */
  async abort(): Promise<void> {
    await this.terminate();
  }

  private async terminate(): Promise<void> {
    const proc = this.child;
    this.child = null;
    this.endpoint = null;
    if (!proc || proc.killed || proc.exitCode !== null) return;
    await new Promise<void>((resolve) => {
      const killTimer = setTimeout(() => {
        try {
          proc.kill("SIGKILL");
        } catch {
          // ignore
        }
        resolve();
      }, 2_000);
      proc.once("exit", () => {
        clearTimeout(killTimer);
        resolve();
      });
      try {
        proc.kill();
      } catch {
        clearTimeout(killTimer);
        resolve();
      }
    });
  }
}
