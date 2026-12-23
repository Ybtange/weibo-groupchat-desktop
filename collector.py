# -*- coding: utf-8 -*-
"""微博群聊本地归档 - 采集层。

三种数据来源，统一写入 store.py 的 SQLite：
  1. import_upstream() 导入 alloevil/weibo-chat-auto 的 output/ 按日 JSON 归档（推荐）
  2. sync_from_api()    直连 webim 内部接口做 max_mid 增量轮询（需自备 Cookie）
  3. seed_demo()        离线合成数据，用于在没有 Cookie/网络时验证全链路

合规边界：仅归档本人有权查看的群聊；低频请求；失败即停；
发言仅由本人逐条人工确认（单次请求、绝不重试、不本地回显）；
不上传 Cookie 与消息内容到第三方，所有带凭据请求强制 https + 域名白名单。
内部接口不受官方支持，可能随时变更。
"""
from __future__ import annotations
import permissions

import json
import mimetypes
import os
import random
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from urllib.parse import urlparse

import store
import attachment_library
import media_kinds
from budget import BUDGET, BudgetExceeded
from paths import (AUDIT_PATH, AVATAR_DIR, CONFIG_PATH, LINK_RE, MEDIA_DIR,
                    OUTPUT_DIR, avatar_cache_key, media_cache_key)

API_URL = "https://api.weibo.com/webim/groupchat/query_messages.json"
SEND_URL = "https://api.weibo.com/webim/groupchat/send_message.json"
NICK_URL = "https://api.weibo.com/webim/groupchat/query_nick.json"
USER_SHOW_URL = "https://api.weibo.com/webim/2/users/show.json"
CONTACTS_URL = "https://api.weibo.com/webim/2/direct_messages/contacts.json"
MEDIA_BASE = "https://upload.api.weibo.com/2/mss/msget"
RATE_LIMIT_CODES = {"10023", "10024", "429", "10025"}
# 允许 weibo.com 及其子域（api.weibo.com / upload.api.weibo.com），其余一律拒绝
ALLOWED_SUFFIX = "weibo.com"
ALLOWED_HOSTS = {"api.weibo.com", "upload.api.weibo.com", "weibo.com"}
# 媒体下载只允许固定素材域，且不带登录凭据、不跟随重定向
MEDIA_HOSTS = {"upload.api.weibo.com"}
# 微博头像走公开图片 CDN（sinaimg.cn），与带凭据的 api.weibo.com 是两套信任边界：
# 头像请求不带 Cookie、不跟随重定向，主机固定为 sinaimg.cn 及其子域。
AVATAR_HOST_SUFFIX = "sinaimg.cn"
AVATAR_MIME_EXTS = {"image/jpeg": ".jpg", "image/png": ".png",
                    "image/gif": ".gif", "image/webp": ".webp"}
MIN_POLL_SECONDS = 60
MAX_MEDIA_BYTES = 20 * 1024 * 1024
MAX_AVATAR_BYTES = 1 * 1024 * 1024


class CollectorError(Exception):
    """采集层可预期的、需要向用户明示的失败。"""


class StopSafely(CollectorError):
    """未知响应或异常分页：立即停止，不静默丢消息。"""


class SendRejected(StopSafely):
    """服务端明确拒绝，与网络超时区分。"""


class CooldownRequired(CollectorError):
    """触发限流、预算用尽或处于账号级冷却：必须等待，不得重试。"""


class TransientNetworkError(CollectorError):
    """超时/连接类可恢复错误：自动接收可退避重试，历史补齐则安全留待下个周期。"""


class MediaAuthError(CollectorError):
    """素材域鉴权失败（403/40302）：重试无意义，须重新扫码登录更新 Cookie。"""


def _consume_budget(cost: int = 1) -> None:
    """所有外发读取请求（含媒体下载）统一从账号级预算取令牌。"""
    try:
        BUDGET.try_consume(cost)
    except BudgetExceeded as e:
        raise CooldownRequired(
            f"{e.reason}（建议等待 {int(e.wait_seconds)} 秒，已取消本次请求）") from e


def load_config(path: str | Path | None = None) -> dict | None:
    p = Path(path) if path else CONFIG_PATH
    if not p.exists():
        return None
    with p.open("r", encoding="utf-8") as f:
        cfg = json.load(f)
    cookie = (cfg.get("cookie") or "").strip()
    if "SUB=" not in cookie:
        raise CollectorError("config.json 中的 Cookie 缺少 SUB 字段，请重新扫码登录并更新。")
    BUDGET.configure(cfg)
    return cfg


def _iter_message_lists(payload: Any) -> list[dict] | None:
    """从多种可能的接口/归档结构中定位消息数组。"""
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return None
    containers = [payload, payload.get("data"), payload.get("result")]
    for box in containers:
        if not isinstance(box, dict):
            continue
        for key in ("messages", "msg_list", "msgs", "list", "records", "data"):
            v = box.get(key)
            if isinstance(v, list):
                return v
            if isinstance(v, dict):
                nested = _iter_message_lists(v)
                if nested is not None:
                    return nested
    return None


def _read_group_meta(folder: Path) -> str:
    """上游在 output/<群目录>/.group-meta.json 保存原始群名。"""
    meta = folder / ".group-meta.json"
    if meta.exists():
        try:
            with meta.open("r", encoding="utf-8") as f:
                d = json.load(f)
            for k in ("name", "groupName", "originalName", "original_name", "group"):
                if isinstance(d.get(k), str) and d[k]:
                    return d[k]
        except (ValueError, OSError):
            pass
    return folder.name


def import_upstream(conn, output_dir: str | Path | None = None) -> dict:
    """导入 weibo-chat-auto 的按日归档；也兼容任意 weibo_chat_*.json / JSON 数组文件。"""
    root = Path(output_dir) if output_dir else OUTPUT_DIR
    if not root.exists():
        return {"files": 0, "scanned": 0, "inserted": 0, "groups": [], "message": f"目录不存在：{root}"}

    files = sorted(root.rglob("weibo_chat_*.json"))
    if not files:
        files = sorted(root.rglob("*.json"))
    inserted = 0
    scanned = 0
    groups: set[str] = set()
    errors: list[str] = []

    for fp in files:
        if fp.name.startswith(".") or fp.name in ("config.json", "focus.json", "aliases.json"):
            continue
        try:
            with fp.open("r", encoding="utf-8") as f:
                payload = json.load(f)
        except (ValueError, OSError) as e:
            errors.append(f"{fp.name}: {e}")
            continue

        raw_list = _iter_message_lists(payload)
        if raw_list is None:
            errors.append(f"{fp.name}: 未识别的消息结构，已跳过")
            continue
        # 归档日优先取文件名，避免上游字段缺失
        m = re.search(r"(\d{4}-\d{2}-\d{2})", fp.name)
        file_date = m.group(1) if m else ""
        folder = fp.parent
        group_name = _read_group_meta(folder)
        group_id = folder.name if folder != root else "default"
        rows = []
        for raw in raw_list:
            if not isinstance(raw, dict):
                continue
            if file_date and not raw.get("date"):
                raw = dict(raw, date=file_date)
            rows.append(store.normalize_row(raw, group_id, group_name, source="upstream"))
        scanned += len(rows)
        inserted += store.upsert_messages(conn, rows)
        if rows:
            groups.add(group_name)
        store.set_sync_state(conn, group_id, group_name, note="从上游按日归档导入")

    return {
        "files": len(files),
        "scanned": scanned,
        "inserted": inserted,
        "groups": sorted(groups),
        "errors": errors,
    }


