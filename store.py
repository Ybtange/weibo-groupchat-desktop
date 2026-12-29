# -*- coding: utf-8 -*-
"""微博群聊本地归档 - 存储层。

兼容 alloevil/weibo-chat-auto 输出的按日 JSON 归档字段：
output/<群>/weibo_chat_YYYY-MM-DD.json
  {id, from_uid, user, avatar, timestamp, time, date, content, type, pics, share}

所有数据仅落在本机 SQLite，不做任何网络上传。
"""
from __future__ import annotations

import functools
import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from paths import DEFAULT_DB, media_cache_key
import quote_parser

# 进程内单写者：所有写路径（UI 主线程、_realtime_loop、_run_task、CLI）共用
WRITE_LOCK = threading.RLock()
_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY: set[str] = set()


# 系统消息：由群系统账号发出（如「粉丝群」的标识播报、防诈骗提示），
# 不是群成员发言。消息流仍显示（居中灰字），导出/语料默认排除。
SYSTEM_SENDER_UIDS = frozenset({"9000000001"})
SYSTEM_SENDER_NAMES = frozenset({"粉丝群"})


def system_senders(focus: dict | None = None) -> dict:
    """系统消息发送人口径；focus.system_senders 可覆盖，空值回落到内置口径。"""
    cfg = ((focus or {}).get("system_senders") or {})
    if not isinstance(cfg, dict):
        cfg = {}
    uids = frozenset(str(x).strip() for x in (cfg.get("uids") or SYSTEM_SENDER_UIDS)
                     if str(x).strip())
    names = frozenset(str(x).strip() for x in (cfg.get("names") or SYSTEM_SENDER_NAMES)
                      if str(x).strip())
    return {"uids": uids, "names": names}


def is_system_message(row: dict, senders: dict | None = None) -> bool:
    s = senders or system_senders()
    return (str(row.get("from_uid") or "") in s["uids"]
            or str(row.get("user") or "") in s["names"])


def _serialized(fn):
    """保证任意连接发起的写入在进程内串行，避免多写者事务交叉。"""
    @functools.wraps(fn)
    def inner(*args, **kwargs):
        with WRITE_LOCK:
            return fn(*args, **kwargs)
    return inner

SCHEMA = """
CREATE TABLE IF NOT EXISTS quote_sources (
    mid TEXT PRIMARY KEY, group_id TEXT NOT NULL, source_mid TEXT NOT NULL,
    CHECK(mid<>source_mid)
);
CREATE TABLE IF NOT EXISTS messages (
    mid         TEXT PRIMARY KEY,
    group_id    TEXT NOT NULL,
    group_name  TEXT NOT NULL DEFAULT '',
    from_uid    TEXT,
    user        TEXT,
    ts          INTEGER NOT NULL DEFAULT 0,
    time        TEXT,
    date        TEXT NOT NULL,
    content     TEXT NOT NULL DEFAULT '',
    msg_type    INTEGER,
    pics        TEXT NOT NULL DEFAULT '[]',
    share       TEXT,
    source      TEXT NOT NULL DEFAULT 'upstream',
    is_noise    INTEGER NOT NULL DEFAULT 0,
    imported_at TEXT,
    group_nick  TEXT NOT NULL DEFAULT '',
    screen_name TEXT NOT NULL DEFAULT '',
    media       TEXT NOT NULL DEFAULT '[]',
    links       TEXT NOT NULL DEFAULT '[]',
    hhmm        TEXT
);
CREATE INDEX IF NOT EXISTS idx_msg_visible ON messages(group_id, is_noise, ts, mid);
CREATE INDEX IF NOT EXISTS idx_msg_group_date ON messages(group_id, date, ts);
CREATE INDEX IF NOT EXISTS idx_msg_user       ON messages(group_id, user);
CREATE INDEX IF NOT EXISTS idx_msg_noise      ON messages(is_noise);
CREATE TABLE IF NOT EXISTS sync_state (
    group_id     TEXT PRIMARY KEY,
    group_name   TEXT,
    last_mid     TEXT,
    newest_mid   TEXT,
    last_sync_at TEXT,
    note         TEXT
);
CREATE TABLE IF NOT EXISTS user_profiles (
    group_id    TEXT NOT NULL,
    uid         TEXT NOT NULL,
    group_nick  TEXT NOT NULL DEFAULT '',
    screen_name TEXT NOT NULL DEFAULT '',
    avatar_url  TEXT NOT NULL DEFAULT '',   -- 微博头像源地址（仅后端保存，不下发前端）
    avatar_key  TEXT NOT NULL DEFAULT '',   -- data/avatars 下的本地缓存文件名
    updated_at  TEXT,
    PRIMARY KEY (group_id, uid)
);
-- 未读水位：last_rowid = 上次查看该群时库内最大 rowid。
-- rowid 单调分配，比 mid / 秒级时间更适合判定「自上次查看以来新入库」的消息。
CREATE TABLE IF NOT EXISTS read_state (
    group_id     TEXT PRIMARY KEY,
    last_rowid   INTEGER NOT NULL DEFAULT 0,
    last_read_at TEXT
);
"""

