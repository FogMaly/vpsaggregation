//! Pure UI-thread controller wiring Slint `AppWindow` callbacks and `BackendEvent`s
//! across all 6 original FogNAS views: Home, Drive, NAS, Transfers, Devices, and Settings.

use crate::backend::{BackendCommand, BackendEvent, BackendService};
use crate::format::{
    device_kind_label, file_ext_short, format_bytes, format_capacity_compact, format_clock_hm,
    format_eta, format_speed_mbps, format_storage_gb, format_timestamp_short, greeting_text,
    infer_visual_kind, is_image_ext, is_media_ext, split_nas_upload_target,
};
use crate::media::mpv::{format_time_mmss, EmbeddedMpvPlayer};
use crate::win_chrome;
use crate::{
    ActiveTransferItem, AppWindow, BreadcrumbItem, DaemonLogItem, DeviceItem, DriveRowItem,
    FogTheme, HistoryTransferItem, HomeFolderItem, HomeRecentFileItem, NasEntryItem,
};
use serde_json::{json, Value};
use slint::winit_030::winit::event::WindowEvent as WinitWindowEvent;
use slint::winit_030::winit::window::ResizeDirection;
use slint::winit_030::{EventResult, WinitWindowAccessor};
use slint::{
    ComponentHandle, Global, Image, ModelRc, Rgba8Pixel, SharedPixelBuffer, Timer, TimerMode,
    VecModel, Weak,
};
use std::cell::{Cell, RefCell};
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::sync::{Arc, Mutex, Weak as StdWeak};
use std::time::{Duration, Instant};

#[derive(Clone)]
struct CachedDevice {
    node_id: String,
    name: String,
    kind: String,
    online: bool,
    is_default: bool,
    is_current: bool,
    storage_free_gb: Option<f64>,
    storage_total_gb: Option<f64>,
    last_seen: String,
}

#[derive(Clone)]
struct CachedCloudFile {
    key: String,
    content_hash: String,
    file_name: String,
    display_name: String,
    size_bytes: u64,
    updated_at: String,
    stored_on: String,
    available: bool,
    folder_id: Option<String>,
    local_path: Option<String>,
}

#[derive(Clone)]
struct CachedFolder {
    id: String,
    name: String,
    parent_id: Option<String>,
}

#[derive(Clone)]
struct CachedActiveTransfer {
    plan_id: String,
    file_name: String,
    direction: String,
    target_label: String,
    status: String,
    total_bytes: u64,
    downloaded_bytes: u64,
    progress_pct: f64,
    speed_mbps: f64,
    eta_seconds: Option<f64>,
}

#[derive(Clone)]
struct CachedHistoryItem {
    plan_id: String,
    file_name: String,
    direction: String,
    status: String,
    size_bytes: u64,
    avg_mbps: f64,
    completed_at: String,
    target_label: String,
    content_hash: String,
    saved_path: String,
}

#[derive(Clone)]
struct CachedNasEntry {
    name: String,
    path: String,
    kind: String,
    size_bytes: Option<u64>,
    modified_at: Option<String>,
    cap_total: Option<u64>,
    cap_avail: Option<u64>,
}

pub struct AppController {
    app_weak: Weak<AppWindow>,
    backend: Arc<Mutex<BackendService>>,

    // Cached state
    minimize_to_tray: Cell<bool>,
    theme_initialized: Cell<bool>,
    default_target_node_id: RefCell<String>,
    default_target_name: RefCell<String>,
    output_dir: RefCell<String>,

    devices: RefCell<Vec<CachedDevice>>,
    cloud_files: RefCell<Vec<CachedCloudFile>>,
    folders: RefCell<Vec<CachedFolder>>,
    active_transfers: RefCell<Vec<CachedActiveTransfer>>,
    history_items: RefCell<Vec<CachedHistoryItem>>,

    // Drive filters
    drive_category: RefCell<String>,
    drive_search: RefCell<String>,
    drive_folder_id: RefCell<Option<String>>,

    // Transfer filters
    transfer_tab: RefCell<String>,
    transfer_search: RefCell<String>,

    // NAS state
    nas_path: RefCell<String>,
    nas_seq: Cell<u64>,
    nas_entries: RefCell<Vec<CachedNasEntry>>,

    // Drag-drop batching
    pending_drop_paths: RefCell<Vec<PathBuf>>,
    drop_flush_timer: Timer,
    toast_timer: Timer,

    // Lazy LGPL libmpv preview (zero Arc cycle, zero idle thread)
    mpv_owner: RefCell<Option<Arc<EmbeddedMpvPlayer>>>,
    mpv_weak: Arc<Mutex<StdWeak<EmbeddedMpvPlayer>>>,
}

impl AppController {
    pub fn bind(app: &AppWindow, backend: Arc<Mutex<BackendService>>) -> Rc<Self> {
        let ctrl = Rc::new(Self {
            app_weak: app.as_weak(),
            backend,
            minimize_to_tray: Cell::new(true),
            theme_initialized: Cell::new(false),
            default_target_node_id: RefCell::new("fs-cn-synology-sa6400".into()),
            default_target_name: RefCell::new("群晖 NAS".into()),
            output_dir: RefCell::new(String::new()),
            devices: RefCell::new(Vec::new()),
            cloud_files: RefCell::new(Vec::new()),
            folders: RefCell::new(Vec::new()),
            active_transfers: RefCell::new(Vec::new()),
            history_items: RefCell::new(Vec::new()),
            drive_category: RefCell::new("all".into()),
            drive_search: RefCell::new(String::new()),
            drive_folder_id: RefCell::new(None),
            transfer_tab: RefCell::new("uploading".into()),
            transfer_search: RefCell::new(String::new()),
            nas_path: RefCell::new(String::new()),
            nas_seq: Cell::new(0),
            nas_entries: RefCell::new(Vec::new()),
            pending_drop_paths: RefCell::new(Vec::new()),
            drop_flush_timer: Timer::default(),
            toast_timer: Timer::default(),
            mpv_owner: RefCell::new(None),
            mpv_weak: Arc::new(Mutex::new(StdWeak::new())),
        });

        app.set_home_greeting(greeting_text().into());

        ctrl.wire_chrome_callbacks(app);
        ctrl.wire_nav_and_theme_callbacks(app);
        ctrl.wire_drive_callbacks(app);
        ctrl.wire_nas_callbacks(app);
        ctrl.wire_transfer_callbacks(app);
        ctrl.wire_device_and_settings_callbacks(app);
        ctrl.wire_preview_callbacks(app);
        ctrl.wire_winit_events(app);

        ctrl.send_cmd(BackendCommand::RequestSnapshot);
        ctrl.load_nas_path("");
        ctrl
    }

    pub fn send_cmd(&self, cmd: BackendCommand) {
        if let Ok(svc) = self.backend.lock() {
            svc.send(cmd);
        }
    }

    pub fn shutdown_all(&self) {
        self.release_mpv();
        if let Ok(mut svc) = self.backend.lock() {
            svc.shutdown();
        }
    }

    pub fn show_toast(&self, level: &str, msg: impl Into<String>) {
        let Some(a) = self.app_weak.upgrade() else {
            return;
        };
        a.set_toast_level(level.into());
        a.set_toast_message(msg.into().into());
        a.set_toast_visible(true);
        let weak = self.app_weak.clone();
        self.toast_timer
            .start(TimerMode::SingleShot, Duration::from_secs(4), move || {
                if let Some(a2) = weak.upgrade() {
                    a2.set_toast_visible(false);
                }
            });
    }

    fn update_drag_target_label(&self) {
        let Some(a) = self.app_weak.upgrade() else {
            return;
        };
        let active_tab = a.get_active_tab().to_string();
        let nas_p = self.nas_path.borrow().clone();
        let def_name = self.default_target_name.borrow().clone();
        let label = if active_tab == "nas" && !nas_p.is_empty() {
            format!("NAS / {nas_p}")
        } else {
            def_name
        };
        a.set_drag_target_label(label.into());
    }

