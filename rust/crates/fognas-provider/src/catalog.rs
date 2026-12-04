//! Thread-safe content-addressed FileCatalog with single-pass DualHasher indexing,
//! concurrent replica preservation, human filename retention, and stale staging reaping.

use std::collections::HashMap;
use std::fs::{self, File};
use std::path::{Path, PathBuf};
use std::sync::RwLock;
use std::time::{Duration, SystemTime};

use fognas_proto::hash::{
    catalog_chunk_size, hash_reader_with_chunks, normalize_sha256_hash, DualHasher,
};
use fognas_proto::schema::FileManifest;
use sha2::{Digest, Sha256};

pub const UPLOAD_SESSION_TTL: Duration = Duration::from_secs(24 * 3600);

#[derive(Debug, Clone)]
pub struct FileRecord {
    pub content_hash: String,
    pub blake3_hash: String,
    pub path: PathBuf,
    pub size_bytes: u64,
    pub file_name: String,
    pub mime_type: String,
    pub chunk_size: u64,
    pub chunk_hashes: Vec<String>,
    pub mtime: Option<SystemTime>,
}

pub struct FileCatalog {
    root: PathBuf,
    records: RwLock<HashMap<String, FileRecord>>,
}

impl FileCatalog {
    pub fn new(root: PathBuf) -> std::io::Result<Self> {
        fs::create_dir_all(&root)?;
        let canonical = fs::canonicalize(&root).unwrap_or(root);
        Ok(Self {
            root: canonical,
            records: RwLock::new(HashMap::new()),
        })
    }

    pub fn root(&self) -> &Path {
        &self.root
    }

    pub fn uploads_root(&self) -> PathBuf {
        self.root.join(".fognas_uploads")
    }

    pub fn replicas_root(&self) -> PathBuf {
        self.root.join(".fognas_replicas")
    }

    pub fn get(&self, content_hash: &str) -> Option<FileRecord> {
        let key = normalize_sha256_hash(content_hash).ok()?;
        self.records.read().unwrap().get(&key).cloned()
    }

    pub fn len(&self) -> usize {
        self.records.read().unwrap().len()
    }

    pub fn is_empty(&self) -> bool {
        self.records.read().unwrap().is_empty()
    }

    pub fn manifests(&self, created_by: Option<&str>) -> Vec<FileManifest> {
        let guard = self.records.read().unwrap();
        let mut items: Vec<FileManifest> = guard
            .values()
            .map(|r| FileManifest {
                content_hash: r.content_hash.clone(),
                size_bytes: r.size_bytes,
                file_name: r.file_name.clone(),
                mime_type: r.mime_type.clone(),
                chunk_size: r.chunk_size,
                chunk_hashes: r.chunk_hashes.clone(),
                blake3_hash: Some(r.blake3_hash.clone()),
                created_by: created_by.map(ToOwned::to_owned),
            })
            .collect();
        items.sort_by(|a, b| a.content_hash.cmp(&b.content_hash));
        items
    }

    /// Register a newly assembled replica using precomputed chunk hashes (zero second disk scan!).
    pub fn register_replica_precomputed(
        &self,
        path: PathBuf,
        content_hash: String,
        blake3_hash: String,
        file_name: String,
        size_bytes: u64,
        chunk_size: u64,
        chunk_hashes: Vec<String>,
    ) -> std::io::Result<FileRecord> {
        let canonical = fs::canonicalize(&path).unwrap_or(path);
        let meta = fs::metadata(&canonical)?;
        let record = FileRecord {
            content_hash: content_hash.clone(),
            blake3_hash,
            path: canonical,
            size_bytes,
            mime_type: guess_mime(&file_name).to_string(),
            file_name,
            chunk_size,
            chunk_hashes,
            mtime: meta.modified().ok(),
        };
        self.records
            .write()
            .unwrap()
            .insert(content_hash, record.clone());
        Ok(record)
    }

    pub fn remove_replica(&self, content_hash: &str) -> bool {
        let Ok(key) = normalize_sha256_hash(content_hash) else {
            return false;
        };
        let mut guard = self.records.write().unwrap();
        let Some(rec) = guard.get(&key) else {
            return false;
        };
        let in_replicas = rec
            .path
            .components()
            .any(|c| c.as_os_str() == ".fognas_replicas");
        if !in_replicas {
            return false;
        }
        let path = rec.path.clone();
        guard.remove(&key);
        drop(guard);
        let _ = fs::remove_file(path);
        true
    }

