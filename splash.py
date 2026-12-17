# -*- coding: utf-8 -*-
"""P3 冷启动态：纯 ctypes Win32 tool-window，Qt 导入前给出即时反馈。

Qt/PySide6 首次导入约 6.6 秒（DLL 加载），期间没有窗口，双击启动器后
用户会以为没反应。本模块在导入 Qt 之前用 Win32 API 画一个小提示窗：
  · 工具窗不进任务栏；正常启动申请前台交接给主窗，诊断时不激活；
  · 自注册窗口类 + WM_PAINT 自绘：不依赖 Qt / tkinter / 第三方包；
  · 不创建控制台、不监听端口、不联网；
  · 任何异常一律 fail-open（返回 False），绝不阻断客户端启动。

生命周期：show() -> (Qt 导入 / QApplication 构造) -> close()，close() 后
HWND 立即销毁，因此正常窗口出现后仍是「任务栏单窗口」。
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

TITLE = "微博群聊本地归档 · 正在启动"
CLASS_NAME = "WeiboChatArchiveSplash"
LINE1 = "正在启动客户端…"
LINE2 = "首次加载界面组件可能需要数秒"

WM_PAINT = 0x000F
PM_REMOVE = 0x0001
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                             ctypes.c_size_t, ctypes.c_ssize_t)


class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", wintypes.HDC), ("fErase", wintypes.BOOL),
                ("rcPaint", RECT), ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", ctypes.c_byte * 32)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON), ("hCursor", wintypes.HICON),  # 同为句柄类型
                ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]


def _dlls():
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    g32 = ctypes.WinDLL("gdi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                  ctypes.c_size_t, ctypes.c_ssize_t]
    u32.DefWindowProcW.restype = LRESULT
    u32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    u32.RegisterClassExW.restype = wintypes.ATOM
    u32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                   wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                   wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    u32.CreateWindowExW.restype = wintypes.HWND
    u32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int,
                              ctypes.POINTER(RECT), wintypes.UINT]
    u32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(RECT), wintypes.HBRUSH]
    u32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
    u32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
    u32.BeginPaint.restype = wintypes.HDC
    u32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
    u32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                 wintypes.UINT, wintypes.UINT, wintypes.UINT]
    u32.DestroyWindow.argtypes = [wintypes.HWND]
    u32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    g32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
    g32.CreateSolidBrush.restype = wintypes.HBRUSH
    g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
    g32.SetTextColor.argtypes = [wintypes.HDC, wintypes.DWORD]
    g32.SetTextColor.restype = wintypes.DWORD
    g32.GetStockObject.argtypes = [ctypes.c_int]
    g32.GetStockObject.restype = wintypes.HGDIOBJ
    g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g32.SelectObject.restype = wintypes.HGDIOBJ
    k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    k32.GetModuleHandleW.restype = wintypes.HINSTANCE
    return u32, g32, k32


class StartupSplash:
    def __init__(self, width: int = 360, height: int = 132):
        self.width, self.height = width, height
        self.hwnd = None
        self.shown_at = None
        self.closed_at = None
        self._cb = None          # ctypes 回调必须保活到窗口销毁
        self._dll = None
        self._hinst = None

    def show(self, *, activate: bool = False) -> bool:
        """画启动态；失败返回 False，调用方继续正常启动。"""
        if sys.platform != "win32":
            return False
        try:
            u32, g32, k32 = _dlls()
            self._dll, self._hinst = (u32, g32, k32), k32.GetModuleHandleW(None)

            def wndproc(hwnd, msg, wparam, lparam):
                try:
                    if msg == WM_PAINT:
                        self._paint(hwnd, u32, g32)
                        return 0
                except Exception:  # noqa: BLE001 - 回调里不能抛异常
                    pass
                return u32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._cb = WNDPROC(wndproc)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.style = 0x0003  # CS_HREDRAW | CS_VREDRAW
            wc.lpfnWndProc = self._cb
            wc.hInstance = self._hinst
            wc.hbrBackground = g32.GetStockObject(0)  # WHITE_BRUSH
            wc.lpszClassName = CLASS_NAME
            u32.RegisterClassExW(ctypes.byref(wc))

            sw, sh = u32.GetSystemMetrics(0), u32.GetSystemMetrics(1)
            x, y = (sw - self.width) // 2, (sh - self.height) // 2
            # 用户启动时让首窗及时申请前台；诊断窗口保持不激活。
            style = 0x00000080 | (0 if activate else 0x00000008 | 0x08000000)
            self.hwnd = u32.CreateWindowExW(
                style,
                CLASS_NAME, TITLE, 0x80000000 | 0x10000000,
                x, y, self.width, self.height, None, None, self._hinst, None)
            if not self.hwnd:
                return False
            u32.ShowWindow(self.hwnd, 5 if activate else 4)
            if activate:
                u32.SetForegroundWindow(ctypes.c_void_p(self.hwnd))
            u32.UpdateWindow(self.hwnd)
            self._pump(u32)
            self.shown_at = time.perf_counter()
            return True
        except Exception:  # noqa: BLE001
            self.hwnd = None
            return False

    def _pump(self, u32):
        m = wintypes.MSG()
        for _ in range(16):
            if not u32.PeekMessageW(ctypes.byref(m), None, 0, 0, PM_REMOVE):
                break
            u32.TranslateMessage(ctypes.byref(m))
            u32.DispatchMessageW(ctypes.byref(m))

    def _paint(self, hwnd, u32, g32):
        ps = PAINTSTRUCT()
        hdc = u32.BeginPaint(hwnd, ctypes.byref(ps))
        r = RECT()
        u32.GetClientRect(hwnd, ctypes.byref(r))
        brush = g32.CreateSolidBrush(0x00FDFDFD)
        u32.FillRect(hdc, ctypes.byref(r), brush)
        g32.DeleteObject(brush)
        g32.SetBkMode(hdc, 1)  # TRANSPARENT
        font = g32.GetStockObject(17)  # DEFAULT_GUI_FONT
        g32.SelectObject(hdc, font)
        # 品牌橙点缀：左侧色条
        bar = RECT(r.left, r.top, r.left + 5, r.bottom)
        accent = g32.CreateSolidBrush(0x001C72F2)  # COLORREF = 0x00BBGGRR -> #F2731C
        u32.FillRect(hdc, ctypes.byref(bar), accent)
        g32.DeleteObject(accent)
        g32.SetTextColor(hdc, 0x002A2F3A)
        top = RECT(r.left + 12, r.top + 30, r.right - 12, r.top + 62)
        u32.DrawTextW(hdc, LINE1, -1, ctypes.byref(top), 0x25)  # CENTER|VCENTER|SINGLELINE
        g32.SetTextColor(hdc, 0x008A8F99)
        bottom = RECT(r.left + 12, r.top + 62, r.right - 12, r.top + 96)
        u32.DrawTextW(hdc, LINE2, -1, ctypes.byref(bottom), 0x25)
        u32.EndPaint(hwnd, ctypes.byref(ps))

    def close(self) -> bool:
        """销毁启动态；返回是否确实销毁过窗口。"""
        if not self.hwnd or not self._dll:
            return False
        try:
            u32 = self._dll[0]
            u32.DestroyWindow(self.hwnd)
            u32.UnregisterClassW(CLASS_NAME, self._hinst)
            self.closed_at = time.perf_counter()
            return True
        except Exception:  # noqa: BLE001
            return False
        finally:
            self.hwnd = None
            self._cb = None

    @property
    def visible_ms(self) -> float:
        if self.shown_at and self.closed_at:
            return round((self.closed_at - self.shown_at) * 1000, 1)
        return 0.0
