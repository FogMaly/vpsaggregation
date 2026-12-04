import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { app, BrowserWindow, Menu, Tray, dialog, ipcMain, nativeImage, shell } from "electron";
import { readDaemonState } from "../daemon/auth.js";
import { defaultDataHome } from "../daemon/store.js";
import { DAEMON_BUILD_HASH, DAEMON_VERSION } from "../daemon/version.js";
import type { DaemonHealthSnapshot } from "../shared/types.js";

const DEFAULT_PORT = Number(process.env.FOGNAS_PORT || 14510);

let mainWindow: BrowserWindow | null = null;
let tray: Tray | null = null;
let homeRoot = defaultDataHome();
let daemonPort = DEFAULT_PORT;
let daemonAuthToken = "";
let sseReq: http.ClientRequest | null = null;
let sseReconnectTimer: NodeJS.Timeout | null = null;
let quittingApp = false;

function getDesktopDistDir(): string {
  return path.join(app.getAppPath(), "dist", "desktop");
}

function syncDaemonTokenFromDisk(): string {
  const state = readDaemonState(homeRoot);
  if (state && state.port === daemonPort && state.authToken) {
    daemonAuthToken = state.authToken;
  }
  return daemonAuthToken;
}

/**
 * Direct `node:http` loopback JSON helper — 100% immune to system HTTP proxies.
 */
function daemonRequest<T = unknown>(
  method: "GET" | "POST",
  urlPath: string,
  body?: unknown,
  timeoutMs = 25_000,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const payload = body !== undefined ? Buffer.from(JSON.stringify(body), "utf8") : null;
    const token = daemonAuthToken || syncDaemonTokenFromDisk();
    const req = http.request(
      {
        hostname: "127.0.0.1",
        port: daemonPort,
        path: urlPath,
        method,
        headers: {
          Accept: "application/json",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
          ...(payload
            ? {
                "Content-Type": "application/json",
                "Content-Length": String(payload.byteLength),
              }
            : {}),
        },
        timeout: timeoutMs,
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on("data", (c: Buffer) => chunks.push(c));
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          if ((res.statusCode ?? 500) >= 400) {
            let msg = text.slice(0, 300);
            try {
              const parsed = JSON.parse(text) as { error?: string };
              if (parsed.error) msg = parsed.error;
            } catch {
              // ignore
            }
            reject(new Error(msg || `Daemon HTTP ${res.statusCode}`));
            return;
          }
          if (!text.trim()) {
            resolve({} as T);
            return;
          }
          try {
            resolve(JSON.parse(text) as T);
          } catch {
            reject(new Error(`Invalid JSON from daemon ${urlPath}`));
          }
        });
      },
    );
    req.on("timeout", () => req.destroy(new Error(`Daemon timeout (${urlPath})`)));
    req.on("error", reject);
    if (payload) req.write(payload);
    req.end();
  });
}

async function probeDaemonHealth(): Promise<DaemonHealthSnapshot | null> {
  try {
    return await daemonRequest<DaemonHealthSnapshot>("GET", "/health", undefined, 2500);
  } catch {
    return null;
  }
}

async function spawnDetachedDaemon(): Promise<void> {
  const daemonBundle = path.join(getDesktopDistDir(), "fognasd.cjs");
  if (!fs.existsSync(daemonBundle)) {
    throw new Error(`Missing bundled daemon: ${daemonBundle}. Run "npm run build" first.`);
  }
  fs.mkdirSync(homeRoot, { recursive: true });
  const child = spawn(
    process.execPath,
    [daemonBundle, "--home", homeRoot, "--port", String(daemonPort)],
    {
      detached: true,
      stdio: "ignore",
      windowsHide: true,
      env: {
        ...process.env,
        ELECTRON_RUN_AS_NODE: "1",
        FOGNAS_HOME: homeRoot,
        FOGNAS_PORT: String(daemonPort),
      },
    },
  );
  child.unref();
}

async function ensureDaemonRunning(): Promise<DaemonHealthSnapshot> {
  let health = await probeDaemonHealth();
  if (health && health.ok) {
    syncDaemonTokenFromDisk();
    if (
      health.buildHash &&
      DAEMON_BUILD_HASH !== "dev" &&
      health.buildHash !== DAEMON_BUILD_HASH &&
      health.activeCount === 0
    ) {
      try {
        await daemonRequest("POST", "/api/shutdown", {}, 3000);
      } catch {
        // ignore
      }
      await new Promise((r) => setTimeout(r, 400));
      health = null;
    }
  }

  if (!health || !health.ok) {
    await spawnDetachedDaemon();
    for (let i = 0; i < 40; i += 1) {
      await new Promise((r) => setTimeout(r, 150));
      health = await probeDaemonHealth();
      if (health && health.ok) {
        syncDaemonTokenFromDisk();
        break;
      }
    }
  }

  if (!health || !health.ok) {
    throw new Error(`fognasd failed to start on 127.0.0.1:${daemonPort}`);
  }
  return health;
}

