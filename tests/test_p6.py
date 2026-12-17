# -*- coding: utf-8 -*-
"""P6 单测：模型接口独立出口、配置投影、二次确认预览、媒体/链接白名单。

全程离线：requests.post 与 webbrowser 均被 mock，不联网、不写真实 config.json、
不启动 Qt、不改真实数据库。
"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent_bridge  # noqa: E402
import llm_client  # noqa: E402
import store  # noqa: E402
import web_bridge  # noqa: E402
import web_runtime  # noqa: E402

CFG = {
    "cookie": "SUB=FAKE_VALUE_ONLY_FOR_TEST",
    "safety": {},
    "llm": {"enabled": True, "base_url": "https://api.example.com/v1/chat/completions",
            "model": "test-model", "api_key": "sk-test-1234567890",
            "allowed_hosts": ["api.example.com"], "timeout_seconds": 30,
            "max_input_chars": 120000, "allow_private_host": False},
}


class FakeResp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


class LLMClientTests(unittest.TestCase):
    def test_endpoint_rejects_insecure_and_private(self):
        bad = [
            "http://api.example.com/v1/chat/completions",
            "https://api.example.com:8443/v1/chat/completions",
            "https://user:pw@api.example.com/v1/chat/completions",
            "https://api.other.com/v1/chat/completions",
        ]
        for url in bad:
            cfg = dict(CFG["llm"], base_url=url)
            with self.assertRaises(llm_client.LLMError, msg=url):
                llm_client.checked_endpoint(cfg)
        with self.assertRaises(llm_client.LLMError):
            llm_client.checked_endpoint(dict(CFG["llm"],
                base_url="https://127.0.0.1:443/v1/chat/completions",
                allowed_hosts=["127.0.0.1"]))
        self.assertIn("chat/completions", llm_client.checked_endpoint(CFG["llm"]))

    def test_projection_never_carries_api_key(self):
        p = llm_client.projection(CFG)
        self.assertTrue(p["has_api_key"])
        self.assertNotIn("api_key", p)
        self.assertNotIn("sk-test", json.dumps(p))
        self.assertTrue(llm_client.is_configured(CFG))

    def test_chat_has_no_cookie_and_no_redirect(self):
        with mock.patch.object(llm_client.requests, "post") as post:
            post.return_value = FakeResp(200, {
                "choices": [{"message": {"content": "摘要内容"}}]})
            text = llm_client.chat(CFG, [
                {"role": "system", "content": "规则"},
                {"role": "user", "content": "语料"}])
        self.assertEqual(text, "摘要内容")
        kw = post.call_args.kwargs
        self.assertFalse(kw["allow_redirects"])
        self.assertNotIn("Cookie", kw["headers"])
        self.assertNotIn("SUB=", json.dumps(kw["json"]))
        self.assertEqual(kw["json"]["model"], "test-model")
        self.assertIn("Bearer ", kw["headers"]["Authorization"])

    def test_chat_failure_never_leaks_body(self):
        with mock.patch.object(llm_client.requests, "post") as post:
            post.return_value = FakeResp(401, {"error": "sk-test-1234567890"})
            with self.assertRaises(llm_client.LLMError) as cm:
                llm_client.chat(CFG, [{"role": "user", "content": "语料"}])
        self.assertNotIn("sk-test", str(cm.exception))


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")
        rows = []
        for i in range(5):
            rows.append(store.normalize_row(
                {"id": f"p6{i}", "content": f"群A 消息{i} 仓位与风险",
                 "user": "张三", "time": f"2026-12-15 {8 + i:02d}:00:00"},
                "gid-p6", "群A"))
        store.upsert_messages(self.conn, rows)
        self.tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self.tmp.name) / "config.json"
        self.status_patch = mock.patch.object(
            web_runtime, "AI_STATUS_PATH", pathlib.Path(self.tmp.name) / "ai_status.json")
        self.status_patch.start()
        self.cfg = json.loads(json.dumps(CFG))
        self.runtime = web_runtime.Runtime(
            self.conn, agent_bridge.load_focus(),
            cfg_loader=lambda: json.loads(json.dumps(self.cfg)),
            config_path=self.path)
        self.bridge = web_bridge.BridgeData(self.conn, agent_bridge.load_focus(),
                                            self.runtime)

    def tearDown(self):
        self.status_patch.stop()
        self.conn.close()
        self.tmp.cleanup()

    def test_capabilities_projection(self):
        c = self.runtime.capabilities()
        self.assertTrue(c["llm_configured"])
        self.assertTrue(c["llm_enabled"])
        self.assertEqual(c["llm_model"], "test-model")
        self.assertNotIn("allow_ai_analysis", c)
        self.assertNotIn("sk-test", json.dumps(c, ensure_ascii=False))
        self.assertNotIn("SUB=", json.dumps(c, ensure_ascii=False))

    def test_model_config_projection(self):
        d = self.bridge.dispatch("model_config")
        self.assertTrue(d["ok"])
        self.assertTrue(d["config"]["has_api_key"])
        self.assertNotIn("api_key", d["config"])
        self.assertNotIn("sk-test", json.dumps(d, ensure_ascii=False))

    def test_model_save_writes_local_config_only(self):
        self.path.write_text(json.dumps({"cookie": "SUB=LOCAL_PLACEHOLDER"},
                                       ensure_ascii=False), encoding="utf-8")
        r = self.runtime.model_save({"base_url": "https://api.example.com/v1/chat/completions",
                                     "model": "test-model", "api_key": "sk-new-12345678",
                                     "timeout_seconds": 45})
        self.assertTrue(r["ok"])
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertTrue(saved["llm"]["enabled"])
        self.assertEqual(saved["llm"]["api_key"], "sk-new-12345678")
        self.assertEqual(saved["llm"]["timeout_seconds"], 45)
        self.assertNotIn("api_key", r["config"])
        before = self.path.read_text(encoding="utf-8")
        bad = self.runtime.model_save({"base_url": "http://api.example.com/v1",
                                       "model": "m", "api_key": "k"})
        self.assertFalse(bad["ok"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)

    def test_preview_is_local_and_has_no_corpus(self):
        d = self.bridge.dispatch("analyze_preview", {"group": "群A"})
        self.assertTrue(d["ok"])
        self.assertGreater(d["matched"], 0)
        self.assertGreater(d["chars"], 0)
        self.assertEqual(d["sections"], ["要点概览", "按主题分类", "不同观点及总结"])
        self.assertEqual(d["appendix"], ["链接与资料", "风险项", "待核实项"])
        blob = json.dumps(d, ensure_ascii=False)
        self.assertNotIn("SUB=", blob)
        self.assertNotIn("消息0", blob)
        self.assertNotIn("corpus", blob)

    def test_ai_analyze_refuses_without_model(self):
        self.cfg["llm"] = {}
        r = self.runtime.ai_analyze({"group": "群A"})
        self.assertFalse(r["ok"])
        self.assertIn("模型设置", r["error"])

    def test_ai_analyze_refuses_disabled_model(self):
        self.cfg['llm']['enabled'] = False
        r = self.runtime.ai_analyze({'group': '群A'})
        self.assertFalse(r['ok'])
        self.assertIn('模型设置', r['error'])

    def test_ai_analyze_refuses_truncated_corpus(self):
        focus = agent_bridge.load_focus()
        focus["defaults"]["limit"] = 1
        rt = web_runtime.Runtime(self.conn, focus,
                                 cfg_loader=lambda: json.loads(json.dumps(self.cfg)),
                                 config_path=self.path)
        r = rt.analyze_preview({'group':'群A'})
        self.assertNotIn('snapshot_id', r)
        self.assertFalse(r["ok"])
        self.assertIn("拒绝分析", r["error"])

    def test_ai_analyze_with_mocked_model(self):
        fake = FakeResp(200, {"choices": [{"message": {"content": "要点概览：…"}}]})
        with mock.patch.object(llm_client.requests, "post", return_value=fake) as post:
            preview = self.runtime.analyze_preview({'group':'群A', 'instruction':'用表格输出'})
            r = self.runtime.ai_analyze({'snapshot_id':preview['snapshot_id'], 'confirmed':True})
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["model"], "test-model")
        self.assertIn("要点概览", r["text"])
        body = json.dumps(post.call_args.kwargs["json"], ensure_ascii=False)
        self.assertNotIn("SUB=", body)
        self.assertIn("用表格输出", body)
        self.assertNotIn("Cookie", post.call_args.kwargs["headers"])

    def test_preview_binding(self):
        with mock.patch.object(llm_client, 'chat', return_value='ok') as chat:
            def confirm():
                preview = self.runtime.analyze_preview({'group':'群A', 'instruction':'冻结版本'})
                return {'snapshot_id':preview['snapshot_id'], 'confirmed':True}
            p = confirm()
            with mock.patch.object(self.runtime, '_build_corpus', side_effect=AssertionError('no rebuild')):
                self.assertTrue(self.runtime.ai_analyze(p)['ok'])
            self.assertIn('冻结版本', chat.call_args.args[1][1]['content'])
            self.assertFalse(self.runtime.ai_analyze(p)['ok'])
            p = confirm()
            self.runtime.cancel_preview(p['snapshot_id'])
            self.assertFalse(self.runtime.ai_analyze(p)['ok'])
            p = confirm()
            self.cfg['llm']['model'] = 'another'
            self.assertFalse(self.runtime.ai_analyze(p)['ok'])
            self.assertEqual(chat.call_count, 1)

    def test_wrong_host(self):
        change = {'base_url':'https://other.example.org', 'model':'test'}
        self.assertFalse(self.runtime.model_save(change)['ok'])
        with self.assertRaises(llm_client.LLMError):
            llm_client.checked_endpoint(dict(change, key_host='previous.example.org'))

    def test_open_link_whitelist(self):
        with mock.patch.object(web_runtime.win_windows, "open_default") as opener:
            ok = self.bridge.dispatch("open_link", {"url": "https://weibo.com/abc"})
            self.assertTrue(ok["ok"])
            self.assertTrue(opener.called)
            opener.reset_mock()
            for bad in ("file:///etc/passwd", "javascript:alert(1)",
                        "http://127.0.0.1:8080/admin",
                        "https://user:pw@weibo.com/x", "https://weibo.com:8443/x"):
                self.assertFalse(self.bridge.dispatch("open_link", {"url": bad})["ok"], bad)
            self.assertFalse(opener.called)

    def test_fetch_media_empty_fid(self):
        r = self.bridge.dispatch("fetch_media", {"fid": ""})
        self.assertFalse(r["ok"])

    def test_result_save(self):
        with mock.patch.object(web_runtime, "_reveal_export",
                               return_value={"revealed": False, "reason": "unit-test"}) as rev:
            r = self.runtime.save_result("分析结果文本")
        self.assertTrue(r["ok"])
        self.assertEqual(rev.call_count, 1)
        self.assertIn("revealed", r)
        self.assertTrue(r["name"].startswith("ai_analysis_"))
        path = pathlib.Path(r["path"])
        self.assertIn("分析结果文本", path.read_text(encoding="utf-8"))
        path.unlink()

    def test_new_actions_registered(self):
        for a in ("analyze_preview", "ai_analyze", "model_config", "model_save",
                  "result_save", "fetch_media", "open_link"):
            self.assertIn(a, web_bridge.ACTIONS)
        self.assertIn("ai_analyze", web_bridge.ASYNC_ACTIONS)
        self.assertIn("fetch_media", web_bridge.ASYNC_ACTIONS)


if __name__ == "__main__":
    unittest.main()