def _checked_url(url: str) -> str:
    """带凭据请求的唯一信任边界：HTTPS + 443 + 微博自有域，三者缺一不可。

    历史实现只校验 hostname，导致 http:// / ftp:// / 非标端口都能通过；
    doctor() 又单独用 ALLOWED_HOSTS 判定，出现两套口径。现在统一到此处。
    """
    url = str(url or "").strip()
    p = urlparse(url)
    host = (p.hostname or "").lower()
    if p.scheme.lower() != "https":
        raise CollectorError(
            f"接口协议 {p.scheme or '(空)'!r} 不是 HTTPS；为保护登录凭据，已拒绝发起请求。")
    try:
        port = p.port
    except ValueError as e:
        raise CollectorError("接口地址端口无法解析，已拒绝发起请求。") from e
    if port not in (None, 443):
        raise CollectorError(f"接口端口 {port} 非 443，已拒绝发起请求。")
    if host != ALLOWED_SUFFIX and not host.endswith("." + ALLOWED_SUFFIX):
        raise CollectorError(
            f"接口主机名 {host!r} 不在微博自有域白名单内（允许 {sorted(ALLOWED_HOSTS)}）；"
            "为保护登录凭据，已拒绝发起请求。"
        )
    return url


def _resolve_api_url(cfg: dict) -> str:
    return _checked_url(str(cfg.get("api_url") or API_URL))


def _checked_media_url(url: str) -> str:
    """媒体下载信任边界：HTTPS + 443 + 固定素材域，不接受任意 URL。"""
    url = _checked_url(url)
    host = (urlparse(url).hostname or "").lower()
    if host not in MEDIA_HOSTS:
        raise CollectorError(
            f"媒体主机 {host!r} 不在固定素材域白名单内（允许 {sorted(MEDIA_HOSTS)}），已拒绝下载")
    return url


def _build_headers(cfg: dict) -> dict:
    """统一构造请求头；允许按抓包结果补充字段，但不允许覆盖登录凭据。"""
    headers = {
        "User-Agent": cfg.get("user_agent") or "Mozilla/5.0",
        "Referer": cfg.get("referer") or "https://api.weibo.com/chat",
        "Cookie": cfg["cookie"],
        "Accept": "application/json, text/plain, */*",
    }
    # Cookie 与 Host 属于信任边界，禁止由配置覆盖
    extra = {k: v for k, v in (cfg.get("extra_headers") or {}).items()
             if k.lower() not in ("cookie", "host")}
    headers.update(extra)
    return headers


def safe_get(cfg: dict, url: str, *, params: dict | None = None,
             timeout: float = 15, stream: bool = False):
    """所有携带 Cookie 的 GET 唯一出口；URL 必经白名单校验。"""
    return requests.get(_checked_url(url), params=params, allow_redirects=False,
                        headers=_build_headers(cfg), timeout=timeout, stream=stream)


def _build_media_headers(cfg: dict) -> dict:
    """媒体请求头：只携带最小登录凭据，不合并 extra_headers。

    /2/mss/msget 是私有群聊附件端点，缺 Cookie 会返回
    {"error_code": 40302, "error": "auth failed! auth by Null spi!"}。
    凭据外溢风险改由「固定素材域白名单 + 禁止重定向 + 不合并自定义头」兜住，
    而不是剥离鉴权；Cookie 只会投递给 upload.api.weibo.com。
    """
    return {
        "User-Agent": cfg.get("user_agent") or "Mozilla/5.0",
        "Referer": cfg.get("referer") or "https://api.weibo.com/chat",
        "Cookie": cfg["cookie"],
        "Accept": "image/avif,image/webp,image/apng,image/*,video/*,*/*;q=0.8",
    }


def safe_media_get(cfg: dict, url: str, *, timeout: float = 20, stream: bool = True):
    """媒体下载唯一出口：凭据只投递到固定素材域，禁用重定向，URL 必经白名单。"""
    resp = requests.get(_checked_media_url(url),
                        headers=_build_media_headers(cfg), timeout=timeout,
                        stream=stream, allow_redirects=False)
    if 300 <= resp.status_code < 400:
        raise CollectorError("媒体响应要求重定向，已拒绝跟随（防止凭据/请求外溢到其它主机）")
    return resp


def safe_post(cfg: dict, url: str, *, data: dict | None = None,
              json_body: dict | None = None, files: dict | None = None,
              timeout: float = 15):
    """所有携带 Cookie 的 POST 唯一出口；URL 必经白名单校验。

    不设置 Content-Type，multipart 由 requests 自动生成 boundary。
    """
    kwargs = {"headers": _build_headers(cfg), "timeout": timeout}
    if json_body is not None:
        kwargs["json"] = json_body
    else:
        kwargs["data"] = data
    if files is not None:
        kwargs["files"] = files
    return requests.post(_checked_url(url), allow_redirects=False, **kwargs)


def _api_get(cfg: dict, group_id: str, max_mid: str) -> dict:
    # 按 2026-12 真实 webim 响应校准：生效参数是 count，page_size 会被服务端忽略（恒 20 条）。
    # 只保留 id / max_mid / count 三个最小必需参数。
    params = {
        "id": group_id,
        "max_mid": max_mid,
        "count": cfg.get("page_size", 50),
    }
    # 群消息查询只允许分页参数，不透传已读、ACK 或其他未验证的扩展参数。
    # last_read_mid 仅用于本地观测，不用于任何请求。

    _consume_budget()
    try:
        endpoint = _resolve_api_url(cfg)
        if endpoint != API_URL:
            raise StopSafely('消息详情仅允许标准查询地址，不接受自定义路径或附加参数')
        resp = safe_get(cfg, endpoint, params=params, timeout=15)
    except requests.RequestException as e:
        raise TransientNetworkError(
            f"网络请求失败（可恢复，未写入任何数据）：{e}") from e
    if resp.status_code == 429:
        raise CooldownRequired("HTTP 429：触发限流，进入冷却")
    if resp.status_code != 200:
        raise StopSafely(f"HTTP {resp.status_code}：接口返回异常，已安全停止（响应正文不写入日志）")
    try:
        return resp.json()
    except ValueError as e:
        raise StopSafely("响应不是合法 JSON（可能是登录态失效或接口改版），已安全停止") from e


def fetch_contact_summaries(cfg: dict, *, count: int = 100) -> dict[str, str]:
    """一次拿全会话摘要，返回 {群/会话 ID: 最新 mid}。

    只读取、不写库、不落日志；ID 一律按字符串处理。用于在全群轮询前筛出
    「摘要最新 mid 与本地 newest_mid 相同」的群，避免对每个群都发一次详情请求。
    2026-12-15 实测：count=100 一次返回全部会话，contacts[i].user.id 为会话 ID，
    contacts[i].message.mid 为最新消息 mid。
    """
    _consume_budget()
    try:
        resp = safe_get(cfg, _checked_url(CONTACTS_URL),
                        params={"count": int(count)}, timeout=15)
    except requests.RequestException as e:
        raise TransientNetworkError(f"会话摘要请求失败（可恢复）：{e}") from e
    if resp.status_code == 429:
        raise CooldownRequired("HTTP 429：会话摘要触发限流，进入冷却")
    if resp.status_code != 200:
        raise StopSafely(f"会话摘要 HTTP {resp.status_code}，已安全停止（响应正文不写入日志）")
    try:
        d = resp.json()
    except ValueError as e:
        raise StopSafely("会话摘要不是合法 JSON，已安全停止") from e
    contacts = d.get("contacts") if isinstance(d, dict) else None
    if not isinstance(contacts, list):
        raise StopSafely("会话摘要缺少 contacts 数组，接口可能已改版，已安全停止")
    out: dict[str, str] = {}
    for c in contacts:
        if not isinstance(c, dict):
            continue
        u = c.get("user") if isinstance(c.get("user"), dict) else {}
        m = c.get("message") if isinstance(c.get("message"), dict) else {}
        gid = str(u.get("id") or u.get("idstr") or "")
        mid = str(m.get("mid") or m.get("idstr") or m.get("id") or "")
        if gid.isdigit() and mid.isdigit():
            out[gid] = mid
    return out


