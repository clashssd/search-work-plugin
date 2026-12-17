"""
Search Work — AI Management (orchestrators / agents / skills)
SQLite storage. One table per kind; each row is an item the user adds.

Design (v1):
- orchestrators, agents, skills: same shape (id, name, body, created_at).
  `body` is free-form JSON-ish text (system prompt, config, capability desc).
- All scoped to the whole plugin (not per-account) for now; can be scoped
  per-account later by adding an account_id FK.
"""
from __future__ import annotations

import sqlite3
import threading
from typing import Optional

import vault as _vault  # reuse the same DB file + connection helper

_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    return _vault._conn()


def _init() -> None:
    with _lock, _conn() as c:
        for table in ("orchestrators", "agents", "skills"):
            c.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {table} (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  name TEXT NOT NULL,
                  body TEXT,
                  created_at TEXT DEFAULT (datetime('now'))
                )
                """
            )
        # agent-system v1: extra columns (idempotent — ALTER only if missing)
        cols = c.execute("PRAGMA table_info(agents)").fetchall()
        names = {r[1] for r in cols}
        if "system_prompt" not in names:
            c.execute("ALTER TABLE agents ADD COLUMN system_prompt TEXT")
        cols = c.execute("PRAGMA table_info(skills)").fetchall()
        names = {r[1] for r in cols}
        if "kind" not in names:
            c.execute("ALTER TABLE skills ADD COLUMN kind TEXT")
        # registry v2: position + hidden on all 3 tables
        for table in ("orchestrators", "agents", "skills"):
            cols = c.execute(f"PRAGMA table_info({table})").fetchall()
            names = {r[1] for r in cols}
            if "position" not in names:
                c.execute(f"ALTER TABLE {table} ADD COLUMN position INTEGER DEFAULT 0")
            if "hidden" not in names:
                c.execute(f"ALTER TABLE {table} ADD COLUMN hidden INTEGER DEFAULT 0")


def _validate_kind(kind: str) -> str:
    if kind not in ("orchestrators", "agents", "skills"):
        raise ValueError(f"unknown kind: {kind}")
    return kind


def _row(r: sqlite3.Row) -> dict:
    d = {
        "id": r["id"],
        "name": r["name"],
        "body": r["body"] or "",
        "created_at": r["created_at"],
    }
    # extra columns (agent-system v1)
    try:
        d["system_prompt"] = r["system_prompt"] or ""
    except (IndexError, KeyError):
        pass
    try:
        d["kind"] = r["kind"] or ""
    except (IndexError, KeyError):
        pass
    # registry v2
    try:
        d["position"] = r["position"] or 0
    except (IndexError, KeyError):
        d["position"] = 0
    try:
        d["hidden"] = bool(r["hidden"])
    except (IndexError, KeyError):
        d["hidden"] = False
    return d


def list_items(kind: str, include_hidden: bool = False) -> list[dict]:
    """All items of a kind, ordered by position. Optionally filter hidden."""
    _validate_kind(kind)
    with _lock, _conn() as c:
        q = f"SELECT * FROM {kind}"
        if not include_hidden:
            q += " WHERE hidden = 0"
        q += " ORDER BY position ASC, id ASC"
        rows = c.execute(q).fetchall()
        return [_row(r) for r in rows]


def add_item(kind: str, name: str, body: Optional[str] = None,
             system_prompt: Optional[str] = None,
             skill_kind: Optional[str] = None) -> int:
    """Create a new item at the end of the list. Returns the row id."""
    _validate_kind(kind)
    name = (name or "").strip()
    if not name:
        raise ValueError("name required")
    # position = after current max
    with _lock, _conn() as c:
        m = c.execute(f"SELECT COALESCE(MAX(position), 0) FROM {kind}").fetchone()[0]
        pos = m + 1
    if kind == "agents":
        with _lock, _conn() as c:
            cur = c.execute(
                f"INSERT INTO {kind} (name, body, system_prompt, position) VALUES (?, ?, ?, ?)",
                (name, body or "", system_prompt or "", pos),
            )
            return cur.lastrowid
    if kind == "skills":
        if skill_kind not in ("read_page", "screenshot", "click", "fill",
                              "navigate", "extract", "list"):
            skill_kind = "read_page"
        with _lock, _conn() as c:
            cur = c.execute(
                f"INSERT INTO {kind} (name, body, kind, position) VALUES (?, ?, ?, ?)",
                (name, body or "", skill_kind, pos),
            )
            return cur.lastrowid
    with _lock, _conn() as c:
        cur = c.execute(
            f"INSERT INTO {kind} (name, body, position) VALUES (?, ?, ?)",
            (name, body or "", pos),
        )
        return cur.lastrowid


def duplicate_item(kind: str, item_id: int) -> int:
    """Copy an item, name gets ' (copy)' suffix, placed right after the source."""
    _validate_kind(kind)
    with _lock, _conn() as c:
        r = c.execute(f"SELECT * FROM {kind} WHERE id = ?", (item_id,)).fetchone()
        if r is None:
            raise ValueError(f"{kind.rstrip('s')} {item_id} not found")
        src = _row(r)
        with _lock, _conn() as c2:
            cur = c2.execute(
                f"INSERT INTO {kind} (name, body, position) VALUES (?, ?, ?)",
                (src["name"] + " (copy)", src["body"], src["position"] + 1),
            )
            new_id = cur.lastrowid
        # re-apply extra fields
        if kind == "agents" and src.get("system_prompt"):
            with _lock, _conn() as c3:
                c3.execute("UPDATE agents SET system_prompt = ? WHERE id = ?",
                           (src["system_prompt"], new_id))
        if kind == "skills" and src.get("kind"):
            with _lock, _conn() as c3:
                c3.execute("UPDATE skills SET kind = ? WHERE id = ?",
                           (src["kind"], new_id))
        return new_id


def move_item(kind: str, item_id: int, new_position: int) -> None:
    """Set the item's position. Values >= new_position shift down by 1."""
    _validate_kind(kind)
    new_position = max(0, int(new_position))
    with _lock, _conn() as c:
        r = c.execute(f"SELECT position FROM {kind} WHERE id = ?", (item_id,)).fetchone()
        if r is None:
            raise ValueError(f"{kind.rstrip('s')} {item_id} not found")
        old = r[0]
        if old == new_position:
            return
        if new_position > old:
            c.execute(f"UPDATE {kind} SET position = position - 1 WHERE position > ? AND position <= ? AND id != ?",
                      (old, new_position, item_id))
        else:
            c.execute(f"UPDATE {kind} SET position = position + 1 WHERE position >= ? AND position < ? AND id != ?",
                      (new_position, old, item_id))
        c.execute(f"UPDATE {kind} SET position = ? WHERE id = ?", (new_position, item_id))


