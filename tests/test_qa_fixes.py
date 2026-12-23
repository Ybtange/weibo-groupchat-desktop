# -*- coding: utf-8 -*-
"""QA 修复项回归契约：上传校准、配置一致性、schema、白名单与 CSP。

全部离线；不读取真实 config.json，不发起网络请求，不输出任何凭据。
"""
from __future__ import annotations

import json
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config_schema  # noqa: E402
import llm_client  # noqa: E402
import store  # noqa: E402
import web_runtime  # noqa: E402


class UploadCalibrationTests(unittest.TestCase):
    """BUG-02：未校准端点明确拒绝，绝不猜测内部接口或覆盖用户参数。"""

    def test_runtime_never_injects_internal_upload_endpoint(self):
        src = (ROOT / "web_runtime.py").read_text(encoding="utf-8")
        self.assertNotIn("uploadx.json", src)
        self.assertNotIn("return_detail", src)
        self.assertNotIn("分享图片", src)

class ConfigContractTests(unittest.TestCase):
    """BUG-03：示例配置只读默认、发布示例口径与 schema 一致。"""

    def test_root_example_is_readonly_default(self):
        cfg = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        s = cfg["safety"]
        for key in ("allow_realtime_poll", "allow_message_sending",
                    "auto_receive_on_start"):
            self.assertIs(s.get(key), False, key)
        self.assertIs(s.get("no_message_sending"), True)
        self.assertFalse(cfg["llm"]["enabled"])
        self.assertFalse(any(cfg["llm"].get(k) for k in ("api_key", "base_url", "model", "allowed_hosts")))
    def test_schema_validates_owner_and_hosts(self):
        ok = config_schema.validate({"self_uid": "123456", "archive_owner": "123456",
                                     "llm": {"allowed_hosts": ["api.example.com", "api.openai.com"]}})
        labels = {c["item"]: c["ok"] for c in ok}
        self.assertTrue(labels["self_uid 为数字账号标识或留空"])
        self.assertTrue(labels["archive_owner 与 self_uid 一致"])
        self.assertTrue(labels["llm.allowed_hosts 仅允许完整主机名"])
        bad = config_schema.validate({"self_uid": "abc", "archive_owner": "999",
                                      "llm": {"allowed_hosts": ["com", "*", "*.cn"]}})
        labels = {c["item"]: c["ok"] for c in bad}
        self.assertFalse(labels["self_uid 为数字账号标识或留空"])
        self.assertFalse(labels["archive_owner 与 self_uid 一致"])
        self.assertFalse(labels["llm.allowed_hosts 仅允许完整主机名"])
        self.assertNotIn("123456", json.dumps(bad, ensure_ascii=False))

