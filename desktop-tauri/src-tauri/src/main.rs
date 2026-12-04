//! FogNAS Tauri v2 Lightweight Desktop App (~35 MiB RAM, zero Electron, zero Node.js daemon).
//!
//! Embeds the full Rust `DesktopRuntime` (FGMB Micro-Bundles, v2 Cut-Through Relay uploads,
//! `fognas-consumer` multi-source downloads, NAS browse, drive catalog, vault, auto-backup,
//! and Range-capable local media preview) directly in-process alongside WebView2.

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::path::PathBuf;
use std::sync::Arc;

use fognas_sidecar::daemon_http::build_desktop_daemon_router;
use fognas_sidecar::runtime::DesktopRuntime;
use fognas_sidecar::store::{default_data_home, DesktopStore};
use rand::RngCore;
use serde_json::{json, Value};
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, State, Window, WindowEvent};
use tauri_plugin_clipboard_manager::ClipboardExt;
use tauri_plugin_dialog::DialogExt;
use tauri_plugin_opener::OpenerExt;
use tokio_util::sync::CancellationToken;

struct AppState {
    runtime: Arc<DesktopRuntime>,
    cancel: CancellationToken,
    home_root: PathBuf,
}

fn err_str(err: impl ToString) -> String {
    err.to_string()
}

// ── Native OS & Window Controls ───────────────────────────────────────────────

#[tauri::command]
fn win_control(window: Window, state: State<'_, AppState>, action: String) -> Result<Value, String> {
    match action.as_str() {
        "minimize" => {
            window.minimize().map_err(err_str)?;
            Ok(json!(true))
        }
        "maximize" => {
            if window.is_maximized().unwrap_or(false) {
                window.unmaximize().map_err(err_str)?;
            } else {
                window.maximize().map_err(err_str)?;
            }
            Ok(json!(window.is_maximized().unwrap_or(false)))
        }
        "close" => {
            if state.runtime.minimize_to_tray() {
                window.hide().map_err(err_str)?;
            } else {
                state.cancel.cancel();
                window.close().map_err(err_str)?;
            }
            Ok(json!(true))
        }
        "isMaximized" => Ok(json!(window.is_maximized().unwrap_or(false))),
        _ => Err(format!("unknown window action: {action}")),
    }
}

#[tauri::command]
fn os_info(state: State<'_, AppState>) -> Value {
    let platform = if cfg!(windows) {
        "win32"
    } else if cfg!(target_os = "macos") {
        "darwin"
    } else {
        "linux"
    };
    json!({
        "platform": platform,
        "arch": std::env::consts::ARCH,
        "version": env!("CARGO_PKG_VERSION"),
        "buildHash": "tauri-rs-v2",
        "homeRoot": state.home_root.to_string_lossy(),
    })
}

#[tauri::command]
fn read_clipboard(app: AppHandle) -> Result<String, String> {
    app.clipboard().read_text().map_err(err_str)
}

#[tauri::command]
fn write_clipboard(app: AppHandle, text: String) -> Result<bool, String> {
    app.clipboard().write_text(text).map_err(err_str)?;
    Ok(true)
}

/// A file dialog owned by the main window. An unowned dialog can open behind FogNAS,
/// which then looks like the button did nothing.
fn file_dialog(app: &AppHandle, title: Option<String>) -> tauri_plugin_dialog::FileDialogBuilder<tauri::Wry> {
    let mut dialog = app.dialog().file();
    if let Some(win) = app.get_webview_window("main") {
        dialog = dialog.set_parent(&win);
    }
    if let Some(t) = title.filter(|s| !s.trim().is_empty()) {
        dialog = dialog.set_title(t);
    }
    dialog
}

#[tauri::command]
async fn pick_directory(app: AppHandle, title: Option<String>) -> Result<Option<String>, String> {
    let handle = app.clone();
    tokio::task::spawn_blocking(move || {
        let dialog = file_dialog(&handle, title);
        let picked = dialog.blocking_pick_folder();
        Ok(picked.and_then(|fp| fp.into_path().ok()).map(|p| p.to_string_lossy().to_string()))
    })
    .await
    .map_err(err_str)?
}

#[tauri::command]
async fn pick_files(app: AppHandle, title: Option<String>) -> Result<Vec<String>, String> {
    let handle = app.clone();
    tokio::task::spawn_blocking(move || {
        let dialog = file_dialog(&handle, title);
        let picked = dialog.blocking_pick_files().unwrap_or_default();
        Ok(picked
            .into_iter()
            .filter_map(|fp| fp.into_path().ok())
            .map(|p| p.to_string_lossy().to_string())
            .collect())
    })
    .await
    .map_err(err_str)?
}

