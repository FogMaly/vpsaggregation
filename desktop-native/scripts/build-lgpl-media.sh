#!/usr/bin/env bash
# Reproducible pure-LGPL Windows x86_64 cross-build script for FogNAS Native:
#   1. libmpv-2.dll  (LGPL-2.1+: mpv -Dgpl=false + FFmpeg --disable-gpl + libplacebo + dav1d + zlib)
#   2. libheif.dll   (LGPL-3.0:  libheif + static libde265 LGPL-3.0 + static dav1d BSD-2-Clause, NO x265)
#
# Run inside WSL2 Ubuntu 24.04 (24 cores):
#   wsl -d Ubuntu -u root -- bash /mnt/e/AI/fognas/vpsaggregation/desktop-native/scripts/build-lgpl-media.sh

set -euo pipefail

JOBS="${JOBS:-$(nproc)}"
BUILD_ROOT="${BUILD_ROOT:-/var/tmp/fognas-lgpl-build}"
SRC_DIR="$BUILD_ROOT/src"
PREFIX="$BUILD_ROOT/prefix"
TARBALL_DIR="${TARBALL_DIR:-/mnt/e/AI/fognas/vpsaggregation/desktop-native/vendor/src-tarballs}"
OUT_DIR="${OUT_DIR:-/mnt/e/AI/fognas/vpsaggregation/desktop-native/vendor/lgpl-media}"
HOST="x86_64-w64-mingw32"

mkdir -p "$SRC_DIR" "$PREFIX/lib/pkgconfig" "$PREFIX/include" "$OUT_DIR/include"

export PATH="/usr/bin:/bin:/usr/sbin:/sbin"
export PKG_CONFIG="/usr/bin/pkg-config"
export PKG_CONFIG_LIBDIR="$PREFIX/lib/pkgconfig"
export PKG_CONFIG_PATH="$PREFIX/lib/pkgconfig"
export PKG_CONFIG_SYSROOT_DIR=""

CROSS_FILE="$BUILD_ROOT/mingw64-cross.txt"
cat > "$CROSS_FILE" <<EOF
[binaries]
c = '${HOST}-gcc'
cpp = '${HOST}-g++'
ar = '${HOST}-ar'
strip = '${HOST}-strip'
windres = '${HOST}-windres'
dlltool = '${HOST}-dlltool'
pkg-config = '/usr/bin/pkg-config'

[built-in options]
c_args = ['-I${PREFIX}/include', '-O2']
cpp_args = ['-I${PREFIX}/include', '-O2']
c_link_args = ['-L${PREFIX}/lib', '-static-libgcc', '-Wl,-Bstatic', '-lwinpthread', '-Wl,-Bdynamic']
cpp_link_args = ['-L${PREFIX}/lib', '-static-libgcc', '-static-libstdc++', '-Wl,-Bstatic', '-lwinpthread', '-Wl,-Bdynamic']

[host_machine]
system = 'windows'
cpu_family = 'x86_64'
cpu = 'x86_64'
endian = 'little'

[properties]
pkg_config_libdir = '${PREFIX}/lib/pkgconfig'
EOF

CMAKE_TOOLCHAIN="$BUILD_ROOT/mingw64-toolchain.cmake"
cat > "$CMAKE_TOOLCHAIN" <<EOF
set(CMAKE_SYSTEM_NAME Windows)
set(CMAKE_SYSTEM_PROCESSOR x86_64)
set(CMAKE_C_COMPILER ${HOST}-gcc)
set(CMAKE_CXX_COMPILER ${HOST}-g++)
set(CMAKE_RC_COMPILER ${HOST}-windres)
set(CMAKE_FIND_ROOT_PATH ${PREFIX} /usr/${HOST})
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_PREFIX_PATH ${PREFIX})
set(PKG_CONFIG_EXECUTABLE /usr/bin/pkg-config)
EOF

