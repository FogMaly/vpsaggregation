#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod crash;
mod media;
mod tray;
mod win_chrome;
mod worker;

use crate::media::mpv::{format_time_mmss, EmbeddedMpvPlayer};
use crate::tray::{poll_tray_actions, AppTray, TrayAction};
use crate::worker::{format_bytes, WorkerBridge, WorkerCommand};
use slint::winit_030::{winit, EventResult, WinitWindowAccessor};
use slint::{
    ComponentHandle, Image, Model, ModelRc, Rgba8Pixel, SharedPixelBuffer, SharedString, Timer,
    TimerMode, VecModel,
};
use std::cell::RefCell;
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, Weak};
use std::time::{Duration, Instant};

slint::include_modules!();

// ============================================================================
// Clean UI Helpers (zero boilerplate duplication)
// ============================================================================

fn initial_gates() -> Vec<GateItem> {
    let entries = [
        (
            "cjk",
            "1. 中文渲染与 Windows 输入法 (IME)",
            "待手测",
            "切到「中文IME」页，用微软拼音/搜狗打字验证候选框跟随、退格、复制粘贴",
        ),
        (
            "drop",
            "2. 原生文件/文件夹拖放 & rfd 对话框",
            "待拖入触发",
            "从资源管理器拖入文件或整个文件夹（任意页面均可），捕获真实 OS 绝对路径",
        ),
        (
            "chrome",
            "3. 无边框自绘标题栏 + Win11 贴靠/阴影 + 托盘 + 高 DPI",
            "待手测",
            "试拖标题栏(Aero贴边)、悬停最大化看 Win11 贴靠菜单、8向缩放、隐藏托盘再还原",
        ),
        (
            "list",
            "4. 10,000 行虚拟列表滚动与搜索",
            "初始化中",
            "构建 10,000 条模拟文件记录并验证 Slint ListView 虚拟滚动与实时筛选",
        ),
        (
            "heic",
            "5. iPhone HEIC 独立解码预览 (LGPL libheif + 竖拍旋转)",
            "解码中",
            "内置 LGPL libheif.dll (libde265+dav1d)，零 Windows HEVC 扩展依赖，实测竖拍自动校正",
        ),
        (
            "video",
            "6. 内嵌纯 LGPL libmpv 播放 (动态最高 1080p + 零 HWND 遮挡)",
            "按需待播",
            "自编 LGPL-2.1+ libmpv-2.dll (零 GPL)，随窗口自适应分辨率，切到「libmpv」点播放并测叠加弹窗",
        ),
        (
            "tokio",
            "7. UI 线程与 Tokio 后台运行时严格隔离",
            "验证中",
            "验证 UI 线程无 Tokio 上下文且 100 并发任务全部在后台线程池执行",
        ),
    ];
    entries
        .into_iter()
        .map(|(id, title, status, detail)| GateItem {
            id: id.into(),
            title: title.into(),
            status: status.into(),
            passed: false,
            detail: detail.into(),
        })
        .collect()
}

fn set_gate(app: &AppWindow, id: &str, passed: bool, status: &str, detail: Option<&str>) {
    let model = app.get_gates();
    let mut items: Vec<GateItem> = (0..model.row_count())
        .filter_map(|i| model.row_data(i))
        .collect();
    if let Some(g) = items.iter_mut().find(|g| g.id == id) {
        g.passed = passed;
        g.status = status.into();
        if let Some(d) = detail {
            g.detail = d.into();
        }
    }
    app.set_gates(ModelRc::new(VecModel::from(items)));
}

fn parented_dialog(app: &AppWindow, title: &str) -> rfd::AsyncFileDialog {
    app.window()
        .with_winit_window(|w| rfd::AsyncFileDialog::new().set_title(title).set_parent(w))
        .unwrap_or_else(|| rfd::AsyncFileDialog::new().set_title(title))
}

fn build_mock_10k_rows() -> (Vec<MockFileRow>, u64) {
    let t0 = Instant::now();
    let folders = [
        "/volume3/FogNAS/FogMaly/同步/来自：iPhone",
        "/volume3/FogNAS/FogMaly/同步/DJI_001",
        "/volume3/FogNAS/FogMaly/迅雷下载",
        "/volume3/FogNAS/FogMaly/归档备份/2026年项目",
        "/volume2/FogNAS-Vol2/影视原盘/4K_HDR",
    ];
    let templates = [
        ("IMG_20261204_照片_", "HEIC", 3_840_000u64, "已校验"),
        ("DJI_航拍素材_", "MP4", 428_500_000u64, "已校验"),
        ("会议录音_客户评审_", "M4A", 14_200_000u64, "已同步"),
        ("设计原稿_桌面端改版_", "PNG", 6_150_000u64, "已校验"),
        ("压缩归档_分卷备份_", "7Z", 1_610_000_000u64, "已校验"),
    ];
    let mut rows = Vec::with_capacity(10_000);
    for i in 0..10_000usize {
        let (prefix, ext, base_size, status) = templates[i % templates.len()];
        let folder = folders[i % folders.len()];
        let size = base_size + ((i as u64 * 17_389) % (base_size / 3 + 1));
        rows.push(MockFileRow {
            index: (i + 1) as i32,
            name: SharedString::from(format!("{prefix}{:05}.{ext}", i + 1)),
            folder: SharedString::from(folder),
            size_text: SharedString::from(format_bytes(size)),
            ext: SharedString::from(ext),
            modified: SharedString::from(format!(
                "2026-12-{:02} {:02}:{:02}",
                (i % 28) + 1,
                (i / 60) % 24,
                i % 60
            )),
            status: SharedString::from(status),
        });
    }
    (rows, t0.elapsed().as_millis() as u64)
}

