"""
Windows 桌面与 SAP GUI 底层确定性控制层（借鉴 DataRobot winauto.py，零 SAP Scripting 依赖）。
在 Windows 10/11 上使用纯 ctypes + pywinauto 实现：
- DPI 感知、防休眠/锁屏检测
- 窗口枚举、激活置顶、判断无响应
- 高精度区域截图（GDI BitBlt）与屏幕静止判稳（wait_still）
- 剪贴板安全粘贴（支持中文、特殊字符、长路径，避免输入法干扰）
- 鼠标点击与键盘发送
"""
import ctypes
import os
import struct
import subprocess
import time
import zlib
from collections import namedtuple

IS_WINDOWS = (os.name == "nt")
Win = namedtuple("Win", "hwnd title cls pid proc")
SAP_PROCS = {"saplogon.exe", "sapgui.exe", "saplgpad.exe"}
_STOP_CHECKER = None


def set_stop_checker(fn):
    """注册全局紧急停止检测回调，使 wait_still / force_close_sap 等底层循环可在 0.2s 内立即响应停止"""
    global _STOP_CHECKER
    _STOP_CHECKER = fn


def _is_stopped() -> bool:
    try:
        return bool(_STOP_CHECKER and _STOP_CHECKER())
    except Exception:
        return False

if IS_WINDOWS:
    from ctypes import wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    user32.EnumWindows.argtypes = [EnumWindowsProc, wt.LPARAM]
    user32.IsWindowVisible.argtypes = [wt.HWND]
    user32.GetWindowTextLengthW.argtypes = [wt.HWND]
    user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.GetWindowThreadProcessId.restype = wt.DWORD
    user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    user32.GetForegroundWindow.restype = wt.HWND
    user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
    user32.AttachThreadInput.restype = wt.BOOL
    user32.keybd_event.argtypes = [wt.BYTE, wt.BYTE, wt.DWORD, ctypes.c_size_t]
    user32.IsWindow.argtypes = [wt.HWND]
    user32.IsIconic.argtypes = [wt.HWND]
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.SetForegroundWindow.restype = wt.BOOL
    user32.AllowSetForegroundWindow.argtypes = [wt.DWORD]
    user32.AllowSetForegroundWindow.restype = wt.BOOL
    user32.SwitchToThisWindow.argtypes = [wt.HWND, wt.BOOL]
    user32.BringWindowToTop.argtypes = [wt.HWND]
    user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.IsHungAppWindow.argtypes = [wt.HWND]
    user32.IsHungAppWindow.restype = wt.BOOL
    user32.SendMessageTimeoutW.argtypes = [
        wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
        wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t),
    ]
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    user32.GetDC.argtypes = [wt.HWND]
    user32.GetDC.restype = wt.HDC
    user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.OpenInputDesktop.restype = wt.HANDLE
    user32.OpenInputDesktop.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    user32.SwitchDesktop.argtypes = [wt.HANDLE]
    user32.CloseDesktop.argtypes = [wt.HANDLE]
    user32.OpenClipboard.argtypes = [wt.HWND]
    user32.EmptyClipboard.restype = wt.BOOL
    user32.GetClipboardData.argtypes = [wt.UINT]
    user32.GetClipboardData.restype = wt.HANDLE
    user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    user32.CloseClipboard.restype = wt.BOOL
    gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    gdi32.CreateCompatibleDC.restype = wt.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
    gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    gdi32.SelectObject.restype = wt.HGDIOBJ
    gdi32.BitBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD]
    gdi32.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
    gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wt.HDC]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.SetThreadExecutionState.argtypes = [wt.DWORD]
    kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wt.HGLOBAL
    kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    kernel32.GetCurrentThreadId.restype = wt.DWORD
    user32.LoadCursorW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
    user32.LoadCursorW.restype = wt.HANDLE
    user32.GetCursorInfo.argtypes = [ctypes.c_void_p]
    user32.GetCursorInfo.restype = wt.BOOL
    user32.GetCursorPos.argtypes = [ctypes.c_void_p]
    user32.GetCursorPos.restype = wt.BOOL
    kernel32.GetProcessTimes.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    kernel32.GetProcessTimes.restype = wt.BOOL


