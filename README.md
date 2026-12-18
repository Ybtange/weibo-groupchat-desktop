<p align="center"><img src="docs/assets/logo.png" width="92" alt="对话气泡与书签"></p>

# 微博群聊桌面客户端 · Weibo Chat Desktop

**在电脑上读群聊、找回原话，决定哪些文字可以交给模型。**

Windows x64 · Python 3.13 · Qt WebEngine · v0.1.0 源码审查版

[English](README_EN.md) · [数据与隐私](PRIVACY.md) · [依赖许可证清单](THIRD_PARTY_NOTICES.md) · [安全报告](SECURITY.md) · [变更记录](CHANGELOG.md) · [公开前检查](ROADMAP.md)

**未发布的源码审查副本｜仅建议断网审阅。** 登录、轮询、历史补齐、媒体和写操作代码仍在。未核实平台书面许可，请勿接入真实账号。配置关闭不等于程序完全断网。本副本使用模拟系统标识，不用于真实系统账号判断。以下功能说明描述设计，不代表授权或安全认证。

> 非官方、仅供个人学习与本机使用的微博群聊归档与阅读工具。与微博平台无任何隶属、授权或合作关系。使用前请先阅读 [DISCLAIMER.md](DISCLAIMER.md)。

一个**本机优先**的桌面客户端：把本人已加入的群聊消息增量同步到本地 SQLite，提供离线检索、引用解析、AI 分析范围设定与一个基于 Qt WebEngine 的现代化阅读界面。凭据、消息与媒体缓存默认全部留在本机；只有使用者显式配置模型接口并逐次确认「AI一键分析」时，才会把该次范围的语料外发到该模型端点。

![虚构读书会的消息流和分析范围](docs/assets/reader.png)

## 从一条消息回到上下文

1. **阅读**：选择群，查看消息与引用。打开图片后滚轮缩放、拖动、双击切换或恢复原尺寸。关闭后约 30 秒内可复用最近一张图，不代表清空磁盘缓存。
2. **检索**：按 `Ctrl+F`，在当前群输入“书签”，点击命中项定位原文。检索只覆盖已入库的记录。
3. **分析**：在右侧选好日期和关键词。导出用于本地留档；模型分析需要单独确认。展开“查看本次实际外发语料和系统指令”核对全文，快照约五分钟有效且限用一次。临时序号不能匿名化昵称和正文。

![在本地历史中查找书签](docs/assets/search.png)

以上截图使用临时内存数据库，人物、群名与对话均为虚构。首次启动不会预置这些消息。项目图标由生成式工具辅助制作，并非微博官方标识。

## 能力边界

| 已实现 | 明确不做 |
|---|---|
| 本地扫码登录（不经过浏览器、不接收密码） | 不提供、不内置、不代扫任何账号凭据 |
| 全群增量自动接收与低频历史补齐 | 不做批量抓取、不绕过风控、不停机轮询他人群 |
| 扁平消息流、引用 chip、日期胶囊、图片/GIF 缩略图、视频预览、附件卡片 | 不解析未加入的群、不提供云端同步 |
| 群昵称 / 微博昵称缓存、链接卡片 | 不使用微博官方 Logo 或暗示官方身份 |
| 离线检索、统计、AI分析范围与语料留档 | 不由 AI 代发消息、不自动回复 |
| AI一键分析（可选模型接口，每次外发二次确认） | 不默认配置任何第三方模型、不自动外发语料 |
| 文本 / 图片发言（默认关闭，需逐条二次确认） | 发送结果未知时不重试、不本地回显 |

## 快速开始

建议使用 Windows 64 位、Python 3.13（含 `pythonw.exe`）。目前仅在已有的 Python 3.13.1 环境做过运行验证；全新环境曾因 Qt 下载耗时中断，尚未完成从零安装验收。Python 3.10–3.12 及其他版本不作兼容性承诺。Qt 系列依赖下载量约 256 MB，实际大小因版本而异。建议在项目目录建立独立 `.venv`，用同一解释器安装、检查和启动；下载中断不等于版本不兼容。

```bat
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-web.txt
.\.venv\Scripts\python.exe -m pip check
```

`requirements.txt` 只有 `requests` 与 `Pillow`；`requirements-web.txt` 是 Qt/WebEngine 新界面所需（约 255 MB 下载，国内可加 `-i https://pypi.tuna.tsinghua.edu.cn/simple`）。

建议在独立的 Python 3.13 虚拟环境安装依赖。安装后断网，在无个人配置的目录运行 `python -m unittest discover -s tests -q`。`launch_web.vbs` 是主入口；本轮审查不使用真实账号。历史搜索按自然日，分析按当日 04:00 至次日 03:59 统计。确认弹窗可展开查看拟提交的模型指令和文本。

### AI 一键分析（可选）

