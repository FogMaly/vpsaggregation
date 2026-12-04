use anyhow::{anyhow, Context, Result};
use std::path::Path;
use std::time::Instant;

#[derive(Debug, Clone)]
pub struct DecodedImage {
    pub width: u32,
    pub height: u32,
    pub orig_width: u32,
    pub orig_height: u32,
    pub exif_orientation: u16,
    pub rgba: Vec<u8>,
    pub decode_ms: u64,
    pub decoder: String,
}

/// Decodes HEIC / HEIF / JPEG / PNG / WebP / BMP / GIF into RGBA8 pixels, scaled to fit `max_dim`.
/// On Windows, uses native WIC (Windows Imaging Component) first — natively supports iPhone HEIC
/// with EXIF orientation when Microsoft HEIF Image Extension is installed — with graceful fallback
/// to pure-Rust `image` crate (for standard formats) and `ffmpeg` (if available on PATH).
pub fn decode_image_file(path: &Path, max_dim: u32) -> Result<DecodedImage> {
    if !path.exists() {
        return Err(anyhow!("文件不存在: {}", path.display()));
    }

    #[cfg(target_os = "windows")]
    {
        match decode_via_wic(path, max_dim) {
            Ok(img) => return Ok(img),
            Err(wic_err) => {
                // Non-HEIC fallback via pure-Rust `image` crate
                if let Ok(img) = decode_via_image_crate(path, max_dim) {
                    return Ok(img);
                }
                // HEIC fallback via ffmpeg if present
                if let Ok(img) = decode_via_ffmpeg(path, max_dim) {
                    return Ok(img);
                }
                return Err(anyhow!(
                    "Windows WIC 解码失败 ({wic_err:#})。如为 .heic 照片，请确认已安装微软免费「HEIF 图像扩展」或系统 PATH 中存在 ffmpeg。"
                ));
            }
        }
    }

    #[cfg(not(target_os = "windows"))]
    {
        decode_via_image_crate(path, max_dim)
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

fn decode_via_image_crate(path: &Path, max_dim: u32) -> Result<DecodedImage> {
    let t0 = Instant::now();
    let img = image::open(path).with_context(|| format!("image::open {}", path.display()))?;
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
        exif_orientation: 1,
        rgba: rgba.into_raw(),
        decode_ms: t0.elapsed().as_millis() as u64,
        decoder: "Rust image crate".to_string(),
    })
}

fn decode_via_ffmpeg(path: &Path, max_dim: u32) -> Result<DecodedImage> {
    let t0 = Instant::now();
    let probe = std::process::Command::new("ffprobe")
        .args([
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "csv=p=0:s=x",
        ])
        .arg(path)
        .output()
        .context("ffprobe unavailable")?;
    if !probe.status.success() {
        return Err(anyhow!("ffprobe failed"));
    }
    let dims = String::from_utf8_lossy(&probe.stdout);
    let mut parts = dims.trim().split('x');
    let orig_w: u32 = parts.next().and_then(|s| s.parse().ok()).unwrap_or(1024);
    let orig_h: u32 = parts.next().and_then(|s| s.parse().ok()).unwrap_or(768);
    let (dst_w, dst_h) = fit_dimensions(orig_w, orig_h, max_dim);

    let out = std::process::Command::new("ffmpeg")
        .args(["-hide_banner", "-loglevel", "error", "-i"])
        .arg(path)
        .args([
            "-frames:v",
            "1",
            "-vf",
            &format!("scale={dst_w}:{dst_h}"),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgba",
            "-",
        ])
        .output()
        .context("ffmpeg decode unavailable")?;
    let expected = (dst_w as usize) * (dst_h as usize) * 4;
    if !out.status.success() || out.stdout.len() < expected {
        return Err(anyhow!("ffmpeg rawvideo output incomplete"));
    }
    Ok(DecodedImage {
        width: dst_w,
        height: dst_h,
        orig_width: orig_w,
        orig_height: orig_h,
        exif_orientation: 1,
        rgba: out.stdout[..expected].to_vec(),
        decode_ms: t0.elapsed().as_millis() as u64,
        decoder: "FFmpeg CLI 回退".to_string(),
    })
}

