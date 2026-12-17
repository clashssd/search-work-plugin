"""
Search Work — Resume (resumes / CVs fetched from the user's site profile).

Each resume belongs to one site account (cookies). The user can:
- Fetch: AI + Playwright visits the account's profile and extracts all resumes
- Edit / Save / Delete individual resumes
- Sync: when the resume content changes on the site, the local copy can be re-fetched

Data model:
  resumes(
    id, site_id, account_id,
    title,            # short name shown on the card
    content,          # markdown-ish full text
    site_url,         # where on the site it lives (for re-fetch)
    last_fetched_at,
    created_at
  )

Fetch strategy (v1):
- We don't know each site's resume-list HTML structure. So the fetch flow:
  1. Launch Playwright with account cookies, navigate to site_url.
  2. Dump the visible page text (read_page skill) to a local JSON file.
  3. The user (or a future AI skill) can then tell the backend "here are the
     resumes I see" via the `add_resume` API, OR the backend uses a generic
     heuristic to detect resume-like blocks (headings + long text).
- v1 heuristic: split body text on `h1`/`h2`/`h3` headings; each heading +
  the following text becomes one resume card.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import traceback
from typing import Optional

import httpx
import vault as _vault

_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    return _vault._conn()


def _init() -> None:
    with _lock, _conn() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS resumes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                site_id INTEGER,
                account_id INTEGER,
                title TEXT NOT NULL,
                content TEXT,
                site_url TEXT,
                last_fetched_at TEXT,
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        # registry v2: in_context column (whether this resume is injected into AI chat context)
        cols = c.execute("PRAGMA table_info(resumes)").fetchall()
        names = {r[1] for r in cols}
        if "in_context" not in names:
            c.execute("ALTER TABLE resumes ADD COLUMN in_context INTEGER DEFAULT 1")
        if "structure" not in names:
            c.execute("ALTER TABLE resumes ADD COLUMN structure TEXT")


# ── CRUD ────────────────────────────────────────────────────────

def get_resume(resume_id: int) -> Optional[dict]:
    with _lock, _conn() as c:
        r = c.execute("SELECT * FROM resumes WHERE id = ?", (resume_id,)).fetchone()
        return _row(r) if r else None


def list_resumes(account_id: Optional[int] = None,
                 site_id: Optional[int] = None) -> list[dict]:
    with _lock, _conn() as c:
        q = "SELECT * FROM resumes WHERE 1=1"
        params: list = []
        if account_id is not None:
            q += " AND account_id = ?"
            params.append(account_id)
        if site_id is not None:
            q += " AND site_id = ?"
            params.append(site_id)
        q += " ORDER BY created_at DESC"
        rows = c.execute(q, params).fetchall()
        return [_row(r) for r in rows]


def _row(r: sqlite3.Row) -> dict:
    d = {
        "id": r["id"],
        "site_id": r["site_id"],
        "account_id": r["account_id"],
        "title": r["title"],
        "content": r["content"] or "",
        "site_url": r["site_url"] or "",
        "last_fetched_at": r["last_fetched_at"] or "",
        "created_at": r["created_at"],
    }
    try:
        d["in_context"] = bool(r["in_context"])
    except (IndexError, KeyError):
        d["in_context"] = True
    try:
        d["structure"] = r["structure"] or ""
    except (IndexError, KeyError):
        d["structure"] = ""
    return d


def set_in_context(resume_id: int, in_context: bool) -> None:
    with _lock, _conn() as c:
        r = c.execute("SELECT id FROM resumes WHERE id = ?", (resume_id,)).fetchone()
        if r is None:
            raise ValueError(f"resume {resume_id} not found")
        c.execute("UPDATE resumes SET in_context = ? WHERE id = ?", (1 if in_context else 0, resume_id))


def list_resumes_in_context(account_id: int) -> list[dict]:
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT * FROM resumes WHERE account_id = ? AND in_context = 1 ORDER BY created_at DESC",
            (account_id,)
        ).fetchall()
        return [_row(r) for r in rows]


def add_resume(account_id: int, site_id: int, title: str,
               content: str = "", site_url: str = "",
               structure: Optional[str] = None) -> int:
    title = (title or "").strip()
    if not title:
        raise ValueError("title required")
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO resumes (site_id, account_id, title, content, site_url, structure, last_fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (site_id, account_id, title, content or "", site_url or "",
             structure or "", time.strftime("%Y-%m-%d %H:%M:%S")),
        )
        return cur.lastrowid


def update_resume(resume_id: int, title: Optional[str] = None,
                  content: Optional[str] = None,
                  site_url: Optional[str] = None,
                  structure: Optional[str] = None) -> None:
    with _lock, _conn() as c:
        r = c.execute("SELECT id FROM resumes WHERE id = ?", (resume_id,)).fetchone()
        if r is None:
            raise ValueError(f"resume {resume_id} not found")
        fields, vals = [], []
        if title is not None:
            fields.append("title = ?"); vals.append(title.strip() or title)
        if content is not None:
            fields.append("content = ?"); vals.append(content)
        if site_url is not None:
            fields.append("site_url = ?"); vals.append(site_url)
        if structure is not None:
            fields.append("structure = ?"); vals.append(structure)
        if fields:
            vals.append(resume_id)
            c.execute(f"UPDATE resumes SET {', '.join(fields)} WHERE id = ?", vals)


def delete_resume(resume_id: int) -> None:
    with _lock, _conn() as c:
        c.execute("DELETE FROM resumes WHERE id = ?", (resume_id,))


def clear_account_resumes(account_id: int) -> int:
    with _lock, _conn() as c:
        cur = c.execute("DELETE FROM resumes WHERE account_id = ?", (account_id,))
        return cur.rowcount


# ── Fetch from site (Playwright + heuristic) ────────────────────

def _heuristic_resumes(body_text: str, site_url: str, max_resumes: int = 10) -> list[dict]:
    """Split the page text into resume-like blocks.

    Heuristic: look for lines that look like headings (short, <= 80 chars,
    followed by a longer block of text). Each block = one resume.
    """
    lines = [ln.strip() for ln in body_text.splitlines() if ln.strip()]
    if not lines:
        return []

    # A "heading" is a short line that is NOT mostly digits/URLs and is
    # followed by at least one longer line.
    def is_heading(i: int) -> bool:
        ln = lines[i]
        if len(ln) > 80:
            return False
        if not ln[0].isalpha() and ln[0] not in "«\"'":
            return False
        # Must be followed by substantial text
        following = " ".join(lines[i + 1: i + 6])
        return len(following) > 60

    blocks: list[dict] = []
    i = 0
    while i < len(lines) and len(blocks) < max_resumes:
        if is_heading(i):
            title = lines[i][:80]
            content_lines: list[str] = []
            j = i + 1
            while j < len(lines):
                if is_heading(j) and len(blocks) + 1 < max_resumes:
                    break
                content_lines.append(lines[j])
                j += 1
            content = "\n".join(content_lines)[:4000]
            blocks.append({"title": title, "content": content, "site_url": site_url})
            i = j
        else:
            i += 1
    return blocks


# ── LLM-driven site browsing for resumes ─────────────────────────

RESUME_NAV_INSTRUCTION = """You will browse a job site (e.g. hh.ru) to collect ALL of the user's resumes.
Current page text is below. Decide your next step:

