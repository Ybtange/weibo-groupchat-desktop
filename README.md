<p align="center"><img src="docs/assets/logo.png" width="92" alt="对话气泡与书签"></p>

# 微博群聊桌面客户端 · Weibo Chat Desktop

在 Windows 上阅读本地归档的微博群聊，搜索原消息，按日期和关键词导出或总结对话。

[English](README_EN.md) · [数据与隐私](PRIVACY.md) · [更新记录](CHANGELOG.md) · [安全报告](SECURITY.md)

> **非官方项目，仅供离线评审。** 源码包含调用微博未公开接口的功能，尚未核实平台书面许可。请断网使用模拟数据，不要接入真实账号。详见[免责声明](DISCLAIMER.md)。

<<<<<<< HEAD
![模拟读书会：群列表、聊天记录与分析范围](docs/assets/reader.png)

## 主要功能
=======
> 非官方、仅供个人学习与本机使用的微博群聊归档与阅读工具。与微博平台无任何隶属、授权或合作关系。使用前请先阅读 [DISCLAIMER.md](DISCLAIMER.md)。
>>>>>>> 542c4f278b59d34674acb12c329afe1ab2e20a85

- **阅读**：查看消息、引用和附件，放大或拖动图片，预览视频。
- **搜索**：按 `Ctrl+F` 搜索当前群的本地记录，点击结果跳回原消息，查看前后对话。
- **导出与总结**：按日期和关键词筛选对话。可直接导出到本地，也可配置兼容 OpenAI Chat Completions 的模型进行总结。

历史搜索按自然日计算；分析统计日从当天 04:00 到次日 03:59。

<<<<<<< HEAD
<details>
<summary>查看搜索示例：找回关于“书签”的讨论</summary>

![搜索“书签”并定位原消息](docs/assets/search.png)
=======
## 核心功能

1. **阅读**：选择群，查看消息与引用。打开图片后滚轮缩放、拖动、双击切换或恢复原尺寸。
2. **检索**：按 `Ctrl+F`，在当前群输入“书签”，点击命中项定位原文。检索只覆盖已入库的记录。
3. **分析**：在右侧选好日期和关键词。导出用于本地留档；模型分析需要单独确认。展开“查看本次实际外发语料和系统指令”核对全文，快照约五分钟有效，限用一次。
>>>>>>> 542c4f278b59d34674acb12c329afe1ab2e20a85

</details>

<<<<<<< HEAD
## 安装与启动
=======
以上截图使用临时内存数据库，人物、群名与对话均为虚构。
>>>>>>> 542c4f278b59d34674acb12c329afe1ab2e20a85

建议使用 Windows 64 位和 Python 3.13。将源码解压到新目录，在该目录打开 PowerShell，联网安装依赖：

<<<<<<< HEAD
```powershell
=======

本地扫码登录（不经过浏览器、不接收密码） 
全群增量自动接收与低频历史补齐
扁平消息流、引用 chip、日期胶囊、图片/GIF 缩略图、视频预览、附件卡片
群昵称 / 微博昵称缓存、链接卡片
离线检索、统计、AI分析范围与语料留档
AI一键分析（可选模型接口，每次外发二次确认）
文本 / 图片发言（默认关闭，需逐条二次确认）

## 快速开始

建议使用 Windows 64 位、Python 3.13（含 `pythonw.exe`）。目前仅在已有的 Python 3.13.1 环境做过运行验证；
全新环境曾因 Qt 下载耗时中断，尚未完成从零安装验收。Python 3.10–3.12 及其他版本不作兼容性承诺。Qt 系列依赖下载量约 256 MB，实际大小因版本而异。
建议在项目目录建立独立 `.venv`，用同一解释器安装、检查和启动。
**桌面入口：** 请双击 `launch_web.vbs` 或使用已安装依赖的 Python 运行 `web_app.py`。。

```bat
>>>>>>> 542c4f278b59d34674acb12c329afe1ab2e20a85
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-web.txt
.\.venv\Scripts\python.exe -m pip check
```

安装后断网，双击 `launch_web.vbs` 启动，或运行 `.\.venv\Scripts\python.exe web_app.py`。截图中的群名和消息均为虚构，首次启动不会显示这些记录。

<<<<<<< HEAD
## 数据与隐私
=======
建议在独立的 Python 3.13 虚拟环境安装依赖。在无个人配置的目录运行 `python -m unittest discover -s tests -q`。
历史搜索按自然日，分析按当日 04:00 至次日 03:59 统计。确认弹窗可展开查看拟提交的模型指令和文本。
>>>>>>> 542c4f278b59d34674acb12c329afe1ab2e20a85

- `config.json` 可能包含明文凭据。请勿分享该文件、`data/` 中的聊天记录和缓存，或未经核对的导出文件。
- 示例配置默认关闭轮询、自动接收、发言和模型分析。关闭这些选项不等于断网。全文查询可能影响其他设备的已读状态或离线收取。
- 本地导出不调用模型。使用 AI 分析时，可在确认窗口核对接收端点、系统指令和拟发送的全文。每次确认后才会发送，昵称和正文仍可能包含个人信息。

<<<<<<< HEAD
<details>
<summary>开发与测试</summary>

Qt 界面通过 `QWebChannel` 与 Python 后端通信，不监听任何网络端口。轮询与媒体下载共用账号级请求预算。请在无个人配置的目录中断网运行测试：
=======
右侧「AI总结助手」里点「AI 分析结果」标题栏的设置图标，填写兼容 OpenAI `chat/completions` 的完整端点、模型 ID 与 Bearer 密钥；国内外主流厂商（DeepSeek、通义千问、GLM、Kimi、豆包、OpenAI、Gemini 兼容层等）均可接入，原生协议与本地 http:// 端点暂不支持。
密钥只写入本机 `config.json`，不回显；出口强制 HTTPS / 443，默认只放行接口地址自身的主机，其它主机需在 `llm.allowed_hosts` 显式列出。
点「AI一键分析」后先看确认弹层（群 / 日期 / 条数 / 字符数 / 补充命令），确认才外发；分析维度默认包含要点概览，正文按主题分类，具体话题包含不同观点及总结，链接与资料、风险项、待核实项以附注标注。
未配置模型时点按钮会给出明确提示，不会发起任何请求。
>>>>>>> 542c4f278b59d34674acb12c329afe1ab2e20a85

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

[贡献指南](CONTRIBUTING.md) · [发布检查表](ROADMAP.md)

</details>

<<<<<<< HEAD
项目代码采用 [Apache-2.0](LICENSE) 许可。另见[第三方组件声明](THIRD_PARTY_NOTICES.md)。项目图标由生成式工具辅助制作，非微博官方标识。
=======
```bat
python -m unittest discover -s tests -p "test_*.py" -q
python collector.py doctor
python agent_bridge.py selftest
python p2_probe.py          :: 真实窗口 / 未读角标 / 桥接推送探针
python p3_probe.py          :: 启动器 / 单实例 / 启动态 / 发布目录探针
```

探针使用 `pythonw.exe`，不产生控制台；`p2_probe.py` 不触发外网发言、出码与真实轮询。

## 合规

本项目直连微博 WebIM 接口，该接口存在的风险包含**未公开**及**可能随时变更**。详见 [DISCLAIMER.md](DISCLAIMER.md) 与 [CONTRIBUTING.md](CONTRIBUTING.md)。

许可证：**Apache License 2.0**，见 [LICENSE](LICENSE)。
>>>>>>> 542c4f278b59d34674acb12c329afe1ab2e20a85
