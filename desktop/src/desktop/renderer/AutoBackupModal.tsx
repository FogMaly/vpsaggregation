import { useState } from "preact/hooks";
import type {
  AutoBackupRule,
  AutoBackupRuleCreatePayload,
  AutoBackupScanResult,
  DriveFolderEntry,
  MeshDeviceItem,
} from "../../shared/types.js";
import { formatBytes } from "./LedStrip.js";

interface AutoBackupModalProps {
  rules: AutoBackupRule[];
  meshDevices: MeshDeviceItem[];
  defaultTargetDevice: MeshDeviceItem;
  folders: DriveFolderEntry[];
  onClose: () => void;
  onAddRule: (payload: AutoBackupRuleCreatePayload) => Promise<boolean>;
  onUpdateRule: (
    id: string,
    patch: Partial<
      Pick<
        AutoBackupRule,
        "label" | "targetNodeId" | "targetFolderId" | "intervalMinutes" | "enabled" | "ignoreHidden" | "maxFileSizeMb"
      >
    >,
  ) => Promise<void>;
  onDeleteRule: (id: string) => Promise<void>;
  onScanRule: (id: string, dryRun: boolean) => Promise<AutoBackupScanResult | null>;
  onToast: (tone: "ok" | "err" | "info", text: string) => void;
}

