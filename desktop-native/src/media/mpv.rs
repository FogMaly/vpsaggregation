use anyhow::{anyhow, Context, Result};
use libloading::Library;
use std::ffi::{c_char, c_double, c_int, c_ulong, c_void, CStr, CString};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Condvar, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

// ============================================================================
// Raw libmpv C ABI definitions (verified against include/mpv/client.h & render.h)
// ============================================================================

#[repr(C)]
struct MpvHandle {
    _private: [u8; 0],
}

#[repr(C)]
struct MpvRenderContext {
    _private: [u8; 0],
}

#[repr(C)]
struct MpvEvent {
    event_id: c_int,
    error: c_int,
    reply_userdata: u64,
    data: *mut c_void,
}

#[repr(C)]
struct MpvRenderParam {
    param_type: c_int,
    data: *mut c_void,
}

const MPV_FORMAT_STRING: c_int = 1;
const MPV_FORMAT_FLAG: c_int = 3;
const MPV_FORMAT_INT64: c_int = 4;
const MPV_FORMAT_DOUBLE: c_int = 5;

const MPV_EVENT_NONE: c_int = 0;

const MPV_RENDER_PARAM_INVALID: c_int = 0;
const MPV_RENDER_PARAM_API_TYPE: c_int = 1;
const MPV_RENDER_PARAM_BLOCK_FOR_TARGET_TIME: c_int = 12;
const MPV_RENDER_PARAM_SW_SIZE: c_int = 17;
const MPV_RENDER_PARAM_SW_FORMAT: c_int = 18;
const MPV_RENDER_PARAM_SW_STRIDE: c_int = 19;
const MPV_RENDER_PARAM_SW_POINTER: c_int = 20;

const MPV_RENDER_UPDATE_FRAME: u64 = 1 << 0;

type MpvRenderUpdateFn = Option<unsafe extern "C" fn(*mut c_void)>;

type FnClientApiVersion = unsafe extern "C" fn() -> c_ulong;
type FnErrorString = unsafe extern "C" fn(c_int) -> *const c_char;
type FnFree = unsafe extern "C" fn(*mut c_void);
type FnCreate = unsafe extern "C" fn() -> *mut MpvHandle;
type FnInitialize = unsafe extern "C" fn(*mut MpvHandle) -> c_int;
type FnTerminateDestroy = unsafe extern "C" fn(*mut MpvHandle);
type FnSetOptionString = unsafe extern "C" fn(*mut MpvHandle, *const c_char, *const c_char) -> c_int;
type FnCommand = unsafe extern "C" fn(*mut MpvHandle, *const *const c_char) -> c_int;
type FnSetProperty = unsafe extern "C" fn(*mut MpvHandle, *const c_char, c_int, *mut c_void) -> c_int;
type FnGetProperty = unsafe extern "C" fn(*mut MpvHandle, *const c_char, c_int, *mut c_void) -> c_int;
type FnWaitEvent = unsafe extern "C" fn(*mut MpvHandle, c_double) -> *mut MpvEvent;

type FnRenderContextCreate =
    unsafe extern "C" fn(*mut *mut MpvRenderContext, *mut MpvHandle, *mut MpvRenderParam) -> c_int;
type FnRenderContextSetUpdateCallback =
    unsafe extern "C" fn(*mut MpvRenderContext, MpvRenderUpdateFn, *mut c_void);
type FnRenderContextUpdate = unsafe extern "C" fn(*mut MpvRenderContext) -> u64;
type FnRenderContextRender = unsafe extern "C" fn(*mut MpvRenderContext, *mut MpvRenderParam) -> c_int;
type FnRenderContextReportSwap = unsafe extern "C" fn(*mut MpvRenderContext);
type FnRenderContextFree = unsafe extern "C" fn(*mut MpvRenderContext);

struct MpvApi {
    _lib: Library,
    dll_path: PathBuf,
    client_api_version: FnClientApiVersion,
    error_string: FnErrorString,
    free: FnFree,
    create: FnCreate,
    initialize: FnInitialize,
    terminate_destroy: FnTerminateDestroy,
    set_option_string: FnSetOptionString,
    command: FnCommand,
    set_property: FnSetProperty,
    get_property: FnGetProperty,
    wait_event: FnWaitEvent,
    render_context_create: FnRenderContextCreate,
    render_context_set_update_callback: FnRenderContextSetUpdateCallback,
    render_context_update: FnRenderContextUpdate,
    render_context_render: FnRenderContextRender,
    render_context_report_swap: FnRenderContextReportSwap,
    render_context_free: FnRenderContextFree,
}

