import { useEffect, useMemo, useRef, useState } from "preact/hooks";
import type {
  ActiveTransferSnapshot,
  AutoBackupRule,
  AutoBackupRuleCreatePayload,
  AutoBackupScanResult,
  CloudAddProbeItem,
  CloudAddStartPayload,
  CloudAddStartResult,
  CompletedTransferRecord,
  DaemonFullState,
  DaemonLogEntry,
  DesktopThemeId,
  DriveCatalogState,
  DriveFileItem,
  MeshDeviceItem,
  NativeFileDropEvent,
  ReceiverConfig,
} from "../../shared/types.js";
import type { FogNasDesktopApi } from "../preload.js";
import { DashboardView } from "./DashboardView.js";
import { DevicesView } from "./DevicesView.js";
import { NasView } from "./NasView.js";
import { DriveView } from "./DriveView.js";
import { HomeView } from "./HomeView.js";
import { formatBytes } from "./LedStrip.js";
import { SettingsView } from "./SettingsView.js";
import { TransfersView } from "./TransfersView.js";
import { errorText } from "./errorText.js";

declare global {
  interface Window {
    fognasDesktop: FogNasDesktopApi & { isBrowserPreview?: boolean };
  }
}

type NavTab = "home" | "drive" | "nas" | "transfers" | "dashboard" | "devices" | "settings";
type OnboardTab = "account" | "bundle";

const THEMES: Array<{ id: DesktopThemeId; label: string }> = [
  { id: "vibe-matte", label: "Matte" },
  { id: "obsidian", label: "Obsidian" },
  { id: "graphite", label: "Graphite" },
  { id: "paper", label: "Paper" },
];

function formatStorageGb(gb: number | undefined): string {
  if (gb === undefined || !Number.isFinite(gb)) return "--";
  return gb >= 1024 ? `${(gb / 1024).toFixed(2)} TB` : `${gb.toFixed(0)} GB`;
}

function storageUsedPct(freeGb: number | undefined, totalGb: number | undefined): number {
  if (freeGb === undefined || totalGb === undefined || totalGb <= 0) return 0;
  return Math.max(0, Math.min(100, Math.round(((totalGb - freeGb) / totalGb) * 100)));
}

function inferCategory(fileName: string): DriveFileItem["category"] {
  const lower = fileName.toLowerCase();
  if (/\.(zip|rar|7z|tar|gz|bin|iso)$/.test(lower)) return "archive";
  if (/\.(mp4|mkv|mov|avi|webm)$/.test(lower)) return "video";
  if (/\.(pdf|doc|docx|xls|xlsx|md|txt|ppt|pptx)$/.test(lower)) return "document";
  return "other";
}

function deviceKindLabel(kind: MeshDeviceItem["kind"]): string {
  if (kind === "nas") return "群晖 NAS";
  if (kind === "macos") return "macOS";
  if (kind === "windows") return "Windows";
  return "Linux";
}

