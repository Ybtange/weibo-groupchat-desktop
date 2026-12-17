# -*- coding: utf-8 -*-
"""应用服务层：把同步、消息视图、导出三个用例从 UI 层抽出。

设计目标是让 ChatClient 只负责交互与渲染，不再直接拼 SQL / 拼请求 / 拼上下文包：
  SyncService   统一同步与实时轮询的调用入口
  MessageFeed   当前筛选条件下的消息投影（分页、计数、增量、口径）
  ExportService 统一范围解析、上下文包构建与导出摘要
"""
from __future__ import annotations

import json
from typing import Callable

import agent_bridge
import collector
import store
from paths import EXPORTS_DIR


class SyncService:
    """采集用例入口：cfg 由主线程读取后传入，后台线程只做调用。"""

    def __init__(self, cfg: dict, *, groups: list[dict] | None = None,
                 group: dict | None = None):
        self.cfg = cfg
        self.groups = groups or []
        self.group = group

    def sync_all(self, conn) -> dict:
        return {"synced": [collector.sync_from_api(conn, self.cfg, g)
                          for g in self.groups]}

    def poll(self, conn, group: dict | None = None) -> dict:
        return collector.poll_once(conn, self.cfg, group or self.group or {})


class MessageFeed:
    """当前筛选条件下的消息投影；filters 是无参 callable，返回 store.query 关键字。"""

    def __init__(self, conn, filters: Callable[[], dict]):
        self.conn = conn
        self.filters = filters

    def page(self, limit: int, offset: int = 0) -> list[dict]:
        return store.query(self.conn, **self.filters(),
                           limit=limit, offset=offset, latest=True)

    def rows(self) -> list[dict]:
        return store.query(self.conn, **self.filters())

    def count(self) -> int:
        return store.count_rows(self.conn, **self.filters())

    def by_mids(self, mids: list[str], *, include_noise: bool = False,
                with_filters: bool = True) -> list[dict]:
        kw = self.filters() if with_filters else {}
        return store.query(self.conn, **kw, mids=mids,
                           include_noise=include_noise)


class ExportService:
    """导出用例：范围解析始终交给 agent_bridge.resolve_range，GUI 与 CLI 同口径。"""

    def __init__(self, conn, focus: dict):
        self.conn = conn
        self.focus = focus

    def build(self, *, sections: list[str], group: str | None = None,
              date_from: str | None = None, date_to: str | None = None,
              days: int = 1, user_like: str | None = None,
              keywords: list[str] | None = None, keyword_mode: str = "any",
              extra: str = "", content_mode: str = "own", day_start=0) -> tuple[dict, str]:
        f = json.loads(json.dumps(self.focus))
        f["output"]["sections"] = sections
        ctx = agent_bridge.build_context(
            self.conn, f, group=group, date_from=date_from, date_to=date_to, day_start=day_start,
            days=days, user_like=user_like, keywords=keywords,
            keyword_mode=keyword_mode, content_mode=content_mode,
            keywords_own_only=content_mode == 'own')
        md = agent_bridge.context_to_markdown(ctx)
        if extra:
            md += "\n## 本次附加要求\n\n" + extra + "\n"
        return ctx, md

    def summary(self, ctx: dict, sections: list[str], extra: str,
                shown: int, out_dir=EXPORTS_DIR, range_label: str = "") -> str:
        """导出前显式声明口径，避免「消息流看到 200 条、导出只有一天」。"""
        label = range_label or (
            f"自然日 {ctx['date_from']} ~ {ctx['date_to']}")
        warn = (f"· 注意：条件内共 {ctx['matched_total']} 条，超出 {ctx['limit']} 条上限，"
                "将被截断；建议缩小日期范围。\n"
                if ctx.get("truncated") else "")
        return ("即将导出上下文包：\n\n"
                f"· 日期口径：{label}\n"
                f"· 范围：{ctx['date_from']} ~ {ctx['date_to']}\n"
                f"· 命中：{ctx['matched']} 条消息\n"
                + warn
                + f"· 语料口径：{'仅本人发言（引用前文已剥离）' if ctx.get('content_mode', 'own') == 'own' else '含引用原文（content 全文）'}\n"
                + f"· 章节：{len(sections)} 项（{'、'.join(sections)}）\n"
                f"· 附加要求：{'有' if extra else '无'}\n"
                f"· 输出目录：{out_dir}\n\n"
                f"口径提示：日期一律按自然日（YYYY-MM-DD 闭区间）过滤；"
                f"消息流显示全部日期的最新 {shown} 条，两者范围可能不同。\n\n确认导出？")