function connectDaemonEventStream(): void {
  if (quittingApp) return;
  if (sseReq) {
    sseReq.destroy();
    sseReq = null;
  }
  const token = daemonAuthToken || syncDaemonTokenFromDisk();
  if (!token) return;

  const req = http.request(
    {
      hostname: "127.0.0.1",
      port: daemonPort,
      path: "/api/events",
      method: "GET",
      headers: {
        Accept: "text/event-stream",
        Authorization: `Bearer ${token}`,
      },
    },
    (res) => {
      let buffer = "";
      res.setEncoding("utf8");
      res.on("data", (chunk: string) => {
        buffer += chunk;
        let idx = buffer.indexOf("\n\n");
        while (idx >= 0) {
          const rawBlock = buffer.slice(0, idx);
          buffer = buffer.slice(idx + 2);
          let eventType = "message";
          const dataLines: string[] = [];
          for (const line of rawBlock.split(/\r?\n/)) {
            if (line.startsWith("event:")) eventType = line.slice(6).trim();
            else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
          }
          if (dataLines.length > 0 && mainWindow && !mainWindow.isDestroyed()) {
            try {
              const payload = JSON.parse(dataLines.join("\n"));
              mainWindow.webContents.send("fognas:event", { type: eventType, payload });
            } catch {
              // ignore non-json comments
            }
          }
          idx = buffer.indexOf("\n\n");
        }
      });
      res.on("end", scheduleSseReconnect);
      res.on("error", scheduleSseReconnect);
    },
  );
  req.on("error", scheduleSseReconnect);
  req.end();
  sseReq = req;
}

function scheduleSseReconnect(): void {
  if (quittingApp || sseReconnectTimer) return;
  sseReconnectTimer = setTimeout(() => {
    sseReconnectTimer = null;
    void ensureDaemonRunning()
      .then(() => connectDaemonEventStream())
      .catch(() => scheduleSseReconnect());
  }, 1500);
}

function createTray(): void {
  if (tray) return;
  // Crisp embedded 16x16 PNG data URL fallback icon so tray works on Win & macOS without external file dependency
  const svgIcon =
    "data:image/svg+xml;base64," +
    Buffer.from(
      `<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="#14171f"/><path d="M8 17l8-9 8 9h-5v7h-6v-7H8z" fill="#38bdf8"/></svg>`,
    ).toString("base64");
  const img = nativeImage.createFromDataURL(svgIcon).resize({ width: 16, height: 16 });
  tray = new Tray(img);
  tray.setToolTip(`FogNAS Receiver v${DAEMON_VERSION}`);
  const menu = Menu.buildFromTemplate([
    {
      label: "打开 FogNAS 接收端",
      click: () => {
        if (mainWindow) {
          mainWindow.show();
          mainWindow.focus();
        }
      },
    },
    { type: "separator" },
    {
      label: "仅退出界面（后台保持传输）",
      click: () => {
        quittingApp = true;
        app.quit();
      },
    },
    {
      label: "彻底停止后台服务并退出",
      click: async () => {
        quittingApp = true;
        try {
          await daemonRequest("POST", "/api/shutdown", {}, 3000);
        } catch {
          // ignore
        }
        app.quit();
      },
    },
  ]);
  tray.setContextMenu(menu);
  tray.on("double-click", () => {
    if (mainWindow) {
      mainWindow.show();
      mainWindow.focus();
    }
  });
}

