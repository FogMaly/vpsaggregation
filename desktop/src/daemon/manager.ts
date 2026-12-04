import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import type {
  AccountRegisterPayload,
  ActiveTransferSnapshot,
  AutoBackupRule,
  AutoBackupRuleCreatePayload,
  AutoBackupScanResult,
  CloudAddProbeItem,
  CloudAddStartPayload,
  CloudAddStartResult,
  CompletedTransferRecord,
  CredentialBundleImport,
  DaemonFullState,
  DaemonHealthSnapshot,
  DaemonLogEntry,
  DesktopDispatchResult,
  DesktopTrafficSummary,
  DesktopUploadStartPayload,
  DesktopUploadStartResult,
  DriveCatalogState,
  DriveFileItem,
  DriveFolderEntry,
  ExternalNodesReadinessSnapshot,
  LocalFilePreviewInfo,
  MeshDeviceItem,
  NasStorageListing,
  ReceiverConfig,
  ReverseProviderConfigurePayload,
  ReverseProviderStatus,
} from "../shared/types.js";
import {
  downloadRemoteUrlToFile,
  extractFilenameFromHeadersAndUrl,
  probeRemoteUrl,
  validateHttpUrl,
} from "../engine/cloud-fetch-engine.js";
import { createDirectAgentPool, directJsonRequest } from "../engine/direct-http.js";
import { sanitizeFilename } from "../engine/filename.js";
import {
  FogNasSidecarBridge,
  type SidecarBundlePreview,
  type SidecarFetchSnapshot,
  type SidecarUploadFileSpec,
  type SidecarUploadTaskSnapshot,
} from "../engine/sidecar-bridge.js";
import { onboardWithAccountLogin, onboardWithCredentialBundle } from "./onboarding.js";
import { WindowsProviderController } from "./provider-sidecar.js";
import type { ReceiverStore, StoredAutoBackupRule, StoredDriveCatalog } from "./store.js";
import { DAEMON_BUILD_HASH, DAEMON_VERSION } from "./version.js";

type Listener = (eventType: string, payload: unknown) => void;

/** A sidecar batch that failed as a whole, with whatever its tasks had done before that. */
class SidecarBatchError extends Error {
  constructor(
    message: string,
    readonly partial: SidecarUploadTaskSnapshot[],
  ) {
    super(message);
  }
}

/** Turn the control plane's relay-v2 refusal codes (surfaced by the sidecar) into user text. */
function describeUploadError(raw: string): string {
  if (raw.includes("target_relay_v2_offline")) return "NAS 接收端离线，暂时无法上传";
  if (raw.includes("no_relay_v2_providers")) return "当前没有可用的中转节点";
  if (raw.includes("no_upload_target")) return "未设置上传目标设备";
  return raw;
}

interface QueuedCloudAddJob {
  taskId: string;
  url: string;
  preferredFileName?: string;
  targetNodeId: string;
  targetLabel: string;
  targetFolderId?: string | null;
  keepLocalCopy: boolean;
}

export class FogNasDaemonManager {
  readonly store: ReceiverStore;
  readonly port: number;
  readonly pool = createDirectAgentPool();
  readonly startedAtMs = Date.now();
  readonly reverseProvider: WindowsProviderController;
  readonly sidecar: FogNasSidecarBridge;

  private config: ReceiverConfig;
  private history: CompletedTransferRecord[];
  private driveCatalog: StoredDriveCatalog;
  private backupRules: StoredAutoBackupRule[];
  private vaultFailCount = 0;
  private vaultBlockedUntilMs = 0;
  private devices: MeshDeviceItem[] = [];
  private cloudFiles: DriveFileItem[] = [];
  private traffic: DesktopTrafficSummary | null = null;
  private activeSnapshots = new Map<string, ActiveTransferSnapshot>();
  private activeControllers = new Map<string, AbortController>();
  private activeUploadTaskIds = new Set<string>();
  private get maxConcurrentUploads(): number {
    const raw = Number(this.config.maxConcurrentUploads);
    const val = Number.isFinite(raw) ? Math.floor(raw) : 3;
    return Math.min(6, Math.max(1, val));
  }
  private cloudAddQueue: QueuedCloudAddJob[] = [];
  private activeCloudAddCount = 0;
  private readonly maxConcurrentCloudAdds = 2;
  private previewTokens = new Map<string, { filePath: string; mimeType: string; expiresAtMs: number }>();
  private logs: DaemonLogEntry[] = [];
  private logSeq = 1;
  private listeners = new Set<Listener>();

  private paused = false;
  private polling = false;
  private pollTimer: NodeJS.Timeout | null = null;
  private heartbeatTimer: NodeJS.Timeout | null = null;
  private dataPlaneTimer: NodeJS.Timeout | null = null;
  private backupTimer: NodeJS.Timeout | null = null;
  private dpStatusSeq = 0;
  private lastDataPlaneOkAtMs = 0;
  private readonly releaseSha256 = crypto
    .createHash("sha256")
    .update(`fognas-desktop:${DAEMON_VERSION}:${DAEMON_BUILD_HASH}`)
    .digest("hex");
  private lastHeartbeatAt: string | null = null;
  private lastHeartbeatError: string | null = null;
  private lastPollAt: string | null = null;
  private lastPollError: string | null = null;
  private disposed = false;

  constructor(store: ReceiverStore, port: number) {
    this.store = store;
    this.port = port;
    this.config = store.loadConfig();
    this.history = store.loadHistory();
    this.driveCatalog = store.loadDriveCatalog();
    this.backupRules = store.loadBackupRules();
    this.reverseProvider = new WindowsProviderController({
      homeRoot: store.homeRoot,
      onLog: (level, message) => this.addLog(level, "reverse-provider", message),
    });
    this.sidecar = new FogNasSidecarBridge();
  }

