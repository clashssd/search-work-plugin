"""Dependency auto-check & install.

Called from main() before uvicorn.run().  Verifies that every package the
backend needs is importable; auto-installs missing ones via pip and retries.
Logs progress to stderr with the [deps] prefix so the rolling backend.log
picks it up.
"""

import importlib
import subprocess
import sys
import time

# CREATE_NO_WINDOW flag for Windows — prevents console flash from
# subprocess calls (pip install, playwright install).
_CREATE_NO_WINDOW = 0x0800_0000 if sys.platform == "win32" else 0


def _subprocess_kwargs() -> dict:
    """Extra kwargs for subprocess.run to suppress console windows on Windows."""
    if sys.platform == "win32":
        return {"creationflags": _CREATE_NO_WINDOW}
    return {}

# (module_name, pip_package_name) — pip name may differ from import name.
REQUIRED = [
    ("fastapi", "fastapi"),
    ("uvicorn", "uvicorn"),
    ("httpx", "httpx"),
    ("cryptography", "cryptography"),
    ("playwright", "playwright"),
    ("pydantic", "pydantic"),
    ("starlette", "starlette"),
    ("anyio", "anyio"),
]

# ── Module-level install state (read by /api/deps-status) ────────
# The install runs in a background daemon thread (see main._start_deps_install_thread)
# so the port file is written and the UI can load immediately. These flags
# let the UI show real progress instead of an opaque timeout.
#
# PHASE takes one of:
#   "idle"          — nothing has started yet
#   "pip"           — pip is installing missing packages (only on non-embed
#                     interpreters where packages are NOT pre-shipped)
#   "browser"       — packages are ready, Chromium (playwright) is downloading
#   "ready"         — everything done
#   "error"         — install failed; LAST_ERROR has details
INSTALLING = False
PHASE = "idle"
LAST_ERROR: str | None = None


def _log(msg: str) -> None:
    print(f"[deps] {msg}", file=sys.stderr, flush=True)


def _pip_install_all(pkgs: list[str]) -> bool:
    """Run a single pip install for ALL packages at once. Returns True on success."""
    if not pkgs:
        return True
    # Diagnostic header — helps the user (and us) see exactly what's running.
    _log(f"python = {sys.executable} ({sys.version.split()[0]})")
    try:
        import importlib.util
        if importlib.util.find_spec("pip") is None:
            _log("pip module not available in this interpreter — cannot auto-install")
            return False
    except Exception:
        pass

    # Try system site-packages first; fall back to --user if it fails
    # (read-only system Python, missing admin rights, etc.).
    for extra_flags in ([], ["--user"]):
        cmd = [sys.executable, "-m", "pip", "install", "--quiet", "--no-input"]
        cmd.extend(extra_flags)
        cmd.extend(pkgs)
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=600,
                               **_subprocess_kwargs())
            if r.returncode == 0:
                _log(f"installed {len(pkgs)} packages: {', '.join(pkgs)}")
                return True
            detail = (r.stderr or r.stdout or "").strip()
            _log(f"pip {(' '.join(extra_flags)) or '(system)'} failed: {detail[:400]}")
        except Exception as e:
            _log(f"pip install error: {e}")
    return False


def ensure_deps() -> list[str]:
    """Check all required packages; install missing ones in a single pip call."""
    missing_pip_names: list[str] = []
    for module_name, pip_name in REQUIRED:
        try:
            importlib.import_module(module_name)
        except ImportError:
            missing_pip_names.append(pip_name)

    if missing_pip_names:
        _log(f"installing {len(missing_pip_names)} packages: {', '.join(missing_pip_names)} …")
        if not _pip_install_all(missing_pip_names):
            return missing_pip_names

    # Re-check after install — invalidate import caches.
    importlib.invalidate_caches()
    still_missing: list[str] = []
    for module_name, pip_name in REQUIRED:
        try:
            importlib.import_module(module_name)
        except ImportError:
            still_missing.append(pip_name)

    if still_missing:
        _log(f"WARNING: {len(still_missing)} package(s) unavailable: {', '.join(still_missing)}")
    else:
        _log("all dependencies OK")
    return still_missing


def ensure_playwright_browsers() -> None:
    """Install Playwright Chromium if not already present.

    Non-fatal: the browser can be installed lazily on first SessionBrowser
    use, but pre-installing avoids a 30 s delay on the first scan.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        _log("playwright not available — skipping browser install")
        return

    try:
        with sync_playwright() as p:
            # This is a no-op if the browser is already installed.
            p.chromium.launch(channel="chromium")
            p.chromium.close()
        _log("playwright chromium present")
    except Exception:
        _log("playwright chromium missing — running 'playwright install chromium' …")
        try:
            r = subprocess.run(
                [sys.executable, "-m", "playwright", "install", "chromium"],
                capture_output=True, text=True, timeout=300, **_subprocess_kwargs(),
            )
            if r.returncode == 0:
                _log("playwright chromium installed")
            else:
                _log(f"playwright install failed: {r.stderr.strip()[:300]}")
        except Exception as e:
            _log(f"playwright install error: {e}")


def playwright_browsers_ready() -> bool:
    """Return True if Playwright Chromium is installed and launchable.

    Non-throwing, safe to call from any thread. Used by /api/deps-status
    so the UI can show "browsers ready" without re-running a 30 s probe.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False
    try:
        with sync_playwright() as p:
            b = p.chromium.launch(channel="chromium")
            b.close()
        return True
    except Exception:
        return False


if __name__ == "__main__":
    missing = ensure_deps()
    if not missing:
        ensure_playwright_browsers()
    sys.exit(1 if missing else 0)
