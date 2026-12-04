//! v2 Cut-Through Micro-Chunk Relay Store:
//! - Bounded RAM ring buffer (e.g. 128 MiB) with automatic disk spill to `.fognas_relay/`
//! - Zero-delay long-poll consumer wakeup via `tokio::sync::Notify`
//! - Immediate chunk eviction on consumer acknowledgement & automatic TTL reaping

use std::collections::{HashMap, VecDeque};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use bytes::Bytes;
use fognas_proto::hash::{normalize_blake3_hex, normalize_sha256_hash, DualHasher};
use tokio::sync::Notify;

pub const DEFAULT_MAX_RAM_BYTES: u64 = 128 * 1024 * 1024;
pub const DEFAULT_RELAY_TTL: Duration = Duration::from_secs(300);
pub const MAX_RELAY_TTL: Duration = Duration::from_secs(3600);
pub const MAX_WAIT_MS: u64 = 30_000;

#[derive(Debug, Clone)]
pub enum RelayStorage {
    Ram(Bytes),
    Disk(PathBuf),
}

#[derive(Debug, Clone)]
pub struct RelayChunkEntry {
    pub storage: RelayStorage,
    pub size_bytes: u64,
    pub sha256_prefixed: String,
    pub blake3_hex: String,
    pub expires_at: Instant,
}

#[derive(Debug, Clone)]
pub struct RelayPutOutcome {
    pub bytes_written: u64,
    pub sha256_prefixed: String,
    pub blake3_hex: String,
    pub storage_tier: &'static str,
}

#[derive(Debug, Clone)]
pub struct RelayGetOutcome {
    pub bytes: Bytes,
    pub sha256_prefixed: String,
    pub blake3_hex: String,
}

#[derive(Debug, thiserror::Error)]
pub enum RelayError {
    #[error("invalid transfer_id")]
    InvalidId,
    #[error("chunk integrity mismatch: {0}")]
    IntegrityMismatch(String),
    #[error("chunk not found")]
    NotFound,
    #[error("relay disk spill budget exhausted")]
    SpillFull,
    #[error("io error: {0}")]
    Io(#[from] std::io::Error),
}

type ChunkKey = (String, u32);

struct RelayInner {
    entries: HashMap<ChunkKey, RelayChunkEntry>,
    ram_fifo: VecDeque<ChunkKey>,
    ram_bytes: u64,
    /// Bytes on disk, including spill writes still in flight (reserved before writing).
    spill_bytes: u64,
    waiters: HashMap<ChunkKey, Arc<Notify>>,
}

impl RelayInner {
    /// Drop an entry's storage and its RAM/spill accounting.
    fn release(&mut self, entry: RelayChunkEntry) {
        match entry.storage {
            RelayStorage::Ram(_) => {
                self.ram_bytes = self.ram_bytes.saturating_sub(entry.size_bytes);
            }
            RelayStorage::Disk(path) => {
                self.spill_bytes = self.spill_bytes.saturating_sub(entry.size_bytes);
                let _ = std::fs::remove_file(path);
            }
        }
    }
}

pub struct CutThroughRelayStore {
    spill_root: PathBuf,
    max_ram_bytes: u64,
    max_spill_bytes: u64,
    spill_seq: std::sync::atomic::AtomicU64,
    inner: Mutex<RelayInner>,
}

impl CutThroughRelayStore {
    pub fn new(spill_root: PathBuf, max_ram_bytes: u64) -> Self {
        Self {
            spill_root,
            max_ram_bytes,
            max_spill_bytes: u64::MAX,
            spill_seq: std::sync::atomic::AtomicU64::new(0),
            inner: Mutex::new(RelayInner {
                entries: HashMap::new(),
                ram_fifo: VecDeque::new(),
                ram_bytes: 0,
                spill_bytes: 0,
                waiters: HashMap::new(),
            }),
        }
    }

    /// Cap disk spill so a slow/offline NAS cannot fill the VPS disk; PUTs beyond the
    /// cap fail with `SpillFull` (HTTP 507) and the uploader backs off.
    pub fn with_max_spill_bytes(mut self, max_spill_bytes: u64) -> Self {
        self.max_spill_bytes = max_spill_bytes;
        self
    }

    pub fn spill_bytes(&self) -> u64 {
        self.inner.lock().unwrap().spill_bytes
    }

    pub fn is_valid_transfer_id(id: &str) -> bool {
        !id.is_empty()
            && id.len() <= 64
            && id
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    }

    pub fn stats(&self) -> (u64, usize) {
        let guard = self.inner.lock().unwrap();
        (guard.ram_bytes, guard.entries.len())
    }

