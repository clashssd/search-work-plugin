"""Automation section — chat checks.

Deterministic hh.ru chat-page parsing with LLM fallback for other sites.
Returns structured stats (dialogs, unread, interviews, rejections) plus
AI-suggested next steps.
"""

import json
import re
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from typing import Callable, Optional

import agent as agent_mod

# ── Logging ─────────────────────────────────────────────────────

def _log_line(msg: str) -> None:
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(f"[automation] {ts} {msg}", file=sys.stderr, flush=True)


# ── State / concurrency ─────────────────────────────────────────

_AUTOMATION_STATE = {
    "running": False,
    "cancel": threading.Event(),
}


def automation_status() -> dict:
    return {
        "running": _AUTOMATION_STATE["running"],
        "cancelled": _AUTOMATION_STATE["cancel"].is_set(),
    }


def cancel_automation() -> dict:
    _AUTOMATION_STATE["cancel"].set()
    return {"ok": True, "cancelled": True}


# ── hh.ru chat parsing helpers ─────────────────────────────────

_HH_CHAT_MAP = {
    "interview": "interview",
    "reject": "rejection",
    "new": "new_response",
    "closed": "closed",
    "archived": "archived",
    "in_progress": "in_progress",
    "waiting_your_response": "waiting_response",
    "waiting_employer_response": "waiting_employer",
}


def _is_hh_chat_url(url: str) -> bool:
    u = (url or "").lower()
    return "hh.ru" in u and "/chat" in u


def _heuristic_unread(d: dict) -> int:
    """Heuristic unread detection: if the last message is from the employer
    and the user hasn't replied since, mark as unread."""
    last_msg = d.get("last_message") or {}
    if not isinstance(last_msg, dict):
        return int(d.get("unread", 0) or 0)
    if last_msg.get("from") == "employer" and not d.get("user_replied"):
        return int(d.get("unread", 0) or 1)
    return int(d.get("unread", 0) or 0)


def _extract_last_messages(d: dict) -> dict:
    """Extract last_user_message, last_employer_message, last_message_from from dialog dict."""
    messages = d.get("messages") or []
    user_msgs = [m for m in messages if isinstance(m, dict) and m.get("from") == "user"]
    employer_msgs = [m for m in messages if isinstance(m, dict) and m.get("from") == "employer"]
    last_user = user_msgs[-1] if user_msgs else None
    last_employer = employer_msgs[-1] if employer_msgs else None
    last_all = messages[-1] if messages else None
    return {
        "last_user_message": (last_user or {}).get("text", "") if last_user else "",
        "last_employer_message": (last_employer or {}).get("text", "") if last_employer else "",
        "last_message_from": (last_all or {}).get("from", "") if last_all else "",
        "message_count": len(messages),
    }


# ── Generic multi-site DOM heuristics ─────────────────────────
# Sites that share the chat-list pattern: a list of <li>/<a>/<div> rows,
# each with title + timestamp + preview + optional unread badge.
# Sites: habr, rabota.ru, getmatch, superjob, headHunter, linkedin,
# any other SPA with a chat sidebar.

_CHAT_ROW_SELECTORS = [
    # hh.ru
    "a[data-qa^='chatik-open-chat']",
    # habr / superjob
    ".chat-item", ".chat-row", ".message-item", ".messenger-item",
    # generic list patterns
    "ul.chat-list > li", "ul.messages > li", "ol.chat-list > li",
    # linkedin (sidebar conversations)
    "div.conversation-list > div", "div.chat-list > div",
    "a.conversation-link", "li.conversation",
    # generic: any <a> that has a data-qa or data-test attr with 'chat'/'msg'
    "[data-qa*='chat']", "[data-test*='chat']", "[data-qa*='message']",
    "[class*='chat-row']", "[class*='chat-item']", "[class*='msg-item']",
]

_UNREAD_SELECTORS = [
    "[class*='badge']", "[class*='counter']", "[class*='unread']",
    "[class*='dot']", "[data-unread]", "[aria-label*='unread']",
    "span.new", "span.counter", "span.badge",
]


def _extract_unread_from_dom(row) -> int:
    """Try to find an unread badge/counter inside a chat row element."""
    for sel in _UNREAD_SELECTORS:
        try:
            els = row.query_selector_all(sel)
            for el in els:
                txt = (el.inner_text() or "").strip()
                if txt.isdigit():
                    return int(txt)
                aria = (el.get_attribute("aria-label") or "").lower()
                m = re.search(r"(\d+)\s*unread", aria)
                if m:
                    return int(m.group(1))
                du = el.get_attribute("data-unread")
                if du and du.isdigit():
                    return int(du)
        except Exception:
            continue
    return 0


def _extract_row_text(row) -> tuple:
    """Extract structured fields from a row's innerText.

    Returns (title, ts, employer, preview, unread_from_text).
    """
    text = (row.inner_text() or "").strip()
    if not text:
        return ("", "", "", "", 0)
    parts = [p.strip() for p in text.split("\n") if p.strip()]
    if not parts:
        return ("", "", "", "", 0)
    title = parts[0]
    ts = ""
    employer = ""
    preview_parts = []
    for p in parts[1:]:
        if not p:
            continue
        if not ts and len(p) <= 14 and (
            re.match(r"^\d{1,2}:\d{2}", p) or
            p.lower() in ("yesterday", "today", "vchera", "segodnya")
            or re.match(r"^\d{1,2}\.\d{1,2}", p)
        ):
            ts = p
        elif not employer and len(p) < 60 and not p.isdigit():
            employer = p
        else:
            preview_parts.append(p)
    unread_from_text = 0
    if preview_parts and preview_parts[-1].isdigit():
        unread_from_text = int(preview_parts.pop())
    preview = " | ".join(preview_parts)
    return (title, ts, employer, preview, unread_from_text)