function createMainWindow(): void {
  const isMac = process.platform === "darwin";
  mainWindow = new BrowserWindow({
    width: 1180,
    height: 760,
    minWidth: 920,
    minHeight: 620,
    backgroundColor: "#0f0f0f",
    show: false,
    frame: isMac,
    titleBarStyle: isMac ? "hiddenInset" : undefined,
    webPreferences: {
      preload: path.join(getDesktopDistDir(), "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  const htmlPath = path.join(getDesktopDistDir(), "index.html");
  void mainWindow.loadFile(htmlPath);
  mainWindow.once("ready-to-show", () => {
    mainWindow?.show();
  });

  mainWindow.on("close", (event) => {
    if (!quittingApp) {
      event.preventDefault();
      mainWindow?.hide();
    }
  });

  mainWindow.on("closed", () => {
    mainWindow = null;
  });
}

function registerIpcHandlers(): void {
  ipcMain.handle("win:control", (_e, action: string) => {
    if (!mainWindow) return false;
    if (action === "minimize") mainWindow.minimize();
    else if (action === "maximize") {
      if (mainWindow.isMaximized()) mainWindow.unmaximize();
      else mainWindow.maximize();
    } else if (action === "close") {
      mainWindow.hide();
    } else if (action === "isMaximized") {
      return mainWindow.isMaximized();
    }
    return true;
  });

  ipcMain.handle("os:info", () => ({
    platform: process.platform,
    arch: process.arch,
    version: DAEMON_VERSION,
    buildHash: DAEMON_BUILD_HASH,
    homeRoot,
  }));

  ipcMain.handle("os:pickDirectory", async (_e, title?: string) => {
    const res = await dialog.showOpenDialog({
      title: title || "选择接收保存目录",
      properties: ["openDirectory", "createDirectory"],
    });
    return res.canceled ? null : res.filePaths[0] ?? null;
  });

  ipcMain.handle("os:pickFiles", async (_e, title?: string) => {
    const properties: Array<"openFile" | "openDirectory" | "multiSelections"> =
      process.platform === "darwin"
        ? ["openFile", "openDirectory", "multiSelections"]
        : ["openFile", "multiSelections"];
    const res = await dialog.showOpenDialog({
      title: title || "选择要上传的文件",
      properties,
    });
    return res.canceled ? [] : res.filePaths;
  });

  ipcMain.handle("os:pickTextFile", async (_e, title?: string) => {
    const res = await dialog.showOpenDialog({
      title: title || "选择凭证或证书文件",
      properties: ["openFile"],
      filters: [
        { name: "JSON / PEM 证书", extensions: ["json", "pem", "crt", "cer", "txt"] },
        { name: "所有文件", extensions: ["*"] },
      ],
    });
    if (res.canceled || !res.filePaths[0]) return null;
    const filePath = res.filePaths[0];
    return { filePath, content: fs.readFileSync(filePath, "utf8") };
  });

  ipcMain.handle("os:revealPath", (_e, targetPath: string) => {
    if (!targetPath) return false;
    if (fs.existsSync(targetPath)) {
      const st = fs.statSync(targetPath);
      if (st.isDirectory()) {
        void shell.openPath(targetPath);
      } else {
        shell.showItemInFolder(targetPath);
      }
      return true;
    }
    const parent = path.dirname(targetPath);
    if (fs.existsSync(parent)) {
      void shell.openPath(parent);
      return true;
    }
    return false;
  });

  ipcMain.handle("os:openExternal", (_e, url: string) => {
    if (url.startsWith("https://") || url.startsWith("http://")) {
      void shell.openExternal(url);
      return true;
    }
    return false;
  });

  // Daemon RPC pass-through
  ipcMain.handle("daemon:state", () => daemonRequest("GET", "/api/state"));
  ipcMain.handle("daemon:poll", () => daemonRequest("POST", "/api/poll", {}));
  ipcMain.handle("daemon:heartbeat", () => daemonRequest("POST", "/api/heartbeat", {}));
  ipcMain.handle("daemon:pause", (_e, paused: boolean) =>
    daemonRequest("POST", "/api/pause", { paused }),
  );
  ipcMain.handle("daemon:settings", (_e, patch: Record<string, unknown>) =>
    daemonRequest("POST", "/api/settings", patch),
  );
  ipcMain.handle("daemon:onboardBundle", (_e, payload: Record<string, unknown>) =>
    daemonRequest("POST", "/api/onboard/bundle", payload),
  );
  ipcMain.handle("daemon:onboardAccount", (_e, payload: Record<string, unknown>) =>
    daemonRequest("POST", "/api/onboard/account", payload),
  );
  ipcMain.handle("daemon:syncWorkspace", () => daemonRequest("POST", "/api/workspace/sync", {}));
  ipcMain.handle("daemon:browseNas", (_e, nasPath: string) =>
    daemonRequest("POST", "/api/nas/browse", { path: String(nasPath ?? "") }),
  );
  ipcMain.handle("daemon:updateDriveCatalog", (_e, payload: Record<string, unknown>) =>
    daemonRequest("POST", "/api/drive/catalog", payload),
  );
  ipcMain.handle("daemon:autoOrganizeDrive", (_e, payload?: { force?: boolean }) =>
    daemonRequest("POST", "/api/drive/organize", payload ?? { force: true }),
  );
  ipcMain.handle("daemon:setupVaultPasscode", (_e, payload: { passcode: string; currentPasscode?: string }) =>
    daemonRequest("POST", "/api/drive/vault/setup", payload),
  );
  ipcMain.handle("daemon:verifyVaultPasscode", (_e, payload: { passcode: string }) =>
    daemonRequest("POST", "/api/drive/vault/verify", payload),
  );
  ipcMain.handle("daemon:addBackupRule", (_e, payload: Record<string, unknown>) =>
    daemonRequest("POST", "/api/backup/rules", payload),
  );
  ipcMain.handle("daemon:updateBackupRule", (_e, payload: { id: string; patch: Record<string, unknown> }) =>
    daemonRequest("POST", "/api/backup/rules/update", payload),
  );
  ipcMain.handle("daemon:deleteBackupRule", (_e, id: string) =>
    daemonRequest("POST", "/api/backup/rules/delete", { id }),
  );
  ipcMain.handle("daemon:scanBackupRule", (_e, payload: { id: string; dryRun?: boolean }) =>
    daemonRequest("POST", "/api/backup/rules/scan", payload),
  );
  ipcMain.handle("daemon:probeCloudAdd", (_e, payload: { urls: string[] }) =>
    daemonRequest("POST", "/api/cloud-add/probe", payload),
  );
  ipcMain.handle("daemon:startCloudAdd", (_e, payload: Record<string, unknown>) =>
    daemonRequest("POST", "/api/cloud-add/start", payload),
  );
  ipcMain.handle("daemon:getLocalPreviewInfo", (_e, payload: { contentHash: string }) =>
    daemonRequest("POST", "/api/files/preview-info", payload),
  );
  ipcMain.handle("daemon:getExternalNodesReadiness", () =>
    daemonRequest("GET", "/api/external-nodes/readiness"),
  );
  ipcMain.handle("daemon:getReverseProviderStatus", () =>
    daemonRequest("GET", "/api/reverse-provider/status"),
  );
  ipcMain.handle("daemon:generateReverseProviderKeypair", (_e, payload?: { force?: boolean }) =>
    daemonRequest("POST", "/api/reverse-provider/keygen", payload ?? {}),
  );
  ipcMain.handle("daemon:configureReverseProvider", (_e, payload: Record<string, unknown>) =>
    daemonRequest("POST", "/api/reverse-provider/configure", payload),
  );
  ipcMain.handle("daemon:setReverseProviderEnabled", (_e, enabled: boolean) =>
    daemonRequest("POST", "/api/reverse-provider/toggle", { enabled }),
  );
  ipcMain.handle(
    "daemon:dispatchTransfer",
    (_e, payload: { contentHash: string; targetNodeId?: string }) =>
      daemonRequest("POST", "/api/workspace/dispatch", payload),
  );
  ipcMain.handle(
    "daemon:uploadFiles",
    (_e, payload: { filePaths: string[]; targetNodeId?: string; targetFolderId?: string | null; concurrency?: number }) =>
      daemonRequest("POST", "/api/uploads/start", payload),
  );
  ipcMain.handle("daemon:cancelTransfer", (_e, planId: string) =>
    daemonRequest("POST", "/api/transfers/cancel", { planId }),
  );
  ipcMain.handle("daemon:restart", async () => {
    try {
      await daemonRequest("POST", "/api/shutdown", {}, 3000);
    } catch {
      // ignore
    }
    await new Promise((r) => setTimeout(r, 350));
    const health = await ensureDaemonRunning();
    connectDaemonEventStream();
    return health;
  });
  ipcMain.handle("daemon:shutdownAndQuit", async () => {
    quittingApp = true;
    try {
      await daemonRequest("POST", "/api/shutdown", {}, 3000);
    } catch {
      // ignore
    }
    app.quit();
    return true;
  });
}

const gotSingleInstanceLock = app.requestSingleInstanceLock();
if (!gotSingleInstanceLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (mainWindow) {
      mainWindow.show();
      mainWindow.focus();
    }
  });

  app.whenReady().then(async () => {
    registerIpcHandlers();
    createTray();
    try {
      await ensureDaemonRunning();
    } catch (err) {
      dialog.showErrorBox("FogNAS 后台服务启动失败", (err as Error).message);
    }
    createMainWindow();
    connectDaemonEventStream();

    app.on("activate", () => {
      if (mainWindow) {
        mainWindow.show();
        mainWindow.focus();
      } else {
        createMainWindow();
      }
    });
  });

  app.on("before-quit", () => {
    quittingApp = true;
    if (sseReconnectTimer) clearTimeout(sseReconnectTimer);
    if (sseReq) sseReq.destroy();
  });
}
