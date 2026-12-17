"""
Search Work — Agent system
Orchestrator LLM loop + Playwright skill executors (session browser).
"""
from __future__ import annotations

import json
import threading
from typing import Any, Callable, Optional

import httpx
from urllib.parse import urlparse as _urlparse

import vault as vault_mod
import workbench as wb

# ── AI settings (shared with main.py) ───────────────────────────
EventFn = Callable[[dict], None]


def _ai_settings() -> dict:
    # Lazy import to avoid circular import at module load
    import main as _main
    cfg = _main._merge_config(_main.load_config())
    return cfg.get("ai", {})


def _ai_settings_for_site(site_id: int) -> dict:
    """Return AI settings for a specific site, falling back to global.

    Checks ai.site_overrides[str(site_id)] first; any empty field falls
    back to the global ai.base_url / api_key / model.
    """
    global_ai = _ai_settings()
    import main as _main
    cfg = _main._merge_config(_main.load_config())
    overrides = cfg.get("ai", {}).get("site_overrides", {})
    site_ai = overrides.get(str(site_id), {})
    merged = {
        "base_url": site_ai.get("base_url") or global_ai.get("base_url", ""),
        "api_key": site_ai.get("api_key") or global_ai.get("api_key", ""),
        "model": site_ai.get("model") or global_ai.get("model", ""),
    }
    return merged


def _slug(name: str) -> str:
    s = "".join(ch if ch.isalnum() or ch in " _-" else "" for ch in name).strip()
    s = s.replace(" ", "_")
    return s or "x"


# ── Playwright session browser ──────────────────────────────────

