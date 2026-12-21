$ErrorActionPreference = 'Continue'
$BaseDir = Split-Path -Parent $PSScriptRoot
$DrvDir = Join-Path $BaseDir "drivers\HP_M402_M403_PCL6_v3_x64"
$InfPath = Join-Path $DrvDir "hpdo542a_x64.inf"
$BuioInf = Join-Path $DrvDir "hpbuio160l.inf"
$DriverName = "HP LaserJet Pro M402-M403 PCL 6"
$RobotCfgPath = Join-Path $BaseDir "sap_robot\robot_config.json"
$DiagFile = Join-Path $BaseDir "data\printer_diag.txt"

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($id)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "[!] 请右键【06_机器人机一键安装HP官方PCL6驱动.bat】，选择【以管理员身份运行】！" -ForegroundColor Red
    exit 1
}

if (-not (Test-Path $InfPath)) {
    Write-Host "[ERROR] 未找到 M402-M403 专版驱动文件: $InfPath" -ForegroundColor Red
    exit 1
}

Write-Host "[1/7] 停止 Print Spooler 并清理全部卡死打印任务..." -ForegroundColor Cyan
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

Write-Host "[2/7] 彻底清理不兼容 USB M403d 的 HP Universal Printing PCL 6 通用驱动及旧队列..." -ForegroundColor Cyan
Get-Printer | Where-Object {
    $_.DriverName -like "*Universal*" -or $_.Name -like "*Universal*" -or $_.Name -eq "HP LaserJet Pro M404-M405 [E2439B]" -or $_.Name -eq "PMCS_HP_PCL6_USB" -or $_.Name -eq "PMCS_USB_RAW_PROBE"
} | ForEach-Object {
    Write-Host "      移除旧队列: $($_.Name) (Driver=$($_.DriverName), Port=$($_.PortName))" -ForegroundColor Yellow
    try { Remove-Printer -InputObject $_ -ErrorAction SilentlyContinue } catch {}
    & rundll32.exe printui.dll,PrintUIEntry /dl /n "$($_.Name)" /q
}
Restart-Service -Name Spooler -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

Get-PrinterDriver | Where-Object { $_.Name -like "*HP Universal Printing*" } | ForEach-Object {
    Write-Host "      卸载旧通用驱动: $($_.Name)" -ForegroundColor Yellow
    try { Remove-PrinterDriver -Name $_.Name -RemoveFromDriverStore -ErrorAction SilentlyContinue } catch {}
}

# 从 Windows DriverStore 卸载 hpcu360u.inf，防止 PnP 自动抢回 M403d
$pnpEnum = (& pnputil.exe /enum-drivers 2>&1) -join "`n"
$blocks = $pnpEnum -split "(?:\r?\n){2,}"
foreach ($b in $blocks) {
    if ($b -match "hpcu360u\.inf" -and $b -match "(oem\d+\.inf)") {
        $oemInf = $Matches[1]
        Write-Host "      从驱动仓库移除通用驱动包 $oemInf (hpcu360u.inf)..." -ForegroundColor Yellow
        & pnputil.exe /delete-driver $oemInf /uninstall /force | Out-Null
    }
}

Write-Host "[3/7] 安装 HP 官方 WHQL 签名【HP LaserJet Pro M402-M403 PCL 6】专版 V3 驱动并重新枚举 USB 打印通道..." -ForegroundColor Cyan
if (Test-Path $BuioInf) {
    & pnputil.exe /add-driver "$BuioInf" /install | Out-Null
}
$pnpOut = & pnputil.exe /add-driver "$InfPath" /install 2>&1 | Out-String
Write-Host "      pnputil add-driver 结果:" -ForegroundColor Gray
Write-Host $pnpOut.Trim() -ForegroundColor Gray

# 关键修复：卸载旧 UPD 后 USBPRINT 子设备会被摘除，必须重启 MI_00 (USB 打印支持) 并重新扫描硬件，
# 让 Windows 把 USBPRINT\HEWLETT-PACKARDHP_LASERJET_M403D 真实重新挂回 USB001/USB002 并绑定专版驱动！
$usbParent = Get-PnpDevice | Where-Object { $_.InstanceId -match '^USB\\VID_03F0&PID_542A&MI_00' -or $_.InstanceId -match '^USB\\VID_03F0&PID_542A\\' } | Sort-Object { if ($_.InstanceId -match 'MI_00') { 0 } else { 1 } } | Select-Object -First 1
if ($usbParent) {
    Write-Host "      正在重置 M403d USB 打印通道 ($($usbParent.InstanceId)) 以重建真实 USBPRINT 绑定..." -ForegroundColor Yellow
    & pnputil.exe /restart-device "$($usbParent.InstanceId)" 2>&1 | Out-String | Write-Host -ForegroundColor Gray
    Start-Sleep -Seconds 2
}
& pnputil.exe /scan-devices 2>&1 | Out-Null
Start-Sleep -Seconds 4
# 再次触发对新枚举出的 USBPRINT 设备安装专版驱动
& pnputil.exe /add-driver "$InfPath" /install 2>&1 | Out-Null
Start-Sleep -Seconds 3

