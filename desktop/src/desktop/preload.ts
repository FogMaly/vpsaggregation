import { clipboard, contextBridge, ipcRenderer, webUtils } from "electron";
import type {
  AccountRegisterPayload,
  AutoBackupRule,
  AutoBackupRuleCreatePayload,
  AutoBackupScanResult,
  CloudAddProbeItem,
  CloudAddStartPayload,
  CloudAddStartResult,
  CredentialBundleImport,
  DaemonFullState,
  DaemonHealthSnapshot,
  DesktopDispatchResult,
  DesktopUploadStartPayload,
  DesktopUploadStartResult,
  DriveCatalogState,
  ExternalNodesReadinessSnapshot,
  LocalFilePreviewInfo,
  NasStorageListing,
  NativeFileDropEvent,
  ReceiverConfig,
  ReverseProviderConfigurePayload,
  ReverseProviderStatus,
} from "../shared/types.js";

const fognasDesktopApi = {
  readClipboard: () => clipboard.readText(),
  writeClipboard: (text: string) => clipboard.writeText(text || ""),

  windowControl: (action: "minimize" | "maximize" | "close" | "isMaximized") =>
    ipcRenderer.invoke("win:control", action),
  osInfo: () =>
    ipcRenderer.invoke("os:info") as Promise<{
      platform: NodeJS.Platform;
      arch: string;
      version: string;
      buildHash: string;
      homeRoot: string;
    }>,
  pickDirectory: (title?: string) => ipcRenderer.invoke("os:pickDirectory", title) as Promise<string | null>,
  pickFiles: (title?: string) => ipcRenderer.invoke("os:pickFiles", title) as Promise<string[]>,
  getDroppedFilePath: (file: File) => {
    try {
      return webUtils.getPathForFile(file) || "";
    } catch {
      return "";
    }
  },
  pickTextFile: (title?: string) =>
    ipcRenderer.invoke("os:pickTextFile", title) as Promise<{ filePath: string; content: string } | null>,
  revealPath: (targetPath: string) => ipcRenderer.invoke("os:revealPath", targetPath) as Promise<boolean>,
  openExternal: (url: string) => ipcRenderer.invoke("os:openExternal", url) as Promise<boolean>,

  getState: () => ipcRenderer.invoke("daemon:state") as Promise<DaemonFullState>,
  pollNow: () => ipcRenderer.invoke("daemon:poll") as Promise<{ queued: number; active: number }>,
  sendHeartbeat: () => ipcRenderer.invoke("daemon:heartbeat") as Promise<DaemonHealthSnapshot>,
  setPaused: (paused: boolean) => ipcRenderer.invoke("daemon:pause", paused) as Promise<DaemonHealthSnapshot>,
  updateSettings: (patch: Partial<ReceiverConfig> & { providerCaPem?: string }) =>
    ipcRenderer.invoke("daemon:settings", patch) as Promise<DaemonFullState>,
  onboardBundle: (payload: CredentialBundleImport) =>
    ipcRenderer.invoke("daemon:onboardBundle", payload) as Promise<{ note: string; state: DaemonFullState }>,
  onboardAccount: (payload: AccountRegisterPayload) =>
    ipcRenderer.invoke("daemon:onboardAccount", payload) as Promise<{ note: string; state: DaemonFullState }>,
  syncWorkspace: () => ipcRenderer.invoke("daemon:syncWorkspace") as Promise<DaemonFullState>,
  browseNas: (nasPath: string) => ipcRenderer.invoke("daemon:browseNas", nasPath) as Promise<NasStorageListing>,
  updateDriveCatalog: (patch: Partial<DriveCatalogState>) =>
    ipcRenderer.invoke("daemon:updateDriveCatalog", patch) as Promise<DaemonFullState>,
  autoOrganizeDrive: (force = true) =>
    ipcRenderer.invoke("daemon:autoOrganizeDrive", { force }) as Promise<{
      movedCount: number;
      folderCount: number;
      state: DaemonFullState;
    }>,
  setupVaultPasscode: (payload: { passcode: string; currentPasscode?: string }) =>
    ipcRenderer.invoke("daemon:setupVaultPasscode", payload) as Promise<DaemonFullState>,
  verifyVaultPasscode: (passcode: string) =>
    ipcRenderer.invoke("daemon:verifyVaultPasscode", { passcode }) as Promise<{ ok: boolean }>,
  addBackupRule: (payload: AutoBackupRuleCreatePayload) =>
    ipcRenderer.invoke("daemon:addBackupRule", payload) as Promise<DaemonFullState>,
  updateBackupRule: (
    id: string,
    patch: Partial<
      Pick<
        AutoBackupRule,
        "label" | "targetNodeId" | "targetFolderId" | "intervalMinutes" | "enabled" | "ignoreHidden" | "maxFileSizeMb"
      >
    >,
  ) => ipcRenderer.invoke("daemon:updateBackupRule", { id, patch }) as Promise<DaemonFullState>,
  deleteBackupRule: (id: string) => ipcRenderer.invoke("daemon:deleteBackupRule", id) as Promise<DaemonFullState>,
  scanBackupRule: (id: string, dryRun = false) =>
    ipcRenderer.invoke("daemon:scanBackupRule", { id, dryRun }) as Promise<AutoBackupScanResult>,
  probeCloudAdd: (urls: string[]) =>
    ipcRenderer.invoke("daemon:probeCloudAdd", { urls }) as Promise<{ items: CloudAddProbeItem[] }>,
  startCloudAdd: (payload: CloudAddStartPayload) =>
    ipcRenderer.invoke("daemon:startCloudAdd", payload) as Promise<CloudAddStartResult>,
  getLocalPreviewInfo: (contentHash: string) =>
    ipcRenderer.invoke("daemon:getLocalPreviewInfo", { contentHash }) as Promise<LocalFilePreviewInfo>,
  getExternalNodesReadiness: () =>
    ipcRenderer.invoke("daemon:getExternalNodesReadiness") as Promise<ExternalNodesReadinessSnapshot>,
  getReverseProviderStatus: () =>
    ipcRenderer.invoke("daemon:getReverseProviderStatus") as Promise<ReverseProviderStatus>,
  generateReverseProviderKeypair: (force = false) =>
    ipcRenderer.invoke("daemon:generateReverseProviderKeypair", { force }) as Promise<ReverseProviderStatus>,
  configureReverseProvider: (payload: ReverseProviderConfigurePayload) =>
    ipcRenderer.invoke("daemon:configureReverseProvider", payload) as Promise<ReverseProviderStatus>,
  setReverseProviderEnabled: (enabled: boolean) =>
    ipcRenderer.invoke("daemon:setReverseProviderEnabled", enabled) as Promise<ReverseProviderStatus>,
  dispatchTransfer: (payload: { contentHash: string; targetNodeId?: string }) =>
    ipcRenderer.invoke("daemon:dispatchTransfer", payload) as Promise<DesktopDispatchResult>,
  uploadFiles: (payload: DesktopUploadStartPayload) =>
    ipcRenderer.invoke("daemon:uploadFiles", payload) as Promise<DesktopUploadStartResult>,
  cancelTransfer: (planId: string) => ipcRenderer.invoke("daemon:cancelTransfer", planId) as Promise<{ ok: boolean }>,
  restartDaemon: () => ipcRenderer.invoke("daemon:restart") as Promise<DaemonHealthSnapshot>,
  shutdownAndQuit: () => ipcRenderer.invoke("daemon:shutdownAndQuit") as Promise<boolean>,

  onDaemonEvent: (cb: (evt: { type: string; payload: unknown }) => void) => {
    const handler = (_e: unknown, evt: { type: string; payload: unknown }) => cb(evt);
    ipcRenderer.on("fognas:event", handler);
    return () => ipcRenderer.removeListener("fognas:event", handler);
  },

  onNativeFileDrop: (_cb: (evt: NativeFileDropEvent) => void) => {
    return () => {};
  },
};

export type FogNasDesktopApi = typeof fognasDesktopApi;
contextBridge.exposeInMainWorld("fognasDesktop", fognasDesktopApi);
