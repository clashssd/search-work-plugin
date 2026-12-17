# Search Work — Plugin for Uni-Hub

AI-powered job search, resume management, site vault (cookies/credentials),
headless automation, career analytics, and Telegram bot.

**Self-contained: ships its own embedded Python 3.11 + all dependencies.**
No system Python, no admin rights, no manual `pip install`. Just install and run.

## Requirements

- **Windows x64**
- That's it. Everything the plugin needs is bundled inside the repository
  under `python-embed/` (embedded Python 3.11 runtime + all third-party
  packages in `python-embed/Lib/site-packages/`).
- Network access is only needed **once** on first launch, to download the
  Playwright Chromium browser binary (~150 MB). After that it works offline.

## Install

### Via Uni-Hub marketplace (recommended)

1. Open Uni-Hub → **Marketplace** → **Windows** section.
2. Find **Search Work** and click **Install**.

The hub downloads the source archive from this repo, extracts it, and
registers the plugin. On first run the bundled `python-embed/python.exe`
starts the FastAPI backend directly — no system Python is used.

### Manual

```powershell
# 1. Clone or download this repo
git clone https://github.com/clashssd/search-work-plugin.git

# 2. Copy the plugin files into your Uni-Hub plugins directory
Copy-Item -Recurse .\search-work-plugin\* "$env:LOCALAPPDATA\Uni-Hub\plugins\search-work\"

# 3. Restart Uni-Hub
```

## What's bundled

The `python-embed/` directory is a complete, isolated Python 3.11 runtime
with all required packages pre-installed in `python-embed/Lib/site-packages/`:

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

Only Playwright's **Chromium browser** is downloaded at first launch
(~150 MB, one time). Everything else is already in the ZIP.

## Plugin layout

```
search-work/
├── manifest.json           # runtime: custom, entry: python-embed\python.exe backend\entry.py
├── backend/
│   ├── entry.py            # Starts the bundled Python, ensures deps, launches main.py
│   ├── main.py             # FastAPI server
│   ├── agent.py            # AI agent system
│   ├── ai_test.py          # AI test module
│   ├── automation.py       # Headless browser automation
│   ├── career.py           # Career analytics
│   ├── crypto.py           # AES-GCM helpers
│   ├── deps_check.py       # Fallback auto-install (used only if python-embed is missing)
│   ├── resume.py           # Resume management
│   ├── tg_bot.py           # Telegram bot
│   ├── tools.py            # Utility functions
│   ├── vault.py            # Cookie/credential vault
│   └── workbench.py        # Workbench module
├── python-embed/           # Self-contained Python 3.11 + all deps (isolated)
│   ├── python.exe          # The bundled interpreter
│   ├── Lib/site-packages/  # All third-party packages
│   └── ...
└── ui/
    ├── index.html          # Plugin UI entry
    ├── app.js              # Frontend logic
    ├── styles.css
    ├── icons.js
    └── assets/
```

## How it works

- `manifest.json` declares `runtime: custom`, `entry: python-embed\python.exe backend\entry.py`
- Uni-Hub runs `cmd /C "python-embed\python.exe backend\entry.py"` in the plugin dir
- `entry.py` re-execs under the bundled interpreter (isolated, no system Python),
  confirms all deps are present in `python-embed/Lib/site-packages`, then launches `main.py`
- `main.py` starts a FastAPI server on a free port on `127.0.0.1`
- The hub reads the port + token from `port` / `token` files
- The UI (`ui/index.html`) loads in an iframe and talks to the backend via REST

## Security

- Config file is AES-GCM encrypted (key in `.key`, 0600 perms)
- Cookie vault is stored in SQLite (`vault.db`)
- All backend runs on `127.0.0.1` only — no external network exposure
- No personal data (emails, Discord, API keys) is hardcoded
- Runs in an isolated bundled Python — does not touch the user's system Python

## Troubleshooting

**Plugin doesn't start:**
Open the backend log at
`%LOCALAPPDATA%\Uni-Hub\plugins\search-work\backend.log`
and check the `[entry]` / `[deps]` lines. The log shows exactly which
interpreter ran and whether any package is missing.

**First launch is slow:**
The first start downloads the Playwright Chromium browser (~150 MB, one
time). Subsequent launches start in seconds.

**Port conflicts:**
The plugin picks a free port automatically. No action needed.

## Version

v0.1.0
