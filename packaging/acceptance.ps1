<#
.SYNOPSIS
  End-to-end acceptance test for the MixFleet Windows installer.

.DESCRIPTION
  Run inside a clean Windows 10/11 x64 sandbox (no Python / FFmpeg / Chrome required; no admin needed):

    powershell -NoProfile -ExecutionPolicy Bypass -File packaging\acceptance.ps1 -Installer dist\MixFleet-1.0.0-win64-setup.exe

  Steps:
    1. silent per-user install (/VERYSILENT /CURRENTUSER) into the default %LOCALAPPDATA%\Programs\MixFleet
    2. launch -> /api/health ok, bundled FFmpeg/FFprobe detected, listen address is 127.0.0.1 only
    3. run one sample mix job (2 clips) through the local API and verify outputs exist
    4. quit -> launcher exits, runtime.json removed, no python/chromium/ffmpeg left from the install dir
    5. silent upgrade (same dir) -> task/mix data in %LOCALAPPDATA%\MixFleet survives, still launches
    6. silent uninstall -> install dir, shortcuts and uninstall entry removed, user data kept by default

  Every step prints [PASS]/[FAIL]; the script exits 0 only if all checks pass and writes a JSON report.
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$Installer,
  [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\MixFleet'),
  [string]$DataDir = (Join-Path $env:LOCALAPPDATA 'MixFleet'),
  [switch]$NoWindow,
  [string]$ResultJson = ''
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Net.Http

$script:Checks = New-Object System.Collections.ArrayList
$script:Failures = 0
$script:StartedAt = (Get-Date)
$script:Info = [ordered]@{}
$script:Temproot = Join-Path $env:TEMP ("mixfleet_acceptance_" + [guid]::NewGuid().ToString('N').Substring(0, 8))
$null = New-Item -ItemType Directory -Force -Path $script:Temproot

if (-not $ResultJson) { $ResultJson = Join-Path $script:Temproot 'acceptance-result.json' }

$UninstallRegKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{7C1B9E3A-52F4-4C1D-9F27-2A6D8E4B10C5}_is1'
$StartMenuShortcut = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\MixFleet\MixFleet.lnk'
$DesktopShortcut = Join-Path ([Environment]::GetFolderPath('Desktop')) 'MixFleet.lnk'
$ExePath = Join-Path $InstallDir 'MixFleet.exe'

function Check {
  param([string]$Name, [bool]$Ok, [string]$Detail = '')
  $null = $script:Checks.Add([ordered]@{ name = $Name; ok = $Ok; detail = $Detail })
  if ($Ok) {
    Write-Host ("[PASS] {0} {1}" -f $Name, $Detail)
  } else {
    $script:Failures++
    Write-Host ("[FAIL] {0} {1}" -f $Name, $Detail) -ForegroundColor Red
  }
}

function Invoke-Api {
  param([string]$Url, [string]$Method = 'GET', [string]$Body = $null, [int]$TimeoutMs = 15000)
  $req = [System.Net.HttpWebRequest]::Create($Url)
  $req.Method = $Method
  $req.Proxy = $null
  $req.Timeout = $TimeoutMs
  $req.ReadWriteTimeout = $TimeoutMs
  $req.KeepAlive = $false
  if ($Body) {
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($Body)
    $req.ContentType = 'application/json'
    $req.ContentLength = $bytes.Length
    $stream = $req.GetRequestStream()
    $stream.Write($bytes, 0, $bytes.Length)
    $stream.Close()
  }
  $resp = $req.GetResponse()
  try {
    $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
    $text = $reader.ReadToEnd()
    $reader.Close()
  } finally {
    $resp.Close()
  }
  if ([string]::IsNullOrWhiteSpace($text)) { return $null }
  return ($text | ConvertFrom-Json)
}

function Test-Health {
  param([string]$BaseUrl)
  try {
    $req = [System.Net.HttpWebRequest]::Create($BaseUrl.TrimEnd('/') + '/api/health')
    $req.Method = 'GET'
    $req.Proxy = $null
    $req.Timeout = 2000
    $req.KeepAlive = $false
    $resp = $req.GetResponse()
    try {
      $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
      $text = $reader.ReadToEnd()
      $reader.Close()
    } finally {
      $resp.Close()
    }
    $obj = $text | ConvertFrom-Json
    return [bool]$obj.ok
  } catch {
    return $false
  }
}

function Invoke-RawRequest {
  param([int]$Port, [string]$RequestText, [int]$TimeoutMs = 5000)
  $client = New-Object System.Net.Sockets.TcpClient
  $iar = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
  if (-not $iar.AsyncWaitHandle.WaitOne($TimeoutMs)) { $client.Close(); return @{ Status = 0; Text = '' } }
  $client.EndConnect($iar)
  $stream = $client.GetStream()
  $stream.ReadTimeout = $TimeoutMs
  $bytes = [System.Text.Encoding]::ASCII.GetBytes($RequestText)
  $stream.Write($bytes, 0, $bytes.Length)
  $reader = New-Object System.IO.StreamReader($stream, [System.Text.Encoding]::UTF8)
  try { $text = $reader.ReadToEnd() } catch { $text = '' }
  $reader.Close()
  $client.Close()
  $status = 0
  if ($text -match '^HTTP/1\.\d (\d+)') { $status = [int]$Matches[1] }
  return @{ Status = $status; Text = $text }
}

function Get-MixFleetProcesses {
  $needleDir = $InstallDir.TrimEnd('\')
  $needleData = $DataDir.TrimEnd('\')
  $names = @('MixFleet.exe', 'python.exe', 'chrome.exe', 'ffmpeg.exe', 'ffprobe.exe')
  $found = @()
  foreach ($p in (Get-CimInstance Win32_Process -Filter ("Name = '" + ($names -join "' OR Name = '") + "'"))) {
    if ($p.ProcessId -eq $PID) { continue }
    $exe = [string]$p.ExecutablePath
    $cmd = [string]$p.CommandLine
    $match = $false
    if ($exe -and $exe.StartsWith($needleDir, [System.StringComparison]::OrdinalIgnoreCase)) { $match = $true }
    if ($cmd -and ($cmd.IndexOf($needleDir, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 -or $cmd.IndexOf($needleData, [System.StringComparison]::OrdinalIgnoreCase) -ge 0)) { $match = $true }
    if ($match) {
      $found += [pscustomobject]@{ ProcessId = $p.ProcessId; Name = $p.Name; CommandLine = $cmd }
    }
  }
  return $found
}

function Get-TreeSize {
  param([string]$Path)
  if (-not (Test-Path -LiteralPath $Path)) { return @{ Bytes = 0; Files = 0 } }
  $items = Get-ChildItem -LiteralPath $Path -Recurse -File -Force -ErrorAction SilentlyContinue
  $sum = 0
  foreach ($i in $items) { $sum += $i.Length }
  return @{ Bytes = $sum; Files = @($items).Count }
}

function Get-Sha256 {
  param([string]$Path)
  return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Invoke-Installer {
  param([string]$LogName)
  $logPath = Join-Path $script:Temproot $LogName
  $argList = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CURRENTUSER', ('/DIR="' + $InstallDir + '"'), ('/LOG="' + $logPath + '"'))
  $sw = [System.Diagnostics.Stopwatch]::StartNew()
  $p = Start-Process -FilePath $Installer -ArgumentList $argList -Wait -PassThru
  $sw.Stop()
  return @{ ExitCode = $p.ExitCode; Ms = $sw.ElapsedMilliseconds; Log = $logPath }
}

function Start-MixFleet {
  param([string]$PassArgs = '')
  if ([string]::IsNullOrWhiteSpace($PassArgs)) {
    $p = Start-Process -FilePath $ExePath -PassThru
  } else {
    $p = Start-Process -FilePath $ExePath -ArgumentList $PassArgs -PassThru
  }
  $sw = [System.Diagnostics.Stopwatch]::StartNew()
  $rt = $null
  $healthMs = -1
  while ($sw.ElapsedMilliseconds -lt 60000) {
    if ($p.HasExited) { break }
    $rtFile = Join-Path $DataDir 'runtime.json'
    if (Test-Path -LiteralPath $rtFile) {
      try {
        $rt = Get-Content -LiteralPath $rtFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($rt.url -and (Test-Health $rt.url)) {
          $healthMs = $sw.ElapsedMilliseconds
          break
        }
      } catch { $rt = $null }
    }
    Start-Sleep -Milliseconds 40
  }
  $sw.Stop()
  return @{ Process = $p; Runtime = $rt; HealthMs = $healthMs }
}

function Stop-MixFleet {
  param($LauncherProcess)
  $sw = [System.Diagnostics.Stopwatch]::StartNew()
  $quit = Start-Process -FilePath $ExePath -ArgumentList '--quit' -PassThru -WindowStyle Hidden
  $null = $quit.WaitForExit(10000)
  $exited = $false
  if ($LauncherProcess) { $exited = $LauncherProcess.WaitForExit(20000) }
  $sw.Stop()
  $deadline = (Get-Date).AddSeconds(6)
  $left = @()
  while ((Get-Date) -lt $deadline) {
    $left = @(Get-MixFleetProcesses)
    if ($left.Count -eq 0) { break }
    Start-Sleep -Milliseconds 200
  }
  return @{ Ms = $sw.ElapsedMilliseconds; LauncherExited = $exited; Survivors = $left }
}

try {
  # ------------------------------------------------------------------ preflight
  $Installer = (Resolve-Path -LiteralPath $Installer).Path
  $installerItem = Get-Item -LiteralPath $Installer
  $installerHash = Get-Sha256 $Installer
  Write-Host ("MixFleet acceptance: installer={0} size={1} sha256={2}" -f $installerItem.Name, $installerItem.Length, $installerHash)
  Check 'preflight.installer_exists' ($installerItem.Length -gt 50MB) ("{0} bytes" -f $installerItem.Length)

  $dirty = $false
  if ((Test-Path -LiteralPath $InstallDir) -and (@(Get-ChildItem -LiteralPath $InstallDir -Force -ErrorAction SilentlyContinue).Count -gt 0)) { $dirty = $true }
  if ((Test-Path -LiteralPath $DataDir) -and (@(Get-ChildItem -LiteralPath $DataDir -Force -ErrorAction SilentlyContinue).Count -gt 0)) { $dirty = $true }
  Check 'preflight.clean_home' (-not $dirty) ("install=$InstallDir data=$DataDir" + $(if ($dirty) { ' (non-empty; run in a clean sandbox or remove them first)' } else { '' }))
  if ($dirty) { throw 'preflight failed: install dir or data dir already exists; run in a clean sandbox' }

  $script:Info.installer = $Installer
  $script:Info.installer_size = $installerItem.Length
  $script:Info.installer_sha256 = $installerHash

  # ------------------------------------------------------------------ 1. silent install
  $inst = Invoke-Installer 'install.log'
  Check 'install.exit_code' ($inst.ExitCode -eq 0) ("exit={0} in {1} ms" -f $inst.ExitCode, $inst.Ms)
  Check 'install.launcher_exe' (Test-Path -LiteralPath $ExePath) $ExePath
  $vi = (Get-Item -LiteralPath $ExePath).VersionInfo
  Check 'install.version_info' ($vi.ProductVersion -and $vi.ProductName -eq 'MixFleet') ("ProductVersion={0} ProductName={1} Description={2}" -f $vi.ProductVersion, $vi.ProductName, $vi.FileDescription)
  foreach ($rel in @('app.py', 'mixfleet\server.py', 'mixfleet\web\index.html', 'runtime\python\python.exe', 'runtime\ffmpeg\bin\ffmpeg.exe', 'runtime\ffmpeg\bin\ffprobe.exe', 'runtime\chromium\chrome-win64\chrome.exe', 'LICENSE', 'NOTICE.md', 'brand.json')) {
    Check ("install.file:{0}" -f $rel) (Test-Path -LiteralPath (Join-Path $InstallDir $rel)) ''
  }
  $size = Get-TreeSize $InstallDir
  Check 'install.start_menu_shortcut' (Test-Path -LiteralPath $StartMenuShortcut) $StartMenuShortcut
  Check 'install.desktop_shortcut' (Test-Path -LiteralPath $DesktopShortcut) $DesktopShortcut
  $reg = Get-ItemProperty -LiteralPath $UninstallRegKey -ErrorAction SilentlyContinue
  Check 'install.uninstall_entry' ($null -ne $reg -and $reg.DisplayVersion -eq '1.0.0' -and $reg.DisplayName -eq 'MixFleet') ("DisplayName={0} DisplayVersion={1} InstallLocation={2}" -f $reg.DisplayName, $reg.DisplayVersion, $reg.InstallLocation)
  $script:Info.install_ms = $inst.Ms
  $script:Info.installed_files = $size.Files
  $script:Info.installed_bytes = $size.Bytes
  Write-Host ("installed: {0} files, {1:N1} MiB, {2} ms" -f $size.Files, ($size.Bytes / 1MB), $inst.Ms)

  # ------------------------------------------------------------------ 2. launch + health + tools
  $launchArgs = ''
  if ($NoWindow) { $launchArgs = '--no-window' }
  $start = Start-MixFleet -PassArgs $launchArgs
  $rt = $start.Runtime
  Check 'launch.healthy_within_60s' ($start.HealthMs -ge 0 -and $rt -ne $null) ("health after {0} ms url={1}" -f $start.HealthMs, $(if ($rt) { $rt.url } else { '' }))
  if (-not $rt) { throw 'app did not become healthy' }
  Check 'launch.loopback_only' ($rt.url -like 'http://127.0.0.1:*') $rt.url
  $conns = @(Get-NetTCPConnection -LocalPort ([int]$rt.port) -State Listen -ErrorAction SilentlyContinue)
  Check 'launch.listen_127.0.0.1' ($conns.Count -eq 1 -and $conns[0].LocalAddress -eq '127.0.0.1') (($conns | ForEach-Object { $_.LocalAddress + ':' + $_.LocalPort }) -join ',')
  $health = Invoke-Api ($rt.url + 'api/health')
  Check 'api.health' ([bool]$health.ok -and $health.version -eq '1.0.0') ("ok={0} version={1}" -f $health.ok, $health.version)
  $overview = Invoke-Api ($rt.url + 'api/overview')
  $ffmpegPath = [string]$overview.tools.ffmpeg.path
  $ffprobePath = [string]$overview.tools.ffprobe.path
  Check 'api.bundled_ffmpeg' ([bool]$overview.tools.ffmpeg.ok -and $ffmpegPath.StartsWith($InstallDir, [System.StringComparison]::OrdinalIgnoreCase)) $ffmpegPath
  Check 'api.bundled_ffprobe' ([bool]$overview.tools.ffprobe.ok -and $ffprobePath.StartsWith($InstallDir, [System.StringComparison]::OrdinalIgnoreCase)) $ffprobePath
  # DNS-rebinding / cross-origin protection is active in the installed build
  $evil = Invoke-RawRequest -Port ([int]$rt.port) -RequestText ("GET /api/settings HTTP/1.1`r`nHost: rebind.evil.example:{0}`r`nConnection: close`r`n`r`n" -f $rt.port)
  Check 'api.rejects_foreign_host' ($evil.Status -eq 403) ("status={0}" -f $evil.Status)

  if (-not $NoWindow) {
    $winSw = [System.Diagnostics.Stopwatch]::StartNew()
    $win = $null
    while ($winSw.ElapsedMilliseconds -lt 30000) {
      $win = Get-Process -Name 'chrome' -ErrorAction SilentlyContinue | Where-Object {
        try { $_.Path -and $_.Path.StartsWith($InstallDir, [System.StringComparison]::OrdinalIgnoreCase) -and $_.MainWindowHandle -ne 0 } catch { $false }
      } | Select-Object -First 1
      if ($win) { break }
      Start-Sleep -Milliseconds 50
    }
    $winSw.Stop()
    Check 'launch.window_appears' ($null -ne $win) ("after {0} ms (health+window total {1} ms)" -f $winSw.ElapsedMilliseconds, $start.HealthMs + $winSw.ElapsedMilliseconds)
    $script:Info.window_ms = $winSw.ElapsedMilliseconds
  }
  $procs = @(Get-MixFleetProcesses)
  $script:Info.process_count_running = $procs.Count
  Write-Host ("running processes under install/data dir: {0}" -f $procs.Count)
  $script:Info.health_ms = $start.HealthMs

  # ------------------------------------------------------------------ 3. sample mix job
  $assets = Join-Path $script:Temproot 'assets'
  $hooks = Join-Path $assets 'hooks'; $bodies = Join-Path $assets 'bodies'; $endings = Join-Path $assets 'endings'
  $null = New-Item -ItemType Directory -Force -Path $hooks, $bodies, $endings
  function New-Clip {
    param([string]$Out, [string]$Color, [double]$Seconds, [int]$Freq)
    $ffArgs = @('-y', '-hide_banner', '-loglevel', 'error',
      '-f', 'lavfi', '-i', ("color=c={0}:s=320x240:r=25:d={1}" -f $Color, $Seconds),
      '-f', 'lavfi', '-i', ("sine=frequency={0}:sample_rate=48000:duration={1}" -f $Freq, $Seconds),
      '-shortest', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '64k', '-t', ("{0}" -f $Seconds), $Out)
    & $ffmpegPath @ffArgs 2>$null
    return ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $Out))
  }
  $okHooks = New-Clip (Join-Path $hooks 'hook1.mp4') 'blue' 0.8 440
  $okBodies = New-Clip (Join-Path $bodies 'body1.mp4') 'red' 0.8 520
  $okEndings = New-Clip (Join-Path $endings 'ending1.mp4') 'purple' 0.6 660
  Check 'mix.assets_created' ($okHooks -and $okBodies -and $okEndings) $assets
  if (-not ($okHooks -and $okBodies -and $okEndings)) { throw 'could not create test clips with bundled ffmpeg' }

  $payload = [ordered]@{
    hooks_dir = $hooks; bodies_dir = $bodies; endings_dir = $endings; bgm_dir = ''
    count = 2; aspect = '9:16'; resolution = '480p'; transition = 'none'; transition_duration = 0
    title_mode = 'none'; titles_text = ''; variant_mirror = $false; variant_color = $false; name_prefix = 'acc'
  } | ConvertTo-Json -Depth 5
  $mixSw = [System.Diagnostics.Stopwatch]::StartNew()
  $created = Invoke-Api ($rt.url + 'api/mix/tasks') -Method 'POST' -Body $payload -TimeoutMs 30000
  $taskId = [string]$created.task.id
  Check 'mix.task_created' (-not [string]::IsNullOrWhiteSpace($taskId)) ("task={0}" -f $taskId)
  $task = $null
  while ($mixSw.ElapsedMilliseconds -lt 180000) {
    $task = (Invoke-Api ($rt.url + 'api/mix/tasks/' + $taskId)).task
    if ($task.status -in @('completed', 'failed', 'cancelled', 'interrupted')) { break }
    Start-Sleep -Milliseconds 400
  }
  $mixSw.Stop()
  Check 'mix.task_completed' ($task.status -eq 'completed') ("status={0} items={1} in {2} ms" -f $task.status, @($task.items).Count, $mixSw.ElapsedMilliseconds)
  $itemsOk = $true
  $outPaths = @()
  foreach ($it in @($task.items)) {
    $op = [string]$it.output_path
    $outPaths += $op
    if ($it.status -ne 'success' -or -not (Test-Path -LiteralPath $op) -or ((Get-Item -LiteralPath $op).Length -le 0)) { $itemsOk = $false }
  }
  Check 'mix.outputs_exist' ($itemsOk -and @($task.items).Count -eq 2) (($outPaths | ForEach-Object { $_ }) -join '; ')
  $statePath = Join-Path $DataDir 'state.json'
  Check 'mix.state_persisted' (Test-Path -LiteralPath $statePath) $statePath
  $script:Info.mix_ms = $mixSw.ElapsedMilliseconds
  $script:Info.mix_task_id = $taskId
  $script:Info.mix_outputs = $outPaths

  # ------------------------------------------------------------------ 4. quit + cleanup
  $stop = Stop-MixFleet -LauncherProcess $start.Process
  Check 'shutdown.launcher_exited' ($stop.LauncherExited -and $start.Process.HasExited -and $start.Process.ExitCode -eq 0) ("exit in {0} ms" -f $stop.Ms)
  Check 'shutdown.no_leftover_processes' (@($stop.Survivors).Count -eq 0) (($stop.Survivors | ForEach-Object { "{0}:{1}" -f $_.Name, $_.ProcessId }) -join ',')
  Check 'shutdown.runtime_json_removed' (-not (Test-Path -LiteralPath (Join-Path $DataDir 'runtime.json'))) ''
  $script:Info.shutdown_ms = $stop.Ms
  $stateHashBefore = Get-Sha256 $statePath
  $script:Info.state_sha256 = $stateHashBefore

  # ------------------------------------------------------------------ 5. silent upgrade keeps data
  $inst2 = Invoke-Installer 'upgrade.log'
  Check 'upgrade.exit_code' ($inst2.ExitCode -eq 0) ("exit={0} in {1} ms" -f $inst2.ExitCode, $inst2.Ms)
  $stateHashAfter = Get-Sha256 $statePath
  Check 'upgrade.data_preserved' ($stateHashBefore -eq $stateHashAfter) ("state.json sha256 unchanged={0}" -f ($stateHashBefore -eq $stateHashAfter))
  $outputsStill = $true
  foreach ($op in $outPaths) { if (-not (Test-Path -LiteralPath $op)) { $outputsStill = $false } }
  Check 'upgrade.outputs_preserved' $outputsStill ("{0} output file(s)" -f $outPaths.Count)
  $reg2 = Get-ItemProperty -LiteralPath $UninstallRegKey -ErrorAction SilentlyContinue
  Check 'upgrade.uninstall_entry_intact' ($null -ne $reg2 -and $reg2.DisplayVersion -eq '1.0.0') ("DisplayVersion={0}" -f $reg2.DisplayVersion)

  $start2 = Start-MixFleet -PassArgs $launchArgs
  Check 'upgrade.relaunch_healthy' ($start2.HealthMs -ge 0 -and $start2.Runtime -ne $null) ("health after {0} ms" -f $start2.HealthMs)
  if ($start2.Runtime) {
    $tasks = Invoke-Api ($start2.Runtime.url + 'api/mix/tasks')
    $ids = @($tasks.tasks | ForEach-Object { $_.id })
    Check 'upgrade.previous_task_loaded' ($ids -contains $taskId) ("tasks={0}" -f ($ids -join ','))
  }
  $stop2 = Stop-MixFleet -LauncherProcess $start2.Process
  Check 'upgrade.clean_shutdown' ($stop2.LauncherExited -and @($stop2.Survivors).Count -eq 0) ("exit in {0} ms survivors={1}" -f $stop2.Ms, @($stop2.Survivors).Count)
  $script:Info.upgrade_ms = $inst2.Ms

  # ------------------------------------------------------------------ 6. silent uninstall (keeps user data by default)
  $unins = Join-Path $InstallDir 'unins000.exe'
  Check 'uninstall.uninstaller_present' (Test-Path -LiteralPath $unins) $unins
  $unSw = [System.Diagnostics.Stopwatch]::StartNew()
  $un = Start-Process -FilePath $unins -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART') -PassThru
  $null = $un.WaitForExit(30000)
  $removed = $false
  while ($unSw.ElapsedMilliseconds -lt 90000) {
    $exeGone = -not (Test-Path -LiteralPath $ExePath)
    $keyGone = -not (Test-Path -LiteralPath $UninstallRegKey)
    if ($exeGone -and $keyGone) { $removed = $true; break }
    Start-Sleep -Milliseconds 300
  }
  $unSw.Stop()
  Check 'uninstall.completed' $removed ("after {0} ms" -f $unSw.ElapsedMilliseconds)
  $dirSw = [System.Diagnostics.Stopwatch]::StartNew()
  while ($dirSw.ElapsedMilliseconds -lt 30000) {
    if (-not (Test-Path -LiteralPath $InstallDir)) { break }
    Start-Sleep -Milliseconds 250
  }
  $dirSw.Stop()
  $dirLeft = @()
  if (Test-Path -LiteralPath $InstallDir) { $dirLeft = @(Get-ChildItem -LiteralPath $InstallDir -Force -Recurse -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FullName) }
  Check 'uninstall.install_dir_removed' (-not (Test-Path -LiteralPath $InstallDir)) ("remaining={0}" -f ($dirLeft -join '; '))
  Check 'uninstall.start_menu_removed' (-not (Test-Path -LiteralPath $StartMenuShortcut)) ''
  Check 'uninstall.desktop_shortcut_removed' (-not (Test-Path -LiteralPath $DesktopShortcut)) ''
  Check 'uninstall.registry_entry_removed' (-not (Test-Path -LiteralPath $UninstallRegKey)) ''
  Check 'uninstall.user_data_kept_by_default' ((Test-Path -LiteralPath $statePath) -and ((Get-Sha256 $statePath) -eq $stateHashBefore)) $DataDir
  $outputsKept = $true
  foreach ($op in $outPaths) { if (-not (Test-Path -LiteralPath $op)) { $outputsKept = $false } }
  Check 'uninstall.outputs_kept_by_default' $outputsKept ''
  $leftAfterUninstall = @(Get-MixFleetProcesses)
  Check 'uninstall.no_leftover_processes' ($leftAfterUninstall.Count -eq 0) (($leftAfterUninstall | ForEach-Object { "{0}:{1}" -f $_.Name, $_.ProcessId }) -join ',')
  $script:Info.uninstall_ms = $unSw.ElapsedMilliseconds
} catch {
  Check 'fatal' $false $_.Exception.Message
  Write-Host ("[FATAL] {0}" -f $_.Exception.Message) -ForegroundColor Red
  Write-Host $_.ScriptStackTrace
} finally {
  $passed = @($script:Checks | Where-Object { $_.ok }).Count
  $total = @($script:Checks).Count
  $report = [ordered]@{
    timestamp = $script:StartedAt.ToString('o')
    passed = ($script:Failures -eq 0)
    checks_passed = $passed
    checks_total = $total
    failures = $script:Failures
    install_dir = $InstallDir
    data_dir = $DataDir
    info = $script:Info
    checks = $script:Checks
  }
  $json = $report | ConvertTo-Json -Depth 8
  [System.IO.File]::WriteAllText($ResultJson, $json, (New-Object System.Text.UTF8Encoding($false)))
  Write-Host ("result json: {0}" -f $ResultJson)
  if ($script:Failures -eq 0) {
    Write-Host ("ACCEPTANCE PASSED ({0}/{1} checks)" -f $passed, $total) -ForegroundColor Green
  } else {
    Write-Host ("ACCEPTANCE FAILED ({0} failures, {1}/{2} checks passed)" -f $script:Failures, $passed, $total) -ForegroundColor Red
  }
}
if ($script:Failures -eq 0) { exit 0 } else { exit 1 }
