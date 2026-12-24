import io
import json
import unittest
from unittest.mock import Mock, patch
from PIL import Image, ImageDraw
import weibo_reader as w
import web_bridge
import web_runtime

MID='1000000000000001'
PID='sample123'
SRC='https://wx3.sinaimg.cn/large/sample123.jpg'
ALT='https://wx3.sinaimg.cn/middle/sample123.jpg'
PAGE=f'<meta property="contentid" content="{MID}"><img src="{SRC}"><article class="article-content"><p>正文</p><div><img src="{ALT}"></div></article>'.encode()
STATUS={'idstr':MID,'pic_ids':[PID],'pic_infos':{PID:{'large':{'url':SRC}}}}


def image(blank=False):
    im=Image.new('RGB',(96,48),'#ededed' if blank else 'navy')
    if blank:
        for x in range(0,96,24):
            ImageDraw.Draw(im).rectangle((x,4,x+6,12),fill='#e0e0e0')
    buf=io.BytesIO();im.save(buf,'PNG');return buf.getvalue()


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.r=w.Reader({'cookie':'not-a-real-session'})
        self.data={'':json.dumps(STATUS).encode(),SRC:image(True),ALT:image(),w.NEWS.format(MID):PAGE}
        self.r.get=Mock(side_effect=lambda url,*args:self.data[url])

    def test_bridge(self):
        self.assertIn('read_post',web_bridge.ASYNC_ACTIONS)
        bridge=object.__new__(web_bridge.BridgeData)
        bridge.runtime=object.__new__(web_runtime.Runtime)
        with patch.object(w.Reader,'get',self.r.get):
            result=bridge.dispatch('read_post',{'url':MID,'public':True})
        self.assertEqual(result['posts'][0]['text'],'正文')
        self.assertEqual(len(result['posts'][0]['images']),1)

    def test_links(self):
        self.assertEqual(w.post_id('https://weibo.com/42/'+MID+'?x=1'),MID)
        self.assertEqual(w.post_id('https://weibo.com/42/100000001'),'100000000000001')
        for value in ('file:///a','https://weibo.com.evil/1/'+MID,'http://localhost/'+MID):
            with self.assertRaises(ValueError):w.post_id(value)
        self.assertFalse(w.image_url('https://wx3.sinaimg.cn.evil/middle/a.jpg'))

    def test_public_and_picture_requests_omit_session(self):
        response = Mock(status_code=200)
        response.iter_content.return_value = [b'content']
        with patch.object(w.collector, '_consume_budget'), patch.object(w.requests, 'get') as get:
            get.return_value.__enter__.return_value = response
            reader = w.Reader({'cookie': 'test-only'})
            for url in (SRC, w.NEWS.format(MID)):
                self.assertEqual(reader.get(url), b'content')
                self.assertFalse(get.call_args.kwargs['allow_redirects'])
                self.assertNotIn('cookies', get.call_args.kwargs)
                self.assertNotIn('headers', get.call_args.kwargs)

    def test_match(self):
        result=self.r.read(MID)
        im=result['posts'][0]['images'][0]
        self.assertEqual((im['previous'],im['source']),('placeholder','新浪新闻补全'))
        self.assertNotIn('not-a-real-session',str(result))

    def test_mismatch(self):
        for bad in (MID,PID):
            self.r.pages.clear()
            self.data[w.NEWS.format(MID)]=PAGE.replace(bad.encode(),b'wrong')
            self.assertEqual(self.r.read(MID)['posts'][0]['images'][0]['state'],'placeholder')

    def test_redirect_placeholder(self):
        for code,location in [(301,'./images/default_d_h_middle.gif#101'),
                              (302,'https://wx3.sinaimg.cn/images/default_d_h_large.gif?x=1')]:
            with self.subTest(code=code), patch.object(w.requests,'get') as get, patch.object(w.collector,'_consume_budget'):
                resp=get.return_value.__enter__.return_value
                resp.status_code=code
                resp.headers={'Location':location}
                im=w.Reader({}).item(MID,STATUS)['images'][0]
                self.assertEqual(im,dict(state='redirect_placeholder',http_status=code,source='微博'))
                get.assert_called_once()
                self.assertFalse(get.call_args.kwargs['allow_redirects'])
                resp.iter_content.assert_not_called()

    def test_other_redirect_not_placeholder(self):
        for location in ('', '/images/normal.gif', 'https://example.org/images/default_d_h_middle.gif', '/login?next=/images/default_d_h_middle.gif'):
            with self.subTest(location=location), patch.object(w.requests,'get') as get, patch.object(w.collector,'_consume_budget'):
                resp=get.return_value.__enter__.return_value
                resp.status_code=301
                resp.headers={'Location':location}
                self.assertEqual(w.Reader({}).load(SRC)['state'],'failed')

    def test_public_redirect_after_placeholder(self):
        self.r.load=Mock(side_effect=[{'state':'placeholder'},{'state':'redirect_placeholder','http_status':301}])
        im=self.r.read(MID)['posts'][0]['images'][0]
        self.assertEqual((im['state'],im['source'],im['previous']),('redirect_placeholder','新浪新闻','placeholder'))
        self.assertNotIn('uri',im)

    def test_denied(self):
        self.r.get.side_effect=PermissionError()
        self.assertEqual(self.r.item(MID,STATUS)['images'][0]['state'],'denied')
        self.r.get.assert_called_once_with(SRC)

    def test_repost(self):
        root='1000000000000002'
        self.data['']=json.dumps({'idstr':root,'text_raw':'转发','retweeted_status':STATUS}).encode()
        self.assertEqual([p['mid'] for p in self.r.read(root)['posts']],[root,MID])

    def test_long_repost_uses_origin_id(self):
        mid='1000000000000003'; origin='1000000000000004'
        self.data['']=json.dumps({'idstr':mid,'text_raw':'短评','retweeted_status':{'idstr':origin,'isLongText':True,'text_raw':'摘要'}}).encode()
        self.data['longtext']=json.dumps({'ok':1,'data':{'longTextContent_raw':'第一段\n第二段','longTextContent':'其他'}}).encode()
        root,child=self.r.read('http://weibo.com/42/'+mid)['posts']
        self.assertEqual((root['text'],child['text'],child['text_state']),('短评','第一段\n第二段','full'))
        self.r.get.assert_called_with('longtext',origin)
        self.assertEqual(self.r.get.call_count,2)

    def test_long_unavailable(self):
        for response in (b'invalid',b'{"ok":0}',b'{"ok":1,"data":{"longTextContent":""}}',b'{"ok":1,"data":{"id":"other","longTextContent":"wrong"}}'):
            self.data['longtext']=response
            post=self.r.item(MID,{'text_raw':'摘要','isLongText':True})
            self.assertEqual((post['text'],post['text_state']),('摘要','unavailable'))

    def test_long_inline(self):
        content='a'*30001+'<br />末尾'
        post=self.r.item(MID,{'isLongText':True,'longTextContent':content})
        self.assertEqual(post['text'],'a'*30001+'\n末尾')
        self.r.get.assert_not_called()

    def test_native_preview_and_full(self):
        self.r.native=True
        preview=SRC.replace('large','wap360')
        original=SRC.replace('large','orj1080')
        self.data[preview]=image()
        self.data[original]=image()
        p={'pic_ids':[PID],'pic_infos':{PID:{'original':{'url':original},'bmiddle':{'url':preview}}}}
        im=self.r.item(MID,p)['images'][0]
        self.r.get.assert_called_once_with(preview)
        self.assertEqual(self.r.full_image(im['variants'])['raw'],self.data[original])
        self.r.get.assert_called_with(original)

    def test_native_restricted_stops(self):
        self.r.get.side_effect=PermissionError()
        self.assertFalse(self.r.full_image([('original',SRC),('large',ALT)])['ok'])
        self.r.get.assert_called_once_with(SRC)

    def test_flat_grey(self):
        self.assertFalse(w.placeholder(Image.new('RGB',(100,100),'#ededed')))