    /// Scan exported files, reap expired upload/replica staging entries, reuse unchanged metadata,
    /// and preserve concurrently registered replicas + original human filenames.
    pub fn refresh(&self) {
        let now = SystemTime::now();
        self.reap_expired_uploads(now);

        let snapshot: HashMap<String, FileRecord> = self.records.read().unwrap().clone();
        let prev_by_path: HashMap<PathBuf, FileRecord> = snapshot
            .values()
            .map(|r| (r.path.clone(), r.clone()))
            .collect();

        let mut fresh: HashMap<String, FileRecord> = HashMap::new();
        let mut stack = vec![self.root.clone()];

        while let Some(dir) = stack.pop() {
            let Ok(entries) = fs::read_dir(&dir) else {
                continue;
            };
            for entry in entries.flatten() {
                let path = entry.path();
                let Ok(ft) = entry.file_type() else {
                    continue;
                };
                if ft.is_symlink() {
                    continue;
                }
                let name = entry.file_name();
                let name_str = name.to_string_lossy();
                if ft.is_dir() {
                    if name_str == ".fognas_uploads" || name_str == ".fognas_relay" {
                        continue;
                    }
                    stack.push(path);
                    continue;
                }
                if !ft.is_file() {
                    continue;
                }
                if name_str.starts_with(".assembling-") || name_str.ends_with(".tmp") {
                    continue;
                }
                let Ok(meta) = entry.metadata() else {
                    continue;
                };
                // Reap expired replicas (> 24h)
                if dir == self.replicas_root() {
                    if let Ok(modified) = meta.modified() {
                        if now.duration_since(modified).unwrap_or_default() > UPLOAD_SESSION_TTL {
                            let _ = fs::remove_file(&path);
                            continue;
                        }
                    }
                }

                let Ok(canonical) = fs::canonicalize(&path) else {
                    continue;
                };
                if !canonical.starts_with(&self.root) {
                    continue;
                }
                let mtime = meta.modified().ok();
                if let Some(prev) = prev_by_path.get(&canonical) {
                    if prev.size_bytes == meta.len() && prev.mtime == mtime {
                        fresh.insert(prev.content_hash.clone(), prev.clone());
                        continue;
                    }
                }
                let Ok(mut fh) = File::open(&canonical) else {
                    continue;
                };
                let csize = catalog_chunk_size(meta.len());
                let Ok((digest, chunk_shas, _)) = hash_reader_with_chunks(&mut fh, csize) else {
                    continue;
                };
                let fname = path
                    .file_name()
                    .map(|n| n.to_string_lossy().to_string())
                    .unwrap_or_else(|| "file.bin".into());
                fresh.insert(
                    digest.sha256_prefixed.clone(),
                    FileRecord {
                        content_hash: digest.sha256_prefixed,
                        blake3_hash: digest.blake3_hex,
                        path: canonical,
                        size_bytes: digest.total_bytes,
                        mime_type: guess_mime(&fname).to_string(),
                        file_name: fname,
                        chunk_size: csize,
                        chunk_hashes: chunk_shas,
                        mtime,
                    },
                );
            }
        }

        let mut guard = self.records.write().unwrap();
        // Preserve concurrently registered replicas and human filenames
        for (hash, live) in guard.iter() {
            if !fresh.contains_key(hash) && !snapshot.contains_key(hash) {
                fresh.insert(hash.clone(), live.clone());
            } else if let Some(existing) = fresh.get(hash) {
                if existing.path == live.path
                    && existing.size_bytes == live.size_bytes
                    && existing.file_name != live.file_name
                {
                    fresh.insert(hash.clone(), live.clone());
                }
            }
        }
        *guard = fresh;
    }