class SessionBrowser:
    """One headless Chromium + context + page, cookies injected from account."""

    def __init__(self, account_id: int):
        self.account_id = account_id
        self.pw = None
        self.browser = None
        self.context = None
        self.page = None
        self._launch()

    def _launch(self):
        from playwright.sync_api import sync_playwright
        acc = vault_mod.get_account_full(self.account_id)
        if not acc:
            raise RuntimeError(f"account {self.account_id} not found")
        cookies = []
        if acc.get("cookie_json"):
            try:
                cookies = json.loads(acc["cookie_json"])
            except Exception:
                cookies = []
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(
            headless=True,
            # Generic anti-automation-detection hygiene (no site-specific
            # tricks): avoid the AutomationControlled flag that sites use
            # to distinguish headless browsers.
            args=["--disable-blink-features=AutomationControlled"],
        )
        chrome_ver = (self.browser.version or "").split(" ")[0] or "151.0.0.0"
        self.context = self.browser.new_context(
            # Keep the UA in sync with the bundled Chromium (a stale or
            # "HeadlessChrome" UA is an obvious bot signal).
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        f"Chrome/{chrome_ver} Safari/537.36"),
            locale="ru-RU",
            viewport={"width": 1366, "height": 900},
            device_scale_factor=1,
        )
        try:
            self.context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', "
                "{ get: () => undefined });"
            )
        except Exception:
            pass
        if cookies:
            self.context.add_cookies(cookies)
        self.page = self.context.new_page()

    def close(self):
        try:
            if self.page:
                self.page.close()
        except Exception:
            pass
        try:
            if self.context:
                self.context.close()
        except Exception:
            pass
        try:
            if self.browser:
                self.browser.close()
        except Exception:
            pass
        try:
            if self.pw:
                self.pw.stop()
        except Exception:
            pass
        self.page = self.context = self.browser = self.pw = None

    # ── Flexible click: understands Playwright-locator selectors ──
    def _click_flexible(self, selector: str, timeout_ms: int = 10000):
        """Click a button by CSS, text=, or Playwright-locator syntax
        (e.g. `button:has-text("Apply")`, `text=Откликнуться`, role-based).
        Tries the selector verbatim first, then common text fallbacks.
        """
        sel = (selector or "").strip()
        if not sel:
            raise RuntimeError("empty selector")

        def _try(fn, label):
            try:
                fn()
                return True
            except Exception:
                return False

        # 1) Verbatim — handles `text=…` / `:has-text(…)` via Playwright engine
        if _try(lambda: self.page.locator(sel).click(timeout=timeout_ms), "locator"):
            return
        # 2) If the selector is a raw CSS pseudo `:has-text("X")`, extract X
        #    and click by exact/contains text.
        import re
        m = re.search(r':has-text\((["\'])(.*?)\1\)', sel)
        if m:
            phrase = m.group(2)
            if _try(lambda: self.page.get_by_text(phrase, exact=True).click(timeout=timeout_ms), "exact-text"):
                return
            if _try(lambda: self.page.get_by_text(phrase).first.click(timeout=timeout_ms), "text-first"):
                return
        # 3) Common apply-button text fallbacks (generic, not site-specific).
        for phrase in ("Apply", "Apply Now", "Apply to job", "Откликнуться",
                        "Откликнуться на вакансию", "Отправить отклик",
                        "Submit application"):
            if _try(lambda p=phrase: self.page.get_by_text(p).first.click(timeout=5000), "fallback-" + phrase):
                return
        # 4) Last resort: any visible primary button.
        if _try(lambda: self.page.locator(
                    "button, a[role='button'], input[type='submit']").first.click(timeout=5000),
                "any-button"):
            return
        raise RuntimeError(f"could not click {sel!r} (no matching element)")

    # Skill executors (each uses self.page)
    def skill(self, kind: str, args: dict) -> dict:
        url = args.get("url") or "about:blank"
        selector = args.get("selector") or ""
        value = args.get("value") or ""
        timeout_ms = int(args.get("timeout_ms") or 30000)
        text_cap = int(args.get("text_cap") or 4000)
        # If the target URL is already the current page (modulo normalization),
        # skip re-navigation (avoids triggering anti-bot / SSL re-handshake).
        def _norm(u):
            p = _urlparse(u)
            return p.netloc.lower().rstrip(".") + p.path.rstrip("/")
        already_there = _norm(self.page.url) == _norm(url) or (
            url in ("about:blank", "") and self.page.url.startswith("http")
        )
        try:
            if kind == "read_page":
                if not already_there:
                    self.page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                # Prefer the main content container so we don't capture all the
                # site chrome (nav, cookie banner, side widgets). Fall back to body.
                # hh.ru-specific selectors first (resume pages use .resume / .resume-header
                # / section.resume), then generic.
                text = ""
                for sel in ("main", "[data-role='resume']", "section.resume",
                            ".resume", "article", "#resume", "[role='main']",
                            ".resume-content", "[class*='resume']", "[class*='profil']"):
                    try:
                        t = self.page.inner_text(sel, timeout=2500)
                        if t and len(t) >= len(text):
                            text = t
                    except Exception:
                        continue
                if len(text) < 40:
                    text = self.page.inner_text("body") or ""
                # Strip hh.ru UI noise: cookie banner, nav labels, sidebar widgets
                # that leak into the profile page.
                import re as _re
                noise_patterns = [
                    r'Чтобы сайт был удобнее.*?Понятно\s*',
                    r'^Чаты\s*Резюме и профиль\s*',
                    r'Подобрали для вас\s*\d+\s*подходящ(их|их|их)\s*ваканси[йё]\s*',
                    r'^Видим(ым)? в поиске\s*',
                    r'^Фото\s*О себе\s*',
                    r'^Последн(ее|ий)\s*[\d:]+\s*Поднять в поиске\s*',
                    r'^Статистика за неделю.*$',
                    r'^Показывать навыки.*?Поддержка навыков\s*',
                ]
                for pat in noise_patterns:
                    text = _re.sub(pat, '', text, flags=_re.MULTILINE | _re.DOTALL)
                # Collapse 3+ newlines into 2
                text = _re.sub(r'\n{3,}', '\n\n', text).strip()
                text = text[:text_cap]
                return {"ok": True, "title": self.page.title(), "url": self.page.url,
                        "text": text}
            if kind == "screenshot":
                if not already_there:
                    self.page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                b64 = self.page.screenshot(type="png", full_page=False)
                import base64
                data = base64.b64encode(b64).decode("ascii")[:200000]
                return {"ok": True, "url": self.page.url,
                        "screenshot": f"data:image/png;base64,{data}"}
            if kind == "click":
                if not already_there:
                    self.page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                self._click_flexible(selector, timeout_ms=timeout_ms)
                return {"ok": True, "url": self.page.url, "title": self.page.title()}
            if kind == "fill":
                if not already_there:
                    self.page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                self.page.fill(selector, value, timeout=10000)
                return {"ok": True, "url": self.page.url, "title": self.page.title()}
            if kind == "navigate":
                self.page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                return {"ok": True, "url": self.page.url, "title": self.page.title()}
            if kind == "extract":
                if not already_there:
                    self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
                t = self.page.inner_text(selector, timeout=10000)
                cap = int(args.get("text_cap") or 4000)
                return {"ok": True, "url": self.page.url, "text": (t or "")[:cap]}
            if kind == "list":
                if not already_there:
                    self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
                items = self.page.eval_on_selector_all(
                    "a",
                    "els => els.slice(0, 60).map(e => ({text: e.innerText.trim(), href: e.href}))",
                )
                return {"ok": True, "url": self.page.url, "links": items}
            if kind == "link_map":
                if not already_there:
                    self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
                # Collect all <a> elements and their text + href.
                # Return as a dict: {normalized_text: href}
                links = self.page.evaluate(
                    """() => {
                        const map = {};
                        const as = document.querySelectorAll('a');
                        for (const a of as) {
                            const text = (a.innerText || a.textContent || '').trim();
                            const href = a.href || '';
                            if (text && href && !href.startsWith('#') && !href.startsWith('javascript:') && href.length > 10) {
                                const key = text.toLowerCase().replace(/\\s+/g, ' ');
                                if (!map[key]) map[key] = href;
                            }
                        }
                        return map;
                    }"""
                )
                return {"ok": True, "url": self.page.url, "links": links}
            return {"ok": False, "error": f"unknown skill kind: {kind}"}
        except Exception as e:
            return {"ok": False, "error": str(e)}