def _check_payload(payload: dict, cfg: dict) -> None:
    """统一校验 webim 响应。真实接口成功标志为顶层 result=true + 顶层 messages，
    并不使用旧版 ok=1 / data.messages 包裹；失败时必须安全停止而非静默当空页。"""
    if not isinstance(payload, dict):
        raise StopSafely("响应不是 JSON 对象，已安全停止")
    code = str(payload.get("error_code") or payload.get("code") or payload.get("errno") or "0")
    if code == "21301":
        raise StopSafely("微博认证失败（21301），登录可能已过期。请点击左上角图标，用原账号重新扫码登录。")
    if code in RATE_LIMIT_CODES:
        raise CooldownRequired(f"业务错误码 {code}：需冷却 {cfg.get('cooldown_minutes', 60)} 分钟")
    if code not in ("0", "200", "1", ""):
        raise StopSafely(f"未知业务错误码 {code}：已安全停止，请人工检查接口状态")
    if payload.get("result") is False or payload.get("ok") == 0:
        raise StopSafely("接口返回 result=false / ok=0：登录态可能失效或接口改版，已安全停止")


# ---------- 统一分页、补洞与游标事务 ----------
def _rows_from_payload(payload: dict, gid: str, gname: str, source: str) -> list[dict]:
    """响应 → 归一化消息行；找不到消息数组时按接口改版安全停止。"""
    raw_list = _iter_message_lists(payload)
    if raw_list is None and not (payload.get("ok") == 0 or payload.get("data") in ({}, None)):
        raise StopSafely("响应中找不到消息数组，接口可能已改版，已安全停止")
    rows = [store.normalize_row(enrich_raw(r), gid, gname, source=source)
            for r in (raw_list or []) if isinstance(r, dict)]
    return [r for r in rows if r]


def _older_cursor(payload: dict, rows: list[dict]) -> str:
    """由响应游标或本页最小 mid 推导下一页 max_mid（历史方向）。"""
    box = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    cur = (box.get("next_max_mid") or box.get("max_mid")
           or payload.get("next_max_mid") or "")
    if rows:
        cur = cur or str(min((r["mid"] for r in rows),
                             key=lambda x: int(x) if x.isdigit() else 0))
    return str(cur)


def _newest_mid(mids: list[str]) -> str | None:
    if not mids:
        return None
    return max(set(mids), key=lambda x: int(x) if x.isdigit() else 0)


def _oldest_mid(mids: list[str]) -> str | None:
    if not mids:
        return None
    return min(set(mids), key=lambda x: int(x) if x.isdigit() else 0)


def _commit_batch(conn, rows: list[dict], gid: str, gname: str, *,
                  last_mid: str | None = None, newest_mid: str | None = None,
                  note: str | None = None) -> int:
    """消息入库与两条水位推进置于同一事务，且持进程级写锁直到提交。"""
    with store.WRITE_LOCK:
        with conn:
            for item in rows:
                item['arrival'] = 'history'
            added = store.upsert_messages(conn, rows, commit=False)
            if last_mid or newest_mid or note:
                store.set_sync_state(conn, gid, gname, last_mid=last_mid,
                                     newest_mid=newest_mid, note=note, commit=False)
    return added


# ---------- 媒体与链接（按真实 webim 字段校准） ----------
def media_url(fid: Any) -> str:
    """图片 / GIF / 视频统一下载地址，来自 webim 前端 bundle 实测。"""
    return f"{MEDIA_BASE}?source=209678993&fid={fid}"


def _is_sticker(raw: dict, ann: dict, mt: int) -> bool:
    """保守识别表情包：annotations 表情标记 / 顶层表情字段 / [表情] 占位正文。"""
    blob = json.dumps(ann, ensure_ascii=False).lower()
    if any(k in blob for k in ("sticker", "emoticon", "emoji", "doutu", "表情")):
        return True
    if any(raw.get(k) for k in ("sticker", "emoticon", "emoji", "sticker_id")):
        return True
    txt = str(raw.get("content") or "").strip()
    return (mt in (1, 0) and txt.startswith("[") and txt.endswith("]")
            and len(txt) <= 16)


def extract_media_links(raw: dict) -> tuple[list[dict], list[str]]:
    """解析 fids / video_pic_fid / url_objects / 正文 URL / data.cases.scheme。"""
    if not isinstance(raw, dict):
        return [], []
    media: list[dict] = []
    links: list[str] = []
    ann = raw.get("annotations") if isinstance(raw.get("annotations"), dict) else {}
    try:
        mt = int(raw.get("media_type") or 0)
    except (TypeError, ValueError):
        mt = 0
    sticker = _is_sticker(raw, ann, mt)
    fids = raw.get("fids") if isinstance(raw.get("fids"), list) else []
    for fid in fids[:12]:
        if not fid:
            continue
        kind = "video" if mt == 10 else ("sticker" if sticker else "image")
        item = {"kind": kind, "fid": str(fid), "url": media_url(fid)}
        if kind == "video" and ann.get("video_pic_fid"):
            pf = ann["video_pic_fid"]
            item["poster"] = media_url(pf)
            item["poster_fid"] = str(pf)
        media.append(item)
    for obj in (raw.get("url_objects") or []):
        if not isinstance(obj, dict):
            continue
        for key in ("url_ori", "url_short", "url_long"):
            u = str(obj.get(key) or "")
            if u.startswith("http"):
                links.append(u)
        info = obj.get("info")
        if isinstance(info, dict):
            for key in ("url_long", "url_short"):
                u = str(info.get(key) or "")
                if u.startswith("http"):
                    links.append(u)
    links.extend(LINK_RE.findall(str(raw.get("content") or "")))
    data = raw.get("data")
    if isinstance(data, dict) and isinstance(data.get("cases"), dict):
        scheme = str(data["cases"].get("scheme") or "")
        if scheme.startswith("http"):
            links.append(scheme)
    return media[:12], list(dict.fromkeys(links))[:20]


def enrich_raw(raw: dict) -> dict:
    media, links = extract_media_links(raw)
    return dict(raw, media=media, links=links)


# 历史缓存扩展名兜底；新落盘一律经 media_kinds 探测并写入索引。
_CACHED_EXTS = media_kinds.LEGACY_EXTS


def _cached_media_file(key: str, root: Path | None = None) -> tuple[Path, str] | None:
    """本地已有缓存时返回 (路径, mime)，零联网零预算。

    优先读 media_kinds 索引（可还原真实文件名与类别），
    无索引时退回扩展名扫描兼容历史缓存；.part 半成品不参与命中。
    """
    base = root or MEDIA_DIR
    meta = media_kinds.get_meta(key, base)
    ext = str((meta or {}).get("ext") or "")
    cands = ([ext] if ext else []) + [e for e in _CACHED_EXTS if e != ext]
    for e in cands:
        p = base / f"{key}{e}"
        if p.is_file() and p.stat().st_size > 0:
            mime = str((meta or {}).get("mime") or media_kinds.MIME_BY_EXT.get(e, ""))
            return p, mime
    return None