def _parse_generic_chat_dom(sb, page_url: str, site_hint: str = "") -> dict:
    """Generic DOM parse of chat lists on non-hh sites.

    Tries a cascade of row selectors and falls back to LLM if nothing found.
    Returns {ok, dialogs, stats}.
    """
    out = {"ok": False, "dialogs": [], "stats": {}}
    rows = []
    matched_sel = ""
    for sel in _CHAT_ROW_SELECTORS:
        try:
            found = sb.page.query_selector_all(sel)
            if found and len(found) >= 2:
                rows = found
                matched_sel = sel
                break
        except Exception:
            continue
    if not rows:
        return out

    # Scroll to force lazy-load
    try:
        sb.page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        time.sleep(0.6)
        for sel in _CHAT_ROW_SELECTORS:
            try:
                found = sb.page.query_selector_all(sel)
                if found and len(found) > len(rows):
                    rows = found
                    matched_sel = sel
                    break
            except Exception:
                continue
    except Exception:
        pass

    base = (page_url or "").rstrip("/")
    parsed = []
    unread_total = 0
    for row in rows:
        try:
            href = row.get_attribute("href") or ""
            if not href:
                inner_a = row.query_selector("a")
                if inner_a:
                    href = inner_a.get_attribute("href") or ""
            title, ts, employer, preview, unread_txt = _extract_row_text(row)
            if not title and not preview:
                continue
            unread = _extract_unread_from_dom(row) or unread_txt
            url = href
            if url and url.startswith("/"):
                host = base.split("/")[2] if base and base.startswith("http") else ""
                url = f"https://{host}" + url if host else url
            elif url and not url.startswith("http"):
                url = base + url if base else url

            blob = (title + " " + preview + " " + employer).lower()
            if "собеседован" in blob or "interview" in blob:
                status = "interview"
            elif "отказ" in blob or "reject" in blob or "refus" in blob or "не подошли" in blob:
                status = "rejection"
            elif unread:
                status = "unread"
            else:
                status = "active"
            parsed.append({
                "id": (href or "").strip("/").split("/")[-1] or "",
                "title": title[:200],
                "status": status,
                "unread": unread,
                "last_message_at": ts,
                "url": url,
                "last_message_from": "employer",
                "last_employer_message": preview[:300],
                "last_user_message": "",
                "employer": employer,
            })
            unread_total += unread
        except Exception:
            continue

    if not parsed:
        return out
    interview_count = sum(1 for d in parsed if d.get("status") == "interview")
    rejection_count = sum(1 for d in parsed if d.get("status") == "rejection")
    out["ok"] = True
    out["dialogs"] = parsed
    out["stats"] = {
        "total": len(parsed),
        "unread_total": unread_total,
        "interviews": interview_count,
        "rejections": rejection_count,
    }
    _log_line(f"generic_dom: {site_hint} matched='{matched_sel}' rows={len(parsed)} unread={unread_total}")
    return out


def _parse_hh_chat_dom(sb, page_url: str) -> dict:
    """Deterministic DOM parse of hh.ru's /chat row list.

    Each row is <a data-qa="chatik-open-chat-{id}" href="/chat/{id}"> and its
    innerText is newline-separated:
      title | timestamp | employer | last_message_preview | [unread_count]
    The trailing integer (when present) is the unread badge. Returns
    {ok, dialogs, stats} with unread/last-message fields populated.
    """
    out = {"ok": False, "dialogs": [], "stats": {}}
    try:
        rows = sb.page.query_selector_all("a[data-qa^='chatik-open-chat']")
    except Exception:
        rows = []
    if not rows:
        # Scroll once to force lazy-rendered rows into the DOM, then retry.
        try:
            sb.page.evaluate("window.scrollBy(0, document.body.scrollHeight)")
            time.sleep(0.8)
            rows = sb.page.query_selector_all("a[data-qa^='chatik-open-chat']")
        except Exception:
            rows = []
    if not rows:
        return out

    base = (page_url or "").rstrip("/")
    parsed = []
    unread_total = 0
    for row in rows:
        try:
            text = (row.inner_text() or "").strip()
            href = row.get_attribute("href") or ""
            if not text:
                continue
            parts = [p.strip() for p in text.split("\n")]
            # Collapse: last field may be an int unread count.
            unread = 0
            if parts and parts[-1].isdigit():
                unread = int(parts.pop())
            title = parts[0] if parts else ""
            ts = parts[1] if len(parts) > 1 else ""
            employer = parts[2] if len(parts) > 2 else ""
            preview = " | ".join(parts[3:]) if len(parts) > 3 else ""
            # Build absolute URL from the relative href.
            url = href
            if url and url.startswith("/"):
                url = "https://hh.ru" + url
            elif url and not url.startswith("http"):
                url = base + url if base else url
            # Classify status from title/preview keywords + unread flag
            blob = (title + " " + preview + " " + employer).lower()
            if "собеседован" in blob or "interview" in blob:
                status = "interview"
            elif "отказ" in blob or "reject" in blob or "refus" in blob or "не подошли" in blob:
                status = "rejection"
            elif unread:
                status = "unread"
            else:
                status = "active"
            parsed.append({
                "id": (href or "").strip("/").split("/")[-1] or "",
                "title": title[:200],
                "status": status,
                "unread": unread,
                "last_message_at": ts,
                "url": url,
                "last_message_from": "employer",
                "last_employer_message": preview,
                "last_user_message": "",
                "employer": employer,
            })
            unread_total += unread
        except Exception:
            continue
    interview_count = sum(1 for d in parsed if d.get("status") == "interview")
    rejection_count = sum(1 for d in parsed if d.get("status") == "rejection")
    out["ok"] = bool(parsed)
    out["dialogs"] = parsed
    out["stats"] = {
        "total": len(parsed),
        "unread_total": unread_total,
        "interviews": interview_count,
        "rejections": rejection_count,
    }
    return out


