//! Configuration loading (`config.json` + `VPSAGG_*` env vars) and atomic `0600` state store.

use std::collections::HashSet;
use std::fs;
use std::io::Write;
use std::net::IpAddr;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::Value;
use thiserror::Error;

pub const DEFAULT_CONFIG_PATH: &str = "/etc/vpsaggregation-agent/config.json";

#[derive(Debug, Error)]
pub enum AgentError {
    #[error("{0}")]
    Config(String),
    #[error("control plane HTTP {status}: {detail}")]
    ControlPlane { status: u16, detail: String },
    #[error("control plane unreachable: {0}")]
    Network(String),
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),
}

#[derive(Debug, Clone)]
pub struct AgentConfig {
    pub endpoint: String,
    pub node_token: String,
    pub enrollment_key: String,
    pub node_id: String,
    pub node_name: String,
    pub region: String,
    pub ip_address: String,
    pub interval_seconds: f64,
    pub request_timeout_seconds: f64,
    pub capability_sync_seconds: f64,
    pub roles: Vec<String>,
    pub capabilities: Vec<String>,
    pub state_path: PathBuf,
    pub disk_path: PathBuf,
    pub disk_paths: Vec<(String, PathBuf)>,
    pub ca_file: Option<PathBuf>,
    pub verify_tls: bool,
    pub allow_insecure_transport: bool,
    pub tailscale_command: String,
    pub nominal_bandwidth_mbps: f64,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct AgentState {
    #[serde(default)]
    pub node_id: String,
    #[serde(default)]
    pub node_token: String,
    #[serde(default)]
    pub enrolled_at: Option<String>,
    #[serde(default)]
    pub last_rtt_ms: Option<f64>,
    #[serde(default)]
    pub last_net_bytes: Option<u64>,
    #[serde(default)]
    pub last_net_ts: Option<f64>,
    #[serde(default)]
    pub last_heartbeat_at: Option<String>,
}

pub fn default_state_path() -> PathBuf {
    #[cfg(unix)]
    {
        if std::env::var("USER").ok().as_deref() == Some("root")
            || Path::new("/var/lib/vpsaggregation-agent").exists()
        {
            return PathBuf::from("/var/lib/vpsaggregation-agent/state.json");
        }
    }
    if let Ok(home) = std::env::var("HOME").or_else(|_| std::env::var("USERPROFILE")) {
        return PathBuf::from(home)
            .join(".local")
            .join("state")
            .join("vpsaggregation-agent")
            .join("state.json");
    }
    PathBuf::from("./vpsagg-agent-state.json")
}

pub fn host_name() -> String {
    if let Ok(h) = std::env::var("HOSTNAME").or_else(|_| std::env::var("COMPUTERNAME")) {
        let trimmed = h.trim();
        if !trimmed.is_empty() {
            return trimmed.to_string();
        }
    }
    if let Ok(text) = fs::read_to_string("/etc/hostname") {
        let trimmed = text.trim();
        if !trimmed.is_empty() {
            return trimmed.to_string();
        }
    }
    "fognas-node".to_string()
}

fn is_loopback_host(host: &str) -> bool {
    let clean = host.trim_start_matches('[').trim_end_matches(']');
    if clean.eq_ignore_ascii_case("localhost") {
        return true;
    }
    clean
        .parse::<IpAddr>()
        .map(|ip| ip.is_loopback())
        .unwrap_or(false)
}

/// Normalize control-plane API URL, enforcing HTTPS outside loopback unless lab override is set.
pub fn normalize_api_endpoint(
    raw: &str,
    allow_insecure_transport: bool,
) -> Result<String, AgentError> {
    let trimmed = raw.trim().trim_end_matches('/');
    let parsed = reqwest::Url::parse(trimmed)
        .map_err(|_| AgentError::Config("endpoint must be an absolute http(s) URL".into()))?;
    let scheme = parsed.scheme();
    if scheme != "http" && scheme != "https" {
        return Err(AgentError::Config(
            "endpoint must be an absolute http(s) URL".into(),
        ));
    }
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err(AgentError::Config(
            "endpoint must not contain credentials".into(),
        ));
    }
    let host = parsed
        .host_str()
        .ok_or_else(|| AgentError::Config("endpoint missing host".into()))?;
    if scheme == "http" && !(is_loopback_host(host) || allow_insecure_transport) {
        return Err(AgentError::Config(
            "non-loopback control-plane endpoints must use HTTPS".into(),
        ));
    }
    let mut normalized = parsed.clone();
    normalized.set_query(None);
    normalized.set_fragment(None);
    let path = normalized.path().trim_end_matches('/');
    let api_path = if path.ends_with("/api") {
        path.to_string()
    } else if path.is_empty() {
        "/api".to_string()
    } else {
        format!("{path}/api")
    };
    normalized.set_path(&api_path);
    Ok(normalized.to_string().trim_end_matches('/').to_string())
}

