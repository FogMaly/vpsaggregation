import { useEffect, useState } from "preact/hooks";
import type { DriveFileItem, LocalFilePreviewInfo } from "../../shared/types.js";
import { formatBytes } from "./LedStrip.js";
import { errorText as describeError } from "./errorText.js";

interface FileDetailPreviewProps {
  file: DriveFileItem;
  displayName: string;
  isMac: boolean;
  dispatchingHash: string;
  onDownloadToLocal: () => void;
  onToast: (tone: "ok" | "err" | "info", text: string) => void;
}

function formatMediaDuration(sec: number): string {
  if (!Number.isFinite(sec) || sec <= 0) return "";
  const total = Math.round(sec);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mm = String(m).padStart(2, "0");
  const ss = String(s).padStart(2, "0");
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

function buildMediaUrl(info: LocalFilePreviewInfo): string {
  if (!info.mediaToken) return "";
  const encoded = encodeURIComponent(info.mediaToken);
  if (window.fognasDesktop.isBrowserPreview) {
    return `/__daemon/api/files/media?token=${encoded}`;
  }
  const port = info.daemonPort || 14510;
  return `http://127.0.0.1:${port}/api/files/media?token=${encoded}`;
}

export function FileDetailPreview({
  file,
  displayName,
  isMac,
  dispatchingHash,
  onDownloadToLocal,
  onToast,
}: FileDetailPreviewProps) {
  const [loading, setLoading] = useState(false);
  const [info, setInfo] = useState<LocalFilePreviewInfo | null>(null);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [mediaMeta, setMediaMeta] = useState<string>("");
  const [imageZoomed, setImageZoomed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setMediaMeta("");
    setImageZoomed(false);
    setErrorText(null);

    if (!file.contentHash) {
      setInfo({ available: false, kind: "none", reason: "not_local" });
      setLoading(false);
      return;
    }

    setLoading(true);
    window.fognasDesktop
      .getLocalPreviewInfo(file.contentHash)
      .then((res) => {
        if (cancelled) return;
        setInfo(res);
      })
      .catch((err) => {
        if (cancelled) return;
        setErrorText(describeError(err) || "预览加载失败");
        setInfo(null);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [file.contentHash]);

  if (loading) {
    return (
      <div class="dv-preview-card">
        <div class="dv-preview-placeholder">正在检测本机可预览副本…</div>
      </div>
    );
  }

  if (errorText) {
    return (
      <div class="dv-preview-card">
        <div class="dv-preview-placeholder">本机预览加载失败：{errorText}</div>
      </div>
    );
  }

  if (!info || !info.available) {
    const isUnsupported = info?.reason === "unsupported_type";
    return (
      <div class="dv-preview-card is-compact">
        <div class="dv-preview-empty-row">
          <div>
            <div class="dv-preview-empty-title">
              {isUnsupported
                ? "本机已有副本（暂不支持此二进制格式内嵌预览）"
                : info?.reason === "missing_on_disk"
                  ? "本机原路径文件已移动或移除，当前仅云端可访问"
                  : "此文件目前仅存放在云端设备，尚未拉取到本机"}
            </div>
            <div class="dv-preview-empty-sub">
              {isUnsupported
                ? "可直接打开本机所在目录，用系统默认应用查看或解压。"
                : "高速拉回本机后，视频 / 图片 / 音频 / 文本类文件将自动在此内嵌播放与预览。"}
            </div>
          </div>
          {isUnsupported && info.savedPath ? (
            <button
              type="button"
              class="dv-pill-outline"
              onClick={() => void window.fognasDesktop.revealPath(info.savedPath!)}
            >
              {isMac ? "在 Finder 中显示" : "打开本机位置"}
            </button>
          ) : (
            <button
              type="button"
              class="dv-pill-outline"
              disabled={dispatchingHash === file.contentHash || file.available === false}
              onClick={onDownloadToLocal}
            >
              {dispatchingHash === file.contentHash ? "下发传输中…" : "下载到本机并预览"}
            </button>
          )}
        </div>
      </div>
    );
  }

  const mediaUrl = buildMediaUrl(info);
  const kindLabel =
    info.kind === "video"
      ? "本机视频直读播放"
      : info.kind === "image"
        ? "本机高清图片预览"
        : info.kind === "audio"
          ? "本机音频直读播放"
          : "本机文本内容预览";

  return (
    <div class="dv-preview-card">
      <div class="dv-preview-head">
        <div class="dv-preview-head-left">
          <span class="mini-badge tone-ok">{kindLabel}</span>
          {mediaMeta && <span class="dv-preview-meta-chip">{mediaMeta}</span>}
          {info.truncated && <span class="dv-preview-meta-chip">已显示前 128 KB</span>}
          {info.sizeBytes !== undefined && (
            <span class="dv-preview-meta-chip">{formatBytes(info.sizeBytes)}</span>
          )}
        </div>
        <div class="dv-preview-head-right">
          {info.kind === "image" && (
            <button
              type="button"
              class="btn-ghost-xs"
              onClick={() => setImageZoomed((z) => !z)}
            >
              {imageZoomed ? "适应窗口" : "原始尺寸"}
            </button>
          )}
          {info.kind === "text" && info.textPreview !== undefined && (
            <button
              type="button"
              class="btn-ghost-xs"
              onClick={() => {
                window.fognasDesktop.writeClipboard(info.textPreview || "");
                onToast("ok", "已复制文本预览内容");
              }}
            >
              复制文本
            </button>
          )}
          {info.savedPath && (
            <button
              type="button"
              class="btn-ghost-xs"
              onClick={() => void window.fognasDesktop.revealPath(info.savedPath!)}
            >
              {isMac ? "Finder 显示" : "打开本机位置"}
            </button>
          )}
        </div>
      </div>

      {info.kind === "video" && mediaUrl && (
        <div class="dv-preview-video-stage">
          <video
            key={mediaUrl}
            class="dv-preview-video"
            src={mediaUrl}
            controls
            preload="metadata"
            playsInline
            onLoadedMetadata={(e) => {
              const el = e.currentTarget;
              const dims = el.videoWidth && el.videoHeight ? `${el.videoWidth} × ${el.videoHeight}` : "";
              const dur = formatMediaDuration(el.duration);
              setMediaMeta([dims, dur].filter(Boolean).join(" · "));
            }}
          />
        </div>
      )}

      {info.kind === "image" && mediaUrl && (
        <div
          class={`dv-preview-image-stage ${imageZoomed ? "is-zoomed" : ""}`}
          onClick={() => setImageZoomed((z) => !z)}
          title={imageZoomed ? "点击恢复适应窗口" : "点击切换原始尺寸"}
        >
          <img
            key={mediaUrl}
            class="dv-preview-image"
            src={mediaUrl}
            alt={displayName}
            onLoad={(e) => {
              const el = e.currentTarget;
              if (el.naturalWidth && el.naturalHeight) {
                setMediaMeta(`${el.naturalWidth} × ${el.naturalHeight}`);
              }
            }}
          />
        </div>
      )}

      {info.kind === "audio" && mediaUrl && (
        <div class="dv-preview-audio-stage">
          <audio
            key={mediaUrl}
            class="dv-preview-audio"
            src={mediaUrl}
            controls
            preload="metadata"
            onLoadedMetadata={(e) => {
              const dur = formatMediaDuration(e.currentTarget.duration);
              if (dur) setMediaMeta(dur);
            }}
          />
        </div>
      )}

      {info.kind === "text" && (
        <pre class="dv-preview-code">{info.textPreview || "(空文件)"}</pre>
      )}
    </div>
  );
}

const PRESET_TAGS = ["精选", "待剪辑", "重要归档", "素材"];

interface FileTagsNotesCardProps {
  fileKey: string;
  tags: string[];
  note: string;
  onSaveTags: (tags: string[]) => void;
  onSaveNote: (note: string) => void;
}

export function FileTagsNotesCard({
  fileKey,
  tags,
  note,
  onSaveTags,
  onSaveNote,
}: FileTagsNotesCardProps) {
  const [tagInput, setTagInput] = useState("");
  const [noteDraft, setNoteDraft] = useState(note);

  useEffect(() => {
    setTagInput("");
    setNoteDraft(note);
  }, [fileKey, note]);

  const normalizedDraft = noteDraft.trim();
  const normalizedSaved = note.trim();
  const noteDirty = normalizedDraft !== normalizedSaved;

  const handleAddTag = (raw: string) => {
    const clean = raw.trim().replace(/^#+/, "").slice(0, 24);
    if (!clean) return;
    if (tags.includes(clean)) {
      setTagInput("");
      return;
    }
    if (tags.length >= 12) return;
    onSaveTags([...tags, clean]);
    setTagInput("");
  };

  const handleRemoveTag = (target: string) => {
    onSaveTags(tags.filter((t) => t !== target));
  };

  const handleTogglePreset = (preset: string) => {
    if (tags.includes(preset)) handleRemoveTag(preset);
    else handleAddTag(preset);
  };

  return (
    <div class="dv-tags-notes-wrap">
      <div class="dv-detail-sec-title" style={{ marginTop: "16px" }}>
        标签与检索标记
      </div>
      <div class="dv-tags-card">
        {tags.length > 0 && (
          <div class="dv-tag-list">
            {tags.map((tag) => (
              <span key={tag} class="dv-tag-pill">
                <span>#{tag}</span>
                <button
                  type="button"
                  class="dv-tag-remove"
                  aria-label={`移除标签 ${tag}`}
                  onClick={() => handleRemoveTag(tag)}
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        )}

        <div class="dv-tag-input-row">
          <input
            class="ui-input dv-tag-input"
            placeholder="输入标签回车添加…"
            maxLength={24}
            value={tagInput}
            onInput={(e) => setTagInput((e.target as HTMLInputElement).value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                handleAddTag(tagInput);
              }
            }}
          />
          <button
            type="button"
            class="btn-ghost-xs"
            disabled={!tagInput.trim() || tags.length >= 12}
            onClick={() => handleAddTag(tagInput)}
          >
            + 添加
          </button>
        </div>

        <div class="dv-tag-presets">
          {PRESET_TAGS.map((preset) => {
            const active = tags.includes(preset);
            return (
              <button
                key={preset}
                type="button"
                class={`dv-tag-preset-btn ${active ? "is-active" : ""}`}
                onClick={() => handleTogglePreset(preset)}
              >
                {active ? "✓ " : "+ "}
                {preset}
              </button>
            );
          })}
        </div>
      </div>

      <div class="dv-detail-sec-title" style={{ marginTop: "16px" }}>
        文件备注
      </div>
      <div class="dv-note-card">
        <textarea
          class="ui-input dv-note-textarea"
          rows={3}
          maxLength={1000}
          placeholder="记录文件来源、用途或剪辑说明（支持全局搜索检索）…"
          value={noteDraft}
          onInput={(e) => setNoteDraft((e.target as HTMLTextAreaElement).value)}
          onKeyDown={(e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && noteDirty) {
              e.preventDefault();
              onSaveNote(normalizedDraft);
            }
          }}
        />
        <div class="dv-note-foot">
          <span class="cell-sub">
            {noteDirty ? "有未保存更改 · Ctrl+Enter 保存" : normalizedSaved ? "已同步至本机目录" : "可添加任意备注"}
          </span>
          <div style={{ display: "flex", gap: "6px" }}>
            {normalizedSaved && (
              <button
                type="button"
                class="btn-ghost-xs"
                onClick={() => {
                  setNoteDraft("");
                  onSaveNote("");
                }}
              >
                清空
              </button>
            )}
            <button
              type="button"
              class="btn-ghost-xs"
              disabled={!noteDirty}
              onClick={() => onSaveNote(normalizedDraft)}
            >
              保存备注
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