def download_media(cfg: dict, fid: Any, url: str | None = None) -> dict:
    """按需下载任意附件到 data/media 缓存。

    msget 用同一端点返回图片 / GIF / 视频 / 普通文件，真实类型由
    Content-Disposition 文件名、Content-Type 与响应体 magic 共同判定；
    仍遵守固定素材域白名单、最小 Cookie、账号级预算与 20 MB 上限，失败不重试。
    """
    key = media_cache_key(fid)
    hit = _cached_media_file(key)
    if hit:  # 先查缓存再联网：命中缓存不应消耗预算，也不该被 403 影响
        path, mime = hit
        meta = media_kinds.get_meta(key, MEDIA_DIR) or {}
        ext = path.suffix.lower()
        return {"path": path, "mime": mime, "cached": True,
                "bytes": path.stat().st_size,
                "category": media_kinds.category_from_meta(meta, ext),
                "ext": ext, "name": str(meta.get("name") or path.name)}
    target = _checked_media_url(str(url or media_url(fid)))
    _consume_budget()  # 媒体懒加载同样占用账号级请求预算，避免成为全局刹车盲区
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        resp = safe_media_get(cfg, target, timeout=20, stream=True)
    except requests.RequestException as e:
        raise CollectorError(f"媒体下载失败：{type(e).__name__}") from e
    tmp = MEDIA_DIR / f"{key}.part"
    try:
        if resp.status_code == 403:
            raise MediaAuthError(
                "媒体鉴权失败（HTTP 403 / 40302）：登录态可能已失效，请重新扫码登录")
        if resp.status_code != 200:
            raise CollectorError(f"媒体下载失败（HTTP {resp.status_code}）")
        mime = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        name = media_kinds.parse_filename(resp.headers.get("content-disposition") or "")
        total = 0
        head = b""
        exceeded = False
        with tmp.open("wb") as f:
            for chunk in resp.iter_content(65536):
                if not chunk:
                    continue
                if not head:
                    head = bytes(chunk[:64])
                total += len(chunk)
                if total > MAX_MEDIA_BYTES:
                    exceeded = True
                    break
                f.write(chunk)
        if exceeded:
            raise CollectorError("媒体超过 20 MB 上限，已停止下载")
        if total == 0:
            raise CollectorError("媒体内容为空")
        # 端点可能用 HTTP 200 回一个 JSON 错误体，不能当附件落盘
        if mime == "application/json" and head.startswith(b"{") and b"error" in head[:256]:
            raise CollectorError("媒体接口返回错误体，已拒绝保存")
        category, ext, final_mime = media_kinds.sniff(head, mime, name)
        path = MEDIA_DIR / f"{key}{ext}"
        if path.exists() and path.stat().st_size > 0:
            return {"path": path, "mime": final_mime, "cached": True,
                    "bytes": path.stat().st_size, "category": category,
                    "ext": ext, "name": name or path.name}
        os.replace(tmp, path)
        meta = {"fid": key, "name": name or path.name, "ext": ext,
                "mime": final_mime, "category": category, "bytes": total}
        media_kinds.put_meta(key, meta, MEDIA_DIR)
        return {"path": path, "mime": final_mime, "cached": False,
                "bytes": total, "category": category, "ext": ext,
                "name": meta["name"]}
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        resp.close()


# ---------- 群昵称 + 微博昵称 ----------
def sync_sender_profiles(conn, cfg: dict, group: dict, *, uids=None,
                         refresh_nicks: bool = False, max_users: int = 30) -> dict:
    """群昵称来自 query_nick.json，微博昵称来自 2/users/show.json，缓存到 user_profiles。"""
    gid = str(group.get("id") or "")
    result = {"nicks": 0, "resolved": 0, "failed": 0, "labels": 0}
    if not gid.isdigit():
        return result
    if refresh_nicks:
        try:
            _consume_budget()
            d = safe_get(cfg, NICK_URL, params={"gid": gid}, timeout=12).json()
            for item in (d.get("nick_infos") or []):
                if not isinstance(item, dict):
                    continue
                uid, nick = str(item.get("uid") or ""), str(item.get("nick") or "")
                if uid.isdigit() and nick:
                    store.upsert_profile(conn, gid, uid, group_nick=nick)
                    result["nicks"] += 1
        except (CooldownRequired, requests.RequestException, ValueError):
            pass  # 昵称解析失败或预算不足不阻断归档
    profiles = store.profile_map(conn, gid)
    targets = [str(u) for u in (uids if uids is not None else profiles.keys())]
    targets = [u for u in targets if u.isdigit()
               and not (profiles.get(u) or {}).get("screen_name")][:max_users]
    for uid in targets:
        if not cfg.get('_detail_allowed', lambda: True)():
            break
        try:
            _consume_budget()
            d = safe_get(cfg, USER_SHOW_URL, params={"uid": uid}, timeout=10).json()
            name = str(d.get("screen_name") or d.get("name") or "")
            if name:
                store.upsert_profile(conn, gid, uid, screen_name=name, avatar_url=avatar_url_of(d))
                result["resolved"] += 1
            else:
                result["failed"] += 1
        except CooldownRequired:
            break  # 预算/冷却命中：本轮昵称解析就此打住，不重试
        except (requests.RequestException, ValueError):
            result["failed"] += 1
        time.sleep(0.25)
    result["labels"] = store.refresh_user_labels(conn, gid)
    return result


# ---------- 微博头像（公开 CDN，无凭据） ----------
def _checked_avatar_url(url: str) -> str:
    """头像下载信任边界：HTTPS + 443 + sinaimg.cn 自有子域，且请求不带 Cookie。"""
    url = str(url or "").strip()
    p = urlparse(url)
    host = (p.hostname or "").lower()
    if p.scheme.lower() != "https":
        raise CollectorError(f"头像协议 {p.scheme or '(空)'!r} 不是 HTTPS，已拒绝下载")
    try:
        port = p.port
    except ValueError as e:
        raise CollectorError("头像地址端口无法解析，已拒绝下载") from e
    if port not in (None, 443):
        raise CollectorError(f"头像端口 {port} 非 443，已拒绝下载")
    if host != AVATAR_HOST_SUFFIX and not host.endswith("." + AVATAR_HOST_SUFFIX):
        raise CollectorError(f"头像主机 {host!r} 不在 {AVATAR_HOST_SUFFIX} 白名单内，已拒绝下载")
    return url


def avatar_url_of(payload: dict) -> str:
    """从 2/users/show.json 取头像地址；统一升到 HTTPS 供白名单校验。"""
    if not isinstance(payload, dict):
        return ""
    for key in ("avatar_hd", "avatar_large", "profile_image_url"):
        u = str(payload.get(key) or "").strip()
        if u.startswith("http://"):
            u = "https://" + u[len("http://"):]
        if u.startswith("https://"):
            return u
    return ""


def valid_avatar(path: Path) -> bool:
    """检查大小和实际可解码性，避免损坏文件永久阻止头像补齐。"""
    try:
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_AVATAR_BYTES:
            return False
        from PySide6.QtGui import QImageReader
        reader = QImageReader(str(path))
        reader.setDecideFormatFromContent(True)
        size = reader.size()
        return (size.isValid() and size.width()*size.height() <= 16777216 and
                bytes(reader.format()) in (b'jpeg',b'png',b'gif',b'webp') and not reader.read().isNull())
    except OSError:
        return False


def avatar_ready(uid, key):
    return bool(key and key in {avatar_cache_key(uid) + ext for ext in AVATAR_MIME_EXTS.values()}
                and valid_avatar(AVATAR_DIR / key))


def _cached_avatar_file(key: str) -> Path | None:
    for ext in set(AVATAR_MIME_EXTS.values()):
        p = AVATAR_DIR / (key + ext)
        if valid_avatar(p):
            return p
    return None


def download_avatar(cfg: dict, uid: Any, url: str | None = None, *, refresh=False) -> dict:
    """按需把微博头像缓存到 data/avatars；命中缓存零请求零预算。

    与 download_media 的区别：不带任何登录凭据、禁止重定向、上限 1 MB，
    只接受 image/*，403 直接放弃不重试。
    """
    key = avatar_cache_key(uid)
    if not key:
        raise CollectorError("uid 不是纯数字，无法生成头像缓存键")
    hit = _cached_avatar_file(key)
    if hit and not refresh:
        return {"ok": True, "key": hit.name, "path": hit, "cached": True,
                "bytes": hit.stat().st_size}
    target = _checked_avatar_url(str(url or ""))
    _consume_budget()
    AVATAR_DIR.mkdir(parents=True, exist_ok=True)
    try:
        # 2026-12 实测：tvax*.sinaimg.cn 对无 Referer 的图片请求返回 403（防盗链）。
        # Referer 用固定站内常量，不接受配置覆盖、不含任何凭据。
        resp = requests.get(target, headers={
            "User-Agent": cfg.get("user_agent") or "Mozilla/5.0",
            "Referer": "https://weibo.com/",
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        }, timeout=15, stream=True, allow_redirects=False)
    except requests.RequestException as e:
        raise CollectorError(f"头像下载失败：{type(e).__name__}") from e
    try:
        if 300 <= resp.status_code < 400:
            raise CollectorError("头像响应要求重定向，已拒绝跟随")
        if resp.status_code == 403:
            raise CollectorError("头像鉴权失败（HTTP 403），本次不重试")
        if resp.status_code != 200:
            raise CollectorError(f"头像下载失败（HTTP {resp.status_code}）")
        mime = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        ext = AVATAR_MIME_EXTS.get(mime)
        if not ext:
            raise CollectorError("头像响应不是受支持的图片类型，已拒绝保存")
        path = AVATAR_DIR / (key + ext)
        if not refresh and valid_avatar(path):
            return {"ok": True, "key": path.name, "path": path,
                    "cached": True, "bytes": path.stat().st_size}
        tmp = AVATAR_DIR / (key + ".part")
        total = 0
        with tmp.open("wb") as f:
            for chunk in resp.iter_content(32768):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_AVATAR_BYTES:
                    tmp.unlink(missing_ok=True)
                    raise CollectorError("头像超过 1 MB 上限，已停止下载")
                f.write(chunk)
        if total == 0 or not valid_avatar(tmp):
            tmp.unlink(missing_ok=True)
            raise CollectorError('头像为空或无法解码')
        os.replace(tmp, path)
        return {"ok": True, "key": path.name, "path": path,
                "cached": False, "bytes": total}
    finally:
        resp.close()


