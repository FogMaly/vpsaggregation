//! Multi-volume account routing, safe filename/folder sanitization, real disk free-space
//! probing, atomic same-volume placement / Linux Btrfs FICLONE, and POSIX permissions.
//!
//! Designed for 100% behavioral parity with Python `control-plane/app/agent/library_path.py`.

use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};

use crate::error::StorageError;

pub const MAX_TARGET_FOLDER: usize = 255;
pub const MAX_FOLDER_DEPTH: usize = 8;
pub const MAX_SEGMENT: usize = 64;
pub const CAS_DIRNAME: &str = ".cas";
pub const DEFAULT_VOLUME_RESERVE_BYTES: u64 = 10 * 1024 * 1024 * 1024;

const RESERVED_WIN_NAMES: &[&str] = &[
    "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8",
    "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PlacementMode {
    Move,
    Reflink,
    Hardlink,
}

impl PlacementMode {
    pub fn parse(raw: Option<&str>) -> Self {
        match raw
            .unwrap_or("move")
            .trim()
            .to_ascii_lowercase()
            .as_str()
        {
            "reflink" => Self::Reflink,
            "hardlink" => Self::Hardlink,
            _ => Self::Move,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VolumePlacementTarget {
    pub volume_name: String,
    pub volume_root: PathBuf,
    pub staging_dir: PathBuf,
    pub account: String,
    pub target_folder: Option<String>,
    pub placement_mode: PlacementMode,
    pub file_mode: Option<u32>,
    pub dir_mode: Option<u32>,
    pub owner_ids: Option<(u32, u32)>,
}

fn has_forbidden_chars(s: &str) -> bool {
    s.chars()
        .any(|c| (c as u32) < 0x20 || (c as u32) == 0x7F || "<>:\"|?*\\".contains(c))
}

fn is_reserved_stem(segment: &str) -> bool {
    let stem = segment
        .split_once('.')
        .map(|(s, _)| s)
        .unwrap_or(segment)
        .to_ascii_uppercase();
    RESERVED_WIN_NAMES.contains(&stem.as_str())
}

fn is_valid_volume_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 64
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

fn is_valid_account_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 64
        && !name.starts_with(['.', '@', '#'])
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
}

/// Normalize a safe relative folder like `影视/2026`, rejecting traversal, hidden dot-segments,
/// Synology `@`/`#` reserved folders, Windows reserved names, and control chars.
pub fn normalize_target_folder(value: Option<&str>) -> Result<Option<String>, StorageError> {
    let Some(raw_in) = value else {
        return Ok(None);
    };
    let raw = raw_in.trim().replace('\\', "/");
    if raw.is_empty() || raw == "/" {
        return Ok(None);
    }
    if raw.starts_with('/') || raw.starts_with('~') {
        return Err(StorageError::InvalidTargetFolder(
            "target_folder must be relative".into(),
        ));
    }
    let mut segments = Vec::new();
    for part in raw.split('/') {
        let p = part.trim();
        if p.is_empty() {
            continue;
        }
        if p == "." || p == ".." {
            return Err(StorageError::InvalidTargetFolder(
                "target_folder must not contain . or ..".into(),
            ));
        }
        if p.starts_with('.') {
            return Err(StorageError::InvalidTargetFolder(
                "target_folder segment must not start with a dot".into(),
            ));
        }
        if has_forbidden_chars(p) {
            return Err(StorageError::InvalidTargetFolder(
                "target_folder contains forbidden characters".into(),
            ));
        }
        if p.starts_with('@') || p.starts_with('#') {
            return Err(StorageError::InvalidTargetFolder(
                "target_folder segment must not start with @ or #".into(),
            ));
        }
        if p.ends_with(' ') || p.ends_with('.') {
            return Err(StorageError::InvalidTargetFolder(
                "target_folder segment must not end with space or dot".into(),
            ));
        }
        if is_reserved_stem(p) {
            return Err(StorageError::InvalidTargetFolder(
                "target_folder segment is a reserved name".into(),
            ));
        }
        if p.len() > MAX_SEGMENT {
            return Err(StorageError::InvalidTargetFolder(
                "target_folder segment is too long".into(),
            ));
        }
        segments.push(p);
    }
    if segments.is_empty() {
        return Ok(None);
    }
    if segments.len() > MAX_FOLDER_DEPTH {
        return Err(StorageError::InvalidTargetFolder(
            "target_folder is too deep".into(),
        ));
    }
    let joined = segments.join("/");
    if joined.len() > MAX_TARGET_FOLDER {
        return Err(StorageError::InvalidTargetFolder(
            "target_folder is too long".into(),
        ));
    }
    Ok(Some(joined))
}

/// Sanitize a single-segment filename guaranteed never to escape `destination_dir`.
pub fn sanitize_library_filename(file_name: Option<&str>, fallback: &str) -> String {
    let raw = file_name
        .unwrap_or("")
        .replace('\\', "/")
        .rsplit('/')
        .next()
        .unwrap_or("")
        .trim()
        .to_string();
    let replaced: String = raw
        .chars()
        .map(|c| {
            if (c as u32) < 0x20 || (c as u32) == 0x7F || "<>:\"|?*\\".contains(c) {
                '_'
            } else {
                c
            }
        })
        .collect();
    let mut cleaned = replaced.trim_matches(|c| c == ' ' || c == '.').to_string();
    if cleaned.is_empty()
        || cleaned == "."
        || cleaned == ".."
        || cleaned.starts_with(['.', '@', '#'])
    {
        return fallback.to_string();
    }
    if is_reserved_stem(&cleaned) {
        cleaned = format!("_{cleaned}");
    }
    if cleaned.chars().count() > 200 {
        if let Some((stem, ext)) = cleaned.rsplit_once('.') {
            let ext_len = ext.chars().count();
            if ext_len <= 16 {
                let keep = 200usize.saturating_sub(ext_len + 1);
                let prefix: String = stem.chars().take(keep).collect();
                cleaned = format!("{prefix}.{ext}");
            } else {
                cleaned = cleaned.chars().take(200).collect();
            }
        } else {
            cleaned = cleaned.chars().take(200).collect();
        }
    }
    cleaned
}

/// Parse `volume3=/volume3/FogNAS,volume2=/volume2/FogNAS` preserving insertion order.
pub fn parse_volume_roots(raw: Option<&str>) -> Vec<(String, PathBuf)> {
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for entry in raw.unwrap_or("").split(',') {
        let item = entry.trim();
        let Some((vol, path_str)) = item.split_once('=') else {
            continue;
        };
        let vol = vol.trim();
        let path_str = path_str.trim();
        if !is_valid_volume_name(vol) || path_str.is_empty() || !seen.insert(vol.to_string()) {
            continue;
        }
        out.push((vol.to_string(), PathBuf::from(path_str)));
    }
    out
}

pub fn parse_octal_mode(raw: Option<&str>, default: u32) -> u32 {
    let Some(text) = raw else {
        return default;
    };
    let clean = text
        .trim()
        .strip_prefix("0o")
        .or_else(|| text.trim().strip_prefix("0O"))
        .unwrap_or(text.trim());
    if clean.is_empty() {
        return default;
    }
    match u32::from_str_radix(clean, 8) {
        Ok(m) if m <= 0o777 => m,
        _ => default,
    }
}

/// Resolve `uid:gid` or `user:group` into numeric POSIX IDs (Unix only).
pub fn resolve_owner_ids(raw: Option<&str>) -> Option<(u32, u32)> {
    #[cfg(unix)]
    {
        let text = raw?.trim();
        if text.is_empty() {
            return None;
        }
        let (user_part, group_part) = match text.split_once(':') {
            Some((u, g)) => (u.trim(), g.trim()),
            None => (text, ""),
        };
        let mut uid: Option<u32> = None;
        let mut gid: Option<u32> = None;
        if !user_part.is_empty() {
            if let Ok(n) = user_part.parse::<u32>() {
                uid = Some(n);
            } else {
                let c_user = std::ffi::CString::new(user_part).ok()?;
                let pw = unsafe { libc::getpwnam(c_user.as_ptr()) };
                if pw.is_null() {
                    return None;
                }
                uid = Some(unsafe { (*pw).pw_uid });
                if group_part.is_empty() {
                    gid = Some(unsafe { (*pw).pw_gid });
                }
            }
        }
        if !group_part.is_empty() {
            if let Ok(n) = group_part.parse::<u32>() {
                gid = Some(n);
            } else {
                let c_grp = std::ffi::CString::new(group_part).ok()?;
                let gr = unsafe { libc::getgrnam(c_grp.as_ptr()) };
                if gr.is_null() {
                    return None;
                }
                gid = Some(unsafe { (*gr).gr_gid });
            }
        }
        match (uid, gid) {
            (Some(u), Some(g)) => Some((u, g)),
            (Some(u), None) => Some((u, u32::MAX)),
            (None, Some(g)) => Some((u32::MAX, g)),
            (None, None) => None,
        }
    }
    #[cfg(not(unix))]
    {
        let _ = raw;
        None
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct VolumeDiskUsage {
    pub total_bytes: u64,
    pub free_bytes: u64,
    pub used_bytes: u64,
}

/// Query real available bytes (non-root `f_bavail` on Unix, free bytes available to caller on Windows).
pub fn query_volume_usage(path: &Path) -> Option<VolumeDiskUsage> {
    #[cfg(unix)]
    {
        use std::os::unix::ffi::OsStrExt;
        let probe = if path.exists() {
            path
        } else {
            path.parent()?
        };
        let c_path = std::ffi::CString::new(probe.as_os_str().as_bytes()).ok()?;
        let mut st: libc::statvfs = unsafe { std::mem::zeroed() };
        let rc = unsafe { libc::statvfs(c_path.as_ptr(), &mut st) };
        if rc != 0 {
            return None;
        }
        let frsize = st.f_frsize as u64;
        let total = (st.f_blocks as u64).saturating_mul(frsize);
        let free = (st.f_bavail as u64).saturating_mul(frsize);
        let used = total.saturating_sub((st.f_bfree as u64).saturating_mul(frsize));
        Some(VolumeDiskUsage {
            total_bytes: total,
            free_bytes: free,
            used_bytes: used,
        })
    }
    #[cfg(windows)]
    {
        use std::os::windows::ffi::OsStrExt;
        #[link(name = "kernel32")]
        extern "system" {
            fn GetDiskFreeSpaceExW(
                lp_directory_name: *const u16,
                lp_free_bytes_available_to_caller: *mut u64,
                lp_total_number_of_bytes: *mut u64,
                lp_total_number_of_free_bytes: *mut u64,
            ) -> i32;
        }
        let probe = if path.exists() {
            path
        } else {
            path.parent()?
        };
        let mut wide: Vec<u16> = probe.as_os_str().encode_wide().collect();
        wide.push(0);
        let mut avail = 0u64;
        let mut total = 0u64;
        let mut total_free = 0u64;
        let ok = unsafe {
            GetDiskFreeSpaceExW(wide.as_ptr(), &mut avail, &mut total, &mut total_free)
        };
        if ok == 0 {
            return None;
        }
        Some(VolumeDiskUsage {
            total_bytes: total,
            free_bytes: avail,
            used_bytes: total.saturating_sub(total_free),
        })
    }
}

/// Extract `(volume, account, inner_folder)` supporting both plain folders (`影视/2026`)
/// and volume-qualified paths (`volume2/FogMaly/影视/2026`).
pub fn resolve_volume_folder_routing(
    raw_target_folder: Option<&str>,
    explicit_volume: Option<&str>,
    explicit_account: Option<&str>,
    volume_names: &HashSet<String>,
    default_account: Option<&str>,
) -> Result<(Option<String>, Option<String>, Option<String>), StorageError> {
    let mut folder = normalize_target_folder(raw_target_folder)?;
    let mut volume = explicit_volume
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(ToOwned::to_owned);
    let mut account = explicit_account
        .map(str::trim)
        .filter(|s| !s.is_empty() && is_valid_account_name(s))
        .map(ToOwned::to_owned);

    if let Some(ref f) = folder {
        let parts: Vec<&str> = f.split('/').collect();
        if volume.is_none() && !parts.is_empty() && volume_names.contains(parts[0]) {
            volume = Some(parts[0].to_string());
            let mut rest = &parts[1..];
            if !rest.is_empty() && account.is_none() && is_valid_account_name(rest[0]) {
                let matches_default = default_account
                    .map(|d| d.eq_ignore_ascii_case(rest[0]))
                    .unwrap_or(true);
                if matches_default {
                    account = Some(rest[0].to_string());
                    rest = &rest[1..];
                }
            }
            folder = if rest.is_empty() {
                None
            } else {
                Some(rest.join("/"))
            };
        }
    }

    if account.is_none() {
        if let Some(def) = default_account.filter(|s| is_valid_account_name(s)) {
            account = Some(def.to_string());
        }
    }

    Ok((volume, account, folder))
}

/// Select the destination volume: explicit -> default with sufficient headroom -> most free space.
pub fn select_volume_root(
    volume_roots: &[(String, PathBuf)],
    preferred_volume: Option<&str>,
    default_volume: Option<&str>,
    required_bytes: u64,
    reserve_bytes: u64,
) -> Option<(String, PathBuf)> {
    if volume_roots.is_empty() {
        return None;
    }
    if let Some(pref) = preferred_volume {
        if let Some(found) = volume_roots.iter().find(|(n, _)| n == pref) {
            return Some(found.clone());
        }
    }

    let mut probed: Vec<(&str, &Path, u64)> = Vec::new();
    for (name, root) in volume_roots {
        let probe = if root.exists() {
            root.as_path()
        } else if let Some(parent) = root.parent() {
            parent
        } else {
            continue;
        };
        if !probe.exists() {
            continue;
        }
        let free = query_volume_usage(probe)
            .map(|u| u.free_bytes)
            .unwrap_or(0);
        probed.push((name.as_str(), root.as_path(), free));
    }

    if probed.is_empty() {
        if let Some(def) = default_volume {
            if let Some(found) = volume_roots.iter().find(|(n, _)| n == def) {
                return Some(found.clone());
            }
        }
        return Some(volume_roots[0].clone());
    }

    let needed = required_bytes.saturating_add(reserve_bytes);
    if let Some(def) = default_volume {
        if let Some((name, root, free)) = probed.iter().find(|(n, _, _)| *n == def) {
            if *free >= needed {
                return Some(((*name).to_string(), (*root).to_path_buf()));
            }
        }
    }

    probed
        .into_iter()
        .max_by_key(|(_, _, free)| *free)
        .map(|(n, r, _)| (n.to_string(), r.to_path_buf()))
}

pub(crate) fn apply_permissions(path: &Path, mode: Option<u32>, owner_ids: Option<(u32, u32)>) {
    #[cfg(unix)]
    {
        use std::os::unix::ffi::OsStrExt;
        use std::os::unix::fs::PermissionsExt;
        if let Some(m) = mode {
            let _ = fs::set_permissions(path, fs::Permissions::from_mode(m));
        }
        if let Some((uid, gid)) = owner_ids {
            if unsafe { libc::geteuid() } == 0 {
                if let Ok(c_path) = std::ffi::CString::new(path.as_os_str().as_bytes()) {
                    unsafe {
                        libc::chown(c_path.as_ptr(), uid as libc::uid_t, gid as libc::gid_t);
                    }
                }
            }
        }
    }
    #[cfg(not(unix))]
    {
        let _ = (path, mode, owner_ids);
    }
}

pub(crate) fn ensure_dirs_with_permissions(
    base_dir: &Path,
    target_dir: &Path,
    dir_mode: Option<u32>,
    owner_ids: Option<(u32, u32)>,
) -> Result<(), StorageError> {
    if !base_dir.exists() {
        fs::create_dir_all(base_dir)?;
        apply_permissions(base_dir, dir_mode, owner_ids);
    }
    let rel = target_dir
        .strip_prefix(base_dir)
        .map_err(|_| StorageError::InvalidTargetFolder("destination escaped base_dir".into()))?;
    let mut cur = base_dir.to_path_buf();
    for comp in rel.components() {
        cur.push(comp);
        let existed = cur.exists();
        if !existed {
            fs::create_dir(&cur)?;
            apply_permissions(&cur, dir_mode, owner_ids);
        }
    }
    Ok(())
}

/// Deduplicate colliding filenames (`movie.mkv` -> `movie (1).mkv`).
pub(crate) fn unique_destination_path(dest_dir: &Path, clean_name: &str) -> PathBuf {
    let first = dest_dir.join(clean_name);
    if !first.exists() {
        return first;
    }
    let (stem, ext) = match clean_name.rsplit_once('.') {
        Some((s, e)) if !s.is_empty() && e.len() <= 16 => (s, Some(e)),
        _ => (clean_name, None),
    };
    for idx in 1..10_000u32 {
        let candidate = match ext {
            Some(e) => dest_dir.join(format!("{stem} ({idx}).{e}")),
            None => dest_dir.join(format!("{stem} ({idx})")),
        };
        if !candidate.exists() {
            return candidate;
        }
    }
    dest_dir.join(format!(
        "{clean_name}.{}",
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or(0)
    ))
}

#[cfg(target_os = "linux")]
fn try_btrfs_reflink(source: &Path, destination: &Path) -> bool {
    use std::os::unix::io::AsRawFd;
    const FICLONE: libc::c_ulong = 0x4004_9409;
    let Ok(src) = fs::File::open(source) else {
        return false;
    };
    let Ok(dst) = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(destination)
    else {
        return false;
    };
    let rc = unsafe { libc::ioctl(dst.as_raw_fd(), FICLONE as _, src.as_raw_fd()) };
    if rc == 0 {
        true
    } else {
        drop(dst);
        let _ = fs::remove_file(destination);
        false
    }
}

#[cfg(not(target_os = "linux"))]
fn try_btrfs_reflink(_source: &Path, _destination: &Path) -> bool {
    false
}

/// Place a verified staging file into `<volume_root>/<account>/<target_folder>/<file_name>`.
pub fn file_into_account_volume(
    source_path: &Path,
    target: &VolumePlacementTarget,
    raw_file_name: &str,
) -> Result<PathBuf, StorageError> {
    if !is_valid_account_name(&target.account) {
        return Err(StorageError::InvalidVolume(
            "invalid account name for placement".into(),
        ));
    }
    let clean_name = sanitize_library_filename(Some(raw_file_name), "file.bin");
    let account_root = target.volume_root.join(&target.account);
    let dest_dir = match &target.target_folder {
        Some(folder) => {
            let norm = normalize_target_folder(Some(folder))?;
            match norm {
                Some(f) => account_root.join(f),
                None => account_root.clone(),
            }
        }
        None => account_root.clone(),
    };

    ensure_dirs_with_permissions(&target.volume_root, &dest_dir, target.dir_mode, target.owner_ids)?;
    let dest_path = unique_destination_path(&dest_dir, &clean_name);

    match target.placement_mode {
        PlacementMode::Reflink => {
            if !try_btrfs_reflink(source_path, &dest_path) {
                fs::rename(source_path, &dest_path)?;
            }
        }
        PlacementMode::Hardlink => {
            if fs::hard_link(source_path, &dest_path).is_err() {
                fs::rename(source_path, &dest_path)?;
            }
        }
        PlacementMode::Move => {
            fs::rename(source_path, &dest_path)?;
        }
    }

    apply_permissions(&dest_path, target.file_mode, target.owner_ids);
    Ok(dest_path)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_target_folders_and_filenames() {
        assert_eq!(
            normalize_target_folder(Some("影视\\2026/4K")).unwrap(),
            Some("影视/2026/4K".into())
        );
        assert!(normalize_target_folder(Some("../secret")).is_err());
        assert!(normalize_target_folder(Some(".cas/hidden")).is_err());
        assert!(normalize_target_folder(Some("@eaDir/foo")).is_err());
        assert!(normalize_target_folder(Some("CON/file")).is_err());

        assert_eq!(sanitize_library_filename(Some("CON.txt"), "x.bin"), "_CON.txt");
        assert_eq!(
            sanitize_library_filename(Some("../../bad:file?.mkv"), "x.bin"),
            "bad_file_.mkv"
        );
    }

    #[test]
    fn routes_volume_account_and_inner_folder() {
        let vols: HashSet<String> = ["volume1", "volume2", "volume3"]
            .into_iter()
            .map(String::from)
            .collect();
        let (v, a, f) = resolve_volume_folder_routing(
            Some("volume2/FogMaly/照片/日本"),
            None,
            None,
            &vols,
            Some("FogMaly"),
        )
        .unwrap();
        assert_eq!(v.as_deref(), Some("volume2"));
        assert_eq!(a.as_deref(), Some("FogMaly"));
        assert_eq!(f.as_deref(), Some("照片/日本"));
    }

    #[test]
    fn places_and_deduplicates_files_on_same_volume() {
        let tmp = tempfile::tempdir().unwrap();
        let vol_root = tmp.path().join("volume3_fognas");
        let cas = vol_root.join(CAS_DIRNAME);
        fs::create_dir_all(&cas).unwrap();

        let src1 = cas.join("sha256_aaa.bin");
        fs::write(&src1, b"first-copy").unwrap();
        let target = VolumePlacementTarget {
            volume_name: "volume3".into(),
            volume_root: vol_root.clone(),
            staging_dir: cas.clone(),
            account: "FogMaly".into(),
            target_folder: Some("备份/2026".into()),
            placement_mode: PlacementMode::Move,
            file_mode: Some(0o664),
            dir_mode: Some(0o775),
            owner_ids: None,
        };
        let p1 = file_into_account_volume(&src1, &target, "demo.mp4").unwrap();
        assert_eq!(p1, vol_root.join("FogMaly/备份/2026/demo.mp4"));
        assert!(!src1.exists(), "move mode must remove .cas source");

        let src2 = cas.join("sha256_bbb.bin");
        fs::write(&src2, b"second-copy").unwrap();
        let p2 = file_into_account_volume(&src2, &target, "demo.mp4").unwrap();
        assert_eq!(p2, vol_root.join("FogMaly/备份/2026/demo (1).mp4"));
    }
}
