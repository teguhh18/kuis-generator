@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
%PY% --version >nul 2>nul || (
  echo Python tidak ditemukan. Install Python 3.10+ lalu jalankan lagi.
  pause
  exit /b 1
)
echo Membuka VideoSoal Studio di http://127.0.0.1:8899
start "" http://127.0.0.1:8899
%PY% run_web.py
pause
