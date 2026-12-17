# -*- coding: utf-8 -*-
"""本地意图编排单测：不联网、不调模型，只校验确定性规则。"""
import unittest

import intent


TODAY = "2026-12-16"
SECTIONS = ["要点速览", "按主题归类", "待办与承诺", "链接与资料", "争议与分歧", "风险与待核实"]
DATES = ["2026-12-10", "2026-12-11", "2026-12-16"]


class IntentTests(unittest.TestCase):

    def test_recent_days(self):
        r = intent.parse_intent("总结最近 3 天", today=TODAY, sections=SECTIONS)
        self.assertTrue(r["understood"])
        self.assertEqual((r["date_from"], r["date_to"]), ("2026-12-14", TODAY))
        self.assertIn("最近 3 天", r["reply"])

    def test_yesterday_and_today(self):
        self.assertEqual(intent.parse_intent("昨天聊了什么", today=TODAY)["date_from"],
                         "2026-12-15")
        self.assertEqual(intent.parse_intent("今天", today=TODAY)["date_to"], TODAY)

    def test_explicit_range(self):
        r = intent.parse_intent("导出 2026-12-10 到 2026-12-12 的说法",
                                today=TODAY, sections=SECTIONS)
        self.assertEqual((r["date_from"], r["date_to"]), ("2026-12-10", "2026-12-12"))

    def test_sections(self):
        r = intent.parse_intent("只看待办和争议", today=TODAY, sections=SECTIONS)
        self.assertIn("待办与承诺", r["sections"])
        self.assertIn("争议与分歧", r["sections"])

    def test_all_sections(self):
        r = intent.parse_intent("全部章节", today=TODAY, sections=SECTIONS)
        self.assertEqual(r["sections"], SECTIONS)

    def test_all_dates(self):
        r = intent.parse_intent("全部日期", today=TODAY, sections=SECTIONS, all_dates=DATES)
        self.assertEqual((r["date_from"], r["date_to"]), ("2026-12-10", "2026-12-16"))

    def test_keywords_and_extra(self):
        r = intent.parse_intent("关注 仓位 和 ETF", today=TODAY, sections=SECTIONS)
        self.assertIn("仓位", r["keywords"])
        self.assertIn("ETF", r["keywords"])
        self.assertIn("重点关注", r["extra"])

    def test_unknown_does_not_change_state(self):
        r = intent.parse_intent("你好呀", today=TODAY, sections=SECTIONS)
        self.assertFalse(r["understood"])
        self.assertIsNone(r["date_from"])
        self.assertEqual(r["sections"], [])
        self.assertIn("未改动任何设置", r["reply"])

    def test_days_are_clamped(self):
        r = intent.parse_intent("最近 999 天", today=TODAY, sections=SECTIONS)
        self.assertEqual(r["reply"].count("最近 30 天"), 1)


if __name__ == "__main__":
    unittest.main()
