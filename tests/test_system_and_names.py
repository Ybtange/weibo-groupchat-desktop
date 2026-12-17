# -*- coding: utf-8 -*-
"""系统消息渲染/导出隔离 + 语料只保留昵称的回归契约。"""
from __future__ import annotations

import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import agent_bridge  # noqa: E402
import store  # noqa: E402
import web_bridge  # noqa: E402
import web_runtime  # noqa: E402

FOCUS = agent_bridge.load_focus()
SYS_UID = "9000000001"
GROUP = "测试群"


def seed(conn):
    rows = []
    base = [
        ("m1", "2026-12-16 09:00:00", "张三", "1001", "今天讨论早餐"),
        ("m2", "2026-12-16 09:05:00", "粉丝群", SYS_UID, "涉及资金问题请务必提高警惕，谨防诈骗。查看案例"),
        ("m3", "2026-12-16 09:10:00", "uid:9000000001", SYS_UID, "恭喜张三获得“锦鲤”标识"),
        ("m4", "2026-12-16 09:20:00", "uid:2002", "2002", "我同意这个看法"),
    ]
    for mid, t, user, uid, text in base:
        rows.append(store.normalize_row(
            {"id": mid, "time": t, "date": t[:10], "user": user,
             "from_uid": uid, "content": text}, "gid-1", GROUP))
    store.upsert_messages(conn, rows)
    conn.execute("INSERT OR REPLACE INTO user_profiles(group_id, uid, group_nick, screen_name) "
                 "VALUES(?,?,?,?)", ("gid-1", "2002", "李四", "微博李四"))
    conn.commit()


class SystemMessageTests(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")
        seed(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_senders_come_from_focus_and_match_uid_or_name(self):
        s = store.system_senders(FOCUS)
        self.assertIn(SYS_UID, s["uids"])
        self.assertIn("粉丝群", s["names"])
        self.assertTrue(store.is_system_message({"from_uid": SYS_UID, "user": "任意"}, s))
        self.assertTrue(store.is_system_message({"from_uid": "9", "user": "粉丝群"}, s))
        self.assertFalse(store.is_system_message({"from_uid": "1001", "user": "张三"}, s))

    def test_message_view_marks_system_without_dropping_it(self):
        data = web_bridge.BridgeData(self.conn, FOCUS, runtime=object())
        rows = data.dispatch("messages", {"group": GROUP})["rows"]
        self.assertEqual(len(rows), 4)          # 聊天流仍显示系统消息
        sys_rows = [r for r in rows if r["is_system"]]
        self.assertEqual(len(sys_rows), 2)
        for r in sys_rows:
            self.assertNotIn("mav", json.dumps(r))
        self.assertFalse([r for r in rows if not r["is_system"]][0]["is_system"])

    def test_export_excludes_system_and_keeps_counts_consistent(self):
        ctx = agent_bridge.build_context(
            self.conn, FOCUS, group=GROUP,
            date_from="2026-12-16", date_to="2026-12-16")
        users = [m["user"] for m in ctx["messages"]]
        self.assertNotIn("粉丝群", users)
        self.assertNotIn(SYS_UID, [str(m["from_uid"]) for m in ctx["messages"]])
        self.assertEqual(ctx["matched"], 2)
        self.assertEqual(ctx["matched_total"], 2)
        self.assertGreater(ctx["total_in_db"], ctx["matched"])
        self.assertNotIn("粉丝群", [u for u, _ in ctx["stats"]["top_users"]])
        md = agent_bridge.context_to_markdown(ctx)
        self.assertNotIn("粉丝群", md)
        self.assertNotIn("谨防诈骗", md)

    def test_export_can_opt_back_in(self):
        ctx = agent_bridge.build_context(
            self.conn, FOCUS, group=GROUP,
            date_from="2026-12-16", date_to="2026-12-16", exclude_system=False)
        self.assertEqual(ctx["matched"], 4)


class DisplayNameTests(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")
        seed(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_uid_placeholders_resolve_to_nicknames(self):
        names = agent_bridge.display_name_map(self.conn)
        self.assertEqual(names.get("2002"), "李四")
        self.assertEqual(agent_bridge.display_user_name("uid:2002", names), "李四")
        self.assertEqual(agent_bridge.display_user_name("uid:9999999999", names), "未备注群友")
        self.assertEqual(agent_bridge.display_user_name("张三", names), "张三")
        merged = agent_bridge.display_top_users(
            [("uid:2002", 3), ("李四", 2), ("张三", 4)], names)
        self.assertEqual(merged[0], ("李四", 5))
        self.assertEqual(dict(merged)["张三"], 4)

    def test_markdown_and_prompt_only_use_nicknames(self):
        ctx = agent_bridge.build_context(
            self.conn, FOCUS, group=GROUP,
            date_from="2026-12-16", date_to="2026-12-16")
        md = agent_bridge.context_to_markdown(ctx)
        self.assertNotIn("uid:", md)
        self.assertIn("[2026-12-16 李四]", md)
        self.assertIn("禁止输出 uid", md)
        self.assertIn("禁止输出 uid", FOCUS["ai"]["system_prompt"])
        self.assertIn("禁止输出 uid", web_runtime.DEFAULT_SYSTEM_PROMPT)
        blob = json.dumps(FOCUS, ensure_ascii=False)
        self.assertIn("群成员昵称", blob)

    def test_ai_result_uid_tokens_are_cleaned(self):
        names = agent_bridge.display_name_map(self.conn)
        raw = "要点概览 [2026-12-16 uid:2002] 同意；另见 uid:9999999999 的发言与 123456 元金额"
        out = web_runtime._clean_ai_ids(raw, names)
        self.assertIn("李四", out)
        self.assertNotIn("uid:", out)
        self.assertIn("123456 元金额", out)   # 不误伤普通数字


class FrontendContract(unittest.TestCase):
    def test_system_row_is_centered_gray_text(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        css = (ROOT / "web" / "style.css").read_text(encoding="utf-8")
        self.assertIn("if (r.is_system)", js)
        self.assertIn('class="sysmsg"', js)
        self.assertIn(".sysmsg{", css)
        self.assertIn("justify-content:center", css)


if __name__ == "__main__":
    unittest.main()
