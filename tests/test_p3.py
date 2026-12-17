# -*- coding: utf-8 -*-
"""P3 单测：可移植启动器、单实例闸门、启动态、发布文档。纯标准库，跨平台可跑。"""
from __future__ import annotations

import json
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ABS = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/](?![\\/])")


class LauncherTests(unittest.TestCase):
    def test_no_hardcoded_interpreter(self):
        for name in ("launch_web.vbs",):
            p = ROOT / name
            self.assertTrue(p.is_file(), name)
            self.assertIsNone(ABS.search(p.read_text(encoding="utf-8-sig")),
                              f"{name} 仍含绝对路径")

    def test_probe_logic_present(self):
        a = (ROOT / "launch_web.vbs").read_text(encoding="utf-8-sig")
        self.assertIn('web_app.py', a)
        for s in (a,):
            self.assertIn("Function FindPythonW()", s)
            self.assertIn("Lib\\site-packages\\PySide6", s)
            self.assertIn("Option Explicit", s)
            self.assertIn("py = FindPythonW()", s)
        for old in ('app.py', 'history_search.py', 'media_view.py', 'launch.vbs', 'launch.bat', 'theme.py'):
            self.assertFalse((ROOT / old).exists(), old)

    def test_zero_console_contract(self):
        for name in ("launch_web.vbs",):
            s = (ROOT / name).read_text(encoding="utf-8-sig")
            self.assertIn("pythonw.exe", s)
            self.assertIn(", 1, True)", s)   # SW_SHOWNORMAL，pythonw 本身无控制台
            self.assertNotIn(", 0, True)", s)  # SW_HIDE 会隐藏首个 Qt 窗口

    def test_visible_window_guard(self):
        # 回归：launch_web.vbs 曾用 SW_HIDE，导致进程持锁但窗口不可见
        w = (ROOT / "web_app.py").read_text(encoding="utf-8")
        self.assertIn("ensure_visible(TITLE", w)
        self.assertIn("activate_existing(TITLE)", w)
        self.assertIn("def ensure_visible(",
                      (ROOT / "win_windows.py").read_text(encoding="utf-8"))
        self.assertIn("def activate_existing(",
                      (ROOT / "single_instance.py").read_text(encoding="utf-8"))

    def test_ensure_visible_does_not_touch_other_windows(self):
        if sys.platform != "win32":
            self.skipTest("Win32 only")
        import os
        import win_windows
        self.assertFalse(win_windows.ensure_visible("__no_such_window__", os.getpid()))

    def test_normal_window_lifecycle(self):
        # 不能用 --auto-quit：该参数会跳过真实的定时器初始化路径。
        import importlib.util
        import subprocess
        if sys.platform != 'win32' or not importlib.util.find_spec('PySide6'):
            self.skipTest('Windows Qt only')
        script = '''
import os, ctypes, socket, sys
from unittest.mock import patch
from PySide6.QtCore import QTimer
import web_app, web_runtime, store, single_instance
single_instance.MUTEX_NAME += '.test.' + str(os.getpid())
web_app.TITLE += ' - lifecycle test ' + str(os.getpid())
db = store.connect(':memory:')
rt = web_runtime.Runtime(db, cfg_loader=lambda: {})
original = web_app.build_view
checks = []
def build(*args):
    view, api, runtime = original(*args)
    if 'start-minimized' in sys.argv:
        view.showMinimized()
    def verify():
        hwnd = ctypes.c_void_p(int(view.winId()))
        u = ctypes.windll.user32
        checks.append(view.isVisible() and not view.isMinimized() and not u.IsIconic(hwnd))
        u.GetForegroundWindow.restype = ctypes.c_void_p
        # Windows 可拒绝激活；此时必须已请求前台并实际触发任务栏提醒。
        checks.append(u.GetForegroundWindow() == hwnd.value or (
            any(c.args == (hwnd.value,) and c.kwargs.get('request') for c in foreground.call_args_list)
            and notice.call_count == 1 and notice.call_args.args == (view, 2500)))
        checks.append(not (u.GetWindowLongW(hwnd,-20) & 8))
        checks.append(hasattr(rt,'timer_active') and 'tkinter' not in sys.modules)
        view.showMinimized()
        checks.append(bool(u.IsIconic(hwnd)))
        checks.append(web_app.ensure_visible(web_app.TITLE,os.getpid()) and not u.IsIconic(hwnd))
        view.close()
    QTimer.singleShot(900,verify)
    QTimer.singleShot(6000,lambda: args[0].exit(7))
    return view, api, runtime
with patch.object(store,'connect',return_value=db), patch.object(web_runtime,'Runtime',return_value=rt), patch.object(web_app,'build_view',build), patch.object(socket.socket,'connect',side_effect=AssertionError('offline')):
    from unittest.mock import Mock
    class TestLogs:
        def __truediv__(self, filename):
            return Mock()
    web_app.DATA = TestLogs()  # 隔离正式启动诊断文件
    import win_windows
    from PySide6.QtWidgets import QApplication
    with patch.object(win_windows, 'startup_foreground', wraps=win_windows.startup_foreground) as foreground, \
         patch.object(QApplication, 'alert', wraps=QApplication.alert) as notice:
        rc = web_app.main([])
    assert rc == 0 and len(checks)==6 and all(checks),(rc,checks)
    lock = single_instance.SingleInstance()
    assert lock.acquire()
    lock.release()
'''
        for mode in ('normal', 'start-minimized'):
            with self.subTest(mode=mode):
                result = subprocess.run([sys.executable, '-B', '-c', script, mode], cwd=ROOT,
                                        timeout=35, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr[-850:])

    def test_vbs_structure(self):
        # 当前环境禁止 WSH 编译执行，改以结构断言覆盖常见语法破损
        for name in ("launch_web.vbs",):
            lines = (ROOT / name).read_text(encoding="utf-8-sig").splitlines()
            funcs = [i for i, l in enumerate(lines) if l.strip().startswith("Function ")]
            ends = [i for i, l in enumerate(lines) if l.strip() == "End Function"]
            self.assertEqual(len(funcs), len(ends), f"{name} Function/End Function 不配对")
            for i, l in enumerate(lines):
                if l.rstrip().endswith(" _"):
                    self.assertLess(i + 1, len(lines), f"{name} 第 {i+1} 行续接无后续行")
            self.assertTrue(all(funcs[i] < ends[i] for i in range(len(funcs))))


