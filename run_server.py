import importlib
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

REQUIRED = ["fastapi", "uvicorn", "pandas", "openpyxl", "cryptography", "multipart"]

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
    base = Path(__file__).resolve().parent
    print("=" * 62)
    print("  PMCS 多项目物料预留管控平台 (Windows 本地局域网服务)")
    print("=" * 62)
    missing = check_deps()
    if missing:
        print("[!] 缺少以下 Python 依赖包:", ", ".join(missing))
        print("[!] 请先双击运行「安装依赖.bat」，或在命令行执行:")
        print("    python -m pip install -r requirements.txt")
        sys.exit(1)

    print("  本机访问地址:  http://127.0.0.1:8000")
    for ip in get_lan_ips():
        print(f"  局域网地址:    http://{ip}:8000")
    print("  默认管理员:    admin / admin123")
    print("  示例设计师:    designer1 / 123456")
    print(f"  Excel监控目录: {base / 'data' / 'inbox'}")
    print("=" * 62)
    print("  服务正在启动，请保持此窗口开启（关闭窗口即停止服务）...")
    print()

    threading.Thread(target=open_browser_later, daemon=True).start()
    import uvicorn
    uvicorn.run("server.main:app", host="0.0.0.0", port=8000)
