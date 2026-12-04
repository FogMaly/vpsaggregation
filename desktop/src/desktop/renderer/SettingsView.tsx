import { useMemo, useState } from "preact/hooks";
import type {
  DaemonFullState,
  DaemonHealthSnapshot,
  DaemonLogEntry,
  DesktopThemeId,
  MeshDeviceItem,
  ReceiverConfig,
} from "../../shared/types.js";

interface SettingsViewProps {
  health: DaemonHealthSnapshot | undefined;
  config: DaemonFullState["config"] | undefined;
  meshDevices: MeshDeviceItem[];
  defaultTargetDevice: MeshDeviceItem;
  theme: DesktopThemeId;
  logs: DaemonLogEntry[];
  isMac: boolean;
  onSetDefaultTarget: (dev: MeshDeviceItem) => void;
  onPickOutputDir: () => void;
  onThemeChange: (nextTheme: DesktopThemeId) => void;
  onUpdateSettings: (patch: Partial<ReceiverConfig>) => Promise<void>;
  onOpenAddDevice: () => void;
  onRestartDaemon: () => void;
  onShutdownAndQuit: () => void;
  onToast: (tone: "ok" | "err" | "info", text: string) => void;
}

const THEME_CARDS: Array<{
  id: DesktopThemeId;
  name: string;
  desc: string;
  bg: string;
  card: string;
  accent: string;
}> = [
  { id: "vibe-matte", name: "Matte 哑光", desc: "柔和深灰护眼", bg: "#14161a", card: "#1d2026", accent: "#3b82f6" },
  { id: "paper", name: "Paper 浅白", desc: "清爽网盘浅色", bg: "#f6f8fb", card: "#ffffff", accent: "#06a7ff" },
  { id: "obsidian", name: "Obsidian 曜石", desc: "高对比深黑", bg: "#090a0d", card: "#14161c", accent: "#38bdf8" },
  { id: "graphite", name: "Graphite 石墨", desc: "中性蓝灰工作台", bg: "#171b22", card: "#222834", accent: "#60a5fa" },
];

function formatUptime(sec: number | undefined): string {
  if (!sec || sec < 0) return "--";
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  if (h > 0) return `${h} 小时 ${m} 分钟`;
  if (m > 0) return `${m} 分 ${s} 秒`;
  return `${s} 秒`;
}

