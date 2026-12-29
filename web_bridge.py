# -*- coding: utf-8 -*-
"""桥接层：Qt 前端与既有 Python 后端之间的数据面（P1 只读 + P2 交互闭环）。

分层：
  BridgeData  纯 Python，不 import Qt，可直接单测；P2 起通过 web_runtime.Runtime
              承接联网动作与配置读取，但**凭据只在后端进程内**；
  BridgeApi   QWebChannel 的 QObject 适配，call 处理 JSON 请求，
              openReader 仅打开阅读窗口；原生后台任务不向网页暴露。
              耗时/联网动作走后台线程 + state Signal 推送，不阻塞 UI 线程。

Qt 桥接安全契约：
  · 不监听任何网络端口；QWebChannel 走 Qt 内部 transport；
  · config.json 由后端 collector.load_config 读取，Cookie / SUB / 请求头
    绝不进入返回值，前端数据面仍只有本地库投影与开关的布尔投影；
  · 微博联网动作沿用域名白名单、RequestBudget 全局刹车与「发言不重试」铁律；
    模型调用走独立 llm_client 出口，不携带微博 Cookie、不计入账号级预算；
  · 媒体只下发本地缓存 file:// URI；media_path 走文件名白名单，禁止目录穿越；
    未缓存媒体由人工点击 fetch_media 按需拉取，链接经白名单后交系统浏览器；
  · 二维码只下发 data: URI，不回传任何登录凭据；模型 api_key 只以
    has_api_key 布尔投影，绝不进入前端数据面。
"""
from __future__ import annotations

import json
import re
import threading
import hashlib
from functools import lru_cache
from typing import Any

import agent_bridge
import media_kinds
import quote_parser
import store
import web_runtime
from paths import AVATAR_DIR, MEDIA_DIR, ROOT, media_cache_key

SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
# 与 collector._cached_media_file 的扩展名口径一致；仅查本地文件，不联网。
CACHED_EXTS = media_kinds.LEGACY_EXTS
MAX_PAGE = 200
DEFAULT_PAGE = 60

ACTIONS = ("bootstrap", "groups", "messages", "history_search", "stats", "dates", "users",
           "quotes", "media_path", "media_uri", "focus",
           # P2：未读 / 能力 / 交互闭环
           "mark_read", "unread", "capabilities", "receive_mode", "poll", "send", "export",
           "attachments", "login_start", "login_check", "login_cancel", "intent",
           # 发送成功后的只读回流核对（不重发、不本地回显）
           "send_verify",
           # P4：微博头像同步
           "avatars", "sync_faces", "pick_picture",
           # P6：AI 总结助手、模型配置接口、媒体与链接
           "analyze_preview", "snapshot_text", "cancel_preview", "ai_analyze", "ai_status", "model_config", "model_save",
           "report_tokens", "result_save", "fetch_media", "open_link",
           # P7：任意附件分类、视频预览/播放、文件下载后交系统默认程序
           "open_media", "read_post")

# 需要后台线程执行的动作：联网或文件 I/O，避免阻塞 Qt UI 线程。
# 结果统一经 BridgeApi.state 以 {"type":"task_done","action":...,"result":...} 推送。
ASYNC_ACTIONS = frozenset({
    "poll", "send", "export", "send_verify", "attachments", "login_start",
    "login_check", "login_cancel",
    "sync_faces", "ai_analyze", "model_save", "result_save", "fetch_media", "read_post",
})


