@echo off
rem zongkong HTTP service launcher (defaults to 127.0.0.1 loopback only).
rem For non-loopback exposure (ZK_HOST=0.0.0.0), ZK_API_TOKEN must be set.
setlocal
set "ROOT_DIR=%~dp0"
cd /d "%ROOT_DIR%"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

rem Optional machine-specific overrides (ignored by git, never committed):
if exist "%ROOT_DIR%start-zk-server.local.bat" call "%ROOT_DIR%start-zk-server.local.bat"

if not defined PYTHON (
  if exist "%ROOT_DIR%.venv\Scripts\python.exe" (
    set "PYTHON=%ROOT_DIR%.venv\Scripts\python.exe"
  ) else if exist "%ROOT_DIR%..\.venv\Scripts\python.exe" (
    set "PYTHON=%ROOT_DIR%..\.venv\Scripts\python.exe"
  ) else (
    set "PYTHON=python"
  )
)
if not defined FFMPEG_DIR if exist "C:\ffmpeg\bin\ffmpeg.exe" set "FFMPEG_DIR=C:\ffmpeg\bin"
if defined FFMPEG_DIR set "PATH=%FFMPEG_DIR%;%PATH%"
if not defined ZK_HOST set "ZK_HOST=127.0.0.1"
if not defined ZK_PORT set "ZK_PORT=8780"

echo [zongkong] serving on http://%ZK_HOST%:%ZK_PORT% (API auth enabled if ZK_API_TOKEN is set)
"%PYTHON%" run.py serve --host "%ZK_HOST%" --port "%ZK_PORT%"
pause
