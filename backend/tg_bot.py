"""Search Work — Telegram bot (long-poll, in-process).

A background thread polls getUpdates with the configured bot token and
serves:
  * Inline-button main menu (plugin functions, with icons)
  * /commands (scan, rate, chats, auto-scan, resumes, site, swap key, status, …)
  * free-form text → full AI tool-calling chat (same as the Work tab)
  * /swap key <url> <key> <model> — change the 3 global AI params

State (running/stop) lives in-process. When the plugin backend stops,
the bot stops too.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Optional

import httpx

import main as main_mod
import tools as tools_mod

_BOT = {
    "thread": None,
    "stop_event": threading.Event(),
    "last_update": 0,
    "username": "",
}

# Per-chat working context: {chat_id: {"account_id", "resume_id", "site_id", "site_label"}}
# Lets the user pick which profile + site the bot works with.
_CHAT_CTX: dict = {}

_TG_API = "https://api.telegram.org"


def _tg_cfg() -> dict:
    cfg = main_mod._merge_config(main_mod.load_config())
    return cfg.get("tg", {})


def _ai_cfg() -> dict:
    cfg = main_mod._merge_config(main_mod.load_config())
    return cfg.get("ai", {})


# ── TG API helpers ──────────────────────────────────────────────

def _tg_call(token: str, method: str, payload: Optional[dict] = None,
             timeout: float = 60.0) -> dict:
    payload = payload or {}
    with httpx.Client(timeout=timeout) as c:
        r = c.post(f"{_TG_API}/bot{token}/{method}", json=payload)
    try:
        data = r.json()
    except Exception:
        return {"ok": False, "error": f"HTTP {r.status_code}: {r.text[:200]}"}
    return data if isinstance(data, dict) else {"ok": True, "result": data}


def _send_message(token: str, chat_id: str, text: str,
                  reply_markup: Optional[dict] = None) -> dict:
    payload = {"chat_id": chat_id, "text": text[:4000]}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return _tg_call(token, "sendMessage", payload)


def _edit_message(token: str, chat_id: str, msg_id: int, text: str,
                  reply_markup: Optional[dict] = None) -> dict:
    payload = {"chat_id": chat_id, "message_id": msg_id, "text": text[:4000]}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return _tg_call(token, "editMessageText", payload)


def _send_photo(token: str, chat_id: str, photo: str, caption: str = "") -> dict:
    return _tg_call(token, "sendPhoto",
                    {"chat_id": chat_id, "photo": photo, "caption": caption[:1000]})


# ── Inline menu ─────────────────────────────────────────────────

def _first_account() -> Optional[dict]:
    return _list_account_candidates()[0] if _list_account_candidates() else None
def _list_account_candidates() -> list[dict]:
    """All accounts that have cookies: [{id, site_id, site_label, username}]."""
    out = []
    try:
        import vault as vault_mod
        sites = {s.get("id"): (s.get("label") or s.get("url") or f"site#{s.get('id')}")
                 for s in vault_mod.list_sites()}
        for s in vault_mod.list_sites():
            for r in vault_mod.list_accounts(s["id"]):
                if r.get("has_cookie") or r.get("cookie_count"):
                    out.append({
                        "id": r.get("id"),
                        "site_id": r.get("site_id"),
                        "site_label": sites.get(r.get("site_id"), f"site#{r.get('site_id')}"),
                        "username": r.get("username") or r.get("label") or f"#{r.get('id')}",
                    })
    except Exception:
        pass
    return out


def _ctx_account_id(chat_id: str) -> Optional[int]:
    """Current working account for this chat (user's pick, else first available)."""
    ctx = _CHAT_CTX.get(chat_id)
    if ctx and ctx.get("account_id"):
        return ctx["account_id"]
    cands = _list_account_candidates()
    return cands[0]["id"] if cands else None


def _ctx_account_meta(chat_id: str) -> dict:
    """Site/resume metadata for the current working account (for AI context)."""
    ctx = _CHAT_CTX.get(str(chat_id)) or {}
    acc = _ctx_account_id(chat_id)
    if acc is None:
        return {}
    try:
        import vault as vault_mod
        a = vault_mod.get_account_full(acc) or {}
        site_label = a.get("site_label") or ""
        if a.get("site_id"):
            for s in vault_mod.list_sites():
                if s.get("id") == a.get("site_id"):
                    site_label = s.get("label") or s.get("url") or site_label
                    break
        return {"account_id": acc, "username": a.get("username") or "",
                "site_id": a.get("site_id"), "site_label": site_label,
                "resume_id": ctx.get("resume_id")}
    except Exception:
        return {"account_id": acc}


def _list_resumes_for(chat_id: str) -> list[dict]:
    """Resumes for the current working account (for the resume picker)."""
    acc = _ctx_account_id(chat_id)
    if acc is None:
        return []
    try:
        res = tools_mod.dispatch_tool("list_resumes", {}, acc)
        return res.get("resumes", [])
    except Exception:
        return []


# ── Pickers (inline keyboards) ─────────────────────────────────

def _account_picker_keyboard() -> dict:
    def btn(text: str, cb: str) -> dict:
        return {"text": text, "callback_data": cb}
    cands = _list_account_candidates()
    rows = []
    for i, c in enumerate(cands):
        rows.append([btn(f"👤 {c['username']} · {c['site_label']}", f"acc:{c['id']}")])
    rows.append([btn("🔀 Re-pick account", "acc:pick")])
    return {"inline_keyboard": rows}


def _resume_picker_keyboard(account_id: int) -> dict:
    def btn(text: str, cb: str) -> dict:
        return {"text": text, "callback_data": cb}
    resumes = _list_resumes_for(str(account_id))
    rows = []
    for r in resumes[:12]:
        label = (r.get("title") or f"resume #{r.get('id')}")[:40]
        rows.append([btn(f"📄 {label}", f"res:{account_id}:{r.get('id')}")])
    rows.append([btn("🔀 Re-pick account", "acc:pick")])
    return {"inline_keyboard": rows}


def _menu_keyboard(chat_id: str = "") -> dict:
    def btn(text: str, cb: str) -> dict:
        return {"text": text, "callback_data": cb}
    rows = [
        [btn("🔀 Pick account/resume", "acc:pick")],
        [btn("📊 Scan", "menu:scan"), btn("⭐ Rate", "menu:rate")],
        [btn("💬 Chats", "menu:chats"), btn("🤖 Auto-scan", "menu:autoscan")],
        [btn("📄 Resumes", "menu:resumes"), btn("🧠 Skill-gaps", "menu:skilgaps")],
        [btn("🌐 My profile", "menu:site"), btn("⚙️ /swap key", "cmd:swap_key")],
        [btn("🔄 Refresh menu", "menu:home")],
    ]
    return {"inline_keyboard": rows}


# ── Menu actions (return text to show) ─────────────────────────

def _run_menu_action(token: str, chat_id: str, action: str) -> str:
    """Execute a menu callback. Returns the text to display."""
    acc = _ctx_account_id(chat_id)
    if acc is None and action not in ("swap_key", "pick_account"):
        return "⚠️ No connected account found. Add one in the plugin first."

    try:
        if action == "home":
            return "✅ Search Work bot online. Pick a function below, type /commands, or just write a task to the AI."
        if action == "pick_account":
            _CHAT_CTX[chat_id] = {}
            return "🔀 Pick which profile + site to work with (below):"
        if action == "scan":
            rid = _CHAT_CTX.get(str(chat_id), {}).get("resume_id")
            res = tools_mod.dispatch_tool("start_scan",
                                          {"resume_id": rid} if rid else {}, acc)
            rid = res.get("run_id", "")
            return f"📊 Scan started (run {rid}). I'll check it in a moment…\n\n(ask me with /scan status {rid} later)"
        if action == "rate":
            rid = _CHAT_CTX.get(str(chat_id), {}).get("resume_id")
            res = tools_mod.dispatch_tool("rate_vacancies",
                                          {"resume_id": rid} if rid else {}, acc)
            rated = res.get("rated", 0)
            failed = res.get("failed", 0)
            return f"⭐ Rated {rated} vacancies ({failed} failed)."
        if action == "chats":
            res = tools_mod.dispatch_tool("check_chats", {}, acc)
            dialogs = res.get("dialogs", [])
            stats = res.get("stats", {})
            return (f"💬 {len(dialogs)} dialogs.\n"
                    f"unread {stats.get('unread', 0)} · "
                    f"rejections {stats.get('rejections', 0)} · "
                    f"interviews {stats.get('interviews', 0)}")
        if action == "autoscan":
            rid = _CHAT_CTX.get(str(chat_id), {}).get("resume_id")
            res = tools_mod.dispatch_tool("auto_scan", {
                "resume_id": rid,
                "max_jobs": 20, "rate_limit": 10, "apply_count": 3,
                "with_cover": True, "tg_notify": False,
            }, acc)
            return "🤖 Auto-scan pipeline started. I'll report when done (or ask /autoscan)."
        if action == "resumes":
            res = tools_mod.dispatch_tool("list_resumes", {}, acc)
            items = res.get("resumes", [])
            lines = [f"📄 {len(items)} resumes for this account:"]
            for r in items[:10]:
                lines.append(f" • #{r.get('id')} {r.get('title','')[:40]}")
            lines.append("\nTap 🔀 Pick account/resume above to set the active resume.")
            return "\n".join(lines)
        if action == "skilgaps":
            rid = _CHAT_CTX.get(str(chat_id), {}).get("resume_id")
            res = tools_mod.dispatch_tool("skill_gap_analysis",
                                          {"resume_id": rid} if rid else {}, acc)
            gaps = res.get("gaps")
            if not gaps:
                return "🧠 No skill-gap data yet. Run a scan + rate first."
            missing = gaps.get("missing_skills", [])
            lines = [f"🧠 {len(missing)} missing skills:"]
            lines.append(" · ".join(missing[:15]))
            if gaps.get("advice"):
                lines.append(f"\n💡 {gaps['advice']}")
            return "\n".join(lines)
        if action == "site":
            # Open the profile via the site tool (generic, cookies-based)
            url = "https://hh.ru"
            try:
                import vault as vault_mod
                a = vault_mod.get_account_full(acc)
                if a and a.get("site_id"):
                    sites = vault_mod.list_sites()
                    for s in sites:
                        if s.get("id") == a.get("site_id"):
                            url = s.get("url", url)
                            break
            except Exception:
                pass
            res = tools_mod.dispatch_tool("site_list_links", {"url": url}, acc)
            links = res.get("links", {})
            prof = [v for k, v in links.items() if "profile" in v or "profile" in k.lower()]
            target = prof[0] if prof else url
            r2 = tools_mod.dispatch_tool("site_read_page", {"url": target}, acc)
            txt = (r2.get("text") or "")[:600]
            return f"🌐 {target}\n\n{txt or '(page empty)'}"
        if action == "swap_key":
            return "Send /swap key <base_url> <api_key> <model> to change the AI."
        return "✅ Done."
    except Exception as e:
        return f"⚠️ {str(e)[:300]}"


# ── /commands ───────────────────────────────────────────────────

def _handle_command(token: str, chat_id: str, acc_id: Optional[int], text: str) -> str:
    t = text.strip().lower()
    if t in ("/start", "/menu", "/help"):
        return _run_menu_action(token, chat_id, "home")
    if t.startswith("/scan"):
        return _run_menu_action(token, chat_id, "scan")
    if t.startswith("/rate"):
        return _run_menu_action(token, chat_id, "rate")
    if t.startswith("/chats"):
        return _run_menu_action(token, chat_id, "chats")
    if t.startswith("/autoscan") or t.startswith("/auto-scan"):
        return _run_menu_action(token, chat_id, "autoscan")
    if t.startswith("/resumes"):
        return _run_menu_action(token, chat_id, "resumes")
    if t.startswith("/skilgap") or t.startswith("/skill-gap"):
        return _run_menu_action(token, chat_id, "skilgaps")
    if t.startswith("/profile") or t.startswith("/site"):
        return _run_menu_action(token, chat_id, "site")
    if t.startswith("/status"):
        st = tools_mod.dispatch_tool("auto_scan_status", {}, acc_id)
        return f"🔄 Auto-scan: {st.get('state', st)}"
    if t.startswith("/swap"):
        # /swap key <url> <key> <model>
        parts = text.split()
        if len(parts) >= 4 and parts[1].lower() == "key":
            new_url, new_key, new_model = parts[2], parts[3], parts[4] if len(parts) > 4 else ""
            cfg = main_mod.load_config()
            cfg.setdefault("ai", {})
            cfg["ai"]["base_url"] = new_url
            cfg["ai"]["api_key"] = new_key
            if new_model:
                cfg["ai"]["model"] = new_model
            main_mod.save_config(cfg)
            return (f"✅ AI key swapped:\n  base_url {new_url}\n  model {new_model or '(unchanged)'}")
        return "Usage: /swap key <base_url> <api_key> <model>"
    if t.startswith("/pick"):
        return "Use the 🔀 Pick account/resume button in the menu (or /pick) to choose your profile + site."
    if t.startswith("/context"):
        m = _ctx_account_meta(chat_id)
        return ("📌 Current context:\n"
                f"  account {m.get('account_id') or 'none'}  {m.get('username','')}\n"
                f"  site: {m.get('site_label','')}  (site_id {m.get('site_id')})\n"
                f"  active resume: {m.get('resume_id') or 'auto'}\n"
                "Change it with /pick.")
    if t.startswith("/commands"):
        return ("Commands:\n"
                "/pick /context · /scan /rate /chats /autoscan /resumes /skilgaps /profile /status "
                "/swap key <url> <key> <model> /help\n"
                "Use the 🔀 Pick account/resume button to choose your profile + site. "
                "Or just write a task — the AI handles it.")
    return None  # not a command → fall through to AI


# ── AI free-form (full tool loop, same as Work tab) ────────────

def _ai_reply(token: str, chat_id: str, acc_id: Optional[int], user_text: str) -> str:
    ai = _ai_cfg()
    if not ai.get("base_url"):
        return "⚠️ AI not configured. Set Base URL / API key / Model in Settings (or /swap key)."
    # Inject the picked account/site/resume so the AI works with the user's chosen context
    meta = _ctx_account_meta(chat_id)
    extra_ctx = ""
    if meta:
        extra_ctx = ("Current working context (user-picked):\n"
                     f"  account_id {meta.get('account_id')}  "
                     f"username {meta.get('username','')}\n"
                     f"  site: {meta.get('site_label','')}  "
                     f"(site_id {meta.get('site_id')})\n"
                     f"  active resume_id: {meta.get('resume_id') or 'none (auto)'}\n"
                     "Use the account_id + resume_id above for scan/rate/skill-gap/apply tools.\n")
    msgs = [
        {"role": "system", "content": tools_mod._build_system_prompt(acc_id or 0) + "\n\n" + extra_ctx},
        {"role": "user", "content": user_text},
    ]
    res = tools_mod.run_chat_with_tools(msgs, acc_id or 0)
    if not res.get("ok"):
        return f"⚠️ {res.get('error', 'AI error')}"
    out = res.get("response", "").strip()
    acts = res.get("actions_taken", [])
    prefix = ""
    if acts:
        prefix = "🔧 " + " → ".join(acts[:6]) + "\n\n"
    return prefix + (out or "(no reply)")[:3500]


# ── Long-poll loop ──────────────────────────────────────────────

def _poll_loop():
    cfg = _tg_cfg()
    token = cfg.get("token", "")
    if not token:
        return
    # Verify the bot is alive + grab its username
    me = _tg_call(token, "getMe", timeout=15.0)
    if not me.get("ok"):
        _BOT["username"] = ""
        return
    _BOT["username"] = me["result"].get("username", "")

    allowed_chats = [str(x).strip() for x in str(cfg.get("chat_id", "")).split(",") if str(x).strip()]

    # On startup, send a ready message with the menu
    for ch in allowed_chats:
        _send_message(token, ch, f"✅ Search Work bot started (@{_BOT['username']}).\nWrite /commands or pick your account below:", _account_picker_keyboard())

    while not _BOT["stop_event"].is_set():
        resp = _tg_call(token, "getUpdates",
                        {"offset": _BOT["last_update"] + 1, "timeout": 40},
                        timeout=60.0)
        if not resp.get("ok"):
            # transient error — back off a bit
            time.sleep(2)
            continue
        for upd in resp.get("results", []) or resp.get("result", []):
            _BOT["last_update"] = upd.get("update_id", _BOT["last_update"])
            _process_update(token, upd, allowed_chats)
    # stopped
    for ch in allowed_chats:
        _send_message(token, ch, "🛑 Search Work bot stopped.")


def _process_update(token: str, upd: dict, allowed_chats: list):
    msg = upd.get("message")
    if not msg:
        # callback query
        cq = upd.get("callback_query")
        if cq:
            _handle_callback(token, cq)
            return
        return

    chat = msg.get("chat", {})
    chat_id = str(chat.get("id", ""))
    if allowed_chats and chat_id not in allowed_chats:
        return  # ignore other chats
    acc = _ctx_account_id(chat_id)

    # 1) Inline callback buttons
    if msg.get("text", "").startswith("/swap") or "menu:" in str(msg.get("text", "")):
        pass

    text = (msg.get("text") or "").strip()

    # command handling
    if text.startswith("/"):
        if text.lower().startswith("/pick"):
            _send_message(token, chat_id, "🔀 Choose the account / site to work with:", _account_picker_keyboard())
            return
        out = _handle_command(token, chat_id, acc, text)
        if out is not None:
            _send_message(token, chat_id, out, _menu_keyboard(chat_id) if text.lower() in ("/start", "/help", "/menu") else None)
        else:
            _send_message(token, chat_id, "⚠️ Unknown command. Try /commands.")
        return

    # free-form → AI
    if text:
        # typing indicator
        _tg_call(token, "sendChatAction", {"chat_id": chat_id, "action": "typing"}, timeout=10.0)
        reply = _ai_reply(token, chat_id, acc, text)
        _send_message(token, chat_id, reply, _menu_keyboard(chat_id))


def _handle_callback(token: str, cq: dict):
    chat_id = str(cq.get("message", {}).get("chat", {}).get("id", ""))
    data = cq.get("data", "")
    _tg_call(token, "answerCallbackQuery", {"callback_query_id": cq.get("id")}, timeout=10.0)
    msg_id = cq.get("message", {}).get("message_id", 0)

    # Pick account → show resume picker for that account
    if data.startswith("acc:"):
        aid = data.split(":", 1)[1]
        if aid == "pick":
            out = "🔀 Choose the account / site to work with:"
            _edit_message(token, chat_id, msg_id, out, _account_picker_keyboard())
        else:
            acc_id = int(aid)
            _CHAT_CTX[chat_id] = {"account_id": acc_id, "resume_id": None}
            out = f"✅ Working with account {acc_id}."
            _edit_message(token, chat_id, msg_id,
                          out + "\nNow pick the active resume:",
                          _resume_picker_keyboard(acc_id))
        return

    # Pick resume for a specific account
    if data.startswith("res:"):
        parts = data.split(":")  # res:<account_id>:<resume_id>
        if len(parts) == 3:
            acc_id, res_id = int(parts[1]), int(parts[2])
            _CHAT_CTX[chat_id] = {"account_id": acc_id, "resume_id": res_id}
            label = _ctx_account_meta(chat_id)
            out = (f"✅ Context set:\n  account {acc_id}\n  resume {res_id}"
                   f"\n  site: {label.get('site_label','')}")
            _edit_message(token, chat_id, msg_id, out, _menu_keyboard(chat_id))
        return

    if data.startswith("menu:"):
        action = data.split(":", 1)[1]
        out = _run_menu_action(token, chat_id, action)
        _edit_message(token, chat_id, msg_id, out, _menu_keyboard(chat_id))
    elif data == "cmd:swap_key":
        _edit_message(token, chat_id, msg_id,
                      "Send /swap key <base_url> <api_key> <model>",
                      _menu_keyboard(chat_id))


# ── Public API (called from main.py routes) ─────────────────────

def start() -> dict:
    if _BOT["thread"] and _BOT["thread"].is_alive() and not _BOT["stop_event"].is_set():
        return {"ok": True, "already": True, "username": _BOT["username"]}
    cfg = _tg_cfg()
    if not cfg.get("token"):
        return {"ok": False, "error": "No bot token in settings"}
    _BOT["stop_event"].clear()
    _BOT["thread"] = threading.Thread(target=_poll_loop, daemon=True)
    _BOT["thread"].start()
    return {"ok": True, "started": True}


def stop() -> dict:
    _BOT["stop_event"].set()
    t = _BOT["thread"]
    _BOT["thread"] = None
    if t:
        t.join(timeout=5)
    return {"ok": True, "stopped": True}


def status() -> dict:
    return {"running": bool(_BOT["thread"] and _BOT["thread"].is_alive()
                            and not _BOT["stop_event"].is_set()),
            "username": _BOT["username"]}
