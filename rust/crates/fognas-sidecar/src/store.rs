//! Persistent `%APPDATA%\FogNAS` / `$FOGNAS_HOME` compatible JSON state store.
//!
//! 100% file-format compatible with the existing desktop store:
//! - `config.json`
//! - `history.json`
//! - `drive-catalog.json`
//! - `auto-backup.json`
//! - `certs/provider-ca.pem`

use std::collections::HashMap;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::Value;

pub fn default_data_home() -> PathBuf {
    if let Ok(custom) = std::env::var("FOGNAS_HOME") {
        let trimmed = custom.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    #[cfg(target_os = "macos")]
    {
        if let Ok(home) = std::env::var("HOME") {
            return PathBuf::from(home)
                .join("Library")
                .join("Application Support")
                .join("FogNAS");
        }
    }
    #[cfg(windows)]
    {
        if let Ok(app_data) = std::env::var("APPDATA") {
            return PathBuf::from(app_data).join("FogNAS");
        }
        if let Ok(profile) = std::env::var("USERPROFILE") {
            return PathBuf::from(profile)
                .join("AppData")
                .join("Roaming")
                .join("FogNAS");
        }
    }
    if let Ok(home) = std::env::var("HOME") {
        return PathBuf::from(home).join(".fognas");
    }
    PathBuf::from("./.fognas")
}

pub fn default_downloads_dir() -> PathBuf {
    let home = std::env::var("USERPROFILE")
        .or_else(|_| std::env::var("HOME"))
        .unwrap_or_else(|_| ".".into());
    PathBuf::from(home).join("Downloads").join("FogNAS")
}

pub fn default_device_name() -> String {
    let raw_host = std::env::var("COMPUTERNAME")
        .or_else(|_| std::env::var("HOSTNAME"))
        .unwrap_or_else(|_| "desktop".into());
    let slug: String = raw_host
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-') {
                c.to_ascii_lowercase()
            } else {
                '-'
            }
        })
        .take(32)
        .collect();
    let prefix = if cfg!(target_os = "macos") {
        "mac"
    } else if cfg!(windows) {
        "win"
    } else {
        "linux"
    };
    format!("fognas-{prefix}-{}", if slug.is_empty() { "desktop" } else { &slug })
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ReceiverConfig {
    #[serde(default = "default_control_url")]
    pub control_url: String,
    #[serde(default)]
    pub node_id: String,
    #[serde(default)]
    pub node_token: String,
    #[serde(default)]
    pub provider_ca_path: String,
    #[serde(default)]
    pub output_dir: String,
    #[serde(default = "default_target_node")]
    pub default_target_node_id: String,
    #[serde(default = "default_target_label")]
    pub default_target_label: String,
    #[serde(default = "default_poll_sec")]
    pub poll_interval_sec: u64,
    #[serde(default = "default_concurrent_plans")]
    pub max_concurrent_plans: usize,
    #[serde(default = "default_concurrent_uploads")]
    pub max_concurrent_uploads: usize,
    #[serde(default = "default_true")]
    pub use_rust_sidecar: bool,
    #[serde(default = "default_true")]
    pub enable_micro_bundles: bool,
    #[serde(default = "default_true")]
    pub dynamic_scheduling: bool,
    #[serde(default = "default_true")]
    pub preserve_filename: bool,
    #[serde(default = "default_theme")]
    pub theme: String,
    #[serde(default = "default_device_name")]
    pub device_name: String,
    #[serde(default = "default_true")]
    pub minimize_to_tray: bool,
}

