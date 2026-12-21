@echo off
setlocal
cd /d "%~dp0"
title CodeLens AI
call tools\windows-env.bat

if not exist "backend\.venv\Scripts\python.exe" (
  echo [setup] Creating the Python environment - first run only...
  python -m venv backend\.venv || goto :fail
  backend\.venv\Scripts\python.exe -m pip install --disable-pip-version-check -q -r backend\requirements.txt || goto :fail
)
if not exist "frontend\dist\index.html" (
  echo [setup] Building the interface - first run only...
  pushd frontend
  if not exist node_modules call npm ci --no-fund --no-audit || goto :fail
  call npm run build || goto :fail
  popd
)

echo.
echo   CodeLens AI is starting at  http://127.0.0.1:8000
echo   Keep this window open. Press Ctrl+C here to stop.
echo.
start "" cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:8000"
backend\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
goto :eof

:fail
echo.
echo Setup failed - check the message above. Use Python 3.11+ and Node.js 22.12+ with npm.
pause
