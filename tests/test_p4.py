# -*- coding: utf-8 -*-
"""P4 单测：响应式布局契约、微博头像安全边界与窗口标题一致性。

全部离线：不联网、不写真实数据库/头像缓存，联网函数用 mock 替换。
"""
from __future__ import annotations

import json
import pathlib
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import collector  # noqa: E402
try:
    import publish_build  # 发布态克隆不含本地构建工具，允许缺失
except ImportError:  # pragma: no cover - 仅在 publish/ 内运行时触发
    publish_build = None
import store  # noqa: E402
import web_bridge  # noqa: E402
from paths import avatar_cache_key  # noqa: E402

TITLE = "微博群聊客户端"


class FakeResp:
    def __init__(self, status=200, mime="image/jpeg", chunks=None):
        if chunks is None:
            from PySide6.QtCore import QBuffer, QIODevice
            from PySide6.QtGui import QImage
            buf = QBuffer(); buf.open(QIODevice.WriteOnly)
            image = QImage(2,2,QImage.Format_RGB32); image.fill(0); image.save(buf,'JPEG')
            chunks = (bytes(buf.data()),)
        self.status_code = status
        self.headers = {"content-type": mime}
        self._chunks = chunks
        self.closed = False

    def iter_content(self, _size):
        return iter(self._chunks)

    def close(self):
        self.closed = True


class AvatarUrlBoundary(unittest.TestCase):
    def test_accepts_weibo_cdn_subdomain(self):
        u = "https://tvax1.sinaimg.cn/crop.0.0.650.650.180/a.jpg?KID=imgbed"
        self.assertEqual(collector._checked_avatar_url(u), u)
        self.assertEqual(collector._checked_avatar_url("https://sinaimg.cn/a.jpg"),
                         "https://sinaimg.cn/a.jpg")

    def test_rejects_non_https_or_non_443_or_other_host(self):
        for bad in ("http://tvax1.sinaimg.cn/a.jpg",
                    "https://tvax1.sinaimg.cn:8443/a.jpg",
                    "https://cdn.example.com/a.jpg",
                    "https://sinaimg.cn.evil.com/a.jpg",
                    ""):
            with self.subTest(bad=bad), self.assertRaises(collector.CollectorError):
                collector._checked_avatar_url(bad)

    def test_avatar_url_of_upgrades_http(self):
        d = {"avatar_large": "http://tvax1.sinaimg.cn/a.jpg",
             "profile_image_url": "http://tvax1.sinaimg.cn/s.jpg"}
        self.assertEqual(collector.avatar_url_of(d),
                         "https://tvax1.sinaimg.cn/a.jpg")
        self.assertEqual(collector.avatar_url_of({"profile_image_url":
                                                  "https://tvax1.sinaimg.cn/s.jpg"}),
                         "https://tvax1.sinaimg.cn/s.jpg")
        self.assertEqual(collector.avatar_url_of({}), "")
        self.assertEqual(collector.avatar_url_of(None), "")

    def test_avatar_cache_key_is_digit_only(self):
        self.assertEqual(avatar_cache_key("9000000002"), "av_9000000002")
        self.assertEqual(avatar_cache_key("abc"), "")
        self.assertTrue(avatar_cache_key("uid-9000000002").startswith("av_"))