def sync_avatars(conn, cfg: dict, *, speakers: dict,
                 sleep_fn=time.sleep, attempts=None, allowed=lambda: True) -> dict:
    """补齐活跃成员的微博头像：读 users/show → 校验 CDN → 落本地缓存 → 回填缓存键。

    每个 uid 消耗 2 个账号级预算令牌（资料查询 + 图片下载）；命中预算/冷却立即停，
    单个 uid 失败不重试，不做本地回显之外的任何写操作。
    """
    out = {"scanned": 0, "downloaded": 0, "cached": 0, "resolved": 0,
           "failed": 0, "stopped": None}
    now = time.monotonic()
    if attempts is None:
        attempts = {}
    keys = store.avatar_keys(conn)
    for uid, gid in speakers.items():
        if uid in attempts and now - attempts[uid] < 3600:
            continue
        key = keys.get(uid)
        refresh = avatar_ready(uid, key)
        if refresh:
            try:
                if time.time() - (AVATAR_DIR/key).stat().st_mtime < 30*86400:
                    continue
            except OSError:
                refresh = False
        if not allowed():
            out['stopped'] = '暂停或预留消息请求预算'
            break
        out['scanned'] += 1
        attempts[uid] = now
        if not uid.isdigit():
            out["failed"] += 1
            continue
        try:
            profile = conn.execute('SELECT avatar_url FROM user_profiles WHERE group_id=? AND uid=?', (gid,uid)).fetchone()
            url = profile[0] if profile and not refresh else ''
            if not url:
                _consume_budget()
                d = safe_get(cfg, USER_SHOW_URL, params={'uid': uid}, timeout=10).json()
                url = avatar_url_of(d)
                if not allowed():
                    break
            if not url:
                out["failed"] += 1
                sleep_fn(0.25)
                continue
            r = download_avatar(cfg, uid, url, refresh=True) if refresh else download_avatar(cfg, uid, url)
            store.upsert_profile(conn, gid, uid, avatar_key=r['key'], avatar_url=url)
            attempts.pop(uid, None)
            if r["cached"]:
                out["cached"] += 1
            else:
                out["downloaded"] += 1
        except CooldownRequired as e:
            out["stopped"] = str(e)
            break
        except (CollectorError, requests.RequestException, ValueError, OSError):
            out["failed"] += 1
        sleep_fn(0.25)
    out['labels'] = store.refresh_user_labels(conn) if out['resolved'] else 0
    return out


def sync_from_api(conn, cfg: dict, group: dict, *, sleep_fn=time.sleep) -> dict:
    """max_mid 增量轮询。只读取，不发送；遇到未知响应/限流/游标异常立即停止并保留断点。"""
    _require_switch(cfg, 'allow_realtime_poll', '历史同步')
    group_id = str(group.get("id") or "").strip()
    group_name = str(group.get("name") or group_id)
    if not group_id.isdigit():
        raise CollectorError(f"群 ID 必须是纯数字：{group_id!r}")

    state = store.get_sync_state(conn, group_id) or {}
    cursor = str(state.get("last_mid") or "0")
    delay = cfg.get("request_delay_seconds") or [3, 8]
    long_every = int(cfg.get("long_rest_every_requests", 20))
    long_rest = cfg.get("long_rest_seconds") or [30, 60]
    max_pages = int(cfg.get("max_pages_per_run", 40))
    seen_cursors: set[str] = {cursor}
    pages = 0
    inserted = 0
    scanned = 0

    try:
        for page_no in range(1, max_pages + 1):
            payload = _api_get(cfg, group_id, cursor)
            _check_payload(payload, cfg)

            rows = _rows_from_payload(payload, group_id, group_name, "api")
            scanned += len(rows)
            page_mids = [str(r["mid"]) for r in rows]
            added = _commit_batch(conn, rows, group_id, group_name,
                                  last_mid=cursor, newest_mid=_newest_mid(page_mids),
                                  note="增量同步进行中")
            inserted += added

            # 整页都是已存在消息：追平。last_mid 是「已归档最早 mid」（历史方向），
            # 追平到最老消息时不应再推进；但要把 newest_mid 水位与状态一并落盘，
            # 保证归档与实时两条路径共享同一份水位事实。
            if rows and added == 0:
                oldest = _oldest_mid(page_mids)
                store.set_sync_state(conn, group_id, group_name,
                                     last_mid=oldest or cursor,
                                     newest_mid=_newest_mid(page_mids),
                                     note="同步追平")
                break

            next_cursor = _older_cursor(payload, rows)
            if not next_cursor or next_cursor == cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
            pages = page_no
            sleep_fn(random.uniform(float(delay[0]), float(delay[1])))
            if long_every and page_no % long_every == 0:
                sleep_fn(random.uniform(float(long_rest[0]), float(long_rest[1])))
            if not rows:
                break
    except CollectorError as e:
        store.set_sync_state(conn, group_id, group_name, last_mid=cursor, note=f"STOPPED: {e}")
        raise

    profiles = sync_sender_profiles(
        conn, cfg, group, refresh_nicks=True,
        max_users=int(cfg.get("max_profile_lookups_per_run", 100)))
    store.set_sync_state(conn, group_id, group_name, last_mid=cursor, note="同步完成")
    return {"group": group_name, "pages": pages, "scanned": scanned,
            "inserted": inserted, "last_mid": cursor, "profiles": profiles}


def _require_switch(cfg: dict, key: str, label: str) -> None:
    """发言须明确放行并明确解除禁发；禁止将字符串当成布尔值。"""
    if not permissions.safety_flags(cfg).get(key):
        raise CollectorError(
            f"{label} 未启用：config.json 的 safety.{key} 当前为 false；"
            "请确认已知悉对应风险后再设为 true。"
        )


def poll_interval(cfg: dict) -> int:
    """近实时轮询间隔，强制不低于 MIN_POLL_SECONDS，避免高频读取。"""
    try:
        value = int(cfg.get("realtime_poll_seconds", 60))
    except (TypeError, ValueError):
        value = 60
    return max(MIN_POLL_SECONDS, value)