fn is_valid_volume_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 64
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

/// Parse `volume1=/volume1,volume2=/volume2` string or JSON list/object into `(name, path)` pairs.
pub fn parse_disk_paths_str(raw: &str) -> Vec<(String, PathBuf)> {
    let mut pairs = Vec::new();
    let mut seen = HashSet::new();
    for token in raw.split(',') {
        let item = token.trim();
        if item.is_empty() {
            continue;
        }
        let (name, path) = if let Some((k, v)) = item.split_once('=') {
            (k.trim().to_string(), v.trim().to_string())
        } else {
            let p = Path::new(item);
            let derived = p
                .file_name()
                .map(|n| n.to_string_lossy().to_string())
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| "root".to_string());
            (derived, item.to_string())
        };
        if !is_valid_volume_name(&name) || path.is_empty() || !seen.insert(name.clone()) {
            continue;
        }
        pairs.push((name, PathBuf::from(path)));
    }
    pairs
}

fn parse_disk_paths_value(raw: Option<&Value>, env_override: Option<String>) -> Vec<(String, PathBuf)> {
    if let Some(s) = env_override {
        return parse_disk_paths_str(&s);
    }
    match raw {
        Some(Value::String(s)) => parse_disk_paths_str(s),
        Some(Value::Array(arr)) => {
            let joined: Vec<String> = arr
                .iter()
                .filter_map(|v| v.as_str().map(ToOwned::to_owned))
                .collect();
            parse_disk_paths_str(&joined.join(","))
        }
        Some(Value::Object(map)) => {
            let mut pairs = Vec::new();
            let mut seen = HashSet::new();
            for (k, v) in map {
                let name = k.trim().to_string();
                let path = v.as_str().unwrap_or("").trim().to_string();
                if is_valid_volume_name(&name) && !path.is_empty() && seen.insert(name.clone()) {
                    pairs.push((name, PathBuf::from(path)));
                }
            }
            pairs.sort_by(|a, b| a.0.cmp(&b.0));
            pairs
        }
        _ => Vec::new(),
    }
}

fn parse_csv_tokens(raw: Option<&Value>, env_override: Option<String>, default: &[&str]) -> Vec<String> {
    let mut set = HashSet::new();
    if let Some(s) = env_override {
        for part in s.split(',') {
            let clean = part.trim().to_ascii_lowercase();
            if !clean.is_empty() {
                set.insert(clean);
            }
        }
    } else if let Some(val) = raw {
        match val {
            Value::String(s) => {
                for part in s.split(',') {
                    let clean = part.trim().to_ascii_lowercase();
                    if !clean.is_empty() {
                        set.insert(clean);
                    }
                }
            }
            Value::Array(arr) => {
                for item in arr {
                    if let Some(s) = item.as_str() {
                        let clean = s.trim().to_ascii_lowercase();
                        if !clean.is_empty() {
                            set.insert(clean);
                        }
                    }
                }
            }
            _ => {}
        }
    } else {
        for d in default {
            set.insert((*d).to_string());
        }
    }
    let mut out: Vec<String> = set.into_iter().collect();
    out.sort();
    out
}

fn env_bool(name: &str, default: bool) -> bool {
    match std::env::var(name) {
        Ok(raw) => matches!(
            raw.trim().to_ascii_lowercase().as_str(),
            "1" | "true" | "yes" | "on"
        ),
        Err(_) => default,
    }
}

fn get_string(raw: &serde_json::Map<String, Value>, key: &str, env_name: &str, default: &str) -> String {
    if let Ok(v) = std::env::var(env_name) {
        return v.trim().to_string();
    }
    if let Some(val) = raw.get(key) {
        match val {
            Value::String(s) => return s.trim().to_string(),
            Value::Number(n) => return n.to_string(),
            Value::Bool(b) => return b.to_string(),
            _ => {}
        }
    }
    default.to_string()
}

fn get_f64(raw: &serde_json::Map<String, Value>, key: &str, env_name: &str, default: f64) -> Result<f64, AgentError> {
    if let Ok(v) = std::env::var(env_name) {
        return v
            .trim()
            .parse::<f64>()
            .map_err(|_| AgentError::Config(format!("{env_name} must be numeric")));
    }
    if let Some(val) = raw.get(key) {
        if let Some(n) = val.as_f64() {
            return Ok(n);
        }
        if let Some(s) = val.as_str() {
            return s
                .trim()
                .parse::<f64>()
                .map_err(|_| AgentError::Config(format!("{key} must be numeric")));
        }
    }
    Ok(default)
}

