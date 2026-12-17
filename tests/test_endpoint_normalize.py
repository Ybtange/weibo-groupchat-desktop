# -*- coding: utf-8 -*-
"""通用端点归一化 + 跨厂商可配性的回归契约。

只做「前缀形态」判断，不维护厂商特判表；全程离线（requests.post 被 mock）。
"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import agent_bridge  # noqa: E402
import llm_client  # noqa: E402
import store  # noqa: E402
import web_bridge  # noqa: E402
import web_runtime  # noqa: E402

CFG = {
    "cookie": "SUB=FAKE_VALUE_ONLY_FOR_TEST",
    "safety": {},
    "llm": {"enabled": True, "base_url": "https://api.deepseek.com",
            "model": "deepseek-flash", "api_key": "sk-test-1234567890",
            "allowed_hosts": [], "timeout_seconds": 30},
}


class FakeResp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


class NormalizeTests(unittest.TestCase):
    def test_base_url_forms_are_completed(self):
        cases = {
            "https://api.deepseek.com": "https://api.deepseek.com/chat/completions",
            "https://api.deepseek.com/": "https://api.deepseek.com/chat/completions",
            "https://api.deepseek.com/v1": "https://api.deepseek.com/v1/chat/completions",
            "https://api.deepseek.com/v1/": "https://api.deepseek.com/v1/chat/completions",
        }
        for raw, want in cases.items():
            got, auto = llm_client.normalize_endpoint(raw)
            self.assertEqual(got, want, raw)
            self.assertTrue(auto, raw)
        self.assertEqual(llm_client.checked_endpoint(CFG["llm"]),
                         "https://api.deepseek.com/chat/completions")

    def test_other_vendor_paths_are_never_rewritten(self):
        paths = [
            "https://api.deepseek.com/chat/completions",
            "https://api.openai.com/v1/chat/completions",
            "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
            "https://open.bigmodel.cn/api/paas/v4/chat/completions",
            "https://api.moonshot.cn/v1/chat/completions",
            "https://ark.cn-beijing.volces.com/api/v3/chat/completions",
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            "https://host.example.com/v1beta/openai",
            "https://host.openai.azure.com/openai/deployments/gpt4o/chat/completions"
            "?api-version=2024-02-01",
        ]
        for raw in paths:
            self.assertEqual(llm_client.normalize_endpoint(raw), (raw, False), raw)
            cfg = dict(CFG["llm"], base_url=raw)
            self.assertEqual(llm_client.checked_endpoint(cfg), raw)

    def test_security_checks_still_apply_after_normalizing(self):
        for raw in ("http://api.deepseek.com", "https://api.deepseek.com:8443/v1",
                    "https://u:p@api.deepseek.com/v1"):
            with self.assertRaises(llm_client.LLMError, msg=raw):
                llm_client.checked_endpoint(dict(CFG["llm"], base_url=raw))
        with self.assertRaises(llm_client.LLMError):
            llm_client.checked_endpoint(
                dict(CFG["llm"], base_url="https://api.other.com",
                     allowed_hosts=["api.deepseek.com"]))
        view = llm_client.endpoint_view(CFG["llm"])
        self.assertEqual(view["host"], "api.deepseek.com")
        self.assertEqual(view["endpoint_path"], "/chat/completions")
        self.assertTrue(view["auto_completed"])
        self.assertNotIn("sk-test", json.dumps(view, ensure_ascii=False))


class RequestBodyTests(unittest.TestCase):
    def _post(self, cfg):
        with mock.patch.object(llm_client.requests, "post") as post:
            post.return_value = FakeResp(200, {
                "choices": [{"message": {"content": "ok"}}]})
            text = llm_client.chat(cfg, [{"role": "user", "content": "语料"}])
        return text, post.call_args

    def test_chat_posts_completed_endpoint_with_default_temperature(self):
        text, args = self._post({"llm": CFG["llm"]})
        self.assertEqual(text, "ok")
        self.assertEqual(args.args[0], "https://api.deepseek.com/chat/completions")
        self.assertEqual(args.kwargs["json"]["temperature"], 0.2)
        self.assertFalse(args.kwargs["json"]["stream"])

    def test_temperature_can_be_tuned_or_omitted(self):
        _, args = self._post({"llm": dict(CFG["llm"], temperature=0.7)})
        self.assertEqual(args.kwargs["json"]["temperature"], 0.7)
        for omit in (None, "null", "omit"):
            _, args = self._post({"llm": dict(CFG["llm"], temperature=omit)})
            self.assertNotIn("temperature", args.kwargs["json"])
        with self.assertRaises(llm_client.LLMError):
            self._post({"llm": dict(CFG["llm"], temperature=3)})

    def test_http_errors_are_actionable_without_echoing_body(self):
        for status, hint in ((400, "temperature"), (404, "chat/completions"),
                             (401, "API 密钥"), (429, "限流")):
            with mock.patch.object(llm_client.requests, "post",
                                   return_value=FakeResp(status, {"error": "sk-test-1234567890"})):
                with self.assertRaises(llm_client.LLMError) as cm:
                    llm_client.chat({"llm": CFG["llm"]},
                                    [{"role": "user", "content": "语料"}])
            self.assertIn(f"HTTP {status}", str(cm.exception))
            self.assertIn(hint, str(cm.exception))
            self.assertNotIn("sk-test", str(cm.exception))


class RuntimeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")
        store.upsert_messages(self.conn, [store.normalize_row(
            {"id": "e1", "content": "群A 消息 仓位与风险", "user": "张三",
             "time": "2026-12-15 08:00:00"}, "gid-e", "群A")])
        self.tmp = tempfile.TemporaryDirectory()
        self.status_path = pathlib.Path(self.tmp.name) / "ai_status.json"
        self.patch = mock.patch.object(web_runtime, "AI_STATUS_PATH", self.status_path)
        self.patch.start()
        self.cfg = json.loads(json.dumps(CFG))
        self.runtime = web_runtime.Runtime(
            self.conn, agent_bridge.load_focus(),
            cfg_loader=lambda: json.loads(json.dumps(self.cfg)),
            config_path=pathlib.Path(self.tmp.name) / "config.json")
        self.bridge = web_bridge.BridgeData(self.conn, agent_bridge.load_focus(),
                                            self.runtime)

    def tearDown(self):
        self.patch.stop()
        self.conn.close()
        self.tmp.cleanup()

    def test_preview_and_confirm_show_real_endpoint(self):
        d = self.bridge.dispatch("analyze_preview", {"group": "群A"})
        self.assertTrue(d["ok"])
        self.assertEqual(d["endpoint"], "api.deepseek.com/chat/completions")
        self.assertTrue(d["endpoint_auto"])
        self.assertNotIn("sk-test", json.dumps(d, ensure_ascii=False))
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("'· 外发端点：' + (d.endpoint || '未配置模型端点')", js)

    def test_status_file_records_completed_path(self):
        with mock.patch.object(web_runtime.llm_client.requests, "post",
                               return_value=FakeResp(200, {
                                   "choices": [{"message": {"content": "要点概览：ok"}}]})) as post:
            preview = self.runtime.analyze_preview({'group':'群A'})
            r = self.bridge.dispatch('ai_analyze', {'snapshot_id':preview['snapshot_id'], 'confirmed':True})
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(post.call_args.args[0],
                         "https://api.deepseek.com/chat/completions")
        s = json.loads(self.status_path.read_text(encoding="utf-8"))
        self.assertEqual(s["endpoint_path"], "/chat/completions")
        self.assertEqual(s["host"], "api.deepseek.com")
        self.assertEqual(s["phase"], "done")
        self.assertNotIn("sk-test", json.dumps(s, ensure_ascii=False))

    def test_model_save_reports_resolved_endpoint(self):
        path = pathlib.Path(self.tmp.name) / "config.json"
        path.write_text(json.dumps({"cookie": "SUB=LOCAL_PLACEHOLDER"}),
                        encoding="utf-8")
        r = self.runtime.model_save({"base_url": "https://api.deepseek.com/v1",
                                     "model": "deepseek-flash", "api_key": "sk-new-1"})
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["resolved_endpoint"], "api.deepseek.com/v1/chat/completions")
        self.assertTrue(r["endpoint_auto"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["llm"]["base_url"],
                         "https://api.deepseek.com/v1")
        self.assertNotIn("sk-new", json.dumps(r, ensure_ascii=False))


class SpecContract(unittest.TestCase):
    def test_four_numbered_specs_describe_auto_completion(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count("<li>端点兼容 OpenAI"), 1)
        spec = html.split('<ol class="spec-list"', 1)[1].split("</ol>", 1)[0]
        self.assertEqual(spec.count("<li>"), 4)
        self.assertIn("无路径或仅 /v1 时自动补", html)
        self.assertIn("llm.temperature", html)
        self.assertIn("base_url 或完整端点均可", html)
        self.assertNotIn("请求固定 temperature=0.2", html)


if __name__ == "__main__":
    unittest.main()
