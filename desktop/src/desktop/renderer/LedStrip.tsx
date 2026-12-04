import { useMemo, useState } from "preact/hooks";
import type { ChunkLiveState, ProviderLiveStats } from "../../shared/types.js";

const MONO_LANE_TOKENS = [
  "var(--mono-node-0)",
  "var(--mono-node-1)",
  "var(--mono-node-2)",
  "var(--mono-node-3)",
  "var(--mono-node-4)",
  "var(--mono-node-5)",
  "var(--mono-node-6)",
  "var(--mono-node-7)",
];

function buildLaneShadeMap(
  providers: ProviderLiveStats[],
  chunks: ChunkLiveState[],
): Map<string, string> {
  const map = new Map<string, string>();
  let idx = 0;
  const assign = (id: string | null | undefined) => {
    if (!id || map.has(id)) return;
    map.set(id, MONO_LANE_TOKENS[idx % MONO_LANE_TOKENS.length]);
    idx += 1;
  };
  for (const p of providers) assign(p.providerId);
  for (const c of chunks) {
    assign(c.completedProviderId);
    assign(c.activeProviderId);
    assign(c.plannedProviderId);
  }
  return map;
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let value = bytes;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value >= 100 ? value.toFixed(0) : value >= 10 ? value.toFixed(1) : value.toFixed(2)} ${units[idx]}`;
}

export function formatEta(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return "计算中…";
  if (seconds < 60) return `${seconds}s`;
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  if (m < 60) return `${m}m ${s}s`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m`;
}

/**
 * Minimalist monochrome IDM-style multi-segment progress bar.
 * Backend relay nodes are intentionally hidden from end users — only clean
 * acceleration thread progress is surfaced.
 */
