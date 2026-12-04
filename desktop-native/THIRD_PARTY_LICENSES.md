# FogNAS Native — Third-Party Licenses & LGPL Compliance

FogNAS Native dynamically loads the following LGPL-licensed shared libraries at runtime (`LoadLibrary` / `libloading`) so users may replace them with their own compatible builds at any time:

## 1. `libmpv-2.dll` (LGPL-2.1-or-later, ZERO GPL)
- Built reproducibly via [`scripts/build-lgpl-media.sh`](scripts/build-lgpl-media.sh) with `mpv v0.39.0` (`-Dgpl=false`) and `FFmpeg 7.1.1` (`--disable-gpl --disable-nonfree --disable-version3`).
- Verified at compile time (`HAVE_GPL 0`, `CONFIG_GPL 0`, `CONFIG_NONFREE 0`, `CONFIG_VERSION3 0`) and at runtime (`mpv-configuration` checked in `src/media/mpv.rs`).
- Statically linked permissive/LGPL components inside `libmpv-2.dll`:
  - `FFmpeg 7.1.1` — LGPL-2.1+
  - `libplacebo v7.349.0` — LGPL-2.1+
  - `libass 0.17.3` — ISC
  - `fribidi 1.0.16` — LGPL-2.1+
  - `harfbuzz 10.1.0` — MIT
  - `freetype 2.13.3` — FreeType License (FTL)
  - `dav1d 1.5.1` — BSD-2-Clause
  - `zlib 1.3.1` — zlib License
  - `win-iconv 0.0.8` — Public Domain / MIT
- External Windows imports: Windows OS system DLLs only (zero MinGW runtime DLLs).

## 2. `libheif.dll` (LGPL-3.0-or-later, ZERO GPL)
- Built reproducibly via [`scripts/build-lgpl-media.sh`](scripts/build-lgpl-media.sh) with `libheif v1.19.5` (`-DWITH_X265=OFF`), `libde265 v1.0.15` (LGPL-3.0, built-in), and `dav1d 1.5.1` (BSD-2-Clause, built-in).
- Provides OS-independent HEIC/HEIF/AVIF decoding on all Windows 10/11 machines without requiring the paid Microsoft HEVC Video Extension.
- External Windows imports: `KERNEL32.dll`, `msvcrt.dll` only.

## 3. Slint UI Toolkit
- Used under the **Slint Royalty-free Desktop License 2.0** (`LicenseRef-Slint-Royalty-free-2.0`), with `"Made with Slint"` attribution displayed in the application About dialog.