impl MpvApi {
    fn load() -> Result<Self> {
        let mut candidates: Vec<PathBuf> = Vec::new();
        if let Ok(exe) = std::env::current_exe() {
            if let Some(dir) = exe.parent() {
                candidates.push(dir.join("libmpv-2.dll"));
                candidates.push(dir.join("vendor").join("lgpl-media").join("libmpv-2.dll"));
                if let Some(p1) = dir.parent() {
                    if let Some(p2) = p1.parent() {
                        candidates.push(p2.join("vendor").join("lgpl-media").join("libmpv-2.dll"));
                    }
                }
            }
        }
        candidates.push(
            PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                .join("vendor")
                .join("lgpl-media")
                .join("libmpv-2.dll"),
        );
        candidates.push(PathBuf::from("libmpv-2.dll"));

        let mut last_err = String::new();
        for cand in candidates {
            let exists_or_bare = cand == Path::new("libmpv-2.dll") || cand.exists();
            if !exists_or_bare {
                continue;
            }
            match unsafe { Library::new(&cand) } {
                Ok(lib) => {
                    return unsafe { Self::from_library(lib, cand) };
                }
                Err(e) => {
                    last_err = format!("{}: {e}", cand.display());
                }
            }
        }
        Err(anyhow!(
            "未找到或无法加载 LGPL 版 libmpv-2.dll（请先运行 scripts/build-lgpl-media.sh 放在程序同目录或 vendor/lgpl-media/）: {last_err}"
        ))
    }

    unsafe fn from_library(lib: Library, dll_path: PathBuf) -> Result<Self> {
        macro_rules! load_sym {
            ($name:literal, $ty:ty) => {{
                let s: libloading::Symbol<$ty> = lib
                    .get($name)
                    .with_context(|| format!("missing symbol {:?}", std::str::from_utf8($name)))?;
                *s
            }};
        }

        Ok(Self {
            dll_path,
            client_api_version: load_sym!(b"mpv_client_api_version\0", FnClientApiVersion),
            error_string: load_sym!(b"mpv_error_string\0", FnErrorString),
            free: load_sym!(b"mpv_free\0", FnFree),
            create: load_sym!(b"mpv_create\0", FnCreate),
            initialize: load_sym!(b"mpv_initialize\0", FnInitialize),
            terminate_destroy: load_sym!(b"mpv_terminate_destroy\0", FnTerminateDestroy),
            set_option_string: load_sym!(b"mpv_set_option_string\0", FnSetOptionString),
            command: load_sym!(b"mpv_command\0", FnCommand),
            set_property: load_sym!(b"mpv_set_property\0", FnSetProperty),
            get_property: load_sym!(b"mpv_get_property\0", FnGetProperty),
            wait_event: load_sym!(b"mpv_wait_event\0", FnWaitEvent),
            render_context_create: load_sym!(b"mpv_render_context_create\0", FnRenderContextCreate),
            render_context_set_update_callback: load_sym!(
                b"mpv_render_context_set_update_callback\0",
                FnRenderContextSetUpdateCallback
            ),
            render_context_update: load_sym!(b"mpv_render_context_update\0", FnRenderContextUpdate),
            render_context_render: load_sym!(b"mpv_render_context_render\0", FnRenderContextRender),
            render_context_report_swap: load_sym!(
                b"mpv_render_context_report_swap\0",
                FnRenderContextReportSwap
            ),
            render_context_free: load_sym!(b"mpv_render_context_free\0", FnRenderContextFree),
            _lib: lib,
        })
    }

    fn err_str(&self, code: c_int) -> String {
        unsafe {
            let p = (self.error_string)(code);
            if p.is_null() {
                format!("mpv error {code}")
            } else {
                CStr::from_ptr(p).to_string_lossy().into_owned()
            }
        }
    }

