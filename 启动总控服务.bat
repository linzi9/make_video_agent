@echo off
setlocal
cd /d "C:\Users\MECHREVO\Desktop\yingshihouqi\zongkong"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "FFMPEG_DIR=C:\Users\MECHREVO\Desktop\jiaoyu\runtime\ffmpeg\bin"
set "PATH=%FFMPEG_DIR%;C:\Program Files\nodejs;%PATH%"
"C:\Users\MECHREVO\Desktop\yingshihouqi\.venv\Scripts\python.exe" run.py serve --host 0.0.0.0 --port 8780
pause
