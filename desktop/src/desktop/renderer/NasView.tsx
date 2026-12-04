import { useCallback, useEffect, useRef, useState } from "preact/hooks";
import type { NasStorageEntry, NasStorageListing } from "../../shared/types.js";
import { formatBytes } from "./LedStrip.js";

/** Live NAS tree, listed as: volume -> account -> folders -> files. Files and folders (picked or
 * dropped onto the window) upload into the folder currently open. */
export function NasView({
  onPathChange,
  onUpload,
}: { onPathChange?: (path: string) => void; onUpload?: (mode: "files" | "folder") => void } = {}) {
  const [path, setPath] = useState("");
  const [listing, setListing] = useState<NasStorageListing | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const requestSeqRef = useRef(0);

  const load = useCallback(async (target: string) => {
    if (!window.fognasDesktop?.browseNas) {
      setError("当前环境不支持浏览 NAS");
      return;
    }
    const seq = ++requestSeqRef.current;
    setLoading(true);
    setError(null);
    try {
      const result = await window.fognasDesktop.browseNas(target);
      if (seq !== requestSeqRef.current) return;
      setListing(result);
      setPath(result.path);
    } catch (err) {
      if (seq !== requestSeqRef.current) return;
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (seq === requestSeqRef.current) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    onPathChange?.(path);
  }, [path, onPathChange]);

  useEffect(() => {
    void load("");
    return () => {
      requestSeqRef.current += 1;
    };
  }, [load]);

  const segments = path ? path.split("/") : [];
  const crumbs = [{ label: "NAS", target: "" }].concat(
    segments.map((name, index) => ({ label: name, target: segments.slice(0, index + 1).join("/") })),
  );
  const entries = listing?.entries ?? [];
  const folders = entries.filter((e) => e.kind !== "file").length;
  const files = entries.length - folders;

  const open = (entry: NasStorageEntry) => {
    if (entry.kind !== "file") void load(entry.path);
  };

  return (
    <div class="nas-view">
      <div class="nas-toolbar">
        <button
          type="button"
          class="nas-icon-btn"
          title="上一级"
          disabled={!segments.length || loading}
          onClick={() => void load(listing?.parent ?? "")}
        >
          ←
        </button>
        <nav class="nas-crumbs" aria-label="NAS 路径">
          {crumbs.map((crumb, index) => (
            <span key={crumb.target} class="nas-crumb-wrap">
              {index > 0 && <span class="nas-crumb-sep">/</span>}
              <button
                type="button"
                class={`nas-crumb ${index === crumbs.length - 1 ? "is-current" : ""}`}
                onClick={() => void load(crumb.target)}
                disabled={loading}
              >
                {crumb.label}
              </button>
            </span>
          ))}
        </nav>
        <span class="nas-count">
          {loading ? "读取中…" : `${folders} 个文件夹 · ${files} 个文件`}
        </span>
        {onUpload && (
          <>
            <button
              type="button"
              class="dv-pill-outline"
              title={`上传到 ${path || "NAS 默认位置"}`}
              disabled={loading}
              onClick={() => onUpload("files")}
            >
              上传文件
            </button>
            <button
              type="button"
              class="dv-pill-outline"
              title={`把整个文件夹（含子文件夹）上传到 ${path || "NAS 默认位置"}`}
              disabled={loading}
              onClick={() => onUpload("folder")}
            >
              上传文件夹
            </button>
          </>
        )}
        <button type="button" class="nas-icon-btn" title="刷新" disabled={loading} onClick={() => void load(path)}>
          ↻
        </button>
      </div>

      {error && (
        <div class="nas-error">
          <span>{error}</span>
          <button type="button" class="inline-link" onClick={() => void load(path)}>
            重试
          </button>
        </div>
      )}

      <div class="nas-list" role="list">
        {!loading && !error && entries.length === 0 && <div class="nas-empty">这个文件夹是空的</div>}
        {entries.map((entry) => {
          const hasVolCap =
            entry.kind === "volume" &&
            typeof entry.capacity_total_bytes === "number" &&
            entry.capacity_total_bytes > 0 &&
            typeof entry.capacity_available_bytes === "number";
          const usedPct = hasVolCap
            ? Math.max(
                0,
                Math.min(
                  100,
                  Math.round(
                    ((entry.capacity_total_bytes! - entry.capacity_available_bytes!) /
                      entry.capacity_total_bytes!) *
                      100,
                  ),
                ),
              )
            : 0;
          return (
            <div
              key={entry.path}
              role="listitem"
              class={`nas-row ${entry.kind === "file" ? "is-file" : "is-dir"}`}
              tabIndex={entry.kind === "file" ? -1 : 0}
              onClick={() => open(entry)}
              onKeyDown={(e) => {
                if (e.key === "Enter") open(entry);
              }}
            >
              <span class={`nas-glyph kind-${entry.kind}`} aria-hidden="true">
                {entry.kind === "volume" ? "◫" : entry.kind === "dir" ? "▸" : "·"}
              </span>
              <span class="nas-name" title={entry.name}>
                {entry.name}
              </span>
              <span class="nas-size">
                {entry.kind === "file" && typeof entry.size_bytes === "number"
                  ? formatBytes(entry.size_bytes)
                  : hasVolCap
                    ? `可用 ${formatBytes(entry.capacity_available_bytes!)}`
                    : ""}
              </span>
              <span class="nas-time">
                {hasVolCap ? (
                  <span class="nas-vol-cap" title={`已用 ${usedPct}%`}>
                    <span class="nas-vol-bar">
                      <span class="nas-vol-fill" style={{ width: `${usedPct}%` }} />
                    </span>
                    <span>共 {formatBytes(entry.capacity_total_bytes!)}</span>
                  </span>
                ) : entry.modified_at ? (
                  new Date(entry.modified_at).toLocaleString()
                ) : (
                  ""
                )}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}