    pub fn reap_expired_uploads(&self, now: SystemTime) {
        let uploads = self.uploads_root();
        let Ok(entries) = fs::read_dir(&uploads) else {
            return;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if let Ok(meta) = entry.metadata() {
                if meta.is_dir() {
                    if let Ok(modified) = meta.modified() {
                        if now.duration_since(modified).unwrap_or_default() > UPLOAD_SESSION_TTL {
                            let _ = fs::remove_dir_all(&path);
                        }
                    }
                }
            }
        }
    }
}

/// Stream-assemble chunk files into a single replica in ONE pass while computing both
/// full-file SHA-256 + BLAKE3 and catalog per-chunk SHA-256 hashes (no second read!).
pub fn assemble_chunks_single_pass(
    chunk_paths: &[PathBuf],
    replicas_root: &Path,
    expected_hash: &str,
    expected_size: u64,
) -> std::io::Result<(PathBuf, String, String, u64, Vec<String>)> {
    fs::create_dir_all(replicas_root)?;
    let norm_hash = normalize_sha256_hash(expected_hash)
        .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidInput, e.to_string()))?;
    let safe_name = norm_hash.replace(':', "_");
    let tmp_path = replicas_root.join(format!(
        ".assembling-{}-{}",
        safe_name,
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0)
    ));
    let final_path = replicas_root.join(&safe_name);

    let cat_chunk_size = catalog_chunk_size(expected_size);
    let mut dual = DualHasher::new();
    let mut cur_cat_sha = Sha256::new();
    let mut cur_cat_bytes: u64 = 0;
    let mut cat_hashes = Vec::new();
    let mut written: u64 = 0;

    let res = (|| -> std::io::Result<()> {
        use std::io::{Read, Write};
        let mut out = File::create(&tmp_path)?;
        let mut buf = vec![0u8; 512 * 1024];
        for cp in chunk_paths {
            let mut src = File::open(cp)?;
            loop {
                let n = src.read(&mut buf)?;
                if n == 0 {
                    break;
                }
                let slice = &buf[..n];
                out.write_all(slice)?;
                dual.update(slice);
                written += n as u64;

                // Update catalog chunk hasher cleanly across chunk boundaries
                let mut pos = 0usize;
                while pos < slice.len() {
                    let take = ((cat_chunk_size - cur_cat_bytes) as usize).min(slice.len() - pos);
                    cur_cat_sha.update(&slice[pos..pos + take]);
                    cur_cat_bytes += take as u64;
                    pos += take;
                    if cur_cat_bytes == cat_chunk_size {
                        cat_hashes.push(hex::encode(cur_cat_sha.finalize_reset()));
                        cur_cat_bytes = 0;
                    }
                }
            }
        }
        if cur_cat_bytes > 0 {
            cat_hashes.push(hex::encode(cur_cat_sha.finalize()));
        } else if written == 0 {
            cat_hashes.push(hex::encode(Sha256::digest(b"")));
        }
        out.sync_data()?;
        Ok(())
    })();

    if let Err(err) = res {
        let _ = fs::remove_file(&tmp_path);
        return Err(err);
    }

    let digest = dual.finalize();
    if written != expected_size || digest.sha256_prefixed != norm_hash {
        let _ = fs::remove_file(&tmp_path);
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            format!(
                "assembled mismatch: expected ({expected_size}, {norm_hash}) got ({written}, {})",
                digest.sha256_prefixed
            ),
        ));
    }

    fs::rename(&tmp_path, &final_path)?;
    Ok((
        final_path,
        digest.sha256_prefixed,
        digest.blake3_hex,
        cat_chunk_size,
        cat_hashes,
    ))
}

fn guess_mime(file_name: &str) -> &'static str {
    let ext = file_name
        .rsplit('.')
        .next()
        .unwrap_or("")
        .to_ascii_lowercase();
    match ext.as_str() {
        "mp4" | "m4v" => "video/mp4",
        "mkv" => "video/x-matroska",
        "mov" => "video/quicktime",
        "webm" => "video/webm",
        "jpg" | "jpeg" => "image/jpeg",
        "png" => "image/png",
        "webp" => "image/webp",
        "pdf" => "application/pdf",
        "zip" => "application/zip",
        "fgmb" => "application/x-fognas-bundle",
        "json" => "application/json",
        "txt" | "md" | "log" => "text/plain; charset=utf-8",
        _ => "application/octet-stream",
    }
}
