/* Search Work — Plugin UI */

// ── Hub theme sync — plugin PULLS from hub parent ───────────────
// Two transport paths, tried in order:
//   1. Same-origin (plugin:// or dev server) → direct
//      window.parent.__getHubTheme() call.
//   2. Cross-origin (http://127.0.0.1:port) → postMessage
//      'uni-hub-theme-request' / 'uni-hub-theme' round-trip.
function _applyHubTheme(t) {
  if (!t) return;
  const root = document.documentElement;
  if (t.colors) {
    for (const [k, v] of Object.entries(t.colors)) {
      if (v != null && v !== '') root.style.setProperty('--' + k, v);
    }
  }
  if (t.fonts) {
    if (t.fonts.heading) root.style.setProperty('--font-heading', t.fonts.heading);
    if (t.fonts.body) root.style.setProperty('--font-body', t.fonts.body);
    if (t.fonts.headingSize) root.style.setProperty('--fs-heading', t.fonts.headingSize + 'px');
    if (t.fonts.bodySize) root.style.setProperty('--fs-body', t.fonts.bodySize + 'px');
  }
}

function _pullHubTheme() {
  // Path 1: same-origin direct access.
  try {
    const parent = window.parent;
    if (parent && parent !== window && typeof parent.__getHubTheme === 'function') {
      _applyHubTheme(parent.__getHubTheme());
      return;
    }
  } catch (_) { /* cross-origin — fall through to postMessage */ }

  // Path 2: cross-origin postMessage round-trip.
  try {
    const parent = window.parent;
    if (parent && parent !== window) {
      parent.postMessage({ type: 'uni-hub-theme-request' }, '*');
    }
  } catch (_) { /* standalone — ignore */ }
}

// Handle the hub's 'uni-hub-theme' reply (postMessage transport).
window.addEventListener('message', (e) => {
  let d = e.data;
  if (typeof d === 'string') { try { d = JSON.parse(d); } catch (_) { return; } }
  if (!d || d.type !== 'uni-hub-theme') return;
  _applyHubTheme(d);
});

// Initial pull + periodic re-poll
_pullHubTheme();
setInterval(_pullHubTheme, 3000);

// ── Detect port/token from URL query params ──
// Uni-Hub passes ?port=X&token=Y when embedding in iframe
const params = new URLSearchParams(window.location.search);
const PORT = params.get('port');
const TOKEN = params.get('token');

// If we're at /panel/<id> AND the query has ?open=1, remember it for auto-open.
// A plain refresh on /panel/<id> must NOT re-open the panel.
let panelAccountId = null;
const panelMatch = window.location.pathname.match(/^\/panel\/(\d+)$/);
if (panelMatch && new URLSearchParams(window.location.search).get('open') === '1') {
  panelAccountId = parseInt(panelMatch[1], 10);
}

function apiUrl(path) {
  const base = PORT ? `http://127.0.0.1:${PORT}` : '';
  return `${base}${path}`;
}

// ── Styled confirm dialog (replaces native window.confirm) ──────────
// Usage: const ok = await wsConfirm('Delete this account?');  // → boolean
function wsConfirm(message, title) {
  return new Promise((resolve) => {
    let modal = document.getElementById('ws-confirm-modal');
    if (!modal) { resolve(true); return; } // fall back: allow if no modal
    const text = document.getElementById('ws-confirm-text');
    const tEl = document.getElementById('ws-confirm-title');
    const okBtn = document.getElementById('ws-confirm-ok');
    const cancelBtn = document.getElementById('ws-confirm-cancel');
    const closeBtn = document.getElementById('ws-confirm-close');
    if (text) text.textContent = message;
    if (tEl) tEl.textContent = title || 'Confirm';
    modal.hidden = false;

    let settled = false;
    const done = (val) => {
      if (settled) return;
      settled = true;
      modal.hidden = true;
      okBtn.removeEventListener('click', onOk);
      cancelBtn.removeEventListener('click', onCancel);
      closeBtn.removeEventListener('click', onCancel);
      document.removeEventListener('keydown', onKey);
      resolve(val);
    };
    const onOk = () => done(true);
    const onCancel = () => done(false);
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); done(false); }
      else if (e.key === 'Enter') { e.preventDefault(); done(true); }
    };
    okBtn.addEventListener('click', onOk);
    cancelBtn.addEventListener('click', onCancel);
    closeBtn.addEventListener('click', onCancel);
    document.addEventListener('keydown', onKey);
    okBtn.focus();
  });
}


async function apiGet(path) {
  const r = await fetch(apiUrl(path));
  if (!r.ok) throw new Error(`GET ${path}: ${r.status}`);
  return r.json();
}

async function apiPut(path, body) {
  const r = await fetch(apiUrl(path), {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`PUT ${path}: ${r.status}`);
  return r.json();
}

async function apiPost(path, body) {
  const r = await fetch(apiUrl(path), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  return r.json();
}

// ── Navigation ──
const navItems = document.querySelectorAll('.p-rail-item[data-page]');
const pages = document.querySelectorAll('.p-page');

// Persist + restore page nav state
const PAGE_STATE_KEY = 'sw-page-state';

navItems.forEach((item) => {
  item.addEventListener('click', () => {
    const target = item.dataset.page;
    pages.forEach((p) => p.classList.toggle('active', p.id === `p-${target}`));
    navItems.forEach((n) => n.classList.toggle('active', n === item));
    try { localStorage.setItem(PAGE_STATE_KEY, target); } catch (_) {}
    if (target === 'dashboard') loadDashboard();
  });
});

// Restore last page on load
(function restorePageState() {
  try {
    const last = localStorage.getItem(PAGE_STATE_KEY);
    if (last && last !== 'home') {
      const item = document.querySelector(`.p-rail-item[data-page="${last}"]`);
      if (item) item.click();
    }
  } catch (_) {}
})();

// ── Dashboard ──
function openPanelForAccount(acc) {
  // Navigate into the account's panel. Works for per-account and site-row opens.
  if (!acc) return;
  wsOpen({
    id: acc.id,
    site_id: acc.site_id != null ? acc.site_id : null,
    label: acc.label || acc.username || ('Account #' + acc.id),
    username: acc.username || '',
    cookie_count: 0,
  });
}

function renderDashAccountCard(acc) {
  const core = document.createElement('div');
  core.className = 'p-dash-acc-core';
  core.innerHTML = `
    <div class="p-dash-acc-head">
      <span class="p-dash-acc-name">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="16" height="16"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/></svg>
        ${acc.username || acc.label || ('Account #' + acc.id)}
      </span>
      <button class="p-dash-open-btn" data-acc-id="${acc.id}">
        <span>Open panel</span>
        <span class="p-dash-open-arrow"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" width="13" height="13"><path d="M5 12h14"/><path d="M13 6l6 6-6 6"/></svg></span>
      </button>
    </div>
    <div class="p-dash-acc-stats">
      <span class="p-dash-mini-stat"><b>${acc.resumes ?? 0}</b> resumes</span>
      <span class="p-dash-mini-stat"><b>${acc.jobs ?? 0}</b> vacancies</span>
      <span class="p-dash-mini-stat"><b>${acc.rated ?? 0}</b> rated</span>
      <span class="p-dash-mini-stat p-dash-ms-accent"><b>${acc.applied ?? 0}</b> applied</span>
      <span class="p-dash-mini-stat"><b>${acc.runs ?? 0}</b> scans</span>
    </div>`;
  const shell = document.createElement('div');
  shell.className = 'p-dash-acc-card';
  shell.appendChild(core);
  shell.addEventListener('click', (e) => {
    if (e.target.closest('.p-dash-open-btn') || true) openPanelForAccount(acc);
  });
  return shell;
}

async function loadDashboard() {
  const empty = document.getElementById('dashboard-empty');
  const bento = document.getElementById('dashboard-stats');
  const chatsEl = document.getElementById('dashboard-chats');
  const accountsEl = document.getElementById('dashboard-accounts');
  const sitesEl = document.getElementById('dashboard-sites');
  if (!empty) return;
  empty.hidden = false;
  empty.querySelector('.p-empty-hint').textContent = 'Loading stats…';
  try {
    const r = await apiGet('/api/dashboard');
    if (!r.ok) throw new Error(r.error || 'load failed');
    empty.hidden = true;
    if (bento) bento.hidden = false;
    const setVal = (id, val) => { const el = document.getElementById(id); if (el) el.textContent = String(val ?? 0); };
    setVal('dash-sites', r.total_sites);
    setVal('dash-accounts', r.total_accounts);
    setVal('dash-resumes', r.total_resumes);
    setVal('dash-jobs', r.total_jobs);
    setVal('dash-rated', r.total_rated);
    setVal('dash-applied', r.total_applied);

    // Messaging stats
    const cs = r.chat_stats || {};
    if (chatsEl) {
      chatsEl.hidden = false;
      setVal('dash-dialogs', cs.dialogs ?? 0);
      setVal('dash-unread', cs.unread ?? 0);
      setVal('dash-rejections', cs.rejections ?? 0);
      setVal('dash-interviews', cs.interviews ?? 0);
      setVal('dash-waiting', cs.waiting ?? 0);
    }

    // Per-account breakdown
    if (accountsEl) {
      const list = document.getElementById('dashboard-account-list');
      if (list && r.per_account && r.per_account.length) {
        accountsEl.hidden = false;
        list.innerHTML = '';
        for (const acc of r.per_account) list.appendChild(renderDashAccountCard(acc));
      } else {
        list.innerHTML = '<p style="font-size:12px;color:var(--color-text-dim)">No accounts yet.</p>';
        accountsEl.hidden = false;
      }
    }

    // Per-site detail
    if (sitesEl) {
      const sitesList = document.getElementById('dashboard-sites-list');
      if (sitesList) {
        const sites = await apiGet('/api/sites');
        const siteList = sites.sites || [];
        if (siteList.length) {
          sitesEl.hidden = false;
          sitesList.innerHTML = '';
          for (const s of siteList) {
            const accs = await apiGet(`/api/sites/${s.id}/accounts`);
            const accList = accs.accounts || [];
            const core = document.createElement('div');
            core.className = 'p-dash-site-core';
            core.innerHTML = `
              <div class="p-dash-site-head">
                <span class="p-dash-site-name">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="16" height="16"><circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3a15 15 0 0 1 0 18 15 15 0 0 1 0-18z"/></svg>
                  ${s.name || s.label || s.domain || ('Site #' + s.id)}
                </span>
                <span class="p-dash-site-count">${accList.length} account${accList.length === 1 ? '' : 's'}</span>
              </div>
              <div class="p-dash-site-body"></div>`;
            const body = core.querySelector('.p-dash-site-body');
            for (const a of accList) {
              const row = document.createElement('div');
              row.className = 'p-dash-site-acc';
              row.innerHTML = `<span class="p-dash-site-acc-name">${a.username || a.label || ('Account #' + a.id)}</span>`;
              const ob = document.createElement('button');
              ob.className = 'p-dash-open-btn';
              ob.innerHTML = `<span>Open</span><span class="p-dash-open-arrow"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" width="12" height="12"><path d="M5 12h14"/><path d="M13 6l6 6-6 6"/></svg></span>`;
              ob.addEventListener('click', (e) => {
                e.stopPropagation();
                openPanelForAccount({ ...a, site_id: s.id });
              });
              row.appendChild(ob);
              body.appendChild(row);
            }
            const shell = document.createElement('div');
            shell.className = 'p-dash-site-card';
            shell.appendChild(core);
            sitesList.appendChild(shell);
          }
        } else {
          sitesList.innerHTML = '<p style="font-size:12px;color:var(--color-text-dim)">No sites yet.</p>';
          sitesEl.hidden = false;
        }
      }
    }
  } catch (e) {
    if (empty) {
      empty.hidden = false;
      empty.querySelector('.p-empty-text').textContent = 'Dashboard';
      empty.querySelector('.p-empty-hint').textContent = 'Error: ' + (e.message || e);
    }
  }
}

// Dashboard stat cell click → open the matching panel/section
document.querySelectorAll('.p-dash-bento-cell[data-dash-open], .p-dash-m-cell[data-dash-open]').forEach((cell) => {
  cell.addEventListener('click', () => {
    const target = cell.dataset.dashOpen;
    // Messaging cells: jump to Automation tab in the active panel context
    const mTargets = ['dialogs', 'unread', 'rejections', 'interviews', 'waiting'];
    const sectionMap = {
      sites: 'dashboard-sites',
      accounts: 'dashboard-accounts',
      resumes: 'dashboard-accounts',
      jobs: 'dashboard-accounts',
      rated: 'dashboard-accounts',
      applied: 'dashboard-accounts',
    };
    if (mTargets.includes(target)) {
      // Switch to Automation tab if a panel is open; else scroll to messaging section
      const autoTab = document.querySelector('.ws-rail-item[data-tab="automation"]');
      if (autoTab && wsAccount) {
        autoTab.click();
      }
      return;
    }
    const el = document.getElementById(sectionMap[target] || 'dashboard-accounts');
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
});

// ── Load saved settings into form ──
async function loadSettings() {
  try {
    const cfg = await apiGet('/api/config');
    if (cfg.tg) {
      document.getElementById('tg-token').value = cfg.tg.token || '';
      document.getElementById('tg-chat-id').value = cfg.tg.chat_id || '';
      const level = cfg.tg.report_level || 'brief';
      document.querySelector(`input[name="report-level"][value="${level}"]`).checked = true;
    }
    if (cfg.ai) {
      document.getElementById('ai-base-url').value = cfg.ai.base_url || '';
      document.getElementById('ai-api-key').value = cfg.ai.api_key || '';
      document.getElementById('ai-model').value = cfg.ai.model || '';
    }
  } catch (e) {
    console.warn('[search-work] Failed to load settings:', e);
  }
}

// ── Backend status ──
async function checkBackend() {
  const portInput = document.getElementById('backend-port-input');
  const portCurrent = document.getElementById('backend-port-current');
  const statusEl = document.getElementById('backend-status');
  statusEl.textContent = 'Checking…';
  statusEl.className = 'p-status loading';
  try {
    const h = await apiGet('/api/health');
    if (h.ok) {
      statusEl.textContent = 'Connected ✓';
      statusEl.className = 'p-status ok';
      // Fetch port from /api/info
      try {
        const info = await apiGet('/api/info');
        if (info.port) {
          portCurrent.textContent = info.port;
          if (portInput) {
            portInput.value = info.port;
          }
        }
      } catch (_) { /* port display stays as URL param */ }
    } else {
      statusEl.textContent = 'Backend not ready';
      statusEl.className = 'p-status err';
    }
  } catch (e) {
    statusEl.textContent = 'Disconnected';
    statusEl.className = 'p-status err';
  }
}

// ── Restart backend / apply port button ──
document.getElementById('btn-restart-backend')?.addEventListener('click', async () => {
  const btn = document.getElementById('btn-restart-backend');
  const status = document.getElementById('backend-restart-status');
  const portInput = document.getElementById('backend-port-input');
  const port = portInput?.value ? parseInt(portInput.value, 10) : null;

  if (port && (port < 1024 || port > 65535)) {
    status.textContent = 'Port must be 1024–65535';
    status.className = 'p-status err';
    return;
  }

  btn.disabled = true;
  status.textContent = port ? `Applying port ${port} & restarting…` : 'Restarting…';
  status.className = 'p-status loading';

  try {
    // POST /api/restart with optional port
    const payload = port ? { port } : {};
    const res = await apiPost('/api/restart', payload);
    if (res.ok) {
      status.textContent = res.message || 'Restarted';
      status.className = 'p-status ok';
      // After a port change the browser origin changes — reload after a beat
      setTimeout(() => {
        if (port && port !== parseInt(document.getElementById('backend-port-current')?.textContent || '0', 10)) {
          window.location.href = `http://127.0.0.1:${port}`;
        } else {
          checkBackend();
        }
      }, 900);
    } else {
      status.textContent = res.message || 'Restart failed';
      status.className = 'p-status err';
    }
  } catch (e) {
    status.textContent = e.message;
    status.className = 'p-status err';
  } finally {
    btn.disabled = false;
  }
});

// ── Mask (show/hide) buttons ──
document.querySelectorAll('.p-mask-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    const target = document.getElementById(btn.dataset.maskTarget);
    if (!target) return;
    const isPassword = target.type === 'password';
    target.type = isPassword ? 'text' : 'password';
    // Toggle the two eye icons
    const wrap = btn.closest('.p-input-wrap');
    if (wrap) {
      const eyeOff = wrap.querySelector('.p-eye-off');
      const eyeOn = wrap.querySelector('.p-eye-on');
      if (eyeOff && eyeOn) {
        eyeOff.style.display = isPassword ? 'none' : '';
        eyeOn.style.display = isPassword ? '' : 'none';
      }
    }
  });
});

// ── Port increment / decrement buttons ──
function adjustPort(delta) {
  const input = document.getElementById('backend-port-input');
  if (!input) return;
  let v = parseInt(input.value, 10);
  if (isNaN(v)) v = 56649;
  v = Math.max(1024, Math.min(65535, v + delta));
  input.value = v;
}
document.getElementById('port-inc')?.addEventListener('click', () => adjustPort(1));
document.getElementById('port-dec')?.addEventListener('click', () => adjustPort(-1));

// ── Collect current form values (per section) ──
// NOTE: only include non-empty fields so an untouched/blank field never
// overwrites a previously-saved value on partial save.
function collectTg() {
  const level = document.querySelector('input[name="report-level"]:checked')?.value || 'brief';
  const out = { report_level: level };
  const token = document.getElementById('tg-token').value.trim();
  const chatId = document.getElementById('tg-chat-id').value.trim();
  if (token) out.token = token;
  if (chatId) out.chat_id = chatId;
  return { tg: out };
}

function collectAi() {
  const out = {};
  const baseUrl = document.getElementById('ai-base-url').value.trim();
  const apiKey = document.getElementById('ai-api-key').value.trim();
  const model = document.getElementById('ai-model').value.trim();
  if (baseUrl) out.base_url = baseUrl;
  if (apiKey) out.api_key = apiKey;
  if (model) out.model = model;
  // Per-site overrides are now managed inline on each account row in Home
  return { ai: out };
}

// (Per-site AI overrides now live inline on each account row in Home — see buildAccountRow)

// ── Per-card save: TG ──
document.getElementById('btn-tg-save')?.addEventListener('click', async () => {
  const btn = document.getElementById('btn-tg-save');
  const token = document.getElementById('tg-token').value.trim();
  const chatId = document.getElementById('tg-chat-id').value.trim();
  // Basic validation: token format (digits:chars), chat_id numeric
  if (token && !/^\d+:/.test(token)) {
    alert('Bot Token must look like "123456789:ABC…" (digits + colon + secret)');
    return;
  }
  if (chatId && !/^-?\d+$/.test(chatId)) {
    alert('Chat ID must be a number (e.g. -1001234567890)');
    return;
  }
  btn.disabled = true;
  const original = btn.textContent;
  btn.textContent = 'Saving…';
  try {
    await apiPut('/api/config', collectTg());
    btn.textContent = 'Saved ✓';
    setTimeout(() => { btn.textContent = original; }, 1200);
  } catch (e) {
    btn.textContent = original;
    alert(`Failed to save TG settings: ${e.message}`);
  } finally {
    btn.disabled = false;
  }
});

// ── Per-card save: AI ──
document.getElementById('btn-ai-save')?.addEventListener('click', async () => {
  const btn = document.getElementById('btn-ai-save');
  const baseUrl = document.getElementById('ai-base-url').value.trim();
  if (baseUrl) {
    try { new URL(baseUrl); } catch (_) {
      alert('Base URL must be a valid URL (e.g. https://api.openai.com/v1)');
      return;
    }
  }
  btn.disabled = true;
  const original = btn.textContent;
  btn.textContent = 'Saving…';
  try {
    await apiPut('/api/config', collectAi());
    btn.textContent = 'Saved ✓';
    setTimeout(() => { btn.textContent = original; }, 1200);
  } catch (e) {
    btn.textContent = original;
    alert(`Failed to save AI settings: ${e.message}`);
  } finally {
    btn.disabled = false;
  }
});

// ── Test TG bot ──
document.getElementById('btn-tg-test')?.addEventListener('click', async () => {
  const status = document.getElementById('tg-test-status');
  const token = document.getElementById('tg-token').value.trim();
  const chatId = document.getElementById('tg-chat-id').value.trim();
  const level = document.querySelector('input[name="report-level"]:checked')?.value || 'brief';

  if (!token || !chatId) {
    status.textContent = 'Enter token and chat ID first';
    status.className = 'p-status err';
    return;
  }

  status.textContent = 'Sending test…';
  status.className = 'p-status loading';

  try {
    const res = await apiPost('/api/tg/test', { token, chat_id: chatId, report_level: level });
    if (res.ok) {
      status.textContent = res.message;
      status.className = 'p-status ok';
    } else {
      status.textContent = res.message;
      status.className = 'p-status err';
    }
  } catch (e) {
    status.textContent = e.message;
    status.className = 'p-status err';
  }
});

// ── TG bot start / stop ──
async function loadTgBotStatus() {
  const el = document.getElementById('tg-bot-status');
  try {
    const r = await (await fetch(`/api/tg/bot-status`)).json();
    if (r.running) {
      el.textContent = `● Running (${r.username || 'bot'})`;
      el.className = 'p-status ok';
      document.getElementById('btn-tg-bot-start').textContent = '● Running';
      document.getElementById('btn-tg-bot-start').disabled = true;
      document.getElementById('btn-tg-bot-stop').disabled = false;
    } else {
      el.textContent = '○ Stopped';
      el.className = 'p-status';
      document.getElementById('btn-tg-bot-start').textContent = '▶ Start bot';
      document.getElementById('btn-tg-bot-start').disabled = false;
      document.getElementById('btn-tg-bot-stop').disabled = true;
    }
  } catch (_) {
    el.textContent = '○ Backend offline';
    el.className = 'p-status';
  }
}
document.getElementById('btn-tg-bot-start')?.addEventListener('click', async () => {
  const el = document.getElementById('tg-bot-status');
  el.textContent = 'Starting…'; el.className = 'p-status loading';
  try {
    const r = await apiPost('/api/tg/bot-start', {});
    if (r.ok) { el.textContent = '● Started'; el.className = 'p-status ok'; }
    else { el.textContent = r.error || 'Failed'; el.className = 'p-status err'; }
  } catch (e) { el.textContent = e.message; el.className = 'p-status err'; }
  setTimeout(loadTgBotStatus, 1200);
});
document.getElementById('btn-tg-bot-stop')?.addEventListener('click', async () => {
  const el = document.getElementById('tg-bot-status');
  el.textContent = 'Stopping…'; el.className = 'p-status loading';
  try {
    const r = await apiPost('/api/tg/bot-stop', {});
    el.textContent = '○ Stopped'; el.className = 'p-status';
  } catch (e) { el.textContent = e.message; el.className = 'p-status err'; }
  setTimeout(loadTgBotStatus, 500);
});
loadTgBotStatus();

// ── Test AI model ──
document.getElementById('btn-ai-test')?.addEventListener('click', async () => {
  const status = document.getElementById('ai-test-status');
  const baseUrl = document.getElementById('ai-base-url').value.trim();
  const apiKey = document.getElementById('ai-api-key').value.trim();
  const model = document.getElementById('ai-model').value.trim();

  if (!baseUrl || !model) {
    status.textContent = 'Enter Base URL and Model first';
    status.className = 'p-status err';
    return;
  }

  status.textContent = 'Testing…';
  status.className = 'p-status loading';

  try {
    const res = await apiPost('/api/ai/test', { base_url: baseUrl, api_key: apiKey, model });
    if (res.ok) {
      status.textContent = `OK — ${res.model || model} responded: "${res.response}"`;
      status.className = 'p-status ok';
    } else {
      status.textContent = res.message || `HTTP ${res.status}`;
      status.className = 'p-status err';
    }
  } catch (e) {
    status.textContent = e.message;
    status.className = 'p-status err';
  }
});

// ── Vault: sites / accounts / cookies ─────────────────────────
let activeLoginSession = null;

async function apiPostExpect(path, body) {
  const r = await fetch(apiUrl(path), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body ?? {}),
  });
  if (!r.ok) throw new Error(`POST ${path}: ${r.status}`);
  return r.json();
}

