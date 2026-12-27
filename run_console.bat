@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Виртуальное окружение .venv не найдено.
  echo Создайте его: uv venv .venv ^&^& uv pip install --python .venv\Scripts\python.exe -r requirements.txt
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m app --no-tray %*
pause