class SingleInstanceTests(unittest.TestCase):
    def test_mutex_exclusive_and_releasable(self):
        import single_instance as si
        a = si.SingleInstance(diag=True)
        b = si.SingleInstance(diag=True)
        try:
            if not a.acquire():
                self.skipTest("诊断实例正在运行，:diag 锁被占用")
            self.assertFalse(b.acquire(), "同名实例必须互斥")
            a.release()
            self.assertTrue(b.acquire(), "释放后应可再次获取")
        finally:
            a.release()   # 异常路径也释放，避免污染同进程后续用例
            b.release()

    def test_diag_and_normal_are_independent(self):
        import single_instance as si
        d = si.SingleInstance(diag=True)
        n = si.SingleInstance()
        try:
            self.assertTrue(d.acquire())
            if not n.acquire():
                self.skipTest("用户客户端正在运行，normal 锁被占用（单实例闸门生效）")
        finally:
            d.release()
            n.release()

    def test_names_are_stable(self):
        import single_instance as si
        self.assertEqual(si.lock_name(), si.MUTEX_NAME)
        self.assertTrue(si.lock_name(diag=True).endswith(":diag"))


class SplashTests(unittest.TestCase):
    def test_contract(self):
        import splash
        self.assertEqual(splash.CLASS_NAME, "WeiboChatArchiveSplash")
        self.assertTrue(splash.LINE1 and splash.LINE2)
        s = splash.StartupSplash()
        self.assertIsNone(s.hwnd)
        self.assertFalse(s.close(), "未显示时 close 不应声称销毁")

    def test_no_third_party_import(self):
        src = (ROOT / "splash.py").read_text(encoding="utf-8")
        self.assertNotIn("import PySide6", src)
        self.assertNotIn("import tkinter", src)
        self.assertIsNone(ABS.search(src), "启动态不得硬编码本机路径")

    def test_show_close_windows(self):
        if sys.platform != "win32":
            self.skipTest("Win32 only")
        import splash
        s = splash.StartupSplash()
        self.assertTrue(s.show(), "启动态应能创建")
        self.assertTrue(s.close(), "启动态应能销毁")
        self.assertIsNone(s.hwnd)

    def test_wired_into_web_app(self):
        src = (ROOT / "web_app.py").read_text(encoding="utf-8")
        self.assertIn("import splash", src)
        self.assertIn("--test-splash", src)
        self.assertIn("--no-splash", src)
        self.assertIn("not diag_mode", src)