def report_tokens(text):
    """只传结构与纯文本；不从报告加载 HTML、图片或外部资源。"""
    if not isinstance(text, str) or len(text) > 100000:
        return {'ok': False}
    try:
        from markdown_it import MarkdownIt
        parser = MarkdownIt('commonmark', {'html': False, 'maxNesting': 32})
        blocks = parser.enable(['table', 'strikethrough']).parse(text)
    except (ImportError, ValueError, RecursionError):
        return {'ok': False}
    out = []
    for block in blocks:
        for t in (block.children if block.type == 'inline' else [block]):
            if len(out) >= 30000:
                return {'ok': False}
            if t.type == 'image':
                out.append(['text', '[图片：' + (t.content or '未加载') + ']'])
            elif t.type in ('softbreak', 'hardbreak', 'hr'):
                out.append(['br' if t.type != 'hr' else 'hr', ''])
            elif t.type in ('code_block', 'fence', 'code_inline'):
                out.append(['code' if t.type == 'code_inline' else 'pre', t.content])
            elif t.nesting:
                extra = t.attrGet('href') if t.tag == 'a' else t.attrGet('start') if t.tag == 'ol' else None
                out.append(['open' if t.nesting == 1 else 'close', t.tag, extra])
            elif t.content:
                out.append(['text', t.content])
    return {'ok': True, 'tokens': out}


