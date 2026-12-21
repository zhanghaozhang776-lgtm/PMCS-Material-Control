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

Write-Host "[2/6] 导入 HP 官方 WHQL 签名 PCL6 驱动至 Windows 驱动仓库 (pnputil)..." -ForegroundColor Cyan
$pnpOut = & pnputil.exe /add-driver "$InfPath" /install 2>&1
$pnpOut | ForEach-Object { Write-Host "      $_" }

Write-Host "[3/6] 注册打印机驱动 '$DriverName'..." -ForegroundColor Cyan
$existingDrv = Get-PrinterDriver -Name $DriverName -ErrorAction SilentlyContinue
if (-not $existingDrv) {
    try {
        Add-PrinterDriver -Name $DriverName -ErrorAction Stop
        Write-Host "      Add-PrinterDriver 注册成功！" -ForegroundColor Green
    } catch {
        Write-Host "      Add-PrinterDriver 回退使用 printui.dll 注册..." -ForegroundColor Yellow
        & rundll32.exe printui.dll,PrintUIEntry /ia /m "$DriverName" /f "$InfPath" /q | Out-Null
        Start-Sleep -Seconds 3
    }
} else {
    Write-Host "      驱动已存在，跳过重复注册。" -ForegroundColor Green
}

$verifyDrv = Get-PrinterDriver -Name $DriverName -ErrorAction SilentlyContinue
if (-not $verifyDrv) {
    Write-Host "[ERROR] 未能注册驱动 '$DriverName'，当前已安装的 HP 驱动：" -ForegroundColor Red
    Get-PrinterDriver | Where-Object { $_.Name -like "*HP*" } | Select-Object Name | Format-Table -AutoSize
    exit 1
}

Write-Host "[4/6] 将打印机切换为 HP 官方 PCL6 驱动（保留原打印机名称，助手无需改配置）..." -ForegroundColor Cyan
$prn = Get-Printer -Name $TargetPrinter -ErrorAction SilentlyContinue
if (-not $prn) {
    $prn = Get-Printer | Where-Object { $_.Name -like "*M404*" -or $_.Name -like "*HP LaserJet*" } | Select-Object -First 1
}

if ($prn) {
    Write-Host "      找到打印机: $($prn.Name) (原驱动: $($prn.DriverName), 原端口: $($prn.PortName))" -ForegroundColor White
    Set-Printer -Name $prn.Name -DriverName $DriverName
    Write-Host "      [OK] 已成功切换驱动为: $DriverName" -ForegroundColor Green

    # 若原端口仍为易卡死的 WSD，且本机存在 USB001/USB002 端口，自动切至 USB 端口
    if ($prn.PortName -like "WSD*") {
        $usbPort = Get-PrinterPort | Where-Object { $_.Name -match "^USB\d+$" } | Sort-Object Name | Select-Object -First 1
        if ($usbPort) {
            Set-Printer -Name $prn.Name -PortName $usbPort.Name
            Write-Host "      [OK] 检测到原端口为易卡死 WSD，已自动切换至稳定本地端口: $($usbPort.Name)" -ForegroundColor Green
        } else {
            Write-Host "      [WARN] 当前端口仍为 $($prn.PortName)，未检测到 USB 端口；若走网线打印建议后续改用标准 TCP/IP 端口。" -ForegroundColor Yellow
        }
    }
} else {
    Write-Host "      未找到现有 HP 打印机，尝试自动创建 '$TargetPrinter'..." -ForegroundColor Yellow
    $usbPort = Get-PrinterPort | Where-Object { $_.Name -match "^USB\d+$" } | Sort-Object Name | Select-Object -First 1
    if ($usbPort) {
        Add-Printer -Name $TargetPrinter -DriverName $DriverName -PortName $usbPort.Name
        Write-Host "      [OK] 已创建打印机 '$TargetPrinter' (端口: $($usbPort.Name))" -ForegroundColor Green
    } else {
        Write-Host "      [WARN] 未检测到 USB 端口，请确认打印机已插紧 USB 线并开机后重新运行本脚本。" -ForegroundColor Yellow
    }
}

Write-Host "[5/6] 关闭 Windows 默认打印机自动漂移，并锁定默认打印机为 Microsoft Print to PDF..." -ForegroundColor Cyan
try {
    Set-ItemProperty -Path "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Windows" -Name "LegacyDefaultPrinterMode" -Type DWord -Value 1 -Force
    $wsh = New-Object -ComObject WScript.Network
    $wsh.SetDefaultPrinter("Microsoft Print to PDF")
    Write-Host "      [OK] 系统默认打印机已锁定为: Microsoft Print to PDF" -ForegroundColor Green
} catch {
    Write-Host "      [WARN] 锁定默认打印机提示: $_" -ForegroundColor Yellow
}

Write-Host "[6/6] 最终打印机状态复核..." -ForegroundColor Cyan
Get-Printer | Select-Object Name, DriverName, PortName, PrinterStatus, JobCount | Format-Table -AutoSize
Write-Host "[OK] HP 官方 PCL6 驱动安装与配置完成！请重启一次 SAP 自动领料助手 (:8010) 后测试打印纸质单。" -ForegroundColor Green