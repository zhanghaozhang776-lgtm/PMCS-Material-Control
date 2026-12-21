$ErrorActionPreference = 'Stop'
$BaseDir = Split-Path -Parent $PSScriptRoot
$InfPath = Join-Path $BaseDir "drivers\HP_UPD_PCL6_x64\hpcu360u.inf"
$DriverName = "HP Universal Printing PCL 6"
$TargetPrinter = "HP LaserJet Pro M404-M405 [E2439B]"

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($id)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "[!] 请右键【06_机器人机一键安装HP官方PCL6驱动.bat】，选择【以管理员身份运行】！" -ForegroundColor Red
    exit 1
}

if (-not (Test-Path $InfPath)) {
    Write-Host "[ERROR] 未找到驱动文件: $InfPath" -ForegroundColor Red
    exit 1
}

Write-Host "[1/6] 停止 Print Spooler 并清理全部卡死打印任务..." -ForegroundColor Cyan
Stop-Service -Name Spooler -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
$spoolDir = "$env:SystemRoot\System32\spool\PRINTERS"
$removed = 0
if (Test-Path $spoolDir) {
    Get-ChildItem -Path $spoolDir -File -ErrorAction SilentlyContinue | ForEach-Object {
        try { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction Stop; $removed++ } catch {}
    }
}
Write-Host "      已清理残留队列文件: $removed 个" -ForegroundColor Green
Start-Service -Name Spooler
Start-Sleep -Seconds 2

Write-Host "[2/6] 确保 HP 官方 WHQL 签名 PCL6 驱动已注册..." -ForegroundColor Cyan
$existingDrv = Get-PrinterDriver -Name $DriverName -ErrorAction SilentlyContinue
if (-not $existingDrv) {
    & pnputil.exe /add-driver "$InfPath" /install | Out-Null
    try {
        Add-PrinterDriver -Name $DriverName -ErrorAction Stop
    } catch {
        & rundll32.exe printui.dll,PrintUIEntry /ia /m "$DriverName" /f "$InfPath" /q | Out-Null
        Start-Sleep -Seconds 3
    }
}
$verifyDrv = Get-PrinterDriver -Name $DriverName -ErrorAction SilentlyContinue
if (-not $verifyDrv) {
    Write-Host "[ERROR] 未能注册驱动 '$DriverName'！" -ForegroundColor Red
    exit 1
}
Write-Host "      [OK] 驱动已就绪: $DriverName" -ForegroundColor Green

Write-Host "[3/6] 探测真实 USB 打印机端口（并清理旧的 V4 MS_XPS_PROC 残留队列）..." -ForegroundColor Cyan
$usbPort = Get-PrinterPort | Where-Object { $_.Name -match "^USB\d+$" } | Sort-Object Name | Select-Object -First 1
if (-not $usbPort) {
    Write-Host "[ERROR] 未检测到任何 USB 打印机端口（USB001/USB002）！请检查 HP 打印机电源与 USB 线连接。" -ForegroundColor Red
    Get-PrinterPort | Select-Object Name, Description | Format-Table -AutoSize
    exit 1
}
$PortName = $usbPort.Name
Write-Host "      已锁定本机真实 USB 端口: $PortName" -ForegroundColor Green

# 关键修复：删除旧 V4 (MS_XPS_PROC) 打印机队列并彻底重建干净的 V3 队列！
$oldPrn = Get-Printer -Name $TargetPrinter -ErrorAction SilentlyContinue
if ($oldPrn) {
    Write-Host "      正在移除旧队列 '$TargetPrinter' (原驱动=$($oldPrn.DriverName), 原处理器=$($oldPrn.PrintProcessor), 原端口=$($oldPrn.PortName))..." -ForegroundColor Yellow
    Remove-Printer -Name $TargetPrinter -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
}

Write-Host "[4/6] 使用 V3 原生打印处理器新建干净队列 '$TargetPrinter' -> $PortName..." -ForegroundColor Cyan
Add-Printer -Name $TargetPrinter -DriverName $DriverName -PortName $PortName
Start-Sleep -Seconds 1
$newPrn = Get-Printer -Name $TargetPrinter
Write-Host "      [OK] 重建成功: Name=$($newPrn.Name) | Driver=$($newPrn.DriverName) | Port=$($newPrn.PortName) | Processor=$($newPrn.PrintProcessor) | Datatype=$($newPrn.Datatype)" -ForegroundColor Green

Write-Host "[5/6] 锁定 Windows 默认打印机为 Microsoft Print to PDF（防止导出 PDF 与实体打印冲突）..." -ForegroundColor Cyan
try {
    Set-ItemProperty -Path "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Windows" -Name "LegacyDefaultPrinterMode" -Type DWord -Value 1 -Force
    $wsh = New-Object -ComObject WScript.Network
    $wsh.SetDefaultPrinter("Microsoft Print to PDF")
    Write-Host "      [OK] 系统默认打印机已锁定为: Microsoft Print to PDF" -ForegroundColor Green
} catch {
    Write-Host "      [WARN] 锁定默认打印机提示: $_" -ForegroundColor Yellow
}

Write-Host "[6/6] 打印机最终配置表 + 立即发 1 页自检测试页验证真实出纸..." -ForegroundColor Cyan
Get-Printer | Select-Object Name, DriverName, PortName, PrintProcessor, Datatype, PrinterStatus, JobCount | Format-Table -AutoSize

try {
    $cimPrn = Get-CimInstance -ClassName Win32_Printer -Filter "Name='HP LaserJet Pro M404-M405 [E2439B]'"
    if ($cimPrn) {
        $ret = Invoke-CimMethod -InputObject $cimPrn -MethodName PrintTestPage
        Write-Host "      已向 '$TargetPrinter' ($PortName) 发送 1 页 Windows 测试页 (ReturnValue=$($ret.ReturnValue))，请看打印机是否立即出纸！" -ForegroundColor Green
    }
} catch {
    Write-Host "      [WARN] 发送测试页异常: $_" -ForegroundColor Yellow
}
Write-Host ""
Write-Host "[OK] 全部完成！如果测试页已正常出纸，请重启一次 SAP 自动领料助手 (:8010) 即可恢复正常打印。" -ForegroundColor Green