unpack_tarball() {
    local tgz="$1"
    local dest="$2"
    if [ ! -d "$dest" ] || [ -z "$(ls -A "$dest" 2>/dev/null)" ]; then
        rm -rf "$dest"
        mkdir -p "$dest"
        echo "==> Unpacking $tgz -> $dest"
        tar -xf "$TARBALL_DIR/$tgz" -C "$dest" --strip-components=1
    fi
}

# ============================================================================
# 1. zlib 1.3.1 (zlib license)
# ============================================================================
if [ ! -f "$PREFIX/lib/libz.a" ]; then
    echo "=== [1/7] Building zlib 1.3.1 (zlib license) ==="
    unpack_tarball "zlib-1.3.1.tar.gz" "$SRC_DIR/zlib"
    pushd "$SRC_DIR/zlib" >/dev/null
    make -f win32/Makefile.gcc clean >/dev/null 2>&1 || true
    make -f win32/Makefile.gcc PREFIX="${HOST}-" -j"$JOBS" libz.a
    cp -f libz.a "$PREFIX/lib/"
    cp -f zlib.h zconf.h "$PREFIX/include/"
    cat > "$PREFIX/lib/pkgconfig/zlib.pc" <<EOF
prefix=${PREFIX}
libdir=\${prefix}/lib
includedir=\${prefix}/include
Name: zlib
Description: zlib compression library
Version: 1.3.1
Libs: -L\${libdir} -lz
Cflags: -I\${includedir}
EOF
    popd >/dev/null
fi

# ============================================================================
# 2. win-iconv 0.0.8 (MIT / Public Domain)
# ============================================================================
if [ ! -f "$PREFIX/lib/libiconv.a" ]; then
    echo "=== [2/7] Building win-iconv 0.0.8 (MIT / Public Domain) ==="
    unpack_tarball "win-iconv-0.0.8.tar.gz" "$SRC_DIR/win-iconv"
    pushd "$SRC_DIR/win-iconv" >/dev/null
    ${HOST}-gcc -O2 -c win_iconv.c -o win_iconv.o
    ${HOST}-ar rcs "$PREFIX/lib/libiconv.a" win_iconv.o
    cp -f iconv.h "$PREFIX/include/"
    popd >/dev/null
fi

# ============================================================================
# 3. dav1d 1.5.1 (BSD-2-Clause — fast AV1 decoder for FFmpeg & libheif)
# ============================================================================
if [ ! -f "$PREFIX/lib/libdav1d.a" ]; then
    echo "=== [3/7] Building dav1d 1.5.1 (BSD-2-Clause) ==="
    unpack_tarball "dav1d-1.5.1.tar.gz" "$SRC_DIR/dav1d"
    rm -rf "$BUILD_ROOT/build-dav1d"
    meson setup "$BUILD_ROOT/build-dav1d" "$SRC_DIR/dav1d" \
        --cross-file "$CROSS_FILE" \
        --prefix="$PREFIX" \
        --libdir=lib \
        --buildtype=release \
        --default-library=static \
        -Denable_tools=false \
        -Denable_tests=false \
        -Denable_examples=false \
        -Denable_docs=false
    ninja -C "$BUILD_ROOT/build-dav1d" -j"$JOBS" install
fi