    /// Store a verified micro-chunk into RAM (or disk spill if RAM budget exceeded)
    /// and wake any long-polling consumers immediately!
    pub async fn put_chunk(
        &self,
        transfer_id: &str,
        chunk_index: u32,
        data: Bytes,
        expected_sha256: Option<&str>,
        expected_blake3: Option<&str>,
        ttl: Duration,
    ) -> Result<RelayPutOutcome, RelayError> {
        if !Self::is_valid_transfer_id(transfer_id) {
            return Err(RelayError::InvalidId);
        }

        // Single-pass DualHasher integrity verification
        let digest = DualHasher::hash_bytes(&data);
        if let Some(exp_sha) = expected_sha256.filter(|s| !s.trim().is_empty()) {
            let norm = normalize_sha256_hash(exp_sha)
                .map_err(|e| RelayError::IntegrityMismatch(e.to_string()))?;
            if digest.sha256_prefixed != norm {
                return Err(RelayError::IntegrityMismatch(format!(
                    "sha256 mismatch: expected {norm} got {}",
                    digest.sha256_prefixed
                )));
            }
        }
        if let Some(exp_b3) = expected_blake3.filter(|s| !s.trim().is_empty()) {
            let norm = normalize_blake3_hex(exp_b3)
                .map_err(|e| RelayError::IntegrityMismatch(e.to_string()))?;
            if digest.blake3_hex != norm {
                return Err(RelayError::IntegrityMismatch(format!(
                    "blake3 mismatch: expected {norm} got {}",
                    digest.blake3_hex
                )));
            }
        }

        let size_bytes = data.len() as u64;
        let effective_ttl = ttl.clamp(Duration::from_secs(10), MAX_RELAY_TTL);
        let expires_at = Instant::now() + effective_ttl;
        let key = (transfer_id.to_string(), chunk_index);

        // Atomically decide and commit RAM storage in ONE lock acquisition to prevent
        // concurrent PUTs from racing past `max_ram_bytes` (TOCTOU). Only spill to disk
        // outside the lock when the RAM budget would genuinely be exceeded.
        let ram_commit = {
            let mut guard = self.inner.lock().unwrap();
            self.reap_expired_locked(&mut guard, Instant::now());
            let old_ram_bytes = guard
                .entries
                .get(&key)
                .map(|old| match old.storage {
                    RelayStorage::Ram(_) => old.size_bytes,
                    RelayStorage::Disk(_) => 0,
                })
                .unwrap_or(0);
            let projected_ram = guard
                .ram_bytes
                .saturating_sub(old_ram_bytes)
                .saturating_add(size_bytes);
            if projected_ram <= self.max_ram_bytes {
                if let Some(old) = guard.entries.remove(&key) {
                    guard.release(old);
                }
                guard.ram_bytes = guard.ram_bytes.saturating_add(size_bytes);
                guard.ram_fifo.push_back(key.clone());
                guard.entries.insert(
                    key.clone(),
                    RelayChunkEntry {
                        storage: RelayStorage::Ram(data.clone()),
                        size_bytes,
                        sha256_prefixed: digest.sha256_prefixed.clone(),
                        blake3_hex: digest.blake3_hex.clone(),
                        expires_at,
                    },
                );
                Some(guard.waiters.remove(&key))
            } else {
                // Reserve spill budget before touching the disk (concurrent PUTs can't overshoot).
                if guard.spill_bytes.saturating_add(size_bytes) > self.max_spill_bytes {
                    return Err(RelayError::SpillFull);
                }
                guard.spill_bytes = guard.spill_bytes.saturating_add(size_bytes);
                None
            }
        };

        let (storage_tier, waiter_to_wake) = if let Some(waiter) = ram_commit {
            ("ram", waiter)
        } else {
            let dir = self.spill_root.join(transfer_id);
            // Unique file name: a concurrent re-PUT of the same chunk must not overwrite the
            // file an existing entry points to (releasing that entry deletes its path).
            let path = dir.join(format!("{chunk_index}.{}.chunk", self.spill_seq.fetch_add(1, std::sync::atomic::Ordering::Relaxed)));
            let written = async {
                tokio::fs::create_dir_all(&dir).await?;
                tokio::fs::write(&path, &data).await
            }
            .await;
            if let Err(err) = written {
                let _ = tokio::fs::remove_file(&path).await;
                let mut guard = self.inner.lock().unwrap();
                guard.spill_bytes = guard.spill_bytes.saturating_sub(size_bytes);
                return Err(err.into());
            }
            let waiter = {
                let mut guard = self.inner.lock().unwrap();
                if let Some(old) = guard.entries.remove(&key) {
                    guard.release(old);
                }
                guard.entries.insert(
                    key.clone(),
                    RelayChunkEntry {
                        storage: RelayStorage::Disk(path),
                        size_bytes,
                        sha256_prefixed: digest.sha256_prefixed.clone(),
                        blake3_hex: digest.blake3_hex.clone(),
                        expires_at,
                    },
                );
                guard.waiters.remove(&key)
            };
            ("disk", waiter)
        };

        if let Some(notify) = waiter_to_wake {
            notify.notify_waiters();
        }

        Ok(RelayPutOutcome {
            bytes_written: size_bytes,
            sha256_prefixed: digest.sha256_prefixed,
            blake3_hex: digest.blake3_hex,
            storage_tier,
        })
    }

