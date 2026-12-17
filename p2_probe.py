# -*- coding: utf-8 -*-
"""P2 交互闭环验收探针：pythonw 零控制台 + 单窗口 + 真实 UI + 角标语义 + state 推送。

用法：python p2_probe.py
结果：data/p2_probe_result.json；截图 exports/P2交互闭环_真实截图.png
诊断：用 --diag-action attachments 触发一个纯本地异步任务，验证跨线程 Signal 往返。
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import time

from win_windows import diag_dir, enum_windows, find_pythonw

ROOT = pathlib.Path(__file__).resolve().parent
DATA = diag_dir(ROOT)
PYTHONW = pathlib.Path(find_pythonw())
SHOT = ROOT / "exports" / "P2交互闭环_真实截图.png"
SHOT_INFO = DATA / "_webapp_shot.json"
RESULT = DATA / "p2_probe_result.json"
TITLE = "微博群聊客户端"

def badge_semantics(ui: dict) -> bool:
    """角标必须是未读数：数量、数值与 groups[].unread 逐一对应，且绝不取 count。"""
    rows = ui.get("groupRows") or []
    values = [str(v) for v in (ui.get("badgeValues") or [])]
    want = [str(g["unread"]) for g in rows if g["unread"] > 0]
    if len(values) != ui.get("badges", -1) or values != want:
        return False
    counts = {str(g["count"]) for g in rows}
    return not (set(values) & counts) or all(
        any(str(g["unread"]) == v and g["unread"] != g["count"] for g in rows)
        for v in values)


def badge_probe() -> dict:
    """第二阶段：只改前端内存态注入 7 条未读，验证角标真的显示 7 而非 38 条总数。

    不写数据库、不联网、不触发发言，验证完即退出；截图单独保存便于人工核对。
    """
    payload = json.dumps({"演示群（合成数据）": 7}, ensure_ascii=False)
    shot = ROOT / "exports" / "P2未读角标_验证截图.png"
    for f in (SHOT_INFO, shot):
        if f.exists():
            f.unlink()
    log = (DATA / "p2_badge_stdio.log").open("w", encoding="utf-8", errors="replace")
    p = subprocess.Popen([str(PYTHONW), str(ROOT / "web_app.py"),
                          "--shot", str(shot), "--auto-quit",
                          "--diag-unread", payload],
                         cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT)
    deadline = time.time() + 90
    while time.time() < deadline:
        time.sleep(0.5)
        if SHOT_INFO.exists() and p.poll() is not None:
            break
        if p.poll() is not None:
            break
    if p.poll() is None:
        p.terminate()
    log.close()
    info = json.loads(SHOT_INFO.read_text(encoding="utf-8")) if SHOT_INFO.exists() else {}
    ui = info.get("ui", {})
    rows = {g["name"]: g for g in (ui.get("groupRows") or [])}
    target = rows.get("演示群（合成数据）") or {}
    out = {"exit_code": p.returncode, "injected_unread": 7,
           "badge_values": ui.get("badgeValues"), "badges": ui.get("badges"),
           "target_count": target.get("count"), "target_unread": target.get("unread"),
           "ready": ui.get("ready"), "error": ui.get("error"),
           "shot": str(shot), "shot_exists": shot.exists(),
           "status": ui.get("status")}
    out["go"] = (p.returncode == 0 and ui.get("ready") and not ui.get("error")
                 and out["badge_values"] == ["7"] and out["badges"] == 1
                 and target.get("unread") == 7
                 and target.get("count") not in (None, 7)
                 and badge_semantics(ui) and shot.exists())
    return out


def main() -> int:
    for f in (SHOT_INFO, RESULT, SHOT):
        if f.exists():
            f.unlink()
    before = enum_windows()
    before_pids = {w["pid"] for w in before}
    stdio = (DATA / "p2_probe_stdio.log").open("w", encoding="utf-8", errors="replace")
    p = subprocess.Popen([str(PYTHONW), str(ROOT / "web_app.py"),
                          "--shot", str(SHOT), "--auto-quit",
                          "--diag-action", "attachments"],
                         cwd=str(ROOT), stdout=stdio, stderr=subprocess.STDOUT)
    samples: list[list[dict]] = []
    consoles: list[dict] = []
    first = last = None
    deadline = time.time() + 90
    while time.time() < deadline:
        time.sleep(0.6)
        snap = enum_windows()
        owned = [w for w in snap if w["pid"] == p.pid]
        if owned:
            first = first or time.time()
            last = time.time()
            samples.append(owned)
        consoles += [w for w in snap
                     if w["pid"] not in before_pids
                     and w["class"] in ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS")]
        if SHOT_INFO.exists() and p.poll() is not None:
            break
        if p.poll() is not None:
            break
    if p.poll() is None:
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.terminate()
    stdio.close()
    best = max(samples, key=len) if samples else []
    shot_info = json.loads(SHOT_INFO.read_text(encoding="utf-8")) if SHOT_INFO.exists() else {}
    ui = shot_info.get("ui", {})
    cap = ui.get("capabilities") or {}
    events = ui.get("events") or []
    blob = json.dumps(ui, ensure_ascii=False)
    out = {
        "child_pid": p.pid, "exit_code": p.returncode,
        "window_count": len(best), "titled_windows": len([w for w in best if w["title"] == TITLE]),
        "window_classes": sorted({w["class"] for w in best}),
        "visible_seconds": round(last - first, 1) if first and last else 0,
        "new_console_windows": consoles,
        "shot": shot_info, "ui": ui,
        "stdio": (DATA / "p2_probe_stdio.log").read_text(
            encoding="utf-8", errors="replace")[-1500:],
    }
    out["checks"] = {
        "zero_console": not consoles,
        "single_window": out["titled_windows"] == 1,
        "clean_exit": p.returncode == 0,
        "shot_saved": bool(shot_info.get("ok")) and SHOT.exists(),
        # 防止「窗口在、但 Qt 合成表面被破坏」时抓到纯白帧仍判为通过
        "shot_not_blank": int(shot_info.get("bytes") or 0) > 20000,
        "bridge_ready": bool(ui.get("ready")),
        "no_bridge_error": not ui.get("error"),
        "groups_loaded": ui.get("groups", 0) > 0,
        "messages_rendered": ui.get("rows", 0) > 0,
        "date_pills": ui.get("datePills", 0) > 0,
        "sections_loaded": ui.get("sections", 0) > 0,
        # 用户明确要求：右下角角标 = 未读数，不是全部消息数
        "badge_is_unread": badge_semantics(ui),
        "total_kept_as_subtext": ui.get("convTotals", 0) == ui.get("groups", -1),
        # P2 交互闭环组件就位
        "composer_present": bool(ui.get("composer")),
        "export_entries": ui.get("exportEntries", 0) >= 2,
        "ai_compose_present": bool(ui.get("aiCompose")),
        "login_modal_present": bool(ui.get("loginModal")),
        # 后台任务经 state Signal 往返
        "state_push_roundtrip": ("task_started:attachments" in events
                                 and "task_done:attachments" in events),
        "capabilities_present": bool(cap) and "budget" in cap,
        "budget_brake": int((cap.get("budget") or {}).get("max", 0)) > 0,
        "no_credentials_in_ui": "SUB=" not in blob and "api.weibo.com" not in blob,
    }
    out["badge_probe"] = badge_probe()
    out["checks"]["badge_render_when_unread"] = out["badge_probe"]["go"]
    out["go"] = all(out["checks"].values())
    RESULT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("=== P2 INTERACTION PROBE ===")
    print("exit", p.returncode, "windows", out["window_count"],
          "visible", out["visible_seconds"], "s", "console", len(consoles))
    for k, v in out["checks"].items():
        print(("PASS " if v else "FAIL "), k)
    print("ui:", json.dumps({k: ui.get(k) for k in
          ("ready", "error", "groups", "rows", "total", "badges", "badgeValues",
           "convTotals", "events", "exportEntries", "status")},
          ensure_ascii=False))
    print("groupRows:", json.dumps(ui.get("groupRows"), ensure_ascii=False))
    print("badge_probe:", json.dumps(out["badge_probe"], ensure_ascii=False))
    print("shot", shot_info.get("path"), shot_info.get("size"),
          shot_info.get("bytes"), shot_info.get("error", ""))
    if out["stdio"].strip():
        print("--- stdio ---\n" + out["stdio"][-800:])
    print("GO" if out["go"] else "NO-GO")
    return 0 if out["go"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