    pub fn handle_event(&self, ev: BackendEvent) {
        match ev {
            BackendEvent::StateSnapshot(val) => self.apply_state_snapshot(&val),
            BackendEvent::TransferCompleted => {
                let p = self.nas_path.borrow().clone();
                if let Some(a) = self.app_weak.upgrade() {
                    if a.get_active_tab() == "nas" {
                        self.load_nas_path(&p);
                    }
                }
            }
            BackendEvent::NasListed {
                seq,
                req_path,
                result,
            } => self.handle_nas_listed(seq, &req_path, result),
            BackendEvent::UploadSubmitted { dest_label, result } => match result {
                Ok(val) => {
                    let count = val["queuedFiles"].as_u64().unwrap_or(0);
                    self.show_toast("ok", format!("已加入传输队列：{count} 个文件 → {dest_label}"));
                    *self.transfer_tab.borrow_mut() = "uploading".into();
                    if let Some(a) = self.app_weak.upgrade() {
                        a.set_transfer_queue_tab("uploading".into());
                        a.set_active_tab("transfers".into());
                    }
                    self.render_transfers_lists();
                }
                Err(msg) => {
                    self.show_toast("err", format!("提交上传失败: {msg}"));
                }
            },
            BackendEvent::TransferCancelled { ok, .. } => {
                if ok {
                    self.show_toast("info", "已请求取消传输任务");
                } else {
                    self.show_toast("err", "该任务已结束或无法取消");
                }
            }
            BackendEvent::SettingsSaved(res) => match res {
                Ok(val) => self.apply_state_snapshot(&val),
                Err(msg) => self.show_toast("err", format!("保存设置失败: {msg}")),
            },
            BackendEvent::Toast { level, message } => self.show_toast(level, message),
            BackendEvent::ImageDecoded(res) => self.handle_image_decoded(res),
        }
    }

