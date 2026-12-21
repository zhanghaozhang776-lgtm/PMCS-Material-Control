$ErrorActionPreference = 'Continue'
$BaseDir = Split-Path -Parent $PSScriptRoot
$UpdInf = Join-Path $BaseDir "drivers\HP_UPD_PCL6_x64\hpcu360u.inf"
$UpdDriver = "HP Universal Printing PCL 6"
$IppDriver = "Microsoft IPP Class Driver"
$RobotCfgPath = Join-Path $BaseDir "sap_robot\robot_config.json"
$DiagFile = Join-Path $BaseDir "data\printer_diag.txt"
$LogLines = New-Object System.Collections.Generic.List[string]

function Log-Line {
    param([string]$Msg, [string]$Color = "White")
    $LogLines.Add($Msg)
    Write-Host $Msg -ForegroundColor $Color
}

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($id)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "[!] 请右键【07_机器人机一键配置M404网络打印机.bat】，选择【以管理员身份运行】！" -ForegroundColor Red
    exit 1
}

Log-Line "=== PMCS M404-M405 [E2439B] NETWORK PRINTER SETUP (07) @ $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ===" "Cyan"

Log-Line "[1/7] 清理打印队列并重启 Print Spooler..." "Cyan"
Stop-Service -Name Spooler -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
$spoolDir = "$env:SystemRoot\System32\spool\PRINTERS"
$removed = 0
if (Test-Path $spoolDir) {
    Get-ChildItem -Path $spoolDir -File -ErrorAction SilentlyContinue | ForEach-Object {
        try { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction Stop; $removed++ } catch {}
    }
}
Log-Line "      已清理残留队列文件: $removed 个" "Green"
Start-Service -Name Spooler
Start-Sleep -Seconds 2

Log-Line "[2/7] 自动提取 HP LaserJet Pro M404-M405 [E2439B] 的真实局域网 IP 与端口信息..." "Cyan"
$discoveredIps = New-Object System.Collections.Generic.List[string]
$wsdPortName = ""

# 2a. 从 Get-PnpDeviceProperty 读取 SWD\IPP\* 和 WSD-* 的全部属性，抓取 IPv4 地址
$ippDevs = Get-PnpDevice | Where-Object {
    $_.FriendlyName -match 'E2439B|M404|M405' -or $_.InstanceId -match 'SWD\\IPP\\|WSD-B31761C8'
}
foreach ($dev in $ippDevs) {
    Log-Line "      PnP设备: Status=$($dev.Status) | Present=$($dev.Present) | $($dev.FriendlyName) | $($dev.InstanceId)" "Gray"
    try {
        $props = Get-PnpDeviceProperty -InstanceId $dev.InstanceId -ErrorAction SilentlyContinue
        foreach ($pr in $props) {
            if ($null -ne $pr.Data) {
                $valStr = ($pr.Data | Out-String).Trim()
                if ($valStr -match '10\.|192\.|172\.|http|ipp|E2439B|NPI|WSD-') {
                    $shortVal = if ($valStr.Length -gt 200) { $valStr.Substring(0, 200) } else { $valStr }
                    $LogLines.Add("        Prop $($pr.KeyName) = $shortVal")
                }
                foreach ($m in [regex]::Matches($valStr, '\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b')) {
                    $ip = $m.Value
                    if (-not $discoveredIps.Contains($ip)) { $discoveredIps.Add($ip) }
                }
            }
        }
    } catch {}
}

# 2b. 检查注册表 Print Monitors (WSD / IPP / Standard TCP/IP)
$monPaths = @(
    "HKLM:\SYSTEM\CurrentControlSet\Control\Print\Monitors\WSD Port\Ports",
    "HKLM:\SYSTEM\CurrentControlSet\Control\Print\Monitors\Standard TCP/IP Port\Ports"
)
foreach ($mp in $monPaths) {
    if (Test-Path $mp) {
        Get-ChildItem -Path $mp -ErrorAction SilentlyContinue | ForEach-Object {
            $pItem = Get-ItemProperty -Path $_.PSPath -ErrorAction SilentlyContinue
            $txt = ($pItem | Out-String)
            $LogLines.Add("      RegPort $($_.PSChildName): $($txt -replace '\r?\n', ' ')")
            foreach ($m in [regex]::Matches($txt, '\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b')) {
                $ip = $m.Value
                if (-not $discoveredIps.Contains($ip)) { $discoveredIps.Add($ip) }
            }
        }
    }
}

