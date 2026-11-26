@echo off
cd /d "%~dp0"
python --version >nul 2>&1
if errorlevel 1 goto nopython
if not exist ".venv\Scripts\python.exe" python -m venv .venv
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
if not exist "esp32cam_upload\config.h" copy "esp32cam_upload\config.example.h" "esp32cam_upload\config.h"
echo.
echo Setup finished. See README.md for the next step.
pause
exit /b 0
:nopython
echo Python was not found. Install Python 3.10 or newer from python.org and check "Add python.exe to PATH".
pause
exit /b 1
:failed
echo Package install failed. Check the internet connection and run this file again.
pause
exit /b 1