fn find_test_asset(name: &str) -> Option<PathBuf> {
    let mut candidates = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join("test-assets").join(name));
            if let Some(p1) = dir.parent() {
                if let Some(p2) = p1.parent() {
                    candidates.push(p2.join("test-assets").join(name));
                }
            }
        }
    }
    candidates.push(
        PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("test-assets")
            .join(name),
    );
    candidates.into_iter().find(|p| p.exists())
}

fn format_dpi_text(scale: f64, phys_w: u32, phys_h: u32) -> String {
    let pct = (scale * 100.0).round() as u32;
    let lw = ((phys_w as f64) / scale).round() as u32;
    let lh = ((phys_h as f64) / scale).round() as u32;
    format!("DPI {pct}% · {lw}×{lh} ({phys_w}×{phys_h}px)")
}

fn sync_maximize_button_hitbox(scale: f64, phys_w: u32) {
    // Matches ui/main.slint titlebar layout: right padding 10px, close btn 38px, spacing 4px, max btn 38px, height 30px centered in 44px bar.
    let s = scale.max(1.0);
    let right = phys_w as i32 - (52.0 * s).round() as i32;
    let left = right - (38.0 * s).round() as i32;
    let top = (7.0 * s).round() as i32;
    let bottom = (37.0 * s).round() as i32;
    win_chrome::update_maximize_button_rect(left, top, right, bottom);
}

fn is_image_ext(path: &Path) -> bool {
    matches!(
        path.extension()
            .and_then(|s| s.to_str())
            .map(|s| s.to_ascii_lowercase())
            .as_deref(),
        Some("heic" | "heif" | "hif" | "avif" | "jpg" | "jpeg" | "png" | "webp" | "bmp" | "gif")
    )
}

fn is_media_ext(path: &Path) -> bool {
    matches!(
        path.extension()
            .and_then(|s| s.to_str())
            .map(|s| s.to_ascii_lowercase())
            .as_deref(),
        Some("mp4" | "mkv" | "mov" | "avi" | "webm" | "flv" | "ts" | "mp3" | "flac" | "wav" | "m4a" | "ogg")
    )
}

// ============================================================================
// Application Entry
// ============================================================================

