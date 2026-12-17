# -*- coding: utf-8 -*-
"""AI 分析状态可观测性 + 右栏文案/输入框的回归契约。

全程离线：模型 POST 被 mock，状态文件写入临时目录，不碰真实 config.json。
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
import store  # noqa: E402
import web_bridge  # noqa: E402
import web_runtime  # noqa: E402

CFG = {
    "cookie": "SUB=FAKE_VALUE_ONLY_FOR_TEST",
    "safety": {},
    "llm": {"enabled": True, "base_url": "https://api.example.com/v1/chat/completions",
            "model": "test-model", "api_key": "sk-test-1234567890",
            "timeout_seconds": 30, "allowed_hosts": []},
}


class FakeResp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


class AIStatusTests(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")
        rows = [store.normalize_row(
            {"id": f"s{i}", "content": f"群A 消息{i} 仓位与风险", "user": "张三",
             "time": f"2026-12-15 {8 + i:02d}:00:00"}, "gid-s", "群A")
            for i in range(5)]
        store.upsert_messages(self.conn, rows)
        self.tmp = tempfile.TemporaryDirectory()
        self.status_path = pathlib.Path(self.tmp.name) / "ai_status.json"
        self.patch = mock.patch.object(web_runtime, "AI_STATUS_PATH", self.status_path)
        self.patch.start()
        self.cfg = json.loads(json.dumps(CFG))
        self.runtime = web_runtime.Runtime(
            self.conn, agent_bridge.load_focus(),
            cfg_loader=lambda: json.loads(json.dumps(self.cfg)))
        self.bridge = web_bridge.BridgeData(self.conn, agent_bridge.load_focus(),
                                            self.runtime)

    def tearDown(self):
        self.patch.stop()
        self.conn.close()
        self.tmp.cleanup()

    def _file(self) -> dict:
        return json.loads(self.status_path.read_text(encoding="utf-8"))

    def test_action_registered_and_idle_status_is_local(self):
        self.assertIn("ai_status", web_bridge.ACTIONS)
        self.assertNotIn("ai_status", web_bridge.ASYNC_ACTIONS)
        d = self.bridge.dispatch("ai_status")
        self.assertTrue(d["ok"])
        self.assertFalse(d["running"])
        self.assertEqual(d["phase"], "idle")
        self.assertNotIn("sk-test", json.dumps(d))

    def test_success_writes_done_status_without_secrets_or_corpus(self):
        resp = FakeResp(200, {"choices": [{"message": {"content": "要点概览：ok"}}]})
        with mock.patch.object(web_runtime.llm_client.requests, "post", return_value=resp):
            preview = self.runtime.analyze_preview({'group':'群A'})
            r = self.bridge.dispatch('ai_analyze', {'snapshot_id':preview['snapshot_id'], 'confirmed':True})
        self.assertTrue(r["ok"], r.get("error"))
        s = self._file()
        self.assertFalse(s["running"])
        self.assertEqual(s["phase"], "done")
        self.assertEqual(s["host"], "api.example.com")
        self.assertEqual(s["endpoint_path"], "/v1/chat/completions")
        self.assertEqual(s["model"], "test-model")
        self.assertEqual(s["timeout_seconds"], 30)
        self.assertGreater(s["chars"], 0)
        self.assertGreater(s["result_chars"], 0)
        self.assertEqual(s["last_error"], "")
        blob = json.dumps(s, ensure_ascii=False)
        for secret in ("sk-test", "SUB=", "群A 消息", "要点概览：ok"):
            self.assertNotIn(secret, blob)
        self.assertEqual(self.bridge.dispatch("ai_status")["phase"], "done")

    def test_http_error_is_visible_in_status_file(self):
        with mock.patch.object(web_runtime.llm_client.requests, "post",
                               return_value=FakeResp(404, {"error": "sk-test-1234567890"})):
            preview = self.runtime.analyze_preview({'group':'群A'})
            r = self.runtime.ai_analyze({'snapshot_id':preview['snapshot_id'], 'confirmed':True})
        self.assertFalse(r["ok"])
        s = self._file()
        self.assertEqual(s["phase"], "error")
        self.assertFalse(s["running"])
        self.assertIn("HTTP 404", s["last_error"])
        self.assertNotIn("sk-test", json.dumps(s, ensure_ascii=False))
        self.assertTrue(s["finished_at"])

    def test_refusal_also_closes_status(self):
        self.cfg["llm"] = {}
        r = self.runtime.ai_analyze({"group": "群A"})
        self.assertFalse(r["ok"])
        s = self._file()
        self.assertEqual(s["phase"], "error")
        self.assertIn("模型设置", s["last_error"])
        self.assertFalse(s["running"])


class RightRailContract(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.css = (ROOT / "web" / "style.css").read_text(encoding="utf-8")

    def test_scope_label_renamed_without_changing_mode_values(self):
        self.assertIn('<option value="own">不含引用原文</option>', self.html)
        self.assertIn('<option value="full">含引用原文</option>', self.html)
        self.assertIn("'不含引用原文'", self.js)
        self.assertIn("content_mode: $('scopeMode').value || 'own'", self.js)

    def test_composer_is_multiline_and_larger(self):
        self.assertIn('<textarea id="aiText" rows="3"', self.html)
        self.assertNotIn('<input id="aiText"', self.html)
        self.assertIn(".ai-compose textarea{", self.css)
        self.assertIn("height:72px", self.css)
        self.assertIn("e.key === 'Enter' && !e.shiftKey", self.js)

    def test_analysis_progress_and_failure_are_visible(self):
        for token in ("startAiStatusPoll", "stopAiStatusPoll", "call('ai_status')",
                      "__diagAiStatus", "正在分析 · 已 ", "分析未完成："):
            self.assertIn(token, self.js)
        self.assertIn("$('resultText').textContent = '分析未完成：'", self.js)


if __name__ == "__main__":
    unittest.main()