右侧「AI总结助手」里点「AI 分析结果」标题栏的设置图标，填写兼容 OpenAI `chat/completions` 的完整端点、模型 ID 与 Bearer 密钥；国内外主流厂商（DeepSeek、通义千问、GLM、Kimi、豆包、OpenAI、Gemini 兼容层等）均可接入，原生协议与本地 http:// 端点暂不支持。密钥只写入本机 `config.json`，不回显；出口强制 HTTPS / 443，默认只放行接口地址自身的主机，其它主机需在 `llm.allowed_hosts` 显式列出。点「AI一键分析」后先看确认弹层（群 / 日期 / 条数 / 字符数 / 补充命令），确认才外发；分析维度默认包含要点概览，正文按主题分类，具体话题包含不同观点及总结，链接与资料、风险项、待核实项以附注标注。未配置模型时点按钮会给出明确提示，不会发起任何请求。不再读取单独的 `safety.allow_ai_analysis` 字段。旧配置若已有启用的模型，升级前请核对设置；仍须逐次预览并确认才会外发。

**桌面入口：** 本版仅保留 Qt，请双击 `launch_web.vbs` 或使用已安装依赖的 Python 运行 `web_app.py`。客户端限制为单实例。

## 安全契约

- **不监听任何网络端口**：界面与 Python 后端通过 Qt `QWebChannel` 的内部传输通信。
- **凭据不离进程**：`config.json` 只在后端 Runtime 中读取；Cookie 不进入前端数据面、不写入日志、不随导出上下文包外发。
- **最小 Cookie**：仅向固定域名白名单的请求携带必要 Cookie；媒体缓存命中时零请求；403 不重试。
- **URL 白名单**：HTTPS / 443 / 固定域名校验，拒绝任意地址与目录穿越；`media_path` 只接受文件名白名单。
- **附件分类隔离**：`msget` 同一端点返回图片 / GIF / 视频 / 普通文件，按响应头与文件魔数判定类型，落盘扩展名走白名单；图片与 GIF 自动补缩略图（每屏与会话均有上限）、视频先补预览图、点击才下载本体、普通文件需本人点「下载」；所有下载仍占账号级预算，失败即停不重试。
- **请求预算**：账号级 `max_api_requests_per_hour`（默认 180）覆盖轮询与媒体下载；±20% 抖动、5 / 30 / 60 分钟分级冷却；Qt 客户端默认选择全文接收，实际自动查询仍须登录且启用轮询及启动自动接收开关。手动暂停后重启仍保持暂停；全文查询可能影响其他设备的已读或离线同步。
- **写操作铁律**：`safety.allow_message_sending` 默认 `false`（发布示例配置）；开启后仍需本人逐条人工操作、每条二次确认、单次请求不重试。
- **默认配置**：示例关闭自动接收、轮询与发言，模型默认 `llm.enabled=false`。`config.json` 可能保存明文凭据，请勿分享。
- **AI 出口隔离**：模型调用走独立的 `llm_client`，绝不复用带微博 Cookie 的 `collector.safe_post`；`api_key` 不进入前端数据面、日志或异常；HTTPS / 443 / 显式主机白名单、禁止重定向、失败不重试；模型调用不计入微博账号级请求预算。
- **逐次确认**：每次「AI一键分析」都会先展示群、日期、条数、语料字符数与补充命令并要求本人确认；截断语料直接拒绝分析；结果默认只显示在界面，保存 / 复制由本人手动触发。

## 目录结构

```
web_app.py          主入口（PySide6 + QWebEngineView）
permissions.py      集中校验布尔权限；发言需 allow_message_sending=true 且 no_message_sending=false
web/                前端四件套（HTML / CSS / JS / SVG sprite）
web_bridge.py       QWebChannel 桥接：动作分发与 state 推送
web_runtime.py      纯 Python 数据面：能力 / 轮询 / 发送 / 导出 / 登录 / 意图 / AI 分析
llm_client.py       独立模型出口（HTTPS 白名单、密钥不回显、不携带微博 Cookie）
collector.py        采集、轮询、历史补齐、请求预算与冷却
store.py            SQLite(WAL) 存储、未读水位、昵称缓存
quote_parser.py     引用分隔线解析（区分真实发言与引用前文）
intent.py           本地规则意图解析（零联网、零模型调用）
agent_bridge.py     上下文包导出（供本地 AI 工具读取）
single_instance.py  单实例互斥闸门
splash.py           冷启动态（纯 ctypes，无第三方依赖）
launch_web.vbs      主启动器（可移植解释器探测）
tests/              纯逻辑单测（标准库 unittest）
```

`data/`、`output/`、`exports/`、`config.json`、`__pycache__/` 均为运行期产物，由 `.gitignore` 排除。

## 本地验收

```bat
python -m unittest discover -s tests -p "test_*.py" -q
python collector.py doctor
python agent_bridge.py selftest
python p2_probe.py          :: 真实窗口 / 未读角标 / 桥接推送探针
python p3_probe.py          :: 启动器 / 单实例 / 启动态 / 发布目录探针
```

探针使用 `pythonw.exe`，不产生控制台；`p2_probe.py` 不触发外网发言、出码与真实轮询。

## 合规

本项目直连微博 WebIM 的**未公开内部接口**，接口可能随时变更；公开使用可能触及平台服务条款。详见 [DISCLAIMER.md](DISCLAIMER.md) 与 [CONTRIBUTING.md](CONTRIBUTING.md)。

许可证：**Apache License 2.0**，见 [LICENSE](LICENSE)。
