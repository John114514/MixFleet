param(
    [Parameter(Mandatory=$true)][string]$Name,
    [string]$Manifest = '',
    [string]$Step = '1',
    [string]$Scroll = '',
    [string]$HostAction = '',
    [string]$HostManifest = '',
    [int]$WaitMs = 3600,
    [switch]$Fresh,
    [switch]$NoStop
)
$ErrorActionPreference = 'Stop'
$adb = 'D:\mf-probe-c-toolchain\sdk\platform-tools\adb.exe'
$dev = '5d521be1'
$ev = 'C:\Users\84052\WorkBuddy\2026-12-22-18-02-55\MixFleet\docs\reports\android-true-mix-3v1a'
$base = '/storage/emulated/0/Android/data/com.mixfleet.probe/files'
if ($Fresh) {
    & $adb -s $dev shell am force-stop com.mixfleet.probe | Out-Null
    Start-Sleep -Milliseconds 400
}
$amArgs = @('-s', $dev, 'shell', 'am', 'start', '-n', 'com.mixfleet.probe/.MainActivity', '--es', 'ui_step', $Step)
if ($Manifest -ne '') { $amArgs += @('--es', 'ui_manifest_file', "$base/migration/$Manifest") }
if ($Scroll -ne '') { $amArgs += @('--es', 'ui_scroll', $Scroll) }
if ($HostAction -ne '') { $amArgs += @('--es', 'host_action', $HostAction) }
if ($HostManifest -ne '') { $amArgs += @('--es', 'manifest_file', "$base/migration/$HostManifest") }
& $adb @amArgs 2>&1 | Select-Object -Last 1
Start-Sleep -Milliseconds $WaitMs
& $adb -s $dev exec-out screencap -p > (Join-Path "$ev\screenshots" "$Name.png")
& $adb -s $dev shell rm -f /sdcard/window.xml | Out-Null
& $adb -s $dev shell uiautomator dump /sdcard/window.xml 2>&1 | Out-Null
& $adb -s $dev pull /sdcard/window.xml (Join-Path "$ev\dumps" "$Name.xml") 2>&1 | Out-Null
$xml = Get-Content -LiteralPath (Join-Path "$ev\dumps" "$Name.xml") -Raw -Encoding UTF8
$texts = [regex]::Matches($xml, 'resource-id="com\.mixfleet\.probe:id/([a-z0-9_]+)"[^>]*?') | ForEach-Object { $_.Value }
Write-Output "captured $Name"
$ids = 'manifest_hint','btn_start_mix','slot_hook_info','slot_body_info','slot_ending_info','slot_bgm_info','page2_headline','page2_body','page1_body'
foreach ($id in $ids) {
    $m = [regex]::Match($xml, '<[^>]*resource-id="com\.mixfleet\.probe:id/' + $id + '"[^>]*>')
    if ($m.Success) {
        $node = $m.Value
        $t = [regex]::Match($node, 'text="([^"]*)"').Groups[1].Value
        $en = [regex]::Match($node, 'enabled="([^"]*)"').Groups[1].Value
        Write-Output ("  {0} enabled={1} text={2}" -f $id, $en, $t)
    }
}