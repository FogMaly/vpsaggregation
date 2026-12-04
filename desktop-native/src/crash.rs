use std::io::Write;
use std::path::PathBuf;

/// Returns FogNAS's standard Windows data directory (`%APPDATA%\FogNAS`), matching `fognas-sidecar`.
pub fn default_data_home() -> PathBuf {
    if let Ok(appdata) = std::env::var("APPDATA") {
        if !appdata.trim().is_empty() {
            return PathBuf::from(appdata).join("FogNAS");
        }
    }
    std::env::temp_dir().join("FogNAS")
}

/// Release builds on Windows run with `windows_subsystem = "windows"` (no console).
/// Install a panic hook that appends timestamp, thread name, panic payload/location,
/// and a full backtrace to `%APPDATA%\FogNAS\crash.log` before aborting.
pub fn install_crash_log(path: PathBuf) {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let default_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        let thread = std::thread::current();
        let ts = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        let entry = format!(
            "[{ts}] [fognas-native] thread '{}' panicked: {info}\n{}\n---\n",
            thread.name().unwrap_or("?"),
            std::backtrace::Backtrace::force_capture(),
        );
        if let Ok(mut f) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&path)
        {
            let _ = f.write_all(entry.as_bytes());
            let _ = f.flush();
        }
        default_hook(info);
    }));
}
