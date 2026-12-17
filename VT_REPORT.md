# Search Work — Binary Safety Report

## What you are installing

`search-work-0.1.0-win-x64.zip` contains:

| File | Purpose |
|---|---|
| `search-work/manifest.json` | Plugin manifest (id, version, entry point) |
| `search-work/backend/search_work.exe` | Compiled backend (Python + CPython runtime + libraries, single-file PyInstaller build) |
| `search-work/ui/*` | Static UI files (HTML / JS / CSS / images) |

The Python **source code is not included** — the backend ships as a compiled
binary. The source repo is not published.

## Intended behavior (what the binary does)

The backend:
- Starts a local FastAPI/uvicorn server on `127.0.0.1:<random-port>` (never binds to LAN).
- Serves the plugin UI from its own directory.
- Reads/writes local files in its install directory: `config.json` (AES-GCM
  encrypted), `.key`, `vault.db` (SQLite), `backend.log`, `port`, `token`.
- Calls user-provided AI API endpoints (OpenAI-compatible base_url + api_key
  saved in Settings → AI; the user's own key, their own data).
- Optionally drives a local headless Chromium (Playwright, downloaded on
  first use) using cookies the user logs in with themselves.
- No phone-home to the author, no telemetry, no auto-updates, no C2.

## Integrity — SHA-256

```
1ff19c0a78661d2ec0372d82a7aaaa85c180777c7dbb415aa72c7766b1810d43  search-work-0.1.0-win-x64.zip
```

Uni-Hub **verifies this hash before install**: if the downloaded ZIP's
SHA-256 does not match the catalog entry, installation is refused.

Verify manually (PowerShell):

```powershell
Get-FileHash search-work-0.1.0-win-x64.zip -Algorithm SHA256
# compare with the value above
```

## VirusTotal

- **ZIP report:** <paste report URL here>
- **Binary report (search_work.exe):** <paste report URL here>

Scan URL (works without a free VT API key):

```
https://www.virustotal.com/gui/file/1ff19c0a78661d2ec0372d82a7aaaa85c180777c7dbb415aa72c7766b1810d43
```

Any scanner that flags generic PyInstaller "uncommon binary" heuristics
is a false positive — PyInstaller one-file executables unpack to a temp dir
at runtime, which AV vendors routinely flag. If you see such a flag, check the
scanner name before panicking.

## How to reproduce this binary

The source is not public, but the build is deterministic enough to audit:

```
pip install pyinstaller
python -m PyInstaller --onefile --noconsole --name=search_work backend/main.py
```

(see `build_plugin.ps1` in the private source repo)
