"""
Search Work — Careers (AI-driven vacancy scanner).

The LLM:
1. Reads the account's saved resumes → derives a search plan (queries + filters:
   city, salary range, remote or office).
2. Executes the plan on the account's job site (cookies injected via
   agent.SessionBrowser): fill the search box, apply filters, page through
   results until the list is exhausted.
3. Collects every vacancy into one run.
4. Deduplicates against the previous scan: the LLM decides which collected
   vacancies are duplicates of the already-saved ones.

All runs and their vacancies are persisted in the `career_jobs` table so the
user can re-open any vacancy later (its url is kept, opening = Playwright
window with account cookies).

Data model:
   career_jobs(
     id, account_id, run_id,
     title, company, salary, location, url,
     snippet,
     saved_at
   )
   career_runs(
     id, account_id, status, started_at, finished_at, note
   )

Scan state (in-memory, one per scan) lives in a module-level dict so the UI
can poll progress: GET /api/careers/status/{run_id}.
"""
from __future__ import annotations

import json
import html as _html
import re
import sqlite3
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from typing import Callable, Optional
from urllib.parse import (urlencode as _urlencode, urljoin as _urljoin,
                          urlparse as _urlparse, parse_qsl as _parse_qsl,
                          urlunsplit as _urlunsplit)

import httpx

import vault as vault_mod
import resume as resume_mod
import workbench as wb_mod
import agent as agent_mod

DB_PATH = None  # set in _init() via vault's db path

# ── DB helpers (reuses vault's SQLite db) ──────────────────────

def _conn() -> sqlite3.Connection:
    import vault as _v
    return _v._conn()

_lock = threading.Lock()

# ── Logging helper (ASCII-safe, writes to both stdout and a rotating log file) ──
import pathlib as _pl
import sys as _sys
if getattr(_sys, "frozen", False):
    # PyInstaller one-file: exe lives in backend/ subdir of install dir.
    _exe_dir = _pl.Path(_sys.argv[0]).resolve().parent
    _PLUGIN_DIR_CAREER = _exe_dir.parent
else:
    _PLUGIN_DIR_CAREER = _pl.Path(__file__).parent.parent
_LOG_PATH = _PLUGIN_DIR_CAREER / "backend.log"

def _log_line(msg: str):
    """Write a single line to the log file and stdout. Strips non-ASCII to avoid
    charmap crashes on Windows cp1251 consoles."""
    safe = msg.encode("ascii", "replace").decode("ascii")
    try:
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + safe + "\n")
    except Exception:
        pass
    try:
        print(safe, flush=True)
    except Exception:
        pass