1. If this page already contains resume content, you may output JSON:
   {"resumes": [{"title": "...", "content": "full resume text"}, ...], "done": true}
   Return as many distinct resumes as you can identify on this page.

2. If you see links to other resumes (or a "My resumes" / "Мои резюме" section that is not expanded), output:
   {"next_url": "https://...", "done": false}
   Pick the single most promising URL that leads to more resume content.

3. If you have collected everything you can and there are no more resume links:
   {"resumes": [], "done": true}

Rules:
- "content" must be the actual resume text from the page, not a link or heading.
- If the page has zero resume text, return {"next_url": "...", "done": false} or {"resumes": [], "done": true}.
- Reply ONLY with a single JSON object, no prose.
"""

# NEW: find resume links on the profile page (LLM), then open each and save.
RESUME_LINKS_INSTRUCTION = """You are looking at a user's profile page on a job site.
Find every link on this page that leads to ONE of the user's own resumes/CVs.

Return ONLY a JSON object:
  {"resume_urls": ["https://...", ...]}

STRICT RULES:
- ONLY URLs whose path clearly contains a resume identifier (e.g. /resume/ABC123, /cv/..., /profile/resume/...).
- REJECT: search pages, /search, /vacancy, login, register, "create resume" (/resume/create), 404/error pages, generic UI buttons (Новосибирск, Создать резюме, Написать в поддержку, О компании).
- If you see NO real resume URL on the page, return {"resume_urls": []}. Do NOT invent or guess.
- Deduplicate. Max 10.
- No prose, no markdown — just the JSON object.
"""


def _looks_like_resume_url(u: str) -> bool:
    """Hard gate: drop any URL that is not plausibly a real resume page.
    This catches the garbage the LLM sometimes returns (404 pages, UI
    buttons, search pages) even when the instruction says to reject them."""
    from urllib.parse import urlparse, parse_qs
    try:
        p = urlparse(u or "")
        path = (p.path or "").lower()
        q = parse_qs(p.query or "")
    except Exception:
        return False
    if not path:
        return False
    # reject known junk paths
    bad_paths = ("/search", "/vacancy", "/create", "/login", "/register",
                 "/signup", "/404", "/error", "/support", "/about",
                 "/company", "/city", "/professional_role")
    if any(bp in path for bp in bad_paths):
        return False
    # profile-internal resume-MANAGEMENT pages (completeness editor, etc.) are
    # NOT public resume pages — only /resume/{id} (public) counts.
    if path.startswith("/profile/resume/"):
        return False
    # must contain a resume-like path segment
    good = ("resume", "cv", "profil", "sobsebiografii", "self-description")
    if not any(g in path for g in good):
        return False
    # must have a concrete id (hex/numeric) somewhere in the path — reject
    # generic pages like /resume or /resume/
    import re
    if not re.search(r"/resume/[a-z0-9]{8,}", path) and \
       not re.search(r"/cv/[a-z0-9]{6,}", path):
        return False
    return True


def _find_resume_urls(sb, base_url: str, max_pages: int = 3) -> list[dict]:
    """LLM: read the profile page, return [{title, url}] of the user's resumes.

    Navigates `base_url`, asks the LLM for resume URLs, then (optionally) follows
    a "My resumes" listing page once more. Returns up to ~12 unique resume dicts.
    """
    ai = _ai_settings()
    base = (ai.get("base_url") or "").rstrip("/")
    model = ai.get("model") or ""
    api_key = ai.get("api_key") or ""
    if not base or not model:
        return []
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    found: list[dict] = []
    seen_urls: set[str] = set()

    for step in range(max_pages):
        sb.skill("navigate", {"url": base_url, "timeout_ms": 45000})
        page_url = sb.page.url
        body = (sb.page.inner_text("body") or "")[:16000]
        links = sb.page.eval_on_selector_all(
            "a",
            "els => els.slice(0, 200).map(e => ({t: (e.innerText||'').trim().slice(0,80), h: e.href}))"
            ".filter(o => o.h && o.h.startsWith('http'))",
        ) or []
        links_txt = "\n".join(f"- {o['t']}  →  {o['h']}" for o in links[:120])

        user_msg = (
            f"PAGE TEXT:\n{body}\n\n"
            f"LINKS ON PAGE (text → href):\n{links_txt or '(no links)'}"
        )
        try:
            import time as _t
            last_err = None
            obj = None
            for attempt in range(3):
                try:
                    with httpx.Client(timeout=90) as c:
                        r = c.post(
                            f"{base}/chat/completions",
                            headers=headers,
                            json={"model": model,
                                   "messages": [
                                       {"role": "system", "content": RESUME_LINKS_INSTRUCTION},
                                       {"role": "user", "content": user_msg},
                                   ],
                                   "max_tokens": 1500,
                                   "temperature": 0.0},
                        )
                    if r.status_code == 429:
                        wait = int(r.headers.get("Retry-After") or 0) or (4 * (attempt + 1))
                        print(f"[resume-links] 429, wait {wait}s")
                        _t.sleep(wait)
                        last_err = "429"
                        continue
                    r.raise_for_status()
                    data = r.json()
                except Exception as e:
                    last_err = str(e)
                    continue
                text = (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
                if text.startswith("```"):
                    text = text.split("```")[1]
                    if text.startswith("json"):
                        text = text[4:]
                try:
                    obj = json.loads(text)
                    break
                except Exception:
                    obj = None
            if obj is None:
                print(f"[resume-links] LLM failed ({last_err}), stopping")
                break
            urls = obj.get("resume_urls") or []
            for u in urls:
                if not isinstance(u, str) or u in seen_urls:
                    continue
                # hard filter: must look like a real resume URL, not junk
                if not _looks_like_resume_url(u):
                    print(f"[resume-links] reject non-resume url: {u[:80]}")
                    continue
                seen_urls.add(u)
                found.append({"title": "", "url": u})
            # stop if we have enough or the LLM found nothing new
            if len(found) >= 12 or not urls:
                break
            # follow the first found resume listing link once more, if any
            if urls:
                base_url = urls[0]
            else:
                break
        except Exception as e:
            print(f"[resume-links] step {step} failed: {e}")
            break

    return found


RESUME_PARSE_INSTRUCTION = """You are given the raw text of a job-candidate resume page scraped from a job site.
The text is messy: it contains the resume's real data plus website UI chrome (cookie banners,
navigation labels like "Чаты", "Понятно", "Поднять в поиске", "Резюме заполнено — N%",
"Подобрали для вас N вакансий", "Контракты", buttons, footer text).

