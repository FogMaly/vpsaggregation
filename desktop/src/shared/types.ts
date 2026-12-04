export type DesktopThemeId = "obsidian" | "graphite" | "vibe-matte" | "paper";

export interface ReceiverConfig {
  controlUrl: string;
  nodeId: string;
  nodeToken: string;
  providerCaPath: string;
  outputDir: string;
  defaultTargetNodeId: string;
  defaultTargetLabel: string;
  pollIntervalSec: number;
  maxConcurrentPlans: number;
  maxConcurrentUploads?: number;
  useRustSidecar?: boolean;
  enableMicroBundles?: boolean;
  dynamicScheduling: boolean;
  preserveFilename: boolean;
  theme: DesktopThemeId;
  deviceName: string;
  minimizeToTray: boolean;
}

export interface MeshDeviceItem {
  nodeId: string;
  name: string;
  kind: "nas" | "windows" | "macos" | "linux";
  online: boolean;
  isCurrentDevice: boolean;
  isDefaultTarget: boolean;
  storageFreeGb?: number;
  storageTotalGb?: number;
  lastSeenAt: string;
}

export interface DriveFileItem {
  contentHash: string;
  fileName: string;
  sizeBytes: number;
  updatedAt: string;
  storedOnLabel: string;
  category: "archive" | "video" | "document" | "other";
  available?: boolean;
  landed?: boolean;
  landedNodeId?: string | null;
  landedAt?: string | null;
  libraryPath?: string | null;
}

export interface DriveFolderEntry {
  id: string;
  name: string;
  parentId: string | null;
  createdAt: string;
}

export interface TrashedFileMeta {
  trashedAt: string;
  previousFolderId: string | null;
}

export interface DriveCatalogState {
  folders: DriveFolderEntry[];
  fileFolders: Record<string, string>;
  starredKeys: string[];
  fileAliases?: Record<string, string>;
  fileNotes?: Record<string, string>;
  fileTags?: Record<string, string[]>;
  trashedFiles?: Record<string, TrashedFileMeta>;
  purgedKeys?: string[];
  vaultKeys?: string[];
  hasVaultPasscode?: boolean;
  autoOrganizedVersion?: number;
}

export interface LocalFilePreviewInfo {
  available: boolean;
  kind: "video" | "audio" | "image" | "text" | "unsupported" | "none";
  reason?: "not_local" | "missing_on_disk" | "unsupported_type";
  fileName?: string;
  mimeType?: string;
  sizeBytes?: number;
  savedPath?: string;
  mediaToken?: string;
  daemonPort?: number;
  textPreview?: string;
  truncated?: boolean;
}

export interface TrafficDayStat {
  date: string;
  label: string;
  bytes: number;
  gb: number;
  transfers: number;
  avgMbps: number;
}

export interface DesktopTrafficSummary {
  days: number;
  totalBytes: number;
  totalGb: number;
  totalTransfers: number;
  avgMbps: number;
  onlineDevices: number;
  totalDevices: number;
  daily: TrafficDayStat[];
}

export interface DesktopDispatchResult {
  requestId: string;
  planId: string | null;
  targetNodeId: string;
  contentHash: string;
  fileName: string;
  sizeBytes: number;
  status: string;
}

export interface EndpointCandidate {
  url: string;
  path_type?: string;
  transport_mode?: string;
  transport_security?: string;
  candidate_index?: number;
}

export interface PlannedProvider {
  provider_id: string;
  endpoint_candidates: EndpointCandidate[];
  parallelism_cap?: number;
  rate_allocation?: {
    parallelism_cap?: number;
  };
  rate_policy?: {
    parallelism_cap?: number;
  };
}

export interface PlannedChunk {
  chunk_id: string;
  ordinal: number;
  offset: number;
  length: number;
  provider_id: string;
  alternate_provider_ids: string[];
  sha256: string | null;
}

export interface DownloadPlanPayload {
  plan_id: string;
  request_id: string;
  consumer_id: string;
  content_hash: string;
  file_name?: string | null;
  strategy: string;
  selected_providers_json: string;
  chunks_json?: string | null;
  auth_tokens_json?: string | null;
  total_bytes: number;
  requested_offset: number;
  requested_length: number;
  chunk_size?: number | null;
  parallelism: number;
  progress_bytes?: number;
  status: string;
  chunk_reassignment?: boolean;
  lease_expires_at?: string | null;
  expires_at?: string | null;
}

export type ChunkLiveStatus = "pending" | "downloading" | "hedging" | "completed" | "failed";

export interface ChunkLiveState {
  chunkId: string;
  ordinal: number;
  offset: number;
  length: number;
  bytesCompleted: number;
  status: ChunkLiveStatus;
  plannedProviderId: string;
  activeProviderId: string | null;
  completedProviderId: string | null;
  hedged: boolean;
}