export function LedStrip(props: {
  chunks: ChunkLiveState[];
  providers: ProviderLiveStats[];
  progressPct?: number;
  totalBytes?: number;
  downloadedBytes?: number;
}) {
  const { chunks, providers } = props;
  const [showStreams, setShowStreams] = useState(false);

  const shadeMap = useMemo(() => buildLaneShadeMap(providers, chunks), [providers, chunks]);

  const computedTotal = useMemo(
    () => props.totalBytes || chunks.reduce((acc, c) => acc + c.length, 0),
    [props.totalBytes, chunks],
  );
  const computedDone = useMemo(
    () => props.downloadedBytes ?? chunks.reduce((acc, c) => acc + c.bytesCompleted, 0),
    [props.downloadedBytes, chunks],
  );
  const overallPct =
    props.progressPct !== undefined
      ? Math.min(100, Math.max(0, props.progressPct))
      : computedTotal > 0
        ? Math.min(100, Number(((computedDone / computedTotal) * 100).toFixed(1)))
        : 0;

  const activeChunks = useMemo(
    () =>
      chunks.filter(
        (c) => c.status === "downloading" || c.status === "hedging" || c.status === "failed",
      ),
    [chunks],
  );

  const completedCount = useMemo(
    () => chunks.filter((c) => c.status === "completed").length,
    [chunks],
  );

  return (
    <div class="idm-wrap">
      {/* Row 1: Classic IDM Overall Monochrome Progress Bar */}
      <div class="idm-overall-row">
        <div
          class="idm-overall-track"
          role="progressbar"
          aria-valuenow={overallPct}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <div class="idm-overall-fill" style={{ width: `${overallPct}%` }} />
          <div class="idm-overall-gloss" />
        </div>
        <span class="idm-overall-pct">{overallPct.toFixed(1)}%</span>
      </div>

      {/* Row 2: Classic IDM Continuous Multi-Segment File Map (0% -> 100%) */}
      <div class="idm-seg-section">
        <div class="idm-seg-header">
          <span class="idm-seg-label">
            多线程分段加速（已完成 {completedCount}/{chunks.length} 段 · {activeChunks.length} 条线程并发中）
          </span>
          {activeChunks.length > 0 && (
            <button
              type="button"
              class="idm-toggle-btn"
              onClick={() => setShowStreams((v) => !v)}
            >
              {showStreams ? "收起线程明细 ▲" : `查看线程明细 (${activeChunks.length}) ▼`}
            </button>
          )}
        </div>

        <div class="idm-seg-frame" role="img" aria-label="IDM 多段并发进度条">
          {chunks.map((chunk) => {
            const owner =
              chunk.completedProviderId || chunk.activeProviderId || chunk.plannedProviderId;
            const shade = shadeMap.get(owner) || "var(--mono-node-0)";
            const pct =
              chunk.length > 0
                ? Math.min(100, Math.round((chunk.bytesCompleted / chunk.length) * 100))
                : 0;
            const isDone = chunk.status === "completed";
            const isActive = chunk.status === "downloading" || chunk.status === "hedging";
            const isHedge = chunk.status === "hedging";
            const isFailed = chunk.status === "failed";
            const widthWeight =
              computedTotal > 0
                ? (chunk.length / computedTotal) * 100
                : 100 / Math.max(1, chunks.length);
            const cls = `idm-seg ${isDone ? "is-done" : isActive ? "is-active" : isFailed ? "is-failed" : "is-pending"} ${isHedge ? "is-hedging" : ""}`;
            const startMb = (chunk.offset / 1048576).toFixed(0);
            const endMb = ((chunk.offset + chunk.length) / 1048576).toFixed(0);
            const title = `分段 #${chunk.ordinal + 1} (${startMb}-${endMb} MiB) · ${
              isDone ? "已完成" : isHedge ? `智能提速 ${pct}%` : isActive ? `传输中 ${pct}%` : "等待中"
            }`;

            return (
              <div
                key={chunk.chunkId}
                class={cls}
                title={title}
                style={{
                  width: `${widthWeight}%`,
                  "--seg-color": shade,
                  "--seg-pct": `${isDone ? 100 : pct}%`,
                }}
              >
                <div class="idm-seg-fill">
                  {isActive && <span class="idm-seg-head" />}
                </div>
                {isActive && <span class="idm-seg-caret" />}
              </div>
            );
          })}
        </div>
      </div>

      {/* Row 3: Optional Classic IDM Active Threads Table (Zero backend VPS names) */}
      {showStreams && activeChunks.length > 0 && (
        <div class="idm-conn-panel">
          <table class="idm-conn-table">
            <thead>
              <tr>
                <th style={{ width: "92px" }}>加速通道</th>
                <th>文件区间</th>
                <th>已传输</th>
                <th style={{ width: "140px" }}>单路进度</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              {activeChunks.slice(0, 12).map((chunk, idx) => {
                const owner = chunk.activeProviderId || chunk.plannedProviderId;
                const shade = shadeMap.get(owner) || "var(--mono-node-0)";
                const pct =
                  chunk.length > 0
                    ? Math.min(100, Math.round((chunk.bytesCompleted / chunk.length) * 100))
                    : 0;
                const startMb = (chunk.offset / 1048576).toFixed(0);
                const endMb = ((chunk.offset + chunk.length) / 1048576).toFixed(0);
                const statusText =
                  chunk.status === "hedging"
                    ? "双路智能提速中…"
                    : chunk.status === "failed"
                      ? "自动重连中…"
                      : "高速传输中…";
                return (
                  <tr key={chunk.chunkId}>
                    <td class="idm-num">通道 #{idx + 1}</td>
                    <td class="idm-mono">
                      分段 {chunk.ordinal + 1} · {startMb}–{endMb} MiB
                    </td>
                    <td class="idm-mono">
                      {formatBytes(chunk.bytesCompleted)} / {formatBytes(chunk.length)}
                    </td>
                    <td>
                      <div class="idm-mini-track">
                        <div class="idm-mini-fill" style={{ width: `${pct}%`, background: shade }} />
                      </div>
                    </td>
                    <td class={`idm-status ${chunk.status === "hedging" ? "is-hedge" : ""}`}>
                      {statusText}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