def _parse_hh_chat_state(raw_html: str, page_url: str = "") -> dict:
    """Extract chat data from hh.ru's embedded JSON state template.

    Returns {ok, dialogs, stats} where dialogs is a list of:
      {id, title, status, unread, last_message_at, url}
    stats = {total, unread_total, interviews, rejections, ...}
    """
    out = {"ok": False, "dialogs": [], "stats": {}}
    m = re.search(
        r'<template[^>]*id="HH-Lux-InitialState"[^>]*>(.*?)</template>',
        raw_html, re.DOTALL)
    if not m:
        return out
    try:
        import html as _html
        state = json.loads(_html.unescape(m.group(1)))
    except Exception:
        return out

    chat_block = None
    for key in ("vacancyChat", "chat", "messenger"):
        if key in state:
            chat_block = state[key]
            break
    if not chat_block:
        # Try nested structures
        for k, v in state.items():
            if isinstance(v, dict) and "dialogs" in v:
                chat_block = v
                break
    if not chat_block:
        return out

    dialogs = chat_block.get("dialogs") or chat_block.get("items") or []
    parsed_dialogs = []
    unread_total = 0
    interview_count = 0
    rejection_count = 0

    for d in dialogs:
        if not isinstance(d, dict):
            continue
        raw_status = str(d.get("status") or d.get("state") or "").lower()
        status = _HH_CHAT_MAP.get(raw_status, raw_status)
        unread = d.get("unreadOnly") or d.get("unreadCount") or 0
        try:
            unread = int(unread)
        except (ValueError, TypeError):
            unread = 0
        if "interview" in status or "собеседовани" in (d.get("title") or "").lower():
            interview_count += 1
        if "reject" in status or "отказ" in (d.get("title") or "").lower() or "refus" in status:
            rejection_count += 1
        last_at = d.get("lastMessageAt") or d.get("updatedAt") or ""
        # hh chat URLs use the vacancy id, not the chat dialog id
        vac_id = (d.get("vacancy") or {}).get("id") or d.get("vacancyId") or d.get("vacancy_id") or ""
        url = f"https://hh.ru/vacancy/{vac_id}" if vac_id else ""

        # Determine last message from: hh.ru may embed lastMessage in state
        last_msg_raw = d.get("lastMessage") or d.get("last_message") or {}
        last_msg_from = ""
        last_msg_text = ""
        if isinstance(last_msg_raw, dict):
            last_msg_from = "user" if (last_msg_raw.get("sender") or last_msg_raw.get("from") == "user") else "employer"
            last_msg_text = (last_msg_raw.get("text") or last_msg_raw.get("body") or "")[:300]
        elif isinstance(last_msg_raw, str):
            last_msg_text = last_msg_raw[:300]

        # Heuristic unread: employer last + no user reply after
        unread_flag = unread
        if last_msg_from == "employer" and not d.get("userReplied") and unread_flag == 0:
            unread_flag = 1
        unread_total += unread_flag

        parsed_dialogs.append({
            "id": str(d.get("id", "")),
            "title": (d.get("title") or d.get("subject") or "")[:200],
            "status": status,
            "unread": unread_flag,
            "last_message_at": str(last_at)[:32] if last_at else "",
            "url": url,
            "last_message_from": last_msg_from,
            "last_employer_message": last_msg_text if last_msg_from == "employer" else "",
            "last_user_message": last_msg_text if last_msg_from == "user" else "",
        })

    out["ok"] = True
    out["dialogs"] = parsed_dialogs
    out["stats"] = {
        "total": len(parsed_dialogs),
        "unread_total": unread_total,
        "interviews": interview_count,
        "rejections": rejection_count,
    }
    return out


# ── LLM fallback for non-hh sites ──────────────────────────────

