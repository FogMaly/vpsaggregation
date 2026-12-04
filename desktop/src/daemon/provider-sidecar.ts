import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {
  normalizeKnownHostsText,
  normalizeReverseRelayConfig,
  normalizeUnadornedEd25519PublicKey,
} from "../shared/reverse-relay-config.js";
import type {
  ReverseProviderConfigurePayload,
  ReverseProviderRelayConfig,
  ReverseProviderRunState,
  ReverseProviderStatus,
} from "../shared/types.js";

const MAX_RECENT_LOGS = 40;
const MAX_SHARE_SCAN_ENTRIES = 500;

function isRegularFile(targetPath: string): boolean {
  try {
    const st = fs.lstatSync(targetPath);
    return st.isFile() && !st.isSymbolicLink();
  } catch {
    return false;
  }
}

function assertNotSymlink(targetPath: string): void {
  try {
    const st = fs.lstatSync(targetPath);
    if (st.isSymbolicLink()) {
      throw new Error(`拒绝访问符号链接路径：${path.basename(targetPath)}`);
    }
  } catch (err) {
    if ((err as NodeJS.ErrnoException)?.code === "ENOENT") return;
    throw err;
  }
}

function redactLogLine(line: string): string {
  return line
    .replace(/(Bearer\s+)[A-Za-z0-9._~+/=-]+/gi, "$1[REDACTED]")
    .replace(/(X-Node-Token[:=]\s*)[A-Za-z0-9._~+/=-]+/gi, "$1[REDACTED]");
}

function restrictSecretFileAcl(filePath: string): void {
  if (process.platform !== "win32") {
    try {
      fs.chmodSync(filePath, 0o600);
    } catch {
      // ignore chmod errors on unsupported filesystems
    }
    return;
  }
  const candidates = Array.from(
    new Set(
      [
        (() => {
          try {
            return os.userInfo().username;
          } catch {
            return "";
          }
        })(),
        process.env.USERNAME || "",
      ].filter(Boolean),
    ),
  );
  const icacls = path.join(process.env.SystemRoot || "C:\\Windows", "System32", "icacls.exe");
  for (const user of candidates) {
    try {
      execFileSync(icacls, [filePath, "/inheritance:r", "/grant:r", `${user}:(R,W)`], {
        stdio: "ignore",
        windowsHide: true,
        timeout: 4000,
      });
      return;
    } catch {
      // try next username form
    }
  }
}

export interface WindowsProviderOptions {
  homeRoot: string;
  onLog?: (level: "info" | "warn" | "error", message: string) => void;
}

export class WindowsProviderController {
  readonly homeRoot: string;
  readonly relayDir: string;
  readonly shareDir: string;
  readonly configPath: string;
  readonly tokenPath: string;
  readonly privateKeyPath: string;
  readonly publicKeyPath: string;
  readonly knownHostsPath: string;
  readonly providerCaPath: string;
  readonly disabledFlagPath: string;
  private readonly modulesPath: string;
  private readonly onLog?: (level: "info" | "warn" | "error", message: string) => void;

  private child: ChildProcess | undefined;
  private timer: NodeJS.Timeout | undefined;
  private reportedMissingRuntime = false;
  private startedAt: string | null = null;
  private lastExitCode: number | null = null;
  private lastError: string | null = null;
  private recentLogs: string[] = [];
  private runtimeProbeCache: {
    checkedAt: number;
    pythonAvailable: boolean;
    pythonVersion: string;
    sshAvailable: boolean;
    sshPath: string;
  } | null = null;

  constructor(opts: WindowsProviderOptions) {
    this.homeRoot = path.resolve(opts.homeRoot);
    this.onLog = opts.onLog;
    this.relayDir = path.join(this.homeRoot, "provider-relay");
    this.shareDir = path.join(this.homeRoot, "provider-share");
    this.configPath = path.join(this.relayDir, "relay.json");
    this.tokenPath = path.join(this.relayDir, "node.token");
    this.privateKeyPath = path.join(this.relayDir, "id_ed25519");
    this.publicKeyPath = path.join(this.relayDir, "id_ed25519.pub");
    this.knownHostsPath = path.join(this.relayDir, "known_hosts");
    this.providerCaPath = path.join(this.relayDir, "provider-ca.pem");
    this.disabledFlagPath = path.join(this.relayDir, ".disabled");

    const entryPoint = path.resolve(process.argv[1] || "");
    this.modulesPath = entryPoint.endsWith(".cjs")
      ? path.join(path.dirname(entryPoint), "provider-agent")
      : path.resolve(path.dirname(entryPoint), "../../../control-plane");
  }