#[tauri::command]
async fn pick_text_file(app: AppHandle, title: Option<String>) -> Result<Option<Value>, String> {
    let handle = app.clone();
    tokio::task::spawn_blocking(move || {
        let dialog = file_dialog(&handle, title);
        let Some(fp) = dialog.blocking_pick_file() else {
            return Ok(None);
        };
        let path = fp.into_path().map_err(err_str)?;
        let content = std::fs::read_to_string(&path).map_err(err_str)?;
        Ok(Some(json!({
            "filePath": path.to_string_lossy(),
            "content": content,
        })))
    })
    .await
    .map_err(err_str)?
}

#[tauri::command]
fn reveal_path(app: AppHandle, target_path: String) -> Result<bool, String> {
    if target_path.trim().is_empty() {
        return Ok(false);
    }
    app.opener()
        .reveal_item_in_dir(PathBuf::from(target_path))
        .map_err(err_str)?;
    Ok(true)
}

#[tauri::command]
fn open_external(app: AppHandle, url: String) -> Result<bool, String> {
    let trimmed = url.trim();
    if !trimmed.starts_with("https://") && !trimmed.starts_with("http://") {
        return Err("仅支持打开 http(s) 链接".into());
    }
    app.opener()
        .open_url(trimmed, None::<&str>)
        .map_err(err_str)?;
    Ok(true)
}

// ── In-Process Rust DesktopRuntime Commands ───────────────────────────────────

#[tauri::command]
fn daemon_state(state: State<'_, AppState>) -> Value {
    state.runtime.get_full_state()
}

#[tauri::command]
async fn daemon_poll(state: State<'_, AppState>) -> Result<Value, String> {
    state.runtime.poll_once().await.map_err(err_str)
}

#[tauri::command]
async fn daemon_heartbeat(state: State<'_, AppState>) -> Result<Value, String> {
    state.runtime.send_heartbeat().await.map_err(err_str)
}

#[tauri::command]
fn daemon_pause(state: State<'_, AppState>, paused: bool) -> Value {
    state.runtime.set_paused(paused)
}

#[tauri::command]
fn daemon_settings(state: State<'_, AppState>, patch: Value) -> Result<Value, String> {
    state.runtime.update_settings(patch).map_err(err_str)
}

#[tauri::command]
async fn daemon_onboard_bundle(state: State<'_, AppState>, payload: Value) -> Result<Value, String> {
    state.runtime.onboard_bundle(payload).await.map_err(err_str)
}

#[tauri::command]
async fn daemon_onboard_account(
    state: State<'_, AppState>,
    payload: Value,
) -> Result<Value, String> {
    state
        .runtime
        .onboard_account(payload)
        .await
        .map_err(err_str)
}

#[tauri::command]
async fn daemon_sync_workspace(state: State<'_, AppState>) -> Result<Value, String> {
    state.runtime.sync_workspace().await.map_err(err_str)
}

#[tauri::command]
async fn daemon_browse_nas(state: State<'_, AppState>, nas_path: String) -> Result<Value, String> {
    state.runtime.browse_nas(&nas_path).await.map_err(err_str)
}

#[tauri::command]
fn daemon_update_drive_catalog(state: State<'_, AppState>, patch: Value) -> Result<Value, String> {
    state.runtime.update_drive_catalog(patch).map_err(err_str)
}

#[tauri::command]
fn daemon_auto_organize_drive(state: State<'_, AppState>, force: Option<bool>) -> Result<Value, String> {
    state
        .runtime
        .auto_organize_drive(force.unwrap_or(true))
        .map_err(err_str)
}

#[tauri::command]
fn daemon_setup_vault_passcode(
    state: State<'_, AppState>,
    passcode: String,
    current_passcode: Option<String>,
) -> Result<Value, String> {
    state
        .runtime
        .setup_vault_passcode(&passcode, current_passcode.as_deref())
        .map_err(err_str)
}

#[tauri::command]
fn daemon_verify_vault_passcode(
    state: State<'_, AppState>,
    passcode: String,
) -> Result<Value, String> {
    state.runtime.verify_vault_passcode(&passcode).map_err(err_str)
}

#[tauri::command]
fn daemon_add_backup_rule(state: State<'_, AppState>, payload: Value) -> Result<Value, String> {
    state.runtime.add_backup_rule(payload).map_err(err_str)
}