export function DesktopApp() {
  const [state, setState] = useState<DaemonFullState | null>(null);
  const [tab, setTab] = useState<NavTab>("home");
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem("fognas.sidebar.collapsed") === "1";
    } catch {
      return false;
    }
  });

  // Drive target device & dispatch modal
  const [sendTargetDevice, setSendTargetDevice] = useState<string>("fs-cn-synology-sa6400");
  const [currentNasPath, setCurrentNasPath] = useState<string>("");
  const [currentDriveFolder, setCurrentDriveFolder] = useState<{ id: string | null; name: string | null }>({
    id: null,
    name: null,
  });
  const [nativeDragState, setNativeDragState] = useState<{ count: number } | null>(null);
  const [dispatchPickerBatch, setDispatchPickerBatch] = useState<{ label: string; files: DriveFileItem[] } | null>(null);
  const [dispatchingHash, setDispatchingHash] = useState<string>("");
  const [addDeviceOpen, setAddDeviceOpen] = useState(false);
  const [showAdvancedLogs, setShowAdvancedLogs] = useState(false);

  const [onboardTab, setOnboardTab] = useState<OnboardTab>("account");
  const [theme, setTheme] = useState<DesktopThemeId>("vibe-matte");
  const [platform, setPlatform] = useState<string>("win32");
  const [toast, setToast] = useState<{ tone: "ok" | "err" | "info"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  // Mode A: Credential bundle form
  const [bundleJson, setBundleJson] = useState("");
  const [controlUrl, setControlUrl] = useState("https://v.fogidc.com");
  const [nodeId, setNodeId] = useState("");
  const [nodeToken, setNodeToken] = useState("");
  const [providerCaPem, setProviderCaPem] = useState("");

  // Mode B: Account login & auto-register device form
  const [acctControlUrl, setAcctControlUrl] = useState("https://v.fogidc.com");
  const [acctUser, setAcctUser] = useState("");
  const [acctPass, setAcctPass] = useState("");
  const [acctDeviceName, setAcctDeviceName] = useState("");
  const [acctRegion, setAcctRegion] = useState("cn-desktop");

  const toastTimerRef = useRef<number | null>(null);

  const showToast = (tone: "ok" | "err" | "info", text: string) => {
    setToast({ tone, text });
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    toastTimerRef.current = window.setTimeout(() => {
      setToast(null);
      toastTimerRef.current = null;
    }, 3600);
  };

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
  }, [theme]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setAddDeviceOpen(false);
        setDispatchPickerBatch(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    let mounted = true;
    void window.fognasDesktop.osInfo().then((info) => {
      if (mounted) setPlatform(info.platform);
    });

    const loadInitial = async () => {
      try {
        const full = await window.fognasDesktop.getState();
        if (!mounted) return;
        setState(full);
        setTheme(full.config.theme || "vibe-matte");
        setControlUrl(full.config.controlUrl || "https://v.fogidc.com");
        setAcctControlUrl(full.config.controlUrl || "https://v.fogidc.com");
        setNodeId(full.config.nodeId || "");
        setAcctDeviceName(full.config.deviceName || "");
        setSendTargetDevice(full.config.defaultTargetNodeId || "fs-cn-synology-sa6400");
      } catch (err) {
        showToast("err", `连接后台服务失败: ${errorText(err)}`);
      }
    };
    void loadInitial();

    const unsub = window.fognasDesktop.onDaemonEvent((evt) => {
      if (!mounted) return;
      if (evt.type === "snapshot") {
        setState(evt.payload as DaemonFullState);
      } else if (evt.type === "status") {
        setState((prev) => (prev ? { ...prev, health: evt.payload as DaemonFullState["health"] } : prev));
      } else if (evt.type === "transfer_progress") {
        const snap = evt.payload as ActiveTransferSnapshot;
        setState((prev) => {
          if (!prev) return prev;
          const idx = prev.activeTransfers.findIndex((t) => t.planId === snap.planId);
          const next = [...prev.activeTransfers];
          if (idx >= 0) next[idx] = snap;
          else next.unshift(snap);
          const agg = next.reduce((acc, item) => acc + item.speedMbps, 0);
          return {
            ...prev,
            activeTransfers: next,
            health: {
              ...prev.health,
              activeCount: next.length,
              aggregateSpeedMbps: Number(agg.toFixed(2)),
            },
          };
        });
      } else if (evt.type === "log") {
        const entry = evt.payload as DaemonLogEntry;
        setState((prev) => (prev ? { ...prev, logs: [entry, ...prev.logs].slice(0, 120) } : prev));
      } else if (evt.type === "transfer_completed") {
        const rec = evt.payload as CompletedTransferRecord;
        showToast("ok", `已完成 ${rec.fileName} · ${rec.avgMbps.toFixed(1)} Mbps`);
      }
    });

    return () => {
      mounted = false;
      unsub();
    };
  }, []);

  const health = state?.health;
  const config = state?.config;
  const activeTransfers = state?.activeTransfers ?? [];
  const history = state?.history ?? [];
  const logs = state?.logs ?? [];
  const isMac = platform === "darwin";

  const defaultTargetId = config?.defaultTargetNodeId || "fs-cn-synology-sa6400";

  // Real registered user devices synced from /api/desktop/devices (zero hardcoded mock devices)
  const meshDevices = useMemo<MeshDeviceItem[]>(() => {
    const synced = state?.devices ?? [];
    if (synced.length > 0) {
      return synced.map((dev) => ({
        ...dev,
        isDefaultTarget: defaultTargetId ? dev.nodeId === defaultTargetId : dev.isDefaultTarget,
      }));
    }
    return [];
  }, [state?.devices, defaultTargetId]);

  const defaultTargetDevice = useMemo<MeshDeviceItem>(() => {
    const matched = meshDevices.find((d) => d.isDefaultTarget) ?? meshDevices[0];
    if (matched) return matched;
    return {
      nodeId: defaultTargetId,
      name: config?.defaultTargetLabel || "群晖 NAS",
      kind: "nas",
      online: false,
      isCurrentDevice: false,
      isDefaultTarget: true,
      lastSeenAt: health?.configured ? "等待同步" : "未绑定",
    };
  }, [meshDevices, defaultTargetId, config?.defaultTargetLabel, health?.configured]);

  // Real cloud files synced from /api/desktop/files, merged with any active or local history items
  const driveFiles = useMemo<DriveFileItem[]>(() => {
    const map = new Map<string, DriveFileItem>();
    for (const file of state?.cloudFiles ?? []) {
      map.set(file.contentHash || file.fileName, file);
    }
    for (const rec of history) {
      if (rec.status !== "completed") continue;
      if (!map.has(rec.contentHash || rec.planId)) {
        map.set(rec.contentHash || rec.planId, {
          contentHash: rec.contentHash,
          fileName: rec.fileName,
          sizeBytes: rec.sizeBytes,
          updatedAt: rec.completedAt,
          storedOnLabel: defaultTargetDevice.name,
          category: inferCategory(rec.fileName),
          available: true,
        });
      }
    }
    for (const act of activeTransfers) {
      if (!map.has(act.contentHash || act.planId)) {
        map.set(act.contentHash || act.planId, {
          contentHash: act.contentHash,
          fileName: act.fileName,
          sizeBytes: act.totalBytes,
          updatedAt: act.updatedAt,
          storedOnLabel: `${defaultTargetDevice.name} (同步中)`,
          category: inferCategory(act.fileName),
          available: true,
        });
      }
    }
    return [...map.values()];
  }, [state?.cloudFiles, history, activeTransfers, defaultTargetDevice.name]);

  const homeRecentFiles = useMemo(() => {
    const cat = state?.driveCatalog;
    const trashed = cat?.trashedFiles ?? {};
    const purged = new Set(cat?.purgedKeys ?? []);
    const vaulted = new Set(cat?.vaultKeys ?? []);
    return driveFiles.filter((f) => {
      const k = f.contentHash || f.fileName;
      return !trashed[k] && !purged.has(k) && !vaulted.has(k);
    });
  }, [driveFiles, state?.driveCatalog]);

  const traffic = state?.traffic ?? null;
  const trafficBars = useMemo(() => {
    const daily = traffic?.daily ?? [];
    if (daily.length === 0) return [];
    const peak = Math.max(...daily.map((d) => d.gb), 0.1);
    return daily.map((d) => ({
      day: d.label,
      gb: d.gb > 0 ? d.gb.toFixed(2) : "0",
      pct: d.gb > 0 ? Math.max(8, Math.round((d.gb / peak) * 100)) : 0,
      transfers: d.transfers,
      avgMbps: d.avgMbps,
    }));
  }, [traffic]);

  const totalCarriedBytes = useMemo(() => {
    const doneBytes = history.reduce((acc, h) => acc + (h.status === "completed" ? h.sizeBytes : 0), 0);
    const liveBytes = activeTransfers.reduce((acc, a) => acc + a.downloadedBytes, 0);
    return doneBytes + liveBytes;
  }, [history, activeTransfers]);

  const toggleSidebar = () => {
    setSidebarCollapsed((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem("fognas.sidebar.collapsed", next ? "1" : "0");
      } catch {
        // ignore
      }
      return next;
    });
  };

  const handleSetDefaultTarget = async (device: MeshDeviceItem) => {
    setSendTargetDevice(device.nodeId);
    try {
      const next = await window.fognasDesktop.updateSettings({
        defaultTargetNodeId: device.nodeId,
        defaultTargetLabel: device.name,
      });
      setState(next);
      showToast("ok", `默认存入目标已设为：${device.name}`);
    } catch (err) {
      showToast("err", errorText(err));
    }
  };

  const handleDispatchFile = async (file: DriveFileItem, targetNodeId?: string, targetLabel?: string) => {
    if (!health?.configured) {
      setAddDeviceOpen(true);
      showToast("info", "请先绑定设备接入控制面");
      return;
    }
    const targetId = targetNodeId || health.nodeId;
    setDispatchingHash(file.contentHash);
    try {
      const res = await window.fognasDesktop.dispatchTransfer({
        contentHash: file.contentHash,
        targetNodeId: targetId,
      });
      setDispatchPickerBatch(null);
      const destName =
        targetLabel ||
        meshDevices.find((d) => d.nodeId === res.targetNodeId)?.name ||
        res.targetNodeId;
      showToast("ok", `已创建传输任务：${res.fileName} → ${destName} (${res.requestId})`);
      if (res.targetNodeId === health.nodeId) {
        setTab("transfers");
      }
    } catch (err) {
      showToast("err", `下发传输失败：${errorText(err)}`);
    } finally {
      setDispatchingHash("");
    }
  };

  const handleDispatchBatch = async (files: DriveFileItem[], targetNodeId: string, targetLabel: string) => {
    if (!health?.configured) {
      setAddDeviceOpen(true);
      showToast("info", "请先绑定设备接入控制面");
      return;
    }
    const available = files.filter((f) => f.available !== false && f.contentHash);
    if (available.length === 0) {
      showToast("err", "当前所选项目中没有可下发的可用文件");
      return;
    }
    const capped = available.slice(0, 20);
    setDispatchPickerBatch(null);
    let okCount = 0;
    let firstErr = "";
    for (const file of capped) {
      setDispatchingHash(file.contentHash);
      try {
        await window.fognasDesktop.dispatchTransfer({
          contentHash: file.contentHash,
          targetNodeId,
        });
        okCount += 1;
      } catch (err) {
        if (!firstErr) firstErr = errorText(err);
      }
    }
    setDispatchingHash("");
    if (okCount > 0) {
      const extra = available.length > 20 ? `（单批上限 20 个，共 ${available.length} 个）` : "";
      showToast("ok", `已批量创建 ${okCount} 个传输任务 → ${targetLabel}${extra}`);
      if (targetNodeId === health.nodeId) {
        setTab("transfers");
      }
    } else if (firstErr) {
      showToast("err", `批量下发失败：${firstErr}`);
    }
  };

  const handleSyncWorkspace = async () => {
    try {
      const next = await window.fognasDesktop.syncWorkspace();
      setState(next);
      showToast("info", `已同步云端数据：${next.devices.length} 台设备 · ${next.cloudFiles.length} 个文件`);
    } catch (err) {
      showToast("err", `同步失败：${errorText(err)}`);
    }
  };

  const handleUpdateDriveCatalog = async (patch: Partial<DriveCatalogState>) => {
    try {
      const next = await window.fognasDesktop.updateDriveCatalog(patch);
      setState(next);
    } catch (err) {
      showToast("err", `保存目录结构失败：${errorText(err)}`);
    }
  };

  const handleAutoOrganizeDrive = async () => {
    try {
      const res = await window.fognasDesktop.autoOrganizeDrive(true);
      setState(res.state);
      if (res.movedCount > 0) {
        showToast("ok", `已自动整理 ${res.movedCount} 个文件到 ${res.folderCount} 个文件夹`);
      } else {
        showToast("info", `所有文件均已规整在 ${res.folderCount} 个文件夹中`);
      }
    } catch (err) {
      showToast("err", `自动整理失败：${errorText(err)}`);
    }
  };

  const handleSetupVaultPasscode = async (passcode: string, currentPasscode?: string): Promise<boolean> => {
    try {
      const next = await window.fognasDesktop.setupVaultPasscode({ passcode, currentPasscode });
      setState(next);
      showToast("ok", currentPasscode ? "隐藏空间口令已更新" : "隐藏空间已开启并解锁");
      return true;
    } catch (err) {
      showToast("err", errorText(err));
      return false;
    }
  };

  const handleVerifyVaultPasscode = async (passcode: string): Promise<boolean> => {
    try {
      const res = await window.fognasDesktop.verifyVaultPasscode(passcode);
      if (res.ok) {
        showToast("ok", "隐藏空间已解锁");
        return true;
      }
      return false;
    } catch (err) {
      showToast("err", errorText(err));
      return false;
    }
  };

  const handleAddBackupRule = async (payload: AutoBackupRuleCreatePayload): Promise<boolean> => {
    try {
      const next = await window.fognasDesktop.addBackupRule(payload);
      setState(next);
      showToast(
        "ok",
        payload.enabled
          ? "已添加备份规则并开启定时自动监听"
          : "已添加备份规则（当前已暂停自动监听，仅手动模式）",
      );
      return true;
    } catch (err) {
      showToast("err", errorText(err));
      return false;
    }
  };

  const handleUpdateBackupRule = async (
    id: string,
    patch: Partial<
      Pick<
        AutoBackupRule,
        "label" | "targetNodeId" | "targetFolderId" | "intervalMinutes" | "enabled" | "ignoreHidden" | "maxFileSizeMb"
      >
    >,
  ): Promise<void> => {
    try {
      const next = await window.fognasDesktop.updateBackupRule(id, patch);
      setState(next);
      if (patch.enabled !== undefined) {
        showToast("info", patch.enabled ? "已开启该目录定时自动备份" : "已暂停该目录自动监听（切换为手动模式）");
      }
    } catch (err) {
      showToast("err", errorText(err));
    }
  };

  const handleDeleteBackupRule = async (id: string): Promise<void> => {
    try {
      const next = await window.fognasDesktop.deleteBackupRule(id);
      setState(next);
      showToast("info", "已移除自动备份规则（不影响本地与 NAS 文件）");
    } catch (err) {
      showToast("err", errorText(err));
    }
  };

  const handleScanBackupRule = async (id: string, dryRun: boolean): Promise<AutoBackupScanResult | null> => {
    try {
      const res = await window.fognasDesktop.scanBackupRule(id, dryRun);
      setState(res.state);
      if (dryRun) {
        showToast("info", `预检完成：发现 ${res.pendingCount} 个待备份文件（未触发上传）`);
      } else if (res.queuedCount > 0) {
        showToast("ok", `已手动触发备份 ${res.queuedCount} 个新增/变更文件`);
      } else {
        showToast("info", `目录已是最新状态（未变更 ${res.unchangedCount} 个文件）`);
      }
      return res;
    } catch (err) {
      showToast("err", errorText(err));
      return null;
    }
  };

  const handleProbeCloudAdd = async (urls: string[]): Promise<CloudAddProbeItem[] | null> => {
    try {
      const res = await window.fognasDesktop.probeCloudAdd(urls);
      return res.items;
    } catch (err) {
      showToast("err", `链接预检失败：${errorText(err)}`);
      return null;
    }
  };

  const handleStartCloudAdd = async (payload: CloudAddStartPayload): Promise<CloudAddStartResult | null> => {
    if (!health?.configured) {
      setAddDeviceOpen(true);
      showToast("info", "请先绑定设备接入控制面");
      return null;
    }
    try {
      const res = await window.fognasDesktop.startCloudAdd(payload);
      showToast("ok", `已提交 ${res.queued} 个云添加任务，拉取后自动存入「${res.targetLabel}」`);
      return res;
    } catch (err) {
      showToast("err", `提交云添加失败：${errorText(err)}`);
      return null;
    }
  };

  const startUploadPaths = async (
    filePaths: string[],
    targetNodeId?: string,
    targetName?: string,
    targetFolderId?: string | null,
    targetFolder?: string | null,
  ) => {
    if (!health?.configured) {
      setAddDeviceOpen(true);
      showToast("info", "请先绑定设备接入控制面");
      return;
    }
    const cleanPaths = filePaths.map((p) => p.trim()).filter(Boolean);
    if (cleanPaths.length === 0) return;
    const resolvedTargetId = targetNodeId || defaultTargetDevice.nodeId;
    try {
      const res = await window.fognasDesktop.uploadFiles({
        filePaths: cleanPaths,
        targetNodeId: resolvedTargetId,
        targetFolderId: targetFolderId ?? null,
        targetFolder: targetFolder && targetFolder.trim() ? targetFolder.trim() : null,
      });
      const destLabel = targetName || res.targetLabel || defaultTargetDevice.name;
      const folderSuffix = targetFolder && targetFolder.trim() ? ` / ${targetFolder.trim()}` : "";
      showToast(
        "ok",
        `已开始多路上传 ${res.queued} 个文件 → ${destLabel}${folderSuffix}${res.skipped > 0 ? `（跳过 ${res.skipped} 项）` : ""}`,
      );
      setTab("transfers");
    } catch (err) {
      showToast("err", `启动上传失败：${errorText(err)}`);
    }
  };

  // Keep latest context in a ref so the Tauri v2 native window drag-drop listener never holds stale closures
  const dropCtxRef = useRef({
    tab,
    currentNasPath,
    currentDriveFolder,
    sendTargetDevice,
    meshDevices,
    defaultTargetDevice,
    startUploadPaths,
  });
  dropCtxRef.current = {
    tab,
    currentNasPath,
    currentDriveFolder,
    sendTargetDevice,
    meshDevices,
    defaultTargetDevice,
    startUploadPaths,
  };

  useEffect(() => {
    const sub = window.fognasDesktop.onNativeFileDrop;
    if (typeof sub !== "function") return;
    const unsub = sub((evt: NativeFileDropEvent) => {
      if (evt.kind === "enter") {
        setNativeDragState({ count: evt.count ?? (Array.isArray(evt.paths) ? evt.paths.length : 0) });
        return;
      }
      if (evt.kind === "over") {
        setNativeDragState((prev) => prev ?? { count: 0 });
        return;
      }
      if (evt.kind === "leave") {
        setNativeDragState(null);
        return;
      }
      if (evt.kind === "drop") {
        setNativeDragState(null);
        const paths = Array.isArray(evt.paths) ? evt.paths.map((p) => String(p).trim()).filter(Boolean) : [];
        if (paths.length === 0) return;
        const ctx = dropCtxRef.current;
        if (ctx.tab === "nas") {
          void ctx.startUploadPaths(
            paths,
            ctx.defaultTargetDevice.nodeId,
            ctx.defaultTargetDevice.name,
            null,
            ctx.currentNasPath || null,
          );
          return;
        }
        if (ctx.tab === "drive") {
          const targetObj =
            ctx.meshDevices.find((d) => d.nodeId === ctx.sendTargetDevice) ?? ctx.defaultTargetDevice;
          void ctx.startUploadPaths(paths, targetObj.nodeId, targetObj.name, ctx.currentDriveFolder.id, null);
          return;
        }
        void ctx.startUploadPaths(paths, ctx.defaultTargetDevice.nodeId, ctx.defaultTargetDevice.name, null, null);
      }
    });
    return () => unsub();
  }, []);

  const handleQuickUploadToNas = async (
    targetNodeId?: string,
    targetName?: string,
    mode: "files" | "folder" = "files",
    targetFolderId?: string | null,
  ) => {
    if (!health?.configured) {
      setAddDeviceOpen(true);
      showToast("info", "请先绑定设备接入控制面");
      return;
    }
    if (window.fognasDesktop.isBrowserPreview) {
      showToast("info", "当前是浏览器预览模式；选择本地文件上传请在 FogNAS 桌面客户端窗口操作");
      return;
    }
    const destLabel = targetName || defaultTargetDevice.name;
    if (mode === "folder") {
      const pickedDir = await window.fognasDesktop.pickDirectory(`选择要存入 ${destLabel} 的文件夹`);
      if (!pickedDir) return;
      await startUploadPaths([pickedDir], targetNodeId, destLabel, targetFolderId);
      return;
    }
    const pickedFiles = await window.fognasDesktop.pickFiles(`选择要上传存入 ${destLabel} 的文件`);
    if (!pickedFiles || pickedFiles.length === 0) return;
    await startUploadPaths(pickedFiles, targetNodeId, destLabel, targetFolderId);
  };

  /** Pick files or a whole folder and upload them into the NAS folder currently open. */
  const handleUploadToNasPath = async (mode: "files" | "folder") => {
    const dest = currentNasPath ? `${defaultTargetDevice.name} / ${currentNasPath}` : defaultTargetDevice.name;
    let picked: string[] = [];
    if (mode === "folder") {
      const dir = await window.fognasDesktop.pickDirectory(`选择要上传到 ${dest} 的文件夹`);
      if (dir) picked = [dir];
    } else {
      picked = (await window.fognasDesktop.pickFiles(`选择要上传到 ${dest} 的文件`)) ?? [];
    }
    if (picked.length === 0) return;
    await startUploadPaths(picked, defaultTargetDevice.nodeId, defaultTargetDevice.name, null, currentNasPath || null);
  };

  const parseBundleText = (raw: string) => {
    setBundleJson(raw);
    try {
      const parsed = JSON.parse(raw) as Record<string, unknown>;
      if (typeof parsed.control_url === "string") setControlUrl(parsed.control_url);
      if (typeof parsed.controlUrl === "string") setControlUrl(parsed.controlUrl);
      if (typeof parsed.node_id === "string") setNodeId(parsed.node_id);
      if (typeof parsed.nodeId === "string") setNodeId(parsed.nodeId);
      if (typeof parsed.node_token === "string") setNodeToken(parsed.node_token);
      if (typeof parsed.nodeToken === "string") setNodeToken(parsed.nodeToken);
      if (typeof parsed.provider_ca_pem === "string") setProviderCaPem(parsed.provider_ca_pem);
      if (typeof parsed.providerCaPem === "string") setProviderCaPem(parsed.providerCaPem);
      showToast("info", "已自动解析凭证配置");
    } catch {
      // ignore while typing
    }
  };

  const handleImportBundleFile = async () => {
    const file = await window.fognasDesktop.pickTextFile("导入设备凭证 (JSON) 或证书 (PEM)");
    if (!file) return;
    if (file.content.includes("-----BEGIN CERTIFICATE-----")) {
      setProviderCaPem(file.content);
      showToast("info", `已载入安全证书: ${file.filePath}`);
    } else {
      parseBundleText(file.content);
    }
  };

  const handleBindBundle = async () => {
    setBusy(true);
    try {
      const res = await window.fognasDesktop.onboardBundle({
        controlUrl,
        nodeId,
        nodeToken,
        providerCaPem: providerCaPem.trim() || undefined,
      });
      setState(res.state);
      setNodeToken("");
      setAddDeviceOpen(false);
      showToast("ok", "设备已成功接入互联网络");
    } catch (err) {
      showToast("err", errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleAccountRegister = async () => {
    setBusy(true);
    try {
      const res = await window.fognasDesktop.onboardAccount({
        controlUrl: acctControlUrl,
        username: acctUser,
        password: acctPass,
        deviceName: acctDeviceName,
        region: acctRegion,
        providerCaPem: providerCaPem.trim() || undefined,
      });
      setState(res.state);
      setAcctPass("");
      setAddDeviceOpen(false);
      showToast("ok", `设备 ${acctDeviceName || "本机"} 已完成一键注册并接入互联`);
    } catch (err) {
      showToast("err", errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handlePickOutputDir = async () => {
    const picked = await window.fognasDesktop.pickDirectory("选择本机下载保存目录");
    if (!picked) return;
    const next = await window.fognasDesktop.updateSettings({ outputDir: picked });
    setState(next);
    showToast("ok", `本机下载目录已更新为 ${picked}`);
  };

  const handleThemeChange = async (nextTheme: DesktopThemeId) => {
    setTheme(nextTheme);
    try {
      const next = await window.fognasDesktop.updateSettings({ theme: nextTheme });
      setState(next);
    } catch {
      // ignore
    }
  };

  const statusPill = useMemo(() => {
    if (!health) return { tone: "idle", label: "服务启动中…" };
    if (!health.configured) return { tone: "warn", label: "待登录绑定" };
    if (health.activeCount > 0) return { tone: "working", label: `高速传输 · ${health.aggregateSpeedMbps.toFixed(1)} Mbps` };
    if (health.paused) return { tone: "idle", label: "传输已暂停" };
    return { tone: "ok", label: `${meshDevices.filter((d) => d.online).length} 台设备已互联` };
  }, [health, meshDevices]);

  return (
    <div class="app-shell">
      {/* Collapsible Left Sidebar: 216px Normal Expanded <-> 56px Slim Icon Rail */}
      <aside class={`sidebar ${sidebarCollapsed ? "is-collapsed" : "is-expanded"}`}>
        <div class="sidebar-head">
          <button
            type="button"
            class="sidebar-brand-btn"
            title="返回首页"
            onClick={() => setTab("home")}
          >
            <span class="brand-mark">FN</span>
            {!sidebarCollapsed && (
              <div class="brand-text">
                <span class="brand-name">FogNAS</span>
                <span class="brand-tag">私有加速云盘</span>
              </div>
            )}
          </button>
          {!sidebarCollapsed && (
            <button
              type="button"
              class="sidebar-toggle-btn"
              title="收起左侧栏"
              aria-label="收起左侧栏"
              onClick={toggleSidebar}
            >
              <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8">
                <rect x="3" y="4" width="18" height="16" rx="2" />
                <path d="M9 4v16M15 9l-3 3 3 3" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </button>
          )}
        </div>

        {sidebarCollapsed && (
          <button
            type="button"
            class="rail-btn"
            title="展开左侧栏"
            aria-label="展开左侧栏"
            onClick={toggleSidebar}
          >
            <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8">
              <rect x="3" y="4" width="18" height="16" rx="2" />
              <path d="M9 4v16M13 9l3 3-3 3" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        )}

        <nav class="sidebar-nav">
          {!sidebarCollapsed && <div class="sidebar-group-label">云盘与传输</div>}

          <button
            type="button"
            class={`nav-item ${tab === "home" ? "is-active" : ""}`}
            title="首页"
            onClick={() => setTab("home")}
          >
            <span class="nav-icon">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8">
                <path d="M3 10.5L12 3l9 7.5V20a1 1 0 01-1 1h-5.5v-6.5h-5V21H4a1 1 0 01-1-1v-9.5z" stroke-linejoin="round" />
              </svg>
            </span>
            {!sidebarCollapsed && <span class="nav-label">首页</span>}
          </button>

          <button
            type="button"
            class={`nav-item ${tab === "drive" ? "is-active" : ""}`}
            title="我的云盘"
            onClick={() => setTab("drive")}
          >
            <span class="nav-icon">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8">
                <path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2V7z" stroke-linejoin="round" />
              </svg>
            </span>
            {!sidebarCollapsed && <span class="nav-label">我的云盘</span>}
          </button>

          <button
            type="button"
            class={`nav-item ${tab === "nas" ? "is-active" : ""}`}
            title="NAS 存储"
            onClick={() => setTab("nas")}
          >
            <span class="nav-icon">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8">
                <rect x="3" y="4" width="18" height="7" rx="1.5" />
                <rect x="3" y="13" width="18" height="7" rx="1.5" />
                <path d="M7 7.5h.01M7 16.5h.01" stroke-linecap="round" stroke-width="2.4" />
              </svg>
            </span>
            {!sidebarCollapsed && <span class="nav-label">NAS 存储</span>}
          </button>

          <button
            type="button"
            class={`nav-item ${tab === "transfers" ? "is-active" : ""}`}
            title="传输队列"
            onClick={() => setTab("transfers")}
          >
            <span class="nav-icon">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8">
                <path d="M7 16V4m0 0L3 8m4-4l4 4M17 8v12m0 0l4-4m-4 4l-4-4" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </span>
            {!sidebarCollapsed && <span class="nav-label">传输队列</span>}
            {activeTransfers.length > 0 && (
              <span class={sidebarCollapsed ? "rail-badge" : "nav-pill-badge"}>
                {activeTransfers.length}
              </span>
            )}
          </button>

          {!sidebarCollapsed && <div class="sidebar-group-label" style={{ marginTop: "10px" }}>互联与概览</div>}

          <button
            type="button"
            class={`nav-item ${tab === "dashboard" ? "is-active" : ""}`}
            title="仪表盘"
            onClick={() => setTab("dashboard")}
          >
            <span class="nav-icon">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8">
                <rect x="3" y="3" width="7" height="9" rx="1.5" />
                <rect x="14" y="3" width="7" height="5" rx="1.5" />
                <rect x="14" y="12" width="7" height="9" rx="1.5" />
                <rect x="3" y="16" width="7" height="5" rx="1.5" />
              </svg>
            </span>
            {!sidebarCollapsed && <span class="nav-label">仪表盘</span>}
          </button>

          <button
            type="button"
            class={`nav-item ${tab === "devices" ? "is-active" : ""}`}
            title="互联设备"
            onClick={() => setTab("devices")}
          >
            <span class="nav-icon">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8">
                <rect x="2" y="4" width="13" height="10" rx="2" />
                <path d="M8 14v4m-3 0h6" stroke-linecap="round" />
                <rect x="15" y="9" width="7" height="11" rx="1.5" />
              </svg>
            </span>
            {!sidebarCollapsed && <span class="nav-label">互联设备</span>}
            {!sidebarCollapsed && <span class="nav-meta-count">{meshDevices.length}</span>}
          </button>

          <button
            type="button"
            class={`nav-item ${tab === "settings" ? "is-active" : ""}`}
            title="偏好设置"
            onClick={() => setTab("settings")}
          >
            <span class="nav-icon">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8">
                <path d="M12 15a3 3 0 100-6 3 3 0 000 6z" />
                <path d="M19.4 15a1.65 1.65 0 00.33 1.82l.06.06a2 2 0 01-2.83 2.83l-.06-.06a1.65 1.65 0 00-1.82-.33 1.65 1.65 0 00-1 1.51V21a2 2 0 01-4 0v-.09a1.65 1.65 0 00-1-1.51 1.65 1.65 0 00-1.82.33l-.06.06a2 2 0 01-2.83-2.83l.06-.06a1.65 1.65 0 00.33-1.82 1.65 1.65 0 00-1.51-1H3a2 2 0 010-4h.09a1.65 1.65 0 001.51-1 1.65 1.65 0 00-.33-1.82l-.06-.06a2 2 0 012.83-2.83l.06.06a1.65 1.65 0 001.82.33H9a1.65 1.65 0 001-1.51V3a2 2 0 014 0v.09a1.65 1.65 0 001 1.51 1.65 1.65 0 001.82-.33l.06-.06a2 2 0 012.83 2.83l-.06.06a1.65 1.65 0 00-.33 1.82V9c.26.6.85 1 1.51 1H21a2 2 0 010 4h-.09a1.65 1.65 0 00-1.51 1z" />
              </svg>
            </span>
            {!sidebarCollapsed && <span class="nav-label">设置</span>}
          </button>
        </nav>

        <div class="sidebar-foot">
          {!sidebarCollapsed ? (
            <div class="sidebar-node-card">
              <div class="node-card-top">
                <span class="status-dot dot-ok" />
                <span class="node-card-id">默认存入 · {defaultTargetDevice.name}</span>
              </div>
              <div class="nas-mini-bar">
                <div
                  class="nas-mini-fill"
                  style={{
                    width: `${storageUsedPct(defaultTargetDevice.storageFreeGb, defaultTargetDevice.storageTotalGb)}%`,
                  }}
                />
              </div>
              <div class="node-card-meta">
                {defaultTargetDevice.storageTotalGb
                  ? `可用 ${formatStorageGb(defaultTargetDevice.storageFreeGb)} / ${formatStorageGb(defaultTargetDevice.storageTotalGb)}`
                  : defaultTargetDevice.lastSeenAt}{" "}
                · 多通道自动加速
              </div>
            </div>
          ) : (
            <div class="rail-status-dot" title={`默认存入：${defaultTargetDevice.name}`}>
              <span class={`status-dot dot-${statusPill.tone}`} />
            </div>
          )}
        </div>
      </aside>

      {/* Main Chrome: 44px Top Bar + Full-Width Main Canvas */}
      <div class="app-body">
        <header class={`top-bar ${isMac ? "is-mac" : ""}`}>
          <div class="top-left">
            <span class="top-title">
              {tab === "home"
                ? "首页"
                : tab === "drive"
                  ? "我的云盘"
                  : tab === "nas"
                    ? "NAS 存储"
                  : tab === "transfers"
                    ? "传输队列"
                    : tab === "dashboard"
                      ? "流量与运行仪表盘"
                      : tab === "devices"
                        ? "互联设备"
                        : "偏好设置"}
            </span>
            <span class={`status-pill tone-${statusPill.tone}`}>
              <span class="status-dot" />
              {statusPill.label}
            </span>
          </div>

          <div class="top-actions">
            <button
              type="button"
              class="top-theme-btn"
              title={theme === "paper" ? "切换深色哑光外观" : "切换清爽浅色外观"}
              aria-label="切换明暗主题"
              onClick={() => void handleThemeChange(theme === "paper" ? "vibe-matte" : "paper")}
            >
              {theme === "paper" ? (
                <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9">
                  <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              ) : (
                <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9">
                  <circle cx="12" cy="12" r="4" />
                  <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41" stroke-linecap="round" />
                </svg>
              )}
              <span>{theme === "paper" ? "深色" : "浅色"}</span>
            </button>

            {tab !== "drive" && tab !== "home" && tab !== "transfers" && (
              <button
                type="button"
                class="btn-primary-sm"
                onClick={() => void handleQuickUploadToNas()}
              >
                + 上传存入 NAS
              </button>
            )}

            {!isMac && (
              <div class="win-controls">
                <button type="button" class="win-btn" onClick={() => void window.fognasDesktop.windowControl("minimize")}>─</button>
                <button type="button" class="win-btn" onClick={() => void window.fognasDesktop.windowControl("maximize")}>□</button>
                <button type="button" class="win-btn is-close" title="隐藏到托盘（后台继续传输）" onClick={() => void window.fognasDesktop.windowControl("close")}>✕</button>
              </div>
            )}
          </div>
        </header>

        {toast && (
          <div class={`toast-float tone-${toast.tone}`} role="status" aria-live="polite">
            <span class="toast-float-dot" aria-hidden="true" />
            <span class="toast-float-text">{toast.text}</span>
            <button
              type="button"
              class="toast-float-close"
              aria-label="关闭提示"
              onClick={() => {
                if (toastTimerRef.current !== null) {
                  window.clearTimeout(toastTimerRef.current);
                  toastTimerRef.current = null;
                }
                setToast(null);
              }}
            >
              ✕
            </button>
          </div>
        )}

        <main class={`main-canvas ${tab === "drive" ? "is-drive-canvas" : ""}`}>
          {/* ================= VIEW 0: HOME WORKSPACE (入户首页) ================= */}
          {tab === "home" && (
            <HomeView
              health={health}
              defaultTargetDevice={defaultTargetDevice}
              meshDevices={meshDevices}
              activeTransfers={activeTransfers}
              homeRecentFiles={homeRecentFiles}
              driveCatalog={state?.driveCatalog}
              backupRules={state?.backupRules ?? []}
              traffic={traffic}
              totalCarriedBytes={totalCarriedBytes}
              dispatchingHash={dispatchingHash}
              isMac={isMac}
              onQuickUpload={(targetNodeId, targetName) => void handleQuickUploadToNas(targetNodeId, targetName)}
              onDispatchFile={(file, targetNodeId, targetLabel) => void handleDispatchFile(file, targetNodeId, targetLabel)}
              onNavigateTab={setTab}
              onOpenAddDevice={() => setAddDeviceOpen(true)}
            />
          )}

          {/* ================= VIEW 1: CLOUD DRIVE (网盘主界面) ================= */}
          {tab === "drive" && (
            <DriveView
              driveFiles={driveFiles}
              driveCatalog={state?.driveCatalog}
              backupRules={state?.backupRules ?? []}
              meshDevices={meshDevices}
              defaultTargetDevice={defaultTargetDevice}
              activeTransfers={activeTransfers}
              history={history}
              health={health}
              isMac={isMac}
              sendTargetDevice={sendTargetDevice}
              dispatchingHash={dispatchingHash}
              onChangeSendTarget={setSendTargetDevice}
              onQuickUpload={(targetNodeId, targetName, mode, targetFolderId) =>
                void handleQuickUploadToNas(targetNodeId, targetName, mode, targetFolderId)
              }
              onDropFiles={(paths, targetNodeId, targetName, targetFolderId) =>
                void startUploadPaths(paths, targetNodeId, targetName, targetFolderId)
              }
              onFolderChange={(folderId, folderName) =>
                setCurrentDriveFolder((prev) =>
                  prev.id === folderId && prev.name === folderName ? prev : { id: folderId, name: folderName },
                )
              }
              onDispatchFile={(file, targetNodeId, targetLabel) => void handleDispatchFile(file, targetNodeId, targetLabel)}
              onDispatchBatch={(files, targetNodeId, targetLabel) => void handleDispatchBatch(files, targetNodeId, targetLabel)}
              onOpenDispatchPicker={(file) => setDispatchPickerBatch({ label: file.fileName, files: [file] })}
              onOpenBatchDispatchPicker={(label, files) => setDispatchPickerBatch({ label, files })}
              onSyncWorkspace={handleSyncWorkspace}
              onUpdateDriveCatalog={handleUpdateDriveCatalog}
              onAutoOrganizeDrive={handleAutoOrganizeDrive}
              onSetupVaultPasscode={handleSetupVaultPasscode}
              onVerifyVaultPasscode={handleVerifyVaultPasscode}
              onAddBackupRule={handleAddBackupRule}
              onUpdateBackupRule={handleUpdateBackupRule}
              onDeleteBackupRule={handleDeleteBackupRule}
              onScanBackupRule={handleScanBackupRule}
              onProbeCloudAdd={handleProbeCloudAdd}
              onStartCloudAdd={handleStartCloudAdd}
              onCancelTransfer={(planId) => void window.fognasDesktop.cancelTransfer(planId)}
              onNavigateTab={setTab}
              onToast={showToast}
            />
          )}

          {/* ================= VIEW 2: TRANSFERS (Google One 风格传输与活动中心) ================= */}
          {tab === "transfers" && (
            <TransfersView
              health={health}
              outputDir={config?.outputDir}
              defaultTargetDevice={defaultTargetDevice}
              visibleDriveFiles={homeRecentFiles}
              activeTransfers={activeTransfers}
              history={history}
              isMac={isMac}
              onPollNow={() =>
                void window.fognasDesktop
                  .pollNow()
                  .then((r) => showToast("info", `已同步队列：活跃 ${r.active} 个任务`))
              }
              onTogglePause={() => void window.fognasDesktop.setPaused(!health?.paused)}
              onCancelTransfer={(planId) => void window.fognasDesktop.cancelTransfer(planId)}
              onQuickUpload={() => void handleQuickUploadToNas()}
              onNavigateDrive={() => setTab("drive")}
              onToast={showToast}
            />
          )}

          {/* ================= VIEW 3: DASHBOARD (流量与分类占用仪表盘) ================= */}
          {tab === "dashboard" && (
            <DashboardView
              health={health}
              traffic={traffic}
              totalCarriedBytes={totalCarriedBytes}
              trafficBars={trafficBars}
              meshDevices={meshDevices}
              defaultTargetDevice={defaultTargetDevice}
              visibleDriveFiles={homeRecentFiles}
              onSyncWorkspace={handleSyncWorkspace}
              onQuickUpload={(targetNodeId, targetName) => void handleQuickUploadToNas(targetNodeId, targetName)}
              onNavigateTab={setTab}
            />
          )}

          {tab === "nas" && (
            <NasView onPathChange={setCurrentNasPath} onUpload={(mode) => void handleUploadToNasPath(mode)} />
          )}

          {/* ================= VIEW 4: INTERCONNECTED DEVICES (已注册设备互联) ================= */}
          {tab === "devices" && (
            <DevicesView
              health={health}
              meshDevices={meshDevices}
              defaultTargetDevice={defaultTargetDevice}
              visibleDriveFiles={homeRecentFiles}
              onSyncWorkspace={handleSyncWorkspace}
              onOpenAddDevice={() => setAddDeviceOpen(true)}
              onQuickUpload={(targetNodeId, targetName) => void handleQuickUploadToNas(targetNodeId, targetName)}
              onSetDefaultTarget={(dev) => void handleSetDefaultTarget(dev)}
              onNavigateDrive={() => setTab("drive")}
              onToast={showToast}
            />
          )}

          {/* ================= VIEW 5: SETTINGS (偏好与守护诊断) ================= */}
          {tab === "settings" && (
            <SettingsView
              health={health}
              config={config}
              meshDevices={meshDevices}
              defaultTargetDevice={defaultTargetDevice}
              theme={theme}
              logs={logs}
              isMac={isMac}
              onSetDefaultTarget={(dev) => void handleSetDefaultTarget(dev)}
              onPickOutputDir={() => void handlePickOutputDir()}
              onThemeChange={(nextTheme) => void handleThemeChange(nextTheme)}
              onUpdateSettings={async (patch: Partial<ReceiverConfig>) => {
                const next = await window.fognasDesktop.updateSettings(patch);
                setState(next);
              }}
              onOpenAddDevice={() => setAddDeviceOpen(true)}
              onRestartDaemon={() =>
                void window.fognasDesktop.restartDaemon().then(() => showToast("info", "后台服务已重启"))
              }
              onShutdownAndQuit={() => void window.fognasDesktop.shutdownAndQuit()}
              onToast={showToast}
            />
          )}
        </main>
      </div>

      {/* ================= DISPATCH TO REGISTERED DEVICE MODAL ================= */}
      {dispatchPickerBatch && (
        <div class="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) setDispatchPickerBatch(null); }}>
          <div class="home-modal" style={{ maxWidth: "500px" }} role="dialog" aria-modal="true" aria-label="选择接收设备">
            <div class="home-modal-head">
              <div>
                <h2 class="home-title" style={{ fontSize: "16px" }}>发送文件到已注册设备</h2>
                <div class="home-sub">
                  {dispatchPickerBatch.files.length === 1
                    ? `${dispatchPickerBatch.label} · ${formatBytes(dispatchPickerBatch.files[0].sizeBytes)}`
                    : `${dispatchPickerBatch.label}（共 ${dispatchPickerBatch.files.length} 个文件 · ${formatBytes(dispatchPickerBatch.files.reduce((acc, f) => acc + f.sizeBytes, 0))}）`}
                </div>
              </div>
              <button type="button" class="modal-close-btn" onClick={() => setDispatchPickerBatch(null)}>✕</button>
            </div>

            <div class="dash-device-list" style={{ marginTop: 0 }}>
              {meshDevices.length === 0 ? (
                <div class="empty-box">暂无可用互联设备，请先同步或绑定设备</div>
              ) : (
                meshDevices.map((dev) => (
                  <div key={dev.nodeId} class="dash-device-row">
                    <div class="dash-dev-left">
                      <span class={`status-dot ${dev.online ? "dot-ok" : "dot-idle"}`} />
                      <div>
                        <div class="cell-primary">
                          {dev.name}
                          {dev.isDefaultTarget && <span class="default-chip">默认存入</span>}
                          {dev.isCurrentDevice && <span class="current-chip" style={{ marginLeft: "6px" }}>本机</span>}
                        </div>
                        <div class="cell-sub">{deviceKindLabel(dev.kind)} · {dev.lastSeenAt}</div>
                      </div>
                    </div>
                    <button
                      type="button"
                      class="btn-primary-sm"
                      disabled={Boolean(dispatchingHash)}
                      onClick={() => {
                        if (dispatchPickerBatch.files.length === 1) {
                          void handleDispatchFile(dispatchPickerBatch.files[0], dev.nodeId, dev.name);
                        } else {
                          void handleDispatchBatch(dispatchPickerBatch.files, dev.nodeId, dev.name);
                        }
                      }}
                    >
                      {dispatchingHash ? "下发中…" : dispatchPickerBatch.files.length === 1 ? "发送" : `批量发送 (${dispatchPickerBatch.files.length})`}
                    </button>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}

      {/* ================= ADD / BIND DEVICE MODAL (DUAL MODE) ================= */}
      {addDeviceOpen && (
        <div class="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) setAddDeviceOpen(false); }}>
          <div class="home-modal" style={{ maxWidth: "620px" }} role="dialog" aria-modal="true" aria-label="绑定新设备">
            <div class="home-modal-head">
              <div>
                <h2 class="home-title" style={{ fontSize: "16px" }}>绑定当前设备加入互联</h2>
                <div class="home-sub">支持账号一键注册本机，或导入已有设备凭证</div>
              </div>
              <button type="button" class="modal-close-btn" onClick={() => setAddDeviceOpen(false)}>✕</button>
            </div>

            <div class="segmented-tabs">
              <button
                type="button"
                class={`seg-btn ${onboardTab === "account" ? "is-active" : ""}`}
                onClick={() => setOnboardTab("account")}
              >
                账号登录一键注册本机
              </button>
              <button
                type="button"
                class={`seg-btn ${onboardTab === "bundle" ? "is-active" : ""}`}
                onClick={() => setOnboardTab("bundle")}
              >
                导入凭证包 / 手动绑定
              </button>
            </div>

            {onboardTab === "account" ? (
              <div class="form-card">
                <div class="form-grid-2">
                  <label class="field">
                    <span>服务地址</span>
                    <input class="ui-input" value={acctControlUrl} onInput={(e) => setAcctControlUrl((e.target as HTMLInputElement).value)} />
                  </label>
                  <label class="field">
                    <span>设备名称</span>
                    <input class="ui-input" value={acctDeviceName} onInput={(e) => setAcctDeviceName((e.target as HTMLInputElement).value)} />
                  </label>
                </div>
                <div class="form-grid-2">
                  <label class="field">
                    <span>账号</span>
                    <input class="ui-input" value={acctUser} onInput={(e) => setAcctUser((e.target as HTMLInputElement).value)} />
                  </label>
                  <label class="field">
                    <span>密码</span>
                    <input class="ui-input" type="password" value={acctPass} onInput={(e) => setAcctPass((e.target as HTMLInputElement).value)} />
                  </label>
                </div>
                <div class="form-actions">
                  <button type="button" class="btn-ghost" onClick={() => setAddDeviceOpen(false)}>取消</button>
                  <button type="button" class="btn-primary" disabled={busy} onClick={() => void handleAccountRegister()}>
                    {busy ? "接入中…" : "一键注册并加入互联"}
                  </button>
                </div>
              </div>
            ) : (
              <div class="form-card">
                <div class="form-row-head">
                  <span>粘贴 JSON 凭证或选择文件</span>
                  <button type="button" class="btn-ghost" onClick={() => void handleImportBundleFile()}>导入文件</button>
                </div>
                <textarea
                  class="ui-textarea"
                  rows={2}
                  placeholder='{"controlUrl":"https://v.fogidc.com","nodeId":"...","nodeToken":"..."}'
                  value={bundleJson}
                  onInput={(e) => parseBundleText((e.target as HTMLTextAreaElement).value)}
                />
                <div class="form-grid-2">
                  <label class="field">
                    <span>服务地址</span>
                    <input class="ui-input" value={controlUrl} onInput={(e) => setControlUrl((e.target as HTMLInputElement).value)} />
                  </label>
                  <label class="field">
                    <span>设备 ID</span>
                    <input class="ui-input" value={nodeId} onInput={(e) => setNodeId((e.target as HTMLInputElement).value)} />
                  </label>
                </div>
                <label class="field">
                  <span>访问令牌</span>
                  <input class="ui-input" type="password" value={nodeToken} onInput={(e) => setNodeToken((e.target as HTMLInputElement).value)} />
                </label>
                <div class="form-actions">
                  <button type="button" class="btn-ghost" onClick={() => setAddDeviceOpen(false)}>取消</button>
                  <button type="button" class="btn-primary" disabled={busy} onClick={() => void handleBindBundle()}>
                    {busy ? "验证中…" : "验证并绑定"}
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
      {/* ================= GLOBAL NATIVE OS DRAG-AND-DROP OVERLAY (TAURI v2) ================= */}
      {nativeDragState && (
        <div class="dv-drop-overlay" style={{ zIndex: 9999 }}>
          <div class="dv-drop-card">
            <div class="dv-drop-icon">↑</div>
            <div class="dv-drop-title">
              松开鼠标，立即高速上传
              {nativeDragState.count > 0 ? ` ${nativeDragState.count} 项` : ""}
              至{" "}
              {tab === "drive"
                ? (meshDevices.find((d) => d.nodeId === sendTargetDevice) ?? defaultTargetDevice).name
                : defaultTargetDevice.name}
              {tab === "nas" && currentNasPath
                ? ` / ${currentNasPath}`
                : tab === "drive" && currentDriveFolder.name
                  ? ` / ${currentDriveFolder.name}`
                  : ""}
            </div>
            <div class="dv-drop-sub">支持直接拖入单个/多个文件或整个文件夹 · 多通道并发 + SHA-256 完整校验并保留原文件名</div>
          </div>
        </div>
      )}
    </div>
  );
}