impl AgentConfig {
    pub fn load(config_path: Option<&Path>) -> Result<Self, AgentError> {
        let path = config_path
            .map(PathBuf::from)
            .or_else(|| std::env::var("VPSAGG_CONFIG").ok().map(PathBuf::from))
            .unwrap_or_else(|| PathBuf::from(DEFAULT_CONFIG_PATH));

        let raw_map: serde_json::Map<String, Value> = if path.exists() {
            let text = fs::read_to_string(&path)
                .map_err(|e| AgentError::Config(format!("cannot read config {}: {e}", path.display())))?;
            let val: Value = serde_json::from_str(&text)
                .map_err(|e| AgentError::Config(format!("invalid JSON config {}: {e}", path.display())))?;
            val.as_object()
                .cloned()
                .ok_or_else(|| AgentError::Config("agent config must be a JSON object".into()))?
        } else {
            serde_json::Map::new()
        };

        let endpoint_raw = get_string(&raw_map, "endpoint", "VPSAGG_ENDPOINT", "");
        if endpoint_raw.is_empty() {
            return Err(AgentError::Config(
                "endpoint is required in config or VPSAGG_ENDPOINT".into(),
            ));
        }

        let interval = get_f64(&raw_map, "interval_seconds", "VPSAGG_INTERVAL_SECONDS", 15.0)?;
        let timeout = get_f64(
            &raw_map,
            "request_timeout_seconds",
            "VPSAGG_REQUEST_TIMEOUT_SECONDS",
            10.0,
        )?;
        let mut capability_sync = get_f64(
            &raw_map,
            "capability_sync_seconds",
            "VPSAGG_CAPABILITY_SYNC_SECONDS",
            60.0,
        )?;
        if interval < 5.0 {
            return Err(AgentError::Config("interval_seconds must be at least 5".into()));
        }
        if timeout <= 0.0 {
            return Err(AgentError::Config(
                "request_timeout_seconds must be positive".into(),
            ));
        }
        if capability_sync < interval {
            capability_sync = interval;
        }

        let verify_tls = env_bool(
            "VPSAGG_VERIFY_TLS",
            raw_map
                .get("verify_tls")
                .and_then(Value::as_bool)
                .unwrap_or(true),
        );
        let allow_insecure_transport = env_bool(
            "VPSAGG_ALLOW_INSECURE_TRANSPORT",
            raw_map
                .get("allow_insecure_transport")
                .and_then(Value::as_bool)
                .unwrap_or(false),
        );
        let endpoint = normalize_api_endpoint(&endpoint_raw, allow_insecure_transport)?;
        if !verify_tls && !allow_insecure_transport {
            return Err(AgentError::Config(
                "TLS verification can only be disabled with explicit lab-only insecure transport"
                    .into(),
            ));
        }

        let nominal_bw = get_f64(
            &raw_map,
            "nominal_bandwidth_mbps",
            "VPSAGG_NOMINAL_BANDWIDTH_MBPS",
            0.0,
        )
        .unwrap_or(0.0)
        .max(0.0);

        let ca_raw = get_string(&raw_map, "ca_file", "VPSAGG_CA_FILE", "");
        let state_raw = get_string(
            &raw_map,
            "state_path",
            "VPSAGG_STATE_PATH",
            &default_state_path().to_string_lossy(),
        );
        let disk_raw = get_string(&raw_map, "disk_path", "VPSAGG_DISK_PATH", "/");
        let default_host = host_name();

        Ok(Self {
            endpoint,
            node_token: get_string(&raw_map, "node_token", "VPSAGG_NODE_TOKEN", ""),
            enrollment_key: get_string(&raw_map, "enrollment_key", "VPSAGG_ENROLLMENT_KEY", ""),
            node_id: get_string(&raw_map, "node_id", "VPSAGG_NODE_ID", ""),
            node_name: get_string(&raw_map, "node_name", "VPSAGG_NODE_NAME", &default_host),
            region: get_string(&raw_map, "region", "VPSAGG_REGION", "").to_ascii_uppercase(),
            ip_address: get_string(&raw_map, "ip_address", "VPSAGG_IP", ""),
            interval_seconds: interval,
            request_timeout_seconds: timeout,
            capability_sync_seconds: capability_sync,
            roles: parse_csv_tokens(
                raw_map.get("roles"),
                std::env::var("VPSAGG_ROLES").ok(),
                &["worker"],
            ),
            capabilities: parse_csv_tokens(
                raw_map.get("capabilities"),
                std::env::var("VPSAGG_CAPABILITIES").ok(),
                &[],
            ),
            state_path: PathBuf::from(state_raw),
            disk_path: PathBuf::from(disk_raw),
            disk_paths: parse_disk_paths_value(
                raw_map.get("disk_paths"),
                std::env::var("VPSAGG_DISK_PATHS").ok(),
            ),
            ca_file: if ca_raw.is_empty() {
                None
            } else {
                Some(PathBuf::from(ca_raw))
            },
            verify_tls,
            allow_insecure_transport,
            tailscale_command: get_string(
                &raw_map,
                "tailscale_command",
                "VPSAGG_TAILSCALE_COMMAND",
                "tailscale",
            ),
            nominal_bandwidth_mbps: nominal_bw,
        })
    }
}