function formatDotTime(iso: string | null): string {
  if (!iso) return "尚未扫描";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16).replace("T", " ");
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${m}.${day} ${hh}:${mm}`;
}

export function AutoBackupModal({
  rules,
  meshDevices,
  defaultTargetDevice,
  folders,
  onClose,
  onAddRule,
  onUpdateRule,
  onDeleteRule,
  onScanRule,
  onToast,
}: AutoBackupModalProps) {
  const [localDir, setLocalDir] = useState("");
  const [label, setLabel] = useState("");
  const [targetNodeId, setTargetNodeId] = useState(defaultTargetDevice.nodeId);
  const [targetFolderId, setTargetFolderId] = useState<string>("__root__");
  const [intervalMinutes, setIntervalMinutes] = useState(30);
  const [ignoreHidden, setIgnoreHidden] = useState(true);
  // Explicitly OFF by default so nothing ever auto-uploads without user opt-in
  const [autoEnable, setAutoEnable] = useState(false);

  const [busyAdd, setBusyAdd] = useState(false);
  const [busyRuleId, setBusyRuleId] = useState<string | null>(null);
  const [dryRunMap, setDryRunMap] = useState<Record<string, AutoBackupScanResult>>({});

  const enabledCount = rules.filter((r) => r.enabled).length;

  const handlePickLocalDir = async () => {
    if (window.fognasDesktop.isBrowserPreview) {
      onToast("info", "浏览器预览模式可直接手动粘贴本地路径，或到 FogNAS 桌面窗口调用系统目录选择器");
      return;
    }
    const picked = await window.fognasDesktop.pickDirectory("选择要纳入自动备份的本机文件夹");
    if (!picked) return;
    setLocalDir(picked);
    if (!label.trim()) {
      const parts = picked.split(/[/\\]+/).filter(Boolean);
      setLabel(parts[parts.length - 1] || "");
    }
  };

  const handleCreate = async () => {
    const cleanDir = localDir.trim();
    if (!cleanDir) {
      onToast("err", "请先选择或填写本机目录路径");
      return;
    }
    setBusyAdd(true);
    try {
      const ok = await onAddRule({
        localDir: cleanDir,
        label: label.trim() || undefined,
        targetNodeId,
        targetFolderId: targetFolderId === "__root__" ? null : targetFolderId,
        intervalMinutes,
        enabled: autoEnable,
        ignoreHidden,
      });
      if (ok) {
        setLocalDir("");
        setLabel("");
        setAutoEnable(false);
      }
    } finally {
      setBusyAdd(false);
    }
  };

  const handleRunScan = async (rule: AutoBackupRule, dryRun: boolean) => {
    setBusyRuleId(rule.id);
    try {
      const res = await onScanRule(rule.id, dryRun);
      if (res && dryRun) {
        setDryRunMap((prev) => ({ ...prev, [rule.id]: res }));
      } else if (res && !dryRun) {
        setDryRunMap((prev) => {
          const copy = { ...prev };
          delete copy[rule.id];
          return copy;
        });
      }
    } finally {
      setBusyRuleId(null);
    }
  };

  return (
    <div class="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div class="home-modal dv-backup-modal" role="dialog" aria-modal="true" aria-label="自动备份管理">
        <div class="home-modal-head">
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
              <h2 class="home-title" style={{ fontSize: "16.5px" }}>文件夹自动备份</h2>
              <span class={`dv-backup-status-pill ${enabledCount > 0 ? "is-on" : ""}`}>
                {enabledCount > 0 ? `自动监听中 · ${enabledCount} 条规则` : "当前未启用自动监听（手动模式）"}
              </span>
            </div>
            <div class="home-sub">
              新添加的目录默认处于「暂停自动监听」状态；可先点「预检差异」预览增量，确认后再手动备份或按需开启定时同步。
            </div>
          </div>
          <button type="button" class="modal-close-btn" onClick={onClose}>✕</button>
        </div>

        {/* Add New Backup Rule Panel */}
        <div class="dv-backup-form-card">
          <div class="dv-backup-form-title">添加备份目录规则</div>
          <div class="dv-backup-dir-row">
            <input
              class="ui-input"
              placeholder="输入或选择本机文件夹路径，例如 D:\Photos 或 F:\同步\作品收集"
              value={localDir}
              onInput={(e) => {
                const v = (e.target as HTMLInputElement).value;
                setLocalDir(v);
                if (!label.trim()) {
                  const parts = v.split(/[/\\]+/).filter(Boolean);
                  if (parts.length > 0) setLabel(parts[parts.length - 1]);
                }
              }}
            />
            <button type="button" class="dv-pill-outline" onClick={() => void handlePickLocalDir()}>
              选择本机目录
            </button>
          </div>

          <div class="dv-backup-form-grid">
            <label class="field">
              <span>云盘目录名称</span>
              <input
                class="ui-input"
                placeholder="默认使用本地文件夹名"
                value={label}
                onInput={(e) => setLabel((e.target as HTMLInputElement).value)}
              />
            </label>

            <label class="field">
              <span>存入目标设备</span>
              <select
                class="ui-input"
                value={targetNodeId}
                onChange={(e) => setTargetNodeId((e.target as HTMLSelectElement).value)}
              >
                {meshDevices.map((d) => (
                  <option key={d.nodeId} value={d.nodeId}>
                    {d.name}{d.isDefaultTarget ? "（默认）" : ""}
                  </option>
                ))}
              </select>
            </label>

            <label class="field">
              <span>云盘归属父目录</span>
              <select
                class="ui-input"
                value={targetFolderId}
                onChange={(e) => setTargetFolderId((e.target as HTMLSelectElement).value)}
              >
                <option value="__root__">全部文件（根目录）</option>
                {folders.map((f) => (
                  <option key={f.id} value={f.id}>{f.name}</option>
                ))}
              </select>
            </label>

            <label class="field">
              <span>定时扫描周期（开启监听后生效）</span>
              <select
                class="ui-input"
                value={String(intervalMinutes)}
                onChange={(e) => setIntervalMinutes(Number((e.target as HTMLSelectElement).value))}
              >
                <option value="15">每 15 分钟</option>
                <option value="30">每 30 分钟</option>
                <option value="60">每 1 小时</option>
                <option value="360">每 6 小时</option>
                <option value="1440">每 24 小时</option>
              </select>
            </label>
          </div>

          <div class="dv-backup-form-foot">
            <div class="dv-backup-checks">
              <label class="home-check">
                <input
                  type="checkbox"
                  checked={ignoreHidden}
                  onChange={(e) => setIgnoreHidden((e.target as HTMLInputElement).checked)}
                />
                <span>忽略隐藏/临时文件</span>
              </label>
              <label class="home-check" title="建议保持关闭，先预检确认后再手动开启">
                <input
                  type="checkbox"
                  checked={autoEnable}
                  onChange={(e) => setAutoEnable((e.target as HTMLInputElement).checked)}
                />
                <span>添加后立即开启自动监听（默认关闭）</span>
              </label>
            </div>
            <button
              type="button"
              class="dv-btn-blue"
              disabled={busyAdd || !localDir.trim()}
              onClick={() => void handleCreate()}
            >
              {busyAdd ? "添加中…" : "+ 添加备份规则"}
            </button>
          </div>
        </div>

        {/* Configured Rules List */}
        <div class="dv-backup-list-wrap">
          <div class="dv-backup-list-head">
            <span>已配置的备份目录（{rules.length}）</span>
            <span class="cell-sub">增量指纹比对，未改动文件不会重复上传</span>
          </div>

          {rules.length === 0 ? (
            <div class="dv-backup-empty">
              暂无备份目录规则。你可以先添加常用目录（默认保持暂停，不会自动触发上传），随时按需「预检差异」或「立即备份」。
            </div>
          ) : (
            <div class="dv-backup-rules">
              {rules.map((rule) => {
                const preview = dryRunMap[rule.id];
                const isBusy = busyRuleId === rule.id;
                const parentFld = rule.targetFolderId ? folders.find((f) => f.id === rule.targetFolderId)?.name : null;
                return (
                  <div key={rule.id} class={`dv-backup-rule-card ${rule.enabled ? "is-enabled" : ""}`}>
                    <div class="dv-backup-rule-top">
                      <div style={{ minWidth: 0, flex: 1 }}>
                        <div class="dv-backup-rule-name">
                          <strong>{rule.label}</strong>
                          <span class={`dv-backup-state-chip ${rule.enabled ? "is-on" : ""}`}>
                            {rule.enabled ? `自动监听 · 每 ${rule.intervalMinutes} 分钟` : "已暂停（仅手动）"}
                          </span>
                        </div>
                        <div class="dv-backup-rule-path" title={rule.localDir}>
                          {rule.localDir} → {rule.targetLabel}
                          {parentFld ? ` / ${parentFld}` : ""} / {rule.label}
                        </div>
                        <div class="dv-backup-rule-meta">
                          已登记 {rule.syncedFilesCount} 个文件 · 累计上传 {rule.totalBackedUpCount} 个 · 上次扫描：{formatDotTime(rule.lastScanAt)}
                          {rule.lastError && <span style={{ color: "var(--st-err)", marginLeft: "8px" }}>错误：{rule.lastError}</span>}
                        </div>
                      </div>

                      <div class="dv-backup-rule-actions">
                        <button
                          type="button"
                          class="btn-ghost-xs"
                          disabled={isBusy}
                          title="只扫描对比变更，不触发上传"
                          onClick={() => void handleRunScan(rule, true)}
                        >
                          {isBusy ? "扫描中…" : "预检差异"}
                        </button>
                        <button
                          type="button"
                          class="btn-primary-sm"
                          disabled={isBusy}
                          title="手动立即上传新增或修改的文件"
                          onClick={() => void handleRunScan(rule, false)}
                        >
                          立即备份
                        </button>
                        <button
                          type="button"
                          class={`btn-ghost-xs ${rule.enabled ? "is-active-toggle" : ""}`}
                          onClick={() => void onUpdateRule(rule.id, { enabled: !rule.enabled })}
                        >
                          {rule.enabled ? "暂停自动" : "开启自动"}
                        </button>
                        <button
                          type="button"
                          class="dv-hover-act-btn is-danger"
                          title="删除此规则（不删除任何本地或云端文件）"
                          onClick={() => void onDeleteRule(rule.id)}
                        >
                          <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
                            <path d="M3 6h18M8 6V4h8v2m-9 0l1 14h8l1-14" stroke-linecap="round" stroke-linejoin="round" />
                          </svg>
                        </button>
                      </div>
                    </div>

                    {preview && (
                      <div class="dv-backup-preview-box">
                        <div class="dv-backup-preview-head">
                          <span>
                            预检结果（未上传）：发现 <strong>{preview.pendingCount}</strong> 个待备份文件（{formatBytes(preview.pendingBytes)}）· 未变更 {preview.unchangedCount} 个 · 忽略 {preview.skippedCount} 个
                          </span>
                          <button
                            type="button"
                            class="inline-link"
                            onClick={() =>
                              setDryRunMap((prev) => {
                                const c = { ...prev };
                                delete c[rule.id];
                                return c;
                              })
                            }
                          >
                            收起
                          </button>
                        </div>
                        {preview.sampleFiles.length > 0 && (
                          <div class="dv-backup-samples">
                            {preview.sampleFiles.map((s) => (
                              <code key={s} class="dv-backup-sample-tag">{s}</code>
                            ))}
                            {preview.pendingCount > preview.sampleFiles.length && (
                              <span class="cell-sub">…等共 {preview.pendingCount} 个文件</span>
                            )}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