# ── LLM call with tools (OpenAI-compatible) ─────────────────────

def _llm_call(ai: dict, messages: list, tools: Optional[list] = None,
              max_tokens: int = 2048,
              rate_limit_retries: int = 20,
              rate_limit_wait_s: float = 5.0,
              temperature: Optional[float] = None) -> dict:
    """Call the LLM. On HTTP 429 (rate limit), retry after `rate_limit_wait_s`
    up to `rate_limit_retries` times before surfacing the error.
    Other non-2xx statuses raise immediately."""
    import time
    base = ai.get("base_url", "").rstrip("/")
    if not base:
        raise RuntimeError("AI base_url not configured")
    headers = {"Content-Type": "application/json"}
    if ai.get("api_key"):
        headers["Authorization"] = f"Bearer {ai['api_key']}"
    body = {
        "model": ai.get("model", "gpt-4o-mini"),
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if temperature is not None:
        body["temperature"] = temperature
    if tools:
        body["tools"] = tools
    last_err: Optional[Exception] = None
    for attempt in range(1, rate_limit_retries + 1):
        try:
            with httpx.Client(timeout=180.0) as c:
                r = c.post(f"{base}/chat/completions", headers=headers, json=body)
                if r.status_code == 429:
                    last_err = RuntimeError(
                        f"429 Too Many Requests (attempt {attempt}/{rate_limit_retries})")
                    if attempt < rate_limit_retries:
                        print(f"[agent] 429, retrying in {rate_limit_wait_s}s "
                              f"(attempt {attempt}/{rate_limit_retries})")
                        time.sleep(rate_limit_wait_s)
                        continue
                    raise last_err
                r.raise_for_status()
                data = r.json()
            return data["choices"][0]["message"]
        except httpx.HTTPStatusError as e:
            # non-429 status (400/401/500...) — surface immediately
            raise
        except httpx.HTTPError as e:
            # network-level error (DNS, connection reset) — propagate
            raise
    # fell through the loop without success
    raise last_err or RuntimeError("LLM call failed after retries")


# ── Parse a JSON tool block from plain text (fallback) ──────────

def _parse_json_tool(text: str) -> Optional[dict]:
    """If the model wrote a JSON tool call in text, extract it.
    Looks for a JSON object with a "tool" or "name" key + "args"/"arguments"."""
    import re
    # try the last JSON object in the text
    for m in reversed(list(re.finditer(r"\{[^{}]*\}", text, re.DOTALL))):
        try:
            obj = json.loads(m.group(0))
        except Exception:
            continue
        if isinstance(obj, dict) and ("tool" in obj or "name" in obj):
            name = obj.get("tool") or obj.get("name")
            args = obj.get("args") or obj.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {"raw": args}
            return {"name": name, "args": args}
    return None


# ── Orchestrator loop ───────────────────────────────────────────

def run_orchestrator(messages: list, account_id: int,
                     on_event: EventFn) -> str:
    """Run the orchestrator LLM loop. Emits events via on_event.
    Returns the final answer text."""
    ai = _ai_settings()
    if not ai.get("base_url"):
        on_event({"type": "error", "message": "AI base_url not configured"})
        return "(AI not configured)"

    # orchestrator system prompt
    orchs = wb.list_items("orchestrators")
    orch_prompt = orchs[0]["body"] if orchs else (
        "You are an orchestrator. You can call agents to do tasks. "
        "Communicate with agents and skills in ENGLISH. "
        "Reply to the user in the user's language. Be concise."
    )

    # agents + skills
    agents = wb.list_items("agents")
    skills = wb.list_items("skills")

    # build tools
    tools: list[dict] = []
    for a in agents:
        tools.append({
            "type": "function",
            "function": {
                "name": f"agent_{_slug(a['name'])}",
                "description": a["body"] or a["name"],
                "parameters": {
                    "type": "object",
                    "properties": {"task": {"type": "string"}},
                    "required": ["task"],
                },
            },
        })
    for s in skills:
        kind = s.get("kind") or "read_page"
        props = {"url": {"type": "string"}}
        if kind in ("click", "fill", "extract"):
            props["selector"] = {"type": "string"}
        if kind == "fill":
            props["value"] = {"type": "string"}
        tools.append({
            "type": "function",
            "function": {
                "name": f"skill_{_slug(s['name'])}",
                "description": s["body"] or s["name"],
                "parameters": {
                    "type": "object",
                    "properties": props,
                    "required": ["url"],
                },
            },
        })

    sys_msg = {"role": "system", "content": orch_prompt}
    full_messages = [sys_msg] + list(messages)

    sb: Optional[SessionBrowser] = None
    try:
        if tools:
            sb = SessionBrowser(account_id)

        for _iter in range(8):
            msg = _llm_call(ai, full_messages, tools=tools or None)
            tool_calls = msg.get("tool_calls")

            if tool_calls:
                for tc in tool_calls:
                    fn = tc.get("function", {})
                    fname = fn.get("name", "")
                    try:
                        fargs = json.loads(fn.get("arguments") or "{}")
                    except Exception:
                        fargs = {}
                    # resolve tool id for the result
                    tool_id = tc.get("id") or f"call_{fname}"
                    result = _exec_tool(
                        fname, fargs, agents, skills, sb, on_event)
                    on_event({"type": "tool_result", "tool": fname,
                              "id": tool_id, "result": result})
                    full_messages.append({
                        "role": "assistant",
                        "content": msg.get("content") or "",
                        "tool_calls": tool_calls,
                    })
                    full_messages.append({
                        "role": "tool",
                        "tool_call_id": tool_id,
                        "content": json.dumps(result, ensure_ascii=False),
                    })
                continue

            # no tool calls — check JSON fallback
            text = msg.get("content") or ""
            parsed = _parse_json_tool(text)
            if parsed:
                fname = parsed["name"]
                fargs = parsed["args"]
                tool_id = "json_fallback"
                result = _exec_tool(fname, fargs, agents, skills, sb, on_event)
                on_event({"type": "tool_result", "tool": fname,
                          "id": tool_id, "result": result})
                full_messages.append({"role": "assistant", "content": text})
                full_messages.append({
                    "role": "tool", "tool_call_id": tool_id,
                    "content": json.dumps(result, ensure_ascii=False),
                })
                continue

            # final answer
            on_event({"type": "final", "text": text})
            return text

        on_event({"type": "error", "message": "orchestrator loop cap (8)"})
        return "(loop cap reached)"
    finally:
        if sb:
            sb.close()


def run_single(kind: str, item_id: int, account_id: int,
                task: str = "", url: str = "", selector: str = "",
                value: str = "") -> dict:
    """Manually run one agent or one skill (no orchestrator loop).

    - kind='skills': execute the skill's Playwright action directly.
    - kind='agents': run a single-turn sub-LLM with skills as tools.
    - kind='orchestrators': not runnable standalone (needs messages); returns error.

    Returns {ok, result, error?}.
    """
    ai = _ai_settings()
    events: list[dict] = []

    def on_event(ev: dict):
        events.append(ev)

    sb: Optional[SessionBrowser] = None
    try:
        if kind == "skills":
            items = wb.list_items("skills", include_hidden=True)
            item = next((i for i in items if i["id"] == item_id), None)
            if item is None:
                return {"ok": False, "error": f"skill {item_id} not found"}
            sb = SessionBrowser(account_id)
            res = sb.skill(item.get("kind") or "read_page",
                           {"url": url, "selector": selector, "value": value})
            return {"ok": res.get("ok", False), "result": res,
                    "events": events}

        if kind == "agents":
            items = wb.list_items("agents", include_hidden=True)
            agent = next((i for i in items if i["id"] == item_id), None)
            if agent is None:
                return {"ok": False, "error": f"agent {item_id} not found"}
            skills = wb.list_items("skills")
            sub_tools: list[dict] = []
            for s in skills:
                s_kind = s.get("kind") or "read_page"
                props = {"url": {"type": "string"}}
                if s_kind in ("click", "fill", "extract"):
                    props["selector"] = {"type": "string"}
                if s_kind == "fill":
                    props["value"] = {"type": "string"}
                sub_tools.append({
                    "type": "function",
                    "function": {
                        "name": f"skill_{_slug(s['name'])}",
                        "description": s["body"] or s["name"],
                        "parameters": {
                            "type": "object",
                            "properties": props,
                            "required": ["url"],
                        },
                    },
                })
            sb = SessionBrowser(account_id)
            sub_messages = [
                {"role": "system", "content": (
                    agent.get("system_prompt") or
                    "You are an agent. Use the available skills to accomplish "
                    "the task. Communicate in ENGLISH. Be concise.")},
                {"role": "user", "content": task or "Do your task."},
            ]
            on_event({"type": "agent_call", "agent": agent["name"], "task": task})
            for _ in range(5):
                msg = _llm_call(ai, sub_messages, tools=sub_tools or None,
                                 max_tokens=1024)
                tcs = msg.get("tool_calls")
                if tcs:
                    for tc in tcs:
                        fn = tc.get("function", {})
                        fname = fn.get("name", "")
                        try:
                            fargs = json.loads(fn.get("arguments") or "{}")
                        except Exception:
                            fargs = {}
                        result = _exec_tool(fname, fargs,
                                            [agent], skills, sb, on_event)
                        sub_messages.append({
                            "role": "assistant",
                            "content": msg.get("content") or "",
                            "tool_calls": tcs,
                        })
                        sub_messages.append({
                            "role": "tool",
                            "tool_call_id": tc.get("id") or f"call_{fname}",
                            "content": json.dumps(result, ensure_ascii=False),
                        })
                    continue
                text = msg.get("content") or ""
                on_event({"type": "agent_result", "agent": agent["name"],
                          "text": text})
                return {"ok": True, "result": {"text": text}, "events": events}
            return {"ok": False, "error": "agent loop cap (5)", "events": events}

        return {"ok": False,
                "error": "orchestrators cannot be run standalone"}
    except Exception as e:
        return {"ok": False, "error": str(e), "events": events}
    finally:
        if sb:
            sb.close()


def _exec_tool(fname: str, args: dict, agents: list, skills: list,
                sb: Optional[SessionBrowser], on_event: EventFn) -> dict:
    """Execute one tool (agent_* or skill_*). Returns the result dict."""
    if sb is None:
        return {"ok": False, "error": "no browser session"}
    # agent tool → run a sub-agent LLM loop with skills as tools
    if fname.startswith("agent_"):
        slug = fname[len("agent_"):]
        agent = next((a for a in agents if _slug(a["name"]) == slug), None)
        if agent is None:
            return {"ok": False, "error": f"agent {slug} not found"}
        task = args.get("task", "")
        on_event({"type": "agent_call", "agent": agent["name"], "task": task})
        sub_messages = [
            {"role": "system", "content": (
                agent.get("system_prompt") or
                "You are an agent. Use the available skills to accomplish "
                "the task. Communicate in ENGLISH. Be concise.")},
            {"role": "user", "content": task},
        ]
        # sub-agent tools = all skills
        sub_tools: list[dict] = []
        for s in skills:
            kind = s.get("kind") or "read_page"
            props = {"url": {"type": "string"}}
            if kind in ("click", "fill", "extract"):
                props["selector"] = {"type": "string"}
            if kind == "fill":
                props["value"] = {"type": "string"}
            sub_tools.append({
                "type": "function",
                "function": {
                    "name": f"skill_{_slug(s['name'])}",
                    "description": s["body"] or s["name"],
                    "parameters": {"type": "object", "properties": props,
                                   "required": ["url"]},
                },
            })
        ai = _ai_settings()
        sub_final = ""
        for _sub in range(5):
            smsg = _llm_call(ai, sub_messages, tools=sub_tools or None,
                              max_tokens=1024)
            if smsg.get("tool_calls"):
                for tc in smsg["tool_calls"]:
                    fn = tc.get("function", {})
                    sname = fn.get("name", "")
                    try:
                        sargs = json.loads(fn.get("arguments") or "{}")
                    except Exception:
                        sargs = {}
                    sresult = _exec_skill(sname, sargs, skills, sb, on_event,
                                           agent["name"])
                    on_event({"type": "tool_result", "tool": sname,
                              "id": "sub", "result": sresult})
                    sub_messages.append({
                        "role": "assistant", "content": smsg.get("content") or "",
                        "tool_calls": smsg["tool_calls"],
                    })
                    sub_messages.append({
                        "role": "tool", "tool_call_id": "sub",
                        "content": json.dumps(sresult, ensure_ascii=False),
                    })
                continue
            sub_final = smsg.get("content") or ""
            break
        on_event({"type": "agent_result", "agent": agent["name"],
                  "summary": sub_final[:600]})
        return {"ok": True, "agent": agent["name"], "result": sub_final}

    # direct skill tool
    return _exec_skill(fname, args, skills, sb, on_event, agent_name="(orchestrator)")


def _exec_skill(fname: str, args: dict, skills: list,
                 sb: SessionBrowser, on_event: EventFn,
                 agent_name: str) -> dict:
    if not fname.startswith("skill_"):
        return {"ok": False, "error": f"not a skill tool: {fname}"}
    slug = fname[len("skill_"):]
    skill = next((s for s in skills if _slug(s["name"]) == slug), None)
    if skill is None:
        # maybe it's a skill_ without a stored name; try kind mapping
        kind = slug
    else:
        kind = skill.get("kind") or "read_page"
    on_event({"type": "skill_call", "agent": agent_name, "skill": slug,
              "kind": kind, "args": args})
    res = sb.skill(kind, args)
    # summarize for events
    if res.get("ok"):
        summary = res.get("title") or res.get("text", "")[:200]
    else:
        summary = res.get("error", "")
    on_event({"type": "skill_result", "agent": agent_name, "skill": slug,
              "summary": summary[:300]})
    return res
