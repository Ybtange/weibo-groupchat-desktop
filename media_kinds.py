# -*- coding: utf-8 -*-
"""媒体类型探测与本地缓存元信息（P7）。

`upload.api.weibo.com/2/mss/msget` 对图片、GIF、视频与任意附件都返回同一个
端点，只在 `Content-Type` 与 `Content-Disposition: attachment;filename=...`
里区分真实类型。旧逻辑只放行 image/*、video/*，导致 PDF / EPUB / HTML 等
附件报「媒体响应不是图片或视频」并中断整批懒加载。

本模块只做本地纯函数判断与索引读写，不联网、不 import Qt：
  · 依据 magic bytes > Content-Type > 文件名 推断类型；
  · 落盘扩展名走白名单（拒绝可执行/路径穿越），展示名单独保留；
  · 索引落在 data/media/_index.json，供桥接层零联网反查类别与文件名。
"""
from __future__ import annotations

import json
import mimetypes
import re
from pathlib import Path
from urllib.parse import unquote

from paths import MEDIA_DIR, media_cache_key

INDEX_NAME = "_index.json"

# 允许落盘的扩展名；未知类型统一 .bin，避免把响应体写成可执行/脚本文件。
SAFE_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".avif",
    ".mp4", ".mov", ".m4v", ".webm",
    ".pdf", ".epub", ".zip", ".rar", ".7z", ".txt", ".csv", ".json",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".html", ".htm", ".md", ".xml", ".bin",
}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".avif"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm"}
GIF_EXTS = {".gif"}

MIME_BY_EXT = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".heic": "image/heic", ".avif": "image/avif",
    ".mp4": "video/mp4", ".mov": "video/quicktime", ".m4v": "video/mp4",
    ".webm": "video/webm", ".pdf": "application/pdf",
    ".epub": "application/epub+zip", ".zip": "application/zip",
    ".txt": "text/plain", ".csv": "text/csv", ".json": "application/json",
    ".html": "text/html", ".htm": "text/html", ".md": "text/markdown",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".bin": "application/octet-stream",
}

# 历史缓存（无索引时）的反查口径，顺序即优先级。
LEGACY_EXTS = (".jpg", ".png", ".gif", ".webp", ".jpeg", ".mp4")

_FILENAME_RE = re.compile(
    r"filename\*\s*=\s*(?:UTF-8'')?(?P<star>[^;]+)|filename\s*=\s*\"(?P<quoted>[^\"]*)\""
    r"|filename\s*=\s*(?P<bare>[^;]+)", re.IGNORECASE)
_UNSAFE_CHARS = re.compile(r"[^\w.\-\u4e00-\u9fff（）()\[\] ]+")


def clean_filename(value: str) -> str:
    """把响应头里的文件名规整成纯展示名；绝不作为路径使用。"""
    s = unquote(str(value or "").strip().strip('"'))
    s = s.replace("\\", "/").split("/")[-1]          # 去任何目录成分
    s = _UNSAFE_CHARS.sub("_", s).strip(" ._")
    return s[:120]


def parse_filename(header: str) -> str:
    """解析 Content-Disposition，优先 UTF-8 编码的 filename*。"""
    if not header:
        return ""
    for m in _FILENAME_RE.finditer(str(header)):
        raw = m.group("star") or m.group("quoted") or m.group("bare") or ""
        name = clean_filename(raw)
        if name:
            return name
    return ""


def ext_of(name: str) -> str:
    tail = Path(str(name or "")).suffix.lower()
    return tail if 1 < len(tail) <= 9 and re.fullmatch(r"\.[a-z0-9]+", tail) else ""


def safe_ext(ext: str) -> str:
    return ext if ext in SAFE_EXTS else ".bin"