# ============================================================================
# 4. FFmpeg 7.1.1 (STRICT LGPL-2.1+: --disable-gpl --disable-nonfree)
# ============================================================================
if [ ! -f "$PREFIX/lib/libavcodec.a" ]; then
    echo "=== [4/7] Building FFmpeg 7.1.1 (STRICT LGPL-2.1+) ==="
    unpack_tarball "ffmpeg-7.1.1.tar.gz" "$SRC_DIR/ffmpeg"
    rm -rf "$BUILD_ROOT/build-ffmpeg"
    mkdir -p "$BUILD_ROOT/build-ffmpeg"
    pushd "$BUILD_ROOT/build-ffmpeg" >/dev/null
    "$SRC_DIR/ffmpeg/configure" \
        --prefix="$PREFIX" \
        --arch=x86_64 \
        --target-os=mingw32 \
        --cross-prefix="${HOST}-" \
        --pkg-config=/usr/bin/pkg-config \
        --pkg-config-flags="--static" \
        --extra-cflags="-I${PREFIX}/include -O2" \
        --extra-ldflags="-L${PREFIX}/lib -static-libgcc" \
        --enable-static \
        --disable-shared \
        --disable-gpl \
        --disable-nonfree \
        --disable-version3 \
        --disable-programs \
        --disable-doc \
        --disable-debug \
        --disable-avdevice \
        --disable-postproc \
        --disable-everything \
        --enable-swscale \
        --enable-swresample \
        --enable-avfilter \
        --enable-avformat \
        --enable-avcodec \
        --enable-network \
        --enable-zlib \
        --enable-libdav1d \
        --enable-schannel \
        --enable-d3d11va \
        --enable-dxva2 \
        --enable-demuxer=mov,matroska,avi,flv,mpegts,ogg,mp3,flac,wav,aac,srt,ass,webvtt,image2,mjpeg,apng,gif,webp \
        --enable-decoder=h264,hevc,vp8,vp9,av1,libdav1d,mpeg4,mpeg2video,mjpeg,png,webp,gif,bmp,apng,aac,aac_latm,mp3,mp3float,opus,vorbis,flac,alac,ac3,eac3,pcm_s16le,pcm_s16be,pcm_s24le,pcm_s32le,pcm_f32le,pcm_u8,subrip,ass,webvtt,movtext,srt \
        --enable-parser=h264,hevc,vp8,vp9,av1,mpeg4video,mpegaudio,aac,aac_latm,opus,vorbis,flac,ac3 \
        --enable-hwaccel=h264_d3d11va,h264_d3d11va2,hevc_d3d11va,hevc_d3d11va2,vp9_d3d11va,vp9_d3d11va2,av1_d3d11va,av1_d3d11va2,h264_dxva2,hevc_dxva2,vp9_dxva2 \
        --enable-filter=scale,format,aformat,aresample,anull,null,transpose,hflip,vflip,rotate,fps,setpts,asetpts,volume,pan,channelmap \
        --enable-protocol=file,http,https,tls,tcp,pipe,data,crypto,concat \
        --enable-bsf=h264_mp4toannexb,hevc_mp4toannexb,aac_adtstoasc,extract_extradata,vp9_superframe
    make -j"$JOBS"
    make install
    popd >/dev/null
fi

# ============================================================================
# 5. libplacebo v7.349.0 (LGPL-2.1+, minimal static — no Vulkan/shaderc bloat)
# ============================================================================
if [ ! -f "$PREFIX/lib/libplacebo.a" ]; then
    echo "=== [5/7] Building libplacebo v7.349.0 (LGPL-2.1+, minimal) ==="
    if [ -d /usr/include/vulkan ] && [ ! -d "$PREFIX/include/vulkan" ]; then
        cp -r /usr/include/vulkan /usr/include/vk_video "$PREFIX/include/" 2>/dev/null || true
    fi
    unpack_tarball "libplacebo-7.349.0.tar.gz" "$SRC_DIR/libplacebo"
    unpack_tarball "fast_float-6.1.6.tar.gz" "$SRC_DIR/libplacebo/3rdparty/fast_float"
    rm -rf "$BUILD_ROOT/build-libplacebo"
    meson setup "$BUILD_ROOT/build-libplacebo" "$SRC_DIR/libplacebo" \
        --cross-file "$CROSS_FILE" \
        --prefix="$PREFIX" \
        --libdir=lib \
        --buildtype=release \
        --default-library=static \
        -Dvulkan=disabled \
        -Dopengl=disabled \
        -Dd3d11=disabled \
        -Dshaderc=disabled \
        -Dglslang=disabled \
        -Dlcms=disabled \
        -Dxxhash=disabled \
        -Dlibdovi=disabled \
        -Ddemos=false \
        -Dtests=false \
        -Dbench=false
    ninja -C "$BUILD_ROOT/build-libplacebo" -j"$JOBS" install
fi