$drvObj = Get-PrinterDriver | Where-Object { $_.Name -eq $DriverName } | Select-Object -First 1
if (-not $drvObj) {
    try {
        Add-PrinterDriver -Name $DriverName -ErrorAction Stop
    } catch {
        & rundll32.exe printui.dll,PrintUIEntry /ia /m "$DriverName" /f "$InfPath" /q | Out-Null
        Start-Sleep -Seconds 3
    }
}
$drvObj = Get-PrinterDriver | Where-Object { $_.Name -eq $DriverName } | Select-Object -First 1
if (-not $drvObj) {
    Write-Host "[ERROR] 未能注册驱动 '$DriverName'，当前已安装 HP 驱动：" -ForegroundColor Red
    Get-PrinterDriver | Where-Object { $_.Name -like "*HP*" } | Select-Object Name | Format-Table -AutoSize
    exit 1
}
Write-Host "      [OK] 专版驱动已注册: $DriverName" -ForegroundColor Green

Write-Host "[4/7] 绑定真实在线的 M403d USB 端口并确保唯一干净的 '$DriverName' 打印队列..." -ForegroundColor Cyan
$usbPort = Get-PrinterPort | Where-Object { $_.Name -match "^USB\d+$" -and $_.Description -match "M403|M402|Hewlett|HP" } | Sort-Object Name | Select-Object -First 1
if (-not $usbPort) {
    $usbPort = Get-PrinterPort | Where-Object { $_.Name -match "^USB\d+$" } | Sort-Object Name | Select-Object -First 1
}
if (-not $usbPort) {
    Write-Host "[ERROR] 未检测到任何 USB 打印机端口！请检查 M403d 电源与 USB 线。" -ForegroundColor Red
    exit 1
}
$PortName = $usbPort.Name
Write-Host "      锁定本机真实 USB 端口: $PortName ($($usbPort.Description))" -ForegroundColor Green

# 若本机存在同名旧队列绑在错端口，先校正端口；确保只有 1 个干净队列
$allM403 = Get-Printer | Where-Object { $_.DriverName -eq $DriverName }
if ($allM403.Count -gt 1) {
    $keep = $allM403 | Where-Object { $_.PortName -eq $PortName } | Select-Object -First 1
    if (-not $keep) { $keep = $allM403 | Select-Object -First 1 }
    foreach ($p in $allM403) {
        if ($p.Name -ne $keep.Name) {
            try { Remove-Printer -InputObject $p -ErrorAction SilentlyContinue } catch {}
        }
    }
}

$targetPrn = Get-Printer | Where-Object { $_.DriverName -eq $DriverName } | Select-Object -First 1
if ($targetPrn -and $targetPrn.PortName -ne $PortName) {
    Set-Printer -Name $targetPrn.Name -PortName $PortName -ErrorAction SilentlyContinue
    $targetPrn = Get-Printer | Where-Object { $_.Name -eq $targetPrn.Name } | Select-Object -First 1
}
if (-not $targetPrn) {
    try {
        Add-Printer -Name $DriverName -DriverName $DriverName -PortName $PortName -ErrorAction Stop
    } catch {
        & rundll32.exe printui.dll,PrintUIEntry /if /b "$DriverName" /f "$InfPath" /r "$PortName" /m "$DriverName" /q
        Start-Sleep -Seconds 3
    }
    $targetPrn = Get-Printer | Where-Object { $_.DriverName -eq $DriverName } | Select-Object -First 1
}
if (-not $targetPrn) {
    Write-Host "[ERROR] 未能创建 '$DriverName' 队列，当前本机打印机：" -ForegroundColor Red
    Get-Printer | Select-Object Name, DriverName, PortName, PrintProcessor, Datatype | Format-Table -AutoSize
    exit 1
}
$FinalPrinterName = $targetPrn.Name

try {
    $wp = Get-WmiObject -Class Win32_Printer | Where-Object { $_.Name -eq $FinalPrinterName } | Select-Object -First 1
    if ($wp) {
        $wp.WorkOffline = $false
        $wp.Put() | Out-Null
    }
} catch {}
Write-Host "      [OK] 专版队列就绪: Name=$FinalPrinterName | Port=$($targetPrn.PortName) | Processor=$($targetPrn.PrintProcessor) | Datatype=$($targetPrn.Datatype)" -ForegroundColor Green

