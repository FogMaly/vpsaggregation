import { useMemo, useState } from "preact/hooks";
import type {
  ActiveTransferSnapshot,
  CloudAddProbeItem,
  CloudAddStartPayload,
  CloudAddStartResult,
  CompletedTransferRecord,
  DriveFolderEntry,
  MeshDeviceItem,
} from "../../shared/types.js";
import { formatBytes, formatEta } from "./LedStrip.js";

interface CloudAddModalProps {
  meshDevices: MeshDeviceItem[];
  defaultTargetDevice: MeshDeviceItem;
  initialTargetNodeId: string;
  folders: DriveFolderEntry[];
  initialFolderId: string | null;
  activeTransfers: ActiveTransferSnapshot[];
  history: CompletedTransferRecord[];
  onClose: () => void;
  onProbeUrls: (urls: string[]) => Promise<CloudAddProbeItem[] | null>;
  onStartCloudAdd: (payload: CloudAddStartPayload) => Promise<CloudAddStartResult | null>;
  onCancelTransfer: (planId: string) => void;
  onNavigateTransfers: () => void;
  onToast: (tone: "ok" | "err" | "info", text: string) => void;
}

interface EditableProbeRow extends CloudAddProbeItem {
  selected: boolean;
  customFileName: string;
}

function parseRawUrls(raw: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const line of raw.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || seen.has(trimmed)) continue;
    seen.add(trimmed);
    out.push(trimmed);
  }
  return out;
}

function safeHostLabel(urlStr?: string): string {
  if (!urlStr) return "";
  try {
    return new URL(urlStr).host;
  } catch {
    return urlStr.slice(0, 42);
  }
}

