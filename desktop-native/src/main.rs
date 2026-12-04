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
    crash::install_crash_log(crash_log_path);

    // 2. Select Winit backend for native OS drag-drop, frameless chrome, and Win11 DWM hooks.
    slint::BackendSelector::new()
        .backend_name("winit".into())
        .select()
        .map_err(|e| anyhow::anyhow!("Slint BackendSelector failed: {e}"))?;

    let app = AppWindow::new()?;

    // 3. Start isolated Tokio BackendService (DesktopRuntime + Axum + daemon-endpoint.json + EventBus)
    let inbox = EventInbox::new(Arc::new(|| {
        let _ = slint::invoke_from_event_loop(|| {});
    }));
    let backend_svc = BackendService::start(home_root, inbox.clone())?;
    app.set_daemon_port(backend_svc.port as i32);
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

    // Optional CLI self-audit mode: `--audit-snapshots <dir>` captures real GPU-rendered
    // screenshots of all tabs with live backend data via `Window::take_snapshot()` and exits.
    let audit_dir: Option<std::path::PathBuf> = {
        let mut args = std::env::args().skip(1);
        let mut found = None;
        while let Some(arg) = args.next() {
            if arg == "--audit-snapshots" {
                if let Some(dir) = args.next() {
                    found = Some(std::path::PathBuf::from(dir));
                }
            }
        }
        found
    };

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

    let _audit_timer = Timer::default();
    if let Some(out_dir) = audit_dir {
        let _ = std::fs::create_dir_all(&out_dir);
        let weak = app.as_weak();
        let ctrl_audit = Rc::clone(&ctrl);
        let step = std::rc::Rc::new(std::cell::Cell::new(0usize));
        let targets: Vec<(&'static str, i32, bool, &'static str)> = vec![
            ("home", 0, false, "live_01_home_dark.png"),
            ("home", 3, false, "live_02_home_paper.png"),
            ("drive", 0, false, "live_03_drive.png"),
            ("nas", 0, false, "live_04_nas.png"),
            ("transfers", 0, false, "live_05_transfers.png"),
            ("devices", 0, false, "live_06_devices.png"),
            ("settings", 0, false, "live_07_settings.png"),
            ("home", 0, true, "live_08_home_collapsed.png"),
        ];
        _audit_timer.start(TimerMode::Repeated, Duration::from_millis(900), move || {
            use slint::Global;
            let idx = step.get();
            if idx < 4 {
                // Wait ~3.6s for initial live heartbeat, workspace sync, and NAS browse
                step.set(idx + 1);
                return;
            }
            let shot_idx = idx - 4;
            if shot_idx == 0 {
                // Switch to first target and wait one tick to paint
                if let Some(a) = weak.upgrade() {
                    let (tab, th, col, _) = targets[0];
                    FogTheme::get(&a).set_theme_index(th);
                    a.set_sidebar_collapsed(col);
                    a.set_active_tab(tab.into());
                }
                step.set(idx + 1);
                return;
            }
            let save_idx = shot_idx - 1;
            if save_idx < targets.len() {
                if let Some(a) = weak.upgrade() {
                    let (_, _, _, fname) = targets[save_idx];
                    match a.window().take_snapshot() {
                        Ok(buf) => {
                            let p = out_dir.join(fname);
                            let _ = image::save_buffer(
                                &p,
                                buf.as_bytes(),
                                buf.width(),
                                buf.height(),
                                image::ColorType::Rgba8,
                            );
                            eprintln!("AUDIT_SAVED {} ({}x{})", fname, buf.width(), buf.height());
                        }
                        Err(e) => eprintln!("AUDIT_ERR {}: {e}", fname),
                    }
                    if save_idx + 1 < targets.len() {
                        let (ntab, nth, ncol, _) = targets[save_idx + 1];
                        FogTheme::get(&a).set_theme_index(nth);
                        a.set_sidebar_collapsed(ncol);
                        a.set_active_tab(ntab.into());
                    }
                }
                step.set(idx + 1);
            } else {
                ctrl_audit.shutdown_all();
                let _ = slint::quit_event_loop();
            }
        });
    }

    // 8. Run event loop until explicit Quit (hiding to tray keeps background transfers alive)
    slint::run_event_loop_until_quit()?;
    ctrl.shutdown_all();
    Ok(())
}

