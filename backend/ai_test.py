"""
Search Work — Resume AI test (interview-style questionnaire).

The LLM drives a multi-turn interview:
- mode sets a question budget (compressed 10-20 / standard 20-40 / deep 40-80)
- the model starts with general questions and drifts into specialized ones
- it decides on its own when it has enough and returns a JSON draft resume

State machine (in-memory, per-test):
    pending -> asking -> finished
    a test is a small dict held in a module-level dict, keyed by test_id.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Optional

import httpx

import resume as _resume_mod

MODES = {
    "compressed": {"label": "Compressed", "min": 10, "max": 20},
    "standard": {"label": "Standard", "min": 20, "max": 40},
    "deep": {"label": "Deep", "min": 40, "max": 80},
}

# in-memory test sessions
_TESTS: dict[str, dict] = {}

# URLs the user mentioned across answers (accumulated, fetched lazily)
_URL_PATTERN = re.compile(r"https?://[^\s'\"<>)\]]+", re.IGNORECASE)


def _extract_urls(text: str) -> list[str]:
    return _URL_PATTERN.findall(text or "")


def _ai_settings() -> dict:
    import main as _main
    return _main._merge_config(_main.load_config()).get("ai", {})


def _llm_call(messages: list, max_tokens: int = 1024, temperature: float = 0.2) -> str:
    ai = _ai_settings()
    base = (ai.get("base_url") or "").rstrip("/")
    model = ai.get("model") or ""
    api_key = ai.get("api_key") or ""
    if not base or not model:
        raise RuntimeError("AI not configured — set Base URL and Model in Settings → AI Settings")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {"model": model, "messages": messages, "max_tokens": max_tokens,
               "temperature": temperature}
    last_err = None
    rate_limit_hits = 0
    for attempt in range(8):
        try:
            with httpx.Client(timeout=60) as client:
                r = client.post(f"{base}/chat/completions", headers=headers, json=payload)
            if r.status_code == 429:
                rate_limit_hits += 1
                if rate_limit_hits >= 3:
                    raise RuntimeError("LLM rate-limited (429) — wait a minute and retry, or check your API key/quota")
                wait = int(r.headers.get("Retry-After") or 0) or (2 * (attempt + 1))
                print(f"[ai-test] 429, waiting {wait}s (attempt {attempt+1}/8)")
                time.sleep(wait)
                last_err = "429 rate-limited"
                continue
            r.raise_for_status()
            data = r.json()
            text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip()
            if text.startswith("```"):
                text = text.split("```")[1]
                if text.startswith("json"):
                    text = text[4:]
            return text.strip()
        except httpx.TimeoutException:
            last_err = "timeout"
            if attempt < 7:
                time.sleep(2)
                continue
        except RuntimeError:
            raise
        except Exception as e:
            last_err = str(e)
            if attempt < 7:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"LLM call failed: {last_err}")


def _system_prompt(mode: str, q_min: int, q_max: int,
                   chat_lang: str = "auto", resume_lang: str = "EN") -> str:
    lang_rule = ""
    if chat_lang and chat_lang != "auto":
        lang_rule = f"\n- Ask questions in {chat_lang.upper()}."
    draft_lang = (resume_lang or "EN").upper()
    return f"""You are a resume interview agent. Conduct an adaptive interview to build a resume.

Rules:
- Start with basic facts: name, target role, desired salary/range, location,
  contact info (phone, email, Telegram), availability and notice period.
- Then move to work experience (company, period, duties, achievements),
  education, hard/soft skills, languages, certifications, projects.
- If something is missing from the answers, ask for it explicitly before ending.
- You control the pacing: decide how many questions to ask in total, within the
  budget of {q_min} to {q_max}.{lang_rule}
- When the user mentions links (GitHub, portfolio, personal site, project pages),
  their contents will be attached to the conversation as "[Fetched page ...]" blocks.
  Use that fetched material to ground the resume instead of asking the user to
  re-describe what the page contains.
