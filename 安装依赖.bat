@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set "PYEXE="
for /f "delims=" %%I in ('where python 2^>nul') do (
    echo %%I | findstr /i "WindowsApps" >nul
    if errorlevel 1 (
        if not defined PYEXE set "PYEXE=%%I"
    )
)
if not defined PYEXE (
    echo [ERROR] Real Python 3 not found. Please install Python 3.10+.
    pause
    exit /b 1
)
echo Using Python: "%PYEXE%"
echo Installing PMCS Python dependencies...
"%PYEXE%" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
echo.
echo Done! Now double-click the start script to launch PMCS.
pause