def _to_int_or_none(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        if isinstance(v, str):
            v = v.strip().replace(" ", "").replace("\u00a0", "").replace("\u202f", "")
            if v == "":
                return None
        return int(float(v))
    except Exception:
        return None


def _norm_text(s) -> str:
    return re.sub(r"\s+", " ", str(s or "").lower().replace("ё", "е")).strip()


def _normalize_filters(raw) -> dict:
    """Normalize user filter payload. Keys: remote_only, city, salary_min,
    fresh_days, max_applicants (all optional)."""
    f = raw if isinstance(raw, dict) else {}
    remote = bool(f.get("remote_only")) or str(f.get("remote") or "").lower() in (
        "1", "true", "yes", "on", "remote")
    city = str(f.get("city") or "").strip()
    salary_min = _to_int_or_none(f.get("salary_min"))
    fresh_days = _to_int_or_none(
        f.get("fresh_days") if f.get("fresh_days") is not None
        else f.get("posted_within_days"))
    max_applicants = _to_int_or_none(f.get("max_applicants"))
    if salary_min is not None and salary_min < 0:
        salary_min = None
    if fresh_days is not None and fresh_days <= 0:
        fresh_days = None
    if max_applicants is not None and max_applicants < 0:
        max_applicants = None
    return {
        "remote_only": remote,
        "city": city,
        "salary_min": salary_min,
        "fresh_days": fresh_days,
        "max_applicants": max_applicants,
    }


def _merge_search_filters(plan_filters, user_filters) -> dict:
    """Plan-inferred search filters overridden by user-provided filters."""
    merged = _normalize_filters(plan_filters)
    uf = user_filters if isinstance(user_filters, dict) else _normalize_filters(user_filters)
    if uf.get("remote_only"):
        merged["remote_only"] = True
    if uf.get("city"):
        merged["city"] = uf["city"]
    if uf.get("salary_min") is not None:
        merged["salary_min"] = uf["salary_min"]
    if uf.get("fresh_days") is not None:
        merged["fresh_days"] = uf["fresh_days"]
    if uf.get("max_applicants") is not None:
        merged["max_applicants"] = uf["max_applicants"]
    return merged


def _salary_matches(salary_text, salary_min) -> bool:
    """True when salary is unspecified OR its upper bound >= salary_min."""
    if salary_min is None:
        return True
    txt = str(salary_text or "").strip()
    if not txt:
        return True
    nums = []
    for m in re.finditer(r"\d[\d\s\u00a0\u202f]*(?:[.,]\d+)?", txt):
        raw_num = (m.group(0).replace("\u00a0", "").replace("\u202f", "")
                   .replace(" ", "").replace(",", "."))
        try:
            val = float(raw_num)
        except Exception:
            continue
        if val > 0:
            nums.append(val)
    if not nums:
        return True  # no numeric salary stated -> unspecified
    return max(nums) >= float(salary_min)


def _parse_iso_datetime(s):
    t = str(s or "").strip()
    if not t:
        return None
    try:
        if t.endswith("Z"):
            t = t[:-1] + "+00:00"
        d = datetime.fromisoformat(t)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d
    except Exception:
        return None


def _job_is_remote(job: dict) -> bool:
    hay = _norm_text(" ".join(str(job.get(k) or "")
                              for k in ("work_type", "location", "snippet")))
    return bool(re.search(r"remote|удален|дистанцион", hay))


def _job_passes_filters(job: dict, filters: dict):
    """Deterministic post-filter. Returns (passes, reason_if_rejected)."""
    f = filters or {}
    if f.get("remote_only") and not _job_is_remote(job):
        return False, "remote"
    city = _norm_text(f.get("city"))
    if city:
        loc = _norm_text(job.get("location"))
        if not loc:
            loc = _norm_text(job.get("snippet"))
        if city not in loc:
            return False, "city"
    if f.get("salary_min") is not None and not _salary_matches(
            job.get("salary"), f.get("salary_min")):
        return False, "salary"
    if f.get("fresh_days") is not None:
        dt = _parse_iso_datetime(job.get("posted_at"))
        if dt is None:
            return False, "posted_at_unknown"
        age = (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds()
        if age > int(f["fresh_days"]) * 86400:
            return False, "fresh"
    if f.get("max_applicants") is not None:
        ac = _to_int_or_none(job.get("applicants_count"))
        if ac is None:
            return False, "applicants_unknown"
        if ac > int(f["max_applicants"]):
            return False, "applicants"
    return True, ""


def _job_url_key(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    try:
        p = _urlparse(u)
        if not p.netloc:
            return u.lower()
        return (p.netloc.lower().rstrip(".") + p.path.rstrip("/")).lower()
    except Exception:
        return u.lower()


def _job_signature(job: dict) -> str:
    title = _norm_text(job.get("title"))
    comp = _norm_text(job.get("company"))
    if not title or not comp:
        return ""
    return "|".join((title, comp, _norm_text(job.get("location")), _norm_text(job.get("salary"))))


# ── Vacancy metadata extraction (embedded JSON state / generic fallbacks) ──

def _parse_embedded_state(raw_html: str):
    raw = raw_html or ""
    for m in re.finditer(
            r'<template[^>]*id="[^"]*InitialState"[^>]*>(.*?)</template>',
            raw, flags=re.S):
        try:
            st = json.loads(_html.unescape(m.group(1)))
            if isinstance(st, dict):
                return st
        except Exception:
            continue
    return None


def _strip_html_fragment(fragment: str) -> str:
    txt = str(fragment or "")
    txt = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", txt, flags=re.S | re.I)
    txt = re.sub(r"<br\s*/?>|</p>|</li>|</div>|</tr>|</h[1-6]>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = _html.unescape(txt)
    txt = re.sub(r"[ \t\r]+", " ", txt)
    txt = re.sub(r"\n\s*\n+", "\n", txt)
    return txt.strip()


def _extract_page_data(raw_html: str, url: str = "") -> dict:
    """Extract posted_at / applicants_count / description from a vacancy page.
    Primary: embedded JSON state of the page; fallbacks: JSON-LD, <time>, regex."""
    raw = raw_html or ""
    posted_at = ""
    applicants = None
    description = ""
    state = _parse_embedded_state(raw)
    if isinstance(state, dict):
        try:
            vv = state.get("vacancyView") or {}
            vf = vv.get("vacancyFull") or {}
            vac = vf.get("vacancy") or {}
            pub = vac.get("publicationTimeIso") or vac.get("publicationTime") or ""
            if isinstance(pub, dict):
                pub = pub.get("$") or pub.get("iso") or ""
            if pub:
                posted_at = str(pub).strip()
            extra = vf.get("extraVacancyFields") or vac.get("extraVacancyFields") or {}
            for key in ("vacancyResponsesCount", "totalResponsesCount", "responsesCount"):
                val = extra.get(key)
                if val is None:
                    val = vac.get(key)
                av = _to_int_or_none(val)
                if av is not None:
                    applicants = av
                    break
            desc_html = vac.get("description") or ""
            if desc_html:
                description = _strip_html_fragment(str(desc_html))
        except Exception:
            pass
    if not posted_at or not description:
        for m in re.finditer(
                r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
                raw, flags=re.S | re.I):
            try:
                obj = json.loads(m.group(1).strip())
            except Exception:
                continue
            items = obj if isinstance(obj, list) else [obj]
            for it in items:
                if not isinstance(it, dict):
                    continue
                if not posted_at and it.get("datePosted"):
                    posted_at = str(it.get("datePosted"))
                if not description and it.get("description"):
                    description = _strip_html_fragment(str(it.get("description")))
    if not posted_at:
        m = re.search(r'<time[^>]+datetime=["\']([^"\']+)["\']', raw, flags=re.I)
        if m:
            posted_at = m.group(1)
    if not posted_at or applicants is None:
        plain = _html.unescape(raw)
        if not posted_at:
            for pat in (r'"publicationTimeIso"\s*:\s*"([^"]+)"',
                        r'"datePosted"\s*:\s*"([^"]+)"',
                        r'<time[^>]+datetime=["\']([^"\']+)["\']'):
                m = re.search(pat, plain, flags=re.I)
                if m:
                    posted_at = m.group(1)
                    break
        if applicants is None:
            for key in ("vacancyResponsesCount", "totalResponsesCount", "responsesCount"):
                m = re.search(r'"%s"\s*:\s*(\d+)' % key, plain)
                if m:
                    applicants = int(m.group(1))
                    break
    return {
        "posted_at": str(posted_at or "").strip()[:64],
        "applicants_count": applicants,
        "description": description[:12000],
    }


def _fetch_vacancy_page_data(sb, url: str) -> dict:
    empty = {"posted_at": "", "applicants_count": None, "description": "", "ok": False}
    if not url:
        return empty
    try:
        nav = sb.skill("navigate", {"url": url, "timeout_ms": 30000})
        if not nav.get("ok"):
            _log_line(f"[career] detail navigate failed for {url}: {nav.get('error')}")
            return empty
        raw = sb.page.content()
        data = _extract_page_data(raw, url)
        data["ok"] = True
        time.sleep(0.4)
        return data
    except Exception as e:
        _log_line(f"[career] detail fetch failed for {url}: {e}")
        return empty


# ── Search URL builder (hh.ru adapter; generic LLM fallback elsewhere) ──

_HH_AREAS_CACHE: Optional[dict] = None


def _is_hh_url(u: str) -> bool:
    try:
        host = (_urlparse(u).netloc or "").lower().rstrip(".")
        return host == "hh.ru" or host.endswith(".hh.ru")
    except Exception:
        return False


def _resolve_hh_area(city: str):
    global _HH_AREAS_CACHE
    want = _norm_text(city)
    if not want:
        return None
    if _HH_AREAS_CACHE is None:
        mapping = {}
        try:
            # Fetch the FULL area tree (all top-level regions + nested cities)
            # so any city name the user types resolves, not just one region.
            r = httpx.get("https://api.hh.ru/areas",
                          headers={"User-Agent": "search-work/0.1"},
                          timeout=20.0)
            r.raise_for_status()
            data = r.json()

            def walk(nodes, depth=0):
                for n in nodes or []:
                    if not isinstance(n, dict):
                        continue
                    nm = _norm_text(n.get("name"))
                    if nm:
                        prev = mapping.get(nm)
                        if prev is None or depth < prev[1]:
                            mapping[nm] = (str(n.get("id")), depth)
                    walk(n.get("areas") or [], depth + 1)

            walk([data] if isinstance(data, dict) else data)
        except Exception as e:
            _log_line(f"[career] hh areas fetch failed: {e}")
        _HH_AREAS_CACHE = mapping
    hit = _HH_AREAS_CACHE.get(want)
    if hit:
        return hit[0]
    for nm, (aid, _dep) in _HH_AREAS_CACHE.items():
        if nm.startswith(want + " ") or nm.startswith(want + "("):
            return aid
    return None


def _build_hh_search_url(base_url: str, query: str, filters: dict) -> str:
    base_url = (base_url or "").strip()
    if not base_url or not _is_hh_url(base_url):
        return ""
    f = filters or {}
    p = _urlparse(base_url)
    origin = f"{p.scheme or 'https'}://{p.netloc}"
    params = [("text", query or "")]
    if f.get("remote_only") or str(f.get("remote") or "").lower() in (
            "yes", "true", "1", "remote"):
        params.append(("work_format", "REMOTE"))
    fresh = _to_int_or_none(f.get("fresh_days") if f.get("fresh_days") is not None
                            else f.get("posted_within_days"))
    if fresh and 0 < fresh <= 7:
        period = next((d for d in (1, 3, 7) if d >= fresh), 7)
        params.append(("search_period", str(period)))
    city = str(f.get("city") or "").strip()
    if city:
        area = _resolve_hh_area(city)
        if area:
            params.append(("area", area))
        else:
            _log_line(f"[career] city area not resolved for {city!r}")
    return origin + "/search/vacancy?" + _urlencode(params)


def _with_page_param(url: str, page_no: int) -> str:
    """Return `url` with its `page` query param replaced by `page_no`."""
    try:
        p = _urlparse(url or "")
        qsl = [(k, v) for k, v in _parse_qsl(p.query, keep_blank_values=True)
               if k != "page"]
        qsl.append(("page", str(int(page_no))))
        return _urlunsplit((p.scheme, p.netloc, p.path, _urlencode(qsl), p.fragment))
    except Exception:
        return ""


def _hh_salary_text(comp) -> str:
    """Format hh.ru `compensation` object as readable salary text."""
    if not isinstance(comp, dict):
        return ""
    try:
        lo = comp.get("from")
        hi = comp.get("to")
        lo = float(lo) if lo is not None and lo != "" else None
        hi = float(hi) if hi is not None and hi != "" else None
    except Exception:
        lo = hi = None
    if lo is None and hi is None:
        return ""
    code = str(comp.get("currencyCode") or "RUR").upper()
    cur = {
        "RUR": "₽", "RUB": "₽", "USD": "$", "EUR": "€", "KZT": "₸",
        "BYN": "Br", "UAH": "₴", "GBP": "£", "GEL": "₾", "AZN": "₼",
        "UZS": "so'm", "CNY": "¥",
    }.get(code, code)

    def fmt(n: float) -> str:
        if abs(n - round(n)) < 1e-6:
            return f"{int(round(n)):,}".replace(",", " ")
        return f"{n:,.2f}".replace(",", " ").replace(".", ",")

    if lo is not None and hi is not None:
        if abs(lo - hi) < 1e-6:
            return f"{fmt(lo)} {cur}"
        return f"от {fmt(lo)} до {fmt(hi)} {cur}"
    if lo is not None:
        return f"от {fmt(lo)} {cur}"
    return f"до {fmt(hi)} {cur}"


_HH_WORK_FORMAT_MAP = {
    "ON_SITE": "office",
    "REMOTE": "remote",
    "HYBRID": "hybrid",
    "FIELD_WORK": "field",
}
_HH_EMPLOYMENT_MAP = {
    "FULL": "full-time", "PART": "part-time", "CONTRACT": "contract",
    "PROBATION": "probation", "INTERNSHIP": "internship",
    "VOLUNTEER": "volunteer",
}
_HH_EXPERIENCE_MAP = {
    "noExperience": "no experience",
    "between1And3": "1-3 years",
    "between3And6": "3-6 years",
    "moreThan6": "6+ years",
}


def _parse_hh_search_state(raw_html: str, page_url: str = "") -> dict:
    """Deterministically extract ALL vacancy cards from an hh.ru search page.

    hh embeds the full result list (50 cards per page) in
    `<template id="HH-Lux-InitialState">` JSON — independent of lazy DOM
    rendering or LLM text extraction. Returns:
      {ok, jobs, next_page, total, paging_seen}
    `next_page` is the zero-based page index from `paging.next` (or None).
    """
    empty = {"ok": False, "jobs": [], "next_page": None, "total": None,
             "paging_seen": False}
    state = _parse_embedded_state(raw_html or "")
    if not isinstance(state, dict):
        return empty
    vsr = state.get("vacancySearchResult")
    if not isinstance(vsr, dict):
        return empty
    vacancies = vsr.get("vacancies")
    if not isinstance(vacancies, list):
        vacancies = []

    base_for_url = page_url or "https://hh.ru"
    jobs: list[dict] = []
    for it in vacancies:
        if not isinstance(it, dict):
            continue
        title = str(it.get("name") or "").strip()
        if not title:
            continue
        company = it.get("company")
        if isinstance(company, dict):
            company_name = str(company.get("name") or company.get("visibleName") or "").strip()
        else:
            company_name = str(company or "").strip()

        salary = _hh_salary_text(it.get("compensation"))

        area = it.get("area") if isinstance(it.get("area"), dict) else {}
        area_name = str(area.get("name") or "").strip()
        addr = it.get("address") if isinstance(it.get("address"), dict) else {}
        addr_city = str(addr.get("city") or "").strip()
        loc_parts = []
        if area_name:
            loc_parts.append(area_name)
        if addr_city and _norm_text(addr_city) not in _norm_text(area_name):
            loc_parts.append(addr_city)
        if not loc_parts:
            loc_parts.append(str(addr.get("displayName") or "").strip())
        location = " / ".join(x for x in loc_parts if x)

        links = it.get("links") if isinstance(it.get("links"), dict) else {}
        url = str(links.get("desktop") or links.get("mobile") or "").strip()
        if not url and it.get("vacancyId"):
            url = f"https://hh.ru/vacancy/{it.get('vacancyId')}"
        if url:
            url = _urljoin(base_for_url, url)

        work_type = ""
        wf = it.get("workFormats")
        wf_vals = []
        if isinstance(wf, list):
            for el in wf:
                if isinstance(el, dict):
                    vals = el.get("workFormatsElement") or []
                    if isinstance(vals, str):
                        vals = [vals]
                    wf_vals.extend(str(v) for v in vals)
                elif isinstance(el, str):
                    wf_vals.append(el)
        mapped_wf = []
        for v in wf_vals:
            m = _HH_WORK_FORMAT_MAP.get(str(v).upper())
            if m and m not in mapped_wf:
                mapped_wf.append(m)
        if mapped_wf:
            work_type = ", ".join(mapped_wf)
        elif str(it.get("@workSchedule") or "").lower() == "remote":
            work_type = "remote"

        emp = it.get("employment") if isinstance(it.get("employment"), dict) else {}
        emp_code = str(emp.get("@type") or it.get("employmentForm") or "").upper()
        employment_type = _HH_EMPLOYMENT_MAP.get(emp_code, emp_code.lower())

        exp_code = str(it.get("workExperience") or "")
        experience = _HH_EXPERIENCE_MAP.get(exp_code, exp_code)

        pub = it.get("publicationTime")
        if isinstance(pub, dict):
            posted_at = str(pub.get("$") or "").strip()
        else:
            posted_at = str(pub or "").strip()
        if not posted_at:
            for k in ("creationTime", "lastChangeTime"):
                v = it.get(k)
                if isinstance(v, dict):
                    v = v.get("$") or ""
                if v:
                    posted_at = str(v).strip()
                    break

        applicants = _to_int_or_none(it.get("totalResponsesCount"))
        if applicants is None:
            applicants = _to_int_or_none(it.get("responsesCount"))

        jobs.append({
            "title": title,
            "company": company_name,
            "salary": salary,
            "location": location,
            "url": url,
            "snippet": "",
            "work_type": work_type,
            "employment_type": employment_type,
            "experience": experience,
            "responsibilities": [],
            "requirements": [],
            "posted_at": posted_at[:64],
            "applicants_count": applicants,
        })

    paging = vsr.get("paging")
    paging_seen = isinstance(paging, dict)
    next_page = None
    if paging_seen:
        nxt = paging.get("next")
        if isinstance(nxt, dict) and not nxt.get("disabled"):
            try:
                next_page = int(nxt.get("page"))
            except Exception:
                next_page = None
    return {
        "ok": True,
        "jobs": jobs,
        "next_page": next_page,
        "total": _to_int_or_none(vsr.get("totalResults")),
        "paging_seen": paging_seen,
    }


_SOFT_SKILL_RE = re.compile(
    r"мышлен|обучаем|ответствен|общени|речь|документац|внимательн|"
    r"стрессоустойч|команд|клиентоориент|многозадачн|самоорганиз|"
    r"инициатив|пунктуальн|исполнительн|коммуникабельн|грамотн|"
    r"саморазвит|целеустрем|вежлив|доброжелательн|терпелив|"
    r"аккуратн|трудолюбив|усидчив|креативн|лидерск|наставнич",
    re.I,
)


def _mine_resume_queries(resumes_ctx: str) -> list[str]:
    """Deterministically mine search queries from resume text: titles + hard skills.

    Titles come first, then every technical skill/tool separately. Soft skills
    (thinking, communication, responsibility, ...) are excluded from standalone
    deterministic queries to avoid noisy generic result sets; the LLM planner
    may still use them for context.
    """
    text = resumes_ctx or ""
    titles: list[str] = []
    skills: list[str] = []
    seen: set[str] = set()

    def add(bucket: list[str], raw: str) -> None:
        s = str(raw or "").strip()
        s = re.sub(r"^[\s\-•*–—]+", "", s)
        s = re.sub(r"^\d+[.)]\s*", "", s)
        s = s.strip(" \t\r\n.,;")
        if not s or len(s) < 2 or len(s) > 80:
            return
        if s.lower().startswith("no data"):
            return
        nt = _norm_text(s)
        if not nt or nt in seen:
            return
        seen.add(nt)
        bucket.append(s)

    lines = text.splitlines()
    cur_kind = ""  # "title" | "skills" | ""
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        m_hdr = re.match(r"^===\s*Resume:\s*(.*?)\s*===\s*$", line)
        if m_hdr:
            add(titles, m_hdr.group(1))
            cur_kind = ""
            i += 1
            continue
        m_sec = re.match(r"^##\s*(.+?)\s*$", line)
        if m_sec:
            h = m_sec.group(1).strip().lower()
            if any(w in h for w in ("skill", "навык", "ключев", "компетенц", "технолог")):
                cur_kind = "skills"
            elif any(w in h for w in ("title", "должност", "позиц", "role", "специальност")):
                cur_kind = "title"
            else:
                cur_kind = ""
            i += 1
            continue
        if cur_kind == "title":
            s = line.strip()
            if s and not s.startswith("#"):
                add(titles, s)
        elif cur_kind == "skills":
            s = line.strip()
            if s and not s.startswith("#"):
                for part in re.split(r"[,;|\n]+", s):
                    p = part.strip()
                    if not p or _SOFT_SKILL_RE.search(p):
                        continue
                    add(skills, p)
        i += 1

    return titles + skills


def _init() -> None:
    with _lock, _conn() as c:
        c.execute("""
        CREATE TABLE IF NOT EXISTS career_runs (
          id TEXT PRIMARY KEY,
          account_id INTEGER,
          resume_id INTEGER,
          status TEXT,
          started_at TEXT,
          finished_at TEXT,
          note TEXT
        )
        """)
        c.execute("""
        CREATE TABLE IF NOT EXISTS career_jobs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT,
          account_id INTEGER,
          resume_id INTEGER,
          title TEXT,
          company TEXT,
          salary TEXT,
          location TEXT,
          url TEXT,
          snippet TEXT,
          work_type TEXT DEFAULT '',
          employment_type TEXT DEFAULT '',
          experience TEXT DEFAULT '',
          responsibilities TEXT DEFAULT '',
          requirements TEXT DEFAULT '',
          rating INTEGER DEFAULT 0,
          rating_reasoning TEXT DEFAULT '',
          posted_at TEXT DEFAULT '',
          applicants_count INTEGER,
          rating_skills INTEGER,
          rating_experience INTEGER,
          rating_industry INTEGER,
          rating_location INTEGER,
          rating_verdict TEXT DEFAULT '',
          saved_at TEXT DEFAULT (datetime('now'))
        )
        """)
        # idempotent: add missing columns to existing tables
        for table, col, coldef in (
            ("career_runs", "resume_id", "INTEGER"),
            ("career_jobs", "resume_id", "INTEGER"),
            ("career_jobs", "rating", "INTEGER DEFAULT 0"),
            ("career_jobs", "rating_reasoning", "TEXT DEFAULT ''"),
            ("career_jobs", "work_type", "TEXT DEFAULT ''"),
            ("career_jobs", "employment_type", "TEXT DEFAULT ''"),
            ("career_jobs", "experience", "TEXT DEFAULT ''"),
            ("career_jobs", "responsibilities", "TEXT DEFAULT ''"),
            ("career_jobs", "requirements", "TEXT DEFAULT ''"),
            ("career_jobs", "posted_at", "TEXT DEFAULT ''"),
            ("career_jobs", "applicants_count", "INTEGER"),
            ("career_jobs", "rating_skills", "INTEGER"),
            ("career_jobs", "rating_experience", "INTEGER"),
            ("career_jobs", "rating_industry", "INTEGER"),
            ("career_jobs", "rating_location", "INTEGER"),
            ("career_jobs", "rating_verdict", "TEXT DEFAULT ''"),
            ("career_jobs", "skills", "TEXT DEFAULT ''"),
        ):
            cols = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
            if col not in cols:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {coldef}")
        c.execute("""
        CREATE TABLE IF NOT EXISTS resume_skill_gaps (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          account_id INTEGER,
          resume_id INTEGER,
          unique_skills TEXT,
          missing_skills TEXT,
          advice TEXT,
          rated_jobs INTEGER DEFAULT 0,
          created_at TEXT DEFAULT (datetime('now'))
        )
        """)


# ── Persistence ────────────────────────────────────────────────

def save_run(run_id: str, account_id: int, status: str,
             note: str = "", resume_id: Optional[int] = None) -> None:
    with _lock, _conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO career_runs "
            "(id, account_id, resume_id, status, started_at, finished_at, note) "
            "VALUES (?,?,?,?,?,?,?)",
            (run_id, account_id, resume_id, status,
             time.strftime("%Y-%m-%d %H:%M:%S"),
             time.strftime("%Y-%m-%d %H:%M:%S") if status in
             ("done", "error", "cancelled") else None,
             note),
        )


def add_jobs(run_id: str, account_id: int, jobs: list[dict],
             resume_id: Optional[int] = None) -> int:
    """Insert a batch of collected vacancies. Returns the number inserted.
    Jobs that are clearly not real vacancies (empty title) are skipped."""
    try:
        with _lock, _conn() as c:
            n = 0
            for j in jobs:
                title = (j.get("title") or "").strip()
                url = (j.get("url") or "").strip()
                if not title:
                    continue  # not a real vacancy
                resp = j.get("responsibilities") or []
                reqs = j.get("requirements") or []
                resp_str = "\n".join(str(x).strip()[:100] for x in resp if str(x).strip())[:800]
                reqs_str = "\n".join(str(x).strip()[:100] for x in reqs if str(x).strip())[:800]
                posted_at = str(j.get("posted_at") or "").strip()[:64]
                applicants_count = _to_int_or_none(j.get("applicants_count"))
                c.execute(
                    "INSERT INTO career_jobs "
                    "(run_id, account_id, resume_id, title, company, salary, "
                    "location, url, snippet, work_type, employment_type, "
                    "experience, responsibilities, requirements, posted_at, "
                    "applicants_count) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (run_id, account_id, resume_id,
                     title[:300],
                     (j.get("company") or "").strip()[:200],
                     (j.get("salary") or "").strip()[:200],
                     (j.get("location") or "").strip()[:200],
                     url[:500],
                     (j.get("snippet") or "").strip()[:800],
                     (j.get("work_type") or "").strip()[:50],
                     (j.get("employment_type") or "").strip()[:50],
                     (j.get("experience") or "").strip()[:100],
                     resp_str,
                     reqs_str,
                     posted_at,
                     applicants_count),
                )
                n += 1
            _log_line(f"[career] add_jobs: inserted {n}/{len(jobs)} for run {run_id}, resume {resume_id}")
            return n
    except Exception as e:
        _log_line(f"[career] add_jobs FAILED for run {run_id}: {e}")
        _log_line(traceback.format_exc())
        raise


def list_jobs(account_id: Optional[int] = None,
              resume_id: Optional[int] = None,
              run_id: Optional[str] = None) -> list[dict]:
    with _lock, _conn() as c:
        q = "SELECT * FROM career_jobs"
        where, args = [], []
        if account_id:
            where.append("account_id=?")
            args.append(account_id)
        if resume_id is not None:
            where.append("resume_id=?")
            args.append(resume_id)
        if run_id:
            where.append("run_id=?")
            args.append(run_id)
        if where:
            q += " WHERE " + " AND ".join(where)
        # Rated items first (rating desc), then by most-recent (id desc)
        q += " ORDER BY rating DESC, id DESC"
        rows = c.execute(q, tuple(args)).fetchall()
        return [dict(r) for r in rows]


def list_runs(account_id: int,
              resume_id: Optional[int] = None) -> list[dict]:
    with _lock, _conn() as c:
        q = "SELECT * FROM career_runs WHERE account_id=?"
        args = [account_id]
        if resume_id is not None:
            q += " AND resume_id=?"
            args.append(resume_id)
        q += " ORDER BY started_at DESC"
        rows = c.execute(q, tuple(args)).fetchall()
        return [dict(r) for r in rows]


# ── Scan state (in-memory, per run) ────────────────────────────

_SCANS: dict[str, dict] = {}


def _plan_queries(ai: dict, resumes_ctx: str, on_event: Callable,
                  user_filters: Optional[dict] = None) -> dict:
    """LLM call #1 + deterministic resume mining: exhaustive search plan.

    The plan's query list is never capped to a handful: it always contains
    the exact resume title(s) and every hard skill mined deterministically
    from the resume, merged with LLM-generated variants (synonyms, English
    translations, role+skill combinations, adjacent roles).
    """
    uf = _normalize_filters(user_filters)
    uf_active = {k: v for k, v in uf.items() if v not in (None, False, "")}
    prompt = (
        "You are a job-search planner. Given the candidate's resumes below, "
        "produce a JSON search plan with MAXIMUM COVERAGE of vacancies. Use these keys:\n"
        '{\n'
        '  "site_hint": "the job board to use, e.g. hh.ru",\n'
        '  "queries": [\n'
        '    "<exact specialty/title from resume>",\n'
        '    "<synonym/EN translation of specialty>",\n'
        '    "<individual skill/tool/language 1>",\n'
        '    "<individual skill/tool/language 2>",\n'
        '    "<skill combination 1+2 / role+skill>",\n'
        '    "<broader role category>"\n'
        '  ],\n'
        '  "filters": {\n'
        '     "city": "<city or \\"\\">",\n'
        '     "salary_min": <number|null>,\n'
        '     "salary_max": <number|null>,\n'
        '     "remote": "<any|yes|no> or \\"\\""\n'
        '  }\n'
        '}\n'
        "\n\nRULES FOR QUERIES (exhaustive — do NOT limit the count):\n"
        "1. First, list the EXACT specialty/title from the resume (e.g. 'Software Engineer').\n"
        "2. Add SYNONYMS and EN translations (e.g. 'Junior Dev Engineer', 'Help Desk').\n"
        "3. List EACH technical skill/tool/language/technology from the resume as a separate query — do not skip any.\n"
        "4. Add several SKILL COMBINATIONS and role+key-skill combinations that match the profile (e.g. 'DevOps Linux', 'Python Backend').\n"
        "5. Add BROADER and ADJACENT role categories (e.g. 'IT Support', 'Systems Engineer', 'Backend Developer').\n"
        "6. Aim for 20-40 diverse queries — as many as the resume supports. Short search queries work best (1-4 words).\n"
        "7. Prioritize: exact specialty > role synonyms > exact skills > combinations > broader terms.\n"
        "8. Every query must be a plain search string (no filters, no quotes, no site: prefix).\n"
        "\nUSER-SPECIFIED SEARCH FILTERS (authoritative — copy these values into "
        'the "filters" object exactly as given, and keep queries relevant to '
        "them; do not drop them): " + (json.dumps(uf_active, ensure_ascii=False) if uf_active else "none specified") +
        "\n\nRESUMES:\n" + resumes_ctx
    )
    reply = agent_mod._llm_call(
        ai, [{"role": "user", "content": prompt}],
        max_tokens=4096, temperature=0.3,
    )
    text = (reply.get("content") or "").strip()
    plan = _extract_json_object(text)
    if not isinstance(plan, dict):
        # Last-resort: if the LLM's reply is a bare (possibly truncated)
        # JSON string, salvage whatever top-level keys we can find.
        plan = {"queries": [], "filters": {}}
        try:
            # The content may contain a JSON array of queries — grab it.
            m = re.search(r'"queries"\s*:\s*\[(.*?)\]', text, re.S)
            if m:
                plan["queries"] = [q for q in re.findall(r'"([^"]+)"', m.group(1))]
        except Exception:
            pass

    raw_llm_q = plan.get("queries") if isinstance(plan.get("queries"), list) else []
    llm_queries: list[str] = []
    for q in raw_llm_q:
        if isinstance(q, str):
            qs = q.strip()
            if qs and len(qs) <= 120:
                llm_queries.append(qs)

    mined = _mine_resume_queries(resumes_ctx)
    # Order: first exact title from resume, then LLM variants, then the rest
    # of the deterministically mined titles/skills. Dedup case-insensitively.
    ordered: list[str] = []
    seen: set[str] = set()

    def push(q: str) -> None:
        s = str(q or "").strip()
        if not s:
            return
        nt = _norm_text(s)
        if not nt or nt in seen:
            return
        seen.add(nt)
        ordered.append(s)

    if mined:
        push(mined[0])
    for q in llm_queries:
        push(q)
    for q in mined:
        push(q)

    # Fallback: only if we somehow have fewer than 4 queries, add generic ones.
    if len(ordered) < 4:
        generic = ["IT Support", "Junior Engineer", "Help Desk", "Systems Administrator"]
        for q in generic:
            push(q)

    plan["queries"] = ordered
    plan["filters"] = _merge_search_filters(plan.get("filters"), uf)
    _log_line(f"[career] plan queries={len(ordered)} (mined={len(mined)}, llm={len(llm_queries)})")
    on_event("plan", plan=plan)
    return plan


def _llm_collect_page(sb, ai: dict, plan: dict, page_no: int,
                      on_event: Callable, query_idx: int) -> list[dict]:
    """LLM call: look at the current page text, extract vacancy cards."""
    q = plan.get("queries", [])[query_idx] if query_idx < len(plan.get("queries", [])) else ""
    filters = plan.get("filters", {})
    prompt = (
        "Here is the current vacancies page text. Extract every visible "
        "vacancy as a JSON array of objects with keys:\n"
        '{title, company, salary, location, url, snippet, '
        'work_type, employment_type, experience, '
        'responsibilities, requirements}\n'
        "url = the vacancy's absolute URL if visible, else \"\". "
        "snippet = 2-4 lines of the most informative description text from the card. "
        "work_type = one of 'remote', 'office', 'hybrid', or '' if not shown. "
        "employment_type = one of 'full-time', 'part-time', 'contract', 'internship', or ''. "
        "experience = short string like 'no experience', '1-3 years', '3-5 years', '5+ years', or ''. "
        "responsibilities = 2-4 short bullet points (each max 80 chars) about what the candidate would do, "
        "derived from the visible card text. Use [] if not visible on the search page. "
        "requirements = 2-4 short bullet points (each max 80 chars) about candidate requirements "
        "(skills, experience level, languages, tools), derived from the visible card text. "
        "Use [] if not visible on the search page. "
        "If the page has NO vacancies (or it is a filter page), "
        'reply with exactly {"no_jobs": true}. '
        "Extract ALL visible vacancy cards regardless of active filters — "
        "filters are applied deterministically after extraction. "
        "Otherwise reply with ONLY the JSON array.\n\n"
        f"Query: {q}\nFilters: {json.dumps(filters, ensure_ascii=False)}\n"
        f"Page: {page_no}\n\nPAGE TEXT:\n"
    )
    return prompt


class CareerScan:
    """Runs one scan in a worker thread; emits progress events."""

    def __init__(self, run_id: str, account_id: int, site_url: str,
                 resume_id: Optional[int] = None):
        self.run_id = run_id
        self.account_id = account_id
        self.site_url = site_url
        self.resume_id = resume_id
        self.events: list[dict] = []
        self.jobs: list[dict] = []
        self.cancelled = False
        self.status = "running"
        self.note = ""
        self.filtered: dict = {}

    def _emit(self, ev: dict):
        self.events.append(ev)

    def cancel(self):
        self.cancelled = True

    def get(self) -> dict:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "note": self.note,
            "jobs_found": len(self.jobs),
            "filtered": dict(self.filtered),
            "last_events": self.events[-12:],
        }


def _next_page_url_dom(sb) -> str:
    """Deterministically read the next-page URL from the live search page DOM."""
    try:
        val = sb.page.evaluate(
            """
            () => {
                const u = new URL(location.href);
                const curRaw = u.searchParams.get('page');
                const cur = parseInt(curRaw === null ? '0' : curRaw, 10) || 0;
                const sels = [
                    'a[rel="next"]',
                    'a[data-qa="pager-next"]',
                    '[data-qa*="pager-next"] a',
                    'a[aria-label*="next" i]',
                    'a[aria-label*="Следующ" i]'
                ];
                for (const s of sels) {
                    const el = document.querySelector(s);
                    if (el && el.href) return el.href;
                }
                const want = String(cur + 1);
                const anchors = Array.from(document.querySelectorAll('a[href]'));
                for (const a of anchors) {
                    try {
                        const au = new URL(a.href, location.href);
                        if (au.host !== location.host) continue;
                        const p = au.searchParams.get('page');
                        if (p === want) return au.href;
                    } catch (e) {}
                }
                return "";
            }
            """)
        return str(val or "")
    except Exception as e:
        _log_line(f"[career] next-page DOM check failed: {e}")
        return ""


def _start_scan(account_id: int, site_url: str,
                on_event: Optional[Callable],
                resume_id: Optional[int] = None,
                demo: bool = False,
                max_jobs: int = 0,
                filters: Optional[dict] = None) -> dict:
    """Kick off a scan in a background thread. Returns {ok, run_id}.

    If `resume_id` is set, the scan is bound to that resume (its own plan,
    filters, and job area). `demo=True` caps the scan at 2 queries × 3 pages.
    `max_jobs > 0` stops the scan after that many vacancies are collected
    (only vacancies that pass the user filters are counted/saved).
    `filters` = optional {remote_only, city, salary_min, fresh_days,
    max_applicants}; deterministic post-filter applied before persisting.
    """
    user_filters = _normalize_filters(filters)
    run_id = uuid.uuid4().hex[:12]
    scan = CareerScan(run_id, account_id, site_url, resume_id)
    _SCANS[run_id] = scan
    max_queries = 2 if demo else 1000
    # Exhaustive pagination: hh.ru itself caps a query at ~40 pages (2000
    # results); non-hh loops stop when no next page is found. max_jobs still
    # caps accepted jobs when set.
    max_pages = 3 if demo else 100

    # Open a JSONL log file for this run (written as UTF-8, one JSON per line)
    import pathlib
    if getattr(sys, "frozen", False):
        log_dir = pathlib.Path(sys.argv[0]).resolve().parent / "logs"
    else:
        log_dir = pathlib.Path(__file__).parent.parent / "logs"
    log_dir.mkdir(exist_ok=True)
    log_path = log_dir / f"scan_{run_id}.jsonl"
    log_file = open(log_path, "w", encoding="utf-8")

    def worker():
        import resume as _r
        ai = agent_mod._ai_settings()
        ev = on_event or (lambda e: None)

        def emit(kind: str, **kw):
            entry = {"type": kind, "ts": time.time(), **kw}
            scan._emit(entry)
            ev(entry)
            # Write to disk log
            try:
                log_file.write(json.dumps(entry, ensure_ascii=False) + "\n")
                log_file.flush()
            except Exception:
                pass

        try:
            if not ai.get("base_url"):
                raise RuntimeError("AI base_url not configured")

            # 1. resumes → plan (per-resume when resume_id given)
            if resume_id:
                rctx = _r.resume_context_resume(account_id, resume_id)
            else:
                rctx = _r.resume_context(account_id)
            if not rctx.strip():
                raise RuntimeError(
                    "No resumes saved for this account — add one in Resume tab first.")
            emit("step", step="planning")
            plan = _plan_queries(ai, rctx, emit, user_filters=user_filters)
            queries = (plan.get("queries") or [])[:max_queries]
            if not queries:
                raise RuntimeError("LLM produced no search queries")
            # User-specified filters are authoritative: when the caller passes
            # a filters object, use exactly its normalized fields (no hidden
            # plan-inferred filters). Plan filters only apply when no filters
            # object was supplied at all.
            if filters is not None:
                effective_filters = user_filters
            else:
                effective_filters = _normalize_filters(plan.get("filters"))
            _log_line(f"[career] run {run_id} filters user={json.dumps(user_filters, ensure_ascii=False)} effective={json.dumps(effective_filters, ensure_ascii=False)}")
            filtered_reasons: dict = {}

            def bump_filtered(reason: str):
                filtered_reasons[reason] = filtered_reasons.get(reason, 0) + 1

            prev_rows = list_jobs(account_id, resume_id=resume_id)
            seen_urls = {_job_url_key(r.get("url") or "") for r in prev_rows}
            seen_urls.discard("")
            seen_sigs = {_job_signature(r) for r in prev_rows}
            seen_sigs.discard("")

            sb = agent_mod.SessionBrowser(account_id)
            try:
                base = (site_url or "https://hh.ru").rstrip("/")
                nav_res = sb.skill("navigate", {"url": base, "timeout_ms": 40000})
                _log_line(f"[career] navigate to base {base}: ok={nav_res.get('ok')} url={nav_res.get('url')} error={nav_res.get('error')}")
                if not nav_res.get("ok"):
                    raise RuntimeError(f"Failed to navigate to {base}: {nav_res.get('error')}")
                for qi, q in enumerate(queries):
                    if scan.cancelled:
                        break
                    if max_jobs and len(scan.jobs) >= max_jobs:
                        scan.note = f"capped at {max_jobs} jobs"
                        break
                    emit("step", step="searching", query=q, query_idx=qi + 1,
                         query_total=len(queries))
                    # Deterministic URL builder for hh.ru (LLM only fills the
                    # query, never guesses area IDs); generic LLM fallback elsewhere.
                    search_url = _build_hh_search_url(base, q, effective_filters)
                    if search_url:
                        _log_line(f"[career] deterministic hh search_url for {q!r}: {search_url!r}")
                    else:
                        search_url = _llm_find_search(sb, ai, base, q,
                                                      effective_filters, emit)
                    _log_line(f"[career] search_url for {q!r}: {search_url!r}")
                    if not search_url:
                        emit("warn", message=f"could not start search for: {q}")
                        continue
                    nav_res2 = sb.skill("navigate", {"url": search_url, "timeout_ms": 40000})
                    # Retry up to 2 more times on transient TLS/EOF errors
                    for attempt in range(2):
                        if nav_res2.get("ok"):
                            break
                        _log_line(f"[career] navigate retry {attempt+1} for {search_url}: error={nav_res2.get('error')}")
                        time.sleep(2)
                        # Reset the TLS session by re-navigating to base first
                        sb.skill("navigate", {"url": base, "timeout_ms": 20000})
                        nav_res2 = sb.skill("navigate", {"url": search_url, "timeout_ms": 40000})
                    _log_line(f"[career] navigate to search {search_url}: ok={nav_res2.get('ok')} url={nav_res2.get('url')} error={nav_res2.get('error')}")
                    if not nav_res2.get("ok"):
                        emit("warn", message=f"navigate failed for query {q!r} after retries: {nav_res2.get('error')}")
                        continue
                    page_no = 1
                    eff_url = sb.page.url
                    while page_no <= max_pages and not scan.cancelled:
                        if max_jobs and len(scan.jobs) >= max_jobs:
                            scan.note = f"capped at {max_jobs} jobs"
                            break
                        try:
                            sb.page.evaluate(
                                "window.scrollTo(0, document.body.scrollHeight)")
                        except Exception:
                            pass
                        use_hh_state = _is_hh_url(eff_url) or _is_hh_url(base)
                        fresh: list = []
                        from_hh_state = False
                        hh_next = None
                        hh_paging_seen = False
                        if use_hh_state:
                            # Deterministic parser: read ALL result cards from
                            # the embedded JSON state (50/page), no LLM loss.
                            try:
                                raw_html = sb.page.content()
                            except Exception as e:
                                raw_html = ""
                                _log_line(f"[career] page.content() failed: {e}")
                            parsed_hh = _parse_hh_search_state(raw_html, eff_url)
                            _log_line(
                                f"[career] hh state p{page_no} q={q!r}: ok={parsed_hh.get('ok')} "
                                f"cards={len(parsed_hh.get('jobs') or [])} total={parsed_hh.get('total')} "
                                f"next={parsed_hh.get('next_page')} paging={parsed_hh.get('paging_seen')}")
                            if parsed_hh.get("ok"):
                                fresh = parsed_hh.get("jobs") or []
                                hh_next = parsed_hh.get("next_page")
                                hh_paging_seen = bool(parsed_hh.get("paging_seen"))
                                from_hh_state = True
                                emit("page", query=q, page=page_no,
                                     cards=len(fresh), total=parsed_hh.get("total"))
                        if not from_hh_state:
                            # Generic fallback (non-hh sites): LLM reads page
                            # text + DOM link map to extract cards.
                            try:
                                sb.page.evaluate(
                                    "window.scrollTo(0, document.body.scrollHeight)")
                            except Exception:
                                pass
                            prompt = _llm_collect_page(sb, ai, plan, page_no, ev, qi)
                            raw = sb.skill("read_page",
                                          {"url": eff_url, "timeout_ms": 40000,
                                           "text_cap": 20000})
                            body = raw.get("text") or ""
                            _log_line(f"[career] read_page p{page_no} q={q!r}: ok=" + str(raw.get("ok")) + f" text_len={len(body)}")
                            full_prompt = prompt + body[:10000]
                            reply = agent_mod._llm_call(
                                ai, [{"role": "user", "content": full_prompt}],
                                max_tokens=3000, temperature=0.0,
                            )
                            text = (reply.get("content") or "").strip()
                            if text.startswith("```"):
                                text = text.split("```")[1]
                                if text.startswith("json"):
                                    text = text[4:]
                            parsed = None
                            try:
                                parsed = json.loads(text)
                            except Exception:
                                parsed = None
                            if isinstance(parsed, dict) and parsed.get("no_jobs"):
                                break
                            if not isinstance(parsed, list):
                                break
                            fresh = [j for j in parsed
                                     if isinstance(j, dict) and (j.get("title") or "").strip()]
                            # Fill in URLs from the DOM link map (for every missing URL).
                            if fresh:
                                try:
                                    link_res = sb.skill("link_map", {})
                                    link_map = link_res.get("links") or {}
                                    for j in fresh:
                                        raw_url = str(j.get("url") or "").strip()
                                        if raw_url:
                                            j["url"] = _urljoin(eff_url, raw_url)
                                            continue
                                        title_norm = (j.get("title") or "").lower().replace("\n", " ").strip()
                                        url_found = link_map.get(title_norm, "")
                                        if not url_found and title_norm:
                                            for key, val in link_map.items():
                                                if title_norm in key or key in title_norm:
                                                    url_found = val
                                                    break
                                        if url_found:
                                            j["url"] = _urljoin(eff_url, str(url_found))
                                    matched = sum(1 for j in fresh if j.get("url"))
                                    _log_line(f"[career] DOM link match: {matched}/{len(fresh)} jobs got URLs")
                                except Exception as e:
                                    _log_line(f"[career] DOM link match failed: {e}")
                            _log_line(f"[career] LLM returned {len(parsed)} jobs, {len(fresh)} with titles for query {q!r}")
                            if fresh:
                                _log_line(f"[career] First job sample: {fresh[0].get('title')!r} @ {fresh[0].get('company')!r}")
                        accepted: list = []
                        need_return = False
                        for j in fresh:
                            if scan.cancelled:
                                break
                            if max_jobs and len(scan.jobs) >= max_jobs:
                                scan.note = f"capped at {max_jobs} jobs"
                                break
                            raw_url = str(j.get("url") or "").strip()
                            if raw_url and not raw_url.lower().startswith(("http://", "https://")):
                                raw_url = _urljoin(eff_url, raw_url)
                            j["url"] = raw_url
                            uk = _job_url_key(raw_url)
                            sg = _job_signature(j)
                            if (uk and uk in seen_urls) or (sg and sg in seen_sigs):
                                bump_filtered("duplicate")
                                continue
                            # Cheap post-filter on search-card fields (remote/city/salary)
                            cheap_ok, cheap_reason = _job_passes_filters(
                                j, {k: v for k, v in user_filters.items()
                                    if k not in ("fresh_days", "max_applicants")})
                            if not cheap_ok:
                                bump_filtered(cheap_reason)
                                continue
                            # Detail page only when needed: exact applicant count
                            # for max_applicants filter, or missing publication
                            # date (non-hh cards). hh state cards already carry
                            # posted_at and totalResponsesCount, so most pages
                            # need zero detail navigations.
                            needs_detail = bool(raw_url) and (
                                user_filters.get("max_applicants") is not None
                                or not j.get("posted_at")
                            )
                            if needs_detail:
                                meta = _fetch_vacancy_page_data(sb, raw_url)
                                if meta.get("ok"):
                                    need_return = True
                                    if meta.get("posted_at"):
                                        j["posted_at"] = meta.get("posted_at")
                                    if meta.get("applicants_count") is not None:
                                        j["applicants_count"] = meta.get("applicants_count")
                            if j.get("posted_at") is None:
                                j["posted_at"] = ""
                            if "applicants_count" not in j:
                                j["applicants_count"] = None
                            pass_ok, pass_reason = _job_passes_filters(j, user_filters)
                            if not pass_ok:
                                bump_filtered(pass_reason)
                                continue
                            j.setdefault("query", q)
                            accepted.append(j)
                            scan.jobs.append(j)
                            if uk:
                                seen_urls.add(uk)
                            if sg:
                                seen_sigs.add(sg)
                        if accepted:
                            inserted = add_jobs(run_id, account_id, accepted, resume_id)
                            _log_line(f"[career] add_jobs inserted {inserted}/{len(accepted)} for run {run_id}")
                            save_run(run_id, account_id, "running",
                                     f"found {len(scan.jobs)} so far",
                                     resume_id)
                        emit("jobs", collected=len(scan.jobs),
                             page=page_no, query=q)
                        if max_jobs and len(scan.jobs) >= max_jobs:
                            scan.note = f"capped at {max_jobs} jobs"
                            break
                        page_no += 1
                        # Return from a detail page to the search results before paginating.
                        if need_return:
                            back = sb.skill("navigate", {"url": eff_url, "timeout_ms": 40000})
                            if not back.get("ok"):
                                _log_line(f"[career] failed to return to search page {eff_url}: {back.get('error')}")
                                break
                        next_url = ""
                        if from_hh_state:
                            # Use the paging.next page index from embedded state.
                            if hh_next is not None:
                                try:
                                    cur_p = _urlparse(eff_url)
                                    cur_idx = int(next((v for k, v in _parse_qsl(cur_p.query)
                                                        if k == "page"), "0") or 0)
                                except Exception:
                                    cur_idx = page_no - 1
                                if hh_next > cur_idx:
                                    next_url = _with_page_param(eff_url, hh_next)
                            elif not hh_paging_seen:
                                next_url = _next_page_url_dom(sb)
                        else:
                            next_url = _next_page_url_dom(sb)
                            if not next_url and not _is_hh_url(base):
                                next_url = _llm_next_page(sb, ai, q, page_no - 1, emit)
                        if not next_url:
                            break
                        res = sb.skill("navigate", {"url": next_url, "timeout_ms": 40000})
                        # Retry transient TLS/EOF errors on next-page navigation
                        for attempt in range(2):
                            if res.get("ok"):
                                break
                            _log_line(f"[career] next-page navigate retry {attempt+1} for {next_url}: error={res.get('error')}")
                            time.sleep(2)
                            sb.skill("navigate", {"url": base, "timeout_ms": 20000})
                            res = sb.skill("navigate", {"url": next_url, "timeout_ms": 40000})
                        if not res.get("ok"):
                            break
                        eff_url = res.get("url") or next_url
            finally:
                sb.close()

            scan.filtered = dict(filtered_reasons)
            if filtered_reasons:
                _log_line(f"[career] filtered out: {json.dumps(filtered_reasons, ensure_ascii=False)}")
                emit("filtered", filtered=filtered_reasons)
            note = f"{len(scan.jobs)} vacancies collected"
            if filtered_reasons:
                note += f" ({sum(filtered_reasons.values())} filtered out)"
            scan.note = note
            save_run(run_id, account_id, "done", note, resume_id)
            scan.status = "done"
        except Exception as e:
            scan.status = "error"
            scan.note = str(e)
            save_run(run_id, account_id, "error", str(e), resume_id)
            emit("error", message=str(e))
            import traceback as _tb
            tb_text = _tb.format_exc()
            log_file.write(json.dumps(
                {"type": "traceback", "ts": time.time(),
                 "tb": tb_text}, ensure_ascii=False) + "\n")
            _log_line(tb_text)

        finally:
            try:
                log_file.close()
            except Exception:
                pass

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    return {"ok": True, "run_id": run_id}


def _llm_find_search(sb, ai: dict, base_url: str, query: str,
                     filters: dict, on_event: Callable) -> str:
    """Find the search-results URL for `query` on the live site.

    Fully LLM-driven: the model reads the current page text and either
    (a) outputs a direct results URL (query-string scheme the LLM inferred
    from the page, e.g. /search?text=… or /search/vacancy?text=…), or
    (b) fills the search box and clicks the submit button.

    No per-site hardcoding — any job board works.
    """
    filters = filters or {}
    prompt = (
        "You are driving a job-search website with Playwright. "
        "The base URL of the site is: "
        f"{base_url}\n"
        "Below is the current page text. Find the search input and filter "
        "controls, and produce a JSON array of actions to search for: "
        f"{query!r} with filters {json.dumps(filters, ensure_ascii=False)}.\n"
        "Allowed actions:\n"
        '  {"op": "fill", "selector": "<css>", "value": "<text>"}\n'
        '  {"op": "click", "selector": "<css>"}\n'
        '  {"op": "url", "value": "<direct results URL>"}   # if you know it\n'
        "Rules:\n"
        "- Prefer 'url' when the site uses query-string search. "
        "Build the URL from the base URL + the site's actual search path "
        "(look at the page's visible links or the address bar for the real "
        "search endpoint — different boards use /search, /search/vacancy, "
        "/vacancies?search=, /jobs?q=, etc. Pick whichever the page indicates).\n"
        "- Otherwise use 'fill' on the search box + 'click' on filters and "
        "the submit button.\n"
        "Reply with ONLY the JSON array (may be empty if already on the "
        "results page).\n\nPAGE TEXT:\n"
    )
    raw = sb.skill("read_page", {"url": sb.page.url,
                                 "timeout_ms": 30000, "text_cap": 6000})
    page_text = raw.get("text") or ""
    reply = agent_mod._llm_call(
        ai, [{"role": "user",
              "content": prompt + page_text[:4000]}],
        max_tokens=800, temperature=0.0)
    text = (reply.get("content") or "").strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    actions = None
    try:
        actions = json.loads(text)
    except Exception:
        actions = None
    if not isinstance(actions, list):
        actions = []

    target_url = ""
    for act in actions:
        if not isinstance(act, dict):
            continue
        op = act.get("op")
        if op == "url":
            target_url = act.get("value") or ""
            break
        if op == "fill":
            sb.skill("fill", {"url": sb.page.url,
                              "selector": act.get("selector"),
                              "value": act.get("value"),
                              "timeout_ms": 15000})
        elif op == "click":
            sb.skill("click", {"url": sb.page.url,
                               "selector": act.get("selector"),
                               "timeout_ms": 15000})

    if target_url:
        return target_url
    if actions and any(a.get("op") in ("fill", "click") for a in actions if isinstance(a, dict)):
        return sb.page.url
    return ""


def _llm_next_page(sb, ai: dict, query: str, page_no: int,
                   on_event: Callable) -> str:
    """LLM-driven pagination: look at the live page, click the 'next page'
    button if there is one, return the new URL (empty string = no more)."""
    prompt = (
        "You are on page " + str(page_no) + " of search results for "
        + repr(query) + ".\n"
        "Decide: is there a NEXT page button on this page?\n"
        "Reply with ONLY a JSON object:\n"
        '  {"url": "<absolute URL of the next page, or the button\'s action URL>"}\n'
        'or exactly {"no_more": true} when this is the last page / no '
        "pagination control is visible.\n"
        "You may use 'url' pointing at the next page's URL (e.g. append "
        "?o=20 or ?page=2 — match the site's own pagination scheme).\n\n"
        "PAGE TEXT:\n"
    )
    raw = sb.skill("read_page", {"url": sb.page.url,
                                 "timeout_ms": 30000, "text_cap": 4000})
    page_text = raw.get("text") or ""
    reply = agent_mod._llm_call(
        ai, [{"role": "user",
              "content": prompt + page_text[:3000]}],
        max_tokens=200, temperature=0.0)
    text = (reply.get("content") or "").strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    try:
        obj = json.loads(text)
    except Exception:
        return ""
    if isinstance(obj, dict):
        if obj.get("no_more"):
            return ""
        return obj.get("url") or ""
    return ""


def _llm_dedupe(ai: dict, collected: list[dict], prev: list[dict],
                 on_event: Callable) -> list[dict]:
    """LLM decides which of `collected` are NEW vs duplicates of `prev`."""
    if not prev:
        return collected
    prev_lines = "\n".join(
        f"- {r.get('title','')} @ {r.get('company','')} "
        f"({r.get('location','')}) {r.get('salary','')}"
        for r in prev[:60]
    )
    collected_lines = "\n".join(
        f"[{i}] {j.get('title','')} @ {j.get('company','')} "
        f"({j.get('location','')}) {j.get('salary','')}"
        for i, j in enumerate(collected[:80])
    )
    prompt = (
        "You deduplicate job listings. Below are PREVIOUSLY saved jobs and "
        "COLLECTED jobs from a new scan. Reply with ONLY a JSON object:\n"
        '{"new": [<collected indices that are genuinely NEW>], '
        '"duplicates": [<collected indices that duplicate a previous one>]}\n'
        "An index is a number from the [i] prefix in COLLECTED. "
        "Treat the same role at the same company in the same city as a "
        "duplicate even if the wording differs slightly.\n\n"
        "PREVIOUS:\n" + prev_lines + "\n\nCOLLECTED:\n" + collected_lines
    )
    reply = agent_mod._llm_call(
        ai, [{"role": "user", "content": prompt}],
        max_tokens=1000, temperature=0.0,
    )
    text = (reply.get("content") or "").strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    try:
        obj = json.loads(text)
        new_idx = obj.get("new") or []
        kept = [collected[i] for i in new_idx if isinstance(i, int) and i < len(collected)]
        on_event({"type": "dedup_detail", "new": kept.__len__()})
        return kept
    except Exception:
        # fallback: keep everything
        return collected


def clear_jobs(account_id: int,
               resume_id: Optional[int] = None) -> int:
    """Delete saved vacancies for an account (optionally one resume).
    Also wipes related skill-gap rows.
    Returns the number of career_jobs rows removed."""
    with _lock, _conn() as c:
        if resume_id is not None:
            c.execute(
                "DELETE FROM resume_skill_gaps WHERE account_id=? AND resume_id=?",
                (account_id, resume_id))
            cur = c.execute(
                "DELETE FROM career_jobs WHERE account_id=? AND resume_id=?",
                (account_id, resume_id))
        else:
            c.execute(
                "DELETE FROM resume_skill_gaps WHERE account_id=?", (account_id,))
            cur = c.execute(
                "DELETE FROM career_jobs WHERE account_id=?", (account_id,))
        return cur.rowcount or 0


def delete_run(run_id: str, account_id: int) -> int:
    """Delete a single scan run: the run row, all its jobs, and any
    skill-gap rows tied to the run's resume.
    Returns the number of career_jobs rows removed."""
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT resume_id FROM career_runs WHERE id=? AND account_id=?",
            (run_id, account_id)).fetchone()
        if row is None:
            return 0
        resume_id = row[0]
        cur = c.execute(
            "DELETE FROM career_jobs WHERE run_id=? AND account_id=?",
            (run_id, account_id))
        jobs_deleted = cur.rowcount or 0
        c.execute("DELETE FROM career_runs WHERE id=? AND account_id=?",
                  (run_id, account_id))
        if resume_id:
            remaining = c.execute(
                "SELECT COUNT(*) FROM career_jobs WHERE account_id=? AND resume_id=? AND rating>0",
                (account_id, resume_id)).fetchone()[0]
            if remaining == 0:
                c.execute(
                    "DELETE FROM resume_skill_gaps WHERE account_id=? AND resume_id=?",
                    (account_id, resume_id))
        _log_line(f"[delete_run] run={run_id} account={account_id} resume={resume_id} jobs={jobs_deleted}")
        return jobs_deleted


