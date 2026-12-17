# -*- coding: utf-8 -*-
"""项目路径与共享常量的唯一真源。

历史实现里 ROOT 在 6 个模块各定义一次，CONFIG_PATH / EXPORTS_DIR / FONT /
LINK_RE 各两份，域名与日期口径随之容易分叉。此模块不依赖任何第三方库，
也不产生副作用，可被所有层安全导入。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
TEMPLATE_PATH = ROOT / "config.example.json"
FOCUS_PATH = ROOT / "focus.json"
DEFAULT_DB = ROOT / "data" / "weibo_chat.sqlite3"
MEDIA_DIR = ROOT / "data" / "media"
AVATAR_DIR = ROOT / "data" / "avatars"
AUDIT_PATH = ROOT / "data" / "send_audit.jsonl"
AI_STATUS_PATH = ROOT / "data" / "ai_status.json"
QR_PATH = ROOT / "data" / "login_qr.png"
OUTPUT_DIR = ROOT / "output"
EXPORTS_DIR = ROOT / "exports"

FONT = "Microsoft YaHei"
LINK_RE = re.compile(r"https?://[^\s<>\"'）)\]]+")


def media_cache_key(fid) -> str:
    """媒体缓存文件名（不含扩展名）的唯一构造规则。

    collector.download_media 负责写、store.media_fids / 附件素材库负责反查，
    三者必须共用同一规则，否则「按文件夹查找」无法还原可复用的 fid。
    """
    return re.sub(r"[^0-9A-Za-z_-]", "", str(fid))[:40] or "media"


def avatar_cache_key(uid) -> str:
    """微博头像缓存文件名（不含扩展名）；与 fid 媒体缓存命名空间隔离。

    只接受纯数字 uid，返回值形如 av_9000000002.jpg；空值返回空串表示不可用。
    """
    digits = re.sub(r"[^0-9]", "", str(uid))[:32]
    return "av_" + digits if digits else ""
