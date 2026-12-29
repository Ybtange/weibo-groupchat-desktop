<p align="center"><img src="docs/assets/logo.png" width="92" alt="Speech bubble and bookmark"></p>

# Weibo Chat Desktop

Read group chats and shared Weibo posts on Windows, find the original conversation, or get one summary per day. **Reading and searching need neither an AI key nor permission to send messages.** The interface is in Simplified Chinese.

[Download source ZIP](https://github.com/Ybtange/weibo-groupchat-desktop/archive/refs/heads/main.zip) → [Install](#install-and-run) → [Sign in](#sign-in-with-your-own-account) → [Receive messages](#receive-messages) → [Summarize](#daily-summaries)

[简体中文](README.md) · [Privacy](PRIVACY.md) · [Changelog](CHANGELOG.md) · [Security](SECURITY.md)

This is a third-party client. Scan again when your Weibo session expires. [Usage notes and risks](DISCLAIMER.md)

![Sample book club chat with group list, messages and analysis controls](docs/assets/reader.png)

## Read a post without leaving the chat

Click a supported Weibo post link in chat to open a separate reader while keeping the conversation available. Or choose 微博阅读 in the sidebar, paste a full post URL or numeric MID and press Enter. Shift-click a chat link to use your browser instead.

- **Long posts and reposts:** Available full text expands automatically. The original appears separately. If only a summary loads, try 重试加载全文.
- **Images:** Click a thumbnail for a larger image. Scroll to zoom, drag to pan and double-click for actual size. Press `Esc` to close the active dialog. The reader also tries to load missing images.
- **Without signing in:** Choose 读公开页 to read publicly available posts on Sina News.

## Group chat features

- **Quotes:** Placeholders such as 微博 or 图片 open the related post link or image. When the original cannot be identified, clearly labelled guesses are shown.
- **Videos:** Click a preview to play in a separate window, or open it with the system player. Images can still be zoomed and dragged.
- **Search** the current group's archive with `Ctrl+F`. Select a result to see the surrounding messages.
- **Export** selected messages to a local file, or **summarize** them with a service compatible with OpenAI Chat Completions.

Search uses calendar days. Each analysis day runs from 04:00 to 03:59 the next morning, local time.

<details>
<summary>Search example: finding a discussion about bookmarks</summary>

![Search results for 书签 (bookmark) in the sample chat](docs/assets/search.png)

</details>

## Install and run

1. On 64-bit Windows, install [Python 3.13 (64-bit)](https://www.python.org/downloads/windows/) with the Python Launcher. The ZIP contains source code, not an installer.
2. Extract the entire ZIP into a new folder. Open the folder containing `launch_web.vbs` and `requirements.txt`.
3. Type `powershell` in the File Explorer address bar and press Enter. Run these commands one at a time. Installing dependencies requires a network connection:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-web.txt
.\.venv\Scripts\python.exe -m pip check
```

After `No broken requirements found`, double-click **`launch_web.vbs`**. Use the same launcher next time. An empty first screen is normal; the fictional chats in the screenshot are not included.

## Sign in with your own account

1. Click the **top-left icon** to open 本地扫码登录 (QR sign-in).
2. Scan the code with the Weibo mobile app, check the account and confirm on your phone. You do not need to paste cookies, enter group IDs or type a Weibo password.
3. Wait for **登录成功** on the computer. Mobile approval alone does not confirm desktop sign-in. Credentials and retrieved groups are stored locally in `config.json`.

## Receive messages

**Signed in but no messages?** Automatic reception is off by default. Fetching messages may change read status or offline delivery on other devices. If you accept this:

1. Quit the client. Open **`config.json`** in Notepad, not `config.example.json`. Keep a private backup and protect it like a password.
2. Use `Ctrl+F` to find `allow_realtime_poll` and `auto_receive_on_start`. Change only these two values from `false` to `true`, without quotes. Leave commas and other settings intact.
3. Save and relaunch. Check that the top selector says 全文接收 (full reception). Wait for a sync cycle and select a group on the left. 暂停接收 (pause) persists across restarts.

Reception covers configured groups, not just the selected group. Search only covers locally retrieved messages. Complete historical recovery is not guaranteed.

## Daily summaries

1. Select a group, dates and keywords in AI总结助手 on the right. To export locally without AI, click 导出语料留档 and stop here.
2. Open 模型设置 and save an OpenAI Chat Completions-compatible HTTPS endpoint, model name and API key.
3. Try `每天用一段话总结主要观点和分歧。` (one paragraph per day on key points and disagreements) in 补充命令. Click AI一键分析. Confirmation sends the selected messages and nicknames to your model provider. Review the destination, instructions and full text first.
4. Each day gets a heading. Citations show nicknames; click 查看原文 to check the original message. Choose 保存结果 to keep the report; it is not saved automatically.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| `py` not found or launcher silent | Check Python 3.13 and the Launcher. Run `.\.venv\Scripts\python.exe web_app.py` in the source folder to see the error. |
| Expired QR code or error 21301 | Scan again with the original account. If identity verification fails, keep your settings and archive intact. |
| Reception enabled but no messages | Check pause and sync status. Wait out any cooldown instead of repeatedly retrying. |
| Asked to bind an old archive | Back up first. Only if all records belong to one account, enter its numeric UID locally and scan with that account. |
| Can read but not send | Sending is disabled by default and is not required for reception. Each message still requires confirmation when enabled. |

Before upgrading, quit and back up the entire old folder. Extract the new version separately; it will not inherit records automatically.

## Data and privacy

- `config.json` may contain plain-text credentials. Keep it and the archives in `data/` private. Review exports before sharing.
- Pausing reception stops group queries, not manual post requests. If a send receipt is unclear, check the conversation in Weibo before sending again.

<details>
<summary>Development and testing</summary>

Qt communicates with Python via `QWebChannel` without opening a listening port. Polling and media downloads share a per-account request limit. Run tests offline without personal settings:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

[Contributing](CONTRIBUTING.md) · [Release checklist](ROADMAP.md)

</details>

Project code: [Apache-2.0](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES.md). The AI-assisted icon is not an official Weibo logo.
