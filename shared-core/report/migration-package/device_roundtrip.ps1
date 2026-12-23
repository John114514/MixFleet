# Device round-trip for issue #13 (desktop export -> Android import -> Android export -> desktop import).
# Usage:
#   pwsh -File device_roundtrip.ps1 -Apk <apk to install, optional> [-RestoreBackup]
# The app's files dir is backed up first; -RestoreBackup puts the previous device data back at the end.
param(
    [string]$Adb = 'D:\MixFleet-android-probe\sdk\platform-tools\adb.exe',
    [string]$Apk = '',
    [switch]$SkipBackup,
    [switch]$RestoreBackup
)
$ErrorActionPreference = 'Stop'
$ev = Split-Path -Parent $MyInvocation.MyCommand.Path
$sc = Split-Path -Parent (Split-Path -Parent $ev)   # shared-core
$cli = Join-Path $sc 'target\release\mixfleet-cli.exe'
$pkg = 'com.mixfleet.probe'
$dev = '/sdcard/Android/data/com.mixfleet.probe/files'
$expectMediaSha = '9da9d519292ac0752a0d3e9dfff08e62828d50a933b42b76d6d59ccfeb3a0437'

function Sh([string]$cmd) { (& $Adb shell $cmd 2>&1 | Out-String).Trim() }
function Now { Get-Date -Format 'HH:mm:ss' }
function Log([string]$msg) { Write-Output ("[{0}] {1}" -f (Now), $msg) }

function Wait-File([string]$path, [int]$timeoutSec = 90) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        if ((Sh "test -f $path && echo yes") -match 'yes') { return $true }
        Start-Sleep -Milliseconds 400
    }
    return $false
}

function Start-Autorun([string]$extra) {
    Sh "am start -S -n $pkg/.MainActivity --es autorun $extra" | Out-Null
}

# ---------------------------------------------------------------- 0) backup
$backup = Join-Path $ev 'device-backup-original'
if ($SkipBackup) {
    Log "keep existing backup: $backup"
} else {
    if (Test-Path $backup) { Remove-Item $backup -Recurse -Force }
    Log "backing up device files -> $backup"
    & $Adb pull "$dev" $backup | Out-Null
    Log ("backup files: " + (Get-ChildItem $backup -Recurse -File | Measure-Object).Count)
}

# ---------------------------------------------------------------- 1) install
if ($Apk) {
    Log "install $Apk"
    & $Adb install -r $Apk | Select-Object -Last 2
}
Log ("installed: " + (Sh "dumpsys package $pkg | grep -E 'lastUpdateTime|versionName' | tr '\n' ' '"))

# ---------------------------------------------------------------- 1b) the app's task may have stacked system pickers/settings on top
# (from previous SAF / notification-settings flows); they hijack `am start` ("delivered to top-most instance").
Sh "am force-stop com.google.android.documentsui; am force-stop com.android.fileexplorer; am force-stop com.android.settings" | Out-Null

# ---------------------------------------------------------------- 2) clean app data (backed up above)
Sh "am force-stop $pkg" | Out-Null
Sh "rm -rf $dev/data $dev/out $dev/task-host $dev/migration $dev/migration-import-result.json $dev/migration-export-result.json" | Out-Null
Sh "mkdir -p $dev/migration/neg" | Out-Null

# ---------------------------------------------------------------- 3) desktop -> Android import
$dest = Join-Path $ev 'device'
if (Test-Path $dest) { Remove-Item $dest -Recurse -Force }
New-Item -ItemType Directory -Path $dest | Out-Null
& $Adb push (Join-Path $ev 'step1-desktop-export.zip') "$dev/migration/desktop-export.zip" | Out-Null
Log "autorun import_pkg (desktop package)"
$t0 = Get-Date
Start-Autorun "import_pkg --es package_path $dev/migration/desktop-export.zip"
if (-not (Wait-File "$dev/migration-import-result.json" 90)) { throw "timed out waiting for migration-import-result.json" }
$importMs = [int]((Get-Date) - $t0).TotalMilliseconds
& $Adb pull "$dev/migration-import-result.json" (Join-Path $dest 'device-import-result.json') | Out-Null
& $Adb pull "$dev/data/state.json" (Join-Path $dest 'state.json') | Out-Null
& $Adb pull "$dev/data/task-log.v1.jsonl" (Join-Path $dest 'task-log.v1.jsonl') | Out-Null
& $Adb pull "$dev/out/mix_0001/slice_001.mp4" (Join-Path $dest 'slice_001.mp4') | Out-Null
$r = Get-Content (Join-Path $dest 'device-import-result.json') -Raw | ConvertFrom-Json
Log ("import ok=" + $r.ok + " wall_ms=" + $importMs + " package_id=" + $r.result.package_id + " conflicts=" + $r.result.conflict_count + " state_changed=" + $r.result.state_changed)
$r.result.summary | ConvertTo-Json -Depth 6 -Compress
$media = Get-FileHash (Join-Path $dest 'slice_001.mp4') -Algorithm SHA256
Log ("device media sha256=" + $media.Hash.ToLower() + " match=" + ($media.Hash.ToLower() -eq $expectMediaSha))
$dst = Get-Content (Join-Path $dest 'state.json') -Raw | ConvertFrom-Json
Log ("device state output_path=" + $dst.mix_tasks[0].items[0].output_path)
Log ("device state receipt=" + $dst.publish_tasks[0].items[0].status + " video_path=" + $dst.publish_tasks[0].video_path)