#[tauri::command]
fn daemon_update_backup_rule(
    state: State<'_, AppState>,
    id: String,
    patch: Value,
) -> Result<Value, String> {
    state
        .runtime
        .update_backup_rule(&id, patch)
        .map_err(err_str)
}

#[tauri::command]
fn daemon_delete_backup_rule(state: State<'_, AppState>, id: String) -> Result<Value, String> {
    state.runtime.delete_backup_rule(&id).map_err(err_str)
}

// Async for the same reason as daemon_upload_files: a non-dry-run scan starts uploads.
#[tauri::command]
async fn daemon_scan_backup_rule(
    state: State<'_, AppState>,
    id: String,
    dry_run: Option<bool>,
) -> Result<Value, String> {
    state
        .runtime
        .scan_backup_rule(&id, dry_run.unwrap_or(false))
        .map_err(err_str)
}

#[tauri::command]
fn daemon_get_local_preview_info(state: State<'_, AppState>, content_hash: String) -> Value {
    state.runtime.get_local_preview_info(&content_hash)
}

#[tauri::command]
async fn daemon_get_external_nodes_readiness(
    state: State<'_, AppState>,
) -> Result<Value, String> {
    Ok(state.runtime.get_external_nodes_readiness().await)
}

#[tauri::command]
async fn daemon_dispatch_transfer(
    state: State<'_, AppState>,
    content_hash: String,
    target_node_id: Option<String>,
) -> Result<Value, String> {
    state
        .runtime
        .dispatch_transfer(&content_hash, target_node_id.as_deref())
        .await
        .map_err(err_str)
}

// Async so Tauri runs it on its tokio runtime: start_uploads spawns tokio tasks (a plain `fn`
// command runs on the UI thread, where tokio::spawn panics) and walks whole folders.
#[tauri::command]
async fn daemon_upload_files(state: State<'_, AppState>, payload: Value) -> Result<Value, String> {
    state.runtime.start_uploads(payload).map_err(err_str)
}

#[tauri::command]
async fn daemon_plan_bundles(state: State<'_, AppState>, file_paths: Vec<String>) -> Result<Value, String> {
    let preview = state
        .runtime
        .plan_upload_bundles(&file_paths)
        .map_err(err_str)?;
    serde_json::to_value(preview).map_err(err_str)
}

#[tauri::command]
fn daemon_cancel_transfer(state: State<'_, AppState>, plan_id: String) -> Value {
    json!({ "ok": state.runtime.cancel_transfer(&plan_id) })
}

#[tauri::command]
fn daemon_restart(state: State<'_, AppState>) -> Value {
    state.runtime.get_health()
}

#[tauri::command]
fn daemon_shutdown_and_quit(app: AppHandle, state: State<'_, AppState>) -> bool {
    state.cancel.cancel();
    app.exit(0);
    true
}

#[tauri::command]
fn daemon_reverse_provider_status() -> Value {
    json!({
        "enabled": false,
        "running": false,
        "mode": "rust_native",
        "message": "纯 Rust 模式下外部节点由 fognas-provider 直接承载"
    })
}

/// Message the page posts (with the dropped `File` objects attached) when OS files are dropped.
#[cfg(windows)]
const NATIVE_DROP_MESSAGE: &str = "fognas:native-drop";

