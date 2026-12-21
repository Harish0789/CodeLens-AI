@echo off
setlocal
cd /d "%~dp0"
if /i "%~1"=="--check" (
  call start.bat --check
  exit /b
)
if exist "runtime\python.exe" goto :portable
call start.bat --setup
if errorlevel 1 goto :failed
call tools\windows-env.bat
where npm.cmd >nul 2>&1
if errorlevel 1 goto :portable
if not exist "frontend\node_modules\.bin\vite.cmd" (
  pushd frontend
  call npm ci --no-fund --no-audit
  if errorlevel 1 goto :failed
  popd
)
echo Starting the development servers. Close both when finished.
start "CodeLens API" cmd /k "backend\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --reload --reload-dir backend\app --host 127.0.0.1 --port 8000"
cd frontend
call npm run dev -- --open --strictPort
exit /b

:portable
echo Opening the prebuilt interface. Use the source download for development.
call start.bat
exit /b

:failed
echo Development setup failed. Check the message above and try again.
pause
exit /b 1
