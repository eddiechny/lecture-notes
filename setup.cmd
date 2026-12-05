@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m venv .venv || goto :fail
.venv\Scripts\python.exe -m pip install -r requirements.txt || goto :fail
.venv\Scripts\python.exe -m app.install || goto :fail
exit /b 0
:fail
echo Setup failed.
exit /b 1