# 旧库增量迁移：只增列，绝不改动既有数据
MESSAGE_MIGRATIONS = (
    ("arrival", "TEXT NOT NULL DEFAULT 'live'"),
    ("group_nick",  "TEXT NOT NULL DEFAULT ''"),
    ("screen_name", "TEXT NOT NULL DEFAULT ''"),
    ("media",       "TEXT NOT NULL DEFAULT '[]'"),
    ("links",       "TEXT NOT NULL DEFAULT '[]'"),
    ("hhmm",        "TEXT"),   # 物化「每天时刻」，NULL = 时间格式无法解析
)
# 同步状态增量迁移：last_mid 是「已归档最早 mid」（历史回填水位），
# newest_mid 是「已见最新 mid」（增量轮询水位），两者同表由同一事务维护。
SYNC_MIGRATIONS = tuple((key, 'TEXT') for key in (
    'newest_mid', 'continuous_mid', 'backfill_cursor', 'gap_status', 'backfill_head'))
# 微博头像缓存增量迁移：只增列，旧库的昵称数据保持不变
PROFILE_MIGRATIONS = (("avatar_url", "TEXT NOT NULL DEFAULT ''"),
                      ("avatar_key", "TEXT NOT NULL DEFAULT ''"))

NOISE_PATTERNS = [
    r"领取了.*红包",
    r"发放了.*红包",
    r"签到成功",
    r"^打卡[!！。.]*$",
    r"^\[[^\]]{1,12}\]$",
    r"加入了群聊",
    r"退出了群聊",
    r"撤回了一条消息",
    r"^@全体成员$",
]
NOISE_RE = [re.compile(p) for p in NOISE_PATTERNS]
# 仅聊天视图恢复独立表情与无正文媒体，保留 AI 原有降噪口径。
CHAT_VISIBLE = "(is_noise=0 OR (length(trim(content)) BETWEEN 3 AND 26 AND trim(content) LIKE '[%]') OR (media IS NOT NULL AND media NOT IN ('','[]')))"


def is_noise(content: str) -> bool:
    """判断是否为红包/签到/纯表情等噪声消息。"""
    text = (content or "").strip()
    if len(text) < 2:
        return True
    return any(rx.search(text) for rx in NOISE_RE)


HHMM_RE = re.compile(r"(?:^|\s)(\d{1,2}):(\d{2})")


def _hhmm_of(value) -> str | None:
    """从混杂的 time 文本解析 HH:MM；无法解析返回 NULL，绝不猜成 00:00。"""
    m = HHMM_RE.search(str(value or "").replace("T", " ").strip())
    if not m:
        return None
    h, minute = int(m.group(1)), int(m.group(2))
    return f"{h:02d}:{minute:02d}" if h <= 23 and minute <= 59 else None


def _backfill_hhmm(conn: sqlite3.Connection) -> None:
    """旧库补算物化列，只在 schema 初始化时跑一次。"""
    rows = conn.execute(
        "SELECT mid, time FROM messages WHERE hhmm IS NULL AND time IS NOT NULL"
    ).fetchall()
    payload = [(h, r["mid"]) for r in rows if (h := _hhmm_of(r["time"]))]
    if payload:
        conn.executemany("UPDATE messages SET hhmm=? WHERE mid=?", payload)


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.execute('CREATE INDEX IF NOT EXISTS idx_msg_timeline ON messages(group_id,ts,mid)')
    existing = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
    for name, ddl in MESSAGE_MIGRATIONS:
        if name not in existing:
            conn.execute(f"ALTER TABLE messages ADD COLUMN {name} {ddl}")
    # 物化列的索引必须在增量迁移之后建，否则旧库会在 executescript 阶段报无此列
    conn.execute("CREATE INDEX IF NOT EXISTS idx_msg_hhmm ON messages(date, hhmm)")
    sync_cols = {r[1] for r in conn.execute("PRAGMA table_info(sync_state)")}
    for name, ddl in SYNC_MIGRATIONS:
        if name not in sync_cols:
            conn.execute(f"ALTER TABLE sync_state ADD COLUMN {name} {ddl}")
    profile_cols = {r[1] for r in conn.execute("PRAGMA table_info(user_profiles)")}
    for name, ddl in PROFILE_MIGRATIONS:
        if name not in profile_cols:
            conn.execute(f"ALTER TABLE user_profiles ADD COLUMN {name} {ddl}")
    _backfill_hhmm(conn)
    conn.commit()


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    """打开连接；WAL 让读不阻塞写，schema 迁移每进程每库只跑一次。"""
    path = Path(db_path) if db_path else DEFAULT_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=15)
    conn.row_factory = sqlite3.Row
    # 关键词「仅本人发言」口径：SQL 内直接取最后一个引用分隔线之后的正文
    conn.create_function("own_content", 1, quote_parser.own_content, deterministic=True)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA synchronous=NORMAL")
    key = str(path) if str(path) == ":memory:" else str(path.resolve())
    if key == ":memory:":
        _init_schema(conn)          # 内存库每次都是新库，不能缓存
    else:
        with _SCHEMA_LOCK:
            if key not in _SCHEMA_READY:
                _init_schema(conn)
                _SCHEMA_READY.add(key)
    return conn


def _to_ts(value: Any, fallback_date: str | None = None) -> int:
    """把毫秒/秒时间戳、ISO 或常见中文时间字符串统一为秒级 Unix 时间。"""
    if isinstance(value, (int, float)) and value > 0:
        return int(value // 1000) if value > 10_000_000_000 else int(value)
    if isinstance(value, str):
        s = value.strip()
        if s.isdigit():
            n = int(s)
            return n // 1000 if n > 10_000_000_000 else n
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S",
                    "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M"):
            try:
                return int(datetime.strptime(s, fmt).timestamp())
            except ValueError:
                continue
    if fallback_date:
        try:
            return int(datetime.strptime(fallback_date[:10], "%Y-%m-%d").timestamp())
        except ValueError:
            pass
    return 0