def set_hidden(kind: str, item_id: int, hidden: bool) -> None:
    _validate_kind(kind)
    with _lock, _conn() as c:
        c.execute(f"UPDATE {kind} SET hidden = ? WHERE id = ?", (1 if hidden else 0, item_id))


def update_item(kind: str, item_id: int, name: Optional[str] = None,
                body: Optional[str] = None,
                system_prompt: Optional[str] = None,
                skill_kind: Optional[str] = None) -> None:
    _validate_kind(kind)
    with _lock, _conn() as c:
        r = c.execute(f"SELECT id FROM {kind} WHERE id = ?", (item_id,)).fetchone()
        if r is None:
            raise ValueError(f"{kind.rstrip('s')} {item_id} not found")
        fields, vals = [], []
        if name is not None:
            fields.append("name = ?"); vals.append(name.strip() or name)
        if body is not None:
            fields.append("body = ?"); vals.append(body)
        if system_prompt is not None and kind == "agents":
            fields.append("system_prompt = ?"); vals.append(system_prompt)
        if skill_kind is not None and kind == "skills":
            if skill_kind in ("read_page", "screenshot", "click", "fill",
                              "navigate", "extract", "list"):
                fields.append("kind = ?"); vals.append(skill_kind)
        if fields:
            vals.append(item_id)
            c.execute(f"UPDATE {kind} SET {', '.join(fields)} WHERE id = ?", vals)


def delete_item(kind: str, item_id: int) -> None:
    _validate_kind(kind)
    with _lock, _conn() as c:
        c.execute(f"DELETE FROM {kind} WHERE id = ?", (item_id,))