#[cfg(test)]
mod ui_snapshot_tests {
    use super::*;
    use slint::platform::software_renderer::{MinimalSoftwareWindow, RepaintBufferType};
    use slint::platform::{Platform, WindowAdapter};
    use slint::{Global, ModelRc, PhysicalSize, Rgb8Pixel, VecModel};
    use std::path::PathBuf;
    use std::rc::Rc;

    struct HeadlessPlatform {
        window: Rc<MinimalSoftwareWindow>,
    }

    impl Platform for HeadlessPlatform {
        fn create_window_adapter(&self) -> Result<Rc<dyn WindowAdapter>, slint::PlatformError> {
            Ok(self.window.clone())
        }
    }

    fn save_window_png(win: &MinimalSoftwareWindow, w: u32, h: u32, out_path: &PathBuf) {
        win.request_redraw();
        let mut pixels = vec![Rgb8Pixel::new(0, 0, 0); (w * h) as usize];
        win.draw_if_needed(|renderer| {
            renderer.render(&mut pixels, w as usize);
        });
        let mut bytes = Vec::with_capacity((w * h * 3) as usize);
        for p in pixels {
            bytes.push(p.r);
            bytes.push(p.g);
            bytes.push(p.b);
        }
        image::save_buffer(out_path, &bytes, w, h, image::ColorType::Rgb8)
            .expect("save screenshot png");
    }

