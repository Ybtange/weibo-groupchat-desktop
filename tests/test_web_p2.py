# -*- coding: utf-8 -*-
"""P2 数据面单测：未读角标语义、能力投影、意图 / 导出 / 发言熔断。

全部使用内存库与假配置，不建 Qt 窗口、不发起任何网络请求、不写真实库或 exports。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import agent_bridge  # noqa: E402
import attachment_library  # noqa: E402
import collector  # noqa: E402
import store  # noqa: E402
import web_bridge  # noqa: E402
import web_runtime  # noqa: E402

FAKE_SECRET = "SUB=FAKE_VALUE_FOR_LEAK_CHECK"


def fake_cfg(**overrides) -> dict:
    cfg = {
        "cookie": FAKE_SECRET,
        "safety": {"allow_realtime_poll": False, "allow_message_sending": False,
                   "no_message_sending": True, "auto_receive_on_start": False},
        "groups": [{"id": "1001", "name": "群A"}],
        "realtime_poll_seconds": 60,
        "media_upload_url": "",
    }
    cfg.update(overrides)
    return cfg


def seed(conn, n: int, group: str, gid: str, prefix: str) -> None:
    rows = [store.normalize_row(
        {"id": f"{prefix}{i}", "content": f"{group} 消息{i}", "user": "张三",
         "time": f"2026-12-15 {9 + i % 8:02d}:00:00"}, gid, group)
        for i in range(n)]
    store.upsert_messages(conn, rows)


class P2DataTests(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")
        seed(self.conn, 12, "群A", "g1", "a")
        seed(self.conn, 4, "群B", "g2", "b")
        self.focus = agent_bridge.load_focus()
        # 单测不得真的弹出资源管理器；真实打开行为由下面的用例单独 mock 验证
        self.real_reveal = web_runtime._reveal_export
        self.reveal_patcher = mock.patch.object(
            web_runtime, "_reveal_export",
            return_value={"revealed": False, "reason": "unit-test"})
        self.reveal_mock = self.reveal_patcher.start()
        self.runtime = web_runtime.Runtime(self.conn, self.focus,
                                           cfg_loader=lambda: fake_cfg())
        self.data = web_bridge.BridgeData(self.conn, self.focus, self.runtime)

    def tearDown(self):
        self.reveal_patcher.stop()
        self.conn.close()

    # ---- 未读角标语义 ----
    def test_baseline_does_not_turn_archive_into_unread(self):
        """首次启动：已有归档视为已读，角标不显示 count（全部消息数）。"""
        g = self.data.bootstrap()["groups"]
        self.assertEqual(len(g), 2)
        self.assertTrue(all(x["unread"] == 0 for x in g))
        self.assertTrue(all(x["count"] > 0 for x in g))
        counts = {x["group_name"]: x["count"] for x in g}
        self.assertEqual(counts["群A"], 12)
        self.assertEqual(counts["群B"], 4)

    def test_unread_counts_only_newly_inserted_messages(self):
        seed(self.conn, 3, "群B", "g2", "c")
        g = {x["group_name"]: x for x in self.data.dispatch("groups")["groups"]}
        self.assertEqual(g["群B"]["unread"], 3)
        self.assertEqual(g["群B"]["count"], 7)
        self.assertEqual(g["群A"]["unread"], 0)
        u = self.data.dispatch("unread")["unread"]
        self.assertEqual(u.get("g2"), 3)

    def test_mark_read_clears_only_target_group(self):
        seed(self.conn, 3, "群B", "g2", "c")
        seed(self.conn, 2, "群A", "g1", "d")
        self.assertEqual(self.data.dispatch("unread")["unread"], {"g2": 3, "g1": 2})
        r = self.data.dispatch("mark_read", {"group": "群B"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["marked"], {"g2": 19})
        self.assertEqual(r["unread"], {"g1": 2})
        g = {x["group_name"]: x for x in self.data.dispatch("groups")["groups"]}
        self.assertEqual(g["群B"]["unread"], 0)
        self.assertEqual(g["群A"]["unread"], 2)

    def test_badge_value_never_equals_total_count(self):
        """回归用户反馈：右下角角标取 unread，不取 count。"""
        seed(self.conn, 5, "群B", "g2", "e")
        for g in self.data.dispatch("groups")["groups"]:
            self.assertNotEqual(g["unread"], g["count"])

    # ---- 能力投影与凭据边界 ----
    def test_capabilities_never_leaks_cookie(self):
        r = self.data.dispatch("capabilities")
        self.assertTrue(r["ok"])
        blob = json.dumps(r, ensure_ascii=False)
        self.assertNotIn(FAKE_SECRET, blob)
        self.assertNotIn("SUB=", blob)
        self.assertNotIn("api.weibo.com", blob)
        c = r["capabilities"]
        self.assertTrue(c["has_cookie"])
        self.assertFalse(c["allow_realtime_poll"])
        self.assertFalse(c["allow_message_sending"])
        self.assertEqual(c["configured_groups"], [{"id": "1001", "name": "群A"}])

    def test_poll_disabled_is_no_network(self):
        r = self.data.dispatch("poll")
        self.assertFalse(r["ok"])
        self.assertEqual(r["results"], [])
        self.assertIn("allow_realtime_poll", r["error"])

    def test_poll_aggregates_and_refreshes_unread(self):
        """用桩替换 poll_once：验证结果汇总与未读水位联动，零联网。"""
        self.runtime._cfg_loader = lambda: fake_cfg(
            safety={"allow_realtime_poll": True, "allow_message_sending": False,
                    "no_message_sending": True, "auto_receive_on_start": False})
        self.runtime.receive_mode = 'full'
        seed(self.conn, 3, "群A", "g1", "f")   # 模拟本轮新入库
        with mock.patch.object(collector, "poll_once",
                               return_value={"new": 3, "fetched": 3, "pages": 1}):
            r = self.data.dispatch("poll")
        self.assertTrue(r["ok"])
        self.assertEqual(r["new_total"], 3)
        self.assertEqual(r["results"][0]["group"], "群A")
        self.assertEqual(r["unread"].get("g1"), 3)

    def test_default_full_and_persistent_pause(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = fake_cfg(safety={'allow_realtime_poll': True, 'auto_receive_on_start': True})
            path = Path(td) / 'config.json'
            rt = web_runtime.Runtime(self.conn, self.focus, cfg_loader=lambda: cfg, config_path=path)
            before = rt.unread()
            with mock.patch.object(collector, 'fetch_contact_summaries', return_value={'1001':'987'}) as heads, mock.patch.object(collector, 'poll_once') as detail:
                self.assertEqual(rt.receive_mode, 'full')
                self.assertFalse(rt.set_receive_mode('summary')['ok'])
                detail.return_value = {'new': 0, 'fetched': 1}
                self.assertTrue(rt.poll(timer=True)['ok'])
                self.assertTrue(detail.called)
                detail.reset_mock()
                self.assertFalse(rt.verify_sent('群A', 'test')['confirmed'])
                self.assertFalse(rt.set_receive_mode('full')['ok'])
                self.assertTrue(rt.set_receive_mode('paused')['ok'])
                self.assertFalse(rt.poll()['ok'])
                self.assertFalse(rt.poll(timer=True)['ok'])
                self.assertEqual(web_runtime.Runtime(self.conn, self.focus, config_path=path).receive_mode, 'paused')
                heads.assert_not_called()
                detail.assert_not_called()
            self.assertEqual(rt.unread(), before)
            self.assertIsNone(store.get_sync_state(self.conn, '1001'))

    def test_local_read_cannot_ack_new_arrivals(self):
        seed(self.conn, 2, '群A', 'g1', 'visible')
        self.runtime.mark_read('g1', ['visible0'])
        self.assertEqual(self.runtime.unread()['unread']['g1'], 1)
        self.runtime.mark_read('g1', ['a0'])
        self.assertEqual(self.runtime.unread()['unread']['g1'], 1)

    def test_full_poll_observes_only_and_never_sends_read_cursor(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = fake_cfg(safety={'allow_realtime_poll': True}, max_poll_pages=1,
                           extra_params={'last_read_mid': '777', 'ack': True})
            path = Path(td) / 'config.json'
            rt = web_runtime.Runtime(self.conn, self.focus, cfg_loader=lambda: cfg, config_path=path)
            self.assertTrue(rt.set_receive_mode('full', True)['ok'])
            with mock.patch.object(collector, 'safe_get') as get, mock.patch.object(collector, '_consume_budget'), mock.patch.object(collector, 'sync_sender_profiles'), mock.patch.object(collector, 'safe_post') as post:
                get.return_value.status_code = 200
                get.return_value.json.return_value = {'result': True, 'messages': [{'mid':'123', 'time':'2026-12-15 12:00:00', 'content':'Hello'}], 'last_read_mid':'777'}
                result = rt.poll()
                self.assertEqual(result['new_total'], 1, result)
                self.assertEqual(set(get.call_args.kwargs['params']), {'id', 'max_mid', 'count'})
                post.assert_not_called()
            self.assertEqual(rt.unread()['unread'].get('1001', 0), 0)  # 首次建基线不计入实时未读
            self.assertEqual(self.conn.execute("SELECT arrival FROM messages WHERE mid='123'").fetchone()[0], 'baseline')
            store.set_sync_state(self.conn,'1001','群A',newest_mid='99')
            self.assertEqual(store.get_sync_state(self.conn,'1001')['newest_mid'], '123')
            self.assertEqual(web_runtime.Runtime(self.conn, self.focus, config_path=path).receive_mode, 'full')
            obs = (path.parent / 'data' / 'read_observations.json').read_text(encoding='utf-8')
            self.assertIn('777', obs)
            self.assertNotIn('Hello', obs)

    # ---- 发言熔断 ----
    def test_send_blocked_by_safety_switch(self):
        r = self.data.dispatch("send", {"confirmed": True, "group": "群A", "text": "测试"})
        self.assertFalse(r["ok"])
        self.assertIn("no_message_sending", r["error"])
        self.assertEqual(store.stats(self.conn)["total_in_db"], 16)

    def test_send_unknown_group_is_rejected_before_network(self):
        self.runtime._cfg_loader = lambda: fake_cfg(
            safety={"allow_realtime_poll": False, "allow_message_sending": True,
                    "no_message_sending": False, "auto_receive_on_start": False})
        r = self.data.dispatch("send", {"confirmed": True, "group": "不存在的群", "text": "测试"})
        self.assertFalse(r["ok"])
        self.assertIn("groups", r["error"])

    # ---- 意图 / 导出 / 附件 / 登录 ----
    def test_intent_action_is_local_and_backfills(self):
        r = self.data.dispatch("intent", {"text": "总结最近 3 天，只看待办和争议"})
        self.assertTrue(r["ok"])
        self.assertTrue(r["understood"])
        self.assertIn("待办与承诺", r["sections"])
        self.assertIn("争议与分歧", r["sections"])
        self.assertIsNotNone(r["date_from"])
        self.assertIsNotNone(r["date_to"])
        self.assertIn("回填", r["reply"])

    def test_export_writes_only_to_configured_local_dir(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(web_runtime, "EXPORTS_DIR", Path(td)):
                r = self.data.dispatch("export", {"group": "群A", "sections": ["要点速览"]})
            self.assertTrue(r["ok"], r.get("error"))
            self.assertTrue((Path(td) / r["name"]).is_file())
            self.assertGreater(r["bytes"], 0)
            self.assertEqual(r["sections"], ["要点速览"])
            self.assertNotIn(FAKE_SECRET, json.dumps(r, ensure_ascii=False))

    def test_export_reveals_its_own_folder(self):
        """导出成功后必须调用一次「打开所在文件夹」，且只传产物自身路径。"""
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(web_runtime, "EXPORTS_DIR", Path(td)):
                r = self.data.dispatch("export", {"group": "群A", "sections": ["要点速览"]})
            self.assertTrue(r["ok"], r.get("error"))
            self.assertEqual(self.reveal_mock.call_count, 1)
            self.assertEqual(Path(self.reveal_mock.call_args[0][0]).parent, Path(td))
            self.assertIn("revealed", r)

    def test_reveal_export_is_confined_to_exports_dir(self):
        """越界路径 / 非文本产物一律拒绝打开，不触碰 subprocess。"""
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "elsewhere.md"
            bad.write_text("x", encoding="utf-8")
            with mock.patch.object(web_runtime.subprocess, "Popen") as popen:
                self.assertFalse(self.real_reveal(bad)["revealed"])
            popen.assert_not_called()
            with mock.patch.object(web_runtime, "EXPORTS_DIR", Path(td)), \
                 mock.patch.object(web_runtime, "_reveal_windows",
                                   return_value="shell-select") as win, \
                 mock.patch.object(web_runtime.subprocess, "Popen") as popen2:
                f = Path(td) / "context_web_test.md"
                f.write_text("x", encoding="utf-8")
                got = self.real_reveal(f)
                self.assertTrue(got["revealed"])
                self.assertEqual(got["via"], "shell-select")
                win.assert_called_once()
                popen2.assert_not_called()

    def test_reveal_windows_falls_back_to_explorer(self):
        """Shell API 不可用时回退 explorer 分离参数，仍不拼接命令字符串。"""
        if os.name != "nt":
            self.skipTest("Windows only")
        import ctypes
        with mock.patch.object(ctypes.windll.shell32, "SHParseDisplayName",
                               return_value=-1), \
             mock.patch.object(web_runtime.subprocess, "Popen") as popen:
            via = web_runtime._reveal_windows(Path("x/a.md"), Path("x"))
        self.assertEqual(via, "explorer-select")
        args, kw = popen.call_args
        self.assertEqual(args[0][:2], ["explorer.exe", "/select,"])
        self.assertFalse(kw.get("shell", False))

    def test_reveal_windows_opens_folder_on_total_failure(self):
        """命令行也失败时至少打开所在目录，绝不执行产物。"""
        if os.name != "nt":
            self.skipTest("Windows only")
        import ctypes
        with mock.patch.object(ctypes.windll.shell32, "SHParseDisplayName",
                               return_value=-1), \
             mock.patch.object(web_runtime.subprocess, "Popen",
                               side_effect=OSError("no explorer")), \
             mock.patch.object(web_runtime.os, "startfile") as startfile:
            via = web_runtime._reveal_windows(Path("x/a.md"), Path("x"))
        self.assertEqual(via, "explorer-folder")
        self.assertEqual(str(startfile.call_args[0][0]), str(Path("x")))

    def test_attachments_shape(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "demo.png").write_bytes(b"\x89PNG\r\n" + b"0" * 64)
            with mock.patch.object(attachment_library, "ensure_library", return_value=Path(td)):
                with mock.patch.object(store, "media_fids", return_value={"demo": "fid-1"}):
                    r = self.data.dispatch("attachments")
        self.assertTrue(r["ok"])
        self.assertFalse(r["upload_configured"])
        self.assertEqual(len(r["items"]), 1)
        self.assertEqual(r["items"][0]["fid"], "fid-1")
        self.assertTrue(r["items"][0]["sendable"])

    def test_login_cancel_without_session_is_total(self):
        self.assertTrue(self.data.dispatch("login_cancel")["ok"])
        self.assertFalse(self.data.dispatch("login_check")["ok"])

    # ---- 桥接层整体 ----
    def test_async_actions_and_dispatch_are_total(self):
        self.assertIn("poll", web_bridge.ASYNC_ACTIONS)
        self.assertIn("send", web_bridge.ASYNC_ACTIONS)
        self.assertIn("export", web_bridge.ASYNC_ACTIONS)
        self.assertTrue(all(a in web_bridge.ACTIONS for a in web_bridge.ASYNC_ACTIONS))
        for a, p in (("messages", {"limit": "oops"}), ("export", {"days": "oops"}),
                     ("intent", {}), ("capabilities", {"x": 1})):
            self.assertIn("ok", self.data.dispatch(a, p), a)


if __name__ == "__main__":
    unittest.main()
