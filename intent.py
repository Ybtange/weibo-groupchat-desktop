# -*- coding: utf-8 -*-
"""对话式 AI 总结的**本地意图编排**（路径 1）：自然语言 → 既有导出口径。

边界（重要）：本模块**不调用任何大模型、不发任何网络请求、不读取凭据**。
它把用户的一句话按确定性规则翻译成客户端已经支持的筛选项（日期区间、
总结章节、附加要求），解析结果显式回填到右栏表单，用户可核对、可手动纠正，
确认后仍走既有的 ExportService → 上下文包 → WorkBuddy Skill 链路。
因此「数据始终留在本机 SQLite，不向外发送」的约定不变。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

DATE_FMT = "%Y-%m-%d"

SECTION_HINTS = {
    "要点速览": ("要点", "速览", "概览", "摘要", "总结"),
    "按主题归类": ("主题", "归类", "分类", "分话题"),
    "待办与承诺": ("待办", "承诺", "任务", "约定", "安排", "跟进"),
    "链接与资料": ("链接", "资料", "文章", "研报", "报告", "分享"),
    "争议与分歧": ("争议", "分歧", "吵架", "不同意见"),
    "风险与待核实": ("风险", "待核实", "存疑", "不确定"),
}

_USAGE = ("我可以按一句话整理导出范围。试试：\n"
          "· 总结最近 3 天\n· 只看待办和争议\n· 关注 仓位 和 ETF\n"
          "· 导出 2026-12-10 到 2026-12-12\n"
          "解析结果会回填到下面的日期与章节，确认后再导出。")


def _dates_from(text: str, today: str) -> tuple[str | None, str | None, list[str]]:
    """返回 (date_from, date_to, 说明列表)；无法判断时返回 (None, None, [])。"""
    t = datetime.strptime(today, DATE_FMT)
    notes: list[str] = []
    pair = re.search(r"(\d{4}-\d{2}-\d{2})\s*(?:到|至|~|-{1,2}|—)\s*(\d{4}-\d{2}-\d{2})", text)
    if pair:
        return pair.group(1), pair.group(2), [f"日期 {pair.group(1)} ~ {pair.group(2)}"]
    one = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    if one:
        return one.group(1), one.group(1), [f"日期 {one.group(1)}"]
    m = re.search(r"(?:最近|近|过去|这)\s*(\d+)\s*(?:天|日)", text)
    if m:
        n = max(1, min(30, int(m.group(1))))
        return (t - timedelta(days=n - 1)).strftime(DATE_FMT), today, [f"最近 {n} 天"]
    if "昨天" in text:
        d = (t - timedelta(days=1)).strftime(DATE_FMT)
        return d, d, ["昨天"]
    if "本周" in text or "这周" in text:
        return (t - timedelta(days=t.weekday())).strftime(DATE_FMT), today, ["本周"]
    if "上周" in text:
        s = t - timedelta(days=t.weekday() + 7)
        return s.strftime(DATE_FMT), (s + timedelta(days=6)).strftime(DATE_FMT), ["上周"]
    if "今天" in text or "今日" in text:
        return today, today, ["今天"]
    if re.search(r"全部日期|所有日期|全量|全部归档|所有消息", text):
        return None, "ALL", ["全部归档日期"]
    return None, None, notes


def _sections_from(text: str, available: list[str]) -> list[str]:
    hits = [s for s in available
            if any(k in text for k in SECTION_HINTS.get(s, ()))]
    if re.search(r"全部章节|所有章节|全维度", text):
        return list(available)
    return hits


def _keywords_from(text: str) -> list[str]:
    out: list[str] = []
    for pat in (r"(?:关注|只看|关于|含|包含|围绕)\s*([^，。,.；;\n]{2,24})",
                r"(?:关键词|关键字)\s*[:：]?\s*([^，。,.；;\n]{2,24})"):
        for m in re.finditer(pat, text):
            chunk = m.group(1).strip()
            for w in re.split(r"[和、与/\s]+", chunk):
                w = w.strip("的了吗呢吧「」\"'")
                if 2 <= len(w) <= 20 and w not in out:
                    out.append(w)
    return out[:5]


def _mode_from(text: str) -> str | None:
    if re.search(r"含引用|带引用|引用原文|完整原文|全文导出|不剥离", text):
        return "full"
    if re.search(r"仅本人发言|去掉引用|剥离引用|不要引用|不看引用", text):
        return "own"
    return None


def parse_intent(text: str, *, today: str | None = None,
                 sections: list[str] | None = None,
                 all_dates: list[str] | None = None) -> dict:
    """把一句话翻译成导出口径；不改动任何状态，返回纯数据供 UI 回填。"""
    today = today or datetime.now().strftime(DATE_FMT)
    available = list(sections or SECTION_HINTS.keys())
    raw = str(text or "").strip()
    d0, d1, notes = _dates_from(raw, today)
    if d1 == "ALL":
        dates = sorted(all_dates or [])
        d0, d1 = (dates[0], dates[-1]) if dates else (today, today)
        notes = [f"全部归档日期（{d0} ~ {d1}）" if dates else "全部归档（库内无日期）"]
    secs = _sections_from(raw, available)
    kws = _keywords_from(raw)
    mode = _mode_from(raw)
    under = bool(notes or secs or kws or mode)
    extra_parts = []
    if kws:
        extra_parts.append("重点关注：" + "、".join(kws))
    m = re.search(r"(?:另外|补充|顺便|并请|请注意)\s*([^。\n]{2,60})", raw)
    if m:
        extra_parts.append(m.group(1).strip())
    extra = "；".join(extra_parts)

    lines = []
    if under:
        lines.append("我理解的范围：")
        if notes:
            lines.append("· " + notes[0])
        else:
            lines.append("· 日期沿用当前表单设置")
        lines.append("· 章节：" + ("、".join(secs) if secs else "沿用当前勾选"))
        if kws:
            lines.append("· 重点关注：" + "、".join(kws))
        if mode:
            lines.append("· 语料口径：" + ("含引用原文" if mode == "full"
                                      else "仅本人发言"))
        lines.append("已回填到日期与章节，可手动调整；确认后点「导出上下文包」，"
                     "再对 WorkBuddy 说「总结群聊」。")
    else:
        lines.append("没能从这句话里确定范围，未改动任何设置。")
        lines.append(_USAGE)
    return {
        "date_from": d0, "date_to": d1, "sections": secs,
        "keywords": kws, "extra": extra, "content_mode": mode,
        "reply": "\n".join(lines), "understood": under,
    }
