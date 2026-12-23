<p align="center"><img src="docs/assets/logo.png" width="92" alt="Speech bubble and bookmark"></p>

# Weibo Chat Desktop

Read locally archived Weibo group chats on Windows. Find messages in context, then filter by date or keyword to export or summarize a conversation.

[简体中文](README.md) · [Privacy](PRIVACY.md) · [Changelog](CHANGELOG.md) · [Security](SECURITY.md)

> **Unofficial project for offline review only.** The code uses undocumented Weibo APIs. Written permission from Weibo has not been verified. Use fictional data offline, not a real account. See the [disclaimer](DISCLAIMER.md).

![Sample book club chat with group list, messages and analysis controls](docs/assets/reader.png)

## Features

- **Read** messages, quotes and attachments. Zoom and pan images or preview videos.
- **Search** the current group's archive with `Ctrl+F`. Select a result to see the surrounding messages.
- **Export** selected messages to a local file, or **summarize** them with a service compatible with OpenAI Chat Completions.

Search uses calendar days. Each analysis day runs from 04:00 to 03:59 the next morning, local time.

<details>
<summary>Search example: finding a discussion about bookmarks</summary>

![Search results for 书签 (bookmark) in the sample chat](docs/assets/search.png)

</details>

## Install and run

**Upgrading to 0.1.1:** Use a new folder and keep your old archive intact. List each allowed model host by its exact hostname. New local images require an explicit upload URL. If login does not return a trustworthy account ID, the app leaves the old archive unbound.

Use Windows x64 and Python 3.13. Extract the source into a new folder. Open PowerShell there and install the dependencies online:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-web.txt
.\.venv\Scripts\python.exe -m pip check
```

Disconnect from the network, then double-click `launch_web.vbs` or run `.\.venv\Scripts\python.exe web_app.py`. The interface is in Simplified Chinese. The fictional chats shown above are not included.

## Data and privacy

- `config.json` may contain plain-text credentials. Keep it and the archives in `data/` private. Review exports before sharing.
- The sample configuration disables polling, automatic reception, sending and AI analysis. It does not block network access. Fetching full messages may affect read status or offline delivery on other devices.
- Local exports do not call a model. Before each AI request, review the endpoint, instructions and full text. Only confirmation sends the request. Names and messages may still identify people.

<details>
<summary>Development and testing</summary>

Qt communicates with Python via `QWebChannel` without opening a listening port. Polling and media downloads share a per-account request limit. Run tests offline without personal settings:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

[Contributing](CONTRIBUTING.md) · [Release checklist](ROADMAP.md)

</details>

Project code: [Apache-2.0](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES.md). The AI-assisted icon is not an official Weibo logo.
