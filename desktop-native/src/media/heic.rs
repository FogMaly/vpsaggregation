use anyhow::{anyhow, Context, Result};
use libloading::Library;
use std::ffi::{c_char, c_int, c_void, CStr};
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::Instant;

#[derive(Debug, Clone)]
pub struct DecodedImage {
    pub width: u32,
    pub height: u32,
    pub orig_width: u32,
    pub orig_height: u32,
    pub rotation_note: String,
    pub rgba: Vec<u8>,
    pub decode_ms: u64,
    pub decoder: String,
}

// ============================================================================
// Dynamic LGPL-3.0 libheif.dll C ABI (libde265 + dav1d built-in, zero OS HEVC extension!)
// Verified against vendor/lgpl-media/include/libheif/heif.h (v1.19.5)
// ============================================================================

#[repr(C)]
struct HeifContext {
    _private: [u8; 0],
}

#[repr(C)]
struct HeifImageHandle {
    _private: [u8; 0],
}

#[repr(C)]
struct HeifImage {
    _private: [u8; 0],
}

#[repr(C)]
struct HeifError {
    code: c_int,
    subcode: c_int,
    message: *const c_char,
}

const HEIF_ERROR_OK: c_int = 0;
const HEIF_COLORSPACE_RGB: c_int = 1;
const HEIF_CHROMA_INTERLEAVED_RGBA: c_int = 11;
const HEIF_CHANNEL_INTERLEAVED: c_int = 10;

type FnGetVersion = unsafe extern "C" fn() -> *const c_char;
type FnContextAlloc = unsafe extern "C" fn() -> *mut HeifContext;
type FnContextFree = unsafe extern "C" fn(*mut HeifContext);
type FnContextReadMemory =
    unsafe extern "C" fn(*mut HeifContext, *const c_void, usize, *const c_void) -> HeifError;
type FnGetPrimaryHandle =
    unsafe extern "C" fn(*mut HeifContext, *mut *mut HeifImageHandle) -> HeifError;
type FnHandleRelease = unsafe extern "C" fn(*const HeifImageHandle);
type FnDecodeImage = unsafe extern "C" fn(
    *const HeifImageHandle,
    *mut *mut HeifImage,
    c_int,
    c_int,
    *const c_void,
) -> HeifError;
type FnImageGetWidth = unsafe extern "C" fn(*const HeifImage, c_int) -> c_int;
type FnImageGetHeight = unsafe extern "C" fn(*const HeifImage, c_int) -> c_int;
type FnImageGetPlaneRo = unsafe extern "C" fn(*const HeifImage, c_int, *mut c_int) -> *const u8;
type FnImageRelease = unsafe extern "C" fn(*const HeifImage);

struct HeifApi {
    _lib: Library,
    version: String,
    context_alloc: FnContextAlloc,
    context_free: FnContextFree,
    context_read_memory: FnContextReadMemory,
    get_primary_handle: FnGetPrimaryHandle,
    handle_release: FnHandleRelease,
    decode_image: FnDecodeImage,
    image_get_width: FnImageGetWidth,
    image_get_height: FnImageGetHeight,
    image_get_plane_ro: FnImageGetPlaneRo,
    image_release: FnImageRelease,
}

unsafe impl Send for HeifApi {}
unsafe impl Sync for HeifApi {}

static HEIF_API: OnceLock<std::result::Result<HeifApi, String>> = OnceLock::new();

