# Weibo Chat Desktop

[简体中文](README.md) · [Privacy](PRIVACY.md) · [Licensing](THIRD_PARTY_NOTICES.md) · [Security](SECURITY.md)

**Unreleased source review snapshot for Windows. Unofficial, not endorsed by Weibo.**

A Qt desktop reader for local SQLite archives, with search, quoted messages and optional analysis through a compatible model provider. No account, chat history or hosted model is included.

## Offline review

Use a clean Windows x64 directory with Python 3.13. Testing so far used an existing Python 3.13.1 environment. A fresh install was interrupted while downloading Qt (about 256 MB for Qt dependencies); other Python versions and the full clean install are not yet verified. Use the same interpreter for installation and launch. Package installation requires a package index. Disconnect before testing. Do not copy personal configuration or data into this checkout.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-web.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
.\.venv\Scripts\python.exe web_app.py --auto-quit
```

The example disables automatic polling, sending and model analysis. **This is not a network sandbox.** Unofficial platform adapters remain in the source. No written permission has been verified. Do not activate them pending review of the [service agreement](https://weibo.com/signup/v5/protocol). System IDs are synthetic. Cross-device read effects remain unresolved.

History uses calendar dates. Analysis days begin at 04:00 local time. Before any authorized model use, review the exact proposed prompt and text, the endpoint and provider retention practices. Local files can include plain-text credentials and personal content. Never attach them to issues.

Apache-2.0 covers eligible project code only. Platform rights, third-party libraries and chat content are excluded. See [release blockers](ROADMAP.md) and [contribution rules](CONTRIBUTING.md).
