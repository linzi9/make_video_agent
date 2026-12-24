@echo off
setlocal
set "ROOT_DIR=%~dp0"
cd /d "%ROOT_DIR%"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

if not defined PYTHON (
  if exist "%ROOT_DIR%.venv\Scripts\python.exe" (
    set "PYTHON=%ROOT_DIR%.venv\Scripts\python.exe"
  ) else if exist "%ROOT_DIR%..\.venv\Scripts\python.exe" (
    set "PYTHON=%ROOT_DIR%..\.venv\Scripts\python.exe"
  ) else (
    set "PYTHON=python"
  )
)

set "ACCOUNT=%~1"
if not defined ACCOUNT set "ACCOUNT=default"

echo [zongkong] Starting Douyin QR login for account "%ACCOUNT%" ...
echo [zongkong] A browser window will open. Please scan the QR code with Douyin App and confirm on your phone.
"%PYTHON%" run.py douyin-login --account "%ACCOUNT%" --headed --wait-sec 150
pause
