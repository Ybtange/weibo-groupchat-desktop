# -*- coding: utf-8 -*-
"""P2 运行时数据面：把既有后端能力接成 Web 视图的交互闭环。

分层与边界：
  · 纯 Python，不 import Qt、不建窗口，可脱离 GUI 单测；
  · config.json 只在**后端进程内**由 collector.load_config 读取，Cookie / SUB /
    请求头一律不进入返回值，前端数据面仍只有本地库投影；
  · 微博联网动作（轮询、发言、出码、扫码状态查询、媒体按需下载）都由本模块发起，
    沿用 collector 的域名白名单、RequestBudget 全局刹车与「发言不重试」铁律；
  · AI 分析调用 models 时改走独立 llm_client 出口，语料只在后端进程内编排，
    每次外发由前端二次确认；截断语料直接拒绝；模型失败不重试；
  · QR 二维码以 data: URI 下发（图片本身不涉及凭据），临时 PNG 用完即删。

「未读」定义：角标是**自上次查看该群以来新入库**的消息数，按 store.read_state
的 rowid 水位计算；首次启动把已有归档视为已读，不把数千条历史刷成角标。
"""
from __future__ import annotations
import permissions

import base64
import secrets
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import agent_bridge
import attachment_library
import collector
import intent as intent_mod
import llm_client
import local_login
import media_kinds
import win_windows
import services
import store
from budget import BUDGET
from paths import AI_STATUS_PATH, CONFIG_PATH, EXPORTS_DIR


def _public_error(e: Exception) -> str:
    """异常文本兜底：绝不回显微博 Cookie / SUB 或模型 api_key。"""
    msg = str(e)
    if re.search(r'(?i)authorization|bearer\s|sk-|cookie|(?:subp?|wbpsess|ssologinstate|api[_-]?key|(?:access_|refresh_)?token|password|secret)[\s\x22\x27]*[:=]|https?://|file:|[a-z]:[\\/]|[\r\n]', msg):
        return f"{type(e).__name__}：错误详情已省略（可能包含敏感信息）"
    if not isinstance(e, (ValueError, collector.CollectorError, llm_client.LLMError, local_login.LoginError)):
        return f"{type(e).__name__}：操作失败，请检查配置或本地文件"
    return f"{type(e).__name__}: {msg[:240]}"


def _reveal_windows(target: Path, root: Path) -> str:
    """Windows 下打开并选中文件，返回实际采用的方式。

    explorer /select,<带空格路径> 在部分 Windows 版本会把整个参数误解析，
    因此优先用 Shell API SHOpenFolderAndSelectItems（不拼命令行、不经过 shell），
    再逐级回退到 explorer 分离参数、直接打开目录，保证「至少打开所在文件夹」。
    """
    try:
        import ctypes
        from ctypes import wintypes
        ole32, shell32 = ctypes.windll.ole32, ctypes.windll.shell32
        shell32.SHParseDisplayName.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p,
                                               ctypes.POINTER(ctypes.c_void_p),
                                               wintypes.ULONG,
                                               ctypes.POINTER(wintypes.ULONG)]
        shell32.SHParseDisplayName.restype = ctypes.c_long
        shell32.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, wintypes.UINT,
                                                       ctypes.c_void_p, wintypes.DWORD]
        shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        init = ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        pidl = ctypes.c_void_p()
        try:
            if (shell32.SHParseDisplayName(str(target), None,
                                           ctypes.byref(pidl), 0, None) == 0
                    and pidl
                    and shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0) == 0):
                return "shell-select"
        finally:
            if pidl:
                ole32.CoTaskMemFree(pidl)
            if init in (0, 1):  # S_OK / S_FALSE 才需要配对释放
                ole32.CoUninitialize()
    except Exception:  # noqa: BLE001 - COM 不可用时走命令行回退
        pass
    try:
        subprocess.Popen(["explorer.exe", "/select,", str(target)], shell=False)
        return "explorer-select"
    except OSError:
        pass
    os.startfile(str(root))  # noqa: S606 - 只打开目录，不执行任何产物
    return "explorer-folder"


def _reveal_export(out: Path) -> dict:
    """导出成功后打开产物所在文件夹；Windows 会选中该文件。

    只打开、绝不执行产物；路径必须落在 EXPORTS_DIR 内且是本次生成的文本文件。
    subprocess 一律 shell=False，不拼接命令字符串，不等待进程结束。
    """
    try:
        target = Path(out).resolve()
        root = Path(EXPORTS_DIR).resolve()
        if target.parent != root or target.suffix.lower() not in (".md", ".txt"):
            return {"revealed": False, "reason": "产物路径不在 exports/ 内，已跳过打开"}
        if not target.is_file():
            return {"revealed": False, "reason": "产物文件不存在，已跳过打开"}
        via = ""
        if os.name == "nt":
            via = _reveal_windows(target, root)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(target)], shell=False)
            via = "open-reveal"
        else:
            subprocess.Popen(["xdg-open", str(root)], shell=False)
            via = "xdg-open"
        return {"revealed": True, "via": via}
    except Exception as e:  # noqa: BLE001 - 打开失败不影响导出本身
        return {"revealed": False, "reason": _public_error(e)}


_UID_TOKEN = re.compile(r"uid[:\s：]*(\d{4,})", re.I)


def _clean_ai_ids(text: str, names: dict[str, str]) -> str:
    """结果兜底：模型若仍吐出 uid: 占位，换成昵称，不改动其它正文。"""
    return _UID_TOKEN.sub(lambda m: names.get(m.group(1)) or "未备注群友",
                          str(text or ""))


DEFAULT_SYSTEM_PROMPT = (
    "你是本地群聊归档分析助手。只依据给定语料作答，使用简体中文；默认含要点概览，"
    "正文按主题分类并在具体话题中列出不同观点及总结；链接与资料、风险项、待核实项以附注标注；"
    "每条结论附 [发送人昵称] 引用锚点；只使用群成员昵称，禁止输出 uid、"
    "用户 ID、mid 或任何数字标识，不得臆造。")


