"""微博本地扫码登录：纯 HTTP，不启动浏览器，不接受账号密码。

流程（独立实现，参考公开的 Passport v2 二维码协议）：
  1. POST /sso/v2/qrcode/image   -> qrid + 二维码图片地址
  2. POST /sso/v2/qrcode/check   -> 等待 / 已扫 / 已确认 / 已过期
  3. 确认后 GET data.url（跟随官方跳转）+ 访问主站，收集跨子域 Cookie
  4. 用 WebIM 校验会话，核对扫码、单点登录与群聊响应中的本人标识
  5. 归档归属核对通过后才更新本机配置

安全边界：所有 URL 限定微博/新浪自有域名；Cookie 不打印、不写日志、
不进入异常信息；二维码临时图片放在项目 data/ 下并在结束时删除。
该接口为微博未公开内部接口，随时可能改版；仅限本人账号、纯本地自用。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse

import requests

from paths import CONFIG_PATH, QR_PATH, TEMPLATE_PATH

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
LOGIN_PAGE = "https://passport.weibo.com/sso/signin"
PASSPORT = "https://passport.weibo.com"
WEBIM_BASE = "https://api.weibo.com/webim/"

# 出码、轮询、SSO 跳转链只会落在这些自有域；防止二维码/凭据被发往第三方
ALLOWED_SUFFIXES = {
    "weibo.com", "weibo.cn", "sina.com.cn", "sina.cn",
    "krcom.cn", "97973.com",
}
WAIT_CODES = {50114001}
SCANNED_CODES = {50114002}
EXPIRED_CODES = {50114003, 50114004, 50114015}
SUCCESS_CODES = {20000000}


class LoginError(Exception):
    """登录流程中可预期、需要向用户明示的失败。"""


def _checked(url: str) -> str:
    """与采集层一致的信任边界：逐跳校验 HTTPS + 自有域名。"""
    p = urlparse(url)
    host = (p.hostname or "").lower()
    if p.scheme.lower() != "https":
        raise LoginError("跳转地址不是 HTTPS，已拒绝请求以保护凭据。")
    if not any(host == s or host.endswith("." + s) for s in ALLOWED_SUFFIXES):
        raise LoginError("接口地址不在微博/新浪自有域名白名单内，已拒绝请求以保护凭据。")
    return url


class LegacyArchive(LoginError):
    """Unbound local history needs an explicit owner for this QR attempt only."""


class QRLogin:
    """一次扫码登录会话。调用方负责用 Event 取消，并在结束时调用 cleanup()。"""

    def __init__(self, stop: threading.Event | None = None, timeout: int = 300):
        self.stop = stop or threading.Event()
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": UA,
            "Referer": LOGIN_PAGE,
            "Origin": PASSPORT,
            "Accept": "application/json, text/plain, */*",
        })
        self.qrid = ""
        self.deadline = 0.0

    def _post(self, path: str, params: dict) -> dict:
        url = _checked(PASSPORT + path)
        try:
            resp = self.session.post(url, params=params, data=params,
                                     timeout=15, allow_redirects=False)
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as e:
            raise LoginError(f"登录接口网络请求失败：{type(e).__name__}") from e
        except ValueError as e:
            raise LoginError("微博返回的不是 JSON，登录接口可能已改版或触发风控。") from e

    def _get(self, url: str, headers: dict | None = None) -> requests.Response:
        """手动跟随重定向，逐跳校验域名，杜绝自动跳到白名单外的地址。"""
        current, hops = url, 0
        self._redirects = 0
        while True:
            resp = self.session.get(
                _checked(current), timeout=15, allow_redirects=False,
                headers=headers or {},
            )
            location = resp.headers.get("Location")
            if 300 <= resp.status_code < 400 and location:
                hops += 1
                self._redirects = hops
                if hops > 8:
                    raise LoginError("官方跳转链重定向次数过多，已停止。")
                current = urljoin(current, location)
                continue
            return resp

    def start(self) -> dict:
        """申请二维码并落盘 PNG，返回图片路径与大小（绝不返回 Cookie）。"""
        payload = self._post("/sso/v2/qrcode/image", {"entry": "weibo", "size": 180})
        if int(payload.get("retcode", -1)) not in SUCCESS_CODES:
            raise LoginError(
                f"出码失败：{payload.get('msg') or '未知返回'}"
                f"（retcode={payload.get('retcode')}）"
            )
        data = payload.get("data") or {}
        qrid, image = str(data.get("qrid") or ""), str(data.get("image") or "")
        if not qrid or not image:
            raise LoginError("出码返回缺少 qrid 或 image，接口可能已改版。")
        img_url = image if image.startswith("http") else "https:" + image
        if img_url.startswith("http://"):
            img_url = "https://" + img_url[len("http://"):]
        try:
            resp = self._get(img_url, headers={"Referer": LOGIN_PAGE})
        except requests.RequestException as e:
            raise LoginError(f"二维码图片下载失败：{type(e).__name__}") from e
        if resp.status_code != 200 or not resp.content.startswith(b"\x89PNG"):
            raise LoginError(
                f"二维码图片下载失败（HTTP {resp.status_code}，"
                f"{resp.headers.get('content-type')}）。"
            )
        QR_PATH.parent.mkdir(parents=True, exist_ok=True)
        QR_PATH.write_bytes(resp.content)
        self.qrid = qrid
        self.deadline = time.time() + self.timeout
        return {"path": QR_PATH, "bytes": len(resp.content),
                "png": resp.content}

    def poll_once(self) -> dict:
        """单次状态查询；confirmed 时已完成换 Cookie、校验与写盘。"""
        payload = self._post("/sso/v2/qrcode/check", {"entry": "weibo", "qrid": self.qrid})
        code = int(payload.get("retcode", -1))
        if code in SUCCESS_CODES:
            self._qr_shape = self._shape(payload)
            return self._finish(payload.get("data") or {}, envelope_uid=payload.get('uid'))
        if code in SCANNED_CODES:
            return {"status": "scanned"}
        if code in EXPIRED_CODES:
            return {"status": "expired", "retcode": code}
        if code in WAIT_CODES:
            return {"status": "wait"}
        return {"status": "unknown", "retcode": code,
                "msg": str(payload.get("msg") or "")}

    def _finish(self, data: dict, *, envelope_uid=None) -> dict:
        url = str(data.get("url") or "")
        if not url:
            alt = str(data.get("alt") or "")
            if alt:  # 兼容旧版 login.sina.com.cn 的 alt 链路
                url = ("https://login.sina.com.cn/sso/login.php?entry=weibo&alt="
                       + quote(alt, safe="") + "&returntype=TEXT&savestate=365")
        if not url:
            raise LoginError("扫码成功但未返回跳转地址，接口可能已改版。")
        if not url.startswith("http"):
            url = urljoin(PASSPORT, url)
        # 域名白名单异常（LoginError）必须上抛，绝不静默吞掉
        try:
            sso = self._get(url, headers={"Referer": LOGIN_PAGE})
        except requests.RequestException:
            sso = None
        hops = getattr(self, '_redirects', 0)
        # 主站与 webim 会话 Cookie 尽量落地；失败不阻断登录
        for extra in ("https://weibo.com/", "https://api.weibo.com/chat"):
            try:
                self._get(extra)
            except requests.RequestException:
                pass
        cookie = self._cookie_header()
        if "SUB=" not in cookie:
            raise LoginError(
                "扫码已确认，但未收集到 SUB 凭据；可能触发风控或接口改版，请稍后重新扫码。"
            )
        state = self.verify_state(cookie)
        if state.get('state') != 'valid':
            raise LoginError('会话未通过验证，原配置已保留。请重新扫码。')
        # Never use stored IDs, group members, URL parameters or page contents as proof.
        source = self._sso_identity(sso)
        candidates = [data.get('uid'), envelope_uid, source.get('uid'),
                      state.get('self_uid'), state.get('login_uid')]
        values = {self._uid(v) for v in candidates if v not in (None, '')}
        if len(values) > 1:
            raise LoginError('本次登录的账号标识不一致，已保留原配置')
        if not values or '' in values:
            phase = '标识格式异常' if values else '缺少本人标识'
            qr = getattr(self, '_qr_shape', '-') + '/' + self._shape(data)
            stage = self._sso_stage(sso)
            web = state.get('_shape', '-')
            raise LoginError(f'群聊会话已验证，但{phase}。原配置未变，请勿反复扫码。诊断：Q={qr} S={hops}:{stage} W={web}')
        if self.stop.is_set():
            raise LoginError('已取消登录，未写入配置。')
        uid = values.pop()
        migration, self._migration = getattr(self, '_migration', None), None
        written = self.write_groups(state.get('groups') or [], identity=(cookie, uid), migration=migration)
        return {"status": "confirmed", "verified": state["state"] == "valid",
                "verify_state": state["state"], "verify_detail": state["detail"],
                "groups_written": written["written"], "groups": written["names"],
                "length": len(cookie)}

    @staticmethod
    def _uid(value):
        text = str(value or '').strip()
        return text if (text.isascii() and text.isdecimal() and len(text) <= 20
                        and not text.startswith('0')) else ''

    @staticmethod
    def _shape(obj):
        # Fixed labels only. Never emit response keys, values, URLs or headers.
        if not isinstance(obj, dict):
            return '-'
        labels = []
        for key, mark in (('uid','U'),('user_id','I'),('userId','J'),('uniqueid','X'),
                          ('self_uid','S'),('login_uid','L'),('current_uid','C'),('uidstr','T')):
            if key in obj:
                labels.append(mark)
        for key, mark in (('user','a'),('userinfo','b'),('userInfo','c'),('data','d'),('profile','e')):
            item = obj.get(key)
            if isinstance(item, dict) and any(k in item for k in ('uid','id','idstr','user_id','uniqueid')):
                labels.append(mark)
        return ''.join(labels) or '-'

    @classmethod
    def _sso_stage(cls, response):
        if response is None:
            return '请求失败'
        if response.status_code != 200:
            return '非200'
        endpoint = urlparse(response.url)
        login = endpoint.netloc == 'login.sina.com.cn' and endpoint.path == '/sso/login.php'
        prefix = '登录页' if login else '其他页'
        try:
            body = response.json()
        except ValueError:
            return prefix + ('HTML' if 'html' in response.headers.get('Content-Type','').lower() else '非JSON')
        if not isinstance(body, dict):
            return prefix + '非对象'
        return prefix + ('成功' if str(body.get('retcode')) == '0' else '未确认') + ':' + cls._shape(body)

    @staticmethod
    def _sso_identity(response):
        if response is None or response.status_code != 200:
            return {}
        endpoint = urlparse(response.url)
        if (endpoint.scheme != 'https' or endpoint.netloc != 'login.sina.com.cn'
                or endpoint.path != '/sso/login.php'):
            return {}
        try:
            body = response.json()
        except ValueError:
            return {}
        if not isinstance(body, dict) or str(body.get('retcode')) != '0':
            return {}
        return {'uid': body.get('uid')}

    def _cookie_header(self) -> str:
        """合并跨子域 Cookie；同名时优先 weibo.com 域，避免登录域覆盖主站值。"""
        merged: dict[str, tuple[str, str]] = {}
        for c in self.session.cookies:
            domain = (c.domain or "").lower().lstrip(".")
            name = str(c.name)
            if not name or not c.value:
                continue
            prefer = name not in merged or (
                domain.endswith("weibo.com")
                and not merged[name][0].endswith("weibo.com")
            )
            if prefer:
                merged[name] = (domain, str(c.value))
        return "; ".join(f"{k}={v[1]}" for k, v in merged.items())

    @staticmethod
    def verify_state(cookie: str) -> dict:
        """以 webim 同域接口校验登录态，返回 valid / invalid / unknown 三态。

        实测（2026-12）：m.weibo.cn/api/config 与 api.weibo.com/webim 登录态不通用，
        用移动端接口会把有效的 webim 会话误判为未登录。必须以群聊实际使用的域为准。
        """
        headers = {"Cookie": cookie, "User-Agent": UA,
                   "Referer": "https://api.weibo.com/chat",
                   "Accept": "application/json, text/plain, */*"}
        try:
            resp = requests.get(WEBIM_BASE + "groupchat/query_join_groups.json",
                                headers=headers, params={"count": 20, "page": 1},
                                timeout=10, allow_redirects=False)
            if resp.status_code != 200:
                raise ValueError()
            data = resp.json()
            if not isinstance(data, dict):
                raise ValueError()
        except (requests.RequestException, ValueError):
            return {"state": "unknown", "detail": "校验接口不可达或响应异常", "groups": []}
        if any(str(data.get(k, '0')) not in ('0', '') for k in ('error_code','errno')) or str(data.get('code', '0')) not in ('0','1','200',''):
            return {'state':'invalid','detail':'群聊服务返回业务错误，未更新配置。','groups':[]}
        if data.get("result") is True:
            groups = data.get("join_groups") or []
            if not isinstance(groups, list):
                return {'state':'unknown','detail':'群聊响应结构异常。','groups':[]}
            return {"state": "valid", "detail": f"webim 会话有效，可访问 {len(groups)} 个群",
                    "groups": groups, 'self_uid': data.get('self_uid'), 'login_uid': data.get('login_uid'),
                    '_shape': QRLogin._shape(data)}
        if data.get("result") is False or data.get("error_code"):
            return {"state": "invalid", "detail": "webim 判定未登录或凭据已失效，请重新扫码",
                    "groups": []}
        return {"state": "unknown", "detail": "校验响应缺少 result 字段，接口可能改版", "groups": []}

    @staticmethod
    def verify(cookie: str) -> tuple[bool, str]:
        """向后兼容的布尔校验接口；新逻辑请用 verify_state。"""
        return QRLogin.verify_state(cookie)["state"] == "valid", ""

    @staticmethod
    def check_archive(cfg=None):
        # Check before requesting a QR code and again against fresh config at save time.
        if cfg is None:
            cfg = json.loads(CONFIG_PATH.read_text(encoding='utf-8')) if CONFIG_PATH.exists() else {}
        if cfg.get('archive_owner') or cfg.get('self_uid'):
            return
        legacy = CONFIG_PATH.exists() and cfg.get('cookie') and 'SUB=...' not in cfg['cookie']
        if legacy or ((CONFIG_PATH.parent / 'data' / 'weibo_chat.sqlite3').exists() and _has_archive()):
            raise LegacyArchive('旧归档尚未绑定账号，不能自动接管。请先核实归档归属，无需重复扫码。')

    def prepare_archive(self, expected_owner=None):
        self._migration = None
        original = CONFIG_PATH.read_bytes() if CONFIG_PATH.exists() else None
        cfg = json.loads(original) if original is not None else {}
        owners = {self._uid(cfg[k]) for k in ('archive_owner', 'self_uid') if cfg.get(k)}
        if '' in owners or len(owners) > 1:
            raise LoginError('本机账号绑定异常，已停止登录。')
        try:
            self.check_archive(cfg)
        except LegacyArchive:
            if expected_owner is None:
                raise
            if not isinstance(expected_owner, str) or not self._uid(expected_owner) or original is None:
                raise LoginError('请在本机核对旧归档的数字 UID 和配置文件。')
            self._migration = (self._uid(expected_owner), original, time.monotonic() + self.timeout)
            return
        if expected_owner is not None:
            raise LoginError('归档状态已变化，请关闭后重新打开登录窗口。')

    @staticmethod
    def write_groups(groups: list[dict], *, only_if_empty: bool = True, identity=None, migration=None) -> dict:
        """把已加入的群写入 config.json；不覆盖用户已填写的有效群配置。"""
        src = CONFIG_PATH if CONFIG_PATH.exists() else TEMPLATE_PATH
        if not src.exists():
            if identity:
                raise LoginError("缺少配置模板，未更新账号")
            return {"written": 0, "names": []}
        cfg = json.loads(src.read_text(encoding="utf-8"))
        if identity:
            cookie, uid = identity
            uid = str(uid or '')
            owner = str(cfg.get('archive_owner') or cfg.get('self_uid') or '')
            if not uid.isascii() or not uid.isdecimal() or int(uid) <= 0:
                raise LoginError('未取得可信账号标识，已保留原配置')
            if owner and owner != uid:
                raise LoginError('账号不同，已阻止切换。请使用原账号或独立目录。')
            if migration is None:
                QRLogin.check_archive(cfg)
            else:
                expected, original, deadline = migration
                if owner or time.monotonic() >= deadline or CONFIG_PATH.read_bytes() != original or cfg != json.loads(original):
                    raise LoginError('配置已变化或确认已过期，迁移已停止。')
                if expected != uid:
                    raise LoginError('扫码账号与旧归档指定账号不同，未迁移。')
                backup = CONFIG_PATH.parent / 'data' / 'before-owner-binding.json.bak'
                backup.parent.mkdir(exist_ok=True)
                try:
                    with backup.open('xb') as f:
                        f.write(original)
                        f.flush()
                        os.fsync(f.fileno())
                except FileExistsError:
                    pass
                if backup.read_bytes() != original:
                    raise LoginError('旧配置备份不一致，未覆盖备份，迁移已停止。')
            cfg.update(cookie=cookie, self_uid=uid, archive_owner=uid)
        existing = cfg.get("groups") or []
        has_valid = any(isinstance(g, dict) and str(g.get("id") or "").isdigit()
                        and str(g.get("name") or "").strip() for g in existing)
        if has_valid and only_if_empty and not identity:
            return {"written": 0, "names": []}
        rows = []
        for g in groups:
            if not isinstance(g, dict):
                continue
            gid = str(g.get("id") or "").strip()
            if not gid.isdigit():
                continue
            name = str(g.get("name") or g.get("system_name") or "").strip() or f"群-{gid[-6:]}"
            rows.append({"name": name, "id": gid})
        if identity and has_valid:
            # 校验接口只返回第一页，不能静默扩大接收范围或删除未列出的群。
            rows = existing
        cfg["groups"] = rows
        import tempfile
        with tempfile.NamedTemporaryFile(dir=CONFIG_PATH.parent, mode='w', encoding='utf-8', delete=False, suffix='.tmp') as f:
            tmp = Path(f.name)
        try:
            tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if migration is not None and CONFIG_PATH.read_bytes() != migration[1]:
                raise LoginError('配置已变化，迁移已停止。')
            os.replace(tmp, CONFIG_PATH)
        finally:
            tmp.unlink(missing_ok=True)
        return {"written": 0 if identity and has_valid else len(rows),
                "names": [r.get('name','') for r in rows if isinstance(r,dict)]}

    def cleanup(self) -> None:
        try:
            QR_PATH.unlink(missing_ok=True)
        except OSError:
            pass


def _has_archive():
    import sqlite3
    path = CONFIG_PATH.parent / 'data' / 'weibo_chat.sqlite3'
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    try:
        return bool(db.execute('SELECT 1 FROM messages LIMIT 1').fetchone())
    finally:
        db.close()


def probe() -> dict:
    """匿名链路探测：出码、下载图片、轮询一次；不扫码、不产生登录态。"""
    login = QRLogin()
    try:
        info = login.start()
        check = login._post("/sso/v2/qrcode/check",
                            {"entry": "weibo", "qrid": login.qrid})
        return {"network": "ok", "qrcode": "ok", "png_bytes": info["bytes"],
                "check_retcode": check.get("retcode"),
                "check_msg": check.get("msg")}
    finally:
        login.cleanup()


def main() -> int:
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    cmd = sys.argv[1] if len(sys.argv) > 1 else "help"
    if cmd == "probe":
        print(json.dumps(probe(), ensure_ascii=False, indent=2))
    elif cmd == "verify":
        if not CONFIG_PATH.exists():
            print("config.json 不存在，请先扫码登录。")
            return 1
        cookie = json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("cookie") or ""
        if "SUB=" not in cookie:
            print("config.json 中尚无有效 Cookie，请先扫码登录。")
            return 1
        state = QRLogin.verify_state(cookie)
        print(json.dumps({"state": state["state"], "detail": state["detail"],
                          "groups": len(state.get("groups") or [])}, ensure_ascii=False))
        if state["state"] == "invalid":
            return 1
    elif cmd == "groups":
        if not CONFIG_PATH.exists():
            print("config.json 不存在，请先扫码登录。")
            return 1
        cookie = json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("cookie") or ""
        if "SUB=" not in cookie:
            print("config.json 中尚无有效 Cookie，请先扫码登录。")
            return 1
        state = QRLogin.verify_state(cookie)
        if state["state"] != "valid":
            print("webim 登录态无效或不可判定：", state["detail"])
            return 1
        written = QRLogin.write_groups(state.get("groups") or [], only_if_empty=False)
        print(json.dumps({"written": written["written"], "groups": written["names"]},
                         ensure_ascii=False))
    elif cmd == "login":
        login = QRLogin()
        try:
            info = login.start()
            print(f"二维码已保存：{info['path']}")
            print("请用图片查看器打开，并拿微博 App 的「扫一扫」扫码，在手机上确认。")
            print("二维码约 5 分钟有效；窗口内扫码登录体验更好（双击 launch_web.vbs）。")
            while time.time() < login.deadline:
                result = login.poll_once()
                status = result["status"]
                if status == "confirmed":
                    print("登录成功，凭据已写入 config.json（内容不显示）。")
                    print("webim 登录态校验：", result.get("verify_state"),
                          "|", result.get("verify_detail"))
                    print("已自动写入群配置：", result.get("groups_written"))
                    return 0
                if status == "scanned":
                    print("已扫码，请在手机上点确认登录。")
                elif status in ("expired", "timeout", "unknown"):
                    print("登录未完成：", status, "请重新运行 login。")
                    return 1
                time.sleep(1.5)
            print("二维码已超时，请重新运行 login。")
            return 1
        except LoginError as e:
            print("登录失败：", e)
            return 1
        finally:
            login.cleanup()
    else:
        print("用法：python local_login.py probe | verify | groups | login")
        print("  probe  匿名探测出码/图片/轮询链路（不扫码）")
        print("  verify 用 webim 同域接口校验登录态（valid/invalid/unknown）")
        print("  groups 自动枚举已加入的群，写入 config.json 的 groups")
        print("  login  终端扫码登录（推荐改用桌面窗口内的「本地扫码登录」）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