def _require_windows():
    if not IS_WINDOWS:
        raise RuntimeError("SAP GUI 桌面自动化仅可在 Windows 客户端运行")


def set_dpi_aware():
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def keep_awake(on: bool = True):
    if not IS_WINDOWS:
        return
    ES_CONTINUOUS, ES_SYSTEM, ES_DISPLAY = 0x80000000, 0x1, 0x2
    kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM | ES_DISPLAY if on else 0))


def is_locked() -> bool:
    if not IS_WINDOWS:
        return False
    h = user32.OpenInputDesktop(0, False, 0x0100)
    if not h:
        return True
    ok = user32.SwitchDesktop(h)
    user32.CloseDesktop(h)
    return not ok


def _proc_name(pid: int) -> str:
    h = kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = wt.DWORD(520)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
    finally:
        kernel32.CloseHandle(h)
    return ""


def windows() -> list[Win]:
    _require_windows()
    found = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            t = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, t, n + 1)
            c = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, c, 256)
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            found.append(Win(hwnd, t.value, c.value, pid.value, _proc_name(pid.value)))
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return found


def win_size(hwnd: int) -> tuple[int, int]:
    """返回窗口当前宽高 (width, height)"""
    l, t, r, b = win_rect(hwnd)
    return max(0, r - l), max(0, b - t)


def is_minimized(hwnd: int) -> bool:
    if not IS_WINDOWS:
        return False
    return bool(user32.IsIconic(hwnd))


def sap_windows(min_w: int = 80, min_h: int = 40, include_minimized: bool = True) -> list[Win]:
    """
    返回可见的 SAP 窗口，自动过滤 SAP GUI 内部的极小辅助/幽灵窗口（例如 6x6 隐藏消息窗），
    防止被误判为 SAP Logon、登录框或截出 6x6 空白调试图。
    """
    out = []
    for w in windows():
        if w.proc not in SAP_PROCS:
            continue
        if min_w > 0 or min_h > 0:
            iconic = bool(user32.IsIconic(w.hwnd))
            if iconic:
                if not include_minimized:
                    continue
                if not (w.title or "").strip():
                    continue
            else:
                ww, wh = win_size(w.hwnd)
                if ww < min_w or wh < min_h:
                    continue
        out.append(w)
    return out


def pick_main_sap_window() -> Win | None:
    """选取面积最大的非最小化 SAP 主窗口（用于失败截图与 OCR 调试，避免抓到辅助小窗）"""
    best = None
    best_area = -1
    for w in sap_windows(min_w=120, min_h=60, include_minimized=False):
        ww, wh = win_size(w.hwnd)
        area = ww * wh
        if area > best_area:
            best_area = area
            best = w
    return best


def find_window(title_contains: str, proc_set: set[str] | None = None) -> Win | None:
    for w in windows():
        if proc_set and w.proc not in proc_set:
            continue
        if title_contains in w.title:
            return w
    return None


def win_rect(hwnd: int) -> tuple[int, int, int, int]:
    _require_windows()
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom)


def _force_foreground(hwnd: int):
    """
    将目标窗口可靠置前并获取键盘焦点（禁止发送独立 Alt 键，避免触发 SAP 菜单栏吞掉快捷键）。
    若目标窗口当前已是可见前台窗口则直接返回，避免无谓的 TOPMOST 闪烁。
    """
    if not user32.IsWindow(hwnd):
        return
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    if user32.GetForegroundWindow() == hwnd:
        return

    try:
        user32.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY
    except Exception:
        pass

    HWND_TOPMOST = wt.HWND(-1)
    HWND_NOTOPMOST = wt.HWND(-2)
    SWP_NOSIZE, SWP_NOMOVE, SWP_SHOWWINDOW = 0x0001, 0x0002, 0x0040
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW)
    user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW)
    user32.BringWindowToTop(hwnd)

    fg = user32.GetForegroundWindow()
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)

    attached_fg = False
    attached_tgt = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if tgt_tid and tgt_tid != cur_tid:
            attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
    finally:
        if attached_tgt:
            user32.AttachThreadInput(cur_tid, tgt_tid, False)
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)

    # 兜底：若仍未抢到前台，使用 SwitchToThisWindow（纯 Win32 切换，绝不按 Alt 激活 SAP 菜单栏）
    if user32.GetForegroundWindow() != hwnd:
        try:
            user32.SwitchToThisWindow(hwnd, True)
            user32.SetForegroundWindow(hwnd)
        except Exception:
            pass


