use thiserror::Error;

#[derive(Debug, Error)]
pub enum StorageError {
    #[error("invalid target folder: {0}")]
    InvalidTargetFolder(String),

    #[error("invalid volume configuration: {0}")]
    InvalidVolume(String),

    #[error("integrity verification failed: {0}")]
    IntegrityMismatch(String),

    #[error("protocol error: {0}")]
    Proto(#[from] fognas_proto::ProtoError),

    #[error("io error: {0}")]
    Io(#[from] std::io::Error),

    #[error("json error: {0}")]
    Json(#[from] serde_json::Error),
}