/// Deliver OS file/folder drops to the page as `fognas:drag-drop` events with real paths.
///
/// Tauri's own drop handler (`dragDropEnabled`) cannot be used: wry replaces the drop targets
/// of the WebView2 child windows only once, when the webview is created, and turns off
/// WebView2's external drops. The render window WebView2 creates afterwards keeps Chromium's
/// own target, which then refuses every file (the 🚫 cursor). So WebView2 handles the drop,
/// the page hands the dropped `File` objects over with `postMessageWithAdditionalObjects`,
/// and this reads their paths.
#[cfg(windows)]
fn install_native_file_drop(window: &tauri::WebviewWindow) {
    let app = window.app_handle().clone();
    let res = window.with_webview(move |webview| {
        use webview2_com::Microsoft::Web::WebView2::Win32::{
            ICoreWebView2File, ICoreWebView2FileSystemHandle, ICoreWebView2WebMessageReceivedEventArgs2,
        };
        use webview2_com::{take_pwstr, WebMessageReceivedEventHandler};
        use windows_core::{Interface, PWSTR};

        let core = match unsafe { webview.controller().CoreWebView2() } {
            Ok(core) => core,
            Err(err) => {
                tracing::warn!(error = %err, "native file drop unavailable: no CoreWebView2");
                return;
            }
        };
        let handler = WebMessageReceivedEventHandler::create(Box::new(move |_, args| {
            let Some(args) = args else {
                return Ok(());
            };
            let mut raw = PWSTR::null();
            if unsafe { args.TryGetWebMessageAsString(&mut raw) }.is_err() || take_pwstr(raw) != NATIVE_DROP_MESSAGE {
                return Ok(());
            }
            let Ok(objects) = args
                .cast::<ICoreWebView2WebMessageReceivedEventArgs2>()
                .and_then(|a| unsafe { a.AdditionalObjects() })
            else {
                return Ok(());
            };
            let mut count = 0u32;
            unsafe { objects.Count(&mut count)? };
            let mut paths = Vec::new();
            for index in 0..count {
                let Ok(object) = (unsafe { objects.GetValueAtIndex(index) }) else {
                    continue;
                };
                let mut path = PWSTR::null();
                let read = if let Ok(file) = object.cast::<ICoreWebView2File>() {
                    unsafe { file.Path(&mut path) }.is_ok()
                } else if let Ok(handle) = object.cast::<ICoreWebView2FileSystemHandle>() {
                    unsafe { handle.Path(&mut path) }.is_ok()
                } else {
                    false
                };
                if read {
                    let path = take_pwstr(path);
                    if !path.is_empty() {
                        paths.push(path);
                    }
                }
            }
            tracing::info!(items = count, paths = paths.len(), "native file drop");
            if !paths.is_empty() {
                let _ = app.emit("fognas:drag-drop", json!({ "kind": "drop", "paths": paths }));
            }
            Ok(())
        }));
        let mut token = Default::default();
        if let Err(err) = unsafe { core.add_WebMessageReceived(&handler, &mut token) } {
            tracing::warn!(error = %err, "native file drop unavailable: cannot listen for web messages");
        }
    });
    if let Err(err) = res {
        tracing::warn!(error = %err, "native file drop unavailable");
    }
}

/// Release builds abort on panic with no console, which leaves only an opaque 0xc0000409 in the
/// Windows event log. Keep the panic message and location in the data directory instead.
fn install_crash_log(path: PathBuf) {
    let default_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        let thread = std::thread::current();
        let line = format!(
            "{} thread '{}' {info}
{}
",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_secs())
                .unwrap_or(0),
            thread.name().unwrap_or("?"),
            std::backtrace::Backtrace::force_capture(),
        );
        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&path) {
            use std::io::Write;
            let _ = f.write_all(line.as_bytes());
        }
        default_hook(info);
    }));
}

