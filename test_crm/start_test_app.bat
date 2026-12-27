@echo off
chcp 65001 >nul
cd /d "%~dp0.."
set "EXE="
for %%f in ("dist\*.exe") do set "EXE=%%~ff"
if defined EXE (
  start "" "%EXE%" --config "%~dp0config.yaml"
  exit /b 0
)
if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" -m app --config "%~dp0config.yaml"
  exit /b 0
)
echo Neither dist exe nor .venv was found.
pause
exit /b 1