fn default_control_url() -> String {
    "https://v.fogidc.com".into()
}
fn default_target_node() -> String {
    "fs-cn-synology-sa6400".into()
}
fn default_target_label() -> String {
    "群晖 NAS".into()
}
fn default_poll_sec() -> u64 {
    10
}
fn default_concurrent_plans() -> usize {
    0
}
fn default_concurrent_uploads() -> usize {
    0
}
fn default_true() -> bool {
    true
}
fn default_theme() -> String {
    "vibe-matte".into()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct CompletedTransferRecord {
    pub plan_id: String,
    pub request_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub direction: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub target_label: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source_url: Option<String>,
    pub file_name: String,
    pub saved_path: String,
    pub content_hash: String,
    pub actual_hash: String,
    pub size_bytes: u64,
    pub duration_ms: u64,
    pub avg_mbps: f64,
    pub status: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error_message: Option<String>,
    pub completed_at: String,
    #[serde(default)]
    pub reassigned_chunks: u64,
    #[serde(default)]
    pub hedges_won: u64,
    #[serde(default)]
    pub providers_used: HashMap<String, u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct DriveFolderEntry {
    pub id: String,
    pub name: String,
    pub parent_id: Option<String>,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct TrashedFileMeta {
    pub trashed_at: String,
    pub previous_folder_id: Option<String>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct StoredDriveCatalog {
    #[serde(default)]
    pub folders: Vec<DriveFolderEntry>,
    #[serde(default)]
    pub file_folders: HashMap<String, String>,
    #[serde(default)]
    pub starred_keys: Vec<String>,
    #[serde(default)]
    pub file_aliases: HashMap<String, String>,
    #[serde(default)]
    pub file_notes: HashMap<String, String>,
    #[serde(default)]
    pub file_tags: HashMap<String, Vec<String>>,
    #[serde(default)]
    pub trashed_files: HashMap<String, TrashedFileMeta>,
    #[serde(default)]
    pub purged_keys: Vec<String>,
    #[serde(default)]
    pub vault_keys: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub vault_passcode_hash: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub auto_organized_version: Option<u32>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct FileFingerprint {
    pub size: u64,
    pub mtime_ms: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct StoredAutoBackupRule {
    pub id: String,
    pub local_dir: String,
    pub label: String,
    pub target_node_id: String,
    pub target_label: String,
    pub target_folder_id: Option<String>,
    pub interval_minutes: u64,
    pub enabled: bool,
    pub ignore_hidden: bool,
    pub max_file_size_mb: u64,
    pub created_at: String,
    pub last_scan_at: Option<String>,
    pub last_upload_count: usize,
    pub last_skipped_count: usize,
    pub last_error: Option<String>,
    pub total_backed_up_count: usize,
    #[serde(default)]
    pub synced_fingerprints: HashMap<String, FileFingerprint>,
}

#[derive(Debug, Clone)]
pub struct DesktopStore {
    pub home_root: PathBuf,
    pub config_path: PathBuf,
    pub history_path: PathBuf,
    pub drive_catalog_path: PathBuf,
    pub backup_rules_path: PathBuf,
    pub certs_dir: PathBuf,
}

impl DesktopStore {
    pub fn new(home_root: PathBuf) -> std::io::Result<Self> {
        let certs_dir = home_root.join("certs");
        fs::create_dir_all(&home_root)?;
        fs::create_dir_all(&certs_dir)?;
        Ok(Self {
            config_path: home_root.join("config.json"),
            history_path: home_root.join("history.json"),
            drive_catalog_path: home_root.join("drive-catalog.json"),
            backup_rules_path: home_root.join("auto-backup.json"),
            certs_dir,
            home_root,
        })
    }

    pub fn default_config(&self) -> ReceiverConfig {
        ReceiverConfig {
            control_url: default_control_url(),
            node_id: String::new(),
            node_token: String::new(),
            provider_ca_path: self
                .certs_dir
                .join("provider-ca.pem")
                .to_string_lossy()
                .to_string(),
            output_dir: default_downloads_dir().to_string_lossy().to_string(),
            default_target_node_id: default_target_node(),
            default_target_label: default_target_label(),
            poll_interval_sec: default_poll_sec(),
            max_concurrent_plans: default_concurrent_plans(),
            max_concurrent_uploads: default_concurrent_uploads(),
            use_rust_sidecar: true,
            enable_micro_bundles: true,
            dynamic_scheduling: true,
            preserve_filename: true,
            theme: default_theme(),
            device_name: default_device_name(),
            minimize_to_tray: true,
        }
    }

    pub fn load_config(&self) -> ReceiverConfig {
        let mut cfg = if let Ok(text) = fs::read_to_string(&self.config_path) {
            serde_json::from_str::<ReceiverConfig>(&text).unwrap_or_else(|_| self.default_config())
        } else {
            self.default_config()
        };
        if cfg.provider_ca_path.trim().is_empty() {
            cfg.provider_ca_path = self
                .certs_dir
                .join("provider-ca.pem")
                .to_string_lossy()
                .to_string();
        }
        if cfg.output_dir.trim().is_empty() {
            cfg.output_dir = default_downloads_dir().to_string_lossy().to_string();
        }
        cfg.poll_interval_sec = cfg.poll_interval_sec.clamp(1, 120);
        // `0` means unlimited concurrency; preserve exact value without clamping.
        cfg
    }

    pub fn save_config(&self, cfg: &ReceiverConfig) -> std::io::Result<()> {
        atomic_write_json(&self.config_path, cfg)
    }

    pub fn save_provider_ca_pem(&self, pem_text: &str) -> anyhow::Result<PathBuf> {
        let trimmed = pem_text.trim();
        if !trimmed.contains("-----BEGIN CERTIFICATE-----")
            || trimmed.to_ascii_uppercase().contains("PRIVATE KEY")
        {
            anyhow::bail!(
                "Invalid Provider CA certificate PEM (must contain public CERTIFICATE blocks only)"
            );
        }
        fs::create_dir_all(&self.certs_dir)?;
        let target = self.certs_dir.join("provider-ca.pem");
        fs::write(&target, format!("{trimmed}\n"))?;
        Ok(target)
    }

    pub fn load_history(&self) -> Vec<CompletedTransferRecord> {
        let Ok(text) = fs::read_to_string(&self.history_path) else {
            return Vec::new();
        };
        serde_json::from_str::<Vec<CompletedTransferRecord>>(&text)
            .map(|mut v| {
                v.truncate(200);
                v
            })
            .unwrap_or_default()
    }

    pub fn append_history(
        &self,
        record: CompletedTransferRecord,
    ) -> std::io::Result<Vec<CompletedTransferRecord>> {
        let mut list: Vec<CompletedTransferRecord> = self
            .load_history()
            .into_iter()
            .filter(|item| item.plan_id != record.plan_id)
            .collect();
        list.insert(0, record);
        list.truncate(200);
        atomic_write_json(&self.history_path, &list)?;
        Ok(list)
    }

    pub fn load_drive_catalog(&self) -> StoredDriveCatalog {
        let Ok(text) = fs::read_to_string(&self.drive_catalog_path) else {
            return StoredDriveCatalog::default();
        };
        serde_json::from_str(&text).unwrap_or_default()
    }

    pub fn save_drive_catalog(&self, cat: &StoredDriveCatalog) -> std::io::Result<()> {
        atomic_write_json(&self.drive_catalog_path, cat)
    }

    pub fn load_backup_rules(&self) -> Vec<StoredAutoBackupRule> {
        let Ok(text) = fs::read_to_string(&self.backup_rules_path) else {
            return Vec::new();
        };
        serde_json::from_str(&text).unwrap_or_default()
    }

    pub fn save_backup_rules(&self, rules: &[StoredAutoBackupRule]) -> std::io::Result<()> {
        atomic_write_json(&self.backup_rules_path, rules)
    }
}

fn atomic_write_json<T: Serialize + ?Sized>(path: &Path, val: &T) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let body = serde_json::to_string_pretty(val)
        .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let tmp = path.with_extension(format!("json.{nanos}.tmp"));
    let mut f = fs::File::create(&tmp)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = f.set_permissions(fs::Permissions::from_mode(0o600));
    }
    f.write_all(body.as_bytes())?;
    f.sync_all()?;
    drop(f);
    fs::rename(&tmp, path)?;
    Ok(())
}

/// Convert `StoredDriveCatalog` to public JSON (never leaking `vaultPasscodeHash`).
pub fn public_drive_catalog_json(cat: &StoredDriveCatalog) -> Value {
    let mut obj = serde_json::to_value(cat).unwrap_or_else(|_| serde_json::json!({}));
    if let Some(map) = obj.as_object_mut() {
        let has_passcode = cat
            .vault_passcode_hash
            .as_deref()
            .map(|s| !s.is_empty())
            .unwrap_or(false);
        map.remove("vaultPasscodeHash");
        map.insert("hasVaultPasscode".into(), serde_json::json!(has_passcode));
    }
    obj
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn desktop_store_persists_config_history_and_catalog_compatibly() {
        let tmp = tempfile::tempdir().unwrap();
        let store = DesktopStore::new(tmp.path().to_path_buf()).unwrap();
        let mut cfg = store.load_config();
        assert_eq!(cfg.max_concurrent_plans, 0);
        assert_eq!(cfg.max_concurrent_uploads, 0);
        cfg.node_id = "fs-win-test".into();
        cfg.node_token = "tok-123".into();
        cfg.max_concurrent_plans = 0;
        cfg.max_concurrent_uploads = 0;
        store.save_config(&cfg).unwrap();

        let reloaded = store.load_config();
        assert_eq!(reloaded.node_id, "fs-win-test");
        assert_eq!(reloaded.max_concurrent_plans, 0);
        assert_eq!(reloaded.max_concurrent_uploads, 0);

        let rec = CompletedTransferRecord {
            plan_id: "plan_1".into(),
            request_id: "req_1".into(),
            direction: Some("download".into()),
            target_label: Some("本机".into()),
            source_url: None,
            file_name: "demo.mp4".into(),
            saved_path: "/tmp/demo.mp4".into(),
            content_hash: "sha256:aaa".into(),
            actual_hash: "sha256:aaa".into(),
            size_bytes: 1024,
            duration_ms: 50,
            avg_mbps: 163.8,
            status: "completed".into(),
            error_message: None,
            completed_at: "2026-12-03T00:00:00Z".into(),
            reassigned_chunks: 0,
            hedges_won: 1,
            providers_used: HashMap::new(),
        };
        let hist = store.append_history(rec).unwrap();
        assert_eq!(hist.len(), 1);
        assert_eq!(store.load_history()[0].file_name, "demo.mp4");

        let mut cat = store.load_drive_catalog();
        cat.vault_passcode_hash = Some("secret-hash".into());
        store.save_drive_catalog(&cat).unwrap();
        let pub_json = public_drive_catalog_json(&store.load_drive_catalog());
        assert_eq!(pub_json["hasVaultPasscode"], true);
        assert!(pub_json.get("vaultPasscodeHash").is_none());
    }
}
