//! Single-pass DualHasher (SHA-256 for v1 control-plane compatibility + BLAKE3 for SIMD speed)
//! and adaptive chunk sizing.

use crate::error::ProtoError;
use sha2::{Digest, Sha256};

pub const MIB: u64 = 1024 * 1024;
pub const DEFAULT_CATALOG_CHUNK_SIZE: u64 = 8 * MIB;
pub const MAX_CATALOG_CHUNKS: u64 = 4096;

/// Normalize a SHA-256 content hash into canonical `sha256:<64 lowercase hex>`.
pub fn normalize_sha256_hash(raw: &str) -> Result<String, ProtoError> {
    let trimmed = raw.trim();
    let hex_part = match trimmed.split_once(':') {
        Some((prefix, digest)) if prefix.eq_ignore_ascii_case("sha256") => digest,
        Some(_) => return Err(ProtoError::InvalidHash(trimmed.to_string())),
        None => trimmed,
    };
    if hex_part.len() != 64 || !hex_part.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(ProtoError::InvalidHash(trimmed.to_string()));
    }
    Ok(format!("sha256:{}", hex_part.to_ascii_lowercase()))
}

/// Extract bare 64-char lowercase hex from either `sha256:<hex>` or `<hex>`.
pub fn extract_sha256_hex(raw: &str) -> Result<String, ProtoError> {
    let normalized = normalize_sha256_hash(raw)?;
    Ok(normalized
        .strip_prefix("sha256:")
        .expect("normalized hash starts with sha256:")
        .to_string())
}

/// Validate and lowercase a 64-char BLAKE3 hex digest (with optional `blake3:` prefix).
pub fn normalize_blake3_hex(raw: &str) -> Result<String, ProtoError> {
    let trimmed = raw.trim();
    let hex_part = match trimmed.split_once(':') {
        Some((prefix, digest)) if prefix.eq_ignore_ascii_case("blake3") => digest,
        Some(_) => return Err(ProtoError::InvalidHash(trimmed.to_string())),
        None => trimmed,
    };
    if hex_part.len() != 64 || !hex_part.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(ProtoError::InvalidHash(trimmed.to_string()));
    }
    Ok(hex_part.to_ascii_lowercase())
}

/// Match Python `provider_server.catalog_chunk_size(size_bytes)`.
pub fn catalog_chunk_size(size_bytes: u64) -> u64 {
    if size_bytes <= DEFAULT_CATALOG_CHUNK_SIZE * MAX_CATALOG_CHUNKS {
        return DEFAULT_CATALOG_CHUNK_SIZE;
    }
    let min_chunk = size_bytes.div_ceil(MAX_CATALOG_CHUNKS);
    // Round up to next MiB boundary
    min_chunk.div_ceil(MIB) * MIB
}