class BridgeData:
    """把 services / store / agent_bridge 的既有能力投影成 JSON-ready 结构。"""

    def __init__(self, conn, focus: dict | None = None, runtime=None):
        self._main_conn = conn
        self.focus = focus or agent_bridge.load_focus()
        self.runtime = runtime or web_runtime.Runtime(conn, self.focus)
        self._user_avatars: dict[str, str | None] = {}
        self._group_avatars: dict[str, str | None] = {}
        self._refresh_avatars()

    # ---- 本地头像缓存 ------------------------------------------------
    @property
    def conn(self):
        return getattr(getattr(self.runtime, '_local', None), 'reader', self._main_conn)

    def _avatar_uri(self, key: Any) -> str | None:
        """按缓存文件名返回本地 file:// URI；不存在的返回 None。

        与 media_path 同一安全口径：文件名白名单 + 限定 AVATAR_DIR，绝不下发
        sinaimg.cn 远程地址，前端因此不会发起任何外网图片请求。
        """
        name = str(key or "")
        if not SAFE_NAME.fullmatch(name) or ".." in name:
            return None
        p = (AVATAR_DIR / name).resolve()
        if AVATAR_DIR.resolve() not in p.parents or not p.is_file():
            return None
        try:
            return p.as_uri() + '?v=' + str(p.stat().st_mtime_ns)
        except OSError:
            return None

    def _refresh_avatars(self) -> None:
        self._user_avatars = {uid: self._avatar_uri(key)
                              for uid, key in store.avatar_keys(self.conn).items()}
        self._group_avatars = {gid: self._avatar_uri(key)
                               for gid, key in store.group_avatar_keys(self.conn).items()}

    def avatars(self) -> dict:
        return {"users": {k: v for k, v in self._user_avatars.items() if v},
                "groups": {k: v for k, v in self._group_avatars.items() if v}}

    # ---- 基础查询 ----------------------------------------------------
    def _preview(self, gid):
        row = self.conn.execute('SELECT user, own_content(content) FROM messages '
                                'WHERE group_id=? AND ' + store.CHAT_VISIBLE + ' ORDER BY ts DESC,mid DESC LIMIT 1',
                                (gid,)).fetchone()
        if not row:
            return ''
        sender = str(row[0] or '')
        prefix = sender + '：' if sender and not sender.startswith('uid:') else ''
        return (prefix + (' '.join((row[1] or '').split()) or '[分享内容]'))[:90]

    def groups(self) -> list[dict]:
        """count 是该群归档总条数（用于副标题），unread 才是角标取值的唯一来源。"""
        unread = store.unread_map(self.conn)
        return [{"group_id": g["group_id"], "group_name": g["group_name"],
                 "count": g["n"], "unread": unread.get(g["group_id"], 0),
                 "preview": self._preview(g['group_id']),
                 "avatar": self._group_avatars.get(g["group_id"]),
                 "date_from": g["d0"], "date_to": g["d1"],
                 "source": g["source"]} for g in store.list_groups(self.conn)
                if g['group_id'] != 'demo-group' and g['source'] != 'demo']

    def focus_config(self) -> dict:
        o = self.focus.get("output", {})
        d = self.focus.get("defaults", {})
        ai = self.focus.get("ai") or {}
        return {"sections": list(o.get("sections", [])),
                "topics": [{"name": t.get("name"), "priority": t.get("priority")}
                           for t in self.focus.get("topics", [])],
                "defaults": {"days": d.get("days", 1), "limit": d.get("limit", 3000),
                             "keyword_mode": d.get("keyword_mode", "all")},
                "require_citations": bool(o.get("require_citations", True)),
                "ai": {"sections": list(ai.get("sections") or []),
                       "appendix_sections": list(ai.get("appendix_sections") or [])}}

    def stats(self, group: str | None = None) -> dict:
        s = store.stats(self.conn, group=group)
        a = store.archive_counts(self.conn)
        return {"matched": s["matched"], "total_in_db": s["total_in_db"],
                "date_from": s["date_from"], "date_to": s["date_to"],
                "active_users": s["active_users"],
                "top_users": [{"user": u, "count": n} for u, n in s["top_users"]],
                "by_date": [{"date": d, "count": n} for d, n in s["by_date"]],
                "real": a["real"], "demo": a["demo"]}

    def dates(self, group: str | None = None) -> list[dict]:
        return store.list_dates(self.conn, group=group)

    def users(self, group: str | None = None) -> list[str]:
        return store.list_users(self.conn, group=group)

    # ---- 消息流 ------------------------------------------------------
    def _row_view(self, r: dict) -> dict:
        """只投影渲染所需字段；引用原文按需走 quotes(mid)。

        媒体只下发本地缓存 file:// URI，**不下发 upload.api.weibo.com 远程地址**，
        保证 WebView 前端没有可发起的外网图片请求。
        """
        media = r.get("media") if isinstance(r.get("media"), list) else []
        links = r.get("links") if isinstance(r.get("links"), list) else []
        hint_lines = str(r.get("content") or r.get("own_content") or "").strip().splitlines()
        hint = hint_lines[0][:120] if hint_lines else ""
        views = []
        for m in media:
            if not isinstance(m, dict):
                continue
            hit = media_kinds.classify(media_cache_key(m.get("fid")))
            poster = (media_kinds.classify(media_cache_key(m.get("poster_fid")))
                      if m.get("poster_fid") else None)
            views.append({"kind": m.get("kind"), "fid": m.get("fid"),
                          "key": hit.get("key"), "uri": hit.get("uri"),
                          "available": hit["available"],
                          "category": (hit["category"] if hit["available"]
                                       else media_kinds.guess_category(m.get("kind"), hint)),
                          "name": hit.get("name") or "", "ext": hit.get("ext"),
                          "mime": hit.get("mime"), "size": hit.get("bytes"),
                          "hint": hint,
                          "poster_fid": m.get("poster_fid"),
                          "poster_uri": (poster.get("uri")
                                        if poster and poster["available"] else None)})
        return {"mid": str(r.get("mid", "")), "date": r.get("date"),
                "hhmm": r.get("hhmm"), "time": r.get("time"),
                "user": r.get("user"), "from_uid": str(r.get("from_uid") or ""),
                "avatar": self._user_avatars.get(str(r.get("from_uid") or "")),
                "group_id": r.get("group_id"),
                "group_name": r.get("group_name"), "source": r.get("source"),
                "own": r.get("own_content") or "", "quote_depth": r.get("quote_depth", 0),
                "quote_parsed": bool(r.get("quote_parsed")),
                "media": views, "links": links,
                "msg_type": r.get("msg_type"),
                "is_system": store.is_system_message(r, store.system_senders(self.focus))}

    def messages(self, group: str | None = None, limit: int = DEFAULT_PAGE,
                 offset: int = 0) -> dict:
        """最新 limit 条，返回阅读顺序（旧→新），供只读骨架直接渲染。"""
        try:
            lim = max(1, min(int(limit), MAX_PAGE))
            off = max(0, int(offset))
        except (TypeError, ValueError):
            lim, off = DEFAULT_PAGE, 0
        rows = store.query(self.conn, group=group, latest=True,
                           limit=lim, offset=off)
        views = [self._row_view(r) for r in quote_parser.annotate_rows(rows)]
        return {"rows": views, "count": len(views), "offset": off,
                "limit": lim, "group": group,
                "total": store.count_rows(self.conn, group=group)}

    def _quote_origin(self, r, kind, bounds):
        """沿同群来源链解析；断链时仅保留最后确认的时间上界。"""
        seen = {r['mid']}
        if r['quote_depth'] > 32:
            return None
        for depth in reversed(range(r['quote_depth'])):
            row = self.conn.execute('''SELECT m.* FROM quote_sources q JOIN messages m
                ON m.mid=q.source_mid AND m.group_id=q.group_id
                WHERE q.mid=? AND q.group_id=? AND m.ts<=? AND m.is_noise=0''',
                (r['mid'], r['group_id'], r['ts'])).fetchone()
            if not row or row['mid'] in seen:
                return None
            seen.add(row['mid'])
            parent = quote_parser.annotate(store.row_to_dict(row))
            if parent['quote_depth'] != depth or store.is_system_message(parent, store.system_senders(self.focus)):
                return None
            if depth:
                quoted = quote_parser.quote_text(r['content']).strip()
                if not (quoted.startswith('「') and quoted.endswith('」')):
                    return None
                inner = quoted[1:-1].strip()
                if parent['content'].strip() not in (inner, re.sub(r'^@[^:：\r\n]{1,64}[:：]\s*', '', inner)):
                    return None
            r = parent
            if depth:
                bounds['end'] = r['ts']
        return self._quote_attachment(r, kind)

    @staticmethod
    @lru_cache(maxsize=256)
    def _cached_picture_digest(path, size, modified_ns):
        with path.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').digest()

    @classmethod
    def _candidate_key(cls, value):
        if isinstance(value, str):
            import weibo_reader
            return ('post', weibo_reader.post_id(value))
        if value.get('available'):
            try:
                path = media_kinds.cached_path(value.get('key'))
                if path:
                    stat = path.stat()
                    if stat.st_size:
                        return ('bytes', cls._cached_picture_digest(path, stat.st_size, stat.st_mtime_ns))
            except OSError:
                pass
        return ('fid', str(value['fid']))

    def _quote_candidates(self, group_id, end, kind):
        # 仅读本地，不把任何推测写入来源表。
        field = 'links' if kind == '微博' else 'media'
        rows = self.conn.execute(f'''SELECT * FROM messages WHERE group_id=? AND ts>=? AND ts<?
            AND is_noise=0 AND {field} NOT IN ('','[]') ORDER BY ts DESC,mid DESC''',
            (group_id, end-1800, end))
        result, seen = [], set()
        for row in rows:
            item = store.row_to_dict(row)
            if store.is_system_message(item, store.system_senders(self.focus)):
                continue
            if quote_parser.split_content(item['content'])['parsed']:
                continue
            candidate = self._quote_attachment(item, kind)
            if candidate:
                # 临时候选按阅读目标去重，保留最近一次分享；不影响精确原文。
                unique = []
                for value in candidate[field]:
                    key = self._candidate_key(value)
                    if key not in seen:
                        seen.add(key)
                        unique.append(value)
                if not unique:
                    continue
                candidate[field] = unique
                result.append(candidate)
                if len(result) == 3:
                    break
        return result

    def _quote_attachment(self, r, kind):
        import weibo_reader
        links, media = [], []
        if kind == '微博':
            for url in (r.get('links') or []):
                if not isinstance(url, str) or not url.startswith(('https://','http://')):
                    continue
                try:
                    weibo_reader.post_id(url)
                except ValueError:
                    continue
                if url not in links:
                    links.append(url)
        else:
            media = [m for m in self._row_view(r)['media'] if m['category'] in ('image','gif') and m['fid']]
        if links or media:
            return dict(user=r['user'], hhmm=r['hhmm'], date=r['date'], links=links, media=media)
        return None

    def quotes(self, mid: str) -> dict:
        rows = store.query(self.conn, mids=[str(mid)], limit=1)
        if not rows:
            return {"mid": mid, "found": False, "segments": []}
        r = quote_parser.annotate(rows[0])
        kind = quote_parser.attachment_kind((r['quote_segments'] or [''])[0])
        bounds = {'end': r['ts']}
        origin = self._quote_origin(r, kind, bounds) if kind else None
        candidates = self._quote_candidates(r['group_id'], bounds['end'], kind) if kind and not origin else []
        reason = ''
        if kind and not origin:
            if self.conn.execute('SELECT 1 FROM quote_sources WHERE mid=? AND group_id=?', (r['mid'],r['group_id'])).fetchone():
                reason = '引用链不完整或原附件不可用'
            else:
                reason = '缺少原消息标识'
        return {"mid": mid, "found": True, "depth": r["quote_depth"],
                "placeholder": kind, "origin": origin, "origin_note": reason, "candidates": candidates,
                "segments": r["quote_segments"], "own": r["own_content"]}

    # ---- 本地媒体 ----------------------------------------------------
    def media_uri(self, fid: Any) -> dict:
        """按 fid 反查本地缓存；命中即可直接给前端 file:// URI，零联网零预算。"""
        return media_kinds.classify(media_cache_key(fid))

    def media_path(self, key: str) -> dict:
        """按缓存文件名返回绝对 file:// URI；不存在的返回 available=false。"""
        name = str(key or "")
        if not SAFE_NAME.fullmatch(name) or ".." in name:
            return {"key": name, "available": False, "reason": "invalid_name"}
        p = media_kinds.cached_path(name)
        if p is None:
            return {"key": name, "available": False, "reason": "not_found"}
        return {"key": name, "available": True, "uri": p.as_uri(),
                "bytes": p.stat().st_size}

    def bootstrap(self) -> dict:
        """首屏一次拿全，减少往返。"""
        g = self.groups()
        cur = g[0]["group_id"] if g else None
        import chat_faces
        return {"ok": True, "root": str(ROOT), "groups": g,
                'faces': chat_faces.cached(), 'face_names':['['+n+']' for n in chat_faces.NAMES],
                "focus": self.focus_config(), "stats": self.stats(cur),
                "current_group": cur}

    # ---- 分发 --------------------------------------------------------
    def dispatch(self, action: str, payload: dict | None = None) -> dict:
        p = payload or {}
        try:
            if action not in ACTIONS:
                return {"ok": False, "error": f"unknown action: {action}"}
            if action == "bootstrap":
                return self.bootstrap()
            if action == "groups":
                return {"ok": True, "groups": self.groups()}
            if action == 'history_search':
                from datetime import date
                gid = str(p.get('group') or '')
                day = str(p.get('day') or '')
                term = str(p.get('term') or '').strip()
                if day and date.fromisoformat(day).isoformat() != day:
                    raise ValueError('日期格式应为 YYYY-MM-DD')
                if len(term) > 120:
                    raise ValueError('关键词最多 120 字')
                limit = max(1, min(MAX_PAGE, int(p.get('limit', DEFAULT_PAGE))))
                around = p.get('around')
                rows = store.history_page(self.conn, gid, term=term, day=day,
                                          before=p.get('before'), around=around,
                                          limit=limit if around else limit + 1)
                more = len(rows) > limit or bool(around)
                water = (store.read_state_of(self.conn, gid) or {}).get('last_rowid', 0)
                views = []
                for row in quote_parser.annotate_rows(rows[-limit:]):
                    view = self._row_view(row)
                    view['unread'] = row['arrival'] == 'live' and row['local_seq'] > water
                    views.append(view)
                return {'ok': True, 'rows': views, 'more': more,
                        'total': self.conn.execute('SELECT COUNT(*) FROM messages WHERE group_id=? AND '+store.CHAT_VISIBLE,(gid,)).fetchone()[0] if not (term or day or p.get('before')) else None}
            if action == "messages":
                return {"ok": True, **self.messages(
                    group=p.get("group") or None,
                    limit=p.get("limit", DEFAULT_PAGE),
                    offset=p.get("offset", 0))}
            if action == "stats":
                return {"ok": True, "stats": self.stats(p.get("group") or None)}
            if action == "dates":
                return {"ok": True, "dates": self.dates(p.get("group") or None)}
            if action == "users":
                return {"ok": True, "users": self.users(p.get("group") or None)}
            if action == "quotes":
                return {"ok": True, **self.quotes(p.get("mid", ""))}
            if action == "media_path":
                return {"ok": True, **self.media_path(p.get("key", ""))}
            if action == "media_uri":
                return {"ok": True, **self.media_uri(p.get("fid", ""))}
            if action == "focus":
                return {"ok": True, "focus": self.focus_config()}
            # ---- P2 数据面 ----
            if action == "unread":
                return {"ok": True, **self.runtime.unread()}
            if action == "mark_read":
                if not p.get('group'):
                    return {'ok': False, 'error': '未选择群'}
                return {'ok': True, **self.runtime.mark_read(p['group'], p.get('through_mid'))}
            if action == "capabilities":
                return {"ok": True, "capabilities": self.runtime.capabilities()}
            if action == 'receive_mode':
                return self.runtime.set_receive_mode(p.get('mode'), p.get('confirmed'))
            if action == "poll":
                return self.runtime.poll(p.get('group') or None, timer=bool(p.get('timer')))
            if action == "send":
                if p.get('confirmed') is not True:
                    return {'ok':False,'error':'尚未确认本条消息，未发送'}
                return {"ok": True, **self.runtime.send(
                    str(p.get("group") or ""), str(p.get("text") or ""),
                    fids=p.get("fids") or [],
                    attachment_path=p.get("attachment_path") or None)}
            if action == "send_verify":
                return {"ok": True, **self.runtime.verify_sent(
                    str(p.get('group') or ''), ticket=str(p.get('ticket') or ''))}
            if action == "export":
                return {"ok": True, **self.runtime.export(
                    group=p.get("group") or None,
                    sections=p.get("sections") or None,
                    date_from=p.get("date_from") or None,
                    date_to=p.get("date_to") or None,
                    days=p.get("days", 1), keywords=p.get("keywords") or [],
                    keyword_mode=str(p.get("keyword_mode") or "any"),
                    content_mode=str(p.get("content_mode") or "own"),
                    extra=str(p.get("instruction") or p.get("extra") or ""))}
            if action == 'sync_faces':
                return {'ok':True, **self.runtime.sync_faces()}
            if action == 'pick_picture':
                return self.runtime.pick_picture(str(p.get('group') or ''))
            if action == "attachments":
                return {"ok": True, **self.runtime.attachments(
                    kind=str(p.get("kind") or "image"))}
            if action == "login_start":
                return {"ok": True, **self.runtime.login_start(p.get('expected_owner') if p.get('migrate') is True else None)}
            if action == "login_check":
                return {"ok": True, **self.runtime.login_check()}
            if action == "login_cancel":
                return {"ok": True, **self.runtime.login_cancel()}
            if action == "intent":
                return {"ok": True, **self.runtime.intent(str(p.get("text") or ""))}
            # ---- P4 头像 ----
            if action == "avatars":
                self._refresh_avatars()
                return {"ok": True, **self.avatars()}
            # ---- P6 数据面 ----
            if action == 'cancel_preview':
                return self.runtime.cancel_preview(p.get('snapshot_id'))
            if action == 'snapshot_text':
                return self.runtime.snapshot_text(p.get('snapshot_id'))
            if action == "analyze_preview":
                return {"ok": True, **self.runtime.analyze_preview(p)}
            if action == "ai_status":
                return self.runtime.ai_status()
            if action == "ai_analyze":
                return {"ok": True, **self.runtime.ai_analyze(p)}
            if action == "model_config":
                return {"ok": True, **self.runtime.model_config()}
            if action == "model_save":
                return {"ok": True, **self.runtime.model_save(p)}
            if action == 'report_tokens':
                return report_tokens(p.get('text'))
            if action == "result_save":
                return {"ok": True, **self.runtime.save_result(
                    str(p.get("text") or ""))}
            if action == "read_post":
                return self.runtime.read_post(str(p.get('url') or '')[:2048], p.get('public') is True)
            if action == "fetch_media":
                r = {"ok": True, **self.runtime.fetch_media(p.get("fid", ""))}
                if r.get("ok"):
                    owner = str(p.get("owner_fid") or "").strip()
                    r["is_poster"] = bool(owner and str(r["fid"]) != owner)
                    r["owner_fid"] = owner or r["fid"]
                    if r["is_poster"]:
                        r["poster_uri"] = r.get("uri")
                        r["video_uri"] = media_kinds.classify(
                            media_cache_key(owner)).get("uri")
                    r["size"] = r.get("bytes")
                return r
            if action == "open_media":
                return {"ok": True, **self.runtime.open_media(
                    str(p.get("key") or ""))}
            if action == "open_link":
                return {"ok": True, **self.runtime.open_link(
                    str(p.get("url") or ""))}
            return {"ok": False, "error": "unreachable"}
        except Exception as e:  # noqa: BLE001 - 桥接层不得把异常抛进 Qt 事件循环
            return {"ok": False, "error": web_runtime._public_error(e)}