impl HeifApi {
    fn global() -> Result<&'static HeifApi> {
        let res = HEIF_API.get_or_init(|| Self::load().map_err(|e| format!("{e:#}")));
        match res {
            Ok(api) => Ok(api),
            Err(msg) => Err(anyhow!("{msg}")),
        }
    }

    fn load() -> Result<Self> {
        let mut candidates: Vec<PathBuf> = Vec::new();
        if let Ok(exe) = std::env::current_exe() {
            if let Some(dir) = exe.parent() {
                candidates.push(dir.join("libheif.dll"));
                candidates.push(dir.join("vendor").join("lgpl-media").join("libheif.dll"));
                if let Some(p1) = dir.parent() {
                    if let Some(p2) = p1.parent() {
                        candidates.push(p2.join("vendor").join("lgpl-media").join("libheif.dll"));
                    }
                }
            }
        }
        candidates.push(
            PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                .join("vendor")
                .join("lgpl-media")
                .join("libheif.dll"),
        );
        candidates.push(PathBuf::from("libheif.dll"));

        let mut last_err = String::new();
        for cand in candidates {
            let exists_or_bare = cand == Path::new("libheif.dll") || cand.exists();
            if !exists_or_bare {
                continue;
            }
            match unsafe { Library::new(&cand) } {
                Ok(lib) => return unsafe { Self::from_library(lib) },
                Err(e) => last_err = format!("{}: {e}", cand.display()),
            }
        }
        Err(anyhow!(
            "未找到 LGPL 版 libheif.dll（请运行 scripts/build-lgpl-media.sh 放在同目录或 vendor/lgpl-media/）: {last_err}"
        ))
    }

    unsafe fn from_library(lib: Library) -> Result<Self> {
        macro_rules! load_sym {
            ($name:literal, $ty:ty) => {{
                let s: libloading::Symbol<$ty> = lib
                    .get($name)
                    .with_context(|| format!("missing symbol {:?}", std::str::from_utf8($name)))?;
                *s
            }};
        }

        let get_version: FnGetVersion = load_sym!(b"heif_get_version\0", FnGetVersion);
        let ver_ptr = get_version();
        let version = if ver_ptr.is_null() {
            "unknown".into()
        } else {
            CStr::from_ptr(ver_ptr).to_string_lossy().into_owned()
        };

        Ok(Self {
            version,
            context_alloc: load_sym!(b"heif_context_alloc\0", FnContextAlloc),
            context_free: load_sym!(b"heif_context_free\0", FnContextFree),
            context_read_memory: load_sym!(
                b"heif_context_read_from_memory_without_copy\0",
                FnContextReadMemory
            ),
            get_primary_handle: load_sym!(
                b"heif_context_get_primary_image_handle\0",
                FnGetPrimaryHandle
            ),
            handle_release: load_sym!(b"heif_image_handle_release\0", FnHandleRelease),
            decode_image: load_sym!(b"heif_decode_image\0", FnDecodeImage),
            image_get_width: load_sym!(b"heif_image_get_width\0", FnImageGetWidth),
            image_get_height: load_sym!(b"heif_image_get_height\0", FnImageGetHeight),
            image_get_plane_ro: load_sym!(b"heif_image_get_plane_readonly\0", FnImageGetPlaneRo),
            image_release: load_sym!(b"heif_image_release\0", FnImageRelease),
            _lib: lib,
        })
    }

    fn check(err: HeifError, op: &str) -> Result<()> {
        if err.code == HEIF_ERROR_OK {
            return Ok(());
        }
        let msg = if err.message.is_null() {
            "unknown error".to_string()
        } else {
            unsafe { CStr::from_ptr(err.message).to_string_lossy().into_owned() }
        };
        Err(anyhow!("{op} failed: {msg} (code={}, sub={})", err.code, err.subcode))
    }
}

fn is_heif_or_avif(path: &Path, header: &[u8]) -> bool {
    if let Some(ext) = path.extension().and_then(|s| s.to_str()) {
        if matches!(
            ext.to_ascii_lowercase().as_str(),
            "heic" | "heif" | "hif" | "avif"
        ) {
            return true;
        }
    }
    // Also detect ISO-BMFF ftyp box ('ftypheic', 'ftypmif1', 'ftypavif', ...)
    if header.len() >= 12 && &header[4..8] == b"ftyp" {
        let brand = &header[8..12];
        return matches!(brand, b"heic" | b"heix" | b"hevc" | b"mif1" | b"msf1" | b"avif" | b"avis");
    }
    false
}

/// Decodes HEIC / HEIF / AVIF / JPEG / PNG / WebP / BMP / GIF into upright RGBA8 pixels.
/// - HEIC / HEIF / AVIF: decoded strictly by our bundled LGPL `libheif.dll` (built-in `libde265` + `dav1d`).
///   Works on ANY Windows 10/11 PC with ZERO paid Microsoft HEVC extensions and ZERO subprocess flashes.
///   `libheif` automatically applies ISO/IEC 23008-12 `irot`/`imir` transforms (never double-rotating iPhone portraits).
/// - Standard images (JPEG/PNG/WebP/BMP/GIF): decoded by pure-Rust `image` crate (zero OS dependencies).
pub fn decode_image_file(path: &Path, max_dim: u32) -> Result<DecodedImage> {
    if !path.exists() {
        return Err(anyhow!("文件不存在: {}", path.display()));
    }
    let bytes = std::fs::read(path).with_context(|| format!("read {}", path.display()))?;
    if is_heif_or_avif(path, &bytes) {
        decode_via_libheif(&bytes, max_dim)
    } else {
        decode_via_image_crate(&bytes, max_dim)
    }
}

