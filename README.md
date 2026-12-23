<p align="center"><img src="docs/assets/logo.png" width="92" alt="对话气泡与书签"></p>

# 微博群聊桌面客户端 · Weibo Chat Desktop

在 Windows 上看微博群聊、找回原消息，也可以把几天的讨论整理成每天一段的摘要。**只想看消息和搜索？不需要配置 AI，也不需要开启发言。**

[下载源码 ZIP](https://github.com/Ybtange/weibo-groupchat-desktop/archive/refs/heads/main.zip) → [安装并启动](#安装与启动) → [扫码登录](#用自己的微博账号扫码) → [开启接收](#开始接收消息) → [使用总结助手](#按天总结群聊)

[English](README_EN.md) · [数据与隐私](PRIVACY.md) · [更新记录](CHANGELOG.md) · [安全报告](SECURITY.md)

> **这是非官方客户端。** 项目使用未公开接口，平台许可尚未核实。未获许可前仅供离线评审，以下联网步骤仅适用于已获许可的环境。详见[免责声明](DISCLAIMER.md)。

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

1. 准备 Windows 64 位电脑，安装 [Python 3.13（64 位）](https://www.python.org/downloads/windows/)，保留 Python Launcher。上方下载的是源码，不是安装程序。
2. 将 ZIP **全部解压**到新文件夹。逐层打开，直到能看到 `launch_web.vbs` 和 `requirements.txt`。
3. 点击文件资源管理器的地址栏，输入 `powershell`，按回车。依次运行下面三行，首次安装需要联网：

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-web.txt
.\.venv\Scripts\python.exe -m pip check
```

看到 `No broken requirements found` 后，双击 **`launch_web.vbs`**。以后也直接双击，不用重复安装。首次打开没有聊天记录是正常的，截图使用的是虚构数据。

## 用自己的微博账号扫码

1. 点击窗口**左上角的图标**，打开「本地扫码登录」。
2. 用手机微博 App 的「扫一扫」扫描二维码，核对账号后在手机上确认。不用手动复制 Cookie、填写群号或输入微博密码。
3. 等电脑端显示「登录成功」。客户端会把登录信息和读取到的群列表保存到本机 `config.json`。手机确认不等于电脑已经登录成功。

## 开始接收消息

**登录成功但没有新消息？** 开源版默认关闭自动接收。全文接收可能改变其他设备的已读状态或离线收取。如果接受这一影响：

1. 退出客户端，用记事本打开程序目录里的 **`config.json`**，不是 `config.example.json`。先在本机备份，并像保护密码一样保管备份。
2. 按 `Ctrl+F` 分别找到 `allow_realtime_poll` 和 `auto_receive_on_start`，把这两项右侧的 `false` 改为 `true`。只改这两个值，不加引号，不改逗号或其他设置。
3. 保存并重启，确认顶部接收模式是「全文接收」。等一轮同步后，在左侧选群，中间查看消息。选择「暂停接收」可停止查询，重启后仍会保持暂停。

接收范围是配置中的群，不只是正在看的群。只能搜索实际同步到本机的记录，不保证找回全部历史。

## 按天总结群聊

1. 选群，在右侧「AI总结助手」中设置日期和关键词。**不想外发消息**，点「导出语料留档」即可。
2. 如需 AI，打开「模型设置」，填写兼容 OpenAI Chat Completions 的 HTTPS 接口地址、模型名称和 API Key，保存。
3. 在「补充命令」里试试：**每天用一段话总结主要观点和分歧。** 点「AI一键分析」，核对接收地址、指令和拟发送的全文后再确认。
4. 每天的日期放在段首，引用显示昵称。点「查看原文」核对消息。想留存报告，点「保存结果」，否则不会自动保存。

## 遇到问题？

| 现象 | 先这样检查 |
| --- | --- |
| 找不到 `py` 或双击没反应 | 检查 Python 3.13 和 Launcher 是否已安装。在源码目录运行 `.\.venv\Scripts\python.exe web_app.py` 查看错误。 |
| 二维码过期或提示 21301 | 点击左上角图标，用原账号重新扫码。若无法核验身份，不要删除配置或清空归档。 |
| 开启接收后仍无新消息 | 检查是否暂停，查看同步状态。若提示冷却，请等待结束，不要连续重试。 |
| 提示绑定旧归档 | 先备份。只有确认全部旧记录属于同一账号时，才在本机按提示输入原账号数字 UID，用原账号扫码核验。 |
| 能收但不能发 | 发言默认关闭，接收不需要开启发送权限。启用发言后仍需逐条确认。 |

升级前请退出客户端并备份整个旧目录。新版本另行解压，不会自动继承旧记录。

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
