"""单帖阅读：只采用正文声明的图片，公开页面和图片不接收账号凭据。"""
import base64
import html
import io
import json
import re
import time
from html.parser import HTMLParser
from urllib.parse import urlsplit

import requests
from PIL import Image, ImageOps
import collector

from string import digits, ascii_lowercase, ascii_uppercase

DIGITS = digits + ascii_lowercase + ascii_uppercase
NEWS = 'https://www.sina.cn/news/detail/{}.html'
MAX_PICS = 18


def post_id(link):
    link = link.strip()
    if re.fullmatch('[0-9]{15,20}', link):
        return link
    m = re.fullmatch(r'https?://(?:(?:www\.|m\.)?weibo\.(?:com|cn)/(?:[0-9]+|detail|status)/([a-zA-Z0-9]{7,20})|www\.sina\.cn/news/detail/([0-9]{15,20})\.html)/?(?:[?#][^\s]*)?', link)
    if not m:
        raise ValueError('请粘贴微博详情长链接或数字 MID')
    key = m[1] or m[2]
    if key.isdigit() and len(key) >= 15:
        return key
    parts = []
    for end in range(len(key), 0, -4):
        value = 0
        for char in key[max(0,end-4):end]:
            value = value * 62 + DIGITS.index(char)
        if value >= 10000000:
            raise ValueError('微博编号不正确')
        parts.append(str(value).zfill(7))
    return post_id_number(''.join(reversed(parts)).lstrip('0'))


def post_id_number(value):
    if not re.fullmatch('[0-9]{15,20}', value):
        raise ValueError('无效的微博编号')
    return value


def image_url(url):
    if not isinstance(url, str) or len(url)>2048:
        return ''
    m = re.fullmatch(r'(?:https?:)?//((?:wx|ww|wxt|tva|tvax|ws|ss)[0-9]{1,2}\.sinaimg\.cn/[A-Za-z0-9_,./-]+\.(?:jpeg|jpg|png|gif|webp)(?:\?[^\s#\\]*)?)',url,re.I)
    return 'https://' + m[1] if m and '..' not in url else ''


def identity(url):
    return urlsplit(url).path.rsplit('/',1)[-1].split('.')[0]


class Article(HTMLParser):
    def __init__(self):
        super().__init__()
        self.mid = self.by = self.date = self.text = self.field = ''
        self.inside = False
        self.images = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get('class') or '').split()
        if tag == 'meta' and a.get('property') == 'contentid':
            self.mid = a.get('content')
        if tag == 'article' and 'article-content' in classes:
            self.inside = True
        if 'username' in classes:
            self.field = 'by'
        elif 'pub-time' in classes:
            self.field = 'date'
        elif self.inside and tag == 'p':
            self.field = 'text'
        elif self.inside and tag == 'br':
            self.text += '\n'
        elif self.inside and tag == 'img' and not self.field:
            url = image_url(a.get('src'))
            if url and url not in self.images:
                self.images.append(url)

    def handle_data(self, data):
        if self.field and data.strip():
            setattr(self,self.field,getattr(self,self.field)+data.strip())

    def handle_endtag(self, tag):
        if tag == 'article':
            self.inside = False
        if tag == 'p':
            self.text += '\n'
        if tag in ('p','div','article') or (tag=='span' and self.field=='date'):
            self.field = ''


def placeholder(image):
    # 低对比近灰色背景 + 局部浅灰图标分散在多个区域，单色图不算占位。
    small = image.resize((96,48)).convert('RGB')
    if any(lo < 210 or hi > 248 or hi-lo < 6 or hi-lo > 27 for lo,hi in small.getextrema()):
        return False
    grey = small.convert('L')
    hist = grey.histogram()
    bg = max(range(256),key=hist.__getitem__)
    if not (232 <= bg <= 242 and .55 < sum(hist[bg-2:bg+3])/4608 < .98):
        return False
    return sum(grey.crop((x,y,x+24,y+24)).getextrema()[0] <= bg-5 for x in range(0,96,24) for y in (0,24)) >= 4


def picture(raw):
    with Image.open(io.BytesIO(raw),formats=['JPEG','PNG','GIF','WEBP']) as im:
        if im.width*im.height > 24000000 or min(im.size)<2:
            raise ValueError('图片尺寸异常')
        if placeholder(im):
            return {'state':'placeholder'}
        im = ImageOps.exif_transpose(im)
        im.thumbnail((2400,2400))
        buf = io.BytesIO()
        im.convert('RGB').save(buf,'JPEG',quality=90)
        return {'state':'ready','uri':'data:image/jpeg;base64,'+base64.b64encode(buf.getvalue()).decode(), 'size':f'{im.width} × {im.height}'}


class PlaceholderRedirect(Exception):
    """图片响应明确指向默认占位资源，不跟随跳转。"""


