$ErrorActionPreference = 'Continue'
$BaseDir = Split-Path -Parent $PSScriptRoot
$DiagFile = Join-Path $BaseDir "data\printer_diag.txt"

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($id)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "[!] 请右键【05_机器人机一键清理卡死打印队列并锁定PDF默认.bat】，选择【以管理员身份运行】！" -ForegroundColor Red
    exit 1
}

Write-Host "[1/5] 停止 Windows 打印假脱机服务 (Spooler) 并清理卡死任务..." -ForegroundColor Cyan
Stop-Service -Name Spooler -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
$spoolDir = "$env:SystemRoot\System32\spool\PRINTERS"
$removed = 0
if (Test-Path $spoolDir) {
    Get-ChildItem -Path $spoolDir -File -ErrorAction SilentlyContinue | ForEach-Object {
        try { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction Stop; $removed++ } catch {}
    }
}
Write-Host "      已清理假脱机残留文件: $removed 个" -ForegroundColor Green

Write-Host "[2/5] 重启 Print Spooler 服务..." -ForegroundColor Cyan
Start-Service -Name Spooler
Start-Sleep -Seconds 2

Write-Host "[3/5] 锁定默认打印机为 Microsoft Print to PDF..." -ForegroundColor Cyan
try {
    Set-ItemProperty -Path "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Windows" -Name "LegacyDefaultPrinterMode" -Type DWord -Value 1 -Force
    $wsh = New-Object -ComObject WScript.Network
    $wsh.SetDefaultPrinter("Microsoft Print to PDF")
    Write-Host "      已锁定默认打印机为: Microsoft Print to PDF" -ForegroundColor Green
} catch {
    Write-Host "      [WARN] 设置默认打印机提示: $_" -ForegroundColor Yellow
}

Write-Host "[4/5] 检测本机 USB/HP 物理硬件连接状态（OK=物理已连且开机，Unknown=物理断开或未开机）..." -ForegroundColor Cyan
$pnp = Get-PnpDevice | Where-Object { $_.InstanceId -match 'USBPRINT|WSDPRINT|VID_03F0' -or $_.Class -eq 'Printer' } | Select-Object Status, Class, FriendlyName, InstanceId
$pnp | Format-Table -AutoSize

Write-Host "[5/5] 输出本机打印机、端口明细并保存诊断报告 data\printer_diag.txt..." -ForegroundColor Cyan
$prns = Get-Printer | Select-Object Name, DriverName, PortName, PrintProcessor, Datatype, PrinterStatus, JobCount
$ports = Get-PrinterPort | Select-Object Name, Description, PrinterHostAddress
$prns | Format-Table -AutoSize
$ports | Format-Table -AutoSize

$report = @(
    "=== PMCS PRINTER HARDWARE DIAGNOSTIC (from 05) @ $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ===",
    "`n[1] PnP Hardware Status:",
    ($pnp | Format-Table -AutoSize | Out-String -Width 240),
    "[2] Installed Printers:",
    ($prns | Format-Table -AutoSize | Out-String -Width 240),
    "[3] Printer Ports:",
    ($ports | Format-Table -AutoSize | Out-String -Width 240)
) -join "`r`n"
[System.IO.File]::WriteAllText($DiagFile, $report, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "[OK] 完整硬件诊断报告已写入: $DiagFile" -ForegroundColor Green