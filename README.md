<p align="center"><img src="docs/assets/logo.png" width="92" alt="对话气泡与书签"></p>

# 微博群聊桌面客户端 · Weibo Chat Desktop

在 Windows 上阅读本地归档的微博群聊，搜索原消息，按日期和关键词导出或总结对话。

[English](README_EN.md) · [数据与隐私](PRIVACY.md) · [更新记录](CHANGELOG.md) · [安全报告](SECURITY.md)

> **非官方项目，仅供离线评审。** 源码包含调用微博未公开接口的功能，尚未核实平台书面许可。请断网使用模拟数据，不要接入真实账号。详见[免责声明](DISCLAIMER.md)。

![模拟读书会：群列表、聊天记录与分析范围](docs/assets/reader.png)

## 主要功能

- **阅读**：查看消息、引用和附件，放大或拖动图片，预览视频。
- **搜索**：按 `Ctrl+F` 搜索当前群的本地记录，点击结果跳回原消息，查看前后对话。
- **导出与总结**：按日期和关键词筛选对话。可直接导出到本地，也可配置兼容 OpenAI Chat Completions 的模型进行总结。

历史搜索按自然日计算；分析统计日从当天 04:00 到次日 03:59。

<details>
<summary>查看搜索示例：找回关于“书签”的讨论</summary>

![搜索“书签”并定位原消息](docs/assets/search.png)

</details>

## 安装与启动

**0.1.1 升级提示**：请解压到新目录，不要覆盖旧归档。模型白名单需逐项填写完整主机名；未配置上传地址时不会附加本地新图片。若登录未返回可信的本人标识，旧归档不会自动绑定。

建议使用 Windows 64 位和 Python 3.13。将源码解压到新目录，在该目录打开 PowerShell，联网安装依赖：

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-web.txt
.\.venv\Scripts\python.exe -m pip check
```

安装后断网，双击 `launch_web.vbs` 启动，或运行 `.\.venv\Scripts\python.exe web_app.py`。截图中的群名和消息均为虚构，首次启动不会显示这些记录。

## 数据与隐私

- `config.json` 可能包含明文凭据。请勿分享该文件、`data/` 中的聊天记录和缓存，或未经核对的导出文件。
- 示例配置默认关闭轮询、自动接收、发言和模型分析。关闭这些选项不等于断网。全文查询可能影响其他设备的已读状态或离线收取。
- 本地导出不调用模型。使用 AI 分析时，可在确认窗口核对接收端点、系统指令和拟发送的全文。每次确认后才会发送，昵称和正文仍可能包含个人信息。

<details>
<summary>开发与测试</summary>

Qt 界面通过 `QWebChannel` 与 Python 后端通信，不监听任何网络端口。轮询与媒体下载共用账号级请求预算。请在无个人配置的目录中断网运行测试：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

[贡献指南](CONTRIBUTING.md) · [发布检查表](ROADMAP.md)

</details>

项目代码采用 [Apache-2.0](LICENSE) 许可。另见[第三方组件声明](THIRD_PARTY_NOTICES.md)。项目图标由生成式工具辅助制作，非微博官方标识。
