#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod backend;
mod controller;
mod crash;
mod format;
mod media;
mod tray;
mod win_chrome;

use crate::backend::{BackendService, EventInbox};
use crate::controller::{sync_maximize_button_hitbox, AppController};
use crate::tray::{poll_tray_actions, AppTray, TrayAction};
use slint::winit_030::WinitWindowAccessor;
use slint::{ComponentHandle, Timer, TimerMode};
use std::rc::Rc;
use std::sync::{Arc, Mutex};
use std::time::Duration;

slint::include_modules!();

fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "fognas_native=info,fognas_sidecar=info".into()),
        )
        .init();

    // 1. Install crash logger (%APPDATA%\FogNAS\crash.log) before touching GUI or drivers.
    let home_root = crash::default_data_home();
    let crash_log_path = home_root.join("crash.log");
    crash::install_crash_log(crash_log_path.clone());

    // 2. Select Winit backend for native OS drag-drop, frameless chrome, and Win11 DWM hooks.
    slint::BackendSelector::new()
        .backend_name("winit".into())
        .select()
        .map_err(|e| anyhow::anyhow!("Slint BackendSelector failed: {e}"))?;

    let app = AppWindow::new()?;
    app.set_crash_log_path(crash_log_path.to_string_lossy().as_ref().into());

    // 3. Start isolated Tokio BackendService (DesktopRuntime + Axum + daemon-endpoint.json + EventBus)
    let inbox = EventInbox::new(Arc::new(|| {
        let _ = slint::invoke_from_event_loop(|| {});
    }));
    let backend_svc = BackendService::start(home_root, inbox.clone())?;
    app.set_daemon_port_text(format!("127.0.0.1:{}", backend_svc.port).into());
    let backend = Arc::new(Mutex::new(backend_svc));

    // 4. Bind UI-thread Controller (zero Rc crossing threads)
    let ctrl = AppController::bind(&app, Arc::clone(&backend));

    // 5. Native Windows System Tray Icon
    let _tray_guard = AppTray::new().ok();

    // 6. Lightweight UI pump: drains typed BackendEvent inbox & tray actions (zero blocking)
    let ui_timer = Timer::default();
    {
        let ctrl_cb = Rc::clone(&ctrl);
        let inbox_cb = inbox.clone();
        let weak = app.as_weak();

        ui_timer.start(TimerMode::Repeated, Duration::from_millis(60), move || {
            for ev in inbox_cb.drain_all() {
                ctrl_cb.handle_event(ev);
            }
            for action in poll_tray_actions() {
                match action {
                    TrayAction::ShowWindow => {
                        if let Some(a) = weak.upgrade() {
                            let _ = a.show();
                            a.window().with_winit_window(|w| {
                                w.set_minimized(false);
                                w.focus_window();
                            });
                        }
                    }
                    TrayAction::HideWindow => {
                        if let Some(a) = weak.upgrade() {
                            ctrl_cb.release_mpv();
                            a.set_preview_open(false);
                            let _ = a.hide();
                        }
                    }
                    TrayAction::QuitApp => {
                        ctrl_cb.shutdown_all();
                        let _ = slint::quit_event_loop();
                    }
                }
            }
        });
    }

    app.show()?;

    // 7. Apply Win11 DWM rounded corners, drop shadow, and Snap Layout maximize hitbox
    {
        let weak = app.as_weak();
        let _ = slint::invoke_from_event_loop(move || {
            if let Some(a) = weak.upgrade() {
                a.window().with_winit_window(|w| {
                    win_chrome::apply_win11_frameless_polish(w);
                    let s = w.scale_factor();
                    let sz = w.inner_size();
                    sync_maximize_button_hitbox(s, sz.width);
                });
            }
        });
    }

    // 8. Run event loop until explicit Quit (hiding to tray keeps background transfers alive)
    slint::run_event_loop_until_quit()?;
    ctrl.shutdown_all();
    Ok(())
}