export function CloudAddModal({
  meshDevices,
  defaultTargetDevice,
  initialTargetNodeId,
  folders,
  initialFolderId,
  activeTransfers,
  history,
  onClose,
  onProbeUrls,
  onStartCloudAdd,
  onCancelTransfer,
  onNavigateTransfers,
  onToast,
}: CloudAddModalProps) {
  const [rawText, setRawText] = useState("");
  const [targetNodeId, setTargetNodeId] = useState(initialTargetNodeId || defaultTargetDevice.nodeId);
  const [targetFolderId, setTargetFolderId] = useState<string>(initialFolderId || "__root__");
  const [keepLocalCopy, setKeepLocalCopy] = useState(false);

  const [probing, setProbing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [probeRows, setProbeRows] = useState<EditableProbeRow[]>([]);

  const parsedUrls = useMemo(() => parseRawUrls(rawText), [rawText]);

  const activeCloudJobs = useMemo(
    () => activeTransfers.filter((t) => Boolean(t.sourceUrl)),
    [activeTransfers],
  );
  const recentCloudHistory = useMemo(
    () => history.filter((h) => Boolean(h.sourceUrl)).slice(0, 4),
    [history],
  );

  const selectedProbeRows = useMemo(
    () => probeRows.filter((row) => row.selected),
    [probeRows],
  );

  const handlePasteClipboard = async () => {
    try {
      const text = await Promise.resolve(window.fognasDesktop.readClipboard());
      const trimmed = String(text || "").trim();
      if (!trimmed) {
        onToast("info", "剪贴板中暂无可粘贴的链接文本");
        return;
      }
      setRawText((prev) => (prev.trim() ? `${prev.trim()}\n${trimmed}` : trimmed));
      setProbeRows([]);
    } catch {
      onToast("info", "请直接在输入框内按 Ctrl+V / Cmd+V 粘贴链接");
    }
  };

  const handleProbe = async () => {
    if (parsedUrls.length === 0) {
      onToast("err", "请先输入至少一条 HTTP / HTTPS 直链");
      return;
    }
    setProbing(true);
    try {
      const items = await onProbeUrls(parsedUrls);
      if (!items) return;
      setProbeRows(
        items.map((item) => ({
          ...item,
          selected: item.ok && !item.isHtmlWarning,
          customFileName: item.fileName,
        })),
      );
      const okCount = items.filter((i) => i.ok).length;
      const htmlCount = items.filter((i) => i.isHtmlWarning).length;
      if (okCount === 0) {
        onToast("err", `预检完成：${items.length} 条链接均不可直接拉取，请检查地址或权限`);
      } else if (htmlCount > 0) {
        onToast("info", `预检完成：${okCount} 条可达（其中 ${htmlCount} 条为 HTML 网页，默认未勾选）`);
      } else {
        onToast("ok", `预检通过：已识别 ${okCount} 个可拉取文件，可确认文件名后入库`);
      }
    } finally {
      setProbing(false);
    }
  };

  const handleSubmit = async () => {
    const itemsToSubmit =
      probeRows.length > 0
        ? selectedProbeRows.map((row) => ({
            url: row.finalUrl || row.url,
            fileName: row.customFileName.trim() || row.fileName || undefined,
          }))
        : parsedUrls.map((url) => ({ url }));

    if (itemsToSubmit.length === 0) {
      onToast("err", probeRows.length > 0 ? "请至少勾选一条要拉取的链接" : "请先输入至少一条 HTTP / HTTPS 直链");
      return;
    }

    setSubmitting(true);
    try {
      const res = await onStartCloudAdd({
        items: itemsToSubmit,
        targetNodeId,
        targetFolderId: targetFolderId === "__root__" ? null : targetFolderId,
        keepLocalCopy,
      });
      if (res) {
        setRawText("");
        setProbeRows([]);
        onClose();
      }
    } finally {
      setSubmitting(false);
    }
  };

  const submitCount = probeRows.length > 0 ? selectedProbeRows.length : parsedUrls.length;

  return (
    <div
      class="modal-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div class="home-modal dv-cloudadd-modal" role="dialog" aria-modal="true" aria-label="云添加（离线 URL 拉取）">
        <div class="home-modal-head">
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
              <h2 class="home-title" style={{ fontSize: "16.5px" }}>云添加（离线 URL 拉取）</h2>
              <span class="dv-backup-status-pill is-on">
                HTTP / HTTPS 直链拉取 → 多路入库 NAS
              </span>
            </div>
            <div class="home-sub">
              粘贴直链后可先「解析预检」确认文件名与大小，拉取完成后将自动通过多通道加速存入目标设备并归入指定目录。
            </div>
          </div>
          <button type="button" class="modal-close-btn" onClick={onClose}>
            ✕
          </button>
        </div>

        {/* URL Input Panel */}
        <div class="dv-backup-form-card">
          <div class="dv-cloudadd-input-head">
            <span class="dv-backup-form-title">下载链接（支持每行一条，最多 20 条）</span>
            <div class="dv-cloudadd-input-tools">
              <button type="button" class="btn-ghost-xs" onClick={() => void handlePasteClipboard()}>
                粘贴剪贴板
              </button>
              {rawText.trim() && (
                <button
                  type="button"
                  class="btn-ghost-xs"
                  onClick={() => {
                    setRawText("");
                    setProbeRows([]);
                  }}
                >
                  清空
                </button>
              )}
              <button
                type="button"
                class="btn-ghost-xs"
                disabled={probing || parsedUrls.length === 0}
                onClick={() => void handleProbe()}
              >
                {probing ? "解析中…" : `解析预检${parsedUrls.length > 0 ? ` (${parsedUrls.length})` : ""}`}
              </button>
            </div>
          </div>

          <textarea
            class="ui-input dv-cloudadd-textarea"
            rows={4}
            placeholder={"https://example.com/archive/dataset.zip\nhttps://cdn.example.org/videos/demo.mp4"}
            value={rawText}
            onInput={(e) => {
              setRawText((e.target as HTMLTextAreaElement).value);
              if (probeRows.length > 0) setProbeRows([]);
            }}
          />

          {/* Destination & Folder Options */}
          <div class="dv-backup-form-grid">
            <div class="form-field">
              <label>存入目标设备</label>
              <select
                class="ui-input"
                value={targetNodeId}
                onChange={(e) => setTargetNodeId((e.target as HTMLSelectElement).value)}
              >
                {meshDevices.map((d) => (
                  <option key={d.nodeId} value={d.nodeId}>
                    {d.name}
                    {d.isDefaultTarget ? "（默认）" : ""}
                  </option>
                ))}
              </select>
            </div>

            <div class="form-field">
              <label>归入云盘文件夹</label>
              <select
                class="ui-input"
                value={targetFolderId}
                onChange={(e) => setTargetFolderId((e.target as HTMLSelectElement).value)}
              >
                <option value="__root__">全部文件根目录</option>
                {folders.map((f) => (
                  <option key={f.id} value={f.id}>
                    {f.name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div class="dv-backup-form-foot">
            <label class="toggle-line" style={{ fontSize: "12.5px" }}>
              <input
                type="checkbox"
                checked={keepLocalCopy}
                onChange={(e) => setKeepLocalCopy((e.target as HTMLInputElement).checked)}
              />
              <span>同时在「本机下载目录」保留一份副本（默认关闭，入库后自动清理临时缓存）</span>
            </label>

            <button
              type="button"
              class="dv-btn-blue"
              disabled={submitting || submitCount === 0}
              onClick={() => void handleSubmit()}
            >
              {submitting
                ? "正在提交…"
                : submitCount > 0
                  ? `开始拉取并存入 NAS (${submitCount})`
                  : "开始拉取并存入 NAS"}
            </button>
          </div>
        </div>

        {/* Probe Preview Results */}
        {probeRows.length > 0 && (
          <div class="dv-backup-list-wrap">
            <div class="dv-backup-list-head">
              <span>
                链接预检结果（已选 {selectedProbeRows.length} / {probeRows.length}）
              </span>
              <span class="cell-sub">仅探测响应头，尚未下载正文</span>
            </div>

            <div class="dv-cloudadd-probe-list">
              {probeRows.map((row, idx) => (
                <div
                  key={`${row.url}_${idx}`}
                  class={`dv-cloudadd-probe-row ${!row.ok ? "is-err" : row.isHtmlWarning ? "is-warn" : "is-ok"}`}
                >
                  <label class="dv-checkbox-wrap" style={{ opacity: 1 }}>
                    <input
                      type="checkbox"
                      checked={row.selected}
                      disabled={!row.ok}
                      onChange={(e) => {
                        const checked = (e.target as HTMLInputElement).checked;
                        setProbeRows((prev) =>
                          prev.map((item, i) => (i === idx ? { ...item, selected: checked } : item)),
                        );
                      }}
                    />
                  </label>

                  <div class="dv-cloudadd-probe-main">
                    <div class="dv-cloudadd-probe-top">
                      <input
                        class="ui-input dv-cloudadd-name-input"
                        value={row.customFileName}
                        disabled={!row.ok}
                        aria-label="保存文件名"
                        placeholder="保存文件名"
                        onInput={(e) => {
                          const val = (e.target as HTMLInputElement).value;
                          setProbeRows((prev) =>
                            prev.map((item, i) => (i === idx ? { ...item, customFileName: val } : item)),
                          );
                        }}
                      />
                      <span
                        class={`dv-cloudadd-badge ${!row.ok ? "is-err" : row.isHtmlWarning ? "is-warn" : "is-ok"}`}
                      >
                        {!row.ok
                          ? row.statusCode
                            ? `HTTP ${row.statusCode}`
                            : "不可达"
                          : row.isHtmlWarning
                            ? "疑似网页 HTML"
                            : "可直链拉取"}
                      </span>
                    </div>

                    <div class="dv-cloudadd-probe-meta">
                      <span>{row.sizeBytes !== null ? formatBytes(row.sizeBytes) : "大小未知（流式）"}</span>
                      {row.contentType && <span>· {row.contentType.split(";")[0]}</span>}
                      {row.supportsRange && <span>· 支持断点范围</span>}
                      <span class="dv-cloudadd-url-mini" title={row.finalUrl || row.url}>
                        · {safeHostLabel(row.finalUrl || row.url)}
                      </span>
                    </div>

                    {row.error && <div class="dv-cloudadd-probe-err">{row.error}</div>}
                    {row.ok && row.isHtmlWarning && (
                      <div class="dv-cloudadd-probe-warn">
                        该链接返回的是网页（text/html），可能是登录页或跳转页；如确认要保存请手动勾选。
                      </div>
                    )}
                  </div>

                  <button
                    type="button"
                    class="btn-ghost-xs"
                    title="移除该条目"
                    onClick={() => setProbeRows((prev) => prev.filter((_, i) => i !== idx))}
                  >
                    ✕
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Active & Recent Cloud-Add Tasks */}
        {(activeCloudJobs.length > 0 || recentCloudHistory.length > 0) && (
          <div class="dv-backup-list-wrap">
            <div class="dv-backup-list-head">
              <span>最近云添加任务</span>
              <button
                type="button"
                class="inline-link"
                onClick={() => {
                  onClose();
                  onNavigateTransfers();
                }}
              >
                前往传输队列 →
              </button>
            </div>

            <div class="dv-cloudadd-recent-list">
              {activeCloudJobs.map((job) => (
                <div key={job.planId} class="dv-cloudadd-recent-row">
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div class="dv-cloudadd-recent-name">
                      <span class="live-tag" style={{ marginRight: "6px" }}>
                        {job.status === "fetching_url"
                          ? "拉取直链中"
                          : job.status === "queued"
                            ? "排队中"
                            : "存入 NAS 中"}
                      </span>
                      {job.fileName}
                    </div>
                    <div class="dv-cloudadd-recent-meta">
                      {job.speedMbps.toFixed(1)} Mbps · {job.progressPct.toFixed(1)}% · 剩余 {formatEta(job.etaSeconds)} ·{" "}
                      {safeHostLabel(job.sourceUrl)}
                    </div>
                  </div>
                  <button
                    type="button"
                    class="btn-danger-ghost"
                    onClick={() => onCancelTransfer(job.planId)}
                  >
                    中止
                  </button>
                </div>
              ))}

              {recentCloudHistory.map((item) => (
                <div key={item.planId} class="dv-cloudadd-recent-row">
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div class="dv-cloudadd-recent-name">{item.fileName}</div>
                    <div class="dv-cloudadd-recent-meta">
                      {item.sizeBytes > 0 ? `${formatBytes(item.sizeBytes)} · ` : ""}
                      {safeHostLabel(item.sourceUrl)}
                      {item.targetLabel ? ` → ${item.targetLabel}` : ""}
                      {item.errorMessage ? ` · ${item.errorMessage}` : ""}
                    </div>
                  </div>
                  <span
                    class={`mini-badge tone-${item.status === "completed" ? "ok" : item.status === "cancelled" ? "idle" : "err"}`}
                  >
                    {item.status === "completed" ? "已入库" : item.status === "cancelled" ? "已中止" : "失败"}
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
