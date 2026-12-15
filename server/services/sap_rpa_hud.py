"""
PMCS 纯 Win32 置顶悬浮状态窗（复用 DataRobot widget.py 架构，零 tkinter 依赖）
- WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
- 鼠标穿透、不抢占 SAP 键盘焦点、停靠在屏幕右侧中下方（避开 SAP 工具栏与状态栏）
- 支持全局热键 Ctrl+Shift+Q 一键停止当前 RPA 任务
"""
import sys
import threading

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HANDLE),
            ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
            ("lpszClassName", wt.LPCWSTR),
        ]

    class PAINTSTRUCT(ctypes.Structure):
        _fields_ = [
            ("hdc", wt.HDC), ("fErase", wt.BOOL), ("rcPaint", wt.RECT), ("fRestore", wt.BOOL),
            ("fIncUpdate", wt.BOOL), ("rgbReserved", ctypes.c_byte * 32),
        ]

    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
    user32.UnregisterClassW.restype = wt.BOOL
    user32.CreateWindowExW.argtypes = [
        wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
    ]
    user32.CreateWindowExW.restype = wt.HWND
    user32.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.COLORREF, wt.BYTE, wt.DWORD]
    user32.SetWindowRgn.argtypes = [wt.HWND, wt.HRGN, wt.BOOL]
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID]
    user32.InvalidateRect.argtypes = [wt.HWND, wt.LPVOID, wt.BOOL]
    user32.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
    user32.BeginPaint.restype = wt.HDC
    user32.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
    user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
    user32.DrawTextW.argtypes = [wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.RECT), wt.UINT]
    user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DestroyWindow.argtypes = [wt.HWND]
    user32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, wt.LPVOID, wt.UINT]
    user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
    user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
    gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
    gdi32.CreateRoundRectRgn.restype = wt.HRGN
    gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
    gdi32.CreateSolidBrush.restype = wt.HBRUSH
    gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    gdi32.SelectObject.restype = wt.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
    gdi32.Ellipse.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    gdi32.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
    gdi32.SetTextColor.argtypes = [wt.HDC, wt.COLORREF]
    gdi32.CreateFontW.restype = wt.HFONT
    gdi32.CreateFontW.argtypes = [ctypes.c_int] * 5 + [wt.DWORD] * 8 + [wt.LPCWSTR]
    gdi32.GetStockObject.restype = wt.HGDIOBJ
    kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wt.HMODULE

    WS_POPUP = 0x80000000
    EX = 0x00000008 | 0x00000080 | 0x00080000 | 0x00000020 | 0x08000000
    HWND_TOPMOST = wt.HWND(-1)
    SWP = 0x0001 | 0x0002 | 0x0010
    WM_PAINT, WM_TIMER, WM_CLOSE, WM_DESTROY, WM_HOTKEY = 0x000F, 0x0113, 0x0010, 0x0002, 0x0312
    MOD_CONTROL, MOD_SHIFT = 0x0002, 0x0004
    VK_Q = 0x51


def _rgb(r: int, g: int, b: int) -> int:
    return r | (g << 8) | (b << 16)


COLORS = {
    "run": _rgb(10, 132, 255),
    "ask": _rgb(255, 159, 10),
    "ok": _rgb(48, 209, 88),
    "bad": _rgb(255, 69, 58),
}


