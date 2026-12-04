import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import type {
  AutoBackupRule,
  CompletedTransferRecord,
  DriveCatalogState,
  ReceiverConfig,
} from "../shared/types.js";

export function defaultDataHome(): string {
  if (process.env.FOGNAS_HOME && process.env.FOGNAS_HOME.trim()) {
    return path.resolve(process.env.FOGNAS_HOME.trim());
  }
  if (process.platform === "darwin") {
    return path.join(os.homedir(), "Library", "Application Support", "FogNAS");
  }
  if (process.platform === "win32") {
    const appData = process.env.APPDATA || path.join(os.homedir(), "AppData", "Roaming");
    return path.join(appData, "FogNAS");
  }
  return path.join(os.homedir(), ".fognas");
}

export function defaultDownloadsDir(): string {
  return path.join(os.homedir(), "Downloads", "FogNAS");
}

export function defaultDeviceName(): string {
  const host = os.hostname().replace(/[^A-Za-z0-9_.-]/g, "-").slice(0, 32) || "desktop";
  const prefix = process.platform === "darwin" ? "mac" : process.platform === "win32" ? "win" : "linux";
  return `fognas-${prefix}-${host}`.toLowerCase();
}

export interface StoredDriveCatalog extends DriveCatalogState {
  vaultPasscodeHash?: string;
}

export interface StoredAutoBackupRule extends Omit<AutoBackupRule, "syncedFilesCount"> {
  syncedFingerprints: Record<string, { size: number; mtimeMs: number }>;
}

export class ReceiverStore {
  readonly homeRoot: string;
  readonly configPath: string;
  readonly historyPath: string;
  readonly driveCatalogPath: string;
  readonly backupRulesPath: string;
  readonly certsDir: string;

  constructor(homeRoot: string) {
    this.homeRoot = path.resolve(homeRoot);
    this.configPath = path.join(this.homeRoot, "config.json");
    this.historyPath = path.join(this.homeRoot, "history.json");
    this.driveCatalogPath = path.join(this.homeRoot, "drive-catalog.json");
    this.backupRulesPath = path.join(this.homeRoot, "auto-backup.json");
    this.certsDir = path.join(this.homeRoot, "certs");
    fs.mkdirSync(this.homeRoot, { recursive: true });
    fs.mkdirSync(this.certsDir, { recursive: true });
  }

  defaultConfig(): ReceiverConfig {
    return {
      controlUrl: "https://v.fogidc.com",
      nodeId: "",
      nodeToken: "",
      providerCaPath: path.join(this.certsDir, "provider-ca.pem"),
      outputDir: defaultDownloadsDir(),
      defaultTargetNodeId: "fs-cn-synology-sa6400",
      defaultTargetLabel: "群晖 NAS",
      pollIntervalSec: 10,
      maxConcurrentPlans: 3,
      maxConcurrentUploads: 3,
      useRustSidecar: true,
      enableMicroBundles: true,
      dynamicScheduling: true,
      preserveFilename: true,
      theme: "vibe-matte",
      deviceName: defaultDeviceName(),
      minimizeToTray: true,
    };
  }

  loadConfig(): ReceiverConfig {
    const defaults = this.defaultConfig();
    if (!fs.existsSync(this.configPath)) return defaults;
    try {
      const parsed = JSON.parse(fs.readFileSync(this.configPath, "utf8")) as Partial<ReceiverConfig>;
      return {
        ...defaults,
        ...parsed,
        pollIntervalSec: Math.min(120, Math.max(3, Number(parsed.pollIntervalSec ?? defaults.pollIntervalSec))),
        maxConcurrentPlans: Math.min(
          8,
          Math.max(1, Number(parsed.maxConcurrentPlans ?? defaults.maxConcurrentPlans)),
        ),
        maxConcurrentUploads: Math.min(
          6,
          Math.max(
            1,
            Number.isFinite(Number(parsed.maxConcurrentUploads))
              ? Math.floor(Number(parsed.maxConcurrentUploads))
              : defaults.maxConcurrentUploads ?? 3,
          ),
        ),
      };
    } catch {
      return defaults;
    }
  }

