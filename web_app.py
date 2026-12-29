# -*- coding: utf-8 -*-
"""路径 B 主入口：PySide6 + QWebEngineView 承载交互视图（P2/P3）。

launch_web.vbs 启动此 Qt 唯一桌面入口，由 single_instance 限制并发实例。

运行时形态：
    pythonw.exe web_app.py                 # 正常启动：启动态 + 单窗口 + 单实例
    pythonw.exe web_app.py --no-splash     # 正常启动但不出启动态
    pythonw.exe web_app.py --shot <png> --auto-quit [--diag-action <a>]
                            [--diag-unread '<json>']
                                           # 诊断：3.5s 后截真实窗口并退出
    pythonw.exe web_app.py --test-splash  # 诊断：只显示启动态 2s 并写 _startup.json
    python.exe  web_app.py                 # 诊断：控制台可见 traceback

桥接走 QWebChannel 的 Qt 内部 transport，不监听任何端口；config.json 只在
后端 Runtime 内读取，Cookie 不进入前端数据面。诊断模式不挂自动接收定时器、不显示启动态。
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import time

from win_windows import diag_dir, ensure_visible

ROOT = pathlib.Path(__file__).resolve().parent
WEB = ROOT / "web"
DATA = diag_dir(ROOT)
TITLE = "微博群聊客户端"


def configure_rendering(args):
    if '--software-rendering' not in args:
        return
    os.environ['QT_OPENGL'] = 'software'
    flags = os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '')
    if '--disable-gpu' not in flags.split():
        os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = (flags + ' --disable-gpu').strip()


def monitor_rendering(page):
    # 仅记录状态，不记录地址、正文或登录信息；不自动重载以保护草稿。
    import logging
    from logging.handlers import RotatingFileHandler
    log = logging.getLogger('weibo.render')
    if not log.handlers:
        try:
            log.propagate = False
            handler = RotatingFileHandler(DATA / 'render.log', maxBytes=262144, backupCount=2, encoding='utf-8')
            handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
            log.addHandler(handler)
        except (OSError, TypeError):
            return
    mode = 'software' if '--disable-gpu' in os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS','').split() else 'default'
    page.renderProcessTerminated.connect(lambda status,code: log.warning('chat renderer=%s exit=%s mode=%s',status.name,code,mode))
    page.loadFinished.connect(lambda ok: None if ok else log.warning('chat load failed mode=%s',mode))


def qwebchannel_js() -> str:
    # 必须先导入 QtWebChannel，:/qtwebchannel 的 qrc 资源才会注册到 QFile
    from PySide6.QtWebChannel import QWebChannel  # noqa: F401
    from PySide6.QtCore import QFile, QIODevice
    f = QFile(":/qtwebchannel/qwebchannel.js")
    if not f.open(QIODevice.OpenModeFlag.ReadOnly):
        raise RuntimeError("Qt 资源 qwebchannel.js 不可读")
    raw = bytes(f.readAll().data())
    f.close()
    return raw.decode("utf-8")


def compose_html(no_auto_media: bool = False) -> str:
    """把 sprite / CSS / JS 内联，消除 file:// 相对路径与 CSP 差异。

    诊断 / 截图模式下置 __diagNoAutoMedia，避免探针运行期触发真实媒体下载。
    """
    html = (WEB / "index.html").read_text(encoding="utf-8")
    app_js = (WEB / "app.js").read_text(encoding="utf-8")
    if no_auto_media:
        app_js = "window.__diagNoAutoMedia=true;\n" + app_js
    import secrets
    nonce = secrets.token_urlsafe(24)
    html = html.replace('__SCRIPT_NONCE__', nonce)
    return (html.replace("<!--__ICONS__-->", (WEB / "icons.html").read_text(encoding="utf-8"))
                .replace("/*__QWEBCHANNEL_JS__*/", qwebchannel_js())
                .replace("/*__STYLE__*/", (WEB / "style.css").read_text(encoding="utf-8"))
                .replace("/*__APP_JS__*/", app_js))


def build_view(app, html: str, size: tuple[int, int] | None = None):
    from PySide6.QtCore import QUrl
    from PySide6.QtWebChannel import QWebChannel
    from PySide6.QtWebEngineCore import QWebEngineSettings
    from PySide6.QtWebEngineWidgets import QWebEngineView

    class ChatView(QWebEngineView):
        draining = False
        def closeEvent(self, event):
            from PySide6.QtCore import QTimer
            from PySide6.QtWidgets import QMessageBox
            busy, count = api.pending()
            if not self.draining:
                if busy.intersection({'send','send_verify','ai_analyze'}) or runtime.pending_receipts():
                    answer = QMessageBox.question(self,'确认退出',
                        '仍有发送、核验或分析任务。退出会等待在途请求结束，未确认的消息请到官方客户端核对，未保存的结果将丢失。继续退出？',
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                    if answer != QMessageBox.Yes:
                        event.ignore(); return
                self.draining=True
                if self.video_window is not None:
                    self.video_window.close()
                if self.reader_window is not None:
                    self.reader_window.stopping=True
                    self.reader_window.close()
                api.begin_close()
                self.setEnabled(False)
                self.deadline = time.monotonic()+8
            if api.pending()[1]:
                event.ignore()
                self.setWindowTitle('正在等待后台请求结束…' if time.monotonic()<self.deadline else '正在安全退出 · 等待在途请求返回或超时')
                QTimer.singleShot(150,self.close)
                return
            super().closeEvent(event)
    view = ChatView()
    view.setWindowTitle(TITLE)
    view.resize(*(size or (1440, 880)))
    page = view.page()
    monitor_rendering(page)
    attr = getattr(QWebEngineSettings.WebAttribute, "LocalContentCanAccessFileUrls", None)
    if attr is not None:
        page.settings().setAttribute(attr, True)

    channel = QWebChannel(page)
    import agent_bridge
    import store
    import web_bridge
    import web_runtime
    conn = store.connect()
    focus = agent_bridge.load_focus()
    runtime = web_runtime.Runtime(conn, focus)
    api = web_bridge.make_qt_api(web_bridge.BridgeData(conn, focus, runtime))
    view.reader_window = None
    view.video_window = None
    def first_read(link):
        # 仅在首次阅读时加载原生控件，避免增加主窗口冷启动开销。
        from reader_window import attach_reader
        attach_reader(view, api)
        api.reader_handler(link)
    def first_play(key):
        # 首次播放视频时才 import QtMultimedia，冷启动不加载解码后端。
        from video_window import attach_player
        attach_player(view, api)
        return api.video_handler(key)
    api.reader_handler = first_read
    api.video_handler = first_play
    channel.registerObject("api", api)
    page.setWebChannel(channel)

    # baseUrl 必须是目录（尾部斜杠），否则相对资源会解析成 index.html/style.css
    page.setHtml(html, QUrl.fromLocalFile(str(WEB) + "/"))
    view.show()
    # 兜底：启动器若通过 STARTUPINFO 传了 SW_HIDE，Qt 窗口会「进程活着但不可见」
    import os
    ensure_visible(TITLE, os.getpid())
    return view, api, runtime


def take_shot(view, out: pathlib.Path) -> dict:
    """Win32 窗口矩形 + ImageGrab，避免 QWebEngineView.grab() 的空白问题。"""
    import ctypes
    from PIL import ImageGrab

    u32 = ctypes.windll.user32

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    import os
    import time
    cb_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    hits: list[tuple[int, str]] = []

    def cb(h, _lparam):
        if u32.IsWindowVisible(h):
            pid = ctypes.c_ulong()
            u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value == os.getpid():
                t = ctypes.create_unicode_buffer(512)
                u32.GetWindowTextW(h, t, 512)
                if t.value:
                    hits.append((h, t.value))
        return True

    u32.EnumWindows(cb_type(cb), 0)
    # QWebEngineView.winId() 是渲染子句柄，必须按 PID 找顶层窗口
    hwnd = next((h for h, t in hits if t == TITLE),
                hits[0][0] if hits else int(view.winId()))
    u32.ShowWindow(hwnd, 9)                     # SW_RESTORE
    # 诊断模式：只移到屏幕左上并置顶，保持窗口当前尺寸（--size 验证用）
    r0 = RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(r0))
    u32.SetWindowPos(hwnd, -1, 30, 30, r0.right - r0.left,
                     r0.bottom - r0.top, 0x0040)  # SWP_SHOWWINDOW
    u32.BringWindowToTop(hwnd)
    u32.SetForegroundWindow(hwnd)
    time.sleep(0.6)
    r = RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(r))
    box = (r.left, r.top, r.right, r.bottom)
    img = ImageGrab.grab(bbox=box, all_screens=True).convert("RGB")
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    u32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0001 | 0x0002)  # HWND_NOTOPMOST
    return {"path": str(out), "size": list(img.size), "bytes": out.stat().st_size,
            "hwnd": hwnd, "hits": hits[:6], "box": list(box)}


def log_shot(info: dict):
    (DATA / "_webapp_shot.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    configure_rendering(args)
    shot = None
    if "--shot" in args:
        i = args.index("--shot")
        if i + 1 < len(args):
            shot = pathlib.Path(args[i + 1]).resolve()
    auto_quit = "--auto-quit" in args
    size = None
    if "--size" in args:
        i = args.index("--size")
        if i + 1 < len(args):
            try:
                w, h = (int(x) for x in args[i + 1].lower().split("x", 1))
                if 640 <= w <= 3840 and 480 <= h <= 2160:
                    size = (w, h)
            except (ValueError, TypeError):
                size = None
    diag_action = ""
    if "--diag-action" in args:
        i = args.index("--diag-action")
        if i + 1 < len(args):
            diag_action = args[i + 1]
    diag_unread = ""
    if "--diag-unread" in args:
        i = args.index("--diag-unread")
        if i + 1 < len(args):
            diag_unread = args[i + 1]
    diag_toggle_ai = "--diag-toggle-ai" in args
    diag_js = ""
    if "--diag-js" in args:
        i = args.index("--diag-js")
        if i + 1 < len(args):
            diag_js = args[i + 1]

    # 单实例闸门：避免并发进程互相清未读角标。
    # 诊断模式用独立锁名，探针可与用户正在运行的客户端并存。
    import single_instance
    diag_mode = (bool(shot or auto_quit) or "--test-splash" in args
                 or diag_toggle_ai or bool(diag_unread) or bool(diag_action)
                 or bool(diag_js))
    guard = single_instance.SingleInstance(diag=diag_mode)
    if not guard.acquire():
        if not single_instance.activate_existing(TITLE):
            single_instance.notify('客户端正在启动或已打开，请稍候再试。')
        return 0

    # P3 冷启动态：在导入 Qt（约 6.6s DLL 加载）之前先给出即时反馈。
    import splash
    t0 = time.perf_counter()
    splash_view = splash.StartupSplash()
    want_splash = ("--test-splash" in args) or (not diag_mode and "--no-splash" not in args)
    splash_shown = splash_view.show(activate=not diag_mode) if want_splash else False
    splash_destroyed = False

    if "--test-splash" in args:
        # 纯 ctypes 启动态探针：不导入 Qt、不开数据库、不联网。
        time.sleep(2.0)
        splash_destroyed = splash_view.close()
        (DATA / "_startup.json").write_text(json.dumps({
            "mode": "test-splash", "shown": splash_shown,
            "destroyed": splash_destroyed, "visible_ms": splash_view.visible_ms,
            "class": splash.CLASS_NAME, "title": splash.TITLE,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        guard.release()
        return 0

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    app.setApplicationName("WeiboChatArchive-Web")
    html = compose_html(no_auto_media=diag_mode)
    view, api, runtime = build_view(app, html, size)
    if splash_shown:
        if not diag_mode:
            # 先交接到主窗，再销毁首窗，避免前台回到资源管理器。
            from win_windows import startup_foreground
            startup_foreground(int(view.winId()), request=True)
        splash_destroyed = splash_view.close()
        (DATA / "_startup.json").write_text(json.dumps({
            "mode": "normal", "shown": splash_shown,
            "destroyed": splash_destroyed, "visible_ms": splash_view.visible_ms,
            "startup_ms": round((time.perf_counter() - t0) * 1000, 1),
            "class": splash.CLASS_NAME,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    info = {"title": TITLE, "html_bytes": len(html), "size": list(size or (1440, 880))}

    # 自动接收：只在正常启动且开关齐备时挂定时器；首轮延迟一个间隔，不在启动瞬间请求。
    # 诊断（--shot / --auto-quit）模式一律不挂，确保验收探针不发起外网读取。
    poll_timer = None
    if not diag_mode:
        poll_timer = QTimer(app)
        def reconcile_timer():
            if runtime.closing:
                poll_timer.stop(); reconcile_timer_handle.stop(); return
            cap = runtime.capabilities()
            enabled = (cap['auto_receive_on_start'] and cap['allow_realtime_poll']
                       and cap['has_cookie'] and runtime.receive_mode != 'paused')
            interval = max(60, int(cap['poll_seconds'])) * 1000
            if not enabled:
                poll_timer.stop()
            elif not poll_timer.isActive() or poll_timer.interval() != interval:
                poll_timer.start(interval)
            active = poll_timer.isActive()
            if getattr(runtime, 'timer_active', None) != active:
                runtime.timer_active = active
                api._emit({'type': 'timer_changed', 'active': active})
        poll_timer.timeout.connect(lambda: runtime.receive_mode != 'paused' and api.submit('poll', {'timer': True}))
        reconcile_timer_handle = QTimer(app)
        reconcile_timer_handle.timeout.connect(reconcile_timer)
        reconcile_timer_handle.start(5000)
        reconcile_timer()

    if diag_action:
        def diag():
            view.page().runJavaScript(
                "window.__diagCall && window.__diagCall(%s, {})" % json.dumps(diag_action))
        QTimer.singleShot(1800, diag)
    if diag_unread:
        def diag_badge():
            view.page().runJavaScript(
                "window.__diagUnread && window.__diagUnread(%s)" % diag_unread)
        QTimer.singleShot(2200, diag_badge)
    if diag_toggle_ai:
        def diag_toggle():
            view.page().runJavaScript("window.__diagToggleAi && window.__diagToggleAi()")
        QTimer.singleShot(1800, diag_toggle)
    if diag_js:
        def diag_script():
            view.page().runJavaScript(diag_js)
        QTimer.singleShot(1900, diag_script)

    if shot:
        ui_js = ("JSON.stringify({ready:!!(window.__ui&&window.__ui.ready),"
                 "error:(window.__ui&&window.__ui.error)||null,"
                 "groups:(window.__ui&&window.__ui.groups||[]).length,"
                 "rows:(window.__ui&&window.__ui.rows||[]).length,"
                 "actions:(window.__ui&&window.__ui.actions||[]),"
                 "events:(window.__ui&&window.__ui.events||[]),"
                 "group:window.__ui&&window.__ui.current,"
                 "capabilities:window.__ui&&window.__ui.capabilities,"
                 "unread:window.__ui&&window.__ui.unread,"
                 "total:window.__ui&&window.__ui.total,"
                 "groupRows:(window.__ui&&window.__ui.groups||[]).map(function(g){"
                 "return {name:g.group_name,count:g.count,unread:g.unread||0}}),"
                 "scopeSections:(window.__ui&&window.__ui.sections||[]).length,"
                 "lastExport:window.__ui&&window.__ui.lastExport,"
                 "quoteChips:document.querySelectorAll('.quote-chip').length,"
                 "mediaImgs:document.querySelectorAll('.mediathumb').length,"
                 "datePills:document.querySelectorAll('.date-pill').length,"
                 "sections:(window.__ui&&window.__ui.sections||[]).length,"
                 "badges:document.querySelectorAll('.conv .unread').length,"
                 "badgeValues:Array.prototype.map.call(document.querySelectorAll('.conv .unread'),"
                 "function(n){return n.getAttribute('data-unread')}),"
                 "convTotals:document.querySelectorAll('.conv-total').length,"
                 "composer:!!document.getElementById('sendText'),"
                 "exportEntries:['btnExportCorpus','btnExportHead'].filter("
                 "function(i){return !!document.getElementById(i)}).length,"
                 "aiCompose:!!document.getElementById('aiText'),"
                 "loginModal:!!document.getElementById('loginModal'),"
                 "viewport:[innerWidth,innerHeight],"
                 "windowBox:[document.querySelector('.window').clientWidth,"
                 "document.querySelector('.window').clientHeight],"
                 "mainBox:[document.querySelector('.main').clientWidth,"
                 "document.querySelector('.main').clientHeight],"
                 "listBox:[document.querySelector('.list').clientWidth],"
                 "aiBox:[document.querySelector('.ai').clientWidth],"
                 "popoverParent:(document.getElementById('attachPanel')||{}).parentElement.className,"
                 "avatarImgs:document.querySelectorAll('.mav-img,.gav-img,.head-av img').length,"
                 "status:(document.getElementById('footStatus')||{}).textContent,"
                 "titlebar:!!document.querySelector('.titlebar'),"
                 "dots:document.querySelectorAll('.dots i').length,"
                 "railNav:document.querySelectorAll('.rail .nav').length,"
                 "deadNav:document.querySelectorAll('.rail .nav:not([aria-disabled]):not([role=button])').length,"
                 "railMark:document.querySelectorAll('.rail .rail-mark').length,"
                 "aiHead:(document.querySelector('.ai-title')||{}).textContent,"
                 "aiComposeInFoot:!!document.getElementById('aiText').closest('.ai-foot'),"
                 "aiOpen:document.getElementById('aiPanel').classList.contains('open'),"
                 "aiCollapsed:document.getElementById('aiPanel').classList.contains('collapsed'),"
                 "aiPressed:document.getElementById('btnToggleAi').getAttribute('aria-pressed'),"
                 "aiFootBox:[document.querySelector('.ai-foot').clientWidth,"
                 "document.querySelector('.ai-foot').clientHeight],"
                 "liveText:(document.querySelector('.live-txt')||{}).textContent,"
                 "liveTitle:(document.getElementById('liveState')||{}).title,"
                 "liveOff:document.getElementById('liveState').classList.contains('off'),"
                 "headSubOverflow:getComputedStyle(document.getElementById('headSub')).textOverflow,"
                 "liveNoWrap:getComputedStyle(document.getElementById('liveState')).whiteSpace,"
                 "msgsOverflow:getComputedStyle(document.getElementById('msgs')).overflowY,"
                 "msgsMinHeight:getComputedStyle(document.getElementById('msgs')).minHeight,"
                 "scrollable:document.getElementById('msgs').scrollHeight>"
                 "document.getElementById('msgs').clientHeight+60,"
                 "chips:Array.prototype.map.call(document.querySelectorAll('.chips .chip'),"
                 "function(n){return n.textContent}),"
                 "pill:(document.querySelector('.readonly .pill')||{}).textContent,"
                 "headSub:(document.getElementById('headSub')||{}).textContent,"
                 "composeTip:(document.getElementById('composeTip')||{}).textContent,"
                 "syncTitle:document.getElementById('btnSync').title,"
                 "attachTitle:document.getElementById('btnAttach').title,"
                 "analyzeTitle:document.getElementById('btnAnalyze').title,"
                 "exportTitles:['btnExportCorpus','btnExportHead'].map("
                 "function(i){return document.getElementById(i).title}),"
                 "closeIcons:document.querySelectorAll('use[href=\"#i-close\"]').length,"
                 "convTimes:Array.prototype.map.call(document.querySelectorAll('.conv-time'),"
                 "function(n){return n.textContent}),"
                 "composerH:document.querySelector('.composer').clientHeight,"
                 "readonlyH:document.querySelector('.readonly').clientHeight,"
                 "scopeNote:(document.querySelector('.readonly .pill')||{}).title,"
                 "cardNote:(document.getElementById('resultText')||{}).textContent,"
                 "footNote:!!document.getElementById('aiFootNote'),"
                 "modelBtnInHead:!!document.getElementById('resultCard').querySelector('#btnModelSettings'),"
                 "statBlocks:document.querySelectorAll('#statCard .stat').length,"
                 "statRows:document.querySelectorAll('#statList .kv').length,"
                 "statCardH:Math.round(document.getElementById('statCard').getBoundingClientRect().height),"
                 "manualFixTexts:Array.prototype.filter.call(document.querySelectorAll('.card-head .more'),"
                 "function(n){return /可手动纠正/.test(n.textContent)}).length,"
                 "resultCard:!!document.getElementById('resultCard'),"
                 "modelModal:!!document.getElementById('modelModal'),"
                 "confirmModal:!!document.getElementById('confirmModal'),"
                 "specItems:document.querySelectorAll('#modelSpec > li').length,"
                 "specText:(document.getElementById('modelSpec')||{}).textContent,"
                 "specH:Math.round((document.getElementById('modelSpec')||"
                 "document.body).getBoundingClientRect().height),"
                 "specNoFoot:!document.querySelector('#modelModal .modal-foot'),"
                 "keyNotePlaces:Array.prototype.filter.call("
                 "document.querySelectorAll('.modal-note,.modal-foot,.spec-list li'),"
                 "function(n){return n.textContent.indexOf('密钥只写入本机 config.json')>=0}).length,"
                 "mediaPlaceholders:document.querySelectorAll('.media-placeholder').length,"
                 "msgLinks:document.querySelectorAll('.msg-link').length,"
                 "llmConfigured:!!((window.__ui&&window.__ui.capabilities||{}).llm_configured),"
                 "diagJs:(window.__ui&&window.__ui.diagJs)||null,"
                 "resultText:(document.getElementById('resultText')||{}).textContent,"
                 "confirmText:(document.getElementById('confirmText')||{}).textContent,"
                 "confirmHidden:document.getElementById('confirmModal').hidden,"
                 "modelHidden:document.getElementById('modelModal').hidden,"
                 "modalW:getComputedStyle(document.querySelector('.modal-card')).width})")

        def snap():
            def after(txt):
                try:
                    info["ui"] = json.loads(txt or "{}")
                except (ValueError, TypeError) as e:
                    info["ui_error"] = str(e)
                try:
                    info.update(take_shot(view, shot))
                    info["ok"] = True
                except Exception as e:  # noqa: BLE001
                    info["ok"] = False
                    info["error"] = f"{type(e).__name__}: {e}"
                try:
                    # 屏幕抓图易被桌面其它窗口遮挡；Qt 自身渲染图不受前景影响，作为主交付
                    screen = shot.with_name(shot.stem + "_ScreenGrab.png")
                    if shot.exists():
                        shot.replace(screen)
                    info["grab_ok"] = view.grab().save(str(shot))
                    if info["grab_ok"] and shot.exists():
                        from PIL import Image
                        with Image.open(shot) as im:
                            info["size"] = list(im.size)
                        info["bytes"] = shot.stat().st_size
                        info["source"] = "qt_grab"
                except Exception as e:  # noqa: BLE001
                    info["grab_error"] = f"{type(e).__name__}: {e}"
                log_shot(info)
                if auto_quit:
                    app.quit()
            view.page().runJavaScript(ui_js, after)
        QTimer.singleShot(3500, snap)
    elif auto_quit:
        QTimer.singleShot(3500, app.quit)

    if not diag_mode:
        from win_windows import startup_foreground
        startup_state = {}

        def present_main_window():
            if view.isMinimized():
                view.showNormal()
            ensure_visible(TITLE, os.getpid())
            view.raise_()
            view.activateWindow()
            startup_state['initial'] = startup_foreground(int(view.winId()), request=True)

        def check_startup():
            # 只在第一次未取得前台且仍处于展开状态时补一次；不恢复用户主动最小化的窗口。
            initial = startup_state.get('initial', {})
            if not initial or not view.isVisible():
                return
            current = startup_foreground(int(view.winId()))
            retry = not current.get('foreground') and not view.isMinimized() and not initial.get('foreground')
            if retry:
                view.windowHandle().requestActivate()
                view.setFocus()
            startup_state['settled'] = startup_foreground(
                int(view.winId()), request=retry)

        def record_startup():
            if sys.platform != 'win32' or not view.isVisible():
                return
            final = startup_state['final'] = startup_foreground(int(view.winId()))
            if not final.get('foreground') and not view.isMinimized() and not any(
                    s.get('foreground') for s in startup_state.values()):
                QApplication.alert(view, 2500)
                final['taskbar_notice'] = True
            try:
                (DATA / '_foreground.json').write_text(json.dumps(startup_state), encoding='utf-8')
            except OSError:
                pass  # 诊断日志不可写不影响客户端

        QTimer.singleShot(0, present_main_window)
        QTimer.singleShot(180, check_startup)
        QTimer.singleShot(650, record_startup)
    try:
        return app.exec()
    finally:
        api.begin_close()
        try:
            # 直接 app.quit 的诊断/系统退出路径也要等非守护线程收尾。
            api._reader.shutdown(wait=True, cancel_futures=True)
            with api._lock:
                workers=list(api._workers)
            for worker in workers:
                worker.join()
            runtime.conn.close()
        finally:
            guard.release()


if __name__ == "__main__":
    raise SystemExit(main())
