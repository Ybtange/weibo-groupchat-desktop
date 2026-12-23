# -*- coding: utf-8 -*-
"""前端回归测试入口：将 tests/frontend_qa.js 纳入 unittest discover。

零外部依赖，使用 Node 内置 vm + 最小 DOM 桩，全程离线（QWebChannel 由内存桩替代）。
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
JS = ROOT / "tests" / "frontend_qa.js"


def find_node() -> str | None:
    env = os.environ.get("NODE_EXE")
    if env and pathlib.Path(env).is_file():
        return env
    candidates = []
    candidates += [p for p in (shutil.which("node"),) if p]
    for exe in candidates:
        try:
            r = subprocess.run([exe, "--version"], capture_output=True, timeout=10)
            if r.returncode == 0:
                return exe
        except (OSError, subprocess.SubprocessError):
            continue
    return None


class FrontendQaTests(unittest.TestCase):
    def test_frontend_interaction_contract(self):
        node = find_node()
        if not node:
            self.skipTest("未找到可用 Node 运行时")
        r = subprocess.run([node, str(JS)], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-1200:])
        lines = [ln for ln in r.stdout.splitlines() if ln.strip().startswith("{")]
        self.assertTrue(lines, f"前端探针无输出：{r.stderr[-600:]}")
        data = json.loads(lines[-1])
        self.assertTrue(data.get("ok"), data.get("error"))
        for case in ("send_click_confirmed", "in_flight_dedupe",
                     "enter_send_confirmed", "empty_message_blocked",
                     "ai_confirm_preserved", "html_escape", "csp_meta", "unconfigured_picture_blocked"):
            self.assertIn(case, data["cases"])


if __name__ == "__main__":
    unittest.main()
