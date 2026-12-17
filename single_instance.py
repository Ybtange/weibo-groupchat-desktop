# -*- coding: utf-8 -*-
"""单实例闸门（P3）：Qt 启动时获取命名互斥量。

背景：多个客户端进程共享
同一个 SQLite 的 `read_state` 未读水位；同时打开会互相清角标，也让请求预算、
媒体缓存与导出目录出现并发写。P3 用进程级互斥量收敛为「同一时刻一个客户端」。

设计要点：
  · Windows 用 `CreateMutexW` + `ERROR_ALREADY_EXISTS`（进程退出由 OS 自动释放，
    不会像锁文件那样残留死锁）；
  · 诊断模式（--shot / --auto-quit / --test-splash）用 `:diag` 后缀的独立名字，
    探针可以和用户正在运行的客户端并存；
  · 非 Windows 回退到独占创建锁文件，仅供开发机跑单测；
  · 不读取 config.json、不联网、不依赖 Qt / tkinter，可直接单测。
"""
from __future__ import annotations

import ctypes
import os
import pathlib
import sys

MUTEX_NAME = "Local\\WeiboChatArchive.SingleInstance.v1"
ERROR_ALREADY_EXISTS = 183


def lock_name(diag: bool = False) -> str:
    return MUTEX_NAME + (":diag" if diag else "")


class SingleInstance:
    """acquire() 返回 False 表示已有实例在运行，调用方应直接退出。"""

    def __init__(self, diag: bool = False, root: pathlib.Path | None = None):
        self.diag = diag
        self.name = lock_name(diag)
        self.root = root or pathlib.Path(__file__).resolve().parent
        self._handle = None
        self._lockfile = None

    def acquire(self) -> bool:
        if sys.platform == "win32":
            try:
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool,
                                            ctypes.c_wchar_p]
                k32.CreateMutexW.restype = ctypes.c_void_p
                ctypes.set_last_error(0)
                h = k32.CreateMutexW(None, False, self.name)
                if not h:
                    return False
                if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
                    k32.CloseHandle.argtypes = [ctypes.c_void_p]
                    k32.CloseHandle(h)
                    return False
                self._handle = (k32, h)
                return True
            except Exception:  # noqa: BLE001 - 锁不可用不应阻断客户端启动
                return True
        # 非 Windows 回退：data/.instance.lock 独占创建
        p = self.root / "data" / (".instance_diag.lock" if self.diag else ".instance.lock")
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            self._lockfile = p
            return True
        except FileExistsError:
            return False
        except OSError:
            return True

    def release(self):
        if self._handle:
            k32, h = self._handle
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.CloseHandle(h)
            self._handle = None
        if self._lockfile:
            try:
                self._lockfile.unlink()
            except OSError:
                pass
            self._lockfile = None

    def __enter__(self) -> bool:
        """用法：with SingleInstance() as ok: if not ok: return 0"""
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
        return False


def activate_existing(window_title: str) -> bool:
    """把已有实例的窗口调到前台（含被误隐藏的窗口），再提示用户切换。

    老启动器用 SW_HIDE 启动会留下「隐形但持锁」的进程；仅提示「已在运行」
    用户仍找不到窗口。这里先 ShowWindow + 置顶一次，属于纯本地 UI 补救。
    """
    if sys.platform != "win32":
        return False
    try:
        u32 = ctypes.windll.user32
        u32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        u32.FindWindowW.restype = ctypes.c_void_p
        h = u32.FindWindowW(None, window_title)
        if not h:
            return False
        hwnd = ctypes.c_void_p(h)
        if u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, 9)  # SW_RESTORE，保留原最大化状态
        elif not u32.IsWindowVisible(hwnd):
            u32.ShowWindow(hwnd, 5)
        u32.BringWindowToTop(hwnd)
        u32.SetForegroundWindow(hwnd)
        return bool(u32.IsWindowVisible(hwnd) and not u32.IsIconic(hwnd))
    except Exception:  # noqa: BLE001
        return False


def notify(message: str, title: str = "微博群聊本地归档") -> None:
    """零控制台提示；不依赖 Qt / tkinter，第二个实例被拦下时调用。"""
    text = message or "客户端已在运行。"
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)  # MB_ICONINFORMATION
            return
        except Exception:  # noqa: BLE001
            pass
    print(text)
