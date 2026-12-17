"""
Search Work — plugin backend
FastAPI server: settings storage, TG bot, AI test
"""
import json
import os
import socket
import secrets
import sys
from pathlib import Path
from typing import Optional
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
import uvicorn
import httpx
import base64
import asyncio
import traceback
import threading

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
except ImportError:  # cryptography not installed yet — server still boots, /api/deps-status reports it
    AESGCM = hashes = PBKDF2HMAC = None

import vault as vault_mod
import workbench as wb_mod
import resume as resume_mod
import agent as agent_mod
import ai_test as ai_test_mod
import career as career_mod
import automation as automation_mod

if getattr(sys, "frozen", False):
    # PyInstaller one-file: __file__ / sys.argv[0] point at the %TEMP% unpack
    # dir, NOT the real install dir. The real install dir is the directory
    # that contains the ZIP-expanded layout (ui/, backend/, manifest.json),
    # which is one level up from the exe's location (backend/search_work.exe).
    #
    # In the distribution ZIP:
    #   search-work/
    #   ├── manifest.json
    #   ├── backend/
    #   │   └── search_work.exe
    #   └── ui/
    #       └── index.html
    #
    # After install:
    #   %LOCALAPPDATA%/Uni-Hub/plugins/search-work/
    #   ├── manifest.json
    #   ├── backend/
    #   │   └── search_work.exe
    #   └── ui/
    #
    # So PLUGIN_DIR = exe_dir.parent (the "search-work" install dir).
    exe_dir = Path(sys.argv[0]).resolve().parent  # .../backend/
    PLUGIN_DIR = exe_dir.parent                   # .../search-work/
else:
    PLUGIN_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = PLUGIN_DIR / "config.json"
KEY_FILE = PLUGIN_DIR / ".key"
PORT_FILE = PLUGIN_DIR / "port"
TOKEN_FILE = PLUGIN_DIR / "token"


# ── Crypto helpers ─────────────────────────────────────────────

def _load_or_create_key() -> bytes:
    if KEY_FILE.exists():
        return KEY_FILE.read_bytes()
    key = os.urandom(32)
    KEY_FILE.write_bytes(key)
    KEY_FILE.chmod(0o600)
    return key


def encrypt_config(plain: bytes, key: bytes) -> bytes:
    """AES-GCM encrypt: nonce(12) + ciphertext."""
    nonce = os.urandom(12)
    aesgcm = AESGCM(key)
    ct = aesgcm.encrypt(nonce, plain, None)
    return nonce + ct


def decrypt_config(blob: bytes, key: bytes) -> bytes:
    nonce = blob[:12]
    ct = blob[12:]
    aesgcm = AESGCM(key)
    return aesgcm.decrypt(nonce, ct, None)


def save_config(data: dict) -> None:
    key = _load_or_create_key()
    plain = json.dumps(data, indent=2, ensure_ascii=False).encode()
    blob = encrypt_config(plain, key)
    CONFIG_FILE.write_bytes(base64.b64encode(blob))


def load_config() -> dict:
    if not CONFIG_FILE.exists():
        return {}
    key = _load_or_create_key()
    blob = base64.b64decode(CONFIG_FILE.read_bytes())
    plain = decrypt_config(blob, key)
    return json.loads(plain)


# ── Free port ──────────────────────────────────────────────────

