# -*- coding: utf-8 -*-
"""引用解析层单测：覆盖真实格式、多轮嵌套与异常回退。"""
import unittest

import quote_parser as qp


REAL_3 = (
    "「「「微博」\n"
    + qp.DIVIDER + "\n"
    + "前几天和同事说，最低工资 2680，还要买五险一金」\n"
    + qp.DIVIDER + "\n"
    + "所以低端白领不行啊，go blue」\n"
    + qp.DIVIDER + "\n"
    + "妈呀我还在想 go blue 是啥意思[允悲]"
)


class QuoteParserTests(unittest.TestCase):

    def test_no_divider_returns_full_text(self):
        r = qp.split_content("今天聊聊仓位")
        self.assertEqual(r["own"], "今天聊聊仓位")
        self.assertEqual(r["quotes"], [])
        self.assertEqual(r["depth"], 0)
        self.assertFalse(r["parsed"])

    def test_single_round_split(self):
        r = qp.split_content("「微博」\n" + qp.DIVIDER + "\n为什么社保基数不一样")
        self.assertTrue(r["parsed"])
        self.assertEqual(r["depth"], 1)
        self.assertEqual(r["own"], "为什么社保基数不一样")
        self.assertEqual(r["quotes"], ["「微博」"])

    def test_multiple_rounds_keep_order(self):
        r = qp.split_content(REAL_3)
        self.assertTrue(r["parsed"])
        self.assertEqual(r["depth"], 3)
        self.assertIn("go blue 是啥意思", r["own"])
        self.assertIn("前几天和同事说", r["quotes"][1])
        self.assertIn("go blue」", r["quotes"][2])

    def test_six_rounds(self):
        text = "\n".join(
            ["第1轮引用"]
            + [qp.DIVIDER + "\n" + f"第{i}轮引用" for i in range(2, 7)]
            + [qp.DIVIDER, "本人在说话"])
        r = qp.split_content(text)
        self.assertEqual(r["depth"], 6)
        self.assertEqual(r["own"], "本人在说话")

    def test_inline_divider_falls_back(self):
        text = "正文里夹了 " + qp.DIVIDER + " 然后继续说"
        r = qp.split_content(text)
        self.assertFalse(r["parsed"])
        self.assertEqual(r["own"], text)

    def test_empty_last_segment_falls_back(self):
        text = "「引用」\n" + qp.DIVIDER + "\n  "
        r = qp.split_content(text)
        self.assertFalse(r["parsed"])
        self.assertEqual(r["own"], text)

    def test_empty_and_none_are_safe(self):
        self.assertEqual(qp.split_content(None)["own"], "")
        self.assertEqual(qp.split_content("")["quotes"], [])

    def test_quote_text_is_lossless(self):
        r = qp.split_content(REAL_3)
        rebuilt = qp.quote_text(REAL_3) + "\n" + qp.DIVIDER + "\n" + r["own"]
        self.assertEqual(rebuilt, REAL_3)

    def test_annotate_keeps_original_content(self):
        row = {"mid": "abc", "content": REAL_3, "user": "某人"}
        out = qp.annotate(row)
        self.assertEqual(out["content"], REAL_3)
        self.assertEqual(row["content"], REAL_3)
        self.assertEqual(out["quote_depth"], 3)
        self.assertEqual(out["own_content"], qp.own_content(REAL_3))
        self.assertNotIn("own_content", row)


if __name__ == "__main__":
    unittest.main()