    /// Retrieve a chunk immediately, or long-poll up to `wait_ms` waiting for cut-through arrival.
    pub async fn get_chunk_or_wait(
        &self,
        transfer_id: &str,
        chunk_index: u32,
        wait_ms: u64,
    ) -> Result<RelayGetOutcome, RelayError> {
        if !Self::is_valid_transfer_id(transfer_id) {
            return Err(RelayError::InvalidId);
        }
        let key = (transfer_id.to_string(), chunk_index);
        let clamped_wait = wait_ms.min(MAX_WAIT_MS);

        if let Some(found) = self.try_lookup(&key).await? {
            return Ok(found);
        }
        if clamped_wait == 0 {
            return Err(RelayError::NotFound);
        }

        // Register waiter and re-check under lock to avoid lost wakeup race
        let notify = {
            let mut guard = self.inner.lock().unwrap();
            if guard.entries.contains_key(&key) {
                None
            } else {
                Some(
                    guard
                        .waiters
                        .entry(key.clone())
                        .or_insert_with(|| Arc::new(Notify::new()))
                        .clone(),
                )
            }
        };

        if let Some(n) = notify {
            let notified = n.notified();
            tokio::pin!(notified);
            // Register for wakeups first, then re-check: a PUT landing between the lock
            // release above and this point would otherwise cost a full `wait_ms`.
            notified.as_mut().enable();
            if let Some(found) = self.try_lookup(&key).await? {
                return Ok(found);
            }
            let _ = tokio::time::timeout(Duration::from_millis(clamped_wait), notified).await;
        }

        self.try_lookup(&key)
            .await?
            .ok_or(RelayError::NotFound)
    }

    async fn try_lookup(&self, key: &ChunkKey) -> Result<Option<RelayGetOutcome>, RelayError> {
        let entry = {
            let mut guard = self.inner.lock().unwrap();
            let now = Instant::now();
            if let Some(e) = guard.entries.get(key) {
                if e.expires_at > now {
                    Some(e.clone())
                } else {
                    if let Some(expired) = guard.entries.remove(key) {
                        guard.release(expired);
                    }
                    None
                }
            } else {
                None
            }
        };

        let Some(entry) = entry else {
            return Ok(None);
        };
        let bytes = match entry.storage {
            RelayStorage::Ram(b) => b,
            RelayStorage::Disk(path) => Bytes::from(tokio::fs::read(&path).await?),
        };
        Ok(Some(RelayGetOutcome {
            bytes,
            sha256_prefixed: entry.sha256_prefixed,
            blake3_hex: entry.blake3_hex,
        }))
    }

    /// Evict a single chunk once consumer acknowledges receipt, freeing RAM/disk immediately.
    pub fn evict_chunk(&self, transfer_id: &str, chunk_index: u32) -> bool {
        let key = (transfer_id.to_string(), chunk_index);
        let mut guard = self.inner.lock().unwrap();
        let Some(removed) = guard.entries.remove(&key) else {
            return false;
        };
        guard.release(removed);
        true
    }

    /// Evict all chunks belonging to `transfer_id`.
    pub fn evict_transfer(&self, transfer_id: &str) -> usize {
        let mut guard = self.inner.lock().unwrap();
        let keys: Vec<ChunkKey> = guard
            .entries
            .keys()
            .filter(|(tid, _)| tid == transfer_id)
            .cloned()
            .collect();
        let count = keys.len();
        for k in keys {
            if let Some(removed) = guard.entries.remove(&k) {
                guard.release(removed);
            }
        }
        let dir = self.spill_root.join(transfer_id);
        let _ = std::fs::remove_dir_all(dir);
        count
    }

    pub fn reap_expired(&self) -> usize {
        let mut guard = self.inner.lock().unwrap();
        self.reap_expired_locked(&mut guard, Instant::now())
    }

