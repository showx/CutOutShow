@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" preview.py %*
) else (
    python preview.py %*
)
if errorlevel 1 (
    pause
    exit /b 1
)