def _daily_report(text, days):
    """只压缩已知日标题下的同日引用，避免误删正文日期或跨日来源。"""
    heading = re.compile(r'^#{1,6}\s+(\d{4}-\d{2}-\d{2})\s*$', re.M)
    if len(days) == 1 and not heading.search(text):
        text = f'## {days[0]}\n\n{text}'
    day = None
    lines = []
    for line in text.splitlines(keepends=True):
        match = heading.fullmatch(line.strip())
        if match:
            day = match[1] if match[1] in days else None
        elif day:
            line = re.sub(r'\[' + re.escape(day) + r'[ \t]+([^\[\]\r\n]+)\](?=[ \t]*【原文[:：]\d+】)', r'[\1]', line)
        lines.append(line)
    return ''.join(lines)


class Runtime:
    """一次客户端会话的后端状态；所有方法返回 JSON-ready 的 dict。"""

    def __init__(self, conn, focus: dict | None = None, *,
                 cfg_loader: Callable[[], dict | None] | None = None,
                 config_path: Path | None = None):
        self._main_conn = conn
        self._local = threading.local()
        self.closing = False
        self.focus = focus or agent_bridge.load_focus()
        self._cfg_loader = cfg_loader or collector.load_config
        self._config_path = config_path or CONFIG_PATH
        self._pause_file = self._config_path.parent / 'data' / 'receive.paused'
        self.receive_mode = 'paused' if self._pause_file.exists() else 'full'
        self._receive_lock = threading.Lock()
        self._observation_lock = threading.Lock()
        self._receipts = {}
        self._checking = set()
        self._matched_mids = {}
        self._receipt_lock = threading.RLock()
        self._avatar_attempts = {}
        self._avatar_lock = threading.Lock()
        self._avatar_batch = {}
        self._idle_groups = ()
        self._avatar_running = False
        self._picked = {}
        self._snapshot_lock = threading.Lock()
        self._snapshot = None
        self._lock = threading.Lock()
        self._ai_lock = threading.RLock()
        self._ai_state: dict = {
            "running": False, "phase": "idle", "started_at": "",
            "finished_at": "", "host": "", "endpoint_path": "", "model": "",
            "timeout_seconds": 0, "chars": 0, "matched": 0,
            "last_error": "", "result_chars": 0,
        }
        self._login: local_login.QRLogin | None = None
        # 首次展示前建立已读基线：历史归档不算未读
        self.baseline_created = store.ensure_read_baseline(conn)

    # ---- AI 分析状态（只读可观测，不含密钥 / 语料正文） --------------
    def _ai_snapshot(self) -> dict:
        with self._ai_lock:
            snap = dict(self._ai_state)
            started = snap.pop("started_ts", None)
        snap["elapsed_seconds"] = (round(time.time() - started, 1)
                                   if snap.get("running") and started
                                   else float(snap.pop("final_elapsed", 0)))
        return snap

    def _set_ai_status(self, **updates) -> dict:
        """更新内存状态并原子写 data/ai_status.json，便于脱离界面确认进度。"""
        with self._ai_lock:
            was_running = bool(self._ai_state.get("running"))
            self._ai_state.update(updates)
            if (was_running and not self._ai_state.get("running")
                    and self._ai_state.get("started_ts")):
                self._ai_state["final_elapsed"] = round(
                    time.time() - self._ai_state["started_ts"], 1)
            snap = self._ai_snapshot()
        try:
            AI_STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = AI_STATUS_PATH.with_name(AI_STATUS_PATH.name + ".tmp")
            tmp.write_text(json.dumps(snap, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
            tmp.replace(AI_STATUS_PATH)
        except OSError:
            pass  # 状态文件不可写不影响分析本身
        return snap

    def ai_status(self) -> dict:
        return {"ok": True, **self._ai_snapshot()}

    def _ai_fail(self, error: str) -> dict:
        self._set_ai_status(running=False, phase="error", last_error=error,
                            finished_at=datetime.now().isoformat(timespec="seconds"))
        return {"ok": False, "error": error}

    # ---- 配置投影 -------------------------------------------------
    @property
    def conn(self):
        return getattr(self._local, 'reader', self._main_conn)

    def _cfg(self) -> dict:
        cfg = self._cfg_loader() or {}
        if cfg.get('archive_owner') and str(cfg['archive_owner']) != str(cfg.get('self_uid')):
            raise ValueError('账号不匹配，已阻止使用当前配置')
        return cfg

    def capabilities(self) -> dict:
        """安全开关的只读投影；不含 cookie 内容、不含任何群凭据。"""
        note = ""
        try:
            cfg = self._cfg()
        except Exception as e:  # noqa: BLE001 - 配置异常不应打断首屏
            cfg, note = {}, _public_error(e)
        safety = permissions.safety_flags(cfg)
        invalid = permissions.invalid_flags(cfg)
        if invalid:
            note = '配置格式错误，相关权限未启用：' + '、'.join(invalid)
        model = permissions.section(cfg, 'llm')
        groups = [{"id": str(g.get("id") or ""), "name": str(g.get("name") or "")}
                  for g in (cfg.get("groups") or []) if isinstance(g, dict)]
        try:
            budget = BUDGET.status()
        except Exception:  # noqa: BLE001
            budget = {}
        return {
            "has_cookie": bool(str(cfg.get("cookie") or "").strip()),
            **safety,
            "poll_seconds": collector.poll_interval(cfg),
            "receive_mode": self.receive_mode,
            "timer_active": getattr(self, 'timer_active', None),
            "configured_groups": groups,
            "media_upload_configured": bool(str(cfg.get("media_upload_url") or "").strip()),
            "budget": budget,
            # P6：模型能力的布尔投影，api_key 绝不进入前端数据面
            "llm_enabled": permissions.enabled(model, 'enabled'),
            "llm_model": str(model.get('model') or ''),
            "llm_configured": llm_client.is_configured(cfg),
            "note": note,
        }

    # ---- 未读 -----------------------------------------------------
    def unread(self) -> dict:
        return {"unread": store.unread_map(self.conn)}

    def mark_read(self, group: str | None = None, through_mid=None) -> dict:
        water = store.mark_read(self.conn, group, through_mid=through_mid)
        return {"marked": water, "unread": store.unread_map(self.conn)}

    # ---- 自动接收 -------------------------------------------------
    def _observe_read(self, gid, value):
        with self._observation_lock:
            self._write_observation(gid, value)

    def _write_observation(self, gid, value):
        # 每群最多 480 次且整文件上限 512 KB，仅供本地对照，不回传正文或身份凭据。
        path = self._pause_file.with_name('read_observations.json')
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
            if not isinstance(data, dict):
                return
            history = data.get(gid, [])
            if not isinstance(history, list):
                return
            state = store.get_sync_state(self.conn, gid) or {}
            data[gid] = history[-479:] + [{'at': datetime.now().isoformat(timespec='seconds'),
                'last_read_mid': value, 'newest_mid': state.get('newest_mid'),
                'gap_status': state.get('gap_status'),
                'local_read': (store.read_state_of(self.conn, gid) or {}).get('last_rowid')}]
            # 同时收缩旧群，避免非活跃群挤掉当前群的最新观测。按实际字节计算。
            data = {k: v[-480:] for k, v in data.items() if isinstance(v, list) and v}
            while True:
                blob = json.dumps(data, separators=(',', ':')).encode('utf-8')
                if len(blob) <= 512 * 1024:
                    break
                if any(len(v) > 1 for v in data.values()):
                    data = {k: v[len(v)//2:] for k, v in data.items()}
                elif len(data) > 1:
                    others = [k for k in data if k != gid]
                    for k in others[:(len(others)+1)//2]:
                        del data[k]
                else:
                    return
            tmp = path.with_suffix('.tmp')
            tmp.write_bytes(blob)
            tmp.replace(path)
        except (OSError, ValueError):
            pass

    def set_receive_mode(self, mode, confirmed=False):
        if mode not in ('paused', 'full'):
            return {'ok': False, 'error': '接收模式无效'}
        if mode == 'full' and confirmed is not True:
            return {'ok': False, 'error': '全文接收须先确认可能影响其他设备'}
        try:
            if mode == 'paused':
                self._pause_file.parent.mkdir(parents=True, exist_ok=True)
                self._pause_file.write_text('paused', encoding='ascii')
            elif self._pause_file.exists():
                self._pause_file.unlink()
        except OSError:
            return {'ok': False, 'error': '无法保存接收模式'}
        self.receive_mode = mode
        return {'ok': True, 'capabilities': self.capabilities()}

    def poll(self, group: str | None = None, *, timer=False) -> dict:
        if not self._receive_lock.acquire(blocking=False):
            return {'ok': False, 'error': '已有同步进行中', 'results': []}
        try:
            result = self._poll(group, timer, self.receive_mode)
            if group is None:
                result['receipts'] = self._settle_receipts()
            return result
        finally:
            self._receive_lock.release()

    def _poll(self, group, timer, mode):
        """逐群近实时拉取；按全局预算与冷却刹车，失败即停不重试。

        定时轮询汇总新增消息发言人；头像在消息结果推送后处理。
        """
        try:
            cfg = self._cfg()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": _public_error(e), "results": [],
                    "unread": store.unread_map(self.conn)}
        flags = permissions.safety_flags(cfg)
        if not flags['allow_realtime_poll']:
            return {"ok": False, "error": "实时同步未启用（safety.allow_realtime_poll=false）",
                    "results": [], "unread": store.unread_map(self.conn)}
        groups = [g for g in (cfg.get("groups") or [])
                  if isinstance(g, dict) and str(g.get("id") or "").strip().isdigit()]
        if group:
            groups = [g for g in groups if str(g['id']) == str(group)]
            if not groups:
                return {'ok': False, 'results': [], 'error': '该群不在接收列表'}
        if mode == 'paused' or mode != self.receive_mode or (timer and not flags['auto_receive_on_start']):
            return {'ok': False, 'error': '已暂停接收', 'results': []}
        results: list[dict] = []
        if mode != 'full':
            return {'ok': False, 'error': '接收模式无效', 'results': []}
        cfg = dict(cfg, _detail_allowed=lambda: not self.closing and self.receive_mode == 'full')
        if timer:
            cfg['_poll_speakers'] = {}
            cfg['_system_senders'] = store.system_senders(self.focus)
        for g in groups:
            if self.closing or self.receive_mode != 'full':
                break
            name = str(g.get("name") or g.get("id"))
            try:
                r = collector.poll_once(self.conn, cfg, g)
                if r.get('observed_read_mid') is not None:
                    self._observe_read(str(g['id']), r['observed_read_mid'])
                results.append({"group": name, "group_id": str(g['id']), "ok": True,
                                "gap_status": r.get('gap_status'), 'arrivals':r.get('arrivals',r.get('new',0)),
                                "new": int(r.get("new", 0)),
                                "fetched": int(r.get("fetched", 0)),
                                "pages": int(r.get("pages", 0))})
            except collector.CooldownRequired as e:
                results.append({"group": name, "ok": False,
                                "reason": "cooldown", "error": _public_error(e)})
                break  # 账号级冷却：立即停止本轮，不继续打其它群
            except Exception as e:  # noqa: BLE001
                results.append({"group": name, "ok": False,
                                "reason": type(e).__name__, "error": _public_error(e)})
        if timer and self.receive_mode == 'full' and not any(r.get('reason') == 'cooldown' for r in results):
            with self._avatar_lock:
                self._avatar_batch.update(cfg['_poll_speakers'])
                idle = (not group and len(results) == len(groups) and all(
                    r.get('ok') and not r.get('new') and r.get('gap_status') not in ('pending','unverified')
                    for r in results))
                self._idle_groups = tuple(str(g['id']) for g in groups) if idle else ()
        successes = sum(bool(r.get('ok')) for r in results)
        state = 'failed' if not successes else 'partial' if successes < len(groups) else 'complete'
        return {"ok": bool(successes), "results": results, 'sync_status': state,
                'error': '' if successes else next((x.get('error') for x in results if x.get('error')), '没有可同步的群'),
                "new_total": sum(r.get("new", 0) for r in results if r.get("ok")),
                "at": datetime.now().isoformat(timespec="seconds"),
                "unread": store.unread_map(self.conn)}

    # ---- 微博头像 -------------------------------------------------
    def finish_poll_avatars(self, refreshed):
        """只消费定时轮询提供的发言人；与消息拉取分开串行执行。"""
        with self._avatar_lock:
            if self._avatar_running or not (self._avatar_batch or self._idle_groups):
                return
            self._avatar_running = True
        def allowed():
            status = BUDGET.status()
            return (not self.closing and self.receive_mode == 'full' and not status['cooldown_left']
                    and status['remaining'] >= 32)
        while True:
            with self._avatar_lock:
                if not (self._avatar_batch or self._idle_groups):
                    self._avatar_running = False
                    return
                batch, self._avatar_batch = self._avatar_batch, {}
                idle, self._idle_groups = self._idle_groups, ()
            try:
                cfg = self._cfg()
                safety = permissions.safety_flags(cfg)
                if not (allowed() and cfg.get('cookie') and safety.get('allow_realtime_poll')
                        and safety.get('auto_receive_on_start')):
                    continue
                groups = {str(g['id']) for g in cfg.get('groups',[]) if isinstance(g,dict) and 'id' in g}
                speakers = {u:g for u,g in batch.items() if g in groups}
                if idle and not batch:
                    recent = store.recent_speakers(self.conn, groups.intersection(idle), store.system_senders(self.focus))
                    keys = store.avatar_keys(self.conn)
                    now = time.monotonic()
                    for uid, gid in recent.items():
                        if collector.avatar_ready(uid, keys.get(uid)):
                            continue
                        if uid in self._avatar_attempts and now - self._avatar_attempts[uid] < 3600:
                            continue
                        speakers[uid] = gid
                        break
                if not speakers:
                    continue
                result = collector.sync_avatars(self.conn, cfg, speakers=speakers,
                                                attempts=self._avatar_attempts, allowed=allowed)
                if result['downloaded'] or result['cached']:
                    refreshed()
            except Exception as exc:
                self._avatar_error = type(exc).__name__

    # ---- 发言与附件 -----------------------------------------------
    def sync_faces(self):
        import re, chat_faces
        from collections import Counter
        if self.receive_mode != 'full' or BUDGET.status()['remaining'] < 42:
            return {'faces': chat_faces.cached()}
        tokens = Counter(t for row in self.conn.execute('SELECT content FROM messages WHERE '+store.CHAT_VISIBLE+' ORDER BY ts DESC LIMIT 1500')
                         for t in re.findall(r'\[[^\[\]\s]{1,16}\]', row[0] or ''))
        return {'faces':chat_faces.sync(self._cfg(),[k for k,n in tokens.most_common(80)], allowed=lambda: not self.closing and self.receive_mode=='full')}

    def pick_picture(self, group):
        from PySide6.QtWidgets import QFileDialog, QApplication
        if not group or not group.isdecimal():
            return {'ok':False,'error':'请先选择群聊'}
        name, _ = QFileDialog.getOpenFileName(QApplication.activeWindow(),'选择图片（不超过 5 MB）','','图片 (*.jpg *.jpeg *.png *.gif *.webp *.bmp)')
        if not name:
            return {'ok':True}
        path = Path(name).resolve()
        ok, reason = attachment_library.validate(path)
        if not ok:
            return {'ok':False,'error':reason}
        from PySide6.QtGui import QImageReader
        from PySide6.QtCore import QBuffer, QIODevice, Qt, QSize
        stamp = path.stat()
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        size = reader.size()
        if size.isEmpty() or size.width()*size.height()>25000000 or bytes(reader.format()) not in (b'jpeg',b'png',b'webp',b'gif',b'bmp'):
            return {'ok':False,'error':'图片格式异常或超过 2500 万像素'}
        if max(size.width(),size.height())>960:
            reader.setScaledSize(size.scaled(QSize(960,960),Qt.KeepAspectRatio))
        image = reader.read()
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        if image.isNull() or not image.save(buf,'JPEG',82):
            return {'ok':False,'error':'无法读取图片，请重新选择'}
        token = secrets.token_urlsafe(24)
        self._picked[group] = (token,path,stamp.st_size,stamp.st_mtime_ns)
        return {'ok':True,'item':{'path':token,'name':path.name,'size':stamp.st_size,
            'width':size.width(),'height':size.height(),
            'preview':'data:image/jpeg;base64,'+bytes(buf.data().toBase64()).decode('ascii')}}

    def attachments(self, *, kind: str = "image") -> dict:
        """兼容旧版素材索引；Qt 按实际文件上传，不凭相同文件名复用其他图片。"""
        folder = attachment_library.ensure_library()
        items = attachment_library.scan(folder, store.media_fids(self.conn), kind=kind)
        cap = self.capabilities()
        return {"folder": str(folder), "hint": attachment_library.format_hint(),
                "upload_configured": cap["media_upload_configured"],
                "items": [{"name": i["name"], "size": i["size"],
                           "suffix": i["suffix"], "sticker": i["sticker"],
                           "fid": i["fid"], "sendable": bool(i["fid"]),
                           "path": str(i["path"])} for i in items]}

    def send(self, group: str, text: str = "", *, fids: list[str] | None = None,
             attachment_path: str | None = None) -> dict:
        """人工逐条触发的发言；单次请求、绝不重试、不做本地回显。

        Agent 不代发：只有前端用户点「发送」才会调用本方法。
        """
        cap = self.capabilities()
        if cap["no_message_sending"]:
            return {"ok": False, "error": "安全开关 no_message_sending=true，本客户端不允许发言。"}
        if not cap["allow_message_sending"]:
            return {"ok": False,
                    "error": "群内发言未启用（safety.allow_message_sending=false）；"
                             "需本人确认风险后在 config.json 开启。"}
        try:
            cfg = self._cfg()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": _public_error(e)}
        target = next((g for g in (cfg.get("groups") or [])
                       if isinstance(g, dict) and
                       str(g.get('id') or '') == group and group.isdecimal()), None)
        if not target:
            return {"ok": False, "error": "当前群不在 config.json 的 groups 中，未发送。"}
        media = [str(f).strip() for f in (fids or []) if str(f).strip()]
        if attachment_path:
            try:
                if not cap['has_cookie'] or media or len(text.strip()) > int(cfg.get('max_message_length',2000)):
                    return {'ok':False, 'error':'请检查登录状态、文字长度和附件数量，未上传'}
                chosen = self._picked.get(group)
                if chosen and chosen[0] == attachment_path:
                    _, path, size, stamp = chosen
                    if (path.stat().st_size,path.stat().st_mtime_ns) != (size,stamp):
                        return {'ok':False,'error':'图片已变更，请重新选择'}
                else:
                    path = Path(attachment_path).resolve()
                    if path.parent != attachment_library.LIBRARY_DIR.resolve():
                        return {'ok':False,'error':'请重新选择本群图片'}
                # 未抓包校准 media_upload_url 时由 collector.upload_media 明确拒绝，
                # 绝不猜测内部上传端点或覆盖用户自定义的发送参数。
                media.append(collector.upload_media(cfg, path))
                if getattr(self, 'send_progress', None):
                    self.send_progress(group)
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": _public_error(e)}
        try:
            baseline = self.conn.execute('SELECT COALESCE(MAX(rowid),0) FROM messages').fetchone()[0]
            started = int(time.time())
            r = collector.send_message(cfg, target, text, fids=media)
            ticket = secrets.token_urlsafe(24)
            with self._receipt_lock:
                self._receipts[ticket] = (group, text.strip(), sorted(media), baseline, started,
                                          str(r.get('mid') or ''), str(cfg.get('self_uid') or ''))
            return {"ok": True, "group": target.get("name"), 'ticket': ticket,
                    "length": r.get("length"), "media_count": r.get("media_count"),
                    "retried": r.get("retried"), "code": r.get("code"),
                    "audit_failed": bool(r.get('audit_failed')),
                    "verdict": r.get("verdict"), "note": r.get("note")}
        except Exception as e:  # noqa: BLE001 - 结果未知时绝不重发
            return {"ok": False, "error": _public_error(e),
                    'verdict': 'rejected' if isinstance(e, collector.SendRejected) else 'unknown',
                    "note": "发送结果未知时禁止重试，请到官方客户端核对。"}

    def verify_sent(self, group: str, text: str = '', *, ticket='') -> dict:
        """一次性回执，仅检查发送后新入库的同群记录。

        绝不重发、绝不本地回显；沿用 poll 的域名白名单、请求预算与冷却刹车。
        旧流程只提示「已发出，下一轮同步后可见」，用户要等最多 60 秒且状态栏
        会被轮询覆盖，无法判断消息究竟有没有发出去。
        """
        out = {'ok': True, 'confirmed': False, 'new': 0, 'note':'核对未完成，切勿重复发送'}
        with self._receipt_lock:
            receipt = self._receipts.get(ticket)
            if not receipt or receipt[0] != group or ticket in self._checking:
                return out
            if time.time() - receipt[4] > 300:
                self._receipts.pop(ticket, None)
                return out
            self._checking.add(ticket)
        try:
            if self.receive_mode != 'full':
                out['note'] = '暂停接收，未拉取核对，请勿重复发送'
                return out
            result = self.poll(group)
            out['new'] = result.get('new_total',0)
            if self._match_receipt(receipt):
                with self._receipt_lock:
                    self._receipts.pop(ticket,None)
                out.update(confirmed=True,note='已确认消息回流')
            else:
                out['note'] = '待后续同步核实，请勿重复发送'
            return out
        finally:
            with self._receipt_lock:
                self._checking.discard(ticket)

    def pending_receipts(self):
        with self._receipt_lock:
            now = time.time()
            for ticket, row in list(self._receipts.items()):
                if now - row[4] > 300 and ticket not in self._checking:
                    self._receipts.pop(ticket, None)
            return bool(self._receipts)

    def _settle_receipts(self):
        updates = []
        with self._receipt_lock:
            for ticket, receipt in list(self._receipts.items()):
                if ticket in self._checking:
                    continue
                expired = time.time() - receipt[4] > 300
                if expired or self._match_receipt(receipt):
                    self._receipts.pop(ticket)
                    updates.append(dict(ticket=ticket, group=receipt[0], confirmed=not expired))
        return updates

    def _match_receipt(self, receipt):
        gid, needle, media, baseline, started, mid, uid = receipt
        try:
            rows = self.conn.execute('SELECT mid,from_uid,content,media FROM messages '
                'WHERE group_id=? AND rowid>? AND ts BETWEEN ? AND ?',
                (gid, baseline, started, started + 300))
            matches = []
            for row in rows:
                if uid and uid != str(row['from_uid']):
                    continue
                if mid:
                    if mid.isdecimal() and mid != '0' and str(row['mid']) == mid:
                        matches.append(str(row['mid']))
                elif uid.isdecimal() and uid != '0' and (not needle or row['content'] == needle):
                    attachments = sorted(str(m['fid']) for m in json.loads(row['media']) if m.get('fid'))
                    if attachments == media and (needle or media):
                        matches.append(str(row['mid']))
            if len(matches) != 1:
                return False
            with self._receipt_lock:
                now = time.time()
                self._matched_mids = {k:v for k,v in self._matched_mids.items() if v > now}
                key = (gid, matches[0])
                if key in self._matched_mids or now > started + 300:
                    return False
                self._matched_mids[key] = now + 300
                return True
        except (ValueError, TypeError, AttributeError):
            return False

    # ---- 导出上下文包 ---------------------------------------------
    def export(self, *, group: str | None = None, sections: list[str] | None = None,
               date_from: str | None = None, date_to: str | None = None,
               days: int = 1, keywords: list[str] | None = None,
               keyword_mode: str = "any", content_mode: str = "own",
               extra: str = "") -> dict:
        """复用 ExportService 与 agent_bridge，产物只写本地 exports/。"""
        secs = [str(s) for s in (sections or [])
                if str(s).strip()] or list((self.focus.get("output") or {}).get("sections") or [])
        try:
            svc = services.ExportService(self.conn, self.focus)
            ctx, md = svc.build(sections=secs, day_start=4, group=group or None,
                                date_from=date_from or None, date_to=date_to or None,
                                days=int(days), keywords=keywords or [],
                                keyword_mode=keyword_mode,
                                content_mode=content_mode, extra=extra or "")
            EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
            name = "context_web_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".md"
            out = EXPORTS_DIR / name
            out.write_text(md, encoding="utf-8")
            reveal = _reveal_export(out)
            return {"ok": True, "path": str(out), "name": name,
                    "bytes": out.stat().st_size,
                    "revealed": reveal.get("revealed"),
                    "reveal_error": reveal.get("reason"),
                    "matched": ctx.get("matched"), "matched_total": ctx.get("matched_total"),
                    "truncated": bool(ctx.get("truncated")), "limit": ctx.get("limit"),
                    "date_from": ctx.get("date_from"), "date_to": ctx.get("date_to"),
                    "sections": secs,
                    "note": "上下文包仅落本机；请对 WorkBuddy 说「总结群聊」读取。"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": _public_error(e)}

    # ---- P6：模型配置接口 + 端内 AI 分析 ----------------------------
    def model_config(self) -> dict:
        """只下发可回显投影；api_key 以 has_api_key 布尔代替。"""
        try:
            return {"ok": True, "config": llm_client.projection(self._cfg())}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": _public_error(e)}

    def model_save(self, p: dict) -> dict:
        with self._lock:
            return self._save_model(p)

    def _save_model(self, p: dict) -> dict:
        """把模型设置单向写入本机 config.json；不回显密钥，保存后仍需逐次确认。"""
        base_url = str(p.get("base_url") or "").strip()
        model = str(p.get("model") or "").strip()
        key = str(p.get("api_key") or "").strip()
        if not base_url or not model:
            return {"ok": False, "error": "接口地址与模型名称不能为空"}
        try:
            cfg = self._cfg()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": _public_error(e)}
        if not isinstance(cfg, dict) or not cfg:
            return {"ok": False, "error": "config.json 不可读，未写入设置"}
        llm = dict(cfg.get('llm') or {})
        try:
            previous = llm.get('key_host') or urlparse(llm.get('base_url') or '').hostname
            host = urlparse(base_url).hostname
        except ValueError:
            return {'ok': False, 'error': '接口地址格式无效'}
        if not key and (not llm.get('api_key') or host != previous):
            return {'ok': False, 'error': '首次设置或更换接口域名时必须重新输入对应密钥'}
        llm['key_host'] = host
        llm["enabled"] = True
        llm["base_url"] = base_url
        llm["model"] = model
        if key:
            llm["api_key"] = key
        try:
            llm["timeout_seconds"] = min(180, max(10, int(p.get("timeout_seconds") or 60)))
        except (TypeError, ValueError):
            llm["timeout_seconds"] = 60
        try:
            llm_client.checked_endpoint(llm)   # 未落盘先校验，拒绝非法/内网端点
        except llm_client.LLMError as e:
            return {"ok": False, "error": _public_error(e)}
        cfg["llm"] = llm
        tmp = None
        try:
            tmp = self._config_path.with_name(self._config_path.name + ".tmp")
            tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
            tmp.replace(self._config_path)
        except OSError as e:
            if tmp:
                tmp.unlink(missing_ok=True)   # 临时文件含凭据，失败即清
            return {"ok": False, "error": f"配置写入失败：{type(e).__name__}"}
        ep = llm_client.endpoint_view(llm)
        return {"ok": True, "config": llm_client.projection(cfg),
                "resolved_endpoint": (ep["host"] + ep["endpoint_path"]) if ep["host"] else "",
                "endpoint_auto": ep["auto_completed"]}

    def _build_corpus(self, p: dict) -> tuple[dict, str, list[str], list[str]]:
        """复用既有 ExportService 造语料；返回 (ctx, md, 主章节, 附注)。"""
        ai = self.focus.get("ai") or {}
        secs = [str(s) for s in (p.get("sections") or []) if str(s).strip()] \
            or list(ai.get("sections") or [])
        appendix = [str(s) for s in (p.get("appendix") or []) if str(s).strip()] \
            or list(ai.get("appendix_sections") or [])
        extra = "附注标注（有内容才输出）：" + "、".join(appendix)
        instruction = str(p.get("instruction") or "").strip()[:500]
        if instruction:
            extra += "\n补充命令：" + instruction
        svc = services.ExportService(self.conn, self.focus)
        ctx, md = svc.build(sections=secs, day_start=4, group=p.get("group") or None,
                            date_from=p.get("date_from") or None,
                            date_to=p.get("date_to") or None,
                            days=int(p.get("days") or 1),
                            keywords=p.get("keywords") or [],
                            keyword_mode=str(p.get("keyword_mode") or "any"),
                            content_mode=str(p.get("content_mode") or "own"),
                            extra=extra)
        import quote_parser
        from collections import Counter
        if ctx['content_mode'] not in ('own','full'):
            raise ValueError('无效的引用口径')
        for row in ctx['messages']:
            if ctx['content_mode']=='own' and quote_parser.DIVIDER in row['display_content']:
                raise ValueError('检测到无法确认的引用分隔线，已停止外发。请缩小范围或核对含引用预览。')
            name = str(row.get('display_user') or '').strip()
            if not name or name.isdecimal() or name.lower().startswith('uid:'):
                row['display_user'] = '未备注群友'
        ctx['stats']['top_users'] = Counter(r['display_user'] for r in ctx['messages']).most_common(8)
        md = agent_bridge.context_to_markdown(ctx, external=True) + '\n## 本次附加要求\n\n' + extra + '\n'
        md = re.sub(r'(?i)\b(?:uid|mid)\s*[:：=]\s*`?\d+`?', '（已隐藏标识）', md)
        md = re.sub(r'(?i)https?://(?:[\w-]+\.)*(?:sinaimg\.cn|sinajs\.cn|upload\.api\.weibo\.com)/[^\s<>]+', '（媒体地址已省略）', md)
        return ctx, md, secs, appendix

    @staticmethod
    def _preview(ctx: dict, md: str, secs: list[str],
                 appendix: list[str]) -> dict:
        return {"ok": True, "group": ctx["group"],
                "date_from": ctx["date_from"], "date_to": ctx["date_to"],
                "time_range": ctx.get('time_range'),
                "matched": ctx["matched"], "matched_total": ctx["matched_total"],
                "truncated": bool(ctx["truncated"]), "limit": ctx["limit"],
                "chars": len(md), "content_mode": ctx.get("content_mode", "own"),
                "sections": secs, "appendix": appendix}

    def analyze_preview(self, p: dict) -> dict:
        """本地读库造语料并回报规模，供每次外发前的二次确认；不联网。"""
        with self._snapshot_lock:
            self._snapshot = None
        try:
            if not p.get('group'):
                return {'ok':False, 'error':'请先选择一个群聊'}
            gid = store.resolve_group(self.conn, p['group'])
            ctx, md, secs, appendix = self._build_corpus(p)
            out = self._preview(ctx, md, secs, appendix)
            cfg = self._cfg()
            llm = llm_client.config_of(cfg)
            prompt = str((self.focus.get('ai') or {}).get('system_prompt') or DEFAULT_SYSTEM_PROMPT)
            # 兼容本地已有的旧版提示，不改写用户的配置文件。
            prompt = prompt.replace('[日期 发送人昵称]', '[发送人昵称]').replace('[日期 发送人]', '[发送人昵称]')
            prompt += ('\n按消息记录中的统计日升序分段，每个有消息的日期只在段首独占一行写一次 ## YYYY-MM-DD，单日也要写。'
                       '各日独立按要求总结，内部小标题用三级标题；要求一段话时每天只写一段。'
                       '每条结论后按 [发送人昵称]【原文:序号】 引用，每个引用只写昵称和定位标记，不重复日期。'
                       '只引用该日实际对应的临时序号，不得编造。此定位标记是数字标识禁令的唯一例外。')
            if out['truncated'] or len(md) + len(prompt) > llm['max_input_chars']:
                return dict(out, ok=False, error=f"命中 {out['matched_total']} 条，超过条数或字符上限，已拒绝分析，请缩小范围")
            if not out['matched']:
                return {'ok':False, 'error':'当前范围没有可分析的消息'}
            ep = llm_client.endpoint_view(llm)
            token = secrets.token_urlsafe(32)
            out.update(endpoint=ep['host'] + ep['endpoint_path'], endpoint_auto=ep['auto_completed'],
                       model=llm['model'], snapshot_id=token, group_id=gid)
            with self._snapshot_lock:
                local_refs = [str(row['mid']) for row in ctx['messages']]
                self._snapshot = (token, time.monotonic()+300, self._binding(cfg), dict(out, local_refs=local_refs, report_days=[d for d, _ in ctx['stats']['by_date']]), md, prompt)
            return out
        except Exception as e:
            return {'ok':False, 'error':_public_error(e)}

    @staticmethod
    def _binding(cfg):
        payload = json.dumps([llm_client.config_of(cfg), cfg.get('cookie'), cfg.get('safety'),
                              cfg.get('self_uid'), cfg.get('archive_owner'), cfg.get('groups')], sort_keys=True)
        return hashlib.sha256(payload.encode()).digest()

    def snapshot_text(self, token):
        with self._snapshot_lock:
            snap = self._snapshot
            if not snap or token != snap[0]:
                return {'ok':False,'error':'快照失效，请重新分析'}
            if time.monotonic() >= snap[1] or self._binding(self._cfg()) != snap[2]:
                self._snapshot = None
                return {'ok':False,'error':'快照失效，请重新分析'}
            return {'ok':True,'system':snap[5],'corpus':snap[4]}

    def cancel_preview(self, token):
        with self._snapshot_lock:
            if self._snapshot and self._snapshot[0] == token:
                self._snapshot = None
        return {'ok': True}

    def ai_analyze(self, p: dict) -> dict:
        """按已确认的分析快照调用模型；本机界面可预览，失败不重试。

        分析全过程写入 data/ai_status.json：preparing → requesting → done / error，
        只记录阶段、耗时、目标端点与错误摘要，绝不落密钥或语料正文。
        """
        cap = self.capabilities()
        try:
            llm = llm_client.config_of(self._cfg())
            ep = llm_client.endpoint_view(llm)
        except Exception as e:  # noqa: BLE001
            return self._ai_fail(_public_error(e))
        self._set_ai_status(
            running=True, phase="preparing",
            started_at=datetime.now().isoformat(timespec="seconds"),
            started_ts=time.time(), final_elapsed=0, finished_at="", last_error="", result_chars=0,
            host=ep["host"], endpoint_path=ep["endpoint_path"],
            model=cap["llm_model"] or llm["model"],
            timeout_seconds=llm["timeout_seconds"], chars=0, matched=0)
        if not (cap["llm_enabled"] and cap["llm_configured"]):
            return self._ai_fail("请先在「模型设置」中填写接口地址、模型名称与 API 密钥")
        with self._snapshot_lock:
            snapshot, self._snapshot = self._snapshot, None
        if (not snapshot or p.get('confirmed') is not True or p.get('snapshot_id') != snapshot[0]
                or time.monotonic() >= snapshot[1]):
            return self._ai_fail('确认缺失、已使用或已过期，请重新预览')
        _, _, binding, ctx, md, prompt = snapshot
        secs = ctx['sections']
        try:
            cfg = self._cfg()
            if self._binding(cfg) != binding or not permissions.enabled(permissions.section(cfg, 'llm'), 'enabled') or not llm_client.is_configured(cfg):
                return self._ai_fail('模型、账号或权限发生变化，请重新确认')
            self._set_ai_status(phase='requesting', chars=len(md), matched=ctx['matched'])
            text = llm_client.chat(cfg, [
                {"role": "system", "content": prompt},
                {"role": "user", "content": md},
            ])
            text = _clean_ai_ids(text, agent_bridge.display_name_map(self.conn, ctx['group_id']))
            text = _daily_report(text, ctx['report_days'])
        except Exception as e:  # noqa: BLE001
            return self._ai_fail(_public_error(e))
        self._set_ai_status(running=False, phase="done", last_error="",
                            result_chars=len(text),
                            finished_at=datetime.now().isoformat(timespec="seconds"))
        refs = ctx['local_refs']
        cited = {n:refs[int(n)-1] for n in re.findall(r'【原文[:：]([1-9][0-9]{0,4})】',text) if int(n)<=len(refs)}
        return {'ok': True, 'text': text, 'group_id': ctx['group_id'], 'citations':cited,
                'model': ctx['model'], 'matched': ctx['matched'],
                "chars": len(md), "date_from": ctx["date_from"],
                "date_to": ctx["date_to"], "time_range": ctx.get('time_range'), "sections": secs,
                "truncated": False}

    def save_result(self, text: str) -> dict:
        """分析结果显式保存到本机 exports/；默认不自动落盘。"""
        try:
            EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
            name = "ai_analysis_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".md"
            out = EXPORTS_DIR / name
            out.write_text("# AI 分析结果\n\n" + str(text or "")[:100000] + "\n",
                           encoding="utf-8")
            reveal = _reveal_export(out)
            return {"ok": True, "name": name, "path": str(out),
                    "bytes": out.stat().st_size,
                    "revealed": reveal.get("revealed"),
                    "reveal_error": reveal.get("reason")}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": _public_error(e)}

    # ---- P6：按需媒体与可点击链接 ---------------------------------
    def read_post(self, url, public=False, *, native=False):
        from weibo_reader import Reader
        try:
            return Reader({} if public else self._cfg(), native=native).read(url)
        except (ValueError, collector.CooldownRequired) as e:
            return {'ok':False,'error':_public_error(e)}
        except Exception:
            return {'ok':False,'error':'正文或配图格式无法识别，请打开原帖查看'}

    def fetch_media(self, fid: Any) -> dict:
        """人工点击才下载；沿用固定素材域白名单、最小 Cookie 与账号级预算。"""
        key = str(fid or "").strip()
        if not key:
            return {"ok": False, "error": "媒体 fid 为空"}
        try:
            cfg = self._cfg()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": _public_error(e)}
        if not str(cfg.get("cookie") or "").strip():
            return {"ok": False, "error": "尚未登录，无法拉取媒体；请先本地扫码登录"}
        try:
            info = collector.download_media(cfg, key)
        except Exception as e:  # noqa: BLE001 - 失败不重试
            return {"ok": False, "error": _public_error(e)}
        view = media_kinds.classify(key)
        return {"ok": True, "fid": key, "cached": bool(info.get("cached")),
                "bytes": int(info.get("bytes") or 0),
                "category": str(info.get("category") or view["category"]),
                "name": str(info.get("name") or view["name"]),
                "ext": str(info.get("ext") or view["ext"]),
                "mime": str(info.get("mime") or view["mime"]),
                "uri": view.get("uri"), "key": view.get("key")}

    def open_media(self, key: str) -> dict:
        """已缓存附件交系统默认程序打开；路径白名单校验，不发起网络请求。"""
        p = media_kinds.cached_path(key)
        if p is None:
            return {"ok": False, "error": "本地缓存文件不存在或文件名非法"}
        try:
            win_windows.open_default(str(p))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": _public_error(e)}
        return {"ok": True, "opened": True, "name": p.name}

    def open_link(self, url: str) -> dict:
        """只放行 http/https 公网地址，交系统默认浏览器；禁止 WebView 内导航。"""
        u = str(url or "").strip()
        try:
            p = urlparse(u)
            host, port = (p.hostname or '').lower(), p.port
        except ValueError:
            return {'ok': False, 'error': '链接地址或端口无效'}
        if p.scheme.lower() not in ("http", "https") or not host:
            return {"ok": False, "error": "只允许 http/https 链接"}
        if '@' in p.netloc or port not in (None, 80, 443):
            return {"ok": False, "error": "链接含 userinfo 或非常规端口，已拒绝打开"}
        if llm_client.is_private_host(host):
            return {"ok": False, "error": "回环 / 内网链接已拒绝打开"}
        try:
            win_windows.open_default(u)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": _public_error(e)}
        return {"ok": True, "opened": True, "host": host}

    # ---- 本地扫码登录 ---------------------------------------------
    def login_start(self, expected_owner=None) -> dict:
        with self._lock:
            self._cleanup_login()
            try:
                self._login = local_login.QRLogin(timeout=300)
                try:
                    self._login.prepare_archive(expected_owner)
                except local_login.LegacyArchive:
                    self._cleanup_login()
                    return {'ok': True, 'migration_required': True}
                info = self._login.start()
                png = info.get("png") or b""
                return {"ok": True,
                        "uri": "data:image/png;base64," + base64.b64encode(png).decode("ascii"),
                        "bytes": len(png),
                        "hint": "用微博 App「扫一扫」扫码并在手机上确认；二维码约 5 分钟有效。"}
            except Exception as e:  # noqa: BLE001
                self._cleanup_login()
                return {"ok": False, "error": _public_error(e)}

    def login_check(self) -> dict:
        with self._lock:
            if not self._login:
                return {"ok": False, "error": "扫码会话未开始或已结束"}
            try:
                r = self._login.poll_once()
                status = str(r.get("status") or "unknown")
                out = {"ok": True, "status": status}
                if status == 'confirmed' and not r.get('verified'):
                    self._cleanup_login()
                    return {'ok':False,'error':'登录未通过验证，请重新扫码'}
                if status == "confirmed":
                    out.update(verified=bool(r.get("verified")),
                               verify_state=r.get("verify_state"),
                               groups_written=r.get("groups_written"),
                               groups=r.get("groups"))
                elif status in ("unknown", "expired"):
                    out["detail"] = str(r.get("msg") or r.get("retcode") or "")
                if status in ("confirmed", "expired", "unknown"):
                    self._cleanup_login()
                return out
            except Exception as e:  # noqa: BLE001
                self._cleanup_login()
                return {"ok": False, "error": _public_error(e)}

    def login_cancel(self) -> dict:
        with self._lock:
            self._cleanup_login()
            return {"ok": True, "status": "cancelled"}

    def _cleanup_login(self) -> None:
        if self._login:
            try:
                self._login.cleanup()
            except Exception:  # noqa: BLE001
                pass
            self._login = None

    # ---- 对话式 AI 编排 -------------------------------------------
    def intent(self, text: str) -> dict:
        """本地规则解析，不调用模型、不联网；解析结果供前端回填导出口径。"""
        sections = list((self.focus.get("output") or {}).get("sections") or [])
        dates = [d["date"] for d in store.list_dates(self.conn)]
        return {"ok": True,
                **intent_mod.parse_intent(text, sections=sections, all_dates=dates)}
