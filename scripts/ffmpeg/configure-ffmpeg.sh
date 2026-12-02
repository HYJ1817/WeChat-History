#!/usr/bin/env bash
set -euo pipefail

# FFmpeg configure records its environment. Never pass inherited agent/provider
# settings or credentials into that log: keep only compiler and OS requirements.
if [[ ${FFMPEG_CLEAN_ENV:-} != 1 ]]; then
    exec env -i \
        FFMPEG_CLEAN_ENV=1 \
        PATH="$PATH" INCLUDE="${INCLUDE:-}" LIB="${LIB:-}" LIBPATH="${LIBPATH:-}" \
        SYSTEMROOT="${SYSTEMROOT:-C:\\Windows}" WINDIR="${WINDIR:-C:\\Windows}" \
        COMSPEC="${COMSPEC:-C:\\Windows\\System32\\cmd.exe}" \
        TEMP="${TEMP:-.}" TMP="${TMP:-.}" VSLANG=1033 LC_ALL=C \
        FFMPEG_BUILD_JOBS="${FFMPEG_BUILD_JOBS:-4}" \
        FFMPEG_BUILD_RELATIVE_PATH="${FFMPEG_BUILD_RELATIVE_PATH:-build-output/ffmpeg-build}" \
        bash --noprofile --norc "${BASH_SOURCE[0]}"
fi

recipe_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
root="$(cd "$recipe_dir/.." && pwd -P)"

short_unix() {
    local short_windows
    short_windows="$(cygpath -d "$1")"
    cygpath -u "$short_windows"
}
short_mixed() {
    local short_windows
    short_windows="$(cygpath -d "$1")"
    cygpath -m "$short_windows"
}

build_relative_path="${FFMPEG_BUILD_RELATIVE_PATH:-build-output/ffmpeg-build}"
case "$build_relative_path" in
    build-output/ffmpeg-build|build-output/ffmpeg-clean-build) ;;
    *) printf 'Unsupported isolated build directory: %s\\n' "$build_relative_path" >&2; exit 2 ;;
esac
build_dir="$(short_unix "$root/$build_relative_path")"
prefix_dir="$(short_mixed "$root/build-output/ffmpeg-install")"
zlib_prefix="$(short_unix "$root/build-output/zlib-install")"
mkdir -p "$build_dir" "$prefix_dir" "$root/verification"

zlib_include="$(short_mixed "$zlib_prefix/include")"
zlib_lib="$(short_mixed "$zlib_prefix/lib")"
if [[ ! -f "$zlib_prefix/lib/zlib.lib" ]]; then
    printf 'Missing static zlib.lib at %s\n' "$zlib_prefix/lib" >&2
    exit 2
fi

command -v cl.exe >/dev/null || { printf 'MSVC cl.exe is not on PATH.\n' >&2; exit 2; }
command -v make >/dev/null || { printf 'GNU Make is not on PATH.\n' >&2; exit 2; }

cd "$build_dir"
# Native Windows GNU Make cannot resolve MSYS /c/... include paths. Build
# inside a fresh archive extraction so upstream keeps source_path='.'.
if [[ ! -f configure ]]; then
    tar -xf "$root/source-archives/ffmpeg-9.0.3-source/ffmpeg-9.0.3.tar.xz" --strip-components=1
fi
bash ./configure \
    --toolchain=msvc \
    --prefix="$prefix_dir" \
    --disable-autodetect \
    --disable-gpl \
    --disable-nonfree \
    --disable-version3 \
    --disable-libx264 \
    --disable-libx265 \
    --disable-everything \
    --disable-network \
    --disable-doc \
    --disable-debug \
    --disable-x86asm \
    --disable-shared \
    --enable-static \
    --enable-ffmpeg \
    --disable-ffplay \
    --disable-ffprobe \
    --enable-zlib \
    --extra-cflags="-I$zlib_include" \
    --extra-ldflags="-libpath:$zlib_lib" \
    --enable-decoder=hevc \
    --enable-parser=hevc \
    --enable-demuxer=hevc \
    --enable-encoder=png \
    --enable-muxer=image2pipe \
    --enable-protocol=pipe \
    --enable-filter=scale \
    --enable-swscale

# Force recompilation after in-tree reconfiguration so Windows timestamp
# granularity cannot leave component registration objects from an older config.
make -B -j"${FFMPEG_BUILD_JOBS:-4}"
make install

"$prefix_dir/bin/ffmpeg.exe" -L > "$root/verification/ffmpeg-license.txt" 2>&1
"$prefix_dir/bin/ffmpeg.exe" -version > "$root/verification/ffmpeg-version.txt" 2>&1
"$prefix_dir/bin/ffmpeg.exe" -buildconf > "$root/verification/ffmpeg-buildconf.txt" 2>&1