def poll_once(conn, cfg: dict, group: dict) -> dict:
    """近实时拉取：与归档共用分页拉取器，用重叠窗口补洞，写入与水位同一事务。

    旧实现固定 max_mid=0 只取最新一页；当两次轮询之间产生的新消息超过单页 count，
    中间一整段会被永久跳过。现在持续向历史方向翻页，直到命中上次连续位置，
    或达到 max_poll_pages 上限（默认 4，硬上限 8，维持低频原则）。
    """
    _require_switch(cfg, "allow_realtime_poll", "实时同步")
    gid = str(group.get("id") or "").strip()
    if not gid.isdigit():
        raise CollectorError(f"群 ID 必须是纯数字：{gid!r}")
    gname = str(group.get("name") or gid)
    max_pages = max(1, min(8, int(cfg.get("max_poll_pages", 4))))
    prior = store.get_sync_state(conn, gid) or {}
    # 固定当前补齐窗口的两端；跨轮先续上旧窗口，下轮再追新消息。
    resume = prior.get('backfill_cursor')
    anchor = prior.get('continuous_mid') or prior.get('newest_mid')
    if not anchor:
        latest = conn.execute('SELECT mid FROM messages WHERE group_id=? ORDER BY ts DESC, mid DESC LIMIT 1', (gid,)).fetchone()
        anchor = latest[0] if latest else None
    head = prior.get('backfill_head') if resume else None
    cursor = str(resume or cfg.get('poll_max_mid') or '0')
    status = 'pending'
    seen = {cursor}
    collected: dict[str, dict] = {}
    pages = 0
    observed = None
    for _ in range(max_pages):
        if not cfg.get('_detail_allowed', lambda: True)():
            raise StopSafely('接收模式已改变，停止后续分页')
        payload = _api_get(cfg, gid, cursor)
        _check_payload(payload, cfg)
        if not pages and not resume:
            value = str(payload.get('last_read_mid', ''))
            observed = value if value.isdecimal() and len(value) <= 32 else None
        rows = _rows_from_payload(payload, gid, gname, 'realtime')
        if not rows:
            status = 'unverified' if head and anchor else 'idle'
            break
        pages += 1
        mids = [str(r['mid']) for r in rows]
        head = head or _newest_mid(mids)
        for r in rows:
            collected.setdefault(str(r['mid']), r)
        if not anchor:
            # 首次无基准只建立起点，不声称已同步所有历史。
            status = 'baseline'
            break
        if anchor in mids:
            status = 'closed'
            break
        nxt = _older_cursor(payload, rows)
        if (not nxt or nxt in seen or (cursor.isdecimal() and int(cursor) > 0
                and str(nxt).isdecimal() and int(nxt) >= int(cursor))):
            status = 'unverified'
            break
        seen.add(nxt)
        cursor = nxt

    rows = list(collected.values())
    mids = [str(r["mid"]) for r in rows]
    known = store.known_mids(conn, mids)
    new_mids = [m for m in mids if m not in known]
    # 只把迟到的旧记录、续补页和本人回流排除在新到角标之外。
    prior_row = conn.execute('SELECT ts,mid FROM messages WHERE group_id=? ORDER BY ts DESC,mid DESC LIMIT 1',(gid,)).fetchone()
    owner = str(cfg.get('self_uid') or '')
    for item in rows:
        if owner and str(item.get('from_uid')) == owner:
            item['arrival'] = 'self'
        elif not anchor:
            item['arrival'] = 'baseline'
        elif resume or (prior_row and (item['ts'],str(item['mid'])) < tuple(prior_row)):
            item['arrival'] = 'history'
    complete = status in ('closed', 'baseline')
    with store.WRITE_LOCK, conn:
        added = store.upsert_messages(conn, rows, commit=False)
        store.set_sync_state(conn, gid, gname, newest_mid=_newest_mid(mids),
                             note='实时轮询：' + status, commit=False)
        conn.execute('UPDATE sync_state SET continuous_mid=?, backfill_cursor=?, '
                     'backfill_head=?, gap_status=? WHERE group_id=?',
                     (head if complete else anchor, cursor if status == 'pending' else None,
                      head if status == 'pending' else None, status, gid))
    if added and cfg.get('_detail_allowed', lambda: True)():
        senders = dict.fromkeys(str(r['from_uid'] or '') for r in rows
                                if str(r['mid']) not in known and not store.is_system_message(r, cfg.get('_system_senders')))
        senders = [u for u in senders if u.isascii() and u.isdecimal() and u != '0']
        if '_poll_speakers' in cfg:
            for uid in senders:
                cfg['_poll_speakers'].setdefault(uid, gid)
        if senders:
            sync_sender_profiles(conn, cfg, group, uids=senders, max_users=10)
    # new_mids 供界面做增量渲染，避免每轮全量重绘打断阅读
    arrivals = 0
    for start in range(0, len(new_mids), 400):
        chunk = new_mids[start:start + 400]
        marks = ','.join('?' for _ in chunk)
        arrivals += conn.execute(f"SELECT COUNT(*) FROM messages WHERE mid IN ({marks}) "
                                 f"AND arrival='live' AND {store.CHAT_VISIBLE}", chunk).fetchone()[0]
    return {"group": gname, "fetched": len(rows), "new": added, 'arrivals': arrivals,
            'observed_read_mid': observed,
            "new_mids": new_mids, "pages": pages, "gap_closed": status == 'closed', 'gap_status': status}


def _append_audit(record: dict) -> bool:
    """审计失败不改变服务端回执，也不触发重发。"""
    limit = 2 * 1024 * 1024
    raw = (json.dumps({'at': datetime.now().isoformat(timespec='seconds'), **record},
                      ensure_ascii=False) + '\n').encode('utf-8')
    if len(raw) > limit:
        return False
    try:
        AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        if AUDIT_PATH.exists() and AUDIT_PATH.stat().st_size + len(raw) > limit:
            AUDIT_PATH.replace(AUDIT_PATH.with_name(AUDIT_PATH.name + '.1'))
        with AUDIT_PATH.open('ab') as f:
            f.write(raw)
        return True
    except OSError:
        return False


def send_message(cfg: dict, group: dict, content: str = "",
                 *, fids: list[str] | None = None) -> dict:
    """发送一条文本 / 图片 / 表情包消息。写操作铁律：单次请求、绝不重试、不做本地回显。

    图片与表情包以已获得的 fid 发送（可从本地已收媒体复用，或经 upload_media 取得）。
    内部接口超时不等于未送达。任何失败都必须提示人工到官方客户端核对，禁止自动重发，
    否则可能造成重复消息。WorkBuddy / Agent 不得代替用户调用本函数。
    """
    _require_switch(cfg, "allow_message_sending", "群内发言")
    gid = str(group.get("id") or "").strip()
    if not gid.isdigit():
        raise CollectorError(f"群 ID 必须是纯数字：{gid!r}")
    text = (content or "").strip()
    limit = int(cfg.get("max_message_length", 2000))
    media = [str(f).strip() for f in (fids or []) if str(f).strip()]
    if len(media) > int(cfg.get("max_send_media", 1)):
        raise CollectorError(f"单条消息最多附带 {cfg.get('max_send_media', 1)} 个媒体")
    for f in media:
        if not re.fullmatch(r"[0-9A-Za-z_-]{1,64}", f):
            raise CollectorError(f"媒体 fid 格式不合法：{f!r}")
    if not text and not media:
        raise CollectorError("消息内容为空，已取消发送。")
    if len(text) > limit:
        raise CollectorError(f"消息长度 {len(text)} 超过上限 {limit}，已取消发送。")

    params = {
        "id": gid,
        "content": text,
        "media_type": 1 if media else 0,
        "annotations": "[]",
        "is_encoded": 0,
    }
    if media:
        fmt = str(cfg.get("send_fids_format") or "json").lower()
        params["fids"] = json.dumps(media) if fmt == "json" else ",".join(media)
    params.update({k: v for k, v in (cfg.get("extra_send_params") or {}).items()
                   if k not in ("id", "content")})
    url = _checked_url(str(cfg.get("send_api_url") or SEND_URL))
    unknown = "发送结果未知：未重试，请到官方客户端确认是否已发出，切勿再次点击发送。"
    base = {"group": group.get("name"), "length": len(text),
            "media_count": len(media), "retried": False}

    try:
        mode = str(cfg.get("send_payload_mode") or "form").lower()
        resp = (safe_post(cfg, url, json_body=params, timeout=15) if mode == "json"
                else safe_post(cfg, url, data=params, timeout=15))
    except requests.RequestException as e:
        _append_audit({**base, "ok": False, "error": "request_failed"})
        raise StopSafely(f"发送请求失败（{e}）。{unknown}") from e

    if resp.status_code == 429:
        _append_audit({**base, "ok": False, "error": "rate_limited"})
        raise CooldownRequired(f"HTTP 429：发送被限流。{unknown}")
    if resp.status_code != 200:
        _append_audit({**base, "ok": False, "error": f"http_{resp.status_code}"})
        raise StopSafely(f"HTTP {resp.status_code}。{unknown}")
    try:
        payload = resp.json()
    except ValueError as e:
        _append_audit({**base, "ok": False, "error": "bad_json"})
        raise StopSafely(f"发送响应不是合法 JSON。{unknown}") from e

    if not isinstance(payload, dict):
        _append_audit({**base, "ok": False, "code": "0", "verdict": "unknown",
                       "keys": []})
        raise StopSafely(f"发送响应不是 JSON 对象。{unknown}")
    code = str(payload.get("error_code") or payload.get("code") or payload.get("errno") or "0")
    keys = [k for k in ("result", "ok", "code", "error_code", "errno",
                        "error", "errmsg", "error_msg") if k in payload]
    # 写操作必须严格判定：旧实现「取不到错误码就默认 0」会把 result=false /
    # ok=0 / 纯错误体误报成发送成功，用户因此在群里看不到消息却收到「已发出」。
    err_text = str(payload.get("error") or payload.get("errmsg")
                   or payload.get("error_msg") or "").strip()
    rejected = (payload.get("result") is False
                or str(payload.get("ok")).lower() in ("0", "false")
                or code not in ("0", "200", "1", "")
                or (err_text and err_text.lower() not in ("ok", "success")))
    flags = [payload[k] for k in ('result','ok') if k in payload]
    codes = [str(payload[k]) for k in ('error_code','code','errno') if k in payload]
    rejected = rejected or any(str(v).lower() in ('0','false') for v in flags)
    known = bool(flags) and all(v is True or (type(v) is int and v == 1)
                                or (isinstance(v,str) and v in ('1','true')) for v in flags)
    known = known and all(c in ('0','200','1') for c in codes)
    verdict = "rejected" if rejected else ("unknown" if not known else "accepted")
    audited = _append_audit({**base, "ok": verdict == "accepted", "code": code,
                   "verdict": verdict, "keys": keys})
    if verdict == "rejected":
        raise SendRejected(f"发送被服务端拒绝（业务码 {code} / 成功标志异常）。{unknown}")
    if verdict == "unknown":
        raise StopSafely(f"发送响应缺少可识别的成功标志（字段：{'、'.join(keys) or '未知结构'}）。"
                         + unknown)
    return {
        "ok": True, "code": code, "verdict": verdict, "group": group.get("name"),
        'audit_failed': audited is False,
        'mid': str(payload.get('mid') or (payload['data'].get('mid') if isinstance(payload.get('data'), dict) else '') or ''),
        "length": len(text), "media_count": len(media), "retried": False,
        "note": "不做本地回显；将立即做一次只读核对，确认消息是否回流。",
    }


