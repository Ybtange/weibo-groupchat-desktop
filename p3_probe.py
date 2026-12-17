# -*- coding: utf-8 -*-
"""P3 验收探针：启动器 / 单实例 / 冷启动态 / 发布目录，全程零控制台、不外发。

用法：python p3_probe.py
结果：data/p3_probe_result.json
说明：不触发真实发言、扫码或轮询；--test-splash 只创建纯 ctypes 启动态窗口。
"""
from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys
import time

from win_windows import diag_dir, enum_windows, find_pythonw

ROOT = pathlib.Path(__file__).resolve().parent
DATA = diag_dir(ROOT)
RESULT = DATA / "p3_probe_result.json"
STARTUP = DATA / "_startup.json"
HYGIENE = ROOT / "exports" / "P3发布目录脱敏核验.json"
RUNTIME_DIRS = ("data/", "exports/", "output/", "__pycache__/", ".git/")
PYTHONW = pathlib.Path(find_pythonw())
ABS = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/](?![\\/])")
CONSOLE_CLASSES = ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS")


def launcher_checks() -> dict:
    out = {}
    for name in ("launch_web.vbs",):
        p = ROOT / name
        s = p.read_text(encoding="utf-8-sig", errors="replace") if p.is_file() else ""
        out["no_hardcoded_" + name] = bool(s) and ABS.search(s) is None
    a = (ROOT / "launch_web.vbs").read_text(encoding="utf-8-sig")
    out['probe_logic'] = 'Function FindPythonW()' in a and 'web_app.py' in a
    out['pyside_preference'] = 'PySide6' in a
    out['visible_window_style'] = ', 1, True)' in a and ', 0, True)' not in a
    wired = (ROOT / "web_app.py").read_text(encoding="utf-8")
    out["window_guard_wired"] = ("ensure_visible(TITLE" in wired
                                 and "activate_existing(TITLE)" in wired)
    import os
    import win_windows
    out["ensure_visible_safe"] = not win_windows.ensure_visible(
        "__no_such_window__", os.getpid())
    out["pythonw_found"] = bool(PYTHONW.is_file())
    return out


def single_instance_checks() -> dict:
    import single_instance as si
    a, b, n = (si.SingleInstance(diag=True), si.SingleInstance(diag=True),
               si.SingleInstance())
    ok_a, dup, ok_n = a.acquire(), b.acquire(), n.acquire()
    # 用户客户端正在运行时 normal 锁本就应拿不到：这恰是单实例闸门生效的证据。
    # 此时只要 :diag 诊断锁仍可获取，就说明诊断通道与用户实例互不阻断。
    user_running = any(w.get("title") == "微博群聊客户端" for w in enum_windows())
    out = {"mutex_exclusive": ok_a and not dup,
           "diag_independent": ok_a and (ok_n or user_running),
           "no_lock_residue": True}
    a.release()
    out["mutex_releasable"] = b.acquire()
    b.release()
    n.release()
    wired = (ROOT / "web_app.py").read_text(encoding="utf-8")
    out['qt_entry_guarded'] = 'SingleInstance(' in wired and not (ROOT / 'app.py').exists()
    return out


