$ErrorActionPreference = 'Continue'
$BaseDir = Split-Path -Parent $PSScriptRoot
$DiagFile = Join-Path $BaseDir "data\printer_diag.txt"
$RobotCfgPath = Join-Path $BaseDir "sap_robot\robot_config.json"
$PyExe = Join-Path $BaseDir "runtime\python.exe"

function Write-DiagSnapshot {
    param([string]$Title, [switch]$Append)
    $pnp = Get-PnpDevice | Where-Object {
        $_.InstanceId -match 'USBPRINT|WSDPRINT|VID_03F0|PRINTENUM' -or $_.Class -eq 'Printer' -or $_.FriendlyName -match 'HP|LaserJet|M403|M404|USB'
    } | Select-Object Status, Present, Class, FriendlyName, InstanceId
    $wmiPrns = Get-CimInstance Win32_Printer | Select-Object Name, DriverName, PortName, PrintProcessor, EnableBIDI, WorkOffline, PrinterStatus, ExtendedPrinterStatus, DetectedErrorState, Default
    $psPrns = Get-Printer | Select-Object Name, DriverName, PortName, PrintProcessor, Datatype, PrinterStatus, JobCount
    $ports = Get-PrinterPort | Select-Object Name, Description, PrinterHostAddress, PortNumber
    $jobs = Get-CimInstance Win32_PrintJob -ErrorAction SilentlyContinue | Select-Object Name, Document, JobStatus, StatusMask, Size, PagesPrinted, TotalPages, TimeSubmitted
    $cfgTxt = ""
    if (Test-Path $RobotCfgPath) {
        $cfgTxt = Get-Content -LiteralPath $RobotCfgPath -Raw -Encoding UTF8
    }
    $pyProcs = Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Select-Object ProcessId, CreationDate, CommandLine

    $block = @(
        "============================================================"
        "=== $Title @ $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ==="
        "============================================================"
        ""
        "[1] PnP Hardware Status (Status=OK & Present=True means physically connected & powered ON):"
        ($pnp | Format-Table -AutoSize | Out-String -Width 260)
        "[2] Win32_Printer Detail (EnableBIDI / WorkOffline / PrinterStatus / DetectedErrorState):"
        ($wmiPrns | Format-Table -AutoSize | Out-String -Width 260)
        "[3] Get-Printer Detail (PrintProcessor / Datatype / JobCount):"
        ($psPrns | Format-Table -AutoSize | Out-String -Width 260)
        "[4] Printer Ports:"
        ($ports | Format-Table -AutoSize | Out-String -Width 260)
        "[5] Active Print Jobs:"
        ($(if ($jobs) { $jobs | Format-Table -AutoSize | Out-String -Width 260 } else { "(none)" }))
        "[6] robot_config.json:"
        $cfgTxt
        ""
        "[7] Running Python Robot Processes:"
        ($(if ($pyProcs) { $pyProcs | Format-List | Out-String -Width 260 } else { "(none)" }))
    ) -join "`r`n"

    $diagDir = Split-Path -Parent $DiagFile
    if (-not (Test-Path $diagDir)) { New-Item -ItemType Directory -Path $diagDir -Force | Out-Null }
    if ($Append) {
        [System.IO.File]::AppendAllText($DiagFile, "`r`n`r`n" + $block, (New-Object System.Text.UTF8Encoding($false)))
    } else {
        [System.IO.File]::WriteAllText($DiagFile, $block, (New-Object System.Text.UTF8Encoding($false)))
    }
    return @{ PnP = $pnp; WmiPrns = $wmiPrns; PsPrns = $psPrns; Ports = $ports }
}

function Append-DiagLine {
    param([string]$Line)
    $diagDir = Split-Path -Parent $DiagFile
    if (-not (Test-Path $diagDir)) { New-Item -ItemType Directory -Path $diagDir -Force | Out-Null }
    [System.IO.File]::AppendAllText($DiagFile, $Line + "`r`n", (New-Object System.Text.UTF8Encoding($false)))
}