    fn reap_expired_locked(&self, guard: &mut RelayInner, now: Instant) -> usize {
        let expired: Vec<ChunkKey> = guard
            .entries
            .iter()
            .filter(|(_, e)| e.expires_at <= now)
            .map(|(k, _)| k.clone())
            .collect();
        let count = expired.len();
        for k in expired {
            if let Some(removed) = guard.entries.remove(&k) {
                guard.release(removed);
            }
        }
        guard.ram_fifo.retain(|k| guard.entries.contains_key(k));
        count
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn concurrent_puts_never_exceed_ram_budget_and_spill_safely() {
        let tmp = tempfile::tempdir().unwrap();
        let budget = 256 * 1024u64; // 256 KiB budget
        let store = Arc::new(CutThroughRelayStore::new(tmp.path().join("spill"), budget));
        let mut handles = Vec::new();
        for idx in 0..16u32 {
            let st = Arc::clone(&store);
            handles.push(tokio::spawn(async move {
                let payload = Bytes::from(vec![(idx % 251) as u8; 64 * 1024]); // 64 KiB each -> 1 MiB total
                st.put_chunk("tr_concurrency", idx, payload, None, None, Duration::from_secs(60))
                    .await
                    .unwrap()
            }));
        }
        let mut ram_count = 0usize;
        let mut disk_count = 0usize;
        for h in handles {
            let out = h.await.unwrap();
            if out.storage_tier == "ram" {
                ram_count += 1;
            } else {
                disk_count += 1;
            }
        }
        let (ram_bytes, total_entries) = store.stats();
        assert_eq!(total_entries, 16);
        assert!(ram_bytes <= budget, "ram_bytes={ram_bytes} exceeded budget={budget}");
        assert_eq!(ram_count, 4);
        assert_eq!(disk_count, 12);
    }

    #[tokio::test]
    async fn spill_cap_rejects_with_spill_full_and_frees_on_evict() {
        let tmp = tempfile::tempdir().unwrap();
        let kib64 = 64 * 1024u64;
        // 64 KiB RAM + 128 KiB disk => 3 chunks fit, the 4th is refused
        let store = CutThroughRelayStore::new(tmp.path().join("spill"), kib64)
            .with_max_spill_bytes(2 * kib64);
        let chunk = || Bytes::from(vec![7u8; kib64 as usize]);
        let ttl = Duration::from_secs(60);
        for idx in 0..3u32 {
            store.put_chunk("tr_cap", idx, chunk(), None, None, ttl).await.unwrap();
        }
        assert_eq!(store.spill_bytes(), 2 * kib64);
        assert!(matches!(
            store.put_chunk("tr_cap", 3, chunk(), None, None, ttl).await,
            Err(RelayError::SpillFull)
        ));

        // Re-PUT of a spilled chunk keeps accounting exact and the chunk readable
        store.evict_chunk("tr_cap", 0); // frees the RAM slot
        store.put_chunk("tr_cap", 1, chunk(), None, None, ttl).await.unwrap();
        assert_eq!(store.get_chunk_or_wait("tr_cap", 1, 0).await.unwrap().bytes.len(), kib64 as usize);

        // Consumer ack frees disk budget so the uploader's retry succeeds
        assert!(store.evict_chunk("tr_cap", 2));
        store.put_chunk("tr_cap", 3, chunk(), None, None, ttl).await.unwrap();
        assert_eq!(store.evict_transfer("tr_cap"), 2);
        assert_eq!(store.spill_bytes(), 0);
        assert_eq!(store.stats(), (0, 0));
    }

    #[tokio::test]
    async fn long_poll_wakes_promptly_when_chunk_arrives() {
        let tmp = tempfile::tempdir().unwrap();
        let store = Arc::new(CutThroughRelayStore::new(tmp.path().join("spill"), 1 << 20));
        let getter = {
            let st = Arc::clone(&store);
            tokio::spawn(async move {
                let t0 = Instant::now();
                let out = st.get_chunk_or_wait("tr_wake", 0, 10_000).await.unwrap();
                (out.bytes.len(), t0.elapsed())
            })
        };
        tokio::time::sleep(Duration::from_millis(50)).await;
        store
            .put_chunk("tr_wake", 0, Bytes::from_static(b"hello"), None, None, Duration::from_secs(60))
            .await
            .unwrap();
        let (len, waited) = getter.await.unwrap();
        assert_eq!(len, 5);
        assert!(waited < Duration::from_secs(2), "long-poll waited {waited:?}");
    }
}
