@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion

cd /d "%~dp0"

set "PY_EXE="
set "USE_PY_LAUNCHER=0"

rem 1. 优先尝试 Windows 官方 py 启动器（绕过 WindowsApps 空壳）
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -c "import sys; assert sys.version_info >= (3, 9)" >nul 2>nul
    if !errorlevel!==0 (
        set "USE_PY_LAUNCHER=1"
        goto :run_installer
    )
)

rem 2. 遍历 PATH 中全部 python / python3 候选（跳过排在前面的 Microsoft Store 空壳）
for %%N in (python python3) do (
    for /f "delims=" %%P in ('where %%N 2^>nul') do (
        if not defined PY_EXE (
            "%%~P" -c "import sys; assert sys.version_info >= (3, 9)" >nul 2>nul
            if !errorlevel!==0 set "PY_EXE=%%~P"
        )
    )
)

rem 3. 即使未勾选 Add Python to PATH，也自动扫描 Windows 常见官方安装目录
if not defined PY_EXE (
    for %%D in (
        "%LOCALAPPDATA%\Programs\Python\Python314"
        "%LOCALAPPDATA%\Programs\Python\Python313"
        "%LOCALAPPDATA%\Programs\Python\Python312"
        "%LOCALAPPDATA%\Programs\Python\Python311"
        "%LOCALAPPDATA%\Programs\Python\Python310"
        "%LOCALAPPDATA%\Programs\Python\Python39"
        "%ProgramFiles%\Python314"
        "%ProgramFiles%\Python313"
        "%ProgramFiles%\Python312"
        "%ProgramFiles%\Python311"
        "%ProgramFiles%\Python310"
        "%ProgramFiles%\Python39"
    ) do (
        if not defined PY_EXE (
            if exist "%%~D\python.exe" (
                "%%~D\python.exe" -c "import sys; assert sys.version_info >= (3, 9)" >nul 2>nul
                if !errorlevel!==0 set "PY_EXE=%%~D\python.exe"
            )
        )
    )
)

:run_installer
if "%USE_PY_LAUNCHER%"=="1" (
    py -3 -X utf8 "%~dp0install.py" %*
    set "RC=!errorlevel!"
    goto :done
)

if defined PY_EXE (
    "%PY_EXE%" -X utf8 "%~dp0install.py" %*
    set "RC=!errorlevel!"
    goto :done
)

echo [ERROR] Python 3.9+ not found. Please install Python 3.9 or newer first.
echo Download: https://www.python.org/downloads/
set "RC=1"

:done
echo.
pause
exit /b %RC%