    fn check(&self, code: c_int, op: &str) -> Result<()> {
        if code < 0 {
            Err(anyhow!("{op} failed: {} ({code})", self.err_str(code)))
        } else {
            Ok(())
        }
    }

    fn set_opt(&self, handle: *mut MpvHandle, k: &str, v: &str) -> Result<()> {
        let ck = CString::new(k)?;
        let cv = CString::new(v)?;
        let rc = unsafe { (self.set_option_string)(handle, ck.as_ptr(), cv.as_ptr()) };
        self.check(rc, &format!("set_option({k}={v})"))
    }

    fn run_cmd(&self, handle: *mut MpvHandle, args: &[&str]) -> Result<()> {
        let cstrings: Vec<CString> = args
            .iter()
            .map(|s| CString::new(*s))
            .collect::<std::result::Result<_, _>>()?;
        let mut ptrs: Vec<*const c_char> = cstrings.iter().map(|s| s.as_ptr()).collect();
        ptrs.push(std::ptr::null());
        let rc = unsafe { (self.command)(handle, ptrs.as_ptr()) };
        self.check(rc, &format!("command({:?})", args.first().unwrap_or(&"")))
    }

    fn get_double(&self, handle: *mut MpvHandle, name: &str) -> Option<f64> {
        let ck = CString::new(name).ok()?;
        let mut val: f64 = 0.0;
        let rc = unsafe {
            (self.get_property)(
                handle,
                ck.as_ptr(),
                MPV_FORMAT_DOUBLE,
                (&mut val as *mut f64).cast(),
            )
        };
        if rc >= 0 {
            Some(val)
        } else {
            None
        }
    }

    fn get_i64(&self, handle: *mut MpvHandle, name: &str) -> Option<i64> {
        let ck = CString::new(name).ok()?;
        let mut val: i64 = 0;
        let rc = unsafe {
            (self.get_property)(
                handle,
                ck.as_ptr(),
                MPV_FORMAT_INT64,
                (&mut val as *mut i64).cast(),
            )
        };
        if rc >= 0 {
            Some(val)
        } else {
            None
        }
    }

    fn get_flag(&self, handle: *mut MpvHandle, name: &str) -> Option<bool> {
        let ck = CString::new(name).ok()?;
        let mut val: c_int = 0;
        let rc = unsafe {
            (self.get_property)(
                handle,
                ck.as_ptr(),
                MPV_FORMAT_FLAG,
                (&mut val as *mut c_int).cast(),
            )
        };
        if rc >= 0 {
            Some(val != 0)
        } else {
            None
        }
    }

    fn get_string(&self, handle: *mut MpvHandle, name: &str) -> Option<String> {
        let ck = CString::new(name).ok()?;
        let mut ptr: *mut c_char = std::ptr::null_mut();
        let rc = unsafe {
            (self.get_property)(
                handle,
                ck.as_ptr(),
                MPV_FORMAT_STRING,
                (&mut ptr as *mut *mut c_char).cast(),
            )
        };
        if rc >= 0 && !ptr.is_null() {
            let s = unsafe { CStr::from_ptr(ptr).to_string_lossy().into_owned() };
            unsafe { (self.free)(ptr.cast()) };
            Some(s)
        } else {
            None
        }
    }

    fn set_flag(&self, handle: *mut MpvHandle, name: &str, value: bool) -> Result<()> {
        let ck = CString::new(name)?;
        let mut val: c_int = if value { 1 } else { 0 };
        let rc = unsafe {
            (self.set_property)(
                handle,
                ck.as_ptr(),
                MPV_FORMAT_FLAG,
                (&mut val as *mut c_int).cast(),
            )
        };
        self.check(rc, &format!("set_flag({name})"))
    }

    fn set_double(&self, handle: *mut MpvHandle, name: &str, mut value: f64) -> Result<()> {
        let ck = CString::new(name)?;
        let rc = unsafe {
            (self.set_property)(
                handle,
                ck.as_ptr(),
                MPV_FORMAT_DOUBLE,
                (&mut value as *mut f64).cast(),
            )
        };
        self.check(rc, &format!("set_double({name})"))
    }
}

// ============================================================================
// Public Embedded Player Handle (Zero Arc Cycle, Zero Idle Polling, Dynamic Size)
// ============================================================================

