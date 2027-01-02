@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Downimg Suite - Windows Builder

echo ============================================================
echo   DOWNIMG SUITE - BUILD UNIFIED DESKTOP APPLICATION
echo ============================================================

powershell -NoProfile -ExecutionPolicy Bypass -Command "$p=Get-Process -Name DownimgSuite,DownimgNext,MediaHarvester -ErrorAction SilentlyContinue; if($p){$p | Select-Object ProcessName,Id | Format-Table -AutoSize; exit 2}else{exit 0}" >nul
if errorlevel 1 (
  echo [ERROR] Close Downimg Suite and its older standalone tools before building.
  exit /b 1
)

where py >nul 2>nul
if errorlevel 1 (echo [ERROR] Install Python 3.11 x64 and enable the Python Launcher.& exit /b 1)
if not exist ".venv\Scripts\python.exe" py -3.11 -m venv .venv
if errorlevel 1 goto :error
set "PY=%CD%\.venv\Scripts\python.exe"

echo [1/7] Checking Python dependencies...
"%PY%" -c "import PySide6, playwright, aiohttp, aiofiles, bs4, lxml, PIL, openpyxl, fitz, requests, yt_dlp, gallery_dl, imageio_ffmpeg" >nul 2>nul
if errorlevel 1 (
  "%PY%" -m pip install -r requirements.txt
  if errorlevel 1 goto :error
)

echo [2/7] Preparing bundled Chromium...
set "PLAYWRIGHT_BROWSERS_PATH=%CD%\playwright-browsers"
if not exist "%PLAYWRIGHT_BROWSERS_PATH%" mkdir "%PLAYWRIGHT_BROWSERS_PATH%"
dir /b "%PLAYWRIGHT_BROWSERS_PATH%\chromium-*" >nul 2>nul
if errorlevel 1 (
  "%PY%" -m playwright install chromium
  if errorlevel 1 goto :error
)

echo [3/7] Preparing output...
if exist "dist\DownimgSuite" rmdir /s /q "dist\DownimgSuite"
if exist "dist\DownimgSuite" (echo [ERROR] Cannot clear old build output.& goto :error)

echo [4/7] Building the unified application...
"%PY%" -m PyInstaller --noconfirm --clean --windowed --onedir --name DownimgSuite --distpath dist --workpath build\DownimgSuite --paths . --collect-all playwright --collect-all aiohttp --collect-all PIL --collect-all openpyxl --collect-all fitz --collect-all yt_dlp --collect-all gallery_dl --collect-all imageio_ffmpeg --collect-all requests --collect-all certifi suite_main.py
if errorlevel 1 goto :error

echo [5/7] Bundling Chromium...
xcopy "%PLAYWRIGHT_BROWSERS_PATH%" "dist\DownimgSuite\playwright-browsers\" /E /I /H /Y >nul
if errorlevel 1 goto :error

echo [6/7] Building standalone updater...
"%PY%" -m PyInstaller --noconfirm --clean --onefile --windowed --name DownimgUpdater --distpath dist\updater updater.py
if errorlevel 1 goto :error

echo [7/7] Writing app version and building installer...
if not defined APP_VERSION set "APP_VERSION=1.2.2"
echo {"version":"%APP_VERSION%"} > "dist\DownimgSuite\version.json"
set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC (echo [ERROR] Inno Setup 6 is required for the installer.& goto :error)
"%ISCC%" "installer\DownimgSuite.iss"
if errorlevel 1 goto :error

echo.
echo [SUCCESS] Unified application and installer built.
echo Application: dist\DownimgSuite\DownimgSuite.exe
echo Installer:   dist\installer\DownimgSuite-Setup.exe
echo Updater:     dist\updater\DownimgUpdater.exe
exit /b 0

:error
echo.
echo [ERROR] Build failed. No application was launched.
exit /b 1
