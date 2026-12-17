"""
Search Work — Vault (sites / accounts / cookies)
SQLite storage + Playwright-based cookie capture.

Design (v1, confirmed with user):
- sites: one row per domain (unique). 1 site : N accounts.
- accounts: a login to a site. Stores username/password (plaintext, flagged)
  + cookie_json (JSON list of Playwright cookie dicts).
- Login flow = headed Playwright window the user logs into manually; we then
  capture context.cookies(). No fragile selector guessing.
- "Enter via cookies" = re-open a headless browser with the stored cookies
  injected and prove the page loads logged-in (returns title/url).
"""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

if getattr(sys, "frozen", False):
    # PyInstaller one-file: exe lives in backend/ subdir of install dir.
    exe_dir = Path(sys.argv[0]).resolve().parent
    PLUGIN_DIR = exe_dir.parent
else:
    PLUGIN_DIR = Path(__file__).resolve().parent.parent
DB_FILE = PLUGIN_DIR / "vault.db"

_lock = threading.Lock()


# ── DB helpers ──────────────────────────────────────────────────

def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(str(DB_FILE), check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def _init() -> None:
    with _lock, _conn() as c:
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS sites (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              domain TEXT UNIQUE NOT NULL,
              title TEXT,
              url TEXT,
              added_at TEXT DEFAULT (datetime('now'))
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS accounts (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              site_id INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
              label TEXT,
              username TEXT,
              password TEXT,
              cookie_json TEXT,
              note TEXT,
              created_at TEXT DEFAULT (datetime('now'))
            )
            """
        )
        # Context-manager saves (last user+AI pair, for /save + Storage tab)
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS saves (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              account_id INTEGER,
              main_id TEXT,
              save_id TEXT NOT NULL UNIQUE,
              user_text TEXT,
              ai_text TEXT,
              created_at TEXT DEFAULT (datetime('now'))
            )
            """
        )


# ── Context saves ───────────────────────────────────────────────

def add_save(account_id: int, main_id: str, user_text: str,
              ai_text: str) -> str:
    """Persist the last user+AI pair. Returns a human-friendly save_id."""
    import time
    save_id = "s-" + str(int(time.time()))
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO saves (account_id, main_id, save_id, user_text, ai_text) "
            "VALUES (?, ?, ?, ?, ?)",
            (account_id, main_id, save_id, user_text or "", ai_text or ""),
        )
    return save_id


def list_saves(account_id: int) -> list[dict]:
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT id, account_id, main_id, save_id, user_text, ai_text, created_at "
            "FROM saves WHERE account_id = ? ORDER BY id DESC",
            (account_id,),
        ).fetchall()
    return [
        {
            "id": r["id"],
            "main_id": r["main_id"],
            "save_id": r["save_id"],
            "user_text": r["user_text"] or "",
            "ai_text": r["ai_text"] or "",
            "created_at": r["created_at"],
        }
        for r in rows
    ]


def get_save(save_id: str) -> Optional[dict]:
    with _lock, _conn() as c:
        r = c.execute(
            "SELECT id, account_id, main_id, save_id, user_text, ai_text, created_at "
            "FROM saves WHERE save_id = ?",
            (save_id,),
        ).fetchone()
    if r is None:
        return None
    return {
        "id": r["id"],
        "account_id": r["account_id"],
        "main_id": r["main_id"],
        "save_id": r["save_id"],
        "user_text": r["user_text"] or "",
        "ai_text": r["ai_text"] or "",
        "created_at": r["created_at"],
    }


def delete_save(save_id: str) -> bool:
    with _lock, _conn() as c:
        cur = c.execute("DELETE FROM saves WHERE save_id = ?", (save_id,))
        return cur.rowcount > 0


def clear_saves_for_account(account_id: int) -> int:
    with _lock, _conn() as c:
        cur = c.execute("DELETE FROM saves WHERE account_id = ?", (account_id,))
        return cur.rowcount


def _row_site(r: sqlite3.Row) -> dict:
    return {
        "id": r["id"],
        "domain": r["domain"],
        "title": r["title"],
        "url": r["url"],
        "added_at": r["added_at"],
    }


