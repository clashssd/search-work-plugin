#!/usr/bin/env python3
"""Search Work — entry point.

The hub manifest points at THIS file (python backend/entry.py).
It installs any missing third-party dependencies FIRST, then
starts the real server (main.py) in the same interpreter.

Why not point the manifest directly at main.py?
    main.py imports fastapi/uvicorn/httpx/cryptography at module
    level.  On a clean device (no deps yet) that import crashes
    with ModuleNotFoundError before deps_check could ever run.
    entry.py inverts the order: deps first, server second.

Everything is done in-process (same sys.executable, same CWD), so
pip installs into the correct site-packages and main.py's top-level
code (FastAPI app, uvicorn.run) runs under __main__ exactly as if
it were launched directly.
"""
import os
import sys
import traceback

# Make sibling modules (main, deps_check, vault, …) importable from
# the backend/ directory regardless of how the hub sets CWD.
_backend_dir = os.path.dirname(os.path.abspath(__file__))
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

# ── Embedded Python bootstrap ──────────────────────────────────
# The ZIP ships a bundled `python-embed/` (Windows embedded Python +
# all third-party deps pre-installed in Lib/site-packages).  If it's
# already present we re-exec THIS script under that interpreter so
# the whole backend runs in an isolated environment that doesn't
# depend on the user's system Python or admin rights.
#
# If the embedded runtime is missing, we fall back to the current
# interpreter (system Python) and let deps_check try to pip-install
# the packages there.
_EMBED = os.path.join(_backend_dir, "..", "python-embed", "python.exe")


def _maybe_switch_to_embedded():
    """If python-embed/python.exe exists, re-exec entry.py under it."""
    embed_exe = os.path.normpath(_EMBED)
    if os.path.isfile(embed_exe) and os.path.abspath(sys.executable) != os.path.abspath(embed_exe):
        print(f"[entry] switching to embedded Python: {embed_exe}", file=sys.stderr, flush=True)
        os.execv(embed_exe, [embed_exe, os.path.abspath(__file__)] + sys.argv[1:])
        # os.execv does not return.


def _install_deps() -> None:
    """Install missing third-party deps + Playwright Chromium.

    Two paths:
      1. Embedded runtime present (python-embed/ in the ZIP) → all
         packages are ALREADY in python-embed/Lib/site-packages.  We
         just verify importability and skip pip entirely.  Fast, no
         network, no admin.
      2. No embedded runtime (fallback / dev) → use the current
         interpreter's pip to install whatever is missing.
    """
    import importlib.util
    required = ["fastapi", "uvicorn", "httpx", "cryptography",
                "playwright", "pydantic", "starlette", "anyio"]

    already_ok = all(importlib.util.find_spec(m) is not None for m in required)
    if already_ok:
        print("[entry] all dependencies present — skipping install", file=sys.stderr, flush=True)
        # Still make sure Playwright's Chromium is available (it lives
        # in the user profile, not in site-packages).
        try:
            import deps_check
            deps_check.ensure_playwright_browsers()
        except Exception:
            traceback.print_exc()
        return

    # Slow path: actually run pip via deps_check.
    try:
        import deps_check
        missing = deps_check.ensure_deps()
        if not missing:
            deps_check.ensure_playwright_browsers()
        if missing:
            print(
                f"[entry] WARNING: {len(missing)} dep(s) unavailable: {missing}",
                file=sys.stderr, flush=True,
            )
    except Exception:
        traceback.print_exc()


def _start_server() -> None:
    """Run main.py as __main__ in this process."""
    main_path = os.path.join(_backend_dir, "main.py")
    import runpy
    # runpy.run_path with run_name="__main__" executes the module's
    # top-level code AND its `if __name__ == "__main__": main()` guard.
    runpy.run_path(main_path, run_name="__main__")


def main() -> None:
    # Startup banner — the single most useful line in backend.log.
    # Tells us EXACTLY which interpreter + version launched the backend.
    print(
        f"[entry] start: {sys.executable} | Python {sys.version.split()[0]} | "
        f"platform={sys.platform}",
        file=sys.stderr, flush=True,
    )
    # Prefer the bundled embedded runtime when available.
    _maybe_switch_to_embedded()
    _install_deps()
    _start_server()


if __name__ == "__main__":
    main()
