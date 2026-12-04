//! Concurrent positional staging file writer (`pwrite` / `seek_write`) and crash-safe
//! batched durable checkpointing (eliminating Synology HDD fsync storms).

use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use fognas_proto::hash::{normalize_sha256_hash, DualDigest, DualHasher};
use serde::{Deserialize, Serialize};

use crate::error::StorageError;

pub const DEFAULT_CHECKPOINT_FLUSH_INTERVAL: Duration = Duration::from_secs(2);

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CompletedChunkMeta {
    pub offset: u64,
    pub length: u64,
    pub provider_id: String,
    pub sha256: Option<String>,
    pub blake3: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct CheckpointData {
    pub plan_id: String,
    pub content_hash: String,
    pub total_bytes: u64,
    pub completed_chunks: BTreeMap<String, CompletedChunkMeta>,
    pub partial_ranges: BTreeMap<String, Vec<(u64, u64)>>,
}

struct CheckpointGuard {
    data: CheckpointData,
    dirty: bool,
    last_flush: Instant,
}

/// Manages a single `.part` staging file + batched `.ckpt.json` with concurrent positional writes.
pub struct StagingFile {
    part_path: PathBuf,
    ckpt_path: PathBuf,
    final_path: PathBuf,
    file: File,
    total_bytes: u64,
    flush_interval: Duration,
    checkpoint: Mutex<CheckpointGuard>,
}

impl StagingFile {
    pub fn open_or_resume(
        staging_dir: &Path,
        plan_id: &str,
        content_hash: &str,
        total_bytes: u64,
        flush_interval: Duration,
    ) -> Result<Self, StorageError> {
        fs::create_dir_all(staging_dir)?;
        let norm_hash = normalize_sha256_hash(content_hash)?;
        let safe_stem = norm_hash.replace(':', "_");
        let part_path = staging_dir.join(format!("{safe_stem}.part"));
        let ckpt_path = staging_dir.join(format!("{safe_stem}.ckpt.json"));
        let final_path = staging_dir.join(&safe_stem);

        let existing_ckpt = if ckpt_path.is_file() && part_path.is_file() {
            fs::read(&ckpt_path)
                .ok()
                .and_then(|raw| serde_json::from_slice::<CheckpointData>(&raw).ok())
                .filter(|c| c.content_hash == norm_hash && c.total_bytes == total_bytes)
        } else {
            None
        };

        let file = OpenOptions::new()
            .create(true)
            .read(true)
            .write(true)
            .open(&part_path)?;
        let cur_len = file.metadata()?.len();
        if existing_ckpt.is_none() || cur_len != total_bytes {
            file.set_len(total_bytes)?;
        }

        let ckpt_data = existing_ckpt.unwrap_or_else(|| CheckpointData {
            plan_id: plan_id.to_string(),
            content_hash: norm_hash,
            total_bytes,
            completed_chunks: BTreeMap::new(),
            partial_ranges: BTreeMap::new(),
        });

        Ok(Self {
            part_path,
            ckpt_path,
            final_path,
            file,
            total_bytes,
            flush_interval,
            checkpoint: Mutex::new(CheckpointGuard {
                data: ckpt_data,
                dirty: false,
                last_flush: Instant::now(),
            }),
        })
    }

    pub fn part_path(&self) -> &Path {
        &self.part_path
    }

    pub fn is_chunk_completed(&self, chunk_id: &str) -> bool {
        let guard = self.checkpoint.lock().unwrap();
        guard.data.completed_chunks.contains_key(chunk_id)
    }

    pub fn completed_chunk_ids(&self) -> Vec<String> {
        let guard = self.checkpoint.lock().unwrap();
        guard.data.completed_chunks.keys().cloned().collect()
    }

    /// Thread-safe lock-free positional write directly to `.part` at byte `offset`.
    pub fn write_at(&self, offset: u64, data: &[u8]) -> Result<(), StorageError> {
        let end = offset
            .checked_add(data.len() as u64)
            .ok_or_else(|| StorageError::IntegrityMismatch("write offset overflow".into()))?;
        if end > self.total_bytes {
            return Err(StorageError::IntegrityMismatch(format!(
                "write [{offset}..{end}) exceeds total_bytes {}",
                self.total_bytes
            )));
        }
        write_all_at_platform(&self.file, offset, data)?;
        Ok(())
    }

    pub fn mark_partial_range(
        &self,
        chunk_id: &str,
        start: u64,
        end: u64,
    ) -> Result<(), StorageError> {
        let mut guard = self.checkpoint.lock().unwrap();
        let ranges = guard
            .data
            .partial_ranges
            .entry(chunk_id.to_string())
            .or_default();
        ranges.push((start, end));
        coalesce_ranges(ranges);
        guard.dirty = true;
        if guard.last_flush.elapsed() >= self.flush_interval {
            self.flush_locked(&mut guard)?;
        }
        Ok(())
    }

    pub fn mark_chunk_completed(
        &self,
        chunk_id: &str,
        meta: CompletedChunkMeta,
    ) -> Result<(), StorageError> {
        let mut guard = self.checkpoint.lock().unwrap();
        guard.data.partial_ranges.remove(chunk_id);
        guard
            .data
            .completed_chunks
            .insert(chunk_id.to_string(), meta);
        guard.dirty = true;
        if guard.last_flush.elapsed() >= self.flush_interval {
            self.flush_locked(&mut guard)?;
        }
        Ok(())
    }

    pub fn flush_checkpoint(&self) -> Result<(), StorageError> {
        let mut guard = self.checkpoint.lock().unwrap();
        if guard.dirty {
            self.flush_locked(&mut guard)?;
        }
        Ok(())
    }

    /// Strict crash durability: sync `.part` data BEFORE atomically replacing `.ckpt.json`.
    fn flush_locked(&self, guard: &mut CheckpointGuard) -> Result<(), StorageError> {
        self.file.sync_data()?;
        let serialized = serde_json::to_vec(&guard.data)?;
        let tmp_path = self.ckpt_path.with_extension("ckpt.tmp");
        fs::write(&tmp_path, &serialized)?;
        fs::rename(&tmp_path, &self.ckpt_path)?;
        guard.dirty = false;
        guard.last_flush = Instant::now();
        Ok(())
    }

    /// Single-pass DualHasher verification of the complete `.part` file, then atomic promotion.
    pub fn verify_and_finalize(self, expected_sha256: &str) -> Result<(PathBuf, DualDigest), StorageError> {
        let expected_norm = normalize_sha256_hash(expected_sha256)?;
        self.file.sync_all()?;
        drop(self.file);

        let mut reader = File::open(&self.part_path)?;
        let mut hasher = DualHasher::new();
        let mut buf = vec![0u8; 512 * 1024];
        loop {
            let n = reader.read(&mut buf)?;
            if n == 0 {
                break;
            }
            hasher.update(&buf[..n]);
        }
        drop(reader);

        let digest = hasher.finalize();
        if digest.total_bytes != self.total_bytes {
            return Err(StorageError::IntegrityMismatch(format!(
                "size mismatch: expected {} got {}",
                self.total_bytes, digest.total_bytes
            )));
        }
        if digest.sha256_prefixed != expected_norm {
            return Err(StorageError::IntegrityMismatch(format!(
                "full SHA-256 mismatch: expected {expected_norm} got {}",
                digest.sha256_prefixed
            )));
        }

        fs::rename(&self.part_path, &self.final_path)?;
        let _ = fs::remove_file(&self.ckpt_path);
        Ok((self.final_path, digest))
    }
}

fn coalesce_ranges(ranges: &mut Vec<(u64, u64)>) {
    if ranges.len() <= 1 {
        return;
    }
    ranges.sort_unstable();
    let mut merged: Vec<(u64, u64)> = Vec::with_capacity(ranges.len());
    for (s, e) in ranges.drain(..) {
        if let Some(last) = merged.last_mut() {
            if s <= last.1 {
                last.1 = last.1.max(e);
                continue;
            }
        }
        merged.push((s, e));
    }
    *ranges = merged;
}

#[cfg(unix)]
fn write_all_at_platform(file: &File, offset: u64, data: &[u8]) -> std::io::Result<()> {
    use std::os::unix::fs::FileExt;
    file.write_all_at(data, offset)
}

#[cfg(windows)]
fn write_all_at_platform(file: &File, mut offset: u64, mut data: &[u8]) -> std::io::Result<()> {
    use std::os::windows::fs::FileExt;
    while !data.is_empty() {
        let written = file.seek_write(data, offset)?;
        if written == 0 {
            return Err(std::io::Error::new(
                std::io::ErrorKind::WriteZero,
                "seek_write returned 0 bytes",
            ));
        }
        offset += written as u64;
        data = &data[written..];
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;

    #[test]
    fn concurrent_positional_writes_resume_and_verify() {
        let tmp = tempfile::tempdir().unwrap();
        let part0 = vec![0x11u8; 256 * 1024];
        let part1 = vec![0x22u8; 256 * 1024];
        let mut full = Vec::new();
        full.extend_from_slice(&part0);
        full.extend_from_slice(&part1);
        let expected = DualHasher::hash_bytes(&full);

        // Phase 1: write chunk 0, flush checkpoint, simulate crash
        {
            let st = StagingFile::open_or_resume(
                tmp.path(),
                "plan_r1",
                &expected.sha256_prefixed,
                full.len() as u64,
                Duration::from_millis(10),
            )
            .unwrap();
            st.write_at(0, &part0).unwrap();
            st.mark_chunk_completed(
                "c0",
                CompletedChunkMeta {
                    offset: 0,
                    length: part0.len() as u64,
                    provider_id: "p1".into(),
                    sha256: None,
                    blake3: None,
                },
            )
            .unwrap();
            st.flush_checkpoint().unwrap();
        }

        // Phase 2: resume, confirm c0 already completed, write c1 from another thread, verify & finalize
        let st2 = Arc::new(
            StagingFile::open_or_resume(
                tmp.path(),
                "plan_r1",
                &expected.sha256_prefixed,
                full.len() as u64,
                Duration::from_secs(2),
            )
            .unwrap(),
        );
        assert!(st2.is_chunk_completed("c0"));
        assert!(!st2.is_chunk_completed("c1"));

        let st_clone = Arc::clone(&st2);
        let p1_clone = part1.clone();
        std::thread::spawn(move || {
            st_clone.write_at(256 * 1024, &p1_clone).unwrap();
        })
        .join()
        .unwrap();

        let st_owned = Arc::try_unwrap(st2).ok().unwrap();
        let (final_path, digest) = st_owned
            .verify_and_finalize(&expected.sha256_prefixed)
            .unwrap();
        assert_eq!(digest.sha256_prefixed, expected.sha256_prefixed);
        assert_eq!(fs::read(&final_path).unwrap(), full);
    }
}
