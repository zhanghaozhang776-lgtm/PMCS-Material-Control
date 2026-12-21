$ErrorActionPreference = 'Stop'
$BaseDir = Split-Path -Parent $PSScriptRoot

# 0. Check Admin privilege
$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($id)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "[!] 请右键【04_内网机一键注册开机自启与后台守护.bat】，选择【以管理员身份运行】！" -ForegroundColor Red
    exit 1
}

# Locate Pythonw / Python
$PyW = Join-Path $BaseDir "runtime\pythonw.exe"
if (-not (Test-Path $PyW)) { $PyW = Join-Path $BaseDir "runtime\python.exe" }
if (-not (Test-Path $PyW)) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmd) { $PyW = $cmd.Source }
}
if (-not (Test-Path $PyW)) {
    Write-Host "[ERROR] 未找到 Python 运行环境！" -ForegroundColor Red
    exit 1
}

$DaemonPy = Join-Path $BaseDir "run_server_daemon.py"
if (-not (Test-Path $DaemonPy)) {
    Write-Host "[ERROR] 未找到守护脚本: $DaemonPy" -ForegroundColor Red
    exit 1
}

Write-Host "[1/5] 停止旧的 8000 端口 PMCS 进程（如有）..." -ForegroundColor Cyan
try {
    $conns = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
    foreach ($c in $conns) {
        if ($c.OwningProcess -gt 4) {
            Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
        }
    }
} catch {}
Start-Sleep -Seconds 2

Write-Host "[2/5] 放行 Windows 防火墙 TCP 8000 端口（所有网络配置）..." -ForegroundColor Cyan
& netsh advfirewall firewall delete rule name="PMCS_Server_8000" | Out-Null
& netsh advfirewall firewall add rule name="PMCS_Server_8000" dir=in action=allow protocol=TCP localport=8000 profile=any | Out-Null

Write-Host "[3/5] 注册 24x7 无时限开机自启后台任务 PMCS_Server_AutoStart..." -ForegroundColor Cyan
Unregister-ScheduledTask -TaskName "PMCS_Server_AutoStart" -Confirm:$false -ErrorAction SilentlyContinue
$act  = New-ScheduledTaskAction -Execute $PyW -Argument "`"$DaemonPy`"" -WorkingDirectory $BaseDir
$trg  = New-ScheduledTaskTrigger -AtStartup
$prin = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$set  = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Days 0) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "PMCS_Server_AutoStart" -Action $act -Trigger $trg -Principal $prin -Settings $set -Force | Out-Null

Write-Host "[4/5] 立即启动 PMCS 24x7 守护服务..." -ForegroundColor Cyan
Start-ScheduledTask -TaskName "PMCS_Server_AutoStart"
Start-Sleep -Seconds 5

Write-Host "[5/5] 探测 /api/health 验证服务存活..." -ForegroundColor Cyan
$ok = $false
for ($i = 1; $i -le 6; $i++) {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:8000/api/health" -UseBasicParsing -TimeoutSec 4
        if ($r.StatusCode -eq 200) {
            Write-Host "[OK] PMCS 24x7 后台守护已正常上线: $($r.Content)" -ForegroundColor Green
            $ok = $true
            break
        }
    } catch {
        Start-Sleep -Seconds 2
    }
}
if (-not $ok) {
    Write-Host "[WARN] 8000 端口暂未响应，请查看 data\logs\daemon.log 与 data\logs\pmcs_server.log" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "====================================================================" -ForegroundColor Green
Write-Host " 配置完成！已开启以下 7x24 长期稳定运行保障：" -ForegroundColor Green
Write-Host " 1. 开机自动后台静默运行，无黑框防误点/防误关；" -ForegroundColor Green
Write-Host " 2. 已采用 Windows SelectorEventLoop，彻底杜绝 WinError 64；" -ForegroundColor Green
Write-Host " 3. 取消任务计划 72 小时自动终止限制（永久常驻）；" -ForegroundColor Green
Write-Host " 4. 看门狗每 30 秒探测 /api/health，崩溃或假死 90 秒内自动拉起。" -ForegroundColor Green
Write-Host "====================================================================" -ForegroundColor Green