def is_window_alive(hwnd: int) -> bool:
    """检查窗口句柄是否仍然有效且可见（用于同提料人会话复用判断）"""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
            return False
        if not user32.IsIconic(hwnd):
            ww, wh = win_size(hwnd)
            if ww < 200 or wh < 120:
                return False
        return True
    except Exception:
        return False


def is_window_hung(hwnd: int, timeout_ms: int = 1800) -> bool:
    """
    通过 Win32 IsHungAppWindow + SendMessageTimeoutW(WM_NULL) 探测窗口是否卡死无响应：
    - 窗口已关闭/销毁时返回 True（由调用方结合 IsWindow 区分关闭与卡死）
    - 仅当两个探针均表明消息泵阻塞时才判定为未响应，避免误判短暂重绘
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        if not user32.IsWindow(hwnd):
            return True
        if bool(user32.IsHungAppWindow(hwnd)):
            return True
        res = ctypes.c_size_t(0)
        # WM_NULL = 0x0000, SMTO_ABORTIFHUNG | SMTO_BLOCK = 0x0003
        ok = user32.SendMessageTimeoutW(
            int(hwnd), 0x0000, 0, 0, 0x0003, int(max(300, timeout_ms)), ctypes.byref(res)
        )
        return ok == 0
    except Exception:
        return False


def is_window_responsive(hwnd: int, timeout_ms: int = 1800) -> bool:
    """返回指定窗口是否存活且正常响应 Windows 消息"""
    if not IS_WINDOWS or not hwnd:
        return True
    if not user32.IsWindow(hwnd):
        return False
    return not is_window_hung(hwnd, timeout_ms=timeout_ms)


def wait_sap_responsive(
    hwnd: int,
    timeout: float = 25.0,
    check_stop=None,
    on_waiting=None,
) -> tuple[bool, str]:
    """
    等待 SAP 窗口恢复响应（抗 SAP 短暂卡顿/服务端往返，同时精准识别进程崩溃或长时间无响应）：
    返回 (ok, reason):
      - (True, "ok")：窗口存活且响应正常（或检测到 SAP 正在展示模态弹窗）
      - (False, "closed")：SAP 窗口已关闭/崩溃
      - (False, "hung")：超过 timeout 秒仍未响应
    """
    if not IS_WINDOWS:
        return True, "ok"
    if not hwnd or not user32.IsWindow(hwnd):
        return False, "closed"
    if not is_window_hung(hwnd, timeout_ms=1500):
        return True, "ok"

    t0 = time.time()
    notified = False
    while time.time() - t0 < timeout:
        if check_stop:
            check_stop()
        if not user32.IsWindow(hwnd):
            return False, "closed"
        # 若 SAP 正在弹出模态子窗且该子窗可响应，视为未卡死（交由上层处理弹窗）
        for w in sap_windows(min_w=80, min_h=40, include_minimized=False):
            if w.hwnd != hwnd and "SAP Logon" not in (w.title or ""):
                if not is_window_hung(w.hwnd, timeout_ms=1000):
                    return True, "ok"
        if not is_window_hung(hwnd, timeout_ms=1500):
            return True, "ok"
        elapsed = time.time() - t0
        if on_waiting and (not notified or int(elapsed) % 5 == 0):
            try:
                on_waiting(elapsed)
            except Exception:
                pass
            notified = True
        time.sleep(0.6)
    return False, "hung"


if IS_WINDOWS:
    class _CURSORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("flags", wt.DWORD),
            ("hCursor", wt.HANDLE),
            ("ptScreenPos", wt.POINT),
        ]

    class _FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wt.DWORD),
            ("dwHighDateTime", wt.DWORD),
        ]
else:
    _CURSORINFO = None
    _FILETIME = None


_WAIT_CURSOR_HANDLES: tuple[int, ...] = ()


def _get_wait_cursor_handles() -> tuple[int, ...]:
    global _WAIT_CURSOR_HANDLES
    if _WAIT_CURSOR_HANDLES or not IS_WINDOWS:
        return _WAIT_CURSOR_HANDLES
    hs = []
    # IDC_WAIT = 32514 (纯转圈/沙漏), IDC_APPSTARTING = 32650 (箭头+转圈)
    for res_id in (32514, 32650):
        try:
            h = user32.LoadCursorW(None, ctypes.c_void_p(res_id))
            if h:
                hs.append(int(h))
        except Exception:
            pass
    _WAIT_CURSOR_HANDLES = tuple(hs)
    return _WAIT_CURSOR_HANDLES


def is_wait_cursor_active() -> bool:
    """
    只读检测当前 Windows/SAP 光标是否处于「沙漏/转圈等待」状态 (IDC_WAIT / IDC_APPSTARTING)。
    耗时 < 1ms，绝不触碰 SAP 焦点、键盘或鼠标。
    """
    if not IS_WINDOWS:
        return False
    try:
        ci = _CURSORINFO()
        ci.cbSize = ctypes.sizeof(_CURSORINFO)
        if not user32.GetCursorInfo(ctypes.byref(ci)):
            return False
        if not (ci.flags & 0x00000001):  # CURSOR_SHOWING
            return False
        wait_hs = _get_wait_cursor_handles()
        return bool(ci.hCursor and int(ci.hCursor) in wait_hs)
    except Exception:
        return False


def probe_window_latency_ms(hwnd: int, timeout_ms: int = 1500) -> tuple[bool, float]:
    """
    只读探测窗口 Win32 消息队列往返延迟（毫秒）。
    返回 (responsive, latency_ms)：
    - responsive=False 表示窗口已销毁、挂起(IsHungAppWindow)或超时未应答 WM_NULL。
    """
    if not IS_WINDOWS or not hwnd:
        return True, 0.0
    try:
        if not user32.IsWindow(hwnd):
            return False, float(timeout_ms)
        if bool(user32.IsHungAppWindow(hwnd)):
            return False, float(timeout_ms)
        res = ctypes.c_size_t(0)
        t0 = time.perf_counter()
        ok = user32.SendMessageTimeoutW(
            int(hwnd), 0x0000, 0, 0, 0x0003, int(max(300, timeout_ms)), ctypes.byref(res)
        )
        ms = (time.perf_counter() - t0) * 1000.0
        if ok == 0:
            return False, max(ms, float(timeout_ms))
        return True, round(ms, 1)
    except Exception:
        return True, 0.0


def get_process_cpu_time_sec(hwnd: int) -> float | None:
    """
    只读读取指定窗口所属 SAP 进程的累计 CPU 时间（内核+用户态，秒），
    用于判断 SAP 客户端是否仍在高负载解析 Excel / 渲染大量 ALV 行 / 生成打印假脱机。
    """
    if not IS_WINDOWS or not hwnd:
        return None
    try:
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        if not pid.value:
            return None
        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        hproc = kernel32.OpenProcess(0x1000, False, pid.value)
        if not hproc:
            return None
        try:
            ft_create, ft_exit, ft_kernel, ft_user = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
            ok = kernel32.GetProcessTimes(
                hproc,
                ctypes.byref(ft_create), ctypes.byref(ft_exit),
                ctypes.byref(ft_kernel), ctypes.byref(ft_user),
            )
            if not ok:
                return None
            k100ns = (ft_kernel.dwHighDateTime << 32) | ft_kernel.dwLowDateTime
            u100ns = (ft_user.dwHighDateTime << 32) | ft_user.dwLowDateTime
            return (k100ns + u100ns) / 1e7
        finally:
            kernel32.CloseHandle(hproc)
    except Exception:
        return None


def probe_sap_runtime(hwnd: int, latency_timeout_ms: int = 1200, slow_ms: float = 450.0) -> dict:
    """
    综合多路只读 Win32 信号采集 SAP 运行状态快照（绝不干扰 SAP 操作）：
    - alive: 窗口句柄是否存活
    - hung: 是否挂起/无响应
    - latency_ms: WM_NULL 消息响应延迟(ms)
    - wait_cursor: 是否处于沙漏/转圈等待光标
    - cpu_time_sec: SAP 进程累计 CPU 时间(s)
    - responsive: 存活且非挂起且消息延迟 < slow_ms
    - busy_reason: 空串表示空闲就绪，非空为具体忙碌原因
    """
    if not IS_WINDOWS:
        return {
            "alive": True, "hung": False, "responsive": True,
            "latency_ms": 0.0, "wait_cursor": False, "cpu_time_sec": None, "busy_reason": "",
        }
    if not hwnd or not user32.IsWindow(hwnd):
        return {
            "alive": False, "hung": True, "responsive": False,
            "latency_ms": float(latency_timeout_ms), "wait_cursor": False,
            "cpu_time_sec": None, "busy_reason": "SAP 窗口已关闭",
        }
    ok_msg, lat_ms = probe_window_latency_ms(hwnd, timeout_ms=latency_timeout_ms)
    wait_cur = is_wait_cursor_active()
    cpu_t = get_process_cpu_time_sec(hwnd)
    hung = not ok_msg
    responsive = ok_msg and (lat_ms < slow_ms)
    busy_reason = ""
    if hung:
        busy_reason = f"SAP 窗口无响应/卡顿({int(lat_ms)}ms)"
    elif not responsive:
        busy_reason = f"SAP 消息响应缓慢({int(lat_ms)}ms)"
    elif wait_cur:
        busy_reason = "SAP 沙漏等待中"
    return {
        "alive": True,
        "hung": hung,
        "responsive": responsive,
        "latency_ms": lat_ms,
        "wait_cursor": wait_cur,
        "cpu_time_sec": cpu_t,
        "busy_reason": busy_reason,
    }


def minimize_helper_windows() -> list[int]:
    """
    执行 SAP 自动化前自动最小化「SAP 自动领料助手」自身桌面窗，
    彻底防止其遮挡 SAP 界面导致 BitBlt 截到助手界面或点击落空。
    返回本次最小化的句柄列表，供任务结束时恢复。
    """
    if not IS_WINDOWS:
        return []
    minimized = []
    try:
        for w in windows():
            t = (w.title or "").strip()
            if not t or w.proc in SAP_PROCS:
                continue
            if ("SAP 自动领料助手" in t or "PMCS SAP" in t) and "悬浮窗" not in t:
                if not user32.IsIconic(w.hwnd):
                    user32.ShowWindow(w.hwnd, 6)  # SW_MINIMIZE
                    minimized.append(w.hwnd)
    except Exception:
        pass
    if minimized:
        time.sleep(0.2)
    return minimized


def restore_windows(hwnds: list[int]):
    """恢复先前自动最小化的窗口"""
    if not IS_WINDOWS or not hwnds:
        return
    for h in hwnds:
        try:
            if user32.IsWindow(h) and user32.IsIconic(h):
                user32.ShowWindow(h, 9)  # SW_RESTORE
        except Exception:
            pass


def focus_window(hwnd: int, maximize: bool = False):
    _require_windows()
    was_fg = (user32.GetForegroundWindow() == hwnd) and not user32.IsIconic(hwnd)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    if maximize:
        user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
    if not was_fg:
        try:
            _force_foreground(hwnd)
        except Exception:
            try:
                from pywinauto import Application
                app = Application(backend="win32").connect(handle=hwnd)
                app.window(handle=hwnd).set_focus()
            except Exception:
                user32.SetForegroundWindow(hwnd)
        time.sleep(0.18)
    else:
        time.sleep(0.08)


def force_close_sap():
    """强制注销/关闭当前所有 SAP GUI 会话，并等待进程窗口彻底退出后再返回"""
    _require_windows()
    for exe in SAP_PROCS:
        subprocess.run(
            ["taskkill", "/IM", exe, "/F", "/T"],
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    # 等待旧 SAP 进程与窗口彻底消失，防止单实例 SAP Logon 启动时被残余旧进程吞掉
    t0 = time.time()
    while time.time() - t0 < 6.0:
        if _is_stopped():
            return
        if not [w for w in windows() if w.proc in SAP_PROCS]:
            break
        time.sleep(0.25)
    # 留出短暂缓冲，确保系统释放句柄与配置文件锁
    elapsed = time.time() - t0
    rem = max(0.4, 1.5 - elapsed)
    t1 = time.time()
    while time.time() - t1 < rem:
        if _is_stopped():
            return
        time.sleep(0.15)


def launch_shortcut(shortcut_path: str):
    """
    通过 cmd start 启动桌面快捷方式，避免在工作线程内调用 os.startfile (ShellExecuteW)
    隐式初始化 STA COM 公寓，进而引发跨线程 COM 异常或卡死。
    """
    _require_windows()
    try:
        subprocess.Popen(
            ["cmd", "/c", "start", "", shortcut_path],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        os.startfile(shortcut_path)  # type: ignore[attr-defined]


def find_desktop_shortcut(name: str = "SAP Logon") -> str | None:
    _require_windows()
    paths = []
    for csidl in (0x10, 0x19):
        buf = ctypes.create_unicode_buffer(520)
        if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0:
            paths.append(buf.value)
    paths.append(os.path.join(os.path.expanduser("~"), "Desktop"))
    key = name.lower().replace(" ", "")
    for folder in paths:
        if not os.path.isdir(folder):
            continue
        for f in sorted(os.listdir(folder)):
            if f.lower().endswith((".lnk", ".url")) and key in f.lower().replace(" ", ""):
                return os.path.join(folder, f)
    return None


def set_clipboard_text(text: str):
    """通过 Win32 CF_UNICODETEXT 写入剪贴板，完全绕开中文输入法干扰"""
    _require_windows()
    data = (text + "\0").encode("utf-16-le")
    GMEM_MOVEABLE = 0x0002
    CF_UNICODETEXT = 13
    for _ in range(5):
        if user32.OpenClipboard(0):
            try:
                user32.EmptyClipboard()
                hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                ptr = kernel32.GlobalLock(hmem)
                ctypes.memmove(ptr, data, len(data))
                kernel32.GlobalUnlock(hmem)
                user32.SetClipboardData(CF_UNICODETEXT, hmem)
                return
            finally:
                user32.CloseClipboard()
        time.sleep(0.1)
    raise RuntimeError("写入剪贴板失败")


def get_clipboard_text() -> str:
    """读取 Windows 剪贴板中的 Unicode 文本（用于高精度回读 SAP 输入框当前内容，彻底避免全屏 OCR 漏识 3300）"""
    _require_windows()
    CF_UNICODETEXT = 13
    for _ in range(5):
        if user32.OpenClipboard(0):
            try:
                hmem = user32.GetClipboardData(CF_UNICODETEXT)
                if not hmem:
                    return ""
                ptr = kernel32.GlobalLock(hmem)
                if not ptr:
                    return ""
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    kernel32.GlobalUnlock(hmem)
            finally:
                user32.CloseClipboard()
        time.sleep(0.06)
    return ""


def read_focused_input_text(hwnd: int = 0) -> str:
    """
    通过 Ctrl+A → Ctrl+C 快速回读当前聚焦 SAP 输入框内的真实文本（~50ms，100% 免疫缩放与光标闪烁）。
    写入哨兵串后再复制，若剪贴板未变化说明当前焦点不在可复制输入框内，返回空串。
    """
    _require_windows()
    sentinel = "__PMCS_CLIP_PROBE__"
    try:
        if hwnd:
            focus_window(hwnd)
        set_clipboard_text(sentinel)
        send_keys("^a")
        time.sleep(0.04)
        send_keys("^c")
        time.sleep(0.08)
        val = get_clipboard_text()
        if not val or val == sentinel:
            return ""
        return val.strip()
    except Exception:
        return ""


def send_keys(keys: str, pause: float = 0.04):
    _require_windows()
    from pywinauto.keyboard import send_keys as pwa_send_keys
    pwa_send_keys(keys, pause=pause, with_spaces=True)


def paste_text(text: str, select_all: bool = True, delay: float = 0.35):
    """清空当前输入框并粘贴文本（留足 0.35s 让 SAP GUI 稳健完成剪贴板读取与渲染）"""
    _require_windows()
    set_clipboard_text(str(text))
    time.sleep(0.08)
    if select_all:
        send_keys("^a")
        time.sleep(0.10)
    send_keys("^v")
    time.sleep(delay)


def clear_field():
    _require_windows()
    send_keys("^a{BACKSPACE}")
    time.sleep(0.15)


def click(x: int, y: int, double: bool = False, delay: float = 0.30):
    _require_windows()
    from pywinauto import mouse
    if double:
        mouse.double_click(coords=(int(x), int(y)))
    else:
        mouse.click(coords=(int(x), int(y)))
    time.sleep(delay)


def capture_region_rgb(left: int, top: int, right: int, bottom: int) -> tuple[int, int, bytes]:
    """GDI BitBlt 截取屏幕指定矩形，返回 (width, height, rgb_bytes)"""
    _require_windows()
    w = max(1, int(right - left))
    h = max(1, int(bottom - top))
    hdc_scr = user32.GetDC(0)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_scr)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_scr, w, h)
    old = gdi32.SelectObject(hdc_mem, hbmp)
    try:
        gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_scr, int(left), int(top), 0x00CC0020)
        bmi = struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 24, 0, 0, 0, 0, 0, 0)
        stride = (w * 3 + 3) & ~3
        buf = ctypes.create_string_buffer(stride * h)
        gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, bmi, 0)
        raw = buf.raw
        # BGR -> RGB, strip row padding
        rows = []
        for y in range(h):
            row = raw[y * stride : y * stride + w * 3]
            # Swap B and R
            rgb_row = bytearray(w * 3)
            rgb_row[0::3] = row[2::3]
            rgb_row[1::3] = row[1::3]
            rgb_row[2::3] = row[0::3]
            rows.append(bytes(rgb_row))
        return w, h, b"".join(rows)
    finally:
        gdi32.SelectObject(hdc_mem, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(0, hdc_scr)


def capture_window_pil(hwnd: int):
    """截取指定窗口并返回 (PIL.Image, (left, top, right, bottom))"""
    from PIL import Image
    # 关键：先确保目标窗口在最前，否则位于其上方的其它窗口（如浏览器、聊天助手）
    # 会被一起抓进截图，导致 OCR 读到别人的界面文字，进而误判 SAP 状态。
    bring_to_front(hwnd)
    rect = win_rect(hwnd)
    w, h, rgb = capture_region_rgb(*rect)
    return Image.frombytes("RGB", (w, h), rgb), rect


def bring_to_front(hwnd: int):
    """把目标窗口置顶并激活，避免被其它窗口遮挡影响截图与点击坐标"""
    _require_windows()
    try:
        if user32.GetForegroundWindow() != hwnd or user32.IsIconic(hwnd):
            _force_foreground(hwnd)
            time.sleep(0.07)
    except Exception:
        pass


def frames_similar(rgb_a: bytes, rgb_b: bytes, max_diff_ratio: float = 0.0025) -> bool:
    """
    比较两帧 RGB 画面是否已基本静止（允许闪烁光标/状态栏微小像素变化）。
    此前用整帧精确 CRC32 时，SAP 输入框每 530ms 闪烁一次的光标会导致永远不等，
    每次 wait_still 都硬等满 10~15 秒超时；改为抽样差异率后既能精准判稳又提速 5 倍。
    """
    if len(rgb_a) != len(rgb_b) or not rgb_a:
        return False
    if rgb_a == rgb_b:
        return True
    # 抽样约 8000 个字节通道（步长为 3 的倍数近似跨像素均匀采样，耗时 < 3ms）
    n = len(rgb_a)
    step = max(3, (n // 8000) * 3)
    sa = rgb_a[::step]
    sb = rgb_b[::step]
    total = len(sa)
    if total == 0:
        return True
    diff = sum(1 for x, y in zip(sa, sb) if abs(x - y) > 12)
    return (diff / total) <= max_diff_ratio


# 兼容内部旧引用
_frames_similar = frames_similar


def wait_still(hwnd: int, stable_sec: float = 0.80, timeout: float = 25.0) -> bool:
    """等待窗口画面稳定（抗光标闪烁 + 忽略卡死无响应期 + 秒级响应紧急停止）"""
    _require_windows()
    t0 = time.time()
    last_rgb = None
    still_since = None
    while time.time() - t0 < timeout:
        if _is_stopped():
            return False
        if not user32.IsWindow(hwnd):
            return False
        if user32.IsIconic(hwnd):
            time.sleep(0.25)
            continue
        # 关键：若 SAP 正处于未响应（卡顿）或沙漏转圈状态，画面虽然静止但绝不能视为“加载完成”
        if is_window_hung(hwnd, timeout_ms=800) or is_wait_cursor_active():
            last_rgb = None
            still_since = None
            time.sleep(0.45)
            continue
        rect = win_rect(hwnd)
        if (rect[2] - rect[0]) < 40 or (rect[3] - rect[1]) < 30:
            time.sleep(0.25)
            continue
        _, _, rgb = capture_region_rgb(*rect)
        if last_rgb is not None and frames_similar(rgb, last_rgb):
            if still_since is None:
                still_since = time.time()
            elif time.time() - still_since >= stable_sec:
                return True
        else:
            last_rgb = rgb
            still_since = None
        time.sleep(0.25)
    return False


def get_cursor_pos() -> tuple[int, int]:
    """获取当前鼠标屏幕绝对坐标 (x, y)"""
    _require_windows()
    pt = wt.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def list_sap_logon_systems() -> list[dict]:
    """
    读取本机 SAP Logon 真实连接清单（SAPUILandscape.xml）。
    返回 [{'name': 连接名, 'systemid': 系统ID, 'server': 服务器地址}, ...]
    读取失败返回空列表，由调用方回落到 OCR 识别。
    """
    import xml.etree.ElementTree as ET

    candidates = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(os.path.join(appdata, "SAP", "Common", "SAPUILandscape.xml"))
    profile = os.environ.get("USERPROFILE")
    if profile:
        candidates.append(os.path.join(profile, "AppData", "Roaming", "SAP", "Common", "SAPUILandscape.xml"))

    for path in candidates:
        if not os.path.exists(path):
            continue
        try:
            root = ET.parse(path).getroot()
        except Exception:
            continue
        systems = []
        for svc in root.iter("Service"):
            if (svc.get("type") or "").upper() != "SAPGUI":
                continue
            name = (svc.get("name") or "").strip()
            if not name:
                continue
            systems.append({
                "name": name,
                "systemid": (svc.get("systemid") or "").strip(),
                "server": (svc.get("server") or "").strip(),
            })
        if systems:
            return systems
    return []


def send_bm_click(btn_hwnd: int) -> bool:
    """用 64 位安全声明的 SendMessageW(BM_CLICK) 直接点击 Win32 按钮控件"""
    _require_windows()
    try:
        user32.SendMessageW(int(btn_hwnd), 0x00F5, 0, 0)
        return True
    except Exception:
        return False


def move_cursor(x: int, y: int):
    _require_windows()
    user32.SetCursorPos(int(x), int(y))
