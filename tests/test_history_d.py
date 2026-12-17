import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import store, web_bridge, quote_parser


class History(unittest.TestCase):
    def setUp(self):
        self.db = store.connect(':memory:')
        self.addCleanup(self.db.close)
        self.add(100, 180)
        self.api = web_bridge.BridgeData(self.db)

    def add(self, start, end):
        rows = [store.normalize_row(dict(mid=str(i), time='2026-12-15 12:00:00', content='Apple '+str(i)), '11','A') for i in range(start,end)]
        store.upsert_messages(self.db, rows)

    def page(self, **kw):
        return self.api.dispatch('history_search', {'group':'11', **kw})

    def test_stable(self):
        p = self.page()
        self.assertTrue(p['more'])
        self.add(180, 190)
        q = self.page(before=p['rows'][0]['mid'])
        self.assertFalse(q['more'])
        self.assertEqual([int(r['mid']) for r in q['rows']+p['rows']], list(range(100,180)))

    def test_search(self):
        self.assertEqual(len(self.page(term='apple',day='2026-12-15')['rows']),60)
        self.assertEqual(self.page(term='%')['rows'],[])
        self.assertEqual(self.page(day='2026-12-14')['rows'],[])
        self.assertFalse(self.page(day='2026-02-30')['ok'])
        self.assertFalse(self.page(group='22',around='140')['ok'])
        self.assertEqual(self.page(around='140')['rows'][30]['mid'],'140')
        self.assertFalse(self.page(term='a'*121)['ok'])

    def test_nick_and_quotes(self):
        self.db.execute("UPDATE messages SET from_uid='8',content=? WHERE mid='105'", ('hiddenword\n'+quote_parser.DIVIDER+'\nvisible',))
        self.db.executemany('INSERT INTO user_profiles(group_id,uid,group_nick) VALUES(?,?,?)',[('11','8','小夏'),('22','8','小冬')])
        self.assertEqual(self.page(term='小夏')['rows'][0]['mid'],'105')
        self.assertFalse(self.page(term='小冬')['rows'])
        self.assertFalse(self.page(term='hiddenword')['rows'])

    def test_ai_four_am(self):
        times = ['2026-12-31 03:59:59', '2026-12-31 04:00:00', '2027-01-01 00:00:00',
                 '2027-01-01 03:59:59', '2027-01-01 04:00:00', '2027-01-02 03:59:59', '2027-01-02 04:00:00']
        store.upsert_messages(self.db,[store.normalize_row(dict(mid=str(i+500),time=t,content='msg'+str(i)), '11','A') for i,t in enumerate(times)])
        params = dict(group='11',date_from='2026-12-31',date_to='2026-12-31')
        ctx, md, *_ = self.api.runtime._build_corpus(params)
        self.assertEqual([r['mid'] for r in ctx['messages']], ['501','502','503'])
        self.assertEqual(ctx['matched_total'],3)
        self.assertIn('2026-12-31 04:00 至 2027-01-01 03:59',md)
        self.assertEqual(dict(ctx['stats']['by_date']),{'2026-12-31':3})
        params['date_to']='2027-01-01'
        ctx = self.api.runtime._build_corpus(params)[0]
        self.assertEqual(dict(ctx['stats']['by_date']),{'2026-12-31':3,'2027-01-01':2})
        self.assertEqual(ctx['matched_total'],5)
        self.assertEqual(len(store.history_page(self.db,'11',day='2026-12-31')),2)
        with self.assertRaises(ValueError):
            self.api.runtime._build_corpus(dict(params,date_to='2026-12-30'))

    def test_preview_unread(self):
        self.add(180,182)
        self.assertIn('Apple 181',self.api.groups()[0]['preview'])
        self.assertEqual(sum(r['unread'] for r in self.page()['rows']),2)
        self.page(around='114')
        self.assertEqual(store.unread_map(self.db)['11'],2)
