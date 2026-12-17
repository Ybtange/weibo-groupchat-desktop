# -*- coding: utf-8 -*-
"""P4/P5 验收探针：窗口拉伸响应性 + 断点 + 语义契约 + 真实头像 + 窗口标题。

用法：python p4_probe.py
结果：data/p4_probe_result.json（发布态写系统临时诊断目录）
对每个尺寸启动一次 pythonw.exe web_app.py --shot ... --auto-quit --size WxH，
读取 web_app 写入的 _webapp_shot.json 里的 DOM 度量做断言；全程不触发外网动作。
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import time

from win_windows import diag_dir, enum_windows, find_pythonw

ROOT = pathlib.Path(__file__).resolve().parent
DATA = diag_dir(ROOT)
IS_WORKSPACE = (ROOT / "publish").is_dir()
PYTHONW = find_pythonw()
SHOT_INFO = DATA / "_webapp_shot.json"
RESULT = DATA / "p4_probe_result.json"
TITLE = "微博群聊客户端"
SIZES = ((1440, 880), (1100, 760), (900, 700), (760, 680))
TOGGLE_AI_SIZE = (900, 700)   # 在该尺寸触发 rail 面板按钮，验证真实绑定
CONSOLE_CLASSES = ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS")
UI_FIELDS = ("titlebar", "dots", "railNav", "deadNav", "railMark", "aiHead",
             "aiComposeInFoot", "aiOpen", "aiCollapsed", "aiPressed", "aiFootBox",
             "liveText", "liveTitle", "liveOff", "headSubOverflow", "liveNoWrap",
             "msgsOverflow", "msgsMinHeight", "scrollable", "chips", "pill",
             "headSub", "composeTip", "syncTitle", "attachTitle", "analyzeTitle",
             "exportTitles", "closeIcons", "convTimes", "composerH", "readonlyH",
             "scopeNote", "cardNote", "modalW", "actions", "convTotals", "groups",
             "capabilities", "resultCard", "modelModal", "confirmModal",
             "mediaPlaceholders", "msgLinks", "llmConfigured", "mediaImgs",
             "footNote", "modelBtnInHead", "statBlocks", "statRows",
             "statCardH", "manualFixTexts", "specItems", "specText",
             "specH", "specNoFoot", "keyNotePlaces")


def shot_path(size: tuple[int, int]) -> pathlib.Path:
    if IS_WORKSPACE:
        return ROOT / "exports" / f"P4响应式_{size[0]}x{size[1]}.png"
    return DATA / f"_p4_{size[0]}x{size[1]}.png"


def run(size: tuple[int, int]) -> dict:
    shot = shot_path(size)
    shot.parent.mkdir(parents=True, exist_ok=True)
    for f in (SHOT_INFO, shot):
        if f.exists():
            f.unlink()
    before_pids = {w["pid"] for w in enum_windows()}
    log = (DATA / f"p4_{size[0]}x{size[1]}_stdio.log").open(
        "w", encoding="utf-8", errors="replace")
    cmd = [PYTHONW, str(ROOT / "web_app.py"), "--shot", str(shot),
           "--auto-quit", "--size", f"{size[0]}x{size[1]}"]
    if size == TOGGLE_AI_SIZE:
        cmd.append("--diag-toggle-ai")
    p = subprocess.Popen(cmd, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT)
    samples: list[list[dict]] = []
    consoles: list[dict] = []
    deadline = time.time() + 90
    while time.time() < deadline:
        time.sleep(0.5)
        snap = enum_windows()
        owned = [w for w in snap if w["pid"] == p.pid]
        if owned:
            samples.append(owned)
        consoles += [w for w in snap if w["pid"] not in before_pids
                     and w["class"] in CONSOLE_CLASSES]
        if p.poll() is not None and SHOT_INFO.exists():
            break
        if p.poll() is not None:
            break
    if p.poll() is None:
        p.terminate()
    log.close()
    info = json.loads(SHOT_INFO.read_text(encoding="utf-8")) if SHOT_INFO.exists() else {}
    ui = info.get("ui") or {}
    best = max(samples, key=len) if samples else []
    out = {"size": list(size), "exit_code": p.returncode,
           "title": info.get("title"), "viewport": ui.get("viewport"),
           "windowBox": ui.get("windowBox"), "mainBox": ui.get("mainBox"),
           "listBox": ui.get("listBox"), "aiBox": ui.get("aiBox"),
           "popoverParent": ui.get("popoverParent"),
           "avatarImgs": ui.get("avatarImgs"), "rows": ui.get("rows"),
           "ready": ui.get("ready"), "error": ui.get("error"),
           "titled_windows": len([w for w in best if w["title"] == TITLE]),
           "window_count": len(best), "shot_bytes": info.get("bytes"),
           "shot_exists": shot.exists(), "source": info.get("source")}
    out.update({k: ui.get(k) for k in UI_FIELDS})
    box = ui.get("windowBox") or []
    out["checks"] = {
        "clean_exit": p.returncode == 0,
        "zero_console": not consoles,
        "single_window": out["titled_windows"] == 1 and out["window_count"] == 1,
        "title_ok": info.get("title") == TITLE,
        "bridge_ready": bool(ui.get("ready")) and not ui.get("error"),
        "viewport_matches": ui.get("viewport") == list(size),
        "window_fluid": box == [size[0], size[1] - 3],  # 3px 品牌条
        "columns_follow": all((ui.get(k) or [0])[0] > 0 for k in
                              ("mainBox", "listBox", "aiBox")),
        "popover_anchored": ui.get("popoverParent") == "composer",
        "shot_not_blank": shot.exists() and int(info.get("bytes") or 0) > 20000,
        # P5 自查整改：每个尺寸都复核五条最关键的布局/装饰契约
        "no_fake_titlebar": ui.get("titlebar") is False and ui.get("dots") == 0,
        "no_dead_nav": (ui.get("deadNav") == 0 and ui.get("railNav") == 2
                        and ui.get("railMark") == 1),
        "ai_input_fixed": bool(ui.get("aiComposeInFoot"))
                          and (ui.get("aiFootBox") or [0, 0])[1] > 0,
        "head_no_overflow": (ui.get("headSubOverflow") == "ellipsis"
                             and ui.get("liveNoWrap") == "nowrap"),
        "overflow_single_rule": (ui.get("msgsOverflow") == "auto"
                                 and ui.get("msgsMinHeight") == "180px"),
    }
    # 发布态克隆没有真实头像缓存，不能要求渲染出头像图片
    if IS_WORKSPACE:
        out["checks"]["avatars_rendered"] = int(ui.get("avatarImgs") or 0) > 0
    return out


def semantic_checks(r: dict) -> dict:
    """宽屏基准态的按钮语义契约（逐项对应自查报告 S1–S17）。"""
    titles = r.get("exportTitles") or []
    return {
        "S3_summarizer_named": r.get("aiHead") == "AI总结助手"
                               and "外发" in (r.get("scopeNote") or "")
                               and "凭据不出后端" in (r.get("scopeNote") or ""),
        "S3_analyze_title_accurate": "外发" in (r.get("analyzeTitle") or ""),
        "S4_section_note": "默认包含要点概览" in (r.get("cardNote") or "")
                           and "正文按主题分类" in (r.get("cardNote") or "")
                           and "附注标注" in (r.get("cardNote") or ""),
        "S5_attach_title_accurate": "本地素材" in (r.get("attachTitle") or ""),
        "S6_close_icons": r.get("closeIcons") == 5,
        "S7_sync_title_accurate": "受请求预算限制" in (r.get("syncTitle") or ""),
        "S8_export_titles_accurate": len(titles) == 2
                                     and all("导出分析语料留档" in t for t in titles),
        "P6_result_and_dialogs": (r.get("resultCard") is True
                                  and r.get("modelModal") is True
                                  and r.get("confirmModal") is True),
        # P8 右栏瘦身：统计只剩紧凑明细、模型设置移到结果卡标题、两处冗余文案删除
        "P8_stat_card_compact": (r.get("statBlocks") == 0
                                 and r.get("statRows") == 3
                                 and 0 < int(r.get("statCardH") or 999) < 110),
        "P8_model_btn_in_result_head": r.get("modelBtnInHead") is True,
        "P8_no_manual_fix_note": r.get("manualFixTexts") == 0,
        "P8_no_foot_note": r.get("footNote") is False,
        # P9 模型接入说明：按实际可接入范围改写，两处文案合并为唯一编号块
        "P9_spec_single_numbered": (r.get("specItems") == 4
                                    and r.get("specNoFoot") is True
                                    and r.get("keyNotePlaces") == 1),
        "P9_spec_accurate_scope": all(
            t in (r.get("specText") or "") for t in
            ("国内外主流模型", "Bearer", "暂不兼容原生协议", "HTTPS / 443",
             "默认只放行接口地址自身的主机", "llm.allowed_hosts",
             "不会回显到界面", "每次分析仍需二次确认")),
        "P9_no_stale_openai_only": ("仅 OpenAI 兼容" not in (r.get("specText") or "")
                                    and "主机需在配置中显式允许" not in
                                    (r.get("specText") or "")),
        # 发布态克隆是空库，不要求渲染出媒体或链接；DOM 契约由 P6 覆盖
        "P6_media_links_rendered": (not IS_WORKSPACE
                                    or int(r.get("mediaPlaceholders") or 0) > 0
                                    or int(r.get("msgLinks") or 0) > 0
                                    or int(r.get("mediaImgs") or 0) > 0),
        "S9_pill_user_language": r.get("pill") == "本地安全模式",
        "S10_head_sub_accurate": "本地归档" in (r.get("headSub") or "")
                                 and "只读视图" not in (r.get("headSub") or ""),
        # 发布态克隆的安全开关默认全关，live 必须相应显示关闭态（不误报绿色）
        "S11_live_state_consistent": bool(r.get("liveTitle"))
                                     and r.get("liveOff") == (
                                         not ((r.get("capabilities") or {}).get(
                                             "auto_receive_on_start")
                                              and (r.get("capabilities") or {}).get(
                                                  "allow_realtime_poll")
                                              and (r.get("capabilities") or {}).get(
                                                  "has_cookie"))),
        "S12_static_rail_mark": r.get("railMark") == 1,
        "S14_no_group_type_filter": r.get("chips") == [],
        "S17_compose_tip_accurate": ("不做本地回显" in (r.get("composeTip") or "")
                                     or "发言未启用" in (r.get("composeTip") or "")),
        "L4_conv_totals_kept": r.get("convTotals") == r.get("groups"),
        "L4_conv_time_shortened": all(len(str(t)) <= 5 for t in
                                      (r.get("convTimes") or [])),
        # 发布态克隆是空库，消息区未超一屏属正常；静态阈值契约由 tests/test_p5.py 覆盖
        "L6_scroll_guard_ready": bool(r.get("scrollable"))
                                 or int(r.get("rows") or 0) == 0,
        "L10_modal_card_fluid": r.get("modalW") == "320px",
    }


def main() -> int:
    if not PYTHONW:
        print(json.dumps({"go": False, "error": "pythonw.exe 未找到"},
                         ensure_ascii=False))
        return 1
    runs = [run(s) for s in SIZES]
    big, small, narrow, tiny = runs
    checks: dict[str, bool] = {}
    for r in runs:
        tag = f"{r['size'][0]}x{r['size'][1]}"
        for k, v in r["checks"].items():
            checks[f"{tag}:{k}"] = bool(v)
    checks.update(semantic_checks(big))
    main_box = (big.get("mainBox") or [0])[0]
    small_box = (small.get("mainBox") or [0])[0]
    checks["resize_shrinks_main"] = main_box > small_box > 0
    checks["resize_shrinks_sidebars"] = (
        (big.get("listBox") or [0])[0] > (small.get("listBox") or [0])[0]
        and (big.get("aiBox") or [0])[0] > (small.get("aiBox") or [0])[0])
    # L8 断点与真实按钮绑定
    checks["L8_drawer_button_works"] = (
        narrow.get("aiPressed") == "true" and bool(narrow.get("aiOpen"))
        and "toggleAi:shown" in (narrow.get("actions") or []))
    checks["L8_drawer_closed_by_default"] = (
        tiny.get("aiPressed") == "false" and not tiny.get("aiOpen"))
    checks["L8_list_icon_bar"] = (tiny.get("listBox") or [999])[0] <= 70
    checks["L7_short_window_compressed"] = (
        int(narrow.get("composerH") or 999) <= 90
        and int(narrow.get("readonlyH") or 999) <= 40)
    checks["L7_tall_window_uncompressed"] = (
        int(big.get("composerH") or 0) >= 110
        and int(big.get("readonlyH") or 0) >= 50)
    checks["L8_icon_bar_keeps_convs"] = tiny.get("convTotals") == tiny.get("groups")
    out = {"title": TITLE, "is_workspace": IS_WORKSPACE, "runs": runs,
           "main_boxes": [main_box, small_box], "checks": checks,
           "go": all(checks.values())}
    RESULT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    failed = [k for k, v in checks.items() if not v]
    print(f"P4/P5 probe: {len(checks) - len(failed)}/{len(checks)} Go"
          + (f" · failed={failed}" if failed else ""))
    print("main boxes:", main_box, "->", small_box,
          "· avatarImgs:", big.get("avatarImgs"))
    return 0 if out["go"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