- The draft resume "title" and "content" MUST be written in {draft_lang}.
- The "content" field MUST be Markdown with these sections (omit empty ones):
  ## Title
  (one-line target role / desired position)
  ## Summary
  (2–3 sentence self-description: role, years, key strength)
  ## Experience
  - **Company / role** (period) — duties and achievements
  ## Skills
  - skill list, grouped by area if obvious
  ## Education
  - institution, degree, period
  ## Languages / Other
  - languages, certs, links, availability, notice period
- Each turn, reply with ONLY a JSON object, no prose:
  {{"question": "<next question for the user>", "done": false}}
  when you have enough to draft a resume, reply:
  {{"question": null, "done": true, "draft": {{"title": "...", "content": "..."}}}}
  "content" is the full resume text in the Markdown format above."""


def _start_test(account_id: int, mode: str,
                chat_lang: str = "auto", resume_lang: str = "EN",
                initial_context: str = "") -> dict:
    if mode not in MODES:
        raise ValueError(f"unknown mode: {mode}")
    m = MODES[mode]
    test_id = uuid.uuid4().hex[:12]
    state = {
        "test_id": test_id,
        "account_id": account_id,
        "mode": mode,
        "chat_lang": chat_lang,
        "resume_lang": resume_lang,
        "questions": 0,
        "max_q": m["max"],
        "status": "asking",
        "history": [],  # [{role, content}]
        "draft": None,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    _TESTS[test_id] = state

    # Kick off the first question
    sys_prompt = _system_prompt(mode, m["min"], m["max"], chat_lang, resume_lang)
    user_line = "Start the interview. Ask the first question."
    if initial_context:
        user_line = f"[Context provided by the user before the interview]\n{initial_context}\n\n{user_line}"
    msgs = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_line},
    ]
    raw = _llm_call(msgs, max_tokens=500, temperature=0.3)
    try:
        obj = json.loads(raw)
    except Exception:
        obj = {"question": raw, "done": False}
    question = obj.get("question") or "Tell me about yourself."
    state["history"].append({"role": "user", "content": "(start)"})
    state["history"].append({"role": "assistant", "content": question})
    state["questions"] = 1
    return {
        "ok": True,
        "test_id": test_id,
        "question": question,
        "question_num": state["questions"],
        "max_q": m["max"],
        "done": False,
    }


def _step_test(test_id: str, answer: str) -> dict:
    st = _TESTS.get(test_id)
    if st is None:
        raise ValueError(f"test {test_id} not found (server restarted?)")
    if st["status"] != "asking":
        raise ValueError("test already finished")

    m = MODES[st["mode"]]
    # Auto-fetch any URLs the user pasted in this answer (public, no cookies)
    fetched_blocks: list[str] = []
    urls = _extract_urls(answer)
    if urls:
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                b = p.chromium.launch(headless=True)
                ctx = b.new_context(user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"))
                pg = ctx.new_page()
                for url in urls[:5]:
                    try:
                        pg.goto(url, wait_until="domcontentloaded", timeout=30000)
                        title = pg.title()
                        body = (pg.inner_text("body") or "").strip()[:6000]
                        if body:
                            fetched_blocks.append(f"[Fetched page: {url} — {title}]\n{body}")
                    except Exception:
                        continue
                pg.close(); ctx.close(); b.close()
        except Exception:
            pass

    # Append the answer + fetched context + ask for the next question (or draft)
    msgs = [
        {"role": "system", "content": _system_prompt(st["mode"], m["min"], m["max"],
                                                      st.get("chat_lang", "auto"),
                                                      st.get("resume_lang", "EN"))},
    ]
    for h in st["history"]:
        msgs.append({"role": h["role"], "content": h["content"]})
    user_line = answer
    if fetched_blocks:
        user_line = answer + "\n\n" + "\n\n".join(fetched_blocks)
    msgs.append({"role": "user", "content": user_line})

    raw = _llm_call(msgs, max_tokens=2000, temperature=0.2)
    try:
        obj = json.loads(raw)
    except Exception:
        obj = {"question": raw, "done": False}

    st["history"].append({"role": "user", "content": user_line})

    if obj.get("done") or st["questions"] >= st["max_q"]:
        # force draft
        if not obj.get("draft"):
            draft_prompt = [
                {"role": "system", "content": (
                    "Based on the interview, produce a resume JSON: "
                    '{"title": "...", "content": "..."} where content is Markdown '
                    "with sections ## Title, ## Summary, ## Experience, ## Skills, "
                    "## Education, ## Languages / Other (omit empty ones). "
                    "Reply with ONLY that JSON."
                )},
            ] + st["history"]
            raw2 = _llm_call(draft_prompt, max_tokens=4000, temperature=0.2)
            try:
                obj = json.loads(raw2)
            except Exception:
                obj = {"title": "Resume", "content": raw2}
        st["draft"] = {
            "title": (obj.get("title") or "Resume")[:200],
            "content": obj.get("content") or "",
        }
        st["status"] = "finished"
        st["history"].append({"role": "assistant", "content": "(draft ready)"})
        return {
            "ok": True,
            "done": True,
            "question_num": st["questions"],
            "draft": st["draft"],
        }

    question = obj.get("question") or "Tell me more."
    st["questions"] += 1
    st["history"].append({"role": "assistant", "content": question})
    return {
        "ok": True,
        "done": False,
        "question": question,
        "question_num": st["questions"],
        "max_q": st["max_q"],
    }


def _finish_test(test_id: str, title: str = "", content: str = "") -> dict:
    """Persist the draft as a resume row. Returns {ok, resume_id}.
    If title/content are provided, use them (user-edited draft); otherwise use the LLM draft.
    If no draft exists yet, force-generate one from the interview answers so far."""
    st = _TESTS.get(test_id)
    if st is None:
        raise ValueError(f"test {test_id} not found")
    if st["draft"] is None:
        # Force-draft: ask the LLM to build a resume from the answers collected so far
        if st["history"]:
            st["draft"] = _force_draft(st)
        else:
            st["draft"] = {"title": "Resume", "content": "(no answers provided)"}
    final_title = title or st["draft"]["title"]
    final_content = content or st["draft"]["content"]
    if not final_title:
        final_title = "Resume"
    rid = _resume_mod.add_resume(
        account_id=st["account_id"],
        site_id=_resume_mod._account_site_id(st["account_id"]),
        title=final_title,
        content=final_content,
        site_url="",  # AI-generated, no source URL
    )
    st["status"] = "saved"
    return {"ok": True, "resume_id": rid}


def _force_draft(st: dict) -> dict:
    """Generate a resume draft from the collected interview history."""
    ai = _ai_settings()
    transcript = "\n".join(
        f"{h['role'].upper()}: {h['content']}"
        for h in st["history"]
        if h["content"] != "(start)"
    )
    prompt = (
        "You have the interview transcript below. Build a structured resume "
        "in Markdown with these sections (omit empty ones):\n"
        "## Title\n## Summary\n## Experience\n## Skills\n## Education\n"
        "## Languages / Other\n"
        "Output ONLY the resume markdown text. "
        f"Draft language: {st.get('resume_lang', 'EN')}.\n\n{transcript}"
    )
    try:
        reply = _llm_call(
            [{"role": "user", "content": prompt}],
            max_tokens=2048, temperature=0.3,
        )
        text = (reply or "").strip()
        # Try to split title from first line
        lines = text.split("\n")
        if lines and lines[0].strip() and len(lines[0].strip()) < 80 and not lines[0].startswith("="):
            title = lines[0].strip()
            body = "\n".join(lines[1:]).strip()
        else:
            title = "Resume"
            body = text
        return {"title": title, "content": body}
    except Exception:
        return {"title": "Resume", "content": "\n\n".join(
            h["content"] for h in st["history"]
            if h["role"] == "user" and h["content"] != "(start)"
        )}


def get_test(test_id: str) -> Optional[dict]:
    return _TESTS.get(test_id)