Your job: extract ONLY the candidate's real resume information and split it into clean sections.
Drop ALL website UI noise. Keep only facts about the person: name, desired position, salary,
work format/type, location, contact (phone, email), work experience entries, education, skills,
certificates/courses, recommendations, languages, self-description, etc.

Return ONLY a JSON object shaped like:
{
  "name": "full name or ''",
  "position": "desired/target position or ''",
  "salary": "salary figure or 'не указана'",
  "format": "work format (remote/office/hybrid) or ''",
  "location": "city/region or ''",
  "contact": ["phone", "email"],
  "sections": [
    {"title": "Опыт работы", "lines": ["line1", "line2"]},
    {"title": "Образование", "lines": ["line1"]},
    {"title": "Навыки", "lines": ["Git", "Linux", "Python"]},
    {"title": "О себе", "lines": ["..."]}
  ]
}

Rules:
- "sections" = only sections that actually exist in the text. Use sensible titles
  (Опыт работы, Образование, Навыки, Курсы, Языки, О себе, Рекомендации).
- Each line = one short fact. Skills/technologies as individual short lines.
- No website chrome. No "Подобранные вакансии", no cookie text, no nav labels.
- No prose, no markdown — just the JSON object.
"""


def _parse_resume_text(sb, raw_text: str, fallback_title: str) -> dict:
    """LLM: turn the raw scraped page text into a clean structured resume dict.
    Falls back to {'fallback': raw_text} if the LLM is unavailable so we still save something.
    Returns {ok, name, position, salary, format, location, contact, sections} or {fallback}.
    """
    import time as _t
    import httpx
    ai = _ai_settings()
    base = (ai.get("base_url") or "").rstrip("/")
    model = ai.get("model") or ""
    api_key = ai.get("api_key") or ""
    if not base or not model or not raw_text:
        return {"fallback": raw_text}
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    user_msg = (f"RESUME PAGE TEXT (messy, contains site UI):\n{raw_text[:16000]}\n\n"
                f"(Fallback title hint: {fallback_title})")
    obj = None
    last_err = "no-attempt"
    for attempt in range(3):
        try:
            with httpx.Client(timeout=90) as c:
                r = c.post(
                    f"{base}/chat/completions", headers=headers,
                    json={"model": model,
                          "messages": [
                              {"role": "system", "content": RESUME_PARSE_INSTRUCTION},
                              {"role": "user", "content": user_msg},
                          ],
                          "max_tokens": 3000, "temperature": 0.0})
            if r.status_code == 429:
                wait = int(r.headers.get("Retry-After") or 0) or (4 * (attempt + 1))
                print(f"[resume-parse] 429, wait {wait}s")
                _t.sleep(wait)
                last_err = "429"
                continue
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            last_err = str(e)
            continue
        text = (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
        if text.startswith("```"):
            text = text.split("```")[1]
            if text.startswith("json"):
                text = text[4:]
        try:
            obj = json.loads(text)
            break
        except Exception:
            obj = None
    if not isinstance(obj, dict) or not obj.get("sections"):
        print(f"[resume-parse] LLM failed ({last_err}); falling back to raw text")
        return {"fallback": raw_text}
    # normalise
    out = {
        "ok": True,
        "name": (obj.get("name") or "").strip(),
        "position": (obj.get("position") or "").strip(),
        "salary": (obj.get("salary") or "").strip(),
        "format": (obj.get("format") or "").strip(),
        "location": (obj.get("location") or "").strip(),
        "contact": [c for c in (obj.get("contact") or []) if c],
        "sections": [],
    }
    for sec in (obj.get("sections") or []):
        if not isinstance(sec, dict):
            continue
        t = (sec.get("title") or "").strip()
        lines = [str(x).strip() for x in (sec.get("lines") or []) if str(x).strip()]
        if t and lines:
            out["sections"].append({"title": t[:80], "lines": lines[:60]})
    return out


def _clean_text_from_structure(obj: dict) -> str:
    """Build a clean, human-readable resume text from a parsed structure dict.
    Drops all raw site chrome; only the extracted facts remain.
    Returns '' when there is nothing usable."""
    if not isinstance(obj, dict) or not obj.get("sections"):
        return ""
    lines: list[str] = []
    if obj.get("name"):
        lines.append(obj["name"])
    if obj.get("position"):
        lines.append(obj["position"])
    if obj.get("salary") and obj["salary"] != "не указана":
        lines.append("Зарплата: " + obj["salary"])
    if obj.get("format"):
        lines.append("Формат: " + obj["format"])
    if obj.get("location"):
        lines.append("Локация: " + obj["location"])
    for c in (obj.get("contact") or []):
        lines.append(str(c))
    for sec in obj.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        t = (sec.get("title") or "").strip()
        secs_lines = [str(x).strip() for x in (sec.get("lines") or []) if str(x).strip()]
        if t and secs_lines:
            lines.append("")
            lines.append(t)
            lines.extend(secs_lines)
    return "\n".join(l for l in lines if l is not None)


def _browse_resumes(sb, start_url: str, max_steps: int = 12) -> list[dict]:
    """LLM-driven crawl: follow resume links, collect resume blocks.
    Returns [{title, content, site_url}]."""
    ai = _ai_settings()
    base = (ai.get("base_url") or "").rstrip("/")
    model = ai.get("model") or ""
    api_key = ai.get("api_key") or ""
    if not base or not model:
        return []
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    system_msgs = [
        {"role": "system", "content": RESUME_NAV_INSTRUCTION},
        {"role": "user", "content": f"Starting at {start_url}. Page text will be provided each step."},
    ]
    collected: list[dict] = []
    current_url = start_url
    seen_urls: set[str] = set()
    last_err = None

    for step in range(max_steps):
        sb.skill("navigate", {"url": current_url, "timeout_ms": 45000})
        page_text = (sb.page.inner_text("body") or "")[:18000]
        seen_urls.add(current_url)
        user_msg = {"role": "user",
                    "content": f"STEP {step+1}/{max_steps}\nCurrent URL: {current_url}\n\nPAGE TEXT:\n{page_text}"}
        msgs = system_msgs + [user_msg]
        try:
            last_err = None
            with httpx.Client(timeout=120) as c:
                r = c.post(
                    f"{base}/chat/completions",
                    headers=headers,
                    json={"model": model, "messages": msgs,
                          "max_tokens": 4000, "temperature": 0.1},
                )
                if r.status_code == 429:
                    wait = int(r.headers.get("Retry-After") or 0) or (5 * (step + 1))
                    print(f"[resume] 429, waiting {wait}s")
                    time.sleep(wait)
                    last_err = "429"
                    continue
                r.raise_for_status()
                data = r.json()
            text = (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
            # strip code fences if the model wrapped them
            if text.startswith("```"):
                text = text.split("```")[1]
                if text.startswith("json"):
                    text = text[4:]
            obj = json.loads(text)
            # absorb resumes found on this page
            for item in (obj.get("resumes") or []):
                if not isinstance(item, dict):
                    continue
                t = (item.get("title") or "").strip()
                ct = (item.get("content") or "").strip()
                if t:
                    collected.append({"title": t[:120], "content": ct[:6000], "site_url": current_url})
            if obj.get("done") is True:
                print(f"[resume] crawl done at step {step+1}, {len(collected)} resumes")
                break
            nxt = (obj.get("next_url") or "").strip()
            if not nxt or nxt in seen_urls:
                print(f"[resume] no new next_url (got {nxt!r}), stopping")
                break
            current_url = nxt
        except Exception as e:
            last_err = str(e)
            print(f"[resume] browse step {step+1} failed: {e}")
            # retry the same URL once
            time.sleep(3 * (step + 1))
            continue

    if last_err:
        print(f"[resume] browse gave up: {last_err}")
    return collected


def fetch_from_site(account_id: int, target_url: str,
                    timeout_ms: int = 60000) -> dict:
    """Open the account's site (cookies injected), let the LLM find the
    user's resume links, open each one and save its text as a resume row.

    Returns {ok, created, updated, skipped, titles, site_url}.
    """
    import agent as agent_mod
    sb = None
    try:
        sb = agent_mod.SessionBrowser(account_id)

        # Resolve start URL: target_url > registered site URL > about:blank.
        # When auto-loading (no target_url), the LLM must start on the
        # APPLICANT PROFILE page — that's where the user's own resume links
        # live. The bare site homepage has none. hh.ru: /profile redirects to
        # the regional applicant profile which lists the user's resumes.
        url = (target_url or "").strip()
        if not url:
            acc = _vault.get_account_full(account_id)
            site = _vault.get_site(acc.get("site_id", 0)) if acc else None
            if site and site.get("url"):
                url = site["url"]
            elif site and site.get("domain"):
                url = "https://" + site["domain"]
            else:
                url = "about:blank"
        host = url.lower()
        if "hh.ru" in host:
            # point at the applicant profile, not the job-search homepage
            url = "https://hh.ru/profile"

        # Phase 1: LLM finds the user's resume URLs on the profile page
        links = _find_resume_urls(sb, url, max_pages=2)
        print(f"[resume] found {len(links)} resume link(s)")

        # Phase 2: open each resume URL, save its text
        site_id = _account_site_id(account_id)
        existing = list_resumes(account_id=account_id)
        existing_by_url = {x.get("site_url"): x for x in existing}

        created = 0
        updated = 0
        skipped = 0
        already = 0
        titles: list[str] = []
        for item in links[:10]:
            rurl = item.get("url", "")
            if not rurl:
                continue
            try:
                res = sb.skill("read_page", {"url": rurl, "timeout_ms": timeout_ms})
                if not res.get("ok"):
                    skipped += 1
                    continue
                text = (res.get("text") or "").strip()
                page_title = (res.get("title") or "").strip()
                if len(text) < 120:
                    skipped += 1
                    continue
                title = (item.get("title") or page_title or rurl.rsplit("/", 1)[-1])[:120]
                # LLM-structure the raw page into clean sections
                parsed = _parse_resume_text(sb, text, title)
                if parsed.get("ok"):
                    # use LLM-extracted title/position when available
                    if parsed.get("position"):
                        title = parsed["position"][:120] or title
                    structure_json = json.dumps(parsed, ensure_ascii=False)
                    # store clean derived text (not the raw page dump) so the UI
                    # has no site chrome to show
                    store_text = _clean_text_from_structure(parsed) or text[:8000]
                else:
                    structure_json = ""
                    store_text = text[:8000]
                match = existing_by_url.get(rurl)
                if match:
                    # refresh content + structure + mark as already tracked
                    update_resume(match["id"], content=store_text[:8000], site_url=rurl,
                                  structure=structure_json or None)
                    updated += 1
                    already += 1
                else:
                    add_resume(account_id, site_id, title, store_text[:8000], rurl,
                               structure=structure_json or None)
                    created += 1
                titles.append(title)
            except Exception as e:
                print(f"[resume] opening {rurl} failed: {e}")
                skipped += 1

        print(f"[resume] auto-load: created={created} updated={updated} skipped={skipped} already={already}")
        return {"ok": True, "created": created, "updated": updated, "skipped": skipped,
                "already": already, "titles": titles, "site_url": url}
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        if sb:
            sb.close()


def add_resume_from_url(account_id: int, url: str) -> int:
    """Fetch a resume page by URL using the account's cookies, save the text.
    Returns the new resume row id."""
    import agent as agent_mod
    url = (url or "").strip()
    if not url:
        raise ValueError("url required")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    sb = None
    try:
        sb = agent_mod.SessionBrowser(account_id)
        res = sb.skill("read_page", {"url": url, "timeout_ms": 60000})
        if not res.get("ok"):
            raise RuntimeError(res.get("error") or "page fetch failed")
        text = (res.get("text") or "").strip()
        if not text:
            raise RuntimeError("page text is empty")
        title = (res.get("title") or url).strip()[:120]
        parsed = _parse_resume_text(sb, text, title)
        structure = json.dumps(parsed, ensure_ascii=False) if parsed.get("ok") else ""
        if parsed.get("ok") and parsed.get("position"):
            title = parsed["position"][:120] or title
        store_text = _clean_text_from_structure(parsed) if parsed.get("ok") else ""
        store_text = store_text or text[:8000]
        site_id = _account_site_id(account_id)
        return add_resume(account_id, site_id, title, store_text[:8000], url, structure=structure or None)
    except Exception as e:
        raise RuntimeError(f"from-url failed: {e}")
    finally:
        if sb:
            sb.close()


def resume_context(account_id: int) -> str:
    """Build a context block from ONLY the resumes marked in_context.
    Returns a single string (empty if none)."""
    items = list_resumes_in_context(account_id)
    if not items:
        return ""
    parts: list[str] = []
    for it in items:
        # prefer the LLM-structured version; fall back to raw content
        structured = ""
        raw = it.get("structure") or ""
        if raw:
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict) and obj.get("sections"):
                    lines = []
                    if obj.get("name"):
                        lines.append("Имя: " + obj["name"])
                    if obj.get("position"):
                        lines.append("Целевая позиция: " + obj["position"])
                    if obj.get("salary"):
                        lines.append("Зарплата: " + obj["salary"])
                    if obj.get("format"):
                        lines.append("Формат: " + obj["format"])
                    if obj.get("location"):
                        lines.append("Локация: " + obj["location"])
                    for c in (obj.get("contact") or []):
                        lines.append("Контакт: " + str(c))
                    for sec in obj.get("sections") or []:
                        lines.append("[sec.title] " + sec.get("title", ""))
                        lines.extend("  - " + ln for ln in sec.get("lines") or [])
                    structured = "\n".join(lines)
            except Exception:
                structured = ""
        body = structured or (it.get("content") or "")
        part = f"=== Resume: {it['title']} ===\n{body}"
        if it["site_url"]:
            part += f"\n(source: {it['site_url']})"
        parts.append(part)
    return "\n\n".join(parts)


def resume_context_resume(account_id: int, resume_id: int) -> str:
    """Context block from a SINGLE resume (for per-resume career scans)."""
    it = get_resume(resume_id)
    if it is None or it.get("account_id") != account_id:
        return ""
    part = f"=== Resume: {it['title']} ===\n{it['content']}"
    if it.get("site_url"):
        part += f"\n(source: {it['site_url']})"
    return part


# ── File upload parsing (PDF / DOCX / TXT / DOC) ────────────────

def parse_resume_file(filename: str, data: bytes) -> dict:
    """Extract text from an uploaded resume file.
    Returns {ok, title, content, error?}."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    title = filename.rsplit(".", 1)[0] if "." in filename else filename
    try:
        if ext in ("txt", "md", "text"):
            text = data.decode("utf-8", errors="replace")
            return {"ok": True, "title": title, "content": text.strip()[:10000]}
        if ext == "pdf":
            try:
                import pypdf
                reader = pypdf.PdfReader(io.BytesIO(data))
                text = "\n".join((p.extract_text() or "") for p in reader.pages)
                return {"ok": True, "title": title, "content": text.strip()[:10000]}
            except ImportError:
                return {"ok": False, "error": "PDF support not installed (pip install pypdf)"}
        if ext == "docx":
            try:
                import docx
                doc = docx.Document(io.BytesIO(data))
                text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
                return {"ok": True, "title": title, "content": text.strip()[:10000]}
            except ImportError:
                return {"ok": False, "error": "DOCX support not installed (pip install python-docx)"}
        return {"ok": False, "error": f"Unsupported file type: .{ext}"}
    except Exception as e:
        return {"ok": False, "error": f"Parse failed: {e}"}


