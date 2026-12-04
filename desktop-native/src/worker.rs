use std::path::PathBuf;
use std::thread::ThreadId;
use tokio::runtime::{Builder, Runtime};
use tokio::sync::mpsc;

#[derive(Debug, Clone)]
pub struct ScannedDropItem {
    pub path: String,
    pub name: String,
    pub is_dir: bool,
    pub file_count: u64,
    pub total_bytes: u64,
}

pub enum WorkerCommand {
    ScanDroppedPaths {
        paths: Vec<PathBuf>,
        on_done: Box<dyn FnOnce(Vec<ScannedDropItem>, u64) + Send + 'static>,
    },
    DecodeImage {
        path: PathBuf,
        max_dim: u32,
        on_done: Box<dyn FnOnce(Result<crate::media::heic::DecodedImage, String>) + Send + 'static>,
    },
    RunConcurrencyStress {
        ui_thread_id: ThreadId,
        task_count: usize,
        on_done: Box<dyn FnOnce(StressResult) + Send + 'static>,
    },
}

#[derive(Debug, Clone)]
pub struct StressResult {
    pub tasks_completed: usize,
    pub elapsed_ms: u64,
    pub distinct_worker_threads: usize,
    pub all_off_ui_thread: bool,
}

/// Owns a dedicated multi-threaded Tokio runtime strictly isolated from the Slint UI thread.
/// The UI thread NEVER calls `tokio::spawn`; it only sends commands through an unbounded mpsc channel.
pub struct WorkerBridge {
    tx: mpsc::UnboundedSender<WorkerCommand>,
    _runtime: Runtime,
}

impl WorkerBridge {
    pub fn start() -> anyhow::Result<Self> {
        let runtime = Builder::new_multi_thread()
            .worker_threads(4)
            .thread_name("fognas-tokio-worker")
            .enable_all()
            .build()?;

        let (tx, mut rx) = mpsc::unbounded_channel::<WorkerCommand>();

        let handle = runtime.handle().clone();
        runtime.spawn(async move {
            while let Some(cmd) = rx.recv().await {
                match cmd {
                    WorkerCommand::ScanDroppedPaths { paths, on_done } => {
                        handle.spawn_blocking(move || {
                            let t0 = std::time::Instant::now();
                            let results = scan_paths_sync(&paths);
                            let elapsed_ms = t0.elapsed().as_millis() as u64;
                            on_done(results, elapsed_ms);
                        });
                    }
                    WorkerCommand::DecodeImage {
                        path,
                        max_dim,
                        on_done,
                    } => {
                        handle.spawn_blocking(move || {
                            let res = crate::media::heic::decode_image_file(&path, max_dim)
                                .map_err(|e| format!("{e:#}"));
                            on_done(res);
                        });
                    }
                    WorkerCommand::RunConcurrencyStress {
                        ui_thread_id,
                        task_count,
                        on_done,
                    } => {
                        handle.spawn(async move {
                            let t0 = std::time::Instant::now();
                            let mut handles = Vec::with_capacity(task_count);
                            for i in 0..task_count {
                                handles.push(tokio::spawn(async move {
                                    tokio::time::sleep(std::time::Duration::from_millis(
                                        (i % 7) as u64 + 2,
                                    ))
                                    .await;
                                    std::thread::current().id()
                                }));
                            }
                            let mut ids = std::collections::HashSet::new();
                            let mut all_off_ui = true;
                            let mut done = 0usize;
                            for h in handles {
                                if let Ok(tid) = h.await {
                                    done += 1;
                                    if tid == ui_thread_id {
                                        all_off_ui = false;
                                    }
                                    ids.insert(tid);
                                }
                            }
                            on_done(StressResult {
                                tasks_completed: done,
                                elapsed_ms: t0.elapsed().as_millis() as u64,
                                distinct_worker_threads: ids.len(),
                                all_off_ui_thread: all_off_ui,
                            });
                        });
                    }
                }
            }
        });

        Ok(Self {
            tx,
            _runtime: runtime,
        })
    }

    pub fn send(&self, cmd: WorkerCommand) -> bool {
        self.tx.send(cmd).is_ok()
    }
}

fn scan_paths_sync(paths: &[PathBuf]) -> Vec<ScannedDropItem> {
    let mut out = Vec::with_capacity(paths.len());
    for p in paths {
        let name = p
            .file_name()
            .and_then(|s| s.to_str())
            .map(|s| s.to_string())
            .unwrap_or_else(|| p.display().to_string());
        if p.is_dir() {
            let (count, bytes) = walk_dir_stats(p, 0, 32, 50_000);
            out.push(ScannedDropItem {
                path: p.display().to_string(),
                name,
                is_dir: true,
                file_count: count,
                total_bytes: bytes,
            });
        } else {
            let bytes = std::fs::metadata(p).map(|m| m.len()).unwrap_or(0);
            out.push(ScannedDropItem {
                path: p.display().to_string(),
                name,
                is_dir: false,
                file_count: 1,
                total_bytes: bytes,
            });
        }
    }
    out
}

fn walk_dir_stats(dir: &PathBuf, depth: usize, max_depth: usize, max_files: u64) -> (u64, u64) {
    if depth > max_depth {
        return (0, 0);
    }
    let mut count = 0u64;
    let mut bytes = 0u64;
    let Ok(entries) = std::fs::read_dir(dir) else {
        return (0, 0);
    };
    for entry in entries.flatten() {
        if count >= max_files {
            break;
        }
        let path = entry.path();
        if let Ok(meta) = entry.metadata() {
            if meta.is_dir() {
                let (c, b) = walk_dir_stats(&path, depth + 1, max_depth, max_files - count);
                count += c;
                bytes += b;
            } else if meta.is_file() {
                count += 1;
                bytes += meta.len();
            }
        }
    }
    (count, bytes)
}

pub fn format_bytes(bytes: u64) -> String {
    const KIB: f64 = 1024.0;
    const MIB: f64 = KIB * 1024.0;
    const GIB: f64 = MIB * 1024.0;
    let b = bytes as f64;
    if b >= GIB {
        format!("{:.2} GiB", b / GIB)
    } else if b >= MIB {
        format!("{:.2} MiB", b / MIB)
    } else if b >= KIB {
        format!("{:.1} KiB", b / KIB)
    } else {
        format!("{bytes} B")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc as std_mpsc;

    #[test]
    fn worker_runs_strictly_off_caller_thread() {
        let bridge = WorkerBridge::start().expect("start worker");
        let ui_tid = std::thread::current().id();
        let (tx, rx) = std_mpsc::channel();
        assert!(bridge.send(WorkerCommand::RunConcurrencyStress {
            ui_thread_id: ui_tid,
            task_count: 32,
            on_done: Box::new(move |res| {
                let _ = tx.send(res);
            }),
        }));
        let res = rx
            .recv_timeout(std::time::Duration::from_secs(5))
            .expect("stress result");
        assert_eq!(res.tasks_completed, 32);
        assert!(res.all_off_ui_thread);
        assert!(res.distinct_worker_threads >= 1);
    }
}
