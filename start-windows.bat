@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
  if %errorlevel%==0 (
    py -3 zapi_bridge.py ui %*
    goto end
  )
)
where python >nul 2>nul
if %errorlevel%==0 (
  python zapi_bridge.py ui %*
  goto end
)
echo Instala Python 3.10 o superior / Install Python 3.10 or later: https://www.python.org/downloads/
:end
if errorlevel 1 pause
endlocal