/// Atomic state file store (`0600` on Unix) preserving enrolled `node_id` & `node_token`.
pub struct StateStore {
    path: PathBuf,
}

impl StateStore {
    pub fn new(path: PathBuf) -> Self {
        Self { path }
    }

    pub fn load(&self) -> Result<AgentState, AgentError> {
        if !self.path.exists() {
            return Ok(AgentState::default());
        }
        let text = fs::read_to_string(&self.path)?;
        let state: AgentState = serde_json::from_str(&text)
            .map_err(|e| AgentError::Config(format!("invalid state file: {e}")))?;
        Ok(state)
    }

    pub fn save(&self, state: &AgentState) -> Result<(), AgentError> {
        if let Some(parent) = self.path.parent() {
            fs::create_dir_all(parent)?;
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                let _ = fs::set_permissions(parent, fs::Permissions::from_mode(0o700));
            }
        }
        let encoded = serde_json::to_string(state)
            .map_err(|e| AgentError::Config(format!("serialize state failed: {e}")))?;
        let tmp_name = format!(
            ".state-{}.tmp",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0)
        );
        let tmp_path = self
            .path
            .parent()
            .unwrap_or_else(|| Path::new("."))
            .join(tmp_name);

        let mut file = fs::File::create(&tmp_path)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = file.set_permissions(fs::Permissions::from_mode(0o600));
        }
        file.write_all(encoded.as_bytes())?;
        file.write_all(b"\n")?;
        file.sync_all()?;
        drop(file);
        fs::rename(&tmp_path, &self.path)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = fs::set_permissions(&self.path, fs::Permissions::from_mode(0o600));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_endpoints_and_enforces_https_policy() {
        assert_eq!(
            normalize_api_endpoint("https://v.fogidc.com/", false).unwrap(),
            "https://v.fogidc.com/api"
        );
        assert_eq!(
            normalize_api_endpoint("https://v.fogidc.com/api/", false).unwrap(),
            "https://v.fogidc.com/api"
        );
        assert_eq!(
            normalize_api_endpoint("http://127.0.0.1:8000", false).unwrap(),
            "http://127.0.0.1:8000/api"
        );
        assert!(normalize_api_endpoint("http://154.40.36.86:8000", false).is_err());
        assert_eq!(
            normalize_api_endpoint("http://154.40.36.86:8000", true).unwrap(),
            "http://154.40.36.86:8000/api"
        );
        assert!(normalize_api_endpoint("https://user:pass@v.fogidc.com", false).is_err());
    }

    #[test]
    fn parses_multi_volume_disk_paths() {
        let parsed = parse_disk_paths_str(
            "volume1=/volume1, volume2=/volume2, volume3=/volume3, volume1=/dup, ../bad=/x",
        );
        assert_eq!(
            parsed,
            vec![
                ("volume1".into(), PathBuf::from("/volume1")),
                ("volume2".into(), PathBuf::from("/volume2")),
                ("volume3".into(), PathBuf::from("/volume3")),
            ]
        );
    }

    #[test]
    fn state_store_atomic_roundtrip() {
        let tmp = tempfile::tempdir().unwrap();
        let store = StateStore::new(tmp.path().join("nested").join("state.json"));
        let st = AgentState {
            node_id: "fs-cn-synology-sa6400".into(),
            node_token: "tok-abc123".into(),
            last_rtt_ms: Some(12.5),
            last_net_bytes: Some(987654),
            ..AgentState::default()
        };
        store.save(&st).unwrap();
        let loaded = store.load().unwrap();
        assert_eq!(loaded.node_id, "fs-cn-synology-sa6400");
        assert_eq!(loaded.node_token, "tok-abc123");
        assert_eq!(loaded.last_net_bytes, Some(987654));
    }
}
