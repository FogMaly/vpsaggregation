//! Streaming FGMB v1 Micro-Bundle unpacker directly into multi-volume account hierarchy.

use std::fs::{self, File};
use std::io::{BufReader, Read};
use std::path::{Path, PathBuf};

use fognas_proto::bundle::{is_fgmb_magic, BundleReader};

use crate::error::StorageError;
use crate::volume::{
    apply_permissions, ensure_dirs_with_permissions, normalize_target_folder,
    sanitize_library_filename, unique_destination_path, VolumePlacementTarget,
};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UnpackedFileRecord {
    pub rel_path: String,
    pub landed_path: PathBuf,
    pub size_bytes: u64,
    pub sha256_prefixed: String,
    pub blake3_hex: String,
}

/// Peek the first 8 bytes of a file to check whether it is an FGMB v1 Micro-Bundle.
pub fn file_is_fgmb_bundle(path: &Path) -> Result<bool, StorageError> {
    let mut f = File::open(path)?;
    let mut prefix = [0u8; 8];
    let n = f.read(&mut prefix)?;
    Ok(is_fgmb_magic(&prefix[..n]))
}

/// Stream-unpack a verified FGMB v1 bundle into `<volume_root>/<account>/<target_folder>/<rel_path>`,
/// setting DSM-readable permissions/ownership and removing the temporary bundle blob on success.
pub fn unpack_fgmb_into_volume(
    bundle_path: &Path,
    target: &VolumePlacementTarget,
    remove_bundle_on_success: bool,
) -> Result<Vec<UnpackedFileRecord>, StorageError> {
    let file = File::open(bundle_path)?;
    let mut reader = BundleReader::open(BufReader::with_capacity(256 * 1024, file))?;

    let account_root = target.volume_root.join(&target.account);
    let base_dest = match &target.target_folder {
        Some(f) => match normalize_target_folder(Some(f))? {
            Some(clean) => account_root.join(clean),
            None => account_root.clone(),
        },
        None => account_root.clone(),
    };
    ensure_dirs_with_permissions(&target.volume_root, &base_dest, target.dir_mode, target.owner_ids)?;

    let mut landed = Vec::new();
    let mut idx = 0usize;
    while let Some((meta, raw_bytes)) = reader.next_entry()? {
        idx += 1;
        let (sub_dir, raw_name) = match meta.rel_path.rsplit_once('/') {
            Some((dir, name)) => (normalize_target_folder(Some(dir))?, name),
            None => (None, meta.rel_path.as_str()),
        };
        let clean_name = sanitize_library_filename(Some(raw_name), &format!("item_{idx}.bin"));
        let entry_dir = match sub_dir {
            Some(d) => base_dest.join(d),
            None => base_dest.clone(),
        };
        ensure_dirs_with_permissions(&target.volume_root, &entry_dir, target.dir_mode, target.owner_ids)?;

        let final_path = unique_destination_path(&entry_dir, &clean_name);
        let tmp_name = format!(
            ".fognas-unpack-{}-{idx}.tmp",
            std::process::id()
        );
        let tmp_path = entry_dir.join(tmp_name);
        fs::write(&tmp_path, &raw_bytes)?;
        apply_permissions(&tmp_path, target.file_mode, target.owner_ids);
        fs::rename(&tmp_path, &final_path)?;

        landed.push(UnpackedFileRecord {
            rel_path: meta.rel_path,
            landed_path: final_path,
            size_bytes: meta.raw_len,
            sha256_prefixed: format!("sha256:{}", hex::encode(meta.sha256)),
            blake3_hex: hex::encode(meta.blake3),
        });
    }

    drop(reader);
    if remove_bundle_on_success {
        let _ = fs::remove_file(bundle_path);
    }
    Ok(landed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::volume::{PlacementMode, CAS_DIRNAME};
    use fognas_proto::bundle::BundleWriter;

    #[test]
    fn unpacks_fgmb_bundle_directly_into_account_volume_hierarchy() {
        let tmp = tempfile::tempdir().unwrap();
        let vol_root = tmp.path().join("volume2_fognas");
        let cas = vol_root.join(CAS_DIRNAME);
        fs::create_dir_all(&cas).unwrap();

        let bundle_path = cas.join("__fognas_bundle_test.fgmb");
        {
            let f = File::create(&bundle_path).unwrap();
            let mut writer = BundleWriter::new(f, 2).unwrap();
            writer
                .write_entry("docs/readme.md", 1_700_000_000, b"# FogNAS\n".repeat(100).as_slice())
                .unwrap();
            writer
                .write_entry("photos/trip/01.jpg", 1_700_000_010, &[0xFF, 0xD8, 0xFF, 0xE0, 1, 2, 3])
                .unwrap();
            writer.finish().unwrap();
        }

        assert!(file_is_fgmb_bundle(&bundle_path).unwrap());

        let target = VolumePlacementTarget {
            volume_name: "volume2".into(),
            volume_root: vol_root.clone(),
            staging_dir: cas,
            account: "FogMaly".into(),
            target_folder: Some("工作归档".into()),
            placement_mode: PlacementMode::Move,
            file_mode: Some(0o664),
            dir_mode: Some(0o775),
            owner_ids: None,
        };

        let files = unpack_fgmb_into_volume(&bundle_path, &target, true).unwrap();
        assert_eq!(files.len(), 2);
        assert!(!bundle_path.exists());
        assert_eq!(
            files[0].landed_path,
            vol_root.join("FogMaly/工作归档/docs/readme.md")
        );
        assert_eq!(
            fs::read(&files[0].landed_path).unwrap(),
            b"# FogNAS\n".repeat(100)
        );
        assert_eq!(
            files[1].landed_path,
            vol_root.join("FogMaly/工作归档/photos/trip/01.jpg")
        );
    }
}