class StoreAvatarColumns(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")

    def tearDown(self):
        self.conn.close()

    def test_migration_columns_present(self):
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(user_profiles)")}
        self.assertIn("avatar_url", cols)
        self.assertIn("avatar_key", cols)

    def test_upsert_empty_values_do_not_overwrite(self):
        store.upsert_profile(self.conn, "g1", "1001", group_nick="甲",
                             avatar_url="https://tvax1.sinaimg.cn/a.jpg",
                             avatar_key="av_1001.jpg")
        store.upsert_profile(self.conn, "g1", "1001", screen_name="")
        r = self.conn.execute(
            "SELECT group_nick, avatar_url, avatar_key FROM user_profiles").fetchone()
        self.assertEqual(tuple(r), ("甲", "https://tvax1.sinaimg.cn/a.jpg", "av_1001.jpg"))
        self.assertEqual(store.avatar_keys(self.conn), {"1001": "av_1001.jpg"})

    def test_candidates_skip_cached_and_order_by_activity(self):
        rows = [store.normalize_row({"id": f"m{i}", "content": f"消息内容{i}",
                                    "from_uid": "1001" if i < 3 else "1002",
                                    "time": "2026-12-15 09:00:00"}, "g1", "群A")
                for i in range(5)]
        store.upsert_messages(self.conn, rows)
        store.upsert_profile(self.conn, "g1", "1001", group_nick="甲")
        store.upsert_profile(self.conn, "g1", "1002", group_nick="乙",
                             avatar_key="av_1002.jpg")   # 已缓存，应被跳过
        cands = store.avatar_candidates(self.conn, 10)
        self.assertEqual([u for u, _ in cands], ["1001"])
        self.assertEqual(store.group_avatar_keys(self.conn),
                         {"g1": "av_1002.jpg"})


class BridgeAvatarProjection(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")
        self.bridge = web_bridge.BridgeData(self.conn, {})
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        (self.dir / "av_1001.jpg").write_bytes(b"JPEGDATA")
        self.patch = mock.patch.object(web_bridge, "AVATAR_DIR", self.dir)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()
        self.conn.close()

    def test_avatar_uri_rejects_traversal_and_remote(self):
        self.assertTrue(self.bridge._avatar_uri("av_1001.jpg"))
        for bad in ("../secret.jpg", "av_1001.jpg/../../x", "av_1001.jpg\\..\\..\\x",
                    "https://tvax1.sinaimg.cn/a.jpg", "av_missing.jpg"):
            with self.subTest(bad=bad):
                self.assertIsNone(self.bridge._avatar_uri(bad))

    def test_row_view_and_groups_only_carry_local_uris(self):
        self.bridge._user_avatars = {"1001": self.bridge._avatar_uri("av_1001.jpg")}
        self.bridge._group_avatars = {"g1": self.bridge._avatar_uri("av_1001.jpg")}
        row = {"mid": "m1", "from_uid": "1001", "user": "甲", "date": "2026-12-15",
               "own_content": "正文", "media": [], "links": []}
        view = self.bridge._row_view(row)
        self.assertEqual(view["from_uid"], "1001")
        self.assertTrue(str(view["avatar"]).startswith("file:///"))
        self.assertNotIn("sinaimg", str(view["avatar"]))
        self.assertNotIn("avatar_url", view)   # 源 URL 绝不进前端数据面
        self.assertNotIn("sync_avatars", web_bridge.ACTIONS)
        self.assertNotIn("sync_avatars", web_bridge.ASYNC_ACTIONS)


class DownloadAvatarBehaviour(unittest.TestCase):
    def test_referer_and_no_cookie_and_403_no_retry(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            with mock.patch.object(collector, "AVATAR_DIR", pathlib.Path(tmp.name)), \
                 mock.patch.object(collector, "_consume_budget"), \
                 mock.patch.object(collector.requests, "get",
                                   return_value=FakeResp()) as get:
                r = collector.download_avatar(
                    {"user_agent": "Mozilla/5.0"}, "1001",
                    "https://tvax1.sinaimg.cn/a.jpg")
                self.assertEqual(r["key"], "av_1001.jpg")
                self.assertFalse(r["cached"])
                kwargs = get.call_args.kwargs
                self.assertEqual(kwargs["headers"]["Referer"], "https://weibo.com/")
                self.assertNotIn("Cookie", kwargs["headers"])
                self.assertFalse(kwargs["allow_redirects"])
                self.assertTrue((pathlib.Path(tmp.name) / "av_1001.jpg").is_file())
                # 缓存命中：不再发起任何请求
                get.reset_mock()
                r2 = collector.download_avatar({}, "1001", "https://tvax1.sinaimg.cn/a.jpg")
                self.assertTrue(r2["cached"])
                get.assert_not_called()
            with mock.patch.object(collector, "AVATAR_DIR", pathlib.Path(tmp.name)), \
                 mock.patch.object(collector, "_consume_budget"), \
                 mock.patch.object(collector.requests, "get",
                                   return_value=FakeResp(status=403)) as get403:
                with self.assertRaises(collector.CollectorError):
                    collector.download_avatar({}, "1002", "https://tvax1.sinaimg.cn/b.jpg")
                self.assertEqual(get403.call_count, 1)  # 403 不重试
        finally:
            tmp.cleanup()


class LayoutAndTitleContract(unittest.TestCase):
    def test_window_is_fluid(self):
        css = (ROOT / "web" / "style.css").read_text(encoding="utf-8")
        rule = re.search(r"\.window\{[^}]*\}", css).group(0)
        self.assertNotIn("1440px", rule)
        self.assertNotIn("880px", rule)
        self.assertIn("flex:1", rule)
        self.assertIn("width:100%", rule)
        self.assertIn("display:flex;flex-direction:column", (ROOT / "web" / "style.css")
                      .read_text(encoding="utf-8"))
        self.assertIn("clamp(228px,20vw,288px)", css)
        self.assertIn("clamp(272px,22vw,320px)", css)
        self.assertIn("position:absolute;left:22px;bottom:126px", css)

    def test_popover_lives_inside_composer(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        composer = html.split('<div class="composer">', 1)[1].split(
            '<div class="readonly">', 1)[0]
        self.assertIn('id="attachPanel"', composer)
        self.assertEqual(html.count('id="attachPanel"'), 1)

    def test_title_unified(self):
        for name in ("web_app.py", "p1_probe.py", "p2_probe.py", "p4_probe.py",
                     "web/index.html"):
            p = ROOT / name
            if not p.is_file():
                continue  # 发布态白名单不含 p1_probe 等本机开发探针
            s = p.read_text(encoding="utf-8")
            self.assertIn(TITLE, s, name)
            self.assertNotIn("只读视图</title>", s, name)
        self.assertIn('TITLE = "微博群聊客户端"',
                      (ROOT / "web_app.py").read_text(encoding="utf-8"))

    def test_avatar_sync_not_attached_to_poll_timer(self):
        app = (ROOT / "web_app.py").read_text(encoding="utf-8")
        self.assertNotIn('submit("sync_avatars"', app)
        self.assertIn("runtime.receive_mode != 'paused' and api.submit('poll', {'timer': True})", app)
        self.assertTrue(callable(collector.sync_avatars))
        self.assertIn("sync_avatars", (ROOT / "web_runtime.py").read_text(encoding="utf-8"))

    def test_publish_whitelist_carries_p4_files(self):
        if publish_build is None:
            self.skipTest("发布态仓库不含 publish_build.py")
        self.assertIn("p4_probe.py", publish_build.WHITELIST)
        self.assertIn("tests/test_p4.py", publish_build.WHITELIST)
        cfg = publish_build.publish_safety(json.loads(
            (ROOT / "config.example.json").read_text(encoding="utf-8")))
        self.assertFalse(cfg["safety"]["allow_realtime_poll"])
        self.assertFalse(cfg["safety"]["allow_message_sending"])


if __name__ == "__main__":
    unittest.main()
