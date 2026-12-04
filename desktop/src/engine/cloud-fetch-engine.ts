import fs from "node:fs";
import http from "node:http";
import https from "node:https";
import path from "node:path";
import type { CloudAddProbeItem } from "../shared/types.js";
import { resolveUniqueOutputPath, sanitizeFilename } from "./filename.js";

const MAX_REDIRECTS = 6;
const PROBE_TIMEOUT_MS = 15_000;
const STREAM_IDLE_TIMEOUT_MS = 45_000;
const USER_AGENT = "FogNAS-Desktop/0.1 (CloudAdd)";

const MIME_EXT_MAP: Record<string, string> = {
  "video/mp4": ".mp4",
  "video/x-matroska": ".mkv",
  "video/webm": ".webm",
  "video/quicktime": ".mov",
  "audio/mpeg": ".mp3",
  "audio/flac": ".flac",
  "audio/wav": ".wav",
  "image/jpeg": ".jpg",
  "image/png": ".png",
  "image/webp": ".webp",
  "image/gif": ".gif",
  "application/pdf": ".pdf",
  "application/zip": ".zip",
  "application/x-7z-compressed": ".7z",
  "application/x-rar-compressed": ".rar",
  "application/gzip": ".gz",
  "application/json": ".json",
  "text/plain": ".txt",
  "text/markdown": ".md",
  "text/csv": ".csv",
};

export function parseUrlList(raw: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const line of raw.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    if (seen.has(trimmed)) continue;
    seen.add(trimmed);
    out.push(trimmed);
  }
  return out;
}

export function validateHttpUrl(rawUrl: string): URL {
  const trimmed = String(rawUrl || "").trim();
  if (!trimmed) {
    throw new Error("请输入有效的 HTTP / HTTPS 链接");
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error(`链接格式无效：${trimmed}`);
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(`仅支持 HTTP / HTTPS 直链协议（不支持 ${parsed.protocol}）`);
  }
  if (!parsed.hostname) {
    throw new Error(`链接缺少有效主机名：${trimmed}`);
  }
  return parsed;
}

