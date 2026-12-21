@echo off
rem Only adjust this launcher's PATH. Prefer a JDK already selected by the user.
where javac >nul 2>&1 && exit /b 0
if defined JAVA_HOME if exist "%JAVA_HOME%\bin\javac.exe" (
  set "PATH=%JAVA_HOME%\bin;%PATH%"
  exit /b 0
)
if exist "%ProgramFiles%\Android\Android Studio\jbr\bin\javac.exe" set "PATH=%ProgramFiles%\Android\Android Studio\jbr\bin;%PATH%"
exit /b 0
