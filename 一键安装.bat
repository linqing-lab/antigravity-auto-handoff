@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion

cd /d "%~dp0"

set "PY_CMD="

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -c "import sys; assert sys.version_info >= (3, 9)" >nul 2>nul
    if !errorlevel!==0 set "PY_CMD=py -3 -X utf8"
)

if not defined PY_CMD (
    where python >nul 2>nul
    if %errorlevel%==0 (
        python -c "import sys; assert sys.version_info >= (3, 9)" >nul 2>nul
        if !errorlevel!==0 set "PY_CMD=python -X utf8"
    )
)

if not defined PY_CMD (
    where python3 >nul 2>nul
    if %errorlevel%==0 (
        python3 -c "import sys; assert sys.version_info >= (3, 9)" >nul 2>nul
        if !errorlevel!==0 set "PY_CMD=python3 -X utf8"
    )
)

if not defined PY_CMD (
    echo [ERROR] Python 3.9+ not found. Please install Python 3.9 or newer first.
    echo Download: https://www.python.org/downloads/
    pause
    exit /b 1
)

%PY_CMD% "%~dp0install.py" %*
set "RC=%errorlevel%"
echo.
pause
exit /b %RC%
