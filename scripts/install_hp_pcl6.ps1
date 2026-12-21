$ErrorActionPreference = 'Continue'
$BaseDir = Split-Path -Parent $PSScriptRoot
$InfPath = Join-Path $BaseDir "drivers\HP_UPD_PCL6_x64\hpcu360u.inf"
$DriverName = "HP Universal Printing PCL 6"
$OldBadPrinter = "HP LaserJet Pro M404-M405 [E2439B]"
$CleanPrinter = "PMCS_HP_PCL6_USB"
$RobotCfgPath = Join-Path $BaseDir "sap_robot\robot_config.json"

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
$existingDrv = Get-PrinterDriver | Where-Object { $_.Name -eq $DriverName } | Select-Object -First 1
if (-not $existingDrv) {
    & pnputil.exe /add-driver "$InfPath" /install | Out-Null
    try {
        Add-PrinterDriver -Name $DriverName -ErrorAction Stop
    } catch {
        & rundll32.exe printui.dll,PrintUIEntry /ia /m "$DriverName" /f "$InfPath" /q | Out-Null
        Start-Sleep -Seconds 3
    }
}
$verifyDrv = Get-PrinterDriver | Where-Object { $_.Name -eq $DriverName } | Select-Object -First 1
if (-not $verifyDrv) {
    Write-Host "[ERROR] 未能注册驱动 '$DriverName'，当前已安装 HP 驱动：" -ForegroundColor Red
    Get-PrinterDriver | Where-Object { $_.Name -like "*HP*" } | Select-Object Name | Format-Table -AutoSize
    exit 1
}
Write-Host "      [OK] 驱动已就绪: $DriverName" -ForegroundColor Green

Write-Host "[3/6] 探测真实 USB 端口并清理旧的冲突队列..." -ForegroundColor Cyan
$usbPort = Get-PrinterPort | Where-Object { $_.Name -match "^USB\d+$" } | Sort-Object Name | Select-Object -First 1
if (-not $usbPort) {
    Write-Host "[ERROR] 未检测到任何 USB 打印机端口（USB001/USB002）！请检查 HP 打印机电源与 USB 线连接。" -ForegroundColor Red
    Get-PrinterPort | Select-Object Name, Description | Format-Table -AutoSize
    exit 1
}
$PortName = $usbPort.Name
Write-Host "      已锁定本机真实 USB 端口: $PortName" -ForegroundColor Green

# 清理旧坏队列（若仍存在）及同名测试队列
foreach ($pname in @($OldBadPrinter, $CleanPrinter)) {
    $pObj = Get-Printer | Where-Object { $_.Name -eq $pname } | Select-Object -First 1
    if ($pObj) {
        Write-Host "      正在移除旧队列: $pname (原驱动=$($pObj.DriverName), 原处理器=$($pObj.PrintProcessor))" -ForegroundColor Yellow
        try { Remove-Printer -InputObject $pObj -ErrorAction Stop } catch {}
        & rundll32.exe printui.dll,PrintUIEntry /dl /n "$pname" /q
    }
}
# 重启一次 Spooler 彻底释放处于 PendingDeletion 的旧名称句柄
Restart-Service -Name Spooler -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

Write-Host "[4/6] 清理多余 HP UPD 副本并复用原生 V3 实体 USB 队列 -> $PortName..." -ForegroundColor Cyan
Get-Printer | Where-Object { $_.Name -like "HP Universal Printing PCL 6 UPD PCL 6*" } | ForEach-Object {
    try { Remove-Printer -InputObject $_ -ErrorAction SilentlyContinue } catch {}
}
$newPrn = Get-Printer | Where-Object { $_.DriverName -eq $DriverName -and $_.PortName -eq $PortName -and $_.PrintProcessor -ne "MS_XPS_PROC" } | Select-Object -First 1
if (-not $newPrn) {
    try {
        Add-Printer -Name $CleanPrinter -DriverName $DriverName -PortName $PortName -ErrorAction Stop
    } catch {
        Write-Host "      Add-Printer 提示: $($_.Exception.Message)" -ForegroundColor Yellow
        & rundll32.exe printui.dll,PrintUIEntry /if /b "$CleanPrinter" /f "$InfPath" /r "$PortName" /m "$DriverName" /q
        Start-Sleep -Seconds 3
    }
    $newPrn = Get-Printer | Where-Object { $_.DriverName -eq $DriverName -and $_.PortName -eq $PortName -and $_.PrintProcessor -ne "MS_XPS_PROC" } | Select-Object -First 1
}
if (-not $newPrn) {
    Write-Host "[ERROR] 仍未能创建/找到 V3 PCL6 队列，当前本机全部打印机如下：" -ForegroundColor Red
    Get-Printer | Select-Object Name, DriverName, PortName, PrintProcessor, Datatype, PrinterStatus | Format-Table -AutoSize
    exit 1
}
$FinalPrinterName = $newPrn.Name
Write-Host "      [OK] 专用队列就绪: Name=$FinalPrinterName | Driver=$($newPrn.DriverName) | Port=$($newPrn.PortName) | Processor=$($newPrn.PrintProcessor) | Datatype=$($newPrn.Datatype)" -ForegroundColor Green

Write-Host "[5/6] 自动禁用 USB 双向通信(EnableBIDI=False)、同步机器人配置 robot_config.json 并锁定默认打印机为 Microsoft Print to PDF..." -ForegroundColor Cyan
try {
    $wp = Get-WmiObject -Class Win32_Printer | Where-Object { $_.Name -eq $FinalPrinterName } | Select-Object -First 1
    if ($wp) {
        $wp.EnableBIDI = $false
        $wp.WorkOffline = $false
        $wp.Put() | Out-Null
        Write-Host "      [OK] 已关闭 USB 双向通信 (EnableBIDI=False) 防 HP UPD 握手卡死" -ForegroundColor Green
    }
} catch {
    Write-Host "      [WARN] 关闭 EnableBIDI 提示: $_" -ForegroundColor Yellow
}
if (Test-Path $RobotCfgPath) {
    try {
        $rcfg = Get-Content -LiteralPath $RobotCfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $rcfg.paper_printer = $FinalPrinterName
        $rcfg.pdf_printer = "Microsoft Print to PDF"
        $jsonOut = $rcfg | ConvertTo-Json -Depth 10
        [System.IO.File]::WriteAllText($RobotCfgPath, $jsonOut, (New-Object System.Text.UTF8Encoding($false)))
        Write-Host "      [OK] 已自动更新 robot_config.json: paper_printer = $FinalPrinterName（无需手工改配置）" -ForegroundColor Green
    } catch {
        Write-Host "      [WARN] 更新 robot_config.json 失败: $_" -ForegroundColor Yellow
    }
}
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
    $cimPrn = Get-CimInstance -ClassName Win32_Printer | Where-Object { $_.Name -eq $FinalPrinterName } | Select-Object -First 1
    if ($cimPrn) {
        $ret = Invoke-CimMethod -InputObject $cimPrn -MethodName PrintTestPage
        Write-Host "      已向 '$FinalPrinterName' ($($newPrn.PortName)) 发送 1 页 Windows 测试页 (ReturnValue=$($ret.ReturnValue))，请看打印机是否立即出纸！" -ForegroundColor Green
    }
} catch {
    Write-Host "      [WARN] 发送测试页异常: $_" -ForegroundColor Yellow
}
Write-Host ""
Write-Host "[OK] 全部完成！看到测试页正常出纸后，直接在 PMCS 点击「打印纸质单」即可（配置已自动同步）。" -ForegroundColor Green