async function apiDelete(path) {
  const r = await fetch(apiUrl(path), { method: 'DELETE' });
  if (!r.ok) throw new Error(`DELETE ${path}: ${r.status}`);
  return r.json();
}

function setConnectStatus(text, cls = '') {
  const el = document.getElementById('site-connect-status');
  if (!el) return;
  el.textContent = text || '';
  el.className = 'p-status' + (cls ? ' ' + cls : '');
}

async function loadSites() {
  const homeList = document.getElementById('sites-list');
  const vaultList = document.getElementById('vault-list');
  if (!homeList || !vaultList) return;
  try {
    const data = await apiGet('/api/sites');
    const sites = data.sites || [];
    homeList.innerHTML = '';
    vaultList.innerHTML = '';

    if (!sites.length) {
      homeList.innerHTML =
        '<p class="p-vault-empty">No sites yet. Connect one above.</p>';
      vaultList.innerHTML =
        '<p class="p-vault-empty">Vault is empty. Connect a site from the Home page first.</p>';
      return;
    }

    for (const s of sites) {
      const accounts = (
        await apiGet(`/api/sites/${s.id}/accounts`).catch(() => ({ accounts: [] }))
      ).accounts || [];
      homeList.appendChild(buildSitePanel(s, accounts, false));
      vaultList.appendChild(buildSitePanel(s, accounts, true));
    }
  } catch (e) {
    homeList.innerHTML = `<p class="p-vault-empty p-status err">${e.message}</p>`;
  }
}

function buildSitePanel(site, accounts, isVault) {
  const card = document.createElement('div');
  card.className = 'p-section p-site-panel' + (site.accounts > 0 ? ' has-accounts' : '');
  card.dataset.siteId = site.id;

  const head = document.createElement('div');
  head.className = 'p-site-head';
  const titleIcon = document.createElement('svg');
  titleIcon.setAttribute('class', 'p-card-icon');
  titleIcon.setAttribute('data-kfx', 'globe');
  titleIcon.setAttribute('data-size', '16');
  titleIcon.setAttribute('viewBox', '0 0 24 24');
  titleIcon.setAttribute('width', '16');
  titleIcon.setAttribute('height', '16');
  head.appendChild(titleIcon);

  const domain = document.createElement('span');
  domain.className = 'p-site-domain';
  domain.textContent = site.domain;
  head.appendChild(domain);

  if (site.title && site.title !== site.domain) {
    const t = document.createElement('span');
    t.className = 'p-site-title';
    t.textContent = site.title;
    head.appendChild(t);
  }

  const count = document.createElement('span');
  count.className = 'p-site-count';
  count.textContent = `${site.accounts || accounts.length} account${
    (site.accounts || accounts.length) === 1 ? '' : 's'
  }`;
  head.appendChild(count);

  const delSite = document.createElement('button');
  delSite.className = 'p-btn p-btn-ghost p-btn-small p-site-del';
  delSite.textContent = 'Remove';
  delSite.addEventListener('click', async () => {
    if (!(await wsConfirm(`Remove ${site.domain} and all its accounts?`, 'Remove site'))) return;
    delSite.disabled = true;
    try {
      await apiDelete(`/api/sites/${site.id}`);
      loadSites();
    } catch (e) {
      alert(`Failed to remove site: ${e.message}`);
      delSite.disabled = false;
    }
  });
  head.appendChild(delSite);
  card.appendChild(head);

  const body = document.createElement('div');
  body.className = 'p-site-accounts';

  if (!accounts.length) {
    body.innerHTML = '<p class="p-account-empty">No accounts yet.</p>';
    card.appendChild(body);
    return card;
  }

  for (const a of accounts) {
    body.appendChild(buildAccountRow(a, isVault, site.domain));
  }
  card.appendChild(body);
  return card;
}

function buildAccountRow(acc, isVault, siteDomain) {
  const row = document.createElement('div');
  row.className = 'p-account-row';

  const label = document.createElement('span');
  label.className = 'p-account-label';
  label.textContent = acc.label || acc.username || 'account';
  row.appendChild(label);

  if (acc.username) {
    const u = document.createElement('span');
    u.className = 'p-account-user';
    u.textContent = acc.username;
    row.appendChild(u);
  }

  const cc = document.createElement('span');
  cc.className = 'p-account-cookies';
  cc.textContent = acc.has_cookie ? `${acc.cookie_count} cookies` : 'no cookies';
  row.appendChild(cc);

  if (acc.has_cookie) {
    const enter = document.createElement('button');
    enter.className = 'p-btn p-btn-ghost p-btn-small p-account-enter';
    enter.textContent = 'Open panel';
    enter.addEventListener('click', () => {
      // Navigate to the per-account panel endpoint
      const base = PORT ? `http://127.0.0.1:${PORT}` : '';
      window.location.href = `${base}/panel/${acc.id}?open=1`;
    });
    row.appendChild(enter);

    const relog = document.createElement('button');
    relog.className = 'p-btn p-btn-ghost p-btn-small p-account-relog';
    relog.textContent = 'Re-login';
    relog.title = 'Re-authenticate this account in a browser';
    relog.addEventListener('click', async () => {
      relog.disabled = true;
      relog.textContent = 'Opening browser…';
      try {
        const r = await apiPost(`/api/accounts/${acc.id}/re-login`, { timeout_s: 600 });
        if (!r.ok) { relog.textContent = 'Failed'; setTimeout(() => { relog.textContent = 'Re-login'; relog.disabled = false; }, 3000); return; }
        const sid = r.session_id;
        relog.textContent = 'Re-auth in browser →';
        relog.disabled = false;
        // Add a "Finish" button next to it
        const finish = document.createElement('button');
        finish.className = 'p-btn p-btn-primary p-btn-small';
        finish.textContent = 'Finish';
        finish.title = 'Capture new cookies and save';
        finish.addEventListener('click', async () => {
          finish.disabled = true;
          finish.textContent = 'Saving…';
          try {
            const fr = await apiPost(`/api/accounts/${acc.id}/re-login/${sid}/finish`, {});
            if (fr.ok) {
              relog.textContent = '✓ Cookies updated';
              finish.remove();
              setTimeout(() => { relog.textContent = 'Re-login'; }, 3000);
            } else {
              finish.textContent = 'Failed';
            }
          } catch (_) {
            finish.textContent = 'Err';
          }
          setTimeout(() => { finish.disabled = false; if (finish.isConnected) finish.textContent = 'Finish'; }, 2000);
        });
        row.appendChild(finish);
      } catch (e) {
        relog.textContent = 'Err: ' + (e.message || e);
      }
    });
    row.appendChild(relog);
  }

  // ── AI settings toggle (per-site optional override) ──
  if (acc.site_id != null) {
    const aiBtn = document.createElement('button');
    aiBtn.className = 'p-btn p-btn-ghost p-btn-small p-account-ai-btn';
    aiBtn.textContent = 'AI';
    aiBtn.title = 'Optional AI settings for this site (blank = use global)';
    row.appendChild(aiBtn);

    // Slide-out panel below the account row
    const aiPanel = document.createElement('div');
    aiPanel.className = 'p-account-ai-panel';
    aiPanel.innerHTML = `
      <div class="paip-head">
        <span class="paip-title">AI Settings</span>
        <button class="paip-close" title="Close">×</button>
      </div>
      <div class="paip-body">
        <div class="paip-field">
          <label>Base URL</label>
          <input type="text" class="paip-input paip-bu" placeholder="(use global)">
        </div>
        <div class="paip-field">
          <label>API Key</label>
          <input type="password" class="paip-input paip-ak" placeholder="(use global)">
        </div>
        <div class="paip-field">
          <label>Model</label>
          <input type="text" class="paip-input paip-md" placeholder="(use global)">
        </div>
      </div>
      <div class="paip-foot">
        <button class="p-btn p-btn-primary p-btn-small paip-save">Save</button>
        <button class="p-btn p-btn-ghost p-btn-small paip-clearbtn">Clear</button>
        <span class="paip-feedback"></span>
      </div>
    `;
    row.appendChild(aiPanel);

    aiBtn.addEventListener('click', async () => {
      if (aiPanel.classList.contains('open')) { aiPanel.classList.remove('open'); return; }
      try {
        const cfg = await apiGet('/api/config');
        const ov = (cfg.ai && cfg.ai.site_overrides && cfg.ai.site_overrides[String(acc.site_id)]) || {};
        aiPanel.querySelector('.paip-bu').value = ov.base_url || '';
        aiPanel.querySelector('.paip-ak').value = ov.api_key || '';
        aiPanel.querySelector('.paip-md').value = ov.model || '';
      } catch (_) {}
      aiPanel.classList.add('open');
    });

    aiPanel.querySelector('.paip-close').addEventListener('click', () => aiPanel.classList.remove('open'));

    aiPanel.querySelector('.paip-save').addEventListener('click', async () => {
      const bu = aiPanel.querySelector('.paip-bu').value.trim();
      const ak = aiPanel.querySelector('.paip-ak').value.trim();
      const md = aiPanel.querySelector('.paip-md').value.trim();
      const fb = aiPanel.querySelector('.paip-feedback');
      const btn = aiPanel.querySelector('.paip-save');
      btn.disabled = true;
      try {
        await apiPost('/api/ai/site-override', { site_id: acc.site_id, base_url: bu, api_key: ak, model: md });
        fb.textContent = '✓ Saved'; fb.className = 'paip-feedback ok';
        setTimeout(() => { fb.textContent = ''; }, 2000);
      } catch (e) {
        fb.textContent = 'Error'; fb.className = 'paip-feedback err';
      }
      btn.disabled = false;
    });

    aiPanel.querySelector('.paip-clearbtn').addEventListener('click', async () => {
      const fb = aiPanel.querySelector('.paip-feedback');
      const btn = aiPanel.querySelector('.paip-clearbtn');
      btn.disabled = true;
      try {
        await apiPost('/api/ai/site-override', { site_id: acc.site_id, base_url: '', api_key: '', model: '' });
        aiPanel.querySelector('.paip-bu').value = '';
        aiPanel.querySelector('.paip-ak').value = '';
        aiPanel.querySelector('.paip-md').value = '';
        fb.textContent = '✓ Cleared'; fb.className = 'paip-feedback ok';
        setTimeout(() => { fb.textContent = ''; }, 2000);
      } catch (_) {
        fb.textContent = 'Error'; fb.className = 'paip-feedback err';
      }
      btn.disabled = false;
    });
  }

  const del = document.createElement('button');
  del.className = 'p-btn p-btn-ghost p-btn-small p-account-del';
  del.textContent = '×';
  del.title = 'Delete account';
  del.addEventListener('click', async () => {
    if (!(await wsConfirm('Delete this account?', 'Delete account'))) return;
    del.disabled = true;
    del.style.opacity = '0.4';
    try {
      await apiDelete(`/api/accounts/${acc.id}`);
      await loadSites();
    } catch (e) {
      alert(`Failed to delete account: ${e.message}`);
    } finally {
      del.disabled = false;
      del.style.opacity = '';
    }
  });
  row.appendChild(del);
  return row;
}

// ── "Open site & login" + "Finish & save cookies" ──
document.getElementById('btn-site-open')?.addEventListener('click', async () => {
  const domain = document.getElementById('site-domain').value.trim().toLowerCase();
  const label = document.getElementById('site-label').value.trim();
  const openBtn = document.getElementById('btn-site-open');
  const doneBtn = document.getElementById('btn-site-done');

  if (!domain) {
    setConnectStatus('Enter a domain first', 'err');
    return;
  }
  // URL auto-derived from domain (no separate login-URL field).
  const url = domain.startsWith('http') ? domain : 'https://' + domain;
  openBtn.disabled = true;
  setConnectStatus('Creating site…', 'loading');

  try {
    const sres = await apiPost('/api/sites', { domain, url });
    if (!sres.ok) throw new Error(sres.message || 'failed to create site');
    const site_id = sres.site_id;

    const lres = await apiPostExpect('/api/login/start', {
      site_id,
      label,
      username: '',
      password: '',
      timeout_s: 600,
    });
    if (!lres.ok) throw new Error(lres.message || 'failed to open browser');

    activeLoginSession = lres.session_id;
    setConnectStatus('Browser open — log in, then Finish', 'ok');
    doneBtn.disabled = false;
    document.getElementById('btn-site-done')._site_id = site_id;
  } catch (e) {
    setConnectStatus(e.message, 'err');
  } finally {
    openBtn.disabled = false;
  }
});

document.getElementById('btn-site-done')?.addEventListener('click', async () => {
  if (!activeLoginSession) return;
  const doneBtn = document.getElementById('btn-site-done');
  const openBtn = document.getElementById('btn-site-open');
  doneBtn.disabled = true;
  openBtn.disabled = true;
  setConnectStatus('Saving cookies…', 'loading');
  try {
    const res = await apiPostExpect(`/api/login/${activeLoginSession}/finish`);
    if (!res.ok) throw new Error(res.message || 'finish failed');
    setConnectStatus(
      `Saved ${res.cookie_count || 0} cookies ✓`,
      'ok'
    );
    activeLoginSession = null;
    doneBtn.disabled = true;
    loadSites();
  } catch (e) {
    setConnectStatus(e.message, 'err');
    doneBtn.disabled = false;
    openBtn.disabled = false;
  }
});

// ── Workspace panel (open on "Enter") ─────────────────────────
const ws = document.getElementById('workspace');
const wsChatsList = document.getElementById('ws-chats-list');
const wsChatTitle = document.getElementById('ws-chat-title');
const wsChatBody = document.getElementById('ws-chat-body');
const wsChatInput = document.getElementById('ws-chat-input');
let wsAccount = null;
let wsChats = [];
let wsActiveChat = null;

let wsSiteWindowId = null; // open Playwright site window
let wsMsgId = 0; // counter for message ids

// Seed a "Main" + "Sub" chat per account — restored from localStorage if present.
const WS_CHATS_KEY = 'sw-work-chats';
const WS_ACTIVE_CHAT_KEY = 'sw-work-active-chat';

function wsSeedChats() {
  try {
    const saved = JSON.parse(localStorage.getItem(WS_CHATS_KEY) || 'null');
    if (Array.isArray(saved) && saved.length) {
      wsChats = saved;
      const activeId = localStorage.getItem(WS_ACTIVE_CHAT_KEY);
      wsActiveChat = wsChats.find(c => c.id === activeId) || wsChats[0];
      return;
    }
  } catch (_) { /* fall through to seed */ }
  wsChats = [
    { id: 'main', kind: 'main', name: 'Main', msgs: [] },
    { id: 'sub-' + Date.now(), kind: 'sub', name: 'Sub ' + new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }), msgs: [] },
  ];
  wsActiveChat = wsChats[0];
  wsSaveChats();
}

function wsSaveChats() {
  try {
    localStorage.setItem(WS_CHATS_KEY, JSON.stringify(wsChats));
    if (wsActiveChat) localStorage.setItem(WS_ACTIVE_CHAT_KEY, wsActiveChat.id);
  } catch (_) { /* storage full or unavailable */ }
}

function wsRenderChats() {
  wsChatsList.innerHTML = '';
  for (const c of wsChats) {
    const item = document.createElement('div');
    item.className = 'ws-chat-item' + (c === wsActiveChat ? ' active' : '');
    const badge = document.createElement('span');
    badge.className = 'ws-chat-badge';
    badge.textContent = c.kind === 'main' ? 'main' : 'sub';
    const name = document.createElement('span');
    name.className = 'ws-chat-name';
    name.textContent = c.name;
    name.title = 'Double-click to rename';
    name.addEventListener('dblclick', () => {
      const old = c.name;
      name.classList.add('editing');
      name.contentEditable = 'true';
      name.focus();
      document.getSelection().selectAllChildren(name);
      const finish = (save) => {
        const v = name.textContent.trim();
        name.classList.remove('editing');
        name.contentEditable = 'false';
        if (save && v) c.name = v;
        else c.name = old;
        wsSaveChats();
        wsRenderChats();
        if (c === wsActiveChat) wsChatTitle.textContent = c.name;
      };
      name.addEventListener('blur', () => finish(true), { once: true });
      name.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); name.blur(); }
        if (e.key === 'Escape') { name.textContent = old; name.blur(); }
      });
    });
    const del = document.createElement('button');
    del.className = 'ws-chat-del';
    del.title = 'Delete chat';
    del.innerHTML = '&times;';
    del.addEventListener('click', (e) => {
      e.stopPropagation();
      if (c.kind === 'main') { alert('Main chat cannot be deleted.'); return; }
      wsChats = wsChats.filter((x) => x !== c);
      if (wsActiveChat === c) wsActiveChat = wsChats[0];
      wsSaveChats();
      wsRenderChats();
      if (wsActiveChat) wsChatTitle.textContent = wsActiveChat.name;
    });
    item.addEventListener('click', () => {
      wsActiveChat = c;
      wsSaveChats();
      wsRenderChats();
      wsChatTitle.textContent = c.name;
      wsRenderChatBody();
    });
    item.appendChild(badge);
    item.appendChild(name);
    item.appendChild(del);
    wsChatsList.appendChild(item);
  }
}

// Icons for chat messages
const AVATAR_USER = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="18" height="18"><circle cx="12" cy="8" r="3.5"/><path d="M5 20c0-3.5 3-5.5 7-5.5s7 2 7 5.5"/></svg>';
const AVATAR_AI = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="18" height="18"><rect x="4" y="7" width="16" height="12" rx="2"/><circle cx="12" cy="3.5" r="1.25"/><path d="M12 4.75V7"/><circle cx="9" cy="13" r="1"/><circle cx="15" cy="13" r="1"/></svg>';

function wsMsgIcon(role) {
  return role === 'user' ? AVATAR_USER : AVATAR_AI;
}

// Build a collapsible "agent trace" block from a list of events.
// Events: agent_call, skill_call, skill_result, agent_result, final, error.
function wsBuildTrace(trace) {
  const wrap = document.createElement('div');
  wrap.className = 'ws-trace';

  const toggle = document.createElement('button');
  toggle.className = 'ws-trace-toggle';
  toggle.innerHTML = '<span>Agent trace</span><span class="ws-trace-caret">▸</span>';
  wrap.appendChild(toggle);

  const body = document.createElement('div');
  body.className = 'ws-trace-body';

  for (const ev of trace) {
    const row = document.createElement('div');
    row.className = 'ws-trace-row ' + ev.type;
    let label = '';
    if (ev.type === 'agent_call') {
      label = '🤖 Agent <b>' + escHtml(ev.agent) + '</b> — task: ' + escHtml(ev.task || '');
    } else if (ev.type === 'skill_call') {
      label = '⚙ <b>' + escHtml(ev.skill) + '</b> (' + escHtml(ev.kind || '') + ') ' +
        (ev.args ? escHtml(JSON.stringify(ev.args)) : '');
    } else if (ev.type === 'skill_result') {
      label = '↳ result: ' + escHtml(ev.summary || '');
    } else if (ev.type === 'agent_result') {
      label = '✓ Agent <b>' + escHtml(ev.agent) + '</b> done: ' + escHtml(ev.summary || '');
    } else if (ev.type === 'tool_result') {
      label = '↩ tool <b>' + escHtml(ev.tool) + '</b>: ' +
        escHtml(JSON.stringify(ev.result || {}).slice(0, 300));
    } else if (ev.type === 'final') {
      label = '★ final: ' + escHtml((ev.text || '').slice(0, 200));
    } else if (ev.type === 'error') {
      label = '✗ ' + escHtml(ev.message || 'error');
    }
    row.innerHTML = label;
    body.appendChild(row);
  }

  wrap.appendChild(body);
  toggle.addEventListener('click', () => {
    const open = body.style.display !== 'none';
    body.style.display = open ? 'none' : 'block';
    toggle.querySelector('.ws-trace-caret').textContent = open ? '▸' : '▾';
  });
  // start open by default
  body.style.display = 'block';
  toggle.querySelector('.ws-trace-caret').textContent = '▾';
  return wrap;
}

function escHtml(s) {
  return String(s || '').replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

function wsRenderChatBody() {
  wsChatBody.innerHTML = '';
  if (!wsActiveChat) return;
  if (!wsActiveChat.msgs.length) {
    const empty = document.createElement('div');
    empty.className = 'p-vault-empty';
    empty.style.textAlign = 'center';
    empty.style.margin = 'auto';
    empty.textContent = 'No messages yet.';
    wsChatBody.appendChild(empty);
    return;
  }
  for (const m of wsActiveChat.msgs) {
    const div = document.createElement('div');
    div.className = 'ws-msg ' + m.role;
    div.dataset.msgId = m.id;

    // Row 1: avatar (left) + name + action buttons (right)
    const head = document.createElement('div');
    head.className = 'ws-msg-head';
    const avatar = document.createElement('div');
    avatar.className = 'ws-msg-avatar ' + m.role;
    avatar.innerHTML = wsMsgIcon(m.role);
    head.appendChild(avatar);

    const label = document.createElement('span');
    label.className = 'ws-msg-label';
    label.textContent = m.role === 'user' ? 'You' : 'AI';
    head.appendChild(label);

    // Action buttons (per message) — always visible
    const actions = document.createElement('div');
    actions.className = 'ws-msg-actions';

    // Delete
    const delBtn = document.createElement('button');
    delBtn.className = 'ws-msg-action';
    delBtn.dataset.action = 'del';
    delBtn.title = 'Delete message';
    delBtn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="13" height="13"><path d="M5 7h14M10 7V5h4v2M8 7l1 12h6l1-12"/></svg>';
    delBtn.addEventListener('click', () => {
      wsActiveChat.msgs = wsActiveChat.msgs.filter((x) => x.id !== m.id);
      wsRenderChatBody();
    });
    actions.appendChild(delBtn);

    // Edit (user messages only)
    if (m.role === 'user') {
      const editBtn = document.createElement('button');
      editBtn.className = 'ws-msg-action';
      editBtn.title = 'Edit message (AI will regenerate)';
      editBtn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="13" height="13"><path d="M4 20h4L18 10l-4-4L4 16v4Z"/><path d="M13 7l4 4"/></svg>';
      editBtn.addEventListener('click', () => wsEditMessage(m));
      actions.appendChild(editBtn);
    }

    // Regenerate (assistant messages only)
    if (m.role === 'assistant') {
      const regenBtn = document.createElement('button');
      regenBtn.className = 'ws-msg-action';
      regenBtn.title = 'Regenerate response';
      regenBtn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="13" height="13"><path d="M21 12a9 9 0 1 1-3-6.7M21 3v6h-6"/></svg>';
      regenBtn.addEventListener('click', () => wsRegenerate(m));
      actions.appendChild(regenBtn);
    }

    head.appendChild(actions);
    div.appendChild(head);

    // Bubble
    const txt = document.createElement('div');
    txt.className = 'ws-msg-text';
    txt.textContent = m.text;
    if (m.role === 'user' && m.editing) {
      txt.contentEditable = 'true';
      txt.focus();
      document.getSelection().selectAllChildren(txt);
      const finish = (save) => {
        txt.contentEditable = 'false';
        const v = txt.textContent.trim();
        if (save && v) {
          m.text = v;
          // Regenerate the AI response based on the edited message
          wsRegenerateAfterEdit(m);
        }
        m.editing = false;
        wsRenderChatBody();
      };
      txt.addEventListener('blur', () => finish(true), { once: true });
      txt.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); txt.blur(); }
        if (e.key === 'Escape') { txt.textContent = m._origText; txt.blur(); }
      });
      m._origText = m.text;
    }
    div.appendChild(txt);

    // Agent trace (assistant messages that called agents/skills)
    if (m.role === 'assistant' && m.trace && m.trace.length) {
      div.appendChild(wsBuildTrace(m.trace));
    }

    // Actions taken by tool-call dispatcher (chat-with-tools)
    if (m.role === 'assistant' && m.actions && m.actions.length) {
      const acts = document.createElement('div');
      acts.className = 'ws-msg-actions-taken';
      const label = document.createElement('span');
      label.textContent = 'Actions:';
      acts.appendChild(label);
      for (const a of m.actions) {
        const chip = document.createElement('span');
        chip.className = 'ws-msg-action-chip';
        chip.textContent = a;
        acts.appendChild(chip);
      }
      div.appendChild(acts);
    }

    wsChatBody.appendChild(div);
  }
  wsChatBody.scrollTop = wsChatBody.scrollHeight;
}

