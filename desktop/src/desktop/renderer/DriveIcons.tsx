export type DriveVisualKind = "folder" | "archive" | "video" | "image" | "document" | "pdf" | "audio" | "code" | "other";

export function inferDriveVisualKind(fileName: string, isFolder = false): DriveVisualKind {
  if (isFolder) return "folder";
  const lower = fileName.toLowerCase();
  if (/\.(zip|rar|7z|tar|gz|tgz|xz|bz2|iso|dmg|bin)$/.test(lower)) return "archive";
  if (/\.(mp4|mkv|mov|avi|webm|flv|m4v|ts|wmv)$/.test(lower)) return "video";
  if (/\.(png|jpe?g|gif|webp|bmp|svg|heic|raw|cr2|nef|dng)$/.test(lower)) return "image";
  if (/\.pdf$/.test(lower)) return "pdf";
  if (/\.(doc|docx|xls|xlsx|ppt|pptx|md|txt|rtf|csv|pages|numbers|key)$/.test(lower)) return "document";
  if (/\.(mp3|wav|flac|aac|ogg|m4a)$/.test(lower)) return "audio";
  if (/\.(ts|tsx|js|jsx|py|go|rs|json|yaml|yml|sh|sql|html|css|c|cpp|h|java)$/.test(lower)) return "code";
  return "other";
}

export function describeFileType(fileName: string, isFolder = false): string {
  if (isFolder) return "文件夹";
  const match = fileName.match(/\.([A-Za-z0-9]{1,8})$/);
  if (match) {
    return `${match[1].toLowerCase()}文件`;
  }
  return "文件";
}