def get_status(run_id: str) -> Optional[dict]:
    sc = _SCANS.get(run_id)
    if sc is None:
        return None
    return sc.get()


def cancel(run_id: str) -> bool:
    sc = _SCANS.get(run_id)
    if sc:
        sc.cancel()
        return True
    return False


# ── Rating (LLM-driven) ────────────────────────────────────────

_RATE_STATE: dict = {"running": False, "cancel": threading.Event()}


# ── Full rating: structured input, anchored rubric, 2 runs averaged ──

_RATING_KEYS = ("skills", "experience", "industry", "location")


def _extract_json_object(text: str):
    t = (text or "").strip()
    if t.startswith("```"):
        parts = t.split("```")
        if len(parts) >= 2:
            t = parts[1].strip()
            if t.lower().startswith("json"):
                t = t[4:].strip()
    try:
        obj = json.loads(t)
    except Exception:
        # Try to find the outermost balanced {...} block anywhere in the
        # (possibly truncated / wrapped) text.
        obj = None
        i = t.find("{")
        while i >= 0:
            depth = 0
            j = i
            in_str = False
            esc = False
            while j < len(t):
                ch = t[j]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                else:
                    if ch == '"':
                        in_str = True
                    elif ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0:
                            try:
                                obj = json.loads(t[i:j + 1])
                                break
                            except Exception:
                                obj = None
                            j = len(t)
                            break
                j += 1
            if isinstance(obj, dict):
                break
            i = t.find("{", i + 1)
    return obj if isinstance(obj, dict) else None


