import fs from "node:fs";
import path from "node:path";

const WINDOWS_RESERVED_NAMES = new Set([
  "CON",
  "PRN",
  "AUX",
  "NUL",
  "COM1",
  "COM2",
  "COM3",
  "COM4",
  "COM5",
  "COM6",
  "COM7",
  "COM8",
  "COM9",
  "LPT1",
  "LPT2",
  "LPT3",
  "LPT4",
  "LPT5",
  "LPT6",
  "LPT7",
  "LPT8",
  "LPT9",
]);

const INVALID_FILENAME_CHARS = /[<>:"/\\|?*\x00-\x1f]/g;

/**
 * Sanitize a remote manifest filename so it is safe on both Windows and macOS:
 * - Strips any directory traversal segments (`/` and `\`)
 * - Replaces illegal characters and ASCII control chars with `_`
 * - Strips leading/trailing whitespace and dots
 * - Guards Windows reserved device names (`CON.txt` -> `_CON.txt`)
 * - Caps filename length while preserving extension
 */
export function sanitizeFilename(rawName: unknown): string | null {
  if (typeof rawName !== "string") return null;
  const normalized = rawName.replace(/\\/g, "/");
  const base = normalized.split("/").pop()?.trim() ?? "";
  if (!base || base === "." || base === "..") return null;

  let cleaned = base.replace(INVALID_FILENAME_CHARS, "_").replace(/^[ .]+|[ .]+$/g, "");
  if (!cleaned || cleaned === "." || cleaned === "..") return null;

  const dotIdx = cleaned.indexOf(".");
  const stem = dotIdx >= 0 ? cleaned.slice(0, dotIdx) : cleaned;
  if (WINDOWS_RESERVED_NAMES.has(stem.toUpperCase())) {
    cleaned = `_${cleaned}`;
  }

  if (cleaned.length > 200) {
    const ext = path.extname(cleaned).slice(0, 32);
    cleaned = `${cleaned.slice(0, 200 - ext.length)}${ext}`;
  }

  return cleaned;
}

export function fallbackHashFilename(contentHash: string): string {
  const clean = contentHash.trim().replace(":", "_").replace(/[^A-Za-z0-9_.-]/g, "_");
  return clean || `fognas_${Date.now()}`;
}

/**
 * Resolve the final destination path inside `outputDir`, preserving the real
 * filename when available and deduplicating collisions (`10.zip` -> `10 (1).zip`).
 */
export function resolveUniqueOutputPath(
  outputDir: string,
  rawFileName: string | null | undefined,
  contentHash: string,
  preserveFilename = true,
): { fileName: string; fullPath: string } {
  const root = path.resolve(outputDir);
  fs.mkdirSync(root, { recursive: true });

  const safe = preserveFilename ? sanitizeFilename(rawFileName) : null;
  const preferred = safe ?? fallbackHashFilename(contentHash);

  const ensureContained = (candidateName: string): string => {
    const resolved = path.resolve(root, candidateName);
    const rel = path.relative(root, resolved);
    if (!rel || rel.startsWith("..") || path.isAbsolute(rel)) {
      throw new Error(`Refusing output path outside destination directory: ${candidateName}`);
    }
    return resolved;
  };

  let candidateName = preferred;
  let candidatePath = ensureContained(candidateName);
  if (!fs.existsSync(candidatePath)) {
    return { fileName: candidateName, fullPath: candidatePath };
  }

  const ext = path.extname(preferred);
  const stem = ext ? preferred.slice(0, preferred.length - ext.length) : preferred;
  for (let i = 1; i < 10_000; i += 1) {
    candidateName = `${stem} (${i})${ext}`;
    candidatePath = ensureContained(candidateName);
    if (!fs.existsSync(candidatePath)) {
      return { fileName: candidateName, fullPath: candidatePath };
    }
  }
  throw new Error(`Too many colliding filenames for ${preferred} in ${root}`);
}