def _llm_chat_summary(sb, ai: dict, page_text: str, emit) -> dict:
    """Use LLM to summarize chat-like content from a non-hh site."""
    try:
        prompt = (
            "Analyze the text below which contains conversation/chat data from a "
            "job site. Extract structured JSON with keys: dialogs (array of "
            "{title, status, unread, last_message_at}), stats (object with "
            "total, unread_total, interviews, rejections). "
            "If no chat content is visible, return empty arrays and zero stats. "
            "Reply with ONLY the JSON object.\n\n"
            + page_text[:8000]
        )
        reply = agent_mod._llm_call(
            ai, [{"role": "user", "content": prompt}],
            max_tokens=1500, temperature=0.2)
        text = (reply.get("content") or "").strip()
        if text.startswith("```"):
            parts = text.split("```")
            if len(parts) >= 2:
                text = parts[1].strip()
                if text.lower().startswith("json"):
                    text = text[4:].strip()
        try:
            obj = json.loads(text)
        except Exception:
            i, j = text.find("{"), text.rfind("}")
            if i < 0 or j <= i:
                return {"ok": False, "dialogs": [], "stats": {},
                        "error": "LLM returned no valid JSON"}
            obj = json.loads(text[i:j + 1])
        dialogs = obj.get("dialogs") or []
        stats = obj.get("stats") or {}
        # Normalize
        clean_dialogs = []
        for d in dialogs:
            if not isinstance(d, dict):
                continue
            clean_dialogs.append({
                "id": str(d.get("id", "")),
                "title": str(d.get("title", ""))[:200],
                "status": str(d.get("status", "unknown")),
                "unread": int(d.get("unread", 0) or 0),
                "last_message_at": str(d.get("last_message_at", ""))[:32],
                "url": str(d.get("url", "")),
            })
        for k in ("total", "unread_total", "interviews", "rejections"):
            if k not in stats:
                stats[k] = 0
            try:
                stats[k] = int(stats[k])
            except (ValueError, TypeError):
                stats[k] = 0
        return {"ok": True, "dialogs": clean_dialogs, "stats": stats}
    except Exception as e:
        return {"ok": False, "dialogs": [], "stats": {}, "error": str(e)}


# ── AI suggestions ──────────────────────────────────────────────

def _ai_suggestions(ai: dict, stats: dict, dialogs: list,
                    rctx: str = "") -> list[str]:
    """Generate 3–5 actionable next-step suggestions from chat stats."""
    try:
        dialog_lines = []
        for d in dialogs[:10]:
            dialog_lines.append(
                f"- [{d.get('status', '?')}] {d.get('title', '')[:80]} "
                f"(unread: {d.get('unread', 0)})")
        dl_text = "\n".join(dialog_lines) if dialog_lines else "(no dialogs listed)"
        prompt = (
            "You are a career advisor. Based on the chat statistics below, "
            "provide 3-5 short, actionable next-step suggestions in Russian. "
            "Focus on: responding to unread messages, preparing for interviews, "
            "following up on rejections, improving response time, and adjusting "
            "search strategy. Be specific and practical. Format as a plain list "
            "(one item per line, no markdown bullets).\n\n"
            f"STATS: {json.dumps(stats, ensure_ascii=False)}\n"
            f"RECENT DIALOGS:\n{dl_text}\n"
            + (f"\nRESUME CONTEXT:\n{rctx[:1500]}\n" if rctx else "")
        )
        reply = agent_mod._llm_call(
            ai, [{"role": "user", "content": prompt}],
            max_tokens=500, temperature=0.4)
        text = (reply.get("content") or "").strip()
        if text.startswith("```"):
            parts = text.split("```")
            if len(parts) >= 2:
                text = parts[1].strip()
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        # Remove leading bullet markers
        cleaned = []
        for ln in lines:
            ln = re.sub(r"^[•\-\*\d+\.\s]+", "", ln)
            if ln:
                cleaned.append(ln)
        return cleaned[:5]
    except Exception as e:
        _log_line(f"AI suggestions failed: {e}")
        return []


# ── Auto-answer: compose + send a reply in a specific chat ─────

def _tg_send_report(text: str) -> bool:
    """Send a report to the configured Telegram bot. Returns True on success."""
    try:
        import main as _m
        cfg = _m.load_config()
        tg = cfg.get("tg", {})
        token = tg.get("token") or ""
        chat_id = tg.get("chat_id") or ""
        if not token or not chat_id:
            return False
        import httpx
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        with httpx.Client(timeout=15) as client:
            r = client.post(url, json={"chat_id": chat_id, "text": text[:4000]})
            return bool(r.json().get("ok"))
    except Exception as e:
        _log_line(f"TG send failed: {e}")
        return False


