import ctypes
import importlib
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

REQUIRED = ["fastapi", "uvicorn", "pandas", "openpyxl", "cryptography", "multipart"]


def disable_windows_quick_edit() -> bool:
    """禁用 Windows 控制台「快速编辑模式」，彻底根治误点黑框导致服务挂死失联的问题"""
    if os.name != "nt":
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        STD_INPUT_HANDLE = -10
        ENABLE_QUICK_EDIT_MODE = 0x0040
        ENABLE_INSERT_MODE = 0x0020
        ENABLE_EXTENDED_FLAGS = 0x0080
        h_stdin = kernel32.GetStdHandle(STD_INPUT_HANDLE)
        if not h_stdin or h_stdin == -1:
            return False
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(h_stdin, ctypes.byref(mode)):
            return False
        new_mode = (mode.value & ~(ENABLE_QUICK_EDIT_MODE | ENABLE_INSERT_MODE)) | ENABLE_EXTENDED_FLAGS
        return bool(kernel32.SetConsoleMode(h_stdin, new_mode))
    except Exception:
        return False


def check_deps():
    missing = []
    for mod in REQUIRED:
        try:
            importlib.import_module(mod)
        except Exception:
            missing.append("python-multipart" if mod == "multipart" else mod)
    return missing


def get_lan_ips():
    ips = []
    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


def open_browser_later():
    time.sleep(1.8)
    try:
        webbrowser.open("http://127.0.0.1:8000")
    except Exception:
        pass


if __name__ == "__main__":
    qe_off = disable_windows_quick_edit()
    base = Path(__file__).resolve().parent
    print("=" * 64)
    print("  PMCS 多项目物料预留管控平台 (Windows 长期稳定运行版)")
    print("=" * 64)
    missing = check_deps()
    if missing:
        print("[!] 缺少以下 Python 依赖包:", ", ".join(missing))
        print("[!] 请先双击运行「安装依赖.bat」，或在命令行执行:")
        print("    python -m pip install -r requirements.txt")
        sys.exit(1)

    print("  本机访问地址:   http://127.0.0.1:8000")
    for ip in get_lan_ips():
        print(f"  局域网地址:     http://{ip}:8000")
    print(f"  健康探针地址:   http://127.0.0.1:8000/api/health")
    print(f"  持久运行日志:   {base / 'data' / 'logs' / 'pmcs_server.log'}")
    print(f"  防误点防挂死:   {'已自动禁用控制台快速编辑模式' if qe_off else '非交互控制台'}")
    print("  事件循环引擎:   Windows SelectorEventLoop (已彻底规避 IOCP WinError 64)")
    print("  访问日志策略:   已关闭高频控制台刷屏(业务/异常日志持久落盘)")
    print("=" * 64)
    print("  服务正在启动，请保持此窗口开启（建议运行 04 脚本转为开机后台守护）...")
    print()

    threading.Thread(target=open_browser_later, daemon=True).start()
    import uvicorn
    uvicorn.run(
        "server.main:app",
        host="0.0.0.0",
        port=8000,
        loop="server.win_loop:make_selector_loop",
        use_colors=False,
        access_log=False,
        timeout_keep_alive=10,
        backlog=2048,
        limit_concurrency=250,
        timeout_graceful_shutdown=10,
    )