# ============================================================================
# 5b. freetype (FTL) + fribidi (LGPL-2.1+) + harfbuzz (MIT) + libass (ISC)
# ============================================================================
if [ ! -f "$PREFIX/lib/libfreetype.a" ]; then
    echo "=== [5b-1] Building freetype 2.13.3 (FTL) ==="
    unpack_tarball "freetype-2.13.3.tar.xz" "$SRC_DIR/freetype"
    rm -rf "$BUILD_ROOT/build-freetype"
    meson setup "$BUILD_ROOT/build-freetype" "$SRC_DIR/freetype" \
        --cross-file "$CROSS_FILE" \
        --prefix="$PREFIX" \
        --libdir=lib \
        --buildtype=release \
        --default-library=static \
        -Dpng=disabled \
        -Dbzip2=disabled \
        -Dbrotli=disabled \
        -Dharfbuzz=disabled \
        -Dzlib=enabled \
        -Dtests=disabled
    ninja -C "$BUILD_ROOT/build-freetype" -j"$JOBS" install
fi

if [ ! -f "$PREFIX/lib/libfribidi.a" ]; then
    echo "=== [5b-2] Building fribidi 1.0.16 (LGPL-2.1+) ==="
    unpack_tarball "fribidi-1.0.16.tar.xz" "$SRC_DIR/fribidi"
    rm -rf "$BUILD_ROOT/build-fribidi"
    meson setup "$BUILD_ROOT/build-fribidi" "$SRC_DIR/fribidi" \
        --cross-file "$CROSS_FILE" \
        --prefix="$PREFIX" \
        --libdir=lib \
        --buildtype=release \
        --default-library=static \
        -Ddocs=false \
        -Dbin=false \
        -Dtests=false
    ninja -C "$BUILD_ROOT/build-fribidi" -j"$JOBS" install
fi

if [ ! -f "$PREFIX/lib/libharfbuzz.a" ]; then
    echo "=== [5b-3] Building harfbuzz 10.1.0 (MIT) ==="
    unpack_tarball "harfbuzz-10.1.0.tar.xz" "$SRC_DIR/harfbuzz"
    rm -rf "$BUILD_ROOT/build-harfbuzz"
    meson setup "$BUILD_ROOT/build-harfbuzz" "$SRC_DIR/harfbuzz" \
        --cross-file "$CROSS_FILE" \
        --prefix="$PREFIX" \
        --libdir=lib \
        --buildtype=release \
        --default-library=static \
        -Dfreetype=enabled \
        -Dglib=disabled \
        -Dgobject=disabled \
        -Dcairo=disabled \
        -Dicu=disabled \
        -Dgraphite2=disabled \
        -Ddirectwrite=enabled \
        -Dtests=disabled \
        -Ddocs=disabled \
        -Dutilities=disabled
    ninja -C "$BUILD_ROOT/build-harfbuzz" -j"$JOBS" install
fi

if [ ! -f "$PREFIX/lib/libass.a" ]; then
    echo "=== [5b-4] Building libass 0.17.3 (ISC, DirectWrite native fonts) ==="
    unpack_tarball "libass-0.17.3.tar.xz" "$SRC_DIR/libass"
    rm -rf "$BUILD_ROOT/build-libass"
    meson setup "$BUILD_ROOT/build-libass" "$SRC_DIR/libass" \
        --cross-file "$CROSS_FILE" \
        --prefix="$PREFIX" \
        --libdir=lib \
        --buildtype=release \
        --default-library=static \
        -Dfontconfig=disabled \
        -Ddirectwrite=enabled \
        -Dlibunibreak=disabled \
        -Dtest=false \
        -Dprofile=false
    ninja -C "$BUILD_ROOT/build-libass" -j"$JOBS" install
fi