def auto_answer_all(account_id: int, dialog_urls: list,
                   resume_id: Optional[int] = None,
                   max_dialogs: int = 0,
                   quiet_minutes: int = 60,
                   tg_notify: bool = False) -> dict:
    """Auto-answer multiple dialogs in sequence (unread / silent chats first).

    dialog_urls: list of {url, title, status, unread, last_message_at}.
    quiet_minutes: only answer dialogs whose last message is >= quiet_minutes old
                   OR are unread. max_dialogs=0 means all matching.
    Returns {ok, answered, failed, replies, tg_sent}.
    """
    _AUTOMATION_STATE["running"] = True
    _AUTOMATION_STATE["cancel"].clear()
    now = datetime.now(timezone.utc)
    answered = 0
    failed = 0
    replies = []
    tg_sent = False

    # Filter to targets that need a reply: unread OR last message older than quiet window
    targets = []
    for d in (dialog_urls or []):
        url = d.get("url") or ""
        if not url:
            continue
        if d.get("unread", 0) > 0:
            targets.append(d)
            continue
        # Heuristic: if last_message_at looks older than quiet window, include it.
        last = str(d.get("last_message_at") or "")
        if last and _is_chat_quiet(last, quiet_minutes):
            targets.append(d)

    if max_dialogs > 0:
        targets = targets[:max_dialogs]

    for i, d in enumerate(targets):
        if _AUTOMATION_STATE["cancel"].is_set():
            break
        res = auto_answer_dialog(account_id, d["url"], resume_id)
        if res.get("ok") and res.get("sent"):
            answered += 1
            replies.append({"url": d["url"], "title": d.get("title", ""),
                            "reply": (res.get("reply") or "")[:200],
                            "sent": True})
            _log_line(f"auto_answer_all {i + 1}/{len(targets)}: sent in {d.get('title','?')[:40]}")
        else:
            failed += 1
            replies.append({"url": d["url"], "title": d.get("title", ""),
                            "reply": (res.get("reply") or res.get("error") or ""),
                            "sent": False})
            _log_line(f"auto_answer_all {i + 1}/{len(targets)}: failed {d.get('title','?')[:40]}: {res.get('error','?')}")
        time.sleep(1.5)  # gentle pacing between dialogs

    # TG report
    if tg_notify and (answered or failed):
        lines = [f"🤖 Auto-answer report · {len(targets)} targeted"]
        lines.append(f"✅ Sent: {answered}   ❌ Failed: {failed}")
        for r in replies[:10]:
            mark = "✓" if r.get("sent") else "✗"
            lines.append(f"{mark} {r.get('title') or r.get('url')}")
        tg_sent = _tg_send_report("\n".join(lines))

    return {"ok": True, "answered": answered, "failed": failed,
            "replies": replies, "tg_sent": tg_sent,
            "targeted": len(targets)}


def _is_chat_quiet(last_message_at: str, quiet_minutes: int) -> bool:
    """True when the last message timestamp is >= quiet_minutes old.

    Accepts ISO (hh.ru state template) or a short local time "HH:MM".
    Unparseable timestamps are treated as not-quiet.
    """
    raw = (last_message_at or "").strip()
    if not raw:
        return False
    parsed = None
    try:
        # ISO / full datetime
        from datetime import datetime as _dt
        parsed = _dt.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
    except Exception:
        parsed = None
    if parsed is None:
        # hh.ru short "HH:MM" — treat as today-local
        m = re.match(r"^(\d{1,2}):(\d{2})$", raw)
        if m:
            now_local = datetime.now()
            hh, mm = int(m.group(1)), int(m.group(2))
            ts = now_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
            return (now_local - ts).total_seconds() >= quiet_minutes * 60
        return False
    age_min = (datetime.now(timezone.utc) - parsed).total_seconds() / 60.0
    return age_min >= quiet_minutes


def auto_answer_dialog(account_id: int,
                      dialog_url: str,
                      resume_id: Optional[int] = None) -> dict:
    """Open the specific chat URL, read the full thread, compose an AI reply
    based on the user's resume + entire chat context, and send it via Playwright.

    Returns {ok, sent, reply, error}.
    """
    _AUTOMATION_STATE["running"] = True
    _AUTOMATION_STATE["cancel"].clear()
    sb = None
    try:
        ai = agent_mod._ai_settings()
        sb = agent_mod.SessionBrowser(account_id)
        if not dialog_url:
            return {"ok": False, "sent": False, "error": "dialog_url is required"}
        sb.skill("navigate", {"url": dialog_url, "timeout_ms": 30000})
        time.sleep(1.2)

        # Read the full chat thread from the page
        page_text = ""
        try:
            page_text = sb.page.content()
        except Exception:
            pass
        read = sb.skill("read_page", {"url": dialog_url,
                                      "timeout_ms": 30000,
                                      "text_cap": 16000})
        thread_text = (read.get("text") or "")[:12000]

        # Get resume context
        rctx = ""
        try:
            import resume as _r
            if resume_id:
                rctx = _r.resume_context_resume(account_id, resume_id) or _r.resume_context(account_id)
            else:
                rctx = _r.resume_context(account_id)
        except Exception:
            pass

        # Build LLM prompt: full resume + entire chat thread + instruction to compose a reply
        prompt = (
            "You are an experienced job candidate writing a reply in a job chat. "
            "Below is the candidate's resume context and the full chat thread. "
            "Write a polite, professional, concise reply (2-4 sentences) in Russian "
            "that moves the process forward. If the last message is a rejection, "
            "thank them and ask for feedback or express continued interest. "
            "If it's an interview invitation, confirm availability and show enthusiasm. "
            "If it's waiting for your response, provide the requested information proactively. "
            "If it's unread from the employer, acknowledge and respond to their point. "
            "Reply with ONLY the reply text, no quotes, no markdown.\n\n"
            f"RESUME CONTEXT:\n{rctx[:4000]}\n\n"
            f"CHAT THREAD:\n{thread_text}\n\n"
            "REPLY:"
        )
        reply = agent_mod._llm_call(
            ai, [{"role": "user", "content": prompt}],
            max_tokens=400, temperature=0.3)
        reply_text = (reply.get("content") or "").strip()
        if reply_text.startswith('"') or reply_text.endswith('"'):
            reply_text = reply_text.strip('"')
        if not reply_text:
            return {"ok": False, "sent": False,
                    "error": "LLM returned empty reply"}

        # Find the chat composer textarea/input and send
        sent = False
        try:
            # Try common hh.ru composer selectors
            selectors = [
                "textarea[name='message']",
                "textarea[placeholder*='onmessage']",
                "textarea[placeholder*='message']",
                "textarea[placeholder*='ответ']",
                "textarea[placeholder*='написать']",
                "div[contenteditable='true']",
                "textarea",
            ]
            target_el = None
            for sel in selectors:
                try:
                    target_el = sb.page.query_selector(sel)
                    if target_el:
                        break
                except Exception:
                    continue
            if target_el:
                target_el.fill(reply_text)
                time.sleep(0.4)
                # Find and click the send button
                send_sels = [
                    "button:has-text('Send')",
                    "button:has-text('Отправить')",
                    "button[type='submit']",
                    "button.send",
                    "button[class*='send']",
                ]
                clicked = False
                for ssel in send_sels:
                    try:
                        btn = sb.page.query_selector(ssel)
                        if btn and btn.is_visible():
                            btn.click()
                            clicked = True
                            break
                    except Exception:
                        continue
                if not clicked:
                    # Fallback: press Enter in the composer
                    target_el.press("Enter")
                time.sleep(1.0)
                sent = True
                _log_line(f"auto_answer sent in {dialog_url}: {len(reply_text)} chars")
            else:
                _log_line(f"auto_answer: no composer found in {dialog_url}")
        except Exception as e:
            _log_line(f"auto_answer send failed: {e}")

        return {"ok": True, "sent": sent, "reply": reply_text,
                "dialog_url": dialog_url}

    except Exception as e:
        _log_line(f"auto_answer error: {e}\n{traceback.format_exc()}")
        return {"ok": False, "sent": False, "error": str(e)}
    finally:
        if sb:
            sb.close()
        _AUTOMATION_STATE["running"] = False


