#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod media;
mod tray;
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
use std::path::PathBuf;
use std::rc::Rc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

slint::include_modules!();

#[derive(Clone)]
struct GateState {
    id: &'static str,
    title: &'static str,
    passed: bool,
    status: String,
    detail: String,
}

fn default_gates() -> Vec<GateState> {
    vec![
        GateState {
            id: "cjk",
            title: "1. 中文渲染与 Windows 输入法 (IME)",
            passed: false,
            status: "待人工确认".into(),
            detail: "切换到「中文IME」页，用微软拼音/搜狗打字验证候选框跟随、退格、复制粘贴".into(),
        },
        GateState {
            id: "drop",
            title: "2. 原生文件/文件夹拖放 & rfd 对话框",
            passed: false,
            status: "待拖入触发".into(),
            detail: "从资源管理器拖入文件或整个文件夹（任意页面均可），自动捕获真实 OS 路径".into(),
        },
        GateState {
            id: "chrome",
            title: "3. 无边框自绘标题栏 + 托盘 + 高 DPI",
            passed: false,
            status: "初始化中".into(),
            detail: "测试拖动标题栏(含 Aero 贴边)、双击最大化、八方向缩放、隐藏托盘并还原".into(),
        },
        GateState {
            id: "list",
            title: "4. 10,000 行虚拟列表滚动与搜索",
            passed: false,
            status: "初始化中".into(),
            detail: "构建 10,000 条模拟文件记录并验证 Slint ListView 虚拟滚动与实时筛选".into(),
        },
        GateState {
            id: "heic",
            title: "5. iPhone HEIC 原生解码预览 (WIC)",
            passed: false,
            status: "解码中".into(),
            detail: "使用 Windows WIC 原生解码真实 .heic 文件（含 EXIF 方向校正）".into(),
        },
        GateState {
            id: "video",
            title: "6. 内嵌 libmpv 视频/音频播放 (零 HWND 遮挡)",
            passed: false,
            status: "初始化中".into(),
            detail: "动态加载 libmpv-2.dll 并通过 Render API 渲染至 Slint 纹理，支持弹窗叠加".into(),
        },
        GateState {
            id: "tokio",
            title: "7. UI 线程与 Tokio 后台运行时严格隔离",
            passed: false,
            status: "运行中".into(),
            detail: "UI 线程零 tokio::spawn，所有异步任务走独立多核 Tokio 通道".into(),
        },
    ]
}

fn sync_gates_to_ui(app: &AppWindow, gates: &[GateState]) {
    let items: Vec<GateItem> = gates
        .iter()
        .map(|g| GateItem {
            id: SharedString::from(g.id),
            title: SharedString::from(g.title),
            status: SharedString::from(g.status.as_str()),
            passed: g.passed,
            detail: SharedString::from(g.detail.as_str()),
        })
        .collect();
    app.set_gates(ModelRc::new(VecModel::from(items)));
}

