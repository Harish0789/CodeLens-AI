@echo off
setlocal
cd /d "%~dp0" || goto :failed
title CodeLens AI
if not exist "backend\launch_windows.py" goto :extract
if not exist "tools\windows-env.bat" goto :extract
call tools\windows-env.bat

if exist "runtime\python.exe" goto :portable
if exist "START-HERE.txt" goto :extract
if not exist "tools\setup_windows.py" goto :extract
set "PY=backend\.venv\Scripts\python.exe"
if defined pythonLocation if exist "%pythonLocation%\python.exe" (
  "%pythonLocation%\python.exe" tools\setup_windows.py
  if errorlevel 1 goto :failed
  goto :run
)
py -3 -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if errorlevel 1 goto :python
py -3 tools\setup_windows.py
if errorlevel 1 goto :failed
goto :run

:python
where python.exe >nul 2>&1
if errorlevel 1 goto :missing
python -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if errorlevel 1 goto :missing
python tools\setup_windows.py
if errorlevel 1 goto :failed
goto :run

:portable
set "PY=runtime\python.exe"
if not exist "runtime\python313.zip" goto :extract
if not exist "runtime\packages\uvicorn\__init__.py" goto :extract
if not exist "frontend\dist\index.html" goto :extract

:run
if /i "%~1"=="--setup" exit /b 0
if /i "%~1"=="--check" (
  "%PY%" -B backend\launch_windows.py --check
) else (
  "%PY%" -B backend\launch_windows.py
)
if errorlevel 1 goto :failed
exit /b 0

:extract
echo Extract the entire Windows ZIP into a new, writable folder, then run start.bat there.
echo Do not open the launcher from inside the ZIP.
goto :failed

:missing
echo Source setup needs Python 3.11 or newer. For an easier start on Windows x64,
echo download CodeLens-AI-Windows-x64.zip at https://github.com/Harish0789/CodeLens-AI/releases/latest
:failed
echo.
echo CodeLens could not start. See the message above for the next step.
if "%~1"=="" pause
exit /b 1
