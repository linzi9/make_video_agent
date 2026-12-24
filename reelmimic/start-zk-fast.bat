@echo off
rem zongkong 專用 ReelMimic 快速副本（與原版 4318 隔離，不影響原工程）
setlocal
set "ROOT_DIR=%~dp0"
set "PORT=4319"
set "REELMIMIC_PROJECTS=%ROOT_DIR%projects"
set "REELMIMIC_EFFORT=low"
set "PYTHON=C:\Users\MECHREVO\Desktop\yingshihouqi\reelmimic\.venv\Scripts\python.exe"
set "FFMPEG_DIR=C:\Users\MECHREVO\Desktop\jiaoyu\runtime\ffmpeg\bin"
set "CHROME_PATH=C:\Program Files\Google\Chrome\Application\chrome.exe"
set "PRODUCER_HEADLESS_SHELL_PATH=C:\Program Files\Google\Chrome\Application\chrome.exe"
set "PRODUCER_EXPERIMENTAL_FAST_CAPTURE=false"
set "AUTO_RESUME=0"
set "NPM_CONFIG_PREFER_OFFLINE=true"
set "REELMIMIC_TURN_TIMEOUT_MS=2400000"
set "PATH=C:\Program Files\nodejs;C:\Users\MECHREVO\Desktop\yingshihouqi\hyperframes-runtime-088\node_modules\.bin;C:\Users\MECHREVO\Desktop\yingshihouqi\reelmimic\.venv\Scripts;%PATH%"
cd /d "%ROOT_DIR%app"
echo [zongkong-reelmimic] starting on http://127.0.0.1:%PORT% (projects=%REELMIMIC_PROJECTS%)
node server\index.ts
