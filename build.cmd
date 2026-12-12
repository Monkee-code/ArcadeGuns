@echo off
rem Builds dist\ArcadeGuns\ArcadeGuns.exe (copy it and its _internal folder beside launcher.json)
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (py -3 -m venv .venv || python -m venv .venv)
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt pyinstaller || exit /b 1
".venv\Scripts\python.exe" -m PyInstaller --noconfirm ArcadeGuns.spec
