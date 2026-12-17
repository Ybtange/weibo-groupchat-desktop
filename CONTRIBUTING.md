# 贡献指南

## 贡献授权与审查

提交者应确认有权按项目 Apache-2.0 许可提交代码。引入文件、图标或依赖时列明来源、版本、版权方、许可、改动及随附声明。未能确认来源的材料请勿提交。只使用虚构样例；安全问题按 [SECURITY.md](SECURITY.md) 私下报告。当前审查阶段仅在断网空白目录中使用模拟测试，不执行真实登录或联网操作。

## 提交前必做

```bat
python -m unittest discover -s tests -p "test_*.py" -q
python collector.py doctor
python agent_bridge.py selftest
python p3_probe.py
```

新增或修改桥接动作时，必须同步 `tests/test_web_bridge.py` / `tests/test_web_p2.py` 的断言；前端改动需通过 `p2_probe.py` 的真实窗口探针。

## 数据与凭据红线（PR 一律拒绝）

- 不提交 `config.json`、`data/`、`output/`、`exports/` 下的任何运行期文件；
- 不提交真实群名、群 ID、昵称、消息原文、聊天截图、媒体文件或 `.miora` 产物；
- 演示数据只能使用带 `demo` 标记的合成语料；
- 不在代码、注释、测试、文档中写入本机绝对路径或用户名；
- 不把 Cookie / SUB 值放进日志、异常文本或前端 state。

建议提交前运行 `python publish_build.py --check`（若在工作副本根目录）复核发布目录脱敏状态。

## 安全契约变更

以下边界属于项目的核心约定，改动需在 PR 中说明理由并补充测试：

1. 不监听网络端口，桥接只走 Qt 内部 transport；
2. Cookie 只在后端进程内读取，固定域名白名单 + 最小 Cookie；
3. 账号级请求预算、抖动与分级冷却不得移除；
4. 写操作必须逐条人工二次确认、单次请求不重试；
5. URL 校验与文件名白名单不得放宽为任意地址 / 任意路径。

## 代码风格

- Python 3.10+ 兼容，使用 `from __future__ import annotations`；
- 桥接层异常一律兜底为 `{"ok": False, "error": ...}`，不得把异常抛进 Qt 事件循环；
- 纯逻辑层不 import Qt，便于标准库 `unittest` 直接测试；
- 前端 `web/` 不引用 CDN，全部资源内联或本地化。

## 合规

本项目使用微博未公开内部接口，贡献者应阅读 [DISCLAIMER.md](DISCLAIMER.md)，不得贡献绕过风控、批量抓取或自动化发言的能力。
