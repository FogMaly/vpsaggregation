import { useMemo, useState } from "preact/hooks";
import type {
  ActiveTransferSnapshot,
  CompletedTransferRecord,
  DaemonHealthSnapshot,
  DriveFileItem,
  MeshDeviceItem,
} from "../../shared/types.js";
import { DriveItemIcon, inferDriveVisualKind } from "./DriveIcons.js";
import { LedStrip, formatBytes, formatEta } from "./LedStrip.js";

type QueueTab = "uploading" | "downloading" | "cloud_add" | "completed";
type CompletedSubFilter = "all" | "upload" | "download" | "cloud_add" | "issues";

interface TransfersViewProps {
  health: DaemonHealthSnapshot | undefined;
  outputDir: string | undefined;
  defaultTargetDevice: MeshDeviceItem;
  visibleDriveFiles: DriveFileItem[];
  activeTransfers: ActiveTransferSnapshot[];
  history: CompletedTransferRecord[];
  isMac: boolean;
  onPollNow: () => void;
  onTogglePause: () => void;
  onCancelTransfer: (planId: string) => void;
  onQuickUpload: () => void;
  onNavigateDrive: () => void;
  onToast: (tone: "ok" | "err" | "info", text: string) => void;
}

function safeHost(urlStr?: string): string {
  if (!urlStr) return "";
  try {
    return new URL(urlStr).host;
  } catch {
    return urlStr.slice(0, 32);
  }
}

function formatStorageGb(gb: number | undefined): string {
  if (gb === undefined || !Number.isFinite(gb)) return "--";
  if (gb >= 1024) return `${(gb / 1024).toFixed(2)} TB`;
  return `${gb.toFixed(gb < 100 ? 1 : 0)} GB`;
}

function formatClockTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(11, 16);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function formatDateGroupLabel(iso: string): { key: string; label: string } {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) {
    const fallback = iso.slice(0, 10) || "较早";
    return { key: fallback, label: fallback };
  }
  const now = new Date();
  const startOfDay = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diffDays = Math.round((startOfDay(now) - startOfDay(d)) / 86_400_000);
  const y = d.getFullYear();
  const m = d.getMonth() + 1;
  const day = d.getDate();
  const key = `${y}-${String(m).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
  if (diffDays === 0) return { key, label: "今天" };
  if (diffDays === 1) return { key, label: "昨天" };
  if (y === now.getFullYear()) return { key, label: `${m} 月 ${day} 日` };
  return { key, label: `${y} 年 ${m} 月 ${day} 日` };
}

export function TransfersView({
  health,
  outputDir,
  defaultTargetDevice,
  visibleDriveFiles,
  activeTransfers,
  history,
  isMac,
  onPollNow,
  onTogglePause,
  onCancelTransfer,
  onQuickUpload,
  onNavigateDrive,
  onToast,
}: TransfersViewProps) {
  const activeUploads = useMemo(
    () => activeTransfers.filter((t) => t.direction === "upload" && !t.sourceUrl),
    [activeTransfers],
  );
  const activeDownloads = useMemo(
    () => activeTransfers.filter((t) => t.direction !== "upload"),
    [activeTransfers],
  );
  const activeCloudAdds = useMemo(
    () => activeTransfers.filter((t) => Boolean(t.sourceUrl)),
    [activeTransfers],
  );

  const [queueTab, setQueueTab] = useState<QueueTab>(() => {
    if (activeUploads.length > 0) return "uploading";
    if (activeDownloads.length > 0) return "downloading";
    if (activeCloudAdds.length > 0) return "cloud_add";
    return "uploading";
  });
  const [completedFilter, setCompletedFilter] = useState<CompletedSubFilter>("all");
  const [query, setQuery] = useState("");
  const [expandedRowId, setExpandedRowId] = useState<string | null>(null);
  const [expandedActiveIds, setExpandedActiveIds] = useState<Set<string>>(new Set());

  const stats = useMemo(() => {
    const completed = history.filter((h) => h.status === "completed");
    const totalBytes = completed.reduce((acc, h) => acc + (h.sizeBytes || 0), 0);
    const speeds = completed.filter((h) => h.avgMbps > 0).map((h) => h.avgMbps);
    const avgMbps = speeds.length > 0 ? speeds.reduce((a, b) => a + b, 0) / speeds.length : 0;
    const issues = history.filter((h) => h.status !== "completed").length;
    const cloudAdds = history.filter((h) => Boolean(h.sourceUrl)).length;

    const activeTotalBytes = activeTransfers.reduce((acc, t) => acc + Math.max(t.totalBytes, t.downloadedBytes), 0);
    const activeDoneBytes = activeTransfers.reduce((acc, t) => acc + t.downloadedBytes, 0);
    const activePct =
      activeTransfers.length > 0
        ? activeTotalBytes > 0
          ? Math.min(100, Number(((activeDoneBytes / activeTotalBytes) * 100).toFixed(1)))
          : Number(
              (
                activeTransfers.reduce((acc, t) => acc + t.progressPct, 0) / activeTransfers.length
              ).toFixed(1),
            )
        : 0;

    return {
      completedCount: completed.length,
      totalBytes,
      avgMbps,
      issues,
      cloudAdds,
      activeTotalBytes,
      activeDoneBytes,
      activePct,
    };
  }, [history, activeTransfers]);

  // Google One-style multi-segment storage bar for default NAS + real cloud file breakdown
  const storageOverview = useMemo(() => {
    const totalGb = defaultTargetDevice.storageTotalGb ?? 0;
    const freeGb = defaultTargetDevice.storageFreeGb ?? 0;
    const usedGb = totalGb > 0 ? Math.max(0, totalGb - freeGb) : 0;
    const usedPct = totalGb > 0 ? Math.min(100, Math.round((usedGb / totalGb) * 100)) : 0;

    let videoBytes = 0;
    let docBytes = 0;
    let archiveBytes = 0;
    let otherBytes = 0;
    for (const f of visibleDriveFiles) {
      const k = inferDriveVisualKind(f.fileName);
      if (k === "video" || k === "audio") videoBytes += f.sizeBytes || 0;
      else if (k === "pdf" || k === "document" || k === "code") docBytes += f.sizeBytes || 0;
      else if (k === "archive") archiveBytes += f.sizeBytes || 0;
      else otherBytes += f.sizeBytes || 0;
    }
    const cloudTotalBytes = videoBytes + docBytes + archiveBytes + otherBytes;
    const cloudGb = cloudTotalBytes / 1024 ** 3;

    const segments: Array<{ id: string; label: string; color: string; pct: number; detail: string }> = [];
    if (totalGb > 0) {
      const systemUsedGb = Math.max(0, usedGb - cloudGb);
      if (videoBytes > 0) {
        segments.push({
          id: "video",
          label: "云盘影音",
          color: "#4285f4",
          pct: Math.max(
            2,
            cloudGb > 0
              ? (videoBytes / cloudTotalBytes) * Math.min(usedPct, Math.max(4, (cloudGb / totalGb) * 100))
              : 0,
          ),
          detail: formatBytes(videoBytes),
        });
      }
      if (docBytes + archiveBytes + otherBytes > 0) {
        const restCloudBytes = docBytes + archiveBytes + otherBytes;
        segments.push({
          id: "docs",
          label: "文档与归档",
          color: "#34a853",
          pct: Math.max(1.2, (restCloudBytes / Math.max(1, cloudTotalBytes)) * 2.5),
          detail: formatBytes(restCloudBytes),
        });
      }
      const allocatedCloudPct = segments.reduce((a, s) => a + s.pct, 0);
      const nasOtherPct = Math.max(0, usedPct - allocatedCloudPct);
      if (nasOtherPct > 0.5) {
        segments.push({
          id: "nas-other",
          label: "NAS 已有数据",
          color: "#fbbc04",
          pct: nasOtherPct,
          detail: formatStorageGb(systemUsedGb),
        });
      }
    } else if (cloudTotalBytes > 0) {
      if (videoBytes > 0) {
        segments.push({
          id: "video",
          label: "云盘影音",
          color: "#4285f4",
          pct: Math.max(2, (videoBytes / cloudTotalBytes) * 100),
          detail: formatBytes(videoBytes),
        });
      }
      if (archiveBytes > 0) {
        segments.push({
          id: "archive",
          label: "压缩归档",
          color: "#fbbc04",
          pct: Math.max(2, (archiveBytes / cloudTotalBytes) * 100),
          detail: formatBytes(archiveBytes),
        });
      }
      if (docBytes + otherBytes > 0) {
        segments.push({
          id: "other",
          label: "文档与其他",
          color: "#34a853",
          pct: Math.max(2, ((docBytes + otherBytes) / cloudTotalBytes) * 100),
          detail: formatBytes(docBytes + otherBytes),
        });
      }
    }

    return { totalGb, freeGb, usedGb, usedPct, cloudTotalBytes, segments };
  }, [defaultTargetDevice, visibleDriveFiles]);

  const currentActiveList = useMemo(() => {
    const base =
      queueTab === "uploading"
        ? activeUploads
        : queueTab === "downloading"
          ? activeDownloads
          : queueTab === "cloud_add"
            ? activeCloudAdds
            : [];
    const q = query.trim().toLowerCase();
    if (!q) return base;
    return base.filter(
      (item) =>
        item.fileName.toLowerCase().includes(q) ||
        (item.targetLabel || "").toLowerCase().includes(q) ||
        (item.sourceUrl || "").toLowerCase().includes(q),
    );
  }, [queueTab, activeUploads, activeDownloads, activeCloudAdds, query]);

  const filteredHistory = useMemo(() => {
    const q = query.trim().toLowerCase();
    return history.filter((row) => {
      if (completedFilter === "upload" && (row.direction !== "upload" || row.sourceUrl)) return false;
      if (completedFilter === "download" && row.direction === "upload") return false;
      if (completedFilter === "cloud_add" && !row.sourceUrl) return false;
      if (completedFilter === "issues" && row.status === "completed") return false;
      if (!q) return true;
      return (
        row.fileName.toLowerCase().includes(q) ||
        (row.targetLabel || "").toLowerCase().includes(q) ||
        (row.sourceUrl || "").toLowerCase().includes(q)
      );
    });
  }, [history, completedFilter, query]);

  const groupedHistory = useMemo(() => {
    const groups: Array<{ key: string; label: string; items: CompletedTransferRecord[] }> = [];
    const byKey = new Map<string, { key: string; label: string; items: CompletedTransferRecord[] }>();
    for (const row of filteredHistory) {
      const { key, label } = formatDateGroupLabel(row.completedAt);
      let grp = byKey.get(key);
      if (!grp) {
        grp = { key, label, items: [] };
        byKey.set(key, grp);
        groups.push(grp);
      }
      grp.items.push(row);
    }
    return groups;
  }, [filteredHistory]);

  const isActive = activeTransfers.length > 0;
  const isPaused = Boolean(health?.paused);

  const toggleActiveDetails = (planId: string) => {
    setExpandedActiveIds((prev) => {
      const next = new Set(prev);
      if (next.has(planId)) next.delete(planId);
      else next.add(planId);
      return next;
    });
  };

  const handleCopyHash = (hash: string) => {
    window.fognasDesktop.writeClipboard(hash);
    onToast("ok", "已复制 SHA-256 校验指纹");
  };

  return (
    <section class="g1-stage">
      {/* ==================== 1. GOOGLE ONE HERO STATUS & STORAGE CARD ==================== */}
      <div class="g1-hero-card">
        <div class="g1-hero-top">
          <div class="g1-status-lead">
            <div class={`g1-status-ring ${isActive ? "is-syncing" : isPaused ? "is-paused" : "is-ok"}`}>
              {isActive ? (
                <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2.1">
                  <path d="M21 12a9 9 0 0 1-15.4 6.36L3 16M3 12a9 9 0 0 1 15.4-6.36L21 8" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              ) : isPaused ? (
                <svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor">
                  <rect x="6.5" y="5" width="4" height="14" rx="1.2" />
                  <rect x="13.5" y="5" width="4" height="14" rx="1.2" />
                </svg>
              ) : (
                <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2.4">
                  <path d="M5 13l4.2 4.2L19 7.5" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              )}
            </div>

            <div class="g1-status-copy">
              <div class="g1-status-title-row">
                <h1 class="g1-status-title">
                  {isActive
                    ? `正在加速传输 ${activeTransfers.length} 个文件`
                    : isPaused
                      ? "传输队列已暂停"
                      : "所有文件均已同步"}
                </h1>
                {isActive && health && (
                  <span class="g1-speed-pill">{health.aggregateSpeedMbps.toFixed(1)} Mbps</span>
                )}
              </div>
              <p class="g1-status-sub">
                {isActive
                  ? `多通道并发引擎运行中 · 默认存入 ${defaultTargetDevice.name}`
                  : `当前无进行中任务 · 历史已完成 ${stats.completedCount} 个文件（${formatBytes(stats.totalBytes)}）`}
              </p>
            </div>
          </div>

          <div class="g1-hero-actions">
            <button type="button" class="g1-btn-primary" onClick={onQuickUpload}>
              <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.2">
                <path d="M12 16V4m0 0L7.5 8.5M12 4l4.5 4.5M4 20h16" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
              上传文件
            </button>
            <button type="button" class="g1-btn-tonal" onClick={onTogglePause}>
              {isPaused ? "恢复传输" : "暂停队列"}
            </button>
            <button
              type="button"
              class="g1-icon-btn"
              title="刷新同步队列"
              aria-label="刷新同步队列"
              disabled={!health?.configured}
              onClick={onPollNow}
            >
              <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2">
                <path d="M21 12a9 9 0 1 1-2.64-6.36M21 3v6h-6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </button>
          </div>
        </div>

        {/* Live Queue Progress Bar (0% empty when idle; live animated bar when active) */}
        <div class="g1-queue-progress-box">
          <div class="g1-queue-progress-head">
            <span class="g1-queue-progress-label">
              {isActive
                ? `当前队列总进度 · ${formatBytes(stats.activeDoneBytes)} / ${formatBytes(stats.activeTotalBytes)}（${activeTransfers.length} 个进行中）`
                : isPaused
                  ? "当前传输队列已暂停 · 恢复后自动续传"
                  : "当前传输队列空闲 · 暂无进行中的上传或下载任务"}
            </span>
            <span class={`g1-queue-progress-pct ${isActive ? "is-active" : isPaused ? "is-paused" : "is-idle"}`}>
              {isActive ? `${stats.activePct}%` : "0%"}
            </span>
          </div>
          <div
            class="g1-queue-progress-track"
            role="progressbar"
            aria-valuenow={isActive ? stats.activePct : 0}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <div
              class={`g1-queue-progress-fill ${isActive ? "is-active" : isPaused ? "is-paused" : "is-idle"}`}
              style={{ width: `${isActive ? Math.max(2, stats.activePct) : 0}%` }}
            />
          </div>
        </div>

        {/* Google One Multi-Color Storage Meter */}
        <div class="g1-storage-block">
          <div class="g1-storage-head">
            <span class="g1-storage-headline">
              <strong>{defaultTargetDevice.name}</strong>
              {storageOverview.totalGb > 0 ? (
                <>
                  {" "}
                  已使用 {formatStorageGb(storageOverview.usedGb)} / 共 {formatStorageGb(storageOverview.totalGb)}
                </>
              ) : (
                <> · FogNAS 云盘已存 {formatBytes(storageOverview.cloudTotalBytes)}</>
              )}
            </span>
            <span class="g1-storage-free">
              {storageOverview.totalGb > 0
                ? `剩余可用 ${formatStorageGb(storageOverview.freeGb)} (${100 - storageOverview.usedPct}%)`
                : "多通道自动加速"}
            </span>
          </div>

          <div class="g1-storage-track" role="img" aria-label="存储空间分布条">
            {storageOverview.segments.map((seg) => (
              <div
                key={seg.id}
                class="g1-storage-seg"
                style={{ width: `${seg.pct}%`, background: seg.color }}
                title={`${seg.label}：${seg.detail}`}
              />
            ))}
          </div>

          <div class="g1-storage-foot">
            <div class="g1-legend-row">
              {storageOverview.segments.map((seg) => (
                <span key={seg.id} class="g1-legend-item">
                  <span class="g1-legend-dot" style={{ background: seg.color }} />
                  <span>{seg.label}</span>
                  <strong>{seg.detail}</strong>
                </span>
              ))}
            </div>

            {outputDir && (
              <div class="g1-output-link-wrap">
                <span class="g1-output-label" title={outputDir}>
                  本机接收目录：{outputDir.split(/[/\\]+/).slice(-2).join("\\")}
                </span>
                <button
                  type="button"
                  class="g1-text-btn"
                  onClick={() => void window.fognasDesktop.revealPath(outputDir)}
                >
                  {isMac ? "在 Finder 中打开" : "打开目录"}
                </button>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* ==================== 2. QUEUE TABS: 正在上传 / 正在下载 / 云添加 / 已完成 ==================== */}
      <section class="g1-section">
        <div class="g1-activity-toolbar">
          <div class="g1-tabs" role="tablist" aria-label="传输队列分类">
            {(
              [
                ["uploading", "正在上传", activeUploads.length],
                ["downloading", "正在下载", activeDownloads.length],
                ["cloud_add", "云添加", activeCloudAdds.length],
                ["completed", "已完成", history.length],
              ] as Array<[QueueTab, string, number]>
            ).map(([id, label, count]) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={queueTab === id}
                class={`g1-tab-btn ${queueTab === id ? "is-active" : ""}`}
                onClick={() => setQueueTab(id)}
              >
                <span>{label}</span>
                {count > 0 && <span class="g1-tab-count">{count}</span>}
              </button>
            ))}
          </div>

          <div class="g1-search-box">
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
              <circle cx="11" cy="11" r="7" />
              <path d="M20 20l-3.5-3.5" stroke-linecap="round" />
            </svg>
            <input
              placeholder={queueTab === "completed" ? "搜索已完成记录…" : "筛选当前任务…"}
              value={query}
              onInput={(e) => setQuery((e.target as HTMLInputElement).value)}
            />
            {query && (
              <button
                type="button"
                class="g1-search-clear"
                aria-label="清空搜索"
                onClick={() => setQuery("")}
              >
                ✕
              </button>
            )}
          </div>
        </div>

        {/* ---------- ACTIVE QUEUE TABS (正在上传 / 正在下载 / 云添加): Strictly Empty When No Active Tasks ---------- */}
        {queueTab !== "completed" ? (
          currentActiveList.length === 0 ? (
            <div class="g1-empty-card">
              <div class="g1-empty-icon" aria-hidden="true">
                {queueTab === "uploading" ? (
                  <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.8">
                    <path d="M12 16V5m0 0L7.5 9.5M12 5l4.5 4.5M4 19h16" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                ) : queueTab === "downloading" ? (
                  <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.8">
                    <path d="M12 4v11m0 0l-4.5-4.5M12 15l4.5-4.5M4 19h16" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                ) : (
                  <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.8">
                    <path d="M18 10h-1.26A6 6 0 1 0 7 16h11a4 4 0 0 0 0-8z" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                )}
              </div>
              <div class="g1-empty-title">
                {query.trim()
                  ? "未匹配到进行中的任务"
                  : queueTab === "uploading"
                    ? "当前没有正在上传的任务"
                    : queueTab === "downloading"
                      ? "当前没有正在下载的任务"
                      : "当前没有正在拉取的云添加任务"}
              </div>
              <div class="g1-empty-sub">
                {queueTab === "uploading"
                  ? `新上传的文件会在此实时显示多路进度条，完成后自动归入「已完成」并直存 ${defaultTargetDevice.name}。`
                  : queueTab === "downloading"
                    ? "在「我的云盘」点击任意文件或文件夹高速下载时，将在此实时显示 IDM 多段并发进度。"
                    : "在「我的云盘 → 云添加」提交 HTTP / HTTPS 直链后，远程拉取与入库进度会实时显示在这里。"}
              </div>
              <div style={{ display: "flex", gap: "8px", marginTop: "8px" }}>
                {queueTab === "uploading" ? (
                  <button type="button" class="g1-btn-primary" onClick={onQuickUpload}>
                    上传文件到 NAS
                  </button>
                ) : (
                  <button type="button" class="g1-btn-primary" onClick={onNavigateDrive}>
                    前往我的云盘
                  </button>
                )}
                {history.length > 0 && (
                  <button type="button" class="g1-btn-tonal" onClick={() => setQueueTab("completed")}>
                    查看已完成 ({history.length})
                  </button>
                )}
              </div>
            </div>
          ) : (
            <div class="g1-card-group">
              {currentActiveList.map((item, idx) => {
                const showLanes = idx === 0 ? !expandedActiveIds.has(item.planId) : expandedActiveIds.has(item.planId);
                const statusText =
                  item.status === "queued"
                    ? "等待排队…"
                    : item.status === "fetching_url"
                      ? `云添加拉取 (${safeHost(item.sourceUrl)}) · 剩余 ${formatEta(item.etaSeconds)}`
                      : item.status === "waiting_space"
                        ? "等待 NAS 落盘释放空间…"
                        : item.status === "hashing"
                          ? "SHA-256 校验计算中…"
                          : item.status === "verifying"
                            ? "完整性校验落盘中…"
                            : `${item.speedMbps.toFixed(1)} Mbps · 剩余 ${formatEta(item.etaSeconds)}`;

                return (
                  <div key={item.planId} class="g1-active-row">
                    <div class="g1-active-main">
                      <div class="g1-row-icon-wrap">
                        <DriveItemIcon kind={inferDriveVisualKind(item.fileName)} size={36} />
                        <span class="g1-corner-badge is-syncing" title="传输中">
                          {item.sourceUrl ? "☁" : item.direction === "upload" ? "↑" : "↓"}
                        </span>
                      </div>

                      <div class="g1-active-body">
                        <div class="g1-active-title-row">
                          <span class="g1-row-filename" title={item.fileName}>
                            {item.fileName}
                          </span>
                          <span class="g1-active-pct">{item.progressPct.toFixed(1)}%</span>
                        </div>

                        <div class="g1-progress-track">
                          <div class="g1-progress-fill" style={{ width: `${Math.max(2, item.progressPct)}%` }} />
                        </div>

                        <div class="g1-active-meta-row">
                          <span>
                            {formatBytes(item.downloadedBytes)} / {formatBytes(item.totalBytes)} ·{" "}
                            {item.direction === "upload"
                              ? `存入 ${item.targetLabel || defaultTargetDevice.name}`
                              : "下载至本机"}{" "}
                            · {statusText}
                          </span>
                          <button
                            type="button"
                            class="g1-text-btn"
                            onClick={() => toggleActiveDetails(item.planId)}
                          >
                            {showLanes ? "收起分段详情 ▴" : "查看分段详情 ▾"}
                          </button>
                        </div>
                      </div>

                      <button
                        type="button"
                        class="g1-cancel-btn"
                        title="中止该传输"
                        onClick={() => onCancelTransfer(item.planId)}
                      >
                        中止
                      </button>
                    </div>

                    {showLanes && (
                      <div class="g1-active-lanes">
                        <LedStrip
                          chunks={item.chunks}
                          providers={item.providers}
                          progressPct={item.progressPct}
                          totalBytes={item.totalBytes}
                          downloadedBytes={item.downloadedBytes}
                        />
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )
        ) : (
          /* ---------- COMPLETED HISTORY TAB (已完成) ---------- */
          <>
            <div class="g1-subfilter-row">
              <div class="dt-filter-pills" role="group" aria-label="已完成类型筛选">
                {(
                  [
                    ["all", `全部 (${history.length})`],
                    ["upload", "上传"],
                    ["download", "下载"],
                    ["cloud_add", `云添加${stats.cloudAdds > 0 ? ` (${stats.cloudAdds})` : ""}`],
                    ["issues", `需要注意${stats.issues > 0 ? ` (${stats.issues})` : ""}`],
                  ] as Array<[CompletedSubFilter, string]>
                ).map(([id, label]) => (
                  <button
                    key={id}
                    type="button"
                    class={`dt-filter-pill ${completedFilter === id ? "is-active" : ""}`}
                    onClick={() => setCompletedFilter(id)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <span class="g1-section-note">
                累计已完成 {stats.completedCount} 项 · 均速 {stats.avgMbps.toFixed(1)} Mbps
              </span>
            </div>

            {groupedHistory.length === 0 ? (
              <div class="g1-empty-card">
                <div class="g1-empty-title">
                  {history.length === 0 ? "还没有已完成的传输记录" : "当前筛选条件下暂无记录"}
                </div>
                <div class="g1-empty-sub">
                  {history.length === 0
                    ? "完成的上传、下载和云添加记录会按日期归档在这里。"
                    : "尝试切换上方筛选条件或清空搜索关键词。"}
                </div>
              </div>
            ) : (
              <div class="g1-timeline">
                {groupedHistory.map((group) => (
                  <div key={group.key} class="g1-day-group">
                    <div class="g1-day-label">
                      <span>{group.label}</span>
                      <span class="g1-day-count">{group.items.length} 项</span>
                    </div>

                    <div class="g1-card-group">
                      {group.items.map((row) => {
                        const expanded = expandedRowId === row.planId;
                        const lanes = Object.entries(row.providersUsed || {});
                        const laneCount = lanes.length || 1;
                        const directionText = row.sourceUrl
                          ? `云添加 → ${row.targetLabel || defaultTargetDevice.name}`
                          : row.direction === "upload"
                            ? `已上传至 ${row.targetLabel || defaultTargetDevice.name}`
                            : "已下载至本机";

                        return (
                          <div key={row.planId} class={`g1-activity-item ${expanded ? "is-expanded" : ""}`}>
                            <div
                              class="g1-activity-row"
                              onClick={() => setExpandedRowId(expanded ? null : row.planId)}
                            >
                              <div class="g1-row-icon-wrap">
                                <DriveItemIcon kind={inferDriveVisualKind(row.fileName)} size={34} />
                                <span
                                  class={`g1-corner-badge ${
                                    row.status === "completed"
                                      ? "is-ok"
                                      : row.status === "cancelled"
                                        ? "is-idle"
                                        : "is-err"
                                  }`}
                                  title={
                                    row.status === "completed"
                                      ? "SHA-256 校验通过"
                                      : row.status === "cancelled"
                                        ? "已中止"
                                        : "传输失败"
                                  }
                                >
                                  {row.status === "completed" ? "✓" : row.status === "cancelled" ? "−" : "!"}
                                </span>
                              </div>

                              <div class="g1-row-main">
                                <div class="g1-row-title-line">
                                  <span class="g1-row-filename" title={row.fileName}>
                                    {row.fileName}
                                  </span>
                                  <span
                                    class={`g1-soft-tag ${
                                      row.sourceUrl ? "is-cloud" : row.direction === "upload" ? "is-up" : "is-down"
                                    }`}
                                  >
                                    {directionText}
                                  </span>
                                </div>

                                <div class="g1-row-meta-line">
                                  <span>{formatBytes(row.sizeBytes)}</span>
                                  {row.avgMbps > 0 && <span>· {row.avgMbps.toFixed(1)} Mbps</span>}
                                  {row.durationMs > 0 && <span>· {(row.durationMs / 1000).toFixed(1)} 秒</span>}
                                  {row.status === "completed" && <span>· {laneCount} 路并发</span>}
                                  <span>· {formatClockTime(row.completedAt)}</span>
                                  {row.status !== "completed" && row.errorMessage && (
                                    <span class="g1-row-err-text">· {row.errorMessage}</span>
                                  )}
                                </div>
                              </div>

                              {/* Per-Row Transfer Progress Bar */}
                              <div class="g1-row-progress-col" aria-label="传输进度">
                                <div class="g1-row-progress-top">
                                  <span
                                    class={`g1-row-progress-status ${
                                      row.status === "completed"
                                        ? "is-ok"
                                        : row.status === "cancelled"
                                          ? "is-idle"
                                          : "is-err"
                                    }`}
                                  >
                                    {row.status === "completed"
                                      ? "SHA-256 已校验"
                                      : row.status === "cancelled"
                                        ? "已中止"
                                        : "传输失败"}
                                  </span>
                                  <span class="g1-row-progress-pct">
                                    {row.status === "completed" ? "100%" : row.status === "cancelled" ? "已中止" : "异常"}
                                  </span>
                                </div>
                                <div class="g1-row-progress-track">
                                  <div
                                    class={`g1-row-progress-fill ${
                                      row.status === "completed"
                                        ? "is-ok"
                                        : row.status === "cancelled"
                                          ? "is-idle"
                                          : "is-err"
                                    }`}
                                    style={{
                                      width:
                                        row.status === "completed" ? "100%" : row.status === "cancelled" ? "45%" : "100%",
                                    }}
                                  />
                                </div>
                              </div>

                              <div class="g1-row-actions" onClick={(e) => e.stopPropagation()}>
                                {row.savedPath && (
                                  <button
                                    type="button"
                                    class="g1-row-btn"
                                    onClick={() => void window.fognasDesktop.revealPath(row.savedPath)}
                                  >
                                    {isMac ? "Finder 显示" : "打开位置"}
                                  </button>
                                )}
                                <button
                                  type="button"
                                  class="g1-row-chevron"
                                  aria-label={expanded ? "收起详情" : "展开详情"}
                                  aria-expanded={expanded}
                                  onClick={() => setExpandedRowId(expanded ? null : row.planId)}
                                >
                                  {expanded ? "▴" : "▾"}
                                </button>
                              </div>
                            </div>

                            {expanded && (
                              <div class="g1-row-drawer">
                                <div class="g1-drawer-grid">
                                  <div class="g1-drawer-item">
                                    <span class="g1-drawer-label">状态与完整性</span>
                                    <strong class="g1-drawer-val">
                                      {row.status === "completed"
                                        ? "已完成 · SHA-256 端到端校验一致"
                                        : row.status === "cancelled"
                                          ? "任务已手动中止"
                                          : `失败：${row.errorMessage || "未知原因"}`}
                                    </strong>
                                  </div>
                                  <div class="g1-drawer-item">
                                    <span class="g1-drawer-label">完成时间</span>
                                    <strong class="g1-drawer-val">
                                      {row.completedAt.slice(0, 19).replace("T", " ")}
                                    </strong>
                                  </div>
                                  {row.savedPath && (
                                    <div class="g1-drawer-item is-wide">
                                      <span class="g1-drawer-label">本机文件路径</span>
                                      <code class="g1-drawer-code">{row.savedPath}</code>
                                    </div>
                                  )}
                                  {row.sourceUrl && (
                                    <div class="g1-drawer-item is-wide">
                                      <span class="g1-drawer-label">云添加源链接</span>
                                      <code class="g1-drawer-code">{row.sourceUrl}</code>
                                    </div>
                                  )}
                                  {row.contentHash && (
                                    <div class="g1-drawer-item is-wide">
                                      <span class="g1-drawer-label">SHA-256 内容指纹</span>
                                      <div class="g1-drawer-hash-row">
                                        <code class="g1-drawer-code">{row.contentHash}</code>
                                        <button
                                          type="button"
                                          class="btn-ghost-xs"
                                          onClick={() => handleCopyHash(row.contentHash)}
                                        >
                                          复制指纹
                                        </button>
                                      </div>
                                    </div>
                                  )}
                                </div>

                                {lanes.length > 0 && (
                                  <div class="g1-drawer-lanes">
                                    <span class="g1-drawer-label">并发通道分担：</span>
                                    {lanes.map(([lane, chunks]) => (
                                      <span key={lane} class="g1-lane-chip">
                                        {lane} · {chunks} 片
                                      </span>
                                    ))}
                                  </div>
                                )}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </section>
    </section>
  );
}
