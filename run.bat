@echo off
REM Dominions 6 Companion launcher (Windows)
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
  python server.py %*
) else (
  where py >nul 2>nul
  if %errorlevel%==0 (
    py server.py %*
  ) else (
    echo Python was not found on your PATH.
    echo Install Python 3 from https://www.python.org/downloads/ and try again.
    pause
  )
)
pause