# ── Main entry point ────────────────────────────────────────────

def check_chats(account_id: int, site_url: str,
                on_event: Optional[Callable] = None,
                with_ai: bool = True) -> dict:
    """Check the account's chat page and return structured stats + AI tips.

    site_url: optional override; if empty, hh.ru chat is used as the default.
    """
    _AUTOMATION_STATE["running"] = True
    _AUTOMATION_STATE["cancel"].clear()
    emit = on_event or (lambda e: None)
    sb = None
    try:
        sb = agent_mod.SessionBrowser(account_id)
        # Determine target URL: hh.ru chat page by default, or user override.
        target = site_url or "https://hh.ru/chat"
        is_hh = _is_hh_chat_url(target)
        sb.skill("navigate", {"url": target, "timeout_ms": 30000})
        time.sleep(0.8)

        dialogs = []
        stats = {}
        # 1) For hh.ru: dedicated DOM parse first — it carries the real
        #    unread badges + last-message previews + status classification.
        dom_parsed = {"ok": False, "dialogs": [], "stats": {}}
        if is_hh:
            dom_parsed = _parse_hh_chat_dom(sb, target)
            if dom_parsed["ok"] and dom_parsed["dialogs"]:
                dialogs = dom_parsed["dialogs"]
                stats = dom_parsed["stats"]
        # 2) Generic multi-site DOM heuristic (habr, rabota, getmatch,
        #    linkedin, superjob, any SPA chat sidebar).
        if not (dialogs or stats):
            dom_parsed = _parse_generic_chat_dom(sb, target, site_hint=target)
            if dom_parsed["ok"] and dom_parsed["dialogs"]:
                dialogs = dom_parsed["dialogs"]
                stats = dom_parsed["stats"]
        # 3) Embedded state template (hh search-style legacy) + LLM fallback.
        if not (dialogs or stats):
            raw = ""
            try:
                raw = sb.page.content()
            except Exception:
                pass
            parsed = _parse_hh_chat_state(raw, target) if raw else {"ok": False, "dialogs": [], "stats": {}}
            if parsed["ok"] and parsed["dialogs"]:
                dialogs = parsed["dialogs"]
                stats = parsed["stats"]
        if not (dialogs or stats):
            # 4) LLM fallback: read page text + link map for URLs
            read = sb.skill("read_page", {"url": target,
                                         "timeout_ms": 30000,
                                         "text_cap": 12000})
            text = read.get("text") or ""
            link_map = sb.skill("link_map", {"url": target})
            links = link_map.get("links") or {}
            parsed = _llm_chat_summary(sb, agent_mod._ai_settings(),
                                       text, emit)
            dialogs = parsed["dialogs"]
            stats = parsed["stats"]
            # Fill URLs from link_map where the LLM left them empty
            for d in dialogs:
                if d.get("url"):
                    continue
                title_key = (d.get("title") or "").lower().replace("  ", " ")
                if title_key in links:
                    d["url"] = links[title_key]
                elif not d.get("url"):
                    # Try partial match
                    for lk, lv in links.items():
                        if title_key and title_key in lk:
                            d["url"] = lv
                            break

        # AI suggestions
        suggestions = []
        if with_ai:
            ai = agent_mod._ai_settings()
            rctx = ""
            try:
                import resume as _r
                rctx = _r.resume_context(account_id)
            except Exception:
                pass
            suggestions = _ai_suggestions(ai, stats, dialogs, rctx)

        result = {
            "ok": True,
            "dialogs": dialogs,
            "stats": stats,
            "suggestions": suggestions,
            "source_url": target,
        }
        emit({"type": "done", "stats": stats,
              "dialog_count": len(dialogs),
              "suggestions": len(suggestions)})
        return result

    except Exception as e:
        _log_line(f"check_chats error: {e}\n{traceback.format_exc()}")
        return {"ok": False, "error": str(e),
                "dialogs": [], "stats": {}, "suggestions": []}
    finally:
        if sb:
            sb.close()
        _AUTOMATION_STATE["running"] = False