fn main() {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "fognas_desktop_tauri=info,fognas_sidecar=info".into()),
        )
        .init();

    let _ = rustls::crypto::ring::default_provider().install_default();

    let home_root = default_data_home();
    install_crash_log(home_root.join("crash.log"));
    let store = DesktopStore::new(home_root.clone()).expect("failed to initialize FogNAS store");

    // Bind ephemeral loopback port for Range-capable local media preview (<video>/<audio>/<img>)
    let std_listener =
        std::net::TcpListener::bind("127.0.0.1:0").expect("failed to bind loopback media listener");
    std_listener
        .set_nonblocking(true)
        .expect("failed to set nonblocking");
    let media_port = std_listener.local_addr().unwrap().port();

    let runtime = DesktopRuntime::new(store, media_port);
    let cancel = CancellationToken::new();

    let mut tok_bytes = [0u8; 24];
    rand::thread_rng().fill_bytes(&mut tok_bytes);
    let local_auth_token = hex::encode(tok_bytes);

    // Publish loopback daemon handshake for local CLI/scripts so external batches
    // can submit straight into the live FogNAS GUI (visible progress, speed, ETA, cancel).
    let endpoint_path = home_root.join("daemon-endpoint.json");
    let started_unix = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let _ = std::fs::write(
        &endpoint_path,
        serde_json::to_string_pretty(&json!({
            "host": "127.0.0.1",
            "port": media_port,
            "token": local_auth_token,
            "pid": std::process::id(),
            "startedAtUnix": started_unix,
        }))
        .unwrap_or_default(),
    );

    let rt_setup = Arc::clone(&runtime);
    let cancel_setup = cancel.clone();

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .manage(AppState {
            runtime,
            cancel,
            home_root,
        })
        .setup(move |app| {
            #[cfg(windows)]
            if let Some(win) = app.get_webview_window("main") {
                install_native_file_drop(&win);
            }

            // 0. Native Windows System Tray icon (click to restore, right-click menu to show/quit)
            let show_item = MenuItem::with_id(app, "show", "打开 FogNAS", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "彻底退出 FogNAS", true, None::<&str>)?;
            let tray_menu = Menu::with_items(app, &[&show_item, &quit_item])?;
            let tray_cancel = cancel_setup.clone();
            let mut tray_builder = TrayIconBuilder::with_id("fognas-tray")
                .menu(&tray_menu)
                .tooltip("FogNAS — 多通道私密云盘")
                .show_menu_on_left_click(false)
                .on_menu_event(move |app_handle, event| match event.id.as_ref() {
                    "show" => {
                        if let Some(win) = app_handle.get_webview_window("main") {
                            let _ = win.unminimize();
                            let _ = win.show();
                            let _ = win.set_focus();
                        }
                    }
                    "quit" => {
                        tray_cancel.cancel();
                        app_handle.exit(0);
                    }
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        let app_handle = tray.app_handle();
                        if let Some(win) = app_handle.get_webview_window("main") {
                            if win.is_visible().unwrap_or(false) && !win.is_minimized().unwrap_or(false) {
                                let _ = win.hide();
                            } else {
                                let _ = win.unminimize();
                                let _ = win.show();
                                let _ = win.set_focus();
                            }
                        }
                    }
                });
            if let Some(icon) = app.default_window_icon().cloned() {
                tray_builder = tray_builder.icon(icon);
            }
            let _ = tray_builder.build(app);

            // 1. Start in-process loopback media & daemon HTTP server
            let rt_http = Arc::clone(&rt_setup);
            let tok_http = local_auth_token.clone();
            tauri::async_runtime::spawn(async move {
                let listener = tokio::net::TcpListener::from_std(std_listener)
                    .expect("tokio listener from std");
                let router = build_desktop_daemon_router(rt_http, tok_http);
                let _ = axum::serve(listener, router).await;
            });

            // 2. Start background 15s heartbeat + download polling loops
            let rt_bg = Arc::clone(&rt_setup);
            let c_bg = cancel_setup.clone();
            tauri::async_runtime::spawn(async move {
                rt_bg.spawn_background_loops(c_bg);
            });

            // 3. Bridge Rust EventBus -> Tauri WebView "fognas:event"
            let app_handle = app.handle().clone();
            let mut rx = rt_setup.events.subscribe();
            let c_ev = cancel_setup.clone();
            tauri::async_runtime::spawn(async move {
                loop {
                    tokio::select! {
                        _ = c_ev.cancelled() => break,
                        res = rx.recv() => {
                            match res {
                                Ok(ev) => {
                                    let _ = app_handle.emit("fognas:event", &ev);
                                }
                                Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => continue,
                                Err(tokio::sync::broadcast::error::RecvError::Closed) => break,
                            }
                        }
                    }
                }
            });

            Ok(())
        })
        .on_window_event(|window, event| match event {
            WindowEvent::CloseRequested { api, .. } => {
                let state = window.state::<AppState>();
                if state.runtime.minimize_to_tray() {
                    api.prevent_close();
                    let _ = window.hide();
                } else {
                    state.cancel.cancel();
                }
            }
            _ => {}
        })
        .invoke_handler(tauri::generate_handler![
            win_control,
            os_info,
            read_clipboard,
            write_clipboard,
            pick_directory,
            pick_files,
            pick_text_file,
            reveal_path,
            open_external,
            daemon_state,
            daemon_poll,
            daemon_heartbeat,
            daemon_pause,
            daemon_settings,
            daemon_onboard_bundle,
            daemon_onboard_account,
            daemon_sync_workspace,
            daemon_browse_nas,
            daemon_update_drive_catalog,
            daemon_auto_organize_drive,
            daemon_setup_vault_passcode,
            daemon_verify_vault_passcode,
            daemon_add_backup_rule,
            daemon_update_backup_rule,
            daemon_delete_backup_rule,
            daemon_scan_backup_rule,
            daemon_get_local_preview_info,
            daemon_get_external_nodes_readiness,
            daemon_dispatch_transfer,
            daemon_upload_files,
            daemon_plan_bundles,
            daemon_cancel_transfer,
            daemon_restart,
            daemon_shutdown_and_quit,
            daemon_reverse_provider_status,
        ])
        .run(tauri::generate_context!())
        .expect("error while running FogNAS Tauri v2 application");
}
