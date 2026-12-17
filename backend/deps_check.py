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


def _log(msg: str) -> None:
    print(f"[deps] {msg}", file=sys.stderr, flush=True)


def _pip_install_all(pkgs: list[str]) -> bool:
    """Run a single pip install for ALL packages at once. Returns True on success."""
    if not pkgs:
        return True
    try:
        # --quiet: minimal output.  --no-input: never prompt.
        # --user: fallback to user-site-packages if system site is read-only.
        cmd = [sys.executable, "-m", "pip", "install", "--quiet", "--no-input"]
        cmd.extend(pkgs)
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, **_subprocess_kwargs())
        if r.returncode == 0:
            _log(f"installed {len(pkgs)} packages: {', '.join(pkgs)}")
            return True
        # Try again with --user (writable even without admin).
        _log(f"system pip failed — retrying with --user …")
        cmd2 = [sys.executable, "-m", "pip", "install", "--quiet", "--no-input", "--user"]
        cmd2.extend(pkgs)
        r2 = subprocess.run(cmd2, capture_output=True, text=True, timeout=600, **_subprocess_kwargs())
        if r2.returncode == 0:
            _log(f"installed {len(pkgs)} packages (user): {', '.join(pkgs)}")
            return True
        _log(f"pip install failed: {(r.stderr or r2.stderr).strip()[:300]}")
        return False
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


if __name__ == "__main__":
    missing = ensure_deps()
    if not missing:
        ensure_playwright_browsers()
    sys.exit(1 if missing else 0)
