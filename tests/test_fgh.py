import json, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import local_login as login

class LoginTests(unittest.TestCase):
    def test_identity(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            path = Path(folder)/'config.json'
            path.write_text(json.dumps({'cookie':'SUB=...', 'groups':[]}))
            with patch.object(login,'CONFIG_PATH',path):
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
        with patch.object(web_runtime.llm_client,'chat',return_value='摘要【原文:1】【原文:99】') as chat, patch.object(self.rt,'_set_ai_status'):
            result=self.rt.ai_analyze(dict(confirmed=True,snapshot_id=ticket))
            self.assertTrue(result['ok']);self.assertEqual(result['citations'],{'1':'123456789002'})
            self.assertEqual(chat.call_args.args[1],[{'role':'system','content':snapshot['system']},{'role':'user','content':md}])
        self.assertFalse(self.rt.snapshot_text(ticket)['ok'])
        self.assertEqual(self.rt.analyze_preview(dict(p,content_mode='full'))['matched'],2)
        self.add(123456789004,'筛选词\n'+DIVIDER+'\n')
        self.assertFalse(self.rt.analyze_preview(p)['ok'])
