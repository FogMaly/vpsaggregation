use std::path::Path;

pub fn format_bytes(bytes: u64) -> String {
    const KIB: f64 = 1024.0;
    const MIB: f64 = KIB * 1024.0;
    const GIB: f64 = MIB * 1024.0;
    const TIB: f64 = GIB * 1024.0;
    let b = bytes as f64;
    if b >= TIB {
        format!("{:.2} TiB", b / TIB)
    } else if b >= GIB {
        format!("{:.2} GiB", b / GIB)
    } else if b >= MIB {
        format!("{:.2} MiB", b / MIB)
    } else if b >= KIB {
        format!("{:.1} KiB", b / KIB)
    } else {
        format!("{bytes} B")
    }
}

pub fn format_speed_mbps(mbps: f64) -> String {
    if !mbps.is_finite() || mbps <= 0.01 {
        "0.0 Mbps".into()
    } else if mbps >= 1000.0 {
        format!("{:.2} Gbps", mbps / 1000.0)
    } else {
        format!("{mbps:.1} Mbps")
    }
}

pub fn format_eta(eta_sec: Option<f64>) -> String {
    let Some(s) = eta_sec else {
        return "估算中...".into();
    };
    if !s.is_finite() || s <= 0.0 {
        return "即将完成".into();
    }
    let total = s.ceil() as u64;
    let h = total / 3600;
    let m = (total % 3600) / 60;
    let sec = total % 60;
    if h > 0 {
        format!("剩余 {h}h {m:02}m {sec:02}s")
    } else if m > 0 {
        format!("剩余 {m}m {sec:02}s")
    } else {
        format!("剩余 {sec}s")
    }
}

pub fn format_timestamp_short(raw: &str) -> String {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return String::new();
    }
    // Trim ISO-8601 "2026-12-04T16:12:00.123Z" -> "2026-12-04 16:12"
    if trimmed.len() >= 16 && trimmed.as_bytes()[10] == b'T' {
        return format!("{} {}", &trimmed[..10], &trimmed[11..16]);
    }
    trimmed.chars().take(19).collect()
}

pub fn nas_entry_glyph(kind: &str, name: &str) -> &'static str {
    match kind {
        "volume" => "卷",
        "dir" => "夹",
        _ => {
            let ext = Path::new(name)
                .extension()
                .and_then(|s| s.to_str())
                .map(|s| s.to_ascii_lowercase())
                .unwrap_or_default();
            match ext.as_str() {
                "heic" | "heif" | "jpg" | "jpeg" | "png" | "webp" | "gif" | "avif" | "bmp" => "图",
                "mp4" | "mkv" | "mov" | "avi" | "webm" | "ts" | "flv" => "视",
                "mp3" | "flac" | "wav" | "m4a" | "aac" | "ogg" => "音",
                "zip" | "7z" | "rar" | "tar" | "gz" | "xz" => "包",
                "pdf" | "doc" | "docx" | "xls" | "xlsx" | "md" | "txt" => "文",
                _ => "档",
            }
        }
    }
}

/// Extracts `(targetVolume, targetAccount, targetFolder)` from a live NAS browse path
/// like `"volume3/FogMaly/同步/DJI_001"` so both single-file and FGMB micro-bundle uploads
/// land accurately without duplicating volume/account segments.
pub fn split_nas_upload_target(
    nas_path: &str,
) -> (Option<String>, Option<String>, Option<String>) {
    let clean = nas_path.trim().trim_matches('/');
    if clean.is_empty() {
        return (None, None, None);
    }
    let parts: Vec<&str> = clean.split('/').filter(|s| !s.is_empty()).collect();
    if parts.is_empty() {
        return (None, None, None);
    }
    if parts[0].starts_with("volume") {
        let vol = Some(parts[0].to_string());
        let acc = parts.get(1).map(|s| (*s).to_string());
        let full = Some(parts.join("/"));
        (vol, acc, full)
    } else {
        (None, None, Some(parts.join("/")))
    }
}

pub fn is_image_ext(path: &Path) -> bool {
    matches!(
        path.extension()
            .and_then(|s| s.to_str())
            .map(|s| s.to_ascii_lowercase())
            .as_deref(),
        Some("heic" | "heif" | "hif" | "avif" | "jpg" | "jpeg" | "png" | "webp" | "bmp" | "gif")
    )
}

pub fn is_media_ext(path: &Path) -> bool {
    matches!(
        path.extension()
            .and_then(|s| s.to_str())
            .map(|s| s.to_ascii_lowercase())
            .as_deref(),
        Some(
            "mp4"
                | "mkv"
                | "mov"
                | "avi"
                | "webm"
                | "flv"
                | "ts"
                | "mp3"
                | "flac"
                | "wav"
                | "m4a"
                | "ogg"
                | "aac"
        )
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn split_nas_upload_target_handles_volumes_and_folders() {
        assert_eq!(split_nas_upload_target(""), (None, None, None));
        assert_eq!(
            split_nas_upload_target("volume3"),
            (Some("volume3".into()), None, Some("volume3".into()))
        );
        assert_eq!(
            split_nas_upload_target("volume3/FogMaly"),
            (
                Some("volume3".into()),
                Some("FogMaly".into()),
                Some("volume3/FogMaly".into())
            )
        );
        assert_eq!(
            split_nas_upload_target("/volume3/FogMaly/同步/DJI_001/"),
            (
                Some("volume3".into()),
                Some("FogMaly".into()),
                Some("volume3/FogMaly/同步/DJI_001".into())
            )
        );
    }

    #[test]
    fn format_helpers_produce_readable_strings() {
        assert_eq!(format_bytes(0), "0 B");
        assert_eq!(format_bytes(1536), "1.5 KiB");
        assert_eq!(format_bytes(15 * 1024 * 1024), "15.00 MiB");
        assert_eq!(format_speed_mbps(105.42), "105.4 Mbps");
        assert_eq!(format_eta(Some(125.0)), "剩余 2m 05s");
        assert_eq!(format_timestamp_short("2026-12-04T16:12:33Z"), "2026-12-04 16:12");
    }
}
