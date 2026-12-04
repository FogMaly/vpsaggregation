//! Keep the control plane's landing records honest.
//!
//! Upload dedup answers "already on the NAS" from `file_landings`. A file the user later moved,
//! deleted or edited in DSM would otherwise keep that answer forever, and a re-upload of it would
//! be skipped while the NAS no longer holds the bytes. This pass stats every recorded landing on
//! this device and reports the ones that are gone so the control plane forgets them.

use std::io::ErrorKind;
use std::path::{Component, Path, PathBuf};

use fognas_proto::schema::{RelayV2LandingAuditItem, RelayV2LandingMissing};

use crate::control::ControlClient;

pub const AUDIT_PAGE: usize = 500;
/// A page where most files look gone usually means an unmounted volume or a permissions
/// change, not a user deleting them; refuse to prune on such evidence.
const MAX_MISSING_RATIO: f64 = 0.5;
const MIN_ITEMS_FOR_RATIO_GUARD: usize = 20;

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct AuditSummary {
    pub checked: usize,
    pub missing: usize,
    pub unknown: usize,
    pub removed: u64,
    /// The pass stopped early because a page looked like a mount problem.
    pub aborted: bool,
    /// The control plane does not offer the audit routes.
    pub unsupported: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LandingState {
    Present,
    Missing,
    SizeChanged,
    /// Could not tell (permission error, volume not mounted, ...): never reported.
    Unknown,
}

/// The volume a path lives on (`/volume3` for `/volume3/FogNAS/x.jpg`, `C:\Users` on Windows).
fn mount_root(path: &Path) -> Option<PathBuf> {
    let mut root = PathBuf::new();
    for comp in path.components() {
        match comp {
            Component::Prefix(_) | Component::RootDir => root.push(comp),
            Component::Normal(_) if root.has_root() => {
                root.push(comp);
                return Some(root);
            }
            _ => return None,
        }
    }
    None
}

pub fn classify_landing(stored_path: &str, size_bytes: u64) -> LandingState {
    let path = Path::new(stored_path);
    match std::fs::metadata(path) {
        Ok(meta) if meta.is_file() && meta.len() == size_bytes => LandingState::Present,
        Ok(meta) if meta.is_file() => LandingState::SizeChanged,
        Ok(_) => LandingState::Missing,
        Err(err) if err.kind() == ErrorKind::NotFound => {
            // A missing volume root is a mount problem, not a deleted file.
            match mount_root(path) {
                Some(root) if root.is_dir() => LandingState::Missing,
                _ => LandingState::Unknown,
            }
        }
        Err(_) => LandingState::Unknown,
    }
}

/// Classify one page; `None` when the page looks like a mount/permission problem.
pub fn audit_page(items: &[RelayV2LandingAuditItem]) -> (Option<Vec<RelayV2LandingMissing>>, usize) {
    let mut gone = Vec::new();
    let mut unknown = 0usize;
    // Only "not found" can come from an unmounted (e.g. locked encrypted) shared folder;
    // a file with the wrong size was really there and is not counted against the guard.
    let mut not_found = 0usize;
    for item in items {
        let reason = match classify_landing(&item.stored_path, item.size_bytes) {
            LandingState::Present => continue,
            LandingState::Unknown => {
                unknown += 1;
                continue;
            }
            LandingState::Missing => {
                not_found += 1;
                "missing"
            }
            LandingState::SizeChanged => "size_changed",
        };
        gone.push(RelayV2LandingMissing { landing_id: item.landing_id.clone(), reason: reason.into() });
    }
    if items.len() >= MIN_ITEMS_FOR_RATIO_GUARD && (not_found as f64) > (items.len() as f64) * MAX_MISSING_RATIO {
        return (None, unknown);
    }
    (Some(gone), unknown)
}

/// One full pass over this device's recorded landings.
pub async fn run_landing_audit(control: &ControlClient, node_id: &str) -> anyhow::Result<AuditSummary> {
    let mut summary = AuditSummary::default();
    let mut after_id = 0i64;
    loop {
        let Some(page) = control.list_relay_v2_landings_for_audit(node_id, after_id, AUDIT_PAGE).await? else {
            summary.unsupported = true;
            return Ok(summary);
        };
        if page.items.is_empty() {
            return Ok(summary);
        }
        let items = page.items;
        let next = page.next_after_id.unwrap_or_else(|| items.last().map(|i| i.id).unwrap_or(after_id));
        let checked = items.len();
        let (gone, unknown) = tokio::task::spawn_blocking(move || audit_page(&items)).await?;
        summary.checked += checked;
        summary.unknown += unknown;
        let Some(gone) = gone else {
            tracing::warn!(after_id, checked, "landing audit: most files on this page look gone; assuming a mount problem and stopping");
            summary.aborted = true;
            return Ok(summary);
        };
        if !gone.is_empty() {
            summary.missing += gone.len();
            summary.removed += control.report_relay_v2_missing_landings(node_id, &gone).await?;
        }
        if next <= after_id {
            return Ok(summary);
        }
        after_id = next;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn item(id: i64, path: &Path, size: u64) -> RelayV2LandingAuditItem {
        RelayV2LandingAuditItem {
            id,
            landing_id: format!("lnd_{id}"),
            stored_path: path.to_string_lossy().to_string(),
            size_bytes: size,
        }
    }

    #[test]
    fn classifies_present_missing_and_changed_files() {
        let tmp = tempfile::tempdir().unwrap();
        let present = tmp.path().join("a.jpg");
        std::fs::write(&present, b"12345").unwrap();
        assert_eq!(classify_landing(present.to_str().unwrap(), 5), LandingState::Present);
        assert_eq!(classify_landing(present.to_str().unwrap(), 9), LandingState::SizeChanged);
        let gone = tmp.path().join("moved-away.jpg");
        assert_eq!(classify_landing(gone.to_str().unwrap(), 5), LandingState::Missing);
        assert_eq!(classify_landing(tmp.path().to_str().unwrap(), 5), LandingState::Missing);
    }

    #[cfg(unix)]
    #[test]
    fn unmounted_volume_is_unknown_not_missing() {
        assert_eq!(
            classify_landing("/fognas-no-such-volume-xyz/FogNAS/a.jpg", 5),
            LandingState::Unknown
        );
    }

    #[test]
    fn page_mostly_gone_is_treated_as_a_mount_problem() {
        let tmp = tempfile::tempdir().unwrap();
        let mut items = Vec::new();
        for i in 0..30 {
            let path = tmp.path().join(format!("f{i}"));
            if i < 5 {
                std::fs::write(&path, b"x").unwrap();
            }
            items.push(item(i, &path, 1));
        }
        let (gone, _) = audit_page(&items);
        assert!(gone.is_none(), "25 of 30 missing must not be reported");

        // Many size mismatches (old bundle landings) are real evidence and still reported.
        let mut changed = Vec::new();
        for i in 0..30 {
            let path = tmp.path().join(format!("c{i}"));
            std::fs::write(&path, b"x").unwrap();
            changed.push(item(i, &path, 2));
        }
        assert_eq!(audit_page(&changed).0.map(|g| g.len()), Some(30));

        // A few genuinely moved files are reported with their reason.
        let mut few = Vec::new();
        for i in 0..30 {
            let path = tmp.path().join(format!("g{i}"));
            if i != 3 {
                std::fs::write(&path, if i == 7 { b"xx".as_slice() } else { b"x".as_slice() }).unwrap();
            }
            few.push(item(i, &path, 1));
        }
        let (gone, unknown) = audit_page(&few);
        let gone = gone.unwrap();
        assert_eq!(unknown, 0);
        assert_eq!(
            gone,
            vec![
                RelayV2LandingMissing { landing_id: "lnd_3".into(), reason: "missing".into() },
                RelayV2LandingMissing { landing_id: "lnd_7".into(), reason: "size_changed".into() },
            ]
        );
    }
}
