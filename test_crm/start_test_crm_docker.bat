@echo off
chcp 65001 >nul
cd /d "%~dp0"
docker compose -f docker-compose.yml up -d --build
if errorlevel 1 (
  echo Failed to start the test CRM container. Is Docker Desktop running?
  pause
  exit /b 1
)
echo.
echo Test CRM is running in Docker: http://127.0.0.1:8765/
echo Stop it with stop_test_crm_docker.bat
pause
