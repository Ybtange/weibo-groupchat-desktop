# -*- coding: utf-8 -*-
"""无 tkinter 依赖的视图模型层：从 ChatClient 抽出的纯逻辑，可独立单测。

拆分层级：app.ChatClient（控件与事件） → viewmodel（状态/候选/文本） → store（SQL）。
本模块不得 import tkinter 或 app，避免再次把领域逻辑绑回上帝对象。
"""
from __future__ import annotations

import time
from datetime import datetime

import agent_bridge


class Freshness:
    """数据新鲜度：上次入库 / 上次成功接收 / 最近一次失败。"""

    def __init__(self):
        self.last_sync_at: float | None = None
        self.last_poll_at: float | None = None
        self.poll_failed_at: float | None = None

    def mark_sync(self) -> None:
        self.last_sync_at = time.time()

    def mark_poll(self, *, failed: bool = False) -> None:
        if failed:
            self.poll_failed_at = time.time()
        else:
            self.last_poll_at = time.time()

    def text(self, *, failed: bool = False) -> str:
        fmt = lambda t: datetime.fromtimestamp(t).strftime("%H:%M")
        parts = []
        if self.last_sync_at:
            parts.append(f"上次入库 {fmt(self.last_sync_at)}")
        if self.last_poll_at:
            parts.append(f"上次接收 {fmt(self.last_poll_at)}")
        if failed and self.poll_failed_at:
            parts.append(f"接收失败 {fmt(self.poll_failed_at)}")
        return "  ·  ".join(parts) or "尚无同步记录"


def stats_text(rows: list[dict], total: int | None, counts: dict,
               focus: dict) -> str:
    """统计概览文本；counts 来自 store.archive_counts，UI 不再手写 SQL。"""
    by_user: dict[str, int] = {}
    by_date: dict[str, int] = {}
    for r in rows:
        by_user[r["user"]] = by_user.get(r["user"], 0) + 1
        by_date[r["date"]] = by_date.get(r["date"], 0) + 1
    topics = agent_bridge._topic_hits(focus, rows)
    lines = [
        f"真实消息      {counts['real']} 条",
        f"演示数据      {counts['demo']} 条",
        f"当前命中      {total if total is not None else len(rows)} 条（显示 {len(rows)}）",
        f"覆盖日期      {len(by_date)} 天",
        f"活跃发言人    {len(by_user)} 人",
        "",
        "发言量（前 5）",
    ]
    lines += [f"  {u}  {n}" for u, n in sorted(by_user.items(), key=lambda x: -x[1])[:5]]
    lines += ["", "主题命中"]
    lines += [f"  P{t['priority']} {t['name']}  {t['hits']}" for t in topics]
    return "\n".join(lines)
