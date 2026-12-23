<#
.SYNOPSIS
  End-to-end acceptance test for the MixFleet Windows installer.

.DESCRIPTION
  Run inside a clean Windows 10/11 x64 sandbox (no Python / FFmpeg / Chrome required; no admin needed):

    powershell -NoProfile -ExecutionPolicy Bypass -File packaging\acceptance.ps1 -Installer dist\MixFleet-1.0.0-win64-setup.exe

  Steps:
    1. silent per-user install (/VERYSILENT /CURRENTUSER) into the default %LOCALAPPDATA%\Programs\MixFleet;
       installer must be <= 250 MiB and self-contained (bundled python + sau site-packages + shared core
       DLL, no network needed at install or run time)
    2. seed legacy v0 user data (state.json without schema_version, settings.json with sau_* keys)
    3. launch -> /api/health ok on the shared core (`core.name = mixfleet-core`), bundled FFmpeg/FFprobe
       detected, listen address is 127.0.0.1 only, old data upgraded without loss (tasks/accounts/
       cookie bindings/legacy settings), zero manual sau setup (vendored/bundled engine + lock ok),
       plus window identity: native WebView2 shell (`webview` class, MixFleet title/icon/AUMID),
       no bundled Chrome-for-Testing child window / banner, single-instance activation, first-run screenshot
    4. browser compatibility: recheck probes with the real patchright launch path. Default
       installer = system-browser shim (slot chrome.exe is pwshim): must select a verified
       system Chrome/Edge and recover from a corrupt resolution cache; a --bundle-chromium
       build must select bundled-rev1208 and, when its directory is renamed away, fall back
       to system Chrome/Edge through a materialized pwshim slot. Diagnostics are asserted
       in <data>/browser-resolution.json + .log
    5. run one sample mix job (2 clips) through the local API and verify outputs exist
    6. migration package: export zip (no cookies/login), inspect, dry-run import and a real import
       into a fresh data dir using the installed runtime
    7. quit -> launcher exits, runtime.json removed, no python/chromium/webview2/ffmpeg left from the install/data dir
    8. silent upgrade (same dir) -> task/mix data in %LOCALAPPDATA%\MixFleet survives, still launches
    9. silent uninstall -> install dir, shortcuts and uninstall entry removed, user data kept by default

  Every step prints [PASS]/[FAIL]; the script exits 0 only if all checks pass and writes a JSON report.
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$Installer,
  [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\MixFleet'),
  [string]$DataDir = (Join-Path $env:LOCALAPPDATA 'MixFleet'),
  [switch]$NoWindow,
  # Issue 08/14: the installed layout is auto-detected (bundled Chromium vs pwshim slot);
  # this switch is kept for command-line compatibility with older invocations.
  [switch]$SystemBrowserOnly,
  # Issue 14: seed a v0 data dir (legacy state/settings) before the first launch
  # to prove the startup upgrade; pass -SkipLegacySeed for a pure fresh-profile run.
  [switch]$SkipLegacySeed,
  # Issue 08: when set, the browser fallback simulation (rename bundled chromium
  # away, expect system Chrome/Edge via pwshim) is skipped.
  [switch]$SkipBrowserFallback,
  [string]$ResultJson = ''
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Net.Http
Add-Type @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public class MixFleetWin {
  public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc cb, IntPtr lParam);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder sb, int max);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetClassName(IntPtr hWnd, StringBuilder sb, int max);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT r);
  [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);
  [DllImport("user32.dll", EntryPoint="GetClassLongPtrW")] public static extern IntPtr GetClassLongPtr(IntPtr hWnd, int index);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int cmd);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
  [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr ctx);
  static MixFleetWin() { try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch {} }
  public class Info {
    public long Hwnd; public string ClassName; public string Title; public int X, Y, W, H;
    public long IconSmall; public long IconBig; public long IconClassSmall; public long IconClassBig;
    public long Style; public string ProcPath;
  }
  public static Info Describe(IntPtr h) {
    Info i = new Info();
    i.Hwnd = h.ToInt64();
    StringBuilder t = new StringBuilder(512); GetWindowText(h, t, 512); i.Title = t.ToString();
    StringBuilder c = new StringBuilder(256); GetClassName(h, c, 256); i.ClassName = c.ToString();
    RECT r; GetWindowRect(h, out r); i.X = r.Left; i.Y = r.Top; i.W = r.Right - r.Left; i.H = r.Bottom - r.Top;
    i.IconSmall = SendMessage(h, 0x007F, IntPtr.Zero, IntPtr.Zero).ToInt64();
    i.IconBig = SendMessage(h, 0x007F, new IntPtr(1), IntPtr.Zero).ToInt64();
    i.IconClassSmall = GetClassLongPtr(h, -34).ToInt64();
    i.IconClassBig = GetClassLongPtr(h, -14).ToInt64();
    return i;
  }
  public static Info FindForPid(int pid) {
    Info found = null;
    EnumWindows(delegate(IntPtr h, IntPtr l) {
      uint wp; GetWindowThreadProcessId(h, out wp);
      if ((int)wp != pid) return true;
      if (!IsWindowVisible(h)) return true;
      StringBuilder c = new StringBuilder(256); GetClassName(h, c, 256);
      string cn = c.ToString();
      if (cn != "webview" && cn != "Chrome_WidgetWin_1") return true;
      found = Describe(h);
      return false;
    }, IntPtr.Zero);
    return found;
  }
  public static Info WaitForPid(int pid, int timeoutMs) {
    System.Diagnostics.Stopwatch sw = System.Diagnostics.Stopwatch.StartNew();
    while (sw.ElapsedMilliseconds < timeoutMs) {
      Info f = FindForPid(pid);
      if (f != null) return f;
      System.Threading.Thread.Sleep(50);
    }
    return null;
  }
  public static void Foreground(long hwnd) {
    IntPtr h = new IntPtr(hwnd);
    ShowWindow(h, 9);
    SetWindowPos(h, new IntPtr(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040);
    BringWindowToTop(h);
    SetForegroundWindow(h);
  }
  public static void UnTopmost(long hwnd) {
    SetWindowPos(new IntPtr(hwnd), new IntPtr(-2), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040);
  }
}
"@ -ErrorAction Stop