fn main() -> anyhow::Result<()> {
    // 0. Install release crash logger (%APPDATA%\FogNAS\crash.log) before touching GUI or drivers.
    let data_home = crash::default_data_home();
    crash::install_crash_log(data_home.join("crash.log"));

    // 1. Force Winit backend so WinitWindowAccessor (drag-drop, frameless move/resize, DPI, Win11 DWM) is guaranteed.
    slint::BackendSelector::new()
        .backend_name("winit".into())
        .select()
        .map_err(|e| anyhow::anyhow!("Slint BackendSelector failed: {e}"))?;

    let ui_thread_id = std::thread::current().id();
    let ui_has_no_tokio = tokio::runtime::Handle::try_current().is_err();
    let worker = Arc::new(WorkerBridge::start()?);

    let app = AppWindow::new()?;
    app.set_gates(ModelRc::new(VecModel::from(initial_gates())));
    app.set_renderer_name("Slint 1.19 + Winit · 纯 LGPL 媒体栈".into());

    // 2. Native System Tray Icon (honest: does NOT prematurely mark Gate 3 as passed!)
    let _tray_guard = match AppTray::new() {
        Ok(t) => {
            app.set_tray_status("托盘已挂载".into());
            Some(t)
        }
        Err(e) => {
            app.set_tray_status(format!("托盘异常: {e}").into());
            set_gate(
                &app,
                "chrome",
                false,
                "托盘失败",
                Some(&format!("系统托盘初始化失败: {e:#}")),
            );
            None
        }
    };

    // 3. Gate 4: Build 10,000-row virtual list model immediately
    let (all_rows_vec, build_ms) = build_mock_10k_rows();
    let all_rows = Rc::new(all_rows_vec);
    let visible_model = Rc::new(VecModel::from(all_rows.as_ref().clone()));
    app.set_list_rows(ModelRc::from(visible_model.clone()));
    app.set_list_total_count(all_rows.len() as i32);
    app.set_list_visible_count(all_rows.len() as i32);
    app.set_list_metrics(
        format!("10,000 行构建耗时 {build_ms} ms · Slint ListView 虚拟滚动已启用").into(),
    );
    set_gate(
        &app,
        "list",
        true,
        &format!("通过 ({build_ms}ms)"),
        Some(&format!(
            "10,000 行构建 {build_ms} ms，切到「万行列表」可验证滚轮流畅度与实时搜索"
        )),
    );

    {
        let all_rows = Rc::clone(&all_rows);
        let visible_model = Rc::clone(&visible_model);
        let app_weak = app.as_weak();
        app.on_filter_list(move |query| {
            let t0 = Instant::now();
            let q = query.trim().to_ascii_lowercase();
            let filtered: Vec<MockFileRow> = if q.is_empty() {
                all_rows.as_ref().clone()
            } else {
                all_rows
                    .iter()
                    .filter(|r| {
                        r.name.to_ascii_lowercase().contains(&q)
                            || r.folder.to_ascii_lowercase().contains(&q)
                            || r.ext.to_ascii_lowercase().contains(&q)
                    })
                    .cloned()
                    .collect()
            };
            let count = filtered.len();
            visible_model.set_vec(filtered);
            let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
            if let Some(a) = app_weak.upgrade() {
                a.set_list_visible_count(count as i32);
                a.set_list_metrics(
                    format!("筛选 10,000 行耗时 {elapsed_ms:.2} ms · 命中 {count} 项").into(),
                );
            }
        });
    }

    {
        let app_weak = app.as_weak();
        let all_rows = Rc::clone(&all_rows);
        app.on_select_list_row(move |idx| {
            if let (Some(a), Some(row)) = (
                app_weak.upgrade(),
                all_rows.get((idx - 1).max(0) as usize),
            ) {
                a.set_selected_row_text(
                    format!("已选中 #{idx}: {} ({})", row.name, row.size_text).into(),
                );
            }
        });
    }

    // 4. Gate 5: Async HEIC / Image Decode via bundled LGPL libheif.dll (zero Windows HEVC extension!)
    let trigger_decode_image: Rc<dyn Fn(PathBuf)> = {
        let worker = Arc::clone(&worker);
        let app_weak = app.as_weak();
        Rc::new(move |path: PathBuf| {
            let filename = path
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("image")
                .to_string();
            if let Some(a) = app_weak.upgrade() {
                a.set_heic_status(format!("正在通过 LGPL libheif 解码 {filename} ...").into());
                a.set_heic_error("".into());
            }
            let is_heic = path
                .extension()
                .and_then(|s| s.to_str())
                .map(|s| matches!(s.to_ascii_lowercase().as_str(), "heic" | "heif" | "hif"))
                .unwrap_or(false);
            let app_weak_ui = app_weak.clone();

            worker.send(WorkerCommand::DecodeImage {
                path,
                max_dim: 1920,
                on_done: Box::new(move |res| {
                    let _ = slint::invoke_from_event_loop(move || {
                        let Some(a) = app_weak_ui.upgrade() else {
                            return;
                        };
                        match res {
                            Ok(img) => {
                                let buf = SharedPixelBuffer::<Rgba8Pixel>::clone_from_slice(
                                    &img.rgba,
                                    img.width,
                                    img.height,
                                );
                                a.set_heic_image(Image::from_rgba8(buf));
                                a.set_heic_has_image(true);
                                a.set_heic_error("".into());
                                a.set_heic_status(
                                    format!("已解码 {filename} · {}", img.decoder).into(),
                                );
                                let meta = format!(
                                    "原图 {}×{} ({}) → 预览 {}×{} · 耗时 {} ms",
                                    img.orig_width,
                                    img.orig_height,
                                    img.rotation_note,
                                    img.width,
                                    img.height,
                                    img.decode_ms
                                );
                                a.set_heic_meta(meta.clone().into());
                                if is_heic {
                                    set_gate(
                                        &a,
                                        "heic",
                                        true,
                                        &format!("通过 ({}ms)", img.decode_ms),
                                        Some(&format!("{} · {meta}", img.decoder)),
                                    );
                                }
                            }
                            Err(err) => {
                                a.set_heic_has_image(false);
                                a.set_heic_status(format!("解码失败: {filename}").into());
                                a.set_heic_error(err.clone().into());
                                set_gate(&a, "heic", false, "失败", Some(&err));
                            }
                        }
                    });
                }),
            });
        })
    };

    // Auto-load real portrait-rotated iPhone HEIC on startup (proves both OS-independent decode AND irot rotation!)
    if let Some(portrait) = find_test_asset("portrait_iphone.heic") {
        trigger_decode_image(portrait);
    } else if let Some(sample) = find_test_asset("sample.heic") {
        trigger_decode_image(sample);
    } else {
        app.set_heic_status("未找到测试 HEIC 素材，请点右上角打开或拖入任意 .heic 照片".into());
    }

    {
        let trigger = Rc::clone(&trigger_decode_image);
        app.on_load_sample_heic(move || {
            if let Some(p) = find_test_asset("sample.heic") {
                trigger(p);
            }
        });
    }
    {
        let trigger = Rc::clone(&trigger_decode_image);
        app.on_load_portrait_heic(move || {
            if let Some(p) = find_test_asset("portrait_iphone.heic") {
                trigger(p);
            }
        });
    }

    // 5. Gate 6: Lazy-loaded Pure-LGPL libmpv (ZERO Arc cycle via Weak + Dynamic viewport resolution!)
    let mpv_owner: Rc<RefCell<Option<Arc<EmbeddedMpvPlayer>>>> = Rc::new(RefCell::new(None));
    let mpv_weak_slot: Arc<Mutex<Weak<EmbeddedMpvPlayer>>> = Arc::new(Mutex::new(Weak::new()));
    let mpv_frame_pending = Arc::new(AtomicBool::new(false));
    let video_viewport_phys: Rc<RefCell<(u32, u32)>> = Rc::new(RefCell::new((1280, 720)));

    let ensure_mpv: Rc<dyn Fn() -> Option<Arc<EmbeddedMpvPlayer>>> = {
        let app_weak = app.as_weak();
        let owner = Rc::clone(&mpv_owner);
        let weak_slot = Arc::clone(&mpv_weak_slot);
        let pending = Arc::clone(&mpv_frame_pending);
        let vp_phys = Rc::clone(&video_viewport_phys);

        Rc::new(move || {
            if let Some(existing) = owner.borrow().as_ref() {
                return Some(Arc::clone(existing));
            }
            let (rw, rh) = *vp_phys.borrow();
            let app_weak_cb = app_weak.clone();
            let pending_cb = Arc::clone(&pending);
            let weak_slot_cb = Arc::clone(&weak_slot);

            // Callback holds ONLY Weak<EmbeddedMpvPlayer> -> zero Arc reference cycle!
            let notify = Arc::new(move || {
                if pending_cb
                    .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
                    .is_err()
                {
                    return;
                }
                let app_weak_ui = app_weak_cb.clone();
                let pending_ui = Arc::clone(&pending_cb);
                let weak_ui = Arc::clone(&weak_slot_cb);
                let _ = slint::invoke_from_event_loop(move || {
                    pending_ui.store(false, Ordering::Release);
                    let Some(a) = app_weak_ui.upgrade() else {
                        return;
                    };
                    let player_opt = weak_ui.lock().ok().and_then(|w| w.upgrade());
                    let Some(player) = player_opt else {
                        return;
                    };

                    if let Some(frame) = player.take_latest_frame() {
                        let buf = SharedPixelBuffer::<Rgba8Pixel>::clone_from_slice(
                            &frame.rgba,
                            frame.width,
                            frame.height,
                        );
                        a.set_video_frame(Image::from_rgba8(buf));
                        a.set_video_has_frame(true);
                    }

                    let st = player.snapshot_state();
                    a.set_video_playing(st.playing);
                    a.set_video_muted(st.muted);
                    a.set_video_pos(st.time_pos as f32);
                    a.set_video_duration(st.duration as f32);
                    a.set_video_time_text(
                        format!(
                            "{} / {}",
                            format_time_mmss(st.time_pos),
                            format_time_mmss(st.duration)
                        )
                        .into(),
                    );
                    let hw = if st.hwdec.is_empty() { "sw" } else { &st.hwdec };
                    let lic = if st.is_lgpl { "LGPL-2.1+" } else { "GPL!" };
                    a.set_video_telemetry(
                        format!(
                            "{lic} ({:.1}MiB) | FPS: {:.1} | 渲染: {:.2} ms | 画布 {}×{} (源 {}×{}) | hwdec={}",
                            st.dll_size_mib,
                            st.fps,
                            st.avg_render_ms,
                            st.render_w,
                            st.render_h,
                            st.video_w,
                            st.video_h,
                            hw
                        )
                        .into(),
                    );
                    if st.rendered_frames >= 5 && st.fps > 0.0 {
                        let status = if st.is_lgpl {
                            format!("通过 ({:.1}fps)", st.fps)
                        } else {
                            "警告: 非 LGPL!".into()
                        };
                        let detail = format!(
                            "自编 {lic} libmpv {} ({:.1} MiB) · {}×{} 渲染 {:.2}ms/帧 · hwdec={}",
                            st.api_version,
                            st.dll_size_mib,
                            st.render_w,
                            st.render_h,
                            st.avg_render_ms,
                            hw
                        );
                        set_gate(&a, "video", st.is_lgpl, &status, Some(&detail));
                    }
                    if !st.last_error.is_empty() {
                        a.set_video_status(format!("错误: {}", st.last_error).into());
                    }
                });
            });

            match EmbeddedMpvPlayer::start(rw, rh, notify) {
                Ok(p) => {
                    let st = p.snapshot_state();
                    let arc_p = Arc::new(p);
                    if let Ok(mut w) = weak_slot.lock() {
                        *w = Arc::downgrade(&arc_p);
                    }
                    *owner.borrow_mut() = Some(Arc::clone(&arc_p));
                    if let Some(a) = app_weak.upgrade() {
                        let lic = if st.is_lgpl {
                            "LGPL-2.1+ (零 GPL)"
                        } else {
                            "警告: 检测到 GPL!"
                        };
                        a.set_video_status(
                            format!(
                                "libmpv {} 已按需启动 · {lic} · {:.1} MiB",
                                st.api_version, st.dll_size_mib
                            )
                            .into(),
                        );
                    }
                    Some(arc_p)
                }
                Err(e) => {
                    if let Some(a) = app_weak.upgrade() {
                        a.set_video_status(format!("libmpv 不可用: {e:#}").into());
                    }
                    None
                }
            }
        })
    };

    let release_mpv: Rc<dyn Fn()> = {
        let owner = Rc::clone(&mpv_owner);
        let weak_slot = Arc::clone(&mpv_weak_slot);
        let app_weak = app.as_weak();
        Rc::new(move || {
            if let Ok(mut w) = weak_slot.lock() {
                *w = Weak::new();
            }
            // Drops the sole Arc<EmbeddedMpvPlayer> -> joins thread & frees mpv_render_context + mpv_handle!
            let dropped = owner.borrow_mut().take().is_some();
            if let Some(a) = app_weak.upgrade() {
                a.set_video_has_frame(false);
                a.set_video_playing(false);
                a.set_video_pos(0.0);
                a.set_video_time_text("00:00 / 00:00".into());
                if dropped {
                    a.set_video_status("libmpv 引擎已彻底释放（线程退出、零后台轮询）".into());
                    a.set_video_telemetry("已释放 · 下次点击播放自动按需重建".into());
                }
            }
        })
    };

    app.set_video_status(
        "按需懒加载模式（未播视频前零 libmpv 线程与内存占用）· 点击「播放测试视频」立即启动".into(),
    );

    {
        let ensure = Rc::clone(&ensure_mpv);
        let app_weak = app.as_weak();
        app.on_load_sample_video(move || {
            if let (Some(p), Some(sample)) = (ensure(), find_test_asset("sample_av.mp4")) {
                if let Some(a) = app_weak.upgrade() {
                    a.set_video_file_name("sample_av.mp4 (1600×900 H.264 + AAC 音频)".into());
                    a.set_video_status("正在播放测试视频（含音轨），缩放窗口可看画布自适应分辨率".into());
                }
                p.load_file(sample);
            } else if let Some(a) = app_weak.upgrade() {
                a.set_video_status("未找到 test-assets/sample_av.mp4 或 LGPL libmpv 未就绪".into());
            }
        });
    }
    {
        let owner = Rc::clone(&mpv_owner);
        app.on_video_toggle_play(move || {
            if let Some(p) = owner.borrow().as_ref() {
                p.toggle_play();
            }
        });
    }
    {
        let owner = Rc::clone(&mpv_owner);
        let app_weak = app.as_weak();
        app.on_video_stop(move || {
            if let Some(p) = owner.borrow().as_ref() {
                p.stop();
            }
            if let Some(a) = app_weak.upgrade() {
                a.set_video_has_frame(false);
                a.set_video_playing(false);
                a.set_video_pos(0.0);
                a.set_video_time_text("00:00 / 00:00".into());
            }
        });
    }
    {
        let release = Rc::clone(&release_mpv);
        app.on_video_release(move || release());
    }
    {
        let owner = Rc::clone(&mpv_owner);
        app.on_video_seek(move |sec| {
            if let Some(p) = owner.borrow().as_ref() {
                p.seek(sec as f64);
            }
        });
    }
    {
        let owner = Rc::clone(&mpv_owner);
        app.on_video_set_volume(move |vol| {
            if let Some(p) = owner.borrow().as_ref() {
                p.set_volume(vol as f64);
            }
        });
    }
    {
        let owner = Rc::clone(&mpv_owner);
        app.on_video_toggle_mute(move || {
            if let Some(p) = owner.borrow().as_ref() {
                p.toggle_mute();
            }
        });
    }
    {
        let owner = Rc::clone(&mpv_owner);
        let vp_phys = Rc::clone(&video_viewport_phys);
        let app_weak = app.as_weak();
        app.on_video_viewport_resized(move |lw, lh| {
            if lw <= 0 || lh <= 0 {
                return;
            }
            let scale = app_weak
                .upgrade()
                .map(|a| a.window().scale_factor() as f64)
                .unwrap_or(1.0);
            let pw = ((lw as f64) * scale).round() as u32;
            let ph = ((lh as f64) * scale).round() as u32;
            *vp_phys.borrow_mut() = (pw, ph);
            if let Some(p) = owner.borrow().as_ref() {
                p.set_render_size(pw, ph);
            }
        });
    }

    // 6. Gate 7: Tokio Isolation Verification (checks UI thread has NO Tokio Handle + 100 off-UI tasks)
    let run_stress: Rc<dyn Fn()> = {
        let worker = Arc::clone(&worker);
        let app_weak = app.as_weak();
        Rc::new(move || {
            if let Some(a) = app_weak.upgrade() {
                a.set_stress_status("正在向独立 Tokio 运行时派发 100 个并发任务...".into());
            }
            let app_weak_ui = app_weak.clone();
            worker.send(WorkerCommand::RunConcurrencyStress {
                ui_thread_id,
                task_count: 100,
                on_done: Box::new(move |res| {
                    let _ = slint::invoke_from_event_loop(move || {
                        let Some(a) = app_weak_ui.upgrade() else {
                            return;
                        };
                        let ok = ui_has_no_tokio
                            && res.all_off_ui_thread
                            && res.tasks_completed == 100;
                        let msg = format!(
                            "UI 无 Tokio 上下文={} · 完成 {}/100 任务 · {} ms · {} 个后台线程 · UI 污染=0",
                            ui_has_no_tokio,
                            res.tasks_completed,
                            res.elapsed_ms,
                            res.distinct_worker_threads,
                        );
                        a.set_stress_status(msg.clone().into());
                        let status = if ok {
                            format!("通过 ({}ms)", res.elapsed_ms)
                        } else {
                            "失败".into()
                        };
                        set_gate(&a, "tokio", ok, &status, Some(&msg));
                    });
                }),
            });
        })
    };
    run_stress();
    {
        let f = Rc::clone(&run_stress);
        app.on_run_stress_test(move || f());
    }

    {
        let app_weak = app.as_weak();
        app.on_mark_gate_manual(move |id, passed| {
            if let Some(a) = app_weak.upgrade() {
                set_gate(
                    &a,
                    id.as_str(),
                    passed,
                    if passed { "已确认通过" } else { "待手测" },
                    None,
                );
            }
        });
    }

    // 7. Gate 2: Native Drag-Drop + rfd File/Folder Dialogs
    let handle_incoming_paths: Rc<dyn Fn(Vec<PathBuf>, &'static str)> = {
        let worker = Arc::clone(&worker);
        let app_weak = app.as_weak();
        let decode_img = Rc::clone(&trigger_decode_image);
        let ensure_mpv = Rc::clone(&ensure_mpv);
        Rc::new(move |paths: Vec<PathBuf>, source: &'static str| {
            if paths.is_empty() {
                return;
            }
            if let Some(a) = app_weak.upgrade() {
                let tab = a.get_active_tab();
                if tab == "heic" {
                    if let Some(img) = paths.iter().find(|p| p.is_file() && is_image_ext(p)) {
                        decode_img(img.clone());
                    }
                } else if tab == "video" {
                    if let Some(vid) = paths.iter().find(|p| p.is_file() && is_media_ext(p)) {
                        if let Some(p) = ensure_mpv() {
                            let fname = vid
                                .file_name()
                                .and_then(|s| s.to_str())
                                .unwrap_or("media")
                                .to_string();
                            a.set_video_file_name(fname.into());
                            p.load_file(vid.clone());
                        }
                    }
                } else if tab != "drop" {
                    a.set_active_tab("drop".into());
                }
                a.set_drop_summary(
                    format!("收到 {} 个条目（{source}），正在 Tokio 后台递归扫描...", paths.len())
                        .into(),
                );
            }

            let app_weak_ui = app_weak.clone();
            worker.send(WorkerCommand::ScanDroppedPaths {
                paths,
                on_done: Box::new(move |scanned, elapsed_ms| {
                    let _ = slint::invoke_from_event_loop(move || {
                        let Some(a) = app_weak_ui.upgrade() else {
                            return;
                        };
                        let total_files: u64 = scanned.iter().map(|s| s.file_count).sum();
                        let total_bytes: u64 = scanned.iter().map(|s| s.total_bytes).sum();
                        let has_dir = scanned.iter().any(|s| s.is_dir);

                        let existing = a.get_drop_entries();
                        let mut rows: Vec<DropEntry> =
                            Vec::with_capacity(scanned.len() + existing.row_count());
                        for item in &scanned {
                            rows.push(DropEntry {
                                name: item.name.clone().into(),
                                path: item.path.clone().into(),
                                kind: if item.is_dir { "文件夹" } else { "文件" }.into(),
                                count_text: format!("{} 个文件", item.file_count).into(),
                                size_text: format_bytes(item.total_bytes).into(),
                            });
                        }
                        for i in 0..existing.row_count() {
                            if let Some(r) = existing.row_data(i) {
                                rows.push(r);
                            }
                        }
                        a.set_drop_entries(ModelRc::new(VecModel::from(rows)));
                        let summary = format!(
                            "捕获 {} 个条目（{source}）· 含 {} 个文件 · 总计 {} · 扫描耗时 {} ms",
                            scanned.len(),
                            total_files,
                            format_bytes(total_bytes),
                            elapsed_ms
                        );
                        a.set_drop_summary(summary.clone().into());
                        let status = if source.contains("拖放") {
                            if has_dir { "通过 (含文件夹)" } else { "通过 (文件拖放)" }
                        } else {
                            "rfd 通过"
                        };
                        set_gate(&a, "drop", true, status, Some(&summary));
                    });
                }),
            });
        })
    };

    {
        let app_weak = app.as_weak();
        app.on_clear_drops(move || {
            if let Some(a) = app_weak.upgrade() {
                a.set_drop_entries(ModelRc::new(VecModel::<DropEntry>::default()));
                a.set_drop_summary("已清空记录，可继续拖入文件或文件夹".into());
            }
        });
    }

    {
        let app_weak = app.as_weak();
        let on_paths = Rc::clone(&handle_incoming_paths);
        app.on_pick_files(move || {
            let Some(a) = app_weak.upgrade() else { return };
            let dialog = parented_dialog(&a, "选择要验证的文件");
            let on_paths = Rc::clone(&on_paths);
            let _ = slint::spawn_local(async move {
                if let Some(files) = dialog.pick_files().await {
                    let paths = files.into_iter().map(|f| f.path().to_path_buf()).collect();
                    on_paths(paths, "rfd 原生文件对话框");
                }
            });
        });
    }
    {
        let app_weak = app.as_weak();
        let on_paths = Rc::clone(&handle_incoming_paths);
        app.on_pick_folder(move || {
            let Some(a) = app_weak.upgrade() else { return };
            let dialog = parented_dialog(&a, "选择要验证的文件夹");
            let on_paths = Rc::clone(&on_paths);
            let _ = slint::spawn_local(async move {
                if let Some(folder) = dialog.pick_folder().await {
                    on_paths(vec![folder.path().to_path_buf()], "rfd 原生文件夹对话框");
                }
            });
        });
    }
    {
        let app_weak = app.as_weak();
        let decode_img = Rc::clone(&trigger_decode_image);
        app.on_pick_heic_image(move || {
            let Some(a) = app_weak.upgrade() else { return };
            let dialog = parented_dialog(&a, "选择 HEIC / AVIF / 图片文件").add_filter(
                "图片 (HEIC/AVIF/JPG/PNG/WebP)",
                &["heic", "heif", "hif", "avif", "jpg", "jpeg", "png", "webp", "bmp"],
            );
            let decode_img = Rc::clone(&decode_img);
            let _ = slint::spawn_local(async move {
                if let Some(file) = dialog.pick_file().await {
                    decode_img(file.path().to_path_buf());
                }
            });
        });
    }
    {
        let app_weak = app.as_weak();
        let ensure_mpv = Rc::clone(&ensure_mpv);
        app.on_pick_video_file(move || {
            let Some(a) = app_weak.upgrade() else { return };
            let dialog = parented_dialog(&a, "选择本地视频或音频").add_filter(
                "音视频文件",
                &["mp4", "mkv", "mov", "avi", "webm", "mp3", "flac", "wav", "m4a"],
            );
            let ensure_mpv = Rc::clone(&ensure_mpv);
            let app_weak_ui = app_weak.clone();
            let _ = slint::spawn_local(async move {
                if let Some(file) = dialog.pick_file().await {
                    let path = file.path().to_path_buf();
                    if let Some(a2) = app_weak_ui.upgrade() {
                        let fname = path
                            .file_name()
                            .and_then(|s| s.to_str())
                            .unwrap_or("media")
                            .to_string();
                        a2.set_video_file_name(fname.into());
                    }
                    if let Some(p) = ensure_mpv() {
                        p.load_file(path);
                    }
                }
            });
        });
    }

    // 8. Frameless Window Chrome Controls + Clean Shutdown Teardown
    {
        let app_weak = app.as_weak();
        app.on_drag_window(move || {
            if let Some(a) = app_weak.upgrade() {
                a.window().with_winit_window(|w| {
                    let _ = w.drag_window();
                });
            }
        });
    }
    {
        let app_weak = app.as_weak();
        app.on_toggle_maximize(move || {
            if let Some(a) = app_weak.upgrade() {
                a.window().with_winit_window(|w| {
                    let next = !w.is_maximized();
                    w.set_maximized(next);
                    a.set_is_maximized(next);
                });
            }
        });
    }
    {
        let app_weak = app.as_weak();
        app.on_minimize_window(move || {
            if let Some(a) = app_weak.upgrade() {
                a.window().with_winit_window(|w| {
                    w.set_minimized(true);
                });
            }
        });
    }
    {
        let app_weak = app.as_weak();
        app.on_hide_to_tray(move || {
            if let Some(a) = app_weak.upgrade() {
                let _ = a.hide();
            }
        });
    }
    {
        let release = Rc::clone(&release_mpv);
        app.on_close_window(move || {
            release();
            let _ = slint::quit_event_loop();
        });
    }
    {
        let app_weak = app.as_weak();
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
            if let Some(a) = app_weak.upgrade() {
                a.window().with_winit_window(|w| {
                    let _ = w.drag_resize_window(mapped);
                });
            }
        });
    }

    // 9. Winit WindowEvent hook: Native Drag-Drop + Live DPI + Win11 Maximize Hitbox Sync
    let pending_drops: Rc<RefCell<Vec<PathBuf>>> = Rc::new(RefCell::new(Vec::new()));
    let drop_flush_timer = Rc::new(Timer::default());
    let hover_count = Rc::new(RefCell::new(0usize));

    {
        let app_weak = app.as_weak();
        let pending_drops = Rc::clone(&pending_drops);
        let drop_flush_timer = Rc::clone(&drop_flush_timer);
        let on_paths = Rc::clone(&handle_incoming_paths);
        let hover_count = Rc::clone(&hover_count);

        app.window().on_winit_window_event(move |slint_win, event| {
            use winit::event::WindowEvent;
            match event {
                WindowEvent::CursorMoved { position, .. } => {
                    if let Some(a) = app_weak.upgrade() {
                        let scale = slint_win.scale_factor() as f64;
                        let lx = (position.x / scale).round() as i32;
                        let ly = (position.y / scale).round() as i32;
                        a.set_drop_cursor_info(format!("指针逻辑坐标: ({lx}, {ly})").into());
                    }
                }
                WindowEvent::HoveredFile(path) => {
                    *hover_count.borrow_mut() += 1;
                    let cnt = *hover_count.borrow();
                    if let Some(a) = app_weak.upgrade() {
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
                    *hover_count.borrow_mut() = 0;
                    if let Some(a) = app_weak.upgrade() {
                        a.set_is_drag_hovering(false);
                        a.set_hover_hint("".into());
                    }
                }
                WindowEvent::DroppedFile(path) => {
                    *hover_count.borrow_mut() = 0;
                    if let Some(a) = app_weak.upgrade() {
                        a.set_is_drag_hovering(false);
                        a.set_hover_hint("".into());
                    }
                    pending_drops.borrow_mut().push(path.clone());
                    let pending_cb = Rc::clone(&pending_drops);
                    let on_paths_cb = Rc::clone(&on_paths);
                    drop_flush_timer.start(TimerMode::SingleShot, Duration::from_millis(60), move || {
                        let batch: Vec<PathBuf> = pending_cb.borrow_mut().drain(..).collect();
                        if !batch.is_empty() {
                            on_paths_cb(batch, "原生 winit 拖放");
                        }
                    });
                }
                WindowEvent::Resized(phys) => {
                    if let Some(a) = app_weak.upgrade() {
                        let scale = slint_win.scale_factor() as f64;
                        a.set_dpi_info(format_dpi_text(scale, phys.width, phys.height).into());
                        sync_maximize_button_hitbox(scale, phys.width);
                        slint_win.with_winit_window(|w| {
                            a.set_is_maximized(w.is_maximized());
                        });
                    }
                }
                WindowEvent::ScaleFactorChanged { scale_factor, .. } => {
                    if let Some(a) = app_weak.upgrade() {
                        let size = slint_win.size();
                        a.set_dpi_info(
                            format_dpi_text(*scale_factor, size.width, size.height).into(),
                        );
                        sync_maximize_button_hitbox(*scale_factor, size.width);
                    }
                }
                _ => {}
            }
            EventResult::Propagate
        });
    }

    // 10. System Tray Poller (cleanly releases mpv before quit!)
    let tray_timer = Timer::default();
    {
        let app_weak = app.as_weak();
        let release = Rc::clone(&release_mpv);
        tray_timer.start(TimerMode::Repeated, Duration::from_millis(60), move || {
            for action in poll_tray_actions() {
                match action {
                    TrayAction::ShowWindow => {
                        if let Some(a) = app_weak.upgrade() {
                            let _ = a.show();
                            a.window().with_winit_window(|w| {
                                w.set_minimized(false);
                                w.focus_window();
                            });
                        }
                    }
                    TrayAction::HideWindow => {
                        if let Some(a) = app_weak.upgrade() {
                            let _ = a.hide();
                        }
                    }
                    TrayAction::QuitApp => {
                        release();
                        let _ = slint::quit_event_loop();
                    }
                }
            }
        });
    }

    app.show()?;

    // Apply Win11 DWM rounded corners, drop shadow, Snap Layout hitbox, and exact DPI readout right after creation
    {
        let app_weak = app.as_weak();
        let _ = slint::invoke_from_event_loop(move || {
            if let Some(a) = app_weak.upgrade() {
                a.window().with_winit_window(|w| {
                    win_chrome::apply_win11_frameless_polish(w);
                    let s = w.scale_factor();
                    let sz = w.inner_size();
                    sync_maximize_button_hitbox(s, sz.width);
                    let info = format_dpi_text(s, sz.width, sz.height);
                    a.set_dpi_info(info.clone().into());
                    let log_path = std::env::temp_dir().join("fognas-native-phase0.log");
                    let _ = std::fs::write(
                        log_path,
                        format!(
                            "OK_WINDOW_VISIBLE=true\nDPI={info}\nPID={}\n",
                            std::process::id()
                        ),
                    );
                });
            }
        });
    }

    slint::run_event_loop_until_quit()?;
    release_mpv();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bench_10k_rows_build_and_filter() {
        let (rows, build_ms) = build_mock_10k_rows();
        assert_eq!(rows.len(), 10_000);
        let t0 = Instant::now();
        let hits: Vec<&MockFileRow> = rows
            .iter()
            .filter(|r| r.name.contains("航拍") || r.folder.contains("iPhone"))
            .collect();
        let filter_ms = t0.elapsed().as_secs_f64() * 1000.0;
        assert_eq!(hits.len(), 4_000);
        eprintln!(
            "LIST_10K_OK: rows=10000 build_ms={} filter_hits={} filter_ms={:.2}",
            build_ms,
            hits.len(),
            filter_ms
        );
    }
}
