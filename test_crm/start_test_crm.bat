@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist "..\.venv\Scripts\python.exe" (
  echo Virtual environment ..\.venv not found.
  echo Run from the project folder where .venv is created.
  pause
  exit /b 1
)
"..\.venv\Scripts\python.exe" server.py %*
pause