def placeholder_target(location):
    try:
        target = urlsplit(location.strip())
        if target.scheme and (target.scheme not in ('http', 'https') or not target.netloc):
            return False
        if target.netloc and not re.fullmatch(r'(?:[a-z0-9-]+\.)*sinaimg\.cn(?::(?:80|443))?', target.netloc, re.I):
            return False
        return bool(re.search(r'(?:^|/)images/default_d_h_[a-z0-9_]+\.gif$', target.path, re.I))
    except ValueError:
        return False


class Reader:
    def __init__(self, cfg, *, native=False):
        self.cfg = cfg
        self.native = native
        self.deadline = time.monotonic()+35
        self.remaining = 24*1024*1024
        self.pages = {}

    def full_text(self, mid, status, summary):
        # 只按当前卡片的 MID 取全文；保留原始纯文本，前端仅用 textContent。
        try:
            data = status
            if not (data.get('longTextContent_raw') or data.get('longTextContent')):
                result = json.loads(self.get('longtext',mid))
                if not isinstance(result,dict) or result.get('ok') != 1:
                    return summary, 'unavailable'
                data = result.get('data')
            if not isinstance(data,dict) or str(data.get('idstr') or data.get('id') or mid) != mid:
                return summary, 'unavailable'
            value = data.get('longTextContent_raw') or data.get('longTextContent')
            if not isinstance(value,str) or not value.strip():
                return summary, 'unavailable'
            if not data.get('longTextContent_raw'):
                value = re.sub(r'<br\s*/?>','\n',value,flags=re.I)
                value = html.unescape(re.sub(r'</?(?:a|span|p)\b[^>]*>', '', value,flags=re.I))
            if not value.strip():
                return summary, 'unavailable'
            return value.strip(), 'full'
        except (ValueError, OSError, requests.RequestException):
            return summary, 'unavailable'

    def get(self, url, mid=None):
        left = self.deadline-time.monotonic()
        if left<=0 or self.remaining<=0:
            raise ValueError('达到本次读取上限')
        timeout = min(7,left)
        collector._consume_budget()
        if mid:
            cfg = {'cookie':self.cfg['cookie'],'referer':'https://weibo.com/'}
            endpoint = 'https://weibo.com/ajax/statuses/longtext' if url == 'longtext' else 'https://weibo.com/ajax/statuses/show'
            response = collector.safe_get(cfg,endpoint,params={'id':mid},timeout=timeout,stream=True)
        else:
            if not (image_url(url) or re.fullmatch(r'https://www\.sina\.cn/news/detail/[0-9]{15,20}\.html',url)):
                raise ValueError('来源不受支持')
            try:
                response = requests.get(url,timeout=timeout,stream=True,allow_redirects=False)
            except requests.exceptions.SSLError as exc:
                # 仅对传输提前中断重试一次，不关闭证书校验，不跟随重定向。
                if not image_url(url) or 'UNEXPECTED_EOF' not in str(exc) or self.deadline-time.monotonic()<2:
                    raise
                collector._consume_budget()
                response = requests.get(url,timeout=min(4,self.deadline-time.monotonic()),stream=True,allow_redirects=False)
        with response as r:
            if r.status_code == 429:
                raise collector.CooldownRequired('请求过于频繁，请稍后再试')
            if r.status_code in (401,403,451):
                raise PermissionError('来源限制访问')
            if (r.status_code in (301,302,303,307,308) and image_url(url)
                    and placeholder_target(r.headers.get('Location',''))):
                raise PlaceholderRedirect(r.status_code)
            if r.status_code != 200:
                raise ValueError('来源未返回内容')
            limit = min(self.remaining, 8*1024*1024 if image_url(url) else 2*1024*1024)
            data = bytearray()
            for chunk in r.iter_content(65536):
                self.remaining -= len(chunk)
                if time.monotonic()>self.deadline or len(data)+len(chunk)>limit:
                    raise ValueError('超出本次读取上限')
                data.extend(chunk)
            return bytes(data)

    def article(self, mid):
        if mid not in self.pages:
            a = Article()
            self.pages[mid] = None
            try:
                a.feed(self.get(NEWS.format(mid)).decode('utf-8'))
                if a.mid == mid and (a.text.strip() or a.images):
                    self.pages[mid] = a
            except (ValueError,OSError,requests.RequestException):
                pass
        return self.pages[mid]

    def load(self,url):
        if not url:
            return {'state':'missing'}
        try:
            return picture(self.get(url))
        except PlaceholderRedirect as exc:
            return {'state':'redirect_placeholder','http_status':exc.args[0]}
        except PermissionError:
            return {'state':'denied'}
        except (ValueError,OSError,requests.RequestException,Image.DecompressionBombError,SyntaxError):
            return {'state':'failed'}

    def full_image(self, candidates):
        # 只用该帖声明的同图规格。受限、占位或限流时停止，不改写资源地址。
        for kind,url in candidates:
            if not image_url(url):
                continue
            try:
                raw = self.get(url)
                with Image.open(io.BytesIO(raw),formats=['JPEG','PNG','GIF','WEBP']) as im:
                    if im.width*im.height > 24000000 or min(im.size)<2 or placeholder(im):
                        break
                    im.load()
                return {'ok':True,'raw':raw,'kind':kind}
            except (PlaceholderRedirect,PermissionError,collector.CooldownRequired):
                break
            except (OSError,ValueError,SyntaxError,Image.DecompressionBombError):
                continue
        return {'ok':False}

    def item(self, mid, status=None):
        variants = {}
        public = status is None
        text_state = 'normal'
        if public:
            page = self.article(mid)
            if not page:
                raise ValueError('未找到同编号公开正文，请打开原帖或登录后重试')
            author, date, text = page.by, page.date, page.text
            entries = [(identity(u),u) for u in page.images]
        else:
            author = (status.get('user') or {}).get('screen_name') or ''
            date = status.get('created_at','')
            text = status.get('text_raw') or html.unescape(re.sub('<[^>]+>','',status.get('text','')))
            if status.get('isLongText'):
                text, text_state = self.full_text(mid,status,text)
            info = status.get('pic_infos') or {}
            ids = status.get('pic_ids') or list(info)
            entries = []
            for pid in ids[:MAX_PICS]:
                obj = info.get(pid) or {}
                kinds = ('original','largest','mw2000','large','bmiddle','thumbnail')
                urls = {k:image_url((obj.get(k) or {}).get('url')) for k in kinds}
                order = ('bmiddle','thumbnail','large','original','largest') if self.native else ('large','largest','original','bmiddle','thumbnail')
                variants[pid] = [(k,u) for k,u in urls.items() if u and identity(u)==pid]
                entries.append((pid,next((urls[k] for k in order if urls[k]),'')))
            if not ids:
                for p in (status.get('pics') or [])[:MAX_PICS]:
                    url = image_url((p.get('large') or {}).get('url') or p.get('url'))
                    entries.append((p.get('pid') or identity(url),url))
        images = []
        if not public and not entries and int(status.get('pic_num') or 0)>0:
            page = self.article(mid)
            if page and len(page.images)==int(status['pic_num']):
                for url in page.images[:MAX_PICS]:
                    images.append(dict(self.load(url),source='新浪新闻同帖配图'))
        for pid,url in entries[:MAX_PICS]:
            img = self.load(url)
            choices = variants.get(pid,[])
            if self.native and img['state']=='failed':
                fallback = next((u for k,u in choices if k=='thumbnail' and u!=url),'')
                if fallback:
                    img = self.load(fallback)
            img['source'] = '新浪新闻' if public else '微博'
            if not public and pid and img['state'] in ('missing','failed','placeholder'):
                page = self.article(mid)
                alt = next((u for u in page.images if identity(u)==pid and u!=url),'') if page else ''
                if alt:
                    other = self.load(alt)
                    if other['state']=='ready':
                        img = dict(other,source='新浪新闻补全',previous=img['state'])
                    elif other['state']=='redirect_placeholder':
                        img = dict(other,source='新浪新闻',previous=img['state'])
            if self.native and img['state'] in ('ready','failed'):
                seen = set()
                img['variants'] = []
                for k,u in choices:
                    if u not in seen and (k not in ('thumbnail','bmiddle') or img['state']=='failed'):
                        img['variants'].append((k,u))
                        seen.add(u)
            images.append(img)
        return dict(mid=mid,author=author or '微博用户',date=date,text=text.strip(),text_state=text_state,images=images,
                    source='新浪新闻公开页' if public else '微博',news=NEWS.format(mid),url='https://m.weibo.cn/detail/'+mid,
                    count=max(len(entries),int((status or {}).get('pic_num') or 0)),long=bool((status or {}).get('isLongText')))

    def read(self,link):
        mid = post_id(link)
        if not self.cfg.get('cookie') or 'www.sina.cn/' in link.split('?')[0].split('#')[0]:
            return {'ok':True,'posts':[self.item(mid)]}
        try:
            status = json.loads(self.get('',mid))
        except (ValueError,OSError,requests.RequestException):
            return {'ok':False,'error':'微博未返回详情，请检查登录状态或直接打开原帖'}
        if not isinstance(status,dict) or str(status.get('idstr') or status.get('id'))!=mid or status.get('deleted'):
            return {'ok':False,'error':'微博不可见或返回的编号不匹配'}
        posts = [self.item(mid,status)]
        origin = status.get('retweeted_status')
        if isinstance(origin,dict) and not origin.get('deleted'):
            oid = str(origin.get('idstr') or origin.get('id'))
            if re.fullmatch('[0-9]{15,20}',oid) and oid != mid:
                posts.append(self.item(oid,origin))
        return {'ok':True,'posts':posts}
