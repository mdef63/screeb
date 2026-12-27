@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\pyinstaller.exe" (
  echo PyInstaller is not installed. Run:
  echo   uv pip install --python .venv\Scripts\python.exe -r requirements-build.txt
  exit /b 1
)
".venv\Scripts\pyinstaller.exe" --noconfirm --clean screeb.spec
if errorlevel 1 exit /b 1
if not exist "dist\config.yaml" copy /y "config.yaml" "dist\config.yaml" >nul
echo.
echo Build complete. See the dist folder.