#[derive(Clone)]
pub struct VideoFrame {
    pub width: u32,
    pub height: u32,
    pub rgba: Vec<u8>,
}

#[derive(Debug, Clone, Default)]
#[allow(dead_code)]
pub struct MpvState {
    pub api_version: String,
    #[allow(dead_code)]
    pub mpv_configuration: String,
    pub is_lgpl: bool,
    pub dll_size_mib: f64,
    pub playing: bool,
    pub muted: bool,
    pub time_pos: f64,
    pub duration: f64,
    pub volume: f64,
    pub video_w: u32,
    pub video_h: u32,
    pub render_w: u32,
    pub render_h: u32,
    pub hwdec: String,
    pub fps: f32,
    pub avg_render_ms: f32,
    pub rendered_frames: u64,
    pub last_error: String,
}

#[allow(dead_code)]
enum MpvCmd {
    Load(PathBuf),
    TogglePlay,
    Stop,
    Seek(f64),
    SetVolume(f64),
    ToggleMute,
    Resize(u32, u32),
    Shutdown,
}

struct WakeSignal {
    dirty: Mutex<bool>,
    cv: Condvar,
}

impl WakeSignal {
    fn new() -> Self {
        Self {
            dirty: Mutex::new(false),
            cv: Condvar::new(),
        }
    }
    fn notify(&self) {
        if let Ok(mut g) = self.dirty.lock() {
            *g = true;
            self.cv.notify_one();
        }
    }
    fn wait_timeout(&self, dur: Duration) -> bool {
        if let Ok(mut g) = self.dirty.lock() {
            if !*g {
                if let Ok((guard, _)) = self.cv.wait_timeout(g, dur) {
                    g = guard;
                } else {
                    return false;
                }
            }
            let was_dirty = *g;
            *g = false;
            was_dirty
        } else {
            false
        }
    }
}

unsafe extern "C" fn on_mpv_render_update(ctx: *mut c_void) {
    if !ctx.is_null() {
        let sig = &*(ctx as *const WakeSignal);
        sig.notify();
    }
}

fn align_render_size(w: u32, h: u32) -> (u32, u32) {
    // Clamp to [320..=1920] x [180..=1080], width multiple of 16 so stride (w*4) is 64-byte aligned.
    let cw = w.clamp(320, 1920);
    let ch = h.clamp(180, 1080);
    let rw = ((cw + 15) / 16) * 16;
    let rh = ((ch + 1) / 2) * 2;
    (rw, rh)
}

pub struct EmbeddedMpvPlayer {
    cmd_tx: mpsc::Sender<MpvCmd>,
    latest_frame: Arc<Mutex<Option<VideoFrame>>>,
    state: Arc<Mutex<MpvState>>,
    signal: Arc<WakeSignal>,
    shutdown_flag: Arc<AtomicBool>,
    worker: Option<JoinHandle<()>>,
}

impl EmbeddedMpvPlayer {
    /// Starts a dedicated background libmpv thread.
    /// IMPORTANT: `on_notify` MUST NOT hold an `Arc<EmbeddedMpvPlayer>` (use `Weak` to avoid cycles!).
    pub fn start(
        render_width: u32,
        render_height: u32,
        on_notify: Arc<dyn Fn() + Send + Sync + 'static>,
    ) -> Result<Self> {
        let (rw, rh) = align_render_size(render_width, render_height);

        let (cmd_tx, cmd_rx) = mpsc::channel::<MpvCmd>();
        let latest_frame = Arc::new(Mutex::new(None));
        let state = Arc::new(Mutex::new(MpvState::default()));
        let signal = Arc::new(WakeSignal::new());
        let shutdown_flag = Arc::new(AtomicBool::new(false));
        let (init_tx, init_rx) = mpsc::channel::<Result<MpvState>>();

        let lf_bg = Arc::clone(&latest_frame);
        let st_bg = Arc::clone(&state);
        let sig_bg = Arc::clone(&signal);
        let stop_bg = Arc::clone(&shutdown_flag);

        let worker = std::thread::Builder::new()
            .name("fognas-mpv-thread".into())
            .spawn(move || {
                run_mpv_thread(rw, rh, cmd_rx, lf_bg, st_bg, sig_bg, stop_bg, on_notify, init_tx);
            })
            .context("spawn fognas-mpv-thread")?;

        let init_state = init_rx
            .recv_timeout(Duration::from_secs(8))
            .map_err(|_| anyhow!("libmpv 初始化超时"))??;

        if let Ok(mut g) = state.lock() {
            *g = init_state;
        }

        Ok(Self {
            cmd_tx,
            latest_frame,
            state,
            signal,
            shutdown_flag,
            worker: Some(worker),
        })
    }

