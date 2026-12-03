@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "src\gwangju_trade_search.py"
) else (
    python "src\gwangju_trade_search.py"
)
if errorlevel 1 (
    echo Run the installation steps in README.md.
    pause
    exit /b 1
)
