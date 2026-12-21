@echo off
chcp 65001 >nul
cd /d "%~dp0"

net session >nul 2>&1
if errorlevel 1 (
    echo [!] 请右键本脚本，选择【以管理员身份运行】以注册 24x7 开机自启守护服务！
    pause
    exit /b 1
)

set "PYW=%~dp0runtime\pythonw.exe"
if not exist "%PYW%" set "PYW=%~dp0runtime\python.exe"
if not exist "%PYW%" (
    for /f "delims=" %%I in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%I"
)
if not exist "%PYW%" (
    echo [ERROR] 未找到 Python 运行环境！
    pause
    exit /b 1
)

echo [1/5] 停止旧的前台/占用 8000 端口的 PMCS 进程（如有）...
powershell -NoProfile -Command "$conns = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue; foreach ($c in $conns) { if ($c.OwningProcess -gt 4) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue } }"
timeout /t 2 /nobreak >nul

echo [2/5] 放行 Windows 防火墙 TCP 8000 端口（含所有网络配置文件）...
netsh advfirewall firewall delete rule name="PMCS_Server_8000" >nul 2>&1
netsh advfirewall firewall add rule name="PMCS_Server_8000" dir=in action=allow protocol=TCP localport=8000 profile=any >nul

echo [3/5] 注册 24x7 无时限开机自启后台任务 PMCS_Server_AutoStart...
set "PMCS_PYW=%PYW%"
set "PMCS_DIR=%~dp0"
set "PMCS_DAEMON=%~dp0run_server_daemon.py"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Unregister-ScheduledTask -TaskName 'PMCS_Server_AutoStart' -Confirm:$false -ErrorAction SilentlyContinue; $act = New-ScheduledTaskAction -Execute $env:PMCS_PYW -Argument ('\"' + $env:PMCS_DAEMON + '\"') -WorkingDirectory $env:PMCS_DIR; $trg = New-ScheduledTaskTrigger -AtStartup; $prin = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest; $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Days 0) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew; Register-ScheduledTask -TaskName 'PMCS_Server_AutoStart' -Action $act -Trigger $trg -Principal $prin -Settings $set -Force | Out-Null"
if errorlevel 1 (
    echo [ERROR] 计划任务注册失败，请检查管理员权限！
    pause
    exit /b 1
)

echo [4/5] 立即启动 PMCS 24x7 守护服务...
schtasks /Run /TN "PMCS_Server_AutoStart" >nul
timeout /t 5 /nobreak >nul

echo [5/5] 探测 /api/health 验证服务存活...
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/api/health' -UseBasicParsing -TimeoutSec 6; Write-Host '[OK] PMCS 24x7 后台守护已正常上线:' $r.Content -ForegroundColor Green } catch { Write-Host '[WARN] 暂未响应，请查看 data\logs\daemon.log 与 data\logs\pmcs_server.log' -ForegroundColor Yellow }"

echo.
echo ====================================================================
echo  配置完成！具备以下长期稳定运行保障：
echo  1. 开机自动后台静默运行，无黑框防误点/防误关；
echo  2. 取消 Windows 任务计划 72 小时自动停止限制（永久常驻）；
echo  3. 看门狗每 30 秒探测 /api/health，崩溃或假死 90 秒内自动重启恢复。
echo ====================================================================
pause
