//! Clean UI-thread Controller bridging Slint `AppWindow` <-> `BackendService` + LGPL Media Preview.
//! Never crosses thread boundaries: all backend results arrive as typed `BackendEvent` messages.

use crate::backend::{BackendCommand, BackendEvent, BackendService};
use crate::format::{
    format_bytes, format_eta, format_speed_mbps, format_timestamp_short, is_image_ext,
    is_media_ext, nas_entry_glyph, split_nas_upload_target,
};
use crate::media::mpv::{format_time_mmss, EmbeddedMpvPlayer};
use crate::{
    ActiveTransferItem, AppWindow, FogTheme, HistoryTransferItem, NasCrumb, NasEntryRow,
};
use serde_json::{json, Value};
use slint::winit_030::{winit, EventResult, WinitWindowAccessor};
use slint::{
    ComponentHandle, Image, ModelRc, Rgba8Pixel, SharedPixelBuffer, Timer, TimerMode, VecModel,
};
use std::cell::{Cell, RefCell};
use std::path::PathBuf;
use std::rc::Rc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, Weak};
use std::time::Duration;

pub struct AppController {
    app_weak: slint::Weak<AppWindow>,
    backend: Arc<Mutex<BackendService>>,
    nas_all_entries: RefCell<Vec<NasEntryRow>>,
    nas_request_seq: Cell<u64>,
    toast_timer: Timer,
    settings_loaded_once: Cell<bool>,
    // Lazy LGPL libmpv preview (zero Arc cycle: callback only holds Weak!)
    mpv_owner: RefCell<Option<Arc<EmbeddedMpvPlayer>>>,
    mpv_weak: Arc<Mutex<Weak<EmbeddedMpvPlayer>>>,
    mpv_pending: Arc<AtomicBool>,
    preview_vp_phys: RefCell<(u32, u32)>,
}

impl AppController {
    pub fn bind(app: &AppWindow, backend: Arc<Mutex<BackendService>>) -> Rc<Self> {
        let ctrl = Rc::new(Self {
            app_weak: app.as_weak(),
            backend,
            nas_all_entries: RefCell::new(Vec::new()),
            nas_request_seq: Cell::new(0),
            toast_timer: Timer::default(),
            settings_loaded_once: Cell::new(false),
            mpv_owner: RefCell::new(None),
            mpv_weak: Arc::new(Mutex::new(Weak::new())),
            mpv_pending: Arc::new(AtomicBool::new(false)),
            preview_vp_phys: RefCell::new((1280, 720)),
        });

        ctrl.wire_nas_and_upload_callbacks(app);
        ctrl.wire_transfer_callbacks(app);
        ctrl.wire_settings_callbacks(app);
        ctrl.wire_preview_callbacks(app);
        ctrl.wire_window_chrome_and_drop(app);

        ctrl.send_cmd(BackendCommand::RequestSnapshot);
        ctrl.browse_nas(String::new());
        ctrl
    }

    fn send_cmd(&self, cmd: BackendCommand) {
        if let Ok(svc) = self.backend.lock() {
            let _ = svc.send(cmd);
        }
    }

