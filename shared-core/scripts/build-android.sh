#!/usr/bin/env bash
# Reproducible Android APK build for the MixFleet shared core (Rust + JNI).
# Requires: Rust target aarch64-linux-android / x86_64-linux-android,
# JDK 17, Android SDK 35 + build-tools 35.0.0, NDK r27c.
set -euo pipefail

ROOT_UNIX="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT="$(cygpath -w "$ROOT_UNIX")"
TOOLCHAIN="${MIXFLEET_TOOLCHAIN:-D:/mf-probe-c-toolchain}"
SDK="${ANDROID_HOME:-$TOOLCHAIN/sdk}"
NDK="${ANDROID_NDK_HOME:-$TOOLCHAIN/android-ndk-r27c}"
JDK="${JAVA_HOME:-$TOOLCHAIN/jdk/jdk-17.0.21.1+2}"
BUILD_TOOLS="$SDK/build-tools/35.0.0"
ANDROID_JAR="$SDK/platforms/android-35/android.jar"
BIN="$NDK/toolchains/llvm/prebuilt/windows-x86_64/bin"
ABI="${ABI:-arm64-v8a}"
case "$ABI" in
  arm64-v8a) TARGET=aarch64-linux-android; CLANG=aarch64-linux-android34-clang.cmd ;;
  x86_64)    TARGET=x86_64-linux-android; CLANG=x86_64-linux-android34-clang.cmd ;;
  *) echo "Unsupported ABI: $ABI" >&2; exit 2 ;;
esac
BUILD="$ROOT/android/build-$ABI"
OUT="$ROOT/report/mixfleet-core-$ABI$([ "${WITH_FFMPEG:-0}" = "1" ] && echo '-ffmpeg').apk"

export JAVA_HOME="$JDK"
export ANDROID_HOME="$SDK"
export ANDROID_SDK_ROOT="$SDK"
export CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER="$BIN/aarch64-linux-android34-clang.cmd"
export CC_aarch64_linux_android="$BIN/aarch64-linux-android34-clang.cmd"
export AR_aarch64_linux_android="$BIN/llvm-ar.exe"
export CARGO_TARGET_X86_64_LINUX_ANDROID_LINKER="$BIN/x86_64-linux-android34-clang.cmd"
export CC_x86_64_linux_android="$BIN/x86_64-linux-android34-clang.cmd"
export AR_x86_64_linux_android="$BIN/llvm-ar.exe"

SO="$ROOT/target/$TARGET/release/libmixfleet_core.so"
if [ "${SKIP_CARGO:-0}" = "1" ] && [ -f "$SO" ]; then
  echo "[1/6] skipping cargo build (SKIP_CARGO=1)"
else
  echo "[1/6] cargo build --release --target $TARGET"
  (cd "$ROOT_UNIX" && cargo build --offline --release --target "$TARGET")
fi

rm -rf "$ROOT_UNIX/android/build-$ABI"
mkdir -p "$BUILD/gen" "$BUILD/classes" "$BUILD/dex" "$BUILD/apk" "$BUILD/flat"

echo "[2/6] aapt2 compile + link (res/ + manifest -> base.apk)"
"$BUILD_TOOLS/aapt2.exe" compile --dir "$ROOT/android/res" -o "$BUILD/flat/res.zip"
"$BUILD_TOOLS/aapt2.exe" link \
  -o "$BUILD/base.apk" \
  -I "$ANDROID_JAR" \
  --manifest "$ROOT/android/AndroidManifest.xml" \
  --java "$BUILD/gen" \
  -R "$BUILD/flat/res.zip" \
  --min-sdk-version 24 --target-sdk-version 35 --auto-add-overlay

echo "[3/6] javac (Java shell + generated R.java)"
find "$ROOT/android/java" "$BUILD/gen" -name '*.java' > "$BUILD/sources.txt"
"$JDK/bin/javac.exe" -encoding UTF-8 -source 8 -target 8 \
  -cp "$ANDROID_JAR" -d "$BUILD/classes" @"$BUILD/sources.txt" 2>&1 | grep -av "bootstrap class path"

echo "[4/6] d8 (classes -> classes.dex, min-api 24)"
find "$BUILD/classes" -name '*.class' > "$BUILD/classes.txt"
"$BUILD_TOOLS/d8.bat" --min-api 24 --output "$BUILD/dex" @"$BUILD/classes.txt"

echo "[5/6] assemble APK (classes.dex + lib/$ABI/libmixfleet_core.so)"
python - "$BUILD/base.apk" "$BUILD/dex/classes.dex" "$SO" "$BUILD/apk/staging.apk" "$ABI" "${WITH_FFMPEG:-0}" "${FFMPEG_LIB:-}" "${FFPROBE_LIB:-}" <<'PY'
import sys, zipfile
base, dex, so, out, abi, with_ffmpeg, ffmpeg_lib, ffprobe_lib = sys.argv[1:9]
with zipfile.ZipFile(base) as src, zipfile.ZipFile(out, 'w') as dst:
    for info in src.infolist():
        data = src.read(info.filename)
        dst.writestr(info, data)
    dst.write(dex, 'classes.dex', compress_type=zipfile.ZIP_DEFLATED)
    # extractNativeLibs=false requires uncompressed .so (zipalign -p 4 page-aligns it)
    dst.write(so, f'lib/{abi}/libmixfleet_core.so', compress_type=zipfile.ZIP_STORED)
    if with_ffmpeg == '1':
        dst.write(ffmpeg_lib, f'lib/{abi}/libffmpeg_exec.so', compress_type=zipfile.ZIP_STORED)
        dst.write(ffprobe_lib, f'lib/{abi}/libffprobe_exec.so', compress_type=zipfile.ZIP_STORED)
PY
"$BUILD_TOOLS/zipalign.exe" -f -p 4 "$BUILD/apk/staging.apk" "$BUILD/apk/aligned.apk"

echo "[6/6] apksigner (debug key)"
KEYSTORE="$ROOT/android/debug.jks"
if [ ! -f "$KEYSTORE" ]; then
  "$JDK/bin/keytool.exe" -genkeypair -v -keystore "$KEYSTORE" \
    -storepass android -keypass android -alias probe -keyalg RSA -keysize 2048 \
    -validity 3650 -dname "CN=MixFleet Core, OU=SharedCore, O=MixFleet, C=CN" >/dev/null 2>&1
fi
"$BUILD_TOOLS/apksigner.bat" sign --ks "$KEYSTORE" \
  --ks-pass pass:android --key-pass pass:android --out "$OUT" "$BUILD/apk/aligned.apk"
"$BUILD_TOOLS/apksigner.bat" verify --verbose --print-certs "$OUT" | head -12
echo "APK: $OUT ($(stat -c %s "$OUT") bytes)"
echo "SO:  $SO ($(stat -c %s "$SO") bytes)"
