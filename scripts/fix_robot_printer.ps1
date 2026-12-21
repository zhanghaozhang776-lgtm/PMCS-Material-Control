$ErrorActionPreference = 'Continue'
$BaseDir = Split-Path -Parent $PSScriptRoot
$DiagFile = Join-Path $BaseDir "data\printer_diag.txt"
$RobotCfgPath = Join-Path $BaseDir "sap_robot\robot_config.json"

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
    Write-Host "[!] 请右键【05_机器人机一键清理卡死打印队列并锁定PDF默认.bat】，选择【以管理员身份运行】以执行队列清障与 USB 双向通信修复！" -ForegroundColor Red
    exit 1
}

Write-Host "[1/6] 停止 Windows 打印假脱机服务 (Spooler) 并清理全部卡死任务..." -ForegroundColor Cyan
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

Write-Host "[2/6] 重启 Print Spooler 服务..." -ForegroundColor Cyan
Start-Service -Name Spooler
Start-Sleep -Seconds 2

Write-Host "[3/6] 锁定默认打印机为 Microsoft Print to PDF..." -ForegroundColor Cyan
try {
    Set-ItemProperty -Path "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\Windows" -Name "LegacyDefaultPrinterMode" -Type DWord -Value 1 -Force
    $wsh = New-Object -ComObject WScript.Network
    $wsh.SetDefaultPrinter("Microsoft Print to PDF")
    Write-Host "      已锁定默认打印机为: Microsoft Print to PDF" -ForegroundColor Green
} catch {
    Write-Host "      [WARN] 设置默认打印机提示: $_" -ForegroundColor Yellow
}

Write-Host "[4/6] 关闭 USB 打印机双向通信 (EnableBIDI=False) 并取消脱机标记，根治 HP UPD PCL 6 USB 端口握手卡死..." -ForegroundColor Cyan
$targetPaper = ""
if (Test-Path $RobotCfgPath) {
    try {
        $rc = Get-Content -LiteralPath $RobotCfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $targetPaper = [string]$rc.paper_printer
    } catch {}
}
Append-DiagLine "`r`n=== STEP 4: USB BIDI & OFFLINE FIX (configured paper_printer=$targetPaper) ==="

$usbWmiPrns = Get-WmiObject -Class Win32_Printer | Where-Object {
    $_.PortName -match '^USB\d+$' -or ($targetPaper -and $_.Name -eq $targetPaper)
}
foreach ($wp in $usbWmiPrns) {
    try {
        $beforeBidi = $wp.EnableBIDI
        $beforeOff = $wp.WorkOffline
        $wp.EnableBIDI = $false
        $wp.WorkOffline = $false
        $wp.Put() | Out-Null
        $msg = "      [OK] $($wp.Name) ($($wp.PortName)): EnableBIDI $beforeBidi -> False, WorkOffline $beforeOff -> False"
        Write-Host $msg -ForegroundColor Green
        Append-DiagLine $msg
    } catch {
        $msg = "      [WARN] 修改 $($wp.Name) EnableBIDI 失败: $($_.Exception.Message)"
        Write-Host $msg -ForegroundColor Yellow
        Append-DiagLine $msg
    }
}