  subscribe(listener: Listener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private broadcast(eventType: string, payload: unknown): void {
    for (const listener of this.listeners) {
      try {
        listener(eventType, payload);
      } catch {
        // ignore broken subscriber
      }
    }
  }

  addLog(level: "info" | "warn" | "error", scope: string, message: string): void {
    const entry: DaemonLogEntry = {
      id: this.logSeq++,
      at: new Date().toISOString(),
      level,
      scope,
      message,
    };
    this.logs.unshift(entry);
    if (this.logs.length > 200) this.logs.length = 200;
    this.broadcast("log", entry);
  }

  isConfigured(): boolean {
    return Boolean(
      this.config.controlUrl.trim() && this.config.nodeId.trim() && this.config.nodeToken.trim(),
    );
  }

  hasProviderCa(): boolean {
    const p = this.config.providerCaPath.trim();
    return Boolean(p && fs.existsSync(p));
  }

  getHealth(): DaemonHealthSnapshot {
    let aggregateSpeedMbps = 0;
    for (const snap of this.activeSnapshots.values()) {
      aggregateSpeedMbps += snap.speedMbps;
    }
    return {
      ok: true,
      service: "fognasd",
      pid: process.pid,
      port: this.port,
      version: DAEMON_VERSION,
      buildHash: DAEMON_BUILD_HASH,
      platform: process.platform,
      arch: process.arch,
      uptimeSec: Math.floor((Date.now() - this.startedAtMs) / 1000),
      configured: this.isConfigured(),
      polling: this.polling,
      paused: this.paused,
      controlUrl: this.config.controlUrl,
      nodeId: this.config.nodeId,
      deviceName: this.config.deviceName,
      outputDir: this.config.outputDir,
      hasProviderCa: this.hasProviderCa(),
      lastHeartbeatAt: this.lastHeartbeatAt,
      lastHeartbeatError: this.lastHeartbeatError,
      lastPollAt: this.lastPollAt,
      lastPollError: this.lastPollError,
      activeCount: this.activeSnapshots.size,
      completedCount: this.history.filter((h) => h.status === "completed").length,
      aggregateSpeedMbps: Number(aggregateSpeedMbps.toFixed(2)),
      rustSidecarAvailable: this.sidecar.isAvailable(),
    };
  }

  private getPublicDriveCatalog(): DriveCatalogState {
    const { vaultPasscodeHash, ...rest } = this.driveCatalog;
    return {
      ...rest,
      trashedFiles: rest.trashedFiles ?? {},
      purgedKeys: rest.purgedKeys ?? [],
      vaultKeys: rest.vaultKeys ?? [],
      fileAliases: rest.fileAliases ?? {},
      fileNotes: rest.fileNotes ?? {},
      fileTags: rest.fileTags ?? {},
      hasVaultPasscode: Boolean(vaultPasscodeHash),
    };
  }

  private getPublicBackupRules(): AutoBackupRule[] {
    return this.backupRules.map(({ syncedFingerprints, ...rest }) => ({
      ...rest,
      syncedFilesCount: Object.keys(syncedFingerprints || {}).length,
    }));
  }

  getFullState(): DaemonFullState {
    const { nodeToken, ...safeConfig } = this.config;
    const preview =
      nodeToken.length > 10 ? `${nodeToken.slice(0, 6)}…${nodeToken.slice(-4)}` : nodeToken ? "••••" : "";
    return {
      health: this.getHealth(),
      config: {
        ...safeConfig,
        hasNodeToken: Boolean(nodeToken),
        nodeTokenPreview: preview,
      },
      devices: this.devices,
      cloudFiles: this.cloudFiles,
      driveCatalog: this.getPublicDriveCatalog(),
      backupRules: this.getPublicBackupRules(),
      traffic: this.traffic,
      activeTransfers: [...this.activeSnapshots.values()],
      history: this.history,
      logs: this.logs.slice(0, 100),
    };
  }

  start(): void {
    this.addLog(
      "info",
      "daemon",
      `fognasd v${DAEMON_VERSION} (${DAEMON_BUILD_HASH}) started on ${process.platform}/${process.arch}`,
    );
    this.scheduleTimers();
    this.reverseProvider.start();
    if (this.isConfigured()) {
      void this.reportDataPlaneStatus().finally(() => {
        void this.pollOnce();
      });
      void this.sendHeartbeat();
      void this.syncCloudWorkspace();
    }
  }

  private scheduleTimers(): void {
    if (this.pollTimer) clearInterval(this.pollTimer);
    if (this.heartbeatTimer) clearInterval(this.heartbeatTimer);
    if (this.dataPlaneTimer) clearInterval(this.dataPlaneTimer);
    if (this.backupTimer) clearInterval(this.backupTimer);
    this.pollTimer = setInterval(() => {
      if (!this.paused && this.isConfigured()) {
        void this.pollOnce();
      }
    }, Math.max(3, this.config.pollIntervalSec) * 1000);
    // Report consumer data-plane status every 15s (well inside control-plane 75s stale window)
    this.dataPlaneTimer = setInterval(() => {
      if (this.isConfigured()) {
        void this.reportDataPlaneStatus();
      }
    }, 15_000);
    this.heartbeatTimer = setInterval(() => {
      if (this.isConfigured()) {
        void this.sendHeartbeat();
        void this.syncCloudWorkspace();
      }
    }, 30_000);
    // Check opt-in enabled auto-backup rules every 60s (disabled rules never auto-run)
    this.backupTimer = setInterval(() => {
      if (!this.paused && this.isConfigured()) {
        this.runDueBackupRules();
      }
    }, 60_000);
  }

  async reportDataPlaneStatus(): Promise<boolean> {
    if (this.disposed || !this.isConfigured()) return false;
    const base = this.config.controlUrl.replace(/\/+$/, "");
    this.dpStatusSeq += 1;
    const nowSec = Math.floor(Date.now() / 1000);
    const startedSec = Math.max(1, Math.min(nowSec, Math.floor(this.startedAtMs / 1000)));
    try {
      await directJsonRequest(`${base}/api/nodes/self/data-plane-status`, {
        method: "PUT",
        headers: { "X-Node-Token": this.config.nodeToken },
        body: {
          sequence: this.dpStatusSeq,
          release_sha256: this.releaseSha256,
          process_id: Math.max(1, process.pid),
          process_started_at_unix: startedSec,
          observed_at_unix: nowSec,
          modes: ["consumer"],
          reported_up: true,
          provider_status: "disabled",
          consumer_status: "healthy",
          promotion_status: "disabled",
        },
        timeoutMs: 12_000,
        caFilePath: this.hasProviderCa() ? this.config.providerCaPath : undefined,
        pool: this.pool,
      });
      this.lastDataPlaneOkAtMs = Date.now();
      return true;
    } catch (err) {
      this.addLog("warn", "data-plane", `接收端状态上报失败: ${(err as Error).message}`);
      return false;
    }
  }

  /** List one level of the NAS tree; "" returns the volumes. Read-only, always live. */
  async browseNasStorage(rawPath: string): Promise<NasStorageListing> {
    if (!this.isConfigured()) throw new Error("接收端尚未完成配置");
    const base = this.config.controlUrl.replace(/\/+$/, "");
    const nasPath = String(rawPath || "").replace(/^\/+|\/+$/g, "");
    const res = await directJsonRequest<NasStorageListing>(
      `${base}/api/desktop/storage/browse?path=${encodeURIComponent(nasPath)}`,
      {
        method: "GET",
        headers: { "X-Node-Token": this.config.nodeToken },
        timeoutMs: 30_000,
        caFilePath: this.hasProviderCa() ? this.config.providerCaPath : undefined,
        pool: this.pool,
      },
    );
    return res.data;
  }

  async syncCloudWorkspace(): Promise<DaemonFullState> {
    if (!this.isConfigured()) return this.getFullState();
    const base = this.config.controlUrl.replace(/\/+$/, "");
    const headers = { "X-Node-Token": this.config.nodeToken };
    const caFilePath = this.hasProviderCa() ? this.config.providerCaPath : undefined;

    const [devRes, fileRes, trafficRes] = await Promise.allSettled([
      directJsonRequest<Array<Record<string, unknown>>>(`${base}/api/desktop/devices`, {
        method: "GET",
        headers,
        timeoutMs: 12_000,
        caFilePath,
        pool: this.pool,
      }),
      directJsonRequest<Array<Record<string, unknown>>>(`${base}/api/desktop/files?limit=200`, {
        method: "GET",
        headers,
        timeoutMs: 12_000,
        caFilePath,
        pool: this.pool,
      }),
      directJsonRequest<Record<string, unknown>>(
        `${base}/api/desktop/traffic?days=7&tz_offset_minutes=${encodeURIComponent(String(-new Date().getTimezoneOffset()))}`,
        {
          method: "GET",
          headers,
          timeoutMs: 12_000,
          caFilePath,
          pool: this.pool,
        },
      ),
    ]);

    if (devRes.status === "fulfilled" && Array.isArray(devRes.value.data)) {
      const preferredTarget = this.config.defaultTargetNodeId?.trim();
      const mapped: MeshDeviceItem[] = devRes.value.data.map((row) => ({
        nodeId: String(row.node_id ?? ""),
        name: String(row.name ?? row.node_id ?? ""),
        kind: (row.kind === "nas" || row.kind === "windows" || row.kind === "macos" ? row.kind : "linux"),
        online: Boolean(row.online),
        isCurrentDevice: Boolean(row.is_current_device),
        isDefaultTarget: Boolean(row.is_default_target),
        storageFreeGb: typeof row.storage_free_gb === "number" ? row.storage_free_gb : undefined,
        storageTotalGb: typeof row.storage_total_gb === "number" ? row.storage_total_gb : undefined,
        lastSeenAt: String(row.last_seen_at ?? ""),
      }));
      if (preferredTarget && mapped.some((d) => d.nodeId === preferredTarget)) {
        for (const item of mapped) {
          item.isDefaultTarget = item.nodeId === preferredTarget;
        }
      }
      this.devices = mapped;
    }

    if (fileRes.status === "fulfilled" && Array.isArray(fileRes.value.data)) {
      this.cloudFiles = fileRes.value.data.map((row) => ({
        contentHash: String(row.content_hash ?? ""),
        fileName: String(row.file_name ?? row.content_hash ?? ""),
        sizeBytes: Number(row.size_bytes ?? 0),
        updatedAt: String(row.updated_at ?? new Date().toISOString()),
        storedOnLabel: String(row.stored_on_label ?? this.config.defaultTargetLabel ?? "群晖 NAS"),
        category:
          row.category === "archive" || row.category === "video" || row.category === "document"
            ? row.category
            : "other",
        available: row.available !== false,
        landed: typeof row.landed === "boolean" ? row.landed : undefined,
        landedNodeId: typeof row.landed_node_id === "string" ? row.landed_node_id : null,
        landedAt: typeof row.landed_at === "string" ? row.landed_at : null,
        libraryPath: typeof row.library_path === "string" ? row.library_path : null,
      }));
    }

    if (trafficRes.status === "fulfilled" && trafficRes.value.data) {
      const raw = trafficRes.value.data;
      const dailyRaw = Array.isArray(raw.daily) ? (raw.daily as Array<Record<string, unknown>>) : [];
      this.traffic = {
        days: Number(raw.days ?? 7),
        totalBytes: Number(raw.total_bytes ?? 0),
        totalGb: Number(raw.total_gb ?? 0),
        totalTransfers: Number(raw.total_transfers ?? 0),
        avgMbps: Number(raw.avg_mbps ?? 0),
        onlineDevices: Number(raw.online_devices ?? 0),
        totalDevices: Number(raw.total_devices ?? 0),
        daily: dailyRaw.map((d) => ({
          date: String(d.date ?? ""),
          label: String(d.label ?? ""),
          bytes: Number(d.bytes ?? 0),
          gb: Number(d.gb ?? 0),
          transfers: Number(d.transfers ?? 0),
          avgMbps: Number(d.avg_mbps ?? 0),
        })),
      };
    }

    if (
      !this.driveCatalog.autoOrganizedVersion &&
      this.driveCatalog.folders.length === 0 &&
      this.cloudFiles.length > 0
    ) {
      this.applyAutoOrganize(false);
    }

    const full = this.getFullState();
    this.broadcast("snapshot", full);
    return full;
  }

  getReverseProviderStatus(): ReverseProviderStatus {
    return this.reverseProvider.getStatus();
  }

  generateReverseProviderKeypair(force = false): ReverseProviderStatus {
    return this.reverseProvider.generateKeypair(force);
  }

  configureReverseProvider(payload: ReverseProviderConfigurePayload): ReverseProviderStatus {
    return this.reverseProvider.configure(payload, {
      controlUrl: this.config.controlUrl,
      nodeToken: this.config.nodeToken,
      providerCaPath: this.hasProviderCa() ? this.config.providerCaPath : "",
    });
  }

  setReverseProviderEnabled(enabled: boolean): ReverseProviderStatus {
    return this.reverseProvider.setEnabled(enabled);
  }

  async getExternalNodesReadiness(): Promise<ExternalNodesReadinessSnapshot> {
    const empty: ExternalNodesReadinessSnapshot = {
      supported: false,
      directHttpsEnabled: true,
      defaultTlsPort: 18444,
      reverseRelayOrigin: "",
      allowCnUploadProviders: false,
      allowUserDeviceUploadProviders: false,
      storagePools: [],
      summary: {
        totalProviders: 0,
        readyProviders: 0,
        uploadReadyProviders: 0,
        unverifiedProviders: 0,
        unauthorizedProviders: 0,
        reverseRelayProviders: 0,
      },
      nodes: [],
    };
    if (!this.isConfigured()) {
      return { ...empty, error: "当前桌面端尚未绑定控制面，请先登录或导入凭证。" };
    }
    const base = this.config.controlUrl.replace(/\/+$/, "");
    const headers = { "X-Node-Token": this.config.nodeToken };
    const caFilePath = this.hasProviderCa() ? this.config.providerCaPath : undefined;
    try {
      const res = await directJsonRequest<Record<string, unknown>>(
        `${base}/api/desktop/external-nodes/readiness`,
        {
          method: "GET",
          headers,
          timeoutMs: 12_000,
          caFilePath,
          pool: this.pool,
        },
      );
      const raw = res.data || {};
      const poolsRaw = Array.isArray(raw.storage_pools) ? (raw.storage_pools as Array<Record<string, unknown>>) : [];
      const nodesRaw = Array.isArray(raw.nodes) ? (raw.nodes as Array<Record<string, unknown>>) : [];
      const summaryRaw = (raw.summary as Record<string, unknown>) || {};
      return {
        supported: true,
        directHttpsEnabled: Boolean(raw.direct_https_enabled),
        defaultTlsPort: Number(raw.default_tls_port ?? 18444),
        reverseRelayOrigin: String(raw.reverse_relay_origin ?? ""),
        allowCnUploadProviders: Boolean(raw.allow_cn_upload_providers),
        allowUserDeviceUploadProviders: Boolean(raw.allow_user_device_upload_providers),
        storagePools: poolsRaw.map((p) => ({
          poolId: String(p.pool_id ?? ""),
          name: String(p.name ?? p.pool_id ?? ""),
          memberCount: Number(p.member_count ?? 0),
        })),
        summary: {
          totalProviders: Number(summaryRaw.total_providers ?? nodesRaw.length),
          readyProviders: Number(summaryRaw.ready_providers ?? 0),
          uploadReadyProviders: Number(summaryRaw.upload_ready_providers ?? 0),
          unverifiedProviders: Number(summaryRaw.unverified_providers ?? 0),
          unauthorizedProviders: Number(summaryRaw.unauthorized_providers ?? 0),
          reverseRelayProviders: Number(summaryRaw.reverse_relay_providers ?? 0),
        },
        nodes: nodesRaw.map((n) => ({
          nodeId: String(n.node_id ?? ""),
          name: String(n.name ?? n.node_id ?? ""),
          region: String(n.region ?? "--"),
          ipAddress: String(n.ip_address ?? ""),
          tier: Number(n.tier ?? 1),
          tags: Array.isArray(n.tags) ? n.tags.map((t) => String(t)) : [],
          transportMode: n.transport_mode === "reverse_relay" ? "reverse_relay" : "direct_https",
          heartbeatOnline: Boolean(n.heartbeat_online),
          storagePoolAuthorized: Boolean(n.storage_pool_authorized),
          poolIds: Array.isArray(n.pool_ids) ? n.pool_ids.map((id) => String(id)) : [],
          dataPlaneHealthy: Boolean(n.data_plane_healthy),
          dataPlaneStale: Boolean(n.data_plane_stale),
          providerStatus: String(n.provider_status ?? "missing"),
          providerVerifiedUp: Boolean(n.provider_verified_up),
          uploadCandidate: Boolean(n.upload_candidate),
          readyForDownload: Boolean(n.ready_for_download),
          hasHttpsEndpoint: Boolean(n.has_https_endpoint ?? n.endpoint_base),
          endpointBase: typeof n.endpoint_base === "string" ? n.endpoint_base : null,
          lastSeenAt: String(n.last_seen_at ?? ""),
          blockingReasons: Array.isArray(n.blocking_reasons) ? n.blocking_reasons.map((r) => String(r)) : [],
        })),
      };
    } catch (err) {
      const msg = (err as Error).message || "请求失败";
      return {
        ...empty,
        error: msg.includes("404")
          ? "当前连接的控制面尚未升级阶段 1 诊断接口，但你仍可直接生成下方一键安装命令。"
          : `读取外部节点就绪状态失败：${msg}`,
      };
    }
  }

  private static extractSourceFolderName(savedPath: string | undefined): string | null {
    if (!savedPath) return null;
    const parts = savedPath.split(/[/\\]+/).filter(Boolean);
    if (parts.length < 2) return null;
    const parent = parts[parts.length - 2].trim();
    if (!parent || /^[A-Za-z]:$/.test(parent)) return null;
    const generic = new Set(["downloads", "fognas", "desktop", "documents", "tmp", "temp", "users", "home"]);
    if (generic.has(parent.toLowerCase())) return null;
    return parent.slice(0, 64);
  }

  private static extractBatchStem(fileName: string): string | null {
    const base = fileName.replace(/\.[^./\\]{1,10}$/, "").trim();
    const stripped = base.replace(/(?:[\s_-]*\(\d+\)|[\s_-]+\d+)$/, "").trim();
    return stripped.length >= 3 && stripped !== base ? stripped : null;
  }

  private static isSystemProbeOrBenchFile(fileName: string): boolean {
    return /^fognas-provider-readiness-/i.test(fileName) || /^\.?fognas-bench-/i.test(fileName);
  }

  private static fallbackCategoryFolderName(file: DriveFileItem): string {
    const lower = file.fileName.toLowerCase();
    if (/\.(mp4|mkv|mov|avi|webm|flv|m4v|ts|wmv)$/.test(lower) || file.category === "video") return "视频素材";
    if (/\.(zip|rar|7z|tar|gz|tgz|xz|bz2|iso|dmg|bin)$/.test(lower) || file.category === "archive") return "归档压缩包";
    if (/\.(png|jpe?g|gif|webp|bmp|svg|heic|raw)$/.test(lower)) return "图片相册";
    if (/\.(pdf|doc|docx|xls|xlsx|ppt|pptx|md|txt|csv|rtf)$/.test(lower) || file.category === "document") return "文档资料";
    return "其他文件";
  }

  private ensureFolderByName(
    folders: DriveFolderEntry[],
    name: string,
    createdAt: string,
    parentId: string | null = null,
  ): DriveFolderEntry {
    const existing = folders.find(
      (f) => f.parentId === parentId && f.name.toLowerCase() === name.toLowerCase(),
    );
    if (existing) {
      if (createdAt && createdAt > existing.createdAt) {
        existing.createdAt = createdAt;
      }
      return existing;
    }
    const slug = crypto.createHash("sha1").update(`${parentId ?? "root"}:${name}`).digest("hex").slice(0, 10);
    const created: DriveFolderEntry = {
      id: `fld_${slug}`,
      name,
      parentId,
      createdAt: createdAt || new Date().toISOString(),
    };
    folders.push(created);
    return created;
  }

  private applyAutoOrganize(includeCategoryFallback: boolean): { movedCount: number; folderCount: number } {
    const folders: DriveFolderEntry[] = this.driveCatalog.folders.map((f) => ({ ...f }));
    const validFolderIds = new Set(folders.map((f) => f.id));
    const fileFolders: Record<string, string> = {};
    for (const [k, fid] of Object.entries(this.driveCatalog.fileFolders)) {
      if (validFolderIds.has(fid)) fileFolders[k] = fid;
    }

    // Build combined file list (cloudFiles + completed history)
    const fileMap = new Map<string, DriveFileItem>();
    for (const f of this.cloudFiles) {
      fileMap.set(f.contentHash || f.fileName, f);
    }
    for (const h of this.history) {
      if (h.status !== "completed") continue;
      const key = h.contentHash || h.planId;
      if (!fileMap.has(key)) {
        fileMap.set(key, {
          contentHash: h.contentHash,
          fileName: h.fileName,
          sizeBytes: h.sizeBytes,
          updatedAt: h.completedAt,
          storedOnLabel: h.targetLabel || this.config.defaultTargetLabel || "群晖 NAS",
          category: "other",
          available: true,
        });
      }
    }

    // Index source folder hints from local upload history
    const sourceFolderByHash = new Map<string, string>();
    const sourceFolderByName = new Map<string, string>();
    for (const h of this.history) {
      const folderName = FogNasDaemonManager.extractSourceFolderName(h.savedPath);
      if (!folderName) continue;
      if (h.contentHash && !sourceFolderByHash.has(h.contentHash)) {
        sourceFolderByHash.set(h.contentHash, folderName);
      }
      if (h.fileName && !sourceFolderByName.has(h.fileName)) {
        sourceFolderByName.set(h.fileName, folderName);
      }
    }

    let movedCount = 0;
    const stemToFolderId = new Map<string, string>();
    const excludedKeys = new Set<string>([
      ...Object.keys(this.driveCatalog.trashedFiles ?? {}),
      ...(this.driveCatalog.purgedKeys ?? []),
      ...(this.driveCatalog.vaultKeys ?? []),
    ]);

    // Pass 1: system probe/bench files + explicit source folder from history
    for (const [key, file] of fileMap.entries()) {
      if (excludedKeys.has(key)) continue;
      const existingFid = fileFolders[key];
      if (existingFid) {
        const stem = FogNasDaemonManager.extractBatchStem(file.fileName);
        if (stem && !stemToFolderId.has(stem)) stemToFolderId.set(stem, existingFid);
        continue;
      }
      if (FogNasDaemonManager.isSystemProbeOrBenchFile(file.fileName)) {
        const fld = this.ensureFolderByName(folders, "系统探针与测速", file.updatedAt);
        fileFolders[key] = fld.id;
        movedCount += 1;
        continue;
      }
      const sourceFolder = sourceFolderByHash.get(file.contentHash) || sourceFolderByName.get(file.fileName);
      if (sourceFolder) {
        const fld = this.ensureFolderByName(folders, sourceFolder, file.updatedAt);
        fileFolders[key] = fld.id;
        movedCount += 1;
        const stem = FogNasDaemonManager.extractBatchStem(file.fileName);
        if (stem && !stemToFolderId.has(stem)) stemToFolderId.set(stem, fld.id);
      }
    }

    // Pass 2: match sibling files sharing the same batch stem (e.g. "3月16日 (3)(113).mp4" -> "高清收集")
    for (const [key, file] of fileMap.entries()) {
      if (excludedKeys.has(key) || fileFolders[key]) continue;
      const stem = FogNasDaemonManager.extractBatchStem(file.fileName);
      if (stem && stemToFolderId.has(stem)) {
        const fid = stemToFolderId.get(stem)!;
        fileFolders[key] = fid;
        const targetFld = folders.find((f) => f.id === fid);
        if (targetFld && file.updatedAt > targetFld.createdAt) {
          targetFld.createdAt = file.updatedAt;
        }
        movedCount += 1;
      }
    }

    // Pass 3 (explicit one-click organize): group any remaining loose root files by file category
    if (includeCategoryFallback) {
      for (const [key, file] of fileMap.entries()) {
        if (excludedKeys.has(key) || fileFolders[key]) continue;
        const catFolderName = FogNasDaemonManager.fallbackCategoryFolderName(file);
        const fld = this.ensureFolderByName(folders, catFolderName, file.updatedAt);
        fileFolders[key] = fld.id;
        movedCount += 1;
      }
    }

    this.driveCatalog = this.store.saveDriveCatalog({
      ...this.driveCatalog,
      folders,
      fileFolders,
      starredKeys: this.driveCatalog.starredKeys,
      fileAliases: this.driveCatalog.fileAliases ?? {},
      autoOrganizedVersion: 1,
    });
    return { movedCount, folderCount: folders.length };
  }

  private static hashPasscode(passcode: string): string {
    const salt = crypto.randomBytes(16).toString("hex");
    const derived = crypto.scryptSync(passcode, salt, 32).toString("hex");
    return `scrypt$${salt}$${derived}`;
  }

  private static verifyPasscodeHash(passcode: string, encoded: string): boolean {
    const parts = encoded.split("$");
    if (parts.length !== 3 || parts[0] !== "scrypt") return false;
    const [, salt, expectedHex] = parts;
    const actual = crypto.scryptSync(passcode, salt, 32);
    const expected = Buffer.from(expectedHex, "hex");
    if (actual.length !== expected.length) return false;
    return crypto.timingSafeEqual(actual, expected);
  }

  setupVaultPasscode(passcode: string, currentPasscode?: string): DaemonFullState {
    const clean = (passcode || "").trim();
    if (clean.length < 4 || clean.length > 32) {
      throw new Error("隐藏空间口令长度需为 4 至 32 位");
    }
    if (this.driveCatalog.vaultPasscodeHash) {
      if (!currentPasscode || !FogNasDaemonManager.verifyPasscodeHash(currentPasscode.trim(), this.driveCatalog.vaultPasscodeHash)) {
        throw new Error("当前隐藏空间口令不正确");
      }
    }
    this.driveCatalog = this.store.saveDriveCatalog({
      ...this.driveCatalog,
      vaultPasscodeHash: FogNasDaemonManager.hashPasscode(clean),
    });
    this.vaultFailCount = 0;
    this.vaultBlockedUntilMs = 0;
    const full = this.getFullState();
    this.broadcast("snapshot", full);
    return full;
  }

  verifyVaultPasscode(passcode: string): { ok: boolean } {
    if (!this.driveCatalog.vaultPasscodeHash) {
      throw new Error("尚未设置隐藏空间口令");
    }
    const now = Date.now();
    if (now < this.vaultBlockedUntilMs) {
      const waitSec = Math.ceil((this.vaultBlockedUntilMs - now) / 1000);
      throw new Error(`口令尝试次数过多，请 ${waitSec} 秒后再试`);
    }
    const matched = FogNasDaemonManager.verifyPasscodeHash((passcode || "").trim(), this.driveCatalog.vaultPasscodeHash);
    if (!matched) {
      this.vaultFailCount += 1;
      if (this.vaultFailCount >= 5) {
        this.vaultBlockedUntilMs = Date.now() + 30_000;
        this.vaultFailCount = 0;
        throw new Error("口令连续错误 5 次，已临时锁定 30 秒");
      }
      throw new Error(`隐藏空间口令不正确（还可尝试 ${5 - this.vaultFailCount} 次）`);
    }
    this.vaultFailCount = 0;
    this.vaultBlockedUntilMs = 0;
    return { ok: true };
  }

  updateDriveCatalog(next: Partial<DriveCatalogState>): DaemonFullState {
    this.driveCatalog = this.store.saveDriveCatalog({
      ...this.driveCatalog,
      folders: Array.isArray(next.folders) ? next.folders : this.driveCatalog.folders,
      fileFolders:
        next.fileFolders && typeof next.fileFolders === "object"
          ? next.fileFolders
          : this.driveCatalog.fileFolders,
      starredKeys: Array.isArray(next.starredKeys) ? next.starredKeys : this.driveCatalog.starredKeys,
      fileAliases:
        next.fileAliases && typeof next.fileAliases === "object"
          ? next.fileAliases
          : this.driveCatalog.fileAliases ?? {},
      fileNotes:
        next.fileNotes && typeof next.fileNotes === "object"
          ? next.fileNotes
          : this.driveCatalog.fileNotes ?? {},
      fileTags:
        next.fileTags && typeof next.fileTags === "object"
          ? next.fileTags
          : this.driveCatalog.fileTags ?? {},
      trashedFiles:
        next.trashedFiles && typeof next.trashedFiles === "object"
          ? next.trashedFiles
          : this.driveCatalog.trashedFiles ?? {},
      purgedKeys: Array.isArray(next.purgedKeys) ? next.purgedKeys : this.driveCatalog.purgedKeys ?? [],
      vaultKeys: Array.isArray(next.vaultKeys) ? next.vaultKeys : this.driveCatalog.vaultKeys ?? [],
      vaultPasscodeHash: this.driveCatalog.vaultPasscodeHash,
      autoOrganizedVersion: this.driveCatalog.autoOrganizedVersion ?? 1,
    });
    const full = this.getFullState();
    this.broadcast("snapshot", full);
    return full;
  }

  autoOrganizeDriveCatalog(force = true): { movedCount: number; folderCount: number; state: DaemonFullState } {
    const summary = this.applyAutoOrganize(force);
    const full = this.getFullState();
    this.broadcast("snapshot", full);
    if (summary.movedCount > 0) {
      this.addLog("info", "drive", `已自动整理 ${summary.movedCount} 个文件至 ${summary.folderCount} 个文件夹`);
    }
    return { ...summary, state: full };
  }

  private static classifyLocalPreview(
    filePath: string,
  ): { kind: LocalFilePreviewInfo["kind"]; mimeType: string } {
    const ext = path.extname(filePath).toLowerCase();
    const videoMap: Record<string, string> = {
      ".mp4": "video/mp4",
      ".m4v": "video/mp4",
      ".webm": "video/webm",
      ".mov": "video/quicktime",
      ".ogv": "video/ogg",
    };
    if (videoMap[ext]) return { kind: "video", mimeType: videoMap[ext] };

    const audioMap: Record<string, string> = {
      ".mp3": "audio/mpeg",
      ".wav": "audio/wav",
      ".flac": "audio/flac",
      ".m4a": "audio/mp4",
      ".aac": "audio/aac",
      ".ogg": "audio/ogg",
    };
    if (audioMap[ext]) return { kind: "audio", mimeType: audioMap[ext] };

    // Raster image formats only (intentionally excludes SVG to avoid script execution risks)
    const imageMap: Record<string, string> = {
      ".png": "image/png",
      ".jpg": "image/jpeg",
      ".jpeg": "image/jpeg",
      ".webp": "image/webp",
      ".gif": "image/gif",
      ".bmp": "image/bmp",
      ".avif": "image/avif",
    };
    if (imageMap[ext]) return { kind: "image", mimeType: imageMap[ext] };

    const textExts = new Set([
      ".txt",
      ".md",
      ".markdown",
      ".json",
      ".log",
      ".csv",
      ".yml",
      ".yaml",
      ".xml",
      ".ini",
      ".conf",
      ".cfg",
      ".env",
      ".ts",
      ".tsx",
      ".js",
      ".jsx",
      ".mjs",
      ".cjs",
      ".py",
      ".sh",
      ".ps1",
      ".css",
      ".html",
      ".sql",
    ]);
    if (textExts.has(ext)) return { kind: "text", mimeType: "text/plain; charset=utf-8" };

    return { kind: "unsupported", mimeType: "application/octet-stream" };
  }

  private prunePreviewTokens(now = Date.now()): void {
    for (const [token, entry] of this.previewTokens.entries()) {
      if (entry.expiresAtMs <= now) {
        this.previewTokens.delete(token);
      }
    }
    while (this.previewTokens.size > 64) {
      const oldestKey = this.previewTokens.keys().next().value;
      if (!oldestKey) break;
      this.previewTokens.delete(oldestKey);
    }
  }

  getLocalPreviewInfo(contentHash: string): LocalFilePreviewInfo {
    const cleanHash = String(contentHash || "").trim();
    if (!cleanHash) {
      return { available: false, kind: "none", reason: "not_local" };
    }

    const candidates = this.history.filter(
      (h) =>
        h.status === "completed" &&
        Boolean(h.savedPath) &&
        (h.contentHash === cleanHash || h.actualHash === cleanHash),
    );
    if (candidates.length === 0) {
      return { available: false, kind: "none", reason: "not_local" };
    }

    let resolvedPath: string | null = null;
    let stat: fs.Stats | null = null;
    let matchedName = candidates[0].fileName;

    for (const item of candidates) {
      const candidatePath = path.resolve(item.savedPath);
      try {
        const st = fs.statSync(candidatePath);
        if (st.isFile()) {
          resolvedPath = candidatePath;
          stat = st;
          matchedName = item.fileName || path.basename(candidatePath);
          break;
        }
      } catch {
        // try next history entry
      }
    }

    if (!resolvedPath || !stat) {
      return {
        available: false,
        kind: "none",
        reason: "missing_on_disk",
        fileName: matchedName,
        savedPath: candidates[0].savedPath,
      };
    }

    const { kind, mimeType } = FogNasDaemonManager.classifyLocalPreview(resolvedPath);
    if (kind === "unsupported") {
      return {
        available: false,
        kind: "unsupported",
        reason: "unsupported_type",
        fileName: matchedName,
        mimeType,
        sizeBytes: stat.size,
        savedPath: resolvedPath,
      };
    }

    if (kind === "text") {
      const MAX_PREVIEW_BYTES = 128 * 1024;
      const readLen = Math.min(stat.size, MAX_PREVIEW_BYTES);
      const buf = Buffer.alloc(readLen);
      const fd = fs.openSync(resolvedPath, "r");
      try {
        if (readLen > 0) {
          fs.readSync(fd, buf, 0, readLen, 0);
        }
      } finally {
        fs.closeSync(fd);
      }
      return {
        available: true,
        kind: "text",
        fileName: matchedName,
        mimeType,
        sizeBytes: stat.size,
        savedPath: resolvedPath,
        textPreview: buf.toString("utf8"),
        truncated: stat.size > MAX_PREVIEW_BYTES,
      };
    }

    // Video / Audio / Image: mint ephemeral single-file preview token (15 min TTL)
    const now = Date.now();
    this.prunePreviewTokens(now);
    const mediaToken = crypto.randomBytes(32).toString("hex");
    this.previewTokens.set(mediaToken, {
      filePath: resolvedPath,
      mimeType,
      expiresAtMs: now + 15 * 60 * 1000,
    });

    return {
      available: true,
      kind,
      fileName: matchedName,
      mimeType,
      sizeBytes: stat.size,
      savedPath: resolvedPath,
      mediaToken,
      daemonPort: this.port,
    };
  }

  resolvePreviewMediaToken(token: string): { filePath: string; mimeType: string; sizeBytes: number } | null {
    const clean = String(token || "").trim();
    if (!clean || clean.length !== 64) return null;
    const now = Date.now();
    const entry = this.previewTokens.get(clean);
    if (!entry) return null;
    if (entry.expiresAtMs <= now) {
      this.previewTokens.delete(clean);
      return null;
    }
    try {
      const st = fs.statSync(entry.filePath);
      if (!st.isFile()) return null;
      return {
        filePath: entry.filePath,
        mimeType: entry.mimeType,
        sizeBytes: st.size,
      };
    } catch {
      return null;
    }
  }

  async dispatchTransfer(payload: {
    contentHash: string;
    targetNodeId?: string;
  }): Promise<DesktopDispatchResult> {
    if (!this.isConfigured()) {
      throw new Error("当前设备尚未绑定控制面，请先在「互联设备」中绑定");
    }
    const targetNodeId = (payload.targetNodeId || this.config.nodeId).trim();
    if (targetNodeId !== this.config.nodeId) {
      throw new Error("旧版 v1 远程推送已下线，请在目标设备上点击「下载到本机」通过 relay-v2 拉取");
    }
    // Storage device -> this device is a relay-v2 fetch through the Rust sidecar; the NAS
    // never served v1 download plans (it is not a provider), so there is no fallback.
    if (!this.sidecar.isAvailable()) {
      throw new Error("Rust 传输引擎 fognas-sidecar 未安装，无法下载");
    }
    const known = this.cloudFiles.find((f) => f.contentHash === payload.contentHash);
    const fileName = known?.fileName || payload.contentHash;
    const sizeBytes = known?.sizeBytes || 0;
    const localId = this.launchRustSidecarFetch({ contentHash: payload.contentHash, fileName, sizeBytes });
    return {
      requestId: localId,
      planId: null,
      targetNodeId,
      contentHash: payload.contentHash,
      fileName,
      sizeBytes,
      status: "fetching",
    };
  }

  private collectUploadFiles(
    inputPaths: string[],
    maxFiles = 500,
  ): { files: Array<{ filePath: string; relativeDirs: string[] }>; skipped: number } {
    const files: Array<{ filePath: string; relativeDirs: string[] }> = [];
    let skipped = 0;
    const visit = (target: string, depth: number, relativeDirs: string[]) => {
      if (files.length >= maxFiles || depth > 8) {
        skipped += 1;
        return;
      }
      let stat: fs.Stats;
      try {
        stat = fs.statSync(target);
      } catch {
        skipped += 1;
        return;
      }
      if (stat.isFile()) {
        if (stat.size > 0) files.push({ filePath: target, relativeDirs });
        else skipped += 1;
        return;
      }
      if (stat.isDirectory()) {
        const dirName = path.basename(target).trim();
        const nextDirs = dirName ? [...relativeDirs, dirName] : relativeDirs;
        try {
          for (const entry of fs.readdirSync(target)) {
            if (files.length >= maxFiles) {
              skipped += 1;
              break;
            }
            visit(path.join(target, entry), depth + 1, nextDirs);
          }
        } catch {
          skipped += 1;
        }
      }
    };
    for (const p of inputPaths) {
      if (p && p.trim()) visit(p.trim(), 0, []);
    }
    return { files, skipped };
  }

  startUploads(payload: DesktopUploadStartPayload): DesktopUploadStartResult {
    if (!this.isConfigured()) {
      throw new Error("当前设备尚未绑定控制面，请先在「互联设备」中绑定");
    }
    const rawPaths = Array.isArray(payload.filePaths) ? payload.filePaths : [];
    const { files, skipped } = this.collectUploadFiles(rawPaths);
    if (files.length === 0) {
      throw new Error("未找到可上传的非空文件");
    }
    const targetNodeId = (payload.targetNodeId || this.config.defaultTargetNodeId || "fs-cn-synology-sa6400").trim();
    const matchedDev = this.devices.find((d) => d.nodeId === targetNodeId);
    const targetLabel = matchedDev?.name || this.config.defaultTargetLabel || targetNodeId;
    const targetFolderId =
      typeof payload.targetFolderId === "string" && payload.targetFolderId.trim()
        ? payload.targetFolderId.trim()
        : null;

    // relay-v2 through the Rust sidecar is the only upload path: the v1 TS uploader (provider
    // staging + download plans) is retired, so there is nothing to fall back to.
    if (!this.sidecar.isAvailable()) {
      throw new Error("Rust 传输引擎 fognas-sidecar 未安装，无法上传");
    }
    this.launchRustSidecarUploadBatch(files, {
      targetNodeId,
      targetLabel,
      targetFolderId,
      concurrency: payload.concurrency,
      // No consumer unpacks FGMB bundles into the library yet (the NAS has no volume roots),
      // so a packed batch would land as one opaque file. Opt-in only.
      enableMicroBundles: payload.enableMicroBundles !== undefined ? Boolean(payload.enableMicroBundles) : this.config.enableMicroBundles !== false,
    });
    return {
      queued: files.length,
      skipped,
      targetNodeId,
      targetLabel,
      engine: "rust_sidecar",
    };
  }

  async planUploadBundles(filePaths: string[]): Promise<SidecarBundlePreview> {
    if (!this.sidecar.isAvailable()) {
      throw new Error("Rust 传输引擎 fognas-sidecar 未安装");
    }
    const { files } = this.collectUploadFiles(filePaths);
    const specs: SidecarUploadFileSpec[] = files.map((f) => ({
      local_path: f.filePath,
      rel_path: [...f.relativeDirs, path.basename(f.filePath)].join("/"),
    }));
    return this.sidecar.planBundles(specs);
  }

  /**
   * Download a file the storage device holds onto this device (relay-v2 fetch via the Rust
   * sidecar). Runs in the background as an active transfer; returns its local id.
   */
  private launchRustSidecarFetch(file: { contentHash: string; fileName: string; sizeBytes: number }): string {
    const localId = `rs_fetch_${crypto.randomBytes(5).toString("hex")}`;
    const nowIso = new Date().toISOString();
    const snap: ActiveTransferSnapshot = {
      planId: localId,
      requestId: localId,
      direction: "download",
      targetLabel: "本机",
      fileName: file.fileName,
      contentHash: file.contentHash,
      totalBytes: file.sizeBytes,
      downloadedBytes: 0,
      progressPct: 0,
      speedMbps: 0,
      etaSeconds: null,
      parallelism: 1,
      status: "claiming",
      startedAt: nowIso,
      updatedAt: nowIso,
      reassignedChunks: 0,
      hedgesStarted: 0,
      hedgesWon: 0,
      resumedChunks: 0,
      chunks: [],
      providers: [],
    };
    this.activeSnapshots.set(localId, snap);
    this.addLog("info", "fetch", `开始下载到本机：${file.fileName}`);
    this.broadcast("snapshot", this.getFullState());

    const startedMs = Date.now();
    const ctrl = new AbortController();
    this.activeControllers.set(localId, ctrl);

    void (async () => {
      let result: SidecarFetchSnapshot | null = null;
      let errorMessage: string | undefined;
      let sidecarTaskId: string | null = null;
      let timer: NodeJS.Timeout | null = null;
      const cancelSidecar = () => {
        if (sidecarTaskId) void this.sidecar.cancelFetch(sidecarTaskId).catch(() => undefined);
      };
      ctrl.signal.addEventListener("abort", cancelSidecar);
      try {
        await this.sidecar.ensureStarted();
        // The sidecar keeps every fetch it ran: ours is the new one for this content.
        const baseline = new Set((await this.sidecar.listFetches()).map((f) => f.task_id));
        const outputDir =
          this.config.outputDir && fs.existsSync(this.config.outputDir)
            ? this.config.outputDir
            : path.join(os.homedir(), "Downloads");
        fs.mkdirSync(outputDir, { recursive: true });
        const running = this.sidecar.fetchFile({
          control_url: this.config.controlUrl,
          node_id: this.config.nodeId,
          node_token: this.config.nodeToken,
          content_hash: file.contentHash,
          output_dir: outputDir,
          provider_ca_path: this.hasProviderCa() ? this.config.providerCaPath : undefined,
        });
        timer = setInterval(() => {
          void (async () => {
            const mine = (await this.sidecar.listFetches().catch(() => [])).find(
              (f) => !baseline.has(f.task_id) && f.content_hash === file.contentHash,
            );
            if (!mine) return;
            if (!sidecarTaskId) {
              sidecarTaskId = mine.task_id;
              if (ctrl.signal.aborted) cancelSidecar();
            }
            const cur = this.activeSnapshots.get(localId);
            if (!cur) return;
            if (mine.file_name) cur.fileName = mine.file_name;
            if (mine.total_bytes > 0) cur.totalBytes = mine.total_bytes;
            cur.downloadedBytes = Math.max(cur.downloadedBytes, Math.min(cur.totalBytes, mine.done_bytes));
            cur.progressPct = cur.totalBytes > 0 ? Number(((cur.downloadedBytes / cur.totalBytes) * 100).toFixed(1)) : 0;
            cur.speedMbps = Number(mine.speed_mbps.toFixed(2));
            cur.etaSeconds =
              mine.speed_mbps > 0
                ? Math.round(((cur.totalBytes - cur.downloadedBytes) * 8) / (mine.speed_mbps * 1_000_000))
                : null;
            cur.status = mine.status === "receiving" ? "downloading" : "claiming";
            cur.updatedAt = new Date().toISOString();
            this.broadcast("transfer_progress", cur);
          })();
        }, 500);
        result = await running;
      } catch (err) {
        errorMessage = (err as Error).message;
      } finally {
        if (timer) clearInterval(timer);
        ctrl.signal.removeEventListener("abort", cancelSidecar);
      }

      const durationMs = Math.max(1, Date.now() - startedMs);
      const sizeBytes = result?.total_bytes || file.sizeBytes;
      const status: CompletedTransferRecord["status"] =
        result?.status === "completed" ? "completed" : ctrl.signal.aborted || result?.status === "cancelled" ? "cancelled" : "failed";
      const rec: CompletedTransferRecord = {
        planId: localId,
        requestId: result?.fetch_id || localId,
        direction: "download",
        targetLabel: "本机",
        fileName: result?.file_name || file.fileName,
        savedPath: result?.saved_path || "",
        contentHash: file.contentHash,
        actualHash: status === "completed" ? file.contentHash : "",
        sizeBytes,
        durationMs,
        avgMbps: status === "completed" ? Number(((sizeBytes * 8) / (durationMs / 1000) / 1_000_000).toFixed(2)) : 0,
        status,
        errorMessage: status === "completed" ? undefined : result?.error || errorMessage || (status === "cancelled" ? "已取消" : undefined),
        completedAt: new Date().toISOString(),
        reassignedChunks: 0,
        hedgesWon: 0,
        providersUsed: { relay_v2_fetch: 1 },
      };
      this.history = this.store.appendHistory(rec);
      this.addLog(
        status === "completed" ? "info" : "warn",
        "fetch",
        status === "completed"
          ? `已下载到本机：${rec.fileName} → ${rec.savedPath} (${rec.avgMbps} Mbps)`
          : `下载 ${rec.fileName} ${status === "cancelled" ? "已取消" : `失败：${rec.errorMessage}`}`,
      );
      this.broadcast("transfer_completed", rec);
    })().finally(() => {
      this.activeControllers.delete(localId);
      this.activeSnapshots.delete(localId);
      this.broadcast("snapshot", this.getFullState());
    });
    return localId;
  }

  private launchRustSidecarUploadBatch(
    files: Array<{ filePath: string; relativeDirs: string[] }>,
    opts: {
      targetNodeId: string;
      targetLabel: string;
      targetFolderId: string | null;
      concurrency?: number;
      enableMicroBundles: boolean;
    },
  ): void {
    const batchId = `rs_batch_${crypto.randomBytes(5).toString("hex")}`;
    const nowIso = new Date().toISOString();
    let totalBytes = 0;
    const specs: SidecarUploadFileSpec[] = files.map((f) => {
      let sz = 0;
      try {
        sz = fs.statSync(f.filePath).size;
      } catch {
        sz = 0;
      }
      totalBytes += sz;
      const folder = this.resolveTargetFolderPath(opts.targetFolderId, f.relativeDirs);
      const relPath = [...f.relativeDirs, path.basename(f.filePath)].join("/");
      return {
        local_path: f.filePath,
        rel_path: relPath,
        target_folder: folder,
      };
    });

    const snap: ActiveTransferSnapshot = {
      planId: batchId,
      requestId: batchId,
      direction: "upload",
      targetLabel: opts.targetLabel,
      fileName: `Rust 并发上传 (${files.length} 个文件)`,
      contentHash: "",
      totalBytes,
      downloadedBytes: 0,
      progressPct: 0,
      speedMbps: 0,
      etaSeconds: null,
      parallelism: opts.concurrency ?? this.maxConcurrentUploads,
      status: "downloading",
      startedAt: nowIso,
      updatedAt: nowIso,
      reassignedChunks: 0,
      hedgesStarted: 0,
      hedgesWon: 0,
      resumedChunks: 0,
      chunks: [],
      providers: [],
    };
    this.activeSnapshots.set(batchId, snap);
    this.activeUploadTaskIds.add(batchId);
    this.addLog(
      "info",
      "rust-sidecar",
      `启用 Rust 引擎上传 ${files.length} 个文件（微包裹=${opts.enableMicroBundles ? "开" : "关"}，并发=${this.maxConcurrentUploads}）→ ${opts.targetLabel}`,
    );
    this.broadcast("snapshot", this.getFullState());

    const startedMs = Date.now();
    const ctrl = new AbortController();
    this.activeControllers.set(batchId, ctrl);
    let reportedBytes = 0;

    const recordBatch = (results: SidecarUploadTaskSnapshot[], errorMessage?: string) => {
      const failed = results.filter((r) => r.status !== "completed");
      const durationMs = Math.max(1, Date.now() - startedMs);
      const avgMbps = Number(((totalBytes * 8) / (durationMs / 1000) / 1_000_000).toFixed(2));
      const modes = [...new Set(results.map((r) => r.mode).filter(Boolean))].join(",");
      const ok = !errorMessage && failed.length === 0;
      const rec: CompletedTransferRecord = {
        planId: batchId,
        requestId: batchId,
        direction: "upload",
        targetLabel: opts.targetLabel,
        fileName: `Rust 批次 (${files.length} 文件 / ${results.length} 任务)`,
        savedPath: files[0]?.filePath || "",
        contentHash: results[0]?.content_hash || "",
        actualHash: results[0]?.content_hash || "",
        sizeBytes: totalBytes,
        durationMs,
        avgMbps,
        status: ok ? "completed" : ctrl.signal.aborted ? "cancelled" : "failed",
        errorMessage:
          errorMessage ??
          (failed.length > 0
            ? failed.map((f) => `${f.display_name}: ${describeUploadError(f.error || f.status)}`).join("; ")
            : undefined),
        completedAt: new Date().toISOString(),
        reassignedChunks: 0,
        hedgesWon: 0,
        providersUsed: { [modes || "relay_v2"]: results.length },
      };
      this.history = this.store.appendHistory(rec);
      this.addLog(
        ok ? "info" : "warn",
        "rust-sidecar",
        errorMessage
          ? `Rust 批次中断: ${errorMessage}`
          : `Rust 批次完成: ${results.length - failed.length}/${results.length} 成功 (${modes || "relay_v2"}, ${avgMbps} Mbps)`,
      );
      this.broadcast("transfer_completed", rec);
      void this.syncCloudWorkspace();
    };

    void (async () => {
      try {
        const results = await this.runSidecarUpload({
          specs,
          targetNodeId: opts.targetNodeId,
          enableMicroBundles: opts.enableMicroBundles,
          concurrency: opts.concurrency,
          signal: ctrl.signal,
          onProgress: (done, speed) => {
            // Monotonic: a task finishing must never make the bar jump backwards.
            reportedBytes = Math.max(reportedBytes, Math.min(totalBytes, done));
            const cur = this.activeSnapshots.get(batchId);
            if (cur && totalBytes > 0) {
              cur.downloadedBytes = reportedBytes;
              cur.progressPct = Number(((cur.downloadedBytes / totalBytes) * 100).toFixed(1));
              cur.speedMbps = Number(speed.toFixed(2));
              cur.updatedAt = new Date().toISOString();
              this.broadcast("transfer_progress", cur);
            }
          },
        });
        recordBatch(results);
      } catch (err) {
        const partial = err instanceof SidecarBatchError ? err.partial : [];
        const doneCount = partial.filter((t) => t.status === "completed").length;
        recordBatch(
          partial,
          ctrl.signal.aborted
            ? `已取消（已完成 ${doneCount}/${partial.length} 个任务）`
            : `${describeUploadError((err as Error).message)}（已完成 ${doneCount}/${partial.length} 个任务，其余请重新上传）`,
        );
      }
    })().finally(() => {
      this.activeControllers.delete(batchId);
      this.activeSnapshots.delete(batchId);
      this.activeUploadTaskIds.delete(batchId);
      this.broadcast("snapshot", this.getFullState());
    });
  }

  /**
   * Upload files through the Rust sidecar (relay-v2) and resolve once every task has landed,
   * failed or been cancelled. Aborting `signal` cancels only this call's tasks.
   */
  private async runSidecarUpload(opts: {
    specs: SidecarUploadFileSpec[];
    targetNodeId: string;
    enableMicroBundles: boolean;
    concurrency?: number;
    signal: AbortSignal;
    onProgress?: (doneBytes: number, speedMbps: number) => void;
  }): Promise<SidecarUploadTaskSnapshot[]> {
    await this.sidecar.ensureStarted();
    // The sidecar keeps every task it has ever run (and may run other batches concurrently):
    // ours are the new ones whose display name is one of our paths or a bundle of them.
    const baseline = new Set((await this.sidecar.listTasks()).map((t) => t.task_id));
    const names = new Set(opts.specs.map((f) => f.rel_path));
    const ownTasks = (tasks: SidecarUploadTaskSnapshot[]) =>
      tasks.filter((t) => !baseline.has(t.task_id) && (t.is_micro_bundle || names.has(t.display_name)));
    const cancelOwn = async (): Promise<SidecarUploadTaskSnapshot[]> => {
      let own: SidecarUploadTaskSnapshot[] = [];
      try {
        own = ownTasks(await this.sidecar.listTasks());
      } catch {
        return [];
      }
      for (const t of own) {
        if (t.status !== "completed" && t.status !== "failed" && t.status !== "cancelled") {
          await this.sidecar.cancelTask(t.task_id).catch(() => false);
        }
      }
      return own;
    };
    if (opts.signal.aborted) throw new SidecarBatchError("aborted", []);
    const onAbort = () => void cancelOwn();
    opts.signal.addEventListener("abort", onAbort, { once: true });
    const pollTimer = opts.onProgress
      ? setInterval(() => {
          void this.sidecar
            .listTasks()
            .then((tasks) => {
              let done = 0;
              let speed = 0;
              for (const t of ownTasks(tasks)) {
                if (t.status === "completed") {
                  done += t.total_bytes;
                } else if (t.status === "uploading" || t.status === "completing") {
                  done += t.done_bytes;
                  speed += t.speed_mbps;
                }
              }
              opts.onProgress?.(done, speed);
            })
            .catch(() => {});
        }, 500)
      : null;
    try {
      return await this.sidecar.uploadBatch({
        control_url: this.config.controlUrl,
        node_token: this.config.nodeToken,
        target_node_id: opts.targetNodeId,
        provider_ca_path: this.hasProviderCa() ? this.config.providerCaPath : undefined,
        enable_micro_bundles: opts.enableMicroBundles,
        max_concurrent_uploads: this.maxConcurrentUploads,
        chunk_concurrency_per_file: Math.min(8, Math.max(2, opts.concurrency ?? 4)),
        files: opts.specs,
      });
    } catch (err) {
      // The batch request failed while the sidecar may still be pushing: stop our tasks so
      // nothing keeps uploading behind the user's back, and report what already finished.
      throw new SidecarBatchError((err as Error).message, await cancelOwn());
    } finally {
      if (pollTimer) clearInterval(pollTimer);
      opts.signal.removeEventListener("abort", onAbort);
    }
  }

  private resolveTargetFolderPath(
    targetFolderId?: string | null,
    relativeDirs?: string[],
  ): string | undefined {
    const rawSegments: string[] = [];
    if (targetFolderId) {
      const byId = new Map(this.driveCatalog.folders.map((f) => [f.id, f]));
      const chain: string[] = [];
      const visited = new Set<string>();
      let cur = byId.get(targetFolderId);
      while (cur && !visited.has(cur.id)) {
        visited.add(cur.id);
        if (cur.name.trim()) chain.unshift(cur.name.trim());
        cur = cur.parentId ? byId.get(cur.parentId) : undefined;
      }
      rawSegments.push(...chain);
    }
    if (relativeDirs && relativeDirs.length > 0) {
      rawSegments.push(...relativeDirs);
    }
    const reserved = new Set(["CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"]);
    const safeSegments: string[] = [];
    for (const seg of rawSegments) {
      const cleaned = String(seg || "")
        .replace(/[\x00-\x1f\x7f<>:"|?*\\/]+/g, "_")
        .trim()
        .replace(/[. ]+$/g, "");
      if (!cleaned || cleaned === "." || cleaned === ".." || cleaned.startsWith(".") || cleaned.startsWith("@") || cleaned.startsWith("#")) {
        continue;
      }
      if (reserved.has(cleaned.split(".", 1)[0].toUpperCase())) {
        continue;
      }
      safeSegments.push(cleaned.slice(0, 64));
      if (safeSegments.length >= 8) break;
    }
    if (!safeSegments.length) return undefined;
    const joined = safeSegments.join("/");
    return joined.length <= 255 ? joined : undefined;
  }

  async probeCloudAddUrls(urls: string[]): Promise<CloudAddProbeItem[]> {
    const cleanUrls = Array.from(
      new Set(
        (Array.isArray(urls) ? urls : [])
          .map((u) => String(u || "").trim())
          .filter(Boolean),
      ),
    ).slice(0, 20);
    if (cleanUrls.length === 0) {
      throw new Error("请至少输入一条 HTTP / HTTPS 链接");
    }

    const results: CloudAddProbeItem[] = new Array(cleanUrls.length);
    let cursor = 0;
    const workerCount = Math.min(4, cleanUrls.length);

    await Promise.all(
      Array.from({ length: workerCount }, async () => {
        while (cursor < cleanUrls.length) {
          const idx = cursor++;
          results[idx] = await probeRemoteUrl(cleanUrls[idx]);
        }
      }),
    );

    return results;
  }

  startCloudAdd(payload: CloudAddStartPayload): CloudAddStartResult {
    if (!this.isConfigured()) {
      throw new Error("当前设备尚未绑定控制面，请先在「互联设备」中绑定");
    }
    const rawItems = Array.isArray(payload.items) ? payload.items : [];
    const cleanedItems: Array<{ url: string; preferredFileName?: string }> = [];
    const seen = new Set<string>();
    for (const entry of rawItems) {
      const rawUrl = String(entry?.url || "").trim();
      if (!rawUrl || seen.has(rawUrl)) continue;
      const valid = validateHttpUrl(rawUrl).toString();
      seen.add(rawUrl);
      const pref = sanitizeFilename(entry?.fileName) ?? undefined;
      cleanedItems.push({ url: valid, preferredFileName: pref });
      if (cleanedItems.length >= 20) break;
    }
    if (cleanedItems.length === 0) {
      throw new Error("请至少提供一条有效的 HTTP / HTTPS 直链");
    }

    const targetNodeId = (payload.targetNodeId || this.config.defaultTargetNodeId || "fs-cn-synology-sa6400").trim();
    const matchedDev = this.devices.find((d) => d.nodeId === targetNodeId);
    const targetLabel = matchedDev?.name || this.config.defaultTargetLabel || targetNodeId;
    const targetFolderId =
      typeof payload.targetFolderId === "string" && payload.targetFolderId.trim()
        ? payload.targetFolderId.trim()
        : null;
    const keepLocalCopy = Boolean(payload.keepLocalCopy);

    const nowIso = new Date().toISOString();
    const taskIds: string[] = [];

    for (const item of cleanedItems) {
      const taskId = `url_${crypto.randomBytes(6).toString("hex")}`;
      const displayFileName = item.preferredFileName || extractFilenameFromHeadersAndUrl(undefined, item.url);
      const queuedSnap: ActiveTransferSnapshot = {
        planId: taskId,
        requestId: taskId,
        direction: "upload",
        targetLabel,
        sourceUrl: item.url,
        fileName: displayFileName,
        contentHash: "",
        totalBytes: 0,
        downloadedBytes: 0,
        progressPct: 0,
        speedMbps: 0,
        etaSeconds: null,
        parallelism: 4,
        status: "queued",
        startedAt: nowIso,
        updatedAt: nowIso,
        reassignedChunks: 0,
        hedgesStarted: 0,
        hedgesWon: 0,
        resumedChunks: 0,
        chunks: [],
        providers: [],
      };
      this.activeSnapshots.set(taskId, queuedSnap);
      this.cloudAddQueue.push({
        taskId,
        url: item.url,
        preferredFileName: item.preferredFileName,
        targetNodeId,
        targetLabel,
        targetFolderId,
        keepLocalCopy,
      });
      taskIds.push(taskId);
    }

    this.addLog("info", "cloud-add", `已提交 ${cleanedItems.length} 条云添加离线拉取任务 → ${targetLabel}`);
    this.broadcast("snapshot", this.getFullState());
    this.drainCloudAddQueue();

    return {
      queued: cleanedItems.length,
      taskIds,
      targetNodeId,
      targetLabel,
    };
  }

  private drainCloudAddQueue(): void {
    if (this.disposed || this.paused) return;
    while (this.activeCloudAddCount < this.maxConcurrentCloudAdds && this.cloudAddQueue.length > 0) {
      const next = this.cloudAddQueue.shift();
      if (!next) break;
      this.activeCloudAddCount += 1;
      this.launchCloudAddExecution(next);
    }
  }

  private launchCloudAddExecution(job: QueuedCloudAddJob): void {
    const { taskId, url, preferredFileName, targetNodeId, targetLabel, targetFolderId, keepLocalCopy } = job;
    this.activeUploadTaskIds.add(taskId);
    const ctrl = new AbortController();
    this.activeControllers.set(taskId, ctrl);

    const stagingDir = path.join(this.store.homeRoot, "staging", taskId);
    const destDir = keepLocalCopy ? this.config.outputDir : stagingDir;
    const startedAtIso = this.activeSnapshots.get(taskId)?.startedAt || new Date().toISOString();

    const cleanupStaging = () => {
      if (keepLocalCopy) return;
      try {
        if (fs.existsSync(stagingDir)) {
          fs.rmSync(stagingDir, { recursive: true, force: true });
        }
      } catch {
        // ignore cleanup error
      }
    };

    this.addLog("info", "cloud-add", `开始拉取远程链接 ${url} → ${targetLabel}`);

    let lastBroadcastAt = 0;

    void (async () => {
      // Phase 1: Stream remote HTTP/HTTPS resource to staging/local folder
      const fetched = await downloadRemoteUrlToFile({
        url,
        destDir,
        preferredFileName,
        signal: ctrl.signal,
        onProgress: (prog) => {
          const snap: ActiveTransferSnapshot = {
            planId: taskId,
            requestId: taskId,
            direction: "upload",
            targetLabel,
            sourceUrl: url,
            fileName: prog.fileName,
            contentHash: "",
            totalBytes: prog.totalBytes,
            downloadedBytes: prog.downloadedBytes,
            progressPct: prog.progressPct,
            speedMbps: prog.speedMbps,
            etaSeconds: prog.etaSeconds,
            parallelism: 1,
            status: "fetching_url",
            startedAt: startedAtIso,
            updatedAt: new Date().toISOString(),
            reassignedChunks: 0,
            hedgesStarted: 0,
            hedgesWon: 0,
            resumedChunks: 0,
            chunks: [],
            providers: [],
          };
          this.activeSnapshots.set(taskId, snap);
          const now = Date.now();
          if (now - lastBroadcastAt >= 180) {
            lastBroadcastAt = now;
            this.broadcast("transfer_progress", snap);
          }
        },
      });

      if (ctrl.signal.aborted) throw new Error("aborted");

      this.addLog(
        "info",
        "cloud-add",
        `远程拉取完成 ${fetched.fileName} (${fetched.totalBytes} bytes)，正在多路加速存入 ${targetLabel}`,
      );

      // Phase 2: Upload the staged file into the target NAS through the Rust sidecar (relay-v2)
      const resolvedTargetFolder = this.resolveTargetFolderPath(targetFolderId);
      const uploadStartedMs = Date.now();
      const relPath = path.basename(fetched.filePath);
      const results = await this.runSidecarUpload({
        specs: [{ local_path: fetched.filePath, rel_path: relPath, target_folder: resolvedTargetFolder }],
        targetNodeId,
        enableMicroBundles: this.config.enableMicroBundles !== false,
        signal: ctrl.signal,
        onProgress: (done, speed) => {
          const prev = this.activeSnapshots.get(taskId);
          if (!prev) return;
          const total = fetched.totalBytes || prev.totalBytes;
          const snap: ActiveTransferSnapshot = {
            ...prev,
            status: "uploading",
            totalBytes: total,
            downloadedBytes: Math.min(total, done),
            progressPct: total > 0 ? Number(((Math.min(total, done) / total) * 100).toFixed(1)) : 0,
            speedMbps: Number(speed.toFixed(2)),
            etaSeconds: null,
            updatedAt: new Date().toISOString(),
          };
          this.activeSnapshots.set(taskId, snap);
          const now = Date.now();
          if (now - lastBroadcastAt >= 180) {
            lastBroadcastAt = now;
            this.broadcast("transfer_progress", snap);
          }
        },
      });
      if (ctrl.signal.aborted) throw new Error("aborted");
      const uploaded = results.find((t) => t.display_name === relPath) ?? results[0];
      if (!uploaded || uploaded.status !== "completed") {
        throw new Error(describeUploadError(uploaded?.error || "上传未完成"));
      }
      const uploadMs = Math.max(1, Date.now() - uploadStartedMs);
      const record: CompletedTransferRecord = {
        planId: taskId,
        requestId: taskId,
        direction: "upload",
        targetLabel,
        fileName: fetched.fileName,
        savedPath: fetched.filePath,
        contentHash: uploaded.content_hash || "",
        actualHash: uploaded.content_hash || "",
        sizeBytes: fetched.totalBytes,
        durationMs: uploadMs,
        avgMbps: Number(((fetched.totalBytes * 8) / (uploadMs / 1000) / 1_000_000).toFixed(2)),
        status: "completed",
        completedAt: new Date().toISOString(),
        reassignedChunks: 0,
        hedgesWon: 0,
        providersUsed: { [uploaded.mode || "relay_v2"]: 1 },
      };

      const finalRecord: CompletedTransferRecord = {
        ...record,
        sourceUrl: url,
        savedPath: keepLocalCopy ? fetched.filePath : "",
      };

      this.activeSnapshots.delete(taskId);
      this.history = this.store.appendHistory(finalRecord);

      const fileKey = finalRecord.contentHash || finalRecord.fileName;
      if (fileKey && targetFolderId) {
        const validIds = new Set(this.driveCatalog.folders.map((f) => f.id));
        if (validIds.has(targetFolderId)) {
          this.driveCatalog = this.store.saveDriveCatalog({
            ...this.driveCatalog,
            fileFolders: { ...this.driveCatalog.fileFolders, [fileKey]: targetFolderId },
          });
        }
      }

      this.addLog("info", "cloud-add", `云添加已完成并入库：${finalRecord.fileName} → ${targetLabel}`);
      this.broadcast("transfer_completed", finalRecord);
      this.broadcast("snapshot", this.getFullState());
      void this.syncCloudWorkspace();
      if (targetNodeId === this.config.nodeId && !this.paused) {
        void this.pollOnce();
      }
    })()
      .catch((err) => {
        const snap = this.activeSnapshots.get(taskId);
        const aborted = ctrl.signal.aborted || (err as Error).message === "aborted";
        if (aborted && this.paused && !this.disposed) {
          this.cloudAddQueue.unshift(job);
          if (snap) {
            this.activeSnapshots.set(taskId, {
              ...snap,
              status: "queued",
              downloadedBytes: 0,
              progressPct: 0,
              speedMbps: 0,
              etaSeconds: null,
              chunks: [],
              providers: [],
              updatedAt: new Date().toISOString(),
            });
          }
          this.addLog("info", "cloud-add", `已暂停云添加任务 ${snap?.fileName || url}，恢复后重新拉取`);
          this.broadcast("snapshot", this.getFullState());
          return;
        }
        this.activeSnapshots.delete(taskId);
        const failRecord: CompletedTransferRecord = {
          planId: taskId,
          requestId: snap?.requestId || taskId,
          direction: "upload",
          targetLabel,
          sourceUrl: url,
          fileName: snap?.fileName || preferredFileName || extractFilenameFromHeadersAndUrl(undefined, url),
          savedPath: "",
          contentHash: snap?.contentHash || "",
          actualHash: "",
          sizeBytes: snap?.totalBytes || 0,
          durationMs: snap ? Date.now() - Date.parse(snap.startedAt) : 0,
          avgMbps: 0,
          status: aborted ? "cancelled" : "failed",
          errorMessage: aborted ? "已取消云添加" : (err as Error).message,
          completedAt: new Date().toISOString(),
          reassignedChunks: 0,
          hedgesWon: 0,
          providersUsed: {},
        };
        this.history = this.store.appendHistory(failRecord);
        this.addLog(
          aborted ? "warn" : "error",
          "cloud-add",
          `云添加 ${failRecord.fileName} ${aborted ? "已中止" : `失败: ${(err as Error).message}`}`,
        );
        this.broadcast("transfer_failed", failRecord);
        this.broadcast("snapshot", this.getFullState());
      })
      .finally(() => {
        cleanupStaging();
        this.activeCloudAddCount = Math.max(0, this.activeCloudAddCount - 1);
        this.activeUploadTaskIds.delete(taskId);
        this.activeControllers.delete(taskId);
        this.broadcast("status", this.getHealth());
        this.drainCloudAddQueue();
      });
  }

  async sendHeartbeat(): Promise<void> {
    if (!this.isConfigured()) return;
    const base = this.config.controlUrl.replace(/\/+$/, "");
    const totalMemMb = Math.round(os.totalmem() / (1024 * 1024));
    const usedMemPct = Number((((os.totalmem() - os.freemem()) / os.totalmem()) * 100).toFixed(1));
    let diskTotalGb: number | undefined;
    let diskUsedPct: number | undefined;
    try {
      const targetDir = this.config.outputDir && fs.existsSync(this.config.outputDir) ? this.config.outputDir : os.homedir();
      const statfs = fs.statfsSync(targetDir);
      const totalBytes = Number(statfs.blocks) * Number(statfs.bsize);
      const freeBytes = Number(statfs.bavail) * Number(statfs.bsize);
      if (Number.isFinite(totalBytes) && totalBytes > 0) {
        diskTotalGb = Number((totalBytes / 1024 ** 3).toFixed(2));
        diskUsedPct = Number(Math.max(0, Math.min(100, ((totalBytes - freeBytes) / totalBytes) * 100)).toFixed(1));
      }
    } catch {
      // ignore on unsupported platforms
    }
    try {
      await directJsonRequest(`${base}/api/nodes/heartbeat`, {
        method: "POST",
        headers: { "X-Node-Token": this.config.nodeToken },
        body: {
          cpu_cores: os.cpus().length,
          memory_total_mb: totalMemMb,
          memory_usage_pct: usedMemPct,
          ...(diskTotalGb !== undefined ? { disk_total_gb: diskTotalGb } : {}),
          ...(diskUsedPct !== undefined ? { disk_used_pct: diskUsedPct } : {}),
          uptime_seconds: Math.floor(os.uptime()),
          os_name: `${process.platform === "darwin" ? "macOS" : process.platform === "win32" ? "Windows" : os.type()} ${os.release()}`,
          architecture: process.arch,
          agent_version: `fognas-desktop-${DAEMON_VERSION}`,
        },
        timeoutMs: 12_000,
        caFilePath: this.hasProviderCa() ? this.config.providerCaPath : undefined,
        pool: this.pool,
      });
      this.lastHeartbeatAt = new Date().toISOString();
      this.lastHeartbeatError = null;
      this.broadcast("status", this.getHealth());
    } catch (err) {
      this.lastHeartbeatError = (err as Error).message;
      this.addLog("warn", "heartbeat", `心跳上报失败: ${this.lastHeartbeatError}`);
      this.broadcast("status", this.getHealth());
    }
  }

  async pollOnce(): Promise<{ queued: number; active: number }> {
    if (this.disposed || this.paused || !this.isConfigured()) {
      return { queued: 0, active: this.activeSnapshots.size };
    }
    if (Date.now() - this.lastDataPlaneOkAtMs > 25_000) {
      await this.reportDataPlaneStatus();
    }
    // Phase 3: v1 /api/transfers/plans polling is retired; downloads run on demand via relay-v2 fetch.
    this.lastPollAt = new Date().toISOString();
    this.lastPollError = null;
    this.broadcast("status", this.getHealth());
    return { queued: 0, active: this.activeSnapshots.size };
  }

  cancelTransfer(planId: string): boolean {
    const cloudQueuedIdx = this.cloudAddQueue.findIndex((j) => j.taskId === planId);
    if (cloudQueuedIdx >= 0) {
      const [removed] = this.cloudAddQueue.splice(cloudQueuedIdx, 1);
      this.activeSnapshots.delete(planId);
      this.addLog("warn", "cloud-add", `已从云添加队列移除 ${removed.url}`);
      this.broadcast("snapshot", this.getFullState());
      return true;
    }
    const ctrl = this.activeControllers.get(planId);
    if (!ctrl) return false;
    ctrl.abort();
    this.addLog("warn", "transfer", `手动中止任务 ${planId}（断点已保留）`);
    return true;
  }

  setPaused(paused: boolean): DaemonHealthSnapshot {
    this.paused = paused;
    if (paused) {
      let stopped = 0;
      for (const ctrl of this.activeControllers.values()) {
        ctrl.abort();
        stopped += 1;
      }
      const pendingCount = this.cloudAddQueue.length;
      this.addLog(
        "info",
        "daemon",
        stopped > 0
          ? `已全部暂停并中止 ${stopped} 个进行中任务（剩余 ${pendingCount} 个排队任务已挂起）`
          : "已暂停自动轮询与上传队列",
      );
    } else {
      this.addLog("info", "daemon", "已恢复传输与自动轮询");
      this.drainCloudAddQueue();
      if (this.isConfigured()) {
        void this.reportDataPlaneStatus().finally(() => {
          void this.pollOnce();
        });
      }
    }
    const health = this.getHealth();
    this.broadcast("status", health);
    return health;
  }

  updateSettings(patch: Partial<ReceiverConfig> & { providerCaPem?: string }): DaemonFullState {
    let providerCaPath = this.config.providerCaPath;
    if (patch.providerCaPem && patch.providerCaPem.trim()) {
      providerCaPath = this.store.saveProviderCaPem(patch.providerCaPem);
      this.addLog("info", "certs", `已更新 Provider CA 证书 (${providerCaPath})`);
    }
    const { providerCaPem: _ignore, ...rest } = patch;
    this.config = this.store.saveConfig({
      ...this.config,
      ...rest,
      providerCaPath,
    });
    this.scheduleTimers();
    const full = this.getFullState();
    this.broadcast("snapshot", full);
    return full;
  }

  async importCredentials(payload: CredentialBundleImport): Promise<{ note: string; state: DaemonFullState }> {
    const res = await onboardWithCredentialBundle(this.store, this.pool, payload);
    this.config = res.config;
    this.scheduleTimers();
    this.addLog("info", "onboarding", res.note);
    void this.reportDataPlaneStatus().finally(() => {
      void this.pollOnce();
    });
    void this.sendHeartbeat();
    void this.syncCloudWorkspace();
    const state = this.getFullState();
    this.broadcast("snapshot", state);
    return { note: res.note, state };
  }

  async registerWithAccount(payload: AccountRegisterPayload): Promise<{ note: string; state: DaemonFullState }> {
    const res = await onboardWithAccountLogin(this.store, this.pool, payload);
    this.config = res.config;
    this.scheduleTimers();
    this.addLog("info", "onboarding", res.note);
    void this.reportDataPlaneStatus().finally(() => {
      void this.pollOnce();
    });
    void this.sendHeartbeat();
    void this.syncCloudWorkspace();
    const state = this.getFullState();
    this.broadcast("snapshot", state);
    return { note: res.note, state };
  }

  private static isIgnoredBackupEntry(name: string): boolean {
    if (!name) return true;
    const lower = name.toLowerCase();
    if (name.startsWith(".") || name.startsWith("~$")) return true;
    if (lower === "thumbs.db" || lower === "desktop.ini" || lower === ".ds_store") return true;
    if (/\.(tmp|part|crdownload|downloading|bak~)$/i.test(lower)) return true;
    return false;
  }

  addBackupRule(payload: AutoBackupRuleCreatePayload): DaemonFullState {
    const rawDir = (payload.localDir || "").trim();
    if (!rawDir) {
      throw new Error("请选择或输入需要备份的本地文件夹路径");
    }
    const resolved = path.resolve(rawDir);
    if (!fs.existsSync(resolved) || !fs.statSync(resolved).isDirectory()) {
      throw new Error(`本地目录不存在或无法访问：${resolved}`);
    }
    const dup = this.backupRules.find((r) => r.localDir.toLowerCase() === resolved.toLowerCase());
    if (dup) {
      throw new Error(`该目录已在备份规则中（${dup.label}）`);
    }
    const targetNodeId = (payload.targetNodeId || this.config.defaultTargetNodeId || "fs-cn-synology-sa6400").trim();
    const matchedDev = this.devices.find((d) => d.nodeId === targetNodeId);
    const targetLabel = matchedDev?.name || this.config.defaultTargetLabel || targetNodeId;
    const label = (payload.label || "").trim() || path.basename(resolved) || "本地备份";
    const rule: StoredAutoBackupRule = {
      id: `bk_${crypto.randomBytes(5).toString("hex")}`,
      localDir: resolved,
      label,
      targetNodeId,
      targetLabel,
      targetFolderId: payload.targetFolderId ?? null,
      intervalMinutes: Math.max(5, Math.min(1440, Number(payload.intervalMinutes ?? 30))),
      // Explicitly default OFF so nothing ever auto-uploads without explicit opt-in
      enabled: Boolean(payload.enabled ?? false),
      ignoreHidden: payload.ignoreHidden !== false,
      maxFileSizeMb: Math.max(0, Number(payload.maxFileSizeMb ?? 0)),
      createdAt: new Date().toISOString(),
      lastScanAt: null,
      lastUploadCount: 0,
      lastSkippedCount: 0,
      lastError: null,
      totalBackedUpCount: 0,
      syncedFingerprints: {},
    };
    this.backupRules = this.store.saveBackupRules([rule, ...this.backupRules]);
    this.addLog(
      "info",
      "backup",
      `新增备份规则「${rule.label}」(${rule.localDir} → ${rule.targetLabel}，自动监听=${rule.enabled ? "已开启" : "已暂停"})`,
    );
    const full = this.getFullState();
    this.broadcast("snapshot", full);
    return full;
  }

  updateBackupRule(
    id: string,
    patch: Partial<
      Pick<
        AutoBackupRule,
        "label" | "targetNodeId" | "targetFolderId" | "intervalMinutes" | "enabled" | "ignoreHidden" | "maxFileSizeMb"
      >
    >,
  ): DaemonFullState {
    const idx = this.backupRules.findIndex((r) => r.id === id);
    if (idx < 0) throw new Error("未找到对应的自动备份规则");
    const cur = this.backupRules[idx];
    const nextNodeId = patch.targetNodeId !== undefined ? patch.targetNodeId.trim() : cur.targetNodeId;
    const matchedDev = this.devices.find((d) => d.nodeId === nextNodeId);
    const nextRule: StoredAutoBackupRule = {
      ...cur,
      label: patch.label !== undefined && patch.label.trim() ? patch.label.trim() : cur.label,
      targetNodeId: nextNodeId,
      targetLabel: matchedDev?.name || cur.targetLabel,
      targetFolderId: patch.targetFolderId !== undefined ? patch.targetFolderId : cur.targetFolderId,
      intervalMinutes:
        patch.intervalMinutes !== undefined
          ? Math.max(5, Math.min(1440, Number(patch.intervalMinutes)))
          : cur.intervalMinutes,
      enabled: patch.enabled !== undefined ? Boolean(patch.enabled) : cur.enabled,
      ignoreHidden: patch.ignoreHidden !== undefined ? Boolean(patch.ignoreHidden) : cur.ignoreHidden,
      maxFileSizeMb: patch.maxFileSizeMb !== undefined ? Math.max(0, Number(patch.maxFileSizeMb)) : cur.maxFileSizeMb,
    };
    const updated = [...this.backupRules];
    updated[idx] = nextRule;
    this.backupRules = this.store.saveBackupRules(updated);
    const full = this.getFullState();
    this.broadcast("snapshot", full);
    return full;
  }

  deleteBackupRule(id: string): DaemonFullState {
    const next = this.backupRules.filter((r) => r.id !== id);
    if (next.length === this.backupRules.length) {
      throw new Error("未找到对应的自动备份规则");
    }
    this.backupRules = this.store.saveBackupRules(next);
    const full = this.getFullState();
    this.broadcast("snapshot", full);
    return full;
  }

  scanBackupRule(id: string, dryRun = false): AutoBackupScanResult {
    const idx = this.backupRules.findIndex((r) => r.id === id);
    if (idx < 0) throw new Error("未找到对应的自动备份规则");
    const rule = this.backupRules[idx];
    if (!fs.existsSync(rule.localDir) || !fs.statSync(rule.localDir).isDirectory()) {
      rule.lastError = `本地目录不存在：${rule.localDir}`;
      rule.lastScanAt = new Date().toISOString();
      this.backupRules = this.store.saveBackupRules([...this.backupRules]);
      this.broadcast("snapshot", this.getFullState());
      throw new Error(rule.lastError);
    }

    const maxBytes = rule.maxFileSizeMb > 0 ? rule.maxFileSizeMb * 1024 * 1024 : 0;
    const pending: Array<{ absPath: string; relPath: string; size: number; mtimeMs: number }> = [];
    let unchangedCount = 0;
    let skippedCount = 0;

    const walk = (dir: string, depth: number) => {
      if (depth > 8 || pending.length >= 200) return;
      let entries: fs.Dirent[];
      try {
        entries = fs.readdirSync(dir, { withFileTypes: true });
      } catch {
        skippedCount += 1;
        return;
      }
      for (const entry of entries) {
        if (pending.length >= 200) break;
        if (rule.ignoreHidden && FogNasDaemonManager.isIgnoredBackupEntry(entry.name)) {
          skippedCount += 1;
          continue;
        }
        const absPath = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          walk(absPath, depth + 1);
          continue;
        }
        if (!entry.isFile()) continue;
        let st: fs.Stats;
        try {
          st = fs.statSync(absPath);
        } catch {
          skippedCount += 1;
          continue;
        }
        if (st.size <= 0 || (maxBytes > 0 && st.size > maxBytes)) {
          skippedCount += 1;
          continue;
        }
        const relPath = path.relative(rule.localDir, absPath).split(path.sep).join("/");
        const mtimeMs = Math.floor(st.mtimeMs);
        const prev = rule.syncedFingerprints[relPath];
        if (prev && prev.size === st.size && prev.mtimeMs === mtimeMs) {
          unchangedCount += 1;
          continue;
        }
        pending.push({ absPath, relPath, size: st.size, mtimeMs });
      }
    };

    walk(rule.localDir, 0);

    const pendingBytes = pending.reduce((acc, item) => acc + item.size, 0);
    const sampleFiles = pending.slice(0, 6).map((item) => item.relPath);
    let queuedCount = 0;

    if (!dryRun && pending.length > 0) {
      // Ensure a dedicated cloud folder for this backup rule under targetFolderId
      const folders = this.driveCatalog.folders.map((f) => ({ ...f }));
      const validIds = new Set(folders.map((f) => f.id));
      const parentId = rule.targetFolderId && validIds.has(rule.targetFolderId) ? rule.targetFolderId : null;
      const destFld = this.ensureFolderByName(folders, rule.label, new Date().toISOString(), parentId);
      this.driveCatalog = this.store.saveDriveCatalog({
        ...this.driveCatalog,
        folders,
      });

      const res = this.startUploads({
        filePaths: pending.map((p) => p.absPath),
        targetNodeId: rule.targetNodeId,
        targetFolderId: destFld.id,
      });
      queuedCount = res.queued;
      // Only mark the files actually accepted into the upload queue as synced.
      for (const item of pending.slice(0, queuedCount)) {
        rule.syncedFingerprints[item.relPath] = { size: item.size, mtimeMs: item.mtimeMs };
      }
      rule.lastScanAt = new Date().toISOString();
      rule.lastUploadCount = queuedCount;
      rule.lastSkippedCount = skippedCount;
      rule.lastError = null;
      rule.totalBackedUpCount += queuedCount;
      this.backupRules = this.store.saveBackupRules([...this.backupRules]);
      this.addLog("info", "backup", `备份规则「${rule.label}」触发上传 ${queuedCount} 个新增/变更文件`);
    } else if (!dryRun) {
      rule.lastScanAt = new Date().toISOString();
      rule.lastUploadCount = 0;
      rule.lastSkippedCount = skippedCount;
      rule.lastError = null;
      this.backupRules = this.store.saveBackupRules([...this.backupRules]);
    }

    const full = this.getFullState();
    this.broadcast("snapshot", full);
    return {
      ruleId: rule.id,
      dryRun,
      pendingCount: pending.length,
      pendingBytes,
      unchangedCount,
      skippedCount,
      queuedCount,
      sampleFiles,
      state: full,
    };
  }

  private runDueBackupRules(): void {
    const now = Date.now();
    for (const rule of this.backupRules) {
      if (!rule.enabled) continue;
      const lastMs = rule.lastScanAt ? Date.parse(rule.lastScanAt) : 0;
      if (lastMs && now - lastMs < rule.intervalMinutes * 60_000) continue;
      try {
        this.scanBackupRule(rule.id, false);
      } catch (err) {
        this.addLog("warn", "backup", `自动备份「${rule.label}」扫描失败: ${(err as Error).message}`);
      }
    }
  }

  async shutdown(): Promise<void> {
    this.disposed = true;
    this.reverseProvider.stop();
    await this.sidecar.stop();
    if (this.pollTimer) clearInterval(this.pollTimer);
    if (this.heartbeatTimer) clearInterval(this.heartbeatTimer);
    if (this.dataPlaneTimer) clearInterval(this.dataPlaneTimer);
    if (this.backupTimer) clearInterval(this.backupTimer);
    for (const ctrl of this.activeControllers.values()) {
      ctrl.abort();
    }
    this.pool.destroyAll();
  }
}