export function SettingsView({
  health,
  config,
  meshDevices,
  defaultTargetDevice,
  theme,
  logs,
  isMac,
  onSetDefaultTarget,
  onPickOutputDir,
  onThemeChange,
  onUpdateSettings,
  onOpenAddDevice,
  onRestartDaemon,
  onShutdownAndQuit,
  onToast,
}: SettingsViewProps) {
  const [showLogs, setShowLogs] = useState(false);
  const [logLevelFilter, setLogLevelFilter] = useState<"all" | "info" | "warn" | "error">("all");

  const filteredLogs = useMemo(() => {
    if (logLevelFilter === "all") return logs;
    return logs.filter((entry) => entry.level === logLevelFilter);
  }, [logs, logLevelFilter]);

  const handleCopyDiag = () => {
    const summary = [
      `FogNAS Desktop v${health?.version || "0.1.0"} (${health?.buildHash || "dev"})`,
      `Platform: ${health?.platform || "--"}/${health?.arch || "--"} | PID: ${health?.pid ?? "--"} | Port: ${health?.port ?? "--"}`,
      `Node: ${health?.nodeId || "--"} | Control: ${health?.controlUrl || "--"}`,
      `Heartbeat: ${health?.lastHeartbeatAt || "--"} ${health?.lastHeartbeatError ? `(err: ${health.lastHeartbeatError})` : "(ok)"}`,
      `OutputDir: ${config?.outputDir || "--"}`,
    ].join("\n");
    window.fognasDesktop.writeClipboard(summary);
    onToast("ok", "已复制运行诊断摘要到剪贴板");
  };

  return (
    <section class="stage-view narrow-stage dt-page-stack">
      <div class="section-head" style={{ marginTop: 0 }}>
        <div>
          <h2>偏好与存储设置</h2>
          <div class="cell-sub" style={{ marginTop: "2px" }}>
            后台多通道加速全自动运行，配置即时写入本机并同步生效
          </div>
        </div>
      </div>

      {/* Group 1: Storage & Transfer Defaults */}
      <div class="panel-card dt-settings-group">
        <div class="dt-settings-group-title">存储与传输引擎</div>

        <div class="setting-row">
          <div>
            <div class="setting-title">默认存入位置</div>
            <div class="setting-desc">上传文件或云添加拉取时默认直存此设备（推荐群晖 NAS）</div>
          </div>
          <select
            class="ui-select-compact"
            value={defaultTargetDevice.nodeId}
            onChange={(e) => {
              const dev = meshDevices.find((d) => d.nodeId === (e.target as HTMLSelectElement).value);
              if (dev) onSetDefaultTarget(dev);
            }}
          >
            {meshDevices.map((d) => (
              <option key={d.nodeId} value={d.nodeId}>
                {d.name}
              </option>
            ))}
          </select>
        </div>

        <div class="setting-row">
          <div style={{ minWidth: 0, flex: 1 }}>
            <div class="setting-title">本机下载保存目录</div>
            <div class="setting-desc" style={{ wordBreak: "break-all" }}>
              {config?.outputDir || "--"}
            </div>
          </div>
          <div style={{ display: "flex", gap: "8px", flexShrink: 0 }}>
            <button
              type="button"
              class="dv-pill-outline"
              onClick={() => config?.outputDir && void window.fognasDesktop.revealPath(config.outputDir)}
            >
              {isMac ? "Finder 打开" : "打开目录"}
            </button>
            <button type="button" class="dv-pill-outline" onClick={onPickOutputDir}>
              更改目录
            </button>
          </div>
        </div>

        <div class="setting-row">
          <div>
            <div class="setting-title">
              同时传输任务上限：
              <span class="dt-accent-num">
                {(config?.maxConcurrentUploads ?? config?.maxConcurrentPlans ?? 0) === 0
                  ? "无限制"
                  : (config?.maxConcurrentUploads ?? config?.maxConcurrentPlans)}
              </span>
            </div>
            <div class="setting-desc">0 表示不限制并发，全部文件与通道同时跑满带宽（拉到 1–32 可手动限流）</div>
          </div>
          <input
            class="dt-range"
            type="range"
            min={0}
            max={32}
            value={config?.maxConcurrentUploads ?? config?.maxConcurrentPlans ?? 0}
            onChange={(e) => {
              const v = Number((e.target as HTMLInputElement).value);
              void onUpdateSettings({ maxConcurrentPlans: v, maxConcurrentUploads: v });
            }}
          />
        </div>

        <div class="setting-row">
          <div>
            <div class="setting-title">
              队列自动轮询间隔：<span class="dt-accent-num">{config?.pollIntervalSec ?? 10} 秒</span>
            </div>
            <div class="setting-desc">控制面新下发任务的自动检查频率（3–60 秒）</div>
          </div>
          <input
            class="dt-range"
            type="range"
            min={3}
            max={60}
            value={config?.pollIntervalSec ?? 10}
            onChange={(e) =>
              void onUpdateSettings({ pollIntervalSec: Number((e.target as HTMLInputElement).value) })
            }
          />
        </div>

        <div class="setting-row">
          <div>
            <div class="setting-title">落盘自动还原原文件名</div>
            <div class="setting-desc">自动净化重名与非法字符，不保留内部 SHA-256 校验名</div>
          </div>
          <label class="dt-switch">
            <input
              type="checkbox"
              checked={Boolean(config?.preserveFilename)}
              onChange={(e) =>
                void onUpdateSettings({ preserveFilename: (e.target as HTMLInputElement).checked })
              }
            />
            <span class="dt-switch-track" />
          </label>
        </div>

        <div class="setting-row">
          <div>
            <div class="setting-title">动态多路并发调度（自动抢占慢分片）</div>
            <div class="setting-desc">某通道变慢时自动触发对冲重试，保证大文件尾速稳定</div>
          </div>
          <label class="dt-switch">
            <input
              type="checkbox"
              checked={config?.dynamicScheduling !== false}
              onChange={(e) =>
                void onUpdateSettings({ dynamicScheduling: (e.target as HTMLInputElement).checked })
              }
            />
            <span class="dt-switch-track" />
          </label>
        </div>

        <div class="setting-row">
          <div>
            <div class="setting-title">小文件微包裹高速打包（FGMB）</div>
            <div class="setting-desc">批量上传零碎文档或照片时自动打包直通、到达群晖后原地解包还原目录</div>
          </div>
          <label class="dt-switch">
            <input
              type="checkbox"
              checked={config?.enableMicroBundles !== false}
              onChange={(e) =>
                void onUpdateSettings({ enableMicroBundles: (e.target as HTMLInputElement).checked })
              }
            />
            <span class="dt-switch-track" />
          </label>
        </div>

        <div class="setting-row" style={{ borderBottom: "none", paddingBottom: 0 }}>
          <div>
            <div class="setting-title">关闭主窗口时最小化到系统托盘</div>
            <div class="setting-desc">后台守护进程继续保持高速传输与设备在线心跳</div>
          </div>
          <label class="dt-switch">
            <input
              type="checkbox"
              checked={config?.minimizeToTray !== false}
              onChange={(e) =>
                void onUpdateSettings({ minimizeToTray: (e.target as HTMLInputElement).checked })
              }
            />
            <span class="dt-switch-track" />
          </label>
        </div>
      </div>

      {/* Group 2: Appearance Theme Cards */}
      <div class="panel-card dt-settings-group">
        <div class="dt-settings-group-title">界面外观主题</div>
        <div class="dt-theme-grid">
          {THEME_CARDS.map((item) => {
            const active = theme === item.id;
            return (
              <button
                key={item.id}
                type="button"
                class={`dt-theme-card ${active ? "is-active" : ""}`}
                onClick={() => onThemeChange(item.id)}
              >
                <div class="dt-theme-preview" style={{ background: item.bg }}>
                  <span class="dt-theme-preview-bar" style={{ background: item.card }} />
                  <span class="dt-theme-preview-dot" style={{ background: item.accent }} />
                </div>
                <div class="dt-theme-info">
                  <strong>{item.name}</strong>
                  <span>{item.desc}</span>
                </div>
                {active && <span class="dt-theme-check">✓</span>}
              </button>
            );
          })}
        </div>
      </div>

      {/* Group 3: Daemon Diagnostics & Binding */}
      <div class="panel-card dt-settings-group">
        <div class="dt-settings-group-head">
          <div>
            <div class="dt-settings-group-title" style={{ marginBottom: "2px" }}>
              设备绑定与后台服务诊断
            </div>
            <div class="cell-sub">
              fognasd v{health?.version || "0.1.0"} ({health?.buildHash || "dev"}) · PID {health?.pid ?? "--"} · 运行{" "}
              {formatUptime(health?.uptimeSec)}
            </div>
          </div>
          <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
            <button type="button" class="dv-pill-outline" onClick={onOpenAddDevice}>
              绑定 / 切换设备
            </button>
            <button type="button" class="dv-pill-outline" onClick={handleCopyDiag}>
              复制诊断
            </button>
            <button type="button" class="dv-pill-outline" onClick={() => setShowLogs((v) => !v)}>
              {showLogs ? "收起日志" : `实时日志 (${logs.length})`}
            </button>
          </div>
        </div>

        <div class="dt-diag-grid">
          <div class="dt-diag-cell">
            <span class="dt-diag-label">控制面地址</span>
            <code class="dt-diag-val">{health?.controlUrl || "--"}</code>
          </div>
          <div class="dt-diag-cell">
            <span class="dt-diag-label">设备节点 ID</span>
            <code class="dt-diag-val">{health?.nodeId || "未绑定"}</code>
          </div>
          <div class="dt-diag-cell">
            <span class="dt-diag-label">本地服务端口</span>
            <code class="dt-diag-val">127.0.0.1:{health?.port ?? 14510}</code>
          </div>
          <div class="dt-diag-cell">
            <span class="dt-diag-label">心跳健康</span>
            <span class="dt-diag-val" style={{ color: health?.lastHeartbeatError ? "var(--st-warn)" : "var(--st-ok)" }}>
              {health?.lastHeartbeatError ? `异常：${health.lastHeartbeatError}` : `正常 (${health?.lastHeartbeatAt?.slice(11, 19) || "--"})`}
            </span>
          </div>
        </div>

        {showLogs && (
          <div class="dt-logs-panel">
            <div class="dt-logs-toolbar">
              <div class="dt-filter-pills">
                {(["all", "info", "warn", "error"] as const).map((lvl) => (
                  <button
                    key={lvl}
                    type="button"
                    class={`dt-filter-pill ${logLevelFilter === lvl ? "is-active" : ""}`}
                    onClick={() => setLogLevelFilter(lvl)}
                  >
                    {lvl === "all" ? "全部" : lvl.toUpperCase()}
                  </button>
                ))}
              </div>
              <div style={{ display: "flex", gap: "8px" }}>
                <button type="button" class="btn-ghost-xs" onClick={onRestartDaemon}>
                  重启后台服务
                </button>
                <button type="button" class="btn-danger-ghost" onClick={onShutdownAndQuit}>
                  彻底退出
                </button>
              </div>
            </div>

            <div class="log-box" style={{ padding: "8px 10px", border: "1px solid var(--border)", borderRadius: "9px" }}>
              {filteredLogs.length === 0 ? (
                <div class="cell-sub" style={{ padding: "12px 0", textAlign: "center" }}>
                  当前级别暂无日志记录
                </div>
              ) : (
                filteredLogs.map((entry) => (
                  <div key={entry.id} class={`log-line level-${entry.level}`}>
                    <span class="log-time">{entry.at.slice(11, 19)}</span>
                    <span class="log-scope">[{entry.scope}]</span>
                    <span class="log-msg">{entry.message}</span>
                  </div>
                ))
              )}
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
