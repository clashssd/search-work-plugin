# Search Work — Plugin for Uni-Hub

AI-powered job search, resume management, site vault (cookies/credentials),
headless automation, career analytics, and Telegram bot.

## Requirements

- **Windows x64**
- **Python 3.10+** on PATH (`python3` must be callable from a shell)
- Network access on first run (auto-installs dependencies)

## Install

### Via Uni-Hub marketplace (recommended)

1. Open Uni-Hub → **Settings** → **Plugins** → **Install from marketplace**
2. Find **Search Work** in the **Windows** section
3. Click **Install**

The hub downloads the source archive from this repo, extracts it, and
registers the plugin. On first run, the plugin auto-installs its
Python dependencies (FastAPI, Playwright, etc.) via `deps_check.py`.

### Manual

```powershell
# 1. Clone or download this repo
git clone https://github.com/clashssd/search-work-plugin.git

# 2. Copy into your Uni-Hub plugins directory
Copy-Item -Recurse .\search-work-plugin\* "$env:LOCALAPPDATA\Uni-Hub\plugins\search-work\"

# 3. Restart Uni-Hub
```

## What auto-installs on first run

`backend/deps_check.py` detects missing packages and pip-installs:

| Package | Purpose |
|---------|---------|
| fastapi | HTTP server |
| uvicorn | ASGI runner |
| httpx | HTTP client |
| cryptography | AES-GCM config encryption |
| playwright | Headless browser automation |
| pydantic | Data validation |
| starlette | ASGI framework |
| anyio | Async runtime |
| Playwright Chromium | Browser binary (~150 MB download) |

First launch will take 1-3 minutes while dependencies download.

## Plugin layout

```
search-work/
├── manifest.json          # Plugin manifest (runtime: python)
├── backend/
│   ├── main.py            # FastAPI server entry point
│   ├── agent.py           # AI agent system
│   ├── ai_test.py         # AI test module
│   ├── automation.py      # Headless browser automation
│   ├── career.py          # Career analytics
│   ├── crypto.py          # AES-GCM helpers
│   ├── deps_check.py      # Auto-install dependencies
│   ├── resume.py          # Resume management
│   ├── tg_bot.py          # Telegram bot
│   ├── tools.py           # Utility functions
│   ├── vault.py           # Cookie/credential vault
│   └── workbench.py       # Workbench module
└── ui/
    ├── index.html         # Plugin UI entry
    ├── app.js             # Frontend logic
    ├── styles.css
    ├── icons.js
    └── assets/
```

## How it works

- `manifest.json` declares `runtime: python`, `entry: python3 backend/main.py`
- Uni-Hub spawns `python3 backend/main.py` in the plugin directory
- `main.py` starts a FastAPI server on a free port on `127.0.0.1`
- The hub reads the port + token from `port` / `token` files
- The UI (`ui/index.html`) loads in an iframe and talks to the backend via REST

## Security

- Config file is AES-GCM encrypted (key in `.key`, 0600 perms)
- Cookie vault is stored in SQLite (`vault.db`)
- All backend runs on `127.0.0.1` only — no external network exposure
- No personal data (emails, Discord, API keys) is hardcoded

## Troubleshooting

**Plugin doesn't start / "python3 not found":**
Make sure Python 3.10+ is installed and `python3` is on PATH.
On Windows, install from https://www.python.org and check
"Add Python to PATH" during setup.

**Dependencies fail to install:**
Check your internet connection. The plugin needs to reach
`pypi.org` on first run. You can pre-install manually:

```powershell
pip install fastapi uvicorn httpx cryptography playwright pydantic starlette anyio
python -m playwright install chromium
```

**Port conflicts:**
The plugin picks a free port automatically. No action needed.

## Version

v0.1.0