fn fit_dimensions(w: u32, h: u32, max_dim: u32) -> (u32, u32) {
    if max_dim == 0 || (w <= max_dim && h <= max_dim) {
        return (w.max(1), h.max(1));
    }
    let scale = (max_dim as f64) / (w.max(h) as f64);
    let nw = ((w as f64) * scale).round().max(1.0) as u32;
    let nh = ((h as f64) * scale).round().max(1.0) as u32;
    (nw, nh)
}

fn decode_via_libheif(bytes: &[u8], max_dim: u32) -> Result<DecodedImage> {
    let t0 = Instant::now();
    let api = HeifApi::global()?;

    unsafe {
        let ctx = (api.context_alloc)();
        if ctx.is_null() {
            return Err(anyhow!("heif_context_alloc returned null"));
        }

        struct CtxGuard(&'static HeifApi, *mut HeifContext);
        impl Drop for CtxGuard {
            fn drop(&mut self) {
                unsafe { (self.0.context_free)(self.1) };
            }
        }
        let _ctx_guard = CtxGuard(api, ctx);

        HeifApi::check(
            (api.context_read_memory)(ctx, bytes.as_ptr().cast(), bytes.len(), std::ptr::null()),
            "heif_context_read_from_memory_without_copy",
        )?;

        let mut handle: *mut HeifImageHandle = std::ptr::null_mut();
        HeifApi::check(
            (api.get_primary_handle)(ctx, &mut handle),
            "heif_context_get_primary_image_handle",
        )?;

        struct HandleGuard(&'static HeifApi, *mut HeifImageHandle);
        impl Drop for HandleGuard {
            fn drop(&mut self) {
                if !self.1.is_null() {
                    unsafe { (self.0.handle_release)(self.1) };
                }
            }
        }
        let _handle_guard = HandleGuard(api, handle);

        // Passing NULL options enables libheif's spec-compliant automatic irot/imir/clap transforms.
        let mut img: *mut HeifImage = std::ptr::null_mut();
        HeifApi::check(
            (api.decode_image)(
                handle,
                &mut img,
                HEIF_COLORSPACE_RGB,
                HEIF_CHROMA_INTERLEAVED_RGBA,
                std::ptr::null(),
            ),
            "heif_decode_image",
        )?;

        struct ImgGuard(&'static HeifApi, *mut HeifImage);
        impl Drop for ImgGuard {
            fn drop(&mut self) {
                if !self.1.is_null() {
                    unsafe { (self.0.image_release)(self.1) };
                }
            }
        }
        let _img_guard = ImgGuard(api, img);

        let orig_w = (api.image_get_width)(img, HEIF_CHANNEL_INTERLEAVED);
        let orig_h = (api.image_get_height)(img, HEIF_CHANNEL_INTERLEAVED);
        if orig_w <= 0 || orig_h <= 0 {
            return Err(anyhow!("invalid decoded HEIF dimensions {orig_w}x{orig_h}"));
        }
        let orig_w = orig_w as u32;
        let orig_h = orig_h as u32;

        let mut stride: c_int = 0;
        let plane = (api.image_get_plane_ro)(img, HEIF_CHANNEL_INTERLEAVED, &mut stride);
        if plane.is_null() || stride < (orig_w as c_int) * 4 {
            return Err(anyhow!("invalid HEIF plane pointer or stride={stride}"));
        }

        let row_bytes = (orig_w as usize) * 4;
        let stride_usize = stride as usize;
        let mut tight_rgba = vec![0u8; row_bytes * (orig_h as usize)];
        for y in 0..(orig_h as usize) {
            let src = std::slice::from_raw_parts(plane.add(y * stride_usize), row_bytes);
            tight_rgba[y * row_bytes..(y + 1) * row_bytes].copy_from_slice(src);
        }

        let (dst_w, dst_h) = fit_dimensions(orig_w, orig_h, max_dim);
        let final_rgba = if dst_w != orig_w || dst_h != orig_h {
            let src_img = image::RgbaImage::from_raw(orig_w, orig_h, tight_rgba)
                .ok_or_else(|| anyhow!("RgbaImage::from_raw failed"))?;
            image::imageops::resize(
                &src_img,
                dst_w,
                dst_h,
                image::imageops::FilterType::Triangle,
            )
            .into_raw()
        } else {
            tight_rgba
        };

        let orientation_label = if orig_h > orig_w {
            "竖图(HEIF irot 自动校正)"
        } else {
            "横图(HEIF irot 自动校正)"
        };

        Ok(DecodedImage {
            width: dst_w,
            height: dst_h,
            orig_width: orig_w,
            orig_height: orig_h,
            rotation_note: orientation_label.into(),
            rgba: final_rgba,
            decode_ms: t0.elapsed().as_millis() as u64,
            decoder: format!("LGPL libheif {} (内置 libde265+dav1d，零系统扩展)", api.version),
        })
    }
}

fn decode_via_image_crate(bytes: &[u8], max_dim: u32) -> Result<DecodedImage> {
    let t0 = Instant::now();
    let img = image::load_from_memory(bytes).context("image::load_from_memory")?;
    let (orig_w, orig_h) = (img.width(), img.height());
    let (dst_w, dst_h) = fit_dimensions(orig_w, orig_h, max_dim);
    let resized = if dst_w != orig_w || dst_h != orig_h {
        img.resize_exact(dst_w, dst_h, image::imageops::FilterType::Triangle)
    } else {
        img
    };
    let rgba = resized.to_rgba8();
    Ok(DecodedImage {
        width: rgba.width(),
        height: rgba.height(),
        orig_width: orig_w,
        orig_height: orig_h,
        rotation_note: "标准图像".into(),
        rgba: rgba.into_raw(),
        decode_ms: t0.elapsed().as_millis() as u64,
        decoder: "纯 Rust image crate".to_string(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decode_landscape_heic_via_bundled_lgpl_libheif() {
        let sample = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("test-assets/sample.heic");
        assert!(
            sample.exists(),
            "missing required landscape HEIC test asset: {}",
            sample.display()
        );
        let decoded = decode_image_file(&sample, 1600).expect("decode landscape HEIC via libheif");
        assert!(decoded.decoder.contains("libheif"), "must use bundled LGPL libheif, got {}", decoded.decoder);
        assert_eq!(decoded.orig_width, 3992);
        assert_eq!(decoded.orig_height, 2992);
        assert!(decoded.width > decoded.height, "landscape sample must stay landscape");
        assert_eq!(
            decoded.rgba.len(),
            (decoded.width as usize) * (decoded.height as usize) * 4
        );
        eprintln!(
            "HEIC_LANDSCAPE_LGPL_OK: orig={}x{}, scaled={}x{}, ms={}, decoder={}",
            decoded.orig_width,
            decoded.orig_height,
            decoded.width,
            decoded.height,
            decoded.decode_ms,
            decoded.decoder
        );
    }

    #[test]
    fn decode_portrait_iphone_heic_applies_irot_upright() {
        let sample =
            PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("test-assets/portrait_iphone.heic");
        assert!(
            sample.exists(),
            "missing required portrait iPhone HEIC test asset: {}",
            sample.display()
        );
        // Raw coded pixels in Issue 487.heic are 4032x3024 with HEIF irot=270 (90 CW portrait).
        // Spec-compliant decoding MUST rotate once to upright 3024x4032 (height > width).
        let decoded = decode_image_file(&sample, 1600).expect("decode portrait iPhone HEIC");
        assert!(decoded.decoder.contains("libheif"));
        assert_eq!(
            decoded.orig_width, 3024,
            "expected upright portrait orig_width=3024 (after irot=270), got {}x{}",
            decoded.orig_width, decoded.orig_height
        );
        assert_eq!(
            decoded.orig_height, 4032,
            "expected upright portrait orig_height=4032 (after irot=270), got {}x{}",
            decoded.orig_width, decoded.orig_height
        );
        assert!(decoded.height > decoded.width, "scaled portrait image must have height > width");
        assert_eq!(
            decoded.rgba.len(),
            (decoded.width as usize) * (decoded.height as usize) * 4
        );
        eprintln!(
            "HEIC_PORTRAIT_ROTATION_OK: orig={}x{} (coded 4032x3024 + irot=270), scaled={}x{}, ms={}, decoder={}",
            decoded.orig_width,
            decoded.orig_height,
            decoded.width,
            decoded.height,
            decoded.decode_ms,
            decoded.decoder
        );
    }
}
