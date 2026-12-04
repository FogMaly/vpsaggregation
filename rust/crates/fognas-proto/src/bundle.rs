//! FGMB v1 — FogNAS Micro-Bundle zero-seek streaming packer/unpacker and
//! directory-affinity small-file bundle partitioner.

use std::collections::BTreeMap;
use std::io::{Read, Write};

use crate::error::ProtoError;
use crate::hash::DualHasher;

pub const FGMB_MAGIC: [u8; 4] = *b"FGMB";
pub const FGMB_END_MAGIC: [u8; 4] = *b"BMGF";
pub const FGMB_VERSION: u16 = 1;
pub const FGMB_HEADER_LEN: usize = 16;
pub const FGMB_TRAILER_LEN: usize = 48; // 4 + 8 + 32 + 4

pub const ENTRY_FLAG_RAW: u16 = 0;
pub const ENTRY_FLAG_LZ4: u16 = 1;

pub const MAX_ENTRY_PATH_LEN: usize = 1024;
pub const MAX_SINGLE_ENTRY_BYTES: u64 = 128 * 1024 * 1024;
pub const DEFAULT_SMALL_FILE_THRESHOLD: u64 = 2 * 1024 * 1024;
pub const DEFAULT_TARGET_BUNDLE_BYTES: u64 = 24 * 1024 * 1024;

/// Already-compressed file extensions where attempting compression wastes CPU.
const PRECOMPRESSED_EXTENSIONS: &[&str] = &[
    "jpg", "jpeg", "png", "webp", "heic", "heif", "avif", "gif", "mp4", "m4v", "mkv", "mov",
    "avi", "webm", "mp3", "aac", "m4a", "ogg", "opus", "flac", "zip", "7z", "rar", "gz", "tgz",
    "bz2", "xz", "zst", "lz4", "pdf", "woff", "woff2", "apk", "dmg", "iso",
];

pub fn is_fgmb_magic(prefix: &[u8]) -> bool {
    prefix.len() >= 6
        && prefix[..4] == FGMB_MAGIC
        && u16::from_le_bytes([prefix[4], prefix[5]]) == FGMB_VERSION
}

pub fn is_fgmb_filename(file_name: &str) -> bool {
    let lower = file_name.trim().to_ascii_lowercase();
    lower.starts_with("__fognas_bundle_") && lower.ends_with(".fgmb")
}

/// Fast O(1) extension check to skip compression on already-compressed media/archives.
pub fn is_likely_compressible(rel_path: &str, size_bytes: usize) -> bool {
    if size_bytes < 512 {
        return false;
    }
    if let Some(ext) = rel_path.rsplit('.').next() {
        if rel_path.contains('.') {
            let lower = ext.to_ascii_lowercase();
            if PRECOMPRESSED_EXTENSIONS.contains(&lower.as_str()) {
                return false;
            }
        }
    }
    true
}

