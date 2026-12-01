@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.10+ not found on PATH. Install Python 3.10+ and retry.
    pause
    exit /b 1
)

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
    echo [ERROR] Python 3.10 or newer is required.
    python --version
    pause
    exit /b 1
)

where git >nul 2>&1
if errorlevel 1 (
    echo [ERROR] git not found on PATH. Install Git and retry.
    pause
    exit /b 1
)

where docker >nul 2>&1
if errorlevel 1 (
    echo [WARN] Docker not found. Running with local sandbox fallback.
) else (
    docker info >nul 2>&1
    if errorlevel 1 (
        echo [WARN] Docker is installed but not running. Running with local sandbox fallback.
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment in .venv ...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create .venv.
        pause
        exit /b 1
    )
)

call ".venv\Scripts\activate.bat"
echo Installing dependencies ...
pip install -q -r requirements.txt
if errorlevel 1 (
    echo [ERROR] pip install -r requirements.txt failed.
    pause
    exit /b 1
)

echo Starting coding-task-factory web UI ...
streamlit run dashboard/app.py
