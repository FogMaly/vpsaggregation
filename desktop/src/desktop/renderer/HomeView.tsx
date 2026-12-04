import { useMemo } from "preact/hooks";
import type {
  ActiveTransferSnapshot,
  AutoBackupRule,
  DaemonHealthSnapshot,
  DesktopTrafficSummary,
  DriveCatalogState,
  DriveFileItem,
  MeshDeviceItem,
} from "../../shared/types.js";
import { inferDriveVisualKind } from "./DriveIcons.js";
import { formatBytes, formatEta } from "./LedStrip.js";

type NavTab = "home" | "drive" | "transfers" | "dashboard" | "devices" | "settings";

interface HomeViewProps {
  health: DaemonHealthSnapshot | undefined;
  defaultTargetDevice: MeshDeviceItem;
  meshDevices: MeshDeviceItem[];
  activeTransfers: ActiveTransferSnapshot[];
  homeRecentFiles: DriveFileItem[];
  driveCatalog: DriveCatalogState | undefined;
  backupRules: AutoBackupRule[];
  traffic: DesktopTrafficSummary | null;
  totalCarriedBytes: number;
  dispatchingHash: string;
  isMac: boolean;
  onQuickUpload: (targetNodeId?: string, targetName?: string) => void;
  onDispatchFile: (file: DriveFileItem, targetNodeId?: string, targetLabel?: string) => void;
  onNavigateTab: (tab: NavTab) => void;
  onOpenAddDevice: () => void;
}

function formatStorageGb(gb: number | undefined): string {
  if (gb === undefined || !Number.isFinite(gb)) return "--";
  if (gb >= 1024) return `${(gb / 1024).toFixed(2)} TB`;
  return `${Math.round(gb)} GB`;
}

function storageUsedPct(freeGb: number | undefined, totalGb: number | undefined): number {
  if (!totalGb || freeGb === undefined || totalGb <= 0) return 0;
  return Math.max(0, Math.min(100, Math.round(((totalGb - freeGb) / totalGb) * 100)));
}

function timeGreeting(): string {
  const h = new Date().getHours();
  if (h < 6) return "夜深了";
  if (h < 12) return "早上好";
  if (h < 14) return "中午好";
  if (h < 18) return "下午好";
  return "晚上好";
}

function deviceKindLabel(kind: MeshDeviceItem["kind"]): string {
  if (kind === "nas") return "私有 NAS";
  if (kind === "macos") return "macOS";
  if (kind === "windows") return "Windows";
  return "Linux";
}

/** Refined monoline file glyph (calm, editorial, zero cartoonish saturation) */
function MinimalFileGlyph({ fileName }: { fileName: string }) {
  const kind = inferDriveVisualKind(fileName);
  const ext = fileName.includes(".") ? fileName.split(".").pop()!.slice(0, 4).toUpperCase() : "";

  return (
    <span class={`hm-file-glyph is-${kind}`} aria-hidden="true">
      {kind === "video" ? (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7">
          <rect x="3" y="5" width="18" height="14" rx="2.5" />
          <path d="M10.2 9.4l4.6 2.6-4.6 2.6V9.4z" fill="currentColor" stroke="none" />
        </svg>
      ) : kind === "image" ? (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7">
          <rect x="3.5" y="4.5" width="17" height="15" rx="2.5" />
          <circle cx="9" cy="9.5" r="1.3" fill="currentColor" stroke="none" />
          <path d="M4.5 16.5l4.5-4.2 3.2 2.8 2.8-2.4 4.5 3.8" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      ) : kind === "archive" ? (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7">
          <rect x="4" y="4" width="16" height="16" rx="2.5" />
          <path d="M12 4v16M10 8h2m0 3h2m-4 3h2" stroke-linecap="round" />
        </svg>
      ) : kind === "audio" ? (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7">
          <path d="M9 17.5V7l10-2v10.5" stroke-linecap="round" stroke-linejoin="round" />
          <circle cx="6.5" cy="17.5" r="2.2" />
          <circle cx="16.5" cy="15.5" r="2.2" />
        </svg>
      ) : (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7">
          <path d="M6.5 3.5h7.5L18.5 8v12.5a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1v-16a1 1 0 0 1 1-1z" stroke-linejoin="round" />
          <path d="M14 3.5V8h4.5M8.5 12.5h7M8.5 16h5" stroke-linecap="round" />
        </svg>
      )}
      {ext && <span class="hm-file-ext">{ext}</span>}
    </span>
  );
}