# 2c. 尝试 DNS/mDNS 解析 NPIE2439B 及查现有 WSD 端口
foreach ($hn in @("NPIE2439B", "NPIE2439B.local", "HPE2439B")) {
    try {
        $addrs = [System.Net.Dns]::GetHostAddresses($hn) | Where-Object { $_.AddressFamily -eq 'InterNetwork' }
        foreach ($a in $addrs) {
            $ip = $a.IPAddressToString
            if (-not $discoveredIps.Contains($ip)) { $discoveredIps.Add($ip) }
            Log-Line "      DNS命中 $hn -> $ip" "Green"
        }
    } catch {}
}

$wsdObj = Get-PrinterPort | Where-Object { $_.Name -like "WSD-*" } | Select-Object -First 1
if ($wsdObj) {
    $wsdPortName = $wsdObj.Name
    Log-Line "      本机已有 WSD/IPP 端口: $wsdPortName ($($wsdObj.Description))" "Gray"
}

Log-Line "      探测到的候选 IP 列表: $(if ($discoveredIps.Count -gt 0) { $discoveredIps -join ', ' } else { '(未在注册表找到IP)' })" "Yellow"

# 2d. 探测哪个 IP 开放了 TCP 9100 (Raw JetDirect) 或 TCP 631 (IPP)
function Test-TcpPort {
    param([string]$HostIp, [int]$Port, [int]$TimeoutMs = 1500)
    try {
        $cli = New-Object System.Net.Sockets.TcpClient
        $ar = $cli.BeginConnect($HostIp, $Port, $null, $null)
        $ok = $ar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)
        if ($ok -and $cli.Connected) {
            $cli.EndConnect($ar)
            $cli.Close()
            return $true
        }
        $cli.Close()
    } catch {}
    return $false
}

$bestIp9100 = ""
$bestIp631 = ""
foreach ($ip in $discoveredIps) {
    $p9100 = Test-TcpPort -HostIp $ip -Port 9100
    $p631 = Test-TcpPort -HostIp $ip -Port 631
    Log-Line "      连通性测试 $ip : TCP 9100=$p9100 | TCP 631=$p631" "Cyan"
    if ($p9100 -and -not $bestIp9100) { $bestIp9100 = $ip }
    if ($p631 -and -not $bestIp631) { $bestIp631 = $ip }
}

$FinalPrinterName = ""