class HostWhitelistAndCspTests(unittest.TestCase):
    """BUG-06：精确主机白名单、公共私有主机工具与 CSP。"""

    def test_exact_host_rejects_wildcards(self):
        base = {"base_url": "https://api.deepseek.com/v1"}
        self.assertEqual(llm_client.checked_endpoint(base),
                         "https://api.deepseek.com/v1/chat/completions")
        # 后缀匹配不再放宽到任意子域
        with self.assertRaises(llm_client.LLMError):
            llm_client.checked_endpoint(dict(base, allowed_hosts=["deepseek.com"]))
        with self.assertRaises(llm_client.LLMError):
            llm_client.checked_endpoint(dict(base, allowed_hosts=["com"]))
        for hosts in (['*.example.com'], ['*.co.uk'], [''], 'api.example.com', [None]):
            with self.assertRaises(llm_client.LLMError):
                llm_client.checked_endpoint(dict(base, base_url='https://api.example.com/v1',
                                                 allowed_hosts=hosts))
        with self.assertRaises(llm_client.LLMError):
            llm_client.checked_endpoint(dict(base, allowed_hosts=["*.com"]))

    def test_private_host_helper_is_public(self):
        self.assertTrue(llm_client.is_private_host("127.0.0.1"))
        self.assertTrue(llm_client.is_private_host("localhost"))
        self.assertTrue(llm_client.is_private_host("10.0.0.8"))
        self.assertFalse(llm_client.is_private_host("api.weibo.com"))
        self.assertIs(llm_client._is_private_host, llm_client.is_private_host)
        src = (ROOT / "web_runtime.py").read_text(encoding="utf-8")
        self.assertIn("llm_client.is_private_host(host)", src)
        self.assertNotIn("llm_client._is_private_host", src)

    def test_open_link_blocks_private_addresses(self):
        conn = store.connect(":memory:")
        self.addCleanup(conn.close)
        rt = web_runtime.Runtime(conn, cfg_loader=lambda: {})
        for u in ("http://127.0.0.1/x", "http://10.0.0.1", "file:///fixture.txt",
                  "https://user:pass@example.com"):
            self.assertFalse(rt.open_link(u)["ok"], u)

    def test_csp_meta_blocks_external_content(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Content-Security-Policy", html)
        for directive in ("default-src 'self'", "connect-src 'none'",
                          "object-src 'none'", "frame-src 'none'",
                          "base-uri 'none'", "form-action 'none'"):
            self.assertIn(directive, html)


class ReviewRegression(unittest.TestCase):
    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name)

    def test_bad_endpoint_does_not_abort_doctor(self):
        for url in ('https://[', 'https://example.com:bad', 'https://'):
            checks = config_schema.validate({'llm':{'base_url':url}, 'media_upload_url':url})
            self.assertEqual(len([c for c in checks if 'HTTPS' in c['item'] and not c['ok']]), 2)

    def test_observation_preserves_new_group(self):
        db = store.connect(':memory:')
        self.addCleanup(db.close)
        rt = web_runtime.Runtime(db, cfg_loader=lambda: {}, config_path=self.base/'config.json')
        path = self.base/'data'/'read_observations.json'
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({str(i): [{'at':'a'*150}]*600 for i in range(10)}))
        rt._observe_read('99', 'latest')
        data = json.loads(path.read_bytes())
        self.assertLessEqual(path.stat().st_size, 512*1024)
        self.assertEqual(data['99'][-1]['last_read_mid'], 'latest')
        self.assertTrue(all(0 < len(v) <= 480 for v in data.values()))

    def test_rotate_before_crossing_limit(self):
        import collector
        target = self.base/'audit.jsonl'
        target.write_bytes(b'x'*(2*1024*1024-1))
        with mock.patch.object(collector,'AUDIT_PATH',target):
            self.assertTrue(collector._append_audit({'ok':True}))
        self.assertTrue(json.loads(target.read_bytes())['ok'])
        self.assertEqual((self.base/'audit.jsonl.1').stat().st_size,2*1024*1024-1)

    def test_audit_io_error_preserves_receipt(self):
        import collector
        with mock.patch.object(collector,'AUDIT_PATH',self.base/'absent'/'audit'), mock.patch.object(collector,'safe_post') as post, mock.patch.object(pathlib.Path,'mkdir',side_effect=PermissionError):
            post.return_value.status_code=200
            post.return_value.json.return_value={'result':True,'mid':'7'}
            result=collector.send_message({'safety':{'allow_message_sending':True,'no_message_sending':False},'cookie':'test'}, {'id':'11'}, 'offline')
            post.assert_called_once()
            self.assertTrue(result['audit_failed'])
            self.assertEqual(result['verdict'],'accepted')

    def test_nonce_changes_per_page(self):
        import web_app, re
        with mock.patch.object(web_app,'qwebchannel_js',return_value=''):
            pages=[web_app.compose_html() for _ in range(2)]
        vals=[]
        for page in pages:
            nonce=re.search(r"script-src 'nonce-([^']+)'",page).group(1)
            self.assertEqual(page.count(f'<script nonce="{nonce}">'),2)
            vals.append(nonce)
        self.assertNotEqual(*vals)


if __name__ == "__main__":
    unittest.main()
