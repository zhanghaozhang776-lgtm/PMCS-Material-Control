@echo off
chcp 65001 >nul
echo 正在将 Windows 默认打印机设置为 Microsoft Print to PDF...
RUNDLL32 PRINTUI.DLL,PrintUIEntry /y /n "Microsoft Print to PDF"
if errorlevel 1 (
    echo [提示] 自动设置失败，请手动打开：设置 - 蓝牙和其他设备 - 打印机和扫描仪 - 点击 Microsoft Print to PDF - 设为默认值。
) else (
    echo [成功] 已将 Microsoft Print to PDF 设为默认打印机！
)
pause