if ($bestIp9100) {
    Log-Line "[3/7] 命中固定 IP $bestIp9100 (TCP 9100 畅通)！采用企业级【Standard TCP/IP RAW 9100 + HP PCL 6】建队..." "Green"
    $portName = "PMCS_M404_$bestIp9100"
    $existPort = Get-PrinterPort | Where-Object { $_.Name -eq $portName } | Select-Object -First 1
    if (-not $existPort) {
        Add-PrinterPort -Name $portName -PrinterHostAddress $bestIp9100 -PortNumber 9100 -ErrorAction Stop
        Log-Line "      [OK] 已创建标准 TCP/IP 端口: $portName -> ${bestIp9100}:9100 (无 WSD 休眠断连)" "Green"
    } else {
        Log-Line "      [OK] 复用标准 TCP/IP 端口: $portName" "Green"
    }

    # 注册 HP Universal Printing PCL 6 驱动（仅注册驱动，不用 /install 碰 USB M403d！）
    $hasUpd = Get-PrinterDriver | Where-Object { $_.Name -eq $UpdDriver } | Select-Object -First 1
    if (-not $hasUpd -and (Test-Path $UpdInf)) {
        & pnputil.exe /add-driver "$UpdInf" | Out-Null
        try {
            Add-PrinterDriver -Name $UpdDriver -ErrorAction Stop
        } catch {
            & rundll32.exe printui.dll,PrintUIEntry /ia /m "$UpdDriver" /f "$UpdInf" /q | Out-Null
            Start-Sleep -Seconds 3
        }
        $hasUpd = Get-PrinterDriver | Where-Object { $_.Name -eq $UpdDriver } | Select-Object -First 1
    }

    $chosenDrv = if ($hasUpd) { $UpdDriver } else { $IppDriver }
    Log-Line "      选用网络打印驱动: $chosenDrv" "Cyan"

    # 清理旧同名网络队列
    Get-Printer | Where-Object { $_.Name -eq "PMCS_M404_NET" -or $_.PortName -eq $portName } | ForEach-Object {
        try { Remove-Printer -InputObject $_ -ErrorAction SilentlyContinue } catch {}
    }
    Start-Sleep -Seconds 1

    try {
        Add-Printer -Name "PMCS_M404_NET" -DriverName $chosenDrv -PortName $portName -ErrorAction Stop
    } catch {
        Log-Line "      Add-Printer 提示: $($_.Exception.Message)" "Yellow"
        if ($chosenDrv -eq $UpdDriver -and (Test-Path $UpdInf)) {
            & rundll32.exe printui.dll,PrintUIEntry /if /b "PMCS_M404_NET" /f "$UpdInf" /r "$portName" /m "$UpdDriver" /q
            Start-Sleep -Seconds 3
        }
    }

    $createdPrn = Get-Printer | Where-Object { $_.PortName -eq $portName } | Select-Object -First 1
    if (-not $createdPrn) {
        Log-Line "      [WARN] 未检测到 $portName 队列，回退使用 $IppDriver 建队..." "Yellow"
        Add-Printer -Name "PMCS_M404_NET" -DriverName $IppDriver -PortName $portName -ErrorAction SilentlyContinue
        $createdPrn = Get-Printer | Where-Object { $_.PortName -eq $portName } | Select-Object -First 1
    }
    if ($createdPrn) {
        $FinalPrinterName = $createdPrn.Name
        # 关闭 SNMP 状态探测与 EnableBIDI，彻底防止网络打印机休眠后 Windows 误判脱机
        try {
            Set-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\Print\Monitors\Standard TCP/IP Port\Ports\$portName" -Name "SNMP Enabled" -Type DWord -Value 0 -ErrorAction SilentlyContinue
        } catch {}
        try {
            $wp = Get-WmiObject -Class Win32_Printer | Where-Object { $_.Name -eq $FinalPrinterName } | Select-Object -First 1
            if ($wp) { $wp.EnableBIDI = $false; $wp.WorkOffline = $false; $wp.Put() | Out-Null }
        } catch {}
    }
} else {
    Log-Line "[3/7] 未发现开放 9100 的固定 IP，使用本机在线的 WSD/IPP 端口重建【HP LaserJet Pro M404-M405 [E2439B]】..." "Yellow"
    if (-not $wsdPortName) {
        Log-Line "[ERROR] 本机既未找到 M404 IP 也未找到 WSD 端口！请先在打印机屏幕查看 M404-M405 的 IP 地址。" "Red"
    } else {
        $targetName = "HP LaserJet Pro M404-M405 [E2439B]"
        $exist = Get-Printer | Where-Object { $_.Name -eq $targetName } | Select-Object -First 1
        if ($exist) {
            try { Remove-Printer -InputObject $exist -ErrorAction SilentlyContinue } catch {}
            Restart-Service -Name Spooler -Force -ErrorAction SilentlyContinue
            Start-Sleep -Seconds 2
        }
        try {
            Add-Printer -Name $targetName -DriverName $IppDriver -PortName $wsdPortName -ErrorAction Stop
        } catch {
            Log-Line "      Add-Printer WSD 提示: $($_.Exception.Message)" "Yellow"
        }
        $createdPrn = Get-Printer | Where-Object { $_.PortName -eq $wsdPortName } | Select-Object -First 1
        if ($createdPrn) {
            $FinalPrinterName = $createdPrn.Name
            try {
                $wp = Get-WmiObject -Class Win32_Printer | Where-Object { $_.Name -eq $FinalPrinterName } | Select-Object -First 1
                if ($wp) { $wp.WorkOffline = $false; $wp.Put() | Out-Null }
            } catch {}
        }
    }
}