def _row_account(r: sqlite3.Row, with_cookie: bool = False) -> dict:
    out = {
        "id": r["id"],
        "site_id": r["site_id"],
        "label": r["label"],
        "username": r["username"],
        "has_password": bool(r["password"]),
        "has_cookie": bool(r["cookie_json"]),
        "cookie_count": 0,
        "note": r["note"],
        "created_at": r["created_at"],
    }
    if r["cookie_json"]:
        try:
            out["cookie_count"] = len(json.loads(r["cookie_json"]))
        except Exception:
            out["cookie_count"] = 0
    if with_cookie:
        out["cookie_json"] = r["cookie_json"]
        out["password"] = r["password"]
    return out


# ── Sites ───────────────────────────────────────────────────────

def upsert_site(domain: str, title: Optional[str] = None,
                url: Optional[str] = None) -> int:
    domain = domain.strip().lower()
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT id FROM sites WHERE domain = ?", (domain,)
        ).fetchone()
        if row:
            sid = row["id"]
            # refresh title/url only if provided (keep existing otherwise)
            fields, vals = [], []
            if title is not None:
                fields.append("title = ?"); vals.append(title)
            if url is not None:
                fields.append("url = ?"); vals.append(url)
            if fields:
                vals.append(sid)
                c.execute(
                    f"UPDATE sites SET {', '.join(fields)} WHERE id = ?", vals
                )
            return sid
        cur = c.execute(
            "INSERT INTO sites (domain, title, url) VALUES (?, ?, ?)",
            (domain, title, url),
        )
        return cur.lastrowid


def list_sites() -> list[dict]:
    with _lock, _conn() as c:
        sites = c.execute("SELECT * FROM sites ORDER BY added_at DESC").fetchall()
        out = []
        for s in sites:
            d = _row_site(s)
            d["accounts"] = c.execute(
                "SELECT COUNT(*) AS n FROM accounts WHERE site_id = ?",
                (d["id"],),
            ).fetchone()["n"]
            out.append(d)
        return out


def get_site(site_id: int) -> Optional[dict]:
    with _lock, _conn() as c:
        r = c.execute("SELECT * FROM sites WHERE id = ?", (site_id,)).fetchone()
        return _row_site(r) if r else None


def delete_site(site_id: int) -> None:
    with _lock, _conn() as c:
        c.execute("DELETE FROM accounts WHERE site_id = ?", (site_id,))
        c.execute("DELETE FROM sites WHERE id = ?", (site_id,))


# ── Accounts ────────────────────────────────────────────────────

def list_accounts(site_id: int) -> list[dict]:
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT * FROM accounts WHERE site_id = ? ORDER BY created_at DESC",
            (site_id,),
        ).fetchall()
        return [_row_account(r) for r in rows]


