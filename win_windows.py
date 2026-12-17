# -*- coding: utf-8 -*-
"""P3 抽取的 Windows 验收工具：顶层窗口枚举 + 可移植 pythonw.exe 探测。

`enum_windows` 原先内联在 `p0_qt_probe.py`（本机开发探针，不进入发布目录）。
P2/P3 探针共用它；发布白名单只带本文件，不带依赖本机绝对路径的旧探针。
"""
from __future__ import annotations

import ctypes
import os
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent


def diag_dir(root: pathlib.Path | None = None) -> pathlib.Path:
    """诊断产物目录：工作副本写 ROOT/data；发布态仓库写系统临时目录，避免污染仓库。"""
    r = root or ROOT
    p = r / "data" if (r / "publish").is_dir() else (
        pathlib.Path(tempfile.gettempdir()) / "weibo-chat-archive-diag")
    p.mkdir(parents=True, exist_ok=True)
    return p


def enum_windows() -> list[dict]:
    """枚举可见顶层窗口；非 Windows 返回空列表（单测可安全调用）。"""
    if sys.platform != "win32":
        return []
    out: list[dict] = []
    cb_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    u32 = ctypes.windll.user32

    def cb(hwnd, _lparam):
        if not u32.IsWindowVisible(hwnd):
            return True
        cls_buf = ctypes.create_unicode_buffer(256)
        u32.GetClassNameW(hwnd, cls_buf, 256)
        txt_buf = ctypes.create_unicode_buffer(512)
        u32.GetWindowTextW(hwnd, txt_buf, 512)
        pid = ctypes.c_ulong()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        out.append({"class": cls_buf.value, "title": txt_buf.value,
                    "pid": pid.value})
        return True

    u32.EnumWindows(cb_type(cb), 0)
    return out


def ensure_visible(title: str, pid: int | None = None) -> bool:
    """强制显示本进程（或指定 PID）中标题匹配的顶层窗口。

    WScript.Shell.Run(..., 0, True) 会把 SW_HIDE 写进 STARTUPINFO.wShowWindow，
    Qt 首个窗口因此可能不带 WS_VISIBLE（Qt 内部状态仍认为已 show）。这里在
    view.show() 之后兜底一次，保证界面一定可见；不改变窗口数量与几何。
    """
    if sys.platform != "win32":
        return False
    u32 = ctypes.windll.user32
    cb_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    hits: list[int] = []

    def cb(hwnd, _lparam):
        if pid is not None:
            p = ctypes.c_ulong()
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
            if p.value != pid:
                return True
        buf = ctypes.create_unicode_buffer(512)
        u32.GetWindowTextW(hwnd, buf, 512)
        if buf.value == title:
            hits.append(int(hwnd))
        return True

    try:
        u32.EnumWindows(cb_type(cb), 0)
        ok = False
        for handle in hits:
            h = ctypes.c_void_p(handle)
            # 最小化窗口也有 WS_VISIBLE；先恢复，再检查是否真正展开。
            if u32.IsIconic(h):
                u32.ShowWindow(h, 9)  # SW_RESTORE
                if u32.IsIconic(h):
                    continue
            if u32.IsWindowVisible(h):
                # 已可见时绝不调用 SetWindowPos：QWebEngineView 的合成表面
                # 会因 Z 序变动重建，导致 view.grab() 抓到空白帧。
                ok = True
                continue
            u32.ShowWindow(h, 5)  # SW_SHOW
            # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
            u32.SetWindowPos(h, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)
            ok = ok or bool(u32.IsWindowVisible(h))
        return ok
    except Exception:  # noqa: BLE001
        return False


def startup_foreground(handle: int, *, request: bool = False) -> dict:
    """仅操作当前进程的主窗口。前台焦点和可见性必须分别检查。"""
    if sys.platform != 'win32':
        return {}
    u = ctypes.windll.user32
    hwnd = ctypes.c_void_p(handle)
    pid = ctypes.c_ulong()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value != os.getpid():
        return {}
    u.GetForegroundWindow.restype = ctypes.c_void_p
    visible = bool(u.IsWindowVisible(hwnd))
    minimized = bool(u.IsIconic(hwnd))
    fallback = False
    if request and visible and not minimized and u.GetForegroundWindow() != handle:
        u.BringWindowToTop(hwnd)
        u.SetForegroundWindow(hwnd)
        if u.GetForegroundWindow() != handle and not u.IsIconic(hwnd):
            # 对前台授权被拒的启动，短暂提升 Z 序后立即还原；不能常驻置顶。
            flags = 0x0001 | 0x0002 | 0x0010  # NOSIZE | NOMOVE | NOACTIVATE
            if not (u.GetWindowLongW(hwnd, -20) & 8):
                try:
                    fallback = bool(u.SetWindowPos(hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, flags))
                finally:
                    u.SetWindowPos(hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, flags)
            u.SetForegroundWindow(hwnd)
    foreground = u.GetForegroundWindow()
    owner = ctypes.c_ulong()
    if foreground:
        u.GetWindowThreadProcessId(ctypes.c_void_p(foreground), ctypes.byref(owner))
    return {'visible': visible, 'minimized': minimized,
            'foreground_owner': ('self' if owner.value == os.getpid() else 'other' if foreground else 'none'),
            'foreground': u.GetForegroundWindow() == handle,
            'topmost': bool(u.GetWindowLongW(hwnd, -20) & 8), 'raised': fallback}


def open_default(target: str) -> None:
    """打开调用方已校验的链接或本地文件，无 Qt/Tk 依赖。"""
    import webbrowser
    target = str(target or '').strip()
    if not target:
        return
    if target.startswith(('http://', 'https://')):
        webbrowser.open(target)
        return
    path = pathlib.Path(target)
    if path.is_file():
        try:
            os.startfile(str(path))
        except (OSError, AttributeError):
            webbrowser.open(path.resolve().as_uri())


def _candidates() -> list[str]:
    cands: list[str] = [str(ROOT / ".venv" / "Scripts" / "pythonw.exe")]
    where = shutil.which("pythonw")
    if where:
        cands.append(where)
    py = shutil.which("python")
    if py:
        cands.append(str(pathlib.Path(py).with_name("pythonw.exe")))
    for d in (os.environ.get("PATH") or "").split(os.pathsep):
        if d.strip():
            cands.append(str(pathlib.Path(d.strip()) / "pythonw.exe"))
    base = pathlib.Path(os.environ.get("LOCALAPPDATA") or "") / "Programs" / "Python"
    if base.is_dir():
        cands += [str(p / "pythonw.exe") for p in base.iterdir() if p.is_dir()]
    seen, uniq = set(), []
    for c in cands:
        k = str(c).lower()
        if k not in seen:
            seen.add(k)
            uniq.append(str(c))
    return uniq


def _has_pyside6(exe: str) -> bool:
    return (pathlib.Path(exe).parent / "Lib" / "site-packages" /
            "PySide6" / "__init__.py").is_file()


def find_pythonw() -> str:
    """优先返回带 PySide6 的 pythonw.exe；找不到返回空串（不硬编码本机路径）。"""
    cands = [c for c in _candidates() if pathlib.Path(c).is_file()]
    for c in cands:
        if _has_pyside6(c):
            return str(pathlib.Path(c).resolve())
    return str(pathlib.Path(cands[0]).resolve()) if cands else ""