/// Adaptive v2 micro-chunk size for cut-through pipelining and low tail latency.
/// - <= 64 MiB: 2 MiB (fast pipeline startup, fine-grained hedging)
/// - <= 1 GiB:  4 MiB (balanced overhead vs tail race granularity)
/// - >  1 GiB:  8 MiB (high throughput with sub-block tail splitting down to 2 MiB)
pub fn adaptive_micro_chunk_size(size_bytes: u64) -> u64 {
    if size_bytes <= 64 * MIB {
        2 * MIB
    } else if size_bytes <= 1024 * MIB {
        4 * MIB
    } else {
        8 * MIB
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DualDigest {
    pub sha256_bytes: [u8; 32],
    pub blake3_bytes: [u8; 32],
    pub sha256_hex: String,
    pub sha256_prefixed: String,
    pub blake3_hex: String,
    pub total_bytes: u64,
}

/// Computes SHA-256 and BLAKE3 simultaneously over a single streaming pass.
#[derive(Clone)]
pub struct DualHasher {
    sha256: Sha256,
    blake3: blake3::Hasher,
    total_bytes: u64,
}

impl Default for DualHasher {
    fn default() -> Self {
        Self::new()
    }
}

impl DualHasher {
    pub fn new() -> Self {
        Self {
            sha256: Sha256::new(),
            blake3: blake3::Hasher::new(),
            total_bytes: 0,
        }
    }

    #[inline]
    pub fn update(&mut self, data: &[u8]) {
        self.sha256.update(data);
        self.blake3.update(data);
        self.total_bytes = self.total_bytes.saturating_add(data.len() as u64);
    }

    pub fn finalize(self) -> DualDigest {
        let sha_raw = self.sha256.finalize();
        let mut sha256_bytes = [0u8; 32];
        sha256_bytes.copy_from_slice(&sha_raw);
        let b3_hash = self.blake3.finalize();
        let blake3_bytes = *b3_hash.as_bytes();
        let sha256_hex = hex::encode(sha256_bytes);
        let blake3_hex = hex::encode(blake3_bytes);
        let sha256_prefixed = format!("sha256:{sha256_hex}");
        DualDigest {
            sha256_bytes,
            blake3_bytes,
            sha256_hex,
            sha256_prefixed,
            blake3_hex,
            total_bytes: self.total_bytes,
        }
    }

    pub fn hash_bytes(data: &[u8]) -> DualDigest {
        let mut h = Self::new();
        h.update(data);
        h.finalize()
    }
}

/// Compute full-file SHA-256, BLAKE3, and per-chunk SHA-256 + BLAKE3 digests in ONE pass.
pub fn hash_reader_with_chunks<R: std::io::Read>(
    reader: &mut R,
    chunk_size: u64,
) -> Result<(DualDigest, Vec<String>, Vec<String>), ProtoError> {
    if chunk_size == 0 {
        return Err(ProtoError::InvalidArgument(
            "chunk_size must be positive".into(),
        ));
    }
    let mut total = DualHasher::new();
    let mut chunk_sha256s = Vec::new();
    let mut chunk_blake3s = Vec::new();
    let mut cur_sha = Sha256::new();
    let mut cur_b3 = blake3::Hasher::new();
    let mut cur_bytes: u64 = 0;
    let mut saw_data = false;
    let mut buf = vec![0u8; 256 * 1024];

    loop {
        let want = (chunk_size - cur_bytes).min(buf.len() as u64) as usize;
        let n = reader.read(&mut buf[..want])?;
        if n == 0 {
            break;
        }
        saw_data = true;
        let slice = &buf[..n];
        total.update(slice);
        cur_sha.update(slice);
        cur_b3.update(slice);
        cur_bytes += n as u64;
        if cur_bytes == chunk_size {
            chunk_sha256s.push(hex::encode(cur_sha.finalize_reset()));
            chunk_blake3s.push(hex::encode(cur_b3.finalize().as_bytes()));
            cur_b3.reset();
            cur_bytes = 0;
        }
    }

    if cur_bytes > 0 {
        chunk_sha256s.push(hex::encode(cur_sha.finalize()));
        chunk_blake3s.push(hex::encode(cur_b3.finalize().as_bytes()));
    } else if !saw_data {
        let empty = DualHasher::hash_bytes(b"");
        chunk_sha256s.push(empty.sha256_hex);
        chunk_blake3s.push(empty.blake3_hex);
    }

    Ok((total.finalize(), chunk_sha256s, chunk_blake3s))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_sha256_hashes() {
        let empty_hex = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";
        assert_eq!(
            normalize_sha256_hash(&format!("SHA256:{}", empty_hex.to_uppercase())).unwrap(),
            format!("sha256:{empty_hex}")
        );
        assert_eq!(
            normalize_sha256_hash(empty_hex).unwrap(),
            format!("sha256:{empty_hex}")
        );
        assert!(normalize_sha256_hash("md5:deadbeef").is_err());
        assert!(normalize_sha256_hash("sha256:short").is_err());
    }

    #[test]
    fn dual_hasher_matches_empty_and_chunked_stream() {
        let empty = DualHasher::hash_bytes(b"");
        assert_eq!(
            empty.sha256_prefixed,
            "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(empty.blake3_hex, blake3::hash(b"").to_hex().as_str());

        let data = vec![0x5Au8; 600 * 1024];
        let mut cursor = std::io::Cursor::new(&data);
        let (digest, shas, b3s) = hash_reader_with_chunks(&mut cursor, 256 * 1024).unwrap();
        assert_eq!(digest.total_bytes, 600 * 1024);
        assert_eq!(shas.len(), 3);
        assert_eq!(b3s.len(), 3);
        assert_eq!(digest, DualHasher::hash_bytes(&data));
    }
}