export interface ProviderLiveStats {
  providerId: string;
  parallelismCap: number;
  activeLanes: number;
  completedChunks: number;
  bytesDownloaded: number;
  speedMbps: number;
  failures: number;
  benched: boolean;
}

export interface ActiveTransferSnapshot {
  planId: string;
  requestId: string;
  direction?: "download" | "upload";
  targetLabel?: string;
  sourceUrl?: string;
  fileName: string;
  contentHash: string;
  totalBytes: number;
  downloadedBytes: number;
  progressPct: number;
  speedMbps: number;
  etaSeconds: number | null;
  parallelism: number;
  status:
    | "queued"
    | "fetching_url"
    | "waiting_space"
    | "claiming"
    | "hashing"
    | "uploading"
    | "downloading"
    | "verifying"
    | "paused"
    | "cancelling";
  startedAt: string;
  updatedAt: string;
  reassignedChunks: number;
  hedgesStarted: number;
  hedgesWon: number;
  resumedChunks: number;
  chunks: ChunkLiveState[];
  providers: ProviderLiveStats[];
}

export interface CompletedTransferRecord {
  planId: string;
  requestId: string;
  direction?: "download" | "upload";
  targetLabel?: string;
  sourceUrl?: string;
  fileName: string;
  savedPath: string;
  contentHash: string;
  actualHash: string;
  sizeBytes: number;
  durationMs: number;
  avgMbps: number;
  status: "completed" | "failed" | "cancelled";
  errorMessage?: string;
  completedAt: string;
  reassignedChunks: number;
  hedgesWon: number;
  providersUsed: Record<string, number>;
}

export interface CloudAddProbeItem {
  url: string;
  finalUrl: string;
  ok: boolean;
  statusCode?: number;
  fileName: string;
  sizeBytes: number | null;
  contentType: string;
  supportsRange: boolean;
  isHtmlWarning?: boolean;
  error?: string;
}

export interface CloudAddStartItem {
  url: string;
  fileName?: string;
}

export interface CloudAddStartPayload {
  items: CloudAddStartItem[];
  targetNodeId?: string;
  targetFolderId?: string | null;
  keepLocalCopy?: boolean;
}

export interface CloudAddStartResult {
  queued: number;
  taskIds: string[];
  targetNodeId: string;
  targetLabel: string;
}

export interface NativeFileDropEvent {
  kind: "enter" | "over" | "drop" | "leave";
  paths?: string[];
  /** Number of dragged items, known on "enter" before any path is. */
  count?: number;
  x?: number;
  y?: number;
}

export interface DesktopUploadStartPayload {
  filePaths: string[];
  targetNodeId?: string;
  targetFolderId?: string | null;
  targetFolder?: string | null;
  concurrency?: number;
  preferRustEngine?: boolean;
  enableMicroBundles?: boolean;
}

export interface DesktopUploadStartResult {
  queued: number;
  skipped: number;
  targetNodeId: string;
  targetLabel: string;
  engine?: "rust_sidecar" | "typescript";
}

export interface DaemonLogEntry {
  id: number;
  at: string;
  level: "info" | "warn" | "error";
  scope: string;
  message: string;
}

export interface DaemonHealthSnapshot {
  ok: boolean;
  service: "fognasd";
  pid: number;
  port: number;
  version: string;
  buildHash: string;
  platform: NodeJS.Platform;
  arch: string;
  uptimeSec: number;
  configured: boolean;
  polling: boolean;
  paused: boolean;
  controlUrl: string;
  nodeId: string;
  deviceName: string;
  outputDir: string;
  hasProviderCa: boolean;
  lastHeartbeatAt: string | null;
  lastHeartbeatError: string | null;
  lastPollAt: string | null;
  lastPollError: string | null;
  activeCount: number;
  completedCount: number;
  aggregateSpeedMbps: number;
  rustSidecarAvailable?: boolean;
}

export interface AutoBackupRule {
  id: string;
  localDir: string;
  label: string;
  targetNodeId: string;
  targetLabel: string;
  targetFolderId: string | null;
  intervalMinutes: number;
  enabled: boolean;
  ignoreHidden: boolean;
  maxFileSizeMb: number;
  createdAt: string;
  lastScanAt: string | null;
  lastUploadCount: number;
  lastSkippedCount: number;
  lastError: string | null;
  totalBackedUpCount: number;
  syncedFilesCount: number;
}

export interface AutoBackupRuleCreatePayload {
  localDir: string;
  label?: string;
  targetNodeId?: string;
  targetFolderId?: string | null;
  intervalMinutes?: number;
  enabled?: boolean;
  ignoreHidden?: boolean;
  maxFileSizeMb?: number;
}