def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def is_port_free(port: int) -> bool:
    """Check whether a port on 127.0.0.1 is currently free (bindable)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", port))
            return True
    except OSError:
        return False


# ── App ────────────────────────────────────────────────────────

app = FastAPI(title="Search Work Plugin")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Expected config shape
DEFAULT_CONFIG = {
    "tg": {
        "token": "",
        "chat_id": "",
        "report_level": "brief",  # brief | standard | extended
    },
    "ai": {
        "base_url": "",
        "api_key": "",
        "model": "",
        "site_overrides": {},  # {site_id: {base_url, api_key, model}}
    },
}


def _merge_config(stored: dict) -> dict:
    out = json.loads(json.dumps(DEFAULT_CONFIG))
    out["tg"].update(stored.get("tg", {}))
    ai_stored = stored.get("ai", {})
    out["ai"].update(ai_stored)
    # merge site_overrides per-site (don't overwrite the whole dict)
    out["ai"]["site_overrides"] = {**out["ai"].get("site_overrides", {}), **ai_stored.get("site_overrides", {})}
    return out


# ── Routes ─────────────────────────────────────────────────────

@app.get("/api/health")
async def health():
    return {"ok": True, "plugin": "search-work", "version": "0.1.0"}


@app.get("/api/info")
async def info():
    port = int(PORT_FILE.read_text().strip()) if PORT_FILE.exists() else None
    return {"port": port}


# Cache the playwright browser probe — it launches a real Chromium, so we
# only want to run it once per process, not on every /api/deps-status poll.
_pw_ready_cache: dict = {"value": None, "ts": 0.0}


def playwright_ready_cached() -> bool:
    import time as _time
    now = _time.time()
    if _pw_ready_cache["value"] is not None and now - _pw_ready_cache["ts"] < 5:
        return _pw_ready_cache["value"]
    import deps_check as _deps
    val = _deps.playwright_browsers_ready()
    _pw_ready_cache["value"] = val
    _pw_ready_cache["ts"] = now
    return val


@app.get("/api/deps-status")
def deps_status():
    """Non-blocking status of the background dependency install.

    The install runs in a daemon thread started by main() so the port file
    is written and the UI can load even while pip / playwright are still
    downloading. This endpoint lets the UI show real progress instead of
    waiting on an unknown timeout.
    """
    import importlib.util

    import deps_check as _deps

    missing = [pip for mod, pip in _deps.REQUIRED if importlib.util.find_spec(mod) is None]
    return {
        "installing": _deps.INSTALLING,
        "phase": _deps.PHASE,
        "last_error": _deps.LAST_ERROR,
        "missing": missing,
        "playwright_ready": playwright_ready_cached(),
    }


@app.post("/api/restart")
async def restart_backend(request: Request):
    """Restart the backend process, optionally on a new port.

    Writes a restart request file; the parent launcher (Tauri or the user)
    polls this and respawns the backend with the new port.
    """
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass

    new_port = body.get("port")
    restart_req = PLUGIN_DIR / "restart.request"

    if new_port:
        if not (1024 <= int(new_port) <= 65535):
            return {"ok": False, "message": f"Port {new_port} out of range (1024-65535)"}
        PORT_FILE.write_text(str(int(new_port)))
        restart_req.write_text(json.dumps({"port": int(new_port)}))
        return {"ok": True, "message": f"Will restart on port {new_port}"}

    restart_req.write_text("{}")
    return {"ok": True, "message": "Restart signal sent"}


@app.get("/api/config")
async def get_config():
    cfg = _merge_config(load_config())
    return cfg


@app.put("/api/config")
async def put_config(request: Request):
    body = await request.json()
    stored = load_config()
    # Merge section by section — allow partial saves
    for key in ("tg", "ai"):
        if key in body:
            stored[key] = {**stored.get(key, {}), **body[key]}
    save_config(stored)
    return {"ok": True}


@app.post("/api/ai/site-override")
async def ai_site_override(request: Request):
    body = await request.json()
    site_id = int(body.get("site_id", 0))
    if site_id <= 0:
        raise HTTPException(400, "site_id required")
    stored = load_config()
    ai_cfg = stored.setdefault("ai", {})
    overrides = ai_cfg.setdefault("site_overrides", {})
    overrides[str(site_id)] = {
        "base_url": str(body.get("base_url", "")),
        "api_key": str(body.get("api_key", "")),
        "model": str(body.get("model", "")),
    }
    save_config(stored)
    return {"ok": True, "site_id": site_id}


@app.post("/api/tg/test")
async def tg_test(request: Request):
    body = await request.json()
    token = body.get("token") or ""
    chat_id = body.get("chat_id") or ""
    level = body.get("report_level", "brief")

    if not token or not chat_id:
        raise HTTPException(400, "Token and chat_id required")

    messages = {
        "brief": "Search Work: краткий тест ✓",
        "standard": "Search Work: стандартный тест ✓\n• TG: подключён\n• AI: подключён\n• Плагин: работает",
        "extended": "Search Work: расширенный тест ✓\n• TG-бот: token ✓, chat_id ✓\n• AI: base_url ✓, key ✓, model ✓\n• Плагин: активен, все системы в норме\n• Уровень отчёта: расширенный",
    }
    text = messages.get(level, messages["brief"])

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    async with httpx.AsyncClient(timeout=10) as client:
        try:
            r = await client.post(url, json={"chat_id": chat_id, "text": text})
            data = r.json()
            if data.get("ok"):
                return {"ok": True, "message": "Test message delivered"}
            else:
                return {"ok": False, "message": f"Telegram: {data.get('description', 'unknown error')}"}
        except httpx.HTTPStatusError as e:
            return {"ok": False, "message": f"HTTP {e.response.status_code}: {e.response.text[:200]}"}
        except Exception as e:
            return {"ok": False, "message": f"Connection error: {str(e)}"}


# ── TG bot start/stop (long-poll thread) ────────────────────────

@app.post("/api/tg/bot-start")
async def tg_bot_start():
    import tg_bot
    return await __import__("asyncio").to_thread(tg_bot.start)


@app.post("/api/tg/bot-stop")
async def tg_bot_stop():
    import tg_bot
    return await __import__("asyncio").to_thread(tg_bot.stop)


@app.get("/api/tg/bot-status")
async def tg_bot_status():
    import tg_bot
    return tg_bot.status()


@app.post("/api/ai/test")
async def ai_test(request: Request):
    body = await request.json()
    base_url = (body.get("base_url") or "").rstrip("/")
    api_key = body.get("api_key") or ""
    model = body.get("model") or ""

    if not base_url:
        raise HTTPException(400, "base_url required")
    if not model:
        raise HTTPException(400, "model required")

    url = f"{base_url}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
        "max_tokens": 10,
    }

    async with httpx.AsyncClient(timeout=30) as client:
        try:
            r = await client.post(url, json=payload, headers=headers)
            if r.status_code == 200:
                data = r.json()
                choice = data.get("choices", [{}])[0]
                content = (choice.get("message") or {}).get("content", "").strip()
                return {
                    "ok": True,
                    "model": data.get("model", model),
                    "response": content,
                }
            else:
                try:
                    err = r.json()
                    msg = err.get("error", {}).get("message", r.text[:300])
                except Exception:
                    msg = r.text[:300]
                return {"ok": False, "status": r.status_code, "message": f"AI API: {msg}"}
        except httpx.ConnectError:
            return {"ok": False, "message": f"Cannot connect to {base_url}"}
        except httpx.TimeoutException:
            return {"ok": False, "message": f"Timeout connecting to {base_url}"}
        except Exception as e:
            return {"ok": False, "message": f"Error: {str(e)}"}


# ── AI chat (real, uses saved AI settings) ─────────────────────

async def _post_with_rate_limit_retry(client, url, payload, headers,
                                      retries=20, wait_s=5.0):
    """POST with automatic 429 retry: wait `wait_s` seconds and re-send,
    up to `retries` total attempts. Returns the final httpx.Response
    (last 429 if all attempts were rate-limited)."""
    import asyncio as _aio
    for attempt in range(1, retries + 1):
        r = await client.post(url, json=payload, headers=headers)
        if r.status_code != 429:
            return r
        if attempt < retries:
            print(f"[main] 429 rate-limited, retrying in {wait_s}s "
                  f"(attempt {attempt}/{retries})")
            await _aio.sleep(wait_s)
    return r
@app.post("/api/ai/chat")
async def ai_chat(request: Request):
    """Run a real chat completion against the saved AI settings.
    Body: {messages: [{role, content}], max_tokens?}
    Returns {ok, response, model} or {ok:false, message}."""
    body = await request.json()
    msgs = body.get("messages") or []
    if not msgs or not isinstance(msgs, list):
        raise HTTPException(400, "messages list required")

    cfg = _merge_config(load_config())
    base_url = (cfg.get("ai", {}).get("base_url") or "").rstrip("/")
    api_key = cfg.get("ai", {}).get("api_key") or ""
    model = cfg.get("ai", {}).get("model") or ""
    max_tokens = int(body.get("max_tokens") or 1024)
    account_id = body.get("account_id")

    if not base_url or not model:
        return {"ok": False, "message": "AI settings missing — set Base URL and Model in Settings → AI Settings."}

    # Agentic path: account_id present and at least one agent configured
    if account_id:
        import agent as agent_mod
        import resume as resume_mod
        # Inject the user's saved resumes into the chat context so every
        # conversation (main + sub) sees them instantly.
        rctx = resume_mod.resume_context(int(account_id))
        if rctx:
            msgs = [
                {
                    "role": "system",
                    "content": (
                        "The user's saved resumes (CVs) are available for "
                        "reference. Use them when asked about their background, "
                        "experience, or skills. If a resume is updated or "
                        "deleted the next request will reflect that change "
                        "automatically. "
                        "REMEMBER: these are the user's own resumes — never "
                        "invent or modify them, only reference the text below.\n"
                        + rctx
                    ),
                }
            ] + list(msgs)
        agents = wb_mod.list_items("agents")
        if agents:
            trace: list[dict] = []
            def on_event(ev: dict):
                trace.append(ev)
            try:
                final_text = await asyncio.to_thread(
                    agent_mod.run_orchestrator, msgs, int(account_id), on_event)
                return {"ok": True, "response": final_text, "model": model,
                        "trace": trace}
            except Exception as e:
                trace.append({"type": "error", "message": str(e)})
                return {"ok": False, "message": f"Agent run failed: {e}",
                        "trace": trace}

    # Plain-LLM path: also inject resumes when an account is given, so the
    # model has the user's CV context even without agents.
    if account_id:
        import resume as resume_mod
        rctx = resume_mod.resume_context(int(account_id))
        if rctx:
            msgs = [
                {
                    "role": "system",
                    "content": (
                        "The user's saved resumes (CVs) for reference:\n"
                        + rctx
                    ),
                }
            ] + list(msgs)

    # Plain-LLM path: also inject resumes when an account is given, so the
    # model has the user's CV context even without agents.
    if account_id:
        import resume as resume_mod
        rctx = resume_mod.resume_context(int(account_id))
        if rctx:
            msgs = [
                {
                    "role": "system",
                    "content": (
                        "The user's saved resumes (CVs) for reference:\n"
                        + rctx
                    ),
                }
            ] + list(msgs)

    url = f"{base_url}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {"model": model, "messages": msgs, "max_tokens": max_tokens}

    # Context-overflow heuristic: estimate token count (~4 chars/token) for all
    # messages. If it exceeds the model's typical context window (128k tokens =
    # ~512k chars), flag it so the UI can warn the user to /compress or /new main.
    total_chars = sum(len(m.get("content") or "") for m in msgs)
    context_overflow = total_chars > 512_000

    async with httpx.AsyncClient(timeout=120) as client:
        try:
            r = await _post_with_rate_limit_retry(
                client, url, payload, headers,
                retries=20, wait_s=5.0)
            if r.status_code == 200:
                data = r.json()
                choice = (data.get("choices") or [{}])[0]
                content = ((choice.get("message") or {}).get("content") or "").strip()
                return {"ok": True, "response": content, "model": data.get("model", model),
                        "context_overflow": context_overflow}
            try:
                err = r.json()
                msg = (err.get("error") or {}).get("message", r.text[:300])
            except Exception:
                msg = r.text[:300]
            return {"ok": False, "status": r.status_code, "message": f"AI API: {msg}"}
        except httpx.ConnectError:
            return {"ok": False, "message": f"Cannot connect to {base_url}"}
        except httpx.TimeoutException:
            return {"ok": False, "message": f"Timeout connecting to {base_url}"}
        except Exception as e:
            return {"ok": False, "message": f"Error: {e}"}


@app.post("/api/ai/chat-with-tools")
async def ai_chat_with_tools(request: Request):
    """Run the Work AI chat with full tool-calling (autonomous execution).
    Body: {messages: [...], account_id, max_tokens?}
    Returns {ok, response, actions_taken, trace} or {ok:false, message}."""
    body = await request.json()
    msgs = body.get("messages") or []
    if not msgs or not isinstance(msgs, list):
        raise HTTPException(400, "messages list required")
    account_id = int(body.get("account_id") or 0)

    cfg = _merge_config(load_config())
    ai_cfg = cfg.get("ai", {})
    if not ai_cfg.get("base_url") or not ai_cfg.get("model"):
        return {"ok": False,
                "message": "AI settings missing — set Base URL and Model in Settings → AI Settings."}

    import tools as tools_mod
    result = await asyncio.to_thread(
        tools_mod.run_chat_with_tools, msgs, account_id)
    return result


# ── Context saves (Storage tab) ────────────────────────────────

@app.get("/api/saves")
async def saves_list(account_id: int = 0):
    try:
        rows = await asyncio.to_thread(vault_mod.list_saves, int(account_id))
        return {"ok": True, "saves": rows}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/saves")
async def saves_add(request: Request):
    body = await request.json()
    try:
        save_id = await asyncio.to_thread(
            vault_mod.add_save,
            int(body.get("account_id") or 0),
            str(body.get("main_id") or ""),
            body.get("user_text") or "",
            body.get("ai_text") or "",
        )
        return {"ok": True, "save_id": save_id}
    except Exception as e:
        return _vault_error(e)


@app.delete("/api/saves/{save_id}")
async def saves_delete(save_id: str):
    try:
        ok = await asyncio.to_thread(vault_mod.delete_save, save_id)
        return {"ok": ok}
    except Exception as e:
        return _vault_error(e)


@app.delete("/api/saves")
async def saves_clear(account_id: int = 0):
    try:
        n = await asyncio.to_thread(vault_mod.clear_saves_for_account, int(account_id))
        return {"ok": True, "deleted": n}
    except Exception as e:
        return _vault_error(e)


# ── AI context compression ─────────────────────────────────────

@app.post("/api/ai/compress")
async def ai_compress(request: Request):
    """Summarize a message list into a compact context via LLM."""
    body = await request.json()
    msgs = body.get("messages") or []
    if not msgs:
        return {"ok": False, "message": "no messages to compress"}
    cfg = _merge_config(load_config())
    base_url = (cfg.get("ai", {}).get("base_url") or "").rstrip("/")
    api_key = cfg.get("ai", {}).get("api_key") or ""
    model = cfg.get("ai", {}).get("model") or ""
    if not base_url or not model:
        return {"ok": False, "message": "AI settings missing"}

    transcript = "\n".join(
        f"{'USER' if m.get('role') == 'user' else 'ASSISTANT'}: {m.get('content', '')}"
        for m in msgs[-40:]
    )
    prompt = (
        "Compress the conversation below into a short, information-dense summary "
        "that preserves every fact, decision, name, number, and open question. "
        "Keep it under 400 words. Output ONLY the summary.\n\n" + transcript
    )
    url = f"{base_url}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {"model": model,
               "messages": [{"role": "user", "content": prompt}],
               "max_tokens": 800, "temperature": 0.2}
    async with httpx.AsyncClient(timeout=120) as client:
        try:
            r = await client.post(url, json=payload, headers=headers)
            if r.status_code == 200:
                data = r.json()
                summary = ((data.get("choices") or [{}])[0].get("message", {}).get("content") or "").strip()
                return {"ok": True, "summary": summary}
            return {"ok": False, "message": f"AI API: {r.text[:300]}"}
        except httpx.ConnectError:
            return {"ok": False, "message": f"Cannot connect to {base_url}"}
        except Exception as e:
            return {"ok": False, "message": str(e)}


# ── Vault routes (sites / accounts / cookies) ──────────────────

def _vault_error(e: Exception) -> dict:
    if isinstance(e, ValueError):
        return {"ok": False, "message": str(e)}
    traceback.print_exc()
    return {"ok": False, "message": f"vault error: {e}"}


@app.post("/api/sites")
async def create_site(request: Request):
    body = await request.json()
    domain = (body.get("domain") or "").strip()
    if not domain:
        raise HTTPException(400, "domain required")
    try:
        sid = await asyncio.to_thread(
            vault_mod.upsert_site, domain,
            body.get("title"), body.get("url"),
        )
        return {"ok": True, "site_id": sid}
    except Exception as e:
        return _vault_error(e)


@app.get("/api/sites")
async def list_sites():
    try:
        return {"ok": True, "sites": await asyncio.to_thread(vault_mod.list_sites)}
    except Exception as e:
        return _vault_error(e)


@app.get("/api/dashboard")
async def dashboard_stats():
    """Aggregated stats across all sites/accounts/resumes/career/automation."""
    import career as career_mod
    import resume as resume_mod
    import automation as automation_mod
    import vault
    try:
        sites = await asyncio.to_thread(vault.list_sites)
        all_accounts = []
        for s in sites:
            all_accounts.extend(await asyncio.to_thread(vault.list_accounts, s["id"]))
        total_sites = len(sites)
        total_accounts = len(all_accounts)
        total_resumes = 0
        total_jobs = 0
        total_rated = 0
        total_runs = 0
        total_applied = 0
        chat_stats = {"dialogs": 0, "unread": 0, "rejections": 0, "interviews": 0, "waiting": 0}
        per_account = []
        for acc in all_accounts:
            r = await asyncio.to_thread(resume_mod.list_resumes, acc["id"])
            total_resumes += len(r)
            jobs = await asyncio.to_thread(career_mod.list_jobs, acc["id"])
            total_jobs += len(jobs)
            rated = await asyncio.to_thread(career_mod.list_rated_jobs, acc["id"])
            total_rated += len(rated)
            runs = await asyncio.to_thread(career_mod.list_runs, acc["id"])
            total_runs += len(runs)
            applied = [j for j in jobs if j.get("applied_at")]
            total_applied += len(applied)
            # per-account chat stats (from the last check_chats stored in automation state)
            per_account.append({
                "id": acc["id"],
                "label": acc.get("label", ""),
                "username": acc.get("username", ""),
                "site_id": acc.get("site_id"),
                "resumes": len(r),
                "jobs": len(jobs),
                "rated": len(rated),
                "runs": len(runs),
                "applied": len(applied),
            })
        # chat stats: run check_chats on the first account (best effort, quick DOM parse)
        if all_accounts:
            first_acc = all_accounts[0]
            try:
                chk = await asyncio.to_thread(automation_mod.check_chats,
                                             first_acc["id"], "", None, False)
                if chk.get("ok"):
                    d = chk.get("dialogs") or []
                    chat_stats["dialogs"] = len(d)
                    chat_stats["unread"] = sum(1 for x in d if x.get("unread"))
                    chat_stats["rejections"] = sum(1 for x in d if (x.get("status") or "").lower() in ("rejection", "reject"))
                    chat_stats["interviews"] = sum(1 for x in d if (x.get("status") or "").lower() in ("interview", "interview_scheduled"))
                    chat_stats["waiting"] = sum(1 for x in d if (x.get("status") or "").lower() in ("waiting_your_response", "waiting"))
            except Exception:
                pass
        autom_status = await asyncio.to_thread(automation_mod.automation_status)
        auto_scan_status = await asyncio.to_thread(automation_mod._auto_scan_status)
        result = {
            "ok": True,
            "total_sites": total_sites,
            "total_accounts": total_accounts,
            "total_resumes": total_resumes,
            "total_jobs": total_jobs,
            "total_rated": total_rated,
            "total_runs": total_runs,
            "total_applied": total_applied,
            "chat_stats": chat_stats,
            "per_account": per_account,
            "automation_running": autom_status.get("running", False),
            "auto_scan_running": auto_scan_status.get("running", False),
            "auto_scan_phase": auto_scan_status.get("phase", ""),
        }
        return result
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/sites/{site_id}/accounts")
async def site_accounts(site_id: int):
    try:
        if vault_mod.get_site(site_id) is None:
            raise ValueError(f"site {site_id} not found")
        return {"ok": True, "accounts": await asyncio.to_thread(
            vault_mod.list_accounts, site_id)}
    except Exception as e:
        return _vault_error(e)


@app.delete("/api/sites/{site_id}")
async def delete_site(site_id: int):
    try:
        await asyncio.to_thread(vault_mod.delete_site, site_id)
        return {"ok": True}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/login/start")
async def login_start(request: Request):
    body = await request.json()
    try:
        res = await asyncio.to_thread(
            vault_mod.login_start,
            int(body.get("site_id")),
            body.get("label", ""),
            body.get("username", ""),
            body.get("password", ""),
            int(body.get("timeout_s", 600)),
        )
        return {"ok": True, **res}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/login/{session_id}/finish")
async def login_finish(session_id: str):
    try:
        res = await asyncio.to_thread(vault_mod.login_finish, session_id)
        return {"ok": True, **res}
    except Exception as e:
        return _vault_error(e)


@app.get("/api/login/{session_id}/status")
async def login_status(session_id: str):
    try:
        return {"ok": True, **(await asyncio.to_thread(
            vault_mod.login_status, session_id))}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/accounts/{account_id}/apply")
async def apply_account_cookies(account_id: int):
    try:
        res = await asyncio.to_thread(vault_mod.apply_cookies, account_id)
        return {"ok": True, **res}
    except Exception as e:
        return _vault_error(e)


@app.delete("/api/accounts/{account_id}")
async def delete_account(account_id: int):
    try:
        await asyncio.to_thread(vault_mod.delete_account, account_id)
        return {"ok": True}
    except Exception as e:
        return _vault_error(e)


# ── Split browser pane: open site in a separate headed window ───
@app.post("/api/accounts/{account_id}/open-site")
async def open_site_endpoint(account_id: int, request: Request):
    try:
        body = await request.json()
        url = body.get("url") or None
        res = await asyncio.to_thread(vault_mod.open_site_window, account_id, url)
        return {"ok": True, **res}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/accounts/{account_id}/re-login")
async def relogin_account_endpoint(account_id: int, request: Request):
    body = await request.json() if request.headers.get("content-length") else {}
    res = await asyncio.to_thread(
        vault_mod.relogin_start, account_id, int(body.get("timeout_s", 600)))
    return {"ok": True, **res}


@app.post("/api/accounts/{account_id}/re-login/{session_id}/finish")
async def relogin_finish_endpoint(account_id: int, session_id: str):
    try:
        res = await asyncio.to_thread(vault_mod.relogin_finish, session_id)
        return {"ok": True, **res}
    except Exception as e:
        return _vault_error(e)


@app.get("/api/accounts/{account_id}/re-login/{session_id}/status")
async def relogin_status_endpoint(account_id: int, session_id: str):
    res = await asyncio.to_thread(vault_mod.relogin_status, session_id)
    return {"ok": True, **res}


@app.post("/api/windows/{window_id}/close")
async def close_site_window_endpoint(window_id: str):
    await asyncio.to_thread(vault_mod.close_site_window, window_id)
    return {"ok": True}


# ── AI Management (orchestrators / agents / skills) ────────────

def _wb_kind(kind: str) -> str:
    if kind not in ("orchestrators", "agents", "skills"):
        raise HTTPException(400, "kind must be orchestrators|agents|skills")
    return kind


@app.get("/api/workbench/{kind}")
async def wb_list(kind: str, include_hidden: int = 0):
    _wb_kind(kind)
    try:
        return {"ok": True, "items": await asyncio.to_thread(wb_mod.list_items, kind, bool(include_hidden))}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/workbench/{kind}")
async def wb_add(kind: str, request: Request):
    _wb_kind(kind)
    body = await request.json()
    try:
        iid = await asyncio.to_thread(
            wb_mod.add_item, kind,
            (body.get("name") or "").strip(),
            body.get("body"),
            system_prompt=body.get("system_prompt"),
            skill_kind=body.get("kind"),
        )
        return {"ok": True, "id": iid}
    except Exception as e:
        return _vault_error(e)


@app.put("/api/workbench/{kind}/{item_id}")
async def wb_update(kind: str, item_id: int, request: Request):
    _wb_kind(kind)
    body = await request.json()
    try:
        await asyncio.to_thread(
            wb_mod.update_item, kind, item_id,
            body.get("name"), body.get("body"),
            system_prompt=body.get("system_prompt"),
            skill_kind=body.get("kind"),
        )
        return {"ok": True}
    except Exception as e:
        return _vault_error(e)


@app.delete("/api/workbench/{kind}/{item_id}")
async def wb_delete(kind: str, item_id: int):
    _wb_kind(kind)
    try:
        await asyncio.to_thread(wb_mod.delete_item, kind, item_id)
        return {"ok": True}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/workbench/{kind}/duplicate/{item_id}")
async def wb_duplicate(kind: str, item_id: int):
    _wb_kind(kind)
    try:
        new_id = await asyncio.to_thread(wb_mod.duplicate_item, kind, item_id)
        return {"ok": True, "id": new_id}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/workbench/{kind}/move/{item_id}")
async def wb_move(kind: str, item_id: int, request: Request):
    _wb_kind(kind)
    body = await request.json()
    try:
        await asyncio.to_thread(wb_mod.move_item, kind, item_id, int(body.get("position", 0)))
        return {"ok": True}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/workbench/{kind}/hide/{item_id}")
async def wb_hide(kind: str, item_id: int, request: Request):
    _wb_kind(kind)
    body = await request.json()
    try:
        await asyncio.to_thread(wb_mod.set_hidden, kind, item_id, bool(body.get("hidden", True)))
        return {"ok": True}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/workbench/{kind}/run/{item_id}")
async def wb_run(kind: str, item_id: int, request: Request):
    """Manually run a single agent or skill. Body: {account_id, task?, url?, selector?, value?}."""
    _wb_kind(kind)
    body = await request.json()
    account_id = int(body.get("account_id") or 0)
    task = body.get("task") or ""
    url = body.get("url") or ""
    selector = body.get("selector") or ""
    value = body.get("value") or ""
    try:
        res = await asyncio.to_thread(
            agent_mod.run_single, kind, item_id, account_id,
            task=task, url=url, selector=selector, value=value)
        return {"ok": res.get("ok", False), "result": res.get("result"),
                "error": res.get("error"), "events": res.get("events", [])}
    except Exception as e:
        return _vault_error(e)


# ── Resume (resumes fetched from the user's site profile) ─────

@app.get("/api/resumes")
async def resumes_list(account_id: Optional[int] = None):
    try:
        items = await asyncio.to_thread(resume_mod.list_resumes, account_id=account_id)
        return {"ok": True, "items": items}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/resumes")
async def resumes_add(request: Request):
    body = await request.json()
    account_id = int(body.get("account_id") or 0)
    site_id = int(body.get("site_id") or 0)
    try:
        rid = await asyncio.to_thread(
            resume_mod.add_resume, account_id, site_id,
            (body.get("title") or "").strip(),
            body.get("content") or "",
            body.get("site_url") or "")
        return {"ok": True, "id": rid}
    except Exception as e:
        return _vault_error(e)


@app.put("/api/resumes/{resume_id}")
async def resumes_update(resume_id: int, request: Request):
    body = await request.json()
    try:
        await asyncio.to_thread(
            resume_mod.update_resume, resume_id,
            body.get("title"), body.get("content"), body.get("site_url"))
        if body.get("in_context") is not None:
            await asyncio.to_thread(resume_mod.set_in_context, resume_id, bool(body["in_context"]))
        return {"ok": True}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/resumes/{resume_id}/context")
async def resumes_set_context(resume_id: int, request: Request):
    """Toggle whether a resume is injected into the AI chat context."""
    body = await request.json()
    try:
        await asyncio.to_thread(resume_mod.set_in_context, resume_id, bool(body.get("in_context", True)))
        return {"ok": True}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/resumes/upload")
async def resumes_upload(request: Request):
    """Parse an uploaded resume file (PDF/DOCX/TXT) and save it.
    Body: multipart {account_id, file}."""
    try:
        form = await request.form()
        account_id = int(form.get("account_id") or 0)
        file = form.get("file")
        if file is None or not getattr(file, "filename", None):
            raise ValueError("file field required")
        data = await file.read()
        res = await asyncio.to_thread(resume_mod.parse_resume_file, file.filename, data)
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error", "parse failed")}
        site_id = resume_mod._account_site_id(account_id)
        rid = await asyncio.to_thread(
            resume_mod.add_resume, account_id, site_id,
            res["title"], res["content"], "")
        return {"ok": True, "id": rid, "title": res["title"]}
    except Exception as e:
        return _vault_error(e)


# NOTE: clear-all must be declared BEFORE the per-id delete, otherwise
# FastAPI treats "account_id" as the {resume_id} path param.
@app.delete("/api/resumes")
async def resumes_clear(request: Request):
    q = request.query_params
    account_id = q.get("account_id")
    if not account_id:
        raise HTTPException(400, "account_id query param required")
    try:
        n = await asyncio.to_thread(resume_mod.clear_account_resumes, int(account_id))
        return {"ok": True, "deleted": n}
    except Exception as e:
        return _vault_error(e)


@app.delete("/api/resumes/{resume_id}")
async def resumes_delete(resume_id: int):
    try:
        await asyncio.to_thread(resume_mod.delete_resume, resume_id)
        return {"ok": True}
    except Exception as e:
        return _vault_error(e)


@app.post("/api/resumes/fetch")
async def resumes_fetch(request: Request):
    """Open the account's profile page with cookies, read it, and create one
    resume row per detected block. Body: {account_id, url?}."""
    body = await request.json()
    account_id = int(body.get("account_id") or 0)
    url = body.get("url") or ""
    try:
        res = await asyncio.to_thread(resume_mod.fetch_from_site, account_id, url)
        return res
    except Exception as e:
        return _vault_error(e)


@app.post("/api/resumes/from-url")
async def resumes_from_url(request: Request):
    """Add a resume by URL: fetch the page with the account's cookies, save the text.
    Body: {account_id, url}."""
    body = await request.json()
    account_id = int(body.get("account_id") or 0)
    url = (body.get("url") or "").strip()
    try:
        rid = await asyncio.to_thread(resume_mod.add_resume_from_url, account_id, url)
        return {"ok": True, "id": rid}
    except Exception as e:
        return _vault_error(e)


# ── Resume AI test (interview) routes ──────────────────────────

@app.post("/api/resume-test/start")
async def resume_test_start(request: Request):
    import ai_test as ai_test_mod
    body = await request.json()
    account_id = int(body.get("account_id") or 0)
    mode = body.get("mode") or "standard"
    chat_lang = body.get("chat_lang") or "auto"
    resume_lang = body.get("resume_lang") or "EN"
    try:
        # Inject saved resumes as initial context
        initial_ctx = resume_mod.resume_context(account_id) if account_id else ""
        return await asyncio.to_thread(
            ai_test_mod._start_test, account_id, mode, chat_lang, resume_lang, initial_ctx)
    except Exception as e:
        return _vault_error(e)


@app.post("/api/resume-test/step")
async def resume_test_step(request: Request):
    import ai_test as ai_test_mod
    body = await request.json()
    test_id = (body.get("test_id") or "").strip()
    answer = (body.get("answer") or "").strip()
    try:
        return await asyncio.to_thread(ai_test_mod._step_test, test_id, answer)
    except Exception as e:
        return _vault_error(e)


@app.post("/api/resume-test/finish")
async def resume_test_finish(request: Request):
    import ai_test as ai_test_mod
    body = await request.json()
    test_id = (body.get("test_id") or "").strip()
    title = (body.get("title") or "").strip()
    content = (body.get("content") or "").strip()
    try:
        return await asyncio.to_thread(ai_test_mod._finish_test, test_id, title, content)
    except Exception as e:
        return _vault_error(e)


@app.get("/api/resume-test/status/{test_id}")
async def resume_test_status(test_id: str):
    import ai_test as ai_test_mod
    st = ai_test_mod.get_test(test_id)
    if st is None:
        return {"ok": False, "message": "test not found"}
    return {
        "ok": True,
        "status": st["status"],
        "question_num": st["questions"],
        "max_q": st["max_q"],
        "draft": st["draft"],
    }


# ── Per-account panel routes (served before the static mount) ──
@app.get("/panel/{account_id}", response_class=HTMLResponse)
async def panel_account(account_id: int):
    """Serve the plugin UI and auto-open the workspace for this account.

    The page is the same index.html; we just make sure static assets resolve
    relative to the app root by injecting a <base> tag so that styles.css,
    icons.js and logo.png load from /, not /panel/....
    """
    if vault_mod.get_account_full(account_id) is None:
        raise HTTPException(404, "account not found")
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    # Inject <base href="/"> right after <head> so all relative URLs resolve
    # to the app root, not to /panel/.
    html = html.replace("<head>", '<head><base href="/">', 1)
    return HTMLResponse(html)


# ── Careers (vacancy scanner) routes ───────────────────────────

@app.post("/api/careers/scan")
async def careers_scan(request: Request):
    body = await request.json()
    account_id = int(body.get("account_id") or 0)
    site_url = (body.get("site_url") or "").strip()
    resume_id = body.get("resume_id")
    demo = bool(body.get("demo"))
    max_jobs = int(body.get("max_jobs") or 0)
    filters = body.get("filters")
    try:
        res = await asyncio.to_thread(
            career_mod._start_scan, account_id, site_url, None,
            resume_id, demo, max_jobs, filters)
        return res
    except Exception as e:
        return _vault_error(e)


@app.get("/api/careers/status/{run_id}")
async def careers_status(run_id: str):
    st = await asyncio.to_thread(career_mod.get_status, run_id)
    if st is None:
        return {"ok": False, "error": "Unknown run"}
    return {"ok": True, **st}


@app.get("/api/careers/jobs")
async def careers_jobs(account_id: int = 0, resume_id: Optional[int] = None, run_id: Optional[str] = None):
    jobs = await asyncio.to_thread(
        career_mod.list_jobs, account_id if account_id else None,
        resume_id if resume_id else None,
        run_id)
    return {"ok": True, "items": jobs}


@app.get("/api/careers/runs")
async def careers_runs(account_id: int = 0, resume_id: Optional[int] = None):
    runs = await asyncio.to_thread(
        career_mod.list_runs, account_id,
        resume_id if resume_id else None)
    return {"ok": True, "items": runs}


@app.delete("/api/careers/jobs")
async def careers_clear_jobs(account_id: int = 0, resume_id: Optional[int] = None):
    deleted = await asyncio.to_thread(
        career_mod.clear_jobs, account_id,
        resume_id if resume_id else None)
    return {"ok": True, "deleted": deleted}


@app.post("/api/careers/cancel/{run_id}")
async def careers_cancel(run_id: str):
    ok = await asyncio.to_thread(career_mod.cancel, run_id)
    return {"ok": ok}


@app.delete("/api/careers/runs/{run_id}")
async def careers_delete_run(run_id: str, account_id: int = 0):
    deleted = await asyncio.to_thread(
        career_mod.delete_run, run_id, account_id or None)
    return {"ok": True, "deleted": deleted}


@app.get("/api/careers/rated")
async def careers_rated(account_id: int = 0, resume_id: Optional[int] = None):
    jobs = await asyncio.to_thread(
        career_mod.list_rated_jobs, account_id,
        resume_id if resume_id else None)
    return {"ok": True, "items": jobs}


@app.post("/api/careers/rate")
async def careers_rate(request: Request):
    body = await request.json()
    account_id = int(body.get("account_id") or 0)
    resume_id = body.get("resume_id")
    limit = int(body.get("limit") or 0)
    try:
        res = await asyncio.to_thread(
            career_mod.rate_vacancies, account_id, resume_id, limit)
        return res
    except Exception as e:
        return _vault_error(e)


@app.post("/api/careers/rate-cancel")
async def careers_rate_cancel():
    ok = await asyncio.to_thread(career_mod.cancel_rate)
    return {"ok": ok}


@app.get("/api/careers/rate-status")
async def careers_rate_status():
    st = await asyncio.to_thread(career_mod.rate_status)
    return {"ok": True, **st}


@app.get("/api/careers/skill-gaps")
async def careers_skill_gaps(account_id: int = 0,
                             resume_id: Optional[int] = None):
    gaps = await asyncio.to_thread(
        career_mod.get_skill_gaps, account_id, resume_id)
    if gaps is None:
        return {"ok": True, "gaps": None}
    return {"ok": True, "gaps": gaps}


@app.post("/api/careers/skill-gaps/run")
async def careers_skill_gaps_run(request: Request):
    body = await request.json()
    account_id = int(body.get("account_id") or 0)
    resume_id = body.get("resume_id")
    run_id = body.get("run_id") or None
    res = await asyncio.to_thread(
        career_mod.run_skill_gap_analysis, account_id, resume_id, run_id)
    return res


@app.post("/api/careers/enrich")
async def careers_enrich(request: Request):
    body = await request.json()
    account_id = int(body.get("account_id") or 0)
    resume_id = body.get("resume_id")
    limit = int(body.get("limit") or 0)
    try:
        res = await asyncio.to_thread(
            career_mod.enrich_vacancies, account_id, resume_id, limit)
        return res
    except Exception as e:
        return _vault_error(e)


@app.post("/api/careers/apply")
async def careers_apply(request: Request):
    body = await request.json()
    account_id = int(body.get("account_id") or 0)
    resume_id = body.get("resume_id")
    job = body.get("job") or {}
    with_cover = bool(body.get("with_cover"))
    cover_text = body.get("cover_text")
    try:
        res = await asyncio.to_thread(
            career_mod.apply_to_vacancy,
            account_id, job, resume_id, with_cover, cover_text)
        return res
    except Exception as e:
        return _vault_error(e)


@app.post("/api/careers/cover-letter")
async def careers_cover_letter(request: Request):
    body = await request.json()
    account_id = int(body.get("account_id") or 0)
    resume_id = body.get("resume_id")
    job = body.get("job") or {}
    try:
        letter = await asyncio.to_thread(
            career_mod.generate_cover_letter, account_id, resume_id, job)
        return {"ok": True, "letter": letter}
    except Exception as e:
        return _vault_error(e)


# ── Automation (chat check) routes ─────────────────────────────

@app.post("/api/automation/check-chats")
async def automation_check_chats(request: Request):
    body = await request.json()
    account_id = int(body.get("account_id") or 0)
    with_ai = bool(body.get("with_ai", True))
    site_url = (body.get("site_url") or "").strip()
    try:
        res = await asyncio.to_thread(
            automation_mod.check_chats, account_id, site_url, None, with_ai)
        return res
    except Exception as e:
        return _vault_error(e)


@app.get("/api/automation/status")
async def automation_status():
    st = await asyncio.to_thread(automation_mod.automation_status)
    return {"ok": True, **st}


@app.post("/api/automation/cancel")
async def automation_cancel():
    res = await asyncio.to_thread(automation_mod.cancel_automation)
    return res


@app.post("/api/automation/auto-answer-all")
async def automation_auto_answer_all(request: Request):
    body = await request.json()
    account_id = int(body.get("account_id", 0))
    resume_id = body.get("resume_id")
    dialog_urls = body.get("dialogs") or []
    max_dialogs = int(body.get("max_dialogs", 0) or 0)
    quiet_minutes = int(body.get("quiet_minutes", 60) or 60)
    tg_notify = bool(body.get("tg_notify", False))
    res = await asyncio.to_thread(
        automation_mod.auto_answer_all,
        account_id, dialog_urls, resume_id,
        max_dialogs, quiet_minutes, tg_notify)
    return res


@app.post("/api/automation/auto-answer")
async def automation_auto_answer(request: Request):
    body = await request.json()
    account_id = int(body.get("account_id", 0))
    dialog_url = str(body.get("dialog_url", ""))
    resume_id = body.get("resume_id")
    res = await asyncio.to_thread(automation_mod.auto_answer_dialog,
                                   account_id, dialog_url, resume_id)
    return res


# ── Auto-scan pipeline routes ────────────────────────────────

@app.post("/api/automation/auto-scan")
async def automation_auto_scan(request: Request):
    body = await request.json()
    account_id = int(body.get("account_id", 0))
    resume_id = body.get("resume_id")
    max_jobs = int(body.get("max_jobs", 30) or 30)
    rate_limit = int(body.get("rate_limit", 10) or 10)
    apply_count = int(body.get("apply_count", 0) or 0)
    with_cover = bool(body.get("with_cover", True))
    interval_min = int(body.get("interval_min", 0) or 0)
    repeat = int(body.get("repeat", 1) or 1)
    tg_notify = bool(body.get("tg_notify", False))
    site_url = str(body.get("site_url", ""))
    res = await asyncio.to_thread(
        automation_mod.auto_scan_pipeline,
        account_id, resume_id, max_jobs, rate_limit,
        apply_count, with_cover, interval_min, repeat,
        tg_notify, site_url)
    return res


@app.get("/api/automation/auto-scan/status")
async def automation_auto_scan_status():
    st = await asyncio.to_thread(automation_mod._auto_scan_status)
    return {"ok": True, **st}


@app.post("/api/automation/auto-scan/cancel")
async def automation_auto_scan_cancel():
    res = await asyncio.to_thread(automation_mod._auto_scan_cancel)
    return res


# ── Static UI ─────────────────────────────────────────────────
UI_DIR = PLUGIN_DIR / "ui"

@app.middleware("http")
async def no_cache(request, call_next):
    """Add no-cache headers for ALL requests (incl. root /index.html) so edits are picked up immediately."""
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response

app.mount("/", StaticFiles(directory=UI_DIR, html=True), name="ui")

# ── Entrypoint ─────────────────────────────────────────────────

def _run(port: int):
    """Run uvicorn on the given port, blocking."""
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def main():
    # Start the server IMMEDIATELY. The port file is written first so the
    # Uni-Hub UI (which polls it) can load in ~1-2 s instead of waiting for
    # pip / playwright to finish. Dependency installation runs in a
    # background daemon thread and is visible via /api/deps-status.
    port = None
    if PORT_FILE.exists():
        try:
            candidate = int(PORT_FILE.read_text().strip())
            if is_port_free(candidate):
                port = candidate
        except (ValueError, OSError):
            port = None
    if port is None:
        port = find_free_port()

    PORT_FILE.write_text(str(port))

    token = secrets.token_urlsafe(24)
    TOKEN_FILE.write_text(token)

    # init the SQLite vault (sites / accounts / cookies)
    vault_mod._init()
    wb_mod._init()
    resume_mod._init()
    career_mod._init()

    _start_deps_install_thread()
    _run(port)


def _start_deps_install_thread():
    """Kick off pip / playwright install in the background, non-blocking."""
    import deps_check as _deps

    def _worker():
        try:
            # Phase 1: pip-install any missing packages. On the embedded
            # runtime this is a fast no-op (all 8 already in Lib/site-packages).
            _deps.PHASE = "pip"
            missing = _deps.ensure_deps()
            if not missing:
                # Phase 2: download Chromium for Playwright. This is the slow
                # part (~150 MB) and the only reason the banner was lingering.
                _deps.PHASE = "browser"
                _deps.ensure_playwright_browsers()
            # Done — the banner should hide immediately (packages are ready;
            # even if the browser is still finishing, the plugin is usable).
            _deps.PHASE = "ready"
            _deps.INSTALLING = False
        except Exception as exc:  # pragma: no cover - install failures are surfaced via /api/deps-status
            import traceback as _tb

            _deps.LAST_ERROR = f"{exc}\n{_tb.format_exc()}"
            _deps.PHASE = "error"
            _deps.INSTALLING = False

    if _deps.INSTALLING:
        return  # already running from a previous spawn
    _deps.INSTALLING = True
    _deps.PHASE = "pip"
    t = threading.Thread(target=_worker, name="deps-install", daemon=True)
    t.start()


if __name__ == "__main__":
    main()
