# -*- coding: utf-8 -*-
"""视频播放链路回归：QtWebEngine 无 H.264 解码时的原生窗口与降级契约。

全程离线：不建窗口、不联网、不读真实缓存，仅校验前端/桥接/发布清单的
静态契约与原生播放 Slot 的安全行为。
"""
from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import store  # noqa: E402
import web_bridge  # noqa: E402
import web_runtime  # noqa: E402

JS = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "style.css").read_text(encoding="utf-8")
BRIDGE = (ROOT / "web_bridge.py").read_text(encoding="utf-8")
PLAYER = (ROOT / "video_window.py").read_text(encoding="utf-8")
APP = (ROOT / "web_app.py").read_text(encoding="utf-8")
DEPS = (ROOT / "requirements-web.txt").read_text(encoding="utf-8")


class FrontendContractTests(unittest.TestCase):
    def test_native_player_dispatch(self):
        for token in ("function launchVideo(", "function inlineVideoSupported(",
                      "function openSystemVideo(", "st.api.playVideo",
                      "launchVideo(video.getAttribute('data-key')",
                      "launchVideo(r.key, r.uri)", "data-key=\"",
                      "setAttribute('data-key'", "call('open_media'",
                      "canPlayType('video/mp4; codecs=\"avc1.42E01E, mp4a.40.2\"')"):
            self.assertIn(token, JS, token)

    def test_video_card_has_stable_box(self):
        # inline-block 不能再用父容器百分比宽度，否则容器塌陷、角标脱离预览图
        self.assertIn("width:min(220px,24vw)", CSS)
        self.assertIn("height:150px", CSS)
        self.assertIn(".media-video .mediathumb{margin-top:0;width:100%;height:100%", CSS)
        self.assertIn(".media-video .play-badge{position:absolute;left:50%;top:50%", CSS)
        self.assertIn("pointer-events:none", CSS)

    def test_native_window_contract(self):
        for token in ("QMediaPlayer", "QVideoWidget", "setSourceDevice",
                      "media_kinds.cached_path", "QFile", "def attach_player",
                      "def open_key", "def closeEvent"):
            self.assertIn(token, PLAYER, token)
        self.assertIn("def playVideo(self, key)", BRIDGE)
        self.assertIn("def first_play(key)", APP)
        self.assertIn("self.video_window.close()", APP)
        self.assertIn("PySide6.QtMultimedia", DEPS)


class PlayVideoSlotTests(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")
        self.addCleanup(self.conn.close)
        cfg = {"cookie": ""}
        self.api = web_bridge.make_qt_api(
            web_bridge.BridgeData(self.conn, {}, web_runtime.Runtime(self.conn, cfg_loader=lambda: cfg)))

    def test_missing_handler_returns_false(self):
        self.assertFalse(self.api.playVideo("some.mp4"))

    def test_handler_result_is_forwarded(self):
        seen = []
        self.api.video_handler = lambda key: seen.append(key) or True
        self.assertTrue(self.api.playVideo("clip.mp4"))
        self.assertEqual(seen, ["clip.mp4"])
        self.api.video_handler = lambda key: False
        self.assertFalse(self.api.playVideo("clip.mp4"))

    def test_handler_exception_is_contained(self):
        def broken(_key):
            raise RuntimeError("解码后端异常")
        self.api.video_handler = broken
        self.assertFalse(self.api.playVideo("clip.mp4"))

    def test_key_is_bounded(self):
        seen = []
        self.api.video_handler = lambda key: seen.append(key) or True
        self.api.playVideo("x" * 900)
        self.assertEqual(len(seen[0]), 256)


if __name__ == "__main__":
    unittest.main()