export interface AutoBackupScanResult {
  ruleId: string;
  dryRun: boolean;
  pendingCount: number;
  pendingBytes: number;
  unchangedCount: number;
  skippedCount: number;
  queuedCount: number;
  sampleFiles: string[];
  state: DaemonFullState;
}

/** One row of the read-only NAS tree: volume -> account -> folders -> files. */
export interface NasStorageEntry {
  name: string;
  path: string;
  kind: "volume" | "dir" | "file";
  size_bytes?: number | null;
  modified_at?: string | null;
  capacity_total_bytes?: number | null;
  capacity_available_bytes?: number | null;
}

export interface NasStorageListing {
  path: string;
  parent?: string | null;
  entries: NasStorageEntry[];
}

export interface DaemonFullState {
  health: DaemonHealthSnapshot;
  config: Omit<ReceiverConfig, "nodeToken"> & { hasNodeToken: boolean; nodeTokenPreview: string };
  devices: MeshDeviceItem[];
  cloudFiles: DriveFileItem[];
  driveCatalog: DriveCatalogState;
  backupRules: AutoBackupRule[];
  traffic: DesktopTrafficSummary | null;
  activeTransfers: ActiveTransferSnapshot[];
  history: CompletedTransferRecord[];
  logs: DaemonLogEntry[];
}

export interface CredentialBundleImport {
  controlUrl: string;
  nodeId: string;
  nodeToken: string;
  providerCaPem?: string;
  deviceName?: string;
  outputDir?: string;
}

export interface AccountRegisterPayload {
  controlUrl: string;
  username: string;
  password: string;
  deviceName: string;
  region?: string;
  outputDir?: string;
  providerCaPem?: string;
}

export interface ExternalStoragePoolItem {
  poolId: string;
  name: string;
  memberCount: number;
}

export interface ExternalProviderReadinessItem {
  nodeId: string;
  name: string;
  region: string;
  ipAddress: string;
  tier: number;
  tags: string[];
  transportMode: "direct_https" | "reverse_relay";
  heartbeatOnline: boolean;
  storagePoolAuthorized: boolean;
  poolIds: string[];
  dataPlaneHealthy: boolean;
  dataPlaneStale: boolean;
  providerStatus: string;
  providerVerifiedUp: boolean;
  uploadCandidate: boolean;
  readyForDownload: boolean;
  hasHttpsEndpoint: boolean;
  endpointBase: string | null;
  lastSeenAt: string;
  blockingReasons: string[];
}

export interface ExternalNodesReadinessSnapshot {
  supported: boolean;
  error?: string;
  directHttpsEnabled: boolean;
  defaultTlsPort: number;
  reverseRelayOrigin: string;
  allowCnUploadProviders: boolean;
  allowUserDeviceUploadProviders: boolean;
  storagePools: ExternalStoragePoolItem[];
  summary: {
    totalProviders: number;
    readyProviders: number;
    uploadReadyProviders: number;
    unverifiedProviders: number;
    unauthorizedProviders: number;
    reverseRelayProviders: number;
  };
  nodes: ExternalProviderReadinessItem[];
}

export interface ReverseProviderRelayConfig {
  control_url: string;
  node_id: string;
  relay_origin: string;
  ssh_host: string;
  ssh_user: string;
  ssh_port: number;
  remote_port: number;
}

export type ReverseProviderRunState = "unconfigured" | "disabled" | "running" | "stopped" | "error";

export interface ReverseProviderStatus {
  supported: boolean;
  platform: NodeJS.Platform;
  relayDir: string;
  shareDir: string;
  pythonAvailable: boolean;
  pythonVersion: string;
  sshAvailable: boolean;
  sshPath: string;
  enabled: boolean;
  runState: ReverseProviderRunState;
  pid: number | null;
  startedAt: string | null;
  lastExitCode: number | null;
  lastError: string | null;
  files: {
    relayJson: boolean;
    nodeToken: boolean;
    privateKey: boolean;
    publicKey: boolean;
    knownHosts: boolean;
    providerCa: boolean;
  };
  publicKey: string;
  config: ReverseProviderRelayConfig | null;
  shareStats: {
    fileCount: number;
    totalBytes: number;
  };
  recentLogs: string[];
}

export interface ReverseProviderConfigurePayload {
  controlUrl?: string;
  nodeId: string;
  relayOrigin: string;
  sshHost: string;
  sshUser: string;
  sshPort: number;
  remotePort: number;
  knownHosts?: string;
  nodeToken?: string;
  useDaemonToken?: boolean;
  enabled?: boolean;
}
