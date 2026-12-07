@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Membuat virtual environment Python (.venv)...
    python -m venv .venv
    if errorlevel 1 (
        echo Gagal membuat .venv. Pastikan Python 3.10+ sudah terpasang di PATH.
        pause
        exit /b 1
    )
    echo [2/3] Menginstal dependensi dari requirements.txt...
    ".venv\Scripts\pip.exe" install -r requirements.txt
    if errorlevel 1 (
        echo Gagal menginstal dependensi.
        pause
        exit /b 1
    )
)

echo [3/3] Menjalankan WebGIS Lokal D3TLH Nasional 2025 di http://127.0.0.1:5000 ...
start "" "http://127.0.0.1:5000"
".venv\Scripts\python.exe" app.py
pause
