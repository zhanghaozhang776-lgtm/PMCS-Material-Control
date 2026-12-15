@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1

set "PYEXE="
if exist "%~dp0runtime\python.exe" (
    set "PYEXE=%~dp0runtime\python.exe"
) else (
    for /f "delims=" %%I in ('where python 2^>nul') do (
        echo %%I | findstr /i "WindowsApps" >nul
        if errorlevel 1 (
            if not defined PYEXE set "PYEXE=%%I"
        )
    )
)

if not defined PYEXE (
    echo [ERROR] 未找到绿色运行环境 ^(runtime\python.exe^)，也未找到系统 Python。
    pause
    exit /b 1
)

echo 正在桌面创建【PMCS SAP自动领料助手】快捷方式...
"%PYEXE%" sap_robot\robot_app.py --shortcut
echo.
pause
