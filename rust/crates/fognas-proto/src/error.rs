use thiserror::Error;

#[derive(Debug, Error)]
pub enum ProtoError {
    #[error("invalid transfer token: {0}")]
    InvalidToken(String),

    #[error("transfer token has expired")]
    ExpiredToken,

    #[error("invalid argument: {0}")]
    InvalidArgument(String),

    #[error("invalid hash format: {0}")]
    InvalidHash(String),

    #[error("bundle format error: {0}")]
    BundleFormat(String),

    #[error("bundle integrity mismatch: {0}")]
    BundleIntegrity(String),

    #[error("unsafe bundle path: {0}")]
    UnsafePath(String),

    #[error("io error: {0}")]
    Io(#[from] std::io::Error),

    #[error("json error: {0}")]
    Json(#[from] serde_json::Error),
}