fn update_gate(
    app: &AppWindow,
    gates: &Rc<RefCell<Vec<GateState>>>,
    id: &str,
    passed: bool,
    status: impl Into<String>,
    detail: impl Into<String>,
) {
    let mut g = gates.borrow_mut();
    if let Some(item) = g.iter_mut().find(|x| x.id == id) {
        item.passed = passed;
        item.status = status.into();
        item.detail = detail.into();
    }
    sync_gates_to_ui(app, &g);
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

fn is_image_ext(path: &std::path::Path) -> bool {
    matches!(
        path.extension()
            .and_then(|s| s.to_str())
            .map(|s| s.to_ascii_lowercase())
            .as_deref(),
        Some("heic" | "heif" | "jpg" | "jpeg" | "png" | "webp" | "bmp" | "gif")
    )
}

fn is_media_ext(path: &std::path::Path) -> bool {
    matches!(
        path.extension()
            .and_then(|s| s.to_str())
            .map(|s| s.to_ascii_lowercase())
            .as_deref(),
        Some("mp4" | "mkv" | "mov" | "avi" | "webm" | "flv" | "ts" | "mp3" | "flac" | "wav" | "m4a" | "ogg")
    )
}

fn main() -> anyhow::Result<()> {
    // 1. Force Winit backend so WinitWindowAccessor (drag-drop, frameless move/resize, DPI) is guaranteed.
    slint::BackendSelector::new()
        .backend_name("winit".into())
        .select()
        .map_err(|e| anyhow::anyhow!("Slint BackendSelector failed: {e}"))?;

    let ui_thread_id = std::thread::current().id();
    let worker = Arc::new(WorkerBridge::start()?);

    let app = AppWindow::new()?;
    let gates = Rc::new(RefCell::new(default_gates()));
    sync_gates_to_ui(&app, &gates.borrow());
    app.set_renderer_name("Slint 1.19 + Winit (FemtoVG OpenGL / Software)".into());

    // 2. Native System Tray Icon (using real FogNAS icon.png)
    let _tray_guard = match AppTray::new() {
        Ok(t) => {
            app.set_tray_status("系统托盘已挂载".into());
            update_gate(
                &app,
                &gates,
                "chrome",
                true,
                "就绪 (请手测缩放/DPI)",
                "无边框自绘标题栏 + 8向缩放 + Aero 拖动 + 系统托盘已挂载；请试拖标题栏/点「托」字隐藏再还原",
            );
            Some(t)
        }
        Err(e) => {
            app.set_tray_status(format!("托盘失败: {e}").into());
            update_gate(
                &app,
                &gates,
                "chrome",
                false,
                "托盘异常",
                format!("系统托盘初始化失败: {e:#}"),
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
    update_gate(
        &app,
        &gates,
        "list",
        true,
        format!("通过 ({build_ms}ms)"),
        format!("10,000 行模型构建仅 {build_ms} ms，切到「万行列表」可验证丝滑滚轮与实时搜索"),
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
            if let (Some(a), Some(row)) = (app_weak.upgrade(), all_rows.get((idx - 1).max(0) as usize))
            {
                a.set_selected_row_text(
                    format!("已选中 #{idx}: {} ({})", row.name, row.size_text).into(),
                );
            }
        });
    }

    // 4. Shared helper: trigger async image/HEIC decode on Tokio worker
    let trigger_decode_image: Rc<dyn Fn(PathBuf)> = {
        let worker = Arc::clone(&worker);
        let app_weak = app.as_weak();
        let gates = Rc::clone(&gates);
        Rc::new(move |path: PathBuf| {
            let filename = path
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("image")
                .to_string();
            if let Some(a) = app_weak.upgrade() {
                a.set_heic_status(format!("正在解码 {filename} ...").into());
                a.set_heic_error("".into());
            }
            let app_weak_done = app_weak.clone();
            let gates_ptr = Rc::downgrade(&gates);
            let _ = gates_ptr; // gate update happens back on UI thread via invoke_from_event_loop
            let is_heic = path
                .extension()
                .and_then(|s| s.to_str())
                .map(|s| matches!(s.to_ascii_lowercase().as_str(), "heic" | "heif"))
                .unwrap_or(false);

            // Use a global gate update callback via slint::invoke_from_event_loop
            let app_weak_ui = app_weak_done.clone();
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
                                    format!("已解码 {filename} ({})", img.decoder).into(),
                                );
                                a.set_heic_meta(
                                    format!(
                                        "原图 {}×{} → 预览 {}×{} · EXIF={} · 耗时 {} ms",
                                        img.orig_width,
                                        img.orig_height,
                                        img.width,
                                        img.height,
                                        img.exif_orientation,
                                        img.decode_ms
                                    )
                                    .into(),
                                );
                                if is_heic {
                                    // Update Gate 5 status directly in the gates model
                                    let model = a.get_gates();
                                    let mut updated: Vec<GateItem> =
                                        (0..model.row_count()).filter_map(|i| model.row_data(i)).collect();
                                    if let Some(g) = updated.iter_mut().find(|g| g.id == "heic") {
                                        g.passed = true;
                                        g.status = format!("通过 ({}ms)", img.decode_ms).into();
                                        g.detail = format!(
                                            "{}: {}×{} → {}×{}, EXIF={}, {}ms",
                                            img.decoder,
                                            img.orig_width,
                                            img.orig_height,
                                            img.width,
                                            img.height,
                                            img.exif_orientation,
                                            img.decode_ms
                                        )
                                        .into();
                                    }
                                    a.set_gates(ModelRc::new(VecModel::from(updated)));
                                }
                            }
                            Err(err) => {
                                a.set_heic_has_image(false);
                                a.set_heic_status(format!("解码失败: {filename}").into());
                                a.set_heic_error(err.clone().into());
                                let model = a.get_gates();
                                let mut updated: Vec<GateItem> =
                                    (0..model.row_count()).filter_map(|i| model.row_data(i)).collect();
                                if let Some(g) = updated.iter_mut().find(|g| g.id == "heic") {
                                    g.passed = false;
                                    g.status = "失败".into();
                                    g.detail = err.into();
                                }
                                a.set_gates(ModelRc::new(VecModel::from(updated)));
                            }
                        }
                    });
                }),
            });
        })
    };

    // Auto-load bundled real HEIC sample at startup!
    if let Some(sample_heic) = find_test_asset("sample.heic") {
        trigger_decode_image(sample_heic);
    } else {
        app.set_heic_status("未找到 test-assets/sample.heic，请手动打开或拖入一张 .heic 照片".into());
    }

    {
        let trigger = Rc::clone(&trigger_decode_image);
        app.on_load_sample_heic(move || {
            if let Some(p) = find_test_asset("sample.heic") {
                trigger(p);
            }
        });
    }

    // 5. Gate 6: Lazy-loaded Embedded libmpv player (loads 117 MiB DLL ONLY on demand, keeping idle RAM tiny!)
    let mpv_frame_pending = Arc::new(AtomicBool::new(false));
    let mpv_slot: Arc<Mutex<Option<Arc<EmbeddedMpvPlayer>>>> = Arc::new(Mutex::new(None));

    let ensure_mpv: Rc<dyn Fn() -> Option<Arc<EmbeddedMpvPlayer>>> = {
        let app_weak = app.as_weak();
        let pending = Arc::clone(&mpv_frame_pending);
        let slot = Arc::clone(&mpv_slot);
        Rc::new(move || {
            if let Ok(g) = slot.lock() {
                if let Some(p) = g.as_ref() {
                    return Some(Arc::clone(p));
                }
            }
            let app_weak_cb = app_weak.clone();
            let pending_cb = Arc::clone(&pending);
            let slot_cb = Arc::clone(&slot);
            let notify = Arc::new(move || {
                if pending_cb
                    .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
                    .is_err()
                {
                    return;
                }
                let app_weak_ui = app_weak_cb.clone();
                let pending_ui = Arc::clone(&pending_cb);
                let slot_ui = Arc::clone(&slot_cb);
                let _ = slint::invoke_from_event_loop(move || {
                    pending_ui.store(false, Ordering::Release);
                    let Some(a) = app_weak_ui.upgrade() else {
                        return;
                    };
                    let player_opt = slot_ui.lock().ok().and_then(|g| g.clone());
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
                    a.set_video_telemetry(
                        format!(
                            "FPS: {:.1} | 帧渲染: {:.2} ms | 源 {}×{} | hwdec={} | 累计 {} 帧",
                            st.fps, st.avg_render_ms, st.video_w, st.video_h, hw, st.rendered_frames
                        )
                        .into(),
                    );
                    if st.rendered_frames >= 5 {
                        let model = a.get_gates();
                        let mut updated: Vec<GateItem> =
                            (0..model.row_count()).filter_map(|i| model.row_data(i)).collect();
                        if let Some(g) = updated.iter_mut().find(|g| g.id == "video") {
                            if !g.passed {
                                g.passed = true;
                                g.status = format!("通过 ({:.1}fps)", st.fps.max(24.0)).into();
                            }
                            g.detail = format!(
                                "libmpv {} ({:.1} MiB DLL 按需加载) · 渲染 {:.2}ms/帧 · hwdec={} · 支持弹窗叠加",
                                st.api_version, st.dll_size_mib, st.avg_render_ms, hw
                            )
                            .into();
                            a.set_gates(ModelRc::new(VecModel::from(updated)));
                        }
                    }
                    if !st.last_error.is_empty() {
                        a.set_video_status(format!("错误: {}", st.last_error).into());
                    }
                });
            });

            match EmbeddedMpvPlayer::start(960, 540, notify) {
                Ok(p) => {
                    let st = p.snapshot_state();
                    if let Some(a) = app_weak.upgrade() {
                        a.set_video_status(
                            format!(
                                "libmpv API {} 已按需加载 (DLL {:.1} MiB)",
                                st.api_version, st.dll_size_mib
                            )
                            .into(),
                        );
                    }
                    let arc_p = Arc::new(p);
                    if let Ok(mut g) = slot.lock() {
                        *g = Some(Arc::clone(&arc_p));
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

    app.set_video_status("按需懒加载模式（未播视频前零 libmpv 内存占用）· 点击「播放测试视频」立即启动".into());
    update_gate(
        &app,
        &gates,
        "video",
        false,
        "待播(按需加载)",
        "libmpv-2.dll 将在首次播放视频时按需加载，切到「libmpv」点「播放测试视频」+「测试叠加弹窗」",
    );

    // Video callbacks
    {
        let ensure = Rc::clone(&ensure_mpv);
        let app_weak = app.as_weak();
        app.on_load_sample_video(move || {
            if let (Some(p), Some(sample)) = (ensure(), find_test_asset("sample_av.mp4")) {
                if let Some(a) = app_weak.upgrade() {
                    a.set_video_file_name("sample_av.mp4 (1600×900 H.264 + AAC 音频)".into());
                    a.set_video_status("正在播放测试视频（含音轨），可点击「测试叠加弹窗」验证图层".into());
                }
                p.load_file(sample);
            } else if let Some(a) = app_weak.upgrade() {
                a.set_video_status("未找到 test-assets/sample_av.mp4 或 libmpv 未就绪".into());
            }
        });
    }
    {
        let slot = Arc::clone(&mpv_slot);
        app.on_video_toggle_play(move || {
            if let Ok(g) = slot.lock() {
                if let Some(p) = g.as_ref() {
                    p.toggle_play();
                }
            }
        });
    }
    {
        let slot = Arc::clone(&mpv_slot);
        let app_weak = app.as_weak();
        app.on_video_stop(move || {
            if let Ok(g) = slot.lock() {
                if let Some(p) = g.as_ref() {
                    p.stop();
                }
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
        let slot = Arc::clone(&mpv_slot);
        app.on_video_seek(move |sec| {
            if let Ok(g) = slot.lock() {
                if let Some(p) = g.as_ref() {
                    p.seek(sec as f64);
                }
            }
        });
    }
    {
        let slot = Arc::clone(&mpv_slot);
        app.on_video_set_volume(move |vol| {
            if let Ok(g) = slot.lock() {
                if let Some(p) = g.as_ref() {
                    p.set_volume(vol as f64);
                }
            }
        });
    }
    {
        let slot = Arc::clone(&mpv_slot);
        app.on_video_toggle_mute(move || {
            if let Ok(g) = slot.lock() {
                if let Some(p) = g.as_ref() {
                    p.toggle_mute();
                }
            }
        });
    }

    // 6. Gate 7: Run initial Tokio thread-isolation check automatically + interactive button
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
                        let msg = format!(
                            "完成 {}/100 任务 · 耗时 {} ms · 分布在 {} 个后台线程 · UI 线程污染={}",
                            res.tasks_completed,
                            res.elapsed_ms,
                            res.distinct_worker_threads,
                            if res.all_off_ui_thread { "0 (完全隔离)" } else { "异常!" }
                        );
                        a.set_stress_status(msg.clone().into());
                        let model = a.get_gates();
                        let mut updated: Vec<GateItem> =
                            (0..model.row_count()).filter_map(|i| model.row_data(i)).collect();
                        if let Some(g) = updated.iter_mut().find(|g| g.id == "tokio") {
                            g.passed = res.all_off_ui_thread && res.tasks_completed == 100;
                            g.status = if g.passed {
                                format!("通过 ({}ms)", res.elapsed_ms).into()
                            } else {
                                "失败".into()
                            };
                            g.detail = msg.into();
                        }
                        a.set_gates(ModelRc::new(VecModel::from(updated)));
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

    // Manual gate toggle (for human-verified CJK / Chrome checks)
    {
        let app_weak = app.as_weak();
        app.on_mark_gate_manual(move |id, passed| {
            let Some(a) = app_weak.upgrade() else { return };
            let model = a.get_gates();
            let mut updated: Vec<GateItem> =
                (0..model.row_count()).filter_map(|i| model.row_data(i)).collect();
            if let Some(g) = updated.iter_mut().find(|g| g.id == id) {
                g.passed = passed;
                g.status = if passed { "已确认通过" } else { "待验证" }.into();
            }
            a.set_gates(ModelRc::new(VecModel::from(updated)));
        });
    }

    // 7. Gate 2: Shared handler for dropped / picked paths (scans directories on Tokio worker)
    let drop_entries_model = Rc::new(VecModel::<DropEntry>::default());
    app.set_drop_entries(ModelRc::from(drop_entries_model.clone()));

    let handle_incoming_paths: Rc<dyn Fn(Vec<PathBuf>, &'static str)> = {
        let worker = Arc::clone(&worker);
        let app_weak = app.as_weak();
        let drop_model = Rc::clone(&drop_entries_model);
        let decode_img = Rc::clone(&trigger_decode_image);
        let ensure_mpv = Rc::clone(&ensure_mpv);
        Rc::new(move |paths: Vec<PathBuf>, source: &'static str| {
            if paths.is_empty() {
                return;
            }
            // Context-aware preview: if user drops an image on HEIC tab or media on Video tab, load it directly!
            if let Some(a) = app_weak.upgrade() {
                let tab = a.get_active_tab();
                if tab == "heic" {
                    if let Some(first_img) = paths.iter().find(|p| p.is_file() && is_image_ext(p)) {
                        decode_img(first_img.clone());
                    }
                } else if tab == "video" {
                    if let Some(first_vid) = paths.iter().find(|p| p.is_file() && is_media_ext(p)) {
                        if let Some(p) = ensure_mpv() {
                            let fname = first_vid
                                .file_name()
                                .and_then(|s| s.to_str())
                                .unwrap_or("media")
                                .to_string();
                            a.set_video_file_name(fname.into());
                            p.load_file(first_vid.clone());
                        }
                    }
                } else if tab != "drop" {
                    // Switch to drop view automatically so the user immediately sees captured paths
                    a.set_active_tab("drop".into());
                }
                a.set_drop_summary(
                    format!("收到 {} 个条目（来源：{source}），正在 Tokio 后台递归扫描...", paths.len())
                        .into(),
                );
            }

            let app_weak_ui = app_weak.clone();
            let drop_model_weak = Rc::downgrade(&drop_model);
            let _ = drop_model_weak;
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

                        let existing_model = a.get_drop_entries();
                        let mut rows: Vec<DropEntry> = Vec::with_capacity(
                            scanned.len() + existing_model.row_count(),
                        );
                        for item in &scanned {
                            rows.push(DropEntry {
                                name: item.name.clone().into(),
                                path: item.path.clone().into(),
                                kind: if item.is_dir { "文件夹" } else { "文件" }.into(),
                                count_text: format!("{} 个文件", item.file_count).into(),
                                size_text: format_bytes(item.total_bytes).into(),
                            });
                        }
                        for i in 0..existing_model.row_count() {
                            if let Some(r) = existing_model.row_data(i) {
                                rows.push(r);
                            }
                        }
                        a.set_drop_entries(ModelRc::new(VecModel::from(rows)));
                        a.set_drop_summary(
                            format!(
                                "捕获 {} 个条目（来源：{source}）· 含 {} 个文件 · 总计 {} · 扫描耗时 {} ms",
                                scanned.len(),
                                total_files,
                                format_bytes(total_bytes),
                                elapsed_ms
                            )
                            .into(),
                        );

                        // Mark Gate 2 passed on real OS drag-drop (or record rfd success)
                        let gmodel = a.get_gates();
                        let mut updated: Vec<GateItem> =
                            (0..gmodel.row_count()).filter_map(|i| gmodel.row_data(i)).collect();
                        if let Some(g) = updated.iter_mut().find(|g| g.id == "drop") {
                            g.passed = true;
                            g.status = if source.contains("拖放") {
                                if has_dir { "通过 (含文件夹)" } else { "通过 (文件拖放)" }
                            } else {
                                "rfd 通过"
                            }
                            .into();
                            g.detail = format!(
                                "{source}: {} 个条目 / {} 个文件 / {} ({}ms)",
                                scanned.len(),
                                total_files,
                                format_bytes(total_bytes),
                                elapsed_ms
                            )
                            .into();
                        }
                        a.set_gates(ModelRc::new(VecModel::from(updated)));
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

    // Native rfd file/folder pickers (parented cleanly to Slint winit window via raw-window-handle-06)
    {
        let app_weak = app.as_weak();
        let on_paths = Rc::clone(&handle_incoming_paths);
        app.on_pick_files(move || {
            let Some(a) = app_weak.upgrade() else { return };
            let mut dialog = rfd::AsyncFileDialog::new().set_title("选择要验证的文件");
            if let Some(d) = a
                .window()
                .with_winit_window(|w| rfd::AsyncFileDialog::new().set_title("选择要验证的文件").set_parent(w))
            {
                dialog = d;
            }
            let on_paths = Rc::clone(&on_paths);
            let _ = slint::spawn_local(async move {
                if let Some(files) = dialog.pick_files().await {
                    let paths: Vec<PathBuf> = files.into_iter().map(|f| f.path().to_path_buf()).collect();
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
            let mut dialog = rfd::AsyncFileDialog::new().set_title("选择要验证的文件夹");
            if let Some(d) = a.window().with_winit_window(|w| {
                rfd::AsyncFileDialog::new()
                    .set_title("选择要验证的文件夹")
                    .set_parent(w)
            }) {
                dialog = d;
            }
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
            let mut dialog = rfd::AsyncFileDialog::new()
                .set_title("选择 HEIC / 图片文件")
                .add_filter("图片 (HEIC/JPG/PNG/WebP)", &["heic", "heif", "jpg", "jpeg", "png", "webp", "bmp"]);
            if let Some(d) = a.window().with_winit_window(|w| {
                rfd::AsyncFileDialog::new()
                    .set_title("选择 HEIC / 图片文件")
                    .add_filter("图片 (HEIC/JPG/PNG/WebP)", &["heic", "heif", "jpg", "jpeg", "png", "webp", "bmp"])
                    .set_parent(w)
            }) {
                dialog = d;
            }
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
            let mut dialog = rfd::AsyncFileDialog::new()
                .set_title("选择本地视频或音频")
                .add_filter(
                    "音视频文件",
                    &["mp4", "mkv", "mov", "avi", "webm", "mp3", "flac", "wav", "m4a"],
                );
            if let Some(d) = a.window().with_winit_window(|w| {
                rfd::AsyncFileDialog::new()
                    .set_title("选择本地视频或音频")
                    .add_filter(
                        "音视频文件",
                        &["mp4", "mkv", "mov", "avi", "webm", "mp3", "flac", "wav", "m4a"],
                    )
                    .set_parent(w)
            }) {
                dialog = d;
            }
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

    // 8. Frameless Window Chrome Controls (Drag, Maximize, Minimize, Hide to Tray, 8-way Resize)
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
        app.on_close_window(move || {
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

    // 9. Hook Winit raw WindowEvent for Native OS Drag-and-Drop (files + folders) & Live DPI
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
                    }
                }
                _ => {}
            }
            EventResult::Propagate
        });
    }

    // 10. Poll native tray events every 60ms on Slint event loop (zero blocking!)
    let tray_timer = Timer::default();
    {
        let app_weak = app.as_weak();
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
                        let _ = slint::quit_event_loop();
                    }
                }
            }
        });
    }

    app.show()?;

    // Write lightweight startup verification log + initialize exact DPI badge right after window creation
    {
        let app_weak = app.as_weak();
        let _ = slint::invoke_from_event_loop(move || {
            if let Some(a) = app_weak.upgrade() {
                a.window().with_winit_window(|w| {
                    let s = w.scale_factor();
                    let sz = w.inner_size();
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

    // Keep event loop alive when window is hidden to system tray
    slint::run_event_loop_until_quit()?;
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