# ── Auto-scan pipeline: extract → scan → rate → apply → TG report ──
# Runs in a background thread. Poll /status for progress.

_AUTO_SCAN_STATE: dict = {
    "running": False,
    "phase": "",
    "detail": "",
    "cancel": threading.Event(),
    "result": None,
    "rounds_done": 0,
    "rounds_total": 0,
}


class _Cancelled(Exception):
    pass


def _auto_scan_status() -> dict:
    return {
        "running": _AUTO_SCAN_STATE["running"],
        "phase": _AUTO_SCAN_STATE["phase"],
        "detail": _AUTO_SCAN_STATE["detail"],
        "rounds_done": _AUTO_SCAN_STATE["rounds_done"],
        "rounds_total": _AUTO_SCAN_STATE["rounds_total"],
        "result": _AUTO_SCAN_STATE["result"],
    }


def _auto_scan_cancel() -> dict:
    _AUTO_SCAN_STATE["cancel"].set()
    return {"ok": True, "cancelled": True}


def _auto_scan_set(phase: str, detail: str = ""):
    _AUTO_SCAN_STATE["phase"] = phase
    _AUTO_SCAN_STATE["detail"] = detail
    _log_line(f"[auto-scan] {phase}: {detail}")


def _wait_scan_done(run_id: str, poll_s: float = 3.0, timeout_s: float = 3600) -> dict:
    """Block until a career scan finishes (or is cancelled)."""
    import career as _c
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        st = _c.get_status(run_id)
        if st is None:
            return {"status": "missing"}
        status = st.get("status", "")
        if status in ("done", "failed", "cancelled"):
            return st
        if _AUTO_SCAN_STATE["cancel"].is_set():
            _c.cancel(run_id)
            time.sleep(1)
            st = _c.get_status(run_id)
            return st or {"status": "cancelled"}
        time.sleep(poll_s)
    return {"status": "timeout"}


def auto_scan_pipeline(account_id: int,
                       resume_id: Optional[int] = None,
                       max_jobs: int = 30,
                       rate_limit: int = 10,
                       apply_count: int = 0,
                       with_cover: bool = True,
                       interval_min: int = 0,
                       repeat: int = 1,
                       tg_notify: bool = False,
                       site_url: str = "") -> dict:
    """Run the full auto-scan pipeline in a background thread.

    1. Extract / refresh the account's resumes (via cookies).
    2. For the target resume: scan the site for vacancies.
    3. Rate the collected vacancies (LLM, 2 runs averaged).
    4. Run a skill-gap analysis.
    5. Optionally apply to the top-rated vacancies (with cover letters).
    6. Optionally repeat the scan+rate+apply loop on a timer.
    7. Optionally send a detailed TG report.

    Starts the worker thread and returns {ok, started, state} immediately.
    Poll auto_scan_status() / the /status route for progress.
    """
    if _AUTO_SCAN_STATE["running"]:
        return {"ok": False, "started": False,
                "error": "An auto-scan is already running",
                "state": _auto_scan_status()}

    _AUTO_SCAN_STATE.update({
        "running": True, "phase": "starting", "detail": "",
        "result": None, "rounds_done": 0, "rounds_total": max(1, repeat),
    })
    _AUTO_SCAN_STATE["cancel"].clear()

    t = threading.Thread(
        target=_auto_scan_worker,
        args=(account_id, resume_id, max_jobs, rate_limit, apply_count,
              with_cover, interval_min, repeat, tg_notify, site_url),
        name="auto-scan-pipeline", daemon=True)
    t.start()
    return {"ok": True, "started": True, "state": _auto_scan_status()}


