@echo off
setlocal EnableExtensions
cd /d "%~dp0"

chcp 65001 >nul 2>nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

set "PY="
if exist "%~dp0runtime\python\python.exe" set "PY=%~dp0runtime\python\python.exe"
if defined PY goto run

where py >nul 2>nul
if not errorlevel 1 (
  set "PY=py -3"
  goto run
)

where python >nul 2>nul
if not errorlevel 1 (
  set "PY=python"
  goto run
)

echo [MixFleet] Python 3 was not found on this computer.
echo [MixFleet] Option 1: install Python 3.10+ from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
echo [MixFleet] Option 2: download the portable package (Python + FFmpeg + Chromium included) from the GitHub Releases page.
pause
exit /b 1

:run
%PY% "%~dp0app.py" %*
if errorlevel 1 (
  echo.
  echo [MixFleet] MixFleet exited with an error. Read the messages above for the reason and next step.
  pause
)
endlocal