    pub fn load_file(&self, path: PathBuf) {
        let _ = self.cmd_tx.send(MpvCmd::Load(path));
        self.signal.notify();
    }

    pub fn toggle_play(&self) {
        let _ = self.cmd_tx.send(MpvCmd::TogglePlay);
        self.signal.notify();
    }

    #[allow(dead_code)]
    pub fn stop(&self) {
        let _ = self.cmd_tx.send(MpvCmd::Stop);
        self.signal.notify();
    }

    pub fn seek(&self, seconds: f64) {
        let _ = self.cmd_tx.send(MpvCmd::Seek(seconds));
        self.signal.notify();
    }

    pub fn set_volume(&self, vol: f64) {
        let _ = self.cmd_tx.send(MpvCmd::SetVolume(vol));
        self.signal.notify();
    }

    pub fn toggle_mute(&self) {
        let _ = self.cmd_tx.send(MpvCmd::ToggleMute);
        self.signal.notify();
    }

    pub fn set_render_size(&self, width: u32, height: u32) {
        let _ = self.cmd_tx.send(MpvCmd::Resize(width, height));
        self.signal.notify();
    }

    pub fn take_latest_frame(&self) -> Option<VideoFrame> {
        self.latest_frame.lock().ok().and_then(|mut g| g.take())
    }

    pub fn snapshot_state(&self) -> MpvState {
        self.state.lock().map(|g| g.clone()).unwrap_or_default()
    }
}

impl Drop for EmbeddedMpvPlayer {
    fn drop(&mut self) {
        self.shutdown_flag.store(true, Ordering::SeqCst);
        let _ = self.cmd_tx.send(MpvCmd::Shutdown);
        self.signal.notify();
        if let Some(h) = self.worker.take() {
            let _ = h.join();
        }
    }
}

fn check_lgpl_configuration(cfg: &str) -> bool {
    // mpv built with -Dgpl=false records "-Dgpl=false" (or "gpl=false") in mpv-configuration,
    // and never records "-Dgpl=true" or "--enable-gpl".
    let lower = cfg.to_ascii_lowercase();
    (lower.contains("gpl=false") || lower.contains("--disable-gpl"))
        && !lower.contains("gpl=true")
        && !lower.contains("--enable-gpl")
}

