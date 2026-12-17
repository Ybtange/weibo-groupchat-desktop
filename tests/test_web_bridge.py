# -*- coding: utf-8 -*-
"""P1 桥接层单测：纯数据面，不建 Qt 窗口、不联网、不改真实库。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import agent_bridge  # noqa: E402
import quote_parser  # noqa: E402
import store  # noqa: E402
import web_bridge  # noqa: E402


def seed(conn, n: int, group: str, prefix: str) -> None:
    rows = []
    for i in range(n):
        rows.append(store.normalize_row(
            {"id": f"{prefix}{i}", "content": f"{group} 消息{i}",
             "user": "张三" if i % 2 else "李四",
             "time": f"2026-12-15 {8 + i % 10:02d}:{i * 5 % 60:02d}:00"},
            f"gid-{prefix}", group))
    store.upsert_messages(conn, rows)


class WebBridgeTests(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")
        seed(self.conn, 12, "群A", "a")
        seed(self.conn, 4, "群B", "b")
        self.data = web_bridge.BridgeData(self.conn, agent_bridge.load_focus())

    def tearDown(self):
        self.conn.close()

    def test_bootstrap_shape_and_no_credentials(self):
        b = self.data.bootstrap()
        self.assertTrue(b["ok"])
        self.assertEqual(len(b["groups"]), 2)
        self.assertTrue(b["focus"]["sections"])
        self.assertGreater(b["stats"]["matched"], 0)
        blob = json.dumps(b, ensure_ascii=False)
        for word in ("cookie", "SUB=", "api.weibo.com"):
            self.assertNotIn(word, blob.lower() if word == "cookie" else blob)

    def test_messages_order_and_cap(self):
        m = self.data.messages(group="群A", limit=5)
        self.assertEqual(m["count"], 5)
        self.assertEqual(m["limit"], 5)
        self.assertEqual(m["group"], "群A")
        hhmm = [r["hhmm"] for r in m["rows"] if r["hhmm"]]
        self.assertEqual(hhmm, sorted(hhmm), "消息应按阅读顺序（旧→新）返回")
        big = self.data.messages(limit=10**6)
        self.assertEqual(big["limit"], web_bridge.MAX_PAGE)

    def test_row_view_never_exposes_remote_media_url(self):
        r = {"mid": "x1", "user": "李四", "own_content": "分享图片",
             "media": [{"kind": "image", "fid": "999",
                        "url": "https://upload.api.weibo.com/2/mss/msget?fid=999"}],
             "links": [], "quote_depth": 0}
        v = self.data._row_view(r)
        self.assertNotIn("url", json.dumps(v))
        self.assertNotIn("upload.api.weibo.com", json.dumps(v))
        self.assertEqual(v["media"][0]["kind"], "image")
        self.assertIsNone(v["media"][0]["uri"])

    def test_quotes_on_demand(self):
        text = ("「旧发言」\n" + quote_parser.DIVIDER + "\n本人回复")
        row = store.normalize_row(
            {"id": "q1", "content": text, "user": "王五",
             "time": "2026-12-16 09:00:00"}, "gid-a", "群A")
        store.upsert_messages(self.conn, [row])
        q = self.data.quotes("q1")
        self.assertTrue(q["found"])
        self.assertEqual(q["depth"], 1)
        self.assertEqual(q["own"], "本人回复")
        self.assertIn("旧发言", q["segments"][0])
        m = self.data.messages(group="群A", limit=50)
        self.assertNotIn("quote_segments", json.dumps(m))

    def test_media_path_guard(self):
        for key in ("../config.json", "a/b", "", "..", "x\\y"):
            r = self.data.media_path(key)
            self.assertFalse(r["available"], key)
            self.assertEqual(r["reason"], "invalid_name")
        self.assertFalse(self.data.media_path("__no_such_file__.png")["available"])

    def test_dispatch_is_total(self):
        self.assertFalse(self.data.dispatch("unknown_action")["ok"])
        self.assertTrue(self.data.dispatch("focus")["ok"])
        self.assertIn("stats", self.data.dispatch("stats", {"group": "群B"}))
        self.assertTrue(self.data.dispatch("media_uri", {"fid": "999"})["ok"])
        # 非法 limit 不应抛异常，回落到默认页大小
        self.assertEqual(self.data.dispatch("messages", {"limit": "oops"})["limit"],
                         web_bridge.DEFAULT_PAGE)

    def test_focus_config(self):
        f = self.data.focus_config()
        self.assertEqual(f["defaults"]["limit"], 3000)
        self.assertTrue(f["require_citations"])
        self.assertTrue(all("name" in t for t in f["topics"]))


if __name__ == "__main__":
    unittest.main()