def sniff(head: bytes, mime: str, name: str = "") -> tuple[str, str, str]:
    """返回 (category, ext, mime)；magic 优先，其次 Content-Type，最后文件名。"""
    b = bytes(head or b"")[:64]
    ext, detected_mime = "", ""
    if b.startswith(b"\xff\xd8\xff"):
        ext, detected_mime = ".jpg", "image/jpeg"
    elif b.startswith(b"\x89PNG\r\n\x1a\n"):
        ext, detected_mime = ".png", "image/png"
    elif b.startswith((b"GIF87a", b"GIF89a")):
        ext, detected_mime = ".gif", "image/gif"
    elif b.startswith(b"RIFF") and b[8:12] == b"WEBP":
        ext, detected_mime = ".webp", "image/webp"
    elif b[4:8] == b"ftyp":
        ext, detected_mime = ".mp4", "video/mp4"
    elif b.startswith(b"%PDF-"):
        ext, detected_mime = ".pdf", "application/pdf"
    elif b.startswith(b"PK\x03\x04"):
        ext = ext_of(name)
        if ext not in {".epub", ".docx", ".xlsx", ".pptx", ".zip"}:
            ext, detected_mime = ".zip", "application/zip"
    elif b.startswith(b"\x1f\x8b"):
        ext, detected_mime = ".bin", "application/gzip"

    base_mime = str(mime or "").split(";")[0].strip().lower()
    if not ext:
        guessed = (mimetypes.guess_extension(base_mime) or "").lower()
        if guessed == ".jpe":
            guessed = ".jpg"
        if guessed in SAFE_EXTS and not base_mime.startswith("application/octet-stream"):
            ext = guessed
    if not ext:
        ext = ext_of(name)
    ext = safe_ext(ext)
    final_mime = detected_mime or MIME_BY_EXT.get(ext) or base_mime or "application/octet-stream"

    if ext in GIF_EXTS:
        category = "gif"
    elif ext in IMAGE_EXTS or final_mime.startswith("image/"):
        category = "image"
    elif ext in VIDEO_EXTS or final_mime.startswith("video/"):
        category = "video"
    else:
        category = "file"
    return category, ext, final_mime


def index_path(root: Path | None = None) -> Path:
    return (root or MEDIA_DIR) / INDEX_NAME


def load_index(root: Path | None = None) -> dict:
    try:
        data = json.loads(index_path(root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def put_meta(key: str, meta: dict, root: Path | None = None) -> None:
    """索引写入：只保存展示所需的非敏感字段，失败不影响媒体落盘。"""
    try:
        base = root or MEDIA_DIR
        base.mkdir(parents=True, exist_ok=True)
        idx = load_index(base)
        idx[str(key)] = {k: meta.get(k) for k in
                         ("fid", "name", "ext", "mime", "category", "bytes")}
        tmp = index_path(base).with_name(INDEX_NAME + ".tmp")
        tmp.write_text(json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(index_path(base))
    except (OSError, ValueError):
        pass


def get_meta(key: str, root: Path | None = None) -> dict | None:
    v = load_index(root).get(str(key))
    return v if isinstance(v, dict) else None


def category_from_meta(meta: dict | None, ext: str = "") -> str:
    c = str((meta or {}).get("category") or "")
    if c in ("image", "gif", "video", "file"):
        return c
    if ext in GIF_EXTS:
        return "gif"
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    return "file" if ext else "image"


def guess_category(kind: str, text: str = "") -> str:
    """未下载时仅凭库内 kind 与正文提示推断，不联网。"""
    if str(kind) == "video":
        return "video"
    s = str(text or "").strip().splitlines()[0] if text else ""
    if re.search(r"\.[A-Za-z0-9]{2,5}\s*$", s) or "分享文件" in s or "附件" in s:
        return "file"
    return "image"


def cached_path(name: str) -> Path | None:
    """按缓存文件名取本机绝对路径；文件名白名单 + 目录约束，防穿越。"""
    s = str(name or "")
    if (not re.fullmatch(r"[A-Za-z0-9._-]+", s) or ".." in s
            or s in (INDEX_NAME, INDEX_NAME + ".tmp")):
        return None
    p = (MEDIA_DIR / s).resolve()
    if MEDIA_DIR.resolve() not in p.parents or not p.is_file():
        return None
    return p


def classify(key: str, root: Path | None = None) -> dict:
    """按缓存键返回渲染所需视图；零联网。"""
    base = root or MEDIA_DIR
    k = media_cache_key(key)
    meta = get_meta(k, base)
    ext = str(meta.get("ext") or "") if meta else ""
    candidates = ([ext] if ext else []) + [e for e in LEGACY_EXTS if e != ext]
    for e in candidates:
        p = base / f"{k}{e}"
        if p.is_file() and p.stat().st_size > 0:
            if not meta:
                _, _, mime = sniff(b"", "", f"{k}{e}")
            else:
                mime = str(meta.get("mime") or MIME_BY_EXT.get(e, ""))
            return {"available": True, "key": p.name, "uri": p.resolve().as_uri(),
                    "category": category_from_meta(meta, e), "ext": e,
                    "name": str((meta or {}).get("name") or p.name), "mime": mime,
                    "bytes": p.stat().st_size}
    return {"available": False, "key": k, "uri": None,
            "category": category_from_meta(meta, ext), "ext": ext,
            "name": str((meta or {}).get("name") or ""), "mime": "", "bytes": 0}
