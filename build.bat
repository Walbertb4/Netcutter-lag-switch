@echo off
REM Run this on Windows, inside the project folder, by double-clicking
REM or from cmd. Python 3.9+ must be installed.

if exist .venv\Scripts\python.exe (
    .venv\Scripts\pip.exe install -r requirements.txt
    .venv\Scripts\python.exe -m PyInstaller --noconfirm NetCutter.spec
) else (
    pip install -r requirements.txt
    python -m PyInstaller --noconfirm NetCutter.spec
)

echo.
echo Done! Executable: dist\NetCutter.exe
pause