def _as_score_int(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str) and re.fullmatch(r"\d{1,3}", v.strip()):
        return int(v.strip())
    return None


def _validate_rating_obj(obj):
    """Strict validation: 4 integer sub-scores 0..25, total == sum, reasoning
    non-empty. Returns normalized dict or None."""
    if not isinstance(obj, dict):
        return None
    subs = {}
    for k in _RATING_KEYS:
        iv = _as_score_int(obj.get(k))
        if iv is None or iv < 0 or iv > 25:
            return None
        subs[k] = iv
    total = _as_score_int(obj.get("total"))
    if total is None or total < 0 or total > 100:
        return None
    if total != sum(subs.values()):
        return None
    reasoning = obj.get("reasoning")
    if not isinstance(reasoning, str) or not reasoning.strip():
        return None
    # Optional vacancy skill list (extracted for skill-gap analysis)
    raw_skills = obj.get("vacancy_skills")
    skills = []
    if isinstance(raw_skills, list):
        for s in raw_skills:
            if isinstance(s, str) and s.strip():
                t = s.strip()
                if t not in skills:
                    skills.append(t)
        skills = skills[:30]
    return {**subs, "total": total, "reasoning": reasoning.strip(),
            "vacancy_skills": skills}


def _rating_verdict(total: int) -> str:
    if total >= 90:
        return "Отличное соответствие"
    if total >= 70:
        return "Сильное соответствие"
    if total >= 50:
        return "Среднее соответствие"
    if total >= 30:
        return "Частичное соответствие"
    return "Слабое соответствие"