// Regenerate the assistant reply that follows this user message (real AI)
function wsRegenerateAfterEdit(userMsg) {
  const msgs = wsActiveChat.msgs;
  const idx = msgs.findIndex((x) => x.id === userMsg.id);
  if (idx === -1) return;
  // Drop the old assistant reply(ies) after this user msg, then re-run the AI
  for (let i = idx + 1; i < msgs.length; i++) {
    if (msgs[i].role === 'assistant') { msgs.splice(i, 1); i--; }
  }
  wsRenderChatBody();
  wsSendToAI();
}

function wsRegenerate(m) {
  // Replace this assistant msg: drop it, then re-run the AI from the last user msg
  const msgs = wsActiveChat.msgs;
  const idx = msgs.findIndex((x) => x.id === m.id);
  if (idx === -1) return;
  msgs.splice(idx, 1);
  const userMsg = [...msgs].reverse().find((x) => x.role === 'user');
  if (!userMsg) {
    m.text = '(Nothing to regenerate.)';
    msgs.push(m);
    wsRenderChatBody();
    return;
  }
  wsRenderChatBody();
  wsSendToAI();
}

function wsEditMessage(m) {
  m.editing = true;
  wsRenderChatBody();
}

// "+ New" opens a small menu: sub chat in current main / new main chat (empty context)
const wsNewMenu = document.getElementById('ws-new-menu');
document.getElementById('ws-new-chat')?.addEventListener('click', (e) => {
  e.stopPropagation();
  if (!wsNewMenu) return;
  const open = wsNewMenu.hidden;
  wsNewMenu.hidden = !open;
});
document.addEventListener('click', (e) => {
  if (wsNewMenu && !wsNewMenu.hidden && !e.target.closest('.ws-new-wrap')) {
    wsNewMenu.hidden = true;
  }
});
wsNewMenu?.querySelectorAll('.ws-new-item').forEach(el => {
  el.addEventListener('click', () => {
    wsNewMenu.hidden = true;
    const mode = el.dataset.new;
    if (mode === 'main') {
      // New main chat with empty context
      const n = wsChats.filter(c => c.kind === 'main').length + 1;
      const c = { id: 'main-' + Date.now(), kind: 'main', name: 'Main ' + n, msgs: [] };
      wsChats.push(c);
      wsActiveChat = c;
    } else {
      // Sub chat under the currently-active main
      const c = {
        id: 'sub-' + Date.now(),
        kind: 'sub',
        name: 'Sub ' + new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }),
        msgs: [],
      };
      wsChats.push(c);
      wsActiveChat = c;
      wsSaveChats();
    }
    wsRenderChats();
    wsChatTitle.textContent = wsActiveChat.name;
    wsRenderChatBody();
  });
});

// ── Slash commands ─────────────────────────────────────────────
const WS_SLASH_COMMANDS = [
  // Chat management
  { cmd: '/help', desc: 'Show all available commands' },
  { cmd: '/new main', desc: 'Create a new Main chat (empty context)' },
  { cmd: '/clear', desc: 'Clear this chat' },
  { cmd: '/compress', desc: 'Compress this chat context (LLM summary)' },
  { cmd: '/save', desc: 'Save last user + AI pair to storage' },
  { cmd: '/clear save {id}', desc: 'Remove a saved context by id' },
  // Career actions
  { cmd: '/scan [N]', desc: 'Start a vacancy scan (max N jobs, default 30)' },
  { cmd: '/rate [N]', desc: 'Rate top N vacancies (default 10)' },
  { cmd: '/skill-gap', desc: 'Run skill-gap analysis for current resume' },
  { cmd: '/apply top [N]', desc: 'Apply to top N rated vacancies' },
  { cmd: '/cover {job_id}', desc: 'Generate cover letter for a rated job' },
  { cmd: '/clear jobs', desc: 'Clear all collected vacancies for this resume' },
  // Automation actions
  { cmd: '/chats', desc: 'Check all chat dialogs (unread, interviews, rejections)' },
  { cmd: '/answer-all', desc: 'Auto-answer all unread/silent chats' },
  { cmd: '/auto-scan', desc: 'Run full auto-scan pipeline (scan+rate+apply)' },
  { cmd: '/auto-scan status', desc: 'Check auto-scan pipeline status' },
  { cmd: '/auto-scan cancel', desc: 'Cancel running auto-scan pipeline' },
  // Storage actions
  { cmd: '/resumes', desc: 'List all saved resumes' },
  { cmd: '/fetch-resumes', desc: 'Fetch new resumes from connected site' },
  { cmd: '/scans', desc: 'List all scan runs' },
  { cmd: '/delete-scan {id}', desc: 'Delete a scan run and its vacancies' },
  { cmd: '/open-site [url]', desc: 'Open site in browser with account cookies' },
];

function wsSlashMenu() {
  return document.getElementById('ws-slash-menu');
}

function wsFilterSlash(q) {
  const ql = q.toLowerCase();
  return WS_SLASH_COMMANDS.filter(c => c.cmd.toLowerCase().startsWith(ql));
}

function wsShowSlashMenu(list) {
  const menu = wsSlashMenu();
  if (!menu) return;
  if (!list.length) { menu.hidden = true; return; }
  menu.innerHTML = '';
  for (const c of list) {
    const row = document.createElement('div');
    row.className = 'ws-slash-item';
    row.dataset.cmd = c.cmd;
    const cmdEl = document.createElement('span');
    cmdEl.className = 'ws-slash-cmd';
    cmdEl.textContent = c.cmd;
    const descEl = document.createElement('span');
    descEl.className = 'ws-slash-desc';
    descEl.textContent = c.desc;
    row.appendChild(cmdEl);
    row.appendChild(descEl);
    row.addEventListener('click', () => {
      wsChatInput.value = c.cmd + ' ';
      menu.hidden = true;
      wsChatInput.focus();
    });
    menu.appendChild(row);
  }
  menu.hidden = false;
}

wsChatInput?.addEventListener('input', () => {
  const v = wsChatInput.value;
  if (!v.startsWith('/')) { wsShowSlashMenu([]); return; }
  const word = v.slice(1).split(' ')[0];
  wsShowSlashMenu(wsFilterSlash('/' + word));
});

wsChatInput?.addEventListener('keydown', (e) => {
  const menu = wsSlashMenu();
  if (menu.hidden) return;
  if (e.key === 'Escape') { menu.hidden = true; e.preventDefault(); }
  if (e.key === 'Tab') {
    e.preventDefault();
    const first = menu.querySelector('.ws-slash-row');
    if (first) first.click();
  }
});

async function wsRunSlash(cmd) {
  if (!wsActiveChat) return;
  const chat = wsActiveChat;
  const arg = cmd.replace(/^\S+\s*/, '').trim();
  const userMsg = { id: 'm' + (++wsMsgId), role: 'user', text: cmd };
  chat.msgs.push(userMsg);
  wsRenderChatBody();

  if (cmd.startsWith('/help')) {
    const reply = { id: 'm' + (++wsMsgId), role: 'assistant', text:
      'Available commands:\n' + WS_SLASH_COMMANDS.map(c => '  ' + c.cmd + ' — ' + c.desc).join('\n') };
    chat.msgs.push(reply);
    wsRenderChatBody();
    return;
  }

  if (cmd.startsWith('/compress')) {
    const history = chat.msgs
      .filter(x => !x.pending && x.text && x.text !== '…')
      .map(x => ({ role: x.role === 'assistant' ? 'assistant' : 'user', content: x.text }));
    const pending = { id: 'm' + (++wsMsgId), role: 'assistant', text: 'Compressing context…', pending: true };
    chat.msgs.push(pending);
    wsRenderChatBody();
    const res = await apiPost('/api/ai/compress', { messages: history });
    if (res.ok) {
      // Replace chat context with the summary + keep last user msg
      const lastUser = [...chat.msgs].reverse().find(m => m.role === 'user' && !m.pending);
      chat.msgs = [
        { id: 'm' + (++wsMsgId), role: 'assistant', text: res.summary, compressed: true },
      ];
      if (lastUser) chat.msgs.push(lastUser);
      pending.text = 'Context compressed. ' + res.summary.slice(0, 200) + '…';
      pending.pending = false;
    } else {
      pending.text = '⚠ ' + (res.message || 'compress failed');
      pending.pending = false;
    }
    wsRenderChatBody();
    return;
  }

  if (cmd.startsWith('/save')) {
    const lastUser = [...chat.msgs].reverse().find(m => m.role === 'user' && !m.pending && !m.compressed);
    const lastAI = [...chat.msgs].reverse().find(m => m.role === 'assistant' && !m.pending && !m.compressed);
    if (!lastUser) {
      const fail = { id: 'm' + (++wsMsgId), role: 'assistant', text: 'Nothing to save yet.' };
      chat.msgs.push(fail);
      wsRenderChatBody();
      return;
    }
    const res = await apiPost('/api/saves', {
      account_id: wsAccount ? wsAccount.id : 0,
      main_id: chat.id,
      user_text: lastUser.text,
      ai_text: lastAI ? lastAI.text : '',
    });
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Saved as ' + res.save_id + ' ✓' : '⚠ ' + (res.message || 'save failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    wsLoadStorage();
    return;
  }

  if (cmd.startsWith('/clear save')) {
    const id = arg;
    if (!id) {
      const out = { id: 'm' + (++wsMsgId), role: 'assistant', text: 'Usage: /clear save {id}' };
      chat.msgs.push(out);
      wsRenderChatBody();
      return;
    }
    const res = await apiDelete('/api/saves/' + encodeURIComponent(id));
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Removed save ' + id : '⚠ ' + (res.message || 'delete failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    wsLoadStorage();
    return;
  }

  if (cmd.startsWith('/clear')) {
    chat.msgs = [];
    wsRenderChatBody();
    wsSaveChats();
    return;
  }

  if (cmd.startsWith('/new main')) {
    const n = wsChats.filter(c => c.kind === 'main').length + 1;
    const c = { id: 'main-' + Date.now(), kind: 'main', name: 'Main ' + n, msgs: [] };
    wsChats.push(c);
    wsActiveChat = c;
    wsRenderChats();
    wsChatTitle.textContent = c.name;
    wsRenderChatBody();
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: 'New main chat "' + c.name + '" created with empty context.' };
    c.msgs.push(out);
    wsRenderChatBody();
    return;
  }

  // Career slash commands
  const accId = (wsAccount && wsAccount.id) || 0;

  // /scans must be checked BEFORE /scan (prefix collision)
  if (cmd.startsWith('/scans')) {
    const res = await apiGet('/api/careers/runs?account_id=' + accId);
    const runs = res.items || res.runs || [];
    const lines = runs.map(r => '  ' + r.id + ' [' + r.status + '] ' + (r.started_at || '') + ' (' + (r.jobs_found || 0) + ' jobs)').join('\n');
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Scan runs (' + runs.length + '):\n' + (lines || '  (none)') : '⚠ ' + (res.error || 'fetch failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }
  if (cmd.startsWith('/scan')) {
    const n = parseInt(arg) || 30;
    const res = await apiPost('/api/careers/scan', {
      account_id: accId, resume_id: wsActiveCareersResumeId || 0, max_jobs: n
    });
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Scan started: ' + res.run_id : '⚠ ' + (res.error || res.message || 'scan failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }
  if (cmd.startsWith('/rate')) {
    const n = parseInt(arg) || 10;
    const res = await apiPost('/api/careers/rate', {
      account_id: accId, resume_id: wsActiveCareersResumeId || 0, limit: n
    });
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Rated ' + (res.rated_count || 0) + ' vacancies' : '⚠ ' + (res.error || res.message || 'rate failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }
  if (cmd.startsWith('/skill-gap')) {
    const res = await apiPost('/api/careers/skill-gaps/run', {
      account_id: accId, resume_id: wsActiveCareersResumeId || 0
    });
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Skill gaps: ' + JSON.stringify(res) : '⚠ ' + (res.error || 'skill-gap failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }
  if (cmd.startsWith('/apply top')) {
    const n = parseInt((arg || '').split(' ')[1]) || 3;
    // apply top-N by running a quick scan+rate+apply pipeline with apply_count=n
    const res = await apiPost('/api/automation/auto-scan', {
      account_id: accId, resume_id: wsActiveCareersResumeId || 0,
      max_jobs: 0, rate_limit: 0, apply_count: n, with_cover: true,
      repeat: 1, interval_min: 0, tg_notify: false
    });
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Apply-top-' + n + ' pipeline started (background)' : '⚠ ' + (res.error || 'apply failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }
  if (cmd.startsWith('/cover')) {
    const jobId = arg;
    if (!jobId) {
      const out = { id: 'm' + (++wsMsgId), role: 'assistant', text: 'Usage: /cover {job_id}' };
      chat.msgs.push(out);
      wsRenderChatBody();
      return;
    }
    const res = await apiPost('/api/careers/cover-letter', {
      account_id: accId, resume_id: wsActiveCareersResumeId || 0, job_id: jobId
    });
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Cover letter generated ✓' : '⚠ ' + (res.error || res.message || 'cover letter failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }
  if (cmd.startsWith('/clear jobs')) {
    const res = await apiPost('/api/careers/clear', {
      account_id: accId, resume_id: wsActiveCareersResumeId || 0
    });
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Cleared ' + (res.deleted || 0) + ' vacancies' : '⚠ ' + (res.error || 'clear failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }

  // Automation slash commands
  if (cmd.startsWith('/chats')) {
    const res = await apiPost('/api/automation/check-chats', {
      account_id: accId, with_ai: false
    });
    const s = res.stats || {};
    const d = res.dialogs || [];
    const lines = [
      'Dialogs: ' + (s.total || 0),
      'Unread: ' + (s.unread_total || 0),
      'Interviews: ' + (s.interviews || 0),
      'Rejections: ' + (s.rejections || 0),
    ];
    for (const dd of d.slice(0, 5)) {
      lines.push('  [' + dd.status + '] ' + dd.title + (dd.unread ? ' (' + dd.unread + ' new)' : ''));
    }
    const out = { id: 'm' + (++wsMsgId), role: 'assistant', text: res.ok ? lines.join('\n') : '⚠ ' + (res.error || 'chat check failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }
  if (cmd.startsWith('/answer-all')) {
    // First check chats to get the dialog list, then auto-answer all
    const chk = await apiPost('/api/automation/check-chats', { account_id: accId, with_ai: false });
    const dialogs = chk.dialogs || [];
    if (!dialogs.length) {
      const out = { id: 'm' + (++wsMsgId), role: 'assistant', text: 'No dialogs found to answer.' };
      chat.msgs.push(out);
      wsRenderChatBody();
      return;
    }
    const res = await apiPost('/api/automation/auto-answer-all', {
      account_id: accId, resume_id: wsActiveCareersResumeId || 0,
      dialogs: dialogs, tg_notify: false
    });
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Answered ' + (res.answered || 0) + ' chats, ' + (res.failed || 0) + ' failed' : '⚠ ' + (res.error || 'auto-answer failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }
  if (cmd.startsWith('/auto-scan')) {
    if (arg === 'status') {
      const res = await apiGet('/api/automation/auto-scan/status');
      const out = { id: 'm' + (++wsMsgId), role: 'assistant',
        text: res.running ? 'Running: ' + res.phase + ' (round ' + res.rounds_done + '/' + res.rounds_total + ')' : 'Not running' };
      chat.msgs.push(out);
      wsRenderChatBody();
      return;
    }
    if (arg === 'cancel') {
      const res = await apiPost('/api/automation/auto-scan/cancel', {});
      const out = { id: 'm' + (++wsMsgId), role: 'assistant',
        text: res.ok ? 'Auto-scan cancelled' : '⚠ cancel failed' };
      chat.msgs.push(out);
      wsRenderChatBody();
      return;
    }
    const res = await apiPost('/api/automation/auto-scan', {
      account_id: accId, resume_id: wsActiveCareersResumeId || 0,
      max_jobs: 30, rate_limit: 10, apply_count: 3, with_cover: true,
      repeat: 1, interval_min: 0, tg_notify: false
    });
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Auto-scan started (pipeline will run in background)' : '⚠ ' + (res.error || 'auto-scan failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }

  // Storage slash commands
  if (cmd.startsWith('/resumes')) {
    const res = await apiGet('/api/resumes?account_id=' + accId);
    const items = res.items || [];
    const lines = items.map(r => '  #' + r.id + ' ' + r.title + ' (' + (r.content || '').slice(0, 40) + '…)').join('\n');
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Resumes (' + items.length + '):\n' + (lines || '  (none)') : '⚠ ' + (res.error || 'fetch failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }
  if (cmd.startsWith('/fetch-resumes')) {
    const res = await apiPost('/api/resumes/fetch', { account_id: accId });
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Fetched ' + (res.created || 0) + ' new, ' + (res.updated || 0) + ' updated' : '⚠ ' + (res.error || res.message || 'fetch failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }
  if (cmd.startsWith('/delete-scan')) {
    const runId = arg;
    if (!runId) {
      const out = { id: 'm' + (++wsMsgId), role: 'assistant', text: 'Usage: /delete-scan {run_id}' };
      chat.msgs.push(out);
      wsRenderChatBody();
      return;
    }
    const res = await apiDelete('/api/careers/runs/' + encodeURIComponent(runId) + '?account_id=' + accId);
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Deleted scan ' + runId + ' and its vacancies' : '⚠ ' + (res.error || 'delete failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }

  // Site slash commands
  if (cmd.startsWith('/open-site')) {
    const url = arg || '';
    const res = await apiPost('/api/accounts/' + accId + '/open-site', { url });
    const out = { id: 'm' + (++wsMsgId), role: 'assistant',
      text: res.ok ? 'Site opened in browser ✓' : '⚠ ' + (res.error || res.message || 'open failed') };
    chat.msgs.push(out);
    wsRenderChatBody();
    return;
  }

  // unknown command
  const out = { id: 'm' + (++wsMsgId), role: 'assistant', text: 'Unknown command. /help for list.' };
  chat.msgs.push(out);
  wsRenderChatBody();
}

// Intercept ws-send for slash commands (capture phase, before normal handler)
const _wsSendBtn = document.getElementById('ws-send');
if (_wsSendBtn) {
  _wsSendBtn.addEventListener('click', (e) => {
    const v = wsChatInput.value.trim();
    if (v.startsWith('/')) {
      e.stopImmediatePropagation();
      wsChatInput.value = '';
      wsShowSlashMenu([]);
      wsRunSlash(v);
    }
  }, true);
}
wsChatInput?.addEventListener('keydown', (e) => {
  if (e.key !== 'Enter') return;
  const v = wsChatInput.value.trim();
  if (v.startsWith('/')) {
    e.preventDefault();
    e.stopImmediatePropagation();
    wsChatInput.value = '';
    wsShowSlashMenu([]);
    wsRunSlash(v);
  }
});

// Storage tab: load saves
async function wsLoadStorage() {
  const list = document.getElementById('ws-storage-list');
  if (!list) return;
  const acc = wsAccount ? wsAccount.id : 0;
  if (!acc) {
    list.innerHTML = '<div class="ws-item-empty">Open an account to see its saves.</div>';
    return;
  }
  try {
    const res = await apiGet('/api/saves?account_id=' + acc);
    const saves = res.saves || [];
    list.innerHTML = '';
    if (!saves.length) {
      list.innerHTML = '<div class="ws-item-empty">No saves yet. Use /save in a chat.</div>';
      return;
    }
    for (const s of saves) {
      const row = document.createElement('div');
      row.className = 'ws-storage-row';
      const head = document.createElement('div');
      head.className = 'ws-storage-head';
      const mid = document.createElement('span');
      mid.className = 'ws-storage-id';
      mid.textContent = (s.main_id || '—');
      const sid = document.createElement('span');
      sid.className = 'ws-storage-id ws-storage-id-dim';
      sid.textContent = s.save_id;
      const time = document.createElement('span');
      time.className = 'ws-storage-time';
      time.textContent = s.created_at || '';
      head.appendChild(mid); head.appendChild(sid); head.appendChild(time);
      const body = document.createElement('div');
      body.className = 'ws-storage-body';
      body.textContent = (s.user_text || '').slice(0, 160) + (s.ai_text ? '  →  ' + s.ai_text.slice(0, 160) : '');
      const actions = document.createElement('div');
      actions.className = 'ws-storage-actions';
      const delBtn = document.createElement('button');
      delBtn.className = 'ws-item-tool';
      delBtn.title = 'Delete save';
      delBtn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="14" height="14"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/></svg>';
      delBtn.addEventListener('click', async () => {
        const r = await apiDelete('/api/saves/' + s.save_id);
        if (r.ok) wsLoadStorage();
      });
      actions.appendChild(delBtn);
      row.appendChild(head); row.appendChild(body); row.appendChild(actions);
      list.appendChild(row);
    }
  } catch (err) {
    list.innerHTML = '<div class="ws-item-empty">⚠ could not load saves</div>';
  }
}

// Load storage when the storage tab is shown
document.querySelectorAll('.ws-rail-item[data-tab="storage"]').forEach(btn => {
  btn.addEventListener('click', () => {
    wsLoadStorage();
    wsLoadStorageResumes();
    wsLoadStorageScans();
  });
});

// ── Storage sub-tab switching ─────────────────────────────
document.querySelectorAll('#ws-storage-subtabs .ws-careers-subtab').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('#ws-storage-subtabs .ws-careers-subtab').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    const target = btn.dataset.storageSubtab;
    document.querySelectorAll('[id^="ws-storage-pane-"]').forEach(p => p.hidden = true);
    const pane = document.getElementById('ws-storage-pane-' + target);
    if (pane) pane.hidden = false;
    // Load the appropriate section
    if (target === 'contexts') wsLoadStorage();
    else if (target === 'resumes') wsLoadStorageResumes();
    else if (target === 'scans') wsLoadStorageScans();
  });
});