#[allow(clippy::too_many_arguments)]
fn run_mpv_thread(
    init_rw: u32,
    init_rh: u32,
    cmd_rx: mpsc::Receiver<MpvCmd>,
    latest_frame: Arc<Mutex<Option<VideoFrame>>>,
    state: Arc<Mutex<MpvState>>,
    signal: Arc<WakeSignal>,
    shutdown_flag: Arc<AtomicBool>,
    on_notify: Arc<dyn Fn() + Send + Sync + 'static>,
    init_tx: mpsc::Sender<Result<MpvState>>,
) {
    let api = match MpvApi::load() {
        Ok(a) => a,
        Err(e) => {
            let _ = init_tx.send(Err(e));
            return;
        }
    };

    let dll_size_mib = std::fs::metadata(&api.dll_path)
        .map(|m| (m.len() as f64) / (1024.0 * 1024.0))
        .unwrap_or(0.0);
    let ver_raw = unsafe { (api.client_api_version)() };
    let api_version = format!("{}.{}", ver_raw >> 16, ver_raw & 0xFFFF);

    let handle = unsafe { (api.create)() };
    if handle.is_null() {
        let _ = init_tx.send(Err(anyhow!("mpv_create() returned null")));
        return;
    }

    let setup_res = (|| -> Result<(*mut MpvRenderContext, String, bool)> {
        api.set_opt(handle, "vo", "libmpv")?;
        let _ = api.set_opt(handle, "hwdec", "auto-copy");
        let _ = api.set_opt(handle, "sws-fast", "yes");
        let _ = api.set_opt(handle, "idle", "yes");
        let _ = api.set_opt(handle, "keep-open", "yes");
        let _ = api.set_opt(handle, "osc", "no");
        let _ = api.set_opt(handle, "osd-level", "0");
        let _ = api.set_opt(handle, "video-timing-offset", "0");
        let _ = api.set_opt(handle, "volume", "70");
        let _ = api.set_opt(handle, "loop-file", "inf");

        let rc = unsafe { (api.initialize)(handle) };
        api.check(rc, "mpv_initialize")?;

        let mpv_cfg = api
            .get_string(handle, "mpv-configuration")
            .unwrap_or_default();
        let is_lgpl = check_lgpl_configuration(&mpv_cfg);

        let api_type = CString::new("sw")?;
        let mut params = [
            MpvRenderParam {
                param_type: MPV_RENDER_PARAM_API_TYPE,
                data: api_type.as_ptr() as *mut c_void,
            },
            MpvRenderParam {
                param_type: MPV_RENDER_PARAM_INVALID,
                data: std::ptr::null_mut(),
            },
        ];
        let mut rctx: *mut MpvRenderContext = std::ptr::null_mut();
        let rc = unsafe { (api.render_context_create)(&mut rctx, handle, params.as_mut_ptr()) };
        api.check(rc, "mpv_render_context_create(sw)")?;

        unsafe {
            (api.render_context_set_update_callback)(
                rctx,
                Some(on_mpv_render_update),
                Arc::as_ptr(&signal) as *mut c_void,
            );
        }
        Ok((rctx, mpv_cfg, is_lgpl))
    })();

    let (rctx, mpv_configuration, is_lgpl) = match setup_res {
        Ok(v) => v,
        Err(e) => {
            unsafe { (api.terminate_destroy)(handle) };
            let _ = init_tx.send(Err(e));
            return;
        }
    };

    let mut rw = init_rw;
    let mut rh = init_rh;
    let initial = MpvState {
        api_version,
        mpv_configuration,
        is_lgpl,
        dll_size_mib,
        volume: 70.0,
        render_w: rw,
        render_h: rh,
        ..Default::default()
    };
    let _ = init_tx.send(Ok(initial));

    let mut stride: usize = (rw as usize) * 4;
    let mut pixel_buf = vec![0u8; stride * (rh as usize)];
    let sw_fmt = CString::new("rgb0").expect("cstr");

    let mut frame_seq: u64 = 0;
    let mut fps_window_start = Instant::now();
    let mut fps_window_frames: u32 = 0;
    let mut current_fps: f32 = 0.0;
    let mut ema_render_ms: f32 = 0.0;
    let mut last_state_poll = Instant::now() - Duration::from_secs(1);
    let mut force_redraw = false;

    while !shutdown_flag.load(Ordering::Relaxed) {
        // 1. Drain commands
        let mut should_exit = false;
        let mut state_dirty = false;
        while let Ok(cmd) = cmd_rx.try_recv() {
            state_dirty = true;
            match cmd {
                MpvCmd::Load(path) => {
                    let s = path.to_string_lossy().into_owned();
                    if let Err(e) = api.run_cmd(handle, &["loadfile", &s, "replace"]) {
                        if let Ok(mut g) = state.lock() {
                            g.last_error = format!("{e:#}");
                        }
                    } else {
                        let _ = api.set_flag(handle, "pause", false);
                        if let Ok(mut g) = state.lock() {
                            g.last_error.clear();
                        }
                    }
                }
                MpvCmd::TogglePlay => {
                    let paused = api.get_flag(handle, "pause").unwrap_or(false);
                    let _ = api.set_flag(handle, "pause", !paused);
                }
                MpvCmd::Stop => {
                    let _ = api.run_cmd(handle, &["stop"]);
                    current_fps = 0.0;
                }
                MpvCmd::Seek(sec) => {
                    let val = format!("{:.3}", sec.max(0.0));
                    let _ = api.run_cmd(handle, &["seek", &val, "absolute"]);
                    force_redraw = true;
                }
                MpvCmd::SetVolume(vol) => {
                    let _ = api.set_double(handle, "volume", vol.clamp(0.0, 150.0));
                }
                MpvCmd::ToggleMute => {
                    let muted = api.get_flag(handle, "mute").unwrap_or(false);
                    let _ = api.set_flag(handle, "mute", !muted);
                }
                MpvCmd::Resize(new_w, new_h) => {
                    let (nw, nh) = align_render_size(new_w, new_h);
                    if nw != rw || nh != rh {
                        rw = nw;
                        rh = nh;
                        stride = (rw as usize) * 4;
                        pixel_buf.resize(stride * (rh as usize), 0);
                        force_redraw = true;
                    }
                }
                MpvCmd::Shutdown => {
                    should_exit = true;
                    break;
                }
            }
        }
        if should_exit {
            break;
        }

        // 2. Drain mpv event queue (non-blocking)
        loop {
            let ev = unsafe { (api.wait_event)(handle, 0.0) };
            if ev.is_null() || unsafe { (*ev).event_id } == MPV_EVENT_NONE {
                break;
            }
            state_dirty = true;
        }

        // 3. Render video frame if libmpv signaled an update (or viewport resized while paused)
        let flags = unsafe { (api.render_context_update)(rctx) };
        let idle_now = api.get_flag(handle, "idle-active").unwrap_or(true);
        let paused_now = api.get_flag(handle, "pause").unwrap_or(true);
        let active_playback = !idle_now && !paused_now;

        if !idle_now && ((flags & MPV_RENDER_UPDATE_FRAME) != 0 || force_redraw) {
            force_redraw = false;
            let t0 = Instant::now();
            let mut sw_size: [c_int; 2] = [rw as c_int, rh as c_int];
            let mut sw_stride: usize = stride;
            let mut block_target: c_int = 0;

            let mut render_params = [
                MpvRenderParam {
                    param_type: MPV_RENDER_PARAM_SW_SIZE,
                    data: sw_size.as_mut_ptr().cast(),
                },
                MpvRenderParam {
                    param_type: MPV_RENDER_PARAM_SW_FORMAT,
                    data: sw_fmt.as_ptr() as *mut c_void,
                },
                MpvRenderParam {
                    param_type: MPV_RENDER_PARAM_SW_STRIDE,
                    data: (&mut sw_stride as *mut usize).cast(),
                },
                MpvRenderParam {
                    param_type: MPV_RENDER_PARAM_SW_POINTER,
                    data: pixel_buf.as_mut_ptr().cast(),
                },
                MpvRenderParam {
                    param_type: MPV_RENDER_PARAM_BLOCK_FOR_TARGET_TIME,
                    data: (&mut block_target as *mut c_int).cast(),
                },
                MpvRenderParam {
                    param_type: MPV_RENDER_PARAM_INVALID,
                    data: std::ptr::null_mut(),
                },
            ];

            let rc = unsafe { (api.render_context_render)(rctx, render_params.as_mut_ptr()) };
            if rc >= 0 {
                unsafe { (api.render_context_report_swap)(rctx) };
                for px in pixel_buf.chunks_exact_mut(4) {
                    px[3] = 255;
                }
                let render_ms = t0.elapsed().as_secs_f32() * 1000.0;
                ema_render_ms = if ema_render_ms == 0.0 {
                    render_ms
                } else {
                    ema_render_ms * 0.85 + render_ms * 0.15
                };
                frame_seq += 1;
                fps_window_frames += 1;
                let elapsed_fps = fps_window_start.elapsed().as_secs_f32();
                if elapsed_fps >= 0.5 {
                    current_fps = (fps_window_frames as f32) / elapsed_fps;
                    fps_window_frames = 0;
                    fps_window_start = Instant::now();
                }

                if let Ok(mut slot) = latest_frame.lock() {
                    *slot = Some(VideoFrame {
                        width: rw,
                        height: rh,
                        rgba: pixel_buf.clone(),
                    });
                }
                if let Ok(mut g) = state.lock() {
                    g.fps = current_fps;
                    g.avg_render_ms = ema_render_ms;
                    g.rendered_frames = frame_seq;
                    g.render_w = rw;
                    g.render_h = rh;
                }
                on_notify();
            }
        }

        // 4. Refresh playback metadata ONLY while actively playing or right after a command/event
        if state_dirty || (active_playback && last_state_poll.elapsed() >= Duration::from_millis(125)) {
            last_state_poll = Instant::now();
            let muted = api.get_flag(handle, "mute").unwrap_or(false);
            let pos = api.get_double(handle, "time-pos").unwrap_or(0.0);
            let dur = api.get_double(handle, "duration").unwrap_or(0.0);
            let vol = api.get_double(handle, "volume").unwrap_or(70.0);
            let vw = api.get_i64(handle, "video-params/w").unwrap_or(0).max(0) as u32;
            let vh = api.get_i64(handle, "video-params/h").unwrap_or(0).max(0) as u32;
            let hwdec = api
                .get_string(handle, "hwdec-current")
                .unwrap_or_else(|| "no".into());

            if let Ok(mut g) = state.lock() {
                g.playing = active_playback;
                g.muted = muted;
                g.time_pos = pos;
                g.duration = dur;
                g.volume = vol;
                g.video_w = vw;
                g.video_h = vh;
                g.render_w = rw;
                g.render_h = rh;
                g.hwdec = hwdec;
                g.fps = current_fps;
                g.avg_render_ms = ema_render_ms;
                g.rendered_frames = frame_seq;
            }
            on_notify();
        }

        // Zero idle polling: park cleanly when paused/idle; short wait only during active playback.
        let wait_dur = if active_playback {
            Duration::from_millis(16)
        } else {
            Duration::from_secs(60)
        };
        signal.wait_timeout(wait_dur);
    }

    // Strict teardown order required by libmpv render.h
    unsafe {
        (api.render_context_set_update_callback)(rctx, None, std::ptr::null_mut());
        (api.render_context_free)(rctx);
        (api.terminate_destroy)(handle);
    }
}