def _first(raw: dict, *keys: str, default: Any = None) -> Any:
    for k in keys:
        v = raw.get(k)
        if v not in (None, "", [], {}):
            return v
    return default


def normalize_row(raw: dict, group_id: str, group_name: str,
                  source: str = "upstream") -> dict | None:
    """把上游归档 JSON 或 webim 接口响应归一化为统一消息行。字段缺失时安全降级。"""
    if not isinstance(raw, dict):
        return None
    mid = _first(raw, "id", "mid", "msg_id", "message_id")
    if mid is None:
        return None

    user = _first(raw, "user", "sender_name", "screen_name", "nickname", "name", default="")
    if isinstance(user, dict):
        user = _first(user, "screen_name", "name", "nickname", default="")
    from_uid = _first(raw, "from_uid", "sender_id", "uid", "from", default="")
    if isinstance(from_uid, dict):
        from_uid = _first(from_uid, "id", "uid", default="")
    # 真实 webim 群消息只有 from_uid，没有昵称；以 uid 前缀作稳定可检索标识
    if not user and from_uid not in (None, ""):
        user = f"uid:{from_uid}"

    content = _first(raw, "content", "text", "msg", "message", "body", default="")
    if isinstance(content, dict):
        content = _first(content, "text", "content", default="")
    content = str(content or "").strip()

    date = str(_first(raw, "date", "msg_date", default="") or "")[:10]
    ts = _to_ts(_first(raw, "timestamp", "created_at", "ts", "time"), fallback_date=date or None)
    if not date and ts:
        date = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    if not date:
        return None

    time_text = str(_first(raw, "time", "created_at", default="") or "")
    if not re.match(r"^\d{4}[-/]\d{2}[-/]\d{2}", time_text) and ts:
        time_text = datetime.fromtimestamp(ts).strftime("%Y/%m/%d %H:%M:%S")
    if not time_text:
        time_text = date + " 00:00:00"

    pics = _first(raw, "pics", "images", default=[]) or []
    if isinstance(pics, str):
        pics = [pics]
    share = _first(raw, "share", "card", default=None)
    msg_type = _first(raw, "type", "msg_type", "media_type", default=0)
    try:
        msg_type = int(msg_type)
    except (TypeError, ValueError):
        msg_type = 0

    # 分享卡片与图片的元信息也纳入可检索正文，避免「上周分享过什么链接」漏检
    searchable = content
    if isinstance(share, dict):
        extra = [str(share.get(k) or "").strip() for k in ("title", "url", "author")]
        extra = [p for p in extra if p and p not in searchable]
        if extra:
            searchable = (searchable + " " + " ".join(extra)).strip()

    group_nick = str(_first(raw, "group_nick", default="") or "")
    screen_name = str(_first(raw, "screen_name", default="") or "")
    media = _first(raw, "media", default=[]) or []
    links = _first(raw, "links", default=[]) or []
    if not isinstance(media, (list, tuple)):
        media = []
    if not isinstance(links, (list, tuple)):
        links = []

    ann = raw.get('annotations')
    source_mid = str(ann.get('source_msg_id') or '') if isinstance(ann, dict) else ''
    return {
        'quote_source': source_mid if re.fullmatch('[1-9][0-9]{0,19}', source_mid) and source_mid != str(mid) and quote_parser.DIVIDER in content else None,
        "mid": str(mid),
        "group_id": str(group_id),
        "group_name": group_name,
        "from_uid": str(from_uid or ""),
        "user": str(user or "未知"),
        "ts": ts,
        "time": time_text,
        "hhmm": _hhmm_of(time_text),
        "date": date,
        "content": searchable,
        "msg_type": msg_type,
        "pics": json.dumps(pics, ensure_ascii=False),
        "share": json.dumps(share, ensure_ascii=False) if isinstance(share, dict) else None,
        "source": source,
        "is_noise": 1 if is_noise(content) else 0,
        "imported_at": datetime.now().isoformat(timespec="seconds"),
        "group_nick": group_nick,
        "screen_name": screen_name,
        "media": json.dumps(list(media), ensure_ascii=False),
        "links": json.dumps(list(links), ensure_ascii=False),
    }


COLUMNS = ("mid", "group_id", "group_name", "from_uid", "user", "ts", "time",
           "date", "content", "msg_type", "pics", "share", "source", "is_noise",
           "imported_at", "group_nick", "screen_name", "media", "links", "hhmm")