# ── Skill gap analysis (post-rating, across all rated jobs) ────

def _skill_gap_analysis(ai: dict, account_id: int,
                        resume_id: Optional[int],
                        resume_ctx: str,
                        run_id: Optional[str] = None) -> Optional[dict]:
    """After rating, aggregate unique skills from ALL rated jobs of this
    resume, compare with the resume context, and ask the LLM for concrete
    advice on what to add to the resume for a higher match rate.

    When run_id is given, only jobs belonging to that single scan are used.
    Persisted to resume_skill_gaps (one row per resume, updated in place).
    Returns the stored row as a dict, or None on failure.
    """
    with _lock, _conn() as c:
        q = "SELECT skills FROM career_jobs WHERE account_id=? AND rating>0"
        args = [account_id]
        if resume_id:
            q += " AND resume_id=?"
            args.append(resume_id)
        if run_id:
            q += " AND run_id=?"
            args.append(run_id)
        rows = c.execute(q, tuple(args)).fetchall()
        rated_count = len(rows)

    # Aggregate unique skills across all rated jobs
    seen = set()
    unique_skills = []
    for row in rows:
        raw = row["skills"] if isinstance(row, dict) else row[0]
        if not raw:
            continue
        try:
            skills = json.loads(raw) if isinstance(raw, str) else raw
        except (ValueError, TypeError):
            continue
        if not isinstance(skills, list):
            continue
        for s in skills:
            if not isinstance(s, str) or not s.strip():
                continue
            key = s.strip().lower()
            if key not in seen:
                seen.add(key)
                unique_skills.append(s.strip())

    if not unique_skills:
        return None

    unique_skills.sort()
    unique_skills = unique_skills[:100]  # cap for prompt size

    prompt = (
        "You are a career advisor comparing the candidate's resume against "
        "the skill requirements of all rated job vacancies.\n\n"
        "UNIQUE SKILLS REQUIRED ACROSS ALL RATED VACANCIES (deduplicated):\n"
        + "\n".join(f"- {s}" for s in unique_skills)
        + "\n\nCANDIDATE RESUME:\n" + resume_ctx[:4000]
        + "\n\nIdentify which of the listed skills are MISSING or weakly "
          "represented in the resume, and which are already covered. Reply with "
          "ONLY a JSON object:\n"
          '{"missing_skills": ["skill 1", "skill 2", ...], '
          '"advice": "<2-4 sentences in Russian: what specifically to add to '
          "the resume to maximize approval rate, e.g. project examples, course "
          'certifications, skill rewording>' + "}\n"
    )
    reply = agent_mod._llm_call(
        ai, [{"role": "user", "content": prompt}],
        max_tokens=800, temperature=0.2)
    obj = _extract_json_object((reply.get("content") or "").strip())
    if not obj:
        _log_line("[skill-gap] LLM returned unparseable result")
        return None
    missing = [s for s in obj.get("missing_skills", [])
               if isinstance(s, str) and s.strip()][:50]
    advice = (obj.get("advice") or "").strip()
    if not missing and not advice:
        return None

    with _lock, _conn() as c:
        # One row per resume: upsert
        c.execute(
            "INSERT INTO resume_skill_gaps "
            "(account_id, resume_id, unique_skills, missing_skills, advice, "
            "rated_jobs, created_at) "
            "VALUES (?,?,?,?,?,?,datetime('now')) "
            "ON CONFLICT DO NOTHING",
            (account_id, resume_id,
             json.dumps(unique_skills, ensure_ascii=False),
             json.dumps(missing, ensure_ascii=False),
             advice, rated_count))
        # update if exists
        cur = c.execute(
            "UPDATE resume_skill_gaps SET unique_skills=?, missing_skills=?, "
            "advice=?, rated_jobs=?, created_at=datetime('now') "
            "WHERE account_id=? AND resume_id=?",
            (json.dumps(unique_skills, ensure_ascii=False),
             json.dumps(missing, ensure_ascii=False),
             advice, rated_count, account_id, resume_id))
        cur = c.execute(
            "SELECT id FROM resume_skill_gaps WHERE account_id=? AND resume_id=?",
            (account_id, resume_id))
        row = cur.fetchone()

    _log_line(
        f"[skill-gap] account={account_id} resume={resume_id} "
        f"unique={len(unique_skills)} missing={len(missing)} rated={rated_count}")
    return {
        "ok": True,
        "unique_skills": unique_skills,
        "missing_skills": missing,
        "advice": advice,
        "rated_jobs": rated_count,
    }


