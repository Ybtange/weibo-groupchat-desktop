import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from PySide6.QtGui import QImage
import collector, store, web_runtime, chat_faces

class ChatExtras(unittest.TestCase):
    def setUp(self):
        self.db = store.connect(':memory:')
        self.addCleanup(self.db.close)
        cfg = dict(cookie='test',groups=[dict(id='11',name='a'),dict(id='12',name='b')],safety=dict(allow_message_sending=True,no_message_sending=False,allow_realtime_poll=True))
        self.rt = web_runtime.Runtime(self.db,cfg_loader=lambda:cfg)
        td = TemporaryDirectory(dir=Path(__file__).resolve().parents[1]); self.addCleanup(td.cleanup)
        self.p = Path(td.name)/'test.png'
        image = QImage(8,8,QImage.Format_RGB32); image.fill(0); self.assertTrue(image.save(str(self.p)))
        self.select()
    def test_local_preview(self):
        with patch('PySide6.QtWidgets.QApplication.activeWindow',return_value=None), patch('PySide6.QtWidgets.QFileDialog.getOpenFileName',return_value=(str(self.p),'')), patch('collector.safe_post') as post:
            item=self.rt.pick_picture('11')['item']
            self.assertEqual((item['width'],item['height']),(8,8))
            self.assertTrue(item['preview'].startswith('data:image/jpeg;base64,'))
            self.assertNotIn(str(self.p.parent),str(item));post.assert_not_called()

    def test_face_decode(self):
        with patch.object(chat_faces,'ROOT',self.p.parent):
            dest=self.p.parent/('[哈哈]'.encode().hex()+'.png')
            dest.write_bytes(self.p.read_bytes());self.assertIn('[哈哈]',chat_faces.cached())
            dest.write_bytes(b'bad');self.assertNotIn('[哈哈]',chat_faces.cached())

    def test_stale_avatar_only(self):
        import os, time
        dest=self.p.parent/'av_101.png';dest.write_bytes(self.p.read_bytes())
        store.upsert_profile(self.db,'11','101',avatar_key=dest.name)
        with patch.object(collector,'AVATAR_DIR',self.p.parent), patch.object(collector,'_consume_budget'), patch.object(collector,'safe_get',return_value=self.post({'avatar_large':'https://tvax1.sinaimg.cn/a.jpg'})) as read, patch.object(collector,'download_avatar',return_value={'cached':False,'key':dest.name}) as dl:
            collector.sync_avatars(self.db,{},speakers={'101':'11'},sleep_fn=lambda _:None)
            read.assert_not_called();old=time.time()-31*86400;os.utime(dest,(old,old))
            collector.sync_avatars(self.db,{},speakers={'101':'11'},sleep_fn=lambda _:None)
            read.assert_called_once();self.assertTrue(dl.call_args.kwargs['refresh'])

    def test_archive_reader_and_shutdown(self):
        import web_bridge,threading,json
        db=store.connect(self.p.parent/'test.db');self.addCleanup(db.close)
        rt=web_runtime.Runtime(db,cfg_loader=lambda:{})
        bridge=web_bridge.BridgeData(db,runtime=rt);api=web_bridge.make_qt_api(bridge)
        done=threading.Event();events=[];reader=[]
        def emit(e):
            events.append(e);done.set()
        original=bridge.dispatch
        def check(action,p):
            reader.append(bridge.conn is not db)
            return original(action,p)
        with patch.object(api,'_emit',side_effect=emit),patch.object(bridge,'dispatch',side_effect=check):
            self.assertTrue(json.loads(api.call('history_search','{"_requestId":7,"group":"11"}'))['queued'])
            self.assertTrue(done.wait(5));self.assertTrue(events[0]['result']['ok'],events);self.assertEqual(reader,[True])
        api.begin_close();self.assertFalse(api.submit('send',{})['ok']);self.assertTrue(rt.closing)

    def select(self):
        s=self.p.stat(); self.rt._picked['11']=('ticket',self.p,s.st_size,s.st_mtime_ns)
    def post(self, payload):
        r=Mock(status_code=200);r.json.return_value=payload;return r
    def _calibrated(self):
        # 离线模拟端点与发送参数；未校准时上层不得猜测内部接口
        cfg = self.rt._cfg()
        cfg.update(media_upload_url='https://api.weibo.com/webim/fixture-upload.json',
                   upload_file_field='blob', upload_fid_field='fid',
                   send_fids_format='csv',
                   extra_send_params={'return_detail': 1, 'source': 'fixture'})
        self.rt._cfg_loader = lambda: cfg
        return cfg
    @patch('collector.safe_post')
    def test_unconfigured_upload_is_rejected(self,post):
        r=self.rt.send('11',text='分享图片',attachment_path='ticket')
        self.assertFalse(r['ok'])
        self.assertIn('media_upload_url',r['error'])
        post.assert_not_called()
    @patch('collector._append_audit')
    @patch('collector.safe_post')
    def test_picture(self,post,audit):
        self._calibrated()
        post.side_effect=[self.post({'fid':'123'}),self.post({'result':True,'mid':'5'})]
        r=self.rt.send('11',text='分享图片',attachment_path='ticket');self.assertTrue(r['ok'],r)
        upload,send=post.call_args_list
        self.assertTrue(upload.args[1].endswith('fixture-upload.json'))
        self.assertEqual(upload.kwargs['files']['blob'][2],'image/png')
        self.assertEqual(send.kwargs['data']['fids'],'123')
        self.assertEqual(send.kwargs['data']['content'],'分享图片')
        self.assertEqual(send.kwargs['data']['return_detail'],1)
    @patch('collector.safe_post')
    def test_reject(self,post):
        self._calibrated()
        for p in ({},{'error_code':49,'fid':'12'},{'fid':'<>'}):
            post.return_value=self.post(p)
            self.assertFalse(self.rt.send('11',text='分享图片',attachment_path='ticket')['ok'])
        self.assertEqual(post.call_count,3)
    @patch('collector.safe_post')
    def test_changed_or_wrong_group(self,post):
        self.assertFalse(self.rt.send('12',attachment_path='ticket')['ok'])
        self.p.write_bytes(b'not an image'); self.assertFalse(self.rt.send('11',attachment_path='ticket')['ok'])
        self.select(); self.assertFalse(self.rt.send('11',attachment_path='ticket')['ok']); post.assert_not_called()
    @patch('collector.sync_sender_profiles')
    @patch('collector._api_get')
    @patch('collector.sync_avatars')
    def test_each_timer_only_new_speakers(self, sync, get, profiles):
        cfg = self.rt._cfg(); cfg['safety']['auto_receive_on_start']=True
        self.rt.receive_mode='full'
        sync.return_value=dict(downloaded=1,cached=0)
        done=Mock()
        def page(ids):
            get.side_effect=[dict(result=True,messages=[dict(mid=str(g*100+i),from_uid=u,content='hello',time='2026-12-16 10:00:00') for i,u in ids]) for g in (11,12)]
            self.assertTrue(self.rt.poll(timer=True)['ok'])
            self.rt.finish_poll_avatars(done)
        page([(1,'123'),(2,'123'),(3,'9000000001')]); self.assertEqual(sync.call_args.kwargs['speakers'],{'123':'11'})
        page([(4,'456'),(3,'9000000001'),(2,'123')]); self.assertEqual(sync.call_args.kwargs['speakers'],{'456':'11'})
        page([(4,'456')]);self.assertEqual(sync.call_count,3);self.assertEqual(done.call_count,3)
        self.assertEqual(sync.call_args.kwargs['speakers'],{'456':'12'})

    @patch('collector.poll_once',return_value={'new':0,'gap_status':'idle'})
    @patch('collector.sync_avatars',return_value={'downloaded':1,'cached':0})
    def test_idle_recent_ten(self,sync,poll):
        cfg=self.rt._cfg(); cfg['safety']['auto_receive_on_start']=True
        self.rt.receive_mode='full'
        def tick():
            self.rt.poll(timer=True);self.rt.finish_poll_avatars(Mock())
        def row(i,u,g='11'):
            return store.normalize_row(dict(mid=str(900-i),from_uid=str(u),time='2026-12-16 10:00:00',content='hello'),g,g)
        store.upsert_messages(self.db,[row(0,9000000001),row(1,900,'99'),row(2,101,'12')]+[row(i+2,100+i) for i in range(1,12)])
        with patch.object(collector,'AVATAR_DIR',self.p.parent):
            for u in range(101,111):
                key=f'av_{u}.png';store.upsert_profile(self.db,'11',str(u),avatar_key=key)
                (self.p.parent/key).write_bytes(self.p.read_bytes())
            tick();sync.assert_not_called()
            (self.p.parent/'av_110.png').write_bytes(b'broken')
            tick();self.assertEqual(sync.call_args.kwargs['speakers'],{'110':'11'})
            (self.p.parent/'av_102.png').write_bytes(b'')
            tick();self.assertEqual(sync.call_args.kwargs['speakers'],{'102':'11'})
            self.assertEqual(sync.call_count,2)
            poll.side_effect=ValueError('offline');tick();self.assertEqual(sync.call_count,2)

    def test_real_only_groups(self):
        import web_bridge, sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.p.parent/'fixture.sqlite3')) as disk:
            with self.assertRaises(RuntimeError):
                collector.seed_demo(disk)
        collector.seed_demo(self.db)
        store.upsert_messages(self.db,[store.normalize_row(dict(mid='1',from_uid='123',content='hello',time='2026-12-16 11:00:00'),'11','A')])
        self.assertEqual([g['group_id'] for g in web_bridge.BridgeData(self.db,{}).groups()],['11'])

    def test_face_history_keeps_ai_filter(self):
        store.upsert_messages(self.db,[store.normalize_row(dict(mid='1',from_uid='123',content='[哈哈]',time='2026-12-16 11:00:00'),'11','A')])
        self.assertFalse(store.query(self.db,group='11'))
        self.assertEqual(store.history_page(self.db,'11',around='1')[0]['content'],'[哈哈]')
        self.assertEqual(store.history_page(self.db,'11',term='哈哈')[0]['mid'],'1')

    @patch('collector.safe_get')
    @patch('collector.download_avatar')
    def test_avatar_cache_and_budget(self,download,get):
        store.upsert_profile(self.db,'11','111',avatar_key='av_111.jpg')
        store.upsert_profile(self.db,'11','222',avatar_url='https://tvax1.sinaimg.cn/a.jpg')
        download.return_value={'cached':False,'key':'av_222.jpg'}
        with patch.object(collector,'AVATAR_DIR',self.p.parent):
            QImage(str(self.p)).save(str(self.p.parent/'av_111.jpg'))
            collector.sync_avatars(self.db,{},speakers={'111':'11','222':'11'},sleep_fn=lambda _:None)
            collector.sync_avatars(self.db,{},speakers={'333':'11'},allowed=lambda:False)
        get.assert_not_called();download.assert_called_once_with({},'222','https://tvax1.sinaimg.cn/a.jpg')

    def test_avatar_missing_profile(self):
        for g in ('11','12'):
            store.upsert_messages(self.db,[store.normalize_row(dict(mid=g,from_uid='123',content='测试头像同步',time='2026-12-16 11:00:00'),g,g)])
        self.assertEqual([u for u,g in store.avatar_candidates(self.db)],['123'])
        self.assertEqual(store.avatar_candidates(self.db,skip={'123'}),[])
        store.upsert_profile(self.db,'11','123',avatar_key='av_123.jpg')
        self.assertEqual(store.avatar_candidates(self.db),[])
        self.assertEqual(len(store.avatar_candidates(self.db,usable=lambda *_:False)),1)
    @patch('chat_faces.requests.get')
    def test_face_host(self,get):
        with patch.object(chat_faces,'ROOT',self.p.parent/'faces'), patch.object(collector,'safe_get',return_value=self.post([{'phrase':'[哈哈]','url':'https://example.com/x.png'}])):
            self.assertEqual(chat_faces.sync(self.rt._cfg()),{});get.assert_not_called()