function Invoke-SpoolerTestPage {
    param([string]$PrinterName, [string]$Tag, [int]$WaitSec = 12)
    Append-DiagLine "`r`n--- TEST PAGE [$Tag] -> $PrinterName ---"
    $wprn = Get-WmiObject -Class Win32_Printer | Where-Object { $_.Name -eq $PrinterName } | Select-Object -First 1
    if (-not $wprn) {
        Append-DiagLine "ERROR: Printer '$PrinterName' not found."
        return $false
    }
    $ret = $wprn.PrintTestPage()
    Append-DiagLine "PrintTestPage ReturnValue=$($ret.ReturnValue) @ $(Get-Date -Format 'HH:mm:ss')"
    if ($ret.ReturnValue -ne 0) { return $false }

    $seen = $false
    for ($t = 1; $t -le $WaitSec; $t++) {
        Start-Sleep -Seconds 1
        $curPrn = Get-CimInstance Win32_Printer | Where-Object { $_.Name -eq $PrinterName } | Select-Object -First 1
        $curJobs = Get-CimInstance Win32_PrintJob -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "$PrinterName,*" }
        if ($curJobs) {
            $seen = $true
            foreach ($j in $curJobs) {
                Append-DiagLine ("  t={0}s | Job={1} | Doc={2} | JobStatus='{3}' | Mask=0x{4:x} | Size={5}B | Pages={6}/{7} | PrnSt={8} | Err={9}" -f $t, $j.Name, $j.Document, $j.JobStatus, [int]$j.StatusMask, $j.Size, $j.PagesPrinted, $j.TotalPages, $curPrn.PrinterStatus, $curPrn.DetectedErrorState)
            }
        } else {
            Append-DiagLine ("  t={0}s | Queue EMPTY (seen={1}) | PrnSt={2} | Err={3}" -f $t, $seen, $curPrn.PrinterStatus, $curPrn.DetectedErrorState)
            if ($seen -or $t -ge 3) {
                Append-DiagLine "RESULT [$Tag]: DISPATCHED / LEFT SPOOLER CLEANLY!"
                return $true
            }
        }
    }
    Append-DiagLine "RESULT [$Tag]: STILL STUCK AFTER ${WaitSec}s -> Auto-cancelling stuck test job..."
    Get-WmiObject -Class Win32_PrintJob -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "$PrinterName,*" } | ForEach-Object {
        try { $_.Delete() | Out-Null; Append-DiagLine "  Deleted stuck job $($_.Name)" } catch {}
    }
    return $false
}

Write-Host "[5/6] 向目标实体打印机发送测试页并实时监控 12 秒出队状态..." -ForegroundColor Cyan
if ($targetPaper) {
    $ok1 = Invoke-SpoolerTestPage -PrinterName $targetPaper -Tag "AFTER_DISABLE_BIDI" -WaitSec 12
    if ($ok1) {
        Write-Host "      [OK] 测试页已成功离开队列送达 '$targetPaper'！请确认实体打印机已出纸！" -ForegroundColor Green
    } else {
        Write-Host "      [WARN] 禁用双向通信后 12 秒内仍未出队，自动尝试切换打印处理器为 winprint/RAW 再测一次..." -ForegroundColor Yellow
        try {
            Set-Printer -Name $targetPaper -PrintProcessor "winprint" -Datatype "RAW" -ErrorAction Stop
            Append-DiagLine "Switched $targetPaper PrintProcessor -> winprint, Datatype -> RAW"
        } catch {
            Append-DiagLine "Switch to winprint failed: $($_.Exception.Message)"
        }
        $ok2 = Invoke-SpoolerTestPage -PrinterName $targetPaper -Tag "AFTER_WINPRINT_RAW" -WaitSec 12
        if ($ok2) {
            Write-Host "      [OK] 切换 winprint/RAW 后测试页已成功送达 '$targetPaper'！" -ForegroundColor Green
        } else {
            Write-Host "      [ERROR] 两次测试页均未在 12 秒内被端口接收（已自动撤回防堵队列）。完整诊断已记录在 data\printer_diag.txt！" -ForegroundColor Red
        }
    }
} else {
    Write-Host "      [WARN] robot_config.json 未配置 paper_printer，跳过测试页验证。" -ForegroundColor Yellow
}

Write-Host "[6/6] 写入修复后最终诊断快照 -> data\printer_diag.txt..." -ForegroundColor Cyan
Write-DiagSnapshot -Title "POST-FIX HARDWARE SNAPSHOT (05)" -Append | Out-Null
Write-Host "[OK] 完整硬件与测试页诊断报告已写入: $DiagFile" -ForegroundColor Green
