import { useEffect, useMemo, useState } from "preact/hooks";
import type {
  ActiveTransferSnapshot,
  AutoBackupRule,
  AutoBackupRuleCreatePayload,
  AutoBackupScanResult,
  CloudAddProbeItem,
  CloudAddStartPayload,
  CloudAddStartResult,
  CompletedTransferRecord,
  DaemonHealthSnapshot,
  DriveCatalogState,
  DriveFileItem,
  DriveFolderEntry,
  MeshDeviceItem,
} from "../../shared/types.js";
import { AutoBackupModal } from "./AutoBackupModal.js";
import { CloudAddModal } from "./CloudAddModal.js";
import { DriveItemIcon, DriveToolTileIcon, describeFileType, inferDriveVisualKind } from "./DriveIcons.js";
import { PrivateVaultView, RecycleBinView } from "./DriveSpecialViews.js";
import { FileDetailPreview, FileTagsNotesCard } from "./FileDetailPreview.js";
import { formatBytes, formatEta } from "./LedStrip.js";

type DriveCategoryTab =
  | "all"
  | "recent"
  | "document"
  | "image"
  | "video"
  | "archive"
  | "starred"
  | "local"
  | "vault"
  | "trash";
type DriveSortField = "updatedAt" | "name" | "size";
type DriveSortDir = "asc" | "desc";
type DriveViewMode = "list" | "grid";

type VirtualFolder = DriveFolderEntry;

type DriveLocation =
  | { kind: "folder"; folderId: string | null }
  | { kind: "device"; deviceLabel: string }
  | { kind: "file"; fileKey: string; fromDeviceLabel?: string; fromVault?: boolean };

interface DriveViewProps {
  driveFiles: DriveFileItem[];
  driveCatalog?: DriveCatalogState;
  backupRules: AutoBackupRule[];
  meshDevices: MeshDeviceItem[];
  defaultTargetDevice: MeshDeviceItem;
  activeTransfers: ActiveTransferSnapshot[];
  history: CompletedTransferRecord[];
  health: DaemonHealthSnapshot | undefined;
  isMac: boolean;
  sendTargetDevice: string;
  dispatchingHash: string;
  onChangeSendTarget: (nodeId: string) => void;
  onQuickUpload: (
    targetNodeId?: string,
    targetName?: string,
    mode?: "files" | "folder",
    targetFolderId?: string | null,
  ) => void;
  onDropFiles: (
    paths: string[],
    targetNodeId?: string,
    targetName?: string,
    targetFolderId?: string | null,
  ) => void;
  onFolderChange?: (folderId: string | null, folderName: string | null) => void;
  onDispatchFile: (file: DriveFileItem, targetNodeId?: string, targetLabel?: string) => void;
  onDispatchBatch: (files: DriveFileItem[], targetNodeId: string, targetLabel: string) => void;
  onOpenDispatchPicker: (file: DriveFileItem) => void;
  onOpenBatchDispatchPicker: (label: string, files: DriveFileItem[]) => void;
  onSyncWorkspace: () => Promise<void>;
  onUpdateDriveCatalog: (patch: Partial<DriveCatalogState>) => Promise<void>;
  onAutoOrganizeDrive: () => Promise<void>;
  onSetupVaultPasscode: (passcode: string, currentPasscode?: string) => Promise<boolean>;
  onVerifyVaultPasscode: (passcode: string) => Promise<boolean>;
  onAddBackupRule: (payload: AutoBackupRuleCreatePayload) => Promise<boolean>;
  onUpdateBackupRule: (
    id: string,
    patch: Partial<
      Pick<
        AutoBackupRule,
        "label" | "targetNodeId" | "targetFolderId" | "intervalMinutes" | "enabled" | "ignoreHidden" | "maxFileSizeMb"
      >
    >,
  ) => Promise<void>;
  onDeleteBackupRule: (id: string) => Promise<void>;
  onScanBackupRule: (id: string, dryRun: boolean) => Promise<AutoBackupScanResult | null>;
  onProbeCloudAdd: (urls: string[]) => Promise<CloudAddProbeItem[] | null>;
  onStartCloudAdd: (payload: CloudAddStartPayload) => Promise<CloudAddStartResult | null>;
  onCancelTransfer: (planId: string) => void;
  onNavigateTab: (tab: "home" | "drive" | "transfers" | "dashboard" | "devices" | "settings") => void;
  onToast: (tone: "ok" | "err" | "info", text: string) => void;
}

const VIEW_MODE_STORAGE_KEY = "fognas.drive.viewMode.v1";

function loadJsonStorage<T>(key: string, fallback: T): T {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return fallback;
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

function saveJsonStorage(key: string, value: unknown): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // ignore storage quota errors
  }
}

function getFileKey(file: DriveFileItem): string {
  return file.contentHash || file.fileName;
}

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

