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


def _log(msg: str) -> None:
    print(f"[deps] {msg}", file=sys.stderr, flush=True)


def _pip_install(pkg: str) -> bool:
    """Run pip install for a single package. Returns True on success."""
    try:
        r = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", pkg],
            capture_output=True, text=True, timeout=120,
        )
        if r.returncode == 0:
            _log(f"installed {pkg}")
            return True
        _log(f"pip install {pkg} failed: {r.stderr.strip()[:200]}")
        return False
    except Exception as e:
        _log(f"pip install {pkg} error: {e}")
        return False


def ensure_deps() -> list[str]:
    """Check all required packages; install missing ones.

    Returns a list of packages that could NOT be installed (empty = all OK).
    """
    missing: list[str] = []
    for module_name, pip_name in REQUIRED:
        try:
            importlib.import_module(module_name)
        except ImportError:
            _log(f"{module_name} not found — installing {pip_name} …")
            if _pip_install(pip_name):
                # Invalidate cached import so the new module is found.
                try:
                    importlib.invalidate_caches()
                    importlib.import_module(module_name)
                except ImportError:
                    missing.append(pip_name)
                    _log(f"still missing after install: {pip_name}")
            else:
                missing.append(pip_name)

    if missing:
        _log(f"WARNING: {len(missing)} package(s) unavailable: {', '.join(missing)}")
    else:
        _log("all dependencies OK")
    return missing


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
                capture_output=True, text=True, timeout=300,
            )
            if r.returncode == 0:
                _log("playwright chromium installed")
            else:
                _log(f"playwright install failed: {r.stderr.strip()[:300]}")
        except Exception as e:
            _log(f"playwright install error: {e}")


if __name__ == "__main__":
    missing = ensure_deps()
    if not missing:
        ensure_playwright_browsers()
    sys.exit(1 if missing else 0)