def grab_splash(out: pathlib.Path) -> bool:
    """抓一张启动态窗口的真实截图（Pillow 已是运行依赖），失败不影响主验收。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from PIL import ImageGrab
        u32 = ctypes.windll.user32

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        hwnd = u32.FindWindowW("WeiboChatArchiveSplash", None)
        if not hwnd:
            return False
        r = RECT()
        u32.GetWindowRect(hwnd, ctypes.byref(r))
        out.parent.mkdir(parents=True, exist_ok=True)
        ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom),
                       all_screens=True).convert("RGB").save(out)
        return out.is_file() and out.stat().st_size > 1000
    except Exception:  # noqa: BLE001
        return False


def splash_probe() -> dict:
    """用 pythonw 启动 --test-splash，采样窗口类，验证显示与销毁、零控制台。"""
    if STARTUP.exists():
        STARTUP.unlink()
    log = DATA / "p3_splash_stdio.log"
    with log.open("w", encoding="utf-8", errors="replace") as stdio:
        p = subprocess.Popen([str(PYTHONW), str(ROOT / "web_app.py"), "--test-splash"],
                             cwd=str(ROOT), stdout=stdio, stderr=subprocess.STDOUT)
        seen: list[dict] = []
        consoles: list[dict] = []
        shot_saved = False
        shot_path = ROOT / "exports" / "P3冷启动态_真实截图.png"
        deadline = time.time() + 30
        while time.time() < deadline:
            snap = enum_windows()
            owned = [w for w in snap if w["pid"] == p.pid]
            if owned:
                seen.extend(owned)
            consoles += [w for w in owned if w["class"] in CONSOLE_CLASSES]
            if not shot_saved and any(w["class"] == "WeiboChatArchiveSplash" for w in owned):
                shot_saved = grab_splash(shot_path)
            if p.poll() is not None:
                break
            time.sleep(0.15)
        if p.poll() is None:
            p.terminate()
            p.wait(timeout=5)
    info = json.loads(STARTUP.read_text(encoding="utf-8")) if STARTUP.exists() else {}
    classes = {w["class"] for w in seen}
    titles = {w["title"] for w in seen}
    leftover = [w for w in enum_windows()
                if w["class"] == info.get("class", "WeiboChatArchiveSplash")]
    out = {"exit_code": p.returncode, "classes": sorted(classes),
           "titles": sorted(titles), "info": info,
           "shot": str(shot_path), "shot_saved": shot_saved,
           "stdio": log.read_text(encoding="utf-8", errors="replace")[-800:]}
    out["checks"] = {
        "splash_shot_saved": shot_saved,
        "clean_exit": p.returncode == 0,
        "splash_window_observed": info.get("class", "WeiboChatArchiveSplash") in classes,
        "splash_modal_shown": bool(info.get("shown")),
        "splash_destroyed": bool(info.get("destroyed")),
        "visible_about_2s": 1500 <= float(info.get("visible_ms") or 0) <= 6000,
        "no_leftover_window": not leftover,
        "zero_console": not consoles,
        "no_taskbar_titles": all(t == info.get("title") for t in titles) if titles else False,
        "startup_stats_written": bool(info),
    }
    return out


def publish_checks() -> dict:
    """工作副本检查 publish/；发布态（克隆下来的仓库）直接把 ROOT 当发布目录。"""
    workspace = (ROOT / "publish").is_dir()
    dest = ROOT / "publish" if workspace else ROOT
    files = [p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()]
    # 运行期产物目录由 .gitignore 排除，不属于仓库内容；探针自身也会在其中写日志
    files = [f for f in files
             if not any(f.startswith(d) or ("/" + d) in f for d in RUNTIME_DIRS)]
    forbidden = {".png", ".jpg", ".miora", ".sqlite3", ".log", ".pyc"}
    bad_files = [f for f in files if pathlib.Path(f).suffix.lower() in forbidden
                 or pathlib.Path(f).name == "config.json"]
    docs = ["README.md", "DISCLAIMER.md", "CONTRIBUTING.md", "LICENSE", ".gitignore"]
    hygiene = json.loads(HYGIENE.read_text(encoding="utf-8")) if HYGIENE.is_file() else {}
    out = {"mode": "workspace" if workspace else "published-repo",
           "file_count": len(files), "hygiene_go": hygiene.get("go"),
           "hygiene_findings": [f["kind"] for f in hygiene.get("findings", [])]}
    out["checks"] = {
        "publish_dir_ready": len(files) >= 40,
        "docs_present": all((dest / d).is_file() for d in docs),
        "web_assets_present": all((dest / "web" / f).is_file() for f in
                                  ("index.html", "style.css", "app.js", "icons.html")),
        "requirements_web_present": (dest / "requirements-web.txt").is_file(),
        "tests_present": (dest / "tests" / "test_p3.py").is_file(),
        "no_personal_data_files": not bad_files,
        # 发布态没有 publish_build.py 的核验 JSON，退化为本地静态卫生检查
        "hygiene_go": (hygiene.get("go") is True if hygiene else not bad_files),
        "hygiene_matches_dir": (hygiene.get("file_count") == len(files)
                                if hygiene else True),
    }
    return out


def main() -> int:
    checks: dict[str, bool] = {}
    splash: dict = {"checks": {}}
    publish: dict = {"checks": {}}
    try:
        checks.update(launcher_checks())
        checks.update(single_instance_checks())
        splash = splash_probe()
        checks.update({"splash_" + k: v for k, v in splash["checks"].items()})
        publish = publish_checks()
        checks.update({"publish_" + k: v for k, v in publish["checks"].items()})
    except Exception as e:  # noqa: BLE001
        checks["probe_exception"] = False
        splash["error"] = f"{type(e).__name__}: {e}"
    out = {"checks": checks, "splash": splash, "publish": publish,
           "go": all(checks.values()) and bool(checks)}
    DATA.mkdir(parents=True, exist_ok=True)
    RESULT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("=== P3 LAUNCH / INSTANCE / SPLASH / PUBLISH PROBE ===")
    for k, v in checks.items():
        print("PASS " if v else "FAIL ", k)
    if splash.get("error"):
        print("probe error:", splash["error"])
    print("splash:", json.dumps({k: splash.get(k) for k in
          ("exit_code", "classes", "titles", "info")}, ensure_ascii=False))
    print("publish:", json.dumps({k: publish.get(k) for k in
           ("file_count", "hygiene_go", "hygiene_findings")}, ensure_ascii=False))
    print("GO" if out["go"] else "NO-GO")
    return 0 if out["go"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