class FloatingHUD:
    """Windows 桌面置顶悬浮提示卡（非 Windows 环境自动静默空实现）"""

    def __init__(self, get_status, on_stop=None):
        self.get_status = get_status
        self.on_stop = on_stop
        self.hwnd = None
        self.rect = None
        self.scale = 1.0
        self.hotkey_ok = False
        self._last = None
        self._ready = threading.Event()

    def start(self):
        if not IS_WINDOWS:
            return self
        threading.Thread(target=self._run, daemon=True).start()
        self._ready.wait(3)
        return self

    def stop(self):
        if IS_WINDOWS and self.hwnd:
            try:
                user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
            self.hwnd = None

    def _place(self):
        try:
            scale = ctypes.windll.user32.GetDpiForSystem() / 96.0
        except Exception:
            scale = 1.0
        w, h = int(340 * scale), int(92 * scale)
        work = wt.RECT()
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0)
        x = work.right - w - int(16 * scale)
        y = work.top + int((work.bottom - work.top) * 0.62)
        self.scale = scale
        self.rect = (x, y, w, h)

    def _run(self):
        hinst = None
        cls_name = f"PMCSRpaStatusHUD_{id(self)}"
        registered = False
        try:
            self._place()
            hinst = kernel32.GetModuleHandleW(None)
            self._proc_ref = WNDPROC(self._proc)
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._proc_ref
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            registered = bool(user32.RegisterClassW(ctypes.byref(wc)))
            x, y, w, h = self.rect
            self.font = gdi32.CreateFontW(-int(13 * self.scale), 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
            self.font2 = gdi32.CreateFontW(-int(12 * self.scale), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
            self.hwnd = user32.CreateWindowExW(
                EX, cls_name, "PMCS SAP自动领料悬浮窗", WS_POPUP,
                x, y, w, h, None, None, hinst, None,
            )
            if not self.hwnd:
                return
            user32.SetLayeredWindowAttributes(self.hwnd, 0, 240, 0x2)
            r = int(24 * self.scale)
            user32.SetWindowRgn(self.hwnd, gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, r, r), True)
            user32.ShowWindow(self.hwnd, 4)
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP)
            user32.SetTimer(self.hwnd, 1, 500, None)
            if self.on_stop:
                self.hotkey_ok = bool(user32.RegisterHotKey(self.hwnd, 1, MOD_CONTROL | MOD_SHIFT, VK_Q))
        except Exception:
            self.hwnd = None
        finally:
            self._ready.set()
        try:
            if not self.hwnd:
                return
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            for f_attr in ("font", "font2"):
                fh = getattr(self, f_attr, None)
                if fh:
                    try:
                        gdi32.DeleteObject(fh)
                    except Exception:
                        pass
                    setattr(self, f_attr, None)
            if registered and hinst is not None:
                try:
                    user32.UnregisterClassW(cls_name, hinst)
                except Exception:
                    pass

    def _proc(self, hwnd, msg, wp, lp):
        if msg == WM_TIMER:
            try:
                st = self.get_status()
            except Exception:
                st = self._last
            if st != self._last:
                self._last = st
                user32.InvalidateRect(hwnd, None, True)
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP)
            return 0
        if msg == WM_PAINT:
            self._paint(hwnd)
            return 0
        if msg == WM_HOTKEY:
            if self.on_stop:
                try:
                    self.on_stop()
                except Exception:
                    pass
            user32.InvalidateRect(hwnd, None, True)
            return 0
        if msg == WM_CLOSE:
            if self.hotkey_ok:
                user32.UnregisterHotKey(hwnd, 1)
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def _paint(self, hwnd):
        ps = PAINTSTRUCT()
        hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
        _, _, w, h = self.rect
        s = self.scale
        bg = gdi32.CreateSolidBrush(_rgb(24, 28, 36))
        user32.FillRect(hdc, ctypes.byref(wt.RECT(0, 0, w, h)), bg)
        gdi32.DeleteObject(bg)
        kind, title, detail = self._last or ("run", "PMCS SAP 自动领料", "准备中...")
        dot = gdi32.CreateSolidBrush(COLORS.get(kind, COLORS["run"]))
        old = gdi32.SelectObject(hdc, dot)
        gdi32.SelectObject(hdc, gdi32.GetStockObject(8))
        d, line1 = int(9 * s), int(21 * s)
        gdi32.Ellipse(hdc, int(14 * s), line1 - d // 2, int(14 * s) + d, line1 + d // 2 + 1)
        gdi32.SelectObject(hdc, old)
        gdi32.DeleteObject(dot)
        gdi32.SetBkMode(hdc, 1)
        flags = 0x20 | 0x4 | 0x8000
        tx, right = int(31 * s), w - int(14 * s)
        gdi32.SelectObject(hdc, self.font)
        gdi32.SetTextColor(hdc, _rgb(245, 247, 250))
        r1 = wt.RECT(tx, int(8 * s), right, int(34 * s))
        user32.DrawTextW(hdc, title, -1, ctypes.byref(r1), flags)
        gdi32.SelectObject(hdc, self.font2)
        gdi32.SetTextColor(hdc, _rgb(255, 214, 10) if kind == "ask" else _rgb(174, 184, 198))
        r2 = wt.RECT(int(14 * s), int(35 * s), right, int(60 * s))
        user32.DrawTextW(hdc, detail, -1, ctypes.byref(r2), flags)
        hint = "按 Ctrl+Shift+Q 随时紧急停止" if self.hotkey_ok else "可在网页「SAP 自动监控」点击停止"
        gdi32.SetTextColor(hdc, _rgb(118, 128, 144))
        r3 = wt.RECT(int(14 * s), int(62 * s), right, h - int(6 * s))
        user32.DrawTextW(hdc, hint, -1, ctypes.byref(r3), flags)
        user32.EndPaint(hwnd, ctypes.byref(ps))
