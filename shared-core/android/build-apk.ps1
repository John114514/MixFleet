# Reproducible Android APK build for the MixFleet shared core (Rust + JNI) on Windows/pwsh.
# Mirrors scripts/build-android.sh. Requires: Rust android target, JDK 17, Android SDK 35,
# NDK r27c (defaults under D:\mf-probe-c-toolchain; override with -Toolchain).
#
#   pwsh -File android/build-apk.ps1                      # arm64-v8a, with FFmpeg libs
#   pwsh -File android/build-apk.ps1 -Abi x86_64 -NoFfmpeg
#   pwsh -File android/build-apk.ps1 -SkipCargo           # reuse target/<triple>/release/libmixfleet_core.so
param(
    [ValidateSet('arm64-v8a', 'x86_64')]
    [string]$Abi = 'arm64-v8a',
    [string]$Toolchain = 'D:\mf-probe-c-toolchain',
    [switch]$NoFfmpeg,
    [switch]$SkipCargo,
    [string]$Out = ''
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Sdk = Join-Path $Toolchain 'sdk'
$Ndk = Join-Path $Toolchain 'android-ndk-r27c'
$Jdk = Join-Path $Toolchain 'jdk\jdk-17.0.21.1+2'
$BuildTools = Join-Path $Sdk 'build-tools\35.0.0'
$AndroidJar = Join-Path $Sdk 'platforms\android-35\android.jar'
$NdkBin = Join-Path $Ndk 'toolchains\llvm\prebuilt\windows-x86_64\bin'

switch ($Abi) {
    'arm64-v8a' { $Target = 'aarch64-linux-android'; $Clang = 'aarch64-linux-android34-clang.cmd'; $CargoEnv = 'AARCH64_LINUX_ANDROID' }
    'x86_64'    { $Target = 'x86_64-linux-android';  $Clang = 'x86_64-linux-android34-clang.cmd';  $CargoEnv = 'X86_64_LINUX_ANDROID' }
}
$env:JAVA_HOME = $Jdk
$env:ANDROID_HOME = $Sdk
$env:ANDROID_SDK_ROOT = $Sdk
$env:Path = "$Jdk\bin;$env:Path"
Set-Item -Path "env:CARGO_TARGET_${CargoEnv}_LINKER" -Value (Join-Path $NdkBin $Clang)
Set-Item -Path "env:CC_$($Abi.Replace('-', '_'))" -Value (Join-Path $NdkBin $Clang)
Set-Item -Path "env:AR_$($Abi.Replace('-', '_'))" -Value (Join-Path $NdkBin 'llvm-ar.exe')

$So = Join-Path $Root "target\$Target\release\libmixfleet_core.so"
if (-not $SkipCargo) {
    Write-Output "[1/6] cargo build --offline --release --target $Target"
    Push-Location $Root
    try { cargo build --offline --release --target $Target; if ($LASTEXITCODE -ne 0) { throw "cargo build failed ($LASTEXITCODE)" } }
    finally { Pop-Location }
} else {
    Write-Output "[1/6] skipping cargo build (-SkipCargo)"
    if (-not (Test-Path -LiteralPath $So)) { throw "missing $So" }
}

$Build = Join-Path $Root "android\build-$Abi"
if (Test-Path -LiteralPath $Build) { Remove-Item -LiteralPath $Build -Recurse -Force }
New-Item -ItemType Directory -Force -Path "$Build\gen", "$Build\classes", "$Build\dex", "$Build\apk", "$Build\flat" | Out-Null

Write-Output "[2/6] aapt2 compile + link (res/ + manifest -> base.apk)"
& "$BuildTools\aapt2.exe" compile --dir (Join-Path $Root 'android\res') -o "$Build\flat\res.zip"
if ($LASTEXITCODE -ne 0) { throw "aapt2 compile failed ($LASTEXITCODE)" }
& "$BuildTools\aapt2.exe" link -o "$Build\base.apk" -I $AndroidJar `
    --manifest (Join-Path $Root 'android\AndroidManifest.xml') --java "$Build\gen" `
    -R "$Build\flat\res.zip" --min-sdk-version 24 --target-sdk-version 35 --auto-add-overlay
if ($LASTEXITCODE -ne 0) { throw "aapt2 link failed ($LASTEXITCODE)" }

Write-Output "[3/6] javac (Java shell + generated R.java)"
$sources = @()
$sources += Get-ChildItem -LiteralPath (Join-Path $Root 'android\java') -Recurse -Filter '*.java' | ForEach-Object { $_.FullName }
$sources += Get-ChildItem -LiteralPath "$Build\gen" -Recurse -Filter '*.java' | ForEach-Object { $_.FullName }
Set-Content -LiteralPath "$Build\sources.txt" -Value $sources -Encoding UTF8
$javacOut = & "$Jdk\bin\javac.exe" -encoding UTF-8 -source 8 -target 8 -cp $AndroidJar -d "$Build\classes" "@$Build\sources.txt" 2>&1
$javacErrors = $javacOut | Where-Object { $_ -notmatch 'bootstrap class path|source value 8|target value 8|deprecated|注: |warning: ' }
if ($javacErrors) { $javacErrors | ForEach-Object { Write-Output $_ } }
if ($LASTEXITCODE -ne 0) { throw "javac failed ($LASTEXITCODE)" }

Write-Output "[4/6] d8 (classes -> classes.dex, min-api 24)"
Get-ChildItem -LiteralPath "$Build\classes" -Recurse -Filter '*.class' | ForEach-Object { $_.FullName } | Set-Content -LiteralPath "$Build\classes.txt" -Encoding UTF8
& "$BuildTools\d8.bat" --min-api 24 --output "$Build\dex" "@$Build\classes.txt"
if ($LASTEXITCODE -ne 0) { throw "d8 failed ($LASTEXITCODE)" }

Write-Output "[5/6] assemble APK (classes.dex + lib/$Abi/*.so)"
$ffmpeg = Join-Path $Root "android\ffmpeg\jniLibs\$Abi\libffmpeg_exec.so"
$ffprobe = Join-Path $Root "android\ffmpeg\jniLibs\$Abi\libffprobe_exec.so"
$withFfmpeg = if (-not $NoFfmpeg) { '1' } else { '0' }
$packScript = @'
import sys, zipfile
base, dex, so, out, abi, with_ffmpeg, ffmpeg_lib, ffprobe_lib = sys.argv[1:9]
with zipfile.ZipFile(base) as src, zipfile.ZipFile(out, 'w') as dst:
    for info in src.infolist():
        dst.writestr(info, src.read(info.filename))
    dst.write(dex, 'classes.dex', compress_type=zipfile.ZIP_DEFLATED)
    dst.write(so, f'lib/{abi}/libmixfleet_core.so', compress_type=zipfile.ZIP_STORED)
    if with_ffmpeg == '1':
        dst.write(ffmpeg_lib, f'lib/{abi}/libffmpeg_exec.so', compress_type=zipfile.ZIP_STORED)
        dst.write(ffprobe_lib, f'lib/{abi}/libffprobe_exec.so', compress_type=zipfile.ZIP_STORED)
'@
Set-Content -LiteralPath "$Build\zip.py" -Value $packScript -Encoding UTF8
python "$Build\zip.py" "$Build\base.apk" "$Build\dex\classes.dex" $So "$Build\apk\staging.apk" $Abi $withFfmpeg $ffmpeg $ffprobe
if ($LASTEXITCODE -ne 0) { throw "package failed ($LASTEXITCODE)" }
& "$BuildTools\zipalign.exe" -f -p 4 "$Build\apk\staging.apk" "$Build\apk\aligned.apk"
if ($LASTEXITCODE -ne 0) { throw "zipalign failed ($LASTEXITCODE)" }

Write-Output "[6/6] apksigner (debug key)"
$Keystore = Join-Path $Root 'android\debug.jks'
if (-not (Test-Path -LiteralPath $Keystore)) {
    & "$Jdk\bin\keytool.exe" -genkeypair -v -keystore $Keystore -storepass android -keypass android -alias probe -keyalg RSA -keysize 2048 -validity 3650 -dname "CN=MixFleet Core, OU=SharedCore, O=MixFleet, C=CN" | Out-Null
}
if ([string]::IsNullOrEmpty($Out)) {
    $suffix = if ($withFfmpeg -eq '1') { '-ffmpeg' } else { '' }
    $Out = Join-Path $Root "report\mixfleet-core-$Abi$suffix.apk"
}
& "$BuildTools\apksigner.bat" sign --ks $Keystore --ks-pass pass:android --key-pass pass:android --out $Out "$Build\apk\aligned.apk"
if ($LASTEXITCODE -ne 0) { throw "apksigner failed ($LASTEXITCODE)" }
& "$BuildTools\apksigner.bat" verify --verbose --print-certs $Out | Select-Object -First 6
Write-Output "APK: $Out ($((Get-Item -LiteralPath $Out).Length) bytes)"
Write-Output "SO:  $So ($((Get-Item -LiteralPath $So).Length) bytes)"