def _pick_fid(payload: Any, field: str) -> str:
    """按可配置字段路径（如 fid / data.fid）从上传响应提取 fid。"""
    cur = payload
    for part in str(field or "fid").split("."):
        if not isinstance(cur, dict):
            return ""
        cur = cur.get(part)
    if isinstance(cur, (list, tuple)):
        cur = cur[0] if cur else ""
    return str(cur or "").strip()


def upload_media(cfg: dict, path: str | Path) -> str:
    """可选本地图片上行：需先在 config.json 抓包校准 media_upload_url。

    只发一次请求、失败绝不重试；未配置端点时明确拒绝，不猜测内部接口。
    返回的 fid 可交给 send_message(fids=[fid]) 发送。
    """
    _require_switch(cfg, 'allow_message_sending', '附件上传')
    url = str(cfg.get("media_upload_url") or "").strip()
    if not url:
        raise CollectorError(
            "未配置 media_upload_url：微博 webim 图片上行端点需本人抓包后填入 "
            "config.json（含 extra_upload_params / upload_fid_field 校准）。"
            "可点「表情包 / 图片」从素材文件夹中选择带「可直接发送」标签的已收录媒体。"
        )
    p = Path(path)
    ok, reason = attachment_library.validate(p)
    if not ok:
        raise CollectorError("本地图片不可上传：" + reason.replace("\n", " "))
    mime = attachment_library.ALLOWED_MIMES[p.suffix.lower()]
    extra = {k: v for k, v in (cfg.get("extra_upload_params") or {}).items()}
    with p.open('rb') as f:
        raw = f.read(attachment_library.MAX_FILE_BYTES + 1)
    if len(raw) > attachment_library.MAX_FILE_BYTES:
        raise CollectorError('图片超过 5 MB，未上传')
    from PySide6.QtGui import QImageReader
    from PySide6.QtCore import QBuffer, QIODevice
    buf = QBuffer()
    buf.setData(raw)
    buf.open(QIODevice.ReadOnly)
    reader = QImageReader(buf)
    size = reader.size()
    fmt = bytes(reader.format()).decode('ascii',errors='ignore')
    if (not size.isValid() or size.width()*size.height()>25000000 or
            'image/'+fmt != mime or reader.read().isNull()):
        raise CollectorError('图片损坏、格式不符或超过 2500 万像素，未上传')
    _consume_budget()
    resp = safe_post(cfg, url, data=extra,
                     files={str(cfg.get('upload_file_field') or 'file'):
                            ('image'+p.suffix.lower(), raw, mime)}, timeout=30)
    if resp.status_code != 200:
        raise CollectorError(f"图片上传失败（HTTP {resp.status_code}），未发送消息、不重试")
    try:
        payload = resp.json()
    except ValueError as e:
        raise CollectorError("上传响应不是合法 JSON，未能取得 fid，未发送消息") from e
    if (not isinstance(payload, dict) or payload.get('error') or payload.get('error_code') not in (None,0,'0') or
            payload.get('result') is False or payload.get('success') is False or payload.get('ok') in (0,'0')):
        raise CollectorError('微博拒绝上传，未发送群消息')
    fid = _pick_fid(payload, str(cfg.get("upload_fid_field") or "fid"))
    if not re.fullmatch(r"[0-9A-Za-z_-]{1,64}", fid):
        raise CollectorError(
            f"上传响应中未找到合法 fid（字段 {cfg.get('upload_fid_field') or 'fid'}），"
            "未发送消息；请按抓包结果校准 upload_fid_field。"
        )
    return fid


