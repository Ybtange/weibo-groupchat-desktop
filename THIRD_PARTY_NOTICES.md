# 依赖许可证清单与发布判断

2026-12-17｜Windows 本机 Python 3.13 安装包元数据快照。依据 requirements.txt、requirements-web.txt、requirements-dev.txt 和 importlib.metadata。版本是观察值，不是锁文件。范围为源码，不附带解释器、wheel、Qt DLL、Chromium 或用户资源。

## 依赖许可证清单

|组件|本机版本|许可或选项|关系及复核动作|
|---|---|---|---|
|requests|2.33.1|Apache-2.0|直接；再分发保留许可、声明、适用 NOTICE 并标明改动|
|Pillow|12.2.0|MIT-CMU|直接；保留许可和版权，另查二进制编解码库|
|PySide6_WebEngine|6.12.1.140|LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only|直接；绑定层，不等同于整个浏览器引擎|
|PySide6_Addons、PySide6_Essentials、shiboken6|各 6.12.1|同上|间接；逐模块核实，不能假设所有模块均可按 LGPL 发布|
|markdown-it-py|4.2.0|MIT|直接；保留许可与版权|
|mdurl|0.1.2|MIT|间接；同上|
|certifi|2026.2.25|MPL-2.0|间接；分发受覆盖文件及修改时履行文件级源码义务|
|charset-normalizer、urllib3|3.4.7、2.6.3|MIT|间接；保留许可与版权|
|idna|3.11|BSD-3-Clause|间接；保留声明、免责及非背书要求|
|pytest|要求 >=7.0，未核得安装版|待锁版核对|可选开发依赖；当前使用标准库 unittest，不纳入运行包|
|Qt WebEngine / Chromium|实际打包版本待定|按所选版本及各组件分别核查|嵌套组件；本次不随源码分发|

## 风险说明

1. 仓库含 Apache-2.0 文本。发布人仍须确认原创代码、内联 SVG、外来片段及贡献授权，保留上游署名、许可和适用 NOTICE；改动第三方文件应标注修改。无版权标头不等于无权利人。未在本审查包中附带平台表情图、头像或真实截图。
2. Qt 绑定元数据给出多项许可选项，不等于所有底层模块都可任选。二进制分发前必须按实际组件核对适用许可、版权声明、相应源码提供、可替换或重新链接和调试权利，检查 Chromium 及编解码组件。仅链接上游首页不构成完整履约。未完成前不发安装包。
3. [微博服务使用协议](https://weibo.com/signup/v5/protocol) 1.3.2、1.4、4.5、5.5.1 对程序获取内容、自动化和平台资料使用设限。群聊具体适用范围及授权未确认。默认关闭不等于获得授权，代码许可不覆盖平台服务。
4. 公开候选将真实匹配标识替为模拟值，系统账号识别仅供测试。原构建目录没有继承本次修订，不得作为发布源。

## 替选建议

优先按独立离线阅读器评审：仅处理合法取得的本地资料，移除未授权的登录、自动同步、发言、媒体拉取及相关教程后重新测试。另一条路径是先取得涵盖用途和分发方式的书面许可，再使用获准接口。Qt 合规成本不可接受时维持仅源码交付，或评估不嵌入浏览器的界面。若来源证据缺失则停止发布，保留原工作副本，弃用该候选版本。

复核依据：[Qt 开源义务](https://www.qt.io/development/open-source-lgpl-obligations)、[Qt WebEngine 许可索引](https://doc.qt.io/qt-6/qtwebengine-licensing.html)、[Apache 2.0](LICENSE)。索引供复核，不代替对应版本随包的 LICENSES。未完成逐个嵌套组件审计。仅供维护者和法务复核，不是法律意见或安全认证。