export function DriveItemIcon({
  kind,
  size = 34,
}: {
  kind: DriveVisualKind;
  size?: number;
}) {
  if (kind === "folder") {
    return (
      <svg viewBox="0 0 40 40" width={size} height={size} aria-hidden="true" class="dv-svg-icon">
        <defs>
          <linearGradient id="dvFolderBack" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#ffd563" />
            <stop offset="100%" stop-color="#f2b22b" />
          </linearGradient>
          <linearGradient id="dvFolderFront" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#ffde73" />
            <stop offset="100%" stop-color="#f6be37" />
          </linearGradient>
        </defs>
        <path
          d="M4 10.5A3.5 3.5 0 0 1 7.5 7h8.2c1.1 0 2.1.5 2.8 1.4L20.4 11H32.5A3.5 3.5 0 0 1 36 14.5V30a4 4 0 0 1-4 4H8a4 4 0 0 1-4-4V10.5z"
          fill="url(#dvFolderBack)"
        />
        <rect x="4" y="13.5" width="32" height="20.5" rx="4" fill="url(#dvFolderFront)" />
        <path d="M4 17.5a4 4 0 0 1 4-4h24a4 4 0 0 1 4 4v1H4v-1z" fill="rgba(255,255,255,0.28)" />
      </svg>
    );
  }

  if (kind === "archive") {
    return (
      <svg viewBox="0 0 40 40" width={size} height={size} aria-hidden="true" class="dv-svg-icon">
        <rect x="6" y="4" width="28" height="32" rx="6" fill="#2c7be5" />
        <rect x="6" y="4" width="28" height="10.5" rx="6" fill="#ff5a4f" />
        <rect x="6" y="11" width="28" height="7" fill="#ff5a4f" />
        <rect x="6" y="17" width="28" height="8" fill="#1890ff" />
        <rect x="6" y="25" width="28" height="11" rx="6" fill="#46c959" />
        <rect x="6" y="24" width="28" height="5" fill="#46c959" />
        <rect x="16.5" y="4" width="7" height="32" fill="rgba(255,255,255,0.22)" />
        <rect x="17" y="14" width="6" height="9" rx="1.8" fill="#ffffff" />
        <rect x="18.6" y="16" width="2.8" height="2.4" rx="0.8" fill="#ff5a4f" />
      </svg>
    );
  }

  if (kind === "video") {
    return (
      <svg viewBox="0 0 40 40" width={size} height={size} aria-hidden="true" class="dv-svg-icon">
        <defs>
          <linearGradient id="dvVidBg" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#2b3556" />
            <stop offset="100%" stop-color="#141a2e" />
          </linearGradient>
        </defs>
        <rect x="4" y="5" width="32" height="30" rx="6.5" fill="url(#dvVidBg)" />
        <path d="M4 25.5c7-3 15-4.5 32-2.5V29a6 6 0 0 1-6 6H10a6 6 0 0 1-6-6v-3.5z" fill="rgba(59,130,246,0.24)" />
        <circle cx="20" cy="20" r="8.5" fill="rgba(255,255,255,0.18)" stroke="rgba(255,255,255,0.85)" stroke-width="1.4" />
        <path d="M18 16.4l6 3.6-6 3.6v-7.2z" fill="#ffffff" />
      </svg>
    );
  }

  if (kind === "image") {
    return (
      <svg viewBox="0 0 40 40" width={size} height={size} aria-hidden="true" class="dv-svg-icon">
        <defs>
          <linearGradient id="dvImgBg" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#34d399" />
            <stop offset="100%" stop-color="#0ea5e9" />
          </linearGradient>
        </defs>
        <rect x="5" y="5" width="30" height="30" rx="6.5" fill="url(#dvImgBg)" />
        <circle cx="14.5" cy="14" r="3" fill="#fef08a" />
        <path d="M8 30l7.5-8.5 5 5.5 4.5-4.8L32 30H8z" fill="rgba(255,255,255,0.9)" />
      </svg>
    );
  }

  if (kind === "pdf") {
    return (
      <svg viewBox="0 0 40 40" width={size} height={size} aria-hidden="true" class="dv-svg-icon">
        <path d="M9 5h14.5L32 13.5V33a3 3 0 0 1-3 3H9a3 3 0 0 1-3-3V8a3 3 0 0 1 3-3z" fill="#ef4444" />
        <path d="M23.5 5L32 13.5h-6a2.5 2.5 0 0 1-2.5-2.5V5z" fill="#fca5a5" />
        <text x="19" y="28" text-anchor="middle" fill="#ffffff" font-size="9.5" font-weight="800" font-family="sans-serif">
          PDF
        </text>
      </svg>
    );
  }

  if (kind === "document") {
    return (
      <svg viewBox="0 0 40 40" width={size} height={size} aria-hidden="true" class="dv-svg-icon">
        <path d="M9 5h14.5L32 13.5V33a3 3 0 0 1-3 3H9a3 3 0 0 1-3-3V8a3 3 0 0 1 3-3z" fill="#2589ff" />
        <path d="M23.5 5L32 13.5h-6a2.5 2.5 0 0 1-2.5-2.5V5z" fill="#93c5fd" />
        <rect x="11" y="18" width="16" height="2.4" rx="1.2" fill="#ffffff" />
        <rect x="11" y="23" width="16" height="2.4" rx="1.2" fill="rgba(255,255,255,0.85)" />
        <rect x="11" y="28" width="10" height="2.4" rx="1.2" fill="rgba(255,255,255,0.7)" />
      </svg>
    );
  }

  if (kind === "audio") {
    return (
      <svg viewBox="0 0 40 40" width={size} height={size} aria-hidden="true" class="dv-svg-icon">
        <rect x="5" y="5" width="30" height="30" rx="6.5" fill="#8b5cf6" />
        <path d="M17 25.5V14l11-2v11.5" fill="none" stroke="#ffffff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" />
        <circle cx="14.5" cy="26" r="3" fill="#ffffff" />
        <circle cx="25.5" cy="24" r="3" fill="#ffffff" />
      </svg>
    );
  }

  if (kind === "code") {
    return (
      <svg viewBox="0 0 40 40" width={size} height={size} aria-hidden="true" class="dv-svg-icon">
        <rect x="5" y="5" width="30" height="30" rx="6.5" fill="#0f766e" />
        <path d="M15.5 15.5L11 20l4.5 4.5M24.5 15.5L29 20l-4.5 4.5M21.5 13.5l-3 13" fill="none" stroke="#ffffff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
    );
  }

  return (
    <svg viewBox="0 0 40 40" width={size} height={size} aria-hidden="true" class="dv-svg-icon">
      <path d="M9 5h14.5L32 13.5V33a3 3 0 0 1-3 3H9a3 3 0 0 1-3-3V8a3 3 0 0 1 3-3z" fill="#64748b" />
      <path d="M23.5 5L32 13.5h-6a2.5 2.5 0 0 1-2.5-2.5V5z" fill="#cbd5e1" />
      <rect x="12" y="20" width="14" height="2.4" rx="1.2" fill="rgba(255,255,255,0.85)" />
      <rect x="12" y="25.5" width="9" height="2.4" rx="1.2" fill="rgba(255,255,255,0.65)" />
    </svg>
  );
}