# ============================================================================
# 6. mpv v0.39.0 (STRICT LGPL-2.1+: -Dgpl=false -Dlibmpv=true)
# ============================================================================
if [ ! -f "$PREFIX/bin/libmpv-2.dll" ] || [ "${REBUILD_MPV:-0}" = "1" ]; then
    echo "=== [6/7] Building mpv v0.39.0 (STRICT LGPL-2.1+: -Dgpl=false) ==="
    unpack_tarball "mpv-0.39.0.tar.gz" "$SRC_DIR/mpv"
    rm -rf "$BUILD_ROOT/build-mpv"
    meson setup "$BUILD_ROOT/build-mpv" "$SRC_DIR/mpv" \
        --cross-file "$CROSS_FILE" \
        --prefix="$PREFIX" \
        --libdir=lib \
        --buildtype=release \
        -Dgpl=false \
        -Dlibmpv=true \
        -Dcplayer=false \
        -Dbuild-date=false \
        -Dlua=disabled \
        -Djavascript=disabled \
        -Dlibarchive=disabled \
        -Duchardet=disabled \
        -Drubberband=disabled \
        -Dvapoursynth=disabled \
        -Dzimg=disabled \
        -Dlibbluray=disabled \
        -Ddvdnav=disabled \
        -Dcdda=disabled \
        -Dvulkan=disabled \
        -Dshaderc=disabled \
        -Dspirv-cross=disabled \
        -Dgl=disabled \
        -Degl=disabled \
        -Ddirect3d=disabled \
        -Dd3d11=disabled \
        -Dd3d-hwaccel=enabled \
        -Dd3d9-hwaccel=enabled \
        -Dwasapi=enabled \
        -Dwin32-threads=enabled \
        -Dtests=false \
        -Dmanpage-build=disabled \
        -Dhtml-build=disabled \
        -Dpdf-build=disabled \
        -Dc_link_args="['-L${PREFIX}/lib','-static-libgcc','-static-libstdc++','-Wl,-Bstatic','-lstdc++','-lwinpthread','-Wl,-Bdynamic']"
    ninja -C "$BUILD_ROOT/build-mpv" -j"$JOBS" install
    ${HOST}-strip --strip-unneeded "$PREFIX/bin/libmpv-2.dll"
fi

# ============================================================================
# 7. libde265 v1.0.15 (LGPL-3.0) + libheif v1.19.5 (LGPL-3.0, NO x265/GPL)
# ============================================================================
if [ ! -f "$PREFIX/lib/libde265.a" ]; then
    echo "=== [7a/7] Building libde265 v1.0.15 (LGPL-3.0 static) ==="
    unpack_tarball "libde265-1.0.15.tar.gz" "$SRC_DIR/libde265"
    rm -rf "$BUILD_ROOT/build-libde265"
    cmake -S "$SRC_DIR/libde265" -B "$BUILD_ROOT/build-libde265" -G Ninja \
        -DCMAKE_TOOLCHAIN_FILE="$CMAKE_TOOLCHAIN" \
        -DCMAKE_INSTALL_PREFIX="$PREFIX" \
        -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_SHARED_LIBS=OFF \
        -DENABLE_SDL=OFF \
        -DENABLE_DECODER=OFF \
        -DENABLE_ENCODER=OFF
    ninja -C "$BUILD_ROOT/build-libde265" -j"$JOBS" install
fi

