@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo First start: setting up Python for the launcher...
  py -3 -m venv .venv 2>nul || python -m venv .venv || goto :nopython
  ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || goto :failed
)
start "" ".venv\Scripts\pythonw.exe" gun_launcher.py %*
exit /b 0

:nopython
echo Python 3 was not found. Install it from https://www.python.org/downloads/ and run this again.
pause
exit /b 1

:failed
echo Installing pygame-ce failed. Check your internet connection and run this again.
pause
exit /b 1