/** Refined monoline hardware icon */
function MinimalDeviceGlyph({ kind }: { kind: MeshDeviceItem["kind"] }) {
  return (
    <span class="hm-dev-glyph" aria-hidden="true">
      {kind === "nas" ? (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.65">
          <rect x="3.5" y="4" width="17" height="6.5" rx="1.6" />
          <rect x="3.5" y="13.5" width="17" height="6.5" rx="1.6" />
          <circle cx="7.2" cy="7.25" r="0.95" fill="currentColor" stroke="none" />
          <circle cx="7.2" cy="16.75" r="0.95" fill="currentColor" stroke="none" />
          <path d="M11.5 7.25h5.5M11.5 16.75h5.5" stroke-linecap="round" />
        </svg>
      ) : kind === "macos" ? (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.65">
          <rect x="4" y="5" width="16" height="11" rx="1.8" />
          <path d="M2.5 19h19" stroke-linecap="round" />
        </svg>
      ) : (
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.65">
          <rect x="3.5" y="4.5" width="17" height="11.5" rx="1.8" />
          <path d="M9 19.5h6M12 16v3.5" stroke-linecap="round" />
        </svg>
      )}
    </span>
  );
}

export function HomeView({
  health,
  defaultTargetDevice,
  meshDevices,
  activeTransfers,
  homeRecentFiles,
  driveCatalog,
  backupRules,
  traffic,
  totalCarriedBytes,
  dispatchingHash,
  isMac,
  onQuickUpload,
  onDispatchFile,
  onNavigateTab,
  onOpenAddDevice,
}: HomeViewProps) {
  const onlineCount = meshDevices.filter((d) => d.online).length;
  const folders = driveCatalog?.folders ?? [];
  const fileFolders = driveCatalog?.fileFolders ?? {};
  const fileAliases = driveCatalog?.fileAliases ?? {};
  const fileTags = driveCatalog?.fileTags ?? {};
  const enabledBackups = backupRules.filter((r) => r.enabled).length;

  const totalGb = defaultTargetDevice.storageTotalGb ?? 0;
  const freeGb = defaultTargetDevice.storageFreeGb ?? 0;
  const usedGb = totalGb > 0 ? Math.max(0, totalGb - freeGb) : 0;
  const nasUsedPct = storageUsedPct(defaultTargetDevice.storageFreeGb, defaultTargetDevice.storageTotalGb);
  const totalCloudBytes = useMemo(
    () => homeRecentFiles.reduce((acc, f) => acc + (f.sizeBytes || 0), 0),
    [homeRecentFiles],
  );

  // Per-folder summary for quick directory shelf
  const topFolders = useMemo(() => {
    const counts = new Map<string, { count: number; bytes: number }>();
    for (const f of homeRecentFiles) {
      const fk = f.contentHash || f.fileName;
      const fid = fileFolders[fk];
      if (!fid) continue;
      const cur = counts.get(fid) || { count: 0, bytes: 0 };
      cur.count += 1;
      cur.bytes += f.sizeBytes || 0;
      counts.set(fid, cur);
    }
    return folders
      .filter((fld) => fld.parentId === null)
      .slice(0, 4)
      .map((fld) => ({
        ...fld,
        count: counts.get(fld.id)?.count ?? 0,
        bytes: counts.get(fld.id)?.bytes ?? 0,
      }));
  }, [folders, fileFolders, homeRecentFiles]);

  // Subtle segmented NAS bar (cloud drive share + existing NAS data)
  const cloudSharePct =
    totalGb > 0 ? Math.min(nasUsedPct, Math.max(totalCloudBytes > 0 ? 3 : 0, (totalCloudBytes / 1024 ** 3 / totalGb) * 100)) : 0;
  const nasRestPct = Math.max(0, nasUsedPct - cloudSharePct);

  return (
    <section class="hm-stage">
      {/* ==================== 1. OPEN EDITORIAL HEADER (NO BOX CHROME) ==================== */}
      <header class="hm-header">
        <div class="hm-header-left">
          <h1 class="hm-greeting">{timeGreeting()}，工作台已就绪</h1>
          <div class="hm-subtitle">
            <span class="hm-live-pill">
              <span class={`status-dot ${onlineCount > 0 ? "dot-ok" : "dot-idle"}`} />
              {onlineCount} / {meshDevices.length} 台设备在线
            </span>
            <span class="hm-dot-sep">·</span>
            <span>默认存储库：{defaultTargetDevice.name}</span>
            <span class="hm-dot-sep">·</span>
            <span>{enabledBackups > 0 ? `自动备份监听中 (${enabledBackups})` : "手动备份模式"}</span>
          </div>
        </div>

        <div class="hm-header-actions">
          <button type="button" class="hm-btn-primary" onClick={() => onQuickUpload()}>
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.1">
              <path d="M12 16V4m0 0L7.5 8.5M12 4l4.5 4.5M4 20h16" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            上传文件
          </button>
          <button type="button" class="hm-btn-secondary" onClick={() => onNavigateTab("drive")}>
            打开云盘
          </button>
        </div>
      </header>

      {/* ==================== 2. ACTIVE TRANSFERS STRIP (ONLY WHEN RUNNING) ==================== */}
      {activeTransfers.length > 0 && (
        <div class="hm-live-strip" onClick={() => onNavigateTab("transfers")}>
          <div class="hm-live-strip-top">
            <div class="hm-live-strip-left">
              <span class="hm-pulse-dot" />
              <strong>
                正在高速传输 {activeTransfers.length} 个文件 ·{" "}
                {health ? `${health.aggregateSpeedMbps.toFixed(1)} Mbps` : "--"}
              </strong>
              <span class="hm-muted">
                {activeTransfers[0].fileName} · 剩余 {formatEta(activeTransfers[0].etaSeconds)}
              </span>
            </div>
            <span class="hm-link">查看队列 →</span>
          </div>
          <div class="hm-thin-track">
            <div class="hm-thin-fill" style={{ width: `${Math.max(3, activeTransfers[0].progressPct)}%` }} />
          </div>
        </div>
      )}

      {/* ==================== 3. TOP ASYMMETRIC BENTO: STORAGE OVERVIEW + MINIMAL QUICK DOCK ==================== */}
      <div class="hm-bento-top">
        {/* Left: Calm Storage & Throughput Overview */}
        <div class="hm-card hm-storage-card">
          <div class="hm-card-head">
            <span class="hm-card-eyebrow">存储与传输概览</span>
            <button type="button" class="hm-link" onClick={() => onNavigateTab("dashboard")}>
              完整统计 →
            </button>
          </div>

          <div class="hm-storage-hero">
            <div class="hm-storage-big">
              <strong>{formatStorageGb(defaultTargetDevice.storageFreeGb)}</strong>
              <span>可用空间</span>
            </div>
            <div class="hm-storage-ratio">
              <span>已用 {formatStorageGb(usedGb)} / 共 {formatStorageGb(totalGb)}</span>
              <strong>{nasUsedPct}%</strong>
            </div>
          </div>

          <div class="hm-bar-track" role="img" aria-label="默认存储库空间占用">
            {cloudSharePct > 0 && (
              <div
                class="hm-bar-seg is-cloud"
                style={{ width: `${cloudSharePct}%` }}
                title={`云盘文件：${formatBytes(totalCloudBytes)}`}
              />
            )}
            {nasRestPct > 0 && (
              <div
                class="hm-bar-seg is-nas"
                style={{ width: `${nasRestPct}%` }}
                title={`NAS 其他空间：${formatStorageGb(usedGb)}`}
              />
            )}
          </div>

          <div class="hm-metrics-row">
            <div class="hm-metric-cell" onClick={() => onNavigateTab("drive")}>
              <span class="hm-metric-k">云端文件</span>
              <strong class="hm-metric-v">{homeRecentFiles.length} 项</strong>
              <span class="hm-metric-s">{formatBytes(totalCloudBytes)}</span>
            </div>
            <div class="hm-metric-cell" onClick={() => onNavigateTab("dashboard")}>
              <span class="hm-metric-k">近 7 日吞吐</span>
              <strong class="hm-metric-v">
                {traffic ? `${traffic.totalGb.toFixed(2)} GiB` : formatBytes(totalCarriedBytes)}
              </strong>
              <span class="hm-metric-s">
                {traffic ? `均速 ${traffic.avgMbps.toFixed(1)} Mbps` : "实时统计"}
              </span>
            </div>
            <div class="hm-metric-cell" onClick={() => onNavigateTab("transfers")}>
              <span class="hm-metric-k">实时速率</span>
              <strong class="hm-metric-v">
                {health ? `${health.aggregateSpeedMbps.toFixed(1)} Mbps` : "0.0 Mbps"}
              </strong>
              <span class="hm-metric-s">
                {activeTransfers.length > 0 ? `${activeTransfers.length} 个任务中` : "当前空闲"}
              </span>
            </div>
          </div>
        </div>

        {/* Right: Minimalist Monoline 2x2 Quick Dock (NO loud neon sticker squares) */}
        <div class="hm-quick-dock">
          <button type="button" class="hm-dock-tile" onClick={() => onQuickUpload()}>
            <span class="hm-dock-icon">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.75">
                <path d="M12 15V4m0 0L7.5 8.5M12 4l4.5 4.5" stroke-linecap="round" stroke-linejoin="round" />
                <path d="M4 17v1.5A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5V17" stroke-linecap="round" />
              </svg>
            </span>
            <div class="hm-dock-text">
              <strong>上传文件</strong>
              <span>直存 {defaultTargetDevice.name}</span>
            </div>
          </button>

          <button type="button" class="hm-dock-tile" onClick={() => onNavigateTab("drive")}>
            <span class="hm-dock-icon">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.75">
                <path d="M3.5 7.5a2 2 0 0 1 2-2h4.2l2 2h6.8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2v-10z" stroke-linejoin="round" />
              </svg>
            </span>
            <div class="hm-dock-text">
              <strong>我的云盘</strong>
              <span>{folders.length} 个目录 · 预览与拉取</span>
            </div>
          </button>

          <button type="button" class="hm-dock-tile" onClick={() => onNavigateTab("transfers")}>
            <span class="hm-dock-icon">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.75">
                <path d="M7 17V5m0 0L3.5 8.5M7 5l3.5 3.5M17 7v12m0 0l-3.5-3.5M17 19l3.5-3.5" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </span>
            <div class="hm-dock-text">
              <strong>传输队列</strong>
              <span>{activeTransfers.length > 0 ? `${activeTransfers.length} 项进行中` : "当前空闲 · 活动记录"}</span>
            </div>
          </button>

          <button type="button" class="hm-dock-tile" onClick={() => onNavigateTab("devices")}>
            <span class="hm-dock-icon">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.75">
                <rect x="3" y="4.5" width="12" height="9" rx="1.8" />
                <path d="M7 16.5h4" stroke-linecap="round" />
                <rect x="14.5" y="10" width="6.5" height="9.5" rx="1.4" />
              </svg>
            </span>
            <div class="hm-dock-text">
              <strong>设备互联</strong>
              <span>{onlineCount} 台在线 · {isMac ? "macOS" : "Windows"} / NAS</span>
            </div>
          </button>
        </div>
      </div>

      {/* ==================== 4. BOTTOM BENTO: RECENT FILES + FOLDERS & DEVICES ==================== */}
      <div class="hm-bento-bottom">
        {/* Left: Clean Recent Files List */}
        <div class="hm-card hm-list-card">
          <div class="hm-card-head">
            <span class="hm-card-eyebrow">最近文件</span>
            <button type="button" class="hm-link" onClick={() => onNavigateTab("drive")}>
              查看全部 {homeRecentFiles.length} 项 →
            </button>
          </div>

          {homeRecentFiles.length === 0 ? (
            <div class="hm-empty-inline">
              暂无文件，点击右上角「上传文件」即可高速存入 {defaultTargetDevice.name}
            </div>
          ) : (
            <div class="hm-file-rows">
              {homeRecentFiles.slice(0, 6).map((file) => {
                const fk = file.contentHash || file.fileName;
                const dname = fileAliases[fk]?.trim() || file.fileName;
                const tags = fileTags[fk] ?? [];
                return (
                  <div key={fk} class="hm-file-row" onClick={() => onNavigateTab("drive")}>
                    <MinimalFileGlyph fileName={file.fileName} />
                    <div class="hm-file-main">
                      <div class="hm-file-name-line">
                        <span class="hm-file-name" title={dname}>{dname}</span>
                        {tags.slice(0, 1).map((t) => (
                          <span key={t} class="dv-row-tag-chip">#{t}</span>
                        ))}
                      </div>
                      <div class="hm-file-meta">
                        {formatBytes(file.sizeBytes)} · {file.storedOnLabel}
                      </div>
                    </div>
                    <button
                      type="button"
                      class="hm-row-action"
                      disabled={dispatchingHash === file.contentHash || file.available === false}
                      title="高速下载到本机"
                      onClick={(e) => {
                        e.stopPropagation();
                        onDispatchFile(file, health?.nodeId, "本机");
                      }}
                    >
                      {dispatchingHash === file.contentHash ? (
                        "下发中…"
                      ) : (
                        <>
                          <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2">
                            <path d="M12 4v11m0 0l-4-4m4 4l4-4M5 19h14" stroke-linecap="round" stroke-linejoin="round" />
                          </svg>
                          下载
                        </>
                      )}
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* Right: Cloud Directories + Online Devices */}
        <div class="hm-side-stack">
          {topFolders.length > 0 && (
            <div class="hm-card hm-list-card">
              <div class="hm-card-head">
                <span class="hm-card-eyebrow">云端目录</span>
                <button type="button" class="hm-link" onClick={() => onNavigateTab("drive")}>
                  管理目录 →
                </button>
              </div>
              <div class="hm-folder-rows">
                {topFolders.map((fld) => (
                  <button
                    key={fld.id}
                    type="button"
                    class="hm-folder-row"
                    onClick={() => onNavigateTab("drive")}
                  >
                    <span class="hm-folder-glyph" aria-hidden="true">
                      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7">
                        <path d="M3.5 7.5a2 2 0 0 1 2-2h4.2l2 2h6.8a2 2 0 0 1 2 2v7.5a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2v-9.5z" stroke-linejoin="round" />
                      </svg>
                    </span>
                    <div class="hm-folder-body">
                      <strong>{fld.name}</strong>
                      <span>
                        {fld.count} 个文件 · {formatBytes(fld.bytes)}
                      </span>
                    </div>
                    <span class="hm-chevron">›</span>
                  </button>
                ))}
              </div>
            </div>
          )}

          <div class="hm-card hm-list-card">
            <div class="hm-card-head">
              <span class="hm-card-eyebrow">互联设备</span>
              <button type="button" class="hm-link" onClick={onOpenAddDevice}>
                + 绑定新设备
              </button>
            </div>
            <div class="hm-dev-rows">
              {meshDevices.map((dev) => {
                const pct = storageUsedPct(dev.storageFreeGb, dev.storageTotalGb);
                return (
                  <div key={dev.nodeId} class="hm-dev-row">
                    <MinimalDeviceGlyph kind={dev.kind} />
                    <div class="hm-dev-body">
                      <div class="hm-dev-title-line">
                        <span class={`status-dot ${dev.online ? "dot-ok" : "dot-idle"}`} />
                        <strong title={dev.name}>{dev.name}</strong>
                        {dev.isDefaultTarget && <span class="hm-pill-mini">默认</span>}
                        {dev.isCurrentDevice && <span class="hm-pill-mini">本机</span>}
                      </div>
                      <div class="hm-dev-sub">
                        {deviceKindLabel(dev.kind)}
                        {dev.storageTotalGb
                          ? ` · 余 ${formatStorageGb(dev.storageFreeGb)} (${100 - pct}%)`
                          : ` · ${dev.lastSeenAt}`}
                      </div>
                    </div>
                    <button
                      type="button"
                      class="hm-row-action"
                      onClick={() => {
                        if (dev.isCurrentDevice) onNavigateTab("drive");
                        else onQuickUpload(dev.nodeId, dev.name);
                      }}
                    >
                      {dev.isCurrentDevice ? "拉取" : "互传"}
                    </button>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