def run_skill_gap_analysis(account_id: int,
                          resume_id: Optional[int] = None,
                          run_id: Optional[str] = None) -> dict:
    """On-demand skill-gap analysis for a resume (optionally scoped to a
    single scan run). Returns {ok, gaps} where gaps is the analysis dict
    or None when there are no rated jobs / no extractable skills."""
    import resume as _r
    if resume_id:
        rctx = _r.resume_context_resume(account_id, resume_id)
    else:
        rctx = _r.resume_context(account_id)
    if not rctx:
        return {"ok": False, "error": "No resume context"}
    ai = agent_mod._ai_settings()
    gap = _skill_gap_analysis(ai, account_id, resume_id, rctx, run_id)
    if gap is None:
        return {"ok": True, "gaps": None,
                "message": "No rated vacancies with skills yet"}
    return {"ok": True, "gaps": gap}


def _build_rating_prompt(job: dict, rctx: str, description: str) -> str:
    resp = (job.get("responsibilities") or "").strip() or "not provided"
    reqs = (job.get("requirements") or "").strip() or "not provided"
    desc = (description or "").strip()[:6000] or "not provided"
    snippet = (job.get("snippet") or "").strip()
    job_block = (
        f"Title: {job.get('title') or ''}\n"
        f"Company: {job.get('company') or ''}\n"
        f"Salary: {job.get('salary') or 'not specified'}\n"
        f"Location: {job.get('location') or 'not specified'}\n"
        f"Work format: {job.get('work_type') or 'not specified'}\n"
        f"Employment type: {job.get('employment_type') or 'not specified'}\n"
        f"Required experience: {job.get('experience') or 'not specified'}\n"
        f"Posted at: {job.get('posted_at') or 'not specified'}\n"
        f"Responded count: {job.get('applicants_count') if job.get('applicants_count') is not None else 'not specified'}\n"
        f"Responsibilities: {resp}\n"
        f"Requirements: {reqs}\n"
        f"Card snippet: {snippet or 'not provided'}\n"
        f"Full vacancy description (cleaned):\n{desc}"
    )
    return (
        "You are a strict, fair job-fit assessor. Score the candidate's fit for "
        "the vacancy using ONLY the facts below. Do not invent facts. Each of "
        "the four criteria is an integer from 0 to 25; total MUST equal the sum "
        "of the four criteria (0-100).\n\n"
        "RUBRIC (each 0-25):\n"
        "1. skills — 0-5: no relevant overlap; 6-12: few transferable skills; "
        "13-18: overlap on many core skills but some important gaps; 19-25: "
        "strong overlap with all key skills/tools required.\n"
        "2. experience — 0-5: unrelated or far below/above the required level; "
        "6-12: partial relevant experience/seniority gap; 13-18: generally meets "
        "the level with some relevant evidence; 19-25: clearly matches required "
        "years, seniority and domain.\n"
        "3. industry — 0-5: unrelated industry/domain; 6-12: loosely related "
        "domain or role; 13-18: similar domain/role context; 19-25: same domain "
        "and comparable work environment.\n"
        "4. location — 0-25: consider work format (remote/hybrid/on-site), "
        "candidate location vs vacancy location (relocation barriers lower the "
        "score on-site), and salary vs the candidate's expectations stated in "
        "the resume. Unspecified salary/format is neutral (do not zero it); "
        "0-5: impossible/strong mismatch; 6-12: significant mismatch; 13-18: "
        "acceptable with a minor mismatch; 19-25: aligned or fully remote/neutral.\n\n"
        "Write \"reasoning\": 2-3 sentences in Russian citing concrete facts "
        "from the vacancy and resume (skills/experience/location). Be strict but "
        "fair; penalize missing candidate evidence moderately, not maximally.\n\n"
        "Reply with ONLY a JSON object with exactly these keys:\n"
        '{"skills": <0-25>, "experience": <0-25>, "industry": <0-25>, '
        '"location": <0-25>, "total": <0-100>, "reasoning": "<2-3 sentences in Russian>", '
        '"vacancy_skills": ["<skill 1>", "<skill 2>", ...]}\n\n'
        '"vacancy_skills": the 5-15 concrete skills, technologies and tools this '
        "vacancy requires or values (from title, requirements, responsibilities, "
        'description). Use short canonical English or Russian names, one per '
        'element, no duplicates, no full sentences.\n\n'
        "VACANCY:\n" + job_block + "\n\nCANDIDATE RESUME:\n" + rctx[:3500]
    )


def _rate_once(ai: dict, prompt: str):
    """One independent LLM rating attempt (+1 retry on invalid response).
    Returns (validated_dict, error_str)."""
    last_err = ""
    for _attempt in range(2):
        try:
            reply = agent_mod._llm_call(
                ai, [{"role": "user", "content": prompt}],
                max_tokens=700, temperature=0.0)
        except Exception as e:
            last_err = f"llm error: {e}"
            continue
        obj = _extract_json_object((reply.get("content") or "").strip())
        val = _validate_rating_obj(obj)
        if val:
            return val, ""
        last_err = "invalid JSON or score validation failed"
    return None, last_err