def _auto_scan_worker(account_id: int, resume_id: Optional[int],
                      max_jobs: int, rate_limit: int, apply_count: int,
                      with_cover: bool, interval_min: int, repeat: int,
                      tg_notify: bool, site_url: str):
    import career as _c
    import resume as _r
    import traceback as _tb

    applied_all: list[dict] = []
    rated_all: list[dict] = []
    error: Optional[str] = None

    try:
        # ── Phase 1: extract / refresh resumes ───────────────────
        _auto_scan_set("extract", "refreshing resumes via cookies")
        if _AUTO_SCAN_STATE["cancel"].is_set():
            raise _Cancelled()
        extract_res = _r.fetch_from_site(account_id, "")
        if not extract_res.get("ok"):
            _log_line(f"[auto-scan] extract warning: {extract_res.get('error')}")
        if resume_id is None:
            items = _r.list_resumes(account_id)
            if not items:
                raise RuntimeError("No resumes found for this account")
            resume_id = items[0].get("id")
        _auto_scan_set("extract", f"resume #{resume_id} selected")

        # ── Repeat loop ──────────────────────────────────────────
        for round_i in range(1, max(1, repeat) + 1):
            if _AUTO_SCAN_STATE["cancel"].is_set():
                break
            _AUTO_SCAN_STATE["rounds_done"] = round_i
            _log_line(f"[auto-scan] round {round_i}/{max(1, repeat)}")

            # ── Phase 2: scan ────────────────────────────────────
            _auto_scan_set("scan", f"round {round_i}: scanning for vacancies")
            target = site_url or "https://hh.ru"
            scan_res = _c._start_scan(account_id, target, None,
                                      resume_id, False, max_jobs, None)
            if not scan_res.get("ok"):
                error = f"scan start failed: {scan_res.get('error')}"
                _auto_scan_set("scan", error)
                break
            run_id = scan_res.get("run_id")
            st = _wait_scan_done(run_id)
            if st.get("status") == "cancelled":
                raise _Cancelled()
            jobs_found = st.get("jobs_found", 0)
            _auto_scan_set("scan", f"round {round_i}: {jobs_found} vacancies collected")

            # ── Phase 3: rate ────────────────────────────────────
            _auto_scan_set("rate", f"round {round_i}: rating top {rate_limit}")
            rate_res = _c.rate_vacancies(account_id, resume_id, rate_limit)
            rated_n = rate_res.get("rated", 0)
            _auto_scan_set("rate", f"round {round_i}: {rated_n} rated")
            rated_all.append({"round": round_i, "rated": rated_n,
                              "failed": rate_res.get("failed", 0)})

            # ── Phase 4: skill-gap analysis ──────────────────────
            _auto_scan_set("skill-gap", f"round {round_i}: analyzing gaps")
            gap_res = _c.run_skill_gap_analysis(account_id, resume_id, None)
            gaps = gap_res.get("gaps")
            if gaps:
                _auto_scan_set("skill-gap",
                               f"{len(gaps.get('unique_skills', []))} unique skills, "
                               f"{len(gaps.get('missing_skills', []))} missing")
            else:
                _auto_scan_set("skill-gap", "no rated jobs yet")

            # ── Phase 5: apply ───────────────────────────────────
            if apply_count > 0:
                _auto_scan_set("apply", f"round {round_i}: applying to top {apply_count}")
                rated_jobs = _c.list_rated_jobs(account_id, resume_id)
                rated_jobs.sort(key=lambda j: j.get("rating") or 0, reverse=True)
                top = [j for j in rated_jobs if (j.get("rating") or 0) > 0][:apply_count]
                for j in top:
                    if _AUTO_SCAN_STATE["cancel"].is_set():
                        break
                    cover = ""
                    if with_cover:
                        try:
                            cover = _c.generate_cover_letter(account_id, resume_id, j)
                        except Exception as ce:
                            _log_line(f"[auto-scan] cover letter failed: {ce}")
                    res = _c.apply_to_vacancy(account_id, j, resume_id,
                                               with_cover=with_cover,
                                               cover_text=cover)
                    applied_all.append({
                        "title": j.get("title", ""),
                        "company": j.get("company", ""),
                        "rating": j.get("rating"),
                        "ok": res.get("ok"),
                        "applied": res.get("applied"),
                        "url": j.get("url", ""),
                    })
                applied_this = sum(1 for a in applied_all if a.get("applied"))
                _auto_scan_set("apply", f"{applied_this} applied (cumulative)")

            # ── Inter-round sleep ────────────────────────────────
            if round_i < max(1, repeat) and interval_min > 0:
                _auto_scan_set("waiting", f"sleeping {interval_min} min before round {round_i + 1}")
                sleep_s = interval_min * 60
                for _ in range(sleep_s):
                    if _AUTO_SCAN_STATE["cancel"].is_set():
                        break
                    time.sleep(1)

    except _Cancelled:
        error = "cancelled"
    except Exception as e:
        error = str(e)
        _log_line(f"[auto-scan] error: {e}\n{_tb.format_exc()}")
    finally:
        # ── TG report ────────────────────────────────────────────
        if tg_notify:
            _auto_scan_set("report", "composing TG report")
            lines = [f"🤖 Auto-scan report · {time.strftime('%Y-%m-%d %H:%M')}",
                     f"Account #{account_id} · Resume #{resume_id}",
                     f"Rounds: {_AUTO_SCAN_STATE['rounds_done']}/{_AUTO_SCAN_STATE['rounds_total']}"]
            if rated_all:
                total_rated = sum(r.get('rated', 0) for r in rated_all)
                lines.append(f"Vacancies rated: {total_rated}")
            if applied_all:
                ok_count = sum(1 for a in applied_all if a.get('applied'))
                lines.append(f"Applications sent: {ok_count}/{len(applied_all)}")
                for a in applied_all[:15]:
                    mark = "✓" if a.get("applied") else "✗"
                    lines.append(f"{mark} {a.get('title','?')} — {a.get('company','?')} ({a.get('rating','?')})")
            if error and error != "cancelled":
                lines.append(f"⚠ {error}")
            _tg_send_report("\n".join(lines))

        _AUTO_SCAN_STATE["running"] = False
        _AUTO_SCAN_STATE["phase"] = "done" if not error else ("cancelled" if error == "cancelled" else "error")
        _AUTO_SCAN_STATE["detail"] = error or "completed"
        _AUTO_SCAN_STATE["result"] = {
            "ok": not error,
            "error": error,
            "rated": rated_all,
            "applied": applied_all,
        }
