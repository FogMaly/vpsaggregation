// FogNAS Tauri v2 Bridge — exposes the exact `window.fognasDesktop` interface expected by
// the existing Preact UI (`desktop/src/desktop/renderer/`), backed directly by in-process Rust!
(function () {
  const invoke = (cmd, args) => window.__TAURI__.core.invoke(cmd, args || {});
  const listen = (eventName, cb) => window.__TAURI__.event.listen(eventName, cb);

  let cachedClipboard = "";

  window.fognasDesktop = {
    readClipboard: () => cachedClipboard,
    writeClipboard: (text) => {
      cachedClipboard = String(text || "");
      invoke("write_clipboard", { text: cachedClipboard }).catch(() => {});
    },

    windowControl: (action) => invoke("win_control", { action }),
    osInfo: () => invoke("os_info"),
    pickDirectory: (title) => invoke("pick_directory", { title: title || null }),
    pickFiles: (title) => invoke("pick_files", { title: title || null }),
    getDroppedFilePath: (file) => (file && typeof file.path === "string" ? file.path : ""),
    pickTextFile: (title) => invoke("pick_text_file", { title: title || null }),
    revealPath: (targetPath) => invoke("reveal_path", { targetPath }),
    openExternal: (url) => invoke("open_external", { url }),

    getState: () => invoke("daemon_state"),
    pollNow: () => invoke("daemon_poll"),
    sendHeartbeat: () => invoke("daemon_heartbeat"),
    setPaused: (paused) => invoke("daemon_pause", { paused: Boolean(paused) }),
    updateSettings: (patch) => invoke("daemon_settings", { patch }),
    onboardBundle: (payload) => invoke("daemon_onboard_bundle", { payload }),
    onboardAccount: (payload) => invoke("daemon_onboard_account", { payload }),
    syncWorkspace: () => invoke("daemon_sync_workspace"),
    browseNas: (nasPath) => invoke("daemon_browse_nas", { nasPath: String(nasPath || "") }),
    updateDriveCatalog: (patch) => invoke("daemon_update_drive_catalog", { patch }),
    autoOrganizeDrive: (force = true) => invoke("daemon_auto_organize_drive", { force: Boolean(force) }),
    setupVaultPasscode: (payload) =>
      invoke("daemon_setup_vault_passcode", {
        passcode: String(payload?.passcode || ""),
        currentPasscode: payload?.currentPasscode ?? null,
      }),
    verifyVaultPasscode: (passcode) =>
      invoke("daemon_verify_vault_passcode", { passcode: String(passcode || "") }),
    addBackupRule: (payload) => invoke("daemon_add_backup_rule", { payload }),
    updateBackupRule: (id, patch) => invoke("daemon_update_backup_rule", { id, patch }),
    deleteBackupRule: (id) => invoke("daemon_delete_backup_rule", { id }),
    scanBackupRule: (id, dryRun = false) =>
      invoke("daemon_scan_backup_rule", { id, dryRun: Boolean(dryRun) }),
    probeCloudAdd: async () => ({ items: [] }),
    startCloudAdd: async () => {
      throw new Error("URL 离线添加请通过 Rust 引擎上传或 NAS 端拉取");
    },
    getLocalPreviewInfo: (contentHash) =>
      invoke("daemon_get_local_preview_info", { contentHash: String(contentHash || "") }),
    getExternalNodesReadiness: () => invoke("daemon_get_external_nodes_readiness"),
    getReverseProviderStatus: () => invoke("daemon_reverse_provider_status"),
    generateReverseProviderKeypair: () => invoke("daemon_reverse_provider_status"),
    configureReverseProvider: () => invoke("daemon_reverse_provider_status"),
    setReverseProviderEnabled: () => invoke("daemon_reverse_provider_status"),
    dispatchTransfer: (payload) =>
      invoke("daemon_dispatch_transfer", {
        contentHash: String(payload?.contentHash || ""),
        targetNodeId: payload?.targetNodeId ?? null,
      }),
    uploadFiles: (payload) => invoke("daemon_upload_files", { payload }),
    planUploadBundles: (filePaths) => invoke("daemon_plan_bundles", { filePaths }),
    cancelTransfer: (planId) => invoke("daemon_cancel_transfer", { planId: String(planId || "") }),
    restartDaemon: () => invoke("daemon_restart"),
    shutdownAndQuit: () => invoke("daemon_shutdown_and_quit"),

    onDaemonEvent: (cb) => {
      let unlistenFn = null;
      let active = true;
      listen("fognas:event", (evt) => {
        if (active && evt && evt.payload) {
          cb(evt.payload);
        }
      })
        .then((fn) => {
          if (active) unlistenFn = fn;
          else fn();
        })
        .catch(() => {});
      return () => {
        active = false;
        if (unlistenFn) unlistenFn();
      };
    },

    // enter/leave come from the page itself; "drop" (with real paths) comes from Rust, which reads
    // the paths of the dropped File objects handed over below (see install_native_file_drop).
    onNativeFileDrop: (cb) => {
      let unlistenFn = null;
      let active = true;
      const local = (payload) => {
        if (active) cb(payload);
      };
      dropListeners.add(local);
      listen("fognas:drag-drop", (evt) => {
        if (active && evt && evt.payload) {
          cb(evt.payload);
        }
      })
        .then((fn) => {
          if (active) unlistenFn = fn;
          else fn();
        })
        .catch(() => {});
      return () => {
        active = false;
        dropListeners.delete(local);
        if (unlistenFn) unlistenFn();
      };
    },
  };

  // OS file/folder drops anywhere in the window. Drags that start inside the page (moving drive
  // items between folders) carry no "Files" type and are left to the page's own handlers.
  const dropListeners = new Set();
  const notifyDrop = (payload) => dropListeners.forEach((fn) => fn(payload));
  const isFileDrag = (e) => Boolean(e.dataTransfer) && Array.from(e.dataTransfer.types || []).includes("Files");
  let fileDragActive = false;
  window.addEventListener(
    "dragenter",
    (e) => {
      if (!isFileDrag(e)) return;
      e.preventDefault();
      if (!fileDragActive) {
        fileDragActive = true;
        notifyDrop({ kind: "enter", paths: [], count: e.dataTransfer.items ? e.dataTransfer.items.length : 0 });
      }
    },
    true,
  );
  window.addEventListener(
    "dragover",
    (e) => {
      if (!isFileDrag(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
    },
    true,
  );
  window.addEventListener(
    "dragleave",
    (e) => {
      // relatedTarget is null only when the pointer leaves the window itself.
      if (!isFileDrag(e) || e.relatedTarget) return;
      fileDragActive = false;
      notifyDrop({ kind: "leave" });
    },
    true,
  );
  window.addEventListener(
    "drop",
    (e) => {
      if (!isFileDrag(e)) return;
      e.preventDefault();
      fileDragActive = false;
      notifyDrop({ kind: "leave" });
      const files = e.dataTransfer.files;
      const webview = window.chrome && window.chrome.webview;
      if (files && files.length > 0 && webview && webview.postMessageWithAdditionalObjects) {
        webview.postMessageWithAdditionalObjects("fognas:native-drop", files);
      }
    },
    true,
  );
})();