import io  # noqa: E402


def _account_site_id(account_id: int) -> int:
    acc = _vault.get_account_full(account_id)
    return acc.get("site_id") if acc else 0


def _ai_settings() -> dict:
    import main as _main
    cfg = _main._merge_config(_main.load_config())
    return cfg.get("ai", {})


def _llm_extract(body_text: str, url: str) -> list[dict]:
    """Ask the LLM to extract resume blocks from the page text.
    Falls back to the heuristic if the LLM call fails or returns nothing."""
    ai = _ai_settings()
    base = (ai.get("base_url") or "").rstrip("/")
    model = ai.get("model") or ""
    api_key = ai.get("api_key") or ""
    if not base or not model:
        return []
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    prompt = (
        "You are a resume extractor. Below is the visible text of a user profile page "
        f"({url}). Find every resume / CV / profile the user has on this site.\n"
        "For each one output a JSON object with:\n"
        '  "title" - short name (job title or resume name)\n'
        '  "content" - the full resume text (job history, skills, education, anything)\n'
        "Return ONLY a JSON array (no prose). If there are no resumes, return [].\n\n"
        "PAGE TEXT:\n" + body_text[:20000]
    )
    import time as _t
    last_err = None
    for attempt in range(4):
        try:
            with httpx.Client(timeout=120) as c:
                r = c.post(
                    f"{base}/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": prompt}],
                        "max_tokens": 4000,
                        "temperature": 0.1,
                    },
                )
                if r.status_code == 429:
                    wait = int(r.headers.get("Retry-After") or 0) or (5 * (attempt + 1))
                    print(f"[resume] 429 rate-limited, waiting {wait}s (attempt {attempt+1}/4)")
                    _t.sleep(wait)
                    last_err = "429"
                    continue
                r.raise_for_status()
                data = r.json()
            text = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
            text = text.strip()
            if text.startswith("```"):
                text = text.split("```")[1]
                if text.startswith("json"):
                    text = text[4:]
            arr = json.loads(text)
            if isinstance(arr, list):
                out = []
                for item in arr:
                    if not isinstance(item, dict):
                        continue
                    title = (item.get("title") or "").strip()
                    content = (item.get("content") or "").strip()
                    if title:
                        out.append({"title": title[:120], "content": content[:6000], "site_url": url})
                print(f"[resume] LLM extract ok: {len(out)} blocks")
                return out
            if isinstance(arr, dict):
                return [{"title": (arr.get("title") or "Resume")[:120],
                         "content": (arr.get("content") or "")[:6000],
                         "site_url": url}]
            print(f"[resume] LLM returned non-list: {text[:300]}")
            return []
        except Exception as e:
            print(f"[resume] LLM extract attempt {attempt+1} failed: {e}")
            last_err = str(e)
            _t.sleep(3 * (attempt + 1))
    print(f"[resume] LLM extract giving up after 4 attempts: {last_err}")
    return []
