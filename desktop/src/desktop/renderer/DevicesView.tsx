import { useCallback, useEffect, useMemo, useState } from "preact/hooks";
import { buildNasSshJumpConfig } from "../../shared/reverse-relay-config.js";
import type {
  DaemonHealthSnapshot,
  DriveFileItem,
  ExternalNodesReadinessSnapshot,
  MeshDeviceItem,
  ReverseProviderStatus,
} from "../../shared/types.js";
import { ExternalNodeWizardModal } from "./ExternalNodeWizardModal.js";
import { formatBytes } from "./LedStrip.js";

interface DevicesViewProps {
  health: DaemonHealthSnapshot | undefined;
  meshDevices: MeshDeviceItem[];
  defaultTargetDevice: MeshDeviceItem;
  visibleDriveFiles: DriveFileItem[];
  onSyncWorkspace: () => Promise<void>;
  onOpenAddDevice: () => void;
  onQuickUpload: (targetNodeId?: string, targetName?: string) => void;
  onSetDefaultTarget: (dev: MeshDeviceItem) => void;
  onNavigateDrive: () => void;
  onToast?: (kind: "ok" | "err" | "info", text: string) => void;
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
  if (kind === "macos") return "macOS 客户端";
  if (kind === "windows") return "Windows 客户端";
  return "Linux 节点";
}

function reverseStateBadge(status: ReverseProviderStatus | null): { text: string; ok: boolean } {
  if (!status || !status.supported) return { text: "阶段 2 · OpenSSH 反向中继", ok: false };
  if (status.runState === "running") return { text: "阶段 2 · 本机反向中继运行中", ok: true };
  if (status.runState === "disabled") return { text: "阶段 2 · 本机反向中继已暂停", ok: false };
  if (status.runState === "error") return { text: "阶段 2 · 本机反向中继待检查", ok: false };
  return { text: "阶段 2 · OpenSSH 反向中继", ok: false };
}

function HardwareEmblem({ kind }: { kind: MeshDeviceItem["kind"] }) {
  if (kind === "nas") {
    return (
      <div class="dt-hw-emblem is-nas">
        <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8">
          <rect x="3" y="3.5" width="18" height="6.5" rx="1.8" />
          <rect x="3" y="14" width="18" height="6.5" rx="1.8" />
          <circle cx="7" cy="6.75" r="1.1" fill="currentColor" stroke="none" />
          <circle cx="7" cy="17.25" r="1.1" fill="currentColor" stroke="none" />
          <path d="M11.5 6.75h6M11.5 17.25h6" stroke-linecap="round" />
        </svg>
      </div>
    );
  }
  if (kind === "macos") {
    return (
      <div class="dt-hw-emblem is-mac">
        <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8">
          <rect x="3.5" y="4.5" width="17" height="11.5" rx="2" />
          <path d="M2 19.5h20" stroke-linecap="round" />
        </svg>
      </div>
    );
  }
  return (
    <div class="dt-hw-emblem is-win">
      <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8">
        <rect x="3" y="4" width="18" height="12" rx="2" />
        <path d="M8.5 20h7M12 16v4" stroke-linecap="round" />
      </svg>
    </div>
  );
}

