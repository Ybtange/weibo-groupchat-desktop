# -*- coding: utf-8 -*-
"""本地附件素材库：按文件夹查找图片，格式与大小限制的唯一真源。

替代旧版「只能从当前视图已懒加载的媒体缓存里挑」——那让可选附件取决于
用户滚动到过哪里。这里直接扫描文件夹，无 tkinter 依赖、可独立单测：

  · LIBRARY_DIR  默认素材文件夹 data/media/library，界面可切换到任意文件夹；
  · ALLOWED_SUFFIXES / MAX_FILE_BYTES  发附件支持的格式与单文件大小上限；
  · scan()        按修改时间倒序列出合格文件，并标出可复用 fid 的「可直接发送」项；
  · validate()     单个文件的格式/大小/存在性校验，供文件对话框与上行端共用。

安全边界：只列文件、不联网、不写库；未命中 fid 的本地新素材须经已校准的
media_upload_url 上行取 fid 后才能发送，端点留空时明确拒绝，不猜测内部接口。
"""
from __future__ import annotations

from pathlib import Path

from paths import MEDIA_DIR

ALLOWED_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"})
ALLOWED_MIMES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
}
MAX_FILE_BYTES = 5 * 1024 * 1024      # 单文件 5 MB，保守上限（未验证的 webim 上行端点）
MAX_ITEMS = 24                        # 一次最多列出的素材数（5 列网格）
LIBRARY_DIR = MEDIA_DIR / "library"


def format_hint() -> str:
    return "支持 JPG / JPEG / PNG / GIF / WEBP / BMP；单个 ≤ 5 MB；最多列出 24 个"


def filetypes() -> list[tuple[str, str]]:
    """filedialog 用的类型串，与 ALLOWED_SUFFIXES 同源。"""
    patterns = " ".join("*" + s for s in sorted(ALLOWED_SUFFIXES))
    return [("支持的图片", patterns), ("所有文件", "*.*")]


def validate(path: str | Path, *, max_bytes: int = MAX_FILE_BYTES) -> tuple[bool, str]:
    """返回 (是否可用, 原因)；不抛异常，便于界面直接展示。"""
    p = Path(path)
    if not p.is_file():
        return False, "文件不存在或不是普通文件。"
    suffix = p.suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        return False, (f"不支持 .{suffix.lstrip('.') or '无扩展名'} 格式。\n"
                        + format_hint())
    size = p.stat().st_size
    if size <= 0:
        return False, "文件内容为空。"
    if size > max_bytes:
        return False, (f"文件 {size / 1024 / 1024:.1f} MB，超过 "
                       f"{max_bytes / 1024 / 1024:.0f} MB 上限。\n" + format_hint())
    return True, ""


def scan(folder: str | Path, fids: dict[str, str] | None = None,
         *, kind: str = "image", max_bytes: int = MAX_FILE_BYTES,
         limit: int = MAX_ITEMS) -> list[dict]:
    """扫描文件夹的直接子文件（不递归），返回可展示的素材条目。

    kind="sticker" 只列 GIF 动图；kind="image" 列出全部允许格式。
    fids 为 store.media_fids() 的结果字典时，文件名命中即标记可复用 fid。
    """
    p = Path(folder)
    if not p.is_dir():
        return []
    found: list[tuple[float, dict]] = []
    for f in p.iterdir():
        if not f.is_file() or f.name.startswith("."):
            continue
        suffix = f.suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            continue
        if kind == "sticker" and suffix != ".gif":
            continue
        try:
            st = f.stat()
        except OSError:
            continue
        if st.st_size <= 0 or st.st_size > max_bytes:
            continue
        found.append((st.st_mtime, {
            "path": f, "name": f.name, "size": st.st_size, "suffix": suffix,
            "sticker": suffix == ".gif",
            "fid": (fids or {}).get(f.stem),
        }))
    found.sort(key=lambda x: -x[0])
    return [item for _, item in found[:max(0, limit)]]


def ensure_library() -> Path:
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    return LIBRARY_DIR
