# -*- coding: utf-8 -*-
"""离线 CSP / QWebChannel 冒烟探针：验证新增 CSP 不阻断本地桥接与前端脚本。

用法：python csp_smoke.py
仅加载本地页面与内存库；不读 config.json、不发起外网请求、不写入归档。
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
from unittest.mock import Mock, patch

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtWidgets import QApplication

import agent_bridge
import single_instance
import store
import web_app
import web_runtime

ROOT = pathlib.Path(__file__).resolve().parent
CHECK_JS = """
(function () {
  var metas = document.getElementsByTagName('meta'), csp = '';
  for (var i = 0; i < metas.length; i++) {
    if ((metas[i].getAttribute('http-equiv') || '').toLowerCase() === 'content-security-policy') {
      csp = metas[i].getAttribute('content') || ''; break;
    }
  }
  var out = {
    csp: csp,
    qwebchannel: typeof QWebChannel !== 'undefined',
    qt: typeof qt !== 'undefined' && !!qt.webChannelTransport,
    ui: !!window.__ui,
    tip: (document.getElementById('composeTip') || {}).textContent || ''
  };
  function publish() { window.__cspProbeJson = JSON.stringify(out); }
  publish();
  window.__diagCall('capabilities').then(function (r) {
    out.capabilities_ok = !!(r && r.ok);
    out.ready = true; publish();
  })['catch'](function (e) { out.error = String(e); out.ready = true; publish(); });
})();
"""


def main() -> int:
    single_instance.MUTEX_NAME += '.csp.' + str(os.getpid())
    web_app.TITLE += ' - csp smoke'
    db = store.connect(':memory:')
    rt = web_runtime.Runtime(db, agent_bridge.load_focus(), cfg_loader=lambda: {})
    app = QApplication(sys.argv)
    html = web_app.compose_html(no_auto_media=True)
    result: dict = {}

    with patch.object(store, 'connect', return_value=db), \
         patch.object(web_runtime, 'Runtime', return_value=rt), \
         patch.object(web_app, 'ensure_visible', return_value=True):
        view, api, runtime = web_app.build_view(app, html, (900, 600))

    def probe():
        page = view.page()
        page.runJavaScript(CHECK_JS)
        polls = [0]

        def poll():
            page.runJavaScript('window.__cspProbeJson || ""', lambda raw: collect(raw, poll))

        def collect(raw, again):
            polls[0] += 1
            try:
                d = json.loads(raw) if raw and isinstance(raw, str) else {}
            except ValueError:
                d = {}
            if d.get('ready'):
                result.update(d)
                view.close()
                app.quit()
                return
            if polls[0] < 40:
                QTimer.singleShot(150, again)
            else:
                result.update(d)
                result['error'] = 'timeout'
                view.close()
                app.quit()

        QTimer.singleShot(300, poll)

    QTimer.singleShot(700, probe)
    QTimer.singleShot(12000, app.quit)
    app.exec()
    db.close()
    policy = result.pop('csp', '')
    result['nonce_policy'] = "script-src 'nonce-" in policy and '__SCRIPT_NONCE__' not in policy
    ok = (result['nonce_policy'] and result.get('qwebchannel') and result.get('qt')
          and result.get('ui') and result.get('capabilities_ok') and not result.get('error'))
    print(json.dumps({'ok': bool(ok), **result}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