# ---------------------------------------------------------------- 4) Android -> desktop export
Sh "rm -f $dev/migration/mixfleet-export.zip $dev/migration-export-result.json" | Out-Null
Log "autorun export_pkg"
$t0 = Get-Date
Start-Autorun "export_pkg"
if (-not (Wait-File "$dev/migration/mixfleet-export.zip" 90)) { throw "timed out waiting for mixfleet-export.zip" }
$exportMs = [int]((Get-Date) - $t0).TotalMilliseconds
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline -and -not (Sh "test -f $dev/migration-export-result.json && echo yes" | Select-String 'yes')) { Start-Sleep -Milliseconds 300 }
Start-Sleep -Milliseconds 800
& $Adb pull "$dev/migration/mixfleet-export.zip" (Join-Path $dest 'step3-android-export.zip') | Out-Null
& $Adb pull "$dev/migration-export-result.json" (Join-Path $dest 'device-export-result.json') | Out-Null
$e = Get-Content (Join-Path $dest 'device-export-result.json') -Raw | ConvertFrom-Json
Log ("export ok=" + $e.ok + " wall_ms=" + $exportMs + " package_id=" + $e.result.package_id + " source=" + $e.result.source + " media=" + $e.result.media_included + " warnings=" + ($e.result.warnings -join ';'))
Log ("android export zip sha256=" + (Get-FileHash (Join-Path $dest 'step3-android-export.zip') -Algorithm SHA256).Hash.ToLower())
& $cli migration inspect --package (Join-Path $dest 'step3-android-export.zip') | Out-File -Encoding utf8 (Join-Path $dest 'inspect-android-export.json')

# ---------------------------------------------------------------- 5) idempotent re-import on device
Sh "rm -f $dev/migration-import-result.json" | Out-Null
Log "autorun import_pkg (android's own export, for idempotency)"
Start-Autorun "import_pkg --es package_path $dev/migration/mixfleet-export.zip"
if (-not (Wait-File "$dev/migration-import-result.json" 90)) { throw "timed out waiting for re-import result" }
& $Adb pull "$dev/migration-import-result.json" (Join-Path $dest 'device-reimport-result.json') | Out-Null
$r2 = Get-Content (Join-Path $dest 'device-reimport-result.json') -Raw | ConvertFrom-Json
Log ("reimport ok=" + $r2.ok + " conflicts=" + $r2.result.conflict_count + " state_changed=" + $r2.result.state_changed + " mix_tasks=" + ($r2.result.summary.mix_tasks | ConvertTo-Json -Compress))

# ---------------------------------------------------------------- 6) desktop import of the Android export (fresh dirs)
$back = Join-Path $ev 'desktop-after-android'
if (Test-Path $back) { Remove-Item $back -Recurse -Force }
New-Item -ItemType Directory -Path "$back\data", "$back\out" | Out-Null
$raw = & $cli migration import --data "$back\data" --out "$back\out" --package (Join-Path $dest 'step3-android-export.zip') | Out-String
Set-Content (Join-Path $back 'import-result.json') $raw -Encoding UTF8
$d = $raw | ConvertFrom-Json
Log ("desktop re-import ok=" + $d.ok + " conflicts=" + $d.result.conflict_count + " state_changed=" + $d.result.state_changed)
$d.result.summary | ConvertTo-Json -Depth 6 -Compress
$backMedia = Join-Path $back 'out\mix_0001\slice_001.mp4'
if (Test-Path $backMedia) { Log ("desktop restored media sha256=" + (Get-FileHash $backMedia -Algorithm SHA256).Hash.ToLower() + " match=" + ((Get-FileHash $backMedia -Algorithm SHA256).Hash.ToLower() -eq $expectMediaSha)) }
$bst = Get-Content "$back\data\state.json" -Raw | ConvertFrom-Json
Log ("desktop restored output_path=" + $bst.mix_tasks[0].items[0].output_path)
Log ("desktop restored receipt=" + $bst.publish_tasks[0].items[0].status)

# ---------------------------------------------------------------- 7) adversarial packages on device
$negNames = @('tampered-media', 'cookies-entry', 'smuggled-state-login', 'schema-v2')
$stateBefore = (Sh "sha256sum $dev/data/state.json") -split ' ' | Select-Object -First 1
foreach ($n in $negNames) {
    & $Adb push (Join-Path $ev "negatives\$n.zip") "$dev/migration/neg/$n.zip" | Out-Null
    Sh "rm -f $dev/migration-import-result.json" | Out-Null
    Start-Autorun "import_pkg --es package_path $dev/migration/neg/$n.zip"
    if (-not (Wait-File "$dev/migration-import-result.json" 60)) { Log "neg ${n}: TIMEOUT"; continue }
    & $Adb pull "$dev/migration-import-result.json" (Join-Path $dest "device-neg-$n.json") | Out-Null
    $nj = Get-Content (Join-Path $dest "device-neg-$n.json") -Raw | ConvertFrom-Json
    $code = if ($nj.ok) { 'OK(!!)' } else { $nj.error.code }
    Log ("neg $n => ok=" + $nj.ok + " code=" + $code + " msg=" + $(if ($nj.ok) { '' } else { $nj.error.message }))
}
$stateAfter = (Sh "sha256sum $dev/data/state.json") -split ' ' | Select-Object -First 1
Log ("device state unchanged after rejected packages: " + ($stateBefore -eq $stateAfter))

# ---------------------------------------------------------------- 8) optional restore
if ($RestoreBackup) {
    Log "restoring previous device files from backup"
    Sh "rm -rf $dev/data $dev/out $dev/task-host $dev/migration $dev/migration-import-result.json $dev/migration-export-result.json" | Out-Null
    & $Adb push "$backup\." "$dev/" | Out-Null
    Log ("restored files: " + (Sh "ls $dev | tr '\n' ' '"))
}
Log "DONE"