$script:Checks = New-Object System.Collections.ArrayList
$script:Failures = 0
$script:StartedAt = (Get-Date)
$script:Info = [ordered]@{ system_browser_only = [bool]$SystemBrowserOnly; skip_legacy_seed = [bool]$SkipLegacySeed }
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
  $names = @('MixFleet.exe', 'python.exe', 'chrome.exe', 'msedgewebview2.exe', 'ffmpeg.exe', 'ffprobe.exe')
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

function Save-ScreenShot {
  param([string]$Path)
  Add-Type -AssemblyName System.Drawing
  Add-Type -AssemblyName System.Windows.Forms
  try {
    $b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
    $bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.CopyFromScreen($b.X, $b.Y, 0, 0, (New-Object System.Drawing.Size($b.Width, $b.Height)))
    $g.Dispose()
    $bmp.Save($Path, [System.Drawing.Imaging.ImageFormat]::Png)
    $bmp.Dispose()
    return $true
  } catch {
    return $false
  }
}

function Invoke-Installer {
  param([string]$LogName)
  $logPath = Join-Path $script:Temproot $LogName
  $argList = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CURRENTUSER', ('/DIR="' + $InstallDir + '"'), '/MERGETASKS="desktopicon"', ('/LOG="' + $logPath + '"'))
  $sw = [System.Diagnostics.Stopwatch]::StartNew()
  $p = Start-Process -FilePath $Installer -ArgumentList $argList -Wait -PassThru
  $sw.Stop()
  return @{ ExitCode = $p.ExitCode; Ms = $sw.ElapsedMilliseconds; Log = $logPath }
}

