@echo off
chcp 65001 >nul
cd /d "%~dp0"
setlocal EnableDelayedExpansion

echo ============================================================
echo   PMCS 离线绿色版一键制作工具（请在外网 Windows 电脑运行）
echo ============================================================
echo.
echo [说明] 本脚本将自动下载嵌入式 Python 3.11.9 + 全部依赖包 + 离线 OCR 模型
echo        全部打包到当前目录的 runtime\ 文件夹内。
echo        完成后直接把整个文件夹拷到内网机，免安装直接双击启动！
echo.

set "RT=%~dp0runtime"
set "PYEXE=%RT%\python.exe"
set "PYZIP=%RT%\python-3.11.9-embed-amd64.zip"
set "GETPIP=%RT%\get-pip.py"
set "VCREDIST=%RT%\VC_redist.x64.exe"
set "PIP_MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple"

if not exist "%RT%" mkdir "%RT%"

:: Step 1: Download & Extract Embeddable Python 3.11.9
if not exist "%PYEXE%" (
    echo [1/6] 正在下载绿色版 Python 3.11.9 ^(Windows 64位^)...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
        "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; " ^
        "$urls=@('https://mirrors.huaweicloud.com/python/3.11.9/python-3.11.9-embed-amd64.zip','https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip'); " ^
        "$ok=$false; foreach($u in $urls){ try{ Write-Host ('  尝试: '+$u); Invoke-WebRequest -Uri $u -OutFile '%PYZIP%' -UseBasicParsing -TimeoutSec 60; $ok=$true; break } catch { Write-Host ('  失败，切换备用源...') } }; " ^
        "if(-not $ok){ exit 1 }; Expand-Archive -Path '%PYZIP%' -DestinationPath '%RT%' -Force; Remove-Item '%PYZIP%' -Force"
    if errorlevel 1 (
        echo [ERROR] 下载 Python 3.11.9 失败，请检查外网网络连接。
        pause
        exit /b 1
    )
) else (
    echo [1/6] 检测到 runtime\python.exe 已存在，跳过下载。
)

:: Step 2: Enable import site & project root in python311._pth
echo [2/6] 正在配置嵌入式 Python 路径 ^(python311._pth^)...
(
    echo python311.zip
    echo .
    echo ..
    echo Lib\site-packages
    echo import site
) > "%RT%\python311._pth"

:: Step 3: Install pip into embedded Python
if not exist "%RT%\Scripts\pip.exe" (
    echo [3/6] 正在安装 pip 到绿色运行环境...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
        "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; " ^
        "$urls=@('https://bootstrap.pypa.io/get-pip.py','https://mirrors.aliyun.com/pypi/get-pip.py'); " ^
        "$ok=$false; foreach($u in $urls){ try{ Invoke-WebRequest -Uri $u -OutFile '%GETPIP%' -UseBasicParsing -TimeoutSec 60; $ok=$true; break } catch {} }; " ^
        "if(-not $ok){ exit 1 }"
    if errorlevel 1 (
        echo [ERROR] 下载 get-pip.py 失败。
        pause
        exit /b 1
    )
    "%PYEXE%" "%GETPIP%" --no-warn-script-location -i "%PIP_MIRROR%"
    if errorlevel 1 (
        echo [ERROR] pip 安装失败。
        pause
        exit /b 1
    )
    del /f /q "%GETPIP%" >nul 2>&1
) else (
    echo [3/6] pip 已就绪，跳过安装。
)

:: Step 4: Install all Python dependencies (including pywinauto + RapidOCR + ONNX models)
echo [4/6] 正在安装全部依赖包（含 FastAPI / Pandas / OpenPyXL / pywinauto / RapidOCR 离线模型）...
"%PYEXE%" -m pip install --no-warn-script-location -r requirements.txt -i "%PIP_MIRROR%"
if errorlevel 1 (
    echo [ERROR] 依赖安装失败，请检查网络或重试。
    pause
    exit /b 1
)

:: Step 5: Copy pywin32 DLLs to runtime root so pywinauto works with zero installation on intranet PC
echo [5/6] 正在封装 pywin32 运行库并下载 VC++ 离线补丁（备用）...
if exist "%RT%\Lib\site-packages\pywin32_system32\*.dll" (
    copy /y "%RT%\Lib\site-packages\pywin32_system32\*.dll" "%RT%\" >nul
)
if not exist "%VCREDIST%" (
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
        "try{ [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri 'https://aka.ms/vs/17/release/vc_redist.x64.exe' -OutFile '%VCREDIST%' -UseBasicParsing -TimeoutSec 60 } catch { Write-Host '  (跳过 VC_redist 下载，非必须)' }"
)

:: Step 6: Self-test all imports & RapidOCR offline engine
echo [6/6] 正在执行离线环境自检（验证全部模块与本地 OCR 模型加载）...
"%PYEXE%" -c "import fastapi, uvicorn, pandas, openpyxl, cryptography, PIL, numpy, win32gui, pywinauto; from rapidocr_onnxruntime import RapidOCR; ocr = RapidOCR(); print('=== SELF-CHECK PASSED: ALL MODULES + RAPIDOCR READY ===')"
if errorlevel 1 (
    echo [ERROR] 自检未通过，请把上方报错信息截图发给我排查。
    pause
    exit /b 1
)

echo.
echo ============================================================
echo   离线绿色版制作成功！
echo   后续操作（仅 2 步）：
echo   1. 把整个 PMCS_Material_Control 文件夹拷贝到内网电脑
echo   2. 在内网电脑先双击【03_内网机一键设默认打印机为PDF.bat】
echo      再双击【02_内网机一键启动系统.bat】即可直接使用！
echo   （如极少数精简版 Win10 报缺少 msvcp140.dll，运行 runtime\VC_redist.x64.exe 即可）
echo ============================================================
pause
