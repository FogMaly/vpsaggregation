//! FogNAS adaptive data-plane scheduler:
//! - EWMA + UCB1 multi-armed bandit provider selection with Top-K focus
//! - Dual-layer AIMD global + per-provider concurrency control
//! - Multi-file Global Lane Pool with SRPT + Fast-Lane priority
//! - Two-level preemptive tail racing (mid-flight stall hedge + endgame split) with instant cancellation

pub mod bandit;
pub mod racer;

pub use bandit::{AdaptiveProviderPool, ProviderConfig, ProviderSnapshot, SchedulerConfig};
pub use racer::{
    ChunkFetchError, ChunkFetchRequest, ChunkFetchResult, ChunkFetcher, ChunkProgressTracker,
    CommitEvent, EngineFileJob, EngineJobOutcome, GlobalTransferEngine, WorkChunk,
};