function Start-MixFleet {
  param([string]$PassArgs = '')
  $argList = @('--data-dir', $DataDir)
  if (-not [string]::IsNullOrWhiteSpace($PassArgs)) { $argList += ($PassArgs -split '\s+') }
  $p = Start-Process -FilePath $ExePath -ArgumentList $argList -PassThru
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
  # Issue 14: installer size budget (250 MiB) — checked before anything is installed.
  $sizeLimitMiB = 250
  Check 'preflight.installer_le_250mib' (($installerItem.Length / 1MB) -le $sizeLimitMiB) ("{0:N1} MiB (limit {1} MiB)" -f ($installerItem.Length / 1MB), $sizeLimitMiB)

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
  foreach ($rel in @('app.py', 'mixfleet\server.py', 'mixfleet\web\index.html', 'mixfleet\composition.py', 'mixfleet\adapters\core_ffi.py', 'runtime\python\python.exe', 'runtime\ffmpeg\bin\ffmpeg.exe', 'runtime\ffmpeg\bin\ffprobe.exe', 'runtime\pwshim\pwshim.exe', 'runtime\chromium\chromium-1208\INSTALLATION_COMPLETE', 'publish-runtime.lock', 'LICENSE', 'NOTICE.md', 'brand.json')) {
    Check ("install.file:{0}" -f $rel) (Test-Path -LiteralPath (Join-Path $InstallDir $rel)) ''
  }
  # Issue 14: offline install self-containedness — shared core DLL + vendored publish engine +
  # its pinned dependencies in the embedded runtime (nothing fetched at install/run time).
  foreach ($rel in @('runtime\core\mixfleet_core.dll', 'runtime\sau\sau_cli.py', 'runtime\sau\conf.py', 'runtime\sau\.mixfleet-vendor.json', 'runtime\sau\sau_cli.py', 'runtime\python\Lib\site-packages\patchright', 'runtime\python\Lib\site-packages\cv2', 'runtime\python\Lib\site-packages\tinycss2', 'runtime\python\Lib\site-packages\segno')) {
    Check ("offline.asset:{0}" -f $rel) (Test-Path -LiteralPath (Join-Path $InstallDir $rel)) ''
  }
  $coreDllBytes = if (Test-Path -LiteralPath (Join-Path $InstallDir 'runtime\core\mixfleet_core.dll')) { (Get-Item -LiteralPath (Join-Path $InstallDir 'runtime\core\mixfleet_core.dll')).Length } else { 0 }
  Check 'offline.shared_core_dll_staged' ($coreDllBytes -gt 200KB) ("runtime\core\mixfleet_core.dll = {0} bytes" -f $coreDllBytes)
  # Issue 08/14: browser mode. Default installer = system-browser shim build (the
  # chromium-1208 slot holds runtime\pwshim\pwshim.exe, ~2 MB); --bundle-chromium
  # builds carry a real Chromium rev1208 there. Both ship runtime\pwshim\pwshim.exe.
  $browserExe = Join-Path $InstallDir 'runtime\chromium\chromium-1208\chrome-win64\chrome.exe'
  $browserBytes = if (Test-Path -LiteralPath $browserExe) { (Get-Item -LiteralPath $browserExe).Length } else { 0 }
  $isBundledBrowser = $browserBytes -gt 0 -and (Test-Path -LiteralPath (Join-Path $InstallDir 'runtime\chromium\chromium-1208\chrome-win64\chrome.dll'))
  $shimSlot = $browserBytes -gt 0 -and $browserBytes -lt 20MB
  Check 'install.browser_slot_mode' (($isBundledBrowser -and -not $shimSlot) -or ((-not $isBundledBrowser) -and $shimSlot)) $(if ($isBundledBrowser) { "bundled Chromium rev1208 (chrome.exe={0:N0} bytes)" -f $browserBytes } else { "system-browser shim slot (pwshim={0:N0} bytes)" -f $browserBytes })
  $script:Info.browser_mode = if ($isBundledBrowser) { 'bundled-chromium' } else { 'system-browser-shim' }
  Check 'install.browser_fallback_shim' (Test-Path -LiteralPath (Join-Path $InstallDir 'runtime\pwshim\pwshim.exe')) 'runtime\pwshim\pwshim.exe present for resolver fallback'
  $size = Get-TreeSize $InstallDir
  Check 'install.start_menu_shortcut' (Test-Path -LiteralPath $StartMenuShortcut) $StartMenuShortcut
  Check 'install.desktop_shortcut' (Test-Path -LiteralPath $DesktopShortcut) $DesktopShortcut
  $reg = Get-ItemProperty -LiteralPath $UninstallRegKey -ErrorAction SilentlyContinue
  Check 'install.uninstall_entry' ($null -ne $reg -and $reg.DisplayVersion -eq '1.0.0' -and $reg.DisplayName -eq 'MixFleet') ("DisplayName={0} DisplayVersion={1} InstallLocation={2}" -f $reg.DisplayName, $reg.DisplayVersion, $reg.InstallLocation)
  $script:Info.install_ms = $inst.Ms
  $script:Info.installed_files = $size.Files
  $script:Info.installed_bytes = $size.Bytes
  Write-Host ("installed: {0} files, {1:N1} MiB, {2} ms" -f $size.Files, ($size.Bytes / 1MB), $inst.Ms)

  # ------------------------------------------------------------------ 1b. legacy (v0) user data seed
  # Issue 14: an old desktop profile has no schema_version and carries sau_* settings,
  # local sau_account cookie bindings and a login map. Seed them before the first launch:
  # the app must upgrade in place (backups kept, nothing lost, no manual sau setup).
  $statePath = Join-Path $DataDir 'state.json'
  if (-not $SkipLegacySeed) {
    $null = New-Item -ItemType Directory -Force -Path $DataDir
    $legacyOutputDir = Join-Path $DataDir 'output\mix_legacy'
    $legacyState = [ordered]@{
      version = 1
      mix_tasks = @([ordered]@{
        id = 'mix_legacy'; name = '旧版任务'; created_at = '2026-01-01T10:00:00+08:00'; status = 'completed'; progress = 1.0; output_dir = $legacyOutputDir
        items = @([ordered]@{ index = 1; filename = 'legacy.mp4'; title = '旧版标题'; status = 'success'; progress = 1.0; output_path = (Join-Path $legacyOutputDir 'legacy.mp4'); duration = 1.0; width = 480; height = 854; size = 1234; has_audio = $true; log_tail = @('legacy log'); error = ''; hint = '' })
      })
      publish_tasks = @([ordered]@{
        id = 'pub_legacy'; created_at = '2026-01-01T11:00:00+08:00'; status = 'completed'; video_task_id = 'mix_legacy'; video_index = 1
        items = @([ordered]@{ id = 'rc_legacy'; platform = 'douyin'; account_id = 'acc_legacy'; alias = '旧主号'; status = 'success'; message = '已发布'; sau_account = 'legacy-cookie-1'; log_tail = @('pub log') })
      })
      accounts = @([ordered]@{ id = 'acc_legacy'; platform = 'douyin'; alias = '旧主号'; status = 'valid'; sau_account = 'legacy-cookie-1'; checking = $false })
      templates = @()
      previews = @()
      login = [ordered]@{ acc_legacy = [ordered]@{ status = 'idle'; qr_path = ''; qr_found = $false; log_tail = @() } }
    }
    $legacySettings = [ordered]@{
      sau_command = 'python -m legacy_sau'
      sau_dir = (Join-Path $script:Temproot 'legacy_sau')
      sau_cookies_dir = (Join-Path $script:Temproot 'legacy_cookies')
      min_interval_minutes = 3
      max_per_account_per_day = 6
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText((Join-Path $DataDir 'state.json'), ($legacyState | ConvertTo-Json -Depth 12), $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $DataDir 'settings.json'), ($legacySettings | ConvertTo-Json -Depth 6), $utf8NoBom)
    $script:Info.legacy_seed = $true
  }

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
  # Issue 14: the desktop composition root runs on the shared core (mixfleet_core.dll via FFI).
  Check 'api.shared_core_runtime' ([string]$health.core.name -eq 'mixfleet-core' -and [int]$health.core.contract_version -ge 1) ("core={0} version={1} contract={2}" -f $health.core.name, $health.core.version, $health.core.contract_version)
  $script:Info.shared_core = ("{0} {1} @ {2}" -f $health.core.name, $health.core.version, $health.core.path)

  # Issue 07/14: zero manual sau setup — vendored publish engine shipped in the installer,
  # runtime lock verified, embedded python runs it, and no sau_* keys leak into user settings.
  $sauInfo = $overview.tools.sau
  $sauCommand = @($sauInfo.command)
  $sauCmd0 = [string]($sauCommand | Select-Object -First 1)
  Check 'tools.sau_ready_no_manual_setup' ([bool]$sauInfo.ok) ("ok={0} source={1}" -f $sauInfo.ok, $sauInfo.source)
  Check 'tools.sau_bundled_source' ([string]$sauInfo.source -eq 'bundled') ("source={0}" -f $sauInfo.source)
  Check 'tools.sau_uses_installed_python' ($sauCmd0.StartsWith($InstallDir, [System.StringComparison]::OrdinalIgnoreCase)) ($sauCommand -join ' ')
  Check 'tools.sau_lock_ok' ([bool]$sauInfo.lock.ok) ("failed={0}" -f (@($sauInfo.lock.failed) -join ','))
  $settingsKeysUi = @($overview.settings.PSObject.Properties | ForEach-Object { $_.Name })
  Check 'tools.no_sau_settings_in_ui' (-not ($settingsKeysUi -match '^sau_')) ("settings keys={0}" -f ($settingsKeysUi -join ','))

  # Issue 14: old v0 profile upgraded at startup — tasks/accounts/cookie bindings/legacy settings kept.
  if (-not $SkipLegacySeed) {
    $migratedState = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
    Check 'migrate.state_schema_v1' ([int]$migratedState.schema_version -eq 1) ("schema_version={0}" -f $migratedState.schema_version)
    $stateBackupPath = Join-Path $DataDir 'state.v0.backup.json'
    Check 'migrate.state_backup_written' (Test-Path -LiteralPath $stateBackupPath) $stateBackupPath
    if (Test-Path -LiteralPath $stateBackupPath) {
      $seedBackup = Get-Content -LiteralPath $stateBackupPath -Raw -Encoding UTF8 | ConvertFrom-Json
      Check 'migrate.state_backup_is_v0' ($null -eq $seedBackup.schema_version -and @($seedBackup.mix_tasks).Count -eq 1 -and @($seedBackup.accounts).Count -eq 1) ("backup mix_tasks={0} accounts={1}" -f @($seedBackup.mix_tasks).Count, @($seedBackup.accounts).Count)
      Check 'migrate.state_backup_keeps_sau_account' ((Get-Content -LiteralPath $stateBackupPath -Raw -Encoding UTF8) -match 'legacy-cookie-1') ''
    }
    $settingsBackupPath = Join-Path $DataDir 'settings.v0.backup.json'
    Check 'migrate.settings_backup_written' (Test-Path -LiteralPath $settingsBackupPath) $settingsBackupPath
    if (Test-Path -LiteralPath $settingsBackupPath) {
      Check 'migrate.settings_backup_keeps_legacy_sau' ((Get-Content -LiteralPath $settingsBackupPath -Raw -Encoding UTF8) -match 'legacy_sau') ''
    }
    $settingsDoc = Get-Content -LiteralPath (Join-Path $DataDir 'settings.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $settingsDocKeys = @($settingsDoc.PSObject.Properties | ForEach-Object { $_.Name } | Sort-Object)
    $expectedSettingsKeys = @('ffmpeg_path', 'ffprobe_path', 'font_path', 'login_timeout_seconds', 'max_per_account_per_day', 'min_interval_minutes')
    Check 'migrate.settings_six_key_document' (@((Compare-Object $settingsDocKeys $expectedSettingsKeys)).Count -eq 0) ("keys={0}" -f ($settingsDocKeys -join ','))
    Check 'migrate.settings_values_preserved' ([int]$settingsDoc.min_interval_minutes -eq 3 -and [int]$settingsDoc.max_per_account_per_day -eq 6) ("min_interval_minutes={0} max_per_account_per_day={1}" -f $settingsDoc.min_interval_minutes, $settingsDoc.max_per_account_per_day)
    $migratedTask = @((Invoke-Api ($rt.url + 'api/mix/tasks')).tasks) | Where-Object { $_.id -eq 'mix_legacy' }
    Check 'migrate.legacy_mix_task_preserved' ($null -ne $migratedTask -and [string]$migratedTask.name -eq '旧版任务' -and @($migratedTask.items).Count -eq 1 -and [string]$migratedTask.items[0].title -eq '旧版标题') ''
    $migratedPub = @((Invoke-Api ($rt.url + 'api/publish/tasks')).tasks) | Where-Object { $_.id -eq 'pub_legacy' }
    Check 'migrate.legacy_publish_task_preserved' ($null -ne $migratedPub -and @($migratedPub.items).Count -eq 1) ''
    $migratedAcc = @((Invoke-Api ($rt.url + 'api/accounts')).accounts) | Where-Object { $_.id -eq 'acc_legacy' }
    Check 'migrate.legacy_account_preserved' ($null -ne $migratedAcc -and [string]$migratedAcc.alias -eq '旧主号') ''
    $stateAfterUpgrade = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8
    Check 'migrate.legacy_cookie_and_login_kept' ($stateAfterUpgrade -match 'legacy-cookie-1' -and $stateAfterUpgrade -match 'acc_legacy') ''
  }
  # DNS-rebinding / cross-origin protection is active in the installed build
  $evil = Invoke-RawRequest -Port ([int]$rt.port) -RequestText ("GET /api/settings HTTP/1.1`r`nHost: rebind.evil.example:{0}`r`nConnection: close`r`n`r`n" -f $rt.port)
  Check 'api.rejects_foreign_host' ($evil.Status -eq 403) ("status={0}" -f $evil.Status)

  # Issue 08/14: browser compatibility — the resolver probes candidates in order
  # (bundled Chromium rev1208 → system Chrome → system Edge) with the real
  # patchright launch path, picks the first that passes and writes diagnostics
  # (<data>/browser-resolution.json cache + browser-resolution.log).
  # Default installer = system-browser-shim build (no real chromium.dll in the slot,
  # chrome.exe there is the small pwshim); --bundle-chromium builds ship a real one.
  $chromiumSlot = Join-Path $InstallDir 'runtime\chromium\chromium-1208\chrome-win64'
  $slotExe = Join-Path $chromiumSlot 'chrome.exe'
  $hasBundledBrowser = Test-Path -LiteralPath (Join-Path $chromiumSlot 'chrome.dll')
  $resolutionCache = Join-Path $DataDir 'browser-resolution.json'
  $resolutionLog = Join-Path $DataDir 'browser-resolution.log'
  $script:Info.browser_mode = if ($hasBundledBrowser) { 'bundled-chromium' } else { 'system-browser-shim' }
  $recheck = Invoke-Api ($rt.url + 'api/tools/recheck') -Method 'POST' -Body '{}' -TimeoutMs 300000
  $recheckSelected = [string]$recheck.browser.selected
  $recheckUnverified = [bool]$recheck.browser.unverified
  if ($hasBundledBrowser) {
    Check 'browser.bundled_preflight_selected' ([bool]$recheck.ok -and $recheckSelected -eq 'bundled-rev1208' -and -not $recheckUnverified) ("selected={0} unverified={1} duration_ms={2}" -f $recheckSelected, $recheckUnverified, $recheck.browser.duration_ms)
    $script:Info.browser_selected = $recheckSelected
    Check 'browser.resolution_cache_written' (Test-Path -LiteralPath $resolutionCache) $resolutionCache
    if (-not $SkipBrowserFallback) {
      # fault injection: hide the bundled browser -> resolver must fall back to a
      # verified system Chrome/Edge through a freshly materialized pwshim slot.
      $chromiumDir = Join-Path $InstallDir 'runtime\chromium\chromium-1208'
      $chromiumMoved = Join-Path $InstallDir 'runtime\chromium\chromium-1208.bak'
      $fallbackOk = $false
      $fallbackDetail = ''
      try {
        Move-Item -LiteralPath $chromiumDir -Destination $chromiumMoved
        $fb = Invoke-Api ($rt.url + 'api/tools/recheck') -Method 'POST' -Body '{}' -TimeoutMs 300000
        $fbSelected = [string]$fb.browser.selected
        $shimExe = Join-Path $chromiumDir 'chrome-win64\chrome.exe'
        $shimBytes = if (Test-Path -LiteralPath $shimExe) { (Get-Item -LiteralPath $shimExe).Length } else { 0 }
        $fallbackOk = [bool]$fb.ok -and ($fbSelected -in @('chrome', 'msedge')) -and -not [bool]$fb.browser.unverified -and $shimBytes -gt 0 -and $shimBytes -lt 20MB
        $fallbackDetail = ("selected={0} slot_shim_bytes={1}" -f $fbSelected, $shimBytes)
        $script:Info.browser_fallback = $fbSelected
      } catch {
        $fallbackDetail = $_.Exception.Message
      } finally {
        # undo the simulation: drop the materialized shim slot and restore the bundled Chromium
        if (Test-Path -LiteralPath $chromiumMoved) {
          if (Test-Path -LiteralPath $chromiumDir) { Remove-Item -LiteralPath $chromiumDir -Recurse -Force -ErrorAction SilentlyContinue }
          Move-Item -LiteralPath $chromiumMoved -Destination $chromiumDir
        }
      }
      Check 'browser.system_fallback_on_missing_bundled' $fallbackOk $fallbackDetail
      $logText = if (Test-Path -LiteralPath $resolutionLog) { Get-Content -LiteralPath $resolutionLog -Raw -Encoding UTF8 } else { '' }
      Check 'browser.diagnostics_logged' ($logText -match 'selected=bundled-rev1208' -and $logText -match 'selected=(chrome|msedge)') $resolutionLog
      if ($fallbackOk) {
        $again = Invoke-Api ($rt.url + 'api/tools/recheck') -Method 'POST' -Body '{}' -TimeoutMs 240000
        Check 'browser.restored_to_bundled_after_fallback' ([string]$again.browser.selected -eq 'bundled-rev1208') ("selected={0}" -f $again.browser.selected)
      }
    } else {
      $script:Info.browser_fallback = 'skipped'
    }
  } else {
    # shim build: the bundled slot must be the pwshim, and the resolver must pick a verified system browser
    $slotBytes = if (Test-Path -LiteralPath $slotExe) { (Get-Item -LiteralPath $slotExe).Length } else { 0 }
    Check 'browser.shim_slot_present' ($slotBytes -gt 0 -and $slotBytes -lt 20MB) ("slot chrome.exe = {0} bytes (pwshim, not a real browser)" -f $slotBytes)
    $candKeys = (@($recheck.browser.candidates) | ForEach-Object { [string]$_.key }) -join ','
    Check 'browser.system_browser_selected' ([bool]$recheck.ok -and ($recheckSelected -in @('chrome', 'msedge')) -and -not $recheckUnverified) ("selected={0} unverified={1} candidates={2} duration_ms={3}" -f $recheckSelected, $recheckUnverified, $candKeys, $recheck.browser.duration_ms)
    $script:Info.browser_selected = $recheckSelected
    Check 'browser.resolution_cache_written' (Test-Path -LiteralPath $resolutionCache) $resolutionCache
    $logText = if (Test-Path -LiteralPath $resolutionLog) { Get-Content -LiteralPath $resolutionLog -Raw -Encoding UTF8 } else { '' }
    Check 'browser.diagnostics_logged' ($logText -match 'browser resolution: selected=' -and $logText -match ("selected=" + [regex]::Escape($recheckSelected))) $resolutionLog
    # the cache carries the candidate verdicts (diagnostics), the selected one passed every mandatory check
    $resDoc = if (Test-Path -LiteralPath $resolutionCache) { Get-Content -LiteralPath $resolutionCache -Raw -Encoding UTF8 | ConvertFrom-Json } else { $null }
    $selCand = if ($resDoc) { @($resDoc.candidates) | Where-Object { $_.key -eq $recheckSelected } | Select-Object -First 1 } else { $null }
    $mandatoryOk = $null -ne $selCand -and [bool]$selCand.ok -and [bool]$selCand.checks.handshake.ok -and [bool]$selCand.checks.browser_version.ok -and [bool]$selCand.checks.fingerprints.ok
    Check 'browser.diagnostics_candidates_recorded' ($null -ne $selCand -and $mandatoryOk) ("selected={0} version={1}" -f $(if ($selCand) { $selCand.key } else { '' }), $(if ($selCand) { $selCand.browser_version } else { '' }))
    if (-not $SkipBrowserFallback) {
      # fault injection: corrupt the resolution cache -> must be ignored and re-probed cleanly
      if (Test-Path -LiteralPath $resolutionCache) { [System.IO.File]::WriteAllText($resolutionCache, '{not-json', (New-Object System.Text.UTF8Encoding($false))) }
      $again = Invoke-Api ($rt.url + 'api/tools/recheck') -Method 'POST' -Body '{}' -TimeoutMs 300000
      $againSel = [string]$again.browser.selected
      Check 'browser.corrupt_cache_recovers' ([bool]$again.ok -and ($againSel -in @('chrome', 'msedge')) -and -not [bool]$again.browser.unverified) ("selected={0} unverified={1}" -f $againSel, $again.browser.unverified)
    } else {
      $script:Info.browser_fallback = 'skipped'
    }
  }

  if (-not $NoWindow) {
    $winSw = [System.Diagnostics.Stopwatch]::StartNew()
    $wInfo = [MixFleetWin]::WaitForPid([int]$start.Process.Id, 30000)
    $winSw.Stop()
    Check 'window.appears' ($null -ne $wInfo) ("after {0} ms (health+window total {1} ms)" -f $winSw.ElapsedMilliseconds, (0 + $start.HealthMs + $winSw.ElapsedMilliseconds))
    $script:Info.window_ms = $winSw.ElapsedMilliseconds
    if ($wInfo) {
      $rtFile = Join-Path $DataDir 'runtime.json'
      $rtNow = Get-Content -LiteralPath $rtFile -Raw -Encoding UTF8 | ConvertFrom-Json
      $script:Info.window_shell = [string]$rtNow.ui_shell
      $script:Info.window_class = $wInfo.ClassName
      $script:Info.window_title = $wInfo.Title
      $script:Info.window_aumid = [string]$rtNow.app_user_model_id
      $script:Info.window_rect = ("{0},{1} {2}x{3}" -f $wInfo.X, $wInfo.Y, $wInfo.W, $wInfo.H)
      $script:Info.window_icon = ("small={0};big={1};classSmall={2};classBig={3}" -f $wInfo.IconSmall, $wInfo.IconBig, $wInfo.IconClassSmall, $wInfo.IconClassBig)

      Check 'window.shell_webview2' ([string]$rtNow.ui_shell -eq 'webview2') ("ui_shell={0} ui_pid={1} python_pid={2}" -f $rtNow.ui_shell, $rtNow.ui_pid, $rtNow.python_pid)
      Check 'window.class_is_webview' ($wInfo.ClassName -eq 'webview') ("class={0}" -f $wInfo.ClassName)
      Check 'window.title_branded' ($wInfo.Title -like 'MixFleet*' -and $wInfo.Title -notmatch '127\.0\.0\.1' -and $wInfo.Title -notmatch 'Chrome' -and $wInfo.Title -notmatch 'chromium') ("title={0}" -f $wInfo.Title)
      Check 'window.title_matches_brand' ($wInfo.Title -eq [string]$rtNow.window_title -and $wInfo.Title -like 'MixFleet*' -and ([string]$rtNow.window_title).Length -ge 10) ("runtime.window_title={0}" -f $rtNow.window_title)
      $iconOk = (($wInfo.IconSmall -ne 0) -or ($wInfo.IconBig -ne 0)) -and (($wInfo.IconClassSmall -ne 0) -or ($wInfo.IconClassBig -ne 0))
      Check 'window.icon_embedded' $iconOk $script:Info.window_icon
      Check 'window.taskbar_aumid' ([string]$rtNow.app_user_model_id -eq 'MixFleet.Desktop.1') ("aumid={0}" -f $rtNow.app_user_model_id)
      Check 'window.size_reasonable' ($wInfo.W -ge 880 -and $wInfo.H -ge 560 -and $wInfo.W -gt $wInfo.H -and $wInfo.W -le 2400) $script:Info.window_rect

      # Issue 08: the publish engine legitimately launches the bundled chromium
      # (runtime\chromium\...) for preflight/login — only flag chrome.exe that
      # is NOT the publish browser (the old "Chrome for Testing" leftover).
      $installRoot = $InstallDir.TrimEnd('\')
      $pubBrowserDir = (Join-Path $installRoot 'runtime\chromium').TrimEnd('\')
      $badChrome = @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object {
        $exe = [string]$_.ExecutablePath; $cmd = [string]$_.CommandLine
        $isPublishBrowser = ($exe -and $exe.StartsWith($pubBrowserDir, [System.StringComparison]::OrdinalIgnoreCase)) -or
                            ($cmd -and $cmd.IndexOf($pubBrowserDir, [System.StringComparison]::OrdinalIgnoreCase) -ge 0)
        (-not $isPublishBrowser) -and (
          ($exe -and $exe.StartsWith($installRoot, [System.StringComparison]::OrdinalIgnoreCase)) -or
          ($cmd -and ($cmd.IndexOf($installRoot, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 -or $cmd.IndexOf($DataDir.TrimEnd('\'), [System.StringComparison]::OrdinalIgnoreCase) -ge 0))
        )
      })
      Check 'window.no_chrome_for_testing_child' ($badChrome.Count -eq 0) ("chrome.exe under install/data dir (excl. publish browser)={0}" -f $badChrome.Count)

      $wv2Procs = @(Get-CimInstance Win32_Process -Filter "Name='msedgewebview2.exe'" | Where-Object {
        $cmd = [string]$_.CommandLine
        $cmd -and ($cmd.IndexOf($DataDir.TrimEnd('\'), [System.StringComparison]::OrdinalIgnoreCase) -ge 0)
      })
      Check 'window.webview2_runtime_in_use' ($wv2Procs.Count -gt 0) ("msedgewebview2.exe processes for this data dir={0}" -f $wv2Procs.Count)
      Check 'window.webview2_profile_created' (Test-Path -LiteralPath (Join-Path $DataDir 'webview2-profile')) (Join-Path $DataDir 'webview2-profile')

      # first-instance window must survive a second launch; the second process exits 0 and activates the first
      $second = Start-Process -FilePath $ExePath -ArgumentList @('--data-dir', $DataDir) -PassThru
      $secondExited = $second.WaitForExit(10000)
      Check 'window.single_instance_activates' ($secondExited -and $second.ExitCode -eq 0) ("second launch exited={0} code={1}; launcher alive={2}" -f $secondExited, $(if ($secondExited) { $second.ExitCode } else { 'n/a' }), (-not $start.Process.HasExited))
      Check 'window.first_instance_alive' (-not $start.Process.HasExited) ''

      # first-run screenshot (saved next to the result JSON) + hash
      try {
        # Wait for WebView2 embed to finish (launcher logs it) and the page to render.
        $launcherLog = Join-Path $DataDir 'logs\launcher.log'
        $navDeadline = (Get-Date).AddSeconds(25)
        while ((Get-Date) -lt $navDeadline) {
          if (Test-Path -LiteralPath $launcherLog) {
            try {
              $logText = Get-Content -LiteralPath $launcherLog -Raw -Encoding UTF8
              if ($logText -match 'webview2 window created') { break }
            } catch {}
          }
          Start-Sleep -Milliseconds 150
        }
        Start-Sleep -Milliseconds 2400
        [MixFleetWin]::Foreground($wInfo.Hwnd)
        Start-Sleep -Milliseconds 900
        $shotPath = Join-Path (Split-Path -Parent $ResultJson) 'first_window.png'
        $shotOk = Save-ScreenShot $shotPath
        [MixFleetWin]::UnTopmost($wInfo.Hwnd)
        Start-Sleep -Milliseconds 100
        if ($shotOk -and (Test-Path -LiteralPath $shotPath)) {
          $script:Info.first_window_png = $shotPath
          $script:Info.first_window_png_sha256 = Get-Sha256 $shotPath
          Check 'window.first_frame_screenshot' $true ("{0} ({1} bytes, sha256={2})" -f $shotPath, (Get-Item -LiteralPath $shotPath).Length, $script:Info.first_window_png_sha256)
        } else {
          Check 'window.first_frame_screenshot' $false ("could not capture {0}" -f $shotPath)
        }
      } catch {
        Check 'window.first_frame_screenshot' $false $_.Exception.Message
      }
    }
  } else {
    $script:Info.window_skipped = 'NoWindow switch'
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

  # ------------------------------------------------------------------ 3b. migration package export / inspect / import
  # Issue 13/14: the desktop exports a portable migration package (tasks, outputs, settings;
  # never cookies/login state), validates it, dry-runs the import, and a fresh data dir can
  # import it with the installed runtime alone (no manual configuration).
  $migrationDir = Join-Path $script:Temproot 'migration'
  $null = New-Item -ItemType Directory -Force -Path $migrationDir
  $pkgPath = Join-Path $migrationDir 'MixFleet-migration.zip'
  $exportBody = @{ package_path = $pkgPath; include_media = $true } | ConvertTo-Json
  $exported = Invoke-Api ($rt.url + 'api/migration/export') -Method 'POST' -Body $exportBody -TimeoutMs 120000
  $pkgExists = Test-Path -LiteralPath $pkgPath
  $pkgBytes = if ($pkgExists) { (Get-Item -LiteralPath $pkgPath).Length } else { 0 }
  Check 'migration.export_package_created' ($pkgExists -and $pkgBytes -gt 0) ("{0} ({1} bytes)" -f $pkgPath, $pkgBytes)
  Check 'migration.export_excludes_secrets' (@($exported.package.excluded) -contains 'cookies' -and @($exported.package.excluded) -contains 'login_state') ("excluded={0}" -f (@($exported.package.excluded) -join ','))
  $script:Info.migration_package = $pkgPath
  if ($pkgExists) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [System.IO.Compression.ZipFile]::OpenRead($pkgPath)
    try {
      $zipEntries = @($zip.Entries | ForEach-Object { $_.FullName })
      $manifestEntry = $zip.Entries | Where-Object { $_.FullName -eq 'manifest.json' } | Select-Object -First 1
      $manifestJson = $null
      if ($manifestEntry) {
        $reader = New-Object System.IO.StreamReader($manifestEntry.Open(), [System.Text.Encoding]::UTF8)
        $manifestJson = $reader.ReadToEnd() | ConvertFrom-Json
        $reader.Close()
      }
      $stateEntry = $zip.Entries | Where-Object { $_.FullName -eq 'data/state.json' } | Select-Object -First 1
      $packedStateText = ''
      if ($stateEntry) {
        $reader2 = New-Object System.IO.StreamReader($stateEntry.Open(), [System.Text.Encoding]::UTF8)
        $packedStateText = $reader2.ReadToEnd()
        $reader2.Close()
      }
    } finally {
      $zip.Dispose()
    }
    Check 'migration.zip_layout' (($zipEntries -contains 'manifest.json') -and ($zipEntries -contains 'data/state.json') -and ($zipEntries -contains 'data/settings.json')) (($zipEntries | Select-Object -First 12) -join '; ')
    Check 'migration.manifest_excluded' ($null -ne $manifestJson -and (@($manifestJson.excluded) -contains 'cookies')) ("package_id={0}" -f $manifestJson.package_id)
    $leaky = @($zipEntries | Where-Object { $_ -match '(?i)cookie|login|profile|qr' })
    Check 'migration.zip_has_no_secrets' ($leaky.Count -eq 0) ("suspicious entries={0}" -f ($leaky -join ','))
    Check 'migration.zip_state_has_tasks_without_login' (($packedStateText -match 'mix_legacy') -and ($packedStateText -match [regex]::Escape($taskId)) -and ($packedStateText -notmatch '"login"') -and ($packedStateText -notmatch 'legacy-cookie-1')) ''
    $inspected = Invoke-Api ($rt.url + 'api/migration/inspect') -Method 'POST' -Body (@{ package_path = $pkgPath } | ConvertTo-Json) -TimeoutMs 60000
    Check 'migration.inspect_valid' ([bool]$inspected.inspect.valid) ("package_id={0} entries={1}" -f $inspected.inspect.package_id, @($inspected.inspect.entries).Count)
    $dry = Invoke-Api ($rt.url + 'api/migration/import') -Method 'POST' -Body (@{ package_path = $pkgPath; dry_run = $true } | ConvertTo-Json) -TimeoutMs 60000
    Check 'migration.import_dry_run' ([bool]$dry.import.dry_run -and @($dry.import.summary.mix_tasks.added).Count -eq 0) ("conflicts={0} kept_local={1} identical={2}" -f @($dry.import.conflicts).Count, (@($dry.import.summary.mix_tasks.kept_local) -join ','), (@($dry.import.summary.mix_tasks.identical) -join ','))

    # real import into a fresh data dir with the installed embedded runtime (offline, no UI)
    $importDataDir = Join-Path $script:Temproot 'imported-data'
    $null = New-Item -ItemType Directory -Force -Path $importDataDir
    $installedPython = Join-Path $InstallDir 'runtime\python\python.exe'
    $importCode = @"
import json, sys
from pathlib import Path
install = Path(r'$InstallDir')
sys.path.insert(0, str(install))
from mixfleet.core import AppCore
core = AppCore(root=install, data_dir=Path(r'$importDataDir'), start_worker=False)
try:
    result = core.import_migration_package(r'$pkgPath')
    payload = {
        'changed': bool(result.get('state_changed')),
        'mix_ids': [t['id'] for t in core.state['mix_tasks']],
        'publish_ids': [t['id'] for t in core.state['publish_tasks']],
        'core': core.core_info()['name'],
        'conflicts': len(result.get('conflicts') or []),
    }
    print('IMPORT_JSON:' + json.dumps(payload, ensure_ascii=False))
finally:
    core.shutdown()
"@
    $importOut = (& $installedPython -X utf8 -c $importCode 2>&1 | Out-String)
    $importLine = ($importOut -split "`r?`n" | Where-Object { $_ -like 'IMPORT_JSON:*' } | Select-Object -First 1)
    $importPayload = $null
    if ($importLine) { $importPayload = ($importLine.Substring('IMPORT_JSON:'.Length)) | ConvertFrom-Json }
    $importOk = $null -ne $importPayload -and [bool]$importPayload.changed -and (@($importPayload.mix_ids) -contains 'mix_legacy') -and (@($importPayload.mix_ids) -contains $taskId) -and (@($importPayload.publish_ids) -contains 'pub_legacy') -and ([string]$importPayload.core -eq 'mixfleet-core')
    Check 'migration.import_into_fresh_data_dir' $importOk ("mixed={0} publish={1} conflicts={2} core={3}" -f $(if ($importPayload) { @($importPayload.mix_ids) -join ',' } else { $importOut.Substring(0, [Math]::Min(300, $importOut.Length)) }), $(if ($importPayload) { @($importPayload.publish_ids) -join ',' } else { '' }), $(if ($importPayload) { $importPayload.conflicts } else { '' }), $(if ($importPayload) { $importPayload.core } else { '' }))
    if ($importOk) {
      $importedState = Get-Content -LiteralPath (Join-Path $importDataDir 'state.json') -Raw -Encoding UTF8 | ConvertFrom-Json
      Check 'migration.imported_state_schema_v1' ([int]$importedState.schema_version -eq 1 -and @($importedState.mix_tasks).Count -ge 2) ("schema_version={0} mix_tasks={1}" -f $importedState.schema_version, @($importedState.mix_tasks).Count)
    }
  }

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