function formatNetdiskSize(bytes: number): string {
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

function formatCapacityCompact(gb: number | undefined): string {
  if (gb === undefined || !Number.isFinite(gb)) return "--";
  return gb >= 1024 ? `${(gb / 1024).toFixed(2)}T` : `${gb.toFixed(1)}G`;
}

function matchesCategory(file: DriveFileItem, cat: DriveCategoryTab, starredSet: Set<string>, localHashSet: Set<string>): boolean {
  if (cat === "all" || cat === "recent") return true;
  if (cat === "starred") return starredSet.has(getFileKey(file));
  if (cat === "local") return Boolean(file.contentHash && localHashSet.has(file.contentHash));
  const visual = inferDriveVisualKind(file.fileName);
  if (cat === "document") return visual === "document" || visual === "pdf" || visual === "code" || file.category === "document";
  if (cat === "image") return visual === "image";
  if (cat === "video") return visual === "video" || file.category === "video";
  if (cat === "archive") return visual === "archive" || file.category === "archive";
  return true;
}

export function DriveView({
  driveFiles,
  driveCatalog,
  backupRules,
  meshDevices,
  defaultTargetDevice,
  activeTransfers,
  history,
  health,
  isMac,
  sendTargetDevice,
  dispatchingHash,
  onChangeSendTarget,
  onQuickUpload,
  onDropFiles,
  onFolderChange,
  onDispatchFile,
  onDispatchBatch,
  onOpenDispatchPicker,
  onOpenBatchDispatchPicker,
  onSyncWorkspace,
  onUpdateDriveCatalog,
  onAutoOrganizeDrive,
  onSetupVaultPasscode,
  onVerifyVaultPasscode,
  onAddBackupRule,
  onUpdateBackupRule,
  onDeleteBackupRule,
  onScanBackupRule,
  onProbeCloudAdd,
  onStartCloudAdd,
  onCancelTransfer,
  onNavigateTab,
  onToast,
}: DriveViewProps) {
  const [navStack, setNavStack] = useState<DriveLocation[]>([{ kind: "folder", folderId: null }]);
  const [navIndex, setNavIndex] = useState(0);
  const [categoryTab, setCategoryTab] = useState<DriveCategoryTab>("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [sortField, setSortField] = useState<DriveSortField>("updatedAt");
  const [sortDir, setSortDir] = useState<DriveSortDir>("desc");
  const [viewMode, setViewMode] = useState<DriveViewMode>(() => {
    const saved = loadJsonStorage<string>(VIEW_MODE_STORAGE_KEY, "list");
    return saved === "grid" ? "grid" : "list";
  });

  const folders = driveCatalog?.folders ?? [];
  const fileFolderMap = driveCatalog?.fileFolders ?? {};
  const starredKeys = driveCatalog?.starredKeys ?? [];
  const fileAliases = driveCatalog?.fileAliases ?? {};
  const fileNotes = driveCatalog?.fileNotes ?? {};
  const fileTags = driveCatalog?.fileTags ?? {};
  const trashedMap = driveCatalog?.trashedFiles ?? {};
  const purgedKeys = driveCatalog?.purgedKeys ?? [];
  const vaultKeys = driveCatalog?.vaultKeys ?? [];
  const hasVaultPasscode = Boolean(driveCatalog?.hasVaultPasscode);

  const purgedSet = useMemo(() => new Set(purgedKeys), [purgedKeys]);
  const vaultSet = useMemo(() => new Set(vaultKeys), [vaultKeys]);

  // Strict mutually exclusive partitions: hidden/trashed/purged never leak into normal lists
  const activeDriveFiles = useMemo(
    () =>
      driveFiles.filter((f) => {
        const k = getFileKey(f);
        return !purgedSet.has(k) && !trashedMap[k] && !vaultSet.has(k);
      }),
    [driveFiles, purgedSet, trashedMap, vaultSet],
  );

  const trashedDriveFiles = useMemo(
    () =>
      driveFiles
        .filter((f) => {
          const k = getFileKey(f);
          return !purgedSet.has(k) && Boolean(trashedMap[k]);
        })
        .sort((a, b) => {
          const ta = trashedMap[getFileKey(a)]?.trashedAt || a.updatedAt;
          const tb = trashedMap[getFileKey(b)]?.trashedAt || b.updatedAt;
          return new Date(tb).getTime() - new Date(ta).getTime();
        }),
    [driveFiles, purgedSet, trashedMap],
  );

  const vaultDriveFiles = useMemo(
    () =>
      driveFiles.filter((f) => {
        const k = getFileKey(f);
        return !purgedSet.has(k) && !trashedMap[k] && vaultSet.has(k);
      }),
    [driveFiles, purgedSet, trashedMap, vaultSet],
  );

  const [vaultUnlocked, setVaultUnlocked] = useState(false);
  const [pendingVaultKeys, setPendingVaultKeys] = useState<string[] | null>(null);
  const [backupModalOpen, setBackupModalOpen] = useState(false);
  const [cloudAddModalOpen, setCloudAddModalOpen] = useState(false);

  const activeCloudAddCount = useMemo(
    () => activeTransfers.filter((t) => Boolean(t.sourceUrl)).length,
    [activeTransfers],
  );

  const getDisplayName = (file: DriveFileItem): string => {
    const alias = fileAliases[getFileKey(file)];
    return alias && alias.trim() ? alias.trim() : file.fileName;
  };

  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [syncing, setSyncing] = useState(false);
  const [organizing, setOrganizing] = useState(false);
  const [isDragOver, setIsDragOver] = useState(false);

  // Internal drag-and-drop move state
  const [dragPayload, setDragPayload] = useState<{ fileKeys: string[]; folderIds: string[] } | null>(null);
  const [dropTargetId, setDropTargetId] = useState<string | null>(null);

  // Menus & Modals
  const [sortMenuOpen, setSortMenuOpen] = useState(false);
  const [openRowMenuId, setOpenRowMenuId] = useState<string | null>(null);
  const [contextMenu, setContextMenu] = useState<{
    x: number;
    y: number;
    target: { kind: "folder"; folder: VirtualFolder } | { kind: "file"; file: DriveFileItem };
  } | null>(null);
  const [newFolderOpen, setNewFolderOpen] = useState(false);
  const [newFolderParentId, setNewFolderParentId] = useState<string | null>(null);
  const [newFolderName, setNewFolderName] = useState("");
  const [renameFolderTarget, setRenameFolderTarget] = useState<VirtualFolder | null>(null);
  const [renameFolderValue, setRenameFolderValue] = useState("");
  const [renameFileTarget, setRenameFileTarget] = useState<DriveFileItem | null>(null);
  const [renameFileValue, setRenameFileValue] = useState("");
  const [moveFileKeys, setMoveFileKeys] = useState<string[] | null>(null);
  const [moveDestFolderId, setMoveDestFolderId] = useState<string>("__root__");

  const currentLoc = navStack[navIndex] ?? { kind: "folder", folderId: null };
  const currentFolderId = currentLoc.kind === "folder" ? currentLoc.folderId : null;

  const starredSet = useMemo(() => new Set(starredKeys), [starredKeys]);
  const folderById = useMemo(() => {
    const map = new Map<string, VirtualFolder>();
    for (const f of folders) map.set(f.id, f);
    return map;
  }, [folders]);

  useEffect(() => {
    const fname = currentFolderId ? folderById.get(currentFolderId)?.name ?? null : null;
    onFolderChange?.(currentFolderId, fname);
  }, [currentFolderId, folderById, onFolderChange]);

  const fileByKey = useMemo(() => {
    const map = new Map<string, DriveFileItem>();
    for (const f of driveFiles) map.set(getFileKey(f), f);
    return map;
  }, [driveFiles]);

  const historyByHash = useMemo(() => {
    const map = new Map<string, CompletedTransferRecord>();
    for (const h of history) {
      if (h.contentHash && !map.has(h.contentHash)) {
        map.set(h.contentHash, h);
      }
    }
    return map;
  }, [history]);

  const localHashSet = useMemo(() => {
    const set = new Set<string>();
    for (const h of history) {
      if (h.status === "completed" && h.savedPath && h.contentHash) {
        set.add(h.contentHash);
      }
    }
    return set;
  }, [history]);

  useEffect(() => {
    const onGlobalClick = () => {
      setSortMenuOpen(false);
      setOpenRowMenuId(null);
      setContextMenu(null);
    };
    window.addEventListener("click", onGlobalClick);
    return () => {
      window.removeEventListener("click", onGlobalClick);
    };
  }, []);

  const persistFolders = (next: VirtualFolder[]) => {
    void onUpdateDriveCatalog({ folders: next });
  };

  const persistFileFolderMap = (next: Record<string, string>) => {
    void onUpdateDriveCatalog({ fileFolders: next });
  };

  const toggleStar = (fileKey: string, label?: string) => {
    const exists = starredKeys.includes(fileKey);
    const next = exists ? starredKeys.filter((k) => k !== fileKey) : [fileKey, ...starredKeys];
    void onUpdateDriveCatalog({ starredKeys: next });
    if (label) {
      onToast("info", exists ? `已取消快捷访问：${label}` : `已加入快捷访问：${label}`);
    }
  };

  const handleOrganizeClick = async () => {
    setOrganizing(true);
    try {
      await onAutoOrganizeDrive();
    } finally {
      window.setTimeout(() => setOrganizing(false), 240);
    }
  };

  const collectSubtreeFolderIds = (rootFolderId: string): Set<string> => {
    const ids = new Set<string>([rootFolderId]);
    let changed = true;
    while (changed) {
      changed = false;
      for (const f of folders) {
        if (f.parentId && ids.has(f.parentId) && !ids.has(f.id)) {
          ids.add(f.id);
          changed = true;
        }
      }
    }
    return ids;
  };

  // Auto-lock Private Vault after 5 minutes of session unlock
  useEffect(() => {
    if (!vaultUnlocked) return;
    const timer = window.setTimeout(() => {
      setVaultUnlocked(false);
      onToast("info", "隐藏空间已超时自动锁定");
    }, 5 * 60 * 1000);
    return () => window.clearTimeout(timer);
  }, [vaultUnlocked]);

  const handleMoveToTrash = (fileKeys: string[]) => {
    const unique = [...new Set(fileKeys)].filter((k) => Boolean(k) && !trashedMap[k]);
    if (unique.length === 0) return;
    const nowIso = new Date().toISOString();
    const nextTrashed = { ...trashedMap };
    const nextStarred = starredKeys.filter((k) => !unique.includes(k));
    const nextVault = vaultKeys.filter((k) => !unique.includes(k));
    for (const k of unique) {
      nextTrashed[k] = {
        trashedAt: nowIso,
        previousFolderId: fileFolderMap[k] ?? null,
      };
    }
    void onUpdateDriveCatalog({
      trashedFiles: nextTrashed,
      starredKeys: nextStarred,
      vaultKeys: nextVault,
    });
    setSelectedIds(new Set());
    if (currentLoc.kind === "file" && unique.includes(currentLoc.fileKey)) {
      goBack();
    }
    onToast("info", `已将 ${unique.length} 个文件移入回收站（可随时还原）`);
  };

  const handleRestoreFromTrash = (fileKeys: string[]) => {
    if (fileKeys.length === 0) return;
    const nextTrashed = { ...trashedMap };
    const nextFoldersMap = { ...fileFolderMap };
    let restored = 0;
    for (const k of fileKeys) {
      const meta = nextTrashed[k];
      if (!meta) continue;
      delete nextTrashed[k];
      if (meta.previousFolderId && folderById.has(meta.previousFolderId)) {
        nextFoldersMap[k] = meta.previousFolderId;
      }
      restored += 1;
    }
    if (restored === 0) return;
    void onUpdateDriveCatalog({ trashedFiles: nextTrashed, fileFolders: nextFoldersMap });
    onToast("ok", `已还原 ${restored} 个文件到原目录`);
  };

  const handlePurgeFromTrash = (fileKeys: string[]) => {
    if (fileKeys.length === 0) return;
    const nextTrashed = { ...trashedMap };
    const nextPurged = new Set(purgedKeys);
    for (const k of fileKeys) {
      delete nextTrashed[k];
      nextPurged.add(k);
    }
    void onUpdateDriveCatalog({ trashedFiles: nextTrashed, purgedKeys: [...nextPurged] });
    onToast("info", `已从云盘目录彻底清除 ${fileKeys.length} 个项目（不影响 NAS 物理备份）`);
  };

  const handleRestoreAllPurged = () => {
    if (purgedKeys.length === 0) return;
    const count = purgedKeys.length;
    void onUpdateDriveCatalog({ purgedKeys: [] });
    onToast("ok", `已恢复 ${count} 项已隐藏的云盘记录`);
  };

  const handleMoveToVault = (fileKeys: string[]) => {
    const unique = [...new Set(fileKeys)].filter((k) => Boolean(k) && !vaultSet.has(k));
    if (unique.length === 0) return;
    if (!hasVaultPasscode) {
      setPendingVaultKeys(unique);
      setCategoryTab("vault");
      pushLocation({ kind: "folder", folderId: null });
      onToast("info", "请先为隐藏空间设置独立口令，设置后将自动移入所选文件");
      return;
    }
    const nextVault = [...new Set([...vaultKeys, ...unique])];
    const nextStarred = starredKeys.filter((k) => !unique.includes(k));
    const nextTrashed = { ...trashedMap };
    for (const k of unique) delete nextTrashed[k];
    void onUpdateDriveCatalog({
      vaultKeys: nextVault,
      starredKeys: nextStarred,
      trashedFiles: nextTrashed,
    });
    setSelectedIds(new Set());
    if (currentLoc.kind === "file" && unique.includes(currentLoc.fileKey) && !vaultUnlocked) {
      goBack();
    }
    onToast("ok", `已将 ${unique.length} 个文件移入隐藏空间`);
  };

  const handleRemoveFromVault = (fileKeys: string[]) => {
    if (fileKeys.length === 0) return;
    const removeSet = new Set(fileKeys);
    const nextVault = vaultKeys.filter((k) => !removeSet.has(k));
    void onUpdateDriveCatalog({ vaultKeys: nextVault });
    if (currentLoc.kind === "file" && removeSet.has(currentLoc.fileKey)) {
      goBack();
    }
    onToast("ok", `已将 ${fileKeys.length} 个文件移出隐藏空间`);
  };

  const collectFilesInFolder = (folderId: string): DriveFileItem[] => {
    const subtree = collectSubtreeFolderIds(folderId);
    return activeDriveFiles.filter((file) => {
      const assigned = fileFolderMap[getFileKey(file)];
      return Boolean(assigned && subtree.has(assigned));
    });
  };

  const isFolderDescendant = (candidateId: string, ancestorId: string): boolean => {
    let cursor: string | null = candidateId;
    const seen = new Set<string>();
    while (cursor && !seen.has(cursor)) {
      if (cursor === ancestorId) return true;
      seen.add(cursor);
      cursor = folderById.get(cursor)?.parentId ?? null;
    }
    return false;
  };

  const folderStatsById = useMemo(() => {
    const stats = new Map<string, { count: number; availableCount: number; totalBytes: number; latestAt: string }>();
    for (const f of folders) {
      stats.set(f.id, { count: 0, availableCount: 0, totalBytes: 0, latestAt: f.createdAt });
    }
    for (const file of activeDriveFiles) {
      let cursor: string | null = fileFolderMap[getFileKey(file)] ?? null;
      const seen = new Set<string>();
      while (cursor && !seen.has(cursor)) {
        seen.add(cursor);
        const cur = stats.get(cursor);
        if (cur) {
          cur.count += 1;
          if (file.available !== false) cur.availableCount += 1;
          cur.totalBytes += file.sizeBytes;
          if (file.updatedAt && file.updatedAt > cur.latestAt) {
            cur.latestAt = file.updatedAt;
          }
        }
        cursor = folderById.get(cursor)?.parentId ?? null;
      }
    }
    return stats;
  }, [folders, activeDriveFiles, fileFolderMap, folderById]);

  const openContextMenu = (
    e: MouseEvent,
    target: { kind: "folder"; folder: VirtualFolder } | { kind: "file"; file: DriveFileItem },
  ) => {
    e.preventDefault();
    e.stopPropagation();
    setSortMenuOpen(false);
    setOpenRowMenuId(null);
    const rowId = target.kind === "folder" ? `folder:${target.folder.id}` : `file:${getFileKey(target.file)}`;
    if (!selectedIds.has(rowId)) {
      setSelectedIds(new Set([rowId]));
    }
    const menuW = 204;
    const menuH = target.kind === "folder" ? 260 : 300;
    const x = Math.max(8, Math.min(e.clientX, window.innerWidth - menuW - 8));
    const y = Math.max(8, Math.min(e.clientY, window.innerHeight - menuH - 8));
    setContextMenu({ x, y, target });
  };

  const handleDownloadFolder = (folder: VirtualFolder) => {
    const files = collectFilesInFolder(folder.id).filter((f) => f.available !== false);
    if (files.length === 0) {
      onToast("info", `文件夹「${folder.name}」中没有可下载的文件`);
      return;
    }
    if (!health?.nodeId) {
      onToast("err", "当前设备尚未就绪");
      return;
    }
    onDispatchBatch(files, health.nodeId, "本机");
  };

  const handleSendFolder = (folder: VirtualFolder) => {
    const files = collectFilesInFolder(folder.id).filter((f) => f.available !== false);
    if (files.length === 0) {
      onToast("info", `文件夹「${folder.name}」中没有可发送的文件`);
      return;
    }
    onOpenBatchDispatchPicker(`文件夹「${folder.name}」`, files);
  };

  const startDragFile = (e: DragEvent, fileKey: string) => {
    const rowId = `file:${fileKey}`;
    const draggedFileKeys = selectedIds.has(rowId)
      ? Array.from(selectedIds)
          .filter((id) => id.startsWith("file:"))
          .map((id) => id.slice(5))
      : [fileKey];
    const draggedFolderIds = selectedIds.has(rowId)
      ? Array.from(selectedIds)
          .filter((id) => id.startsWith("folder:"))
          .map((id) => id.slice(7))
      : [];
    const payload = { fileKeys: draggedFileKeys, folderIds: draggedFolderIds };
    setDragPayload(payload);
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("application/x-fognas-drive-move", JSON.stringify(payload));
    }
  };

  const startDragFolder = (e: DragEvent, folderId: string) => {
    const rowId = `folder:${folderId}`;
    const draggedFolderIds = selectedIds.has(rowId)
      ? Array.from(selectedIds)
          .filter((id) => id.startsWith("folder:"))
          .map((id) => id.slice(7))
      : [folderId];
    const draggedFileKeys = selectedIds.has(rowId)
      ? Array.from(selectedIds)
          .filter((id) => id.startsWith("file:"))
          .map((id) => id.slice(5))
      : [];
    const payload = { fileKeys: draggedFileKeys, folderIds: draggedFolderIds };
    setDragPayload(payload);
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("application/x-fognas-drive-move", JSON.stringify(payload));
    }
  };

  const endInternalDrag = () => {
    setDragPayload(null);
    setDropTargetId(null);
  };

  const handleDropIntoFolder = (e: DragEvent, destFolderId: string | null) => {
    if (!dragPayload) return;
    e.preventDefault();
    e.stopPropagation();
    const { fileKeys, folderIds } = dragPayload;
    endInternalDrag();

    const nextMap = { ...fileFolderMap };
    let movedFiles = 0;
    for (const key of fileKeys) {
      const prev = nextMap[key] ?? null;
      if (prev === destFolderId) continue;
      if (destFolderId === null) delete nextMap[key];
      else nextMap[key] = destFolderId;
      movedFiles += 1;
    }

    let movedFolders = 0;
    const nextFolders = folders.map((f) => {
      if (!folderIds.includes(f.id)) return f;
      if (destFolderId && isFolderDescendant(destFolderId, f.id)) return f;
      if (f.parentId === destFolderId) return f;
      movedFolders += 1;
      return { ...f, parentId: destFolderId };
    });

    if (movedFiles === 0 && movedFolders === 0) return;
    void onUpdateDriveCatalog({ folders: nextFolders, fileFolders: nextMap });
    setSelectedIds(new Set());
    const destName = destFolderId ? folderById.get(destFolderId)?.name || "目标文件夹" : "全部文件根目录";
    const total = movedFiles + movedFolders;
    onToast("ok", `已将 ${total} 项移入「${destName}」`);
  };

  const pushLocation = (loc: DriveLocation) => {
    setSelectedIds(new Set());
    setOpenRowMenuId(null);
    setNavStack((prev) => {
      const trimmed = prev.slice(0, navIndex + 1);
      const last = trimmed[trimmed.length - 1];
      if (JSON.stringify(last) === JSON.stringify(loc)) return trimmed;
      return [...trimmed, loc];
    });
    setNavIndex((prev) => {
      const last = navStack[prev];
      if (JSON.stringify(last) === JSON.stringify(loc)) return prev;
      return prev + 1;
    });
  };

  const canGoBack = navIndex > 0;
  const canGoForward = navIndex < navStack.length - 1;

  const goBack = () => {
    if (!canGoBack) return;
    setSelectedIds(new Set());
    setNavIndex((i) => Math.max(0, i - 1));
  };

  const goForward = () => {
    if (!canGoForward) return;
    setSelectedIds(new Set());
    setNavIndex((i) => Math.min(navStack.length - 1, i + 1));
  };

  const handleRefresh = async () => {
    setSyncing(true);
    try {
      await onSyncWorkspace();
    } finally {
      window.setTimeout(() => setSyncing(false), 320);
    }
  };

  const handleSetViewMode = (mode: DriveViewMode) => {
    setViewMode(mode);
    saveJsonStorage(VIEW_MODE_STORAGE_KEY, mode);
  };

  const handleCreateFolder = () => {
    const trimmed = newFolderName.trim();
    if (!trimmed) {
      onToast("err", "请输入文件夹名称");
      return;
    }
    const parentId = newFolderParentId;
    const duplicate = folders.some(
      (f) => f.parentId === parentId && f.name.toLowerCase() === trimmed.toLowerCase(),
    );
    if (duplicate) {
      onToast("err", "当前目录已存在同名文件夹");
      return;
    }
    const created: VirtualFolder = {
      id: `fld_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`,
      name: trimmed,
      parentId,
      createdAt: new Date().toISOString(),
    };
    persistFolders([created, ...folders]);
    setNewFolderName("");
    setNewFolderOpen(false);
    if (currentLoc.kind !== "folder") {
      setCategoryTab("all");
      pushLocation({ kind: "folder", folderId: parentId });
    }
    onToast("ok", `已创建文件夹「${trimmed}」`);
  };

  const handleRenameFolder = () => {
    if (!renameFolderTarget) return;
    const trimmed = renameFolderValue.trim();
    if (!trimmed) {
      onToast("err", "文件夹名称不能为空");
      return;
    }
    persistFolders(
      folders.map((f) => (f.id === renameFolderTarget.id ? { ...f, name: trimmed } : f)),
    );
    setRenameFolderTarget(null);
    onToast("ok", `已重命名为「${trimmed}」`);
  };

  const handleRenameFile = () => {
    if (!renameFileTarget) return;
    const key = getFileKey(renameFileTarget);
    const trimmed = renameFileValue.trim();
    const nextAliases = { ...fileAliases };
    if (!trimmed || trimmed === renameFileTarget.fileName) {
      delete nextAliases[key];
      void onUpdateDriveCatalog({ fileAliases: nextAliases });
      setRenameFileTarget(null);
      onToast("info", "已恢复原文件名显示");
      return;
    }
    nextAliases[key] = trimmed;
    void onUpdateDriveCatalog({ fileAliases: nextAliases });
    setRenameFileTarget(null);
    onToast("ok", `已将显示名修改为「${trimmed}」`);
  };

  const handleDeleteFolder = (folder: VirtualFolder) => {
    // Move contained files and child folders safely back to parent folder (never deletes real NAS files)
    const nextFolders = folders
      .filter((f) => f.id !== folder.id)
      .map((f) => (f.parentId === folder.id ? { ...f, parentId: folder.parentId } : f));
    const nextMap: Record<string, string> = { ...fileFolderMap };
    for (const [k, fid] of Object.entries(nextMap)) {
      if (fid === folder.id) {
        if (folder.parentId) nextMap[k] = folder.parentId;
        else delete nextMap[k];
      }
    }
    void onUpdateDriveCatalog({ folders: nextFolders, fileFolders: nextMap });
    setSelectedIds((prev) => {
      const copy = new Set(prev);
      copy.delete(`folder:${folder.id}`);
      return copy;
    });
    if (currentLoc.kind === "folder" && currentLoc.folderId === folder.id) {
      pushLocation({ kind: "folder", folderId: folder.parentId });
    }
    onToast("info", `已移除虚拟文件夹「${folder.name}」（云端文件已保留在父目录）`);
  };

  const handleConfirmMoveFiles = () => {
    if (!moveFileKeys || moveFileKeys.length === 0) return;
    const nextMap = { ...fileFolderMap };
    for (const key of moveFileKeys) {
      if (moveDestFolderId === "__root__") {
        delete nextMap[key];
      } else {
        nextMap[key] = moveDestFolderId;
      }
    }
    persistFileFolderMap(nextMap);
    const destLabel =
      moveDestFolderId === "__root__"
        ? "全部文件根目录"
        : folderById.get(moveDestFolderId)?.name || "目标文件夹";
    setMoveFileKeys(null);
    setSelectedIds(new Set());
    onToast("ok", `已将 ${moveFileKeys.length} 个文件移至「${destLabel}」`);
  };

  // Breadcrumb path for current folder or file
  const folderBreadcrumbs = useMemo<VirtualFolder[]>(() => {
    let cursorId: string | null = null;
    if (currentLoc.kind === "folder") {
      cursorId = currentLoc.folderId;
    } else if (currentLoc.kind === "file") {
      cursorId = fileFolderMap[currentLoc.fileKey] ?? null;
    }
    const chain: VirtualFolder[] = [];
    const seen = new Set<string>();
    while (cursorId && !seen.has(cursorId)) {
      seen.add(cursorId);
      const node = folderById.get(cursorId);
      if (!node) break;
      chain.unshift(node);
      cursorId = node.parentId;
    }
    return chain;
  }, [currentLoc, fileFolderMap, folderById]);

  const recentFiles = useMemo(() => {
    return [...activeDriveFiles]
      .sort((a, b) => new Date(b.updatedAt).getTime() - new Date(a.updatedAt).getTime())
      .slice(0, 4);
  }, [activeDriveFiles]);

  // Visible folders & files for list/grid
  const isRootOverview =
    currentLoc.kind === "folder" &&
    currentLoc.folderId === null &&
    categoryTab === "all" &&
    searchQuery.trim() === "";

  const visibleFolders = useMemo<VirtualFolder[]>(() => {
    const q = searchQuery.trim().toLowerCase();
    if (currentLoc.kind !== "folder") return [];
    if (categoryTab !== "all") return [];
    const matched = q
      ? folders.filter((f) => f.name.toLowerCase().includes(q))
      : folders.filter((f) => f.parentId === currentLoc.folderId);
    return [...matched].sort((a, b) => {
      const mul = sortDir === "asc" ? 1 : -1;
      if (sortField === "name") return a.name.localeCompare(b.name, "zh-CN") * mul;
      return (new Date(a.createdAt).getTime() - new Date(b.createdAt).getTime()) * mul;
    });
  }, [folders, currentLoc, categoryTab, searchQuery, sortField, sortDir]);

  const visibleFiles = useMemo<DriveFileItem[]>(() => {
    if (categoryTab === "trash" || categoryTab === "vault") return [];
    const q = searchQuery.trim().toLowerCase();
    let list = activeDriveFiles.filter((file) => {
      const key = getFileKey(file);
      if (!matchesCategory(file, categoryTab, starredSet, localHashSet)) return false;
      if (q) {
        const noteText = (fileNotes[key] || "").toLowerCase();
        const tagText = (fileTags[key] || []).join(" ").toLowerCase();
        return (
          getDisplayName(file).toLowerCase().includes(q) ||
          file.fileName.toLowerCase().includes(q) ||
          file.contentHash.toLowerCase().includes(q) ||
          file.storedOnLabel.toLowerCase().includes(q) ||
          noteText.includes(q) ||
          tagText.includes(q)
        );
      }
      if (currentLoc.kind === "device") {
        return file.storedOnLabel === currentLoc.deviceLabel;
      }
      if (categoryTab !== "all") {
        return true;
      }
      const assigned = fileFolderMap[key] ?? null;
      const validAssigned = assigned && folderById.has(assigned) ? assigned : null;
      return validAssigned === currentFolderId;
    });

    list = [...list].sort((a, b) => {
      const mul = sortDir === "asc" ? 1 : -1;
      if (sortField === "name") return a.fileName.localeCompare(b.fileName, "zh-CN") * mul;
      if (sortField === "size") return (a.sizeBytes - b.sizeBytes) * mul;
      return (new Date(a.updatedAt).getTime() - new Date(b.updatedAt).getTime()) * mul;
    });
    return list;
  }, [
    activeDriveFiles,
    categoryTab,
    starredSet,
    localHashSet,
    searchQuery,
    currentLoc,
    fileFolderMap,
    folderById,
    currentFolderId,
    sortField,
    sortDir,
    fileNotes,
    fileTags,
    fileAliases,
  ]);

  const totalVisibleCount = visibleFolders.length + visibleFiles.length;
  const allVisibleRowIds = useMemo(
    () => [
      ...visibleFolders.map((f) => `folder:${f.id}`),
      ...visibleFiles.map((f) => `file:${getFileKey(f)}`),
    ],
    [visibleFolders, visibleFiles],
  );
  const allChecked = totalVisibleCount > 0 && allVisibleRowIds.every((id) => selectedIds.has(id));

  const toggleSelectAll = () => {
    if (allChecked) {
      setSelectedIds(new Set());
    } else {
      setSelectedIds(new Set(allVisibleRowIds));
    }
  };

  const toggleSelectOne = (rowId: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(rowId)) next.delete(rowId);
      else next.add(rowId);
      return next;
    });
  };

  const selectedFiles = useMemo(() => {
    const out: DriveFileItem[] = [];
    for (const id of selectedIds) {
      if (id.startsWith("file:")) {
        const file = fileByKey.get(id.slice(5));
        if (file) out.push(file);
      }
    }
    return out;
  }, [selectedIds, fileByKey]);

  const selectedFolderObjects = useMemo(() => {
    const out: VirtualFolder[] = [];
    for (const id of selectedIds) {
      if (id.startsWith("folder:")) {
        const folder = folderById.get(id.slice(7));
        if (folder) out.push(folder);
      }
    }
    return out;
  }, [selectedIds, folderById]);

  const selectedAllDispatchFiles = useMemo(() => {
    const map = new Map<string, DriveFileItem>();
    for (const f of selectedFiles) {
      if (f.available !== false) map.set(getFileKey(f), f);
    }
    for (const fld of selectedFolderObjects) {
      for (const f of collectFilesInFolder(fld.id)) {
        if (f.available !== false) map.set(getFileKey(f), f);
      }
    }
    return [...map.values()];
  }, [selectedFiles, selectedFolderObjects, driveFiles, fileFolderMap, folders]);

  // Keyboard shortcuts for desktop netdisk efficiency
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const isEditingText =
        target instanceof HTMLInputElement ||
        target instanceof HTMLTextAreaElement ||
        target instanceof HTMLSelectElement ||
        Boolean(target?.isContentEditable);

      if (e.key === "Escape") {
        if (contextMenu || sortMenuOpen || openRowMenuId || newFolderOpen || renameFolderTarget || renameFileTarget || moveFileKeys || backupModalOpen || cloudAddModalOpen) {
          setContextMenu(null);
          setSortMenuOpen(false);
          setOpenRowMenuId(null);
          setNewFolderOpen(false);
          setRenameFolderTarget(null);
          setRenameFileTarget(null);
          setMoveFileKeys(null);
          setBackupModalOpen(false);
          setCloudAddModalOpen(false);
        } else if (selectedIds.size > 0) {
          setSelectedIds(new Set());
        }
        return;
      }

      if (isEditingText || newFolderOpen || renameFolderTarget || renameFileTarget || moveFileKeys || backupModalOpen || cloudAddModalOpen) {
        return;
      }

      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") {
        if (currentLoc.kind !== "file" && allVisibleRowIds.length > 0) {
          e.preventDefault();
          setSelectedIds(new Set(allVisibleRowIds));
        }
        return;
      }

      if (e.key === "Backspace") {
        if (currentLoc.kind === "file") {
          e.preventDefault();
          goBack();
        } else if (currentLoc.kind === "device") {
          e.preventDefault();
          pushLocation({ kind: "folder", folderId: null });
        } else if (currentLoc.kind === "folder" && currentLoc.folderId !== null) {
          e.preventDefault();
          const parentId = folderById.get(currentLoc.folderId)?.parentId ?? null;
          pushLocation({ kind: "folder", folderId: parentId });
        }
        return;
      }

      if (e.key === "F2" && selectedIds.size === 1) {
        e.preventDefault();
        const [onlyId] = Array.from(selectedIds);
        if (onlyId.startsWith("folder:")) {
          const fld = folderById.get(onlyId.slice(7));
          if (fld) {
            setRenameFolderTarget(fld);
            setRenameFolderValue(fld.name);
          }
        } else if (onlyId.startsWith("file:")) {
          const f = fileByKey.get(onlyId.slice(5));
          if (f) {
            setRenameFileTarget(f);
            setRenameFileValue(getDisplayName(f));
          }
        }
        return;
      }

      if (e.key === "Delete" && selectedIds.size > 0 && currentLoc.kind !== "file" && categoryTab !== "trash") {
        e.preventDefault();
        const keysToTrash = new Set<string>();
        for (const f of selectedFiles) keysToTrash.add(getFileKey(f));
        for (const fld of selectedFolderObjects) {
          for (const f of collectFilesInFolder(fld.id)) keysToTrash.add(getFileKey(f));
        }
        if (keysToTrash.size > 0) {
          handleMoveToTrash([...keysToTrash]);
        }
        return;
      }

      if (e.key === "Enter" && selectedIds.size === 1 && currentLoc.kind !== "file") {
        e.preventDefault();
        const [onlyId] = Array.from(selectedIds);
        if (onlyId.startsWith("folder:")) {
          pushLocation({ kind: "folder", folderId: onlyId.slice(7) });
        } else if (onlyId.startsWith("file:")) {
          pushLocation({
            kind: "file",
            fileKey: onlyId.slice(5),
            fromDeviceLabel: currentLoc.kind === "device" ? currentLoc.deviceLabel : undefined,
          });
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    contextMenu,
    sortMenuOpen,
    openRowMenuId,
    newFolderOpen,
    renameFolderTarget,
    renameFileTarget,
    moveFileKeys,
    backupModalOpen,
    selectedIds,
    currentLoc,
    allVisibleRowIds,
    folderById,
    fileByKey,
    navIndex,
  ]);

  const handleSortHeaderClick = (field: DriveSortField) => {
    if (sortField === field) {
      setSortDir((d) => (d === "desc" ? "asc" : "desc"));
    } else {
      setSortField(field);
      setSortDir(field === "name" ? "asc" : "desc");
    }
  };

  const handleBatchDownload = async () => {
    if (selectedAllDispatchFiles.length === 0) return;
    if (!health?.nodeId) {
      onToast("err", "当前设备尚未就绪");
      return;
    }
    onDispatchBatch(selectedAllDispatchFiles, health.nodeId, "本机");
    setSelectedIds(new Set());
  };

  const handleCopyHash = (hash: string) => {
    try {
      window.fognasDesktop.writeClipboard(hash);
      onToast("ok", "已复制 SHA-256 校验指纹");
    } catch {
      onToast("err", "复制失败");
    }
  };

  const activeFile = currentLoc.kind === "file" ? fileByKey.get(currentLoc.fileKey) ?? null : null;
  const activeFileKey = activeFile ? getFileKey(activeFile) : "";
  const activeFileInVault = activeFile ? vaultSet.has(activeFileKey) : false;
  const activeFileHistory = activeFile?.contentHash ? historyByHash.get(activeFile.contentHash) ?? null : null;
  const activeFileTransfer = activeFile
    ? activeTransfers.find((t) => t.contentHash === activeFile.contentHash || t.fileName === activeFile.fileName) ?? null
    : null;

  const detailContextFiles = useMemo(() => {
    if (!activeFile) return [];
    const activeKey = getFileKey(activeFile);
    let list: DriveFileItem[];
    if (vaultSet.has(activeKey)) {
      list = [...vaultDriveFiles];
    } else if (currentLoc.kind === "file" && currentLoc.fromDeviceLabel) {
      list = activeDriveFiles.filter((f) => f.storedOnLabel === currentLoc.fromDeviceLabel);
    } else {
      const parentFid = fileFolderMap[activeKey] ?? null;
      list = activeDriveFiles.filter((f) => (fileFolderMap[getFileKey(f)] ?? null) === parentFid);
    }
    const mul = sortDir === "asc" ? 1 : -1;
    return list.sort((a, b) => {
      if (sortField === "name") return getDisplayName(a).localeCompare(getDisplayName(b), "zh-CN") * mul;
      if (sortField === "size") return (a.sizeBytes - b.sizeBytes) * mul;
      return (new Date(a.updatedAt).getTime() - new Date(b.updatedAt).getTime()) * mul;
    });
  }, [activeFile, activeDriveFiles, vaultDriveFiles, vaultSet, fileFolderMap, currentLoc, sortField, sortDir, fileAliases]);

  const activeFileIndex = useMemo(
    () => (activeFile ? detailContextFiles.findIndex((f) => getFileKey(f) === getFileKey(activeFile)) : -1),
    [activeFile, detailContextFiles],
  );
  const prevSiblingFile = activeFileIndex > 0 ? detailContextFiles[activeFileIndex - 1] : null;
  const nextSiblingFile =
    activeFileIndex >= 0 && activeFileIndex < detailContextFiles.length - 1
      ? detailContextFiles[activeFileIndex + 1]
      : null;

  const siblingFiles = useMemo(() => {
    if (!activeFile) return [];
    const activeKey = getFileKey(activeFile);
    return detailContextFiles.filter((f) => getFileKey(f) !== activeKey).slice(0, 6);
  }, [activeFile, detailContextFiles]);

  const switchDetailFile = (target: DriveFileItem) => {
    if (currentLoc.kind !== "file") return;
    const nextLoc: DriveLocation = {
      kind: "file",
      fileKey: getFileKey(target),
      fromDeviceLabel: currentLoc.fromDeviceLabel,
      fromVault: currentLoc.fromVault,
    };
    setNavStack((prev) => {
      const copy = [...prev];
      copy[navIndex] = nextLoc;
      return copy;
    });
  };

  const handleSaveFileTags = (fileKey: string, nextTags: string[]) => {
    const nextMap = { ...fileTags };
    if (nextTags.length === 0) delete nextMap[fileKey];
    else nextMap[fileKey] = nextTags;
    void onUpdateDriveCatalog({ fileTags: nextMap });
  };

  const handleSaveFileNote = (fileKey: string, nextNote: string) => {
    const nextMap = { ...fileNotes };
    const clean = nextNote.trim();
    if (!clean) delete nextMap[fileKey];
    else nextMap[fileKey] = clean;
    void onUpdateDriveCatalog({ fileNotes: nextMap });
    onToast("ok", clean ? "已保存文件备注" : "已清空文件备注");
  };

  // ArrowLeft / ArrowRight quick file stepping inside Single File Detail view
  useEffect(() => {
    if (currentLoc.kind !== "file") return;
    const onArrowNav = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const isEditing =
        target instanceof HTMLInputElement ||
        target instanceof HTMLTextAreaElement ||
        target instanceof HTMLSelectElement ||
        Boolean(target?.isContentEditable);
      if (isEditing || newFolderOpen || renameFolderTarget || renameFileTarget || moveFileKeys || backupModalOpen || cloudAddModalOpen) {
        return;
      }
      if (e.key === "ArrowLeft" && prevSiblingFile) {
        e.preventDefault();
        switchDetailFile(prevSiblingFile);
      } else if (e.key === "ArrowRight" && nextSiblingFile) {
        e.preventDefault();
        switchDetailFile(nextSiblingFile);
      }
    };
    window.addEventListener("keydown", onArrowNav);
    return () => window.removeEventListener("keydown", onArrowNav);
  }, [
    currentLoc,
    prevSiblingFile,
    nextSiblingFile,
    navIndex,
    newFolderOpen,
    renameFolderTarget,
    renameFileTarget,
    moveFileKeys,
    backupModalOpen,
    cloudAddModalOpen,
  ]);

  const usedGb =
    defaultTargetDevice.storageTotalGb !== undefined && defaultTargetDevice.storageFreeGb !== undefined
      ? Math.max(0, defaultTargetDevice.storageTotalGb - defaultTargetDevice.storageFreeGb)
      : undefined;
  const usedPct =
    defaultTargetDevice.storageTotalGb && usedGb !== undefined
      ? Math.min(100, Math.round((usedGb / defaultTargetDevice.storageTotalGb) * 100))
      : 0;

  const currentTargetObj = meshDevices.find((d) => d.nodeId === sendTargetDevice) ?? defaultTargetDevice;

  const showBreadcrumbs =
    currentLoc.kind === "file" ||
    currentLoc.kind === "device" ||
    (currentLoc.kind === "folder" && currentLoc.folderId !== null) ||
    categoryTab !== "all" ||
    searchQuery.trim().length > 0;

  const categoryLabels: Record<DriveCategoryTab, string> = {
    all: "全部文件",
    recent: "最近",
    document: "文档",
    image: "图片",
    video: "视频",
    archive: "压缩包",
    starred: "快捷访问",
    local: "本机已下",
    vault: "隐藏空间",
    trash: "回收站",
  };

  return (
    <section
      class={`dv-workspace ${isDragOver ? "is-drag-over" : ""}`}
      onDragOver={(e) => {
        if (dragPayload) return;
        e.preventDefault();
        setIsDragOver(true);
      }}
      onDragLeave={(e) => {
        if (e.currentTarget === e.target) setIsDragOver(false);
      }}
      onDrop={(e) => {
        if (dragPayload) return;
        e.preventDefault();
        e.stopPropagation();
        setIsDragOver(false);
        const files = Array.from(e.dataTransfer?.files ?? []);
        if (files.length === 0) return;
        const paths = files
          .map((f) => window.fognasDesktop.getDroppedFilePath(f))
          .filter((p): p is string => Boolean(p));
        // The desktop app reports dropped OS files with their paths through onNativeFileDrop.
        if (paths.length === 0) {
          if (!window.fognasDesktop.onNativeFileDrop) onToast("info", "请点击「上传」按钮选择本地文件");
          return;
        }
        onDropFiles(paths, currentTargetObj.nodeId, currentTargetObj.name, currentFolderId);
      }}
    >
      {/* Full-canvas floating drag-and-drop overlay */}
      {isDragOver && !dragPayload && (
        <div class="dv-drop-overlay" onDragLeave={() => setIsDragOver(false)}>
          <div class="dv-drop-card">
            <div class="dv-drop-icon">↑</div>
            <div class="dv-drop-title">
              松开鼠标，立即高速上传至 {currentTargetObj.name}
              {currentFolderId && folderById.get(currentFolderId)
                ? ` / ${folderById.get(currentFolderId)!.name}`
                : ""}
            </div>
            <div class="dv-drop-sub">自动绕过代理多通道并发加速 · SHA-256 完整校验并保留原文件名</div>
          </div>
        </div>
      )}

      {/* ==================== TOP INTEGRATED NAV + SEARCH + CAPACITY BAR ==================== */}
      <div class="dv-topbar">
        <div class="dv-nav-btns">
          <button
            type="button"
            class="dv-icon-btn"
            disabled={!canGoBack}
            title="后退"
            aria-label="后退"
            onClick={goBack}
          >
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M15 18l-6-6 6-6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
          <button
            type="button"
            class="dv-icon-btn"
            disabled={!canGoForward}
            title="前进"
            aria-label="前进"
            onClick={goForward}
          >
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M9 18l6-6-6-6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
          <button
            type="button"
            class={`dv-icon-btn ${syncing ? "is-spinning" : ""}`}
            title="同步刷新云盘"
            aria-label="同步刷新云盘"
            onClick={() => void handleRefresh()}
          >
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M21 12a9 9 0 1 1-2.64-6.36M21 3v6h-6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </div>

        <div class="dv-search-pill">
          <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9">
            <circle cx="11" cy="11" r="7" />
            <path d="M20 20l-3.6-3.6" stroke-linecap="round" />
          </svg>
          <input
            class="dv-search-input"
            placeholder="云盘文件 + 设备目录检索…"
            value={searchQuery}
            onInput={(e) => {
              const val = (e.target as HTMLInputElement).value;
              setSearchQuery(val);
              if (currentLoc.kind === "file" && val.trim()) {
                pushLocation({ kind: "folder", folderId: null });
              }
            }}
          />
          {searchQuery && (
            <button
              type="button"
              class="dv-search-clear"
              title="清空搜索"
              onClick={() => setSearchQuery("")}
            >
              ✕
            </button>
          )}
        </div>

        <button
          type="button"
          class="dv-capacity-pill"
          title={`默认存储库：${defaultTargetDevice.name}（点击查看设备与容量详情）`}
          onClick={() => onNavigateTab("devices")}
        >
          <span class={`status-dot ${defaultTargetDevice.online ? "dot-ok" : "dot-idle"}`} />
          <span class="dv-cap-name">{defaultTargetDevice.name}</span>
          {defaultTargetDevice.storageTotalGb !== undefined && usedGb !== undefined && (
            <>
              <span class="dv-cap-val">
                {formatCapacityCompact(usedGb)} / {formatCapacityCompact(defaultTargetDevice.storageTotalGb)}
              </span>
              <span class="dv-cap-bar">
                <span class="dv-cap-fill" style={{ width: `${usedPct}%` }} />
              </span>
            </>
          )}
        </button>
      </div>

      {/* ==================== TOP 3-COLUMN QUICK SHELF (ROOT ONLY — IMAGE 1) ==================== */}
      {isRootOverview && (
        <div class="dv-shelf">
          {/* Column 1: 最近文件 */}
          <div class="dv-shelf-col dv-shelf-recent">
            <div class="dv-shelf-head">
              <span class="dv-shelf-title">最近文件</span>
              <button
                type="button"
                class="dv-shelf-more"
                onClick={() => setCategoryTab("recent")}
              >
                查看更多 ›
              </button>
            </div>
            <div class="dv-tile-row">
              {recentFiles.length === 0 ? (
                <div class="dv-shelf-empty">暂无最近文件</div>
              ) : (
                recentFiles.map((file) => {
                  const key = getFileKey(file);
                  return (
                    <button
                      key={key}
                      type="button"
                      class="dv-quick-tile"
                      title={`${file.fileName} (${formatNetdiskSize(file.sizeBytes)})`}
                      onClick={() => pushLocation({ kind: "file", fileKey: key })}
                    >
                      <span class="dv-quick-thumb">
                        <DriveItemIcon kind={inferDriveVisualKind(file.fileName)} size={42} />
                      </span>
                      <span class="dv-quick-label">{file.fileName}</span>
                    </button>
                  );
                })
              )}
            </div>
          </div>

          {/* Column 2: 存储设备与目录 */}
          <div class="dv-shelf-col dv-shelf-devices">
            <div class="dv-shelf-head">
              <span class="dv-shelf-title">设备与快捷目录</span>
              <button
                type="button"
                class="dv-shelf-more"
                onClick={() => onNavigateTab("devices")}
              >
                查看更多 ›
              </button>
            </div>
            <div class="dv-tile-row">
              {meshDevices.slice(0, 2).map((dev) => (
                <button
                  key={dev.nodeId}
                  type="button"
                  class="dv-quick-tile"
                  title={dev.kind === "nas" ? `浏览 ${dev.name} 中的文件` : `${dev.name} (${dev.lastSeenAt})`}
                  onClick={() => {
                    if (dev.kind === "nas" || dev.isDefaultTarget) {
                      setCategoryTab("all");
                      pushLocation({ kind: "device", deviceLabel: dev.name });
                    } else {
                      onNavigateTab("devices");
                    }
                  }}
                >
                  <span class="dv-quick-thumb">
                    <DriveToolTileIcon kind={dev.kind === "nas" ? "nas" : "pc"} />
                    {dev.isDefaultTarget && <span class="dv-tile-badge">默认</span>}
                  </span>
                  <span class="dv-quick-label">{dev.name}</span>
                </button>
              ))}
              {folders.slice(0, 2).map((fld) => (
                <button
                  key={fld.id}
                  type="button"
                  class="dv-quick-tile"
                  title={`打开文件夹「${fld.name}」`}
                  onClick={() => {
                    setCategoryTab("all");
                    pushLocation({ kind: "folder", folderId: fld.id });
                  }}
                >
                  <span class="dv-quick-thumb">
                    <DriveItemIcon kind="folder" size={42} />
                  </span>
                  <span class="dv-quick-label">{fld.name}</span>
                </button>
              ))}
            </div>
          </div>

          {/* Column 3: 常用工具 */}
          <div class="dv-shelf-col dv-shelf-tools">
            <div class="dv-shelf-head">
              <span class="dv-shelf-title">常用工具</span>
              <button
                type="button"
                class="dv-shelf-more"
                onClick={() => onNavigateTab("transfers")}
              >
                传输中心 ›
              </button>
            </div>
            <div class="dv-tile-row">
              <button
                type="button"
                class="dv-quick-tile"
                onClick={() => setBackupModalOpen(true)}
              >
                <span class="dv-quick-thumb">
                  <DriveToolTileIcon kind="backup" />
                  {backupRules.filter((r) => r.enabled).length > 0 && <span class="dv-tile-badge">自动</span>}
                </span>
                <span class="dv-quick-label">文件夹备份</span>
              </button>
              <button
                type="button"
                class="dv-quick-tile"
                onClick={() => onNavigateTab("devices")}
              >
                <span class="dv-quick-thumb">
                  <DriveToolTileIcon kind="mesh" />
                </span>
                <span class="dv-quick-label">设备互传</span>
              </button>
              <button
                type="button"
                class="dv-quick-tile"
                onClick={() => onNavigateTab("transfers")}
              >
                <span class="dv-quick-thumb">
                  <DriveToolTileIcon kind="boost" />
                </span>
                <span class="dv-quick-label">多段加速</span>
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ==================== CATEGORY TABS BAR (IMAGE 1 & 2) ==================== */}
      <div class="dv-tabs-row">
        <div class="dv-tabs-list">
          {(
            [
              ["all", "全部"],
              ["recent", "最近"],
              ["document", "文档"],
              ["image", "图片"],
              ["video", "视频"],
              ["archive", "压缩包"],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              class={`dv-tab-btn ${categoryTab === id && currentLoc.kind !== "file" ? "is-active" : ""}`}
              onClick={() => {
                setCategoryTab(id);
                setSelectedIds(new Set());
                if (currentLoc.kind !== "folder" || currentLoc.folderId !== null) {
                  pushLocation({ kind: "folder", folderId: null });
                }
              }}
            >
              {label}
            </button>
          ))}

          <span class="dv-tabs-divider" aria-hidden="true" />

          {(
            [
              ["starred", "快捷访问"],
              ["local", "本机已下"],
              ["vault", "隐藏空间"],
              ["trash", "回收站"],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              class={`dv-tab-btn ${categoryTab === id && currentLoc.kind !== "file" ? "is-active" : ""}`}
              onClick={() => {
                setCategoryTab(id);
                setSelectedIds(new Set());
                if (currentLoc.kind !== "folder" || currentLoc.folderId !== null) {
                  pushLocation({ kind: "folder", folderId: null });
                }
              }}
            >
              {id === "vault" && (
                <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2">
                  <rect x="5" y="11" width="14" height="10" rx="2" />
                  {vaultUnlocked ? (
                    <path d="M8 11V7a4 4 0 0 1 7.6-1.6" stroke-linecap="round" />
                  ) : (
                    <path d="M8 11V7.5a4 4 0 0 1 8 0V11" stroke-linecap="round" />
                  )}
                </svg>
              )}
              {label}
              {id === "starred" && starredKeys.length > 0 && (
                <span class="dv-tab-count">{starredKeys.length}</span>
              )}
              {id === "trash" && trashedDriveFiles.length > 0 && (
                <span class="dv-tab-count is-trash-count">{trashedDriveFiles.length}</span>
              )}
            </button>
          ))}
        </div>
      </div>

      {/* ==================== SPECIAL TAB: RECYCLE BIN (回收站) ==================== */}
      {categoryTab === "trash" && currentLoc.kind !== "file" ? (
        <RecycleBinView
          files={trashedDriveFiles}
          trashedMap={trashedMap}
          purgedCount={purgedKeys.length}
          folderById={folderById}
          getDisplayName={getDisplayName}
          onRestore={handleRestoreFromTrash}
          onPurge={handlePurgeFromTrash}
          onRestoreAllPurged={handleRestoreAllPurged}
        />
      ) : (categoryTab === "vault" && currentLoc.kind !== "file") || (currentLoc.kind === "file" && activeFileInVault && !vaultUnlocked) ? (
        <PrivateVaultView
          files={vaultDriveFiles}
          hasPasscode={hasVaultPasscode}
          unlocked={vaultUnlocked}
          dispatchingHash={dispatchingHash}
          getDisplayName={getDisplayName}
          onSetupPasscode={onSetupVaultPasscode}
          onVerifyPasscode={onVerifyVaultPasscode}
          onUnlockSuccess={() => {
            setVaultUnlocked(true);
            if (pendingVaultKeys && pendingVaultKeys.length > 0) {
              const keysToMove = pendingVaultKeys;
              setPendingVaultKeys(null);
              const nextVault = [...new Set([...vaultKeys, ...keysToMove])];
              const nextStarred = starredKeys.filter((k) => !keysToMove.includes(k));
              void onUpdateDriveCatalog({ vaultKeys: nextVault, starredKeys: nextStarred });
              onToast("ok", `已将 ${keysToMove.length} 个文件安全移入隐藏空间`);
            }
          }}
          onLockNow={() => {
            setVaultUnlocked(false);
            if (currentLoc.kind === "file" && activeFileInVault) {
              pushLocation({ kind: "folder", folderId: null });
            }
            onToast("info", "隐藏空间已锁定");
          }}
          onOpenFileDetail={(fk) => pushLocation({ kind: "file", fileKey: fk, fromVault: true })}
          onDownloadFile={(file) => onDispatchFile(file, health?.nodeId, "本机")}
          onSendFile={(file) => onOpenDispatchPicker(file)}
          onRemoveFromVault={handleRemoveFromVault}
          onMoveToTrash={handleMoveToTrash}
        />
      ) : currentLoc.kind === "file" && activeFile ? (
        <div class="dv-file-detail-stage">
          <div class="dv-breadcrumb-bar">
            <div class="dv-breadcrumbs">
              <button
                type="button"
                class="dv-crumb-link"
                onClick={() => {
                  setCategoryTab(activeFileInVault || currentLoc.fromVault ? "vault" : "all");
                  pushLocation({ kind: "folder", folderId: null });
                }}
              >
                {activeFileInVault || currentLoc.fromVault ? "隐藏空间" : "全部文件"}
              </button>
              {currentLoc.fromDeviceLabel && (
                <span class="dv-crumb-seg">
                  <span class="dv-crumb-sep">/</span>
                  <button
                    type="button"
                    class="dv-crumb-link"
                    onClick={() => {
                      setCategoryTab("all");
                      pushLocation({ kind: "device", deviceLabel: currentLoc.fromDeviceLabel! });
                    }}
                  >
                    {currentLoc.fromDeviceLabel}
                  </button>
                </span>
              )}
              {folderBreadcrumbs.map((fld) => (
                <span key={fld.id} class="dv-crumb-seg">
                  <span class="dv-crumb-sep">/</span>
                  <button
                    type="button"
                    class="dv-crumb-link"
                    onClick={() => {
                      setCategoryTab("all");
                      pushLocation({ kind: "folder", folderId: fld.id });
                    }}
                  >
                    {fld.name}
                  </button>
                </span>
              ))}
              <span class="dv-crumb-seg">
                <span class="dv-crumb-sep">/</span>
                <span class="dv-crumb-current">{getDisplayName(activeFile)}</span>
              </span>
            </div>

            <div class="dv-detail-nav-cluster">
              {detailContextFiles.length > 1 && (
                <div class="dv-detail-stepper" role="group" aria-label="同目录文件切换">
                  <button
                    type="button"
                    class="dv-stepper-btn"
                    disabled={!prevSiblingFile}
                    title={prevSiblingFile ? `上一个：${getDisplayName(prevSiblingFile)} (←)` : "已是第一个文件"}
                    onClick={() => prevSiblingFile && switchDetailFile(prevSiblingFile)}
                  >
                    ← 上一个
                  </button>
                  <span class="dv-stepper-pos">
                    {activeFileIndex >= 0 ? activeFileIndex + 1 : 1} / {detailContextFiles.length}
                  </span>
                  <button
                    type="button"
                    class="dv-stepper-btn"
                    disabled={!nextSiblingFile}
                    title={nextSiblingFile ? `下一个：${getDisplayName(nextSiblingFile)} (→)` : "已是最后一个文件"}
                    onClick={() => nextSiblingFile && switchDetailFile(nextSiblingFile)}
                  >
                    下一个 →
                  </button>
                </div>
              )}
              <button type="button" class="dv-pill-outline" onClick={goBack}>
                ← 返回列表
              </button>
            </div>
          </div>

          <div class="dv-detail-grid">
            {/* Left Preview & Primary Actions Card */}
            <div class="dv-detail-main">
              <div class="dv-detail-hero">
                <div class="dv-detail-emblem">
                  <DriveItemIcon kind={inferDriveVisualKind(activeFile.fileName)} size={76} />
                </div>
                <div class="dv-detail-headline">
                  <h2 class="dv-detail-filename">{getDisplayName(activeFile)}</h2>
                  <div class="dv-detail-badges">
                    <span class="dv-chip-soft">{describeFileType(activeFile.fileName)}</span>
                    <span class="dv-chip-soft">{formatNetdiskSize(activeFile.sizeBytes)}</span>
                    <span class="dv-chip-soft">存储于 {activeFile.storedOnLabel}</span>
                    <span class="mini-badge tone-ok">SHA-256 完整性已校验</span>
                  </div>
                </div>
              </div>

              {/* Embedded Local Media / Text Preview Stage */}
              <FileDetailPreview
                file={activeFile}
                displayName={getDisplayName(activeFile)}
                isMac={isMac}
                dispatchingHash={dispatchingHash}
                onDownloadToLocal={() => onDispatchFile(activeFile, health?.nodeId, "本机")}
                onToast={onToast}
              />

              {activeFileTransfer && (
                <div class="dv-detail-live-box">
                  <div class="drive-live-head">
                    <div>
                      <span class="live-tag">{activeFileTransfer.direction === "upload" ? "上传中" : "高速下载中"}</span>
                      <strong>{activeFileTransfer.speedMbps.toFixed(1)} Mbps</strong>
                      <span class="cell-sub" style={{ marginLeft: "8px" }}>
                        {formatBytes(activeFileTransfer.downloadedBytes)} / {formatBytes(activeFileTransfer.totalBytes)} · 剩余{" "}
                        {formatEta(activeFileTransfer.etaSeconds)}
                      </span>
                    </div>
                    <button type="button" class="inline-link" onClick={() => onNavigateTab("transfers")}>
                      查看 IDM 分段明细 →
                    </button>
                  </div>
                  <div class="idm-overall-row" style={{ marginTop: "8px" }}>
                    <div class="idm-overall-track">
                      <div class="idm-overall-fill" style={{ width: `${activeFileTransfer.progressPct}%` }} />
                    </div>
                    <span class="idm-overall-pct">{activeFileTransfer.progressPct.toFixed(1)}%</span>
                  </div>
                </div>
              )}

              <div class="dv-detail-actions">
                <button
                  type="button"
                  class="dv-btn-blue"
                  disabled={dispatchingHash === activeFile.contentHash || activeFile.available === false}
                  onClick={() => onDispatchFile(activeFile, health?.nodeId, "本机")}
                >
                  <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2">
                    <path d="M12 4v12m0 0l-4.5-4.5M12 16l4.5-4.5M4 20h16" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                  {dispatchingHash === activeFile.contentHash ? "下发传输中…" : "高速下载到本机"}
                </button>

                <button
                  type="button"
                  class="dv-pill-outline"
                  disabled={activeFile.available === false}
                  onClick={() => onOpenDispatchPicker(activeFile)}
                >
                  <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9">
                    <circle cx="18" cy="5" r="3" />
                    <circle cx="6" cy="12" r="3" />
                    <circle cx="18" cy="19" r="3" />
                    <path d="M8.6 13.5l6.8 4M15.4 6.5l-6.8 4" />
                  </svg>
                  发给互联设备
                </button>

                <button
                  type="button"
                  class={`dv-pill-outline ${starredSet.has(getFileKey(activeFile)) ? "is-starred" : ""}`}
                  onClick={() => toggleStar(getFileKey(activeFile), activeFile.fileName)}
                >
                  {starredSet.has(getFileKey(activeFile)) ? "★ 已加入快捷访问" : "☆ 快捷访问"}
                </button>

                <button
                  type="button"
                  class="dv-pill-outline"
                  onClick={() => {
                    const key = getFileKey(activeFile);
                    setMoveFileKeys([key]);
                    setMoveDestFolderId(fileFolderMap[key] || "__root__");
                  }}
                >
                  移动到文件夹
                </button>

                <button
                  type="button"
                  class="dv-pill-outline"
                  onClick={() => {
                    setRenameFileTarget(activeFile);
                    setRenameFileValue(getDisplayName(activeFile));
                  }}
                >
                  重命名显示名
                </button>

                <button
                  type="button"
                  class="dv-pill-outline"
                  onClick={() => {
                    const key = getFileKey(activeFile);
                    if (activeFileInVault) handleRemoveFromVault([key]);
                    else handleMoveToVault([key]);
                  }}
                >
                  {activeFileInVault ? "移出隐藏空间" : "移入隐藏空间"}
                </button>

                <button
                  type="button"
                  class="dv-pill-outline is-danger"
                  onClick={() => handleMoveToTrash([getFileKey(activeFile)])}
                >
                  移入回收站
                </button>

                {activeFileHistory?.savedPath && (
                  <button
                    type="button"
                    class="dv-pill-outline"
                    onClick={() => void window.fognasDesktop.revealPath(activeFileHistory.savedPath)}
                  >
                    {isMac ? "在 Finder 中显示" : "打开本机位置"}
                  </button>
                )}
              </div>

              {/* Local Transfer Record if matched */}
              <div class="dv-detail-section">
                <div class="dv-detail-sec-title">本机传输与校验摘要</div>
                {activeFileHistory ? (
                  <div class="dv-detail-kv-grid">
                    <div class="dv-kv-box">
                      <span class="dv-kv-label">最近方向</span>
                      <strong class="dv-kv-val">
                        {activeFileHistory.direction === "upload" ? "↑ 上传存入" : "↓ 多段拉回"}
                      </strong>
                    </div>
                    <div class="dv-kv-box">
                      <span class="dv-kv-label">平均传输速率</span>
                      <strong class="dv-kv-val">{activeFileHistory.avgMbps.toFixed(2)} Mbps</strong>
                    </div>
                    <div class="dv-kv-box">
                      <span class="dv-kv-label">完成耗时</span>
                      <strong class="dv-kv-val">{(activeFileHistory.durationMs / 1000).toFixed(1)} 秒</strong>
                    </div>
                    <div class="dv-kv-box">
                      <span class="dv-kv-label">并发通道数</span>
                      <strong class="dv-kv-val">{Object.keys(activeFileHistory.providersUsed || {}).length || 1} 路</strong>
                    </div>
                  </div>
                ) : (
                  <div class="dv-detail-muted">
                    此文件当前存放在 <strong>{activeFile.storedOnLabel}</strong>，点击上方「高速下载到本机」即可自动启用多节点并发引擎拉回当前设备。
                  </div>
                )}
              </div>

              {/* Sibling Quick Switcher */}
              {siblingFiles.length > 0 && (
                <div class="dv-detail-section">
                  <div class="dv-detail-sec-title">同目录其他文件</div>
                  <div class="dv-sibling-list">
                    {siblingFiles.map((sib) => {
                      const skey = getFileKey(sib);
                      return (
                        <button
                          key={skey}
                          type="button"
                          class="dv-sibling-item"
                          onClick={() => switchDetailFile(sib)}
                        >
                          <DriveItemIcon kind={inferDriveVisualKind(sib.fileName)} size={26} />
                          <span class="dv-sibling-name">{getDisplayName(sib)}</span>
                          <span class="dv-sibling-size">{formatNetdiskSize(sib.sizeBytes)}</span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>

            {/* Right Metadata Sidebar */}
            <aside class="dv-detail-side">
              <div class="dv-detail-sec-title">文件属性</div>
              <div class="dv-meta-rows">
                <div class="dv-meta-row">
                  <span>文件类型</span>
                  <strong>{describeFileType(activeFile.fileName)}</strong>
                </div>
                <div class="dv-meta-row">
                  <span>文件大小</span>
                  <strong>{formatNetdiskSize(activeFile.sizeBytes)}</strong>
                </div>
                <div class="dv-meta-row">
                  <span>修改时间</span>
                  <strong>{formatDotDate(activeFile.updatedAt)}</strong>
                </div>
                <div class="dv-meta-row">
                  <span>存放位置</span>
                  <strong>{activeFile.storedOnLabel}</strong>
                </div>
                <div class="dv-meta-row">
                  <span>所在目录</span>
                  <strong>
                    {currentLoc.fromDeviceLabel
                      ? currentLoc.fromDeviceLabel
                      : folderBreadcrumbs.length > 0
                        ? folderBreadcrumbs.map((f) => f.name).join(" / ")
                        : "全部文件"}
                  </strong>
                </div>
                <div class="dv-meta-row">
                  <span>可用状态</span>
                  <strong style={{ color: activeFile.available === false ? "var(--st-warn)" : "var(--st-ok)" }}>
                    {activeFile.available === false ? "待同步" : "可随时高速拉取"}
                  </strong>
                </div>
              </div>

              <FileTagsNotesCard
                fileKey={activeFileKey}
                tags={fileTags[activeFileKey] ?? []}
                note={fileNotes[activeFileKey] ?? ""}
                onSaveTags={(nextTags) => handleSaveFileTags(activeFileKey, nextTags)}
                onSaveNote={(nextNote) => handleSaveFileNote(activeFileKey, nextNote)}
              />

              <div class="dv-detail-sec-title" style={{ marginTop: "16px" }}>内容校验指纹 (SHA-256)</div>
              <div class="dv-hash-card">
                <code class="dv-hash-code">{activeFile.contentHash || "--"}</code>
                {activeFile.contentHash && (
                  <button
                    type="button"
                    class="btn-ghost-xs"
                    onClick={() => handleCopyHash(activeFile.contentHash)}
                  >
                    复制指纹
                  </button>
                )}
              </div>

              {activeFileHistory?.savedPath && (
                <>
                  <div class="dv-detail-sec-title" style={{ marginTop: "16px" }}>本机关联路径</div>
                  <div class="dv-hash-card">
                    <code class="dv-hash-code">{activeFileHistory.savedPath}</code>
                  </div>
                </>
              )}
            </aside>
          </div>
        </div>
      ) : (
        /* ==================== FOLDER & FILE BROWSER VIEW (IMAGE 1 & IMAGE 2) ==================== */
        <>
          {/* Action Toolbar Row */}
          <div class="dv-action-bar">
            {selectedIds.size > 0 ? (
              <div class="dv-action-left">
                <span class="dv-sel-badge">已选择 {selectedIds.size} 项</span>
                {selectedAllDispatchFiles.length > 0 && (
                  <>
                    <button type="button" class="dv-btn-blue" onClick={() => void handleBatchDownload()}>
                      高速下载 ({selectedAllDispatchFiles.length})
                    </button>
                    <button
                      type="button"
                      class="dv-pill-outline"
                      onClick={() =>
                        onOpenBatchDispatchPicker(
                          selectedIds.size === 1 && selectedFolderObjects.length === 1
                            ? `文件夹「${selectedFolderObjects[0].name}」`
                            : `已选 ${selectedIds.size} 项`,
                          selectedAllDispatchFiles,
                        )
                      }
                    >
                      发给设备 ({selectedAllDispatchFiles.length})
                    </button>
                  </>
                )}
                {selectedFiles.length > 0 && (
                  <>
                    <button
                      type="button"
                      class="dv-pill-outline"
                      onClick={() => {
                        setMoveFileKeys(selectedFiles.map((f) => getFileKey(f)));
                        setMoveDestFolderId(currentFolderId || "__root__");
                      }}
                    >
                      移动到文件夹
                    </button>
                    <button
                      type="button"
                      class="dv-pill-outline"
                      onClick={() => handleMoveToVault(selectedFiles.map((f) => getFileKey(f)))}
                    >
                      移入隐藏空间
                    </button>
                    <button
                      type="button"
                      class="dv-pill-outline is-danger"
                      onClick={() => handleMoveToTrash(selectedFiles.map((f) => getFileKey(f)))}
                    >
                      移入回收站 ({selectedFiles.length})
                    </button>
                  </>
                )}
                {selectedIds.size === 1 && (
                  <button
                    type="button"
                    class="dv-pill-outline"
                    onClick={() => {
                      if (selectedFolderObjects.length === 1) {
                        setRenameFolderTarget(selectedFolderObjects[0]);
                        setRenameFolderValue(selectedFolderObjects[0].name);
                      } else if (selectedFiles.length === 1) {
                        setRenameFileTarget(selectedFiles[0]);
                        setRenameFileValue(getDisplayName(selectedFiles[0]));
                      }
                    }}
                  >
                    重命名 (F2)
                  </button>
                )}
                {selectedFolderObjects.length > 0 && (
                  <button
                    type="button"
                    class="dv-pill-outline is-danger"
                    onClick={() => {
                      for (const fld of selectedFolderObjects) handleDeleteFolder(fld);
                    }}
                  >
                    移除文件夹 ({selectedFolderObjects.length})
                  </button>
                )}
                <button type="button" class="dv-pill-outline" onClick={() => setSelectedIds(new Set())}>
                  取消选择
                </button>
              </div>
            ) : (
              <div class="dv-action-left">
                <button
                  type="button"
                  class="dv-btn-blue"
                  onClick={() => onQuickUpload(currentTargetObj.nodeId, currentTargetObj.name, "files", currentFolderId)}
                >
                  <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.1">
                    <path d="M12 16V4m0 0L7.5 8.5M12 4l4.5 4.5M4 20h16" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                  上传
                </button>

                <button
                  type="button"
                  class="dv-pill-outline"
                  onClick={() => {
                    setNewFolderParentId(currentLoc.kind === "folder" ? currentLoc.folderId : null);
                    setNewFolderName("");
                    setNewFolderOpen(true);
                  }}
                >
                  <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9">
                    <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" />
                    <path d="M12 11v5m-2.5-2.5h5" stroke-linecap="round" />
                  </svg>
                  新建文件夹
                </button>

                <button
                  type="button"
                  class="dv-pill-outline"
                  onClick={() => onQuickUpload(currentTargetObj.nodeId, currentTargetObj.name, "folder", currentFolderId)}
                >
                  <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9">
                    <path d="M4 17v1a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-1M12 14V6m0 0l-3.5 3.5M12 6l3.5 3.5" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                  上传文件夹
                </button>

                <button
                  type="button"
                  class="dv-pill-outline"
                  onClick={() => setBackupModalOpen(true)}
                >
                  <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9">
                    <path d="M21 12a9 9 0 0 1-15.4 6.36L3 16M3 12a9 9 0 0 1 15.4-6.36L21 8" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                  自动备份
                  {backupRules.length > 0 && <span class="dv-tab-count">{backupRules.length}</span>}
                </button>

                <button
                  type="button"
                  class="dv-pill-outline"
                  onClick={() => setCloudAddModalOpen(true)}
                >
                  <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9">
                    <path d="M18 10h-1.26A6 6 0 1 0 7 16h11a4 4 0 0 0 0-8z" stroke-linecap="round" stroke-linejoin="round" />
                    <path d="M12 11v5m-2.5-2.5h5" stroke-linecap="round" />
                  </svg>
                  云添加
                  {activeCloudAddCount > 0 && <span class="dv-tab-count">{activeCloudAddCount}</span>}
                </button>

                <button
                  type="button"
                  class="dv-pill-outline"
                  disabled={organizing}
                  title="自动按来源目录与文件类型整理零散文件到文件夹"
                  onClick={() => void handleOrganizeClick()}
                >
                  <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9">
                    <path d="M4 6h16M4 12h10M4 18h6M16 15l2 2 4-4" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                  {organizing ? "整理中…" : "一键整理"}
                </button>

                <div class="dv-target-select-wrap" title="上传文件的默认存入设备">
                  <span class="dv-target-prefix">存入</span>
                  <select
                    class="dv-target-select"
                    aria-label="存入目标设备"
                    value={sendTargetDevice}
                    onChange={(e) => onChangeSendTarget((e.target as HTMLSelectElement).value)}
                  >
                    {meshDevices.map((d) => (
                      <option key={d.nodeId} value={d.nodeId}>
                        {d.name}{d.isDefaultTarget ? "（默认）" : ""}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
            )}

            <div class="dv-action-right">
              {/* Sort Menu */}
              <div class="dv-popover-anchor" onClick={(e) => e.stopPropagation()}>
                <button
                  type="button"
                  class={`dv-tool-icon-btn ${sortMenuOpen ? "is-active" : ""}`}
                  title="排序方式"
                  aria-label="排序方式"
                  onClick={() => setSortMenuOpen((v) => !v)}
                >
                  <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9">
                    <path d="M4 7h10M4 12h7M4 17h4M17 6v12m0 0l-3-3m3 3l3-3" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                </button>
                {sortMenuOpen && (
                  <div class="dv-dropdown-menu">
                    <div class="dv-dropdown-title">排序方式</div>
                    {(
                      [
                        ["updatedAt", "修改时间"],
                        ["name", "文件名"],
                        ["size", "文件大小"],
                      ] as const
                    ).map(([field, label]) => (
                      <button
                        key={field}
                        type="button"
                        class={`dv-dropdown-item ${sortField === field ? "is-active" : ""}`}
                        onClick={() => {
                          handleSortHeaderClick(field);
                          setSortMenuOpen(false);
                        }}
                      >
                        <span>{label}</span>
                        {sortField === field && <span>{sortDir === "desc" ? "↓" : "↑"}</span>}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {/* View Mode Segmented Toggle: List vs Grid */}
              <div class="dv-view-switch" role="group" aria-label="视图切换">
                <button
                  type="button"
                  class={`dv-view-btn ${viewMode === "list" ? "is-active" : ""}`}
                  title="列表视图"
                  aria-label="列表视图"
                  onClick={() => handleSetViewMode("list")}
                >
                  <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
                    <path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01" stroke-linecap="round" />
                  </svg>
                </button>
                <button
                  type="button"
                  class={`dv-view-btn ${viewMode === "grid" ? "is-active" : ""}`}
                  title="网格视图"
                  aria-label="网格视图"
                  onClick={() => handleSetViewMode("grid")}
                >
                  <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9">
                    <rect x="4" y="4" width="6.5" height="6.5" rx="1.2" />
                    <rect x="13.5" y="4" width="6.5" height="6.5" rx="1.2" />
                    <rect x="4" y="13.5" width="6.5" height="6.5" rx="1.2" />
                    <rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.2" />
                  </svg>
                </button>
              </div>

              <button
                type="button"
                class={`dv-tool-icon-btn ${syncing ? "is-spinning" : ""}`}
                title="刷新列表"
                aria-label="刷新列表"
                onClick={() => void handleRefresh()}
              >
                <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
                  <path d="M21 12a9 9 0 1 1-2.64-6.36M21 3v6h-6" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </button>
            </div>
          </div>

          {/* Breadcrumb Bar (Matches Image 2 right below toolbar! Also drop targets for moving items up!) */}
          {showBreadcrumbs && (
            <div class="dv-breadcrumb-bar">
              <div class="dv-breadcrumbs">
                <button
                  type="button"
                  class={`dv-crumb-link ${dropTargetId === "__root__" ? "is-drop-target" : ""}`}
                  onDragOver={(e) => {
                    if (!dragPayload) return;
                    e.preventDefault();
                    e.stopPropagation();
                    setDropTargetId("__root__");
                  }}
                  onDragLeave={() => {
                    if (dropTargetId === "__root__") setDropTargetId(null);
                  }}
                  onDrop={(e) => handleDropIntoFolder(e, null)}
                  onClick={() => {
                    setSearchQuery("");
                    setCategoryTab("all");
                    pushLocation({ kind: "folder", folderId: null });
                  }}
                >
                  全部文件
                </button>

                {currentLoc.kind === "device" && (
                  <span class="dv-crumb-seg">
                    <span class="dv-crumb-sep">/</span>
                    <span class="dv-crumb-current">{currentLoc.deviceLabel}</span>
                  </span>
                )}

                {currentLoc.kind === "folder" &&
                  folderBreadcrumbs.map((fld, idx) => {
                    const isLast = idx === folderBreadcrumbs.length - 1 && categoryTab === "all" && !searchQuery.trim();
                    return (
                      <span key={fld.id} class="dv-crumb-seg">
                        <span class="dv-crumb-sep">/</span>
                        {isLast ? (
                          <span class="dv-crumb-current">{fld.name}</span>
                        ) : (
                          <button
                            type="button"
                            class={`dv-crumb-link ${dropTargetId === fld.id ? "is-drop-target" : ""}`}
                            onDragOver={(e) => {
                              if (!dragPayload) return;
                              e.preventDefault();
                              e.stopPropagation();
                              setDropTargetId(fld.id);
                            }}
                            onDragLeave={() => {
                              if (dropTargetId === fld.id) setDropTargetId(null);
                            }}
                            onDrop={(e) => handleDropIntoFolder(e, fld.id)}
                            onClick={() => pushLocation({ kind: "folder", folderId: fld.id })}
                          >
                            {fld.name}
                          </button>
                        )}
                      </span>
                    );
                  })}

                {categoryTab !== "all" && (
                  <span class="dv-crumb-seg">
                    <span class="dv-crumb-sep">/</span>
                    <span class="dv-crumb-current">{categoryLabels[categoryTab]}</span>
                  </span>
                )}

                {searchQuery.trim() && (
                  <span class="dv-crumb-seg">
                    <span class="dv-crumb-sep">/</span>
                    <span class="dv-crumb-current">搜索“{searchQuery.trim()}”</span>
                  </span>
                )}
              </div>
            </div>
          )}

          {/* Compact Live Transfer Strip (only if actively transferring) */}
          {activeTransfers.length > 0 && (
            <div class="dv-live-strip" onClick={() => onNavigateTab("transfers")}>
              <div class="dv-live-strip-left">
                <span class="live-tag">
                  {activeTransfers[0].status === "fetching_url"
                    ? "云添加拉取中"
                    : activeTransfers[0].direction === "upload"
                      ? "上传加速中"
                      : "下载加速中"}
                </span>
                <strong class="dv-live-strip-name">{activeTransfers[0].fileName}</strong>
                <span class="cell-sub">
                  {activeTransfers[0].speedMbps.toFixed(1)} Mbps · {activeTransfers[0].progressPct.toFixed(1)}% · 剩余{" "}
                  {formatEta(activeTransfers[0].etaSeconds)}
                </span>
              </div>
              <span class="inline-link">查看队列 →</span>
            </div>
          )}

          {/* ==================== LIST VIEW OR GRID VIEW ==================== */}
          {viewMode === "list" ? (
            <div class="dv-list-wrap">
              {/* Table Column Header */}
              <div class="dv-table-head">
                <div class="dv-col-name">
                  <label class="dv-checkbox-wrap" onClick={(e) => e.stopPropagation()}>
                    <input
                      type="checkbox"
                      checked={allChecked}
                      onChange={toggleSelectAll}
                      aria-label="全选"
                    />
                  </label>
                  <button type="button" class="dv-th-btn" onClick={() => handleSortHeaderClick("name")}>
                    文件名 {sortField === "name" ? (sortDir === "desc" ? "↓" : "↑") : ""}
                  </button>
                  <span class="dv-loaded-count">已全部加载，共 {totalVisibleCount} 个</span>
                </div>
                <div class="dv-col-size">
                  <button type="button" class="dv-th-btn" onClick={() => handleSortHeaderClick("size")}>
                    大小 {sortField === "size" ? (sortDir === "desc" ? "↓" : "↑") : ""}
                  </button>
                </div>
                <div class="dv-col-type">类型</div>
                <div class="dv-col-time">
                  <button type="button" class="dv-th-btn" onClick={() => handleSortHeaderClick("updatedAt")}>
                    修改时间 {sortField === "updatedAt" ? (sortDir === "desc" ? "↓" : "↑") : ""}
                  </button>
                </div>
              </div>

              {totalVisibleCount === 0 ? (
                <div class="dv-empty-state">
                  <DriveItemIcon kind="folder" size={52} />
                  <div class="dv-empty-title">
                    {searchQuery.trim()
                      ? `未找到包含「${searchQuery.trim()}」的文件`
                      : categoryTab === "starred"
                        ? "还没有快捷访问文件，悬停任意文件点星标即可加入"
                        : "当前目录为空"}
                  </div>
                  <div class="dv-empty-sub">支持拖拽本地文件到窗口任意位置，自动高速存入 {currentTargetObj.name}</div>
                  <div style={{ display: "flex", gap: "8px", marginTop: "6px" }}>
                    <button
                      type="button"
                      class="dv-btn-blue"
                      onClick={() => onQuickUpload(currentTargetObj.nodeId, currentTargetObj.name, "files", currentFolderId)}
                    >
                      上传文件
                    </button>
                    {currentFolderId && (
                      <button type="button" class="dv-pill-outline" onClick={goBack}>
                        返回上一级
                      </button>
                    )}
                  </div>
                </div>
              ) : (
                <div class="dv-table-body">
                  {/* Folder Rows */}
                  {visibleFolders.map((folder) => {
                    const rowId = `folder:${folder.id}`;
                    const checked = selectedIds.has(rowId);
                    const fstat = folderStatsById.get(folder.id);
                    const itemCount = fstat?.count ?? 0;
                    const isDropHere = dropTargetId === folder.id;
                    return (
                      <div
                        key={rowId}
                        class={`dv-row ${checked ? "is-selected" : ""} ${isDropHere ? "is-drop-target" : ""}`}
                        draggable={true}
                        onDragStart={(e) => startDragFolder(e, folder.id)}
                        onDragEnd={endInternalDrag}
                        onDragOver={(e) => {
                          if (!dragPayload) return;
                          if (dragPayload.folderIds.some((fid) => isFolderDescendant(folder.id, fid))) return;
                          e.preventDefault();
                          e.stopPropagation();
                          setDropTargetId(folder.id);
                        }}
                        onDragLeave={() => {
                          if (dropTargetId === folder.id) setDropTargetId(null);
                        }}
                        onDrop={(e) => handleDropIntoFolder(e, folder.id)}
                        onContextMenu={(e) => openContextMenu(e, { kind: "folder", folder })}
                        onClick={() => pushLocation({ kind: "folder", folderId: folder.id })}
                      >
                        <div class="dv-col-name">
                          <label class="dv-checkbox-wrap" onClick={(e) => e.stopPropagation()}>
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleSelectOne(rowId)}
                              aria-label={`选择 ${folder.name}`}
                            />
                          </label>
                          <span class="dv-row-icon">
                            <DriveItemIcon kind="folder" size={32} />
                          </span>
                          <span class="dv-row-name-text" title={folder.name}>
                            {folder.name}
                          </span>
                          {isDropHere ? (
                            <span class="dv-drop-hint-chip">松开移入此目录</span>
                          ) : (
                            itemCount > 0 && <span class="dv-folder-count-chip">{itemCount} 项</span>
                          )}

                          {/* Hover Quick Actions (Image 2 style: Share/Send, Download, Rename, Delete) */}
                          <div class="dv-row-hover-actions" onClick={(e) => e.stopPropagation()}>
                            <button
                              type="button"
                              class="dv-hover-act-btn"
                              title="整目录互传给设备"
                              disabled={itemCount === 0}
                              onClick={() => handleSendFolder(folder)}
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
                              title="高速下载整个文件夹"
                              disabled={itemCount === 0}
                              onClick={() => handleDownloadFolder(folder)}
                            >
                              <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9">
                                <path d="M12 4v11m0 0l-4-4m4 4l4-4M5 19h14" stroke-linecap="round" stroke-linejoin="round" />
                              </svg>
                            </button>
                            <button
                              type="button"
                              class="dv-hover-act-btn"
                              title="重命名文件夹 (F2)"
                              onClick={() => {
                                setRenameFolderTarget(folder);
                                setRenameFolderValue(folder.name);
                              }}
                            >
                              <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9">
                                <path d="M12 20h9M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5z" stroke-linecap="round" stroke-linejoin="round" />
                              </svg>
                            </button>
                            <button
                              type="button"
                              class="dv-hover-act-btn is-danger"
                              title="移除虚拟文件夹（保留文件）"
                              onClick={() => handleDeleteFolder(folder)}
                            >
                              <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9">
                                <path d="M3 6h18M8 6V4h8v2m-9 0l1 14h8l1-14" stroke-linecap="round" stroke-linejoin="round" />
                              </svg>
                            </button>
                          </div>
                        </div>

                        <div class="dv-col-size dv-muted-cell">
                          {fstat && fstat.totalBytes > 0 ? formatNetdiskSize(fstat.totalBytes) : "-"}
                        </div>
                        <div class="dv-col-type dv-muted-cell">文件夹</div>
                        <div class="dv-col-time dv-muted-cell">{formatDotDate(fstat?.latestAt || folder.createdAt)}</div>
                      </div>
                    );
                  })}

                  {/* File Rows */}
                  {visibleFiles.map((file) => {
                    const fileKey = getFileKey(file);
                    const displayName = getDisplayName(file);
                    const rowId = `file:${fileKey}`;
                    const checked = selectedIds.has(rowId);
                    const isStarred = starredSet.has(fileKey);
                    const matchedHist = file.contentHash ? historyByHash.get(file.contentHash) : undefined;
                    const menuOpen = openRowMenuId === rowId;

                    return (
                      <div
                        key={rowId}
                        class={`dv-row ${checked ? "is-selected" : ""} ${menuOpen ? "is-menu-open" : ""}`}
                        draggable={true}
                        onDragStart={(e) => startDragFile(e, fileKey)}
                        onDragEnd={endInternalDrag}
                        onContextMenu={(e) => openContextMenu(e, { kind: "file", file })}
                        onClick={() =>
                          pushLocation({
                            kind: "file",
                            fileKey,
                            fromDeviceLabel: currentLoc.kind === "device" ? currentLoc.deviceLabel : undefined,
                          })
                        }
                      >
                        <div class="dv-col-name">
                          <label class="dv-checkbox-wrap" onClick={(e) => e.stopPropagation()}>
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleSelectOne(rowId)}
                              aria-label={`选择 ${displayName}`}
                            />
                          </label>
                          <span class="dv-row-icon">
                            <DriveItemIcon kind={inferDriveVisualKind(file.fileName)} size={32} />
                          </span>
                          <span class="dv-row-name-text" title={displayName}>
                            {displayName}
                          </span>
                          {isStarred && <span class="dv-star-indicator" title="已加入快捷访问">★</span>}
                          {(fileTags[fileKey] ?? []).slice(0, 2).map((tag) => (
                            <span key={tag} class="dv-row-tag-chip" title={`标签：#${tag}`}>
                              #{tag}
                            </span>
                          ))}

                          {/* Inline Hover Quick Actions (Exact Image 2 row overlay!) */}
                          <div class="dv-row-hover-actions" onClick={(e) => e.stopPropagation()}>
                            <button
                              type="button"
                              class="dv-hover-act-btn"
                              title="互传给互联设备"
                              disabled={file.available === false}
                              onClick={() => onOpenDispatchPicker(file)}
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
                              onClick={() => onDispatchFile(file, health?.nodeId, "本机")}
                            >
                              <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9">
                                <path d="M12 4v11m0 0l-4-4m4 4l4-4M5 19h14" stroke-linecap="round" stroke-linejoin="round" />
                              </svg>
                            </button>

                            <button
                              type="button"
                              class={`dv-hover-act-btn ${isStarred ? "is-starred" : ""}`}
                              title={isStarred ? "取消快捷访问" : "加入快捷访问"}
                              onClick={() => toggleStar(fileKey, displayName)}
                            >
                              <svg viewBox="0 0 24 24" width="15" height="15" fill={isStarred ? "currentColor" : "none"} stroke="currentColor" stroke-width="1.9">
                                <path d="M12 3l2.8 5.7 6.2.9-4.5 4.4 1.1 6.2L12 17.3 6.4 20.2l1.1-6.2L3 9.6l6.2-.9L12 3z" stroke-linejoin="round" />
                              </svg>
                            </button>

                            <button
                              type="button"
                              class="dv-hover-act-btn is-danger"
                              title="移入回收站 (Del)"
                              onClick={() => handleMoveToTrash([fileKey])}
                            >
                              <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9">
                                <path d="M3 6h18M8 6V4h8v2m-9 0l1 14h8l1-14" stroke-linecap="round" stroke-linejoin="round" />
                              </svg>
                            </button>

                            <div class="dv-popover-anchor">
                              <button
                                type="button"
                                class="dv-hover-act-btn"
                                title="更多操作"
                                onClick={() => setOpenRowMenuId(menuOpen ? null : rowId)}
                              >
                                <svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor">
                                  <circle cx="5" cy="12" r="1.7" />
                                  <circle cx="12" cy="12" r="1.7" />
                                  <circle cx="19" cy="12" r="1.7" />
                                </svg>
                              </button>

                              {menuOpen && (
                                <div class="dv-dropdown-menu is-row-menu">
                                  <button
                                    type="button"
                                    class="dv-dropdown-item"
                                    onClick={() => {
                                      setOpenRowMenuId(null);
                                      pushLocation({ kind: "file", fileKey });
                                    }}
                                  >
                                    查看文件详情
                                  </button>
                                  <button
                                    type="button"
                                    class="dv-dropdown-item"
                                    onClick={() => {
                                      setOpenRowMenuId(null);
                                      onDispatchFile(file, health?.nodeId, "本机");
                                    }}
                                  >
                                    高速下载到本机
                                  </button>
                                  <button
                                    type="button"
                                    class="dv-dropdown-item"
                                    onClick={() => {
                                      setOpenRowMenuId(null);
                                      onOpenDispatchPicker(file);
                                    }}
                                  >
                                    互传给其他设备
                                  </button>
                                  <button
                                    type="button"
                                    class="dv-dropdown-item"
                                    onClick={() => {
                                      setOpenRowMenuId(null);
                                      setMoveFileKeys([fileKey]);
                                      setMoveDestFolderId(fileFolderMap[fileKey] || "__root__");
                                    }}
                                  >
                                    移动到文件夹
                                  </button>
                                  <button
                                    type="button"
                                    class="dv-dropdown-item"
                                    onClick={() => {
                                      setOpenRowMenuId(null);
                                      setRenameFileTarget(file);
                                      setRenameFileValue(displayName);
                                    }}
                                  >
                                    <span>重命名显示名</span>
                                    <span class="dv-kbd-hint">F2</span>
                                  </button>
                                  <button
                                    type="button"
                                    class="dv-dropdown-item"
                                    onClick={() => {
                                      setOpenRowMenuId(null);
                                      handleMoveToVault([fileKey]);
                                    }}
                                  >
                                    移入隐藏空间
                                  </button>
                                  <button
                                    type="button"
                                    class="dv-dropdown-item is-danger"
                                    onClick={() => {
                                      setOpenRowMenuId(null);
                                      handleMoveToTrash([fileKey]);
                                    }}
                                  >
                                    <span>移入回收站</span>
                                    <span class="dv-kbd-hint">Del</span>
                                  </button>
                                  {file.contentHash && (
                                    <button
                                      type="button"
                                      class="dv-dropdown-item"
                                      onClick={() => {
                                        setOpenRowMenuId(null);
                                        handleCopyHash(file.contentHash);
                                      }}
                                    >
                                      复制 SHA-256 指纹
                                    </button>
                                  )}
                                  {matchedHist?.savedPath && (
                                    <button
                                      type="button"
                                      class="dv-dropdown-item"
                                      onClick={() => {
                                        setOpenRowMenuId(null);
                                        void window.fognasDesktop.revealPath(matchedHist.savedPath);
                                      }}
                                    >
                                      {isMac ? "在 Finder 中显示" : "打开本机位置"}
                                    </button>
                                  )}
                                </div>
                              )}
                            </div>
                          </div>
                        </div>

                        <div class="dv-col-size dv-muted-cell">{formatNetdiskSize(file.sizeBytes)}</div>
                        <div class="dv-col-type dv-muted-cell">{describeFileType(file.fileName)}</div>
                        <div class="dv-col-time dv-muted-cell">{formatDotDate(file.updatedAt)}</div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          ) : (
            /* ==================== GRID VIEW ==================== */
            <div class="dv-grid-wrap">
              <div class="dv-grid-summary">
                <label class="dv-checkbox-wrap" style={{ marginRight: "6px" }}>
                  <input type="checkbox" checked={allChecked} onChange={toggleSelectAll} aria-label="全选" />
                </label>
                <span>已全部加载，共 {totalVisibleCount} 个</span>
              </div>

              {totalVisibleCount === 0 ? (
                <div class="dv-empty-state">
                  <DriveItemIcon kind="folder" size={52} />
                  <div class="dv-empty-title">当前目录为空</div>
                </div>
              ) : (
                <div class="dv-grid-cards">
                  {visibleFolders.map((folder) => {
                    const rowId = `folder:${folder.id}`;
                    const checked = selectedIds.has(rowId);
                    const fstat = folderStatsById.get(folder.id);
                    const isDropHere = dropTargetId === folder.id;
                    return (
                      <div
                        key={rowId}
                        class={`dv-grid-card ${checked ? "is-selected" : ""} ${isDropHere ? "is-drop-target" : ""}`}
                        draggable={true}
                        onDragStart={(e) => startDragFolder(e, folder.id)}
                        onDragEnd={endInternalDrag}
                        onDragOver={(e) => {
                          if (!dragPayload) return;
                          if (dragPayload.folderIds.some((fid) => isFolderDescendant(folder.id, fid))) return;
                          e.preventDefault();
                          e.stopPropagation();
                          setDropTargetId(folder.id);
                        }}
                        onDragLeave={() => {
                          if (dropTargetId === folder.id) setDropTargetId(null);
                        }}
                        onDrop={(e) => handleDropIntoFolder(e, folder.id)}
                        onContextMenu={(e) => openContextMenu(e, { kind: "folder", folder })}
                        onClick={() => pushLocation({ kind: "folder", folderId: folder.id })}
                      >
                        <label class="dv-grid-check" onClick={(e) => e.stopPropagation()}>
                          <input type="checkbox" checked={checked} onChange={() => toggleSelectOne(rowId)} />
                        </label>
                        {fstat && fstat.count > 0 && (
                          <button
                            type="button"
                            class="dv-grid-dl-btn"
                            title="高速下载整个文件夹"
                            onClick={(e) => {
                              e.stopPropagation();
                              handleDownloadFolder(folder);
                            }}
                          >
                            ↓
                          </button>
                        )}
                        <div class="dv-grid-icon">
                          <DriveItemIcon kind="folder" size={56} />
                        </div>
                        <div class="dv-grid-name" title={folder.name}>{folder.name}</div>
                        <div class="dv-grid-meta">
                          {isDropHere ? "松开移入此目录" : fstat && fstat.count > 0 ? `${fstat.count} 项` : "空文件夹"}
                        </div>
                      </div>
                    );
                  })}

                  {visibleFiles.map((file) => {
                    const fileKey = getFileKey(file);
                    const displayName = getDisplayName(file);
                    const rowId = `file:${fileKey}`;
                    const checked = selectedIds.has(rowId);
                    return (
                      <div
                        key={rowId}
                        class={`dv-grid-card ${checked ? "is-selected" : ""}`}
                        draggable={true}
                        onDragStart={(e) => startDragFile(e, fileKey)}
                        onDragEnd={endInternalDrag}
                        onContextMenu={(e) => openContextMenu(e, { kind: "file", file })}
                        onClick={() =>
                          pushLocation({
                            kind: "file",
                            fileKey,
                            fromDeviceLabel: currentLoc.kind === "device" ? currentLoc.deviceLabel : undefined,
                          })
                        }
                      >
                        <label class="dv-grid-check" onClick={(e) => e.stopPropagation()}>
                          <input type="checkbox" checked={checked} onChange={() => toggleSelectOne(rowId)} />
                        </label>
                        <button
                          type="button"
                          class="dv-grid-dl-btn"
                          title="高速下载"
                          onClick={(e) => {
                            e.stopPropagation();
                            onDispatchFile(file, health?.nodeId, "本机");
                          }}
                        >
                          ↓
                        </button>
                        <div class="dv-grid-icon">
                          <DriveItemIcon kind={inferDriveVisualKind(file.fileName)} size={54} />
                        </div>
                        <div class="dv-grid-name" title={displayName}>{displayName}</div>
                        <div class="dv-grid-meta">
                          {formatNetdiskSize(file.sizeBytes)} · {describeFileType(file.fileName)}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </>
      )}

      {/* ==================== MODAL: NEW FOLDER ==================== */}
      {newFolderOpen && (
        <div class="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) setNewFolderOpen(false); }}>
          <div class="home-modal" style={{ maxWidth: "420px" }} role="dialog" aria-modal="true" aria-label="新建文件夹">
            <div class="home-modal-head">
              <div>
                <h2 class="home-title" style={{ fontSize: "16px" }}>新建文件夹</h2>
                <div class="home-sub">
                  位置：{newFolderParentId ? folderById.get(newFolderParentId)?.name || "子目录" : "全部文件根目录"}
                </div>
              </div>
              <button type="button" class="modal-close-btn" onClick={() => setNewFolderOpen(false)}>✕</button>
            </div>
            <input
              class="ui-input"
              placeholder="例如：——备份—— 或 高清视频"
              value={newFolderName}
              autoFocus
              onInput={(e) => setNewFolderName((e.target as HTMLInputElement).value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") handleCreateFolder();
              }}
            />
            <div class="form-actions">
              <button type="button" class="dv-pill-outline" onClick={() => setNewFolderOpen(false)}>取消</button>
              <button type="button" class="dv-btn-blue" onClick={handleCreateFolder}>创建</button>
            </div>
          </div>
        </div>
      )}

      {/* ==================== MODAL: RENAME FOLDER ==================== */}
      {renameFolderTarget && (
        <div class="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) setRenameFolderTarget(null); }}>
          <div class="home-modal" style={{ maxWidth: "420px" }} role="dialog" aria-modal="true" aria-label="重命名文件夹">
            <div class="home-modal-head">
              <div>
                <h2 class="home-title" style={{ fontSize: "16px" }}>重命名文件夹</h2>
                <div class="home-sub">原名称：{renameFolderTarget.name}</div>
              </div>
              <button type="button" class="modal-close-btn" onClick={() => setRenameFolderTarget(null)}>✕</button>
            </div>
            <input
              class="ui-input"
              value={renameFolderValue}
              autoFocus
              onInput={(e) => setRenameFolderValue((e.target as HTMLInputElement).value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") handleRenameFolder();
              }}
            />
            <div class="form-actions">
              <button type="button" class="dv-pill-outline" onClick={() => setRenameFolderTarget(null)}>取消</button>
              <button type="button" class="dv-btn-blue" onClick={handleRenameFolder}>保存</button>
            </div>
          </div>
        </div>
      )}

      {/* ==================== MODAL: MOVE FILES TO FOLDER ==================== */}
      {moveFileKeys && (
        <div class="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) setMoveFileKeys(null); }}>
          <div class="home-modal" style={{ maxWidth: "440px" }} role="dialog" aria-modal="true" aria-label="移动到文件夹">
            <div class="home-modal-head">
              <div>
                <h2 class="home-title" style={{ fontSize: "16px" }}>移动到文件夹</h2>
                <div class="home-sub">已选 {moveFileKeys.length} 个文件，选择目标目录</div>
              </div>
              <button type="button" class="modal-close-btn" onClick={() => setMoveFileKeys(null)}>✕</button>
            </div>
            <div class="dv-folder-picker">
              <button
                type="button"
                class={`dv-folder-pick-row ${moveDestFolderId === "__root__" ? "is-active" : ""}`}
                onClick={() => setMoveDestFolderId("__root__")}
              >
                <DriveItemIcon kind="folder" size={24} />
                <span>全部文件（根目录）</span>
              </button>
              {folders.map((fld) => (
                <button
                  key={fld.id}
                  type="button"
                  class={`dv-folder-pick-row ${moveDestFolderId === fld.id ? "is-active" : ""}`}
                  onClick={() => setMoveDestFolderId(fld.id)}
                >
                  <DriveItemIcon kind="folder" size={24} />
                  <span>{fld.name}</span>
                </button>
              ))}
              {folders.length === 0 && (
                <div class="cell-sub" style={{ padding: "8px 4px" }}>
                  还没有自定义文件夹，可先点击工具栏「新建文件夹」创建目录。
                </div>
              )}
            </div>
            <div class="form-actions">
              <button type="button" class="dv-pill-outline" onClick={() => setMoveFileKeys(null)}>取消</button>
              <button type="button" class="dv-btn-blue" onClick={handleConfirmMoveFiles}>确认移动</button>
            </div>
          </div>
        </div>
      )}

      {/* ==================== MODAL: RENAME FILE DISPLAY ALIAS ==================== */}
      {renameFileTarget && (
        <div class="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) setRenameFileTarget(null); }}>
          <div class="home-modal" style={{ maxWidth: "440px" }} role="dialog" aria-modal="true" aria-label="重命名文件显示名">
            <div class="home-modal-head">
              <div>
                <h2 class="home-title" style={{ fontSize: "16px" }}>重命名显示名</h2>
                <div class="home-sub">原 NAS 文件名：{renameFileTarget.fileName}（留空可恢复原名）</div>
              </div>
              <button type="button" class="modal-close-btn" onClick={() => setRenameFileTarget(null)}>✕</button>
            </div>
            <input
              class="ui-input"
              value={renameFileValue}
              autoFocus
              onInput={(e) => setRenameFileValue((e.target as HTMLInputElement).value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") handleRenameFile();
              }}
            />
            <div class="form-actions">
              <button type="button" class="dv-pill-outline" onClick={() => setRenameFileTarget(null)}>取消</button>
              <button type="button" class="dv-btn-blue" onClick={handleRenameFile}>保存</button>
            </div>
          </div>
        </div>
      )}

      {/* ==================== FLOATING RIGHT-CLICK CONTEXT MENU ==================== */}
      {contextMenu && (
        <div
          class="dv-context-menu"
          style={{ left: `${contextMenu.x}px`, top: `${contextMenu.y}px` }}
          onClick={(e) => e.stopPropagation()}
        >
          {contextMenu.target.kind === "folder" ? (
            (() => {
              const fld = contextMenu.target.folder;
              const fStat = folderStatsById.get(fld.id);
              const fCount = fStat?.count ?? 0;
              const fAvail = fStat?.availableCount ?? 0;
              return (
                <>
                  <div class="dv-ctx-header" title={fld.name}>{fld.name}</div>
                  <button
                    type="button"
                    class="dv-dropdown-item"
                    onClick={() => {
                      setContextMenu(null);
                      pushLocation({ kind: "folder", folderId: fld.id });
                    }}
                  >
                    <span>打开文件夹</span>
                    <span class="dv-kbd-hint">Enter</span>
                  </button>
                  <button
                    type="button"
                    class="dv-dropdown-item"
                    onClick={() => {
                      setContextMenu(null);
                      setNewFolderParentId(fld.id);
                      setNewFolderName("");
                      setNewFolderOpen(true);
                    }}
                  >
                    <span>新建子文件夹</span>
                  </button>
                  <div class="dv-ctx-sep" />
                  <button
                    type="button"
                    class="dv-dropdown-item"
                    disabled={fAvail === 0}
                    onClick={() => {
                      setContextMenu(null);
                      handleDownloadFolder(fld);
                    }}
                  >
                    <span>
                      {fAvail < fCount
                        ? `高速下载可拉取文件 (${fAvail}/${fCount})`
                        : `高速下载整个文件夹 (${fAvail})`}
                    </span>
                  </button>
                  <button
                    type="button"
                    class="dv-dropdown-item"
                    disabled={fAvail === 0}
                    onClick={() => {
                      setContextMenu(null);
                      handleSendFolder(fld);
                    }}
                  >
                    <span>整目录互传给设备 ({fAvail})</span>
                  </button>
                  <div class="dv-ctx-sep" />
                  <button
                    type="button"
                    class="dv-dropdown-item"
                    onClick={() => {
                      setContextMenu(null);
                      setRenameFolderTarget(fld);
                      setRenameFolderValue(fld.name);
                    }}
                  >
                    <span>重命名</span>
                    <span class="dv-kbd-hint">F2</span>
                  </button>
                  <button
                    type="button"
                    class="dv-dropdown-item is-danger"
                    disabled={fCount === 0}
                    onClick={() => {
                      setContextMenu(null);
                      const filesInDir = collectFilesInFolder(fld.id);
                      if (filesInDir.length > 0) {
                        handleMoveToTrash(filesInDir.map((f) => getFileKey(f)));
                      }
                    }}
                  >
                    <span>目录内文件移入回收站 ({fCount})</span>
                  </button>
                  <button
                    type="button"
                    class="dv-dropdown-item is-danger"
                    onClick={() => {
                      setContextMenu(null);
                      handleDeleteFolder(fld);
                    }}
                  >
                    <span>移除文件夹（保留文件）</span>
                  </button>
                </>
              );
            })()
          ) : (
            (() => {
              const f = contextMenu.target.file;
              const fk = getFileKey(f);
              const dname = getDisplayName(f);
              const isStar = starredSet.has(fk);
              const hist = f.contentHash ? historyByHash.get(f.contentHash) : undefined;
              return (
                <>
                  <div class="dv-ctx-header" title={dname}>{dname}</div>
                  <button
                    type="button"
                    class="dv-dropdown-item"
                    onClick={() => {
                      setContextMenu(null);
                      pushLocation({
                        kind: "file",
                        fileKey: fk,
                        fromDeviceLabel: currentLoc.kind === "device" ? currentLoc.deviceLabel : undefined,
                      });
                    }}
                  >
                    <span>查看文件详情</span>
                    <span class="dv-kbd-hint">Enter</span>
                  </button>
                  <button
                    type="button"
                    class="dv-dropdown-item"
                    disabled={f.available === false}
                    onClick={() => {
                      setContextMenu(null);
                      onDispatchFile(f, health?.nodeId, "本机");
                    }}
                  >
                    <span>高速下载到本机</span>
                  </button>
                  <button
                    type="button"
                    class="dv-dropdown-item"
                    disabled={f.available === false}
                    onClick={() => {
                      setContextMenu(null);
                      onOpenDispatchPicker(f);
                    }}
                  >
                    <span>互传给互联设备</span>
                  </button>
                  <div class="dv-ctx-sep" />
                  <button
                    type="button"
                    class="dv-dropdown-item"
                    onClick={() => {
                      setContextMenu(null);
                      setMoveFileKeys(selectedFiles.length > 1 ? selectedFiles.map((sf) => getFileKey(sf)) : [fk]);
                      setMoveDestFolderId(fileFolderMap[fk] || "__root__");
                    }}
                  >
                    <span>移动到文件夹</span>
                  </button>
                  <button
                    type="button"
                    class="dv-dropdown-item"
                    onClick={() => {
                      setContextMenu(null);
                      setRenameFileTarget(f);
                      setRenameFileValue(dname);
                    }}
                  >
                    <span>重命名显示名</span>
                    <span class="dv-kbd-hint">F2</span>
                  </button>
                  <button
                    type="button"
                    class="dv-dropdown-item"
                    onClick={() => {
                      setContextMenu(null);
                      toggleStar(fk, dname);
                    }}
                  >
                    <span>{isStar ? "取消快捷访问" : "加入快捷访问"}</span>
                  </button>
                  <button
                    type="button"
                    class="dv-dropdown-item"
                    onClick={() => {
                      setContextMenu(null);
                      handleMoveToVault(selectedFiles.length > 1 ? selectedFiles.map((sf) => getFileKey(sf)) : [fk]);
                    }}
                  >
                    <span>移入隐藏空间</span>
                  </button>
                  <button
                    type="button"
                    class="dv-dropdown-item is-danger"
                    onClick={() => {
                      setContextMenu(null);
                      handleMoveToTrash(selectedFiles.length > 1 ? selectedFiles.map((sf) => getFileKey(sf)) : [fk]);
                    }}
                  >
                    <span>移入回收站</span>
                    <span class="dv-kbd-hint">Del</span>
                  </button>
                  {f.contentHash && (
                    <button
                      type="button"
                      class="dv-dropdown-item"
                      onClick={() => {
                        setContextMenu(null);
                        handleCopyHash(f.contentHash);
                      }}
                    >
                      <span>复制 SHA-256 指纹</span>
                    </button>
                  )}
                  {hist?.savedPath && (
                    <button
                      type="button"
                      class="dv-dropdown-item"
                      onClick={() => {
                        setContextMenu(null);
                        void window.fognasDesktop.revealPath(hist.savedPath);
                      }}
                    >
                      <span>{isMac ? "在 Finder 中显示" : "打开本机位置"}</span>
                    </button>
                  )}
                </>
              );
            })()
          )}
        </div>
      )}

      {/* ==================== MODAL: AUTO BACKUP MANAGER ==================== */}
      {backupModalOpen && (
        <AutoBackupModal
          rules={backupRules}
          meshDevices={meshDevices}
          defaultTargetDevice={defaultTargetDevice}
          folders={folders}
          onClose={() => setBackupModalOpen(false)}
          onAddRule={onAddBackupRule}
          onUpdateRule={onUpdateBackupRule}
          onDeleteRule={onDeleteBackupRule}
          onScanRule={onScanBackupRule}
          onToast={onToast}
        />
      )}

      {/* ==================== MODAL: CLOUD ADD (OFFLINE URL FETCH) ==================== */}
      {cloudAddModalOpen && (
        <CloudAddModal
          meshDevices={meshDevices}
          defaultTargetDevice={defaultTargetDevice}
          initialTargetNodeId={sendTargetDevice}
          folders={folders}
          initialFolderId={currentFolderId}
          activeTransfers={activeTransfers}
          history={history}
          onClose={() => setCloudAddModalOpen(false)}
          onProbeUrls={onProbeCloudAdd}
          onStartCloudAdd={onStartCloudAdd}
          onCancelTransfer={onCancelTransfer}
          onNavigateTransfers={() => onNavigateTab("transfers")}
          onToast={onToast}
        />
      )}
    </section>
  );
}
