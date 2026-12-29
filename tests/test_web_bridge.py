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

    def test_web_quote_marker(self):
        for value in ['「图片」','「@甲:图片」','「@乙：[图片]」','「「@甲:【图片】」']:
            self.assertEqual(quote_parser.attachment_kind(value), '图片')
        for value in ['「@甲:微博 https://weibo.com/42/1000000000000001」','「图片说明」','「@甲:发图片」']:
            self.assertIsNone(quote_parser.attachment_kind(value))

    def test_candidate_content_dedup(self):
        from unittest.mock import patch
        from pathlib import Path
        def put(i, text, **fields):
            raw = dict(id=str(800+i), user='甲' if i%2 else '乙', time=f'2026-12-24 10:0{i}:00', content=text, **fields)
            store.upsert_messages(self.conn,[store.normalize_row(raw,'dedup','dedup')])
        urls=['https://weibo.com/42/100000000000000'+str(i) for i in range(3)]
        for i,url in enumerate(urls): put(i,'分享',links=[url])
        recent=urls[2].replace('weibo.com/42','m.weibo.cn/detail')+'?from=test'
        put(3,'再次分享',links=[recent,urls[2]])
        put(4,'「微博」\n'+quote_parser.DIVIDER+'\n回复')
        self.assertEqual([x['links'] for x in self.data.quotes('804')['candidates']],[[recent],[urls[1]],[urls[0]]])
        for i in (5,6):put(i,'分享图片',media=[dict(kind='image',fid='repeat')])
        put(7,'「图片」\n'+quote_parser.DIVIDER+'\n回复')
        choices=self.data.quotes('807')['candidates']
        self.assertEqual([x['hhmm'] for x in choices],['10:06'])
        with patch.object(web_bridge.media_kinds,'cached_path',return_value=Path(__file__)):
            self.assertEqual(*[self.data._candidate_key(dict(available=True,key=k,fid=k)) for k in ('aa','bb')])

    def test_candidates_are_never_origins(self):
        def add(mid, minute, group='x', **extras):
            raw=dict(id=str(mid),user='测试',time='2026-12-24 '+minute+':00',**extras)
            store.upsert_messages(self.conn,[store.normalize_row(raw,group,group)])
        def url(i):return 'https://weibo.com/42/100000000000000'+str(i)
        for i in range(1,5):add(i,'10:0'+str(i),content='分享',links=[url(i)])
        add(5,'10:05','y',content='跨群',links=[url(5)])
        add(6,'10:07',content='未来',links=[url(6)])
        text='「微博」\n'+quote_parser.DIVIDER+'\n回复'
        add(7,'10:06',content=text)
        result=self.data.quotes('7')
        self.assertIsNone(result['origin'])
        self.assertEqual([i['links'] for i in result['candidates']],[[url(4)],[url(3)],[url(2)]])
        self.assertFalse(self.conn.execute('SELECT 1 FROM quote_sources WHERE mid=?',('7',)).fetchone())
        add(7,'10:06',content=text,annotations={'source_msg_id':'1'})
        result=self.data.quotes('7')
        self.assertEqual(result['origin']['links'],[url(1)])
        self.assertEqual(result['candidates'],[])
        add(8,'11:00',content=text)
        self.assertEqual(self.data.quotes('8')['candidates'],[])
        add(9,'10:05',content='分享图片',media=[dict(kind='image',fid='sample99')])
        add(10,'10:06',content=text.replace('微博','图片'))
        self.assertEqual(self.data.quotes('10')['candidates'][0]['media'][0]['fid'],'sample99')

    def test_exact_quote_sources(self):
        url = 'https://weibo.com/42/1000000000000001'
        sep = '\n' + quote_parser.DIVIDER + '\n'
        def add(mid, time, content, group='x', **extra):
            raw = dict(id=mid, time='2026-12-24 '+time+':00', user='甲', content=content, **extra)
            store.upsert_messages(self.conn, [store.normalize_row(raw, group, group)])
        add('101','09:00','分享微博',links=[url])
        add('102','10:01','分享微博','y',links=[url])
        add('103','10:02','分享图片',media=[dict(kind='image',fid='demo123')])
        add('104','10:03','「图片」'+sep+'好看', annotations=dict(source_msg_id=103))
        add('105','10:04','「微博」'+sep+'讨论')
        self.assertIsNone(self.data.quotes('105')['origin'])
        self.assertEqual(self.data.quotes('105')['origin_note'], '缺少原消息标识')
        add('110','10:08','「「微博」'+sep+'讨论」'+sep+'继续',annotations=dict(source_msg_id='105'))
        self.assertIsNone(self.data.quotes('110')['origin'])
        self.assertIn('引用链不完整',self.data.quotes('110')['origin_note'])
        add('105','10:04','「微博」'+sep+'讨论', annotations=dict(source_msg_id='101'))
        add('106','10:05','分享微博',links=[url[:-1]+'2'])
        add('107','10:06','「「微博」'+sep+'讨论」'+sep+'接着说',annotations=dict(source_msg_id='105'))
        add('108','10:07','「@甲:「微博」'+sep+'讨论」'+sep+'继续',annotations=dict(source_msg_id='105'))
        add('109','10:08','「@甲:图片」'+sep+'继续',annotations=dict(source_msg_id='103'))
        self.assertEqual(self.data.quotes('109')['origin']['media'][0]['fid'],'demo123')
        for mid in ['105','107','108']:
            self.assertEqual(self.data.quotes(mid)['origin']['links'], [url])
        self.assertEqual(self.data.quotes('104')['origin']['media'][0]['fid'],'demo123')
        for i,ref in enumerate(['102','103','106','999','bad','205']):
            key=str(200+i)
            add(key,'10:04','「微博」'+sep+'另一条',annotations=dict(source_msg_id=ref))
            self.assertIsNone(self.data.quotes(key)['origin'])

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
