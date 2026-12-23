param(
    [Parameter(Mandatory=$true)][string]$Name,
    [int]$WaitMs = 1200,
    [switch]$NoDump
)
$adb = 'D:\mf-probe-c-toolchain\sdk\platform-tools\adb.exe'
$root = 'C:\Users\84052\WorkBuddy\2026-12-22-18-02-55\MixFleet\docs\reports\android-schedule-publish'
$serial = '5d521be1'
if ($WaitMs -gt 0) { Start-Sleep -Milliseconds $WaitMs }
& $adb -s $serial shell screencap -p /sdcard/s25.png | Out-Null
& $adb -s $serial pull /sdcard/s25.png "$root\screenshots\$Name.png" | Out-Null
if (-not $NoDump) {
    & $adb -s $serial shell uiautomator dump /sdcard/u25.xml | Out-Null
    & $adb -s $serial pull /sdcard/u25.xml "$root\dumps\$Name.xml" | Out-Null
}
Write-Output "captured $Name"