def rate_vacancies(account_id: int, resume_id: Optional[int],
                   limit: int = 0) -> dict:
    """Full rating of unscored vacancies for a resume.

    Structured vacancy input (fields + full description from the vacancy page)
    + resume; anchored 4-criteria rubric; 2 independent LLM runs averaged.
    A row is saved only when both runs pass strict validation; otherwise it
    stays unrated (rating=0) and is counted as failed (never silently 0).
    Returns {ok, rated, failed, [cancelled]}.
    """
    if not limit:
        limit = 10
    limit = min(int(limit), 20)

    with _lock, _conn() as c:
        q = ("SELECT * FROM career_jobs WHERE account_id=? AND rating=0 "
             "AND url IS NOT NULL AND url!=''")
        args = [account_id]
        if resume_id:
            q += " AND resume_id=?"
            args.append(resume_id)
        q += " ORDER BY id LIMIT ?"
        args.append(limit)
        rows = c.execute(q, tuple(args)).fetchall()

    if not rows:
        return {"ok": True, "rated": 0, "failed": 0,
                "message": "No unscored vacancies"}

    import resume as _r
    if resume_id:
        rctx = _r.resume_context_resume(account_id, resume_id)
    else:
        rctx = _r.resume_context(account_id)
    if not rctx:
        return {"ok": False, "error": "No resume context"}

    ai = agent_mod._ai_settings()
    sb = None
    rated = 0
    failed = 0
    _RATE_STATE["running"] = True
    _RATE_STATE["cancel"].clear()
    try:
        sb = agent_mod.SessionBrowser(account_id)
        for row in rows:
            if _RATE_STATE["cancel"].is_set():
                break
            job = dict(row)
            job_id = job.get("id")
            url = job.get("url") or ""
            if not url:
                continue

            # Detail page: cleaned description + metadata
            meta = _fetch_vacancy_page_data(sb, url)
            if not meta.get("ok"):
                failed += 1
                _log_line(f"[rate] job {job_id} detail page failed, left unrated: {url}")
                continue
            description = meta.get("description") or ""
            if not description:
                read = sb.skill("read_page", {"url": url, "timeout_ms": 30000,
                                              "text_cap": 12000})
                description = (read.get("text") or "")
            prompt = _build_rating_prompt(job, rctx, description)

            run1, err1 = _rate_once(ai, prompt)
            if _RATE_STATE["cancel"].is_set():
                break
            run2, err2 = _rate_once(ai, prompt)
            if _RATE_STATE["cancel"].is_set():
                break
            if not run1 or not run2:
                failed += 1
                _log_line(f"[rate] job {job_id} left unrated: run1={err1 or 'ok'} run2={err2 or 'ok'}")
                continue

            # Average each criterion (round half up); total = sum of averaged.
            avg = {k: (run1[k] + run2[k] + 1) // 2 for k in _RATING_KEYS}
            total = sum(avg.values())
            verdict = _rating_verdict(total)
            reasoning = (f"Прогон 1: {run1['reasoning']}\n"
                         f"Прогон 2: {run2['reasoning']}")[:1500]
            # Merge vacancy skills from both runs, dedupe (case-insensitive)
            seen = set()
            merged_skills = []
            for run in (run1, run2):
                for s in run.get("vacancy_skills", []):
                    key = s.lower()
                    if key not in seen:
                        seen.add(key)
                        merged_skills.append(s)
            posted_at = meta.get("posted_at") or job.get("posted_at") or ""
            applicants = job.get("applicants_count")
            if applicants is None:
                applicants = meta.get("applicants_count")

            with _lock, _conn() as c:
                c.execute(
                    "UPDATE career_jobs SET rating=?, rating_skills=?, "
                    "rating_experience=?, rating_industry=?, rating_location=?, "
                    "rating_verdict=?, rating_reasoning=?, posted_at=?, "
                    "applicants_count=?, skills=? WHERE id=?",
                    (total, avg["skills"], avg["experience"], avg["industry"],
                     avg["location"], verdict, reasoning, posted_at,
                     applicants, json.dumps(merged_skills, ensure_ascii=False),
                     job_id))
            rated += 1
            _log_line(
                f"[rate] job {job_id} rated total={total} "
                f"skills={avg['skills']} experience={avg['experience']} "
                f"industry={avg['industry']} location={avg['location']} "
                f"verdict={verdict!r} runs=({run1['total']},{run2['total']}) "
                f"vacancy_skills={len(merged_skills)}")
        if rated and not _RATE_STATE["cancel"].is_set():
            # Post-rating: skill gap analysis across all rated jobs of this resume
            try:
                gap = _skill_gap_analysis(ai, account_id, resume_id, rctx)
                if gap:
                    out_gap = gap
            except Exception as ge:
                out_gap = {"ok": False, "error": str(ge)}
                _log_line(f"[rate] skill gap analysis failed: {ge}")
    finally:
        if sb:
            sb.close()
        _RATE_STATE["running"] = False

    out = {"ok": True, "rated": rated, "failed": failed}
    if _RATE_STATE["cancel"].is_set():
        out["cancelled"] = True
    if "out_gap" in locals() and out_gap:
        out["skill_gap"] = out_gap
    return out


def cancel_rate() -> bool:
    """Signal the running rate loop to stop."""
    if _RATE_STATE["running"]:
        _RATE_STATE["cancel"].set()
        return True
    return False


def rate_status() -> dict:
    return {"running": _RATE_STATE["running"]}


def list_rated_jobs(account_id: int, resume_id: Optional[int] = None) -> list[dict]:
    """List jobs with rating > 0, sorted by rating desc."""
    with _lock, _conn() as c:
        q = "SELECT * FROM career_jobs WHERE account_id=? AND rating>0"
        args = [account_id]
        if resume_id:
            q += " AND resume_id=?"
            args.append(resume_id)
        q += " ORDER BY rating DESC, id DESC"
        rows = c.execute(q, tuple(args)).fetchall()
        return [dict(r) for r in rows]


def get_skill_gaps(account_id: int,
                   resume_id: Optional[int] = None) -> Optional[dict]:
    """Latest skill-gap analysis for this account (optionally one resume)."""
    with _lock, _conn() as c:
        q = "SELECT * FROM resume_skill_gaps WHERE account_id=?"
        args = [account_id]
        if resume_id is not None:
            q += " AND resume_id=?"
            args.append(resume_id)
        q += " ORDER BY created_at DESC LIMIT 1"
        row = c.execute(q, tuple(args)).fetchone()
    if not row:
        return None
    d = dict(row)
    for key in ("unique_skills", "missing_skills"):
        raw = d.get(key)
        if isinstance(raw, str):
            try:
                d[key] = json.loads(raw)
            except (ValueError, TypeError):
                d[key] = []
    return d


_ENRICH_STATE: dict = {"running": False, "cancel": threading.Event()}


def enrich_vacancies(account_id: int, resume_id: Optional[int],
                     limit: int = 0) -> dict:
    """Open the top-N vacancies that still have empty responsibilities/
    requirements, read the detail page, and let the LLM fill those two
    fields in from the full text. Persists to career_jobs.

    Runs synchronously (blocking caller) like rate_vacancies — the UI
    wraps it in asyncio.to_thread.
    """
    if not limit:
        limit = 10
    limit = min(limit, 20)

    with _lock, _conn() as c:
        q = ("SELECT id, url FROM career_jobs WHERE account_id=? "
             "AND (responsibilities IS NULL OR responsibilities='') "
             "AND url IS NOT NULL AND url!=''")
        args = [account_id]
        if resume_id:
            q += " AND resume_id=?"
            args.append(resume_id)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        cur = c.execute(q, tuple(args))
        rows = cur.fetchall()

    if not rows:
        return {"ok": True, "enriched": 0,
                "message": "No vacancies left to enrich (all have details)"}

    ai = agent_mod._ai_settings()
    _ENRICH_STATE["running"] = True
    _ENRICH_STATE["cancel"].clear()
    enriched = 0
    sb = None
    try:
        sb = agent_mod.SessionBrowser(account_id)
        for row in rows:
            if _ENRICH_STATE["cancel"].is_set():
                break
            job_id, url = row[0], row[1]
            if not url:
                continue
            nav = sb.skill("navigate", {"url": url, "timeout_ms": 30000})
            if not nav.get("ok"):
                continue
            raw = sb.skill("read_page", {"url": url, "timeout_ms": 30000,
                                         "text_cap": 12000})
            body = raw.get("text") or ""
            if len(body) < 200:
                continue

            prompt = (
                "You are an expert resume analyst. Read the full vacancy "
                "page text below and extract TWO lists:\n"
                "1. responsibilities — what the candidate would DO on this "
                "job (2-5 bullet points, each max 80 chars, concise, no fluff)\n"
                "2. requirements — what the candidate must have / be able "
                "to do (2-5 bullet points, each max 80 chars, including "
                "hard skills, soft skills, language, experience level)\n"
                "Use the EXACT wording from the vacancy where possible. "
                "If a section is not present, use an empty list [].\n\n"
                "VACANCY TEXT:\n" + body[:8000] + "\n\n"
                "Reply with ONLY a JSON object:\n"
                '{"responsibilities": ["...", "..."], '
                '"requirements": ["...", "..."]}'
            )
            reply = agent_mod._llm_call(
                ai, [{"role": "user", "content": prompt}],
                max_tokens=600, temperature=0.0,
            )
            text = (reply.get("content") or "").strip()
            if text.startswith("```"):
                text = text.split("```")[1]
                if text.startswith("json"):
                    text = text[4:]
            try:
                parsed = json.loads(text)
                resp_lines = parsed.get("responsibilities") or []
                req_lines = parsed.get("requirements") or []
                resp_str = "\n".join(
                    str(x).strip()[:100] for x in resp_lines
                    if str(x).strip())[:800]
                req_str = "\n".join(
                    str(x).strip()[:100] for x in req_lines
                    if str(x).strip())[:800]
                if resp_str or req_str:
                    with _lock, _conn() as c:
                        c.execute(
                            "UPDATE career_jobs SET responsibilities=?, "
                            "requirements=? WHERE id=?",
                            (resp_str, req_str, job_id))
                    enriched += 1
            except Exception:
                continue
    finally:
        if sb:
            sb.close()
        _ENRICH_STATE["running"] = False

    if _ENRICH_STATE["cancel"].is_set():
        return {"ok": True, "enriched": enriched, "cancelled": True}
    return {"ok": True, "enriched": enriched}


def cancel_enrich() -> bool:
    if _ENRICH_STATE["running"]:
        _ENRICH_STATE["cancel"].set()
        return True
    return False


def enrich_status() -> dict:
    return {"running": _ENRICH_STATE["running"]}


def generate_cover_letter(account_id: int, resume_id: Optional[int],
                         job: dict) -> str:
    """Generate a tailored cover letter from the vacancy + resume context.

    `job` should contain at least: title, company, location, salary, snippet,
    responsibilities, requirements, url.
    """
    import resume as _r
    ai = agent_mod._ai_settings()
    if resume_id:
        rctx = _r.resume_context_resume(account_id, resume_id)
    else:
        rctx = _r.resume_context(account_id)
    if not rctx:
        raise RuntimeError("No resume context for this account")

    job_desc = (
        f"Title: {job.get('title','')}\n"
        f"Company: {job.get('company','')}\n"
        f"Location: {job.get('location','')}\n"
        f"Salary: {job.get('salary','')}\n"
        f"Snippet: {job.get('snippet','')}\n"
        f"Responsibilities:\n{job.get('responsibilities','')}\n"
        f"Requirements:\n{job.get('requirements','')}\n"
        f"URL: {job.get('url','')}\n"
    )

    prompt = (
        "You are a professional application writer. Given a vacancy and the "
        "candidate's resume, draft a SHORT, PERSONALIZED cover letter (max ~250 words) "
        "in the SAME LANGUAGE the resume is written in. "
        "Rules:\n"
        "- Address it to the company/hiring team (not 'Dear Sir/Madam').\n"
        "- Open with the specific role and 1 sentence on why it fits.\n"
        "- Middle: 2-3 concrete examples from the resume that match the vacancy "
        "requirements / responsibilities. Cite actual skills, numbers, projects.\n"
        "- Close: 1 sentence on availability + thanks. No cliches, no fluff.\n"
        "- If the resume is in Russian, the letter must be in Russian; "
        "if in English, in English.\n\n"
        "VACANCY:\n" + job_desc + "\n\n"
        "CANDIDATE RESUME:\n" + rctx[:3000] + "\n\n"
        "Write ONLY the cover letter text, no preamble, no quotes."
    )
    reply = agent_mod._llm_call(
        ai, [{"role": "user", "content": prompt}],
        max_tokens=600, temperature=0.3,
    )
    return (reply.get("content") or "").strip()


# ── Apply (real application to the vacancy via the session browser) ──

_APPLY_STATE: dict = {"running": False, "cancel": threading.Event()}


def apply_to_vacancy(account_id: int, job: dict,
                     resume_id: Optional[int] = None,
                     with_cover: bool = True,
                     cover_text: Optional[str] = None) -> dict:
    """Apply to a vacancy using the account's cookies.

    The flow is generic (no site-specific selectors) and driven by
    accessible text/roles in Russian and English:

      1. Open the vacancy page.
      2. Locate the apply control. If it is a link with a real href, navigate
         to it; otherwise click it (modal / inline form).
      3. If a cover letter was requested, let the LLM draft it.
      4. On the application form: fill a visible textarea (opening an
         "add cover letter" affordance first when needed).
      5. Click the primary submit control.
      6. Verify the submission (confirmation text, submit control gone, or
         URL change). A human-verification / CAPTCHA prompt is reported in
         the result but never aborts the attempt.

    Returns {ok, applied: bool, verified: bool, message}.
    """
    url = (job.get("url") or "").strip()
    if not url:
        return {"ok": False, "error": "job has no URL"}

    if with_cover and not cover_text:
        cover_text = generate_cover_letter(account_id, resume_id, job)

    _APPLY_STATE["running"] = True
    _APPLY_STATE["cancel"].clear()
    sb = None
    try:
        sb = agent_mod.SessionBrowser(account_id)
        page = sb.page

        # 1) Open the vacancy page.
        nav = sb.skill("navigate", {"url": url, "timeout_ms": 40000})
        _log_line(f"[apply] navigate {url}: ok={nav.get('ok')} landed={nav.get('url')} err={nav.get('error')}")
        if not nav.get("ok"):
            return {"ok": False, "error": f"navigate failed: {nav.get('error')}"}
        time.sleep(1)

        # 2) Find the apply action. Match accessible text (RU + EN), ignore
        #    navigation/chrome, and prefer elements in the main content area.
        action = page.evaluate(
            r"""
            () => {
                const APPLY_RX = /(откликнуться|подать\s+заявку|подать\s+отклик|отправить\s+резюме|apply(?:\s+now)?|easy\s+apply|apply\s+to\s+(?:this\s+)?job|respond(?:\s+to\s+(?:this\s+)?job)?|submit\s+(?:an?\s+)?application|i'?m\s+interested)/i;
                const NEG_RX = /(отменить|cancel|войти|вход|log\s*in|sign\s*in|register|регистрац|сохранить|save)/i;
                const els = Array.from(document.querySelectorAll('a, button, [role="button"], input[type="submit"], input[type="button"]'));
                let best = null;
                for (const el of els) {
                    if (el.closest('nav, aside, header, footer')) continue;
                    if (el.closest('[class*="chat"], [class*="messenger"], [class*="support"]')) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    const st = window.getComputedStyle(el);
                    if (st.visibility === 'hidden' || st.display === 'none') continue;
                    const text = ((el.innerText || el.value || el.getAttribute('aria-label') || '') + '').trim();
                    if (!text || text.length > 80) continue;
                    if (!APPLY_RX.test(text) || NEG_RX.test(text)) continue;
                    const rawHref = el.tagName === 'A' ? (el.getAttribute('href') || '') : '';
                    const abs = el.tagName === 'A' ? (el.href || '') : '';
                    const hasRealHref = !!abs && !/^(javascript:|#)/i.test(rawHref) && !/login|signin|sign-in/i.test(abs);
                    let score = 0;
                    if (el.closest('main, [role="main"]')) score += 3;
                    if (el.closest('form')) score += 1;
                    if (hasRealHref) score += 2;
                    if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button' || el.tagName === 'INPUT') score += 1;
                    if (el.closest('[class*="vacanc"], [class*="job"], [class*="position"], [class*="apply"], [class*="response"]')) score += 1;
                    if (!best || score > best.score) best = {el, score, text, abs, hasRealHref, tag: el.tagName};
                }
                if (!best) return {kind: 'none'};
                if (best.hasRealHref) return {kind: 'href', href: best.abs, text: best.text};
                best.el.scrollIntoView({block: 'center'});
                best.el.click();
                return {kind: 'clicked', text: best.text};
            }
            """
        )
        _log_line(f"[apply] apply action: {action!r}")
        if not action or action.get("kind") == "none":
            return {"ok": True, "applied": False,
                    "message": "No apply action found on the vacancy page. The "
                               "vacancy may already have an application, or the "
                               "apply control uses unusual wording. Open it in "
                               "the browser to check manually."}

        if action.get("kind") == "href":
            form_url = action["href"]
            nav2 = sb.skill("navigate", {"url": form_url, "timeout_ms": 40000})
            _log_line(f"[apply] navigate apply form: ok={nav2.get('ok')} landed={nav2.get('url')} err={nav2.get('error')}")
            if not nav2.get("ok"):
                return {"ok": False, "error": f"navigate to apply form failed: {nav2.get('error')}"}
        else:
            # The control opened a modal / inline form — let it settle.
            time.sleep(2.5)
        time.sleep(1.5)

        # 3) Dismiss a consent/cookie banner if it blocks the form.
        try:
            dismissed = page.evaluate(
                r"""
                () => {
                    const RX = /^(понятно|принять|принять все|согласен|хорошо|ok|got it|accept|accept all|i agree|agree)$/i;
                    const btns = Array.from(document.querySelectorAll('button, [role="button"], a'));
                    for (const b of btns) {
                        const r = b.getBoundingClientRect();
                        if (r.width <= 0 || r.height <= 0) continue;
                        const t = ((b.innerText || b.textContent || '') + '').trim();
                        if (!RX.test(t)) continue;
                        if (!b.closest('[class*="cookie"], [id*="cookie"], [class*="consent"]')) continue;
                        b.click();
                        return t;
                    }
                    return '';
                }
                """
            )
            if dismissed:
                _log_line(f"[apply] dismissed consent banner: {dismissed!r}")
                time.sleep(1)
        except Exception as e:
            _log_line(f"[apply] consent dismiss failed: {e}")

        # 4) Cover letter: fill a visible textarea; if none is shown yet,
        #    click an add/write affordance next to a cover-letter label first.
        cover_filled = False
        if with_cover and cover_text:
            def _fill_visible_textarea() -> bool:
                try:
                    ta = page.locator("textarea:visible, [contenteditable='true']:visible").first
                    ta.fill(cover_text, timeout=5000)
                    return True
                except Exception:
                    return False

            if _fill_visible_textarea():
                cover_filled = True
                _log_line(f"[apply] cover letter filled ({len(cover_text)} chars)")
            else:
                opened = page.evaluate(
                    r"""
                    () => {
                        const LABEL_RX = /(сопроводительн|письм|сообщени|комментар|cover\s*letter|message|letter)/i;
                        const TRIGGER_RX = /^(добавить|написать|прикрепить|add|write|attach|add\s+cover\s+letter|upload)$/i;
                        const rows = Array.from(document.querySelectorAll('div, li, section, form, fieldset')).filter(el => {
                            if (el.closest('nav, aside, header, footer')) return false;
                            const r = el.getBoundingClientRect();
                            if (r.width <= 0 || r.height <= 0) return false;
                            const t = (el.innerText || '').trim();
                            return t.length > 0 && t.length < 400 && LABEL_RX.test(t);
                        }).sort((a, b) => (a.innerText || '').length - (b.innerText || '').length);
                        for (const row of rows) {
                            const trig = Array.from(row.querySelectorAll('a, button, [role="button"], span, div')).find(el => {
                                const r = el.getBoundingClientRect();
                                if (r.width <= 0 || r.height <= 0) return false;
                                const t = ((el.innerText || el.textContent || '') + '').trim();
                                if (!t || t.length > 40 || !TRIGGER_RX.test(t)) return false;
                                // Prefer leaf controls (text may sit in a child).
                                return Array.from(el.children).every(c => ((c.innerText || c.textContent || '').trim().length === 0));
                            });
                            if (trig) {
                                trig.scrollIntoView({block: 'center'});
                                trig.click();
                                return ((trig.innerText || trig.textContent || '') + '').trim();
                            }
                        }
                        // Fallback: any visible add/write control on the page.
                        const any = Array.from(document.querySelectorAll('a, button, [role="button"]')).find(el => {
                            const r = el.getBoundingClientRect();
                            if (r.width <= 0 || r.height <= 0) return false;
                            return TRIGGER_RX.test(((el.innerText || el.textContent || '') + '').trim());
                        });
                        if (any) { any.scrollIntoView({block: 'center'}); any.click(); return 'fallback'; }
                        return '';
                    }
                    """
                )
                _log_line(f"[apply] cover-letter trigger: {opened!r}")
                if opened:
                    time.sleep(2)
                    if _fill_visible_textarea():
                        cover_filled = True
                        _log_line(f"[apply] cover letter filled ({len(cover_text)} chars)")
                    else:
                        _log_line("[apply] cover-letter textarea did not appear after trigger")

        # 5) Click the primary submit control. Prefer real buttons; avoid
        #    anchors that merely navigate to another response URL.
        submit_res = page.evaluate(
            r"""
            () => {
                const SUBMIT_RX = /(откликнуться|отправить(?:\s+отклик)?|подать(?:\s+заявку)?|apply|submit(?:\s+application)?|send(?:\s+application)?|отправить\s+резюме)/i;
                const NEG_RX = /(отменить|cancel|назад|back|вернуться|сохранить|save|войти|log\s*in|sign\s*in)/i;
                const els = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"], input[type="button"], a'));
                let best = null;
                for (const el of els) {
                    if (el.closest('nav, aside, header, footer')) continue;
                    if (el.closest('[class*="chat"], [class*="messenger"], [class*="support"]')) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    const st = window.getComputedStyle(el);
                    if (st.visibility === 'hidden' || st.display === 'none') continue;
                    const text = ((el.innerText || el.value || el.getAttribute('aria-label') || '') + '').trim();
                    if (!text || text.length > 80) continue;
                    if (!SUBMIT_RX.test(text) || NEG_RX.test(text)) continue;
                    if (el.tagName === 'A') {
                        const href = el.getAttribute('href') || '';
                        // A real navigation href means "go to the form", not
                        // "submit it" — unless the href itself is submit-like.
                        if (href && !/^(#|javascript:)/i.test(href) && !/submit|send|apply/i.test(href)) continue;
                    }
                    let score = 0;
                    if (el.tagName === 'BUTTON' || el.tagName === 'INPUT' || el.getAttribute('role') === 'button') score += 3;
                    if (el.closest('main, [role="main"], form, [class*="form"], [class*="apply"], [class*="response"]')) score += 1;
                    if (el.disabled) score -= 5;
                    if (!best || score > best.score) best = {el, score, text, tag: el.tagName};
                }
                if (!best) return 'not-found';
                best.el.scrollIntoView({block: 'center'});
                best.el.click();
                return 'clicked: ' + best.tag + ' "' + best.text + '"';
            }
            """
        )
        _log_line(f"[apply] submit: {submit_res!r}")
        if submit_res == "not-found":
            return {"ok": True, "applied": False, "verified": False,
                    "message": "The application form was opened but no submit "
                               "control was found. Check the vacancy in the browser."}
        # Give the site time to process the submission.
        time.sleep(6)

        # 6) Detect a human-verification / CAPTCHA prompt. This is logged and
        #    reported for diagnostics but never aborts the attempt.
        captcha_visible = False
        try:
            captcha_visible = bool(page.evaluate(
                r"""
                () => {
                    const TXT_RX = /(капч|captcha|подтвердите,?\s+что\s+вы\s+не\s+робот|я\s+не\s+робот|verify\s+(?:that\s+)?you\s+are\s+(?:a\s+)?human|not\s+a\s+robot|are\s+you\s+human|security\s+check)/i;
                    for (const f of Array.from(document.querySelectorAll('iframe'))) {
                        const src = (f.src || '') + ' ' + (f.title || '');
                        if (/captcha|recaptcha|hcaptcha|turnstile|challenges/i.test(src)) {
                            const r = f.getBoundingClientRect();
                            if (r.width > 0 && r.height > 0) return true;
                        }
                    }
                    const nodes = Array.from(document.querySelectorAll('div, section, form, [role="dialog"], dialog, p, span, h1, h2, h3'));
                    for (const el of nodes) {
                        const r = el.getBoundingClientRect();
                        if (r.width <= 0 || r.height <= 0) continue;
                        const st = window.getComputedStyle(el);
                        if (st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0') continue;
                        const t = (el.innerText || '').trim();
                        if (!t || t.length > 300) continue;
                        // Only compact subtrees — the phrase appearing somewhere
                        // deep inside a huge container is not a prompt.
                        if (TXT_RX.test(t) && el.querySelectorAll('*').length < 120) return true;
                    }
                    return false;
                }
                """
            ))
        except Exception as e:
            _log_line(f"[apply] captcha detection failed: {e}")
        _log_line(f"[apply] captcha/verification prompt present: {captcha_visible!r}")

        # 7) Verify submission: confirmation text, submit control gone, or
        #    navigation away from the form.
        verified = False
        evidence = ""
        try:
            after = page.evaluate(
                r"""
                () => {
                    const text = (document.body.innerText || '').slice(0, 6000);
                    const SUBMIT_RX = /(откликнуться|отправить(?:\s+отклик)?|подать(?:\s+заявку)?|apply|submit(?:\s+application)?|send(?:\s+application)?)$/i;
                    const btns = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"]'))
                        .filter(el => el.offsetParent !== null)
                        .map(el => ((el.innerText || el.value || el.textContent || '') + '').trim())
                        .filter(t => t && t.length < 60);
                    const hasSubmit = btns.some(t => SUBMIT_RX.test(t));
                    return {url: location.href, hasSubmit, text};
                }
                """
            )
            _log_line(f"[apply] post-submit: url={after.get('url')!r} hasSubmit={after.get('hasSubmit')!r}")
            t = after.get("text") or ""
            m = re.search(
                r"(отклик\s+отправлен|вы\s+откликнулись|ваш\s+отклик|спасибо\s+за\s+отклик|"
                r"резюме\s+отправлено|заявка\s+отправлена|"
                r"application\s+(?:was\s+|has\s+been\s+)?(?:sent|submitted)|"
                r"successfully\s+applied|thank\s+you\s+for\s+(?:your\s+)?application|"
                r"already\s+applied|вы\s+уже\s+откликнулись|отправить\s+ещё\s+один)",
                t, re.IGNORECASE,
            )
            if m:
                verified = True
                evidence = f"confirmation text: {m.group(0)!r}"
            elif not after.get("hasSubmit"):
                verified = True
                evidence = "submit control is no longer present"
        except Exception as e:
            _log_line(f"[apply] verify step failed: {e}")

        letter_note = " Cover letter filled." if cover_filled else ""
        if verified:
            return {"ok": True, "applied": True, "verified": True,
                    "cover_letter_filled": cover_filled,
                    "message": f"Application submitted ({evidence}).{letter_note}"}

        captcha_note = ""
        if captcha_visible:
            captcha_note = (" A human-verification prompt was present on the page; "
                            "if the application did not go through, finish it in "
                            "the browser.")
        return {"ok": True, "applied": True, "verified": False,
                "cover_letter_filled": cover_filled,
                "captcha_prompt": captcha_visible,
                "message": "Application form submitted." + letter_note +
                           " Confirmation was not auto-detected — open the "
                           "vacancy in the browser to double-check." + captcha_note}
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        if sb:
            sb.close()
        _APPLY_STATE["running"] = False


def cancel_apply() -> bool:
    if _APPLY_STATE["running"]:
        _APPLY_STATE["cancel"].set()
        return True
    return False


def apply_status() -> dict:
    return {"running": _APPLY_STATE["running"]}