DEMO_LINES = [
    ("2026-12-12", "09:12", "老周", "早上好，昨晚美股科技股回调，纳指跌了 1.2%，注意今天开盘。"),
    ("2026-12-12", "09:15", "阿岚", "A股大概率低开，仓位别打满，留点现金。"),
    ("2026-12-12", "09:31", "我", "目前总仓位 79.3%，今天不加仓，先看半小时。"),
    ("2026-12-12", "10:02", "老周", "中免那份会员激励的呈文什么时候定稿？门店那边在催。"),
    ("2026-12-12", "10:04", "阿岚", "我来跟进，周四前把基础激励和翻倍激励两张表发出来。"),
    ("2026-12-12", "10:20", "陈工", "分享一份免税行业研报：http://example.com/report-2026 里面有分门店客流数据。"),
    ("2026-12-12", "10:26", "我", "收到，重点看杭州机场店那段，编码 7023A 的特例别漏。"),
    ("2026-12-12", "14:05", "老周", "港股那两只折算的时候统一按人民币口径，别拿港币直接比。"),
    ("2026-12-12", "14:12", "阿岚", "同意，汇率按当天中间价，表格里加一列备注说明。"),
    ("2026-12-12", "16:40", "签到机器人", "签到成功"),
    ("2026-12-12", "20:03", "陈工", "领取了群红包"),
    ("2026-12-13", "08:55", "阿岚", "央行昨晚的表态偏宽松，市场在博弈降准预期。"),
    ("2026-12-13", "09:02", "老周", "我对降准能不能落地存疑，别提前抢跑。"),
    ("2026-12-13", "09:18", "我", "保守处理，红利和 ETF 那部分不动，等政策落地再说。"),
    ("2026-12-13", "11:30", "陈工", "财报季快到了，动态 PE 低于 10 倍的标的我整理了一版清单，晚点发。"),
    ("2026-12-13", "11:44", "阿岚", "记得把中央汇金持仓变动那列也加上，上次分析里提到过。"),
    ("2026-12-13", "13:07", "老周", "解套的节奏别急，分批比一次性清仓稳。"),
    ("2026-12-13", "15:22", "我", "明白，先处理浮亏最大的两只，剩下的按周观察。"),
    ("2026-12-13", "17:01", "陈工", "资料放共享目录了：免税会员运营口径说明.pdf，第 3 节是分母定义。"),
    ("2026-12-13", "19:45", "签到机器人", "签到成功"),
    ("2026-12-14", "08:40", "老周", "@我 早上把昨天那份清单核一下，分母口径好像不一致。"),
    ("2026-12-14", "08:47", "我", "确认一下：是按活跃会员还是全量会员做分母？我按全量重算一版。"),
    ("2026-12-14", "08:50", "老周", "按全量，另外 11 月那个异常月单独标注，别混进趋势。"),
    ("2026-12-14", "09:15", "阿岚", "我来负责异常月复核，今天下班前给结论。"),
    ("2026-12-14", "09:33", "陈工", "今天盘面红利板块走强，指数没跟，分化挺明显。"),
    ("2026-12-14", "09:41", "老周", "风险点在这里：如果只是资金避险，追高容易被套。"),
    ("2026-12-14", "10:02", "我", "不加仓，维持现有仓位，等收盘看成交量再判断。"),
    ("2026-12-14", "10:18", "阿岚", "明天上午 10 点开个短会对齐指标目标，保守/基准/挑战三档都带数。"),
    ("2026-12-14", "10:20", "陈工", "收到，我把可视化报告也带上，图表做成自包含 SVG 不依赖 CDN。"),
    ("2026-12-14", "11:05", "老周", "别忘了过程指标埋点清单，上次复盘提过要补。"),
    ("2026-12-14", "11:12", "我", "已记下：埋点清单 + xlsx 指标表，会前一起发群里。"),
    ("2026-12-14", "13:26", "陈工", "补充一篇政策解读：http://example.com/policy-note 第二节讲消费刺激。"),
    ("2026-12-14", "14:40", "阿岚", "我不同意直接把政策解读当买入依据，口径还没核实。"),
    ("2026-12-14", "14:45", "老周", "同意阿岚，先标为待核实，等官方原文。"),
    ("2026-12-14", "16:08", "我", "那这条进「风险与待核实」，明天会上一起过。"),
    ("2026-12-14", "16:30", "签到机器人", "签到成功"),
    ("2026-12-14", "17:55", "陈工", "领取了群红包"),
    ("2026-12-14", "20:10", "阿岚", "周四的呈文我已经起了草稿，明早发大家评审。"),
]


def seed_demo(conn) -> dict:
    """仅供内存测试，禁止向本地归档写入演示数据。"""
    if conn.execute('PRAGMA database_list').fetchone()[2]:
        raise RuntimeError('真实环境禁止生成演示数据')
    group_id = "demo-group"
    group_name = "演示群（合成数据）"
    rows = []
    for i, (d, t, user, content) in enumerate(DEMO_LINES, start=1):
        ts_ms = int(datetime.strptime(f"{d} {t}:00", "%Y-%m-%d %H:%M:%S").timestamp() * 1000)
        raw = {
            "id": 900000000 + i,
            "from_uid": 1000 + (hash(user) % 900),
            "user": user,
            "timestamp": ts_ms,
            "time": f"{d.replace('-', '/')} {t}:00",
            "date": d,
            "content": content,
            "type": 321,
            "pics": [],
        }
        if "http://example.com/report-2026" in content:
            raw["share"] = {"url": "http://example.com/report-2026", "title": "免税行业研报", "author": "陈工"}
        rows.append(store.normalize_row(raw, group_id, group_name, source="demo"))
    inserted = store.upsert_messages(conn, rows)
    store.set_sync_state(conn, group_id, group_name, note="离线合成演示数据（非真实群聊）")
    return {"group": group_name, "scanned": len(rows), "inserted": inserted}


def doctor(cfg_path: str | Path | None = None) -> dict:
    """离线配置体检：只读取本机 config.json，不发起网络请求，不输出 Cookie 内容。"""
    p = Path(cfg_path) if cfg_path else CONFIG_PATH
    checks: list[dict] = []

    def add(item: str, ok: bool, detail: str, required: bool = True) -> None:
        checks.append({"item": item, "ok": bool(ok), "detail": detail, "required": required})

    if not p.exists():
        add("config.json 存在", False, f"未找到 {p}；请复制 config.example.json 后填写")
        return {"config_path": str(p), "ready": False, "checks": checks}
    add("config.json 存在", True, str(p))
    try:
        with p.open("r", encoding="utf-8") as f:
            cfg = json.load(f)
        add("JSON 可解析", True, "")
    except (ValueError, OSError) as e:
        add("JSON 可解析", False, str(e))
        return {"config_path": str(p), "ready": False, "checks": checks}

    cookie = str(cfg.get("cookie") or "")
    add("Cookie 非空", bool(cookie.strip()), f"长度 {len(cookie)} 字符（内容不显示）")
    add("Cookie 含 SUB", "SUB=" in cookie, "调用 api.weibo.com 的必备凭据")
    for field in ("SUBP", "WBPSESS", "SSOLoginState"):
        add(f"Cookie 含 {field}", f"{field}=" in cookie, "建议包含", required=False)
    add("Cookie 无换行", "\n" not in cookie and "\r" not in cookie, "避免请求头被截断")

    groups = cfg.get("groups") or []
    add("已配置群聊", len(groups) > 0, f"{len(groups)} 个群")
    for i, g in enumerate(groups, 1):
        gid = str((g or {}).get("id") or "").strip()
        add(f"群 {i} ID 为纯数字", gid.isdigit(), "群会话 id 必须为纯数字（不显示具体值）")
        add(f"群 {i} 名称非空", bool(str((g or {}).get("name") or "").strip()), "用于本地归档标识")

    try:
        low = float((cfg.get("request_delay_seconds") or [0, 0])[0])
    except (TypeError, ValueError, IndexError):
        low = 0.0
    add("请求间隔 >= 3 秒", low >= 3, f"当前下限 {low} 秒")
    safety = permissions.safety_flags(cfg)
    add("发言保护状态", True,
        "默认启用（逐条确认、失败不重试、不本地回显）"
        if safety.get("allow_message_sending") else "已熔断（allow_message_sending=false）",
        required=False)
    add("实时同步开关状态", True,
        "已启用" if safety.get("allow_realtime_poll") else "默认关闭（安全）",
        required=False)
    add("本地图片上行端点", True,
        "已配置（请核对抓包参数）" if cfg.get("media_upload_url")
        else "未配置（素材文件夹里已收录媒体仍可复用 fid 发送）",
        required=False)

    api = str(cfg.get("api_url") or API_URL)
    try:
        _checked_url(api)
        url_ok, url_detail = True, (urlparse(api).hostname or "")
    except CollectorError as e:
        url_ok, url_detail = False, str(e)[:90]
    add("接口地址 HTTPS + 白名单", url_ok, url_detail)
    add("extra_params 为对象", isinstance(cfg.get("extra_params") or {}, dict),
        "抓包后在此补充当前接口版本所需参数")
    import config_schema
    for chk in config_schema.validate(cfg):
        add(chk["item"], chk["ok"], chk["detail"], chk["required"])

    return {
        "config_path": str(p),
        "ready": all(c["ok"] for c in checks if c["required"]),
        "checks": checks,
        "note": "体检为纯本地格式检查，不代表微博服务端已接受该登录态；首次同步仍需人工确认结果。",
    }


if __name__ == "__main__":
    import sys

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    if len(sys.argv) > 1 and sys.argv[1] == "doctor":
        print(json.dumps(doctor(), ensure_ascii=False, indent=2))
    else:
        print("用法：python collector.py doctor   （离线检查 config.json，不联网、不显示 Cookie）")
