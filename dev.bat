@echo off
setlocal
rem Development mode: API with auto-reload on port 8000, interface with hot reload on port 5173.
cd /d "%~dp0"
call tools\windows-env.bat
if not exist "backend\.venv\Scripts\python.exe" (
  echo Run start.bat once first - it creates the Python environment.
  pause
  goto :eof
)
if not exist "frontend\node_modules" (
  pushd frontend
  call npm ci --no-fund --no-audit || exit /b 1
  popd
)
start "CodeLens API" cmd /k "backend\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --reload --reload-dir backend\app --host 127.0.0.1 --port 8000"
start "CodeLens UI" cmd /k "cd frontend && npm run dev"
timeout /t 4 /nobreak >nul
start "" http://localhost:5173
