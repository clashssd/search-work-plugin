# Search Work — binary-only distribution

The **Search Work** plugin for [Uni-Hub](https://clashssd.github.io/uni-hub).
AI-powered job search, resume vault, site cookie vault, headless automation,
career analytics, and a Telegram bot.

## What this repo contains

**No source code.** This repo ships compiled binary artifacts only.
The 12 Python backend modules (agent, career, automation, resume,
workbench, etc.) are bundled inside a PyInstaller one-file executable
and are not published in this repository.

```
Releases/v0.1.0/
├── search-work-0.1.0-win-x64.zip   # the plugin ZIP (90.6 MB)
├── SHASUMS.txt                     # SHA-256 of the ZIP
└── VT_REPORT.md                    # VirusTotal scan report + how to verify
```

## Install via Uni-Hub marketplace

1. Open Uni-Hub → **Marketplace**.
2. Search for **Search Work**.
3. Click **Install**.

The hub downloads the ZIP from this repo's release, verifies its
SHA-256 against the catalog's pinned hash, extracts it, and installs
the plugin. Dependencies (FastAPI, Playwright Chromium, etc.) are
auto-installed on first run.

## Manual install (no marketplace)

```powershell
# 1. Download the ZIP from the v0.1.0 release below
# 2. Verify SHA-256
Get-FileHash .\search-work-0.1.0-win-x64.zip -Algorithm SHA256
# Compare against SHASUMS.txt
# 3. Unzip into your Uni-Hub plugins directory:
#    %LOCALAPPDATA%\Uni-Hub\plugins\search-work\
# 4. Restart Uni-Hub
```

## Trust & security

- **Binary-only** — no source code in this repo or in the ZIP.
- **SHA-256 pinned** in the catalog — the hub refuses to install if
  the hash doesn't match.
- **VirusTotal-verified** — see `VT_REPORT.md` in the release for the
  full scan result and the exact hash that was scanned.
- **No personal data** — the binary contains no hardcoded emails,
  phone numbers, Discord handles, or API keys belonging to the author.
- **Reproducible build** — `pip install pyinstaller` + run
  `build_plugin.ps1` from the private source repo (not public).

## Platform

Windows x64 only (v0.1.0). macOS/Linux builds planned for a later
release.

## License

Proprietary. The binary is provided "as-is" for use with Uni-Hub.
No warranty of any kind.
