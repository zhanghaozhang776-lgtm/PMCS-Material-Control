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
    echo 请先在外网电脑双击运行【01_外网机一键打包离线绿色版.bat】后再拷贝到内网机！
    pause
    exit /b 1
)

echo ============================================================
echo   PMCS SAP 自动领料助手 (独立桌面端)
echo   运行环境: "%PYEXE%"
echo   本地端口: http://127.0.0.1:8010
echo   联动平台: http://127.0.0.1:8000 (可在软件内修改)
echo ============================================================
echo.
"%PYEXE%" sap_robot\robot_app.py %*
if errorlevel 1 (
    echo.
    echo [ERROR] SAP 自动领料助手异常退出，请查看上方报错信息。
    pause
)
