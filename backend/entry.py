#!/usr/bin/env python3
"""Search Work — entry point.

The hub manifest points at THIS file (`python backend/entry.py`).
The hub's process.rs picks the interpreter via a fallback chain
(system python → python3 → embedded → hub-provisioned portable).

This script is intentionally a thin, NON-BLOCKING shim:

  1. If we're not running under the embedded runtime already, re-exec
     into `python-embed/python.exe` when it exists. This guarantees
     the backend uses the isolated, pre-bundled runtime even when a
     system Python is present (consistent deps, no admin, no PEP 668
     breakage on newer Pythons).
  2. Print a startup banner (interpreter + platform) to stderr.
  3. Verify that all required modules are importable (cheap check, <50 ms).
  4. Hand off to main.py, which starts the FastAPI server immediately
     and runs pip / playwright installation in a BACKGROUND thread.

The background-install design is what makes the plugin usable on a
clean device: the hub UI polls the `port` file for readiness, and
main() writes it within ~1-2 s even while Chromium is still
downloading in the background.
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
# The ZIP ships a bundled `python-embed/` (Windows embedded Python 3.11 +
# all 8 third-party deps pre-installed in Lib/site-packages). If it's
# present and we're NOT already running under it, re-exec THIS script
# under that interpreter so the whole backend runs in an isolated
# environment that doesn't depend on the user's system Python.
#
# If the embedded runtime is missing (e.g. the user is on macOS/Linux
# or the ZIP is stripped), we fall back to the current interpreter
# and let deps_check's background thread pip-install whatever's missing.
_EMBED = os.path.normpath(os.path.join(_backend_dir, "..", "python-embed", "python.exe"))


def _maybe_switch_to_embedded() -> None:
    """If python-embed/python.exe exists and we're not under it, re-exec."""
    if not os.path.isfile(_EMBED):
        return
    if os.path.abspath(sys.executable) == os.path.abspath(_EMBED):
        return  # already running under the embedded runtime
    print(f"[entry] switching to embedded Python: {_EMBED}", file=sys.stderr, flush=True)
    os.execv(_EMBED, [_EMBED, os.path.abspath(__file__)] + sys.argv[1:])
    # os.execv does not return.


def _check_modules_present() -> None:
    """Cheap, non-blocking check that the 8 required modules exist.

    If any are missing we log a one-line hint (the background thread
    inside main() will start installing them immediately after the
    server boots) and return — we do NOT block on pip here.
    """
    import importlib.util
    required = ["fastapi", "uvicorn", "httpx", "cryptography",
                "playwright", "pydantic", "starlette", "anyio"]
    missing = [m for m in required if importlib.util.find_spec(m) is None]
    if missing:
        print(
            f"[entry] {len(missing)} module(s) missing ({', '.join(missing)}) "
            f"— installing in background while server starts",
            file=sys.stderr, flush=True,
        )
    else:
        print("[entry] all dependencies present — skipping install", file=sys.stderr, flush=True)


def _start_server() -> None:
    """Run main.py as __main__ in this process."""
    main_path = os.path.join(_backend_dir, "main.py")
    import runpy
    # runpy.run_path with run_name="__main__" executes the module's
    # top-level code AND its `if __name__ == "__main__": main()` guard.
    runpy.run_path(main_path, run_name="__main__")


def main() -> None:
    # Prefer the bundled embedded runtime when available (isolation,
    # no admin, no PEP 668). No-op if we're already under it or it's
    # missing (macOS/Linux / stripped ZIP).
    _maybe_switch_to_embedded()

    # Startup banner — the single most useful line in backend.log.
    print(
        f"[entry] start: {sys.executable} | Python {sys.version.split()[0]} | "
        f"platform={sys.platform}",
        file=sys.stderr, flush=True,
    )
    _check_modules_present()
    _start_server()


if __name__ == "__main__":
    main()
