$ErrorActionPreference = 'Continue'

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($id)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "[!] 请右键【05_机器人机一键清理卡死打印队列并锁定PDF默认.bat】，选择【以管理员身份运行】！" -ForegroundColor Red
    exit 1
}

Write-Host "[1/4] 停止 Windows 打印假脱机服务 (Spooler) 并清理卡死任务..." -ForegroundColor Cyan
Stop-Service -Name Spooler -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
$spoolDir = "$env:SystemRoot\System32\spool\PRINTERS"
$removed = 0
if (Test-Path $spoolDir) {
    Get-ChildItem -Path $spoolDir -File -ErrorAction SilentlyContinue | ForEach-Object {
        try {
            Remove-Item -LiteralPath $_.FullName -Force -ErrorAction Stop
            $removed++
        } catch {}
    }
}
Write-Host "      已清理假脱机残留文件: $removed 个" -ForegroundColor Green

Write-Host "[2/4] 重启 Print Spooler 服务..." -ForegroundColor Cyan
Start-Service -Name Spooler
Start-Sleep -Seconds 2

Write-Host "[3/4] 关闭 Windows 默认打印机自动漂移，并锁定默认打印机为 Microsoft Print to PDF..." -ForegroundColor Cyan
try {
    Set-ItemProperty -Path "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Windows" -Name "LegacyDefaultPrinterMode" -Type DWord -Value 1 -Force
    $wsh = New-Object -ComObject WScript.Network
    $wsh.SetDefaultPrinter("Microsoft Print to PDF")
    Write-Host "      已锁定默认打印机为: Microsoft Print to PDF" -ForegroundColor Green
} catch {
    Write-Host "      [WARN] 设置默认打印机提示: $_" -ForegroundColor Yellow
}

Write-Host "[4/4] 体检本机打印机驱动、端口与实时状态..." -ForegroundColor Cyan
Get-Printer | Select-Object Name, DriverName, PortName, PrinterStatus, JobCount | Format-Table -AutoSize

$hpList = Get-Printer | Where-Object { $_.Name -like "*HP*" -or $_.Name -like "*M404*" }
foreach ($hp in $hpList) {
    if ($hp.DriverName -like "*IPP Class Driver*" -or $hp.PortName -like "WSD*") {
        Write-Host ""
        Write-Host "[重要提醒] 检测到实体打印机 '$($hp.Name)' 当前使用驱动='$($hp.DriverName)' / 端口='$($hp.PortName)'！" -ForegroundColor Yellow
        Write-Host "  Windows 自带的 Microsoft IPP Class Driver / WSD 端口在打印机休眠或重启后极易卡死队列！" -ForegroundColor Yellow
        Write-Host "  强烈建议：在【打印机属性 -> 端口】确认勾选真实 USB001/USB002 或固定标准 TCP/IP 端口，并安装 HP 官方 PCL6 驱动！" -ForegroundColor Yellow
    }
}
Write-Host ""
Write-Host "[OK] 清理与体检完成！现在可以重新在 PMCS 中点击「打印纸质单」测试出纸。" -ForegroundColor Green