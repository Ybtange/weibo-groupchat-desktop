# -*- coding: utf-8 -*-
"""纯逻辑单元测试：不建 tkinter 窗口、不联网、不改真实库。

运行：python -m unittest discover -s tests -v
     或（可选安装 pytest 后）：pytest tests
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import agent_bridge  # noqa: E402
import attachment_library  # noqa: E402
import budget  # noqa: E402
import collector  # noqa: E402
import config_schema  # noqa: E402
import web_bridge  # noqa: E402
import runtime  # noqa: E402
import services  # noqa: E402
import store  # noqa: E402
import viewmodel  # noqa: E402


def seed(conn, n: int = 8, *, group: str = "群A") -> None:
    rows = []
    for i in range(n):
        r = store.normalize_row(
            {"id": f"m{i}", "content": f"消息{i} 链接", "user": "张三" if i % 2 else "李四",
             "time": f"2026-12-15 {8 + i % 10:02d}:{i * 5 % 60:02d}:00"},
            "gid", group)
        rows.append(r)
    store.upsert_messages(conn, rows)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")
        seed(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_where_matches_count(self):
        cases = [
            {}, {"group": "群A"}, {"time_from": "09:00", "time_to": "15:00"},
            {"keywords": ["消息", "链接"], "keyword_mode": "any"},
            {"user_like": "张", "date_from": "2026-12-15", "date_to": "2026-12-15"},
            {"include_noise": False, "time_from": "00:00"},
        ]
        for kw in cases:
            with self.subTest(kw=kw):
                rows = store.query(self.conn, **kw, limit=10000)
                self.assertEqual(store.count_rows(self.conn, **kw), len(rows))

    def test_hhmm_materialized(self):
        got = {r["mid"]: r["hhmm"] for r in store.query(self.conn)}
        self.assertEqual(got["m0"], "08:00")
        self.assertEqual(got["m3"], "11:15")
        self.assertIsNone(store._hhmm_of("格式异常"))
        idx = {r[1] for r in self.conn.execute("PRAGMA index_list(messages)")}
        self.assertIn("idx_msg_hhmm", idx)
        # NULL 时刻不应被静默算进 00:00 区间
        self.conn.execute("UPDATE messages SET hhmm=NULL WHERE mid='m0'")
        rows = store.query(self.conn, time_from="00:00", time_to="23:59")
        self.assertNotIn("m0", [r["mid"] for r in rows])

    def test_page_offset(self):
        for mid in ("m0", "m4", "m7"):
            off = store.page_offset_for_mid(self.conn, mid, "群A", 3)
            self.assertIsNotNone(off)
            self.assertEqual(off % 3, 0)
            page = store.query(self.conn, group="群A", latest=True, limit=3, offset=off)
            self.assertIn(mid, [r["mid"] for r in page])
        self.assertIsNone(store.page_offset_for_mid(self.conn, "不存在", "群A", 3))

    def test_archive_counts(self):
        c = store.archive_counts(self.conn)
        self.assertEqual(c["total"], c["real"] + c["demo"])
        self.assertEqual(c["total"], 8)


class BudgetTests(unittest.TestCase):
    def test_sliding_window_and_stepped_cooldown(self):
        now = [0.0]
        b = budget.RequestBudget(max_per_hour=2, clock=lambda: now[0])
        b.try_consume()
        b.try_consume()
        with self.assertRaises(budget.BudgetExceeded):
            b.try_consume()
        now[0] = 3600.1
        b.try_consume()
        self.assertEqual(b.status()["used"], 1)
        self.assertEqual(b.cool(), 300)
        self.assertGreater(b.status()["cooldown_left"], 0)
        b.recover()

    def test_configure_and_jitter(self):
        b = budget.RequestBudget()
        b.configure({"max_api_requests_per_hour": 60})
        self.assertEqual(b.status()["max"], 60)
        for _ in range(20):
            self.assertTrue(48 <= budget.RequestBudget.jitter(60) <= 72)

    def test_network_timeout_is_recoverable(self):
        import requests
        from unittest.mock import patch
        with patch.object(collector, "safe_get", side_effect=requests.Timeout("x")):
            with self.assertRaises(collector.TransientNetworkError):
                collector._api_get({"page_size": 20}, "12345", "0")


class BridgeTests(unittest.TestCase):
    def test_context_truncation_is_explicit(self):
        conn = store.connect(":memory:")
        try:
            seed(conn, 8)
            focus = {"defaults": {"limit": 3}, "topics": [],
                     "output": {"sections": []}}
            kw = dict(date_from="2026-12-15", date_to="2026-12-15")
            ctx = agent_bridge.build_context(conn, focus, **kw)
            self.assertEqual(ctx["limit"], 3)
            self.assertEqual(ctx["matched"], 3)
            self.assertEqual(ctx["matched_total"], 8)
            self.assertTrue(ctx["truncated"])
            self.assertIn("建议缩小日期范围", agent_bridge.context_to_markdown(ctx))
            full = agent_bridge.build_context(conn, focus, limit=100, **kw)
            self.assertEqual(full["matched"], 8)
            self.assertFalse(full["truncated"])
            self.assertNotIn("建议缩小日期范围", agent_bridge.context_to_markdown(full))
        finally:
            conn.close()


class ViewModelTests(unittest.TestCase):
    def test_freshness(self):
        f = viewmodel.Freshness()
        self.assertEqual(f.text(), "尚无同步记录")
        f.mark_sync()
        f.mark_poll()
        self.assertIn("上次入库", f.text())
        self.assertIn("上次接收", f.text())
        f.mark_poll(failed=True)
        self.assertIn("接收失败", f.text(failed=True))

    def test_attachment_library(self):
        al = attachment_library
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / "a.gif").write_bytes(b"GIF89a")
            (folder / "b.jpg").write_bytes(b"jpeg")
            (folder / "c.txt").write_bytes(b"text")
            (folder / "d.png").write_bytes(b"0" * (al.MAX_FILE_BYTES + 1))
            self.assertTrue(al.validate(folder / "a.gif")[0])
            self.assertFalse(al.validate(folder / "c.txt")[0])
            self.assertIn("5 MB", al.validate(folder / "d.png")[1])
            imgs = al.scan(folder, {"a": "fid_a"}, kind="image")
            self.assertEqual({x["name"] for x in imgs}, {"a.gif", "b.jpg"})
            self.assertEqual([x["name"] for x in al.scan(folder, kind="sticker")], ["a.gif"])
            self.assertEqual(len(al.scan(folder, kind="image", limit=1)), 1)
            self.assertEqual(next(x for x in imgs if x["name"] == "a.gif")["fid"], "fid_a")
            self.assertEqual(next(x for x in imgs if x["name"] == "b.jpg")["fid"], None)
            self.assertEqual(al.scan(folder / "missing", {}), [])
            self.assertIn("5 MB", al.format_hint())
            self.assertEqual(len(al.filetypes()), 2)

    def test_stats_text(self):
        rows = [{"user": "张三", "date": "2026-12-15", "content": "待办 链接"},
                {"user": "张三", "date": "2026-12-15", "content": "风险"},
                {"user": "李四", "date": "2026-12-14", "content": "普通"}]
        text = viewmodel.stats_text(rows, 3, {"real": 3, "demo": 0, "total": 3},
                                   {"topics": [{"name": "待办", "priority": 1,
                                                "keywords": ["待办"]}]})
        self.assertIn("真实消息      3 条", text)
        self.assertIn("活跃发言人    2 人", text)
        self.assertIn("P1 待办  1", text)


class ConfigSchemaTests(unittest.TestCase):
    def test_real_config_passes(self):
        # 发布仓库不含运行期凭据文件；该断言只在工作副本中生效
        if not (ROOT / "config.json").is_file():
            self.skipTest("发布仓库不含 config.json")
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        failed = [c for c in config_schema.validate(cfg) if c["required"] and not c["ok"]]
        self.assertEqual(failed, [])

    def test_bad_config_detected(self):
        checks = config_schema.validate({
            "groups": [{"id": "1"}], "safety": {"allow_message_sending": "yes"},
            "realtime_poll_seconds": 2, "request_delay_seconds": [0, 1],
            "media_upload_url": "http://evil.example/up",
            "extra_params": [], "send_payload_mode": "xml", "send_fids_format": "raw",
            "max_send_media": 0,
        })
        bad = {c["item"] for c in checks if c["required"] and not c["ok"]}
        for item in ("群 1 结构完整", "safety.allow_message_sending 为布尔",
                     "轮询间隔 >= 60 秒", "请求间隔为 [下限, 上限]",
                     "send_payload_mode 合法", "send_fids_format 合法",
                     "max_send_media >= 1", "extra_params 为对象",
                     "图片上行端点为 HTTPS 微博域"):
            self.assertIn(item, bad)


class MiscTests(unittest.TestCase):
    def test_task_runner_shutdown(self):
        r = runtime.TaskRunner(lambda e: None,
                               connector=lambda: store.connect(":memory:"))
        self.assertTrue(r.submit("probe", "探测", lambda conn: 1))
        r.release("probe")
        r.shutdown(timeout=1.0)
        self.assertFalse(r.submit("probe", "探测", lambda conn: 1))

    def test_history_validators(self):
        db = store.connect(':memory:')
        self.addCleanup(db.close)
        api = web_bridge.BridgeData(db)
        for day, valid in [('2026-12-15', True), ('2026-02-29', False),
                           ('2026/12/15', False), ('20261215', False)]:
            with self.subTest(day=day):
                result = api.dispatch('history_search', {'group': '11', 'day': day})
                self.assertEqual(result['ok'], valid)

    def test_export_summary(self):
        svc = services.ExportService(None, {})
        ctx = {"date_from": "2026-12-15", "date_to": "2026-12-15", "matched": 7}
        text = svc.summary(ctx, ["要点速览"], "", 200, range_label="今天")
        self.assertIn("今天", text)
        self.assertIn("命中：7 条消息", text)


class CollectorSafetyTests(unittest.TestCase):
    def test_auth_failure_21301(self):
        for key in ('error_code', 'code', 'errno'):
            for value in (21301, '21301'):
                with self.subTest(key=key, value=value):
                    with self.assertRaisesRegex(collector.StopSafely, '认证失败.*21301.*重新扫码'):
                        collector._check_payload({key: value, 'result': False}, {})
        with self.assertRaisesRegex(collector.StopSafely, '未知业务错误码'):
            collector._check_payload({'error_code': 999999}, {})
        with self.assertRaises(collector.CooldownRequired):
            collector._check_payload({'error_code': 10023}, {})
        collector._check_payload({'result': True, 'messages': []}, {})

    """会话摘要解析与媒体请求信任边界（全部离线、mock 网络）。"""

    def test_media_headers_and_host(self):
        h = collector._build_media_headers(
            {"cookie": "SUB=SECRET", "extra_headers": {"X-Auth": "SECRET"}})
        self.assertEqual(h["Cookie"], "SUB=SECRET")  # msget 私有附件必须鉴权
        self.assertNotIn("X-Auth", h)
        self.assertEqual(str(h).count("SECRET"), 1)
        self.assertTrue(collector._checked_media_url(
            "https://upload.api.weibo.com/2/mss/msget?fid=1"))
        for bad in ("https://api.weibo.com/x", "https://evil.com/x",
                    "http://upload.api.weibo.com/x",
                    "https://upload.api.weibo.com:8443/x"):
            with self.assertRaises(collector.CollectorError):
                collector._checked_media_url(bad)

    def test_media_cache_hit_skips_request(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "fid-unit.jpg").write_bytes(b"fake-jpeg")
            with patch.object(collector, "MEDIA_DIR", Path(td)):
                with patch.object(collector.requests, "get") as g:
                    hit = collector.download_media({"cookie": "SUB=SECRET"}, "fid-unit")
        self.assertFalse(g.called)
        self.assertTrue(hit["cached"])
        self.assertEqual(hit["mime"], "image/jpeg")

    def test_media_403_is_auth_error(self):
        class Resp:
            status_code = 403
            headers = {}
            def close(self):
                pass
        with patch.object(collector.requests, "get", return_value=Resp()):
            with self.assertRaises(collector.MediaAuthError):
                collector.download_media({"cookie": "SUB=SECRET"}, "fid-403-unit")

    def test_contact_summaries_parse(self):
        payload = {"contacts": [
            {"user": {"id": "123"}, "message": {"mid": "900"}, "unread_count": 0},
            {"user": {"id": "bad-id"}, "message": {"mid": "1"}},
            {"user": {}, "message": {}},
        ]}
        class Resp:
            status_code = 200
            headers = {}
            def json(self):
                return payload
        orig = collector.BUDGET
        collector.BUDGET = budget.RequestBudget(max_per_hour=10)
        try:
            with patch.object(collector, "safe_get", return_value=Resp()) as g:
                sm = collector.fetch_contact_summaries({})
            self.assertEqual(sm, {"123": "900"})
            self.assertEqual(g.call_args.kwargs["params"], {"count": 100})
        finally:
            collector.BUDGET = orig

    def test_summary_respects_budget(self):
        orig = collector.BUDGET
        tiny = budget.RequestBudget(max_per_hour=1)
        tiny.try_consume()
        collector.BUDGET = tiny
        try:
            with patch.object(collector, "safe_get") as g:
                with self.assertRaises(collector.CooldownRequired):
                    collector.fetch_contact_summaries({})
                self.assertFalse(g.called)
        finally:
            collector.BUDGET = orig


if __name__ == "__main__":
    unittest.main()