class PortableToolsTests(unittest.TestCase):
    def test_finder_has_no_hardcoded_path(self):
        src = (ROOT / "win_windows.py").read_text(encoding="utf-8")
        self.assertIsNone(ABS.search(src))
        import win_windows
        found = win_windows.find_pythonw()
        self.assertTrue(found == "" or pathlib.Path(found).is_file())

    def test_p2_probe_uses_finder(self):
        src = (ROOT / "p2_probe.py").read_text(encoding="utf-8")
        self.assertIn("find_pythonw()", src)
        self.assertIsNone(ABS.search(src))


class PublishDocTests(unittest.TestCase):
    def _base(self):
        # 工作副本：文档在 publish/；发布态：文档在仓库根
        return ROOT / "publish" if (ROOT / "publish" / "LICENSE").is_file() else ROOT

    def test_required_docs(self):
        base = self._base()
        for name in ("README.md", "DISCLAIMER.md", "CONTRIBUTING.md",
                     "LICENSE", ".gitignore"):
            self.assertTrue((base / name).is_file(), name)

    def test_license_and_disclaimer(self):
        base = self._base()
        lic = (base / "LICENSE").read_text(encoding="utf-8")
        dis = (base / "DISCLAIMER.md").read_text(encoding="utf-8")
        self.assertIn("Apache License", lic)
        self.assertIn("Version 2.0, January 2004", lic)
        self.assertIn("END OF TERMS AND CONDITIONS", lic)
        self.assertIn("非官方", dis)
        self.assertIn("未公开", dis)
        self.assertIn("批量抓取", dis)

    def test_gitignore_excludes_personal_data(self):
        s = (self._base() / ".gitignore").read_text(encoding="utf-8")
        for item in ("config.json", "data/", "exports/", "*.miora", ".venv/"):
            self.assertIn(item, s)

    def test_readme_security_contract(self):
        s = (self._base() / "README.md").read_text(encoding="utf-8")
        for item in ("不监听任何网络端口", "QWebChannel", "请求预算",
                     "launch_web.vbs", "requirements-web.txt", "DISCLAIMER.md"):
            self.assertIn(item, s)
        self.assertIsNone(ABS.search(s), "README 不得含本机绝对路径")

    def test_publish_example_config_is_readonly_by_default(self):
        p = ROOT / "publish" / "config.example.json"
        if not p.is_file():
            self.skipTest("工作副本尚未构建 publish/")
        cfg = json.loads(p.read_text(encoding="utf-8"))
        s = cfg["safety"]
        self.assertFalse(s["allow_realtime_poll"])
        self.assertFalse(s["allow_message_sending"])
        self.assertFalse(s["auto_receive_on_start"])
        self.assertTrue(s["no_message_sending"])
        self.assertIn("SUB=...", cfg["cookie"])


if __name__ == "__main__":
    unittest.main()