    #[test]
    #[ignore]
    fn render_ui_snapshots() {
        let out_dir = PathBuf::from(
            r"C:\Users\12705\.gemini\antigravity\brain\6167ac0f-782b-4951-8c08-56f960ef9c60\scratch\ui-audit",
        );
        std::fs::create_dir_all(&out_dir).expect("mkdir ui-audit");

        let w = 1280u32;
        let h = 820u32;
        let sw_win = MinimalSoftwareWindow::new(RepaintBufferType::NewBuffer);
        sw_win.set_size(PhysicalSize::new(w, h));
        slint::platform::set_platform(Box::new(HeadlessPlatform {
            window: sw_win.clone(),
        }))
        .expect("set headless software platform");

        let app = AppWindow::new().expect("create AppWindow");
        app.set_status_tone("ok".into());
        app.set_status_label("2 台设备已互联".into());
        app.set_default_target_name("群晖 SA6400 NAS".into());
        app.set_default_target_online(true);
        app.set_default_storage_used_pct(69.5);
        app.set_sidebar_foot_meta("可用 12.74 TB / 41.88 TB · 多通道加速".into());
        app.set_online_devices(2);
        app.set_device_count(2);
        app.set_home_greeting("晚上好，工作台已就绪".into());
        app.set_backup_status_text("手动备份模式".into());
        app.set_storage_free_big("12.74 TB".into());
        app.set_storage_ratio_text("已用 29.14 TB / 共 41.88 TB".into());
        app.set_storage_used_pct_int(70);
        app.set_cloud_share_pct(8.0);
        app.set_nas_rest_pct(62.0);
        app.set_cloud_file_count(200);
        app.set_cloud_file_bytes_text("148.62 GB".into());
        app.set_throughput_7d_val("312.40 GiB".into());
        app.set_throughput_7d_sub("均速 428.5 Mbps".into());
        app.set_live_speed_val("0.0 Mbps".into());
        app.set_live_speed_sub("当前空闲".into());
        app.set_folder_count(3);
        app.set_drive_cap_compact("29.1T / 41.9T".into());
        app.set_completed_count(27);
        app.set_completed_bytes_text("96.40 GB".into());
        app.set_storage_headline_detail("已使用 29.14 TB / 共 41.88 TB".into());
        app.set_storage_free_label("剩余可用 12.74 TB (30%)".into());
        app.set_seg_video_pct(6.0);
        app.set_seg_doc_pct(3.0);
        app.set_seg_nas_pct(61.0);
        app.set_output_dir(r"C:\Users\12705\Downloads\FogNAS".into());
        app.set_output_dir_short(r"Downloads\FogNAS".into());
        app.set_control_url("https://v.fogidc.com".into());
        app.set_node_id("fs-win-fognas-win-jimmy".into());
        app.set_daemon_port(7472);
        app.set_heartbeat_text("正常 (18:09:51)".into());
        app.set_is_configured(true);

        app.set_home_recent_files(ModelRc::new(VecModel::from(vec![
            HomeRecentFileItem {
                content_hash: "h1".into(),
                file_name: "IMG_4821_旅行原图.HEIC".into(),
                kind: "image".into(),
                ext: "HEIC".into(),
                meta_text: "4.82 MB · 群晖 SA6400 NAS".into(),
                available: true,
            },
            HomeRecentFileItem {
                content_hash: "h2".into(),
                file_name: "DJI_20261204_4K60_航拍.MP4".into(),
                kind: "video".into(),
                ext: "MP4".into(),
                meta_text: "1.42 GB · 群晖 SA6400 NAS".into(),
                available: true,
            },
            HomeRecentFileItem {
                content_hash: "h3".into(),
                file_name: "FogNAS_架构归档_2026.zip".into(),
                kind: "archive".into(),
                ext: "ZIP".into(),
                meta_text: "286.40 MB · 群晖 SA6400 NAS".into(),
                available: true,
            },
            HomeRecentFileItem {
                content_hash: "h4".into(),
                file_name: "项目复盘文档.pdf".into(),
                kind: "document".into(),
                ext: "PDF".into(),
                meta_text: "12.30 MB · 群晖 SA6400 NAS".into(),
                available: true,
            },
        ])));

        app.set_home_top_folders(ModelRc::new(VecModel::from(vec![
            HomeFolderItem {
                id: "f1".into(),
                name: "相册与视频备份".into(),
                meta_text: "142 个文件 · 118.40 GB".into(),
            },
            HomeFolderItem {
                id: "f2".into(),
                name: "工作文档归档".into(),
                meta_text: "58 个文件 · 30.22 GB".into(),
            },
        ])));

        app.set_devices(ModelRc::new(VecModel::from(vec![
            DeviceItem {
                node_id: "fs-cn-synology-sa6400".into(),
                name: "群晖 SA6400 NAS".into(),
                kind: "nas".into(),
                kind_label: "私有 NAS".into(),
                online: true,
                is_default: true,
                is_current: false,
                storage_used_pct: 70.0,
                storage_free_text: "12.74 TB".into(),
                storage_total_text: "41.88 TB".into(),
                sub_text: "私有 NAS · 余 12.74 TB (30%)".into(),
                last_seen: "刚刚在线".into(),
            },
            DeviceItem {
                node_id: "fs-win-fognas-win-jimmy".into(),
                name: "Jimmy-PC (Windows)".into(),
                kind: "windows".into(),
                kind_label: "Windows".into(),
                online: true,
                is_default: false,
                is_current: true,
                storage_used_pct: 0.0,
                storage_free_text: "--".into(),
                storage_total_text: "".into(),
                sub_text: "Windows · 本机在线".into(),
                last_seen: "刚刚在线".into(),
            },
        ])));

        app.set_drive_items(ModelRc::new(VecModel::from(vec![
            DriveRowItem {
                key: "f1".into(),
                content_hash: "".into(),
                file_name: "相册与视频备份".into(),
                kind: "folder".into(),
                size_text: "文件夹".into(),
                stored_on: "云端目录".into(),
                time_text: "".into(),
                is_folder: true,
                is_local: false,
                local_path: "".into(),
                available: true,
            },
            DriveRowItem {
                key: "h1".into(),
                content_hash: "h1".into(),
                file_name: "IMG_4821_旅行原图.HEIC".into(),
                kind: "image".into(),
                size_text: "4.82 MB".into(),
                stored_on: "群晖 SA6400 NAS".into(),
                time_text: "2026-12-04 18:02".into(),
                is_folder: false,
                is_local: true,
                local_path: "sample.heic".into(),
                available: true,
            },
            DriveRowItem {
                key: "h2".into(),
                content_hash: "h2".into(),
                file_name: "DJI_20261204_4K60_航拍.MP4".into(),
                kind: "video".into(),
                size_text: "1.42 GB".into(),
                stored_on: "群晖 SA6400 NAS".into(),
                time_text: "2026-12-04 17:40".into(),
                is_folder: false,
                is_local: false,
                local_path: "".into(),
                available: true,
            },
        ])));

        app.set_nas_breadcrumbs(ModelRc::new(VecModel::from(vec![BreadcrumbItem {
            label: "NAS".into(),
            target: "".into(),
            is_current: true,
        }])));
        app.set_nas_count_text("3 个文件夹 · 0 个文件".into());
        app.set_nas_entries(ModelRc::new(VecModel::from(vec![
            NasEntryItem {
                name: "volume1".into(),
                path: "volume1".into(),
                kind: "volume".into(),
                size_text: "可用 531.19 GB".into(),
                time_text: "".into(),
                has_capacity: true,
                used_pct: 40.0,
                capacity_label: "共 884.14 GB".into(),
            },
            NasEntryItem {
                name: "volume2".into(),
                path: "volume2".into(),
                kind: "volume".into(),
                size_text: "可用 8.13 TB".into(),
                time_text: "".into(),
                has_capacity: true,
                used_pct: 22.0,
                capacity_label: "共 10.45 TB".into(),
            },
            NasEntryItem {
                name: "volume3".into(),
                path: "volume3".into(),
                kind: "volume".into(),
                size_text: "可用 12.74 TB".into(),
                time_text: "".into(),
                has_capacity: true,
                used_pct: 70.0,
                capacity_label: "共 41.88 TB".into(),
            },
        ])));

        app.set_transfer_history(ModelRc::new(VecModel::from(vec![HistoryTransferItem {
            plan_id: "p1".into(),
            file_name: "DJI_20261204_4K60_航拍.MP4".into(),
            kind: "video".into(),
            direction: "upload".into(),
            status: "completed".into(),
            status_text: "已完成".into(),
            size_text: "1.42 GB".into(),
            speed_text: "512.4 Mbps".into(),
            time_text: "2026-12-04 17:40".into(),
            target_label: "群晖 SA6400 NAS".into(),
        }])));

        // Render all tabs + paper light theme
        for (tab, theme_idx, fname) in [
            ("home", 0, "01_home_dark.png"),
            ("home", 3, "02_home_paper.png"),
            ("drive", 0, "03_drive.png"),
            ("nas", 0, "04_nas.png"),
            ("transfers", 0, "05_transfers.png"),
            ("devices", 0, "06_devices.png"),
            ("settings", 0, "07_settings.png"),
        ] {
            FogTheme::get(&app).set_theme_index(theme_idx);
            app.set_active_tab(tab.into());
            save_window_png(&sw_win, w, h, &out_dir.join(fname));
        }

        // Also capture collapsed sidebar state
        FogTheme::get(&app).set_theme_index(0);
        app.set_active_tab("home".into());
        app.set_sidebar_collapsed(true);
        save_window_png(&sw_win, w, h, &out_dir.join("08_home_collapsed.png"));
    }
}
