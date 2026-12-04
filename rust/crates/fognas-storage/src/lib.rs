//! Multi-volume Synology/NAS storage placement, crash-safe batched checkpointing,
//! concurrent positional staging writes, and zero-buffer FGMB micro-bundle unpacking.

pub mod error;
pub mod staging;
pub mod unpack;
pub mod volume;

pub use error::StorageError;