// ── Storage: Resumes section ─────────────────────────────────
async function wsLoadStorageResumes() {
  const list = document.getElementById('ws-storage-resumes');
  if (!list) return;
  const acc = wsAccount ? wsAccount.id : 0;
  if (!acc) {
    list.innerHTML = '<div class="ws-item-empty">Open an account to see its resumes.</div>';
    return;
  }
  try {
    const res = await apiGet('/api/resumes?account_id=' + acc);
    const items = res.items || [];
    list.innerHTML = '';
    if (!items.length) {
      list.innerHTML = '<div class="ws-item-empty">No resumes saved yet.</div>';
      return;
    }
    for (const r of items) {
      const row = document.createElement('div');
      row.className = 'ws-storage-row';
      const head = document.createElement('div');
      head.className = 'ws-storage-head';
      const title = document.createElement('span');
      title.className = 'ws-storage-id';
      title.textContent = r.title || '(untitled)';
      const id = document.createElement('span');
      id.className = 'ws-storage-id ws-storage-id-dim';
      id.textContent = '#' + r.id;
      const time = document.createElement('span');
      time.className = 'ws-storage-time';
      time.textContent = r.last_fetched_at || r.created_at || '';
      head.appendChild(title); head.appendChild(id); head.appendChild(time);
      const body = document.createElement('div');
      body.className = 'ws-storage-body';
      body.textContent = (r.content || '').slice(0, 200);
      const actions = document.createElement('div');
      actions.className = 'ws-storage-actions';
      const delBtn = document.createElement('button');
      delBtn.className = 'ws-storage-btn ws-storage-btn-danger';
      delBtn.title = 'Delete resume';
      delBtn.textContent = '×';
      delBtn.addEventListener('click', async () => {
        if (!(await wsConfirm('Delete resume "' + (r.title || r.id) + '"?'))) return;
        try {
          const rr = await apiDelete('/api/resumes/' + r.id);
          if (rr.ok) wsLoadStorageResumes();
        } catch (e) { alert('Delete failed: ' + e.message); }
      });
      actions.appendChild(delBtn);
      row.appendChild(head); row.appendChild(body); row.appendChild(actions);
      list.appendChild(row);
    }
  } catch (err) {
    list.innerHTML = '<div class="ws-item-empty">⚠ could not load resumes</div>';
  }
}

// ── Storage: Scans section (grouped by resume, with delete) ───
let wsStorageActiveRunId = null;

async function wsLoadStorageScans() {
  const list = document.getElementById('ws-storage-scans');
  if (!list) return;
  const acc = wsAccount ? wsAccount.id : 0;
  if (!acc) {
    list.innerHTML = '<div class="ws-item-empty">Open an account to see its scans.</div>';
    return;
  }
  try {
    const res = await wsCareersApi('/runs?account_id=' + acc);
    const runs = (res.ok && res.items) || [];
    list.innerHTML = '';
    if (!runs.length) {
      list.innerHTML = '<div class="ws-item-empty">No scan runs yet.</div>';
      return;
    }
    // Group by resume_id
    const groups = {};
    for (const run of runs) {
      const key = run.resume_id || 'none';
      if (!groups[key]) groups[key] = [];
      groups[key].push(run);
    }
    for (const [rid, group] of Object.entries(groups)) {
      // Group header
      const grp = document.createElement('div');
      grp.className = 'ws-storage-scan-group';
      const grpLabel = document.createElement('div');
      grpLabel.className = 'ws-storage-scan-group-label';
      grpLabel.textContent = rid === 'none' ? 'No resume' : 'Resume #' + rid + ' · ' + group.length + ' scan(s)';
      grp.appendChild(grpLabel);
      for (const run of group) {
        const row = document.createElement('div');
        row.className = 'ws-storage-row';
        row.dataset.runId = run.id;
        const head = document.createElement('div');
        head.className = 'ws-storage-head';
        const rid2 = document.createElement('span');
        rid2.className = 'ws-storage-id';
        rid2.textContent = run.id;
        const status = document.createElement('span');
        status.className = 'ws-storage-id ws-storage-id-dim';
        status.textContent = run.status || '?';
        const time = document.createElement('span');
        time.className = 'ws-storage-time';
        time.textContent = run.started_at || '';
        head.appendChild(rid2); head.appendChild(status); head.appendChild(time);
        const body = document.createElement('div');
        body.className = 'ws-storage-body';
        body.textContent = (run.note || '');
        const actions = document.createElement('div');
        actions.className = 'ws-storage-actions';
        const viewBtn = document.createElement('button');
        viewBtn.className = 'ws-storage-btn';
        viewBtn.title = 'View vacancies';
        viewBtn.textContent = 'View →';
        viewBtn.addEventListener('click', () => wsStorageScanDetail(run.id));
        actions.appendChild(viewBtn);
        const delBtn = document.createElement('button');
        delBtn.className = 'ws-storage-btn ws-storage-btn-danger';
        delBtn.title = 'Delete scan';
        delBtn.textContent = '×';
        delBtn.addEventListener('click', async () => {
          if (!(await wsConfirm('Delete scan ' + run.id + ' and all its vacancies?'))) return;
          try {
            const rr = await fetch(
              apiUrl('/api/careers/runs/' + run.id + '?account_id=' + acc),
              { method: 'DELETE' });
            const rj = await rr.json().catch(() => ({ ok: true }));
            if (rj.ok) {
              wsLoadStorageScans();
            }
          } catch (e) { alert('Delete failed: ' + e.message); }
        });
        actions.appendChild(delBtn);
        row.appendChild(head); row.appendChild(body); row.appendChild(actions);
        grp.appendChild(row);
      }
      list.appendChild(grp);
    }
  } catch (err) {
    list.innerHTML = '<div class="ws-item-empty">⚠ could not load scans</div>';
  }
}