Write-Host "[5/7] 自动同步 robot_config.json 并锁定系统默认打印机为 Microsoft Print to PDF..." -ForegroundColor Cyan
if (Test-Path $RobotCfgPath) {
    try {
        $rcfg = Get-Content -LiteralPath $RobotCfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $rcfg.paper_printer = $FinalPrinterName
        $rcfg.pdf_printer = "Microsoft Print to PDF"
        [System.IO.File]::WriteAllText($RobotCfgPath, ($rcfg | ConvertTo-Json -Depth 10), (New-Object System.Text.UTF8Encoding($false)))
        Write-Host "      [OK] robot_config.json 已更新: paper_printer = $FinalPrinterName" -ForegroundColor Green
    } catch {
        Write-Host "      [WARN] 更新 robot_config.json 失败: $_" -ForegroundColor Yellow
    }
}
try {
    Set-ItemProperty -Path "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Windows" -Name "LegacyDefaultPrinterMode" -Type DWord -Value 1 -Force
    $wsh = New-Object -ComObject WScript.Network
    $wsh.SetDefaultPrinter("Microsoft Print to PDF")
    Write-Host "      [OK] 默认打印机已锁定为: Microsoft Print to PDF" -ForegroundColor Green
} catch {}

Write-Host "[6/7] 向 M403d 专版驱动队列发送 1 页 Windows 测试页并监控 12 秒..." -ForegroundColor Cyan
$testLog = @()
try {
    $wprn = Get-WmiObject -Class Win32_Printer | Where-Object { $_.Name -eq $FinalPrinterName } | Select-Object -First 1
    if ($wprn) {
        $ret = $wprn.PrintTestPage()
        $line = "PrintTestPage($FinalPrinterName) ReturnValue=$($ret.ReturnValue) @ $(Get-Date -Format 'HH:mm:ss')"
        Write-Host "      $line" -ForegroundColor Green
        $testLog += $line
        $seen = $false
        for ($t = 1; $t -le 12; $t++) {
            Start-Sleep -Seconds 1
            $cj = Get-CimInstance Win32_PrintJob -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "$FinalPrinterName,*" }
            $cp = Get-CimInstance Win32_Printer | Where-Object { $_.Name -eq $FinalPrinterName } | Select-Object -First 1
            if ($cj) {
                $seen = $true
                foreach ($j in $cj) {
                    $testLog += ("  t={0}s | Job={1} | Status='{2}' | Mask=0x{3:x} | Size={4}B | PrnSt={5} | Err={6}" -f $t, $j.Name, $j.JobStatus, [int]$j.StatusMask, $j.Size, $cp.PrinterStatus, $cp.DetectedErrorState)
                }
            } else {
                $testLog += ("  t={0}s | Queue EMPTY (seen={1}) | PrnSt={2} | Err={3}" -f $t, $seen, $cp.PrinterStatus, $cp.DetectedErrorState)
                if ($seen -or $t -ge 4) { break }
            }
        }
    }
} catch {
    $testLog += "TestPage error: $($_.Exception.Message)"
}

Write-Host "[7/7] 写入完整安装与诊断快照 -> data\printer_diag.txt..." -ForegroundColor Cyan
$pnp = Get-PnpDevice | Where-Object { $_.InstanceId -match 'USBPRINT|VID_03F0|PRINTENUM' -or $_.Class -eq 'Printer' } | Select-Object Status, Present, Class, FriendlyName, InstanceId
$wmiPrns = Get-CimInstance Win32_Printer | Select-Object Name, DriverName, PortName, PrintProcessor, EnableBIDI, WorkOffline, PrinterStatus, ExtendedPrinterStatus, DetectedErrorState, Default
$psPrns = Get-Printer | Select-Object Name, DriverName, PortName, PrintProcessor, Datatype, PrinterStatus, JobCount
$ports = Get-PrinterPort | Select-Object Name, Description, PrinterHostAddress
$psPrns | Format-Table -AutoSize
$ports | Where-Object { $_.Name -match 'USB|WSD' } | Format-Table -AutoSize

$report = @(
    "=== M402-M403 DEDICATED V3 INSTALL REPORT (06) @ $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ==="
    ""
    "[0] pnputil output:"
    $pnpOut
    "[1] TestPage Trace:"
    ($testLog -join "`r`n")
    ""
    "[2] PnP Hardware Status:"
    ($pnp | Format-Table -AutoSize | Out-String -Width 260)
    "[3] Win32_Printer:"
    ($wmiPrns | Format-Table -AutoSize | Out-String -Width 260)
    "[4] Get-Printer:"
    ($psPrns | Format-Table -AutoSize | Out-String -Width 260)
    "[5] Printer Ports:"
    ($ports | Format-Table -AutoSize | Out-String -Width 260)
) -join "`r`n"
[System.IO.File]::WriteAllText($DiagFile, $report, (New-Object System.Text.UTF8Encoding($false)))
Write-Host ""
Write-Host "[OK] HP M402-M403 官方专版 V3 驱动安装完成！请看旁边的 M403d 是否立即打出测试页！" -ForegroundColor Green
