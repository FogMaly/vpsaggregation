import { useState } from "preact/hooks";
import type { DriveFileItem, DriveFolderEntry, TrashedFileMeta } from "../../shared/types.js";
import { DriveItemIcon, describeFileType, inferDriveVisualKind } from "./DriveIcons.js";

function formatDotDate(iso: string): string {
  if (!iso) return "--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) {
    return iso.slice(0, 16).replace("T", " ").replace(/-/g, ".");
  }
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${y}.${m}.${day} ${hh}:${mm}`;
}

function formatSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "--";
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return idx === 0 ? `${value} B` : `${value.toFixed(2)} ${units[idx]}`;
}

function getFileKey(file: DriveFileItem): string {
  return file.contentHash || file.fileName;
}

/* ==================== RECYCLE BIN VIEW (回收站) ==================== */
interface RecycleBinViewProps {
  files: DriveFileItem[];
  trashedMap: Record<string, TrashedFileMeta>;
  purgedCount: number;
  folderById: Map<string, DriveFolderEntry>;
  getDisplayName: (file: DriveFileItem) => string;
  onRestore: (fileKeys: string[]) => void;
  onPurge: (fileKeys: string[]) => void;
  onRestoreAllPurged: () => void;
}

export function RecycleBinView({
  files,
  trashedMap,
  purgedCount,
  folderById,
  getDisplayName,
  onRestore,
  onPurge,
  onRestoreAllPurged,
}: RecycleBinViewProps) {
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [confirmEmptyOpen, setConfirmEmptyOpen] = useState(false);

  const allKeys = files.map(getFileKey);
  const allChecked = allKeys.length > 0 && allKeys.every((k) => selected.has(k));

  const toggleAll = () => {
    if (allChecked) setSelected(new Set());
    else setSelected(new Set(allKeys));
  };

  const toggleOne = (key: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const selectedKeys = allKeys.filter((k) => selected.has(k));

  return (
    <div class="dv-special-stage">
      <div class="dv-special-banner">
        <div class="dv-special-banner-left">
          <span class="dv-special-badge is-trash">
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M3 6h18M8 6V4h8v2m-9 0l1 14h8l1-14" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            回收站
          </span>
          <span class="dv-special-desc">
            移入回收站的文件已从云盘主列表与搜索中隐藏，可随时还原到原目录；彻底清除仅从云盘索引隐藏，不影响群晖 NAS 物理备份。
          </span>
        </div>

        <div class="dv-special-actions">
          {selectedKeys.length > 0 ? (
            <>
              <button
                type="button"
                class="dv-btn-blue"
                onClick={() => {
                  onRestore(selectedKeys);
                  setSelected(new Set());
                }}
              >
                还原选中 ({selectedKeys.length})
              </button>
              <button
                type="button"
                class="dv-pill-outline is-danger"
                onClick={() => {
                  onPurge(selectedKeys);
                  setSelected(new Set());
                }}
              >
                彻底清除 ({selectedKeys.length})
              </button>
              <button type="button" class="dv-pill-outline" onClick={() => setSelected(new Set())}>
                取消选择
              </button>
            </>
          ) : (
            <>
              {files.length > 0 && (
                <>
                  <button
                    type="button"
                    class="dv-pill-outline"
                    onClick={() => {
                      onRestore(allKeys);
                      setSelected(new Set());
                    }}
                  >
                    全部还原
                  </button>
                  <button
                    type="button"
                    class="dv-pill-outline is-danger"
                    onClick={() => setConfirmEmptyOpen(true)}
                  >
                    清空回收站
                  </button>
                </>
              )}
            </>
          )}
        </div>
      </div>

      {files.length === 0 ? (
        <div class="dv-empty-state">
          <div class="dv-special-emblem">
            <svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="1.8">
              <path d="M3 6h18M8 6V4h8v2m-9 0l1 14h8l1-14" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </div>
          <div class="dv-empty-title">回收站为空</div>
          <div class="dv-empty-sub">在云盘列表中右键文件或按 Delete 键即可将不需要展示的文件移入此处</div>
          {purgedCount > 0 && (
            <button type="button" class="dv-pill-outline" style={{ marginTop: "6px" }} onClick={onRestoreAllPurged}>
              恢复已彻底隐藏的 {purgedCount} 项记录
            </button>
          )}
        </div>
      ) : (
        <div class="dv-list-wrap">
          <div class="dv-table-head">
            <div class="dv-col-name">
              <label class="dv-checkbox-wrap">
                <input type="checkbox" checked={allChecked} onChange={toggleAll} aria-label="全选回收站" />
              </label>
              <span>文件名</span>
              <span class="dv-loaded-count">共 {files.length} 项</span>
            </div>
            <div class="dv-col-size">大小</div>
            <div class="dv-col-type">原目录</div>
            <div class="dv-col-time">移入时间</div>
          </div>

          <div class="dv-table-body">
            {files.map((file) => {
              const key = getFileKey(file);
              const meta = trashedMap[key];
              const originFolder = meta?.previousFolderId ? folderById.get(meta.previousFolderId)?.name : null;
              const checked = selected.has(key);
              const displayName = getDisplayName(file);
              return (
                <div
                  key={key}
                  class={`dv-row ${checked ? "is-selected" : ""}`}
                  onClick={() => toggleOne(key)}
                >
                  <div class="dv-col-name">
                    <label class="dv-checkbox-wrap" onClick={(e) => e.stopPropagation()}>
                      <input type="checkbox" checked={checked} onChange={() => toggleOne(key)} aria-label={`选择 ${displayName}`} />
                    </label>
                    <span class="dv-row-icon">
                      <DriveItemIcon kind={inferDriveVisualKind(file.fileName)} size={32} />
                    </span>
                    <span class="dv-row-name-text" title={displayName}>{displayName}</span>

                    <div class="dv-row-hover-actions" onClick={(e) => e.stopPropagation()}>
                      <button
                        type="button"
                        class="btn-ghost-xs"
                        onClick={() => onRestore([key])}
                      >
                        还原
                      </button>
                      <button
                        type="button"
                        class="dv-hover-act-btn is-danger"
                        title="从目录彻底清除"
                        onClick={() => onPurge([key])}
                      >
                        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9">
                          <path d="M18 6L6 18M6 6l12 12" stroke-linecap="round" />
                        </svg>
                      </button>
                    </div>
                  </div>
                  <div class="dv-col-size dv-muted-cell">{formatSize(file.sizeBytes)}</div>
                  <div class="dv-col-type dv-muted-cell">{originFolder || "全部文件"}</div>
                  <div class="dv-col-time dv-muted-cell">{formatDotDate(meta?.trashedAt || file.updatedAt)}</div>
                </div>
              );
            })}
          </div>

          {purgedCount > 0 && (
            <div class="dv-purged-foot">
              <span>另有 {purgedCount} 项已彻底清除隐藏（未影响 NAS 物理备份）</span>
              <button type="button" class="inline-link" onClick={onRestoreAllPurged}>
                恢复已隐藏记录
              </button>
            </div>
          )}
        </div>
      )}

      {confirmEmptyOpen && (
        <div class="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) setConfirmEmptyOpen(false); }}>
          <div class="home-modal" style={{ maxWidth: "420px" }} role="dialog" aria-modal="true" aria-label="确认清空回收站">
            <div class="home-modal-head">
              <div>
                <h2 class="home-title" style={{ fontSize: "16px" }}>清空回收站</h2>
                <div class="home-sub">将从云盘列表彻底清除当前 {files.length} 个项目（群晖 NAS 物理备份不会被删除）。</div>
              </div>
              <button type="button" class="modal-close-btn" onClick={() => setConfirmEmptyOpen(false)}>✕</button>
            </div>
            <div class="form-actions">
              <button type="button" class="dv-pill-outline" onClick={() => setConfirmEmptyOpen(false)}>取消</button>
              <button
                type="button"
                class="dv-btn-blue is-danger-solid"
                onClick={() => {
                  onPurge(allKeys);
                  setSelected(new Set());
                  setConfirmEmptyOpen(false);
                }}
              >
                确认清空
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

/* ==================== LOCKED PRIVATE VAULT VIEW (隐藏空间) ==================== */
interface PrivateVaultViewProps {
  files: DriveFileItem[];
  hasPasscode: boolean;
  unlocked: boolean;
  dispatchingHash: string;
  getDisplayName: (file: DriveFileItem) => string;
  onSetupPasscode: (passcode: string, currentPasscode?: string) => Promise<boolean>;
  onVerifyPasscode: (passcode: string) => Promise<boolean>;
  onUnlockSuccess: () => void;
  onLockNow: () => void;
  onOpenFileDetail: (fileKey: string) => void;
  onDownloadFile: (file: DriveFileItem) => void;
  onSendFile: (file: DriveFileItem) => void;
  onRemoveFromVault: (fileKeys: string[]) => void;
  onMoveToTrash: (fileKeys: string[]) => void;
}

export function PrivateVaultView({
  files,
  hasPasscode,
  unlocked,
  dispatchingHash,
  getDisplayName,
  onSetupPasscode,
  onVerifyPasscode,
  onUnlockSuccess,
  onLockNow,
  onOpenFileDetail,
  onDownloadFile,
  onSendFile,
  onRemoveFromVault,
  onMoveToTrash,
}: PrivateVaultViewProps) {
  const [passInput, setPassInput] = useState("");
  const [confirmInput, setConfirmInput] = useState("");
  const [formErr, setFormErr] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const [changeModalOpen, setChangeModalOpen] = useState(false);
  const [curPass, setCurPass] = useState("");
  const [newPass, setNewPass] = useState("");
  const [newPassConfirm, setNewPassConfirm] = useState("");

  const [selected, setSelected] = useState<Set<string>>(new Set());

  const handleInitialSetup = async () => {
    setFormErr("");
    if (passInput.trim().length < 4) {
      setFormErr("口令至少需要 4 位字符");
      return;
    }
    if (passInput !== confirmInput) {
      setFormErr("两次输入的口令不一致");
      return;
    }
    setSubmitting(true);
    try {
      const ok = await onSetupPasscode(passInput.trim());
      if (ok) {
        setPassInput("");
        setConfirmInput("");
        onUnlockSuccess();
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleUnlock = async () => {
    setFormErr("");
    if (!passInput.trim()) {
      setFormErr("请输入隐藏空间口令");
      return;
    }
    setSubmitting(true);
    try {
      const ok = await onVerifyPasscode(passInput.trim());
      if (ok) {
        setPassInput("");
        onUnlockSuccess();
      } else {
        setFormErr("口令验证未通过，请重试");
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleChangePasscode = async () => {
    setFormErr("");
    if (newPass.trim().length < 4) {
      setFormErr("新口令至少 4 位");
      return;
    }
    if (newPass !== newPassConfirm) {
      setFormErr("两次输入的新口令不一致");
      return;
    }
    setSubmitting(true);
    try {
      const ok = await onSetupPasscode(newPass.trim(), curPass.trim());
      if (ok) {
        setCurPass("");
        setNewPass("");
        setNewPassConfirm("");
        setChangeModalOpen(false);
      }
    } finally {
      setSubmitting(false);
    }
  };

  if (!hasPasscode) {
    return (
      <div class="dv-vault-gate">
        <div class="dv-vault-card">
          <div class="dv-vault-shield">
            <svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="1.9">
              <path d="M12 3l7 3v6c0 4.5-3 7.8-7 9-4-1.2-7-4.5-7-9V6l7-3z" stroke-linejoin="round" />
              <rect x="9" y="11" width="6" height="5" rx="1.2" />
              <path d="M10.2 11V9.5a1.8 1.8 0 0 1 3.6 0V11" />
            </svg>
          </div>
          <h2 class="dv-vault-title">开启 FogNAS 隐藏空间</h2>
          <p class="dv-vault-desc">
            移入隐藏空间的私密文件将从云盘主目录、最近文件、全局搜索和首页快照中完全隐身；独立口令采用本地 <code>scrypt</code> 加盐哈希保护。
          </p>
          <div class="dv-vault-form">
            <input
              type="password"
              class="ui-input"
              placeholder="设置隐藏空间口令（4~32 位）"
              value={passInput}
              onInput={(e) => setPassInput((e.target as HTMLInputElement).value)}
            />
            <input
              type="password"
              class="ui-input"
              placeholder="再次确认口令"
              value={confirmInput}
              onInput={(e) => setConfirmInput((e.target as HTMLInputElement).value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") void handleInitialSetup();
              }}
            />
            {formErr && <div class="dv-vault-err">{formErr}</div>}
            <button
              type="button"
              class="dv-btn-blue"
              style={{ justifyContent: "center", width: "100%", height: "38px" }}
              disabled={submitting}
              onClick={() => void handleInitialSetup()}
            >
              {submitting ? "正在安全开启…" : "设置口令并开启隐藏空间"}
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (!unlocked) {
    return (
      <div class="dv-vault-gate">
        <div class="dv-vault-card">
          <div class="dv-vault-shield is-locked">
            <svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="1.9">
              <rect x="5" y="11" width="14" height="10" rx="2.5" />
              <path d="M8 11V7.5a4 4 0 0 1 8 0V11" stroke-linecap="round" />
              <circle cx="12" cy="16" r="1.3" fill="currentColor" />
            </svg>
          </div>
          <h2 class="dv-vault-title">隐藏空间已锁定</h2>
          <p class="dv-vault-desc">
            {files.length > 0
              ? `当前保护着 ${files.length} 个私密文件，请输入独立口令解锁查看。`
              : "请输入隐藏空间独立口令以进入管理。"}
          </p>
          <div class="dv-vault-form">
            <input
              type="password"
              class="ui-input"
              placeholder="输入隐藏空间口令…"
              value={passInput}
              autoFocus
              onInput={(e) => setPassInput((e.target as HTMLInputElement).value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") void handleUnlock();
              }}
            />
            {formErr && <div class="dv-vault-err">{formErr}</div>}
            <button
              type="button"
              class="dv-btn-blue"
              style={{ justifyContent: "center", width: "100%", height: "38px" }}
              disabled={submitting}
              onClick={() => void handleUnlock()}
            >
              {submitting ? "校验口令中…" : "解锁隐藏空间"}
            </button>
          </div>
        </div>
      </div>
    );
  }

  const allKeys = files.map(getFileKey);
  const allChecked = allKeys.length > 0 && allKeys.every((k) => selected.has(k));
  const selectedKeys = allKeys.filter((k) => selected.has(k));

  return (
    <div class="dv-special-stage">
      <div class="dv-special-banner is-vault-open">
        <div class="dv-special-banner-left">
          <span class="dv-special-badge is-vault">
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
              <rect x="5" y="11" width="14" height="10" rx="2" />
              <path d="M8 11V7a4 4 0 0 1 7.6-1.6" stroke-linecap="round" />
            </svg>
            隐藏空间已解锁
          </span>
          <span class="dv-special-desc">
            此处文件在常规目录与全局搜索中均不可见；离开前可点击右侧「立即锁定」。
          </span>
        </div>

        <div class="dv-special-actions">
          {selectedKeys.length > 0 && (
            <>
              <button
                type="button"
                class="dv-pill-outline"
                onClick={() => {
                  onRemoveFromVault(selectedKeys);
                  setSelected(new Set());
                }}
              >
                移出隐藏空间 ({selectedKeys.length})
              </button>
              <button
                type="button"
                class="dv-pill-outline is-danger"
                onClick={() => {
                  onMoveToTrash(selectedKeys);
                  setSelected(new Set());
                }}
              >
                移入回收站 ({selectedKeys.length})
              </button>
            </>
          )}
          <button
            type="button"
            class="dv-pill-outline"
            onClick={() => {
              setFormErr("");
              setCurPass("");
              setNewPass("");
              setNewPassConfirm("");
              setChangeModalOpen(true);
            }}
          >
            修改口令
          </button>
          <button type="button" class="dv-btn-blue" onClick={onLockNow}>
            立即锁定
          </button>
        </div>
      </div>

      {files.length === 0 ? (
        <div class="dv-empty-state">
          <div class="dv-special-emblem">
            <svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="1.8">
              <path d="M12 3l7 3v6c0 4.5-3 7.8-7 9-4-1.2-7-4.5-7-9V6l7-3z" stroke-linejoin="round" />
            </svg>
          </div>
          <div class="dv-empty-title">隐藏空间暂无文件</div>
          <div class="dv-empty-sub">在云盘列表中右键任意文件选择「移入隐藏空间」，即可将其安全隐藏到此处</div>
        </div>
      ) : (
        <div class="dv-list-wrap">
          <div class="dv-table-head">
            <div class="dv-col-name">
              <label class="dv-checkbox-wrap">
                <input
                  type="checkbox"
                  checked={allChecked}
                  onChange={() => setSelected(allChecked ? new Set() : new Set(allKeys))}
                  aria-label="全选隐藏文件"
                />
              </label>
              <span>文件名</span>
              <span class="dv-loaded-count">共 {files.length} 个私密文件</span>
            </div>
            <div class="dv-col-size">大小</div>
            <div class="dv-col-type">类型</div>
            <div class="dv-col-time">修改时间</div>
          </div>

          <div class="dv-table-body">
            {files.map((file) => {
              const key = getFileKey(file);
              const displayName = getDisplayName(file);
              const checked = selected.has(key);
              return (
                <div
                  key={key}
                  class={`dv-row ${checked ? "is-selected" : ""}`}
                  onClick={() => onOpenFileDetail(key)}
                >
                  <div class="dv-col-name">
                    <label class="dv-checkbox-wrap" onClick={(e) => e.stopPropagation()}>
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() =>
                          setSelected((prev) => {
                            const next = new Set(prev);
                            if (next.has(key)) next.delete(key);
                            else next.add(key);
                            return next;
                          })
                        }
                        aria-label={`选择 ${displayName}`}
                      />
                    </label>
                    <span class="dv-row-icon">
                      <DriveItemIcon kind={inferDriveVisualKind(file.fileName)} size={32} />
                    </span>
                    <span class="dv-row-name-text" title={displayName}>{displayName}</span>

                    <div class="dv-row-hover-actions" onClick={(e) => e.stopPropagation()}>
                      <button
                        type="button"
                        class="btn-ghost-xs"
                        onClick={() => onRemoveFromVault([key])}
                      >
                        移出
                      </button>
                      <button
                        type="button"
                        class="dv-hover-act-btn"
                        title="互传给互联设备"
                        disabled={file.available === false}
                        onClick={() => onSendFile(file)}
                      >
                        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9">
                          <circle cx="18" cy="5" r="2.7" />
                          <circle cx="6" cy="12" r="2.7" />
                          <circle cx="18" cy="19" r="2.7" />
                          <path d="M8.5 13.4l7 4.2M15.5 6.4l-7 4.2" />
                        </svg>
                      </button>
                      <button
                        type="button"
                        class="dv-hover-act-btn"
                        title="高速下载到本机"
                        disabled={dispatchingHash === file.contentHash || file.available === false}
                        onClick={() => onDownloadFile(file)}
                      >
                        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9">
                          <path d="M12 4v11m0 0l-4-4m4 4l4-4M5 19h14" stroke-linecap="round" stroke-linejoin="round" />
                        </svg>
                      </button>
                      <button
                        type="button"
                        class="dv-hover-act-btn is-danger"
                        title="移入回收站"
                        onClick={() => onMoveToTrash([key])}
                      >
                        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9">
                          <path d="M3 6h18M8 6V4h8v2m-9 0l1 14h8l1-14" stroke-linecap="round" stroke-linejoin="round" />
                        </svg>
                      </button>
                    </div>
                  </div>
                  <div class="dv-col-size dv-muted-cell">{formatSize(file.sizeBytes)}</div>
                  <div class="dv-col-type dv-muted-cell">{describeFileType(file.fileName)}</div>
                  <div class="dv-col-time dv-muted-cell">{formatDotDate(file.updatedAt)}</div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {changeModalOpen && (
        <div class="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) setChangeModalOpen(false); }}>
          <div class="home-modal" style={{ maxWidth: "420px" }} role="dialog" aria-modal="true" aria-label="修改隐藏空间口令">
            <div class="home-modal-head">
              <div>
                <h2 class="home-title" style={{ fontSize: "16px" }}>修改隐藏空间口令</h2>
                <div class="home-sub">请先验证当前口令，再设置新口令（4~32 位）</div>
              </div>
              <button type="button" class="modal-close-btn" onClick={() => setChangeModalOpen(false)}>✕</button>
            </div>
            <div class="dv-vault-form">
              <input
                type="password"
                class="ui-input"
                placeholder="当前口令"
                value={curPass}
                autoFocus
                onInput={(e) => setCurPass((e.target as HTMLInputElement).value)}
              />
              <input
                type="password"
                class="ui-input"
                placeholder="新口令（4~32 位）"
                value={newPass}
                onInput={(e) => setNewPass((e.target as HTMLInputElement).value)}
              />
              <input
                type="password"
                class="ui-input"
                placeholder="确认新口令"
                value={newPassConfirm}
                onInput={(e) => setNewPassConfirm((e.target as HTMLInputElement).value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") void handleChangePasscode();
                }}
              />
              {formErr && <div class="dv-vault-err">{formErr}</div>}
            </div>
            <div class="form-actions">
              <button type="button" class="dv-pill-outline" onClick={() => setChangeModalOpen(false)}>取消</button>
              <button
                type="button"
                class="dv-btn-blue"
                disabled={submitting}
                onClick={() => void handleChangePasscode()}
              >
                保存新口令
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