  private pushLog(level: "info" | "warn" | "error", line: string): void {
    const clean = redactLogLine(line).trim();
    if (!clean) return;
    const stamped = `[${new Date().toLocaleTimeString("zh-CN", { hour12: false })}] ${clean}`;
    this.recentLogs.push(stamped);
    if (this.recentLogs.length > MAX_RECENT_LOGS) {
      this.recentLogs = this.recentLogs.slice(-MAX_RECENT_LOGS);
    }
    this.onLog?.(level, clean);
  }

  private probeRuntime(force = false): {
    pythonAvailable: boolean;
    pythonVersion: string;
    sshAvailable: boolean;
    sshPath: string;
  } {
    const now = Date.now();
    if (!force && this.runtimeProbeCache && now - this.runtimeProbeCache.checkedAt < 60_000) {
      return this.runtimeProbeCache;
    }
    const isWin = process.platform === "win32";
    const sshPath = isWin
      ? path.join(process.env.SystemRoot || "C:\\Windows", "System32", "OpenSSH", "ssh.exe")
      : "/usr/bin/ssh";
    const sshAvailable = isRegularFile(sshPath);

    let pythonAvailable = false;
    let pythonVersion = "";
    if (isWin) {
      try {
        const out = execFileSync("py.exe", ["-3", "-I", "-B", "--version"], {
          encoding: "utf8",
          windowsHide: true,
          timeout: 3000,
        }).trim();
        pythonAvailable = out.toLowerCase().startsWith("python 3");
        pythonVersion = out;
      } catch {
        pythonAvailable = false;
        pythonVersion = "";
      }
    }

    this.runtimeProbeCache = {
      checkedAt: now,
      pythonAvailable,
      pythonVersion,
      sshAvailable,
      sshPath,
    };
    return this.runtimeProbeCache;
  }

  private isDisabled(): boolean {
    return fs.existsSync(this.disabledFlagPath);
  }

  private readParsedConfig(): { config: ReverseProviderRelayConfig | null; parseError: string | null } {
    if (!isRegularFile(this.configPath)) {
      return { config: null, parseError: null };
    }
    try {
      const raw = fs.readFileSync(this.configPath, "utf8").replace(/^\uFEFF/, "");
      const parsed = JSON.parse(raw) as Record<string, unknown>;
      const normalized = normalizeReverseRelayConfig({
        controlUrl: String(parsed.control_url ?? ""),
        nodeId: String(parsed.node_id ?? ""),
        relayOrigin: String(parsed.relay_origin ?? ""),
        sshHost: String(parsed.ssh_host ?? ""),
        sshUser: String(parsed.ssh_user ?? ""),
        sshPort: Number(parsed.ssh_port ?? 22),
        remotePort: Number(parsed.remote_port ?? 0),
      });
      return { config: normalized, parseError: null };
    } catch (err) {
      return { config: null, parseError: (err as Error).message };
    }
  }

  private readUnadornedPublicKey(): string {
    if (!isRegularFile(this.publicKeyPath)) return "";
    try {
      const raw = fs.readFileSync(this.publicKeyPath, "utf8");
      return normalizeUnadornedEd25519PublicKey(raw);
    } catch {
      return "";
    }
  }

