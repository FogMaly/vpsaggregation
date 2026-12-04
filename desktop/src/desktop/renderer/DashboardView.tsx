import { useMemo } from "preact/hooks";
import type {
  DaemonHealthSnapshot,
  DesktopTrafficSummary,
  DriveFileItem,
  MeshDeviceItem,
} from "../../shared/types.js";
import { inferDriveVisualKind } from "./DriveIcons.js";
import { formatBytes } from "./LedStrip.js";

type NavTab = "home" | "drive" | "transfers" | "dashboard" | "devices" | "settings";

interface TrafficBarPoint {
  day: string;
  gb: string;
  pct: number;
  transfers?: number;
  avgMbps?: number;
}

interface DashboardViewProps {
  health: DaemonHealthSnapshot | undefined;
  traffic: DesktopTrafficSummary | null;
  totalCarriedBytes: number;
  trafficBars: TrafficBarPoint[];
  meshDevices: MeshDeviceItem[];
  defaultTargetDevice: MeshDeviceItem;
  visibleDriveFiles: DriveFileItem[];
  onSyncWorkspace: () => Promise<void>;
  onQuickUpload: (targetNodeId?: string, targetName?: string) => void;
  onNavigateTab: (tab: NavTab) => void;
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

function deviceKindLabel(kind: MeshDeviceItem["kind"]): string {
  if (kind === "nas") return "群晖 / 私有 NAS";
  if (kind === "macos") return "macOS";
  if (kind === "windows") return "Windows";
  return "Linux";
}

export function DashboardView({
  health,
  traffic,
  totalCarriedBytes,
  trafficBars,
  meshDevices,
  defaultTargetDevice,
  visibleDriveFiles,
  onSyncWorkspace,
  onQuickUpload,
  onNavigateTab,
}: DashboardViewProps) {
  const nasUsedPct = storageUsedPct(defaultTargetDevice.storageFreeGb, defaultTargetDevice.storageTotalGb);
  const onlineCount = meshDevices.filter((d) => d.online).length;

  const storageBreakdown = useMemo(() => {
    const buckets: Record<string, { label: string; color: string; count: number; bytes: number }> = {
      video: { label: "视频影音", color: "#3b82f6", count: 0, bytes: 0 },
      archive: { label: "压缩归档", color: "#f59e0b", count: 0, bytes: 0 },
      document: { label: "文档与代码", color: "#10b981", count: 0, bytes: 0 },
      image: { label: "图片素材", color: "#ec4899", count: 0, bytes: 0 },
      other: { label: "其他文件", color: "#8b5cf6", count: 0, bytes: 0 },
    };
    let totalBytes = 0;
    for (const file of visibleDriveFiles) {
      const visual = inferDriveVisualKind(file.fileName);
      const bucketKey =
        visual === "video" || visual === "audio"
          ? "video"
          : visual === "archive"
            ? "archive"
            : visual === "image"
              ? "image"
              : visual === "pdf" || visual === "document" || visual === "code"
                ? "document"
                : "other";
      buckets[bucketKey].count += 1;
      buckets[bucketKey].bytes += file.sizeBytes || 0;
      totalBytes += file.sizeBytes || 0;
    }
    const items = Object.entries(buckets)
      .map(([id, data]) => {
        const exactPct = totalBytes > 0 ? (data.bytes / totalBytes) * 100 : 0;
        const pctLabel =
          data.bytes <= 0
            ? "0%"
            : exactPct < 1
              ? "<1%"
              : `${Math.round(exactPct)}%`;
        return {
          id,
          ...data,
          barPct: totalBytes > 0 ? Math.max(data.bytes > 0 ? 1.5 : 0, exactPct) : 0,
          pctLabel,
        };
      })
      .filter((item) => item.count > 0)
      .sort((a, b) => b.bytes - a.bytes);
    return { items, totalBytes, totalCount: visibleDriveFiles.length };
  }, [visibleDriveFiles]);

  return (
    <section class="stage-view dt-page-stack">
      {/* Top 4 KPI Cards */}
      <div class="dt-kpi-grid">
        <div class="dt-kpi-card">
          <div class="dt-kpi-head">
            <span class="dt-kpi-label">实时聚合速率</span>
            <span class={`dt-kpi-dot ${health && health.aggregateSpeedMbps > 0 ? "is-ok" : "is-muted"}`} />
          </div>
          <div class="dt-kpi-val">
            {health ? health.aggregateSpeedMbps.toFixed(1) : "--"} <span class="dt-kpi-unit">Mbps</span>
          </div>
          <div class="dt-kpi-sub">多通道并发调度 · 绕代理直连</div>
        </div>

        <div class="dt-kpi-card">
          <div class="dt-kpi-head">
            <span class="dt-kpi-label">近 7 日承载流量</span>
            <span class="dt-kpi-dot is-accent" />
          </div>
          <div class="dt-kpi-val">
            {traffic ? traffic.totalGb.toFixed(2) : formatBytes(totalCarriedBytes)}{" "}
            {traffic && <span class="dt-kpi-unit">GiB</span>}
          </div>
          <div class="dt-kpi-sub">
            {traffic
              ? `累计 ${traffic.totalTransfers} 次成功传输 · 均速 ${traffic.avgMbps.toFixed(1)} Mbps`
              : "绑定设备后自动汇总"}
          </div>
        </div>

        <div class="dt-kpi-card">
          <div class="dt-kpi-head">
            <span class="dt-kpi-label">已互联设备</span>
            <span class={`dt-kpi-dot ${onlineCount > 0 ? "is-ok" : "is-muted"}`} />
          </div>
          <div class="dt-kpi-val">
            {traffic ? `${traffic.onlineDevices} / ${traffic.totalDevices}` : `${onlineCount} / ${meshDevices.length}`}
          </div>
          <div class="dt-kpi-sub">NAS · Windows · macOS 高速互通</div>
        </div>

        <div class="dt-kpi-card">
          <div class="dt-kpi-head">
            <span class="dt-kpi-label">默认存储库</span>
            <span class="dt-kpi-pct">{nasUsedPct}% 已用</span>
          </div>
          <div class="dt-kpi-val" style={{ fontSize: "17px" }}>
            {defaultTargetDevice.name}
          </div>
          <div class="dt-kpi-sub">
            {defaultTargetDevice.storageTotalGb
              ? `可用 ${formatStorageGb(defaultTargetDevice.storageFreeGb)} / ${formatStorageGb(defaultTargetDevice.storageTotalGb)}`
              : defaultTargetDevice.lastSeenAt}
          </div>
          {defaultTargetDevice.storageTotalGb && (
            <div class="nas-mini-bar" style={{ marginTop: "6px" }}>
              <div class="nas-mini-fill" style={{ width: `${nasUsedPct}%` }} />
            </div>
          )}
        </div>
      </div>

      {/* Middle Analytics 2-Column Grid */}
      <div class="dash-grid-2">
        {/* 7-Day Traffic Trend */}
        <div class="panel-card">
          <div class="section-head" style={{ marginTop: 0 }}>
            <div>
              <h2>近 7 日流量承载趋势</h2>
              <div class="cell-sub" style={{ marginTop: "2px" }}>
                按日汇总多通道实际吞吐量（GiB）
              </div>
            </div>
            <button type="button" class="dv-pill-outline" onClick={() => void onSyncWorkspace()}>
              刷新统计
            </button>
          </div>
          {trafficBars.length === 0 ? (
            <div class="empty-box">暂无近 7 日流量记录</div>
          ) : (
            <div class="traffic-chart">
              {trafficBars.map((bar) => (
                <div
                  key={bar.day}
                  class="traffic-col"
                  title={`${bar.day}：${bar.gb} GiB${bar.transfers !== undefined ? ` · ${bar.transfers} 次传输` : ""}${bar.avgMbps ? ` · 均速 ${bar.avgMbps.toFixed(1)} Mbps` : ""}`}
                >
                  <div class="traffic-val">{bar.gb}</div>
                  <div class="traffic-bar-track">
                    <div class="traffic-bar-fill" style={{ height: `${bar.pct}%` }} />
                  </div>
                  <div class="traffic-day">{bar.day}</div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Cloud Drive Category Breakdown */}
        <div class="panel-card">
          <div class="section-head" style={{ marginTop: 0 }}>
            <div>
              <h2>云盘文件分类占用</h2>
              <div class="cell-sub" style={{ marginTop: "2px" }}>
                共 {storageBreakdown.totalCount} 个活跃文件 · 合计 {formatBytes(storageBreakdown.totalBytes)}
              </div>
            </div>
            <button type="button" class="inline-link" onClick={() => onNavigateTab("drive")}>
              进入云盘 →
            </button>
          </div>

          {storageBreakdown.items.length === 0 ? (
            <div class="empty-box">云盘暂无文件记录</div>
          ) : (
            <div class="dt-breakdown-wrap">
              <div class="dt-seg-bar" aria-label="文件分类占比条">
                {storageBreakdown.items.map((item) => (
                  <div
                    key={item.id}
                    class="dt-seg-slice"
                    style={{ width: `${item.barPct}%`, background: item.color }}
                    title={`${item.label}：${formatBytes(item.bytes)} (${item.pctLabel})`}
                  />
                ))}
              </div>

              <div class="dt-breakdown-rows">
                {storageBreakdown.items.map((item) => (
                  <div key={item.id} class="dt-breakdown-row">
                    <div class="dt-breakdown-left">
                      <span class="dt-swatch" style={{ background: item.color }} />
                      <span class="dt-breakdown-name">{item.label}</span>
                      <span class="dv-folder-count-chip">{item.count} 项</span>
                    </div>
                    <div class="dt-breakdown-right">
                      <strong>{formatBytes(item.bytes)}</strong>
                      <span class="cell-sub">{item.pctLabel}</span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Bottom Connected Device Channel Health */}
      <div class="panel-card">
        <div class="section-head" style={{ marginTop: 0 }}>
          <div>
            <h2>设备互联通道状态</h2>
            <div class="cell-sub" style={{ marginTop: "2px" }}>
              最近心跳：{health?.lastHeartbeatAt ? health.lastHeartbeatAt.slice(11, 19) : "同步中"} · 后台服务 fognasd PID{" "}
              {health?.pid ?? "--"}
            </div>
          </div>
          <button type="button" class="inline-link" onClick={() => onNavigateTab("devices")}>
            管理全部设备 →
          </button>
        </div>
        <div class="dash-device-list">
          {meshDevices.map((dev) => {
            const pct = storageUsedPct(dev.storageFreeGb, dev.storageTotalGb);
            return (
              <div key={dev.nodeId} class="dash-device-row">
                <div class="dash-dev-left" style={{ flex: 1, minWidth: 0 }}>
                  <span class={`status-dot ${dev.online ? "dot-ok" : "dot-idle"}`} />
                  <div style={{ minWidth: 0 }}>
                    <div class="cell-primary">
                      {dev.name}
                      {dev.isDefaultTarget && <span class="default-chip">默认存入</span>}
                      {dev.isCurrentDevice && <span class="current-chip" style={{ marginLeft: "6px" }}>本机</span>}
                    </div>
                    <div class="cell-sub">
                      {deviceKindLabel(dev.kind)} · {dev.lastSeenAt}
                      {dev.storageTotalGb
                        ? ` · 剩余 ${formatStorageGb(dev.storageFreeGb)} / ${formatStorageGb(dev.storageTotalGb)} (${pct}% 已用)`
                        : ""}
                    </div>
                  </div>
                </div>
                <button
                  type="button"
                  class="dv-pill-outline"
                  onClick={() => {
                    if (dev.isCurrentDevice) onNavigateTab("drive");
                    else onQuickUpload(dev.nodeId, dev.name);
                  }}
                >
                  {dev.isCurrentDevice ? "去云盘" : "发文件"}
                </button>
              </div>
            );
          })}
        </div>
      </div>
    </section>
  );
}
