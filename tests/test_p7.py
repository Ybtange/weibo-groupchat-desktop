# -*- coding: utf-8 -*-
"""P7 单测：任意附件类型探测、元数据索引、下载守卫与三类前端契约。

全程离线：safe_media_get 与预算均被 mock，媒体落盘到临时目录，
不改真实 data/media、不联网、不启动 Qt。
"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import collector  # noqa: E402
import media_kinds  # noqa: E402
import win_windows  # noqa: E402
import store  # noqa: E402
import web_bridge  # noqa: E402
import web_runtime  # noqa: E402

HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "style.css").read_text(encoding="utf-8")


class FakeMediaResp:
    def __init__(self, status=200, headers=None, chunks=()):
        self.status_code = status
        self.headers = headers or {}
        self._chunks = list(chunks)
        self.closed = False

    def iter_content(self, _size):
        return iter(self._chunks)

    def close(self):
        self.closed = True


class MediaKindsTests(unittest.TestCase):
    def test_sniff_categories(self):
        cases = [
            (b"\xff\xd8\xff\xe1junk", "image/jpeg;charset=utf-8", "a.jpg", "image", ".jpg"),
            (b"GIF89a" + b"\x00" * 20, "image/gif", "a.gif", "gif", ".gif"),
            (b"\x00\x00\x00 ftypisom", "video/mp4;charset=utf-8", "a.mp4", "video", ".mp4"),
            (b"%PDF-1.7", "application/pdf;charset=utf-8", "a.pdf", "file", ".pdf"),
            (b"PK\x03\x04\x14\x00", "application/octet-stream;charset=utf-8",
             "a.epub", "file", ".epub"),
        ]
        for head, mime, name, cat, ext in cases:
            with self.subTest(name=name):
                self.assertEqual(media_kinds.sniff(head, mime, name)[:2], (cat, ext))

    def test_filename_parsing_and_traversal_guard(self):
        self.assertEqual(media_kinds.parse_filename(
            "attachment;filename*=UTF-8''%E6%8A%A5%E5%91%8A.pdf"), "报告.pdf")
        self.assertEqual(media_kinds.parse_filename(
            'attachment;filename="%E8%AE%BA.epub";charset=utf-8'), "论.epub")
        self.assertEqual(media_kinds.clean_filename("../../evil/名字.exe"), "名字.exe")

    def test_unknown_extension_falls_back_to_bin(self):
        self.assertEqual(media_kinds.safe_ext(".exe"), ".bin")
        cat, ext, _ = media_kinds.sniff(b"\x00\x01\x02", "application/x-msdownload", "x.exe")
        self.assertEqual((cat, ext), ("file", ".bin"))

    def test_guess_category_from_caption(self):
        self.assertEqual(media_kinds.guess_category("image", "分享图片"), "image")
        self.assertEqual(media_kinds.guess_category("image", "日报261215.pdf"), "file")
        self.assertEqual(media_kinds.guess_category("image", "分享文件"), "file")
        self.assertEqual(media_kinds.guess_category("video", "分享视频"), "video")

    def test_classify_uses_index_and_blocks_bad_paths(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            (base / "fid1.epub").write_bytes(b"PK\x03\x04data")
            media_kinds.put_meta("fid1", {"fid": "fid1", "name": "一本书.epub",
                                          "ext": ".epub", "mime": "application/epub+zip",
                                          "category": "file", "bytes": 8}, base)
            with mock.patch.object(media_kinds, "MEDIA_DIR", base):
                v = media_kinds.classify("fid1")
                self.assertTrue(v["available"])
                self.assertEqual((v["category"], v["name"], v["ext"]),
                                 ("file", "一本书.epub", ".epub"))
                self.assertIsNone(media_kinds.cached_path("../config.json"))
                self.assertIsNone(media_kinds.cached_path("_index.json"))
                self.assertIsNotNone(media_kinds.cached_path("fid1.epub"))
            idx = json.loads((base / "_index.json").read_text(encoding="utf-8"))
            self.assertEqual(idx["fid1"]["name"], "一本书.epub")


class DownloadMediaTests(unittest.TestCase):
    def _download(self, resp):
        td = tempfile.TemporaryDirectory()
        base = pathlib.Path(td.name)
        with (mock.patch.object(collector, "MEDIA_DIR", base),
              mock.patch.object(collector, "_consume_budget"),
              mock.patch.object(collector, "safe_media_get", return_value=resp)):
            out = collector.download_media({"cookie": "SUB=X"}, "fid-p7")
        return td, base, out

    def test_octet_stream_file_is_saved_with_real_name(self):
        resp = FakeMediaResp(headers={
            "content-type": "application/octet-stream;charset=utf-8",
            "content-disposition": 'attachment;filename="%E8%AE%BA.epub"'},
            chunks=[b"PK\x03\x04" + b"x" * 128])
        td, base, out = self._download(resp)
        try:
            # 文件类不再被「不是图片或视频」拒绝
            self.assertEqual(out["category"], "file")
            self.assertEqual(out["ext"], ".epub")
            self.assertEqual(out["name"], "论.epub")
            self.assertTrue((base / "fid-p7.epub").is_file())
            self.assertFalse((base / "fid-p7.part").exists())
            self.assertTrue(resp.closed)
            meta = media_kinds.get_meta("fid-p7", base)
            self.assertEqual(meta["name"], "论.epub")
        finally:
            td.cleanup()

    def test_json_error_body_200_is_rejected(self):
        resp = FakeMediaResp(headers={"content-type": "application/json"},
                             chunks=[b'{"error_code":40302,"error":"auth failed!"}'])
        # 该分支抛 CollectorError，单独走一遍
        with tempfile.TemporaryDirectory() as t:
            with (mock.patch.object(collector, "MEDIA_DIR", pathlib.Path(t)),
                  mock.patch.object(collector, "_consume_budget"),
                  mock.patch.object(collector, "safe_media_get", return_value=resp)):
                with self.assertRaises(collector.CollectorError):
                    collector.download_media({"cookie": "SUB=X"}, "fid-p7")
            self.assertFalse(list(pathlib.Path(t).glob("fid-p7.*")))

    def test_size_cap_stops_download(self):
        resp = FakeMediaResp(headers={"content-type": "image/jpeg"},
                             chunks=[b"\xff\xd8\xff" + b"x" * 256])
        with tempfile.TemporaryDirectory() as t:
            with (mock.patch.object(collector, "MEDIA_DIR", pathlib.Path(t)),
                  mock.patch.object(collector, "MAX_MEDIA_BYTES", 100),
                  mock.patch.object(collector, "_consume_budget"),
                  mock.patch.object(collector, "safe_media_get", return_value=resp)):
                with self.assertRaises(collector.CollectorError):
                    collector.download_media({"cookie": "SUB=X"}, "fid-p7")
            self.assertFalse(list(pathlib.Path(t).glob("fid-p7.*")))


class BridgeAndRuntimeTests(unittest.TestCase):
    def test_open_media_refuses_bad_key(self):
        conn = store.connect(":memory:")
        self.addCleanup(conn.close)
        rt = web_runtime.Runtime(conn, cfg_loader=lambda: {"cookie": "SUB=X"})
        with mock.patch.object(win_windows, "open_default") as opener:
            for bad in ("../config.json", "_index.json", "../../Windows/system.ini",
                        "fid with space.jpg", ""):
                self.assertFalse(rt.open_media(bad)["ok"], bad)
            self.assertFalse(opener.called)

    def test_new_action_and_row_projection(self):
        self.assertIn("open_media", web_bridge.ACTIONS)
        conn = store.connect(":memory:")
        self.addCleanup(conn.close)
        row = store.normalize_row(
            {"id": "p7-1", "content": "日报261215.pdf", "user": "张三",
             "time": "2026-12-15 10:00:00", "fids": ["fid-p7-file"]},
            "gid-p7", "群A")
        store.upsert_messages(conn, [row])
        data = web_bridge.BridgeData(conn, {})
        views = data._row_view(dict(row, media=[{"kind": "image", "fid": "fid-p7-file"}]))
        self.assertEqual(views["media"][0]["category"], "file")
        self.assertIn("hint", views["media"][0])


class FrontendContractTests(unittest.TestCase):
    def test_three_kinds_rendered(self):
        for token in ("function mediaItemHtml(", "function fileLabel(",
                      "autoLoadSelector", "scheduleAutoMedia", "playVideo(",
                      "openImage(", "closeLightbox(", "media-download", "media-open",
                      "media-video", "play-badge", "call('open_media'",
                      "window.__diagAutoMedia", "window.__diagMediaHtml"):
            self.assertIn(token, JS, token)
        self.assertIn('id="lightboxVideo"', HTML)
        for token in (".media-video{", ".media-file{", ".media-btn{",
                      ".lightbox-body video", ".video-fallback{"):
            self.assertIn(token, CSS, token)

    def test_auto_load_is_bounded_and_diag_aware(self):
        self.assertIn("window.__diagNoAutoMedia", JS)
        self.assertIn("st.autoMediaCount >= 24", JS)
        self.assertIn("st.mediaBatch = 5", JS)
        self.assertIn("owner_fid", JS)
        self.assertIn("no_auto_media", (ROOT / "web_app.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