if (-not $FinalPrinterName) {
    Log-Line "[ERROR] 未能创建 M404-M405 网络打印队列，请查看 data\printer_diag.txt！" "Red"
} else {
    Log-Line "[4/7] 网络打印队列已就绪: $FinalPrinterName" "Green"

    Log-Line "[5/7] 自动同步 robot_config.json 并锁定系统默认打印机为 Microsoft Print to PDF..." "Cyan"
    if (Test-Path $RobotCfgPath) {
        try {
            $rcfg = Get-Content -LiteralPath $RobotCfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
            $rcfg.paper_printer = $FinalPrinterName
            $rcfg.pdf_printer = "Microsoft Print to PDF"
            [System.IO.File]::WriteAllText($RobotCfgPath, ($rcfg | ConvertTo-Json -Depth 10), (New-Object System.Text.UTF8Encoding($false)))
            Log-Line "      [OK] robot_config.json 已更新: paper_printer = $FinalPrinterName" "Green"
        } catch {
            Log-Line "      [WARN] 更新 robot_config.json 失败: $_" "Yellow"
        }
    }
    try {
        Set-ItemProperty -Path "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Windows" -Name "LegacyDefaultPrinterMode" -Type DWord -Value 1 -Force
        $wsh = New-Object -ComObject WScript.Network
        $wsh.SetDefaultPrinter("Microsoft Print to PDF")
        Log-Line "      [OK] 默认打印机已锁定为: Microsoft Print to PDF" "Green"
    } catch {}

    Log-Line "[6/7] 向网络打印机 '$FinalPrinterName' 发送 1 页 Windows 测试页并监控 12 秒..." "Cyan"
    try {
        $wprn = Get-WmiObject -Class Win32_Printer | Where-Object { $_.Name -eq $FinalPrinterName } | Select-Object -First 1
        if ($wprn) {
            $ret = $wprn.PrintTestPage()
            Log-Line "      PrintTestPage ReturnValue=$($ret.ReturnValue) @ $(Get-Date -Format 'HH:mm:ss')" "Green"
            $seen = $false
            for ($t = 1; $t -le 12; $t++) {
                Start-Sleep -Seconds 1
                $cj = Get-CimInstance Win32_PrintJob -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "$FinalPrinterName,*" }
                $cp = Get-CimInstance Win32_Printer | Where-Object { $_.Name -eq $FinalPrinterName } | Select-Object -First 1
                if ($cj) {
                    $seen = $true
                    foreach ($j in $cj) {
                        Log-Line ("      t={0}s | Job={1} | Status='{2}' | Mask=0x{3:x} | Size={4}B | PrnSt={5} | Err={6}" -f $t, $j.Name, $j.JobStatus, [int]$j.StatusMask, $j.Size, $cp.PrinterStatus, $cp.DetectedErrorState) "Gray"
                    }
                } else {
                    Log-Line ("      t={0}s | Queue EMPTY (seen={1}) | PrnSt={2} | Err={3}" -f $t, $seen, $cp.PrinterStatus, $cp.DetectedErrorState) "Gray"
                    if ($seen -or $t -ge 4) { break }
                }
            }
        }
    } catch {
        Log-Line "      [WARN] 测试页异常: $($_.Exception.Message)" "Yellow"
    }
}

Log-Line "[7/7] 写入完整诊断快照 -> data\printer_diag.txt..." "Cyan"
$prns = Get-Printer | Select-Object Name, DriverName, PortName, PrintProcessor, Datatype, PrinterStatus, JobCount
$ports = Get-PrinterPort | Select-Object Name, Description, PrinterHostAddress, PortNumber
$prns | Format-Table -AutoSize

$report = @(
    ($LogLines -join "`r`n")
    ""
    "[Installed Printers]"
    ($prns | Format-Table -AutoSize | Out-String -Width 260)
    "[Printer Ports]"
    ($ports | Format-Table -AutoSize | Out-String -Width 260)
) -join "`r`n"
[System.IO.File]::WriteAllText($DiagFile, $report, (New-Object System.Text.UTF8Encoding($false)))
Write-Host ""
Write-Host "[OK] 完成！请看 M404-M405 [E2439B] 打印机是否已打出测试页！" -ForegroundColor Green