def make_qt_api(data: BridgeData):
    """返回 QWebChannel 可用的 QObject；Qt 未安装时抛 ImportError（由入口处理）。"""
    from PySide6.QtCore import QObject, Signal, Slot

    class BridgeApi(QObject):
        """单一 call Slot + state Signal；P2 用 state 推任务开始/完成与轮询状态。"""
        state = Signal(str)

        def __init__(self, bridge: BridgeData):
            super().__init__()
            self.bridge = bridge
            if bridge.runtime is not None:
                bridge.runtime.send_progress = lambda gid: self._emit({'type':'send_progress','group':gid})
            self._busy: set[str] = set()
            self._lock = threading.Lock()
            self._closing = False
            self._workers = set()
            self._queries = set()
            from concurrent.futures import ThreadPoolExecutor
            self._reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix='archive-read')
            self._db_path = bridge.conn.execute('PRAGMA database_list').fetchone()[2]

        def pending(self):
            with self._lock:
                return self._busy.copy(), len(self._workers)+len(self._queries)

        def begin_close(self):
            with self._lock:
                self._closing = self.bridge.runtime.closing = True
            self._reader.shutdown(wait=False, cancel_futures=True)

        def _query(self, action, p, rid):
            # 一条本地读取队列；磁盘库使用独立只读快照，不共享写事务。
            with self._lock:
                if self._closing or rid in self._queries or len(self._queries)>=24:
                    return {'ok':False,'error':'查询繁忙或客户端正在关闭'}
                self._queries.add(rid)
            def run():
                import sqlite3
                from pathlib import Path
                reader=None
                try:
                    if self._db_path and action!='report_tokens':
                        reader=sqlite3.connect(Path(self._db_path).as_uri()+'?mode=ro',uri=True,timeout=3)
                        reader.row_factory=sqlite3.Row
                        reader.create_function('own_content',1,quote_parser.own_content,deterministic=True)
                        reader.set_progress_handler(lambda: int(self._closing), 5000)
                        reader.execute('BEGIN')
                        self.bridge.runtime._local.reader=reader
                    return self.bridge.dispatch(action,p)
                except Exception as exc:
                    return {'ok':False,'error':web_runtime._public_error(exc)}
                finally:
                    if reader is not None:
                        self.bridge.runtime._local.__dict__.pop('reader',None)
                        reader.close()
            def done(future):
                try:
                    if not self._closing and not future.cancelled():
                        self._emit({'type':'query_done','id':rid,'result':future.result()})
                finally:
                    with self._lock:
                        self._queries.discard(rid)
            try:
                self._reader.submit(run).add_done_callback(done)
            except RuntimeError:
                with self._lock:
                    self._queries.discard(rid)
                return {'ok':False,'error':'查询已关闭'}
            return {'queued':True}

        def _emit(self, obj: dict) -> None:
            # Qt Signal 跨线程 emit 会排队回主线程，不阻塞工作线程
            self.state.emit(json.dumps(obj, ensure_ascii=False, default=str))

        def submit(self, action: str, payload: dict | None = None, *, completion=None, native_job=None) -> dict:
            """后台执行异步动作；同一动作并发时拒绝第二次，避免重复发言/轮询。"""
            p = payload or {}
            with self._lock:
                if self._closing:
                    return {'ok':False,'accepted':False,'error':'正在退出'}
                if action in self._busy:
                    return {"ok": False, "accepted": False,
                            "error": f"{action} 正在进行中，已忽略重复请求"}
                self._busy.add(action)
            def run():
                try:
                    if self._closing:
                        return
                    if completion is None:
                        self._emit({"type": "task_started", "action": action})
                    result = native_job() if native_job is not None else self.bridge.dispatch(action, p)
                except Exception as e:  # noqa: BLE001
                    result = {"ok": False, "error": web_runtime._public_error(e)}
                finally:
                    with self._lock:
                        self._busy.discard(action)
                if self._closing:
                    return
                if completion is not None:
                    completion(result)
                    return
                self._emit({"type": "task_done", "action": action, "result": result})
                if action == 'poll' and p.get('timer') and result.get('ok'):
                    # 先推送消息，再在后台处理本轮发言人的头像。
                    def refreshed():
                        self.bridge._refresh_avatars()
                        self._emit({'type':'task_done','action':'avatars_updated',
                                    'result':{'avatars':self.bridge.avatars()}})
                    self.bridge.runtime.finish_poll_avatars(refreshed)

            def tracked():
                try:
                    run()
                finally:
                    with self._lock:
                        self._workers.discard(threading.current_thread())
            worker=threading.Thread(target=tracked,daemon=False,name=f'bridge-{action}')
            with self._lock:
                if self._closing:
                    self._busy.discard(action)
                    return {'ok':False,'accepted':False,'error':'正在退出'}
                self._workers.add(worker)
                try:
                    worker.start()
                except (RuntimeError, OSError):
                    self._workers.discard(worker)
                    self._busy.discard(action)
                    return {'ok':False,'accepted':False,'error':'后台任务未启动，请检查系统资源'}
            return {"ok": True, "accepted": True, "action": action}

        @Slot(str, result=bool)
        def openReader(self, url):
            handler = getattr(self, 'reader_handler', None)
            if self._closing or not handler:
                return False
            handler(url[:2048])
            return True

        @Slot(str, result=bool)
        def playVideo(self, key):
            """交独立 Qt 原生播放窗口；不可用时返回 False 由前端降级。"""
            handler = getattr(self, 'video_handler', None)
            if self._closing or not handler:
                return False
            try:
                return bool(handler(str(key or '')[:256]))
            except Exception:  # noqa: BLE001 - 桥接层不得把异常抛进 Qt 事件循环
                return False

        @Slot(str, str, result=str)
        def call(self, action: str, payload: str) -> str:
            try:
                p = json.loads(payload) if payload else {}
                if not isinstance(p, dict):
                    p = {}
            except (ValueError, TypeError):
                p = {}
            if self._closing:
                return json.dumps({'ok':False,'error':'正在退出'})
            rid=p.pop('_requestId',None)
            if action in ('history_search','stats','groups','bootstrap','report_tokens','analyze_preview') and type(rid) is int:
                return json.dumps(self._query(action,p,rid),ensure_ascii=False)
            if action == 'poll':
                p.pop('timer', None)  # 仅 Qt 定时器可标记自动轮询
            if action in ASYNC_ACTIONS:
                return json.dumps(self.submit(action, p),
                                  ensure_ascii=False, default=str)
            return json.dumps(self.bridge.dispatch(action, p),
                              ensure_ascii=False, default=str)

        @Slot(result=str)
        def ping(self) -> str:
            return json.dumps({"ok": True, "api": "web_bridge",
                               "actions": list(ACTIONS),
                               "async_actions": sorted(ASYNC_ACTIONS)},
                              ensure_ascii=False)

    return BridgeApi(data)