@_serialized
def upsert_messages(conn: sqlite3.Connection, rows: Iterable[dict],
                    *, commit: bool = True) -> int:
    """按 mid 去重写入，返回**实际新增**条数。

    已存在消息只补齐可补全的派生字段（群昵称 / 微博昵称 / 媒体 / 链接），
    content、time、mid 等归档字段保持不可变；补齐不计入新增数，避免增量游标误判。
    """
    payload = []
    arrival = {}
    relations = []
    for r in rows:
        if r is None:
            continue
        payload.append(tuple(r.get(c) for c in COLUMNS))
        if r.get('quote_source'):
            relations.append(r)
        if r.get('arrival'):
            arrival[r['mid']] = r['arrival']
    if not payload:
        return 0
    mids = [p[0] for p in payload]
    existing: set[str] = set()
    for i in range(0, len(mids), 400):
        chunk = mids[i:i + 400]
        marks = ",".join("?" for _ in chunk)
        existing.update(r[0] for r in conn.execute(
            f"SELECT mid FROM messages WHERE mid IN ({marks})", chunk))
    new_count = sum(1 for m in mids if m not in existing)
    sql = ("INSERT INTO messages (" + ",".join(COLUMNS) + ") VALUES ("
           + ",".join("?" for _ in COLUMNS) + ") "
           "ON CONFLICT(mid) DO UPDATE SET "
           "group_nick=CASE WHEN excluded.group_nick<>'' THEN excluded.group_nick ELSE messages.group_nick END, "
           "screen_name=CASE WHEN excluded.screen_name<>'' THEN excluded.screen_name ELSE messages.screen_name END, "
           "media=CASE WHEN excluded.media<>'[]' THEN excluded.media ELSE messages.media END, "
           "links=CASE WHEN excluded.links<>'[]' THEN excluded.links ELSE messages.links END, "
           "hhmm=COALESCE(messages.hhmm, excluded.hhmm)")
    conn.executemany(sql, payload)
    save_quote_sources(conn, relations)
    if arrival:
        conn.executemany('UPDATE messages SET arrival=? WHERE mid=?',
                         [(v,k) for k,v in arrival.items() if k not in existing])
    if commit:
        conn.commit()
    return new_count


def save_quote_sources(conn, rows):
    """只关联已归档且群、正文、发送人匹配的回复；随调用方事务提交。"""
    values = [(r['quote_source'], r['mid'], r['group_id'], r['content'], r['from_uid'])
              for r in rows if r and r.get('quote_source') and quote_parser.split_content(r['content'])['parsed']]
    if values:
        conn.executemany('''INSERT OR IGNORE INTO quote_sources(mid,group_id,source_mid)
            SELECT mid,group_id,? FROM messages WHERE mid=? AND group_id=? AND content=? AND from_uid=?''', values)


def row_to_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    for key in ("pics", "share", "media", "links"):
        if d.get(key):
            try:
                d[key] = json.loads(d[key])
            except (ValueError, TypeError):
                d[key] = None
    return d


# 「发言时间（每天的时刻）」已物化为 hhmm 列（入库时解析、旧库迁移回填、有索引）。
# query 与 count_rows 共用 _where()，口径一致；NULL 表示格式无法解析，
# 用 hhmm >= / <= 比较时 NULL 天然不满足，不再被静默错分到 00:00。
TIME_OF_DAY_SQL = "hhmm"


def archive_counts(conn: sqlite3.Connection) -> dict:
    """库中真实 / 演示 / 总条数，供统计视图使用（UI 不再手写 SQL）。"""
    total = int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
    demo = int(conn.execute(
        "SELECT COUNT(*) FROM messages WHERE source='demo' OR group_id='demo-group'"
    ).fetchone()[0])
    return {"total": total, "demo": demo, "real": total - demo}