pub fn format_time_mmss(sec: f64) -> String {
    if !sec.is_finite() || sec < 0.0 {
        return "00:00".into();
    }
    let total = sec.floor() as u64;
    let m = total / 60;
    let s = total % 60;
    format!("{m:02}:{s:02}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mpv_loads_lgpl_dll_verifies_no_gpl_and_renders_1080p() {
        let sample = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("test-assets/sample_av.mp4");
        assert!(
            sample.exists(),
            "missing required video test asset: {}",
            sample.display()
        );

        let player =
            EmbeddedMpvPlayer::start(960, 540, Arc::new(|| {})).expect("start LGPL libmpv");
        let init = player.snapshot_state();
        assert!(
            init.is_lgpl,
            "REFUSED: loaded libmpv-2.dll is NOT LGPL! mpv-configuration={}",
            init.mpv_configuration
        );

        player.set_volume(0.0);
        player.set_render_size(1920, 1080);
        player.load_file(sample);

        let deadline = Instant::now() + Duration::from_secs(8);
        let mut got_1080p_non_black = false;
        while Instant::now() < deadline {
            if let Some(frame) = player.take_latest_frame() {
                if frame.width == 1920 && frame.height == 1080 {
                    assert_eq!(frame.rgba.len(), 1920 * 1080 * 4);
                    let non_zero = frame
                        .rgba
                        .chunks_exact(4)
                        .any(|p| p[0] > 8 || p[1] > 8 || p[2] > 8);
                    assert_eq!(frame.rgba[3], 255);
                    if non_zero && player.snapshot_state().rendered_frames >= 10 {
                        got_1080p_non_black = true;
                        break;
                    }
                }
            }
            std::thread::sleep(Duration::from_millis(20));
        }

        let st = player.snapshot_state();
        eprintln!(
            "LGPL_LIBMPV_1080P_OK: api={} lgpl={} dll_mib={:.2} video={}x{} render={}x{} dur={:.1}s frames={} render_ms={:.2} hwdec={}",
            st.api_version,
            st.is_lgpl,
            st.dll_size_mib,
            st.video_w,
            st.video_h,
            st.render_w,
            st.render_h,
            st.duration,
            st.rendered_frames,
            st.avg_render_ms,
            st.hwdec
        );
        assert!(got_1080p_non_black, "expected real non-black 1080p frames from LGPL libmpv");
        assert!(st.duration > 10.0, "expected valid duration, got {}", st.duration);

        // Verify clean stop and Drop teardown
        player.stop();
        drop(player);
    }
}