  saveConfig(next: ReceiverConfig): ReceiverConfig {
    fs.mkdirSync(this.homeRoot, { recursive: true });
    const tmp = `${this.configPath}.${process.pid}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(next, null, 2), { encoding: "utf8", mode: 0o600 });
    fs.renameSync(tmp, this.configPath);
    return next;
  }

  saveProviderCaPem(pemText: string): string {
    const trimmed = pemText.trim();
    if (!trimmed.includes("-----BEGIN CERTIFICATE-----") || trimmed.toUpperCase().includes("PRIVATE KEY")) {
      throw new Error("Invalid Provider CA certificate PEM (must contain public CERTIFICATE blocks only)");
    }
    const target = path.join(this.certsDir, "provider-ca.pem");
    fs.writeFileSync(target, `${trimmed}\n`, { encoding: "utf8", mode: 0o644 });
    return target;
  }

  loadHistory(): CompletedTransferRecord[] {
    if (!fs.existsSync(this.historyPath)) return [];
    try {
      const parsed = JSON.parse(fs.readFileSync(this.historyPath, "utf8")) as CompletedTransferRecord[];
      return Array.isArray(parsed) ? parsed.slice(0, 200) : [];
    } catch {
      return [];
    }
  }

  appendHistory(record: CompletedTransferRecord): CompletedTransferRecord[] {
    const existing = this.loadHistory().filter((item) => item.planId !== record.planId);
    const updated = [record, ...existing].slice(0, 200);
    const tmp = `${this.historyPath}.${process.pid}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(updated, null, 2), { encoding: "utf8", mode: 0o600 });
    fs.renameSync(tmp, this.historyPath);
    return updated;
  }

  loadDriveCatalog(): StoredDriveCatalog {
    const empty: StoredDriveCatalog = {
      folders: [],
      fileFolders: {},
      starredKeys: [],
      fileAliases: {},
      fileNotes: {},
      fileTags: {},
      trashedFiles: {},
      purgedKeys: [],
      vaultKeys: [],
    };
    if (!fs.existsSync(this.driveCatalogPath)) return empty;
    try {
      const parsed = JSON.parse(fs.readFileSync(this.driveCatalogPath, "utf8")) as Partial<StoredDriveCatalog>;
      return {
        folders: Array.isArray(parsed.folders) ? parsed.folders : [],
        fileFolders:
          parsed.fileFolders && typeof parsed.fileFolders === "object" && !Array.isArray(parsed.fileFolders)
            ? parsed.fileFolders
            : {},
        starredKeys: Array.isArray(parsed.starredKeys) ? parsed.starredKeys : [],
        fileAliases:
          parsed.fileAliases && typeof parsed.fileAliases === "object" && !Array.isArray(parsed.fileAliases)
            ? parsed.fileAliases
            : {},
        fileNotes:
          parsed.fileNotes && typeof parsed.fileNotes === "object" && !Array.isArray(parsed.fileNotes)
            ? parsed.fileNotes
            : {},
        fileTags:
          parsed.fileTags && typeof parsed.fileTags === "object" && !Array.isArray(parsed.fileTags)
            ? parsed.fileTags
            : {},
        trashedFiles:
          parsed.trashedFiles && typeof parsed.trashedFiles === "object" && !Array.isArray(parsed.trashedFiles)
            ? parsed.trashedFiles
            : {},
        purgedKeys: Array.isArray(parsed.purgedKeys) ? parsed.purgedKeys : [],
        vaultKeys: Array.isArray(parsed.vaultKeys) ? parsed.vaultKeys : [],
        vaultPasscodeHash:
          typeof parsed.vaultPasscodeHash === "string" && parsed.vaultPasscodeHash.startsWith("scrypt$")
            ? parsed.vaultPasscodeHash
            : undefined,
        autoOrganizedVersion:
          typeof parsed.autoOrganizedVersion === "number" ? parsed.autoOrganizedVersion : undefined,
      };
    } catch {
      return empty;
    }
  }

  saveDriveCatalog(catalog: StoredDriveCatalog): StoredDriveCatalog {
    fs.mkdirSync(this.homeRoot, { recursive: true });
    const clean: StoredDriveCatalog = {
      folders: Array.isArray(catalog.folders) ? catalog.folders : [],
      fileFolders: catalog.fileFolders && typeof catalog.fileFolders === "object" ? catalog.fileFolders : {},
      starredKeys: Array.isArray(catalog.starredKeys) ? catalog.starredKeys : [],
      fileAliases: catalog.fileAliases && typeof catalog.fileAliases === "object" ? catalog.fileAliases : {},
      fileNotes: catalog.fileNotes && typeof catalog.fileNotes === "object" ? catalog.fileNotes : {},
      fileTags: catalog.fileTags && typeof catalog.fileTags === "object" ? catalog.fileTags : {},
      trashedFiles: catalog.trashedFiles && typeof catalog.trashedFiles === "object" ? catalog.trashedFiles : {},
      purgedKeys: Array.isArray(catalog.purgedKeys) ? catalog.purgedKeys : [],
      vaultKeys: Array.isArray(catalog.vaultKeys) ? catalog.vaultKeys : [],
      vaultPasscodeHash:
        typeof catalog.vaultPasscodeHash === "string" && catalog.vaultPasscodeHash.startsWith("scrypt$")
          ? catalog.vaultPasscodeHash
          : undefined,
      autoOrganizedVersion: catalog.autoOrganizedVersion,
    };
    const tmp = `${this.driveCatalogPath}.${process.pid}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(clean, null, 2), { encoding: "utf8", mode: 0o600 });
    fs.renameSync(tmp, this.driveCatalogPath);
    return clean;
  }

  loadBackupRules(): StoredAutoBackupRule[] {
    if (!fs.existsSync(this.backupRulesPath)) return [];
    try {
      const parsed = JSON.parse(fs.readFileSync(this.backupRulesPath, "utf8")) as unknown;
      if (!Array.isArray(parsed)) return [];
      return parsed
        .filter((item): item is Partial<StoredAutoBackupRule> => Boolean(item && typeof item === "object"))
        .filter((item) => typeof item.id === "string" && typeof item.localDir === "string")
        .map((item) => ({
          id: item.id!,
          localDir: item.localDir!,
          label: typeof item.label === "string" && item.label.trim() ? item.label.trim() : path.basename(item.localDir!),
          targetNodeId: typeof item.targetNodeId === "string" ? item.targetNodeId : "fs-cn-synology-sa6400",
          targetLabel: typeof item.targetLabel === "string" ? item.targetLabel : "群晖 NAS",
          targetFolderId: typeof item.targetFolderId === "string" ? item.targetFolderId : null,
          intervalMinutes: Math.max(1, Math.min(1440, Number(item.intervalMinutes ?? 30))),
          enabled: Boolean(item.enabled),
          ignoreHidden: item.ignoreHidden !== false,
          maxFileSizeMb: Math.max(0, Number(item.maxFileSizeMb ?? 0)),
          createdAt: typeof item.createdAt === "string" ? item.createdAt : new Date().toISOString(),
          lastScanAt: typeof item.lastScanAt === "string" ? item.lastScanAt : null,
          lastUploadCount: Number(item.lastUploadCount ?? 0),
          lastSkippedCount: Number(item.lastSkippedCount ?? 0),
          lastError: typeof item.lastError === "string" ? item.lastError : null,
          totalBackedUpCount: Number(item.totalBackedUpCount ?? 0),
          syncedFingerprints:
            item.syncedFingerprints && typeof item.syncedFingerprints === "object" && !Array.isArray(item.syncedFingerprints)
              ? item.syncedFingerprints
              : {},
        }));
    } catch {
      return [];
    }
  }

  saveBackupRules(rules: StoredAutoBackupRule[]): StoredAutoBackupRule[] {
    fs.mkdirSync(this.homeRoot, { recursive: true });
    const tmp = `${this.backupRulesPath}.${process.pid}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(rules, null, 2), { encoding: "utf8", mode: 0o600 });
    fs.renameSync(tmp, this.backupRulesPath);
    return rules;
  }
}
