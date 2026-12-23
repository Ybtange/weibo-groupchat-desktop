# -*- coding: utf-8 -*-
"""WorkBuddy Agent 桥接层：把本地归档整理成可总结、可溯源的结构化上下文包。

用法示例：
  python agent_bridge.py profile
  python agent_bridge.py groups
  python agent_bridge.py context --days 1 --format md
  python agent_bridge.py context --date-to 2026-12-14 --keywords 仓位 --format md --out exports/context.md
  python agent_bridge.py query --group "演示群（合成数据）" --format json --limit 50
  python agent_bridge.py selftest

设计约定：日期计算由本工具完成，不交给模型推断；所有结论可回溯到 mid 与原文。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import quote_parser
import store
from paths import EXPORTS_DIR, FOCUS_PATH, ROOT


def load_focus(path: str | Path | None = None) -> dict:
    p = Path(path) if path else FOCUS_PATH
    with p.open("r", encoding="utf-8") as f:
        return json.load(f)


def resolve_range(conn, group: str | None, days: int,
                  date_from: str | None, date_to: str | None) -> tuple[str, str]:
    """未指定 date_to 时，默认取该群最新归档日，避免离线演示数据落在未来/空白区间。"""
    if not date_to:
        dates = store.list_dates(conn, group)
        date_to = dates[0]["date"] if dates else datetime.now().strftime("%Y-%m-%d")
    if not date_from:
        d0 = datetime.strptime(date_to, "%Y-%m-%d") - timedelta(days=max(1, days) - 1)
        date_from = d0.strftime("%Y-%m-%d")
    return date_from, date_to


def _topic_hits(focus: dict, messages: list[dict]) -> list[dict]:
    topics = sorted(focus.get("topics", []), key=lambda t: t.get("priority", 9))
    out = []
    for t in topics:
        kws = [k.lower() for k in t.get("keywords", [])]
        hits = [m for m in messages
                if any(k in (m.get("display_content") or m.get("content") or "").lower()
                       for k in kws)]
        out.append({"name": t["name"], "priority": t.get("priority", 9),
                    "keywords": t.get("keywords", []), "hits": len(hits)})
    return out


def _topic_of(focus: dict, content: str) -> str | None:
    for t in sorted(focus.get("topics", []), key=lambda t: t.get("priority", 9)):
        if any(k.lower() in (content or "").lower() for k in t.get("keywords", [])):
            return t["name"]
    return None


def display_name_map(conn, group=None) -> dict[str, str]:
    """uid → 群昵称 / 微博昵称；只用于把 uid:xxx 占位替换成可读昵称。"""
    try:
        rows = conn.execute(
            'SELECT uid, group_nick, screen_name FROM user_profiles' + (' WHERE group_id=?' if group else ''),
            (group,) if group else ()).fetchall()
    except Exception:  # noqa: BLE001 - 无资料表时安全降级
        return {}
    out: dict[str, str] = {}
    for r in rows:
        uid = str(r["uid"] or "").strip()
        nick = (str(r["group_nick"] or "").strip()
                or str(r["screen_name"] or "").strip())
        if uid and nick:
            out[uid] = nick
    return out


def display_user_name(user: str | None, names: dict[str, str]) -> str:
    """语料只暴露昵称：uid: 占位查昵称，查不到用固定占位，绝不外泄数字 ID。"""
    u = str(user or "").strip()
    if u.startswith("uid:"):
        return names.get(u[4:].strip()) or "未备注群友"
    return u


def display_top_users(top_users: list, names: dict[str, str]) -> list:
    """统计概览里的 uid: 占位同样换成昵称，并合并同名计数。"""
    merged: dict[str, int] = {}
    for item in top_users or []:
        name, n = item[0], item[1]
        key = display_user_name(name, names)
        merged[key] = merged.get(key, 0) + n
    return sorted(merged.items(), key=lambda x: -x[1])[:8]


def build_context(conn, focus: dict, *, group: str | None = None,
                  date_from: str | None = None, date_to: str | None = None,
                  days: int = 1, users: list[str] | None = None,
                  user_like: str | None = None, keywords: list[str] | None = None,
                  keyword_mode: str = "all", include_noise: bool = False,
                  limit: int | None = None, content_mode: str = "own",
                  keywords_own_only: bool = False,
                  exclude_system: bool = True, day_start: int = 0) -> dict:
    """content_mode=own 时上下文包只收本人发言，引用前文中折不写入语料。

    默认排除系统账号消息（focus.system_senders）：它们不是群成员发言。
    """
    d0, d1 = resolve_range(conn, group, days, date_from, date_to)
    default_limit = int(focus.get("defaults", {}).get("limit", 3000))
    cap = limit if limit is not None else default_limit
    senders = store.system_senders(focus)
    conds = dict(group=group, date_from=d0, date_to=d1, day_start=day_start, users=users,
                 user_like=user_like, keywords=keywords, keyword_mode=keyword_mode,
                 include_noise=include_noise,
                 keywords_own_only=keywords_own_only,
                 exclude_system=exclude_system, system_senders_cfg=senders)
    rows = quote_parser.annotate_rows(store.query(conn, **conds, limit=cap))
    gid = store.resolve_group(conn, group)
    names = display_name_map(conn, gid) if gid else {}
    per_group = {gid: names} if gid else {}
    for r in rows:
        key = r['group_id']
        if key not in per_group:
            per_group[key] = display_name_map(conn, key)
        r['display_user'] = display_user_name(r.get('user'), per_group[key])
        r["display_content"] = (r["own_content"] if content_mode == "own"
                                else r["content"])
    # 与 query 共用 _where() 计数：len(rows) 恰好等于 cap 时无法区分「正好」与「被截断」。
    matched_total = store.count_rows(conn, **conds)
    truncated = bool(cap and matched_total > cap)
    time_range = None
    if day_start:
        start, stop = store.day_bounds(d0, d1, day_start)
        time_range = f'{start:%Y-%m-%d %H:%M} 至 {stop - timedelta(minutes=1):%Y-%m-%d %H:%M}'
    st = store.stats(conn, group=group, date_from=d0, date_to=d1, day_start=day_start,
                     exclude_system=exclude_system, system_senders_cfg=senders)
    from collections import Counter
    # 统计必须与冻结行集相同，不能混入滤除的群成员或其它主题。
    st['top_users'] = Counter(r['display_user'] for r in rows).most_common(8)
    st['by_date'] = sorted(Counter((datetime.fromtimestamp(r['ts']) - timedelta(hours=day_start)).date().isoformat()
                                   for r in rows).items())
    sources = sorted({r["source"] for r in rows})
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "db": str(store.DEFAULT_DB),
        'group': (rows[0]['group_name'] if rows and group else group) or '全部群',
        "time_range": time_range, "day_start": day_start,
        "date_from": d0,
        "date_to": d1,
        "filters": {"users": users, "user_like": user_like,
                    "keywords": keywords, "keyword_mode": keyword_mode,
                    "include_noise": include_noise},
        "sources": sources,
        "matched": len(rows),
        "limit": cap,
        "matched_total": matched_total,
        "truncated": truncated,
        "total_in_db": st["total_in_db"],
        "content_mode": content_mode,
        "keywords_own_only": keywords_own_only,
        "quote_stats": {
            "quoted_messages": sum(1 for r in rows if r["quote_parsed"]),
            "quote_chars": sum(len(quote_parser.quote_text(r["content"])) for r in rows),
            "own_chars": sum(len(r["own_content"]) for r in rows),
        },
        "stats": st,
        "topics": _topic_hits(focus, rows),
        "output_rules": focus.get("output", {}),
        "messages": rows,
    }


def context_to_markdown(ctx: dict, *, external=False) -> str:
    rules = ctx["output_rules"]
    lines: list[str] = []
    lines.append("# 微博群聊上下文包")
    lines.append("")
    lines.append(f"- 生成时间：{ctx['generated_at']}")
    if not external:
        lines.append(f"- 数据来源：本地 SQLite `{Path(ctx['db']).name}`（未上传任何数据）")
    lines.append(f"- 群范围：{ctx['group']}")
    if ctx.get('time_range'):
        lines.append(f"- 时间范围：{ctx['time_range']}（本地时间，每日 04:00 切换统计日）")
    else:
        lines.append(f"- 时间范围：{ctx['date_from']} ~ {ctx['date_to']}（闭区间，由工具计算）")
    lines.append(f"- 命中消息：{ctx['matched']} 条" + ('' if external else f" / 库内共 {ctx['total_in_db']} 条"))
    if ctx.get("truncated"):
        lines.append(f"- 注意：本范围共 {ctx['matched_total']} 条，已按 {ctx['limit']} 条上限截断，"
                     "建议缩小日期范围后重新导出；本文件不是完整归档。")
    lines.append(f"- 数据标记：{', '.join(ctx['sources']) if ctx['sources'] else '无'}"
                 + ("（含 demo 合成数据，非真实群聊）" if "demo" in ctx["sources"] else ""))
    mode = ctx.get("content_mode", "own")
    qs = ctx.get("quote_stats", {})
    lines.append("- 语料口径：" + ("仅本人发言（引用前文已剥离，避免把他人原话归到当前发送人名下）"
                              if mode == "own" else "含引用前文（原始 content 全文）"))
    if qs:
        lines.append(f"- 引用解析：{qs.get('quoted_messages', 0)} 条含引用 · "
                     f"已剥离引用 {qs.get('quote_chars', 0)} 字符 · "
                     f"本人发言 {qs.get('own_chars', 0)} 字符")
    f = ctx["filters"]
    conds = []
    if f["users"]:
        conds.append("发送人=" + "/".join(f["users"]))
    if f["user_like"]:
        conds.append("昵称包含 " + f["user_like"])
    if f["keywords"]:
        conds.append("关键词(" + f["keyword_mode"] + ")=" + "/".join(f["keywords"]))
    lines.append("- 检索条件：" + ("；".join(conds) if conds else "无（仅日期与群）"))
    lines.append("")
    lines.append("## 关注维度（按优先级，命中数为该区间内关键词命中条数）")
    lines.append("")
    for t in ctx["topics"]:
        lines.append(f"- P{t['priority']} **{t['name']}**：命中 {t['hits']} 条；关键词 {' / '.join(t['keywords'][:8])}")
    lines.append("")
    lines.append("## 统计概览")
    lines.append("")
    st = ctx["stats"]
    lines.append("- 每日消息量：" + "、".join(f"{d} {n}条" for d, n in st["by_date"]) if st["by_date"] else "- 每日消息量：无")
    lines.append("- 活跃发言：" + "、".join(f"{u} {n}条" for u, n in st["top_users"]) if st["top_users"] else "- 活跃发言：无")
    lines.append("")
    lines.append("## 消息记录（按时间升序，方括号内为引用锚点）")
    lines.append("")
    cur_date = None
    for number, m in enumerate(ctx["messages"], 1):
        day = ((datetime.fromtimestamp(m['ts']) - timedelta(hours=ctx.get('day_start', 0))).date().isoformat()
               if external and ctx.get('day_start') else m['date'])
        if day != cur_date:
            cur_date = day
            lines.append(f"### {cur_date}")
            lines.append("")
        shown = m.get("display_content") or m["content"]
        topic = _topic_of({"topics": ctx["topics"]}, shown)
        tag = f"（{topic}）" if topic else ""
        ref = f'序号 {number}' if external else f"mid `{m['mid']}`"
        prefix = '' if external else m['date'] + ' '
        lines.append(f"- **[{prefix}{m.get('display_user') or m['user']}]**{tag} {shown}  ·  {ref}")
    lines.append("")
    lines.append("## 总结要求")
    lines.append("")
    sections = rules.get("sections", [])
    lines.append("- 按日升序分段，日期只在每日段首显示一次（## YYYY-MM-DD），引用不带日期。")
    lines.append("- 每日输出结构：" + " / ".join(sections))
    lines.append(f"- 每节要点不超过 {rules.get('max_bullets_per_section', 5)} 条")
    if rules.get("require_citations"):
        lines.append("- 每条结论须附引用锚点 `[发送人昵称]`；只使用群成员昵称，"
                     "禁止输出 uid、用户 ID、mid 或任何数字标识；无原文支撑的内容不得写入")
    else:
        lines.append("- 建议附引用锚点 `[发送人昵称]`")
    lines.append("- 明确区分「群友观点」「事实数据」「待核实信息」，不得臆造或补全未出现的数字")
    lines.append("")
    return "\n".join(lines)


def _print(obj) -> None:
    if isinstance(obj, str):
        print(obj)
    else:
        print(json.dumps(obj, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

    p = argparse.ArgumentParser(description="微博群聊本地归档 → WorkBuddy 总结桥接")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("profile", help="查看当前关注维度配置")
    sub.add_parser("groups", help="列出本地归档的群")
    g = sub.add_parser("dates", help="列出某群的归档日期")
    g.add_argument("--group")
    g = sub.add_parser("users", help="列出某群的发言人")
    g.add_argument("--group")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--group", help="群 ID 或群名；省略表示全部群")
    common.add_argument("--date-from", help="起始日期 YYYY-MM-DD")
    common.add_argument("--date-to", help="结束日期 YYYY-MM-DD；省略取最新归档日")
    common.add_argument("--days", type=int, default=1, help="相对天数（默认 1，配合 --date-to）")
    common.add_argument("--users", nargs="*", help="限定发送人（精确）")
    common.add_argument("--user-like", help="发送人昵称子串")
    common.add_argument("--keywords", nargs="*", help="正文关键词")
    common.add_argument("--keyword-mode", choices=["all", "any"], default=None)
    common.add_argument("--include-noise", action="store_true")
    common.add_argument("--limit", type=int)
    common.add_argument("--content-mode", choices=["own", "full"], default="own",
                        help="上下文包语料口径：own=仅本人发言（默认），full=含引用原文")
    common.add_argument("--keywords-own-only", action="store_true",
                        help="关键词检索只看本人发言，不命中被引用前文")

    q = sub.add_parser("query", parents=[common], help="检索并输出消息")
    q.add_argument("--format", choices=["json", "md"], default="json")

    c = sub.add_parser("context", parents=[common], help="生成 WorkBuddy 可读取的上下文包")
    c.add_argument("--format", choices=["md", "json"], default="md")
    c.add_argument("--out", help="同时写入指定文件（相对路径基于项目目录）")
    c.add_argument("--focus", help="指定自定义 focus.json")

    sub.add_parser("selftest", help="端到端自检")

    args = p.parse_args(argv)
    focus = load_focus(getattr(args, "focus", None))
    conn = store.connect()

    if args.cmd == "profile":
        _print({"profile_name": focus.get("profile_name"),
                "sections": focus.get("output", {}).get("sections"),
                "topics": [{"name": t["name"], "priority": t.get("priority"),
                            "keywords": t.get("keywords")} for t in focus.get("topics", [])],
                "defaults": focus.get("defaults")})
        return 0
    if args.cmd == "groups":
        _print(store.list_groups(conn))
        return 0
    if args.cmd == "dates":
        _print(store.list_dates(conn, args.group))
        return 0
    if args.cmd == "users":
        _print(store.list_users(conn, args.group))
        return 0

    kw_mode = getattr(args, "keyword_mode", None) or focus.get("defaults", {}).get("keyword_mode", "all")
    shared = dict(group=getattr(args, "group", None), date_from=getattr(args, "date_from", None),
                  date_to=getattr(args, "date_to", None), days=getattr(args, "days", 1),
                  users=getattr(args, "users", None), user_like=getattr(args, "user_like", None),
                  keywords=getattr(args, "keywords", None), keyword_mode=kw_mode,
                  include_noise=getattr(args, "include_noise", False),
                  limit=getattr(args, "limit", None),
                  content_mode=getattr(args, "content_mode", "own"),
                  keywords_own_only=getattr(args, "keywords_own_only", False))

    if args.cmd == "query":
        d0, d1 = resolve_range(conn, shared["group"], shared["days"],
                               shared["date_from"], shared["date_to"])
        rows = store.query(conn, group=shared["group"], date_from=d0, date_to=d1,
                           users=shared["users"], user_like=shared["user_like"],
                           keywords=shared["keywords"], keyword_mode=shared["keyword_mode"],
                           include_noise=shared["include_noise"], limit=shared["limit"],
                           keywords_own_only=shared["keywords_own_only"])
        _print(rows if args.format == "json" else "\n".join(
            f"- [{r['date']} {r['user']}] {r['content']}  ·  mid `{r['mid']}`" for r in rows))
        return 0

    if args.cmd == "context":
        ctx = build_context(conn, focus, **shared)
        if ctx.get("truncated"):
            print(f"[警告] 当前导出条目超出 {ctx['limit']} 条限制（本范围共 {ctx['matched_total']} 条，"
                  f"已截断为 {ctx['matched']} 条），建议缩小日期范围。", file=sys.stderr)
        text = context_to_markdown(ctx) if args.format == "md" else json.dumps(ctx, ensure_ascii=False, indent=2)
        if args.out:
            out = Path(args.out)
            if not out.is_absolute():
                out = ROOT / out
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            print(f"[已写入] {out}")
            print(f"[摘要] 群={ctx['group']} 范围={ctx['date_from']}~{ctx['date_to']} 命中={ctx['matched']}条")
        else:
            _print(text)
        return 0

    if args.cmd == "selftest":
        groups = store.list_groups(conn)
        ctx = build_context(conn, focus, days=3)
        md = context_to_markdown(ctx)
        checks = {
            "groups": len(groups),
            "messages": ctx["matched"],
            "topics": len(ctx["topics"]),
            "markdown_chars": len(md),
            "has_citation": "[2026-" in md,
            "has_mid": "mid `" in md,
        }
        _print(checks)
        ok = checks["groups"] > 0 and checks["messages"] > 0 and checks["has_citation"] and checks["has_mid"]
        print("SELFTEST: " + ("PASS" if ok else "FAIL"))
        return 0 if ok else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