    pub fn handle_event(&self, ev: BackendEvent) {
        let Some(app) = self.app_weak.upgrade() else {
            return;
        };
        match ev {
            BackendEvent::StateSnapshot(val) => {
                apply_daemon_state(&app, &val, &self.settings_loaded_once);
            }
            BackendEvent::TransferCompleted => {
                self.refresh_current_nas();
            }
            BackendEvent::NasListed {
                seq,
                req_path,
                result,
            } => {
                if self.nas_request_seq.get() != seq {
                    return;
                }
                app.set_nas_loading(false);
                match result {
                    Ok(listing) => {
                        let resolved_path = listing["path"]
                            .as_str()
                            .unwrap_or(&req_path)
                            .trim()
                            .trim_matches('/')
                            .to_string();
                        let parent_path = listing["parent"]
                            .as_str()
                            .unwrap_or("")
                            .trim()
                            .trim_matches('/')
                            .to_string();
                        let crumbs = build_crumbs(&resolved_path);
                        let rows = parse_nas_entries(&listing["entries"]);
                        let folder_cnt = rows.iter().filter(|r| r.kind != "file").count();
                        let file_cnt = rows.len() - folder_cnt;

                        app.set_nas_current_path(resolved_path.clone().into());
                        app.set_nas_parent_path(parent_path.into());
                        app.set_nas_can_go_up(!resolved_path.is_empty());
                        app.set_nas_crumbs(ModelRc::new(VecModel::from(crumbs)));
                        app.set_nas_count_text(
                            format!("{folder_cnt} 个文件夹 · {file_cnt} 个文件").into(),
                        );
                        app.set_nas_search_query("".into());
                        app.set_nas_error("".into());
                        update_upload_target_label(&app, &resolved_path);

                        *self.nas_all_entries.borrow_mut() = rows.clone();
                        app.set_nas_entries(ModelRc::new(VecModel::from(rows)));
                    }
                    Err(err) => {
                        app.set_nas_error(err.into());
                    }
                }
            }
            BackendEvent::UploadSubmitted { dest_label, result } => match result {
                Ok(v) => {
                    let queued = v["queued"].as_u64().unwrap_or(0);
                    let skipped = v["skipped"].as_u64().unwrap_or(0);
                    let msg = if skipped > 0 {
                        format!("已入队 {queued} 个文件（跳过 {skipped} 个空/无效项）→ {dest_label}")
                    } else {
                        format!("已入队 {queued} 个文件 → {dest_label}")
                    };
                    self.show_toast("ok", msg);
                    app.set_active_tab("transfers".into());
                }
                Err(err) => {
                    self.show_toast("err", format!("上传提交失败: {err}"));
                }
            },
            BackendEvent::TransferCancelled { plan_id, ok } => {
                if ok {
                    self.show_toast("info", format!("已请求取消任务 {plan_id}"));
                } else {
                    self.show_toast("err", "任务已完成或无法取消");
                }
            }
            BackendEvent::SettingsSaved(result) => match result {
                Ok(val) => {
                    apply_daemon_state(&app, &val, &self.settings_loaded_once);
                    self.show_toast("ok", "设置已保存至 %APPDATA%\\FogNAS");
                }
                Err(err) => {
                    self.show_toast("err", format!("保存失败: {err}"));
                }
            },
            BackendEvent::Toast { level, message } => {
                self.show_toast(level, message);
            }
            BackendEvent::ImageDecoded(result) => match result {
                Ok(img) => {
                    let buf = SharedPixelBuffer::<Rgba8Pixel>::clone_from_slice(
                        &img.rgba,
                        img.width,
                        img.height,
                    );
                    app.set_preview_image(Image::from_rgba8(buf));
                    app.set_preview_has_image(true);
                    app.set_preview_subtitle(
                        format!(
                            "{} · 原图 {}×{} ({}) · {} ms",
                            img.decoder,
                            img.orig_width,
                            img.orig_height,
                            img.rotation_note,
                            img.decode_ms
                        )
                        .into(),
                    );
                }
                Err(err) => {
                    app.set_preview_mode("error".into());
                    app.set_preview_error(err.into());
                }
            },
        }
    }

    pub fn show_toast(&self, level: &str, msg: impl Into<String>) {
        let Some(a) = self.app_weak.upgrade() else {
            return;
        };
        a.set_toast_level(level.into());
        a.set_toast_text(msg.into().into());
        a.set_toast_visible(true);
        let weak = self.app_weak.clone();
        self.toast_timer
            .start(TimerMode::SingleShot, Duration::from_secs(4), move || {
                if let Some(a2) = weak.upgrade() {
                    a2.set_toast_visible(false);
                }
            });
    }

    pub fn browse_nas(&self, target_path: String) {
        let seq = self.nas_request_seq.get().wrapping_add(1);
        self.nas_request_seq.set(seq);
        if let Some(a) = self.app_weak.upgrade() {
            a.set_nas_loading(true);
            a.set_nas_error("".into());
        }
        self.send_cmd(BackendCommand::BrowseNas {
            seq,
            path: target_path,
        });
    }

    pub fn refresh_current_nas(&self) {
        if let Some(a) = self.app_weak.upgrade() {
            let cur = a.get_nas_current_path().to_string();
            self.browse_nas(cur);
        }
    }

    fn apply_nas_filter(&self, query: &str) {
        let Some(a) = self.app_weak.upgrade() else {
            return;
        };
        let q = query.trim().to_ascii_lowercase();
        let all = self.nas_all_entries.borrow();
        let filtered: Vec<NasEntryRow> = if q.is_empty() {
            all.clone()
        } else {
            all.iter()
                .filter(|e| e.name.to_ascii_lowercase().contains(&q))
                .cloned()
                .collect()
        };
        a.set_nas_entries(ModelRc::new(VecModel::from(filtered)));
    }