/// Validate and normalize a bundle entry relative POSIX path (forbidding traversal,
/// absolute roots, dot-prefixed hidden segments, and Synology `@`/`#` reserved names).
pub fn validate_bundle_rel_path(raw: &str) -> Result<String, ProtoError> {
    let replaced = raw.trim().replace('\\', "/");
    if replaced.is_empty()
        || replaced.starts_with('/')
        || replaced.starts_with('~')
        || replaced.len() > MAX_ENTRY_PATH_LEN
    {
        return Err(ProtoError::UnsafePath(raw.to_string()));
    }
    let mut parts = Vec::new();
    for seg in replaced.split('/') {
        let s = seg.trim();
        if s.is_empty() {
            continue;
        }
        if s == "."
            || s == ".."
            || s.starts_with('.')
            || s.starts_with('@')
            || s.starts_with('#')
            || s.ends_with(' ')
            || s.ends_with('.')
            || s.chars()
                .any(|c| (c as u32) < 0x20 || (c as u32) == 0x7F || "<>:\"|?*\\".contains(c))
        {
            return Err(ProtoError::UnsafePath(raw.to_string()));
        }
        parts.push(s);
    }
    if parts.is_empty() || parts.len() > 12 {
        return Err(ProtoError::UnsafePath(raw.to_string()));
    }
    let normalized = parts.join("/");
    if normalized.len() > MAX_ENTRY_PATH_LEN {
        return Err(ProtoError::UnsafePath(raw.to_string()));
    }
    Ok(normalized)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BundleEntryMeta {
    pub rel_path: String,
    pub raw_len: u64,
    pub wire_len: u64,
    pub compressed: bool,
    pub mtime_unix: i64,
    pub blake3: [u8; 32],
    pub sha256: [u8; 32],
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BundleFinishSummary {
    pub entry_count: u32,
    pub total_raw_bytes: u64,
    pub total_wire_bytes: u64,
    pub bundle_blake3_hex: String,
    pub bundle_sha256_prefixed: String,
}

/// Streaming zero-seek FGMB v1 writer.
pub struct BundleWriter<W: Write> {
    inner: W,
    expected_entries: u32,
    written_entries: u32,
    total_raw_bytes: u64,
    total_wire_bytes: u64,
    stream_blake3: blake3::Hasher,
    wire_dual: DualHasher,
}

impl<W: Write> BundleWriter<W> {
    pub fn new(mut inner: W, entry_count: u32) -> Result<Self, ProtoError> {
        let mut header = [0u8; FGMB_HEADER_LEN];
        header[0..4].copy_from_slice(&FGMB_MAGIC);
        header[4..6].copy_from_slice(&FGMB_VERSION.to_le_bytes());
        header[6..8].copy_from_slice(&0u16.to_le_bytes());
        header[8..12].copy_from_slice(&entry_count.to_le_bytes());
        header[12..16].copy_from_slice(&0u32.to_le_bytes());

        inner.write_all(&header)?;
        let mut stream_blake3 = blake3::Hasher::new();
        stream_blake3.update(&header);
        let mut wire_dual = DualHasher::new();
        wire_dual.update(&header);

        Ok(Self {
            inner,
            expected_entries: entry_count,
            written_entries: 0,
            total_raw_bytes: 0,
            total_wire_bytes: FGMB_HEADER_LEN as u64,
            stream_blake3,
            wire_dual,
        })
    }

    fn write_hashed(&mut self, bytes: &[u8]) -> Result<(), ProtoError> {
        self.inner.write_all(bytes)?;
        self.stream_blake3.update(bytes);
        self.wire_dual.update(bytes);
        self.total_wire_bytes += bytes.len() as u64;
        Ok(())
    }

    /// Append one file entry. Automatically uses LZ4 only when compressible AND ratio < 0.88.
    pub fn write_entry(
        &mut self,
        rel_path: &str,
        mtime_unix: i64,
        raw_bytes: &[u8],
    ) -> Result<BundleEntryMeta, ProtoError> {
        if self.written_entries >= self.expected_entries {
            return Err(ProtoError::BundleFormat(
                "entry count exceeds declared header count".into(),
            ));
        }
        let clean_path = validate_bundle_rel_path(rel_path)?;
        let path_bytes = clean_path.as_bytes();
        let digest = DualHasher::hash_bytes(raw_bytes);

        let (flags, wire_payload): (u16, std::borrow::Cow<'_, [u8]>) =
            if is_likely_compressible(&clean_path, raw_bytes.len()) {
                let compressed = lz4_flex::block::compress_prepend_size(raw_bytes);
                if (compressed.len() as f64) < (raw_bytes.len() as f64) * 0.88 {
                    (ENTRY_FLAG_LZ4, std::borrow::Cow::Owned(compressed))
                } else {
                    (ENTRY_FLAG_RAW, std::borrow::Cow::Borrowed(raw_bytes))
                }
            } else {
                (ENTRY_FLAG_RAW, std::borrow::Cow::Borrowed(raw_bytes))
            };

        let raw_len = raw_bytes.len() as u64;
        let wire_len = wire_payload.len() as u64;

        let mut entry_hdr = Vec::with_capacity(92 + path_bytes.len());
        entry_hdr.extend_from_slice(&(path_bytes.len() as u16).to_le_bytes());
        entry_hdr.extend_from_slice(&flags.to_le_bytes());
        entry_hdr.extend_from_slice(&raw_len.to_le_bytes());
        entry_hdr.extend_from_slice(&wire_len.to_le_bytes());
        entry_hdr.extend_from_slice(&mtime_unix.to_le_bytes());
        entry_hdr.extend_from_slice(&digest.blake3_bytes);
        entry_hdr.extend_from_slice(&digest.sha256_bytes);
        entry_hdr.extend_from_slice(path_bytes);

        self.write_hashed(&entry_hdr)?;
        self.write_hashed(&wire_payload)?;

        self.written_entries += 1;
        self.total_raw_bytes = self.total_raw_bytes.saturating_add(raw_len);

        Ok(BundleEntryMeta {
            rel_path: clean_path,
            raw_len,
            wire_len,
            compressed: flags == ENTRY_FLAG_LZ4,
            mtime_unix,
            blake3: digest.blake3_bytes,
            sha256: digest.sha256_bytes,
        })
    }

    pub fn finish(mut self) -> Result<(W, BundleFinishSummary), ProtoError> {
        if self.written_entries != self.expected_entries {
            return Err(ProtoError::BundleFormat(format!(
                "declared {} entries but wrote {}",
                self.expected_entries, self.written_entries
            )));
        }
        let content_b3 = self.stream_blake3.finalize();
        let mut trailer = [0u8; FGMB_TRAILER_LEN];
        trailer[0..4].copy_from_slice(&self.written_entries.to_le_bytes());
        trailer[4..12].copy_from_slice(&self.total_raw_bytes.to_le_bytes());
        trailer[12..44].copy_from_slice(content_b3.as_bytes());
        trailer[44..48].copy_from_slice(&FGMB_END_MAGIC);

        self.inner.write_all(&trailer)?;
        self.wire_dual.update(&trailer);
        self.total_wire_bytes += FGMB_TRAILER_LEN as u64;
        self.inner.flush()?;

        let wire_digest = self.wire_dual.finalize();
        let summary = BundleFinishSummary {
            entry_count: self.written_entries,
            total_raw_bytes: self.total_raw_bytes,
            total_wire_bytes: self.total_wire_bytes,
            bundle_blake3_hex: hex::encode(content_b3.as_bytes()),
            bundle_sha256_prefixed: wire_digest.sha256_prefixed,
        };
        Ok((self.inner, summary))
    }
}

/// Streaming zero-seek FGMB v1 decoder verifying every entry's BLAKE3+SHA-256 and final trailer.
pub struct BundleReader<R: Read> {
    inner: R,
    declared_entries: u32,
    read_entries: u32,
    total_raw_bytes: u64,
    stream_blake3: blake3::Hasher,
}

impl<R: Read> BundleReader<R> {
    pub fn open(mut inner: R) -> Result<Self, ProtoError> {
        let mut header = [0u8; FGMB_HEADER_LEN];
        inner.read_exact(&mut header)?;
        if header[0..4] != FGMB_MAGIC {
            return Err(ProtoError::BundleFormat("missing FGMB magic".into()));
        }
        let version = u16::from_le_bytes([header[4], header[5]]);
        if version != FGMB_VERSION {
            return Err(ProtoError::BundleFormat(format!(
                "unsupported FGMB version {version}"
            )));
        }
        let declared_entries = u32::from_le_bytes([header[8], header[9], header[10], header[11]]);
        let mut stream_blake3 = blake3::Hasher::new();
        stream_blake3.update(&header);
        Ok(Self {
            inner,
            declared_entries,
            read_entries: 0,
            total_raw_bytes: 0,
            stream_blake3,
        })
    }

    pub fn declared_entries(&self) -> u32 {
        self.declared_entries
    }

    fn read_hashed(&mut self, buf: &mut [u8]) -> Result<(), ProtoError> {
        self.inner.read_exact(buf)?;
        self.stream_blake3.update(buf);
        Ok(())
    }

    /// Read and cryptographically verify the next entry. Returns `Ok(None)` when all entries are read
    /// AND the final trailer passes integrity verification.
    pub fn next_entry(&mut self) -> Result<Option<(BundleEntryMeta, Vec<u8>)>, ProtoError> {
        if self.read_entries == self.declared_entries {
            self.verify_trailer()?;
            return Ok(None);
        }

        let mut fixed = [0u8; 92];
        self.read_hashed(&mut fixed)?;
        let path_len = u16::from_le_bytes([fixed[0], fixed[1]]) as usize;
        let flags = u16::from_le_bytes([fixed[2], fixed[3]]);
        let raw_len = u64::from_le_bytes(fixed[4..12].try_into().unwrap());
        let wire_len = u64::from_le_bytes(fixed[12..20].try_into().unwrap());
        let mtime_unix = i64::from_le_bytes(fixed[20..28].try_into().unwrap());
        let mut expected_b3 = [0u8; 32];
        expected_b3.copy_from_slice(&fixed[28..60]);
        let mut expected_sha = [0u8; 32];
        expected_sha.copy_from_slice(&fixed[60..92]);

        if path_len == 0 || path_len > MAX_ENTRY_PATH_LEN {
            return Err(ProtoError::BundleFormat("invalid entry path length".into()));
        }
        if raw_len > MAX_SINGLE_ENTRY_BYTES || wire_len > MAX_SINGLE_ENTRY_BYTES + 1024 * 1024 {
            return Err(ProtoError::BundleFormat("entry exceeds size limit".into()));
        }

        let mut path_buf = vec![0u8; path_len];
        self.read_hashed(&mut path_buf)?;
        let raw_path = String::from_utf8(path_buf)
            .map_err(|_| ProtoError::BundleFormat("entry path is not valid UTF-8".into()))?;
        let clean_path = validate_bundle_rel_path(&raw_path)?;

        let mut wire_buf = vec![0u8; wire_len as usize];
        self.read_hashed(&mut wire_buf)?;

        let raw_bytes = match flags {
            ENTRY_FLAG_RAW => {
                if wire_len != raw_len {
                    return Err(ProtoError::BundleFormat(
                        "raw entry wire_len != raw_len".into(),
                    ));
                }
                wire_buf
            }
            ENTRY_FLAG_LZ4 => {
                let decompressed =
                    lz4_flex::block::decompress_size_prepended(&wire_buf).map_err(|e| {
                        ProtoError::BundleIntegrity(format!("LZ4 decode failed for {clean_path}: {e}"))
                    })?;
                if decompressed.len() as u64 != raw_len {
                    return Err(ProtoError::BundleIntegrity(format!(
                        "decompressed size mismatch for {clean_path}"
                    )));
                }
                decompressed
            }
            other => {
                return Err(ProtoError::BundleFormat(format!(
                    "unsupported entry codec flags {other}"
                )));
            }
        };

        let actual = DualHasher::hash_bytes(&raw_bytes);
        if actual.blake3_bytes != expected_b3 || actual.sha256_bytes != expected_sha {
            return Err(ProtoError::BundleIntegrity(format!(
                "digest mismatch for entry {clean_path}"
            )));
        }

        self.read_entries += 1;
        self.total_raw_bytes = self.total_raw_bytes.saturating_add(raw_len);
        Ok(Some((
            BundleEntryMeta {
                rel_path: clean_path,
                raw_len,
                wire_len,
                compressed: flags == ENTRY_FLAG_LZ4,
                mtime_unix,
                blake3: expected_b3,
                sha256: expected_sha,
            },
            raw_bytes,
        )))
    }

    fn verify_trailer(&mut self) -> Result<(), ProtoError> {
        let mut trailer = [0u8; FGMB_TRAILER_LEN];
        self.inner.read_exact(&mut trailer)?;
        let total_entries = u32::from_le_bytes(trailer[0..4].try_into().unwrap());
        let total_raw = u64::from_le_bytes(trailer[4..12].try_into().unwrap());
        let expected_b3 = &trailer[12..44];
        let end_magic = &trailer[44..48];

        if end_magic != FGMB_END_MAGIC {
            return Err(ProtoError::BundleFormat("missing BMGF end magic".into()));
        }
        if total_entries != self.declared_entries || total_raw != self.total_raw_bytes {
            return Err(ProtoError::BundleIntegrity(
                "trailer count or total byte length mismatch".into(),
            ));
        }
        let actual_b3 = self.stream_blake3.clone().finalize();
        if actual_b3.as_bytes() != expected_b3 {
            return Err(ProtoError::BundleIntegrity(
                "bundle trailer BLAKE3 verification failed".into(),
            ));
        }
        Ok(())
    }
}

/// Input descriptor for smart directory-affinity micro-bundle packing.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BundleCandidate {
    pub id: String,
    pub rel_path: String,
    pub size_bytes: u64,
    pub target_volume: Option<String>,
    pub target_account: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PlannedMicroBundle {
    pub target_volume: Option<String>,
    pub target_account: Option<String>,
    pub entries: Vec<BundleCandidate>,
    pub total_bytes: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BundlePartition {
    /// Files packed into contiguous 16-32 MiB directory-affine Micro-Bundles.
    pub bundles: Vec<PlannedMicroBundle>,
    /// Files kept standalone (large files > threshold, or single isolated small file).
    pub standalone: Vec<BundleCandidate>,
}

/// Partition an upload batch into directory-affine Micro-Bundles + standalone files.
///
/// Key optimizations:
/// - Files strictly larger than `small_file_threshold` stay standalone for striped transfer.
/// - Small files are grouped by `(target_volume, target_account)`, then sorted by parent directory
///   and ascending size so unpacked writes hit sequential HDD blocks on Synology NAS.
/// - A group with only 1 small file stays standalone (no bundle wrapper overhead for a single file).
pub fn plan_micro_bundles(
    candidates: &[BundleCandidate],
    small_file_threshold: u64,
    target_bundle_bytes: u64,
) -> BundlePartition {
    let max_bundle = target_bundle_bytes.max(1024 * 1024);
    let mut standalone = Vec::new();
    let mut grouped: BTreeMap<(Option<String>, Option<String>), Vec<BundleCandidate>> =
        BTreeMap::new();

    for item in candidates {
        if item.size_bytes > small_file_threshold {
            standalone.push(item.clone());
        } else {
            grouped
                .entry((item.target_volume.clone(), item.target_account.clone()))
                .or_default()
                .push(item.clone());
        }
    }

    let mut bundles = Vec::new();
    for ((vol, acct), mut group) in grouped {
        if group.len() < 2 {
            standalone.extend(group);
            continue;
        }
        // Directory affinity sort: keep sibling files together for sequential NAS unpack
        group.sort_by(|a, b| {
            let dir_a = a.rel_path.rsplit_once('/').map(|(d, _)| d).unwrap_or("");
            let dir_b = b.rel_path.rsplit_once('/').map(|(d, _)| d).unwrap_or("");
            dir_a
                .cmp(dir_b)
                .then_with(|| a.size_bytes.cmp(&b.size_bytes))
                .then_with(|| a.rel_path.cmp(&b.rel_path))
        });

        let mut cur_entries = Vec::new();
        let mut cur_bytes: u64 = 0;
        for item in group {
            if !cur_entries.is_empty() && cur_bytes + item.size_bytes > max_bundle {
                bundles.push(PlannedMicroBundle {
                    target_volume: vol.clone(),
                    target_account: acct.clone(),
                    entries: std::mem::take(&mut cur_entries),
                    total_bytes: cur_bytes,
                });
                cur_bytes = 0;
            }
            cur_bytes += item.size_bytes;
            cur_entries.push(item);
        }
        if cur_entries.len() == 1 && bundles.is_empty() {
            standalone.extend(cur_entries);
        } else if !cur_entries.is_empty() {
            bundles.push(PlannedMicroBundle {
                target_volume: vol,
                target_account: acct,
                entries: cur_entries,
                total_bytes: cur_bytes,
            });
        }
    }

    BundlePartition {
        bundles,
        standalone,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip_fgmb_with_smart_compression_and_verification() {
        let text_payload = "FogNAS micro-bundle compressible log line\n".repeat(400);
        let jpg_payload: Vec<u8> = (0..4096u32).map(|i| ((i * 73) % 251) as u8).collect();

        let mut wire = Vec::new();
        let mut writer = BundleWriter::new(&mut wire, 2).unwrap();
        let meta_txt = writer
            .write_entry("docs/2026/app.log", 1_700_000_000, text_payload.as_bytes())
            .unwrap();
        let meta_jpg = writer
            .write_entry("photos/trip/img01.jpg", 1_700_000_010, &jpg_payload)
            .unwrap();
        let (_, summary) = writer.finish().unwrap();

        assert!(meta_txt.compressed, "text log should auto-compress with LZ4");
        assert!(meta_txt.wire_len < meta_txt.raw_len / 5);
        assert!(!meta_jpg.compressed, "jpg must skip compression");
        assert_eq!(summary.entry_count, 2);
        assert!(is_fgmb_magic(&wire));

        let mut reader = BundleReader::open(std::io::Cursor::new(&wire)).unwrap();
        let (m1, b1) = reader.next_entry().unwrap().unwrap();
        assert_eq!(m1.rel_path, "docs/2026/app.log");
        assert_eq!(b1, text_payload.as_bytes());
        let (m2, b2) = reader.next_entry().unwrap().unwrap();
        assert_eq!(m2.rel_path, "photos/trip/img01.jpg");
        assert_eq!(b2, jpg_payload);
        assert!(reader.next_entry().unwrap().is_none());

        // Tamper 1 byte in wire stream and confirm integrity failure
        let mut corrupted = wire.clone();
        corrupted[40] ^= 0xFF;
        let mut bad_reader = BundleReader::open(std::io::Cursor::new(&corrupted)).unwrap();
        let mut failed = false;
        while let Some(res) = match bad_reader.next_entry() {
            Ok(Some(v)) => Some(Ok(v)),
            Ok(None) => None,
            Err(e) => Some(Err(e)),
        } {
            if res.is_err() {
                failed = true;
                break;
            }
        }
        assert!(failed, "corrupted bundle must fail integrity check");
    }

    #[test]
    fn rejects_unsafe_bundle_paths() {
        assert!(validate_bundle_rel_path("../etc/passwd").is_err());
        assert!(validate_bundle_rel_path("/abs/path.txt").is_err());
        assert!(validate_bundle_rel_path("a/.hidden/x.txt").is_err());
        assert!(validate_bundle_rel_path("photos/@eaDir/thumb.jpg").is_err());
        assert_eq!(
            validate_bundle_rel_path("photos\\2026\\a.jpg").unwrap(),
            "photos/2026/a.jpg"
        );
    }

    #[test]
    fn partitions_small_and_large_files_with_directory_affinity() {
        let items = vec![
            BundleCandidate {
                id: "1".into(),
                rel_path: "movies/big.mkv".into(),
                size_bytes: 500 * 1024 * 1024,
                target_volume: Some("volume3".into()),
                target_account: Some("FogMaly".into()),
            },
            BundleCandidate {
                id: "2".into(),
                rel_path: "photos/b/2.jpg".into(),
                size_bytes: 1_000_000,
                target_volume: Some("volume3".into()),
                target_account: Some("FogMaly".into()),
            },
            BundleCandidate {
                id: "3".into(),
                rel_path: "photos/a/1.jpg".into(),
                size_bytes: 900_000,
                target_volume: Some("volume3".into()),
                target_account: Some("FogMaly".into()),
            },
            BundleCandidate {
                id: "4".into(),
                rel_path: "photos/a/2.jpg".into(),
                size_bytes: 800_000,
                target_volume: Some("volume3".into()),
                target_account: Some("FogMaly".into()),
            },
        ];
        let part = plan_micro_bundles(&items, DEFAULT_SMALL_FILE_THRESHOLD, 2 * 1024 * 1024);
        assert_eq!(part.standalone.len(), 1);
        assert_eq!(part.standalone[0].id, "1");
        assert_eq!(part.bundles.len(), 2);
        // Directory photos/a files stay together in bundle 0
        assert_eq!(part.bundles[0].entries[0].rel_path, "photos/a/2.jpg");
        assert_eq!(part.bundles[0].entries[1].rel_path, "photos/a/1.jpg");
        assert_eq!(part.bundles[1].entries[0].rel_path, "photos/b/2.jpg");
    }
}
