import unittest
from unittest import mock
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import store, collector, web_runtime, agent_bridge


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.db = store.connect(':memory:')
        self.addCleanup(self.db.close)
        self.cfg = {'safety': {'allow_realtime_poll': True}, 'groups': [{'id':'11', 'name':'A'}]}
        self.group = self.cfg['groups'][0]
        store.upsert_messages(self.db, [self.row(1)])
        store.set_sync_state(self.db, '11', 'A', newest_mid='1')

    def row(self, n):
        return store.normalize_row({'mid':str(n), 'time': '2026-12-15 12:00:00', 'content':'test'}, '11', 'A')

    def backlog(self, count):
        def page(cfg, gid, cursor):
            upper = int(cursor) or count+1
            return {'result':True, 'messages':[{'mid':str(i), 'time':'2026-12-15 12:00:00', 'content':'test'} for i in range(upper, max(0, upper-50), -1)]}
        with mock.patch.object(collector, '_api_get', side_effect=page), mock.patch.object(collector, 'sync_sender_profiles'):
            for i in range(10):
                r = collector.poll_once(self.db, self.cfg, self.group)
                self.assertLessEqual(r['pages'], 4)
                s = store.get_sync_state(self.db, '11')
                if i == 0:
                    self.assertFalse(r['gap_closed'])
                    self.assertEqual(s['continuous_mid'], '1')
                    self.assertTrue(s['backfill_cursor'])
                if r['gap_closed']:
                    break
            self.assertEqual(s['continuous_mid'], str(count+1))
            self.assertIsNone(s['backfill_cursor'])
            self.assertEqual(collector.poll_once(self.db, self.cfg, self.group)['new'], 0)
            self.assertEqual(self.db.execute('select count(*) from messages').fetchone()[0], count+1)

    def test_stalled_cursor(self):
        page = {'result':True,'messages':[{'mid':'99','time':'2026-12-15 12:00:00','content':'x'}]}
        with mock.patch.object(collector, '_api_get',return_value=page), mock.patch.object(collector, 'sync_sender_profiles'):
            result = collector.poll_once(self.db,self.cfg,self.group)
        self.assertFalse(result['gap_closed'])
        self.assertEqual(result['gap_status'],'unverified')
        self.assertEqual(store.get_sync_state(self.db,'11')['continuous_mid'],'1')

    def test_350(self): self.backlog(350)
    def test_1000(self): self.backlog(1000)

    def test_group_nicknames(self):
        for gid in ('11','12'):
            self.db.execute('INSERT INTO user_profiles(group_id,uid,group_nick) VALUES(?,?,?)',(gid,'2002','nick'+gid))
        self.assertEqual(agent_bridge.display_name_map(self.db,'11')['2002'], 'nick11')
        self.assertEqual(agent_bridge.display_name_map(self.db,'12')['2002'], 'nick12')

    def test_partial(self):
        self.cfg['groups'].append({'id':'12', 'name':'A'})
        rt = web_runtime.Runtime(self.db, {}, cfg_loader=lambda:self.cfg)
        rt.receive_mode = 'full'
        with mock.patch.object(collector, 'poll_once', side_effect=[{}, ValueError('test')]):
            self.assertEqual(rt.poll()['sync_status'], 'partial')

    def test_same_name(self):
        store.upsert_messages(self.db, [dict(self.row(2), group_id='12')])
        with self.assertRaises(ValueError): store.query(self.db, group='A')
        self.assertEqual(len(store.query(self.db, group='11')), 1)