def page_offset_for_mid(conn: sqlite3.Connection, mid: str,
                        group: str | None, page_size: int) -> int | None:
    """按 MessageFeed.page 的最新优先偏序算出该 mid 所在页的 offset。

    排序规则与 query(latest=True) 的 reverse 结果一致（ts 主序、mid 升序）；
    页号计算与查询同处 store，避免 UI 手写 SQL 与排序语义隐式耦合。
    """
    row = conn.execute("SELECT ts FROM messages WHERE mid=?", (str(mid),)).fetchone()
    if row is None:
        return None
    size = max(1, int(page_size))
    n = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE is_noise=0 "
        "AND group_id=? "
        "AND (ts > ? OR (ts = ? AND mid > ?))",
        (resolve_group(conn, group), row[0], row[0], str(mid))).fetchone()[0]
    return (int(n) // size) * size


def resolve_group(conn, group):
    if not group:
        return group
    value = str(group)
    if value.isdecimal() or conn.execute('SELECT 1 FROM messages WHERE group_id=? LIMIT 1', (value,)).fetchone():
        return value
    # 仅为旧版 CLI 保留唯一名称解析；歧义时绝不混合查询。
    ids = conn.execute('SELECT DISTINCT group_id FROM messages WHERE group_name=? LIMIT 2', (value,)).fetchall()
    if len(ids) > 1:
        raise ValueError('群名不唯一，请使用群 ID')
    return ids[0][0] if ids else value


def day_bounds(date_from, date_to, day_start):
    start = datetime.strptime(date_from, '%Y-%m-%d').replace(hour=day_start)
    stop = datetime.strptime(date_to, '%Y-%m-%d').replace(hour=day_start) + timedelta(days=1)
    if stop <= start:
        raise ValueError('结束日期不能早于起始日期')
    return start, stop


def _where(*, group=None, date_from=None, date_to=None, day_start=0,
          time_from=None, time_to=None, users=None, user_like=None,
          keywords=None, keyword_mode="all", include_noise=False,
          mids=None, keywords_own_only=False,
          exclude_system=False, system_senders_cfg=None) -> tuple[str, list[Any]]:
    """唯一的条件构造处：query() 与 count_rows() 共用，杜绝两处手拼 SQL 漂移。"""
    sql, args = " WHERE 1=1", []
    if group:
        sql += " AND group_id = ?"
        args.append(group)
    if mids:
        sql += " AND mid IN (" + ",".join("?" for _ in mids[:400]) + ")"
        args += [str(m) for m in mids[:400]]
    if day_start:
        start, stop = day_bounds(date_from, date_to, day_start)
        sql += ' AND ts >= ? AND ts < ?'
        args.extend((int(start.timestamp()), int(stop.timestamp())))
        date_from = date_to = None
    if date_from:
        sql += " AND date >= ?"
        args.append(date_from[:10])
    if date_to:
        sql += " AND date <= ?"
        args.append(date_to[:10])
    if time_from:
        sql += f" AND ({TIME_OF_DAY_SQL}) >= ?"
        args.append(time_from[:5])
    if time_to:
        sql += f" AND ({TIME_OF_DAY_SQL}) <= ?"
        args.append(time_to[:5])
    if users:
        sql += " AND user IN (" + ",".join("?" for _ in users) + ")"
        args += list(users)
    if user_like:
        sql += " AND user LIKE ?"
        args.append("%" + user_like + "%")
    if keywords:
        target = "own_content(content)" if keywords_own_only else "content"
        parts = [f"({target} LIKE ? OR user LIKE ?)" for _ in keywords]
        joiner = " AND " if keyword_mode == "all" else " OR "
        sql += " AND (" + joiner.join(parts) + ")"
        for kw in keywords:
            args += ["%" + kw + "%", "%" + kw + "%"]
    if not include_noise:
        sql += " AND is_noise = 0"
    if exclude_system:
        s = system_senders(system_senders_cfg)
        parts, extra = [], []
        if s["uids"]:
            parts.append("(from_uid IS NULL OR from_uid NOT IN ("
                         + ",".join("?" for _ in s["uids"]) + "))")
            extra += list(s["uids"])
        if s["names"]:
            parts.append("(user IS NULL OR user NOT IN ("
                         + ",".join("?" for _ in s["names"]) + "))")
            extra += list(s["names"])
        if parts:
            sql += " AND " + " AND ".join(parts)
            args += extra
    return sql, args


def query(conn: sqlite3.Connection, *, group: str | None = None, day_start=0,
          date_from: str | None = None, date_to: str | None = None,
          time_from: str | None = None, time_to: str | None = None,
          users: list[str] | None = None, user_like: str | None = None,
          keywords: list[str] | None = None, keyword_mode: str = "all",
          include_noise: bool = False, limit: int | None = None,
          order: str = "asc", latest: bool = False,
          mids: list[str] | None = None, offset: int = 0,
          keywords_own_only: bool = False,
          exclude_system: bool = False, system_senders_cfg: dict | None = None) -> list[dict]:
    """组合检索：群 + 闭区间日期 + 时刻区间 + 发送人 + 正文多词（all/any）。

    latest=True 时按时间倒序取最新 limit 条（调用方自行 reverse 成阅读顺序），
    用于聊天视图「打开即见最新消息」；mids 用于自动接收后的增量渲染。
    """
    sql, args = "SELECT * FROM messages", []
    where, wargs = _where(group=resolve_group(conn, group), date_from=date_from, date_to=date_to, day_start=day_start,
                          time_from=time_from, time_to=time_to, users=users,
                          user_like=user_like, keywords=keywords,
                          keyword_mode=keyword_mode,
                          include_noise=include_noise, mids=mids,
                          keywords_own_only=keywords_own_only,
                          exclude_system=exclude_system,
                          system_senders_cfg=system_senders_cfg)
    sql, args = sql + where, args + wargs
    if latest:
        sql += " ORDER BY ts DESC, mid DESC"
    else:
        sql += " ORDER BY ts " + ("DESC" if order == "desc" else "ASC") + ", mid ASC"
    if limit:
        sql += " LIMIT ?"
        args.append(int(limit))
    if offset:
        sql += " OFFSET ?" if limit else " LIMIT -1 OFFSET ?"
        args.append(int(offset))
    rows = [row_to_dict(r) for r in conn.execute(sql, args).fetchall()]
    return list(reversed(rows)) if latest else rows


def history_page(conn, gid, *, before='', around='', term='', day='', limit=60):
    """群内可见消息：稳定的 (ts,mid) 边界，不依赖新增消息后的偏移量。"""
    if not gid or (before and around):
        raise ValueError('请指定单个群和有效的定位方式')
    base = 'SELECT rowid AS local_seq,* FROM messages WHERE group_id=? AND ' + CHAT_VISIBLE
    params = [str(gid)]
    pivot = before or around
    if pivot:
        row = conn.execute('SELECT ts,mid FROM messages WHERE group_id=? AND mid=? AND '+CHAT_VISIBLE,
                           (str(gid), str(pivot))).fetchone()
        if not row:
            raise ValueError('该消息不在当前群的可见记录中')
        if around:
            left = conn.execute(base+' AND (ts,mid)<(?,?) ORDER BY ts DESC,mid DESC LIMIT ?',
                                params + list(row) + [limit//2]).fetchall()
            right = conn.execute(base+' AND (ts,mid)>=(?,?) ORDER BY ts,mid LIMIT ?',
                                 params + list(row) + [limit-len(left)]).fetchall()
            return [row_to_dict(r) for r in left[::-1]+right]
        base += ' AND (ts,mid)<(?,?)'
        params.extend(row)
    if day:
        base += ' AND date=?'
        params.append(day)
    if term:
        base += ''' AND (instr(lower(own_content(content)),lower(?))>0 OR instr(lower(user),lower(?))>0
                     OR from_uid IN (SELECT uid FROM user_profiles WHERE group_id=? AND
                     (instr(lower(group_nick),lower(?))>0 OR instr(lower(screen_name),lower(?))>0)))'''
        params.extend([term, term, str(gid), term, term])
    rows = conn.execute(base+' ORDER BY ts DESC,mid DESC LIMIT ?', params+[limit]).fetchall()
    return [row_to_dict(r) for r in reversed(rows)]


def list_groups(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT m.group_id, (SELECT x.group_name FROM messages x WHERE x.group_id=m.group_id "
        "ORDER BY x.ts DESC, x.mid DESC LIMIT 1) AS group_name, COUNT(*) AS n, "
        "MIN(date) AS d0, MAX(date) AS d1, MIN(source) AS source "
        "FROM messages m GROUP BY m.group_id ORDER BY d1 DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def list_dates(conn: sqlite3.Connection, group: str | None = None) -> list[dict]:
    sql = "SELECT date, COUNT(*) AS n FROM messages WHERE is_noise = 0"
    args: list[Any] = []
    if group:
        sql += " AND group_id = ?"
        args.append(resolve_group(conn, group))
    sql += " GROUP BY date ORDER BY date DESC"
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def list_users(conn: sqlite3.Connection, group: str | None = None) -> list[str]:
    sql = "SELECT DISTINCT user FROM messages WHERE is_noise = 0"
    args: list[Any] = []
    if group:
        sql += " AND group_id = ?"
        args.append(resolve_group(conn, group))
    sql += " ORDER BY user"
    return [r[0] for r in conn.execute(sql, args).fetchall()]


def stats(conn: sqlite3.Connection, group: str | None = None,
          date_from: str | None = None, date_to: str | None = None,
          exclude_system: bool = False,
          system_senders_cfg: dict | None = None, *, day_start=0) -> dict:
    where, args = _where(group=resolve_group(conn,group) if group else None,
        date_from=date_from,date_to=date_to,day_start=day_start,exclude_system=exclude_system,
        system_senders_cfg=system_senders_cfg)
    rows = conn.execute('SELECT user,ts,date FROM messages'+where+' ORDER BY ts,mid',args)
    total = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    by_user: dict[str, int] = {}
    by_date: dict[str, int] = {}
    for r in rows:
        by_user[r["user"]] = by_user.get(r["user"], 0) + 1
        day = ((datetime.fromtimestamp(r['ts']) - timedelta(hours=day_start)).date().isoformat()
               if day_start else r['date'])
        by_date[day] = by_date.get(day, 0) + 1
    return {
        "matched": sum(by_user.values()),
        "total_in_db": total,
        "date_from": next(iter(by_date), None),
        "date_to": next(reversed(by_date), None),
        "active_users": len(by_user),
        "top_users": sorted(by_user.items(), key=lambda x: -x[1])[:8],
        "by_date": sorted(by_date.items()),
    }


def get_sync_state(conn: sqlite3.Connection, group_id: str) -> dict | None:
    r = conn.execute("SELECT * FROM sync_state WHERE group_id = ?", (group_id,)).fetchone()
    return dict(r) if r else None


# ---- 未读水位 -----------------------------------------------------
# 语义：角标 = 「上次查看该群之后新入库」的非演示/演示消息条数，按 group_id 精确归属。
# 首次启动把已有的本地归档全部视为已读（建立基线），因此历史 5000+ 条不会刷成角标。
# 之后自动接收或历史回填写入的消息 rowid 更大，即计入未读；打开群聊后调用
# mark_read 把水位推进到当前最大值，角标归零。
def _group_ids_for(conn: sqlite3.Connection, group: str | None) -> list[str]:
    if group is None:
        return [r[0] for r in conn.execute("SELECT DISTINCT group_id FROM messages")]
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT group_id FROM messages WHERE group_id = ?",
        (resolve_group(conn, group),))]


def _max_rowid(conn: sqlite3.Connection, group_id: str) -> int:
    return int(conn.execute(
        "SELECT COALESCE(MAX(rowid), 0) FROM messages WHERE group_id = ?",
        (group_id,)).fetchone()[0])


@_serialized
def ensure_read_baseline(conn: sqlite3.Connection, *, commit: bool = True) -> int:
    """为尚无已读记录的群建立基线；幂等，只插入不覆盖。返回新建基线的群数。"""
    now = datetime.now().isoformat(timespec="seconds")
    created = 0
    for gid in _group_ids_for(conn, None):
        exists = conn.execute(
            "SELECT 1 FROM read_state WHERE group_id = ?", (gid,)).fetchone()
        if exists:
            continue
        conn.execute(
            "INSERT INTO read_state(group_id, last_rowid, last_read_at) VALUES(?,?,?)",
            (gid, _max_rowid(conn, gid), now))
        created += 1
    if commit:
        conn.commit()
    return created


def unread_map(conn: sqlite3.Connection) -> dict[str, int]:
    """一次查询取回全部群的未读数。

    缺失基线时水位按 0 处理（会把该群全部消息计入未读），因此调用方在
    展示前必须先执行 ensure_read_baseline()；桥接层初始化时已保证这一点。
    """
    rows = conn.execute(
        "SELECT m.group_id, COUNT(*) AS n FROM messages m "
        "LEFT JOIN read_state r ON r.group_id = m.group_id "
        f"WHERE m.rowid > COALESCE(r.last_rowid, 0) AND m.arrival='live' AND {CHAT_VISIBLE} "
        "GROUP BY m.group_id").fetchall()
    return {r["group_id"]: int(r["n"]) for r in rows}


def read_state_of(conn: sqlite3.Connection, group_id: str) -> dict | None:
    r = conn.execute(
        "SELECT * FROM read_state WHERE group_id = ?", (group_id,)).fetchone()
    return dict(r) if r else None


@_serialized
def mark_read(conn: sqlite3.Connection, group: str | None = None,
              *, commit: bool = True, through_mid=None) -> dict[str, int]:
    """仅本机；指定消息时不越过该群已渲染的消息。"""
    now = datetime.now().isoformat(timespec="seconds")
    out: dict[str, int] = {}
    for gid in _group_ids_for(conn, group):
        if through_mid is not None:
            mids = through_mid[:60] if isinstance(through_mid, list) else [through_mid]
            marks = ','.join('?' for _ in mids)
            mx = conn.execute(f'SELECT MAX(rowid) FROM messages WHERE group_id=? AND mid IN ({marks})',
                              [gid, *map(str, mids)]).fetchone()[0]
            if mx is None:
                continue
            prior = conn.execute('SELECT last_rowid FROM read_state WHERE group_id=?', (gid,)).fetchone()
            mx = max(mx, prior[0] if prior else 0)
        else:
            mx = _max_rowid(conn, gid)
        conn.execute(
            "INSERT INTO read_state(group_id, last_rowid, last_read_at) VALUES(?,?,?) "
            "ON CONFLICT(group_id) DO UPDATE SET "
            "last_rowid=excluded.last_rowid, last_read_at=excluded.last_read_at",
            (gid, mx, now))
        out[gid] = mx
    if commit:
        conn.commit()
    return out


@_serialized
def set_sync_state(conn: sqlite3.Connection, group_id: str, group_name: str,
                   last_mid: str | None = None, note: str | None = None,
                   newest_mid: str | None = None, *, commit: bool = True) -> None:
    # 历史回填或旧响应不得倒退设备同步位置；不引用任何已读值。
    if newest_mid is not None:
        prior = str((get_sync_state(conn, group_id) or {}).get('newest_mid') or '')
        if prior.isdecimal() and (not str(newest_mid).isdecimal() or int(prior) > int(newest_mid)):
            newest_mid = None
    conn.execute(
        "INSERT INTO sync_state(group_id, group_name, last_mid, newest_mid, last_sync_at, note) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(group_id) DO UPDATE SET "
        "group_name=excluded.group_name, "
        "last_mid=COALESCE(excluded.last_mid, sync_state.last_mid), "
        "newest_mid=COALESCE(excluded.newest_mid, sync_state.newest_mid), "
        "last_sync_at=excluded.last_sync_at, note=excluded.note",
        (group_id, group_name, last_mid, newest_mid,
         datetime.now().isoformat(timespec="seconds"), note),
    )
    if commit:
        conn.commit()


def known_mids(conn: sqlite3.Connection, mids: list[str]) -> set[str]:
    """批量判定已入库 mid；调用方须保证传入列表已去重且长度可控。"""
    out: set[str] = set()
    for i in range(0, len(mids), 400):
        chunk = [str(m) for m in mids[i:i + 400]]
        marks = ",".join("?" for _ in chunk)
        out.update(r[0] for r in conn.execute(
            f"SELECT mid FROM messages WHERE mid IN ({marks})", chunk))
    return out


def media_fids(conn: sqlite3.Connection) -> dict[str, str]:
    """已收录媒体的「缓存文件名 → 原始 fid」映射，供按文件夹查找附件复用。

    只取库里真实出现过的合法 fid；文件名未命中一律视为本地新素材，
    须经已校准的上行端点取 fid，绝不把任意文件名当凭据发送。
    """
    out: dict[str, str] = {}
    for (raw,) in conn.execute(
            "SELECT media FROM messages WHERE media IS NOT NULL AND media <> '[]'"):
        try:
            items = json.loads(raw) if isinstance(raw, str) else []
        except (ValueError, TypeError):
            continue
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            fid = str(item.get("fid") or "").strip()
            if fid and re.fullmatch(r"[0-9A-Za-z_-]{1,64}", fid):
                out.setdefault(media_cache_key(fid), fid)
    return out


def count_rows(conn: sqlite3.Connection, *, group=None, date_from=None, day_start=0,
               date_to=None, time_from=None, time_to=None,
               users=None, user_like=None, keywords=None,
               keyword_mode="all", include_noise=False,
               keywords_own_only=False, exclude_system=False,
               system_senders_cfg=None) -> int:
    """与 query() 共用 _where() 的计数，避免为取 len 把全表拉进内存。"""
    where, args = _where(group=resolve_group(conn, group), date_from=date_from, date_to=date_to, day_start=day_start,
                         time_from=time_from, time_to=time_to, users=users,
                         user_like=user_like, keywords=keywords,
                         keyword_mode=keyword_mode,
                         include_noise=include_noise,
                         keywords_own_only=keywords_own_only,
                         exclude_system=exclude_system,
                         system_senders_cfg=system_senders_cfg)
    return int(conn.execute("SELECT COUNT(*) FROM messages" + where,
                           args).fetchone()[0])


@_serialized
def upsert_profile(conn: sqlite3.Connection, group_id: str, uid: str,
                   group_nick: str = "", screen_name: str = "",
                   avatar_url: str = "", avatar_key: str = "") -> None:
    """缓存群昵称、微博昵称与头像缓存键；空值不覆盖已有值。"""
    conn.execute(
        "INSERT INTO user_profiles(group_id, uid, group_nick, screen_name, "
        "avatar_url, avatar_key, updated_at) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(group_id, uid) DO UPDATE SET "
        "group_nick=CASE WHEN excluded.group_nick<>'' THEN excluded.group_nick ELSE user_profiles.group_nick END, "
        "screen_name=CASE WHEN excluded.screen_name<>'' THEN excluded.screen_name ELSE user_profiles.screen_name END, "
        "avatar_url=CASE WHEN excluded.avatar_url<>'' THEN excluded.avatar_url ELSE user_profiles.avatar_url END, "
        "avatar_key=CASE WHEN excluded.avatar_key<>'' THEN excluded.avatar_key ELSE user_profiles.avatar_key END, "
        "updated_at=excluded.updated_at",
        (str(group_id), str(uid), group_nick or "", screen_name or "",
         avatar_url or "", avatar_key or "",
         datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()


def profile_map(conn: sqlite3.Connection, group_id: str) -> dict[str, dict]:
    return {r["uid"]: dict(r) for r in conn.execute(
        "SELECT uid, group_nick, screen_name, avatar_url, avatar_key "
        "FROM user_profiles WHERE group_id=?", (str(group_id),))}


def recent_speakers(conn, groups, senders):
    """最近十位不同发言人，先截断再判断缓存，不向第十一位回溯。"""
    ids = tuple(dict.fromkeys(str(g) for g in groups))
    if not ids:
        return {}
    marks = ','.join('?' for _ in ids)
    rows = conn.execute(f'''SELECT from_uid, group_id, user FROM messages
        WHERE group_id IN ({marks}) AND source != 'demo' AND {CHAT_VISIBLE}
        ORDER BY ts DESC,mid DESC''', ids)
    recent = {}
    for row in rows:
        uid = str(row['from_uid'] or '')
        if uid.isascii() and uid.isdecimal() and uid != '0' and not is_system_message(dict(row), senders):
            recent.setdefault(uid, row['group_id'])
            if len(recent) == 10:
                break
    return recent


def avatar_keys(conn: sqlite3.Connection) -> dict[str, str]:
    """uid → 本地头像缓存文件名；跨群去重，同一 uid 的头像不重复下载。"""
    return {r["uid"]: r["avatar_key"] for r in conn.execute(
        "SELECT uid, avatar_key FROM user_profiles WHERE avatar_key<>''")}


def avatar_candidates(conn: sqlite3.Connection, limit: int = 30, *, usable=None, skip=()) -> list[tuple[str, str]]:
    """待补头像的 uid：优先活跃成员，已有缓存的跳过。"""
    try:
        lim = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        lim = 30
    seen = set(skip)
    for uid, key in avatar_keys(conn).items():
        if key and (usable is None or usable(uid, key)):
            seen.add(uid)
    out = []
    for uid, gid in conn.execute('''
        SELECT from_uid,group_id FROM messages WHERE ''' + CHAT_VISIBLE + '''
        GROUP BY from_uid,group_id ORDER BY MAX(ts) DESC,COUNT(*) DESC,from_uid'''):
        if uid and uid.isascii() and uid.isdigit() and uid not in seen and uid != '9000000001':
            out.append((uid,gid))
            seen.add(uid)
            if len(out) >= lim:
                break
    return out


def group_avatar_keys(conn: sqlite3.Connection) -> dict[str, str]:
    """群 ID → 该群最近一位「已有头像缓存」发言人的头像文件名。

    微博 webim 的 query_join_groups 未提供可直接使用的群图标，故以最近活跃成员
    的微博头像作为会话列表代表图；无缓存时前端回退到首字色块。
    """
    out: dict[str, str] = {}
    for g in conn.execute("SELECT DISTINCT group_id FROM messages"):
        gid = str(g["group_id"])
        r = conn.execute(
            "SELECT p.avatar_key FROM messages m JOIN user_profiles p "
            "ON p.group_id=m.group_id AND p.uid=m.from_uid "
            "WHERE m.group_id=? AND p.avatar_key<>'' "
            "ORDER BY m.ts DESC, m.rowid DESC LIMIT 1", (gid,)).fetchone()
        if r:
            out[gid] = r["avatar_key"]
    return out


def display_label(group_nick: str, screen_name: str) -> str:
    """发送人展示格式：群昵称（微博昵称）；缺失时安全降级。"""
    g, s = (group_nick or "").strip(), (screen_name or "").strip()
    if g and s and g != s:
        return f"{g}（{s}）"
    return g or s


@_serialized
def refresh_user_labels(conn: sqlite3.Connection, group_id: str | None = None) -> int:
    """把昵称缓存回填到消息表；只改 user/group_nick/screen_name 三个派生字段。"""
    sql = "SELECT group_id, uid, group_nick, screen_name FROM user_profiles"
    args: list[Any] = []
    if group_id:
        sql += " WHERE group_id = ?"
        args.append(str(group_id))
    changed = 0
    for r in conn.execute(sql, args).fetchall():
        label = display_label(r["group_nick"], r["screen_name"])
        if not label:
            continue
        cur = conn.execute(
            "UPDATE messages SET group_nick=?, screen_name=?, user=? "
            "WHERE group_id=? AND from_uid=?",
            (r["group_nick"], r["screen_name"], label, r["group_id"], r["uid"]),
        )
        changed += cur.rowcount
    conn.commit()
    return changed
