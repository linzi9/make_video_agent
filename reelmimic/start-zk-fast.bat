@echo off
rem zongkong dedicated ReelMimic fast copy (isolated on port 4319, does not affect default 4318).
setlocal
set "ROOT_DIR=%~dp0"
set "PORT=4319"
set "REELMIMIC_PROJECTS=%ROOT_DIR%projects"
set "REELMIMIC_EFFORT=low"
if not defined ZONGKONG_ROOT set "ZONGKONG_ROOT=%ROOT_DIR%.."
if not defined REELMIMIC_MULTITOOL set "REELMIMIC_MULTITOOL=1"

rem Optional machine-specific overrides (ignored by git, never committed):
if exist "%ROOT_DIR%start-zk-fast.local.bat" call "%ROOT_DIR%start-zk-fast.local.bat"

if not defined PYTHON (
  if exist "%ROOT_DIR%.venv\Scripts\python.exe" (
    set "PYTHON=%ROOT_DIR%.venv\Scripts\python.exe"
  ) else if exist "%ROOT_DIR%..\.venv\Scripts\python.exe" (
    set "PYTHON=%ROOT_DIR%..\.venv\Scripts\python.exe"
  ) else if exist "%ROOT_DIR%..\..\.venv\Scripts\python.exe" (
    set "PYTHON=%ROOT_DIR%..\..\.venv\Scripts\python.exe"
  ) else (
    set "PYTHON=python"
  )
)
if not defined CHROME_PATH if exist "C:\Program Files\Google\Chrome\Application\chrome.exe" set "CHROME_PATH=C:\Program Files\Google\Chrome\Application\chrome.exe"
if not defined PRODUCER_HEADLESS_SHELL_PATH set "PRODUCER_HEADLESS_SHELL_PATH=%CHROME_PATH%"
set "PRODUCER_EXPERIMENTAL_FAST_CAPTURE=false"
set "AUTO_RESUME=0"
set "NPM_CONFIG_PREFER_OFFLINE=true"
set "REELMIMIC_TURN_TIMEOUT_MS=2400000"
if defined FFMPEG_DIR set "PATH=%FFMPEG_DIR%;%PATH%"
if defined HYPERFRAMES_BIN_DIR set "PATH=%HYPERFRAMES_BIN_DIR%;%PATH%"
cd /d "%ROOT_DIR%app"
echo [zongkong-reelmimic] starting on http://127.0.0.1:%PORT% (projects=%REELMIMIC_PROJECTS%)
node server\index.ts
