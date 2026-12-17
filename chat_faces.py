"""微博基础表情：仅向界面提供本地缓存，不分发第三方图像。"""
import re
from pathlib import Path
import requests
import collector
import permissions

ROOT = Path(__file__).resolve().parent / 'data' / 'faces'
NAMES = '微笑 嘻嘻 哈哈 笑cry 允悲 眼泪 泪 苦涩 捂脸 开心 偷笑 可爱 爱你 心 赞 good 鼓掌 握手 抱抱 鲜花 太阳 月亮 兔子 doge 二哈 吃瓜 思考 疑问 并不简单 白眼 黑线 汗 晕 怒 哭 笑而不语 酸 跪了 拜拜 嘘 太开心 馋嘴 挤眼 喜喜 嘿嘿 亲亲 可怜 悲伤 失望 生病 困 睡 费解 顶 给力 威武 作揖 祈祷 中国赞 比心 送花花 打call'.split()

def valid_face(path):
    from PySide6.QtGui import QImageReader
    if path.is_symlink() or not 32 <= path.stat().st_size <= 262144:
        return False
    reader=QImageReader(str(path), b'png')
    size=reader.size()
    return not size.isEmpty() and max(size.width(),size.height())<=1024 and not reader.read().isNull()

def cached():
    result = {}
    if ROOT.is_dir():
        for f in ROOT.glob('*.png'):
            try:
                token = bytes.fromhex(f.stem).decode()
                if re.fullmatch(r'\[[^\[\]<>]{1,24}\]',token) and valid_face(f):
                    result[token] = f.as_uri()
            except (ValueError,OSError):
                continue
    return result

def sync(cfg, wanted=(), limit=8, *, allowed=lambda:True):
    local = cached()
    order = list(dict.fromkeys([*wanted, *('['+n+']' for n in NAMES)]))
    todo = [k for k in order if k not in local]
    if not todo or not cfg.get('cookie') or not permissions.safety_flags(cfg)['allow_realtime_poll']:
        return local
    collector._consume_budget()
    rows = collector.safe_get(cfg,'https://api.weibo.com/webim/emotions.json',params={'source':'209678993'},timeout=8).json()
    if not isinstance(rows,list):
        return local
    urls = {v.get('phrase'):v.get('url') for v in rows if isinstance(v,dict)}
    ROOT.mkdir(exist_ok=True,parents=True)
    candidates = [k for k in todo if re.fullmatch(r'https://face\.t\.sinajs\.cn/[A-Za-z0-9_./%-]+\.png',str(urls.get(k) or ''))]
    for token in candidates[:limit]:
        if not allowed(): break
        url = str(urls[token] or '')
        if not re.fullmatch(r'https://face\.t\.sinajs\.cn/[A-Za-z0-9_./%-]+\.png',url) or not re.fullmatch(r'\[[^\[\]<>]{1,24}\]',token):
            continue
        try:
            collector._consume_budget()
            with requests.get(url,headers={'Referer':'https://weibo.com/'},timeout=5,stream=True,allow_redirects=False) as resp:
                if resp.status_code in (403,429):
                    break
                if resp.status_code != 200:
                    continue
                data = resp.raw.read(262145,decode_content=True)
            if len(data)>262144 or not data.startswith(b'\x89PNG\r\n\x1a\n'):
                continue
            path = ROOT / (token.encode().hex()+'.png')
            path.with_suffix('.part').write_bytes(data)
            if not valid_face(path.with_suffix('.part')):
                path.with_suffix('.part').unlink(missing_ok=True)
                continue
            path.with_suffix('.part').replace(path)
            local[token] = path.as_uri()
        except (OSError,requests.RequestException):
            break
    return local
