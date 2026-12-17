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


def _install_deps() -> None:
    """Install missing third-party deps + Playwright Chromium.

    Non-fatal: if a package fails we still start main.py so the user
    gets a (partially working) UI plus a backend.log that names the
    exact missing package.
    """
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
    _install_deps()
    _start_server()


if __name__ == "__main__":
    main()