export function DevicesView({
  health,
  meshDevices,
  defaultTargetDevice,
  visibleDriveFiles,
  onSyncWorkspace,
  onOpenAddDevice,
  onQuickUpload,
  onSetDefaultTarget,
  onNavigateDrive,
  onToast,
}: DevicesViewProps) {
  const onlineCount = meshDevices.filter((d) => d.online).length;
  const [wizardOpen, setWizardOpen] = useState(false);
  const [wizardInitialTab, setWizardInitialTab] = useState<"guide" | "readiness">("guide");
  const [wizardInitialMode, setWizardInitialMode] = useState<"direct" | "reverse">("direct");
  const [readiness, setReadiness] = useState<ExternalNodesReadinessSnapshot | null>(null);
  const [loadingReadiness, setLoadingReadiness] = useState(false);
  const [reverseStatus, setReverseStatus] = useState<ReverseProviderStatus | null>(null);
  const [loadingReverseStatus, setLoadingReverseStatus] = useState(false);
  const [sshPreviewOpen, setSshPreviewOpen] = useState(false);

  const refreshReadiness = useCallback(async () => {
    if (!window.fognasDesktop?.getExternalNodesReadiness) return;
    setLoadingReadiness(true);
    try {
      const snap = await window.fognasDesktop.getExternalNodesReadiness();
      setReadiness(snap);
    } catch {
      // keep previous snapshot
    } finally {
      setLoadingReadiness(false);
    }
  }, []);

  const refreshReverseStatus = useCallback(async () => {
    if (!window.fognasDesktop?.getReverseProviderStatus) return;
    setLoadingReverseStatus(true);
    try {
      const st = await window.fognasDesktop.getReverseProviderStatus();
      setReverseStatus(st);
    } catch {
      // keep previous snapshot
    } finally {
      setLoadingReverseStatus(false);
    }
  }, []);

  useEffect(() => {
    void refreshReadiness();
    void refreshReverseStatus();
  }, [refreshReadiness, refreshReverseStatus]);

  const openWizard = (tab: "guide" | "readiness", mode: "direct" | "reverse" = "direct") => {
    setWizardInitialTab(tab);
    setWizardInitialMode(mode);
    setWizardOpen(true);
    void refreshReadiness();
    void refreshReverseStatus();
  };

  const nasSshConfig = useMemo(() => buildNasSshJumpConfig(), []);

  const copyNasSshConfig = () => {
    try {
      window.fognasDesktop.writeClipboard(nasSshConfig);
      onToast?.("ok", "群晖 SSH 跳板配置（fognas-sa6400-cn / us）已复制到剪贴板");
    } catch {
      onToast?.("err", "复制失败，请展开后手动复制");
    }
  };

  const fileStatsByLabel = useMemo(() => {
    const map = new Map<string, { count: number; bytes: number }>();
    for (const f of visibleDriveFiles) {
      const cur = map.get(f.storedOnLabel) || { count: 0, bytes: 0 };
      cur.count += 1;
      cur.bytes += f.sizeBytes || 0;
      map.set(f.storedOnLabel, cur);
    }
    return map;
  }, [visibleDriveFiles]);

  const revBadge = reverseStateBadge(reverseStatus);

  return (
    <section class="stage-view dt-page-stack">
      {/* Header */}
      <div class="section-head" style={{ marginTop: 0 }}>
        <div>
          <h2>已注册设备互联</h2>
          <div class="cell-sub" style={{ marginTop: "2px" }}>
            同一账号下注册的 NAS、Windows 与 macOS 自动组建私有加速直连网络，支持一键互传与切换默认存入库。
          </div>
        </div>
        <div style={{ display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap" }}>
          <button
            type="button"
            class="dv-pill-outline"
            onClick={() => {
              void onSyncWorkspace();
              void refreshReadiness();
              void refreshReverseStatus();
            }}
          >
            刷新设备状态
          </button>
          <button type="button" class="dv-pill-outline" onClick={() => openWizard("guide", "reverse")}>
            + 接入外部传输节点
          </button>
          <button type="button" class="dv-btn-blue" onClick={onOpenAddDevice}>
            + 绑定 / 注册新设备
          </button>
        </div>
      </div>

      {/* Mesh Topology Status Strip */}
      <div class="dt-mesh-strip">
        <div class="dt-mesh-item">
          <span class="dt-mesh-label">在线设备</span>
          <strong class="dt-mesh-val">
            <span class={`status-dot ${onlineCount > 0 ? "dot-ok" : "dot-idle"}`} />
            {onlineCount} / {meshDevices.length} 台
          </strong>
        </div>
        <div class="dt-mesh-item">
          <span class="dt-mesh-label">默认存入目标</span>
          <strong class="dt-mesh-val">{defaultTargetDevice.name}</strong>
        </div>
        <div class="dt-mesh-item">
          <span class="dt-mesh-label">当前节点标识</span>
          <code class="dt-mesh-code">{health?.nodeId || "未绑定"}</code>
        </div>
        <div class="dt-mesh-item">
          <span class="dt-mesh-label">控制面接入</span>
          <code class="dt-mesh-code">{health?.controlUrl || "--"}</code>
        </div>
      </div>

      {/* Device Cards Grid */}
      <div class="device-grid">
        {meshDevices.map((dev) => {
          const pct = storageUsedPct(dev.storageFreeGb, dev.storageTotalGb);
          const stored = fileStatsByLabel.get(dev.name);
          return (
            <div key={dev.nodeId} class={`panel-card device-card dt-device-card ${dev.isDefaultTarget ? "is-default" : ""}`}>
              <div class="device-card-head">
                <HardwareEmblem kind={dev.kind} />
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div class="device-title">
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {dev.name}
                    </span>
                    {dev.isCurrentDevice && <span class="current-chip">本机</span>}
                  </div>
                  <div class="cell-sub" style={{ marginTop: "3px" }}>
                    <span class={`inline-dot ${dev.online ? "is-on" : ""}`} />
                    {dev.lastSeenAt} · {deviceKindLabel(dev.kind)}
                  </div>
                </div>
                {dev.isDefaultTarget && <span class="default-chip">默认存入</span>}
              </div>

              <div class="dt-dev-meta-chips">
                <span class="dv-chip-soft">节点：{dev.nodeId}</span>
                {stored && (
                  <span class="dv-chip-soft">
                    云盘已存 {stored.count} 个文件（{formatBytes(stored.bytes)}）
                  </span>
                )}
              </div>

              {dev.storageTotalGb && dev.storageFreeGb !== undefined && (
                <div class="device-storage">
                  <div class="storage-meta">
                    <span>可用空间（已用 {pct}%）</span>
                    <span>
                      {formatStorageGb(dev.storageFreeGb)} / {formatStorageGb(dev.storageTotalGb)}
                    </span>
                  </div>
                  <div class="nas-mini-bar">
                    <div class="nas-mini-fill" style={{ width: `${pct}%` }} />
                  </div>
                </div>
              )}

              <div class="device-actions">
                <button
                  type="button"
                  class={dev.isCurrentDevice ? "dv-pill-outline" : "dv-btn-blue"}
                  onClick={() => {
                    if (dev.isCurrentDevice) onNavigateDrive();
                    else onQuickUpload(dev.nodeId, dev.name);
                  }}
                >
                  {dev.isCurrentDevice ? "进入云盘拉取到本机" : "传文件给此设备"}
                </button>
                {!dev.isDefaultTarget && (
                  <button
                    type="button"
                    class="dv-pill-outline"
                    onClick={() => onSetDefaultTarget(dev)}
                  >
                    设为默认存入
                  </button>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {/* External Transport Nodes (Stage 1 Direct HTTPS + Stage 2 OpenSSH Reverse Relay) */}
      <div class="panel-card ext-wiz-banner">
        <div class="ext-wiz-banner-left">
          <div class="ext-wiz-banner-title">
            <strong>外部传输节点调度池</strong>
            <span class="ext-wiz-pill is-ok">阶段 1 · 公网直连</span>
            <span class={`ext-wiz-pill ${revBadge.ok ? "is-ok" : "is-relay"}`}>{revBadge.text}</span>
            <span class="ext-wiz-pill">零 Tailscale</span>
          </div>
          <div class="cell-sub" style={{ marginTop: "4px" }}>
            {readiness?.supported ? (
              <>
                已发现 {readiness.summary.totalProviders} 台外部传输节点 · 下载就绪{" "}
                <strong>{readiness.summary.readyProviders}</strong> 台 · 并行直传就绪{" "}
                <strong>{readiness.summary.uploadReadyProviders}</strong> 台
                {readiness.summary.reverseRelayProviders > 0 && (
                  <> · 反向中继 <strong>{readiness.summary.reverseRelayProviders}</strong> 台</>
                )}
                {readiness.summary.unauthorizedProviders + readiness.summary.unverifiedProviders > 0 &&
                  ` · ${readiness.summary.unauthorizedProviders} 台待入池，${readiness.summary.unverifiedProviders} 台待目录验证`}
              </>
            ) : (
              <>
                支持公网 VPS 一键入池（阶段 1）与无公网 IP Windows 主机通过 OpenSSH 反向隧道接入（阶段 2），全程不依赖 Tailscale。
              </>
            )}
          </div>
        </div>
        <div class="ext-wiz-banner-actions">
          <button type="button" class="dv-pill-outline" onClick={() => openWizard("readiness", "direct")}>
            4 项就绪诊断
          </button>
          <button type="button" class="dv-pill-outline" onClick={() => openWizard("guide", "direct")}>
            Linux 公网接入
          </button>
          <button type="button" class="dv-btn-blue" onClick={() => openWizard("guide", "reverse")}>
            配置本机反向中继
          </button>
        </div>
      </div>

      {/* Codex Deployed Synology Independent Public Entry (Dual Tunnel + SafeLine + Zero-Cost Failover) */}
      <div class="panel-card nas-access-card">
        <div class="nas-access-head">
          <div>
            <div class="ext-wiz-banner-title">
              <strong>群晖独立公网入口（双 Tunnel + 雷池 WAF）</strong>
              <span class="ext-wiz-pill is-ok">公网主备自动切换已验收</span>
              <span class="ext-wiz-pill is-relay">零费用 CNAME 故障转移</span>
            </div>
            <div class="cell-sub" style={{ marginTop: "4px" }}>
              国内与海外两条免费 Cloudflare Tunnel 各自直连群晖雷池源站，控制面持续探活并在故障时自动切换与回切，与 WebDAV 及多源加速下载链路完全独立。
            </div>
          </div>
          <div class="ext-wiz-banner-actions">
            <button
              type="button"
              class="dv-pill-outline"
              onClick={() => void window.fognasDesktop.openExternal("https://nas.fogidc.com/_access/")}
            >
              打开入口页
            </button>
            <button
              type="button"
              class="dv-pill-outline"
              onClick={() => void window.fognasDesktop.openExternal("https://nas.fogidc.com/")}
            >
              打开 DSM
            </button>
            <button type="button" class="dv-btn-blue" onClick={copyNasSshConfig}>
              复制 SSH 跳板配置
            </button>
          </div>
        </div>

        <div class="nas-access-grid">
          <div class="nas-access-tile">
            <div class="nas-access-tile-top">
              <strong>国内宁波 4H8G · 主入口（优先）</strong>
            </div>
            <div class="nas-access-tile-body">
              经免费 Tunnel <code>fognas-nas-cn</code> 出站接入 Cloudflare，独立运行雷池审查、前置验证与 <code>/_access/healthz</code> 探活；验证通过后使用原群晖账号登录 DSM。
            </div>
          </div>
          <div class="nas-access-tile">
            <div class="nas-access-tile-top">
              <strong>美国 2H2G · 备用入口 & SSH 跳板</strong>
            </div>
            <div class="nas-access-tile-body">
              经免费 Tunnel <code>fognas-nas-us</code> 提供自动热备，国内故障时控制面自动切流并在恢复后回切。两路跳板账号 <code>fog-j-sa6400</code> 仅允许转发至{" "}
              <code>127.0.0.1:34183</code>（无 shell、拒绝访问 DSM 端口）。导入配置后可运行{" "}
              <code>ssh fognas-sa6400-cn</code> 或 <code>ssh fognas-sa6400-us</code>。
              <button
                type="button"
                class="nas-access-inline-link"
                onClick={() => setSshPreviewOpen((v) => !v)}
              >
                {sshPreviewOpen ? "收起 SSH 配置" : "预览 SSH 配置"}
              </button>
            </div>
          </div>
        </div>

        {sshPreviewOpen && (
          <pre class="ext-wiz-cmd-pre" style={{ marginTop: "4px" }}>
            <code>{nasSshConfig}</code>
          </pre>
        )}
      </div>

      {wizardOpen && (
        <ExternalNodeWizardModal
          controlUrl={health?.controlUrl || "https://v.fogidc.com"}
          currentNodeId={health?.nodeId}
          initialTab={wizardInitialTab}
          initialMode={wizardInitialMode}
          readiness={readiness}
          loadingReadiness={loadingReadiness}
          onRefreshReadiness={refreshReadiness}
          reverseStatus={reverseStatus}
          loadingReverseStatus={loadingReverseStatus}
          onRefreshReverseStatus={refreshReverseStatus}
          onClose={() => setWizardOpen(false)}
          onToast={onToast}
        />
      )}
    </section>
  );
}