# Step 0: ALWAYS write hardware diagnostic snapshot BEFORE Admin check so data\printer_diag.txt is guaranteed!
Write-Host "[0/6] 正在采集本机 USB/HP 物理硬件、端口与打印机完整状态 -> data\printer_diag.txt..." -ForegroundColor Cyan
$snap0 = Write-DiagSnapshot -Title "PRE-FIX HARDWARE SNAPSHOT (05)"
$snap0.PnP | Format-Table -AutoSize
$snap0.WmiPrns | Select-Object Name, PortName, DriverName, PrintProcessor, EnableBIDI, WorkOffline, PrinterStatus | Format-Table -AutoSize
Write-Host "      [OK] 诊断初检已写入: $DiagFile" -ForegroundColor Green

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($id)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Append-DiagLine "[NOTE] Script ran WITHOUT Administrator privileges; stopped after snapshot."
    Write-Host "[!] 请右键【05_机器人机一键清理卡死打印队列并锁定PDF默认.bat】，选择【以管理员身份运行】！" -ForegroundColor Red
    exit 1
}

Write-Host "[1/6] 停止 Print Spooler 并清理全部卡死任务..." -ForegroundColor Cyan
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
Start-Service -Name Spooler
Start-Sleep -Seconds 2

Write-Host "[2/6] 清理重复的多余 HP UPD 副本队列 (Copy 1~4)，只保留 1 个干净队列..." -ForegroundColor Cyan
$dupPrns = Get-Printer | Where-Object { $_.Name -like "HP Universal Printing PCL 6 UPD PCL 6*" -or $_.Name -eq "PMCS_USB_RAW_PROBE" }
foreach ($dp in $dupPrns) {
    try {
        Remove-Printer -InputObject $dp -ErrorAction Stop
        $m = "      已删除多余副本队列: $($dp.Name)"
        Write-Host $m -ForegroundColor Yellow
        Append-DiagLine $m
    } catch {
        Append-DiagLine "      删除 $($dp.Name) 失败: $($_.Exception.Message)"
    }
}

Write-Host "[3/6] 锁定默认打印机为 Microsoft Print to PDF，并关闭 USB 打印机双向通信..." -ForegroundColor Cyan
try {
    Set-ItemProperty -Path "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Windows" -Name "LegacyDefaultPrinterMode" -Type DWord -Value 1 -Force
    $wsh = New-Object -ComObject WScript.Network
    $wsh.SetDefaultPrinter("Microsoft Print to PDF")
    Write-Host "      已锁定默认打印机为: Microsoft Print to PDF" -ForegroundColor Green
} catch {
    Write-Host "      [WARN] 设置默认打印机提示: $_" -ForegroundColor Yellow
}

$usbPrns = Get-WmiObject -Class Win32_Printer | Where-Object { $_.PortName -match '^USB\d+$' }
foreach ($wp in $usbPrns) {
    try {
        $wp.EnableBIDI = $false
        $wp.WorkOffline = $false
        $wp.Put() | Out-Null
        $m = "      [OK] $($wp.Name) ($($wp.PortName)): EnableBIDI=False, WorkOffline=False"
        Write-Host $m -ForegroundColor Green
        Append-DiagLine $m
    } catch {
        Append-DiagLine "      [WARN] $($wp.Name) EnableBIDI 设置失败: $($_.Exception.Message)"
    }
}

# 同步 robot_config.json 到唯一干净的 USB 队列
$cleanUsbPrn = Get-Printer | Where-Object { $_.PortName -match '^USB\d+$' } | Select-Object -First 1
if ($cleanUsbPrn -and (Test-Path $RobotCfgPath)) {
    try {
        $rc = Get-Content -LiteralPath $RobotCfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $rc.paper_printer = $cleanUsbPrn.Name
        $rc.pdf_printer = "Microsoft Print to PDF"
        [System.IO.File]::WriteAllText($RobotCfgPath, ($rc | ConvertTo-Json -Depth 10), (New-Object System.Text.UTF8Encoding($false)))
        Write-Host "      [OK] robot_config.json 已同步为唯一干净队列: $($cleanUsbPrn.Name) ($($cleanUsbPrn.PortName))" -ForegroundColor Green
        Append-DiagLine "Synced robot_config.json paper_printer=$($cleanUsbPrn.Name) port=$($cleanUsbPrn.PortName)"
    } catch {}
}