  private scanShareStats(): { fileCount: number; totalBytes: number } {
    if (!fs.existsSync(this.shareDir)) return { fileCount: 0, totalBytes: 0 };
    let fileCount = 0;
    let totalBytes = 0;
    let scanned = 0;
    const walk = (dir: string, depth: number) => {
      if (depth > 4 || scanned >= MAX_SHARE_SCAN_ENTRIES) return;
      let entries: fs.Dirent[];
      try {
        entries = fs.readdirSync(dir, { withFileTypes: true });
      } catch {
        return;
      }
      for (const entry of entries) {
        if (scanned >= MAX_SHARE_SCAN_ENTRIES) break;
        scanned += 1;
        if (entry.name.startsWith(".")) continue;
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          walk(full, depth + 1);
        } else if (entry.isFile()) {
          try {
            const st = fs.statSync(full);
            fileCount += 1;
            totalBytes += st.size;
          } catch {
            // ignore vanished file
          }
        }
      }
    };
    walk(this.shareDir, 0);
    return { fileCount, totalBytes };
  }

  private hasAllRequiredFiles(): boolean {
    return (
      isRegularFile(this.configPath) &&
      isRegularFile(this.tokenPath) &&
      isRegularFile(this.privateKeyPath) &&
      isRegularFile(this.knownHostsPath)
    );
  }

  start(): void {
    if (process.platform !== "win32") return;
    if (this.timer) return;
    this.reconcile();
    this.timer = setInterval(() => this.reconcile(), 15_000);
    this.timer.unref();
  }

  stop(): void {
    if (this.timer) {
      clearInterval(this.timer);
      this.timer = undefined;
    }
    this.stopChild();
  }

  private stopChild(): void {
    const running = this.child;
    if (!running) return;
    this.child = undefined;
    try {
      running.stdin?.end();
    } catch {
      // ignore
    }
    const killer = setTimeout(() => {
      try {
        if (running.exitCode === null && !running.killed) {
          running.kill();
        }
      } catch {
        // ignore
      }
    }, 3000);
    killer.unref();
  }

  reconcile(): void {
    if (process.platform !== "win32") return;
    if (this.isDisabled() || !this.hasAllRequiredFiles()) {
      if (this.child) {
        this.stopChild();
      }
      return;
    }
    if (this.child) return;

    const { parseError } = this.readParsedConfig();
    if (parseError) {
      this.lastError = parseError;
      return;
    }

    try {
      fs.mkdirSync(this.shareDir, { recursive: true });
    } catch {
      this.lastError = "无法创建专用共享目录 provider-share";
      this.pushLog("error", this.lastError);
      return;
    }

    this.lastError = null;
    this.lastExitCode = null;
    const running = spawn(
      "py.exe",
      [
        "-3",
        "-I",
        "-B",
        "-c",
        "import sys; sys.path.insert(0, sys.argv.pop(1)); from app.agent.provider_reverse import main; sys.exit(main())",
        this.modulesPath,
        "--config",
        this.configPath,
        "--root",
        this.shareDir,
        "--stop-on-stdin-eof",
      ],
      {
        stdio: ["pipe", "ignore", "pipe"],
        windowsHide: true,
      },
    );
    this.child = running;
    this.startedAt = new Date().toISOString();
    this.pushLog("info", `已启动 Windows 反向中继 Provider（PID ${running.pid ?? "-"}）`);

    running.stdin?.on("error", () => {});

    let stderrBuf = "";
    running.stderr?.setEncoding("utf8");
    running.stderr?.on("data", (chunk: string) => {
      stderrBuf += chunk;
      const lines = stderrBuf.split(/\r?\n/);
      stderrBuf = lines.pop() ?? "";
      for (const line of lines) {
        const trimmed = line.trim();
        if (!trimmed) continue;
        const level = /\bERROR\b|failed|permission denied|refused/i.test(trimmed)
          ? "error"
          : /\bWARNING\b/i.test(trimmed)
            ? "warn"
            : "info";
        if (level === "error") {
          this.lastError = redactLogLine(trimmed);
        }
        this.pushLog(level, trimmed);
      }
    });

    running.on("error", () => {
      if (!this.reportedMissingRuntime) {
        this.lastError = "缺少 Python 3 启动器（py.exe），请先安装 Windows Python 3";
        this.pushLog("error", this.lastError);
        this.reportedMissingRuntime = true;
      }
    });

    running.on("close", (code) => {
      if (stderrBuf.trim()) {
        this.pushLog("info", stderrBuf.trim());
        stderrBuf = "";
      }
      if (this.child === running) {
        this.child = undefined;
      }
      this.lastExitCode = typeof code === "number" ? code : null;
      if (typeof code === "number" && code !== 0 && !this.isDisabled()) {
        this.pushLog("warn", `反向中继进程已退出（exit=${code}），将在 15 秒内自动重连`);
      }
    });
  }

  generateKeypair(force = false): ReverseProviderStatus {
    fs.mkdirSync(this.relayDir, { recursive: true });
    assertNotSymlink(this.privateKeyPath);
    assertNotSymlink(this.publicKeyPath);

    const sshKeygen =
      process.platform === "win32"
        ? path.join(process.env.SystemRoot || "C:\\Windows", "System32", "OpenSSH", "ssh-keygen.exe")
        : "ssh-keygen";
    if (process.platform === "win32" && !isRegularFile(sshKeygen)) {
      throw new Error("未检测到 Windows OpenSSH 客户端（ssh-keygen.exe），请在系统可选功能中安装 OpenSSH 客户端");
    }

    if (isRegularFile(this.privateKeyPath) && !force) {
      restrictSecretFileAcl(this.privateKeyPath);
      if (!isRegularFile(this.publicKeyPath)) {
        const derived = execFileSync(sshKeygen, ["-y", "-f", this.privateKeyPath], {
          encoding: "utf8",
          windowsHide: true,
          timeout: 8000,
        });
        const cleanPub = normalizeUnadornedEd25519PublicKey(derived);
        fs.writeFileSync(this.publicKeyPath, `${cleanPub}\n`, "utf8");
      }
      return this.getStatus();
    }

    if (force) {
      if (isRegularFile(this.privateKeyPath)) fs.unlinkSync(this.privateKeyPath);
      if (isRegularFile(this.publicKeyPath)) fs.unlinkSync(this.publicKeyPath);
    }

    execFileSync(
      sshKeygen,
      ["-t", "ed25519", "-N", "", "-C", "fognas-reverse-provider", "-f", this.privateKeyPath],
      {
        stdio: "ignore",
        windowsHide: true,
        timeout: 10_000,
      },
    );
    restrictSecretFileAcl(this.privateKeyPath);
    const cleanPub = this.readUnadornedPublicKey();
    if (!cleanPub) {
      throw new Error("Ed25519 密钥生成完成，但未能读取有效公钥");
    }
    this.pushLog("info", force ? "已重新生成本机反向中继 Ed25519 密钥对" : "已生成本机反向中继 Ed25519 密钥对");
    return this.getStatus();
  }

  configure(
    payload: ReverseProviderConfigurePayload,
    defaults: { controlUrl: string; nodeToken: string; providerCaPath: string },
  ): ReverseProviderStatus {
    const normalized = normalizeReverseRelayConfig({
      controlUrl: payload.controlUrl || defaults.controlUrl,
      nodeId: payload.nodeId,
      relayOrigin: payload.relayOrigin,
      sshHost: payload.sshHost,
      sshUser: payload.sshUser,
      sshPort: payload.sshPort,
      remotePort: payload.remotePort,
    });

    fs.mkdirSync(this.relayDir, { recursive: true });
    fs.mkdirSync(this.shareDir, { recursive: true });
    assertNotSymlink(this.configPath);
    assertNotSymlink(this.tokenPath);
    assertNotSymlink(this.knownHostsPath);
    assertNotSymlink(this.providerCaPath);

    // Resolve and persist node.token securely
    const explicitToken = String(payload.nodeToken || "").trim();
    if (explicitToken) {
      fs.writeFileSync(this.tokenPath, `${explicitToken}\n`, "utf8");
      restrictSecretFileAcl(this.tokenPath);
    } else if (payload.useDaemonToken) {
      const daemonToken = String(defaults.nodeToken || "").trim();
      if (!daemonToken) {
        throw new Error("当前桌面端尚未保存节点令牌，请手动填写 node.token 或先绑定桌面端");
      }
      fs.writeFileSync(this.tokenPath, `${daemonToken}\n`, "utf8");
      restrictSecretFileAcl(this.tokenPath);
    } else if (!isRegularFile(this.tokenPath)) {
      throw new Error("缺少 node.token：请填写该反向中继节点令牌，或勾选「复用当前桌面端节点令牌」");
    }

    // Optional known_hosts update
    if (payload.knownHosts !== undefined) {
      const cleanKnown = normalizeKnownHostsText(payload.knownHosts);
      if (cleanKnown) {
        fs.writeFileSync(this.knownHostsPath, cleanKnown, "utf8");
      }
    }

    // Sync private Provider CA for peer chunk assembly when available
    if (defaults.providerCaPath && isRegularFile(defaults.providerCaPath)) {
      try {
        fs.copyFileSync(defaults.providerCaPath, this.providerCaPath);
      } catch {
        // non-fatal
      }
    }

    // Persist canonical relay.json
    fs.writeFileSync(this.configPath, `${JSON.stringify(normalized, null, 2)}\n`, "utf8");

    // Apply enabled state
    const shouldEnable = payload.enabled !== false;
    if (shouldEnable) {
      if (fs.existsSync(this.disabledFlagPath)) fs.unlinkSync(this.disabledFlagPath);
    } else {
      fs.writeFileSync(this.disabledFlagPath, "disabled\n", "utf8");
    }

    this.lastError = null;
    this.pushLog(
      "info",
      `已保存反向中继配置（${normalized.node_id} → ${normalized.ssh_user}@${normalized.ssh_host}:${normalized.remote_port}）`,
    );

    // Restart sidecar immediately so new settings take effect without waiting 15s
    this.stopChild();
    if (shouldEnable) {
      this.reconcile();
    }
    return this.getStatus();
  }

  setEnabled(enabled: boolean): ReverseProviderStatus {
    fs.mkdirSync(this.relayDir, { recursive: true });
    if (enabled) {
      if (fs.existsSync(this.disabledFlagPath)) fs.unlinkSync(this.disabledFlagPath);
      this.lastError = null;
      this.pushLog("info", "已启用 Windows 反向中继 Provider");
      this.reconcile();
    } else {
      fs.writeFileSync(this.disabledFlagPath, "disabled\n", "utf8");
      this.stopChild();
      this.pushLog("info", "已停止 Windows 反向中继 Provider（已保留配置与密钥）");
    }
    return this.getStatus();
  }

  getStatus(): ReverseProviderStatus {
    const runtime = this.probeRuntime();
    const files = {
      relayJson: isRegularFile(this.configPath),
      nodeToken: isRegularFile(this.tokenPath),
      privateKey: isRegularFile(this.privateKeyPath),
      publicKey: isRegularFile(this.publicKeyPath),
      knownHosts: isRegularFile(this.knownHostsPath),
      providerCa: isRegularFile(this.providerCaPath),
    };
    const { config, parseError } = this.readParsedConfig();
    const enabled = !this.isDisabled();
    const allPresent = files.relayJson && files.nodeToken && files.privateKey && files.knownHosts;

    let runState: ReverseProviderRunState = "unconfigured";
    if (!enabled) {
      runState = "disabled";
    } else if (!allPresent || !config) {
      runState = parseError ? "error" : "unconfigured";
    } else if (this.child && this.child.exitCode === null) {
      runState = "running";
    } else if (this.lastError || (this.lastExitCode !== null && this.lastExitCode !== 0)) {
      runState = "error";
    } else {
      runState = "stopped";
    }

    return {
      supported: process.platform === "win32",
      platform: process.platform,
      relayDir: this.relayDir,
      shareDir: this.shareDir,
      pythonAvailable: runtime.pythonAvailable,
      pythonVersion: runtime.pythonVersion,
      sshAvailable: runtime.sshAvailable,
      sshPath: runtime.sshPath,
      enabled,
      runState,
      pid: this.child?.pid ?? null,
      startedAt: this.child ? this.startedAt : null,
      lastExitCode: this.lastExitCode,
      lastError: parseError || this.lastError,
      files,
      publicKey: this.readUnadornedPublicKey(),
      config,
      shareStats: this.scanShareStats(),
      recentLogs: [...this.recentLogs],
    };
  }
}

export function startWindowsProvider(homeRoot: string): () => void {
  const controller = new WindowsProviderController({ homeRoot });
  controller.start();
  return () => controller.stop();
}
