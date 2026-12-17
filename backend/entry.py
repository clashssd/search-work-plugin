#!/usr/bin/env python3
"""Search Work — entry point.

The hub manifest points at THIS file (`python backend/entry.py`).
It is intentionally a thin, NON-BLOCKING shim:

  1. Print a startup banner (interpreter + platform) to stderr.
  2. Verify that all required modules are importable. This is a
     cheap, in-process check — NO pip, NO network, returns in <50 ms.
  3. Hand off to main.py, which starts the FastAPI server immediately
     and runs pip / playwright installation in a BACKGROUND thread.

The background-install design is what makes the plugin usable on a
clean device: the hub UI polls the `port` file for readiness, and
main() writes it within ~1-2 s even while 8 packages + Chromium are
still downloading in the background.
"""
import os
import sys
import traceback

# Make sibling modules (main, deps_check, vault, …) importable from
# the backend/ directory regardless of how the hub sets CWD.
_backend_dir = os.path.dirname(os.path.abspath(__file__))
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)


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