echo "=== [7b/7] Building libheif v1.19.5 (LGPL-3.0 DLL, built-in libde265 + dav1d, NO GPL) ==="
unpack_tarball "libheif-1.19.5.tar.gz" "$SRC_DIR/libheif"
rm -rf "$BUILD_ROOT/build-libheif"
cmake -S "$SRC_DIR/libheif" -B "$BUILD_ROOT/build-libheif" -G Ninja \
    -DCMAKE_TOOLCHAIN_FILE="$CMAKE_TOOLCHAIN" \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" \
    -DCMAKE_BUILD_TYPE=Release \
    -DBUILD_SHARED_LIBS=ON \
    -DBUILD_TESTING=OFF \
    -DWITH_EXAMPLES=OFF \
    -DWITH_GDK_PIXBUF=OFF \
    -DENABLE_PLUGIN_LOADING=OFF \
    -DWITH_LIBDE265=ON \
    -DWITH_LIBDE265_PLUGIN=OFF \
    -DWITH_DAV1D=ON \
    -DWITH_DAV1D_PLUGIN=OFF \
    -DWITH_X265=OFF \
    -DWITH_AOM_ENCODER=OFF \
    -DWITH_AOM_DECODER=OFF \
    -DWITH_RAV1E=OFF \
    -DWITH_SvtEnc=OFF \
    -DWITH_KVAZAAR=OFF \
    -DWITH_UVG266=OFF \
    -DWITH_VVDEC=OFF \
    -DWITH_VVENC=OFF \
    -DWITH_JPEG_DECODER=OFF \
    -DWITH_JPEG_ENCODER=OFF \
    -DWITH_OpenJPEG_DECODER=OFF \
    -DWITH_OpenJPEG_ENCODER=OFF \
    -DCMAKE_CXX_FLAGS="-DLIBDE265_STATIC_BUILD -I${PREFIX}/include -O2" \
    -DCMAKE_C_FLAGS="-DLIBDE265_STATIC_BUILD -I${PREFIX}/include -O2" \
    -DCMAKE_SHARED_LINKER_FLAGS="-L${PREFIX}/lib -static-libgcc -static-libstdc++ -Wl,-Bstatic,--whole-archive -lwinpthread -Wl,--no-whole-archive,-Bdynamic" \
    -DCMAKE_CXX_STANDARD_LIBRARIES=""
ninja -C "$BUILD_ROOT/build-libheif" -j"$JOBS" install
${HOST}-strip --strip-unneeded "$PREFIX/bin/libheif.dll"

# ============================================================================
# Stage outputs + automated license & dependency audit
# ============================================================================
cp -f "$PREFIX/bin/libmpv-2.dll" "$OUT_DIR/libmpv-2.dll"
cp -f "$PREFIX/bin/libheif.dll" "$OUT_DIR/libheif.dll"
rm -rf "$OUT_DIR/include/mpv" "$OUT_DIR/include/libheif"
cp -r "$PREFIX/include/mpv" "$OUT_DIR/include/"
cp -r "$PREFIX/include/libheif" "$OUT_DIR/include/"

{
    echo "=== FogNAS LGPL Media Build Audit ==="
    echo "Date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo ""
    echo "--- Binary Sizes ---"
    ls -lh "$OUT_DIR/libmpv-2.dll" "$OUT_DIR/libheif.dll"
    echo ""
    echo "--- libmpv-2.dll Imported Windows DLLs (must be OS system DLLs only) ---"
    ${HOST}-objdump -p "$OUT_DIR/libmpv-2.dll" | grep "DLL Name:"
    echo ""
    echo "--- libheif.dll Imported Windows DLLs (must be OS system DLLs only) ---"
    ${HOST}-objdump -p "$OUT_DIR/libheif.dll" | grep "DLL Name:"
    echo ""
    echo "--- mpv Meson GPL Verification ---"
    grep -i "HAVE_GPL" "$BUILD_ROOT/build-mpv/config.h" || true
    echo ""
    echo "--- FFmpeg License Verification ---"
    grep -E "CONFIG_GPL|CONFIG_NONFREE|CONFIG_VERSION3" "$BUILD_ROOT/build-ffmpeg/config.h" || true
} | tee "$OUT_DIR/LICENSE_AUDIT.txt"

# Hard fail if GPL or stray MinGW runtime DLL dependencies slipped in!
if grep -q "define HAVE_GPL 1" "$BUILD_ROOT/build-mpv/config.h"; then
    echo "FATAL: mpv built with HAVE_GPL 1!" >&2
    exit 1
fi
if grep -q "define CONFIG_GPL 1" "$BUILD_ROOT/build-ffmpeg/config.h"; then
    echo "FATAL: FFmpeg built with CONFIG_GPL 1!" >&2
    exit 1
fi
if ${HOST}-objdump -p "$OUT_DIR/libmpv-2.dll" "$OUT_DIR/libheif.dll" | grep -iE "libwinpthread|libgcc|libstdc"; then
    echo "FATAL: stray MinGW runtime DLL dependency found!" >&2
    exit 1
fi

echo "LGPL_MEDIA_BUILD_SUCCESS"