def add_account(site_id: int, label: str, username: str, password: str,
                cookies: list[dict], note: Optional[str] = None) -> int:
    with _lock, _conn() as c:
        cur = c.execute(
            """
            INSERT INTO accounts
              (site_id, label, username, password, cookie_json, note)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (site_id, label, username, password,
             json.dumps(cookies), note),
        )
        return cur.lastrowid


def get_account_full(account_id: int) -> Optional[dict]:
    with _lock, _conn() as c:
        r = c.execute("SELECT * FROM accounts WHERE id = ?",
                      (account_id,)).fetchone()
        return _row_account(r, with_cookie=True) if r else None


def delete_account(account_id: int) -> None:
    with _lock, _conn() as c:
        c.execute("DELETE FROM accounts WHERE id = ?", (account_id,))


# ── Headed login sessions (start → user logs in → finish) ──────
# A login = a background thread holding a headed Chromium window. The user
# logs in manually, then the UI calls finish(); we capture the cookie jar and
# store the account. This avoids blocking any HTTP request for minutes.

import uuid
_sessions: dict[str, dict] = {}
_sessions_lock = threading.Lock()


def _site_target(site: dict) -> str:
    target = site.get("url") or site.get("domain")
    if not target:
        raise ValueError("site has no url/domain to open")
    return target if target.startswith("http") else "https://" + target


def login_start(site_id: int, label: str = "", username: str = "",
                password: str = "", timeout_s: int = 600) -> dict:
    """Launch a headed browser to the site in a background thread; return a
    session_id to poll / finish. Opens the window immediately."""
    site = get_site(site_id)
    if site is None:
        raise ValueError(f"site {site_id} not found")
    target = _site_target(site)

    sid = uuid.uuid4().hex
    state = {"site_id": site_id, "done": False, "result": None, "error": None,
             "browser": None, "context": None, "page": None}
    with _sessions_lock:
        _sessions[sid] = state

    def _worker():
        from playwright.sync_api import sync_playwright
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=False)
                state["browser"] = browser
                context = browser.new_context()
                state["context"] = context
                page = context.new_page()
                state["page"] = page
                page.goto(target, wait_until="domcontentloaded")
                # Wait until the user finishes or the hard timeout.
                deadline = time.time() + timeout_s
                while not state["done"] and time.time() < deadline:
                    time.sleep(0.5)
                if state["done"]:
                    cookies = context.cookies()
                    aid = add_account(
                        site_id,
                        label or (site.get("title") or site["domain"]),
                        username or "", password or "",
                        cookies, note="manual login",
                    )
                    state["result"] = {"account_id": aid,
                                       "cookie_count": len(cookies),
                                       "site": _row_site(site)}
                else:
                    state["error"] = "timed out before finish was called"
                try:
                    browser.close()
                except Exception:
                    pass
        except Exception as e:
            state["error"] = str(e)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    # Give the browser a moment to open so the user sees it immediately.
    time.sleep(0.4)
    return {"session_id": sid, "url": target}


def login_finish(session_id: str) -> dict:
    """Signal the user is done logging in; capture cookies and store the account."""
    with _sessions_lock:
        state = _sessions.get(session_id)
        if state is None:
            raise ValueError("unknown session")
        state["done"] = True
    deadline = time.time() + 30
    while time.time() < deadline:
        with _sessions_lock:
            if state.get("result") or state.get("error"):
                break
            time.sleep(0.2)
    with _sessions_lock:
        if state.get("error"):
            _sessions.pop(session_id, None)
            raise ValueError(state["error"])
        res = dict(state.get("result") or {})
        _sessions.pop(session_id, None)
    return res


def login_status(session_id: str) -> dict:
    with _sessions_lock:
        state = _sessions.get(session_id)
        if state is None:
            return {"done": False, "unknown": True}
        return {
            "done": bool(state.get("result") or state.get("error")),
            "cookie_count": (state.get("result") or {}).get("cookie_count"),
            "error": state.get("error"),
        }


# ── Re-login: refresh cookies for an existing account ──────────
# Opens a headed browser pre-loaded with the account's cookies, lets the
# user re-authenticate, then captures the new cookie jar and updates the
# account row in-place (no new account, no panel reset).

_relog_sessions: dict[str, dict] = {}
_relog_lock = threading.Lock()


def relogin_start(account_id: int, timeout_s: int = 600) -> dict:
    """Launch a headed browser with the account's existing cookies so the
    user can re-authenticate. Returns a session_id to poll / finish."""
    acc = get_account_full(account_id)
    if acc is None:
        raise ValueError(f"account {account_id} not found")
    site = get_site(acc["site_id"])
    if site is None:
        raise ValueError(f"site {acc['site_id']} not found")
    target = _site_target(site)

    cookies = []
    if acc.get("cookie_json"):
        try:
            cookies = json.loads(acc["cookie_json"]) or []
        except Exception:
            cookies = []

    sid = uuid.uuid4().hex
    state: dict[str, Any] = {
        "account_id": account_id,
        "done": False,
        "result": None,
        "error": None,
        "browser": None,
        "context": None,
        "page": None,
    }
    with _relog_lock:
        _relog_sessions[sid] = state

    def _worker():
        from playwright.sync_api import sync_playwright
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=False)
                state["browser"] = browser
                context = browser.new_context()
                state["context"] = context
                if cookies:
                    context.add_cookies(cookies)
                page = context.new_page()
                state["page"] = page
                page.goto(target, wait_until="domcontentloaded")
                deadline = time.time() + timeout_s
                while not state["done"] and time.time() < deadline:
                    time.sleep(0.5)
                if state["done"]:
                    new_cookies = context.cookies()
                    cookie_json = json.dumps(new_cookies)
                    with _lock, _conn() as c:
                        c.execute(
                            "UPDATE accounts SET cookie_json=? WHERE id=?",
                            (cookie_json, account_id),
                        )
                    state["result"] = {
                        "account_id": account_id,
                        "cookie_count": len(new_cookies),
                    }
                else:
                    state["error"] = "timed out before finish was called"
                try:
                    browser.close()
                except Exception:
                    pass
        except Exception as e:
            state["error"] = str(e)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    time.sleep(0.4)
    return {"session_id": sid, "url": target, "account_id": account_id}


def relogin_finish(session_id: str) -> dict:
    """Signal the user is done re-authenticating; capture new cookies and
    update the existing account row."""
    with _relog_lock:
        state = _relog_sessions.get(session_id)
        if state is None:
            raise ValueError("unknown re-login session")
        state["done"] = True
    deadline = time.time() + 30
    while time.time() < deadline:
        with _relog_lock:
            if state.get("result") or state.get("error"):
                break
            time.sleep(0.2)
    with _relog_lock:
        if state.get("error"):
            _relog_sessions.pop(session_id, None)
            raise ValueError(state["error"])
        res = dict(state.get("result") or {})
        _relog_sessions.pop(session_id, None)
    return res


def relogin_status(session_id: str) -> dict:
    with _relog_lock:
        state = _relog_sessions.get(session_id)
        if state is None:
            return {"done": False, "unknown": True}
        return {
            "done": bool(state.get("result") or state.get("error")),
            "cookie_count": (state.get("result") or {}).get("cookie_count"),
            "error": state.get("error"),
        }


def apply_cookies(account_id: int, timeout_ms: int = 30000) -> dict:
    """Re-open a headless browser with this account's cookies injected and
    prove the page loads. Returns {ok, url, title, cookie_count}."""
    from playwright.sync_api import sync_playwright

    acc = get_account_full(account_id)
    if acc is None:
        raise ValueError(f"account {account_id} not found")
    site = get_site(acc["site_id"])
    if site is None:
        raise ValueError(f"site {acc['site_id']} not found")

    cookies = []
    if acc.get("cookie_json"):
        cookies = json.loads(acc["cookie_json"]) or []
    target = _site_target(site)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context()
        if cookies:
            context.add_cookies(cookies)
        page = context.new_page()
        page.goto(target, wait_until="domcontentloaded", timeout=timeout_ms)
        title = page.title()
        final_url = page.url
        looks_authed = "login" not in final_url.lower() and \
                       "signin" not in final_url.lower()
        browser.close()

    return {
        "ok": looks_authed,
        "url": final_url,
        "title": title,
        "cookie_count": len(cookies),
    }


# ── Headed "open site in a separate window" (split-browser pane) ──
# The user clicks "Split" in the workspace panel; we launch a SEPARATE headed
# Chromium window with the account's cookies injected, load the site there,
# and keep the window open (daemon thread holds the browser). The panel UI
# stays clean (no iframe). Returns a window_id to close it later.

_windows: dict[str, dict] = {}
_windows_lock = threading.Lock()


def open_site_window(account_id: int, url: Optional[str] = None,
                    timeout_ms: int = 30000) -> dict:
    """Launch a headed browser with the account's cookies and load the target
    URL. Keeps the window open (daemon thread). Returns {window_id, url, title}."""
    acc = get_account_full(account_id)
    if acc is None:
        raise ValueError(f"account {account_id} not found")
    site = get_site(acc["site_id"])
    if site is None:
        raise ValueError(f"site {acc['site_id']} not found")

    cookies = []
    if acc.get("cookie_json"):
        cookies = json.loads(acc["cookie_json"]) or []
    target = (url or site.get("url") or site.get("domain") or "").strip()
    if not target:
        raise ValueError("site has no url to open")
    if not target.startswith("http"):
        target = "https://" + target

    wid = uuid.uuid4().hex
    state: dict[str, Any] = {"browser": None, "context": None, "page": None,
                              "title": None, "url": target, "closed": False}
    with _windows_lock:
        _windows[wid] = state

    def _worker():
        from playwright.sync_api import sync_playwright
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=False)
                state["browser"] = browser
                context = browser.new_context()
                state["context"] = context
                if cookies:
                    context.add_cookies(cookies)
                page = context.new_page()
                state["page"] = page
                page.goto(target, wait_until="domcontentloaded",
                          timeout=timeout_ms)
                state["title"] = page.title()
                # Keep the window open until close_site_window is called or
                # the process dies.
                while not state["closed"]:
                    time.sleep(0.5)
                try:
                    browser.close()
                except Exception:
                    pass
        except Exception as e:
            state["error"] = str(e)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    time.sleep(0.4)  # let the window open
    if state.get("error"):
        raise ValueError(f"failed to open window: {state['error']}")
    return {"window_id": wid, "url": state["url"], "title": state.get("title")}


def close_site_window(window_id: str) -> None:
    with _windows_lock:
        state = _windows.get(window_id)
        if state is None:
            return
        state["closed"] = True
        _windows.pop(window_id, None)
