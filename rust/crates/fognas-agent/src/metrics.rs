//! Zero-dependency native host & multi-volume telemetry collectors with exact parity to `vpsagg_agent.py`.

use std::collections::HashSet;
use std::fs;
use std::net::{IpAddr, UdpSocket};
use std::path::Path;
use std::process::Command;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use fognas_storage::volume::query_volume_usage;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};

use crate::config::AgentConfig;
use crate::AGENT_VERSION;

const SECRET_MARKERS: &[&str] = &[
    "nodekey:",
    "machinekey:",
    "discokey:",
    "privatekey:",
    "preauthkey:",
    "tskey-",
];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DiskVolumeSample {
    pub name: String,
    pub path: String,
    pub total_bytes: u64,
    pub available_bytes: u64,
    pub total_gb: f64,
    pub available_gb: f64,
}

#[derive(Debug, Clone, Default)]
pub struct MemoryMetrics {
    pub total_mb: u64,
    pub available_mb: f64,
    pub usage_pct: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InventorySnapshot {
    pub memory_available_mb: Option<f64>,
    pub disk_available_gb: Option<f64>,
    pub disk_path: String,
    pub disk_volumes: Vec<DiskVolumeSample>,
    pub local_address: String,
    pub tailscale: Value,
    pub nominal_bandwidth_mbps: f64,
    pub net_bytes_total: u64,
}

fn round_n(v: f64, decimals: u32) -> f64 {
    let factor = 10f64.powi(decimals as i32);
    (v * factor).round() / factor
}

fn read_text(path: &str) -> String {
    fs::read_to_string(path).unwrap_or_default()
}

pub fn parse_proc_stat_cpu(text: &str) -> Option<(u64, u64)> {
    let first = text.lines().next()?;
    if !first.starts_with("cpu ") {
        return None;
    }
    let values: Vec<u64> = first
        .split_whitespace()
        .skip(1)
        .filter_map(|s| s.parse::<u64>().ok())
        .collect();
    if values.len() < 4 {
        return None;
    }
    let idle = values[3].saturating_add(values.get(4).copied().unwrap_or(0));
    let total: u64 = values.iter().sum();
    Some((total, idle))
}

pub fn sample_cpu_usage_pct(sample_ms: u64) -> Option<f64> {
    let before = parse_proc_stat_cpu(&read_text("/proc/stat"))?;
    std::thread::sleep(Duration::from_millis(sample_ms));
    let after = parse_proc_stat_cpu(&read_text("/proc/stat"))?;
    let total_delta = after.0.saturating_sub(before.0);
    let idle_delta = after.1.saturating_sub(before.1);
    if total_delta == 0 {
        return None;
    }
    let pct = ((total_delta.saturating_sub(idle_delta)) as f64) * 100.0 / (total_delta as f64);
    Some(round_n(pct.clamp(0.0, 100.0), 2))
}

pub fn parse_proc_meminfo(text: &str) -> Option<MemoryMetrics> {
    let mut mem_total_kb: Option<u64> = None;
    let mut mem_avail_kb: Option<u64> = None;
    let mut mem_free_kb: Option<u64> = None;
    for line in text.lines() {
        let Some((key, rest)) = line.split_once(':') else {
            continue;
        };
        let Some(val) = rest
            .split_whitespace()
            .next()
            .and_then(|s| s.parse::<u64>().ok())
        else {
            continue;
        };
        match key.trim() {
            "MemTotal" => mem_total_kb = Some(val),
            "MemAvailable" => mem_avail_kb = Some(val),
            "MemFree" => mem_free_kb = Some(val),
            _ => {}
        }
    }
    let total_bytes = mem_total_kb?.saturating_mul(1024);
    if total_bytes == 0 {
        return None;
    }
    let avail_bytes = mem_avail_kb
        .or(mem_free_kb)
        .unwrap_or(0)
        .saturating_mul(1024)
        .min(total_bytes);
    let total_mb = (total_bytes as f64 / (1024.0 * 1024.0)).round() as u64;
    let avail_mb = round_n(avail_bytes as f64 / (1024.0 * 1024.0), 2).min(total_mb as f64);
    let usage_pct = round_n(
        (total_bytes.saturating_sub(avail_bytes) as f64) * 100.0 / (total_bytes as f64),
        2,
    );
    Some(MemoryMetrics {
        total_mb,
        available_mb: avail_mb,
        usage_pct,
    })
}

pub fn parse_proc_loadavg(text: &str) -> (f64, f64, f64) {
    let parts: Vec<f64> = text
        .split_whitespace()
        .take(3)
        .filter_map(|s| s.parse::<f64>().ok())
        .collect();
    if parts.len() == 3 {
        (round_n(parts[0], 3), round_n(parts[1], 3), round_n(parts[2], 3))
    } else {
        (0.0, 0.0, 0.0)
    }
}

pub fn parse_proc_uptime(text: &str) -> Option<u64> {
    let first = text.split_whitespace().next()?;
    let secs = first.parse::<f64>().ok()?;
    if secs.is_finite() && secs >= 0.0 {
        Some(secs as u64)
    } else {
        None
    }
}

pub fn parse_proc_net_dev_bytes(text: &str) -> u64 {
    let mut total = 0u64;
    for line in text.lines().skip(2) {
        let Some((iface, rest)) = line.split_once(':') else {
            continue;
        };
        let iface = iface.trim();
        if iface.is_empty()
            || iface == "lo"
            || iface.starts_with("docker")
            || iface.starts_with("veth")
            || iface.starts_with("br-")
        {
            continue;
        }
        let cols: Vec<&str> = rest.split_whitespace().collect();
        if cols.len() >= 9 {
            if let (Ok(rx), Ok(tx)) = (cols[0].parse::<u64>(), cols[8].parse::<u64>()) {
                total = total.saturating_add(rx).saturating_add(tx);
            }
        }
    }
    total
}

fn count_proc_connections(paths: &[&str]) -> u64 {
    let mut total = 0u64;
    for p in paths {
        let lines = read_text(p).lines().count();
        if lines > 1 {
            total += (lines - 1) as u64;
        }
    }
    total
}

fn os_name() -> String {
    for line in read_text("/etc/os-release").lines() {
        if let Some((k, v)) = line.split_once('=') {
            if k.trim() == "PRETTY_NAME" {
                let clean = v.trim().trim_matches('"');
                if !clean.is_empty() {
                    return clean.chars().take(128).collect();
                }
            }
        }
    }
    format!("{} {}", std::env::consts::OS, std::env::consts::ARCH)
}

fn kernel_version() -> String {
    let raw = read_text("/proc/sys/kernel/osrelease");
    let clean = raw.trim();
    if !clean.is_empty() {
        return clean.chars().take(128).collect();
    }
    std::env::consts::OS.to_string()
}

fn cpu_name() -> String {
    for line in read_text("/proc/cpuinfo").lines() {
        if let Some((k, v)) = line.split_once(':') {
            let key = k.trim().to_ascii_lowercase();
            if matches!(key.as_str(), "model name" | "hardware") {
                let val = v.trim();
                if !val.is_empty() && !val.chars().all(|c| c.is_ascii_digit()) {
                    return val.chars().take(128).collect();
                }
            }
        }
    }
    std::env::consts::ARCH.to_string()
}

fn detect_virtualization() -> String {
    if let Ok(out) = Command::new("systemd-detect-virt").output() {
        if out.status.success() {
            let text = String::from_utf8_lossy(&out.stdout).trim().to_string();
            if !text.is_empty() {
                return text.chars().take(64).collect();
            }
        }
    }
    String::new()
}

fn local_route_address(endpoint: &str) -> String {
    let Ok(url) = reqwest::Url::parse(endpoint) else {
        return String::new();
    };
    let Some(host) = url.host_str() else {
        return String::new();
    };
    let bind_addr = if host.contains(':') { "[::]:0" } else { "0.0.0.0:0" };
    let Ok(sock) = UdpSocket::bind(bind_addr) else {
        return String::new();
    };
    if sock.connect((host, 443)).is_err() {
        return String::new();
    }
    sock.local_addr()
        .map(|a| a.ip().to_string())
        .unwrap_or_default()
}

fn safe_text(val: Option<&Value>, max_len: usize) -> String {
    let Some(s) = val.and_then(Value::as_str) else {
        return String::new();
    };
    let trimmed = s.trim();
    let lower = trimmed.to_ascii_lowercase();
    if trimmed.is_empty()
        || trimmed.len() > max_len
        || trimmed.chars().any(|c| (c as u32) < 32)
        || SECRET_MARKERS.iter().any(|m| lower.contains(m))
    {
        return String::new();
    }
    trimmed.to_string()
}

fn safe_ips(val: Option<&Value>) -> Vec<String> {
    let Some(arr) = val.and_then(Value::as_array) else {
        return Vec::new();
    };
    let mut out = Vec::new();
    for item in arr {
        if let Some(s) = item.as_str() {
            if let Ok(ip) = s.parse::<IpAddr>() {
                let norm = ip.to_string();
                if !out.contains(&norm) {
                    out.push(norm);
                }
            }
        }
        if out.len() >= 8 {
            break;
        }
    }
    out
}

pub fn tailscale_status(command: &str) -> Value {
    if command.trim().is_empty() {
        return json!({ "available": false, "connected": false });
    }
    let Ok(out) = Command::new(command).args(["status", "--json"]).output() else {
        return json!({ "available": false, "connected": false });
    };
    if !out.status.success() {
        return json!({ "available": true, "connected": false });
    }
    let Ok(raw) = serde_json::from_slice::<Value>(&out.stdout) else {
        return json!({ "available": true, "connected": false });
    };
    let self_info = raw.get("Self").and_then(Value::as_object);
    let peers_map = raw.get("Peer").and_then(Value::as_object);
    let addresses = safe_ips(self_info.and_then(|m| m.get("TailscaleIPs")));
    let backend_state = safe_text(raw.get("BackendState"), 32);
    let connected = backend_state == "Running" && !addresses.is_empty();
    let peer_count = peers_map.map(|m| m.len()).unwrap_or(0);
    let online_peers = peers_map
        .map(|m| {
            m.values()
                .filter(|p| p.get("Online").and_then(Value::as_bool) == Some(true))
                .count()
        })
        .unwrap_or(0);
    let direct_peers = peers_map
        .map(|m| {
            m.values()
                .filter(|p| {
                    p.get("Online").and_then(Value::as_bool) == Some(true)
                        && !safe_text(p.get("CurAddr"), 255).is_empty()
                })
                .count()
        })
        .unwrap_or(0);

    json!({
        "available": true,
        "connected": connected,
        "backend_state": backend_state,
        "addresses": addresses,
        "dns_name": safe_text(self_info.and_then(|m| m.get("DNSName")), 255).trim_end_matches('.'),
        "relay": safe_text(self_info.and_then(|m| m.get("Relay")), 32),
        "online": self_info.and_then(|m| m.get("Online")).and_then(Value::as_bool).unwrap_or(connected),
        "peer_count": peer_count,
        "online_peer_count": online_peers,
        "direct_peer_count": direct_peers,
    })
}

fn utc_iso_now() -> String {
    // Simple RFC3339 UTC timestamp from epoch seconds without needing chrono crate
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    epoch_to_iso8601(secs)
}

pub fn epoch_to_iso8601(epoch_secs: u64) -> String {
    let days = (epoch_secs / 86_400) as i64;
    let rem = epoch_secs % 86_400;
    let hour = rem / 3600;
    let min = (rem % 3600) / 60;
    let sec = rem % 60;

    // Civil-from-days algorithm (Howard Hinnant)
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let y = (yoe as i64) + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = if m <= 2 { y + 1 } else { y };

    format!("{year:04}-{m:02}-{d:02}T{hour:02}:{min:02}:{sec:02}Z")
}

/// Collect full host + multi-volume inventory matching Python `vpsagg_agent.collect_inventory`.
pub fn collect_inventory(config: &AgentConfig) -> (Map<String, Value>, InventorySnapshot) {
    let memory = parse_proc_meminfo(&read_text("/proc/meminfo"));
    let mut disk_volumes = Vec::new();
    for (vol_name, vol_path) in &config.disk_paths {
        if let Some(usage) = query_volume_usage(vol_path) {
            let total_gb = round_n(usage.total_bytes as f64 / (1024.0 * 1024.0 * 1024.0), 3);
            if total_gb <= 0.0 {
                continue;
            }
            let avail_bytes = usage.free_bytes.min(usage.total_bytes);
            let available_gb =
                round_n(avail_bytes as f64 / (1024.0 * 1024.0 * 1024.0), 3).min(total_gb);
            disk_volumes.push(DiskVolumeSample {
                name: vol_name.clone(),
                path: vol_path.to_string_lossy().to_string(),
                total_bytes: usage.total_bytes,
                available_bytes: avail_bytes,
                total_gb,
                available_gb,
            });
        }
    }
    let root_disk = query_volume_usage(Path::new(&config.disk_path));
    let (load1, load5, load15) = parse_proc_loadavg(&read_text("/proc/loadavg"));
    let uptime_seconds = parse_proc_uptime(&read_text("/proc/uptime"));
    let overlay = tailscale_status(&config.tailscale_command);

    let mut roles: HashSet<String> = config.roles.iter().cloned().collect();
    let mut capabilities: HashSet<String> = config.capabilities.iter().cloned().collect();
    capabilities.insert("heartbeat".into());
    capabilities.insert("resource_metrics".into());
    if overlay.get("connected").and_then(Value::as_bool) == Some(true) {
        capabilities.insert("tailscale".into());
        capabilities.insert("wireguard".into());
        capabilities.insert("private_network".into());
    }
    if config.region.eq_ignore_ascii_case("CN")
        || roles.contains("ingress_only")
        || roles.contains("no_egress")
        || roles.contains("nas")
    {
        roles.remove("egress");
        roles.remove("provider");
        capabilities.remove("egress");
        capabilities.remove("provider");
    }
    if roles.contains("data") {
        roles.remove("compute");
        roles.remove("storage");
        capabilities.remove("compute");
        capabilities.remove("storage");
    }

    let mut sorted_caps: Vec<String> = capabilities.into_iter().collect();
    sorted_caps.sort();
    let filtered_roles: Vec<String> = config
        .roles
        .iter()
        .filter(|r| roles.contains(*r))
        .cloned()
        .collect();

    let cpu_cores = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(1);

    let mut hb = Map::new();
    hb.insert("cpu_cores".into(), json!(cpu_cores));
    hb.insert("cpu_name".into(), json!(cpu_name()));
    hb.insert("load1".into(), json!(load1));
    hb.insert("load5".into(), json!(load5));
    hb.insert("load15".into(), json!(load15));
    hb.insert(
        "tcp_connections".into(),
        json!(count_proc_connections(&["/proc/net/tcp", "/proc/net/tcp6"])),
    );
    hb.insert(
        "udp_connections".into(),
        json!(count_proc_connections(&["/proc/net/udp", "/proc/net/udp6"])),
    );
    hb.insert("os_name".into(), json!(os_name()));
    hb.insert("kernel_version".into(), json!(kernel_version()));
    hb.insert("architecture".into(), json!(std::env::consts::ARCH));
    hb.insert("virtualization".into(), json!(detect_virtualization()));
    hb.insert("agent_version".into(), json!(AGENT_VERSION));
    hb.insert("roles".into(), json!(filtered_roles.join(",")));
    hb.insert("capabilities".into(), json!(sorted_caps.join(",")));

    if let Some(cpu_pct) = sample_cpu_usage_pct(150) {
        hb.insert("cpu_usage_pct".into(), json!(cpu_pct));
    }
    if let Some(ref mem) = memory {
        hb.insert("memory_total_mb".into(), json!(mem.total_mb));
        hb.insert("memory_usage_pct".into(), json!(mem.usage_pct));
    }

    let disk_available_gb = if !disk_volumes.is_empty() {
        let total_b: u64 = disk_volumes.iter().map(|v| v.total_bytes).sum();
        let avail_b: u64 = disk_volumes.iter().map(|v| v.available_bytes).sum();
        let total_gb = round_n(total_b as f64 / (1024.0 * 1024.0 * 1024.0), 3);
        let used_pct = if total_b > 0 {
            round_n(
                (total_b.saturating_sub(avail_b) as f64) * 100.0 / (total_b as f64),
                2,
            )
        } else {
            0.0
        };
        hb.insert("disk_total_gb".into(), json!(total_gb));
        hb.insert("disk_used_pct".into(), json!(used_pct));
        Some(round_n(avail_b as f64 / (1024.0 * 1024.0 * 1024.0), 3))
    } else if let Some(disk) = root_disk {
        let total_gb = round_n(disk.total_bytes as f64 / (1024.0 * 1024.0 * 1024.0), 3);
        let used_pct = if disk.total_bytes > 0 {
            round_n(
                (disk.total_bytes.saturating_sub(disk.free_bytes) as f64) * 100.0
                    / (disk.total_bytes as f64),
                2,
            )
        } else {
            0.0
        };
        hb.insert("disk_total_gb".into(), json!(total_gb));
        hb.insert("disk_used_pct".into(), json!(used_pct));
        Some(round_n(
            disk.free_bytes as f64 / (1024.0 * 1024.0 * 1024.0),
            3,
        ))
    } else {
        None
    };

    if let Some(up) = uptime_seconds {
        hb.insert("uptime_seconds".into(), json!(up));
    }
    if !config.region.is_empty() {
        hb.insert("region".into(), json!(config.region));
    }
    if !config.ip_address.is_empty() {
        hb.insert("ip_address".into(), json!(config.ip_address));
    }
    if config.nominal_bandwidth_mbps > 0.0 {
        hb.insert(
            "free_bandwidth_mbps".into(),
            json!(round_n(config.nominal_bandwidth_mbps, 1)),
        );
        hb.insert("packet_loss_pct".into(), json!(0.0));
    }

    let net_bytes_total = parse_proc_net_dev_bytes(&read_text("/proc/net/dev"));
    let inv = InventorySnapshot {
        memory_available_mb: memory.map(|m| m.available_mb),
        disk_available_gb,
        disk_path: config.disk_path.to_string_lossy().to_string(),
        disk_volumes,
        local_address: local_route_address(&config.endpoint),
        tailscale: overlay,
        nominal_bandwidth_mbps: config.nominal_bandwidth_mbps,
        net_bytes_total,
    };
    (hb, inv)
}

/// Build structured `(capability_type, capability_key, payload)` records matching `vpsagg_agent.py`.
pub fn capability_records(
    heartbeat: &Map<String, Value>,
    inventory: &InventorySnapshot,
) -> Vec<(String, String, Value)> {
    let observed_at = utc_iso_now();
    let cpu_total = heartbeat
        .get("cpu_cores")
        .and_then(Value::as_f64)
        .unwrap_or(0.0);
    let cpu_used_pct = heartbeat
        .get("cpu_usage_pct")
        .and_then(Value::as_f64)
        .unwrap_or(0.0);
    let roles: HashSet<String> = heartbeat
        .get("roles")
        .and_then(Value::as_str)
        .unwrap_or("")
        .split(',')
        .map(|s| s.trim().to_ascii_lowercase())
        .filter(|s| !s.is_empty())
        .collect();
    let caps: HashSet<String> = heartbeat
        .get("capabilities")
        .and_then(Value::as_str)
        .unwrap_or("")
        .split(',')
        .map(|s| s.trim().to_ascii_lowercase())
        .filter(|s| !s.is_empty())
        .collect();

    let mut records: Vec<(String, String, Value)> = Vec::new();
    let skip_compute = roles.contains("data") || roles.contains("nas");

    if !skip_compute {
        records.push((
            "compute".into(),
            "cpu".into(),
            json!({
                "enabled": true,
                "source": "vpsaggregation-agent",
                "observed_at": observed_at,
                "capacity_value": cpu_total,
                "available_value": round_n(cpu_total * (100.0 - cpu_used_pct).max(0.0) / 100.0, 3),
                "unit": "cores",
                "attributes": {
                    "model": heartbeat.get("cpu_name").and_then(Value::as_str).unwrap_or(""),
                    "load1": heartbeat.get("load1").cloned().unwrap_or(Value::Null),
                }
            }),
        ));
    }

    records.push((
        "custom".into(),
        "agent".into(),
        json!({
            "enabled": true,
            "source": "vpsaggregation-agent",
            "observed_at": observed_at,
            "attributes": {
                "version": AGENT_VERSION,
                "os": heartbeat.get("os_name").and_then(Value::as_str).unwrap_or(""),
                "kernel": heartbeat.get("kernel_version").and_then(Value::as_str).unwrap_or(""),
                "architecture": heartbeat.get("architecture").and_then(Value::as_str).unwrap_or(""),
                "virtualization": heartbeat.get("virtualization").and_then(Value::as_str).unwrap_or(""),
            }
        }),
    ));

    if !skip_compute {
        if let (Some(mem_total), Some(mem_avail)) = (
            heartbeat.get("memory_total_mb").and_then(Value::as_f64),
            inventory.memory_available_mb,
        ) {
            records.push((
                "compute".into(),
                "memory".into(),
                json!({
                    "enabled": true,
                    "source": "vpsaggregation-agent",
                    "observed_at": observed_at,
                    "capacity_value": mem_total,
                    "available_value": mem_avail,
                    "unit": "MiB",
                    "attributes": {}
                }),
            ));
        }
    }

    if (roles.contains("storage") || roles.contains("nas")) && !inventory.disk_volumes.is_empty() {
        for vol in &inventory.disk_volumes {
            records.push((
                "storage".into(),
                vol.name.clone(),
                json!({
                    "enabled": true,
                    "source": "vpsaggregation-agent",
                    "observed_at": observed_at,
                    "capacity_value": vol.total_gb,
                    "available_value": vol.available_gb,
                    "unit": "GiB",
                    "attributes": {
                        "path": vol.path,
                        "volume": vol.name,
                    }
                }),
            ));
        }
    } else if roles.contains("storage") {
        if let (Some(disk_total), Some(disk_avail)) = (
            heartbeat.get("disk_total_gb").and_then(Value::as_f64),
            inventory.disk_available_gb,
        ) {
            records.push((
                "storage".into(),
                "root".into(),
                json!({
                    "enabled": true,
                    "source": "vpsaggregation-agent",
                    "observed_at": observed_at,
                    "capacity_value": disk_total,
                    "available_value": disk_avail,
                    "unit": "GiB",
                    "attributes": { "path": inventory.disk_path }
                }),
            ));
        }
    }

    let nominal_bw = inventory.nominal_bandwidth_mbps;
    if nominal_bw > 0.0 {
        if let Some(free_bw) = heartbeat.get("free_bandwidth_mbps").and_then(Value::as_f64) {
            let region = heartbeat
                .get("region")
                .and_then(Value::as_str)
                .unwrap_or("");
            let egress_allowed = !region.eq_ignore_ascii_case("CN")
                && !roles.contains("ingress_only")
                && !roles.contains("no_egress")
                && !roles.contains("nas");
            for kind in ["egress", "relay"] {
                let present = roles.contains(kind) || caps.contains(kind);
                if present && (kind != "egress" || egress_allowed) {
                    records.push((
                        kind.into(),
                        "bandwidth".into(),
                        json!({
                            "enabled": true,
                            "source": "vpsaggregation-agent",
                            "observed_at": observed_at,
                            "capacity_value": round_n(nominal_bw, 1),
                            "available_value": round_n(free_bw, 1),
                            "unit": "Mbps",
                            "attributes": { "egress_allowed": egress_allowed }
                        }),
                    ));
                }
            }
        }
    }

    if inventory
        .tailscale
        .get("available")
        .and_then(Value::as_bool)
        == Some(true)
    {
        let mut attrs = inventory
            .tailscale
            .as_object()
            .cloned()
            .unwrap_or_default();
        attrs.insert("local_address".into(), json!(inventory.local_address));
        records.push((
            "custom".into(),
            "tailscale".into(),
            json!({
                "enabled": inventory.tailscale.get("connected").and_then(Value::as_bool).unwrap_or(false),
                "source": "vpsaggregation-agent",
                "observed_at": observed_at,
                "capacity_value": inventory.tailscale.get("peer_count").and_then(Value::as_f64).unwrap_or(0.0),
                "available_value": inventory.tailscale.get("online_peer_count").and_then(Value::as_f64).unwrap_or(0.0),
                "unit": "peers",
                "attributes": attrs,
            }),
        ));
    }

    records
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_proc_telemetry_accurately() {
        let stat = "cpu  1000 50 300 8000 200 0 50 0 0 0\ncpu0 500 25 150 4000 100 0 25 0 0 0\n";
        assert_eq!(parse_proc_stat_cpu(stat), Some((9600, 8200)));

        let mem = "MemTotal:       16384000 kB\nMemFree:         2048000 kB\nMemAvailable:    8192000 kB\n";
        let m = parse_proc_meminfo(mem).unwrap();
        assert_eq!(m.total_mb, 16000);
        assert_eq!(m.available_mb, 8000.0);
        assert_eq!(m.usage_pct, 50.0);

        assert_eq!(parse_proc_loadavg("0.42 0.71 1.15 2/400 12345"), (0.42, 0.71, 1.15));
        assert_eq!(parse_proc_uptime("86412.75 120000.00"), Some(86412));

        let net = "Inter-|   Receive\n face |bytes packets\n    lo: 99999 10 0 0 0 0 0 0 99999\n docker0: 500 1 0 0 0 0 0 0 500\n  eth0: 1000 10 0 0 0 0 0 0 2500\n";
        assert_eq!(parse_proc_net_dev_bytes(net), 3500);
    }

    #[test]
    fn emits_multi_volume_capabilities_for_synology_nas() {
        let tmp = tempfile::tempdir().unwrap();
        let v1 = tmp.path().join("volume1");
        let v2 = tmp.path().join("volume2");
        let v3 = tmp.path().join("volume3");
        fs::create_dir_all(&v1).unwrap();
        fs::create_dir_all(&v2).unwrap();
        fs::create_dir_all(&v3).unwrap();

        let cfg = AgentConfig {
            endpoint: "http://127.0.0.1:8000/api".into(),
            node_token: "tok".into(),
            enrollment_key: String::new(),
            node_id: "fs-cn-synology-sa6400".into(),
            node_name: "sa6400".into(),
            region: "CN".into(),
            ip_address: String::new(),
            interval_seconds: 15.0,
            request_timeout_seconds: 10.0,
            capability_sync_seconds: 60.0,
            roles: vec!["nas".into(), "storage".into(), "egress".into()],
            capabilities: vec!["egress".into()],
            state_path: tmp.path().join("state.json"),
            disk_path: v1.clone(),
            disk_paths: vec![
                ("volume1".into(), v1),
                ("volume2".into(), v2),
                ("volume3".into(), v3),
            ],
            ca_file: None,
            verify_tls: true,
            allow_insecure_transport: false,
            tailscale_command: String::new(),
            nominal_bandwidth_mbps: 1000.0,
        };

        let (hb, inv) = collect_inventory(&cfg);
        // CN + nas role must strip egress/provider!
        let roles_str = hb["roles"].as_str().unwrap();
        assert!(!roles_str.contains("egress"));
        assert!(roles_str.contains("nas"));
        assert_eq!(inv.disk_volumes.len(), 3);

        let caps = capability_records(&hb, &inv);
        let storage_keys: Vec<&str> = caps
            .iter()
            .filter(|(t, _, _)| t == "storage")
            .map(|(_, k, _)| k.as_str())
            .collect();
        assert_eq!(storage_keys, vec!["volume1", "volume2", "volume3"]);
        // NAS role omits compute capabilities
        assert!(!caps.iter().any(|(t, _, _)| t == "compute"));
    }
}