#[cfg(target_os = "windows")]
fn decode_via_wic(path: &Path, max_dim: u32) -> Result<DecodedImage> {
    use std::os::windows::ffi::OsStrExt;
    use windows::core::{w, Interface, PCWSTR};
    use windows::Win32::Foundation::{GENERIC_READ, RPC_E_CHANGED_MODE};
    use windows::Win32::Graphics::Imaging::{
        CLSID_WICImagingFactory, GUID_WICPixelFormat32bppRGBA, IWICBitmapSource,
        IWICImagingFactory, WICBitmapDitherTypeNone, WICBitmapInterpolationModeFant,
        WICBitmapPaletteTypeCustom, WICBitmapTransformFlipHorizontal,
        WICBitmapTransformFlipVertical, WICBitmapTransformOptions, WICBitmapTransformRotate180,
        WICBitmapTransformRotate270, WICBitmapTransformRotate90, WICDecodeMetadataCacheOnDemand,
    };
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED,
    };

    let t0 = Instant::now();
    let wide_path: Vec<u16> = path
        .as_os_str()
        .encode_wide()
        .chain(std::iter::once(0))
        .collect();

    unsafe {
        let hr = CoInitializeEx(None, COINIT_MULTITHREADED);
        if hr.is_err() && hr != RPC_E_CHANGED_MODE {
            return Err(anyhow!("CoInitializeEx failed: {hr:?}"));
        }

        let factory: IWICImagingFactory =
            CoCreateInstance(&CLSID_WICImagingFactory, None, CLSCTX_INPROC_SERVER)
                .context("CoCreateInstance(IWICImagingFactory)")?;

        let decoder = factory
            .CreateDecoderFromFilename(
                PCWSTR(wide_path.as_ptr()),
                None,
                GENERIC_READ,
                WICDecodeMetadataCacheOnDemand,
            )
            .with_context(|| format!("WIC CreateDecoderFromFilename({})", path.display()))?;

        let frame = decoder.GetFrame(0).context("WIC GetFrame(0)")?;
        let mut orig_w = 0u32;
        let mut orig_h = 0u32;
        frame.GetSize(&mut orig_w, &mut orig_h).context("WIC GetSize")?;

        // Read EXIF Orientation (tag 274) if present
        let mut exif_orientation: u16 = 1;
        if let Ok(meta) = frame.GetMetadataQueryReader() {
            for query in [w!("/ifd/{ushort=274}"), w!("/app1/ifd/{ushort=274}")] {
                let mut prop = windows::Win32::System::Com::StructuredStorage::PROPVARIANT::default();
                if meta.GetMetadataByName(query, &mut prop).is_ok() {
                    if let Ok(val) = u16::try_from(&prop) {
                        if (1..=8).contains(&val) {
                            exif_orientation = val;
                            break;
                        }
                    }
                }
            }
        }

        let mut source: IWICBitmapSource = frame.cast()?;

        // Apply EXIF flip/rotation if needed
        let transform: Option<WICBitmapTransformOptions> = match exif_orientation {
            2 => Some(WICBitmapTransformFlipHorizontal),
            3 => Some(WICBitmapTransformRotate180),
            4 => Some(WICBitmapTransformFlipVertical),
            5 => Some(WICBitmapTransformOptions(
                WICBitmapTransformRotate90.0 | WICBitmapTransformFlipHorizontal.0,
            )),
            6 => Some(WICBitmapTransformRotate90),
            7 => Some(WICBitmapTransformOptions(
                WICBitmapTransformRotate270.0 | WICBitmapTransformFlipHorizontal.0,
            )),
            8 => Some(WICBitmapTransformRotate270),
            _ => None,
        };

        if let Some(xf) = transform {
            let rotator = factory.CreateBitmapFlipRotator()?;
            rotator.Initialize(&source, xf)?;
            source = rotator.cast()?;
            source.GetSize(&mut orig_w, &mut orig_h)?;
        }

        // Downscale if larger than max_dim
        let (dst_w, dst_h) = fit_dimensions(orig_w, orig_h, max_dim);
        if dst_w != orig_w || dst_h != orig_h {
            let scaler = factory.CreateBitmapScaler()?;
            scaler.Initialize(&source, dst_w, dst_h, WICBitmapInterpolationModeFant)?;
            source = scaler.cast()?;
        }

        // Convert pixel format to 32bpp RGBA
        let converter = factory.CreateFormatConverter()?;
        converter.Initialize(
            &source,
            &GUID_WICPixelFormat32bppRGBA,
            WICBitmapDitherTypeNone,
            None,
            0.0,
            WICBitmapPaletteTypeCustom,
        )?;

        let stride = dst_w
            .checked_mul(4)
            .ok_or_else(|| anyhow!("image stride overflow"))?;
        let buf_len = (stride as usize)
            .checked_mul(dst_h as usize)
            .ok_or_else(|| anyhow!("image buffer overflow"))?;
        let mut rgba = vec![0u8; buf_len];
        converter.CopyPixels(std::ptr::null(), stride, &mut rgba)?;

        Ok(DecodedImage {
            width: dst_w,
            height: dst_h,
            orig_width: orig_w,
            orig_height: orig_h,
            exif_orientation,
            rgba,
            decode_ms: t0.elapsed().as_millis() as u64,
            decoder: "Windows WIC 原生解码".to_string(),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    #[test]
    fn decode_real_heic_sample_if_present() {
        let sample = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("test-assets/sample.heic");
        if !sample.exists() {
            return;
        }
        let decoded = decode_image_file(&sample, 1600).expect("decode real HEIC sample");
        assert!(decoded.width > 0 && decoded.height > 0);
        assert_eq!(
            decoded.rgba.len(),
            (decoded.width as usize) * (decoded.height as usize) * 4
        );
        eprintln!(
            "HEIC_DECODE_OK: orig={}x{}, scaled={}x{}, exif={}, ms={}, decoder={}",
            decoded.orig_width,
            decoded.orig_height,
            decoded.width,
            decoded.height,
            decoded.exif_orientation,
            decoded.decode_ms,
            decoded.decoder
        );
    }
}
