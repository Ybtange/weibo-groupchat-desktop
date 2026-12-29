# -*- coding: utf-8 -*-
"""微博群聊「引用前文」解析层：把 content 拆成本人发言与多轮引用。

真实格式（2026-12-16 全库 5274 条实测）：
    「「「微博」
    - - - - - - - - - - - - - - -
    前几天和同事说…」
    - - - - - - - - - - - - - - -
    所以低端白领不行啊，go blue」
    - - - - - - - - - - - - - - -
    妈呀我还在想 go blue 是啥意思[允悲]

规则：**最后一段独立行分隔线之后的文字，才是该消息发送人本人的发言**；
之前各段均是被引用的前文（他人原话），层级由分隔线出现次数决定。

设计约定：
  · 纯函数，不依赖 tkinter / SQLite / 网络，可被 UI、导出、检索共用；
  · 绝不改写或丢弃原 content，只派生字段，保证 mid 溯源与归档完整性；
  · 分隔符是内容约定而非协议字段，任何异常一律回退全文（parsed=False）。
"""
from __future__ import annotations

import re

DIVIDER = "- - - - - - - - - - - - - - -"
_DIV_LINE = re.compile(r"^[ \t]*" + re.escape(DIVIDER) + r"[ \t]*$", re.MULTILINE)


def split_content(text: str | None) -> dict:
    """拆解单条消息；异常时 own=全文、quotes=[]、parsed=False。"""
    raw = str(text or "")
    fallback = {"own": raw, "quotes": [], "depth": 0,
                "parsed": False, "raw": raw}
    if DIVIDER not in raw:
        return fallback
    parts = _DIV_LINE.split(raw)
    if len(parts) < 2:
        return fallback  # 分隔线夹在正文里，不是独立行
    quotes = [p.strip() for p in parts[:-1]]
    own = parts[-1].strip()
    if not own or not any(quotes):
        return fallback
    return {"own": own, "quotes": quotes, "depth": len(quotes),
            "parsed": True, "raw": raw}


def attachment_kind(segment: str) -> str | None:
    """识别纯占位及网页版 @昵称:占位；昵称不用于确定来源。"""
    body = str(segment or '').strip().lstrip('「').rstrip('」').strip()
    for _ in range(32):
        if not body.startswith('@'):
            break
        stripped = re.sub(r'^@[^:：\r\n]{1,64}[:：]\s*', '', body).lstrip('「')
        if stripped == body:
            return None
        body = stripped
    for name in ('微博', '图片'):
        if body in (name, '[' + name + ']', '【' + name + '】'):
            return name
    return None


def own_content(text: str | None) -> str:
    """该发送人本人的发言；无引用时即原文。"""
    return split_content(text)["own"]


def quote_text(text: str | None) -> str:
    """引用部分全文（按原分隔符拼接，保真，用于「含引用」口径）。"""
    r = split_content(text)
    if not r["parsed"]:
        return ""
    return ("\n" + DIVIDER + "\n").join(r["quotes"])


def annotate(row: dict) -> dict:
    """给 store.query 返回的行补派生字段，不修改原行（返回浅拷贝）。

    字段：own_content / quote_segments / quote_depth / quote_parsed
    """
    r = dict(row)
    s = split_content(r.get("content"))
    r["own_content"] = s["own"]
    r["quote_segments"] = s["quotes"]
    r["quote_depth"] = s["depth"]
    r["quote_parsed"] = s["parsed"]
    return r


def annotate_rows(rows: list[dict]) -> list[dict]:
    return [annotate(r) for r in rows]