function decodeUriSegmentSafe(raw: string): string {
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

export function extractFilenameFromHeadersAndUrl(
  contentDisposition: string | undefined,
  urlStr: string,
  contentType?: string,
): string {
  // 1. RFC 5987 filename*=UTF-8''...
  if (contentDisposition) {
    const extMatch = contentDisposition.match(/filename\*\s*=\s*(?:UTF-8|utf-8)?''([^;]+)/i);
    if (extMatch && extMatch[1]) {
      const decoded = decodeUriSegmentSafe(extMatch[1].trim().replace(/^["']|["']$/g, ""));
      const safe = sanitizeFilename(decoded);
      if (safe) return safe;
    }
    const quotedMatch = contentDisposition.match(/filename\s*=\s*"([^"]+)"/i);
    if (quotedMatch && quotedMatch[1]) {
      const decoded = decodeUriSegmentSafe(quotedMatch[1].trim());
      const safe = sanitizeFilename(decoded);
      if (safe) return safe;
    }
    const bareMatch = contentDisposition.match(/filename\s*=\s*([^;\s]+)/i);
    if (bareMatch && bareMatch[1]) {
      const decoded = decodeUriSegmentSafe(bareMatch[1].trim().replace(/^["']|["']$/g, ""));
      const safe = sanitizeFilename(decoded);
      if (safe) return safe;
    }
  }

  // 2. Last segment of URL path
  let candidate: string | null = null;
  try {
    const u = new URL(urlStr);
    const segments = u.pathname.split("/").filter(Boolean);
    if (segments.length > 0) {
      const last = decodeUriSegmentSafe(segments[segments.length - 1] || "");
      candidate = sanitizeFilename(last);
    }
  } catch {
    candidate = null;
  }

  const mime = (contentType || "").split(";")[0]?.trim().toLowerCase() || "";
  const inferredExt = MIME_EXT_MAP[mime] || "";

  if (candidate) {
    if (!path.extname(candidate) && inferredExt) {
      return `${candidate}${inferredExt}`;
    }
    return candidate;
  }

  const stamp = new Date().toISOString().replace(/[-:T.Z]/g, "").slice(0, 14);
  return `cloud-file-${stamp}${inferredExt || ".bin"}`;
}

function parseTotalSizeFromHeaders(headers: http.IncomingHttpHeaders): number | null {
  const contentRange = typeof headers["content-range"] === "string" ? headers["content-range"] : "";
  const rangeMatch = contentRange.match(/\/(\d+)$/);
  if (rangeMatch && rangeMatch[1]) {
    const total = Number(rangeMatch[1]);
    if (Number.isFinite(total) && total >= 0) return total;
  }
  const cl = typeof headers["content-length"] === "string" ? Number(headers["content-length"]) : NaN;
  if (Number.isFinite(cl) && cl >= 0) return cl;
  return null;
}

interface RawHttpResult {
  res: http.IncomingMessage;
  req: http.ClientRequest;
  finalUrl: string;
}

async function openHttpRequestWithRedirects(opts: {
  url: string;
  method: "HEAD" | "GET";
  headers?: Record<string, string>;
  timeoutMs: number;
  signal?: AbortSignal;
}): Promise<RawHttpResult> {
  let currentUrl = validateHttpUrl(opts.url).toString();

  for (let hop = 0; hop <= MAX_REDIRECTS; hop += 1) {
    if (opts.signal?.aborted) {
      throw new Error("aborted");
    }
    const parsed = validateHttpUrl(currentUrl);
    const client = parsed.protocol === "https:" ? https : http;

    const result = await new Promise<RawHttpResult>((resolve, reject) => {
      const req = client.request(
        parsed,
        {
          method: opts.method,
          headers: {
            "User-Agent": USER_AGENT,
            Accept: "*/*",
            ...(opts.headers || {}),
          },
        },
        (res) => {
          cleanup();
          resolve({ res, req, finalUrl: currentUrl });
        },
      );

      let settled = false;
      const fail = (err: Error) => {
        if (settled) return;
        settled = true;
        cleanup();
        try {
          req.destroy();
        } catch {
          // ignore
        }
        reject(err);
      };

      const onAbort = () => fail(new Error("aborted"));
      const onTimeout = () => fail(new Error(`连接超时 (${Math.round(opts.timeoutMs / 1000)}s)`));
      const cleanup = () => {
        settled = true;
        opts.signal?.removeEventListener("abort", onAbort);
        req.setTimeout(0);
      };

      opts.signal?.addEventListener("abort", onAbort, { once: true });
      req.setTimeout(opts.timeoutMs, onTimeout);
      req.on("error", (err) => fail(err));
      req.end();
    });

    const status = result.res.statusCode ?? 0;
    const location = result.res.headers.location;
    if ([301, 302, 303, 307, 308].includes(status) && location) {
      result.res.resume();
      result.res.destroy();
      const nextUrl = new URL(location, currentUrl).toString();
      validateHttpUrl(nextUrl);
      currentUrl = nextUrl;
      continue;
    }

    return result;
  }

  throw new Error(`重定向次数超过上限 (${MAX_REDIRECTS})`);
}

export async function probeRemoteUrl(rawUrl: string, signal?: AbortSignal): Promise<CloudAddProbeItem> {
  const trimmed = String(rawUrl || "").trim();
  let validated: URL;
  try {
    validated = validateHttpUrl(trimmed);
  } catch (err) {
    return {
      url: trimmed,
      finalUrl: trimmed,
      ok: false,
      fileName: "",
      sizeBytes: null,
      contentType: "",
      supportsRange: false,
      error: (err as Error).message,
    };
  }

  const buildFromResponse = (
    statusCode: number,
    headers: http.IncomingHttpHeaders,
    finalUrl: string,
  ): CloudAddProbeItem => {
    const contentType = typeof headers["content-type"] === "string" ? headers["content-type"].trim() : "";
    const contentDisposition =
      typeof headers["content-disposition"] === "string" ? headers["content-disposition"] : undefined;
    const acceptRanges = typeof headers["accept-ranges"] === "string" ? headers["accept-ranges"].toLowerCase() : "";
    const supportsRange = acceptRanges.includes("bytes") || statusCode === 206;
    const sizeBytes = parseTotalSizeFromHeaders(headers);
    const fileName = extractFilenameFromHeadersAndUrl(contentDisposition, finalUrl, contentType);
    const isHtmlWarning = contentType.toLowerCase().includes("text/html");
    const ok = statusCode >= 200 && statusCode < 300;
    return {
      url: trimmed,
      finalUrl,
      ok,
      statusCode,
      fileName,
      sizeBytes,
      contentType,
      supportsRange,
      isHtmlWarning,
      ...(ok ? {} : { error: `远程服务器返回 HTTP ${statusCode}` }),
    };
  };

  try {
    // Try lightweight HEAD first
    const head = await openHttpRequestWithRedirects({
      url: validated.toString(),
      method: "HEAD",
      timeoutMs: PROBE_TIMEOUT_MS,
      signal,
    });
    const headStatus = head.res.statusCode ?? 0;
    const headHeaders = head.res.headers;
    head.res.resume();
    head.res.destroy();

    if (headStatus >= 200 && headStatus < 300) {
      const item = buildFromResponse(headStatus, headHeaders, head.finalUrl);
      if (item.sizeBytes !== null) {
        return item;
      }
      // HEAD succeeded without Content-Length; try 1-byte Range GET to refine size if server supports it
      try {
        const rangeProbe = await openHttpRequestWithRedirects({
          url: head.finalUrl,
          method: "GET",
          headers: { Range: "bytes=0-0" },
          timeoutMs: PROBE_TIMEOUT_MS,
          signal,
        });
        const rangeStatus = rangeProbe.res.statusCode ?? 0;
        const rangeHeaders = rangeProbe.res.headers;
        rangeProbe.res.destroy();
        if (rangeStatus >= 200 && rangeStatus < 300) {
          const refined = buildFromResponse(rangeStatus, rangeHeaders, rangeProbe.finalUrl);
          return {
            ...item,
            finalUrl: refined.finalUrl,
            fileName: refined.fileName || item.fileName,
            sizeBytes: refined.sizeBytes ?? item.sizeBytes,
            contentType: refined.contentType || item.contentType,
            supportsRange: refined.supportsRange || item.supportsRange,
            isHtmlWarning: refined.isHtmlWarning ?? item.isHtmlWarning,
          };
        }
      } catch {
        // Fall back to HEAD result
      }
      return item;
    }

    // Many object storage / signed URLs reject HEAD (403/405/501) -> fall back to 1-byte Range GET
    if ([400, 403, 405, 501].includes(headStatus)) {
      const getProbe = await openHttpRequestWithRedirects({
        url: validated.toString(),
        method: "GET",
        headers: { Range: "bytes=0-0" },
        timeoutMs: PROBE_TIMEOUT_MS,
        signal,
      });
      const getStatus = getProbe.res.statusCode ?? 0;
      const getHeaders = getProbe.res.headers;
      getProbe.res.destroy();
      return buildFromResponse(getStatus, getHeaders, getProbe.finalUrl);
    }

    return buildFromResponse(headStatus, headHeaders, head.finalUrl);
  } catch (err) {
    return {
      url: trimmed,
      finalUrl: trimmed,
      ok: false,
      fileName: extractFilenameFromHeadersAndUrl(undefined, trimmed),
      sizeBytes: null,
      contentType: "",
      supportsRange: false,
      error: (err as Error).message,
    };
  }
}

export interface DownloadRemoteProgress {
  downloadedBytes: number;
  totalBytes: number;
  progressPct: number;
  speedMbps: number;
  etaSeconds: number | null;
  fileName: string;
}

export interface DownloadRemoteOptions {
  url: string;
  destDir: string;
  preferredFileName?: string;
  signal: AbortSignal;
  onProgress?: (progress: DownloadRemoteProgress) => void;
}

export interface DownloadRemoteResult {
  filePath: string;
  fileName: string;
  totalBytes: number;
  finalUrl: string;
  contentType: string;
}

export async function downloadRemoteUrlToFile(opts: DownloadRemoteOptions): Promise<DownloadRemoteResult> {
  const { url, destDir, preferredFileName, signal, onProgress } = opts;
  const opened = await openHttpRequestWithRedirects({
    url,
    method: "GET",
    timeoutMs: STREAM_IDLE_TIMEOUT_MS,
    signal,
  });

  const statusCode = opened.res.statusCode ?? 0;
  if (statusCode < 200 || statusCode >= 300) {
    opened.res.resume();
    opened.res.destroy();
    throw new Error(`拉取失败：远程服务器返回 HTTP ${statusCode}`);
  }

  const contentType = typeof opened.res.headers["content-type"] === "string" ? opened.res.headers["content-type"] : "";
  const contentDisposition =
    typeof opened.res.headers["content-disposition"] === "string"
      ? opened.res.headers["content-disposition"]
      : undefined;
  const detectedName = extractFilenameFromHeadersAndUrl(contentDisposition, opened.finalUrl, contentType);
  const chosenName = sanitizeFilename(preferredFileName) || detectedName;

  fs.mkdirSync(destDir, { recursive: true });
  const { fileName, fullPath } = resolveUniqueOutputPath(destDir, chosenName, `url_${Date.now()}`, true);
  const partPath = `${fullPath}.fognas-part`;
  const declaredTotal = parseTotalSizeFromHeaders(opened.res.headers) ?? 0;

  let downloadedBytes = 0;
  const startedAt = Date.now();
  let lastEmitAt = 0;

  const emit = (force = false) => {
    if (!onProgress) return;
    const now = Date.now();
    if (!force && now - lastEmitAt < 180) return;
    lastEmitAt = now;
    const elapsedSec = Math.max(0.15, (now - startedAt) / 1000);
    const speedMbps = Number(((downloadedBytes * 8) / elapsedSec / 1_000_000).toFixed(2));
    const effectiveTotal = Math.max(declaredTotal, downloadedBytes);
    const progressPct =
      declaredTotal > 0 ? Math.min(100, Number(((downloadedBytes / declaredTotal) * 100).toFixed(2))) : 0;
    const etaSeconds =
      declaredTotal > downloadedBytes && speedMbps > 0.05
        ? Math.round(((declaredTotal - downloadedBytes) * 8) / (speedMbps * 1_000_000))
        : null;
    onProgress({
      downloadedBytes,
      totalBytes: effectiveTotal,
      progressPct,
      speedMbps,
      etaSeconds,
      fileName,
    });
  };

  emit(true);

  await new Promise<void>((resolve, reject) => {
    const out = fs.createWriteStream(partPath);
    let done = false;
    let idleTimer: NodeJS.Timeout | null = null;

    const resetIdleTimer = () => {
      if (idleTimer) clearTimeout(idleTimer);
      idleTimer = setTimeout(() => {
        fail(new Error(`下载数据流空闲超时 (${Math.round(STREAM_IDLE_TIMEOUT_MS / 1000)}s)`));
      }, STREAM_IDLE_TIMEOUT_MS);
    };

    const cleanupListeners = () => {
      if (idleTimer) {
        clearTimeout(idleTimer);
        idleTimer = null;
      }
      signal.removeEventListener("abort", onAbort);
    };

    const removePartial = () => {
      try {
        if (fs.existsSync(partPath)) fs.unlinkSync(partPath);
      } catch {
        // ignore
      }
    };

    const fail = (err: Error) => {
      if (done) return;
      done = true;
      cleanupListeners();
      try {
        opened.res.destroy();
      } catch {
        // ignore
      }
      try {
        out.destroy();
      } catch {
        // ignore
      }
      removePartial();
      reject(err);
    };

    const onAbort = () => fail(new Error("aborted"));
    if (signal.aborted) {
      fail(new Error("aborted"));
      return;
    }
    signal.addEventListener("abort", onAbort, { once: true });
    resetIdleTimer();

    opened.res.on("data", (chunk: Buffer | string) => {
      resetIdleTimer();
      const buf = typeof chunk === "string" ? Buffer.from(chunk) : chunk;
      downloadedBytes += buf.byteLength;
      if (!out.write(buf)) {
        opened.res.pause();
      }
      emit(false);
    });

    out.on("drain", () => {
      if (!done) opened.res.resume();
    });

    opened.res.on("error", (err) => fail(err));
    opened.res.on("aborted", () => fail(new Error("远程连接意外中断")));
    out.on("error", (err) => fail(err));

    opened.res.on("end", () => {
      if (done) return;
      out.end();
    });

    out.on("finish", () => {
      if (done) return;
      done = true;
      cleanupListeners();
      if (downloadedBytes <= 0) {
        removePartial();
        reject(new Error("远程链接返回空文件（0 字节）"));
        return;
      }
      try {
        fs.renameSync(partPath, fullPath);
      } catch (err) {
        removePartial();
        reject(err);
        return;
      }
      emit(true);
      resolve();
    });
  });

  return {
    filePath: fullPath,
    fileName,
    totalBytes: downloadedBytes,
    finalUrl: opened.finalUrl,
    contentType,
  };
}
