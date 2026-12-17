# -*- coding: utf-8 -*-
"""发言闭环回归：服务端失败响应不得误报成功；发送后只读核对不重发。

全部使用内存库与桩，不发起任何网络请求、不写真实库或审计文件。
"""
from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import agent_bridge  # noqa: E402
import collector  # noqa: E402
import store  # noqa: E402
import web_bridge  # noqa: E402
import web_runtime  # noqa: E402


def cfg() -> dict:
    return {"cookie": "SUB=FAKE", "safety": {"allow_message_sending": True, "no_message_sending": False},
            "send_payload_mode": "form", "groups": [{"id": "1001", "name": "群A"}]}


class FakeResp:
    def __init__(self, payload, status=200):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


def run_send(payload) -> tuple[dict | None, Exception | None, list]:
    """返回 (结果, 异常, 审计记录)；safe_post 计数由调用方断言。"""
    audit: list = []
    with mock.patch.object(collector, "safe_post", return_value=FakeResp(payload)) as post, \
         mock.patch.object(collector, "_append_audit", side_effect=audit.append):
        try:
            r = collector.send_message(cfg(), {"id": "1001", "name": "群A"}, "测试消息")
            return r, None, audit, post
        except collector.CollectorError as e:
            return None, e, audit, post


class SendVerdictTests(unittest.TestCase):
    def test_explicit_success_is_accepted(self):
        r, err, audit, post = run_send({"result": True})
        self.assertIsNone(err)
        self.assertTrue(r["ok"])
        self.assertEqual(r["verdict"], "accepted")
        self.assertEqual(audit[0]["verdict"], "accepted")
        self.assertEqual(post.call_count, 1, "写操作必须是单次请求")

    def test_result_false_is_not_reported_as_success(self):
        r, err, audit, post = run_send({"result": False, "error_code": 0})
        self.assertIsNone(r)
        self.assertIsInstance(err, collector.StopSafely)
        self.assertIn("拒绝", str(err))
        self.assertEqual(audit[0]["verdict"], "rejected")
        self.assertFalse(audit[0]["ok"])
        self.assertEqual(post.call_count, 1)

    def test_ok_zero_and_error_code_are_not_success(self):
        for payload in ({"ok": 0}, {"error_code": 10001, "error": "forbidden"},
                        {"errno": "20001"}):
            with self.subTest(payload=payload):
                r, err, audit, _ = run_send(payload)
                self.assertIsNone(r, payload)
                self.assertIsInstance(err, collector.StopSafely)
                self.assertEqual(audit[0]["verdict"], "rejected")

    def test_unknown_response_shape_is_unknown_not_success(self):
        """旧实现「取不到错误码就默认 0」会把无成功标志的响应当成功。"""
        r, err, audit, _ = run_send({"msg": "sent maybe"})
        self.assertIsNone(r)
        self.assertIsInstance(err, collector.StopSafely)
        self.assertIn("成功标志", str(err))
        self.assertEqual(audit[0]["verdict"], "unknown")
        self.assertFalse(audit[0]["ok"])

    def test_audit_never_contains_credentials_or_body(self):
        _, _, audit, _ = run_send({"result": True})
        self.assertNotIn("SUB=FAKE", str(audit))
        self.assertNotIn("测试消息", str(audit))
        self.assertTrue(audit[0]["retried"] is False)


class VerifySentTests(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")
        self.runtime = web_runtime.Runtime(self.conn, agent_bridge.load_focus(),
                                           cfg_loader=cfg)
        self.runtime.receive_mode = 'full'
        self.data = web_bridge.BridgeData(self.conn, agent_bridge.load_focus(),
                                          self.runtime)

    def tearDown(self):
        self.conn.close()

    def _insert(self, text: str) -> None:
        row = store.normalize_row(
            {"id": "999", "content": text, "user": "张三",
             "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
            "1001", "群A")
        store.upsert_messages(self.conn, [row])

    def test_confirmed_when_message_came_back(self):
        with mock.patch.object(collector, 'send_message', return_value={'mid':'999'}):
            receipt = self.runtime.send('1001', '测试消息')
        self._insert("测试消息")
        with mock.patch.object(self.runtime, "poll",
                               return_value={"ok": True, "new_total": 1,
                                             "results": []}) as poll, \
             mock.patch.object(collector, "send_message") as send:
            r = self.data.dispatch('send_verify', {'group':'1001', 'ticket':receipt['ticket']})
        self.assertTrue(r["ok"])
        self.assertTrue(r["confirmed"])
        self.assertIn("确认", r["note"])
        poll.assert_called_once_with('1001')
        send.assert_not_called()

    def test_require_sender_and_attachment_without_mid(self):
        self.runtime._cfg_loader = lambda: dict(cfg(), self_uid='123')
        for i, (sender, media, expected) in enumerate([('234', [], False), ('123', [], False), ('123', [{'fid':'f'}], True)]):
            with mock.patch.object(collector, 'send_message', return_value={}):
                receipt = self.runtime.send('1001', 'ok', fids=['f'])
            row = store.normalize_row({'mid':str(200+i), 'from_uid':sender, 'content':'ok', 'media':media,
                'time':datetime.now().strftime('%Y-%m-%d %H:%M:%S')}, '1001', '群A')
            store.upsert_messages(self.conn,[row])
            with mock.patch.object(self.runtime,'poll',return_value={'ok':True}):
                self.assertEqual(self.runtime.verify_sent('1001', ticket=receipt['ticket'])['confirmed'], expected)
                self.assertFalse(self.runtime.verify_sent('1001', ticket=receipt['ticket'])['confirmed'])

    def test_unconfirmed_note_warns_against_resending(self):
        with mock.patch.object(self.runtime, "poll",
                               return_value={"ok": True, "new_total": 0, "results": []}), \
             mock.patch.object(collector, "send_message") as send:
            r = self.data.dispatch("send_verify", {"group": "群A", "text": "测试消息"})
        self.assertFalse(r["confirmed"])
        self.assertIn("切勿重复发送", r["note"])
        send.assert_not_called()

    def test_poll_failure_is_reported_without_claiming_success(self):
        with mock.patch.object(self.runtime, "poll",
                               return_value={"ok": False, "error": "实时同步未启用"}):
            r = self.runtime.verify_sent("群A", "测试消息")
        self.assertFalse(r["confirmed"])
        self.assertIn("核对未完成", r["note"])

    def test_action_is_registered_as_async(self):
        self.assertIn("send_verify", web_bridge.ACTIONS)
        self.assertIn("send_verify", web_bridge.ASYNC_ACTIONS)


if __name__ == "__main__":
    unittest.main()