Write-Host "[4/6] 执行【零驱动直通 USB 硬件探针】(绕开全部 HP 驱动，直发 120 字节原生 PCL5 到每个 USB 端口)..." -ForegroundColor Cyan
Append-DiagLine "`r`n=== STEP 4: ZERO-DRIVER RAW PCL5 USB HARDWARE PROBE ==="

$usbPorts = Get-PrinterPort | Where-Object { $_.Name -match '^USB\d+$' } | Sort-Object Name
if (-not $usbPorts) {
    Write-Host "      [ERROR] 本机未检测到任何 USB 打印机端口 (USB001/USB002)！" -ForegroundColor Red
    Append-DiagLine "ERROR: No USB* printer ports found!"
} else {
    $genDrv = "Generic / Text Only"
    try { Add-PrinterDriver -Name $genDrv -ErrorAction SilentlyContinue } catch {}
    $hasGen = Get-PrinterDriver | Where-Object { $_.Name -eq $genDrv } | Select-Object -First 1
    if (-not $hasGen) {
        $inf = Get-ChildItem "$env:SystemRoot\System32\DriverStore\FileRepository\prnge001.inf*" -Filter "*.inf" -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($inf) {
            & rundll32.exe printui.dll,PrintUIEntry /ia /m "$genDrv" /f "$($inf.FullName)" /q | Out-Null
            Start-Sleep -Seconds 2
        }
    }
    $hasGen = Get-PrinterDriver | Where-Object { $_.Name -eq $genDrv } | Select-Object -First 1
    Append-DiagLine "Generic / Text Only driver available: $([bool]$hasGen)"

    foreach ($up in $usbPorts) {
        $pName = "PMCS_USB_RAW_PROBE"
        $oldP = Get-Printer | Where-Object { $_.Name -eq $pName } | Select-Object -First 1
        if ($oldP) { Remove-Printer -InputObject $oldP -ErrorAction SilentlyContinue }

        $probeTarget = ""
        if ($hasGen) {
            try {
                Add-Printer -Name $pName -DriverName $genDrv -PortName $up.Name -ErrorAction Stop
                $wp2 = Get-WmiObject -Class Win32_Printer | Where-Object { $_.Name -eq $pName } | Select-Object -First 1
                if ($wp2) { $wp2.EnableBIDI = $false; $wp2.WorkOffline = $false; $wp2.Put() | Out-Null }
                $probeTarget = $pName
            } catch {
                Append-DiagLine "Add-Printer $pName on $($up.Name) failed: $($_.Exception.Message)"
            }
        }
        if (-not $probeTarget -and $cleanUsbPrn -and $cleanUsbPrn.PortName -eq $up.Name) {
            $probeTarget = $cleanUsbPrn.Name
        }

        if ($probeTarget -and (Test-Path $PyExe)) {
            Write-Host "      正在向端口 $($up.Name) (队列=$probeTarget) 直发 120 字节原生 PCL5 测试纸..." -ForegroundColor Cyan
            Append-DiagLine "--- Probing port $($up.Name) via queue '$probeTarget' @ $(Get-Date -Format 'HH:mm:ss') ---"
            $tmpPy = Join-Path $env:TEMP "pmcs_raw_pcl_probe.py"
            $pyCode = @'
import sys, time, win32print
pname = sys.argv[1]
port = sys.argv[2]
payload = (
    b"\x1b%-12345X@PJL\r\n"
    b"@PJL ENTER LANGUAGE=PCL\r\n"
    b"\x1bE\x1b&l26A\x1b(s10H\r\n"
    b"PMCS RAW PCL5 HARDWARE TEST OK!\r\n"
    b"Port: " + port.encode("ascii", "ignore") + b"\r\n"
    b"Time: " + time.strftime("%Y-%m-%d %H:%M:%S").encode("ascii") + b"\r\n"
    b"\x0c\x1b%-12345X"
)
h = win32print.OpenPrinter(pname)
try:
    jid = win32print.StartDocPrinter(h, 1, ("PMCS_RAW_PCL_PROBE", None, "RAW"))
    win32print.StartPagePrinter(h)
    written = win32print.WritePrinter(h, payload)
    win32print.EndPagePrinter(h)
    win32print.EndDocPrinter(h)
    print(f"WRITTEN_OK job_id={jid} bytes={written}")
finally:
    win32print.ClosePrinter(h)
'@
            [System.IO.File]::WriteAllText($tmpPy, $pyCode, (New-Object System.Text.UTF8Encoding($false)))
            $pyOut = & "$PyExe" "$tmpPy" "$probeTarget" "$($up.Name)" 2>&1 | Out-String
            Remove-Item -LiteralPath $tmpPy -Force -ErrorAction SilentlyContinue
            Write-Host "      $($pyOut.Trim())" -ForegroundColor Gray
            Append-DiagLine "Python WritePrinter: $($pyOut.Trim())"

            $dispatched = $false
            $seen = $false
            for ($t = 1; $t -le 12; $t++) {
                Start-Sleep -Seconds 1
                $curPrn = Get-CimInstance Win32_Printer | Where-Object { $_.Name -eq $probeTarget } | Select-Object -First 1
                $curJobs = Get-CimInstance Win32_PrintJob -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "$probeTarget,*" }
                if ($curJobs) {
                    $seen = $true
                    foreach ($j in $curJobs) {
                        Append-DiagLine ("  t={0}s | Job={1} | JobStatus='{2}' | Mask=0x{3:x} | Size={4}B | PrnSt={5} | Err={6}" -f $t, $j.Name, $j.JobStatus, [int]$j.StatusMask, $j.Size, $curPrn.PrinterStatus, $curPrn.DetectedErrorState)
                    }
                } else {
                    Append-DiagLine ("  t={0}s | Queue EMPTY (seen={1}) | PrnSt={2} | Err={3}" -f $t, $seen, $curPrn.PrinterStatus, $curPrn.DetectedErrorState)
                    if ($seen -or $t -ge 3) {
                        $dispatched = $true
                        break
                    }
                }
            }
            if ($dispatched) {
                Write-Host "      [OK] 端口 $($up.Name) 原生 PCL5 数据已离开队列！请看 M403d 是否打印出 'PMCS RAW PCL5 HARDWARE TEST OK!'！" -ForegroundColor Green
                Append-DiagLine "RESULT [$($up.Name)]: RAW PCL5 LEFT SPOOLER CLEANLY!"
            } else {
                Write-Host "      [FAIL] 连 120 字节原生 PCL5 都在端口 $($up.Name) 卡死超过 12 秒（已自动撤回）！" -ForegroundColor Red
                Append-DiagLine "RESULT [$($up.Name)]: RAW PCL5 STUCK >12s -> Cancelling..."
                Get-WmiObject -Class Win32_PrintJob -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "$probeTarget,*" } | ForEach-Object {
                    try { $_.Delete() | Out-Null } catch {}
                }
            }
        }

        if ($probeTarget -eq $pName) {
            $rmP = Get-Printer | Where-Object { $_.Name -eq $pName } | Select-Object -First 1
            if ($rmP) { Remove-Printer -InputObject $rmP -ErrorAction SilentlyContinue }
        }
    }
}

Write-Host "[5/6] 再次确认系统默认打印机已锁定为 Microsoft Print to PDF..." -ForegroundColor Cyan
try {
    $wsh = New-Object -ComObject WScript.Network
    $wsh.SetDefaultPrinter("Microsoft Print to PDF")
} catch {}

Write-Host "[6/6] 写入最终硬件与探针诊断报告 -> data\printer_diag.txt..." -ForegroundColor Cyan
Write-DiagSnapshot -Title "POST-FIX HARDWARE SNAPSHOT (05)" -Append | Out-Null
Write-Host ""
Write-Host "[OK] 诊断与清障完成！请查看 M403d 是否打出 'PMCS RAW PCL5 HARDWARE TEST OK!' 并告知结果。" -ForegroundColor Green