    pub fn submit_uploads(&self, paths: Vec<PathBuf>) {
        if paths.is_empty() {
            return;
        }
        let Some(a) = self.app_weak.upgrade() else {
            return;
        };
        if !a.get_configured() {
            self.show_toast("err", "当前设备尚未绑定控制面，请先检查 %APPDATA%\\FogNAS 配置");
            return;
        }

        let nas_path = a.get_nas_current_path().to_string();
        let (target_volume, target_account, target_folder) = split_nas_upload_target(&nas_path);
        let file_paths: Vec<String> = paths
            .into_iter()
            .map(|p| p.to_string_lossy().into_owned())
            .collect();
        let count_hint = file_paths.len();
        let dest_label = if nas_path.is_empty() {
            a.get_default_target_label().to_string()
        } else {
            nas_path
        };

        self.show_toast(
            "info",
            format!("正在提交 {count_hint} 项到 {dest_label}（扫描目录中）..."),
        );

        self.send_cmd(BackendCommand::StartUploads {
            file_paths,
            target_volume,
            target_account,
            target_folder,
            dest_label,
        });
    }

    pub fn release_mpv(&self) {
        if let Ok(mut w) = self.mpv_weak.lock() {
            *w = Weak::new();
        }
        let _ = self.mpv_owner.borrow_mut().take();
        if let Some(a) = self.app_weak.upgrade() {
            a.set_preview_video_has_frame(false);
            a.set_preview_video_playing(false);
            a.set_preview_video_pos(0.0);
            a.set_preview_video_time_text("00:00 / 00:00".into());
            a.set_preview_video_telemetry("".into());
        }
    }

    pub fn shutdown_all(&self) {
        self.release_mpv();
        if let Ok(mut svc) = self.backend.lock() {
            svc.shutdown();
        }
    }

    // ========================================================================
    // Callback Wiring
    // ========================================================================

