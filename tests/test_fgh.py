import json, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import local_login as login

class LoginTests(unittest.TestCase):
    def test_legacy_preflight_and_save(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            path = Path(folder) / 'config.json'
            with patch.object(login, 'CONFIG_PATH', path):
                login.QRLogin.check_archive()
                path.write_text(json.dumps({'cookie':'SUB=old'}))
                original = path.read_bytes()
                with self.assertRaisesRegex(login.LoginError, '旧归档尚未绑定'):
                    login.QRLogin.check_archive()
                with self.assertRaisesRegex(login.LoginError, '旧归档尚未绑定'):
                    login.QRLogin.write_groups([], identity=('SUB=new','12'))
                self.assertEqual(original, path.read_bytes())
                path.write_text('{}')
                (path.parent / 'data').mkdir()
                (path.parent / 'data' / 'weibo_chat.sqlite3').touch()
                with patch.object(login, '_has_archive', return_value=True):
                    with self.assertRaisesRegex(login.LoginError, '旧归档尚未绑定'):
                        login.QRLogin.check_archive()
                    login.QRLogin.check_archive({'archive_owner':'12'})

    def test_single_owner_migration(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            path = Path(folder) / 'config.json'
            groups = [{'id':'7','name':'old'}]
            original = json.dumps({'cookie':'SUB=old', 'groups': groups, 'keep': True}).encode()
            path.write_bytes(original)
            backup = path.parent / 'data' / 'before-owner-binding.json.bak'
            qr = login.QRLogin()
            qr._get = Mock(return_value=None)
            qr._cookie_header = Mock(return_value='SUB=new')
            qr.verify_state = Mock(return_value={'state':'valid','groups':[], 'detail':''})
            data = {'url':'https://weibo.com/'}
            with patch.object(login,'CONFIG_PATH',path):
                with self.assertRaises(login.LegacyArchive): qr.prepare_archive()
                for uid in (None,'13','0'):
                    qr.prepare_archive('12')
                    with self.assertRaises(login.LoginError): qr._finish(data, envelope_uid=uid)
                    self.assertEqual(path.read_bytes(),original)
                    self.assertFalse(backup.exists())
                qr.prepare_archive('12')
                path.write_bytes(original+b' ')
                with self.assertRaises(login.LoginError): qr._finish(data,envelope_uid='12')
                self.assertEqual(path.read_bytes(),original+b' ')
                path.write_bytes(original)
                qr.prepare_archive('12')
                with patch.object(login.os,'replace',side_effect=OSError):
                    with self.assertRaises(OSError): qr._finish(data,envelope_uid='12')
                self.assertEqual(path.read_bytes(),original)
                self.assertEqual(backup.read_bytes(),original)
                qr.prepare_archive('12')
                self.assertTrue(qr._finish(data,envelope_uid='12')['verified'])
                self.assertEqual(json.loads(path.read_bytes()),dict(cookie='SUB=new', self_uid='12', archive_owner='12', groups=groups, keep=True))
                with self.assertRaises(login.LoginError): qr.prepare_archive('13')
                with self.assertRaises(login.LoginError): qr._finish(data,envelope_uid='13')

    def test_bridge_migration_three_redirects(self):
        import sqlite3, threading, web_bridge, web_runtime
        from unittest.mock import Mock
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            path = Path(folder) / 'config.json'
            path.write_text(json.dumps({'cookie':'SUB=...', 'groups':[{'id':'7','name':'old'}]}))
            original = path.read_bytes()
            (path.parent/'data').mkdir()
            dbpath = path.parent/'data/weibo_chat.sqlite3'
            db = sqlite3.connect(dbpath)
            db.execute('create table messages(mid text)')
            db.execute("insert into messages values ('fixture')")
            db.commit(); db.close()
            archive = dbpath.read_bytes()
            backup = path.parent/'data/before-owner-binding.json.bak'
            rt = web_runtime.Runtime.__new__(web_runtime.Runtime)
            rt._login = None; rt._lock = threading.RLock()
            bridge = SimpleNamespace(runtime=rt)
            def call(action, **kw): return web_bridge.BridgeData.dispatch(bridge, action, kw)
            html = Mock(status_code=200,url='https://weibo.com/',headers={'Content-Type':'text/html'})
            html.json.side_effect = ValueError()
            redir = Mock(status_code=302,headers={'Location':html.url})
            web = Mock(status_code=200)
            payload = {'retcode':20000000,'data':{'url':'https://passport.weibo.com/'}}
            with patch.object(login,'CONFIG_PATH',path), patch.object(login,'QR_PATH',path.parent/'qr.png'), patch.object(login.QRLogin,'start',return_value={'png':b'fixture'}) as start, patch.object(login.QRLogin,'_post',return_value=payload), patch.object(login.requests,'get',return_value=web):
                self.assertTrue(call('login_start')['migration_required']); start.assert_not_called()
                for value in (None, '13', '12'):
                    self.assertTrue(call('login_start',migrate=True,expected_owner='12')['ok'])
                    rt._login.session.cookies.set('SUB','fixture',domain='.weibo.com')
                    rt._login.session.get = Mock(side_effect=[redir]*3+[html]*3)
                    body = {'result':True,'join_groups':[{'id':'7','uid':'12'}]}
                    if value: body['self_uid'] = value
                    web.json.return_value = body
                    result = call('login_check')
                    self.assertIsNone(rt._login)
                    self.assertEqual(dbpath.read_bytes(),archive)
                    if value != '12':
                        self.assertFalse(result['ok']); self.assertFalse(backup.exists())
                        self.assertEqual(path.read_bytes(),original)
                        if value is None: self.assertIn('Q=-/- S=3:其他页HTML W=-',result['error'])
                    else:
                        self.assertTrue(result['verified']); self.assertEqual(backup.read_bytes(),original)
                        cfg = json.loads(path.read_bytes())
                        self.assertEqual((cfg['self_uid'], cfg['archive_owner']),('12','12'))
                        self.assertEqual(cfg['groups'],json.loads(original)['groups'])
                        self.assertEqual(cfg['cookie'],'SUB=fixture')
                        self.assertTrue(call('login_start')['uri']); call('login_cancel')

    def test_login_diagnostic_redaction(self):
        # TC-LOGIN-003: reproduce a successful scan ending on HTML without a trusted UID.
        from unittest.mock import Mock
        qr = login.QRLogin()
        html = Mock(status_code=200, url='https://weibo.com/?token=private', headers={'Content-Type':'text/html'})
        html.json.side_effect = ValueError('private')
        redirect = Mock(status_code=302, headers={'Location':html.url})
        payload = {'retcode':20000000, 'data':{'url':'https://passport.weibo.com/', 'userInfo':{'id':'123456789'},'private':'private'}}
        web = Mock(status_code=200)
        web.json.return_value = {'result':True, 'join_groups':[{'uid':'123456789'}], 'user_id':'123456789'}
        with patch.object(qr,'_post',return_value=payload), patch.object(qr.session,'get',side_effect=[redirect,html,html,html]), patch.object(qr,'_cookie_header',return_value='SUB=private'), patch.object(login.requests,'get',return_value=web), patch.object(qr,'write_groups') as save:
            with self.assertRaises(login.LoginError) as err:
                qr.poll_once()
            save.assert_not_called()
            text = str(err.exception)
            self.assertIn('Q=-/c S=1:其他页HTML W=I',text)
            for token in ('123456789','private','https://','SUB='):
                self.assertNotIn(token,text)

    def test_sso_stage_distinguishes_failures(self):
        from unittest.mock import Mock
        response = Mock(status_code=200,url='https://login.sina.com.cn/sso/login.php',headers={})
        for body, expected in [({'retcode':'0'},'登录页成功:-'),({'retcode':1,'uid':'12'},'登录页未确认:U'),([], '登录页非对象')]:
            response.json.return_value = body
            self.assertEqual(login.QRLogin._sso_stage(response),expected)
        response.status_code=404
        self.assertEqual(login.QRLogin._sso_stage(response),'非200')
        self.assertEqual(login.QRLogin._sso_stage(None),'请求失败')

    def test_missing_uid_uses_verified_session(self):
        qr = login.QRLogin()
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            path = Path(folder)/'config.json'
            path.write_text(json.dumps({'archive_owner':'12','cookie':'SUB=old','groups':[]}))
            with patch.object(login,'CONFIG_PATH',path), patch.object(qr,'_get'), patch.object(qr,'_cookie_header',return_value='SUB=mock'), patch.object(qr,'verify_state',return_value={'state':'valid','detail':'','groups':[{'id':9}]}), patch.object(login.requests,'get') as get:
                data = {'url':'https://weibo.com/'}
                old = path.read_bytes()
                response = qr._get.return_value
                response.status_code = 200
                response.url = 'https://login.sina.com.cn/sso/login.php'
                for profile in [{'retcode':1,'uid':12}, {'retcode':0,'uid':13}, {'retcode':0}, {'retcode':0,'uid':0}]:
                    response.json.return_value=profile
                    with self.assertRaises(login.LoginError): qr._finish(data)
                    self.assertEqual(old,path.read_bytes())
                response.json.return_value={'retcode':'0','uid':12}
                with self.assertRaises(login.LoginError): qr._finish(dict(data,uid='13'))
                self.assertEqual(old,path.read_bytes())
                self.assertTrue(qr._finish(data)['verified'])
                self.assertEqual(json.loads(path.read_bytes())['self_uid'],'12')
                response.url = 'https://weibo.com/'
                with self.assertRaises(login.LoginError): qr._finish(data)
                self.assertTrue(qr._finish(data,envelope_uid='12')['verified'])
                qr.verify_state.return_value['self_uid'] = 12
                self.assertTrue(qr._finish(data)['verified'])
                get.assert_not_called()

    def test_identity(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            path = Path(folder)/'config.json'
            path.write_text(json.dumps({'cookie':'SUB=...', 'groups':[]}))
            with patch.object(login,'CONFIG_PATH',path), patch.object(login.requests,'get') as get:
                get.return_value.status_code = 200
                get.return_value.json.return_value = {'login': False}
                qr=login.QRLogin()
                with patch.object(qr,'_get'), patch.object(qr,'_cookie_header',return_value='SUB=mock'), patch.object(qr,'verify_state') as verify:
                    for state,uid in [('invalid','1'),('unknown','1'),('valid',''),('valid','0'),('valid','1'),('valid','2')]:
                        old=path.read_bytes()
                        verify.return_value={'state':state,'detail':'','groups':[{'id':'9','name':'test'}]}
                        data={'url':'https://weibo.com/', 'uid':uid}
                        if state=='valid' and uid=='1':
                            self.assertTrue(qr._finish(data)['verified'])
                            cfg=json.loads(path.read_bytes());self.assertEqual(cfg['archive_owner'],'1');self.assertEqual(cfg['groups'][0]['id'],'9')
                        else:
                            with self.assertRaises(login.LoginError): qr._finish(data)
                            self.assertEqual(old,path.read_bytes())

import collector, store, web_runtime, agent_bridge
from datetime import datetime
from test_send_flow import run_send, cfg

class Delivery(unittest.TestCase):
    def setUp(self):
        self.db=store.connect(':memory:'); self.addCleanup(self.db.close)
        self.rt=web_runtime.Runtime(self.db,agent_bridge.load_focus(),cfg_loader=cfg)
        self.rt.receive_mode='full'

    def add(self,mid,text,arrival='live'):
        row=store.normalize_row(dict(mid=str(mid),content=text,user='测试',time=datetime.now().strftime('%Y-%m-%d %H:%M:%S')),'1001','群A')
        store.upsert_messages(self.db,[dict(row,arrival=arrival)])

    def test_strict_ack(self):
        for body in [{'result':0},{'result':None},{'ok':''},{'code':0},{'ok':True,'result':None}]:
            result,err,_,post=run_send(body)
            self.assertIsNone(result);self.assertIsNotNone(err);post.assert_called_once()

    def test_late_receipts(self):
        with patch.object(collector,'send_message',side_effect=[{'mid':'31'},{'mid':'32'}]) as send:
            tickets=[self.rt.send('1001','测试内容')['ticket'] for _ in range(2)]
            with patch.object(self.rt,'poll',return_value={'ok':False}):
                for t in tickets: self.assertFalse(self.rt.verify_sent('1001',ticket=t)['confirmed'])
            self.add(31,'测试内容');self.add(32,'测试内容')
            with patch.object(self.rt,'_poll',return_value={'ok':True}):
                self.assertEqual([r['ticket'] for r in self.rt.poll(timer=True)['receipts'] if r['confirmed']],tickets)
                self.assertFalse(self.rt.poll()['receipts'])
            self.assertEqual(send.call_count,2)

    def test_badge(self):
        for n,kind in enumerate(['history','baseline','self','live'],1): self.add(n,'[哈哈]',kind)
        self.add(5,'签到成功')
        self.assertEqual(store.unread_map(self.db),{'1001':1})

    def test_external(self):
        from quote_parser import DIVIDER
        from test_p6 import CFG
        import web_bridge
        settings=dict(CFG)
        self.rt._cfg_loader=lambda:settings
        self.add(123456789001,'筛选词\n'+DIVIDER+'\n我同意')
        self.add(123456789002,'筛选词 uid:778899 https://tvax1.sinaimg.cn/a.jpg')
        self.add(123456789003,'无关内容')
        p=dict(group='1001',keywords=['筛选词'],date_from='2020-01-01',date_to='2030-01-01')
        view=self.rt.analyze_preview(p);self.assertTrue(view['ok'],view);self.assertEqual(view['matched'],1)
        ticket=view['snapshot_id']; bridge=web_bridge.BridgeData(self.db,self.rt.focus,self.rt)
        snapshot=bridge.dispatch('snapshot_text',{'snapshot_id':ticket})
        md=snapshot['corpus']
        for text in ['我同意','无关内容','778899','123456789002','sinaimg.cn','库内共']:self.assertNotIn(text,md)
        self.assertIn('测试 1条',md)
        self.assertIn('## YYYY-MM-DD', snapshot['system'])
        self.assertNotIn('[日期 发送人昵称]', snapshot['system'] + md)
        self.assertIn('[测试]',md)
        self.assertIn('[发送人昵称]',md)
        with patch.object(web_runtime.llm_client,'chat',return_value='摘要【原文:1】【原文:99】') as chat, patch.object(self.rt,'_set_ai_status'):
            result=self.rt.ai_analyze(dict(confirmed=True,snapshot_id=ticket))
            self.assertTrue(result['ok']);self.assertEqual(result['citations'],{'1':'123456789002'})
            self.assertEqual(chat.call_args.args[1],[{'role':'system','content':snapshot['system']},{'role':'user','content':md}])
        self.assertFalse(self.rt.snapshot_text(ticket)['ok'])
        self.assertEqual(self.rt.analyze_preview(dict(p,content_mode='full'))['matched'],2)
        self.add(123456789004,'筛选词\n'+DIVIDER+'\n')
        self.assertFalse(self.rt.analyze_preview(p)['ok'])

    def test_analysis_day_boundary(self):
        for mid, clock in enumerate(('03:59:59', '04:00:00'), 1):
            row = store.normalize_row(dict(mid=str(mid), content='模拟讨论', user='甲',
                                           time='2026-12-24 ' + clock), '1001', '群A')
            store.upsert_messages(self.db, [row])
        _, md, _, _ = self.rt._build_corpus(dict(group='1001', date_from='2026-12-23', date_to='2026-12-24'))
        positions = [md.index(s) for s in ('### 2026-12-23', '序号 1', '### 2026-12-24', '序号 2')]
        self.assertEqual(positions, sorted(positions))

    def test_daily_report(self):
        days = ['2026-12-22', '2026-12-23']
        first = '活动日期 2026-12-25 [2026-12-22 甲]【原文:1】；[2026-12-22 乙]【原文：2】'
        expected = '## 2026-12-22\n\n活动日期 2026-12-25 [甲]【原文:1】；[乙]【原文：2】'
        self.assertEqual(web_runtime._daily_report(first, days[:1]), expected)
        second = '\n## 2026-12-23\n[2026-12-23 甲]【原文:3】 [2026-12-22 乙]【原文:2】'
        self.assertEqual(web_runtime._daily_report('## 2026-12-22\n\n'+first+second, days),
                         expected+second.replace('[2026-12-23 甲]', '[甲]'))