async function wsStorageScanDetail(runId) {
  wsStorageActiveRunId = runId;
  const acc = wsAccount ? wsAccount.id : 0;
  const list = document.getElementById('ws-storage-scans');
  if (!list) return;
  // Highlight the active run
  list.querySelectorAll('.ws-storage-row').forEach(r => {
    r.style.outline = r.dataset.runId === runId ? '2px solid var(--ws-accent, #f59e0b)' : '';
  });
  try {
    const res = await wsCareersApi('/jobs?account_id=' + acc + '&run_id=' + runId);
    const jobs = (res.ok && res.items) || [];
    // Find or create detail container
    let detail = document.getElementById('ws-storage-scan-detail');
    if (!detail) {
      detail = document.createElement('div');
      detail.id = 'ws-storage-scan-detail';
      detail.className = 'ws-ai-card';
      // Insert as a sibling of the Scans card, into .ws-tab-body
      const tabBody = list.closest('.ws-tab-body');
      (tabBody || list.parentElement).appendChild(detail);
    }
    detail.innerHTML = '';
    const h = document.createElement('h4');
    h.textContent = 'Vacancies in scan ' + runId + ' (' + jobs.length + ')';
    detail.appendChild(h);
    const jobsList = document.createElement('div');
    jobsList.className = 'ws-item-list';
    if (!jobs.length) {
      jobsList.innerHTML = '<div class="ws-item-empty">No vacancies saved for this scan.</div>';
    } else {
      for (const j of jobs) {
        jobsList.appendChild(wsCareersJobCard(j));
      }
    }
    detail.appendChild(jobsList);
    // Scroll into view
    detail.scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (err) {
    alert('Failed to load scan details: ' + err.message);
  }
}

// ── Resume tab: fetch / list / edit / delete resumes ───────────
async function wsLoadResumes() {
  const list = document.getElementById('ws-resume-list');
  if (!list) return;
  const acc = wsAccount ? wsAccount.id : 0;
  if (!acc) {
    list.innerHTML = '<div class="ws-item-empty">Open an account to see its resumes.</div>';
    return;
  }
  try {
    const res = await apiGet('/api/resumes?account_id=' + acc);
    const items = res.items || [];
    list.innerHTML = '';
    if (!items.length) {
      list.innerHTML = '<div class="ws-item-empty">No resumes yet. Use "Fetch from site" or "+ Add manual".</div>';
      return;
    }
    for (const r of items) {
      const card = document.createElement('div');
      card.className = 'ws-item ws-resume-card' + (r.in_context ? '' : ' ws-resume-excluded');
      const main = document.createElement('div');
      main.className = 'ws-item-main';
      const nm = document.createElement('div');
      nm.className = 'ws-item-name';
      const titleView = document.createElement('span');
      titleView.className = 'ws-resume-title-view';
      titleView.textContent = r.title;
      nm.appendChild(titleView);
      // editable title input (hidden until edit mode)
      const titleInput = document.createElement('input');
      titleInput.type = 'text';
      titleInput.className = 'ws-input ws-resume-title-input';
      titleInput.value = r.title;
      titleInput.hidden = true;
      nm.appendChild(titleInput);
      // in-context badge
      if (r.in_context === false) {
        const badge = document.createElement('span');
        badge.className = 'ws-item-badge ws-item-badge-dim';
        badge.textContent = 'not in context';
        nm.appendChild(badge);
      }
      main.appendChild(nm);
      // Content — inline editable area
      const contentWrap = document.createElement('div');
      contentWrap.className = 'ws-resume-body';
      // Read view: collapsed text
      const contentDiv = document.createElement('div');
      contentDiv.className = 'ws-resume-content' + ((r.content||'').length > 600 ? '' : ' ws-resume-content-full');
      contentDiv.textContent = r.content || '';
      if (!(r.content && r.content.length)) {
        contentDiv.classList.add('ws-resume-content-empty');
        contentDiv.textContent = '⚠ Empty — add content or re-fetch.';
      }
      // ── Structured view: parse r.structure JSON and render sections ──
      let structuredView = null;
      let structuredMeta = null;
      const rawStructure = (typeof r.structure === 'string' && r.structure) ? r.structure : null;
      if (rawStructure) {
        try {
          const S = JSON.parse(rawStructure);
          if (S && Array.isArray(S.sections) && S.sections.length) {
            structuredView = document.createElement('div');
            structuredView.className = 'ws-resume-structured';
            // meta chips — prefix with matching kubai SVG instead of emoji
            const R = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="13" height="13" class="ws-resume-chip-ic">${d}</svg>`;
            const ICONS = {
              salary: R('<path d="M12 1v22"/><path d="M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"/>'),
              format: R('<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>'),
              location: R('<path d="M12 21s7-5.5 7-11a7 7 0 1 0-14 0c0 5.5 7 11 7 11z"/><circle cx="12" cy="10" r="2.5"/>'),
              contact: R('<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>')
            };
            const metaChips = [];
            if (S.name) metaChips.push({ text: S.name });
            if (S.position) metaChips.push({ text: S.position });
            if (S.salary && S.salary !== 'не указана') metaChips.push({ text: S.salary, icon: 'salary' });
            if (S.format) metaChips.push({ text: S.format, icon: 'format' });
            if (S.location) metaChips.push({ text: S.location, icon: 'location' });
            if ((S.contact || []).length) metaChips.push({ text: S.contact.join(' · '), icon: 'contact' });
            if (metaChips.length) {
              const metaRow = document.createElement('div');
              metaRow.className = 'ws-resume-meta';
              metaChips.forEach(m => {
                const chip = document.createElement('span');
                chip.className = 'ws-resume-chip';
                if (m.icon) chip.innerHTML = ICONS[m.icon];
                const txt = document.createElement('span');
                txt.textContent = m.text;
                chip.appendChild(txt);
                metaRow.appendChild(chip);
              });
              structuredView.appendChild(metaRow);
            }
            // sections
            S.sections.forEach(sec => {
              if (!sec || !sec.title) return;
              const blk = document.createElement('div');
              blk.className = 'ws-resume-sec';
              const head = document.createElement('div');
              head.className = 'ws-resume-sec-title';
              head.textContent = sec.title;
              blk.appendChild(head);
              const lines = document.createElement('div');
              lines.className = 'ws-resume-sec-lines';
              (sec.lines||[]).forEach(ln => {
                const pill = document.createElement('span');
                pill.className = 'ws-resume-sec-line';
                pill.textContent = ln;
                lines.appendChild(pill);
              });
              blk.appendChild(lines);
              structuredView.appendChild(blk);
            });
            structuredMeta = S;
          }
        } catch (e) {
          structuredView = null;
        }
      }
      if (structuredView) {
        contentWrap.appendChild(structuredView);
        // collapsed raw fallback under the structured view
        contentDiv.style.display = 'none';
        contentDiv.classList.remove('ws-resume-content');
        const rawToggle = document.createElement('button');
        rawToggle.className = 'ws-resume-toggle';
        rawToggle.textContent = 'Show raw text';
        rawToggle.addEventListener('click', () => {
          const show = contentDiv.style.display === 'none';
          contentDiv.style.display = show ? '' : 'none';
          rawToggle.textContent = show ? 'Hide raw text' : 'Show raw text';
        });
        contentWrap.appendChild(contentDiv);
        contentWrap.appendChild(rawToggle);
      } else {
        // no structure → plain raw content
        contentWrap.appendChild(contentDiv);
        if ((r.content||'').length > 600) {
          const toggle = document.createElement('button');
          toggle.className = 'ws-resume-toggle';
          toggle.textContent = 'Show full';
          toggle.addEventListener('click', () => {
            const expanded = contentDiv.classList.toggle('ws-resume-content-expanded');
            toggle.textContent = expanded ? 'Collapse' : 'Show full';
          });
          contentWrap.appendChild(toggle);
        }
      }
      // Edit view: textarea (hidden until edit clicked)
      const editArea = document.createElement('textarea');
      editArea.className = 'ws-resume-edit-area';
      editArea.hidden = true;
      editArea.value = r.content || '';
      const editRow = document.createElement('div');
      editRow.className = 'ws-resume-edit-row';
      editRow.hidden = true;
      const saveEditBtn = document.createElement('button');
      saveEditBtn.className = 'ws-btn-primary ws-btn-small';
      saveEditBtn.textContent = 'Save';
      const cancelEditBtn = document.createElement('button');
      cancelEditBtn.className = 'ws-btn-ghost ws-btn-small';
      cancelEditBtn.textContent = 'Cancel';
      editRow.appendChild(saveEditBtn);
      editRow.appendChild(cancelEditBtn);
      contentWrap.appendChild(editArea);
      contentWrap.appendChild(editRow);
      main.appendChild(contentWrap);
      if (r.last_fetched_at) {
        const tm = document.createElement('div');
        tm.className = 'ws-item-body ws-item-sp';
        tm.textContent = 'fetched ' + r.last_fetched_at;
        main.appendChild(tm);
      }
      // in-context toggle
      const ctxLabel = document.createElement('label');
      ctxLabel.className = 'ws-resume-ctx-toggle';
      const ctxChk = document.createElement('input');
      ctxChk.type = 'checkbox';
      ctxChk.checked = r.in_context !== false;
      ctxLabel.appendChild(ctxChk);
      ctxLabel.appendChild(document.createTextNode(' in AI context'));
      ctxChk.addEventListener('change', async () => {
        const rr = await apiPost('/api/resumes/' + r.id + '/context', { in_context: ctxChk.checked });
        if (rr.ok) wsLoadResumes();
      });
      main.appendChild(ctxLabel);

      const actions = document.createElement('div');
      actions.className = 'ws-resume-actions';
      const editBtn = document.createElement('button');
      editBtn.title = 'Edit content';
      editBtn.textContent = '✎';
      editBtn.addEventListener('click', () => {
        if (structuredView) structuredView.style.display = 'none';
        contentDiv.style.display = 'none';
        titleView.style.display = 'none';
        titleInput.hidden = false;
        editArea.hidden = false;
        editRow.hidden = false;
      });
      saveEditBtn.addEventListener('click', async () => {
        const rr = await apiPut('/api/resumes/' + r.id, { title: titleInput.value.trim() || r.title, content: editArea.value });
        if (rr.ok) wsLoadResumes();
        else alert('Save failed: ' + (rr.message || 'unknown'));
      });
      cancelEditBtn.addEventListener('click', () => {
        editArea.hidden = true;
        editRow.hidden = true;
        titleInput.hidden = true;
        titleView.style.display = '';
        titleInput.value = r.title;
        if (structuredView) structuredView.style.display = '';
        contentDiv.style.display = '';
      });
      const delBtn = document.createElement('button');
      delBtn.title = 'Delete';
      delBtn.className = 'ws-resume-del';
      delBtn.textContent = '×';
      delBtn.addEventListener('click', async () => {
        if (!(await wsConfirm('Delete resume "' + r.title + '"?', 'Delete resume'))) return;
        try {
          const rr = await apiDelete('/api/resumes/' + r.id);
          if (rr.ok) wsLoadResumes();
        } catch (e) {
          alert('Delete failed: ' + (e.message || e));
        }
      });
      // Send to scan — bottom-right of card
      const scanBtn = document.createElement('button');
      scanBtn.className = 'ws-resume-scan-btn';
      scanBtn.textContent = 'Send to scan →';
      scanBtn.addEventListener('click', async () => {
        const accId = wsAccount ? wsAccount.id : 0;
        if (!accId) { alert('Open an account first.'); return; }
        const siteUrl = (wsAccount.site_domain ? 'https://' + wsAccount.site_domain : 'https://hh.ru');
        const rr = await apiPost('/api/careers/scan', { account_id: accId, resume_id: r.id, site_url: siteUrl, demo: false });
        if (rr.ok && rr.run_id) {
          wsActiveCareersResumeId = r.id;
          document.querySelector('.ws-rail-item[data-tab="careers"]').click();
          wsCareersStatus('Scan started on "' + r.title + '" — run ' + rr.run_id, 'run');
        } else {
          alert('Scan failed: ' + (rr.error || 'unknown'));
        }
      });
      actions.appendChild(editBtn);
      actions.appendChild(delBtn);
      card.appendChild(main);
      card.appendChild(actions);
      card.appendChild(scanBtn);
      list.appendChild(card);
    }
  } catch (err) {
    list.innerHTML = '<div class="ws-item-empty">⚠ could not load resumes</div>';
  }
}

async function wsEditResume(r) {
  const newTitle = prompt('Title', r.title || '');
  if (newTitle === null) return;
  const newContent = prompt('Content (will be saved back to the site)', r.content || '');
  if (newContent === null) return;
  const res = await apiPut('/api/resumes/' + r.id, { title: newTitle, content: newContent });
  if (res.ok) wsLoadResumes();
  else alert('Save failed: ' + (res.message || 'unknown'));
}

async function wsFetchResumes() {
  const acc = wsAccount ? wsAccount.id : 0;
  if (!acc) { alert('Open an account first.'); return; }
  const url = document.getElementById('ws-resume-url').value.trim();
  if (!url) { alert('Enter a resume URL first.'); return; }
  const status = document.createElement('div');
  status.className = 'ws-resume-status';
  status.textContent = 'Fetching ' + url + ' …';
  const list = document.getElementById('ws-resume-list');
  list.parentElement.appendChild(status);
  const res = await apiPost('/api/resumes/from-url', { account_id: acc, url });
  status.remove();
  if (res.ok) {
    const note = document.createElement('div');
    note.className = 'ws-resume-status';
    note.textContent = '✓ Resume added (id ' + res.id + '). It is now part of the AI context in all chats.';
    list.parentElement.appendChild(note);
    setTimeout(() => note.remove(), 6000);
    document.getElementById('ws-resume-url').value = '';
    wsLoadResumes();
  } else {
    alert('Add failed: ' + (res.message || res.error || 'unknown'));
  }
}

document.getElementById('ws-resume-fetch')?.addEventListener('click', wsFetchResumes);

// Auto-load: backend opens the account's profile with cookies and saves every
// resume it finds (one row per detected block).
async function wsAutoLoadResumes() {
  const acc = wsAccount ? wsAccount.id : 0;
  if (!acc) { alert('Open an account first.'); return; }
  const btn = document.getElementById('ws-resume-auto');
  const status = document.getElementById('ws-resume-auto-status');
  btn.disabled = true;
  if (status) {
    status.hidden = false;
    status.textContent = 'Scanning your site profile for resumes… (can take ~1–2 min)';
  }
  try {
    const res = await apiPost('/api/resumes/fetch', { account_id: acc });
    if (res.ok) {
      const n = res.created ?? 0;
      const u = res.updated ?? 0;
      const a = res.already ?? 0;
      const parts = [];
      if (n) parts.push(n + ' new');
      if (u) parts.push(u + ' refreshed');
      if (a) parts.push(a + ' already in your list');
      if ((res.skipped ?? 0)) parts.push((res.skipped ?? 0) + ' skipped (too short)');
      if ((n || u || a)) {
        status.textContent = '✓ Auto-load complete: ' + parts.join(', ') +
          ((res.titles || []).length ? ' (' + res.titles.join(', ') + ')' : '.');
      } else {
        status.textContent = 'No resumes found on your profile page that match your site.';
      }
    } else {
      status.textContent = 'Auto-load failed: ' + (res.message || res.error || 'unknown');
    }
  } finally {
    btn.disabled = false;
    wsLoadResumes();
  }
}
document.getElementById('ws-resume-auto')?.addEventListener('click', wsAutoLoadResumes);

// File upload handler
const fileInput = document.getElementById('ws-resume-file-input');
document.getElementById('ws-resume-add-file')?.addEventListener('click', () => {
  if (!wsAccount || !wsAccount.id) { alert('Open an account first.'); return; }
  fileInput.click();
});
fileInput?.addEventListener('change', async () => {
  const acc = wsAccount ? wsAccount.id : 0;
  if (!acc) return;
  const files = fileInput.files;
  if (!files || !files.length) return;
  for (const f of files) {
    const fd = new FormData();
    fd.append('account_id', String(acc));
    fd.append('file', f);
    const res = await fetch(`${wbBase()}/api/resumes/upload`, { method: 'POST', body: fd });
    const data = await res.json();
    if (!data.ok) {
      alert('Failed to parse "' + f.name + '": ' + (data.error || data.message || 'unknown'));
    }
  }
  fileInput.value = '';
  wsLoadResumes();
});
document.querySelectorAll('.ws-rail-item[data-tab="resume"]').forEach(btn => {
  btn.addEventListener('click', () => wsLoadResumes());
});

// ── Careers vacancy scanner + rate vacancies ─────────────────
let wsCareersPoll = null;
let wsRatePoll = null;
let wsCareersActiveSubtab = 'scanner'; // 'scanner' | 'rate'
let wsCareersActiveRunId = null; // hex run_id of the in-flight scan (for cancel)

async function wsCareersApi(path, body, method) {
  const opts = { method: method || (body ? 'POST' : 'GET'), headers: { 'Content-Type': 'application/json' } };
  if (body) opts.body = JSON.stringify(body);
  const res = await fetch(`${wbBase()}/api/careers${path}`, opts);
  try { return await res.json(); }
  catch (_) { return { ok: false, error: 'HTTP ' + res.status }; }
}

// Per-resume scan area: which resume's jobs are currently shown
var wsActiveCareersResumeId = null;
var wsCareersPage = 1;       // current page for Collected Vacancies
var wsRatedPage = 1;         // current page for Rated Vacancies

// ── Search / list / rated filters (persisted per account, independent per section) ─────
function wsEmptyCareerFilters() {
  return { remote_only: false, city: '', salary_min: null, fresh_days: null, max_applicants: null };
}
function wsFilterIntOrNull(v) {
  if (v === null || v === undefined || v === '') return null;
  const n = Number(v);
  if (!isFinite(n) || n < 0) return null;
  return Math.floor(n);
}
function wsNormalizeCareerFilters(raw) {
  const f = wsEmptyCareerFilters();
  if (!raw || typeof raw !== 'object') return f;
  f.remote_only = !!raw.remote_only;
  f.city = String(raw.city || '').trim();
  f.salary_min = wsFilterIntOrNull(raw.salary_min);
  f.fresh_days = wsFilterIntOrNull(raw.fresh_days);
  f.max_applicants = wsFilterIntOrNull(raw.max_applicants);
  return f;
}
function wsCareerFiltersActive(f) {
  const x = f;
  return !!(x && (x.remote_only || x.city || x.salary_min !== null || x.fresh_days !== null || x.max_applicants !== null));
}
// Three independent filter sets — one per panel section
var wsScanFilters = wsEmptyCareerFilters();
var wsListFilters = wsEmptyCareerFilters();
var wsRatedFilters = wsEmptyCareerFilters();
var wsCareerFiltersAccountId = null;
var wsCareerFilterDebounce = null;

// Legacy name used by older code paths — keep pointing at scan filters for compat
var wsCareersFilters = wsScanFilters;

function wsCareerFiltersStorageKey(suffix) {
  return 'wsFilters:' + (((typeof wsAccount !== 'undefined' && wsAccount) && wsAccount.id) || 0) + (suffix ? ':' + suffix : '');
}
function _loadFilterSet(suffix, target) {
  let loaded = null;
  try {
    const raw = localStorage.getItem(wsCareerFiltersStorageKey(suffix));
    if (raw) loaded = JSON.parse(raw);
  } catch (_) { loaded = null; }
  return wsNormalizeCareerFilters(loaded);
}
function _saveFilterSet(suffix, filters) {
  try { localStorage.setItem(wsCareerFiltersStorageKey(suffix), JSON.stringify(filters)); } catch (_) {}
}
function wsLoadCareerFilters() {
  wsScanFilters = _loadFilterSet('scan', wsScanFilters);
  wsListFilters = _loadFilterSet('list', wsListFilters);
  wsRatedFilters = _loadFilterSet('rated', wsRatedFilters);
  wsCareersFilters = wsScanFilters; // keep legacy alias in sync
  wsSyncCareerFilterInputs();
}
function wsSyncCareerFilterInputs() {
  // Sync each panel's inputs with its own filter set.
  document.querySelectorAll('[data-cfilter]').forEach(el => {
    const key = el.getAttribute('data-cfilter');
    const scope = el.getAttribute('data-cfilter-scope');
    if (!key) return;
    const f = (scope === 'list') ? wsListFilters : (scope === 'rated') ? wsRatedFilters : wsScanFilters;
    if (el.type === 'checkbox') {
      if (el !== document.activeElement) el.checked = !!f[key];
      return;
    }
    const val = f[key];
    const str = (val === null || val === undefined) ? '' : String(val);
    if (el !== document.activeElement && el.value !== str) el.value = str;
  });
}
function wsOnCareerFilterInput(ev) {
  const el = ev.target && ev.target.closest ? ev.target.closest('[data-cfilter]') : null;
  if (!el) return;
  const key = el.getAttribute('data-cfilter');
  if (!key) return;
  const scope = el.getAttribute('data-cfilter-scope');
  let target;
  if (scope === 'list') target = wsListFilters;
  else if (scope === 'rated') target = wsRatedFilters;
  else target = wsScanFilters;

  if (el.type === 'checkbox') target[key] = !!el.checked;
  else if (key === 'city') target[key] = (el.value || '').trim();
  else target[key] = wsFilterIntOrNull(el.value);
  target = wsNormalizeCareerFilters(target);
  if (scope === 'list') wsListFilters = target;
  else if (scope === 'rated') wsRatedFilters = target;
  else { wsScanFilters = target; wsCareersFilters = target; }

  const suffix = (scope === 'list') ? 'list' : (scope === 'rated') ? 'rated' : 'scan';
  _saveFilterSet(suffix, target);
  wsSyncCareerFilterInputs();
  // Reset pagination for the affected list
  if (scope === 'list') wsCareersPage = 1;
  if (scope === 'rated') wsRatedPage = 1;
  if (wsCareerFilterDebounce) clearTimeout(wsCareerFilterDebounce);
  wsCareerFilterDebounce = setTimeout(() => {
    wsCareerFilterDebounce = null;
    if (wsActiveCareersResumeId) wsLoadCareersJobs(wsActiveCareersResumeId);
    wsLoadRatedJobs();
  }, 250);
}
function wsBuildCareerFilterPanel(containerId, title, scope) {
  const root = document.getElementById(containerId);
  if (!root) return;
  root.innerHTML = '';
  const head = document.createElement('div');
  head.className = 'ws-careers-filters-head';
  const t = document.createElement('span');
  t.className = 'ws-careers-filters-title';
  t.textContent = title;
  head.appendChild(t);
  root.appendChild(head);
  const grid = document.createElement('div');
  grid.className = 'ws-careers-filters-grid';
  const defs = [
    { key: 'remote_only', label: 'Remote only', type: 'checkbox' },
    { key: 'city', label: 'City', type: 'text', placeholder: 'e.g. Berlin' },
    { key: 'salary_min', label: 'Salary from, ₽', type: 'number', placeholder: 'unspecified matches' },
    { key: 'fresh_days', label: 'Max age, days', type: 'number', placeholder: 'e.g. 7' },
    { key: 'max_applicants', label: 'Applicants not more than', type: 'number', placeholder: 'e.g. 50' },
  ];
  const f = (scope === 'list') ? wsListFilters : (scope === 'rated') ? wsRatedFilters : wsScanFilters;
  for (const d of defs) {
    const label = document.createElement('label');
    label.className = 'ws-careers-filter ' + (d.type === 'checkbox' ? 'ws-careers-filter-check' : 'ws-careers-filter-field');
    if (d.type === 'checkbox') {
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.setAttribute('data-cfilter', d.key);
      cb.setAttribute('data-cfilter-scope', scope);
      cb.checked = !!f[d.key];
      cb.addEventListener('change', wsOnCareerFilterInput);
      const sp = document.createElement('span');
      sp.textContent = d.label;
      label.appendChild(cb);
      label.appendChild(sp);
    } else {
      const sp = document.createElement('span');
      sp.className = 'ws-careers-filter-label';
      sp.textContent = d.label;
      const inp = document.createElement('input');
      inp.type = d.type;
      inp.className = 'ws-input ws-careers-filter-input';
      inp.setAttribute('data-cfilter', d.key);
      inp.setAttribute('data-cfilter-scope', scope);
      inp.placeholder = d.placeholder || '';
      inp.min = '0';
      inp.step = '1';
      const val = f[d.key];
      inp.value = (val === null || val === undefined) ? '' : String(val);
      inp.addEventListener('input', wsOnCareerFilterInput);
      inp.addEventListener('blur', wsSyncCareerFilterInputs);
      label.appendChild(sp);
      label.appendChild(inp);
    }
    grid.appendChild(label);
  }
  root.appendChild(grid);
}

// Client-side filter parity with backend career.py::_job_passes_filters
function wsSalaryMaxNumber(salaryText) {
  const s = String(salaryText || '');
  const re = /\d[\d\s\u00a0\u202f]*(?:[.,]\d+)?/g;
  let m, mx = null;
  while ((m = re.exec(s))) {
    const raw = m[0].replace(/[\s\u00a0\u202f]/g, '').replace(',', '.');
    const n = parseFloat(raw);
    if (isFinite(n) && n > 0) mx = (mx === null) ? n : Math.max(mx, n);
  }
  return mx;
}
function wsParsePostedDate(s) {
  let t = String(s || '').trim();
  if (!t) return NaN;
  if (!/[zZ]$|[+-]\d{2}:?\d{2}$/.test(t)) {
    t += t.includes('T') ? 'Z' : 'T00:00:00Z';
  }
  return Date.parse(t);
}
function wsJobPassesCareerFilters(j, f) {
  const x = f || wsCareersFilters;
  if (!x) return true;
  const norm = (v) => String(v || '').toLowerCase().replace(/ё/g, 'е');
  if (x.remote_only) {
    const hay = norm((j.work_type || '') + ' ' + (j.location || '') + ' ' + (j.snippet || ''));
    if (!/remote|удален|дистанцион/.test(hay)) return false;
  }
  if (x.city) {
    const city = norm(x.city).trim();
    const locRaw = (j.location && String(j.location).trim()) ? j.location : (j.snippet || '');
    if (city && !norm(locRaw).includes(city)) return false;
  }
  if (x.salary_min !== null && x.salary_min !== undefined) {
    const mx = wsSalaryMaxNumber(j.salary);
    if (mx !== null && mx < Number(x.salary_min)) return false;
  }
  if (x.fresh_days !== null && x.fresh_days !== undefined) {
    const ts = wsParsePostedDate(j.posted_at);
    if (!isFinite(ts)) return false;
    if (Date.now() - ts > Number(x.fresh_days) * 86400000) return false;
  }
  if (x.max_applicants !== null && x.max_applicants !== undefined) {
    if (j.applicants_count === null || j.applicants_count === undefined) return false;
    if (Number(j.applicants_count) > Number(x.max_applicants)) return false;
  }
  return true;
}

function wsCareersStatus(text, cls, pane) {
  // pane: 'scanner' (default) or 'rate'
  const id = (pane === 'rate') ? 'ws-rate-status' : 'ws-careers-status';
  const el = document.getElementById(id);
  if (!el) return;
  el.textContent = text || '';
  el.className = 'ws-careers-status' + (cls ? ' ' + cls : '');
}

function wsCareersAccountSite() {
  // Pre-fill the site URL from the active account's site domain, if known.
  const acc = wsAccount;
  if (acc && acc.site_domain) return 'https://' + acc.site_domain;
  return '';
}

function wsCareersResumeLabel() {
  const active = document.querySelector('.ws-careers-tab.active');
  return active ? active.textContent.trim() : '';
}

function wsSwitchCareersSubtab(name) {
  wsCareersActiveSubtab = name;
  const scannerPane = document.getElementById('ws-careers-pane-scanner');
  const ratePane = document.getElementById('ws-careers-pane-rate');
  const skilgapsPane = document.getElementById('ws-careers-pane-skilgaps');
  const scannerTab = document.getElementById('ws-careers-subtab-scanner');
  const rateTab = document.getElementById('ws-careers-subtab-rate');
  const skilgapsTab = document.getElementById('ws-careers-subtab-skilgaps');
  if (scannerPane) scannerPane.hidden = (name !== 'scanner');
  if (ratePane) ratePane.hidden = (name !== 'rate');
  if (skilgapsPane) skilgapsPane.hidden = (name !== 'skilgaps');
  if (scannerTab) scannerTab.classList.toggle('active', name === 'scanner');
  if (rateTab) rateTab.classList.toggle('active', name === 'rate');
  if (skilgapsTab) skilgapsTab.classList.toggle('active', name === 'skilgaps');
  if (name === 'rate') {
    wsLoadRatedJobs();
  }
  if (name === 'skilgaps') {
    wsLoadSkillGapsResumeTabs();
    wsLoadSkillGapsScans();
    wsLoadSkillGaps();
  }
}

async function wsLoadCareers() {
  const accId = (wsAccount && wsAccount.id) || 0;
  if (!accId) return;
  if (wsCareerFiltersAccountId !== accId) {
    wsCareerFiltersAccountId = accId;
    wsLoadCareerFilters();
  }
  const tabsEl = document.getElementById('ws-careers-tabs');
  const toolbar = document.getElementById('ws-careers-toolbar');
  if (tabsEl) {
    tabsEl.innerHTML = '';
    const rr = await apiGet('/api/resumes?account_id=' + accId);
    const resumes = (rr.ok && rr.items) || [];
    if (!resumes.length) {
      const empty = document.createElement('div');
      empty.className = 'ws-item-empty';
      empty.textContent = 'No resumes yet. Add one in the Resume tab, then send it to scan.';
      tabsEl.appendChild(empty);
      if (toolbar) toolbar.hidden = true;
      const list = document.getElementById('ws-careers-list');
      if (list) list.innerHTML = '';
      return;
    }
    for (const r of resumes) {
      const tab = document.createElement('button');
      tab.className = 'ws-careers-tab' + (wsActiveCareersResumeId === r.id ? ' active' : '');
      tab.textContent = r.title || ('Resume #' + r.id);
      tab.addEventListener('click', () => {
        wsActiveCareersResumeId = r.id;
        wsCareersPage = 1;  // Reset pagination when switching resumes
        wsRatedPage = 1;
        document.querySelectorAll('.ws-careers-tab').forEach(t => t.classList.remove('active'));
        tab.classList.add('active');
        wsLoadCareersJobs(r.id);
        wsLoadRatedJobs();
      });
      tabsEl.appendChild(tab);
    }
    if (toolbar) toolbar.hidden = false;
    if (wsActiveCareersResumeId == null) wsActiveCareersResumeId = resumes[0].id;
  }
  await wsLoadCareersJobs(wsActiveCareersResumeId);
  wsLoadRatedJobs();
}

async function wsLoadCareersJobs(resumeId) {
  if (!resumeId) return;
  const accId = (wsAccount && wsAccount.id) || 0;
  const r = await wsCareersApi('/jobs?account_id=' + accId + '&resume_id=' + resumeId);
  const list = document.getElementById('ws-careers-list');
  if (list) {
    const allItems = (r.ok && r.items) || [];
    const items = allItems.filter(j => wsJobPassesCareerFilters(j, wsListFilters));
    // Sort: rated jobs first (by rating desc), then unrated (by id desc)
    items.sort((a, b) => {
      const ar = a.rating || 0;
      const br = b.rating || 0;
      if (ar !== br) return br - ar;
      return (b.id || 0) - (a.id || 0);
    });
    // Client-side pagination: 10 per page
    const PAGE_SIZE = 10;
    const totalPages = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
    const currentPage = wsCareersPage || 1;
    const start = (currentPage - 1) * PAGE_SIZE;
    const pageItems = items.slice(start, start + PAGE_SIZE);
    
    list.innerHTML = '';
    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'ws-item-empty';
      empty.textContent = allItems.length
        ? 'No vacancies match the current filters (' + allItems.length + ' saved, 0 shown).'
        : 'No vacancies yet for this resume. Run a scan.';
      list.appendChild(empty);
    } else {
      for (const j of pageItems) list.appendChild(wsCareersJobCard(j));
      // Add pagination controls
      if (totalPages > 1) {
        const pagination = document.createElement('div');
        pagination.className = 'ws-careers-pagination';
        const prevBtn = document.createElement('button');
        prevBtn.className = 'ws-btn-ghost ws-btn-small';
        prevBtn.textContent = '←';
        prevBtn.disabled = (currentPage <= 1);
        prevBtn.addEventListener('click', () => {
          wsCareersPage = currentPage - 1;
          wsLoadCareersJobs(resumeId);
        });
        const info = document.createElement('span');
        info.className = 'ws-careers-page-info';
        info.textContent = `Page ${currentPage} of ${totalPages} (${items.length} total)`;
        const nextBtn = document.createElement('button');
        nextBtn.className = 'ws-btn-ghost ws-btn-small';
        nextBtn.textContent = '→';
        nextBtn.disabled = (currentPage >= totalPages);
        nextBtn.addEventListener('click', () => {
          wsCareersPage = currentPage + 1;
          wsLoadCareersJobs(resumeId);
        });
        pagination.appendChild(prevBtn);
        pagination.appendChild(info);
        pagination.appendChild(nextBtn);
        list.appendChild(pagination);
      }
    }
  }
  const runs = await wsCareersApi('/runs?account_id=' + accId + '&resume_id=' + resumeId);
  const running = ((runs.ok && runs.items) || []).find(x => x.status === 'running');
  const scanBtn = document.getElementById('ws-careers-scan');
  const cancelBtn = document.getElementById('ws-careers-cancel');
  if (running) {
    if (scanBtn) scanBtn.disabled = true;
    if (cancelBtn) cancelBtn.disabled = false;
    wsCareersStatus('Scan running… ' + (running.note || ''), 'run', 'scanner');
  } else {
    if (scanBtn) scanBtn.disabled = false;
    if (cancelBtn) cancelBtn.disabled = true;
  }
}

function wsCareersJobCard(j) {
  const card = document.createElement('div');
  card.className = 'ws-careers-job';
  const head = document.createElement('div');
  head.className = 'ws-careers-job-head';
  const title = document.createElement('span');
  title.className = 'ws-careers-job-title';
  title.textContent = j.title || '(untitled)';
  head.appendChild(title);

  // Rating badge (if scored)
  if (j.rating && j.rating > 0) {
    const rating = document.createElement('div');
    const cls = j.rating >= 80 ? 'high' : (j.rating >= 50 ? 'mid' : 'low');
    rating.className = 'ws-careers-rating ' + cls;
    rating.textContent = j.rating;  // no % symbol (1-100 scale, not percentage)
    rating.title = j.rating_reasoning || '';  // tooltip shows LLM justification
    const ratingRow = document.createElement('div');
    ratingRow.className = 'ws-careers-job-rating-row';
    ratingRow.appendChild(rating);
    head.appendChild(ratingRow);
  }

  card.appendChild(head);

  // Tags row: work_type, employment_type, experience
  const tagBits = [];
  if (j.work_type) tagBits.push(j.work_type);
  if (j.employment_type) tagBits.push(j.employment_type);
  if (j.experience) tagBits.push(j.experience);
  if (tagBits.length) {
    const tags = document.createElement('div');
    tags.className = 'ws-careers-job-tags';
    for (const t of tagBits) {
      const chip = document.createElement('span');
      chip.className = 'ws-careers-job-tag';
      chip.textContent = t;
      tags.appendChild(chip);
    }
    card.appendChild(tags);
  }

  const meta = document.createElement('div');
  meta.className = 'ws-careers-job-meta';
  const bits = [];
  if (j.company) bits.push(j.company);
  if (j.salary) bits.push(j.salary);
  if (j.location) bits.push(j.location);
  meta.textContent = bits.join(' · ');
  card.appendChild(meta);

  // Publication date + applicant count (extracted from the vacancy page)
  const facts = document.createElement('div');
  facts.className = 'ws-careers-job-facts';
  let dateText = '—';
  if (j.posted_at) {
    const ts = wsParsePostedDate(j.posted_at);
    dateText = isFinite(ts) ? new Date(ts).toLocaleDateString('ru-RU') : String(j.posted_at);
  }
  const applicantsText = (j.applicants_count === null || j.applicants_count === undefined)
    ? '—' : String(j.applicants_count);
  facts.textContent = 'Posted: ' + dateText + ' · Applicants: ' + applicantsText;
  facts.title = 'Publication date and applicant count (from the vacancy page)';
  card.appendChild(facts);

  if (j.snippet) {
    const sn = document.createElement('div');
    sn.className = 'ws-careers-job-snippet';
    sn.textContent = j.snippet;
    card.appendChild(sn);
  }

  function addList(label, text) {
    if (!text) return;
    const lines = text.split('\n').map(s => s.replace(/^[-•*]\s*/, '').trim()).filter(Boolean);
    if (!lines.length) return;
    const block = document.createElement('div');
    block.className = 'ws-careers-job-block';
    const h = document.createElement('div');
    h.className = 'ws-careers-job-block-title';
    h.textContent = label;
    const ul = document.createElement('ul');
    ul.className = 'ws-careers-job-block-list';
    for (const ln of lines.slice(0, 5)) {
      const li = document.createElement('li');
      li.textContent = ln;
      ul.appendChild(li);
    }
    block.appendChild(h);
    block.appendChild(ul);
    card.appendChild(block);
  }
  addList('Responsibilities', j.responsibilities);
  addList('Requirements', j.requirements);

  // Expandable rating details: 4 criteria, verdict, both-run reasoning
  if (j.rating && j.rating > 0) {
    const hasSubs = (j.rating_skills !== null && j.rating_skills !== undefined) ||
      (j.rating_experience !== null && j.rating_experience !== undefined) ||
      (j.rating_industry !== null && j.rating_industry !== undefined) ||
      (j.rating_location !== null && j.rating_location !== undefined);
    if (hasSubs || j.rating_verdict || j.rating_reasoning) {
      const details = document.createElement('details');
      details.className = 'ws-careers-rating-details';
      const summary = document.createElement('summary');
      summary.textContent = (j.rating_verdict ? j.rating_verdict : 'Rating details') +
        ' — 4 criteria & reasoning';
      details.appendChild(summary);
      if (hasSubs) {
        const grid = document.createElement('div');
        grid.className = 'ws-careers-rating-grid';
        const cells = [
          ['Skills', j.rating_skills],
          ['Experience', j.rating_experience],
          ['Industry', j.rating_industry],
          ['Location / format / salary', j.rating_location],
        ];
        for (const [label, val] of cells) {
          const cell = document.createElement('div');
          cell.className = 'ws-careers-rating-cell';
          const l = document.createElement('span');
          l.className = 'ws-careers-rating-cell-label';
          l.textContent = label;
          const v = document.createElement('strong');
          v.className = 'ws-careers-rating-cell-val';
          v.textContent = (val === null || val === undefined) ? '—' : (val + ' / 25');
          cell.appendChild(l);
          cell.appendChild(v);
          grid.appendChild(cell);
        }
        details.appendChild(grid);
      }
      if (j.rating_verdict) {
        const verdict = document.createElement('div');
        verdict.className = 'ws-careers-rating-verdict';
        verdict.textContent = 'Verdict: ' + j.rating_verdict;
        details.appendChild(verdict);
      }
      if (j.rating_reasoning) {
        const rz = document.createElement('div');
        rz.className = 'ws-careers-rating-reasoning';
        rz.textContent = j.rating_reasoning;
        details.appendChild(rz);
      }
      card.appendChild(details);
    }
  }

  // Skills extracted from this vacancy (populated during rating)
  let skillsArr = j.skills;
  if (typeof skillsArr === 'string') {
    try { skillsArr = JSON.parse(skillsArr); } catch (_) { skillsArr = null; }
  }
  if (Array.isArray(skillsArr) && skillsArr.length) {
    const skillsDiv = document.createElement('div');
    skillsDiv.className = 'ws-careers-job-skills';
    skillsDiv.style.cssText = 'display:flex;flex-wrap:wrap;gap:4px;margin-top:6px;';
    const skillsLabel = document.createElement('span');
    skillsLabel.style.cssText = 'font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:0.5px;color:var(--ws-text-muted,#888);width:100%;';
    skillsLabel.textContent = 'Skills required';
    skillsDiv.appendChild(skillsLabel);
    for (const sk of skillsArr) {
      const chip = document.createElement('span');
      chip.style.cssText = 'display:inline-block;padding:2px 8px;border-radius:10px;font-size:11px;background:rgba(59,130,246,0.1);color:#60a5fa;border:1px solid rgba(59,130,246,0.25);';
      chip.textContent = sk;
      skillsDiv.appendChild(chip);
    }
    card.appendChild(skillsDiv);
  }

  // Open button at the bottom, below the rating
  const btnRow = document.createElement('div');
  btnRow.className = 'ws-careers-job-actions';
  const open = document.createElement('button');
  open.className = 'ws-careers-open';
  open.textContent = 'Open';
  open.addEventListener('click', async () => {
    const accId = (wsAccount && wsAccount.id) || 1;
    if (!j.url) {
      wsCareersStatus('No vacancy URL captured — re-run the scan to get links.', 'err', 'scanner');
      return;
    }
    // Reuse the existing open-site endpoint: opens a real headed browser window
    // with this account's cookies, pointed at the vacancy URL.
    let rr = await apiPost(`/api/accounts/${accId}/open-site`, { url: j.url });
    // session cookies can go stale between scans — retry once after a beat
    if (!rr.ok) {
      await new Promise(res => setTimeout(res, 1500));
      rr = await apiPost(`/api/accounts/${accId}/open-site`, { url: j.url });
    }
    if (rr.ok) {
      wsCareersStatus('Opened "' + (j.title || j.url) + '" in a browser window.', '', 'scanner');
    } else {
      wsCareersStatus('Open failed: ' + (rr.message || rr.error || 'unknown') +
        ' — cookies may be expired, re-login on the Home tab.', 'err', 'scanner');
    }
  });
  btnRow.appendChild(open);

  // Apply button (no cover letter)
  const applyPlain = document.createElement('button');
  applyPlain.className = 'ws-careers-apply';
  applyPlain.textContent = 'Apply';
  applyPlain.addEventListener('click', async () => {
    const accId = (wsAccount && wsAccount.id) || 1;
    const resumeId = wsActiveCareersResumeId;
    if (!j.url) {
      wsCareersStatus('No vacancy URL — cannot apply.', 'err', 'scanner');
      return;
    }
    wsCareersStatus('Applying to "' + (j.title || j.url) + '"…', 'run', 'scanner');
    const r = await wsCareersApi('/apply', {
      account_id: accId, resume_id: resumeId, job: j, with_cover: false
    });
    if (!r.ok) {
      wsCareersStatus('Apply failed: ' + (r.error || 'unknown'), 'err', 'scanner');
      return;
    }
    if (r.applied) {
      wsCareersStatus('Applied to "' + (j.title || j.url) + '". ' +
        (r.message || ''), r.verified ? '' : 'run', 'scanner');
    } else {
      wsCareersStatus('No apply action: ' + (r.message || 'button not found'), 'err', 'scanner');
    }
  });
  btnRow.appendChild(applyPlain);

  // Apply with cover letter (LLM-drafted)
  const applyCover = document.createElement('button');
  applyCover.className = 'ws-careers-apply ws-careers-apply-cover';
  applyCover.textContent = 'Apply + cover letter';
  applyCover.addEventListener('click', async () => {
    const accId = (wsAccount && wsAccount.id) || 1;
    const resumeId = wsActiveCareersResumeId;
    if (!resumeId) {
      wsCareersStatus('Select a resume tab first — the letter is generated from it.', 'err', 'scanner');
      return;
    }
    if (!j.url) {
      wsCareersStatus('No vacancy URL — cannot apply.', 'err', 'scanner');
      return;
    }
    // 1) Draft the cover letter
    wsCareersStatus('Drafting cover letter for "' + (j.title || j.url) + '"…', 'run', 'scanner');
    const dl = await wsCareersApi('/cover-letter', {
      account_id: accId, resume_id: resumeId, job: j
    }, 'POST');
    if (!dl.ok || !dl.letter) {
      wsCareersStatus('Could not draft cover letter: ' + (dl.error || 'unknown'), 'err', 'scanner');
      return;
    }
    // 2) Show it in a modal so the user can review / edit / cancel
    const modal = document.getElementById('ws-cover-letter-modal');
    const body = document.getElementById('ws-cover-letter-body');
    const closeBtn = document.getElementById('ws-cover-letter-close');
    const submitBtn = document.getElementById('ws-cover-letter-submit');
    body.value = dl.letter;
    modal.hidden = false;
    closeBtn.onclick = () => { modal.hidden = true; };
    submitBtn.onclick = async () => {
      modal.hidden = true;
      wsCareersStatus('Submitting application + cover letter…', 'run', 'scanner');
      const r = await wsCareersApi('/apply', {
        account_id: accId, resume_id: resumeId, job: j,
        with_cover: true, cover_text: body.value
      });
      if (!r.ok) {
        wsCareersStatus('Apply failed: ' + (r.error || 'unknown'), 'err', 'scanner');
        return;
      }
      wsCareersStatus(r.applied
        ? 'Applied to "' + (j.title || j.url) + '" with cover letter. ' + (r.message || '')
        : 'No apply action: ' + (r.message || 'button not found'),
        r.applied ? (r.verified ? '' : 'run') : 'err', 'scanner');
    };
  });
  btnRow.appendChild(applyCover);

  card.appendChild(btnRow);

  return card;
}

async function wsCareersStartScan() {
  const accId = (wsAccount && wsAccount.id) || 1;
  if (!wsActiveCareersResumeId) {
    wsCareersStatus('Select a resume tab first — scans are isolated per resume.', 'err', 'scanner');
    return;
  }
  const url = document.getElementById('ws-careers-url').value.trim() || wsCareersAccountSite();
  if (!url) { wsCareersStatus('Enter a site URL first.', 'err', 'scanner'); return; }

  const limitEl = document.getElementById('ws-careers-limit');
  const limit = limitEl ? parseInt(limitEl.value || '0', 10) : 0;
  wsScanFilters = wsNormalizeCareerFilters(wsScanFilters);

  const scanBtn = document.getElementById('ws-careers-scan');
  const cancelBtn = document.getElementById('ws-careers-cancel');
  scanBtn.disabled = true;
  cancelBtn.disabled = false;
  wsCareersStatus('Starting scan on resume "' + (wsCareersResumeLabel() || wsActiveCareersResumeId) + '"…', 'run', 'scanner');

  const r = await wsCareersApi('/scan', { account_id: accId, site_url: url, resume_id: wsActiveCareersResumeId, max_jobs: limit, demo: false, filters: wsScanFilters });
  if (!r.ok || !r.run_id) {
    wsCareersStatus('Scan failed: ' + (r.error || 'unknown'), 'err', 'scanner');
    scanBtn.disabled = false; cancelBtn.disabled = true;
    return;
  }
  wsCareersActiveRunId = r.run_id;

  // poll status
  if (wsCareersPoll) clearInterval(wsCareersPoll);
  wsCareersPoll = setInterval(async () => {
    const st = await wsCareersApi('/status/' + wsCareersActiveRunId);
    if (!st.ok) return;
    const note = st.note ? ' — ' + st.note : '';
    if (st.status === 'running') {
      wsCareersStatus('Scanning… found ' + (st.jobs_found || 0) + ' job(s)' + note, 'run', 'scanner');
      wsLoadCareersJobs(wsActiveCareersResumeId);
    } else {
      clearInterval(wsCareersPoll);
      wsCareersPoll = null;
      wsCareersActiveRunId = null;
      scanBtn.disabled = false; cancelBtn.disabled = true;
      if (st.status === 'done') {
        wsCareersStatus('Scan complete: ' + (st.jobs_found || 0) + ' new vacancy(ies).' + note, '', 'scanner');
      } else if (st.status === 'cancelled') {
        wsCareersStatus('Scan cancelled.' + note, '', 'scanner');
      } else {
        wsCareersStatus('Scan ended: ' + st.status + note, 'err', 'scanner');
      }
      wsLoadCareersJobs(wsActiveCareersResumeId);
    }
  }, 3000);
}

async function wsCareersCancelScan() {
  if (!wsCareersActiveRunId) {
    wsCareersStatus('No running scan to cancel.', '', 'scanner');
    return;
  }
  const runId = wsCareersActiveRunId;
  await wsCareersApi('/cancel/' + runId, {}, 'POST');
  wsCareersStatus('Cancelling scan…', 'run', 'scanner');
}

document.getElementById('ws-careers-scan').addEventListener('click', wsCareersStartScan);
document.getElementById('ws-careers-cancel').addEventListener('click', wsCareersCancelScan);

// Clear all saved vacancies (for the active resume, or all if none selected)
document.getElementById('ws-careers-clear')?.addEventListener('click', async () => {
  if (!wsActiveCareersResumeId) {
    wsCareersStatus('Select a resume tab first — scans are isolated per resume.', 'err', 'scanner');
    return;
  }
  const accId = (wsAccount && wsAccount.id) || 1;
  if (!(await wsConfirm('Delete all saved vacancies for this resume?', 'Clear scans'))) return;
  const qs = 'account_id=' + accId + '&resume_id=' + wsActiveCareersResumeId;
  const rr = await apiDelete('/api/careers/jobs?' + qs);
  wsCareersStatus('Cleared ' + (rr.deleted ?? 0) + ' vacancy(ies).', '', 'scanner');
  wsLoadCareersJobs(wsActiveCareersResumeId);
});

// Sub-tab switching
document.getElementById('ws-careers-subtab-scanner')?.addEventListener('click', () => wsSwitchCareersSubtab('scanner'));
document.getElementById('ws-careers-subtab-rate')?.addEventListener('click', () => wsSwitchCareersSubtab('rate'));
document.getElementById('ws-careers-subtab-skilgaps')?.addEventListener('click', () => wsSwitchCareersSubtab('skilgaps'));
document.getElementById('ws-skillgaps-run')?.addEventListener('click', wsRunSkillGaps);

// ── Rate vacancies (LLM scoring) ──────────────────────────────

async function wsLoadRatedJobs() {
  const accId = (wsAccount && wsAccount.id) || 0;
  if (!accId) return;
  const resumeId = wsActiveCareersResumeId;
  const r = await wsCareersApi('/rated?account_id=' + accId + (resumeId ? '&resume_id=' + resumeId : ''));
  const list = document.getElementById('ws-rated-list');
  if (!list) return;
  list.innerHTML = '';
  const allItems = (r.ok && r.items) || [];
  const items = allItems.filter(j => wsJobPassesCareerFilters(j, wsRatedFilters));
  if (!items.length) {
    const empty = document.createElement('div');
    empty.className = 'ws-item-empty';
    empty.textContent = allItems.length
      ? 'No rated vacancies match the current filters (' + allItems.length + ' rated, 0 shown).'
      : 'No rated vacancies yet. Run the Rate Vacancies section first.';
    list.appendChild(empty);
  } else {
    // Client-side pagination: 10 per page
    const PAGE_SIZE = 10;
    const totalPages = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
    const currentPage = wsRatedPage || 1;
    const start = (currentPage - 1) * PAGE_SIZE;
    const pageItems = items.slice(start, start + PAGE_SIZE);
    
    for (const j of pageItems) list.appendChild(wsCareersJobCard(j));
    
    if (totalPages > 1) {
      const pagination = document.createElement('div');
      pagination.className = 'ws-careers-pagination';
      const prevBtn = document.createElement('button');
      prevBtn.className = 'ws-btn-ghost ws-btn-small';
      prevBtn.textContent = '←';
      prevBtn.disabled = (currentPage <= 1);
      prevBtn.addEventListener('click', () => {
        wsRatedPage = currentPage - 1;
        wsLoadRatedJobs();
      });
      const info = document.createElement('span');
      info.className = 'ws-careers-page-info';
      info.textContent = `Page ${currentPage} of ${totalPages} (${items.length} total)`;
      const nextBtn = document.createElement('button');
      nextBtn.className = 'ws-btn-ghost ws-btn-small';
      nextBtn.textContent = '→';
      nextBtn.disabled = (currentPage >= totalPages);
      nextBtn.addEventListener('click', () => {
        wsRatedPage = currentPage + 1;
        wsLoadRatedJobs();
      });
      pagination.appendChild(prevBtn);
      pagination.appendChild(info);
      pagination.appendChild(nextBtn);
      list.appendChild(pagination);
    }
  }
}

async function wsRateStart() {
  const accId = (wsAccount && wsAccount.id) || 1;
  const resumeId = wsActiveCareersResumeId;
  if (!resumeId) {
    wsCareersStatus('Select a resume tab first — ratings are isolated per resume.', 'err', 'rate');
    return;
  }
  const limitEl = document.getElementById('ws-rate-limit');
  const limit = limitEl ? parseInt(limitEl.value || '0', 10) : 0;
  
  const startBtn = document.getElementById('ws-rate-start');
  const cancelBtn = document.getElementById('ws-rate-cancel');
  startBtn.disabled = true;
  cancelBtn.disabled = false;
  
  wsCareersStatus('Rating ' + (limit || 'up to 10') + ' vacancy(ies) against resume ' + resumeId + '… (2 runs, ~6-10s per vacancy)', 'run', 'rate');
  
  try {
    const r = await wsCareersApi('/rate', { account_id: accId, resume_id: resumeId, limit });
    if (!r.ok) {
      throw new Error(r.error || 'unknown');
    }
    
    // Success — update UI now
    startBtn.disabled = false;
    cancelBtn.disabled = true;
    const failed = r.failed || 0;
    wsCareersStatus('Rated ' + (r.rated || 0) + ' vacancy(ies).' +
      (failed ? ' Failed (left unrated): ' + failed + '.' : ''),
      (failed && !r.rated) ? 'err' : '', 'rate');
    wsLoadRatedJobs();
    wsLoadCareersJobs(resumeId);
    wsLoadSkillGaps();
  } catch (err) {
    startBtn.disabled = false;
    cancelBtn.disabled = true;
    wsCareersStatus('Rate failed: ' + (err.message || 'unknown'), 'err', 'rate');
  }
}

// ── Skill gaps (post-rating analysis) ─────────────────────────

function wsRenderSkillGaps(gaps) {
  const body = document.getElementById('ws-skill-gaps-body');
  if (!body) return;
  if (!gaps) {
    body.innerHTML = '<div class="ws-item-empty">No skill gaps yet. Rate vacancies first — the AI will compare their skills against your resume and suggest what to add.</div>';
    return;
  }
  body.innerHTML = '';
  const statsRow = document.createElement('div');
  statsRow.style.cssText = 'font-size:12px;color:var(--ws-text-muted,#888);margin-bottom:8px;';
  statsRow.textContent = (gaps.rated_jobs || 0) + ' vacancies rated · ' +
    ((gaps.unique_skills || []).length) + ' unique skills extracted';
  body.appendChild(statsRow);

  // Show all unique skills as green chips
  const allSkills = gaps.unique_skills || [];
  if (allSkills.length) {
    const label = document.createElement('div');
    label.style.cssText = 'font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:0.5px;color:var(--ws-text-muted,#888);margin-bottom:4px;';
    label.textContent = 'All skills from rated vacancies';
    body.appendChild(label);
    const grid = document.createElement('div');
    grid.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;margin-bottom:10px;';
    for (const s of allSkills) {
      const chip = document.createElement('span');
      chip.style.cssText = 'display:inline-block;padding:3px 10px;border-radius:12px;font-size:12px;background:rgba(34,197,94,0.12);color:#4ade80;border:1px solid rgba(34,197,94,0.25);';
      chip.textContent = s;
      grid.appendChild(chip);
    }
    body.appendChild(grid);
  }

  const missing = gaps.missing_skills || [];
  if (missing.length) {
    const missLabel = document.createElement('div');
    missLabel.style.cssText = 'font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:0.5px;color:var(--ws-text-muted,#888);margin-bottom:4px;';
    missLabel.textContent = 'Missing from your resume';
    body.appendChild(missLabel);
    const missGrid = document.createElement('div');
    missGrid.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;margin-bottom:10px;';
    for (const s of missing) {
      const chip = document.createElement('span');
      chip.style.cssText = 'display:inline-block;padding:3px 10px;border-radius:12px;font-size:12px;background:rgba(239,68,68,0.12);color:#f87171;border:1px solid rgba(239,68,68,0.25);';
      chip.textContent = s;
      missGrid.appendChild(chip);
    }
    body.appendChild(missGrid);
  }

  if (gaps.advice) {
    const advLabel = document.createElement('div');
    advLabel.style.cssText = 'font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:0.5px;color:var(--ws-text-muted,#888);margin-bottom:4px;';
    advLabel.textContent = 'Advice — what to add for 100% approval';
    body.appendChild(advLabel);
    const advText = document.createElement('div');
    advText.style.cssText = 'font-size:13px;line-height:1.5;white-space:pre-wrap;padding:10px 14px;border-radius:8px;background:rgba(245,158,11,0.06);border:1px solid rgba(245,158,11,0.2);';
    advText.textContent = gaps.advice;
    body.appendChild(advText);
  }
}

// Load the last persisted skill-gaps row for the active resume
async function wsLoadSkillGaps() {
  const accId = (wsAccount && wsAccount.id) || 0;
  if (!accId) return;
  const resumeId = wsActiveCareersResumeId;
  const r = await wsCareersApi('/skill-gaps?account_id=' + accId + (resumeId ? '&resume_id=' + resumeId : ''));
  wsRenderSkillGaps((r.ok && r.gaps) ? r.gaps : null);
}

// Load the scan selector for the Skill Gaps tab
async function wsLoadSkillGapsScans() {
  const accId = (wsAccount && wsAccount.id) || 0;
  if (!accId) return;
  const resumeId = wsActiveCareersResumeId;
  const sel = document.getElementById('ws-skillgaps-scan-select');
  if (!sel) return;
  const r = await wsCareersApi('/runs?account_id=' + accId + (resumeId ? '&resume_id=' + resumeId : ''));
  const runs = (r.ok && r.items) || [];
  sel.innerHTML = '<option value="">All scans (this resume)</option>';
  for (const run of runs) {
    const opt = document.createElement('option');
    opt.value = run.id;
    const ts = (run.started_at || '').replace('T', ' ').slice(0, 16);
    opt.textContent = 'Scan ' + run.id + (ts ? ' · ' + ts : '') + (run.status ? ' · ' + run.status : '');
    sel.appendChild(opt);
  }
}

// On-demand skill-gap generation (all scans, or a single selected scan)
async function wsRunSkillGaps() {
  const accId = (wsAccount && wsAccount.id) || 0;
  if (!accId) return;
  const resumeId = wsActiveCareersResumeId;
  const sel = document.getElementById('ws-skillgaps-scan-select');
  const runId = sel ? sel.value : '';
  const btn = document.getElementById('ws-skillgaps-run');
  if (btn) { btn.disabled = true; btn.textContent = 'Generating…'; }
  const body = document.getElementById('ws-skill-gaps-body');
  if (body) body.innerHTML = '<div class="ws-item-empty">Generating…</div>';
  try {
    const r = await wsCareersApi('/skill-gaps/run', {
      account_id: accId, resume_id: resumeId || undefined,
      run_id: runId || undefined,
    }, 'POST');
    if (!r.ok) throw new Error(r.error || 'unknown');
    wsLoadSkillGaps();
  } catch (err) {
    if (body) body.innerHTML = '<div class="ws-item-empty" style="color:#f87171;">Failed: ' + err.message + '</div>';
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Generate'; }
  }
}

// Render resume picker tabs for the Skill Gaps sub-pane
async function wsLoadSkillGapsResumeTabs() {
  const accId = (wsAccount && wsAccount.id) || 0;
  if (!accId) return;
  const tabsEl = document.getElementById('ws-skilgaps-tabs');
  if (!tabsEl) return;
  tabsEl.innerHTML = '';
  const rr = await apiGet('/api/resumes?account_id=' + accId);
  const resumes = (rr.ok && rr.items) || [];
  if (!resumes.length) {
    tabsEl.innerHTML = '<div class="ws-item-empty">No resumes yet.</div>';
    return;
  }
  for (const r of resumes) {
    const btn = document.createElement('button');
    btn.className = 'ws-careers-tab' + (String(wsActiveCareersResumeId) === String(r.id) ? ' active' : '');
    btn.textContent = r.title || ('Resume #' + r.id);
    btn.addEventListener('click', () => {
      wsActiveCareersResumeId = r.id;
      tabsEl.querySelectorAll('.ws-careers-tab').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      wsLoadSkillGapsScans();
      wsLoadSkillGaps();
    });
    tabsEl.appendChild(btn);
  }
}

document.getElementById('ws-rate-start')?.addEventListener('click', wsRateStart);
document.getElementById('ws-rate-cancel')?.addEventListener('click', async () => {
  const accId = (wsAccount && wsAccount.id) || 1;
  
  wsCareersStatus('Cancelling…', 'run', 'rate');
  const r = await wsCareersApi('/rate-cancel', {}, 'POST');
  if (!r.ok) {
    wsCareersStatus('Nothing to cancel (no rate job running).', '', 'rate');
    return;
  }
  
  // Poll /rate-status until not running
  let tries = 0;
  const poll = setInterval(async () => {
    tries += 1;
    if (tries > 60) { 
      clearInterval(poll);
      wsCareersStatus('Cancel timed out.', 'err', 'rate');
      return; 
    }
    const st = await wsCareersApi('/rate-status');
    if (!st.running) {
      clearInterval(poll);
      wsCareersStatus('Rating cancelled.', '', 'rate');
      document.getElementById('ws-rate-start').disabled = false;
      document.getElementById('ws-rate-cancel').disabled = true;
      wsLoadRatedJobs();
      wsLoadCareersJobs(wsActiveCareersResumeId);
    }
  }, 2000);
});

// ── Enrich details (fill responsibilities/requirements from detail pages) ──
async function wsEnrichStart() {
  const accId = (wsAccount && wsAccount.id) || 1;
  const resumeId = wsActiveCareersResumeId;
  if (!resumeId) {
    const st = document.getElementById('ws-enrich-status');
    if (st) st.textContent = 'Select a resume tab first — enrichment is isolated per resume.';
    return;
  }
  const limitEl = document.getElementById('ws-rate-limit');
  const limit = limitEl ? parseInt(limitEl.value || '0', 10) : 0;

  const startBtn = document.getElementById('ws-enrich-start');
  startBtn.disabled = true;
  wsCareersStatus('Enriching up to ' + (limit || 10) + ' vacancy detail(s)…', 'run', 'rate');

  try {
    const r = await wsCareersApi('/enrich', { account_id: accId, resume_id: resumeId, limit });
    if (!r.ok) throw new Error(r.error || 'unknown');
    startBtn.disabled = false;
    wsCareersStatus('Enriched ' + (r.enriched || 0) + ' vacancy detail(s).', '', 'rate');
    wsLoadRatedJobs();
    wsLoadCareersJobs(resumeId);
  } catch (err) {
    startBtn.disabled = false;
    wsCareersStatus('Enrich failed: ' + (err.message || 'unknown'), 'err', 'rate');
  }
}
document.getElementById('ws-enrich-start')?.addEventListener('click', wsEnrichStart);

// Build the three filter panels (scan form + collected list + rated list)
wsBuildCareerFilterPanel('ws-scan-filters', 'Search filters (applied to scan and results)', 'scan');
wsBuildCareerFilterPanel('ws-list-filters', 'Filter collected vacancies', 'list');
wsBuildCareerFilterPanel('ws-rated-filters', 'Filter rated vacancies', 'rated');
wsLoadCareerFilters();

// ── Resume AI test (interview modal) ──────────────────────────
const rtestModal = document.getElementById('ws-resume-test-modal');
let rtestSession = null; // {test_id, mode, account_id}

function rtestReset() {
  rtestSession = null;
  document.getElementById('ws-rtest-modes').hidden = false;
  document.getElementById('ws-rtest-quiz').hidden = true;
  document.getElementById('ws-rtest-draft').hidden = true;
  document.getElementById('ws-rtest-log').innerHTML = '';
  document.getElementById('ws-rtest-answer').value = '';
  document.getElementById('ws-rtest-progress-fill').style.width = '0%';
}

document.getElementById('ws-resume-ask-ai')?.addEventListener('click', () => {
  rtestReset();
  rtestModal.hidden = false;
});
document.getElementById('ws-rtest-close')?.addEventListener('click', () => {
  rtestModal.hidden = true;
  rtestReset();
});

document.querySelectorAll('.ws-rtest-mode').forEach(btn => {
  btn.addEventListener('click', async () => {
    const acc = wsAccount ? wsAccount.id : 0;
    if (!acc) { alert('Open an account first.'); return; }
    const mode = btn.dataset.mode;
    // show quiz, hide modes
    document.getElementById('ws-rtest-modes').hidden = true;
    document.getElementById('ws-rtest-quiz').hidden = false;
    document.getElementById('ws-rtest-progress-fill').style.width = '0%';
    document.getElementById('ws-rtest-log').innerHTML =
      '<div class="ws-rtest-log-line"><span class="ws-rtest-role">…</span> starting interview</div>';
    const chatLang = document.getElementById('ws-rtest-chat-lang')?.value || 'auto';
    const resumeLang = document.getElementById('ws-rtest-resume-lang')?.value || 'EN';
    const res = await apiPost('/api/resume-test/start', { account_id: acc, mode, chat_lang: chatLang, resume_lang: resumeLang });
    if (!res.ok) {
      alert('Start failed: ' + (res.message || 'unknown'));
      rtestReset();
      rtestModal.hidden = true;
      return;
    }
    rtestSession = { test_id: res.test_id, mode, account_id: acc };
    document.getElementById('ws-rtest-qnum').textContent = 'Q' + res.question_num;
    document.getElementById('ws-rtest-log').innerHTML = '';
    rtestAppendQ(res.question);
  });
});

function rtestAppendQ(q) {
  const log = document.getElementById('ws-rtest-log');
  const div = document.createElement('div');
  div.className = 'ws-rtest-log-line';
  const role = document.createElement('span');
  role.className = 'ws-rtest-role';
  role.textContent = 'AI:';
  const txt = document.createElement('span');
  txt.textContent = q;
  div.appendChild(role);
  div.appendChild(txt);
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
}

function rtestAppendA(a) {
  const log = document.getElementById('ws-rtest-log');
  const div = document.createElement('div');
  div.className = 'ws-rtest-log-line ws-rtest-line-user';
  const role = document.createElement('span');
  role.className = 'ws-rtest-role';
  role.textContent = 'You:';
  const txt = document.createElement('span');
  txt.textContent = a;
  div.appendChild(role);
  div.appendChild(txt);
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
}

document.getElementById('ws-rtest-send')?.addEventListener('click', async () => {
  if (!rtestSession) return;
  const ans = document.getElementById('ws-rtest-answer').value.trim();
  if (!ans) return;
  document.getElementById('ws-rtest-answer').value = '';
  rtestAppendA(ans);
  const res = await apiPost('/api/resume-test/step', { test_id: rtestSession.test_id, answer: ans });
  if (!res.ok) {
    alert('Step failed: ' + (res.message || 'unknown'));
    return;
  }
  if (res.done) {
    // switch to draft view
    document.getElementById('ws-rtest-quiz').hidden = true;
    document.getElementById('ws-rtest-draft').hidden = false;
    document.getElementById('ws-rtest-draft-title').value = res.draft?.title || '';
    document.getElementById('ws-rtest-draft-content').value = res.draft?.content || '';
    document.getElementById('ws-rtest-progress-fill').style.width = '100%';
  } else {
    document.getElementById('ws-rtest-qnum').textContent = 'Q' + res.question_num;
    const pct = Math.min(100, Math.round((res.question_num / res.max_q) * 100));
    document.getElementById('ws-rtest-progress-fill').style.width = pct + '%';
    rtestAppendQ(res.question);
  }
});

document.getElementById('ws-rtest-abort')?.addEventListener('click', () => {
  rtestModal.hidden = true;
  rtestReset();
});

document.getElementById('ws-rtest-discard')?.addEventListener('click', () => {
  rtestModal.hidden = true;
  rtestReset();
});

document.getElementById('ws-rtest-save')?.addEventListener('click', async () => {
  if (!rtestSession) return;
  const title = document.getElementById('ws-rtest-draft-title').value.trim() || 'Resume';
  const content = document.getElementById('ws-rtest-draft-content').value.trim();
  const res = await apiPost('/api/resume-test/finish', {
    test_id: rtestSession.test_id,
    title,
    content
  });
  if (res.ok) {
    rtestModal.hidden = true;
    rtestReset();
    wsLoadResumes();
  } else {
    alert('Save failed: ' + (res.message || res.error || 'unknown'));
  }
});

// ── End slash commands ─────────────────────────────────────────

document.getElementById('ws-send')?.addEventListener('click', () => {
  const v = wsChatInput.value.trim();
  if (!v || !wsActiveChat) return;
  wsActiveChat.msgs.push({ id: 'm' + (++wsMsgId), role: 'user', text: v });
  wsChatInput.value = '';
  wsSaveChats();
  wsRenderChatBody();
  // Real AI reply
  wsSendToAI();
});

// Real AI round-trip: send the current chat's history to /api/ai/chat
// and append the model's answer as a new assistant message.
// When an account is open, the backend runs the orchestrator loop
// (agents + skills via Playwright) and returns a trace of events.
async function wsSendToAI() {
  if (!wsActiveChat) return;
  const chat = wsActiveChat;
  const aiMsg = { id: 'm' + (++wsMsgId), role: 'assistant', text: '…', pending: true };
  chat.msgs.push(aiMsg);
  wsRenderChatBody();

  // History = all completed messages in this chat (user + assistant)
  const history = chat.msgs
    .filter((x) => !x.pending && x.text && x.text !== '…')
    .map((x) => ({ role: x.role === 'assistant' ? 'assistant' : 'user', content: x.text }));

  // Agentic path: include account_id so the backend runs the orchestrator
  const payload = { messages: history, max_tokens: 2048 };
  if (wsAccount && wsAccount.id) payload.account_id = wsAccount.id;

  try {
    const res = await apiPost('/api/ai/chat-with-tools', payload);
    if (res.ok) {
      aiMsg.text = res.response || '(empty response)';
      if (res.actions_taken && res.actions_taken.length) aiMsg.actions = res.actions_taken;
      if (res.trace && res.trace.length) aiMsg.trace = res.trace;
    } else {
      aiMsg.text = '⚠ ' + (res.message || 'AI request failed');
    }
    // Context overflow warning — nudge the user to compress or start fresh
    if (res.context_overflow) {
      chat.msgs.push({
        id: 'm' + (++wsMsgId),
        role: 'assistant',
        text: '⚠ Context near the model limit. Use /compress to summarize, or /new main to start a fresh context.',
      });
    }
  } catch (e) {
    aiMsg.text = '⚠ ' + e.message;
  } finally {
    aiMsg.pending = false;
    wsSaveChats();
    wsRenderChatBody();
  }
}
wsChatInput?.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    document.getElementById('ws-send')?.click();
  }
});

// Split toggle (applies to the Work tab's chat+browser row). The site opens in a
// separate Playwright window via /api/accounts/{id}/open-site.
function wsWorkTab() {
  return document.querySelector(".ws-tab[data-tab='work']");
}
function wsAccountUrl() {
  if (!wsAccount) return 'about:blank';
  return wsAccount.url || (wsAccount.site_domain ? 'https://' + wsAccount.site_domain : 'about:blank');
}
async function wsSetSplit(on) {
  const tab = wsWorkTab();
  tab?.classList.toggle('split', on);
  const b1 = document.getElementById('ws-split-btn');
  const b2 = document.getElementById('ws-split-btn-2');
  b1?.classList.toggle('active', on);
  b2?.classList.toggle('active', on);
  const urlEl = document.getElementById('ws-browser-url');
  const hintEl = document.getElementById('ws-browser-hint');
  if (on) {
    if (wsSiteWindowId) {
      // already open
      if (hintEl) hintEl.textContent = 'Site window is open. Close it with the × button.';
      return;
    }
    if (hintEl) hintEl.textContent = 'Opening browser window…';
    if (wsAccount?.id != null) {
      try {
        const res = await apiPostExpect(`/api/accounts/${wsAccount.id}/open-site`, { url: wsAccountUrl() });
        if (res.ok) {
          wsSiteWindowId = res.window_id;
          if (hintEl) hintEl.textContent = 'Site open in a separate window with your account cookies.';
          if (urlEl) urlEl.textContent = res.url || wsAccountUrl();
        } else {
          if (hintEl) hintEl.textContent = 'Failed to open: ' + (res.message || 'unknown');
        }
      } catch (e) {
        if (hintEl) hintEl.textContent = 'Failed to open: ' + e.message;
      }
    }
  } else {
    if (wsSiteWindowId) {
      await apiPostExpect(`/api/windows/${wsSiteWindowId}/close`).catch(() => {});
      wsSiteWindowId = null;
    }
    if (hintEl) hintEl.textContent = 'Site opens in a separate browser window with your account cookies.';
  }
}
document.getElementById('ws-split-btn')?.addEventListener('click', async () => {
  if (wsAccount?.id != null) {
    try {
      await apiPostExpect(`/api/accounts/${wsAccount.id}/open-site`, { url: wsAccountUrl() });
    } catch (_) {}
  }
});
document.getElementById('ws-split-btn-2')?.addEventListener('click', () => {
  const tab = wsWorkTab();
  wsSetSplit(!(tab?.classList.contains('split')));
});
document.getElementById('ws-close-site')?.addEventListener('click', () => {
  const tab = wsWorkTab();
  wsSetSplit(false);
});
document.getElementById('ws-refresh')?.addEventListener('click', () => {
  // Re-open the site window (fresh) — the separate window stays where it is;
  // for now just toggle split off/on to trigger a re-open.
  if (wsSiteWindowId) {
    apiPostExpect(`/api/windows/${wsSiteWindowId}/close`).catch(() => {});
    wsSiteWindowId = null;
  }
});

// ── Automation: chat check ─────────────────────────────────────
async function wsAutomationApi(path, body, method) {
  const opts = { method: method || (body ? 'POST' : 'GET'), headers: { 'Content-Type': 'application/json' } };
  if (body) opts.body = JSON.stringify(body);
  const res = await fetch(`${wbBase()}/api/automation${path}`, opts);
  try { return await res.json(); }
  catch (_) { return { ok: false, error: 'HTTP ' + res.status }; }
}

function wsAutomationStatus(text, cls) {
  const el = document.getElementById('ws-automation-status');
  if (el) { el.textContent = text; el.className = 'ws-careers-status' + (cls ? ' ' + cls : ''); }
}

let wsAutoLastDialogs = [];
let wsAutoActiveFilter = 'all';

function wsAutoDialogMatchesFilter(d, f) {
  if (f === 'all') return true;
  if (f === 'unread') return d.unread > 0;
  const st = (d.status || '').toLowerCase();
  if (f === 'interviews') return st.includes('interview');
  if (f === 'rejections') return st.includes('reject') || st.includes('refus');
  return true;
}

function wsAutomationRenderStats(stats, dialogs, suggestions) {
  const results = document.getElementById('ws-automation-results');
  if (!results) return;
  results.hidden = false;
  wsAutoLastDialogs = dialogs || [];

  const statsEl = document.getElementById('ws-automation-stats');
  if (statsEl) {
    statsEl.innerHTML = '';
    const defs = [
      ['all', 'Dialogs', stats.total],
      ['unread', 'Unread', stats.unread_total],
      ['interviews', 'Interviews', stats.interviews],
      ['rejections', 'Rejections', stats.rejections],
    ];
    const grid = document.createElement('div');
    grid.className = 'ws-automation-stats-grid';
    for (const [key, label, val] of defs) {
      const cell = document.createElement('div');
      cell.className = 'ws-automation-stat-cell' + (wsAutoActiveFilter === key ? ' active' : '');
      cell.dataset.automStat = key;
      const v = document.createElement('strong');
      v.className = 'ws-automation-stat-val';
      v.textContent = String(val ?? 0);
      const l = document.createElement('span');
      l.className = 'ws-automation-stat-label';
      l.textContent = label;
      cell.appendChild(v);
      cell.appendChild(l);
      cell.addEventListener('click', () => {
        wsAutoActiveFilter = (wsAutoActiveFilter === key) ? 'all' : key;
        wsAutomationRenderStats(stats, dialogs, suggestions);
      });
      grid.appendChild(cell);
    }
    statsEl.appendChild(grid);
  }

  const dialogsEl = document.getElementById('ws-automation-dialogs');
  if (dialogsEl) {
    dialogsEl.innerHTML = '';
    const list = dialogs.filter(d => wsAutoDialogMatchesFilter(d, wsAutoActiveFilter));
    if (!list.length) {
      const empty = document.createElement('div');
      empty.className = 'ws-item-empty';
      empty.textContent = wsAutoActiveFilter === 'all' ? 'No dialogs found.' : 'No dialogs match this filter.';
      dialogsEl.appendChild(empty);
    } else {
      for (const d of list) {
        const row = document.createElement('div');
        row.className = 'ws-automation-dialog';

        // Top line: title + status badge + unread
        const headRow = document.createElement('div');
        headRow.className = 'ws-automation-dialog-head';
        const title = document.createElement('span');
        title.className = 'ws-automation-dialog-title';
        title.textContent = d.title || '(untitled)';
        const statusBadge = document.createElement('span');
        statusBadge.className = 'ws-automation-status-badge ' + (d.status || 'unknown').replace(/[^a-z_]/g, '');
        statusBadge.textContent = d.status || '?';
        const unread = document.createElement('span');
        unread.className = 'ws-automation-unread';
        unread.textContent = d.unread > 0 ? d.unread + ' new' : '';
        headRow.appendChild(title);
        headRow.appendChild(statusBadge);
        headRow.appendChild(unread);
        row.appendChild(headRow);

        // Detail lines: user's last message + company's last reply
        const msgSrc = d.last_user_message || d.last_employer_message || d.last_message_from;
        if (msgSrc) {
          const detail = document.createElement('div');
          detail.className = 'ws-automation-dialog-detail';
          if (d.last_user_message) {
            const u = document.createElement('div');
            u.className = 'ws-automation-msg';
            const ul = document.createElement('span'); ul.className = 'ws-automation-msg-who user'; ul.textContent = 'You:';
            const ut = document.createElement('span'); ut.className = 'ws-automation-msg-text'; ut.textContent = d.last_user_message;
            u.appendChild(ul); u.appendChild(ut); detail.appendChild(u);
          }
          if (d.last_employer_message) {
            const e = document.createElement('div');
            e.className = 'ws-automation-msg';
            const who = document.createElement('span');
            who.className = 'ws-automation-msg-who employer';
            who.textContent = d.employer ? d.employer + ':' : 'Company:';
            const et = document.createElement('span'); et.className = 'ws-automation-msg-text'; et.textContent = d.last_employer_message;
            e.appendChild(who); e.appendChild(et); detail.appendChild(e);
          }
          const stageBits = [];
          if (d.employer) stageBits.push(d.employer);
          if (d.last_message_at) stageBits.push(d.last_message_at);
          stageBits.push('Last message from: ' + (d.last_message_from === 'user' ? 'you' : 'the company'));
          if (stageBits.length) {
            const stage = document.createElement('div');
            stage.className = 'ws-automation-stage';
            stage.textContent = stageBits.join(' · ');
            detail.appendChild(stage);
          }
          row.appendChild(detail);
        }

        // Action buttons: Auto Answer + Open
        const actions = document.createElement('div');
        actions.className = 'ws-automation-dialog-actions';
        const aaBtn = document.createElement('button');
        aaBtn.className = 'ws-btn-primary ws-automation-aa-btn';
        aaBtn.textContent = 'Auto Answer';
        aaBtn.addEventListener('click', () => wsAutomationAutoAnswer(d, aaBtn));
        const openBtn = document.createElement('button');
        openBtn.className = 'ws-btn-ghost ws-automation-open-btn';
        openBtn.textContent = 'Open';
        openBtn.addEventListener('click', async () => {
          if (!d.url) { openBtn.textContent = 'No URL'; return; }
          openBtn.disabled = true;
          try {
            const rr = await apiPost(`/api/accounts/${wsAccount.id}/open-site`, { url: d.url });
            openBtn.textContent = 'Opened';
            setTimeout(() => { openBtn.textContent = 'Open'; openBtn.disabled = false; }, 1500);
          } catch (_) {
            openBtn.textContent = 'Open';
            openBtn.disabled = false;
          }
        });
        actions.appendChild(aaBtn);
        actions.appendChild(openBtn);
        row.appendChild(actions);
        dialogsEl.appendChild(row);
      }
    }
  }
}

async function wsAutomationAutoAnswer(d, btn) {
  const accId = (wsAccount && wsAccount.id) || 0;
  if (!accId) return;
  if (!d.url) { btn.textContent = 'No URL'; return; }
  btn.disabled = true;
  btn.textContent = 'Generating…';
  try {
    const r = await wsAutomationApi('/auto-answer', {
      account_id: accId,
      dialog_url: d.url,
      resume_id: wsActiveCareersResumeId || null
    });
    if (r.ok && r.sent) {
      btn.textContent = 'Sent ✓';
      btn.classList.add('ws-automation-aa-sent');
      // Show the generated reply inline
      const row = btn.closest('.ws-automation-dialog');
      if (row && r.reply) {
        const replyEl = document.createElement('div');
        replyEl.className = 'ws-automation-aa-reply';
        replyEl.textContent = 'AI: ' + r.reply;
        row.appendChild(replyEl);
      }
      setTimeout(() => { btn.textContent = 'Auto Answer'; btn.classList.remove('ws-automation-aa-sent'); btn.disabled = false; }, 3000);
    } else if (r.ok && !r.sent) {
      btn.textContent = 'Composer not found';
      setTimeout(() => { btn.textContent = 'Auto Answer'; btn.disabled = false; }, 3000);
    } else {
      btn.textContent = 'Failed';
      setTimeout(() => { btn.textContent = 'Auto Answer'; btn.disabled = false; }, 3000);
    }
  } catch (e) {
    btn.textContent = 'Error';
    setTimeout(() => { btn.textContent = 'Auto Answer'; btn.disabled = false; }, 3000);
  }
}

async function wsAutomationCheck() {
  const accId = (wsAccount && wsAccount.id) || 0;
  if (!accId) { wsAutomationStatus('No account selected.', 'err'); return; }
  const checkBtn = document.getElementById('ws-automation-check');
  const cancelBtn = document.getElementById('ws-automation-cancel');
  const recheckBtn = document.getElementById('ws-automation-recheck');
  if (checkBtn) checkBtn.disabled = true;
  if (cancelBtn) cancelBtn.disabled = false;
  if (recheckBtn) recheckBtn.disabled = true;
  wsAutomationStatus('Checking chats… this may take 10-30s.', 'run');
  const results = document.getElementById('ws-automation-results');
  if (results) results.hidden = true;
  try {
    const r = await wsAutomationApi('/check-chats', { account_id: accId, with_ai: true });
    if (!r.ok) throw new Error(r.error || 'unknown');
    wsAutomationStatus('Done: ' + (r.dialogs?.length || 0) + ' dialog(s), ' +
      (r.stats?.unread_total || 0) + ' unread, ' +
      (r.stats?.interviews || 0) + ' interview(s), ' +
      (r.stats?.rejections || 0) + ' rejection(s).', '');
    wsAutomationRenderStats(r.stats || {}, r.dialogs || [], r.suggestions || []);
    if (recheckBtn) recheckBtn.disabled = false;
  } catch (e) {
    wsAutomationStatus('Check failed: ' + (e.message || 'unknown'), 'err');
  } finally {
    if (checkBtn) checkBtn.disabled = false;
    if (cancelBtn) cancelBtn.disabled = true;
  }
}

document.getElementById('ws-automation-check')?.addEventListener('click', wsAutomationCheck);
document.getElementById('ws-automation-cancel')?.addEventListener('click', async () => {
  await wsAutomationApi('/cancel', {});
  wsAutomationStatus('Cancelled.', '');
});
document.getElementById('ws-automation-recheck')?.addEventListener('click', wsAutomationCheck);

// ── Reply to all (unread / silent chats) ──────────────────────
let wsAutoTgNotify = false;

async function wsAutomationReplyAll() {
  const accId = (wsAccount && wsAccount.id) || 0;
  if (!accId || !wsAutoLastDialogs.length) return;
  const tg = wsAutoTgNotify;
  const btn = document.getElementById('ws-automation-replyall');
  const note = document.getElementById('ws-automation-replyall-note');
  if (btn) { btn.disabled = true; btn.textContent = 'Replying…'; }
  if (note) note.textContent = '';
  const candidates = wsAutoLastDialogs.filter(d => d.unread > 0 || d.last_message_at);
  if (!candidates.length) {
    if (note) note.textContent = 'No unread or silent chats to answer.';
    if (btn) { btn.disabled = false; btn.textContent = 'Reply to all unread / silent chats'; }
    return;
  }
  try {
    const r = await wsAutomationApi('/auto-answer-all', {
      account_id: accId,
      dialogs: candidates,
      resume_id: wsActiveCareersResumeId || null,
      max_dialogs: 0,
      quiet_minutes: 60,
      tg_notify: tg,
    });
    if (r.ok) {
      if (note) note.textContent = `Sent ${r.answered}/${r.targeted} · ${r.failed} failed` +
        (r.tg_sent ? ' · TG notified' : (tg ? '' : ' · TG off'));
      wsAutomationStatus('Reply-all done: ' + r.answered + ' sent, ' + r.failed + ' failed.', 'done');
      // Refresh the list to reflect any new read states
      setTimeout(wsAutomationCheck, 1500);
    } else {
      if (note) note.textContent = 'Failed: ' + (r.error || 'unknown');
      wsAutomationStatus('Reply-all failed: ' + (r.error || 'unknown'), 'err');
    }
  } catch (e) {
    if (note) note.textContent = 'Error: ' + (e.message || 'unknown');
    wsAutomationStatus('Reply-all error: ' + (e.message || 'unknown'), 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Reply to all unread / silent chats'; }
  }
}

document.getElementById('ws-automation-replyall')?.addEventListener('click', wsAutomationReplyAll);

// ── TG notify toggle (persisted to config) ────────────────────
const wsTgToggle = document.getElementById('ws-automation-tg-notify');
if (wsTgToggle) {
  wsTgToggle.addEventListener('change', async () => {
    wsAutoTgNotify = wsTgToggle.checked;
    try {
      const cfg = await apiGet('/api/config');
      cfg.tg = { ...(cfg.tg || {}), notify_new_messages: wsAutoTgNotify };
      await apiPut('/api/config', { tg: cfg.tg });
      wsAutomationStatus('TG notify ' + (wsAutoTgNotify ? 'ON' : 'OFF') + '.', '');
    } catch (_) {
      wsAutomationStatus('Could not persist TG notify setting.', 'err');
    }
  });
  // Load current preference
  apiGet('/api/config').then(cfg => {
    const on = !!(cfg && cfg.tg && cfg.tg.notify_new_messages);
    if (wsTgToggle) wsTgToggle.checked = on;
    wsAutoTgNotify = on;
  }).catch(() => {});
}

// ── Auto-check interval ──────────────────────────────────────
let wsAutoCheckTimer = null;
const wsAutoIntervalInput = document.getElementById('ws-automation-interval');
const wsAutoToggle = document.getElementById('ws-automation-auto-toggle');

function _clearAutoCheckTimer() {
  if (wsAutoCheckTimer) { clearInterval(wsAutoCheckTimer); wsAutoCheckTimer = null; }
}

async function wsStartAutoCheck() {
  _clearAutoCheckTimer();
  if (!wsAutoToggle || !wsAutoToggle.checked) return;
  const min = Math.max(1, parseInt(wsAutoIntervalInput?.value || '30', 10));
  wsAutoCheckTimer = setInterval(() => {
    if (document.getElementById('ws-automation-check')?.disabled) return; // already running
    wsAutomationCheck();
  }, min * 60000);
  wsAutomationStatus('Auto-check every ' + min + ' min enabled.', '');
}

wsAutoToggle?.addEventListener('change', () => {
  if (wsAutoToggle.checked) wsStartAutoCheck();
  else { _clearAutoCheckTimer(); wsAutomationStatus('Auto-check disabled.', ''); }
});
wsAutoIntervalInput?.addEventListener('change', () => {
  if (wsAutoToggle?.checked) wsStartAutoCheck();
});

// Automation sub-tabs (Chat Check / Auto Scan)
document.querySelectorAll('#ws-automation-subtabs .ws-careers-subtab').forEach((btn) => {
  btn.addEventListener('click', () => {
    const t = btn.dataset.automSubtab;
    document.querySelectorAll('#ws-automation-subtabs .ws-careers-subtab').forEach((b) =>
      b.classList.toggle('active', b === btn));
    document.querySelectorAll('.ws-tab[data-tab="automation"] .ws-careers-subpane').forEach((p) =>
      p.hidden = p.id !== 'ws-automation-pane-' + t);
    if (t === 'autoscan') wsAutoScanLoadResumes();
  });
});

// ── Auto Scan pipeline UI ────────────────────────────────────
let wsAutoScanPollTimer = null;

async function wsAutoScanLoadResumes() {
  const sel = document.getElementById('ws-auto-scan-resume');
  if (!sel) return;
  const accId = (wsAccount && wsAccount.id) || 0;
  sel.innerHTML = '<option value="">Auto (first)</option>';
  if (!accId) return;
  try {
    const r = await apiGet('/api/resumes?account_id=' + accId);
    for (const it of (r.items || [])) {
      const o = document.createElement('option');
      o.value = String(it.id);
      o.textContent = (it.title || 'Resume #' + it.id) + ' ( #' + it.id + ')';
      sel.appendChild(o);
    }
  } catch (_) {}
}

async function wsAutoScanRun() {
  const accId = (wsAccount && wsAccount.id) || 0;
  if (!accId) { wsAutoScanStatus('No account selected.', 'err'); return; }
  const startBtn = document.getElementById('ws-auto-scan-start');
  const cancelBtn = document.getElementById('ws-auto-scan-cancel');
  if (startBtn) startBtn.disabled = true;
  if (cancelBtn) cancelBtn.disabled = false;
  wsAutoScanStatus('Starting auto-scan pipeline…', 'run');
  document.getElementById('ws-auto-scan-results')?.setAttribute('hidden', '');
  const body = {
    account_id: accId,
    resume_id: document.getElementById('ws-auto-scan-resume')?.value || null,
    max_jobs: parseInt(document.getElementById('ws-auto-scan-maxjobs')?.value || '30', 10),
    rate_limit: parseInt(document.getElementById('ws-auto-scan-ratelimit')?.value || '10', 10),
    apply_count: parseInt(document.getElementById('ws-auto-scan-applycount')?.value || '0', 10),
    with_cover: document.getElementById('ws-auto-scan-cover')?.checked ?? true,
    repeat: parseInt(document.getElementById('ws-auto-scan-repeat')?.value || '1', 10),
    interval_min: parseInt(document.getElementById('ws-auto-scan-interval')?.value || '0', 10),
    tg_notify: document.getElementById('ws-auto-scan-tg')?.checked ?? false,
  };
  try {
    const r = await wsAutomationApi('/auto-scan', body);
    if (!r.ok && !r.started) throw new Error(r.error || 'unknown');
    wsAutoScanStartPolling();
  } catch (e) {
    wsAutoScanStatus('Auto-scan failed: ' + (e.message || 'unknown'), 'err');
    if (startBtn) startBtn.disabled = false;
    if (cancelBtn) cancelBtn.disabled = true;
  }
}

function wsAutoScanStartPolling() {
  _wsAutoScanStopPolling();
  wsAutoScanPollTimer = setInterval(async () => {
    try {
      const r = await wsAutomationApi('/auto-scan/status');
      wsAutoScanRenderStatus(r);
      if (!r.running && r.result) {
        wsAutoScanStopPipeline();
      }
    } catch (_) { /* transient */ }
  }, 3000);
}

function _wsAutoScanStopPolling() {
  if (wsAutoScanPollTimer) { clearInterval(wsAutoScanPollTimer); wsAutoScanPollTimer = null; }
}

async function wsAutoScanStopPipeline() {
  _wsAutoScanStopPolling();
  document.getElementById('ws-auto-scan-start')?.removeAttribute('disabled');
  document.getElementById('ws-auto-scan-cancel')?.setAttribute('disabled', '');
  const r = await wsAutomationApi('/auto-scan/status').catch(() => null);
  wsAutoScanRenderResults(r);
}

function wsAutoScanStatus(text, cls) {
  const el = document.getElementById('ws-auto-scan-status');
  if (el) { el.textContent = text; el.className = 'ws-careers-status' + (cls ? ' ' + cls : ''); }
}

function wsAutoScanRenderStatus(r) {
  if (!r) return;
  const phase = (r.phase || '').toUpperCase();
  const detail = r.detail || '';
  const rounds = r.rounds_total ? ' · round ' + (r.rounds_done || 0) + '/' + r.rounds_total : '';
  const base = phase === 'DONE' || phase === 'ERROR' || phase === 'CANCELLED' ? phase : (r.running ? phase : 'idle');
  wsAutoScanStatus(base + ': ' + detail + rounds, r.running ? 'run' : '');
  if (r.running) return;
  // finished — surface the result block
  const res = r.result;
  if (res) {
    const box = document.getElementById('ws-auto-scan-results');
    if (box) box.removeAttribute('hidden');
    const body = document.getElementById('ws-auto-scan-results-body');
    if (body && res.applied && res.applied.length) {
      body.innerHTML = '';
      const h = document.createElement('h5');
      h.className = 'ws-auto-scan-results-h';
      h.textContent = res.ok ? 'Pipeline completed' : ('Pipeline ended: ' + (res.error || ''));
      body.appendChild(h);
      const list = document.createElement('div');
      list.className = 'ws-auto-scan-applied';
      for (const a of res.applied.slice(0, 20)) {
        const row = document.createElement('div');
        row.className = 'ws-auto-scan-applied-row';
        const mark = a.applied ? '✓' : '✗';
        row.textContent = mark + ' ' + (a.title || '?') + ' — ' + (a.company || '?') + ' (rating ' + (a.rating ?? '?') + ')';
        list.appendChild(row);
      }
      body.appendChild(list);
    }
  }
}

function wsAutoScanRenderResults(r) { wsAutoScanRenderStatus(r); }

document.getElementById('ws-auto-scan-start')?.addEventListener('click', wsAutoScanRun);
document.getElementById('ws-auto-scan-cancel')?.addEventListener('click', async () => {
  await wsAutomationApi('/auto-scan/cancel', {});
  wsAutoScanStatus('Cancelling…', 'run');
});

// ── Number stepper arrows (.ws-num .ws-num-btn) ──
document.querySelectorAll('.ws-num-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    const target = document.getElementById(btn.dataset.target);
    if (!target) return;
    const delta = parseInt(btn.dataset.delta || '0', 10);
    const min = target.min !== '' ? parseInt(target.min, 10) : null;
    const max = target.max !== '' ? parseInt(target.max, 10) : null;
    let v = (parseInt(target.value, 10) || 0) + delta;
    if (min !== null && v < min) v = min;
    if (max !== null && v > max) v = max;
    target.value = v;
  });
});

// Feature tabs
document.querySelectorAll('.ws-rail-item[data-tab]').forEach((btn) => {
  btn.addEventListener('click', () => {
    const tab = btn.dataset.tab;
    document.querySelectorAll('.ws-rail-item[data-tab]').forEach((b) =>
      b.classList.toggle('active', b === btn)
    );
    document.querySelectorAll('.ws-tab').forEach((t) => {
      const on = t.dataset.tab === tab;
      t.classList.toggle('active', on);
      if (on) t.removeAttribute('hidden');
      else t.setAttribute('hidden', '');
    });
    if (tab === 'careers') wsLoadCareers();
    if (tab === 'resume') wsLoadResumes();
    // automation tab: no auto-load — user clicks "Check chats"
  });
});

// AI sub-tabs (Orchestrator / Agents / Skills)
document.querySelectorAll('.ws-ai-tab').forEach((btn) => {
  btn.addEventListener('click', () => {
    const t = btn.dataset.aitab;
    document.querySelectorAll('.ws-ai-tab').forEach((b) =>
      b.classList.toggle('active', b === btn)
    );
    document.querySelectorAll('.ws-ai-pane').forEach((p) =>
      p.hidden = p.dataset.aitab !== t
    );
  });
});

// Close
document.querySelector('.ws-rail-close')?.addEventListener('click', wsClose);
document.getElementById('ws-close')?.addEventListener('click', wsClose);
function wsClose() {
  ws.hidden = true;
  wsSetSplit(false);
}

// Open the workspace for an account
async function wsOpen(acc) {
  wsAccount = acc;
  // Enrich the account with its site domain so the split-URL display is correct
  if (acc.site_id == null && acc.id != null) {
    try {
      const data = await apiGet('/api/sites');
      for (const s of data.sites || []) {
        const arow = await apiGet(`/api/sites/${s.id}/accounts`);
        if ((arow.accounts || []).some((x) => x.id === acc.id)) {
          wsAccount.site_domain = s.domain;
          break;
        }
      }
    } catch (e) { /* ignore — URL falls back to backend response */ }
  }
  wsSeedChats();
  wsRenderChats();
  wsChatTitle.textContent = wsActiveChat.name;
  wsRenderChatBody();
  // Reset to Work tab (the one that holds the chat)
  document.querySelectorAll('.ws-rail-item[data-tab]').forEach((b) =>
    b.classList.toggle('active', b.dataset.tab === 'work')
  );
  document.querySelectorAll('.ws-tab').forEach((t) => {
    const on = t.dataset.tab === 'work';
    t.classList.toggle('active', on);
    if (on) t.removeAttribute('hidden');
    else t.setAttribute('hidden', '');
  });
  // Load the AI Mgmt workbench data
  wbLoadAll();
  ws.hidden = false;
  wsSetSplit(false);
}

// ── AI Mgmt workbench (orchestrators / agents / skills) ─────────
// Backend canonical kinds (plural): orchestrators / agents / skills
const WB_KINDS = ['orchestrators', 'agents', 'skills'];
const wbCache = { orchestrators: [], agents: [], skills: [] };

function wbBase() {
  return PORT ? `http://127.0.0.1:${PORT}` : '';
}

async function wbFetch(kind, opts) {
  const url = `${wbBase()}/api/workbench/${kind}?include_hidden=1`;
  const res = await fetch(url, Object.assign({ method: 'GET', headers: { Accept: 'application/json' } }, opts));
  return res.json();
}

function wbListEl(kind) {
  return document.getElementById('wb-list-' + kind);
}

function wbRenderItems(kind, items) {
  const list = wbListEl(kind);
  if (!list) return;
  const searchEl = document.getElementById('wb-' + kind.replace(/s$/, '') + '-search')
               || document.getElementById('wb-search-' + kind);
  const q = (searchEl && searchEl.value || '').toLowerCase();
  const filtered = q ? items.filter(it =>
      (it.name || '').toLowerCase().includes(q) ||
      (it.body || '').toLowerCase().includes(q)) : items;
  list.innerHTML = '';
  if (!filtered.length) {
    const empty = document.createElement('div');
    empty.className = 'ws-item-empty';
    empty.textContent = q ? 'No matches for "' + q + '"' : 'Nothing here yet — add one above.';
    list.appendChild(empty);
    return;
  }
  for (const it of filtered) {
    const row = document.createElement('div');
    row.className = 'ws-item' + (it.hidden ? ' ws-item-hidden' : '');
    const main = document.createElement('div');
    main.className = 'ws-item-main';
    const nm = document.createElement('div');
    nm.className = 'ws-item-name';
    nm.textContent = it.name;
    if (kind === 'skills' && it.kind) {
      const badge = document.createElement('span');
      badge.className = 'ws-item-badge';
      badge.textContent = it.kind;
      nm.appendChild(badge);
    }
    if (it.hidden) {
      const hb = document.createElement('span');
      hb.className = 'ws-item-badge ws-item-badge-dim';
      hb.textContent = 'hidden';
      nm.appendChild(hb);
    }
    main.appendChild(nm);
    if (it.body) {
      const bd = document.createElement('div');
      bd.className = 'ws-item-body';
      bd.textContent = it.body;
      main.appendChild(bd);
    }
    if (kind === 'agents' && it.system_prompt) {
      const sp = document.createElement('div');
      sp.className = 'ws-item-body ws-item-sp';
      sp.textContent = 'prompt: ' + it.system_prompt;
      main.appendChild(sp);
    }

    // action toolbar — clean inline SVGs (stroke 1.5, currentColor, 14px)
    const tools = document.createElement('div');
    tools.className = 'ws-item-tools';

    const ICONS = {
      up:    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="14" height="14"><path d="M12 19V5"/><path d="M5 12l7-7 7 7"/></svg>',
      down:  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="14" height="14"><path d="M12 5v14"/><path d="M19 12l-7 7-7-7"/></svg>',
      dup:   '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="14" height="14"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
      hide:  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="14" height="14"><circle cx="12" cy="12" r="9"/><path d="M5.5 5.5l13 13"/></svg>',
      show:  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="14" height="14"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>',
      edit:  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="14" height="14"><path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5L17 3z"/></svg>',
      del:   '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="14" height="14"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/></svg>',
      run:   '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" width="14" height="14"><polygon points="6 3 20 12 6 21 6 3"/></svg>',
    };

    function mkBtn(iconName, title, cls) {
      const b = document.createElement('button');
      b.className = 'ws-item-tool ' + (cls || '');
      b.title = title;
      b.innerHTML = ICONS[iconName] || '';
      tools.appendChild(b);
      return b;
    }

    const upBtn = mkBtn('up', 'Move up', 'ws-tool-move');
    upBtn.addEventListener('click', async () => {
      const pos = Math.max(0, (it.position || 0) - 1);
      await fetch(`${wbBase()}/api/workbench/${kind}/move/${it.id}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ position: pos })
      });
      wbLoad(kind);
    });

    const downBtn = mkBtn('down', 'Move down', 'ws-tool-move');
    downBtn.addEventListener('click', async () => {
      const pos = (it.position || 0) + 1;
      await fetch(`${wbBase()}/api/workbench/${kind}/move/${it.id}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ position: pos })
      });
      wbLoad(kind);
    });

    const dupBtn = mkBtn('dup', 'Duplicate', 'ws-tool-dup');
    dupBtn.addEventListener('click', async () => {
      const r = await fetch(`${wbBase()}/api/workbench/${kind}/duplicate/${it.id}`, { method: 'POST' });
      if (r.ok) wbLoad(kind);
    });

    const hideBtn = mkBtn(it.hidden ? 'show' : 'hide', it.hidden ? 'Unhide' : 'Hide', 'ws-tool-hide');
    hideBtn.addEventListener('click', async () => {
      await fetch(`${wbBase()}/api/workbench/${kind}/hide/${it.id}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ hidden: !it.hidden })
      });
      wbLoad(kind);
    });

    const editBtn = mkBtn('edit', 'Edit', 'ws-tool-edit');
    editBtn.addEventListener('click', () => wbEditItem(kind, it));

    const delBtn = mkBtn('del', 'Delete', 'ws-tool-del');
    delBtn.addEventListener('click', async () => {
      if (!(await wsConfirm('Delete "' + it.name + '"?', 'Delete item'))) return;
      const r = await fetch(`${wbBase()}/api/workbench/${kind}/${it.id}`, { method: 'DELETE' });
      if (r.ok) wbLoad(kind);
    });

    // Run button for agents / skills only (orchestrators are not standalone-runnable)
    if (kind === 'agents' || kind === 'skills') {
      const runBtn = mkBtn('run', 'Run', 'ws-tool-run');
      runBtn.addEventListener('click', () => wbRunItem(kind, it));
    }

    row.appendChild(main);
    row.appendChild(tools);
    list.appendChild(row);
  }
}

async function wbEditItem(kind, it) {
  const fields = { name: it.name, body: it.body || '' };
  if (kind === 'agents') fields.system_prompt = it.system_prompt || '';
  if (kind === 'skills') fields.kind = it.kind || 'read_page';
  let msg = `Edit "${it.name}"\n\nName: ` + (prompt('Name', fields.name) || fields.name);
  const newBody = prompt('Body / description', fields.body);
  if (newBody === null) return;
  fields.body = newBody;
  let extra = {};
  if (kind === 'agents') {
    const sp = prompt('System prompt (optional)', fields.system_prompt);
    if (sp !== null) fields.system_prompt = sp;
  }
  if (kind === 'skills') {
    const kinds = ['read_page','screenshot','click','fill','navigate','extract','list'];
    const k = prompt('Kind (' + kinds.join(', ') + ')', fields.kind);
    if (k !== null && kinds.includes(k)) fields.kind = k;
  }
  const r = await fetch(`${wbBase()}/api/workbench/${kind}/${it.id}`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(fields)
  });
  if (r.ok) wbLoad(kind); else alert('Edit failed.');
}

async function wbRunItem(kind, it) {
  const acc = wsAccount && wsAccount.id;
  if (!acc) { alert('Open an account panel first to run.'); return; }
  const task = prompt('Task for ' + it.name, '') || '';
  let url = '', selector = '', value = '';
  if (kind === 'skills') {
    url = prompt('URL (required)', '') || '';
    if (!url) return;
    if (['click','fill','extract'].includes(it.kind)) {
      selector = prompt('CSS selector (optional)', '') || '';
    }
    if (it.kind === 'fill') {
      value = prompt('Value to fill (optional)', '') || '';
    }
  }
  const status = document.createElement('div');
  status.className = 'ws-item-empty';
  status.textContent = 'Running ' + it.name + '…';
  const list = wbListEl(kind);
  list.appendChild(status);
  const r = await fetch(`${wbBase()}/api/workbench/${kind}/run/${it.id}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ account_id: acc, task, url, selector, value })
  }).then(x => x.json());
  status.remove();
  status.remove; // noop
  const out = document.createElement('div');
  out.className = 'ws-item-empty';
  if (r.ok) {
    out.textContent = '✓ ' + JSON.stringify(r.result, null, 2).slice(0, 500);
  } else {
    out.textContent = '⚠ ' + (r.error || 'run failed');
  }
  list.appendChild(out);
  setTimeout(() => out.remove(), 8000);
}

async function wbLoad(kind) {
  let data;
  try {
    data = await wbFetch(kind);
  } catch (e) {
    const list = wbListEl(kind);
    if (list) {
      list.innerHTML = '';
      const err = document.createElement('div');
      err.className = 'ws-item-empty';
      err.textContent = '⚠ could not load — is the backend running?';
      list.appendChild(err);
    }
    return;
  }
  if (data.ok) {
    wbCache[kind] = data.items;
    wbRenderItems(kind, data.items);
  }
  else {
    const list = wbListEl(kind);
    if (list) {
      list.innerHTML = '';
      const err = document.createElement('div');
      err.className = 'ws-item-empty';
      err.textContent = '⚠ ' + (data.message || 'load failed');
      list.appendChild(err);
    }
  }
}
function wbLoadAll() {
  WB_KINDS.forEach(wbLoad);
}

function wbWireAdd(kind, nameId, bodyId, btnId, extra) {
  const btn = document.getElementById(btnId);
  if (!btn) return;
  btn.addEventListener('click', async () => {
    const name = document.getElementById(nameId)?.value.trim();
    const body = document.getElementById(bodyId)?.value.trim();
    if (!name) { alert('Name is required.'); return; }
    const payload = { name, body: body || '' };
    if (extra) {
      const v = document.getElementById(extra.id)?.value;
      if (v != null && v !== '') payload[extra.key] = v;
    }
    const r = await fetch(`${wbBase()}/api/workbench/${kind}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (r.ok) {
      document.getElementById(nameId).value = '';
      document.getElementById(bodyId).value = '';
      if (extra) document.getElementById(extra.id).value = extra.defaultValue || '';
      wbLoad(kind);
    } else {
      alert('Failed to add.');
    }
  });
}
wbWireAdd('orchestrators', 'wb-orch-name', 'wb-orch-body', 'wb-orch-add');
wbWireAdd('agents', 'wb-agent-name', 'wb-agent-body', 'wb-agent-add',
  { id: 'wb-agent-sp', key: 'system_prompt' });
wbWireAdd('skills', 'wb-skill-name', 'wb-skill-body', 'wb-skill-add',
  { id: 'wb-skill-kind', key: 'kind', defaultValue: 'read_page' });

// ── Search filters ──
['orchestrators', 'agents', 'skills'].forEach(kind => {
  const searchEl = document.getElementById('wb-' + kind.replace(/s$/, '') + '-search');
  if (searchEl) {
    searchEl.addEventListener('input', () => {
      const items = (wbCache[kind] || []);
      wbRenderItems(kind, items);
    });
  }
});

// ── Init ──
loadSettings();
checkBackend();
loadSites().then(() => {
  // If we're at /panel/<id>, auto-open the workspace for that account
  if (panelAccountId != null) {
    wsOpen({ id: panelAccountId, site_id: null, label: `Panel #${panelAccountId}`, username: '', cookie_count: 0 });
  }
});