    fn wire_nas_and_upload_callbacks(self: &Rc<Self>, app: &AppWindow) {
        {
            let c = Rc::clone(self);
            app.on_nas_navigate(move |p| c.browse_nas(p.to_string()));
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_nas_go_up(move || {
                if let Some(a) = weak.upgrade() {
                    c.browse_nas(a.get_nas_parent_path().to_string());
                }
            });
        }
        {
            let c = Rc::clone(self);
            app.on_nas_refresh(move || c.refresh_current_nas());
        }
        {
            let c = Rc::clone(self);
            app.on_nas_filter_changed(move |q| c.apply_nas_filter(q.as_str()));
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_upload_files(move || {
                let Some(a) = weak.upgrade() else { return };
                let dialog = parented_dialog(&a, "选择要上传到 NAS 的文件");
                let c2 = Rc::clone(&c);
                let _ = slint::spawn_local(async move {
                    if let Some(files) = dialog.pick_files().await {
                        let paths = files.into_iter().map(|f| f.path().to_path_buf()).collect();
                        c2.submit_uploads(paths);
                    }
                });
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_upload_folder(move || {
                let Some(a) = weak.upgrade() else { return };
                let dialog = parented_dialog(&a, "选择要上传到 NAS 的整个文件夹");
                let c2 = Rc::clone(&c);
                let _ = slint::spawn_local(async move {
                    if let Some(folder) = dialog.pick_folder().await {
                        c2.submit_uploads(vec![folder.path().to_path_buf()]);
                    }
                });
            });
        }
    }

    fn wire_transfer_callbacks(self: &Rc<Self>, app: &AppWindow) {
        {
            let c = Rc::clone(self);
            app.on_cancel_transfer(move |plan_id| {
                c.send_cmd(BackendCommand::CancelTransfer(plan_id.to_string()));
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_toggle_pause(move || {
                if let Some(a) = weak.upgrade() {
                    c.send_cmd(BackendCommand::SetPaused(!a.get_daemon_paused()));
                }
            });
        }
        {
            let c = Rc::clone(self);
            app.on_poll_now(move || {
                c.show_toast("info", "正在轮询控制面下发任务...");
                c.send_cmd(BackendCommand::PollNow);
            });
        }
        {
            let c = Rc::clone(self);
            app.on_sync_workspace(move || {
                c.show_toast("info", "正在同步设备与工作区...");
                c.send_cmd(BackendCommand::SyncWorkspace);
            });
        }
    }

    fn wire_settings_callbacks(self: &Rc<Self>, app: &AppWindow) {
        {
            let weak = app.as_weak();
            app.on_select_theme(move |tid| {
                if let Some(a) = weak.upgrade() {
                    a.global::<FogTheme>().set_theme_id(tid.clamp(0, 2));
                }
            });
        }
        {
            let weak = app.as_weak();
            app.on_pick_output_dir(move || {
                let Some(a) = weak.upgrade() else { return };
                let dialog = parented_dialog(&a, "选择下载保存目录");
                let weak2 = weak.clone();
                let _ = slint::spawn_local(async move {
                    if let Some(folder) = dialog.pick_folder().await {
                        if let Some(a2) = weak2.upgrade() {
                            a2.set_setting_output_dir(
                                folder.path().to_string_lossy().as_ref().into(),
                            );
                        }
                    }
                });
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_save_settings(move || {
                let Some(a) = weak.upgrade() else { return };
                let patch = json!({
                    "outputDir": a.get_setting_output_dir().to_string(),
                    "enableMicroBundles": a.get_setting_micro_bundles(),
                    "minimizeToTray": a.get_setting_minimize_to_tray(),
                });
                c.send_cmd(BackendCommand::UpdateSettings(patch));
            });
        }
    }

    fn ensure_mpv(&self) -> Option<Arc<EmbeddedMpvPlayer>> {
        if let Some(existing) = self.mpv_owner.borrow().as_ref() {
            return Some(Arc::clone(existing));
        }
        let (rw, rh) = *self.preview_vp_phys.borrow();
        let app_weak_cb = self.app_weak.clone();
        let pending_cb = Arc::clone(&self.mpv_pending);
        let weak_cb = Arc::clone(&self.mpv_weak);

        let notify = Arc::new(move || {
            if pending_cb
                .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
                .is_err()
            {
                return;
            }
            let app_weak_ui = app_weak_cb.clone();
            let pending_ui = Arc::clone(&pending_cb);
            let weak_ui = Arc::clone(&weak_cb);
            let _ = slint::invoke_from_event_loop(move || {
                pending_ui.store(false, Ordering::Release);
                let Some(a) = app_weak_ui.upgrade() else { return };
                let player_opt = weak_ui.lock().ok().and_then(|w| w.upgrade());
                let Some(player) = player_opt else { return };

                if let Some(frame) = player.take_latest_frame() {
                    let buf = SharedPixelBuffer::<Rgba8Pixel>::clone_from_slice(
                        &frame.rgba,
                        frame.width,
                        frame.height,
                    );
                    a.set_preview_video_frame(Image::from_rgba8(buf));
                    a.set_preview_video_has_frame(true);
                }

                let st = player.snapshot_state();
                a.set_preview_video_playing(st.playing);
                a.set_preview_video_muted(st.muted);
                a.set_preview_video_pos(st.time_pos as f32);
                a.set_preview_video_duration(st.duration as f32);
                a.set_preview_video_time_text(
                    format!(
                        "{} / {}",
                        format_time_mmss(st.time_pos),
                        format_time_mmss(st.duration)
                    )
                    .into(),
                );
                let hw = if st.hwdec.is_empty() { "sw" } else { &st.hwdec };
                let lic = if st.is_lgpl { "LGPL-2.1+" } else { "GPL!" };
                a.set_preview_video_telemetry(
                    format!(
                        "libmpv {lic} · {}×{} ({:.1}fps · {:.1}ms/帧 · hwdec={})",
                        st.render_w, st.render_h, st.fps, st.avg_render_ms, hw
                    )
                    .into(),
                );
                if !st.last_error.is_empty() {
                    a.set_preview_error(st.last_error.into());
                }
            });
        });

        match EmbeddedMpvPlayer::start(rw, rh, notify) {
            Ok(p) => {
                let arc_p = Arc::new(p);
                if let Ok(mut w) = self.mpv_weak.lock() {
                    *w = Arc::downgrade(&arc_p);
                }
                *self.mpv_owner.borrow_mut() = Some(Arc::clone(&arc_p));
                Some(arc_p)
            }
            Err(e) => {
                if let Some(a) = self.app_weak.upgrade() {
                    a.set_preview_mode("error".into());
                    a.set_preview_error(format!("无法启动 LGPL libmpv: {e:#}").into());
                }
                None
            }
        }
    }

    pub fn open_local_file_preview(&self, path: PathBuf) {
        let Some(a) = self.app_weak.upgrade() else {
            return;
        };
        let name = path
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("媒体文件")
            .to_string();
        a.set_preview_title(name.into());
        a.set_preview_error("".into());
        a.set_preview_open(true);

        if is_image_ext(&path) {
            self.release_mpv();
            a.set_preview_mode("image".into());
            a.set_preview_has_image(false);
            a.set_preview_subtitle("正在通过 LGPL libheif / image 解码...".into());
            self.send_cmd(BackendCommand::DecodeLocalImage {
                path,
                max_dim: 2048,
            });
        } else if is_media_ext(&path) {
            a.set_preview_mode("video".into());
            a.set_preview_has_image(false);
            a.set_preview_video_has_frame(false);
            a.set_preview_subtitle("正在启动自编 LGPL libmpv...".into());
            if let Some(p) = self.ensure_mpv() {
                p.load_file(path);
            }
        } else {
            self.release_mpv();
            a.set_preview_mode("error".into());
            a.set_preview_error(
                "暂不支持该文件格式的内置预览（支持 HEIC/AVIF/JPG/PNG/MP4/MKV/MOV/MP3/FLAC）"
                    .into(),
            );
        }
    }

    fn wire_preview_callbacks(self: &Rc<Self>, app: &AppWindow) {
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_open_local_preview(move || {
                let Some(a) = weak.upgrade() else { return };
                let dialog = parented_dialog(&a, "选择要预览的图片 / 视频 / 音频").add_filter(
                    "图片与音视频",
                    &[
                        "heic", "heif", "avif", "jpg", "jpeg", "png", "webp", "bmp", "mp4", "mkv",
                        "mov", "avi", "webm", "mp3", "flac", "wav", "m4a",
                    ],
                );
                let c2 = Rc::clone(&c);
                let _ = slint::spawn_local(async move {
                    if let Some(file) = dialog.pick_file().await {
                        c2.open_local_file_preview(file.path().to_path_buf());
                    }
                });
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_close_preview(move || {
                c.release_mpv();
                if let Some(a) = weak.upgrade() {
                    a.set_preview_open(false);
                    a.set_preview_has_image(false);
                }
            });
        }
        {
            let c = Rc::clone(self);
            app.on_preview_video_toggle_play(move || {
                if let Some(p) = c.mpv_owner.borrow().as_ref() {
                    p.toggle_play();
                }
            });
        }
        {
            let c = Rc::clone(self);
            app.on_preview_video_seek(move |sec| {
                if let Some(p) = c.mpv_owner.borrow().as_ref() {
                    p.seek(sec as f64);
                }
            });
        }
        {
            let c = Rc::clone(self);
            app.on_preview_video_set_volume(move |vol| {
                if let Some(p) = c.mpv_owner.borrow().as_ref() {
                    p.set_volume(vol as f64);
                }
            });
        }
        {
            let c = Rc::clone(self);
            app.on_preview_video_toggle_mute(move || {
                if let Some(p) = c.mpv_owner.borrow().as_ref() {
                    p.toggle_mute();
                }
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_preview_video_viewport_resized(move |lw, lh| {
                if lw <= 0 || lh <= 0 {
                    return;
                }
                let scale = weak
                    .upgrade()
                    .map(|a| a.window().scale_factor() as f64)
                    .unwrap_or(1.0);
                let pw = ((lw as f64) * scale).round() as u32;
                let ph = ((lh as f64) * scale).round() as u32;
                *c.preview_vp_phys.borrow_mut() = (pw, ph);
                if let Some(p) = c.mpv_owner.borrow().as_ref() {
                    p.set_render_size(pw, ph);
                }
            });
        }
    }

    fn wire_window_chrome_and_drop(self: &Rc<Self>, app: &AppWindow) {
        {
            let weak = app.as_weak();
            app.on_drag_window(move || {
                if let Some(a) = weak.upgrade() {
                    a.window().with_winit_window(|w| {
                        let _ = w.drag_window();
                    });
                }
            });
        }
        {
            let weak = app.as_weak();
            app.on_toggle_maximize(move || {
                if let Some(a) = weak.upgrade() {
                    a.window().with_winit_window(|w| {
                        let next = !w.is_maximized();
                        w.set_maximized(next);
                        a.set_is_maximized(next);
                    });
                }
            });
        }
        {
            let weak = app.as_weak();
            app.on_minimize_window(move || {
                if let Some(a) = weak.upgrade() {
                    a.window().with_winit_window(|w| {
                        w.set_minimized(true);
                    });
                }
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_hide_to_tray(move || {
                c.release_mpv();
                if let Some(a) = weak.upgrade() {
                    a.set_preview_open(false);
                    let _ = a.hide();
                }
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_close_window(move || {
                if let Some(a) = weak.upgrade() {
                    if a.get_setting_minimize_to_tray() {
                        c.release_mpv();
                        a.set_preview_open(false);
                        let _ = a.hide();
                        return;
                    }
                }
                c.shutdown_all();
                let _ = slint::quit_event_loop();
            });
        }
        {
            let weak = app.as_weak();
            app.on_start_resize(move |dir| {
                use winit::window::ResizeDirection as D;
                let mapped = match dir.as_str() {
                    "north" => D::North,
                    "south" => D::South,
                    "west" => D::West,
                    "east" => D::East,
                    "northwest" => D::NorthWest,
                    "northeast" => D::NorthEast,
                    "southwest" => D::SouthWest,
                    "southeast" => D::SouthEast,
                    _ => return,
                };
                if let Some(a) = weak.upgrade() {
                    a.window().with_winit_window(|w| {
                        let _ = w.drag_resize_window(mapped);
                    });
                }
            });
        }

        let pending_drops: Rc<RefCell<Vec<PathBuf>>> = Rc::new(RefCell::new(Vec::new()));
        let drop_timer = Rc::new(Timer::default());
        let hover_count = Rc::new(Cell::new(0usize));
        let weak = app.as_weak();
        let ctrl = Rc::clone(self);

        app.window().on_winit_window_event(move |slint_win, event| {
            use winit::event::WindowEvent;
            match event {
                WindowEvent::HoveredFile(path) => {
                    let cnt = hover_count.get() + 1;
                    hover_count.set(cnt);
                    if let Some(a) = weak.upgrade() {
                        a.set_is_drag_hovering(true);
                        let hint = if cnt > 1 {
                            format!("已悬停 {cnt} 个文件/文件夹 · {}", path.display())
                        } else {
                            path.display().to_string()
                        };
                        a.set_hover_hint(hint.into());
                    }
                }
                WindowEvent::HoveredFileCancelled => {
                    hover_count.set(0);
                    if let Some(a) = weak.upgrade() {
                        a.set_is_drag_hovering(false);
                        a.set_hover_hint("".into());
                    }
                }
                WindowEvent::DroppedFile(path) => {
                    hover_count.set(0);
                    if let Some(a) = weak.upgrade() {
                        a.set_is_drag_hovering(false);
                        a.set_hover_hint("".into());
                    }
                    pending_drops.borrow_mut().push(path.clone());
                    let pending_cb = Rc::clone(&pending_drops);
                    let ctrl_cb = Rc::clone(&ctrl);
                    drop_timer.start(TimerMode::SingleShot, Duration::from_millis(60), move || {
                        let batch: Vec<PathBuf> = pending_cb.borrow_mut().drain(..).collect();
                        if !batch.is_empty() {
                            ctrl_cb.submit_uploads(batch);
                        }
                    });
                }
                WindowEvent::Resized(phys) => {
                    let scale = slint_win.scale_factor() as f64;
                    sync_maximize_button_hitbox(scale, phys.width);
                    if let Some(a) = weak.upgrade() {
                        slint_win.with_winit_window(|w| {
                            a.set_is_maximized(w.is_maximized());
                        });
                    }
                }
                WindowEvent::ScaleFactorChanged { scale_factor, .. } => {
                    let size = slint_win.size();
                    sync_maximize_button_hitbox(*scale_factor, size.width);
                }
                _ => {}
            }
            EventResult::Propagate
        });
    }
}

// ============================================================================
// Pure State Projection Helpers
// ============================================================================

pub fn sync_maximize_button_hitbox(scale: f64, phys_w: u32) {
    let s = scale.max(1.0);
    let right = phys_w as i32 - (52.0 * s).round() as i32;
    let left = right - (38.0 * s).round() as i32;
    let top = (7.0 * s).round() as i32;
    let bottom = (37.0 * s).round() as i32;
    crate::win_chrome::update_maximize_button_rect(left, top, right, bottom);
}

fn parented_dialog(app: &AppWindow, title: &str) -> rfd::AsyncFileDialog {
    app.window()
        .with_winit_window(|w| rfd::AsyncFileDialog::new().set_title(title).set_parent(w))
        .unwrap_or_else(|| rfd::AsyncFileDialog::new().set_title(title))
}

fn update_upload_target_label(app: &AppWindow, nas_path: &str) {
    let target = app.get_default_target_label();
    let label = if nas_path.trim().is_empty() {
        format!("{target} / 默认目录")
    } else {
        format!("{target} / {nas_path}")
    };
    app.set_nas_upload_target_label(label.into());
}

fn build_crumbs(path: &str) -> Vec<NasCrumb> {
    let mut crumbs = vec![NasCrumb {
        label: "NAS".into(),
        target: "".into(),
    }];
    let mut acc = String::new();
    for seg in path.split('/').filter(|s| !s.is_empty()) {
        if !acc.is_empty() {
            acc.push('/');
        }
        acc.push_str(seg);
        crumbs.push(NasCrumb {
            label: seg.into(),
            target: acc.clone().into(),
        });
    }
    crumbs
}

fn parse_nas_entries(val: &Value) -> Vec<NasEntryRow> {
    let Some(arr) = val.as_array() else {
        return Vec::new();
    };
    arr.iter()
        .map(|item| {
            let name = item["name"].as_str().unwrap_or("").to_string();
            let path = item["path"].as_str().unwrap_or("").to_string();
            let kind = item["kind"].as_str().unwrap_or("file").to_string();
            let total_cap = item["capacity_total_bytes"].as_u64().unwrap_or(0);
            let avail_cap = item["capacity_available_bytes"].as_u64();
            let has_capacity = kind == "volume" && total_cap > 0 && avail_cap.is_some();
            let (used_pct, capacity_text) = if has_capacity {
                let avail = avail_cap.unwrap_or(0).min(total_cap);
                let used = total_cap - avail;
                let pct = ((used as f64) / (total_cap as f64) * 100.0).clamp(0.0, 100.0) as f32;
                (
                    pct,
                    format!("已用 {:.0}% · 共 {}", pct, format_bytes(total_cap)),
                )
            } else {
                (0.0, String::new())
            };

            let size_text = if kind == "file" {
                item["size_bytes"]
                    .as_u64()
                    .map(format_bytes)
                    .unwrap_or_default()
            } else if has_capacity {
                format!("可用 {}", format_bytes(avail_cap.unwrap_or(0)))
            } else {
                String::new()
            };

            let modified_text = item["modified_at"]
                .as_str()
                .map(format_timestamp_short)
                .unwrap_or_default();

            let glyph = nas_entry_glyph(&kind, &name);

            NasEntryRow {
                name: name.into(),
                path: path.into(),
                kind: kind.into(),
                glyph: glyph.into(),
                size_text: size_text.into(),
                modified_text: modified_text.into(),
                has_capacity,
                used_pct,
                capacity_text: capacity_text.into(),
            }
        })
        .collect()
}

fn apply_daemon_state(app: &AppWindow, state: &Value, settings_loaded_once: &Cell<bool>) {
    let health = &state["health"];
    let config = &state["config"];

    let configured = health["configured"].as_bool().unwrap_or(false);
    let paused = health["paused"].as_bool().unwrap_or(false);
    let active_count = health["activeCount"].as_i64().unwrap_or(0) as i32;
    let completed_count = health["completedCount"].as_i64().unwrap_or(0) as i32;
    let agg_speed = health["aggregateSpeedMbps"].as_f64().unwrap_or(0.0);

    app.set_configured(configured);
    app.set_daemon_paused(paused);
    app.set_active_transfer_count(active_count);
    app.set_completed_transfer_count(completed_count);
    app.set_aggregate_speed_text(format_speed_mbps(agg_speed).into());

    let device_name = health["deviceName"]
        .as_str()
        .filter(|s| !s.is_empty())
        .unwrap_or("FogNAS 本机");
    let node_id = health["nodeId"].as_str().unwrap_or("");
    let control_url = health["controlUrl"].as_str().unwrap_or("");
    let target_label = config["defaultTargetLabel"]
        .as_str()
        .filter(|s| !s.is_empty())
        .or_else(|| config["defaultTargetNodeId"].as_str().filter(|s| !s.is_empty()))
        .unwrap_or("SA6400 NAS");

    app.set_device_name(device_name.into());
    app.set_node_id(node_id.into());
    app.set_control_url(control_url.into());
    app.set_default_target_label(target_label.into());
    update_upload_target_label(app, app.get_nas_current_path().as_str());

    let hb_err = health["lastHeartbeatError"].as_str().unwrap_or("");
    let hb_at = health["lastHeartbeatAt"].as_str().unwrap_or("");
    if !configured {
        app.set_connection_ok(false);
        app.set_connection_status_text("未绑定控制面".into());
        app.set_daemon_status_text("等待绑定控制面".into());
    } else if !hb_err.is_empty() {
        app.set_connection_ok(false);
        app.set_connection_status_text(format!("心跳异常: {hb_err}").into());
        app.set_daemon_status_text(format!("心跳异常: {hb_err}").into());
    } else if !hb_at.is_empty() {
        app.set_connection_ok(true);
        app.set_connection_status_text("已连接 · L1 多通道".into());
        app.set_daemon_status_text(format!("心跳正常 ({})", format_timestamp_short(hb_at)).into());
    } else {
        app.set_connection_ok(true);
        app.set_connection_status_text("已配置 · 连接中".into());
        app.set_daemon_status_text("正在发送心跳...".into());
    }

    if !settings_loaded_once.get() && config.is_object() {
        settings_loaded_once.set(true);
        if let Some(out_dir) = config["outputDir"].as_str() {
            app.set_setting_output_dir(out_dir.into());
        }
        if let Some(mb) = config["enableMicroBundles"].as_bool() {
            app.set_setting_micro_bundles(mb);
        }
        if let Some(mtt) = config["minimizeToTray"].as_bool() {
            app.set_setting_minimize_to_tray(mtt);
        }
    }

    let active_rows: Vec<ActiveTransferItem> = state["activeTransfers"]
        .as_array()
        .map(|arr| {
            arr.iter()
                .map(|t| {
                    let dir_raw = t["direction"].as_str().unwrap_or("download");
                    let is_upload = dir_raw == "upload";
                    let total = t["totalBytes"].as_u64().unwrap_or(0);
                    let done = t["downloadedBytes"].as_u64().unwrap_or(0);
                    let pct = t["progressPct"].as_f64().unwrap_or(0.0).clamp(0.0, 100.0);
                    let mbps = t["speedMbps"].as_f64().unwrap_or(0.0);
                    let eta = t["etaSeconds"].as_f64();
                    let status = t["status"].as_str().unwrap_or("running");
                    let status_cn = match status {
                        "uploading" | "running" => {
                            if is_upload { "上传中" } else { "下载中" }
                        }
                        "queued" | "pending" => "排队中",
                        "verifying" => "校验中",
                        "completed" => "已完成",
                        "cancelled" => "已取消",
                        "failed" => "失败",
                        other => other,
                    };
                    ActiveTransferItem {
                        plan_id: t["planId"].as_str().unwrap_or("").into(),
                        file_name: t["fileName"].as_str().unwrap_or("未命名").into(),
                        direction: if is_upload { "上传" } else { "下载" }.into(),
                        is_upload,
                        target_label: t["targetLabel"].as_str().unwrap_or("").into(),
                        progress_pct: pct as f32,
                        progress_text: format!("{pct:.1}%").into(),
                        speed_text: format_speed_mbps(mbps).into(),
                        bytes_text: format!("{} / {}", format_bytes(done), format_bytes(total))
                            .into(),
                        eta_text: format_eta(eta).into(),
                        status_text: status_cn.into(),
                    }
                })
                .collect()
        })
        .unwrap_or_default();
    app.set_active_transfers(ModelRc::new(VecModel::from(active_rows)));

    let history_rows: Vec<HistoryTransferItem> = state["history"]
        .as_array()
        .map(|arr| {
            arr.iter()
                .take(200)
                .map(|h| {
                    let dir = if h["direction"].as_str() == Some("upload") {
                        "上传"
                    } else {
                        "下载"
                    };
                    let status = h["status"].as_str().unwrap_or("completed");
                    let status_label = match status {
                        "completed" => "已完成",
                        "cancelled" => "已取消",
                        "failed" => "失败",
                        other => other,
                    };
                    HistoryTransferItem {
                        file_name: h["fileName"].as_str().unwrap_or("").into(),
                        direction: dir.into(),
                        size_text: format_bytes(h["sizeBytes"].as_u64().unwrap_or(0)).into(),
                        speed_text: format_speed_mbps(h["avgMbps"].as_f64().unwrap_or(0.0)).into(),
                        status: status.into(),
                        status_label: status_label.into(),
                        completed_at: format_timestamp_short(
                            h["completedAt"].as_str().unwrap_or(""),
                        )
                        .into(),
                        error_text: h["errorMessage"].as_str().unwrap_or("").into(),
                    }
                })
                .collect()
        })
        .unwrap_or_default();
    app.set_history_transfers(ModelRc::new(VecModel::from(history_rows)));
}