    fn apply_state_snapshot(&self, state: &Value) {
        let Some(a) = self.app_weak.upgrade() else {
            return;
        };

        let health = &state["health"];
        let cfg = &state["config"];

        let configured = health["configured"].as_bool().unwrap_or(false);
        let paused = health["paused"].as_bool().unwrap_or(false);
        let agg_speed = health["aggregateSpeedMbps"].as_f64().unwrap_or(0.0);
        let node_id = health["nodeId"].as_str().unwrap_or("").to_string();
        let control_url = health["controlUrl"].as_str().unwrap_or("").to_string();
        let version = health["version"].as_str().unwrap_or("0.3.0").to_string();
        let port = health["port"].as_i64().unwrap_or(0) as i32;
        let hb_err = health["lastHeartbeatError"]
            .as_str()
            .unwrap_or("")
            .to_string();
        let hb_at = health["lastHeartbeatAt"]
            .as_str()
            .unwrap_or("")
            .to_string();

        let out_dir = cfg["outputDir"]
            .as_str()
            .or_else(|| health["outputDir"].as_str())
            .unwrap_or("")
            .to_string();
        *self.output_dir.borrow_mut() = out_dir.clone();

        let min_tray = cfg["minimizeToTray"].as_bool().unwrap_or(true);
        self.minimize_to_tray.set(min_tray);

        let default_tid = cfg["defaultTargetNodeId"]
            .as_str()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("fs-cn-synology-sa6400")
            .to_string();
        let default_label_cfg = cfg["defaultTargetLabel"]
            .as_str()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("群晖 NAS")
            .to_string();

        // Apply saved theme once on initial load (matches DesktopApp.tsx)
        if !self.theme_initialized.get() {
            if let Some(th) = cfg["theme"].as_str() {
                self.theme_initialized.set(true);
                let idx = theme_name_to_index(th);
                FogTheme::get(&a).set_theme_index(idx);
            }
        }

        // Parse devices
        let mut devices: Vec<CachedDevice> = state["devices"]
            .as_array()
            .map(|arr| {
                arr.iter()
                    .map(|d| {
                        let nid = d["nodeId"].as_str().unwrap_or("").to_string();
                        let is_def = if !default_tid.is_empty() {
                            nid == default_tid
                        } else {
                            d["isDefaultTarget"].as_bool().unwrap_or(false)
                        };
                        CachedDevice {
                            node_id: nid,
                            name: d["name"].as_str().unwrap_or("未命名设备").to_string(),
                            kind: d["kind"].as_str().unwrap_or("linux").to_string(),
                            online: d["online"].as_bool().unwrap_or(false),
                            is_default: is_def,
                            is_current: d["isCurrentDevice"].as_bool().unwrap_or(false),
                            storage_free_gb: d["storageFreeGb"].as_f64(),
                            storage_total_gb: d["storageTotalGb"].as_f64(),
                            last_seen: d["lastSeenAt"].as_str().unwrap_or("").to_string(),
                        }
                    })
                    .collect()
            })
            .unwrap_or_default();

        if devices.is_empty() && configured {
            devices.push(CachedDevice {
                node_id: default_tid.clone(),
                name: default_label_cfg.clone(),
                kind: "nas".into(),
                online: false,
                is_default: true,
                is_current: false,
                storage_free_gb: None,
                storage_total_gb: None,
                last_seen: "等待同步".into(),
            });
        }

        let online_count = devices.iter().filter(|d| d.online).count() as i32;
        let def_dev = devices
            .iter()
            .find(|d| d.is_default)
            .or_else(|| devices.first())
            .cloned()
            .unwrap_or(CachedDevice {
                node_id: default_tid.clone(),
                name: default_label_cfg.clone(),
                kind: "nas".into(),
                online: false,
                is_default: true,
                is_current: false,
                storage_free_gb: None,
                storage_total_gb: None,
                last_seen: if configured { "等待同步" } else { "未绑定" }.into(),
            });

        *self.default_target_node_id.borrow_mut() = def_dev.node_id.clone();
        *self.default_target_name.borrow_mut() = def_dev.name.clone();

        // Parse active transfers
        let active_list: Vec<CachedActiveTransfer> = state["activeTransfers"]
            .as_array()
            .map(|arr| {
                arr.iter()
                    .map(|t| CachedActiveTransfer {
                        plan_id: t["planId"].as_str().unwrap_or("").to_string(),
                        file_name: t["fileName"].as_str().unwrap_or("未命名文件").to_string(),
                        direction: t["direction"].as_str().unwrap_or("download").to_string(),
                        target_label: t["targetLabel"]
                            .as_str()
                            .unwrap_or(&def_dev.name)
                            .to_string(),
                        status: t["status"].as_str().unwrap_or("active").to_string(),
                        total_bytes: t["totalBytes"].as_u64().unwrap_or(0),
                        downloaded_bytes: t["downloadedBytes"].as_u64().unwrap_or(0),
                        progress_pct: t["progressPct"].as_f64().unwrap_or(0.0),
                        speed_mbps: t["speedMbps"].as_f64().unwrap_or(0.0),
                        eta_seconds: t["etaSeconds"].as_f64(),
                    })
                    .collect()
            })
            .unwrap_or_default();

        // Parse history
        let history_list: Vec<CachedHistoryItem> = state["history"]
            .as_array()
            .map(|arr| {
                arr.iter()
                    .take(200)
                    .map(|h| CachedHistoryItem {
                        plan_id: h["planId"].as_str().unwrap_or("").to_string(),
                        file_name: h["fileName"].as_str().unwrap_or("").to_string(),
                        direction: h["direction"].as_str().unwrap_or("download").to_string(),
                        status: h["status"].as_str().unwrap_or("completed").to_string(),
                        size_bytes: h["sizeBytes"].as_u64().unwrap_or(0),
                        avg_mbps: h["avgMbps"].as_f64().unwrap_or(0.0),
                        completed_at: h["completedAt"].as_str().unwrap_or("").to_string(),
                        target_label: h["targetLabel"]
                            .as_str()
                            .filter(|s| !s.is_empty())
                            .unwrap_or(&def_dev.name)
                            .to_string(),
                        content_hash: h["contentHash"].as_str().unwrap_or("").to_string(),
                        saved_path: h["savedPath"].as_str().unwrap_or("").to_string(),
                    })
                    .collect()
            })
            .unwrap_or_default();

        // Map of contentHash -> existing local saved_path
        let mut local_by_hash: HashMap<String, String> = HashMap::new();
        for h in &history_list {
            if !h.content_hash.is_empty() && !h.saved_path.is_empty() && Path::new(&h.saved_path).is_file()
            {
                local_by_hash
                    .entry(h.content_hash.clone())
                    .or_insert_with(|| h.saved_path.clone());
            }
        }

        // Parse Drive catalog (folders, aliases, fileFolders, trashed/purged/vault exclusions)
        let cat = &state["driveCatalog"];
        let folders: Vec<CachedFolder> = cat["folders"]
            .as_array()
            .map(|arr| {
                arr.iter()
                    .filter_map(|f| {
                        let id = f["id"].as_str()?.to_string();
                        let name = f["name"].as_str()?.to_string();
                        let parent_id = f["parentId"].as_str().map(ToOwned::to_owned);
                        Some(CachedFolder {
                            id,
                            name,
                            parent_id,
                        })
                    })
                    .collect()
            })
            .unwrap_or_default();

        let file_folders = cat["fileFolders"].as_object();
        let file_aliases = cat["fileAliases"].as_object();
        let trashed = cat["trashedFiles"].as_object();
        let purged: HashSet<String> = cat["purgedKeys"]
            .as_array()
            .map(|a| {
                a.iter()
                    .filter_map(|v| v.as_str().map(ToOwned::to_owned))
                    .collect()
            })
            .unwrap_or_default();
        let vaulted: HashSet<String> = cat["vaultKeys"]
            .as_array()
            .map(|a| {
                a.iter()
                    .filter_map(|v| v.as_str().map(ToOwned::to_owned))
                    .collect()
            })
            .unwrap_or_default();

        // Parse cloud files (merged with completed history, excluding trashed/purged/vault)
        let mut seen_keys: HashSet<String> = HashSet::new();
        let mut cloud_files: Vec<CachedCloudFile> = Vec::new();

        if let Some(arr) = state["cloudFiles"].as_array() {
            for f in arr {
                let hash = f["contentHash"].as_str().unwrap_or("").to_string();
                let fname = f["fileName"].as_str().unwrap_or("").to_string();
                let key = if !hash.is_empty() {
                    hash.clone()
                } else {
                    fname.clone()
                };
                if key.is_empty() || !seen_keys.insert(key.clone()) {
                    continue;
                }
                if trashed.map(|m| m.contains_key(&key)).unwrap_or(false)
                    || purged.contains(&key)
                    || vaulted.contains(&key)
                {
                    continue;
                }
                let display_name = file_aliases
                    .and_then(|m| m.get(&key))
                    .and_then(Value::as_str)
                    .filter(|s| !s.trim().is_empty())
                    .map(ToOwned::to_owned)
                    .unwrap_or_else(|| fname.clone());
                let folder_id = file_folders
                    .and_then(|m| m.get(&key))
                    .and_then(Value::as_str)
                    .map(ToOwned::to_owned);
                let local_path = local_by_hash.get(&hash).cloned();
                cloud_files.push(CachedCloudFile {
                    key,
                    content_hash: hash,
                    file_name: fname,
                    display_name,
                    size_bytes: f["sizeBytes"].as_u64().unwrap_or(0),
                    updated_at: f["updatedAt"].as_str().unwrap_or("").to_string(),
                    stored_on: f["storedOnLabel"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .unwrap_or(&def_dev.name)
                        .to_string(),
                    available: f["available"].as_bool().unwrap_or(true),
                    folder_id,
                    local_path,
                });
            }
        }

        for h in &history_list {
            if h.status != "completed" {
                continue;
            }
            let key = if !h.content_hash.is_empty() {
                h.content_hash.clone()
            } else {
                h.plan_id.clone()
            };
            if key.is_empty() || !seen_keys.insert(key.clone()) {
                continue;
            }
            if trashed.map(|m| m.contains_key(&key)).unwrap_or(false)
                || purged.contains(&key)
                || vaulted.contains(&key)
            {
                continue;
            }
            let local_path = if !h.saved_path.is_empty() && Path::new(&h.saved_path).is_file() {
                Some(h.saved_path.clone())
            } else {
                None
            };
            cloud_files.push(CachedCloudFile {
                key,
                content_hash: h.content_hash.clone(),
                file_name: h.file_name.clone(),
                display_name: h.file_name.clone(),
                size_bytes: h.size_bytes,
                updated_at: h.completed_at.clone(),
                stored_on: def_dev.name.clone(),
                available: true,
                folder_id: None,
                local_path,
            });
        }

        // TopBar Status Pill (exact DesktopApp.tsx logic)
        let (st_tone, st_label) = if !configured {
            ("warn", "待登录绑定".to_string())
        } else if !active_list.is_empty() {
            ("working", format!("高速传输 · {agg_speed:.1} Mbps"))
        } else if paused {
            ("idle", "传输已暂停".to_string())
        } else {
            ("ok", format!("{online_count} 台设备已互联"))
        };
        a.set_status_tone(st_tone.into());
        a.set_status_label(st_label.into());

        // Storage metrics for Default Target NAS
        let total_gb = def_dev.storage_total_gb.unwrap_or(0.0);
        let free_gb = def_dev.storage_free_gb.unwrap_or(0.0);
        let used_gb = if total_gb > 0.0 {
            (total_gb - free_gb).max(0.0)
        } else {
            0.0
        };
        let used_pct = if total_gb > 0.0 {
            ((used_gb / total_gb) * 100.0).clamp(0.0, 100.0)
        } else {
            0.0
        };

        let total_cloud_bytes: u64 = cloud_files.iter().map(|f| f.size_bytes).sum();
        let cloud_gb = total_cloud_bytes as f64 / (1024.0 * 1024.0 * 1024.0);
        let cloud_share_pct = if total_gb > 0.0 && total_cloud_bytes > 0 {
            ((cloud_gb / total_gb) * 100.0).max(3.0).min(used_pct)
        } else {
            0.0
        };
        let nas_rest_pct = (used_pct - cloud_share_pct).max(0.0);

        a.set_default_target_name(def_dev.name.clone().into());
        a.set_default_target_online(def_dev.online);
        a.set_default_storage_used_pct(used_pct as f32);
        a.set_sidebar_foot_meta(
            if total_gb > 0.0 {
                format!(
                    "可用 {} / {} · 多通道加速",
                    format_storage_gb(Some(free_gb)),
                    format_storage_gb(Some(total_gb))
                )
            } else {
                format!("{} · 多通道自动加速", def_dev.last_seen)
            }
            .into(),
        );

        // Drive capacity pill text
        a.set_drive_cap_compact(
            if total_gb > 0.0 {
                format!(
                    "{} / {}",
                    format_capacity_compact(used_gb),
                    format_capacity_compact(total_gb)
                )
            } else {
                String::new()
            }
            .into(),
        );

        // Home View props
        let enabled_backups = state["backupRules"]
            .as_array()
            .map(|arr| {
                arr.iter()
                    .filter(|r| r["enabled"].as_bool().unwrap_or(false))
                    .count()
            })
            .unwrap_or(0);
        a.set_backup_status_text(
            if enabled_backups > 0 {
                format!("自动备份监听中 ({enabled_backups})")
            } else {
                "手动备份模式".into()
            }
            .into(),
        );
        a.set_online_devices(online_count);
        a.set_device_count(devices.len() as i32);
        a.set_storage_free_big(format_storage_gb(def_dev.storage_free_gb).into());
        a.set_storage_ratio_text(
            if total_gb > 0.0 {
                format!(
                    "已用 {} / 共 {}",
                    format_storage_gb(Some(used_gb)),
                    format_storage_gb(Some(total_gb))
                )
            } else {
                "等待同步容量".into()
            }
            .into(),
        );
        a.set_storage_used_pct_int(used_pct.round() as i32);
        a.set_cloud_share_pct(cloud_share_pct as f32);
        a.set_nas_rest_pct(nas_rest_pct as f32);
        a.set_cloud_file_count(cloud_files.len() as i32);
        a.set_cloud_file_bytes_text(format_bytes(total_cloud_bytes).into());
        a.set_folder_count(folders.len() as i32);

        // 7-day throughput
        let carried_bytes: u64 = history_list
            .iter()
            .filter(|h| h.status == "completed")
            .map(|h| h.size_bytes)
            .sum::<u64>()
            + active_list.iter().map(|t| t.downloaded_bytes).sum::<u64>();
        let traffic = &state["traffic"];
        if let Some(t_gb) = traffic["totalGb"].as_f64() {
            let avg_m = traffic["avgMbps"].as_f64().unwrap_or(0.0);
            a.set_throughput_7d_val(format!("{t_gb:.2} GiB").into());
            a.set_throughput_7d_sub(format!("均速 {avg_m:.1} Mbps").into());
        } else {
            a.set_throughput_7d_val(format_bytes(carried_bytes).into());
            a.set_throughput_7d_sub("实时统计".into());
        }

        a.set_live_speed_val(format_speed_mbps(agg_speed).into());
        a.set_live_speed_sub(
            if active_list.is_empty() {
                "当前空闲".into()
            } else {
                format!("{} 个任务中", active_list.len())
            }
            .into(),
        );

        // Active transfer strip on Home + overall progress on Transfers
        let active_count = active_list.len() as i32;
        let up_count = active_list.iter().filter(|t| t.direction == "upload").count() as i32;
        let dl_count = active_list.iter().filter(|t| t.direction != "upload").count() as i32;
        a.set_active_transfer_count(active_count);
        a.set_active_upload_count(up_count);
        a.set_active_download_count(dl_count);
        a.set_active_speed_text(format_speed_mbps(agg_speed).into());
        if let Some(lead) = active_list.first() {
            a.set_active_lead_text(
                format!("{} · 剩余 {}", lead.file_name, format_eta(lead.eta_seconds)).into(),
            );
            a.set_active_lead_pct(lead.progress_pct as f32);
        } else {
            a.set_active_lead_text("".into());
            a.set_active_lead_pct(0.0);
        }

        // TransfersView Hero & Storage Meter
        let completed_count = history_list
            .iter()
            .filter(|h| h.status == "completed")
            .count() as i32;
        let completed_bytes: u64 = history_list
            .iter()
            .filter(|h| h.status == "completed")
            .map(|h| h.size_bytes)
            .sum();
        a.set_is_paused(paused);
        a.set_is_configured(configured);
        a.set_completed_count(completed_count);
        a.set_completed_bytes_text(format_bytes(completed_bytes).into());

        if !active_list.is_empty() {
            let sum_total: u64 = active_list
                .iter()
                .map(|t| t.total_bytes.max(t.downloaded_bytes))
                .sum();
            let sum_done: u64 = active_list.iter().map(|t| t.downloaded_bytes).sum();
            let pct = if sum_total > 0 {
                ((sum_done as f64 / sum_total as f64) * 100.0).min(100.0)
            } else {
                active_list.iter().map(|t| t.progress_pct).sum::<f64>() / active_list.len() as f64
            };
            a.set_queue_progress_label(
                format!(
                    "当前队列总进度 · {} / {}（{} 个进行中）",
                    format_bytes(sum_done),
                    format_bytes(sum_total),
                    active_list.len()
                )
                .into(),
            );
            a.set_queue_progress_pct(pct as f32);
            a.set_queue_progress_pct_text(format!("{pct:.1}%").into());
        } else if paused {
            a.set_queue_progress_label("当前传输队列已暂停 · 恢复后自动续传".into());
            a.set_queue_progress_pct(0.0);
            a.set_queue_progress_pct_text("0%".into());
        } else {
            a.set_queue_progress_label("当前传输队列空闲 · 暂无进行中的上传或下载任务".into());
            a.set_queue_progress_pct(0.0);
            a.set_queue_progress_pct_text("0%".into());
        }

        // Multi-segment storage meter for TransfersView
        let mut vid_bytes = 0u64;
        let mut doc_bytes = 0u64;
        for f in &cloud_files {
            match infer_visual_kind(&f.file_name, false) {
                "video" | "audio" => vid_bytes += f.size_bytes,
                _ => doc_bytes += f.size_bytes,
            }
        }
        let (sv, sd, sn) = if total_gb > 0.0 {
            let cloud_pct = ((cloud_gb / total_gb) * 100.0).max(if total_cloud_bytes > 0 { 4.0 } else { 0.0 }).min(used_pct);
            let vp = if total_cloud_bytes > 0 && vid_bytes > 0 {
                ((vid_bytes as f64 / total_cloud_bytes as f64) * cloud_pct).max(1.5)
            } else {
                0.0
            };
            let dp = if total_cloud_bytes > 0 && doc_bytes > 0 {
                ((doc_bytes as f64 / total_cloud_bytes as f64) * cloud_pct).max(1.5)
            } else {
                0.0
            };
            let np = (used_pct - vp - dp).max(0.0);
            (vp, dp, np)
        } else if total_cloud_bytes > 0 {
            let vp = (vid_bytes as f64 / total_cloud_bytes as f64) * 100.0;
            let dp = (doc_bytes as f64 / total_cloud_bytes as f64) * 100.0;
            (vp, dp, 0.0)
        } else {
            (0.0, 0.0, 0.0)
        };
        a.set_seg_video_pct(sv as f32);
        a.set_seg_doc_pct(sd as f32);
        a.set_seg_nas_pct(sn as f32);
        a.set_storage_headline_detail(
            if total_gb > 0.0 {
                format!(
                    "已使用 {} / 共 {}",
                    format_storage_gb(Some(used_gb)),
                    format_storage_gb(Some(total_gb))
                )
            } else {
                format!("· FogNAS 云盘已存 {}", format_bytes(total_cloud_bytes))
            }
            .into(),
        );
        a.set_storage_free_label(
            if total_gb > 0.0 {
                format!(
                    "剩余可用 {} ({}%)",
                    format_storage_gb(Some(free_gb)),
                    100 - (used_pct.round() as i32)
                )
            } else {
                "多通道自动加速".into()
            }
            .into(),
        );
        let short_out = out_dir
            .split(|c| c == '\\' || c == '/')
            .filter(|s| !s.is_empty())
            .rev()
            .take(2)
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
            .collect::<Vec<_>>()
            .join("\\");
        a.set_output_dir_short(short_out.into());

        // Home recent files (top 6)
        let recent_rows: Vec<HomeRecentFileItem> = cloud_files
            .iter()
            .take(6)
            .map(|f| HomeRecentFileItem {
                content_hash: f.content_hash.clone().into(),
                file_name: f.display_name.clone().into(),
                kind: infer_visual_kind(&f.file_name, false).into(),
                ext: file_ext_short(&f.file_name).into(),
                meta_text: format!("{} · {}", format_bytes(f.size_bytes), f.stored_on).into(),
                available: f.available,
            })
            .collect();
        a.set_home_recent_files(ModelRc::new(VecModel::from(recent_rows)));

        // Home top folders (up to 4)
        let mut fld_counts: HashMap<String, (usize, u64)> = HashMap::new();
        for f in &cloud_files {
            if let Some(fid) = &f.folder_id {
                let entry = fld_counts.entry(fid.clone()).or_insert((0, 0));
                entry.0 += 1;
                entry.1 += f.size_bytes;
            }
        }
        let top_fld_rows: Vec<HomeFolderItem> = folders
            .iter()
            .filter(|fld| fld.parent_id.is_none())
            .take(4)
            .map(|fld| {
                let (cnt, b) = fld_counts.get(&fld.id).copied().unwrap_or((0, 0));
                HomeFolderItem {
                    id: fld.id.clone().into(),
                    name: fld.name.clone().into(),
                    meta_text: format!("{cnt} 个文件 · {}", format_bytes(b)).into(),
                }
            })
            .collect();
        a.set_home_top_folders(ModelRc::new(VecModel::from(top_fld_rows)));

        // Devices model (shared by HomeView + DevicesView)
        let dev_rows: Vec<DeviceItem> = devices
            .iter()
            .map(|d| {
                let t = d.storage_total_gb.unwrap_or(0.0);
                let fr = d.storage_free_gb.unwrap_or(0.0);
                let pct = if t > 0.0 {
                    (((t - fr).max(0.0) / t) * 100.0).clamp(0.0, 100.0)
                } else {
                    0.0
                };
                let kl = device_kind_label(&d.kind);
                let sub = if t > 0.0 {
                    format!(
                        "{kl} · 余 {} ({}%)",
                        format_storage_gb(Some(fr)),
                        100 - (pct.round() as i32)
                    )
                } else {
                    format!("{kl} · {}", d.last_seen)
                };
                DeviceItem {
                    node_id: d.node_id.clone().into(),
                    name: d.name.clone().into(),
                    kind: d.kind.clone().into(),
                    kind_label: kl.into(),
                    online: d.online,
                    is_default: d.is_default,
                    is_current: d.is_current,
                    storage_used_pct: pct as f32,
                    storage_free_text: format_storage_gb(d.storage_free_gb).into(),
                    storage_total_text: if t > 0.0 {
                        format_storage_gb(Some(t)).into()
                    } else {
                        "".into()
                    },
                    sub_text: sub.into(),
                    last_seen: d.last_seen.clone().into(),
                }
            })
            .collect();
        a.set_devices(ModelRc::new(VecModel::from(dev_rows)));

        // Settings & Diagnostics props
        a.set_output_dir(
            if out_dir.is_empty() {
                "--".into()
            } else {
                out_dir.into()
            },
        );
        a.set_preserve_filename(cfg["preserveFilename"].as_bool().unwrap_or(true));
        a.set_dynamic_scheduling(cfg["dynamicScheduling"].as_bool().unwrap_or(true));
        a.set_enable_micro_bundles(cfg["enableMicroBundles"].as_bool().unwrap_or(true));
        a.set_minimize_to_tray(min_tray);
        a.set_control_url(
            if control_url.is_empty() {
                "--".into()
            } else {
                control_url.into()
            },
        );
        a.set_node_id(
            if node_id.is_empty() {
                "未绑定".into()
            } else {
                node_id.into()
            },
        );
        if port > 0 {
            a.set_daemon_port(port);
        }
        a.set_daemon_version(version.into());
        if !hb_err.is_empty() {
            a.set_heartbeat_ok(false);
            a.set_heartbeat_text(format!("异常：{hb_err}").into());
        } else {
            a.set_heartbeat_ok(true);
            let t = format_clock_hm(&hb_at);
            a.set_heartbeat_text(
                if t.is_empty() {
                    "正常".into()
                } else {
                    format!("正常 ({t})").into()
                },
            );
        }

        // Daemon logs (latest 30)
        let log_rows: Vec<DaemonLogItem> = state["logs"]
            .as_array()
            .map(|arr| {
                arr.iter()
                    .take(30)
                    .map(|l| DaemonLogItem {
                        at: format_clock_hm(l["at"].as_str().unwrap_or("")).into(),
                        level: l["level"].as_str().unwrap_or("info").into(),
                        scope: l["scope"].as_str().unwrap_or("daemon").into(),
                        message: l["message"].as_str().unwrap_or("").into(),
                    })
                    .collect()
            })
            .unwrap_or_default();
        a.set_daemon_logs(ModelRc::new(VecModel::from(log_rows)));

        // Store cached collections and re-render Drive & Transfers filtered views
        *self.devices.borrow_mut() = devices;
        *self.cloud_files.borrow_mut() = cloud_files;
        *self.folders.borrow_mut() = folders;
        *self.active_transfers.borrow_mut() = active_list;
        *self.history_items.borrow_mut() = history_list;

        self.render_drive_list();
        self.render_transfers_lists();
        self.update_drag_target_label();
    }

    fn render_drive_list(&self) {
        let Some(a) = self.app_weak.upgrade() else {
            return;
        };
        let cat = self.drive_category.borrow().clone();
        let q = self.drive_search.borrow().trim().to_ascii_lowercase();
        let cur_folder = self.drive_folder_id.borrow().clone();
        let files = self.cloud_files.borrow();
        let folders = self.folders.borrow();

        let local_cnt = files.iter().filter(|f| f.local_path.is_some()).count() as i32;
        a.set_drive_local_count(local_cnt);
        a.set_drive_in_subfolder(cur_folder.is_some());
        if let Some(fid) = &cur_folder {
            let fname = folders
                .iter()
                .find(|x| &x.id == fid)
                .map(|x| format!("全部文件 / {}", x.name))
                .unwrap_or_default();
            a.set_drive_folder_breadcrumb(fname.into());
        } else {
            a.set_drive_folder_breadcrumb("".into());
        }

        let mut rows: Vec<DriveRowItem> = Vec::new();

        // Folders first when browsing "all"
        if cat == "all" {
            for fld in folders.iter() {
                if !q.is_empty() {
                    if !fld.name.to_ascii_lowercase().contains(&q) {
                        continue;
                    }
                } else if fld.parent_id != cur_folder {
                    continue;
                }
                rows.push(DriveRowItem {
                    key: fld.id.clone().into(),
                    content_hash: "".into(),
                    file_name: fld.name.clone().into(),
                    kind: "folder".into(),
                    size_text: "文件夹".into(),
                    stored_on: "云端目录".into(),
                    time_text: "".into(),
                    is_folder: true,
                    is_local: false,
                    local_path: "".into(),
                    available: true,
                });
            }
        }

        for f in files.iter() {
            let kind = infer_visual_kind(&f.file_name, false);
            let cat_match = match cat.as_str() {
                "all" | "recent" => true,
                "image" => kind == "image",
                "video" => kind == "video",
                "document" => kind == "document",
                "archive" => kind == "archive",
                "local" => f.local_path.is_some(),
                _ => true,
            };
            if !cat_match {
                continue;
            }
            if !q.is_empty() {
                let hay = format!(
                    "{} {} {}",
                    f.display_name.to_ascii_lowercase(),
                    f.file_name.to_ascii_lowercase(),
                    f.stored_on.to_ascii_lowercase()
                );
                if !hay.contains(&q) {
                    continue;
                }
            } else if cat == "all" && cur_folder.is_some() && f.folder_id != cur_folder {
                continue;
            }

            rows.push(DriveRowItem {
                key: f.key.clone().into(),
                content_hash: f.content_hash.clone().into(),
                file_name: f.display_name.clone().into(),
                kind: kind.into(),
                size_text: format_bytes(f.size_bytes).into(),
                stored_on: f.stored_on.clone().into(),
                time_text: format_timestamp_short(&f.updated_at).into(),
                is_folder: false,
                is_local: f.local_path.is_some(),
                local_path: f.local_path.clone().unwrap_or_default().into(),
                available: f.available,
            });
        }

        a.set_drive_items(ModelRc::new(VecModel::from(rows)));
    }

    fn render_transfers_lists(&self) {
        let Some(a) = self.app_weak.upgrade() else {
            return;
        };
        let qtab = self.transfer_tab.borrow().clone();
        let q = self.transfer_search.borrow().trim().to_ascii_lowercase();
        let actives = self.active_transfers.borrow();
        let hist = self.history_items.borrow();

        let act_rows: Vec<ActiveTransferItem> = actives
            .iter()
            .filter(|t| {
                let dir_ok = match qtab.as_str() {
                    "uploading" => t.direction == "upload",
                    "downloading" => t.direction != "upload",
                    _ => false,
                };
                if !dir_ok {
                    return false;
                }
                q.is_empty()
                    || t.file_name.to_ascii_lowercase().contains(&q)
                    || t.target_label.to_ascii_lowercase().contains(&q)
            })
            .map(|t| {
                let status_str = match t.status.as_str() {
                    "queued" => "等待排队…".into(),
                    "hashing" => "SHA-256 校验中…".into(),
                    "verifying" => "完整性校验落盘中…".into(),
                    "waiting_space" => "等待 NAS 释放空间…".into(),
                    _ => format!(
                        "{} · 剩余 {}",
                        format_speed_mbps(t.speed_mbps),
                        format_eta(t.eta_seconds)
                    ),
                };
                let dir_desc = if t.direction == "upload" {
                    format!("存入 {}", t.target_label)
                } else {
                    "下载至本机".into()
                };
                ActiveTransferItem {
                    plan_id: t.plan_id.clone().into(),
                    file_name: t.file_name.clone().into(),
                    kind: infer_visual_kind(&t.file_name, false).into(),
                    direction: t.direction.clone().into(),
                    target_label: t.target_label.clone().into(),
                    progress_pct: t.progress_pct as f32,
                    progress_text: format!("{:.1}%", t.progress_pct).into(),
                    meta_text: format!(
                        "{} / {} · {} · {}",
                        format_bytes(t.downloaded_bytes),
                        format_bytes(t.total_bytes),
                        dir_desc,
                        status_str
                    )
                    .into(),
                    speed_text: format_speed_mbps(t.speed_mbps).into(),
                }
            })
            .collect();
        a.set_active_transfers(ModelRc::new(VecModel::from(act_rows)));

        let hist_rows: Vec<HistoryTransferItem> = hist
            .iter()
            .filter(|h| {
                q.is_empty()
                    || h.file_name.to_ascii_lowercase().contains(&q)
                    || h.target_label.to_ascii_lowercase().contains(&q)
            })
            .map(|h| {
                let st_text = match h.status.as_str() {
                    "completed" => "已完成",
                    "cancelled" => "已取消",
                    _ => "失败",
                };
                HistoryTransferItem {
                    plan_id: h.plan_id.clone().into(),
                    file_name: h.file_name.clone().into(),
                    kind: infer_visual_kind(&h.file_name, false).into(),
                    direction: h.direction.clone().into(),
                    status: h.status.clone().into(),
                    status_text: st_text.into(),
                    size_text: format_bytes(h.size_bytes).into(),
                    speed_text: format_speed_mbps(h.avg_mbps).into(),
                    time_text: format_timestamp_short(&h.completed_at).into(),
                    target_label: h.target_label.clone().into(),
                }
            })
            .collect();
        a.set_transfer_history(ModelRc::new(VecModel::from(hist_rows)));
    }

    // ==================== NAS BROWSER ====================

    pub fn load_nas_path(&self, raw_path: &str) {
        let Some(a) = self.app_weak.upgrade() else {
            return;
        };
        let clean = raw_path.trim().trim_matches('/').to_string();
        let next_seq = self.nas_seq.get().wrapping_add(1);
        self.nas_seq.set(next_seq);
        a.set_nas_loading(true);
        a.set_nas_error_text("".into());
        a.set_nas_count_text("读取中…".into());
        self.send_cmd(BackendCommand::BrowseNas {
            seq: next_seq,
            path: clean,
        });
    }

    fn handle_nas_listed(&self, seq: u64, _req_path: &str, result: Result<Value, String>) {
        if seq != self.nas_seq.get() {
            return;
        }
        let Some(a) = self.app_weak.upgrade() else {
            return;
        };
        a.set_nas_loading(false);
        match result {
            Ok(val) => {
                let cur_path = val["path"]
                    .as_str()
                    .unwrap_or("")
                    .trim_matches('/')
                    .to_string();
                let parent_path = val["parent"].as_str().unwrap_or("").to_string();
                let entries: Vec<CachedNasEntry> = val["entries"]
                    .as_array()
                    .map(|arr| {
                        arr.iter()
                            .map(|e| CachedNasEntry {
                                name: e["name"].as_str().unwrap_or("").to_string(),
                                path: e["path"].as_str().unwrap_or("").to_string(),
                                kind: e["kind"].as_str().unwrap_or("file").to_string(),
                                size_bytes: e["size_bytes"].as_u64(),
                                modified_at: e["modified_at"].as_str().map(ToOwned::to_owned),
                                cap_total: e["capacity_total_bytes"].as_u64(),
                                cap_avail: e["capacity_available_bytes"].as_u64(),
                            })
                            .collect()
                    })
                    .unwrap_or_default();

                *self.nas_path.borrow_mut() = cur_path.clone();
                *self.nas_entries.borrow_mut() = entries;

                a.set_nas_current_path(cur_path.clone().into());
                a.set_nas_parent_path(parent_path.into());
                a.set_nas_can_go_up(!cur_path.is_empty());
                a.set_nas_error_text("".into());

                let segments: Vec<&str> = if cur_path.is_empty() {
                    Vec::new()
                } else {
                    cur_path.split('/').filter(|s| !s.is_empty()).collect()
                };
                let mut crumbs = vec![BreadcrumbItem {
                    label: "NAS".into(),
                    target: "".into(),
                    is_current: segments.is_empty(),
                }];
                for (i, seg) in segments.iter().enumerate() {
                    crumbs.push(BreadcrumbItem {
                        label: (*seg).into(),
                        target: segments[..=i].join("/").into(),
                        is_current: i + 1 == segments.len(),
                    });
                }
                a.set_nas_breadcrumbs(ModelRc::new(VecModel::from(crumbs)));
                self.render_nas_list();
                self.update_drag_target_label();
            }
            Err(err) => {
                a.set_nas_error_text(err.into());
                a.set_nas_count_text("加载失败".into());
            }
        }
    }

    fn render_nas_list(&self) {
        let Some(a) = self.app_weak.upgrade() else {
            return;
        };
        let entries = self.nas_entries.borrow();
        let mut dirs = 0usize;
        let mut files = 0usize;
        let mut rows = Vec::with_capacity(entries.len());

        for e in entries.iter() {
            if e.kind == "file" {
                files += 1;
            } else {
                dirs += 1;
            }
            let has_cap = e.kind == "volume"
                && e.cap_total.unwrap_or(0) > 0
                && e.cap_avail.is_some();
            let (used_pct, size_text, cap_label) = if has_cap {
                let total = e.cap_total.unwrap_or(1);
                let avail = e.cap_avail.unwrap_or(0).min(total);
                let pct = (((total - avail) as f64 / total as f64) * 100.0).clamp(0.0, 100.0);
                (
                    pct as f32,
                    format!("可用 {}", format_bytes(avail)),
                    format!("共 {}", format_bytes(total)),
                )
            } else if e.kind == "file" {
                (0.0, e.size_bytes.map(format_bytes).unwrap_or_default(), String::new())
            } else {
                (0.0, String::new(), String::new())
            };

            rows.push(NasEntryItem {
                name: e.name.clone().into(),
                path: e.path.clone().into(),
                kind: e.kind.clone().into(),
                size_text: size_text.into(),
                time_text: e
                    .modified_at
                    .as_deref()
                    .map(format_timestamp_short)
                    .unwrap_or_default()
                    .into(),
                has_capacity: has_cap,
                used_pct,
                capacity_label: cap_label.into(),
            });
        }

        a.set_nas_count_text(format!("{dirs} 个文件夹 · {files} 个文件").into());
        a.set_nas_entries(ModelRc::new(VecModel::from(rows)));
    }

    // ==================== UPLOADS ====================

    pub fn submit_uploads_to(
        &self,
        paths: Vec<PathBuf>,
        override_target: Option<(String, String)>,
    ) {
        if paths.is_empty() {
            return;
        }
        let file_paths: Vec<String> = paths
            .into_iter()
            .map(|p| p.to_string_lossy().to_string())
            .collect();

        let active_tab = self
            .app_weak
            .upgrade()
            .map(|a| a.get_active_tab().to_string())
            .unwrap_or_default();

        let (target_node_id, target_volume, target_account, target_folder, dest_label) =
            if let Some((nid, name)) = override_target {
                (Some(nid), None, None, None, name)
            } else if active_tab == "nas" {
                let nas_p = self.nas_path.borrow().clone();
                let (vol, acc, folder) = split_nas_upload_target(&nas_p);
                let label = if nas_p.is_empty() {
                    self.default_target_name.borrow().clone()
                } else {
                    format!("NAS / {nas_p}")
                };
                (None, vol, acc, folder, label)
            } else {
                (
                    Some(self.default_target_node_id.borrow().clone()),
                    None,
                    None,
                    None,
                    self.default_target_name.borrow().clone(),
                )
            };

        self.show_toast(
            "info",
            format!("正在提交 {} 项到 {dest_label}…", file_paths.len()),
        );
        self.send_cmd(BackendCommand::StartUploads {
            file_paths,
            target_node_id,
            target_volume,
            target_account,
            target_folder,
            dest_label,
        });
    }

    // ==================== LGPL MEDIA PREVIEW ====================

    pub fn release_mpv(&self) {
        if let Ok(mut w) = self.mpv_weak.lock() {
            *w = StdWeak::new();
        }
        let _ = self.mpv_owner.borrow_mut().take();
    }

    fn ensure_mpv(&self) -> Option<Arc<EmbeddedMpvPlayer>> {
        if let Some(existing) = self.mpv_owner.borrow().as_ref() {
            return Some(Arc::clone(existing));
        }
        let (rw, rh) = self
            .app_weak
            .upgrade()
            .map(|a| {
                let mut sz = (1280u32, 720u32);
                a.window().with_winit_window(|w| {
                    let s = w.inner_size();
                    sz = (
                        s.width.saturating_sub(80).clamp(640, 1920),
                        s.height.saturating_sub(180).clamp(360, 1080),
                    );
                });
                sz
            })
            .unwrap_or((1280, 720));

        let weak_app = self.app_weak.clone();
        let mpv_weak_slot = Arc::clone(&self.mpv_weak);
        let last_ui_push = Arc::new(Mutex::new(Instant::now() - Duration::from_secs(1)));

        let notify: Arc<dyn Fn() + Send + Sync> = Arc::new(move || {
            let now = Instant::now();
            if let Ok(mut last) = last_ui_push.lock() {
                if now.duration_since(*last) < Duration::from_millis(15) {
                    return;
                }
                *last = now;
            }
            let weak_app_cb = weak_app.clone();
            let mpv_slot_cb = Arc::clone(&mpv_weak_slot);
            let _ = slint::invoke_from_event_loop(move || {
                let Some(a) = weak_app_cb.upgrade() else {
                    return;
                };
                if !a.get_preview_open() {
                    return;
                }
                let player = mpv_slot_cb.lock().ok().and_then(|w| w.upgrade());
                let Some(player) = player else {
                    return;
                };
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
            a.set_preview_subtitle("正在通过自编译 LGPL libheif 解码…".into());
            self.send_cmd(BackendCommand::DecodeLocalImage {
                path,
                max_dim: 2048,
            });
        } else if is_media_ext(&path) {
            a.set_preview_mode("video".into());
            a.set_preview_has_image(false);
            a.set_preview_video_has_frame(false);
            a.set_preview_subtitle("正在启动自编译 LGPL libmpv…".into());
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

    fn handle_image_decoded(&self, res: Result<crate::media::heic::DecodedImage, String>) {
        let Some(a) = self.app_weak.upgrade() else {
            return;
        };
        if !a.get_preview_open() || a.get_preview_mode() != "image" {
            return;
        }
        match res {
            Ok(img) => {
                let buf =
                    SharedPixelBuffer::<Rgba8Pixel>::clone_from_slice(&img.rgba, img.width, img.height);
                a.set_preview_image(Image::from_rgba8(buf));
                a.set_preview_has_image(true);
                a.set_preview_subtitle(
                    format!(
                        "{}×{} (原 {}×{} · {}) · {} ms · {}",
                        img.width,
                        img.height,
                        img.orig_width,
                        img.orig_height,
                        img.rotation_note,
                        img.decode_ms,
                        img.decoder
                    )
                    .into(),
                );
            }
            Err(err) => {
                a.set_preview_mode("error".into());
                a.set_preview_error(format!("图片解码失败: {err}").into());
            }
        }
    }

    // ==================== CALLBACK WIRING ====================

    fn wire_chrome_callbacks(self: &Rc<Self>, app: &AppWindow) {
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
            app.on_resize_window(move |dir| {
                let d = match dir.as_str() {
                    "n" => ResizeDirection::North,
                    "s" => ResizeDirection::South,
                    "e" => ResizeDirection::East,
                    "w" => ResizeDirection::West,
                    "nw" => ResizeDirection::NorthWest,
                    "ne" => ResizeDirection::NorthEast,
                    "sw" => ResizeDirection::SouthWest,
                    "se" => ResizeDirection::SouthEast,
                    _ => return,
                };
                if let Some(a) = weak.upgrade() {
                    a.window().with_winit_window(|w| {
                        let _ = w.drag_resize_window(d);
                    });
                }
            });
        }
        {
            let weak = app.as_weak();
            app.on_minimize_window(move || {
                if let Some(a) = weak.upgrade() {
                    a.window().with_winit_window(|w| w.set_minimized(true));
                }
            });
        }
        {
            let weak = app.as_weak();
            app.on_toggle_maximize_window(move || {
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
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_close_window(move || {
                if c.minimize_to_tray.get() {
                    c.release_mpv();
                    if let Some(a) = weak.upgrade() {
                        a.set_preview_open(false);
                        let _ = a.hide();
                    }
                } else {
                    c.shutdown_all();
                    let _ = slint::quit_event_loop();
                }
            });
        }
        {
            let weak = app.as_weak();
            app.on_dismiss_toast(move || {
                if let Some(a) = weak.upgrade() {
                    a.set_toast_visible(false);
                }
            });
        }
    }

    fn wire_nav_and_theme_callbacks(self: &Rc<Self>, app: &AppWindow) {
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_select_tab(move |tab| {
                let tab_s = tab.to_string();
                if let Some(a) = weak.upgrade() {
                    a.set_active_tab(tab);
                }
                if tab_s == "nas" && c.nas_entries.borrow().is_empty() {
                    let cur = c.nas_path.borrow().clone();
                    c.load_nas_path(&cur);
                }
                c.update_drag_target_label();
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_set_theme(move |idx| {
                let clamped = idx.clamp(0, 3);
                if let Some(a) = weak.upgrade() {
                    FogTheme::get(&a).set_theme_index(clamped);
                }
                c.theme_initialized.set(true);
                c.send_cmd(BackendCommand::UpdateSettings(json!({
                    "theme": theme_index_to_name(clamped)
                })));
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_toggle_light_dark(move || {
                let Some(a) = weak.upgrade() else { return };
                let cur = FogTheme::get(&a).get_theme_index();
                let next = if cur == 3 { 0 } else { 3 };
                FogTheme::get(&a).set_theme_index(next);
                c.theme_initialized.set(true);
                c.send_cmd(BackendCommand::UpdateSettings(json!({
                    "theme": theme_index_to_name(next)
                })));
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_quick_upload_files(move || {
                let Some(a) = weak.upgrade() else { return };
                let dialog = parented_dialog(&a, "选择要高速上传的文件");
                let c2 = Rc::clone(&c);
                let _ = slint::spawn_local(async move {
                    if let Some(files) = dialog.pick_files().await {
                        let paths: Vec<PathBuf> =
                            files.into_iter().map(|f| f.path().to_path_buf()).collect();
                        c2.submit_uploads_to(paths, None);
                    }
                });
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_quick_upload_folder(move || {
                let Some(a) = weak.upgrade() else { return };
                let dialog = parented_dialog(&a, "选择要上传的文件夹（递归保留目录结构）");
                let c2 = Rc::clone(&c);
                let _ = slint::spawn_local(async move {
                    if let Some(folder) = dialog.pick_folder().await {
                        c2.submit_uploads_to(vec![folder.path().to_path_buf()], None);
                    }
                });
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_upload_to_device(move |nid, name| {
                let Some(a) = weak.upgrade() else { return };
                let nid_s = nid.to_string();
                let name_s = name.to_string();
                let dialog = parented_dialog(&a, &format!("选择要上传至 {name_s} 的文件"));
                let c2 = Rc::clone(&c);
                let _ = slint::spawn_local(async move {
                    if let Some(files) = dialog.pick_files().await {
                        let paths: Vec<PathBuf> =
                            files.into_iter().map(|f| f.path().to_path_buf()).collect();
                        c2.submit_uploads_to(paths, Some((nid_s, name_s)));
                    }
                });
            });
        }
        {
            let c = Rc::clone(self);
            app.on_download_file(move |hash, name| {
                c.send_cmd(BackendCommand::DispatchTransfer {
                    content_hash: hash.to_string(),
                    file_name: name.to_string(),
                });
                *c.transfer_tab.borrow_mut() = "downloading".into();
                if let Some(a) = c.app_weak.upgrade() {
                    a.set_transfer_queue_tab("downloading".into());
                }
            });
        }
    }

    fn wire_drive_callbacks(self: &Rc<Self>, app: &AppWindow) {
        {
            let c = Rc::clone(self);
            app.on_drive_search_changed(move |q| {
                *c.drive_search.borrow_mut() = q.to_string();
                c.render_drive_list();
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_drive_select_category(move |cat| {
                *c.drive_category.borrow_mut() = cat.to_string();
                *c.drive_folder_id.borrow_mut() = None;
                if let Some(a) = weak.upgrade() {
                    a.set_drive_active_category(cat);
                }
                c.render_drive_list();
            });
        }
        {
            let c = Rc::clone(self);
            app.on_drive_open_folder(move |id| {
                *c.drive_folder_id.borrow_mut() = Some(id.to_string());
                c.render_drive_list();
            });
        }
        {
            let c = Rc::clone(self);
            app.on_drive_go_root(move || {
                *c.drive_folder_id.borrow_mut() = None;
                c.render_drive_list();
            });
        }
    }

    fn wire_nas_callbacks(self: &Rc<Self>, app: &AppWindow) {
        {
            let c = Rc::clone(self);
            app.on_nas_navigate_to(move |path| c.load_nas_path(&path));
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_nas_go_up(move || {
                let parent = weak
                    .upgrade()
                    .map(|a| a.get_nas_parent_path().to_string())
                    .unwrap_or_default();
                c.load_nas_path(&parent);
            });
        }
        {
            let c = Rc::clone(self);
            app.on_nas_refresh(move || {
                let cur = c.nas_path.borrow().clone();
                c.load_nas_path(&cur);
            });
        }
    }

    fn wire_transfer_callbacks(self: &Rc<Self>, app: &AppWindow) {
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_transfer_toggle_pause(move || {
                let next = weak.upgrade().map(|a| !a.get_is_paused()).unwrap_or(false);
                c.send_cmd(BackendCommand::SetPaused(next));
            });
        }
        {
            let c = Rc::clone(self);
            app.on_transfer_poll_now(move || c.send_cmd(BackendCommand::PollNow));
        }
        {
            let c = Rc::clone(self);
            app.on_sync_workspace(move || c.send_cmd(BackendCommand::SyncWorkspace));
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_transfer_select_tab(move |tab| {
                *c.transfer_tab.borrow_mut() = tab.to_string();
                if let Some(a) = weak.upgrade() {
                    a.set_transfer_queue_tab(tab);
                }
                c.render_transfers_lists();
            });
        }
        {
            let c = Rc::clone(self);
            app.on_transfer_search_changed(move |q| {
                *c.transfer_search.borrow_mut() = q.to_string();
                c.render_transfers_lists();
            });
        }
        {
            let c = Rc::clone(self);
            app.on_cancel_transfer(move |plan_id| {
                c.send_cmd(BackendCommand::CancelTransfer(plan_id.to_string()));
            });
        }
    }

    fn wire_device_and_settings_callbacks(self: &Rc<Self>, app: &AppWindow) {
        {
            let c = Rc::clone(self);
            app.on_set_default_target(move |nid, name| {
                c.send_cmd(BackendCommand::UpdateSettings(json!({
                    "defaultTargetNodeId": nid.as_str(),
                    "defaultTargetLabel": name.as_str(),
                })));
                c.show_toast("ok", format!("已将默认存入库切换为「{name}」"));
            });
        }
        {
            let c = Rc::clone(self);
            app.on_open_output_dir(move || {
                let dir = c.output_dir.borrow().clone();
                if dir.is_empty() {
                    c.show_toast("info", "尚未配置本机接收目录");
                    return;
                }
                let _ = std::fs::create_dir_all(&dir);
                #[cfg(target_os = "windows")]
                {
                    let _ = std::process::Command::new("explorer.exe").arg(&dir).spawn();
                }
            });
        }
        {
            let c = Rc::clone(self);
            let weak = app.as_weak();
            app.on_pick_output_dir(move || {
                let Some(a) = weak.upgrade() else { return };
                let dialog = parented_dialog(&a, "选择本机下载保存目录");
                let c2 = Rc::clone(&c);
                let _ = slint::spawn_local(async move {
                    if let Some(folder) = dialog.pick_folder().await {
                        let p = folder.path().to_string_lossy().to_string();
                        c2.send_cmd(BackendCommand::UpdateSettings(json!({ "outputDir": p })));
                        c2.show_toast("ok", format!("本机下载目录已更新为 {p}"));
                    }
                });
            });
        }
        {
            let c = Rc::clone(self);
            app.on_set_preserve_filename(move |v| {
                c.send_cmd(BackendCommand::UpdateSettings(
                    json!({ "preserveFilename": v }),
                ));
            });
        }
        {
            let c = Rc::clone(self);
            app.on_set_dynamic_scheduling(move |v| {
                c.send_cmd(BackendCommand::UpdateSettings(
                    json!({ "dynamicScheduling": v }),
                ));
            });
        }
        {
            let c = Rc::clone(self);
            app.on_set_micro_bundles(move |v| {
                c.send_cmd(BackendCommand::UpdateSettings(
                    json!({ "enableMicroBundles": v }),
                ));
            });
        }
        {
            let c = Rc::clone(self);
            app.on_set_minimize_to_tray(move |v| {
                c.minimize_to_tray.set(v);
                c.send_cmd(BackendCommand::UpdateSettings(
                    json!({ "minimizeToTray": v }),
                ));
            });
        }
    }

    fn wire_preview_callbacks(self: &Rc<Self>, app: &AppWindow) {
        {
            let c = Rc::clone(self);
            app.on_preview_local_file(move |p| {
                let pb = PathBuf::from(p.as_str());
                if pb.is_file() {
                    c.open_local_file_preview(pb);
                } else {
                    c.show_toast("err", "本机文件不存在或已移动");
                }
            });
        }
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
    }

    fn wire_winit_events(self: &Rc<Self>, app: &AppWindow) {
        let c = Rc::clone(self);
        let weak = app.as_weak();

        app.window().on_winit_window_event(move |win, event| {
            match event {
                WinitWindowEvent::HoveredFile(_) => {
                    if let Some(a) = weak.upgrade() {
                        a.set_drag_active(true);
                    }
                }
                WinitWindowEvent::HoveredFileCancelled => {
                    if let Some(a) = weak.upgrade() {
                        a.set_drag_active(false);
                    }
                }
                WinitWindowEvent::DroppedFile(path) => {
                    if let Some(a) = weak.upgrade() {
                        a.set_drag_active(false);
                    }
                    c.pending_drop_paths.borrow_mut().push(path.clone());
                    let c_flush = Rc::clone(&c);
                    c.drop_flush_timer.start(
                        TimerMode::SingleShot,
                        Duration::from_millis(80),
                        move || {
                            let batch: Vec<PathBuf> =
                                c_flush.pending_drop_paths.borrow_mut().drain(..).collect();
                            if !batch.is_empty() {
                                c_flush.submit_uploads_to(batch, None);
                            }
                        },
                    );
                }
                WinitWindowEvent::Resized(phys_size) => {
                    let scale = win.scale_factor() as f64;
                    sync_maximize_button_hitbox(scale, phys_size.width);
                    if let Some(a) = weak.upgrade() {
                        a.set_is_maximized(win.is_maximized());
                    }
                    if let Some(p) = c.mpv_owner.borrow().as_ref() {
                        let rw = phys_size.width.saturating_sub(80).clamp(640, 1920);
                        let rh = phys_size.height.saturating_sub(180).clamp(360, 1080);
                        p.set_render_size(rw, rh);
                    }
                }
                WinitWindowEvent::ScaleFactorChanged { scale_factor, .. } => {
                    sync_maximize_button_hitbox(*scale_factor, win.size().width);
                }
                _ => {}
            }
            EventResult::Propagate
        });
    }
}

/// Computes physical client-pixel rect of the Maximize button in the top-right 44px `.top-bar`
/// (right padding 10px, close 30px, gap 2px, max 30px -> `[w - 72, w - 42]`, y `[9, 35]`).
pub fn sync_maximize_button_hitbox(scale_factor: f64, client_width_phys: u32) {
    let w_log = client_width_phys as f64 / scale_factor.max(0.5);
    let left = ((w_log - 72.0).max(0.0) * scale_factor).round() as i32;
    let right = ((w_log - 42.0).max(0.0) * scale_factor).round() as i32;
    let top = (9.0 * scale_factor).round() as i32;
    let bottom = (35.0 * scale_factor).round() as i32;
    win_chrome::update_maximize_button_rect(left, top, right, bottom);
}

fn parented_dialog(app: &AppWindow, title: &str) -> rfd::AsyncFileDialog {
    let mut slot = Some(rfd::AsyncFileDialog::new().set_title(title));
    app.window().with_winit_window(|w| {
        if let Some(d) = slot.take() {
            slot = Some(d.set_parent(w));
        }
    });
    slot.unwrap()
}

fn theme_name_to_index(name: &str) -> i32 {
    match name {
        "obsidian" => 1,
        "graphite" => 2,
        "paper" => 3,
        _ => 0,
    }
}

fn theme_index_to_name(idx: i32) -> &'static str {
    match idx {
        1 => "obsidian",
        2 => "graphite",
        3 => "paper",
        _ => "vibe-matte",
    }
}
