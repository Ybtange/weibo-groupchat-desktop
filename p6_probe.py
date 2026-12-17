# -*- coding: utf-8 -*-
"""P6 交互探针：模型设置弹层、每次分析的二次确认、媒体与链接渲染。

用法：python p6_probe.py
启动一次诊断窗口（--diag-js），真实点击 DOM 按钮后读取 _webapp_shot.json
里的状态做断言；不配置模型、不确认外发、不打开系统浏览器、不联网。
"""
from __future__ import annotations

import json
import pathlib
import subprocess

from win_windows import diag_dir, find_pythonw

ROOT = pathlib.Path(__file__).resolve().parent
DATA = diag_dir(ROOT)
SHOT_INFO = DATA / "_webapp_shot.json"
RESULT = DATA / "p6_probe_result.json"
SHOT = DATA / "_p6_interaction.png"

JS = r"""(function(){
  var u = window.__ui; if(!u){return;} u.diagJs = {};
  u.diagJs.modelBtnInHead = !!document.getElementById('resultCard').querySelector('#btnModelSettings');
  u.diagJs.footNoteGone = !document.getElementById('aiFootNote');
  document.getElementById('btnModelSettings').click();
  setTimeout(function(){
    u.diagJs.modelOpened = !document.getElementById('modelModal').hidden;
    u.diagJs.modelKeyEmpty = document.getElementById('modelKey').value === '';
    var sp = document.getElementById('modelSpec');
    u.diagJs.specVisible = !!sp && sp.getBoundingClientRect().height > 0;
    u.diagJs.specH = sp ? Math.round(sp.getBoundingClientRect().height) : -1;
    u.diagJs.specItems = document.querySelectorAll('#modelSpec > li').length;
    u.diagJs.specNumbered = sp ? getComputedStyle(sp).listStyleType : '';
    u.diagJs.specText = sp ? sp.textContent.replace(/\s+/g,' ').trim() : '';
    u.diagJs.modelFootGone = !document.querySelector('#modelModal .modal-foot');
    u.diagJs.keyNotePlaces = Array.prototype.filter.call(
      document.querySelectorAll('.modal-note,.modal-foot,.spec-list li'),
      function(n){return n.textContent.indexOf('密钥只写入本机 config.json')>=0}).length;
    document.getElementById('btnModelClose').click();
    u.diagJs.modelClosed = document.getElementById('modelModal').hidden;
    document.getElementById('btnAnalyze').click();
    setTimeout(function(){
      u.diagJs.confirmShown = !document.getElementById('confirmModal').hidden;
      u.diagJs.confirmText = (document.getElementById('confirmText')||{}).textContent || '';
      document.getElementById('btnConfirmCancel').click();
      u.diagJs.confirmCancelled = document.getElementById('confirmModal').hidden;
      u.diagJs.noAnalyzeTask = (u.events||[]).indexOf('task_started:ai_analyze') < 0;
      u.diagJs.placeholders = document.querySelectorAll('.media-placeholder').length;
      u.diagJs.links = document.querySelectorAll('.msg-link').length;
      var rt = document.getElementById('resultText');
      u.diagJs.noDimBlock = document.querySelectorAll('#dimHint,.dim-hint,.sec-item,.sec-group,#sectionList').length === 0;
      u.diagJs.resultTips = document.querySelectorAll('#resultText .result-tips li').length;
      u.diagJs.resultText = rt ? rt.textContent.replace(/\s+/g,' ').trim() : '';
    }, 700);
  }, 400);
})()"""


def _example_llm_disabled() -> bool:
    """发布版示例配置必须默认关闭模型；与本机 config.json 是否已接入无关。"""
    try:
        cfg = json.loads((ROOT / "publish" / "config.example.json").read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        return False
    llm = cfg.get("llm") or {}
    return (llm.get("enabled") is False and not llm.get("api_key")
            and not llm.get("base_url"))


def main() -> int:
    pyw = find_pythonw()
    if not pyw:
        print(json.dumps({"go": False, "error": "pythonw.exe 未找到"},
                         ensure_ascii=False))
        return 1
    for f in (SHOT_INFO, SHOT):
        if f.exists():
            f.unlink()
    cmd = [pyw, str(ROOT / "web_app.py"), "--shot", str(SHOT),
           "--auto-quit", "--diag-js", JS]
    try:
        p = subprocess.run(cmd, cwd=str(ROOT), timeout=120,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        rc = p.returncode
    except subprocess.TimeoutExpired:
        rc = -1
    info = json.loads(SHOT_INFO.read_text(encoding="utf-8")) if SHOT_INFO.exists() else {}
    ui = info.get("ui") or {}
    d = ui.get("diagJs") or {}
    checks = {
        "clean_exit": rc == 0,
        "bridge_ready": bool(ui.get("ready")) and not ui.get("error"),
        "ai_head_renamed": ui.get("aiHead") == "AI总结助手",
        "result_card": ui.get("resultCard") is True,
        "model_dialog_exists": ui.get("modelModal") is True,
        "confirm_dialog_exists": ui.get("confirmModal") is True,
        "model_dialog_opens": d.get("modelOpened") is True,
        "model_spec_single_numbered": (d.get("specVisible") is True
                                       and d.get("specItems") == 4
                                       and d.get("specNumbered") == "decimal"
                                       and d.get("modelFootGone") is True
                                       and d.get("keyNotePlaces") == 1
                                       and 0 < int(d.get("specH") or 999) < 240
                                       and "国内外主流模型" in (d.get("specText") or "")),
        "model_btn_in_result_head": d.get("modelBtnInHead") is True,
        "foot_note_removed": d.get("footNoteGone") is True,
        "api_key_never_rendered": d.get("modelKeyEmpty") is True,
        "model_dialog_closes": d.get("modelClosed") is True,
        "analyze_asks_confirm": d.get("confirmShown") is True,
        "confirm_shows_scope": ("语料规模" in (d.get("confirmText") or "")
                                and "每次分析" in (d.get("confirmText") or "")),
        "cancel_closes_dialog": d.get("confirmCancelled") is True,
        "cancel_sends_nothing": d.get("noAnalyzeTask") is True,
        # 全屏媒体已缓存时占位为 0 属正常；有缩略图同样证明媒体链路可用
        "media_placeholders": (int(d.get("placeholders") or 0) > 0
                               or int(ui.get("mediaImgs") or 0) > 0),
        "clickable_links": int(d.get("links") or 0) > 0,
        "dimensions_moved_into_result": (d.get("noDimBlock") is True
                                         and int(d.get("resultTips") or 0) == 3
                                         and "要点概览" in (d.get("resultText") or "")
                                         and "按主题分类" in (d.get("resultText") or "")
                                         and "附注标注" in (d.get("resultText") or "")),
        "export_titles_converged": (len(ui.get("exportTitles") or []) == 2
                                    and all("导出分析语料留档" in t
                                            for t in ui.get("exportTitles"))),
        "llm_not_configured_by_default": _example_llm_disabled(),
    }
    out = {"checks": checks, "diag": d, "ui": {
        k: ui.get(k) for k in ("aiHead", "scopeNote", "analyzeTitle", "exportTitles",
                               "cardNote", "mediaPlaceholders", "msgLinks",
                               "mediaImgs", "resultCard", "modelModal", "confirmModal")},
        "passed": sum(1 for v in checks.values() if v), "total": len(checks)}
    out["go"] = all(checks.values())
    RESULT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"P6 probe: {out['passed']}/{out['total']} " +
          ("Go" if out["go"] else "NO-GO"))
    for k, v in checks.items():
        if not v:
            print("  FAIL", k)
    return 0 if out["go"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