export function DriveToolTileIcon({
  kind,
}: {
  kind: "backup" | "mesh" | "boost" | "nas" | "pc";
}) {
  if (kind === "backup") {
    return (
      <svg viewBox="0 0 44 44" width="44" height="44" aria-hidden="true">
        <defs>
          <linearGradient id="dtBackup" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#38bdf8" />
            <stop offset="100%" stop-color="#1677ff" />
          </linearGradient>
        </defs>
        <rect width="44" height="44" rx="12" fill="url(#dtBackup)" />
        <path d="M11 16.5A2.5 2.5 0 0 1 13.5 14h5l2 2.2H30.5A2.5 2.5 0 0 1 33 18.7v10.8a2.5 2.5 0 0 1-2.5 2.5h-17a2.5 2.5 0 0 1-2.5-2.5V16.5z" fill="#ffffff" />
        <path d="M22 27.5v-6m0 0l-2.6 2.6M22 21.5l2.6 2.6" stroke="#1677ff" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" fill="none" />
      </svg>
    );
  }
  if (kind === "mesh") {
    return (
      <svg viewBox="0 0 44 44" width="44" height="44" aria-hidden="true">
        <defs>
          <linearGradient id="dtMesh" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#60a5fa" />
            <stop offset="100%" stop-color="#4f46e5" />
          </linearGradient>
        </defs>
        <rect width="44" height="44" rx="12" fill="url(#dtMesh)" />
        <rect x="10" y="14" width="13" height="10" rx="2" fill="#ffffff" />
        <path d="M13 27h7" stroke="#ffffff" stroke-width="2" stroke-linecap="round" />
        <rect x="25" y="18" width="9" height="12" rx="2" fill="rgba(255,255,255,0.9)" />
        <path d="M24 14l4 0m0 0l-1.8-1.8M28 14l-1.8 1.8" stroke="#dbeafe" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" fill="none" />
      </svg>
    );
  }
  if (kind === "boost") {
    return (
      <svg viewBox="0 0 44 44" width="44" height="44" aria-hidden="true">
        <defs>
          <linearGradient id="dtBoost" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#34d399" />
            <stop offset="100%" stop-color="#059669" />
          </linearGradient>
        </defs>
        <rect width="44" height="44" rx="12" fill="url(#dtBoost)" />
        <path d="M23.5 11L14 23.5h7.2L19.8 33 30 20.5h-7.2L23.5 11z" fill="#ffffff" />
      </svg>
    );
  }
  if (kind === "nas") {
    return (
      <svg viewBox="0 0 44 44" width="44" height="44" aria-hidden="true">
        <defs>
          <linearGradient id="dtNas" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#38bdf8" />
            <stop offset="100%" stop-color="#0284c7" />
          </linearGradient>
        </defs>
        <rect width="44" height="44" rx="12" fill="url(#dtNas)" />
        <rect x="11" y="12" width="22" height="8" rx="2.5" fill="#ffffff" />
        <rect x="11" y="23" width="22" height="8" rx="2.5" fill="rgba(255,255,255,0.88)" />
        <circle cx="15.5" cy="16" r="1.5" fill="#10b981" />
        <circle cx="15.5" cy="27" r="1.5" fill="#10b981" />
        <rect x="20" y="15" width="9" height="2" rx="1" fill="#0284c7" opacity="0.45" />
        <rect x="20" y="26" width="9" height="2" rx="1" fill="#0284c7" opacity="0.45" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 44 44" width="44" height="44" aria-hidden="true">
      <defs>
        <linearGradient id="dtPc" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stop-color="#818cf8" />
          <stop offset="100%" stop-color="#6366f1" />
        </linearGradient>
      </defs>
      <rect width="44" height="44" rx="12" fill="url(#dtPc)" />
      <rect x="10" y="12" width="24" height="16" rx="2.5" fill="#ffffff" />
      <path d="M16 32h12M22 28v4" stroke="#ffffff" stroke-width="2.2" stroke-linecap="round" />
    </svg>
  );
}
