@echo off
cd /d "%~dp0"
set PYTHONUTF8=1
set "PYEXE=%~dp0runtime\python.exe"
if not exist "%PYEXE%" set "PYEXE=python"
"%PYEXE%" run_test_server.py
pause
