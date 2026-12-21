// SpoolBunker (voorheen Filamentvoorraad) — PWA zonder build-stap (vanilla JS, ES modules)

import { LANG, LANGS, LOCALE, setLang, startAutoTranslate, t } from './i18n.js';

// ================================================================== basis
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const nf = (n, d = 0) => (n ?? 0).toLocaleString(LOCALE, { minimumFractionDigits: d, maximumFractionDigits: d });
const g = (n) => `${nf(Math.round(n ?? 0))} g`;
const eur = (n) => (n === null || n === undefined ? '—' : `€ ${nf(n, 2)}`);
const num = (v) => (v === '' || v === null || v === undefined ? null : Number(String(v).replace(',', '.')));
const fmtDate = (iso) => (iso ? new Date(iso).toLocaleString(LOCALE, { dateStyle: 'short', timeStyle: 'short' }) : '—');
const ago = (iso) => {
  if (!iso) return '';
  const s = (Date.now() - new Date(iso)) / 1000;
  if (s < 60) return t('zojuist');
  if (s < 3600) return t(`${Math.floor(s / 60)} min geleden`);
  if (s < 86400) return t(`${Math.floor(s / 3600)} uur geleden`);
  return fmtDate(iso);
};
const LEVEL = { viewer: 1, editor: 2, admin: 3 };

// In Home Assistant (ingress) logt HA de gebruiker in; de app draait dan onder een subpad.
const INGRESS = /\/api\/[a-z_]*ingress\//.test(location.pathname);

const state = {
  token: INGRESS ? 'ingress' : localStorage.getItem('fv_token'),
  me: null, meta: null, locations: [], manufacturers: [], timers: [], unread: 0,
};
const can = (role) => state.me && LEVEL[state.me.role] >= LEVEL[role];

// ------------------------------------------------------------------ offline: laatst bekende gegevens + wachtrij
const OFF_CACHE = 'sb-api-v1';
const OFF_GET = /^\/(meta|auth\/me|summary|categories|spools|filaments|locations|items|usage|printers|forecast|drybox|stats|shopping|loans|orders|manufacturers|friends-stock|friends)(\b|\/|\?|$)/;
const OFF_QUEUE = [/^\/spools\/\d+\/(use|weigh|move)$/, /^\/items\/\d+\/adjust$/];
const offKey = (path) => new Request(`${location.pathname.replace(/[^/]*$/, '')}__offline__/${encodeURIComponent(path)}`);
async function offPut(path, data) {
  if (!('caches' in window) || !OFF_GET.test(path)) return;
  try { const c = await caches.open(OFF_CACHE); await c.put(offKey(path), new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json', 'X-Saved': String(Date.now()) } })); } catch { /* vol of geen https */ }
}
async function offGet(path) {
  if (!('caches' in window)) return undefined;
  try { const c = await caches.open(OFF_CACHE); const r = await c.match(offKey(path)); if (!r) return undefined; state.offlineSince = Number(r.headers.get('X-Saved')) || null; return await r.json(); } catch { return undefined; }
}
const outbox = () => { try { return JSON.parse(localStorage.getItem('sb_outbox') || '[]'); } catch { return []; } };
function setOffline(on) {
  if (state.offline === on) return;
  state.offline = on;
  drawOfflineBar();
  if (!on) flushOutbox();
}
function drawOfflineBar() {
  let bar = $('#offbar');
  const q = outbox().length;
  if (!state.offline && !q) { bar?.remove(); return; }
  if (!bar) { bar = document.createElement('div'); bar.id = 'offbar'; bar.className = 'offbar'; document.body.append(bar); }
  bar.innerHTML = state.offline
    ? `${icon('alert')}<span><b>Offline</b> · je ziet de laatst bekende voorraad${state.offlineSince ? ` (${ago(new Date(state.offlineSince).toISOString())})` : ''}${q ? ` · ${q} ${q === 1 ? 'wijziging wacht' : 'wijzigingen wachten'}` : ''}</span>`
    : `${icon('refresh')}<span>${q} ${q === 1 ? 'wijziging wordt' : 'wijzigingen worden'} verstuurd…</span>`;
}
let _flushing = false;
async function flushOutbox() {
  if (_flushing || !state.token) return;
  const q = outbox();
  if (!q.length) { drawOfflineBar(); return; }
  _flushing = true;
  const left = [];
  let sent = 0, i = 0;
  for (; i < q.length; i++) {
    const it = q[i];
    try {
      const r = await fetch(`api${it.path}`, { method: it.method, headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${state.token}` }, body: JSON.stringify(it.body) });
      if (r.ok || (r.status >= 400 && r.status < 500 && ![401, 402, 408, 429].includes(r.status))) sent++;   // andere 4xx: komt nooit aan
      else left.push(it);
    } catch { state.offline = true; break; }
  }
  localStorage.setItem('sb_outbox', JSON.stringify([...left, ...q.slice(i)]));
  _flushing = false;
  drawOfflineBar();
  if (sent) { toast(`${sent} offline ${sent === 1 ? 'wijziging' : 'wijzigingen'} verstuurd`); if (state.me) render(); }
}
window.addEventListener('online', () => { state.offline = false; flushOutbox(); });
window.addEventListener('offline', () => setOffline(true));
setInterval(() => { if (outbox().length) flushOutbox(); }, 30000);

async function queueOffline(path, method, body) {
  const q = outbox();
  q.push({ path, method, body, at: Date.now() });
  localStorage.setItem('sb_outbox', JSON.stringify(q.slice(-200)));
  drawOfflineBar();
  // optimistisch: laatst bekende rol/artikel bijwerken zodat het scherm klopt
  const m = path.match(/^\/(spools|items)\/(\d+)\//);
  if (!m) return { queued: true };
  const cur = await offGet(`/${m[1]}/${m[2]}`);
  if (!cur) return { queued: true };
  if (path.endsWith('/use')) { cur.remaining_weight = Math.max(0, cur.remaining_weight - (body.grams || 0)); }
  if (path.endsWith('/weigh') && body.remaining_weight != null) cur.remaining_weight = body.remaining_weight;
  if (path.endsWith('/weigh') && body.gross_weight != null) cur.remaining_weight = Math.max(0, body.gross_weight - (cur.tare || 0));
  if (path.endsWith('/move')) { cur.location_id = body.location_id; cur.location = state.locations?.find((l) => l.id === body.location_id) || null; }
  if (path.endsWith('/adjust')) cur.quantity = (cur.quantity || 0) + (body.delta || 0);
  if (cur.initial_weight) cur.remaining_pct = Math.round(1000 * cur.remaining_weight / cur.initial_weight) / 10;
  await offPut(`/${m[1]}/${m[2]}`, cur);
  return { ...cur, queued: true };
}

async function api(path, opts = {}) {
  const isForm = opts.body instanceof FormData;
  const method = opts.method || (opts.body ? 'POST' : 'GET');
  let res;
  try {
    res = await fetch(`api${path}`, {
      method,
      headers: { ...(isForm ? {} : { 'Content-Type': 'application/json' }), ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}) },
      body: opts.body ? (isForm ? opts.body : JSON.stringify(opts.body)) : undefined,
    });
  } catch (netErr) {
    // geen verbinding: laatst bekende gegevens tonen, wijzigingen bewaren
    if (method === 'GET') { const c = await offGet(path); if (c !== undefined) { setOffline(true); return c; } }
    else if (!isForm && OFF_QUEUE.some((r) => r.test(path.split('?')[0]))) { setOffline(true); const r = await queueOffline(path, method, opts.body); toast('Offline bewaard, wordt verstuurd zodra er verbinding is'); return r; }
    setOffline(true);
    throw new Error(navigator.onLine ? 'SpoolBunker is niet bereikbaar' : 'Geen internetverbinding');
  }
  if (state.offline && res.ok) setOffline(false);
  if (res.status === 401 && INGRESS) throw new Error('Geen Home Assistant-gebruiker ontvangen (open de app via de zijbalk)');
  if (res.status === 401 && !path.startsWith('/auth/login')) { logout(false); throw new Error('Opnieuw inloggen'); }
  const data = res.headers.get('content-type')?.includes('json') ? await res.json() : null;
  if (res.status === 402 && data?.license_required) {
    if (state.meta) state.meta.license = { valid: false, reason: data.reason, message: data.detail };
    if (parseHash().route !== 'licentie') setTimeout(render, 0);
  }
  if (!res.ok) {
    const d = data?.detail;
    throw new Error(Array.isArray(d) ? d.map((x) => `${x.loc?.slice(-1)[0]}: ${x.msg}`).join(', ') : d || `Fout ${res.status}`);
  }
  if (method === 'GET' && data !== null) offPut(path, data);
  return data;
}

// gebruik per scherm (alleen aantallen), gaat één keer per dag anoniem mee met de statistieken
function trackView(route) {
  try {
    const k = 'sb_views', v = JSON.parse(localStorage.getItem(k) || '{}');
    v[route] = (v[route] || 0) + 1; localStorage.setItem(k, JSON.stringify(v));
  } catch { /* privémodus */ }
}
function flushViews() {
  if (!state.token) return;
  let v; try { v = JSON.parse(localStorage.getItem('sb_views') || '{}'); } catch { return; }
  if (!Object.keys(v).length) return;
  localStorage.removeItem('sb_views');
  fetch('api/usage', { method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${state.token}` },
    body: JSON.stringify({ views: v }) }).catch(() => {});
}
setInterval(flushViews, 300000);
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') flushViews(); });

// fouten in de browser anoniem doorgeven (max. 5 per keer laden; uit te zetten in Instellingen → Licentie)
let _errSent = 0;
function sendClientError(type, message, stack) {
  if (!state.token || _errSent >= 5 || state.meta?.error_reports === false) return;
  _errSent++;
  fetch('api/errors/client', { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${state.token}` },
    body: JSON.stringify({ type, message: String(message || '').slice(0, 500), stack: String(stack || '').slice(0, 4000),
      route: (location.hash.split('?')[0] || '#').slice(2), agent: navigator.userAgent }) }).catch(() => {});
}
window.addEventListener('error', (e) => { if (e.error || e.message) sendClientError(e.error?.name || 'Error', e.message, e.error?.stack); });
window.addEventListener('unhandledrejection', (e) => {
  const r = e.reason;
  if (r instanceof Error && !/Opnieuw inloggen|Failed to fetch|NetworkError|Load failed/.test(r.message) && !r.status) sendClientError(r.name, r.message, r.stack);
});

function toast(msg, err = false, action = null) {
  const t = $('#toast');
  t.innerHTML = `<span>${esc(msg)}</span>${action ? `<button class="toast-act">${esc(action.label)}</button>` : ''}`;
  t.className = `toast show${err ? ' err' : ''}${action ? ' has-act' : ''}`;
  if (action) $('.toast-act', t).onclick = () => { t.className = 'toast'; action.fn(); };
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.className = 'toast'), action ? 8000 : err ? 5000 : 2800);
}
// na verwijderen: 'Ongedaan maken' haalt het terug uit de prullenbak
function undoToast(msg, r, after = () => render()) {
  if (r?.trash_id) toast(msg, false, { label: 'Ongedaan maken', fn: async () => { await run(() => api(`/trash/${r.trash_id}/restore`, { method: 'POST' }), 'Teruggezet'); after(); } });
  else toast(msg);
}

async function run(fn, okMsg) {
  try {
    const r = await fn();
    if (okMsg) toast(typeof okMsg === 'function' ? okMsg(r) : okMsg);
    return r;
  } catch (e) { toast(e.message, true); throw e; }
}

function sheet(html = '') {
  const bd = document.createElement('div');
  bd.className = 'backdrop';
  bd.innerHTML = `<div class="sheet"><div class="grab"></div><div class="sheet-body">${html}</div></div>`;
  $('#sheet-root').appendChild(bd);
  const timers = [];
  const onKey = (e) => { if (e.key === 'Escape') close(); };
  const close = () => { timers.forEach(clearInterval); bd.remove(); document.removeEventListener('keydown', onKey); bd.dispatchEvent(new Event('sheetclose')); };
  bd._close = close;
  bd.addEventListener('click', (e) => { if (e.target === bd || e.target.closest('[data-close]')) close(); });
  document.addEventListener('keydown', onKey);
  return { el: bd, body: $('.sheet-body', bd), close, timers };
}
const head = (title, sub = '', left = '') => `<div class="sheet-head">${left}<div class="grow"><h3>${title}</h3>${sub ? `<div class="small muted">${sub}</div>` : ''}</div><button class="icon-btn" data-close aria-label="Sluiten">✕</button></div>`;
const confirmBox = (t) => Promise.resolve(window.confirm(t));

function formData(form) {
  const o = {};
  for (const el of form.elements) {
    if (!el.name) continue;
    if (el.type === 'checkbox') o[el.name] = el.checked;
    else if (el.type === 'number' || el.dataset.num !== undefined) o[el.name] = num(el.value);
    else o[el.name] = el.value.trim() === '' ? null : el.value.trim();
  }
  return o;
}

// ================================================================== iconen & visuals
const I = {
  home: '<path d="M3 11l9-8 9 8v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1z"/>',
  spool: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3"/><path d="M12 3v6M12 15v6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  palette: '<path d="M12 3a9 9 0 1 0 0 18c1 0 1.5-.8 1.5-1.6 0-1-.8-1.4-.8-2.3 0-.9.7-1.6 1.6-1.6H17a4 4 0 0 0 4-4c0-4.7-4-8.5-9-8.5z"/><circle cx="7.5" cy="11" r="1"/><circle cx="10" cy="7" r="1"/><circle cx="15" cy="7.5" r="1"/>',
  more: '<circle cx="5" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="19" cy="12" r="1.5"/>',
  pin: '<path d="M12 22s7-6.2 7-12a7 7 0 1 0-14 0c0 5.8 7 12 7 12z"/><circle cx="12" cy="10" r="2.5"/>',
  monitor: '<circle cx="12" cy="10" r="7.5"/><path d="M12 6v4l2.5 1.5"/><path d="M7 21h10l-1.2-4.2H8.2z"/>',
  scale: '<path d="M4 20h16l-2-11H6z"/><circle cx="12" cy="6" r="2"/><path d="M12 13v3"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>',
  printer: '<path d="M4 4h16v16H4z"/><path d="M4 8h16M9 8v4h6V8"/><path d="M8 16h8"/>',
  bell: '<path d="M6 8a6 6 0 1 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.9 1.9 0 0 0 3.4 0"/>',
  alert: '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>',
  swap: '<path d="M17 3l4 4-4 4"/><path d="M3 7h18"/><path d="M7 21l-4-4 4-4"/><path d="M21 17H3"/>',
  euro: '<path d="M18 7a6 6 0 1 0 0 10"/><path d="M4 10h9M4 14h9"/>',
  weight: '<path d="M6.5 8h11l2 12h-15z"/><circle cx="12" cy="5" r="2"/>',
  refresh: '<path d="M21 12a9 9 0 1 1-3-6.7L21 8"/><path d="M21 3v5h-5"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  upload: '<path d="M12 16V4M7 9l5-5 5 5"/><path d="M4 20h16"/>',
  download: '<path d="M12 4v12M7 11l5 5 5-5"/><path d="M4 20h16"/>',
};
Object.assign(I, {
  plate: '<path d="M2 14.5 12 10l10 4.5L12 19z"/><path d="M2 14.5V16l10 4.5L22 16v-1.5"/>',
  nozzle: '<path d="M7 3h10v5H7zM8.5 8h7l-1.5 6h-4zM10.5 14h3L12 19z"/><path d="M12 21v.01"/>',
  flame: '<path d="M12 22c3.9 0 7-2.9 7-6.8 0-4.7-4.4-6.6-5-12.2-2.8 1.9-4 4.7-4 6.9-1-.8-1.7-2-1.8-3.6C6.4 8.1 5 11.2 5 15.2 5 19.1 8.1 22 12 22z"/>',
  box: '<path d="M21 7.5 12 3 3 7.5 12 12z"/><path d="M3 7.5v9L12 21l9-4.5v-9M12 12v9"/>',
  tool: '<path d="M14.7 6.3a4 4 0 0 0-5.3 5.3L3 18l3 3 6.4-6.4a4 4 0 0 0 5.3-5.3l-2.6 2.6-2.3-.6-.6-2.3z"/>',
  chip: '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
  tag: '<path d="M20.6 13.4 13.4 20.6a2 2 0 0 1-2.8 0L3 13V3h10l7.6 7.6a2 2 0 0 1 0 2.8z"/><circle cx="7.5" cy="7.5" r="1.5"/>',
  drop: '<path d="M12 3s7 7.5 7 12a7 7 0 0 1-14 0c0-4.5 7-12 7-12z"/>',
  magnet: '<path d="M6 3v8a6 6 0 0 0 12 0V3h-4v8a2 2 0 0 1-4 0V3z"/><path d="M6 7h4M14 7h4"/>',
  bolt: '<path d="M8 3h8l-1 4H9zM10 7v12.5l2 1.5 2-1.5V7M10 11h4M10 15h4"/>',
  fan: '<circle cx="12" cy="12" r="2"/><path d="M12 10c0-4 1-7 4-7s2 5-2 7M14 12c4 0 7 1 7 4s-5 2-7-2M12 14c0 4-1 7-4 7s-2-5 2-7M10 12c-4 0-7-1-7-4s5-2 7 2"/>',
  cable: '<path d="M4 3v6a4 4 0 0 0 8 0V8a4 4 0 0 1 8 0v13"/><path d="M2 3h4M18 21h4"/>',
  cart: '<circle cx="9" cy="20" r="1.4"/><circle cx="18" cy="20" r="1.4"/><path d="M2 3h3l2.6 12.2a2 2 0 0 0 2 1.6h8.2a2 2 0 0 0 2-1.5L21.5 8H6"/>',
  chart: '<path d="M3 3v18h18"/><path d="M7 15l4-5 3 3 5-7"/>',
  scan: '<path d="M4 8V5a1 1 0 0 1 1-1h3M16 4h3a1 1 0 0 1 1 1v3M20 16v3a1 1 0 0 1-1 1h-3M8 20H5a1 1 0 0 1-1-1v-3"/><path d="M7 12h10"/>',
  star: '<path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z"/>',
  trash: '<path d="M4 7h16M10 11v6M14 11v6M5 7l1 13a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1l1-13M9 7V4h6v3"/>',
  hand: '<path d="M7 11V6a1.5 1.5 0 0 1 3 0v5M10 10V4.5a1.5 1.5 0 0 1 3 0V10M13 10V5.5a1.5 1.5 0 0 1 3 0V12M16 9.5a1.5 1.5 0 0 1 3 0V14a7 7 0 0 1-7 7h-.5A6.5 6.5 0 0 1 6 18l-2.6-4.4a1.5 1.5 0 0 1 2.5-1.6L7 13.5"/>',
  clipboard: '<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4V3h6v1M9 11l2 2 4-4M9 17h6"/>',
  drop2: '<path d="M12 3s7 7.5 7 12a7 7 0 0 1-14 0c0-4.5 7-12 7-12z"/><path d="M9 15a3 3 0 0 0 3 3"/>',
  label: '<path d="M3 7v10a1 1 0 0 0 1 1h12l5-6-5-6H4a1 1 0 0 0-1 1z"/><circle cx="8" cy="12" r="1.3"/>',
  upload: '<path d="M12 16V4M7 9l5-5 5 5"/><path d="M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
  users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.6a3.5 3.5 0 0 1 0 6.8M17.5 14a6.5 6.5 0 0 1 4 6"/>',
  link: '<path d="M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1 1"/><path d="M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1-1"/>',
  send: '<path d="M22 2 11 13M22 2l-7 20-4-9-9-4z"/>',
  copy: '<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"/>',
  bag: '<path d="M5 8h14l-1 13H6z"/><path d="M9 8V6a3 3 0 0 1 6 0v2"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  gift: '<rect x="3" y="8" width="18" height="4" rx="1"/><path d="M5 12v8a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-8M12 8v13M12 8S10.5 3 8 3.5 7.5 8 12 8zM12 8s1.5-5 4-4.5S16.5 8 12 8z"/>',
  fit: '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  pinstar: '<path d="m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9z"/>',
  bolt2: '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
});
const CAT_ICONS = ['spool', 'plate', 'nozzle', 'flame', 'gear', 'tool', 'box', 'chip', 'tag', 'drop', 'magnet', 'bolt', 'fan', 'cable', 'printer', 'scale', 'bag', 'home'];
const catIcon = (name) => (I[name] ? icon(name) : name ? `<span class="emo">${esc(name)}</span>` : icon('box'));
const icon = (n) => `<span class="ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${I[n]}</svg></span>`;

/** Getekende spoel: de dikte van de filamentring toont hoeveel er nog op zit.
 *  colors: één kleur (string) of een lijst; mode: single | dual | gradient | multi. */
function hexToRgb(h) { const x = (h || '#888888').replace('#', ''); return [0, 2, 4].map((i) => parseInt(x.substr(i, 2), 16) || 0); }
function mixHex(a, b, t) { const A = hexToRgb(a), B = hexToRgb(b); return '#' + A.map((v, i) => Math.round(v + (B[i] - v) * t).toString(16).padStart(2, '0')).join(''); }
function spoolSvg(colors, pct = 100, size = 46, { empty = false, dashed = false, mode = 'single' } = {}) {
  const list = (Array.isArray(colors) ? colors : [colors]).filter(Boolean);
  if (!list.length) list.push('#888888');
  const p = Math.max(0, Math.min(100, pct ?? 100));
  const hub = 17, max = 45;
  const outer = hub + (max - hub) * (p / 100);
  const w = Math.max(0, outer - hub);
  const rm = hub + w / 2;
  const C = 2 * Math.PI * rm;
  let segs = [];
  if (list.length < 2 || mode === 'single') segs = [[list[0], 0, C]];
  else if (mode === 'gradient') {
    const n = 48;
    for (let i = 0; i < n; i++) {
      const pos = (i / n) * list.length, k = Math.floor(pos), t = pos - k;
      segs.push([mixHex(list[k % list.length], list[(k + 1) % list.length], t), (C * i) / n, C / n + 0.6]);
    }
  } else {
    const parts = mode === 'dual' ? list.slice(0, 2) : [...list, ...list];
    parts.forEach((c, i) => segs.push([c, (C * i) / parts.length, C / parts.length]));
  }
  const ring = empty || p <= 0 ? '' : segs.map(([c, start, len]) =>
    `<circle cx="50" cy="50" r="${rm}" fill="none" stroke="${esc(c)}" stroke-width="${w}" stroke-dasharray="${len} ${C}" stroke-dashoffset="${-start}" transform="rotate(-90 50 50)"/>`).join('') +
    `<circle cx="50" cy="50" r="${outer}" fill="none" stroke="var(--ring-edge)" stroke-width="1.5"/>`;
  return `<svg class="spoolsvg" width="${size}" height="${size}" viewBox="0 0 100 100" aria-hidden="true">
    <circle cx="50" cy="50" r="48" fill="var(--surface-2)" stroke="var(--ring-edge)" stroke-width="2" ${dashed ? 'stroke-dasharray="6 5"' : ''}/>
    ${ring}
    <circle cx="50" cy="50" r="${hub}" fill="var(--surface)" stroke="var(--ring-edge)" stroke-width="2"/>
    <circle cx="50" cy="50" r="6" fill="var(--surface-3)"/></svg>`;
}
/** Filament tonen: productafbeelding (als ingesteld en aanwezig) of getekende spoel. */
function spoolVis(f, pct = 100, size = 46, opts = {}) {
  if (f && f.image_url && state.meta?.filament_display === 'image') {
    return `<span class="fimg" style="width:${size}px;height:${size}px"><img src="${esc(f.image_url)}" alt="" loading="lazy"><i style="--p:${Math.max(0, Math.min(100, pct ?? 100))}"></i></span>`;
  }
  return spoolSvg(f?.color_hexes?.length ? f.color_hexes : f?.color_hex, pct, size, { ...opts, mode: f?.color_mode || 'single' });
}
/** Achtergrond voor bolletjes en balken: één kleur of een verloop. */
function colorBg(f, kind = 'conic') {
  const l = f?.color_hexes?.length > 1 && f.color_mode !== 'single' ? f.color_hexes : null;
  if (!l) return esc(f?.color_hex || '#888888');
  if (f.color_mode === 'gradient') return kind === 'conic' ? `conic-gradient(${l.map(esc).join(',')},${esc(l[0])})` : `linear-gradient(90deg,${l.map(esc).join(',')})`;
  const step = 100 / l.length;
  const stops = l.map((c, i) => `${esc(c)} ${i * step}% ${(i + 1) * step}%`).join(',');
  return kind === 'conic' ? `conic-gradient(${stops})` : `linear-gradient(90deg,${stops})`;
}

// ================================================================== navigatie
const NAV = [
  { r: '', t: 'Overzicht', i: 'home', mob: 1, core: 1 },
  { r: 'voorraad', t: 'Voorraad', i: 'spool', mob: 1, core: 1 },
  { r: 'inkoop', t: 'Inkoop', i: 'cart', core: 1, f: 'inkoop' },
  { r: 'toevoegen', t: 'Toevoegen', i: 'plus', mob: 1, add: true, role: 'editor', core: 1 },
  { r: 'printers', t: 'Printers', i: 'printer', mob: 1, core: 1 },
  { r: 'projecten', t: 'Projecten', i: 'folder', f: 'projecten' },
  { r: 'filamenten', t: 'Filamenten', i: 'palette' },
  { r: 'locaties', t: 'Locaties', i: 'pin' },
  { r: 'vrienden', t: 'Vrienden', i: 'users', f: 'vrienden' },
  { r: 'uitlenen', t: 'Uitlenen', i: 'hand', f: 'uitlenen' },
  { r: 'statistieken', t: 'Statistieken', i: 'chart', f: 'statistieken' },
  { r: 'restjes', t: 'Restjes', i: 'refill', f: 'restjes' },
  { r: 'telronde', t: 'Telronde', i: 'clipboard', f: 'telronde' },
  { r: 'kleur', t: 'Kleur zoeken', i: 'drop2', f: 'kleur' },
  { r: 'weegschalen', t: 'Weegschalen', i: 'scale', f: 'weegschalen' },
  { r: 'monitoren', t: 'Monitoren', i: 'monitor', core: 1, f: 'monitoren' },
  { r: 'meldingen', t: 'Meldingen', i: 'bell' },
  { r: 'ontwikkelaar', t: 'Meldingen bekijken', i: 'bell', hidden: 1 },
  { r: 'feedback', t: 'Mijn meldingen', i: 'bell', hidden: 1 },
  { r: 'instellingen', t: 'Instellingen', i: 'gear', bottom: 1 },
  { r: 'meer', t: 'Meer', i: 'more', mob: 1 },
];
// functies die je kunt uitzetten (Instellingen → Algemeen → Functies): menu en schermen worden rustiger
const FEATURES = [
  ['inkoop', 'Inkoop', 'Bestellijst, bestellingen, voorraadniveaus en groepsbestellingen'],
  ['projecten', 'Projecten', 'Prints groeperen met totale grammen, kosten en uren'],
  ['vrienden', 'Vrienden', 'Koppelen, voorraad bij vrienden, verzoeken en verkoop'],
  ['uitlenen', 'Uitlenen', 'Bijhouden wat je hebt uitgeleend of geleend'],
  ['statistieken', 'Statistieken', 'Verbruik, kosten en printers door de tijd'],
  ['restjes', 'Restjes', 'Rollen met weinig filament en "past dit nog?"'],
  ['telronde', 'Telronde', 'Voorraad tellen per locatie'],
  ['kleur', 'Kleur zoeken', 'Filament zoeken op kleur (ook met de camera)'],
  ['weegschalen', 'Weegschalen', 'ESP-weegschalen koppelen'],
  ['monitoren', 'Monitoren', 'Ronde printerschermpjes (SpoolBunker Monitor)'],
  ['labels', 'Labels', 'Labels en QR-codes printen'],
  ['voorspelling', 'Voorspelling', 'Uitrekenen wanneer filament op is'],
  ['droogbox', 'Droogbox-sensoren', 'Luchtvochtigheid uit Home Assistant'],
];
const featOn = (f) => !f || !(state.meta?.features_off || []).includes(f);
const DEFAULT_PINS = ['filamenten', 'locaties'];
const navPins = () => (Array.isArray(state.me?.prefs?.nav_pins) ? state.me.prefs.nav_pins : DEFAULT_PINS);
const MORE = ['vriendvoorraad', 'ontwikkelaar', 'feedback', 'inkoop', 'projecten', 'filamenten', 'locaties', 'vrienden', 'uitlenen', 'statistieken', 'restjes', 'telronde', 'kleur', 'weegschalen', 'monitoren', 'meldingen', 'instellingen', 'meer'];

// Voorraad-submenu in de zijbalk: hoofdcategorieën, en van de open categorie de subcategorieën
function stockNav(route, params) {
  const tops = (state.cats || []).filter((c) => !c.hidden);
  if (!tops.length) return '';
  const cid = route === 'voorraad' ? Number(params?.get('cat')) || null : null;
  const fil = tops.find((c) => c.kind === 'filament');
  const spoolView = route === 'voorraad' && !cid && SPOOL_PARAMS.some((k) => params?.has(k));
  const activeTop = cid ? tops.find((t) => t.id === cid || t.children.some((x) => x.id === cid)) : spoolView ? fil : null;
  return `<div class="subnav">${tops.map((t) => {
    const open = activeTop?.id === t.id;
    const kids = t.children.filter((x) => !x.hidden);
    return `<a href="#/voorraad?cat=${t.id}" class="${open && (cid === t.id || (spoolView && t === fil)) ? 'active' : ''}"><span class="sic">${catIcon(t.icon)}</span><span class="grow">${esc(t.name)}</span>${t.low ? `<span class="badge warn">${t.low}</span>` : `<span class="cnt">${t.count}</span>`}</a>`
      + (open && kids.length ? `<div class="subnav2">${kids.map((x) => `<a href="#/voorraad?cat=${x.id}" class="${cid === x.id ? 'active' : ''}"><span class="grow">${esc(x.name)}</span><span class="cnt">${x.count}</span></a>`).join('')}</div>` : '');
  }).join('')}${friendsNav(route, params)}</div>`;
}
// "Bij vrienden": wat gekoppelde vrienden beschikbaar hebben, in dezelfde indeling
function friendsNav(route, params) {
  const t = state.fstock?.tree;
  if (!t || (!t.rolls && !t.categories.length)) return '';
  const on = route === 'vriendvoorraad', fc = on ? params?.get('cat') : null, fm = on ? params?.get('mat') : null;
  const fmt = (n) => (n % 1 ? nf(n, 1) : n);
  return `<a href="#/vriendvoorraad" class="${on && !fc && !fm ? 'active' : ''}" style="margin-top:6px"><span class="sic">${icon('users')}</span><span class="grow">Bij vrienden</span><span class="cnt">${fmt(t.rolls + t.categories.reduce((a, c) => a + c.count, 0))}</span></a>`
    + (on ? `<div class="subnav2">${t.rolls ? `<a href="#/vriendvoorraad?cat=filament" class="${fc === 'filament' && !fm ? 'active' : ''}"><span class="grow">Filament</span><span class="cnt">${t.rolls}</span></a>
      ${fc === 'filament' || fm ? t.materials.map((m) => `<a href="#/vriendvoorraad?cat=filament&mat=${encodeURIComponent(m.name)}" class="${fm === m.name ? 'active' : ''}" style="padding-left:30px"><span class="grow">${esc(m.name)}</span><span class="cnt">${m.count}</span></a>`).join('') : ''}` : ''}
      ${t.categories.map((c) => `<a href="#/vriendvoorraad?cat=${encodeURIComponent(c.name)}" class="${fc === c.name ? 'active' : ''}"><span class="grow">${esc(c.name)}</span><span class="cnt">${fmt(c.count)}</span></a>`).join('')}</div>` : '');
}
async function loadFriendStock(fresh = false) {
  if (!state.token || !can('viewer')) return null;
  if (!fresh && state.fstock && Date.now() - state.fstock.at < 120000) return state.fstock;
  try {
    const d = await api(`/friends-stock${fresh ? '?fresh=true' : ''}`);
    state.fstock = { ...d, at: Date.now() };
    const { route, params } = parseHash();
    if (state.me) drawNav(route, params);
    return state.fstock;
  } catch { return state.fstock || null; }
}

const ICON_FB = '<span class="ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/><path d="M12 7v4"/><path d="M12 14h.01"/></svg></span>';
const ICON_HUB = '<span class="ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18"/><path d="M8 13l-2 2 2 2M16 13l2 2-2 2M13 12.5l-2 5"/></svg></span>';
const ICON_EXT = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="margin-left:auto;opacity:.6"><path d="M14 4h6v6"/><path d="M20 4l-9 9"/><path d="M19 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5"/></svg>';
/** Ontwikkelaarshub in een nieuw tabblad, automatisch ingelogd (via deze server, het hub-adres blijft verborgen). */
async function openDevhub() {
  const w = window.open('about:blank', '_blank');
  try {
    const r = await api('/devhub/ticket', { method: 'POST' });
    const url = new URL(r.url, location.href).href;
    if (w && !w.closed) w.location.href = url; else location.href = url;
  } catch (e) { if (w) w.close(); toast(e.message, true); }
}
const ICON_DEV = '<span class="ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 4h16v12H5.2L4 17.2z"/><path d="M8 8h8M8 11h5"/></svg></span>';
const fbNav = (route) => `<a href="#" class="fbbtn" data-feedback>${ICON_FB}Hulp &amp; feedback</a>${state.fb?.developer ? `<a href="#/ontwikkelaar" class="${route === 'ontwikkelaar' ? 'active' : ''}">${ICON_DEV}Meldingen bekijken${state.fb.dev_open ? `<span class="badge" style="margin-left:auto;background:var(--accent);color:#fff">${state.fb.dev_open}</span>` : ''}</a><a href="#" data-devhub>${ICON_HUB}Ontwikkelaarshub${ICON_EXT}</a>` : ''}`;

function drawNav(route, params) {
  const noPrinters = state.meta && !state.meta.printer_count;
  const items = NAV.filter((n) => (!n.role || can(n.role)) && featOn(n.f) && !n.hidden && !(n.r === 'printers' && noPrinters) && !(n.r === 'monitoren' && !state.meta?.monitor_count));
  const pins = navPins();
  const side = items.filter((n) => n.core || pins.includes(n.r));
  const link = (n) => `<a href="#/${n.r}${n.r === 'voorraad' && state.cats?.length ? `?cat=${(state.cats.find((c) => c.kind === 'filament' && !c.hidden) || state.cats.find((c) => !c.hidden) || {}).id || ''}` : ''}" class="${route === n.r && (n.r !== 'voorraad' || (!params?.get('cat') && !SPOOL_PARAMS.some((k) => params?.has(k)))) ? 'active' : ''}">${icon(n.i)}${n.t}${n.r === 'meldingen' && state.unread ? `<span class="nb">${state.unread}</span>` : ''}</a>${n.r === 'voorraad' ? stockNav(route, params) : ''}`;
  const moreActive = route === 'meer' || (MORE.includes(route) && !side.some((n) => n.r === route) && !['instellingen'].includes(route));
  $('#sidebar').innerHTML = `<div class="brand"><img class="logo-img" src="icons/icon.svg" alt=""><span>Spool<span class="mates">Bunker</span></span></div>`
    + side.filter((n) => !n.bottom && n.r !== 'meer').map(link).join('')
    + `<a href="#/meer" class="${moreActive ? 'active' : ''}">${icon('more')}Meer</a>`
    + `<div class="spacer"></div>${items.filter((n) => n.bottom).map(link).join('')}${fbNav(route)}<a href="#" data-logout>${icon('logout')}Uitloggen</a><div class="ver">v${esc(state.meta?.version || '')}</div>`;
  let mobs = items.filter((n) => n.mob);
  if (noPrinters && featOn('inkoop')) { const ink = items.find((n) => n.r === 'inkoop'); if (ink) mobs.splice(mobs.findIndex((n) => n.add) + 1, 0, ink); }
  $('#bottomnav').innerHTML = mobs.map((n) => {
    const active = route === n.r || (n.r === 'meer' && MORE.includes(route) && !mobs.some((m) => m.r === route));
    return n.add ? `<a href="#" class="add" data-quick aria-label="Snel">${icon('plus')}<span>Snel</span></a>`
      : `<a href="#/${n.r}" class="${active ? 'active' : ''}">${icon(n.i)}<span>${n.t}</span></a>`;
  }).join('');
  $$('[data-logout]').forEach((a) => a.addEventListener('click', (e) => { e.preventDefault(); logout(); }));
  $$('[data-feedback]').forEach((a) => a.addEventListener('click', (e) => { e.preventDefault(); openFeedback(); }));
  $$('[data-devhub]').forEach((a) => a.addEventListener('click', (e) => { e.preventDefault(); openDevhub(); }));
  $$('[data-quick]').forEach((a) => a.addEventListener('click', (e) => { e.preventDefault(); quickActions(); }));
}

// ------------------------------------------------------------------ snelle acties (+)
function quickActions() {
  const ed = can('editor');
  const acts = [
    ['scan', 'Scannen', 'Label, QR of doos', () => scanAndOpen()],
    ...(ed ? [['weight', 'Verbruik afboeken', 'Rol kiezen en gram afboeken', () => pickSpool('Verbruik afboeken', (s) => openSpool(s.id))],
      ['scale', 'Rol wegen', 'Gewicht bijwerken', () => pickSpool('Rol wegen', (s) => openSpool(s.id))],
      ['spool', 'Rol toevoegen', 'Nieuwe rol(len) filament', () => { location.hash = '#/toevoegen'; }],
      ['box', 'Artikel toevoegen', 'Plaat, nozzle, onderdeel', async () => { await loadCats(); const c = (state.cats || []).find((x) => x.kind !== 'filament' && !x.hidden); editItem(null, c?.id || null, () => render()); }]] : []),
    ...(featOn('restjes') ? [['fit', 'Past dit nog?', 'Welke rol heeft genoeg voor een print', () => { location.hash = '#/restjes?past=1'; }]] : []),
  ];
  const sh = sheet(`${head('Snel')}<div class="card list pad0">${acts.map((a, i) => `<a class="item click" href="#" data-qa="${i}">${icon(a[0])}<div class="grow"><b>${a[1]}</b><div class="small muted">${a[2]}</div></div><span class="muted">›</span></a>`).join('')}</div>`);
  $$('[data-qa]', sh.body).forEach((b) => (b.onclick = (e) => { e.preventDefault(); sh.close(); acts[Number(b.dataset.qa)][3](); }));
}
async function pickSpool(title, then) {
  const sh = sheet(`${head(title)}<input type="search" id="psq" placeholder="Zoek kleur, materiaal, rolnummer…" autofocus><div id="psl" class="list" style="margin-top:10px"><div class="empty">Laden…</div></div>`);
  const all = (await api('/spools')).filter((s) => ['nieuw', 'open'].includes(s.status));
  const draw = () => {
    const q = $('#psq', sh.body).value.trim().toLowerCase();
    const rows = all.filter((s) => !q || `${s.id} ${s.filament.name} ${s.filament.material} ${s.filament.manufacturer} ${s.location?.name || ''}`.toLowerCase().includes(q))
      .sort((a, b) => (b.status === 'open') - (a.status === 'open') || new Date(b.last_used_at || 0) - new Date(a.last_used_at || 0)).slice(0, 40);
    $('#psl', sh.body).innerHTML = rows.map((s) => `<a class="item click" href="#" data-ps="${s.id}"><span class="swatch" style="--c:${colorBg(s.filament)};width:24px;height:24px"></span>
      <div class="grow"><b>${esc(s.filament.name)}</b> <span class="muted">${esc(s.filament.material)} · #${s.id}</span><div class="small muted">${esc(s.filament.manufacturer || '')}${s.location ? ` · ${esc(s.location.name)}` : ''}</div></div><b class="num">${g(s.remaining_weight)}</b></a>`).join('') || '<div class="empty">Geen rollen gevonden</div>';
    $$('[data-ps]', sh.body).forEach((a) => (a.onclick = (e) => { e.preventDefault(); sh.close(); then(all.find((x) => x.id === Number(a.dataset.ps))); }));
  };
  draw();
  $('#psq', sh.body).addEventListener('input', draw);
}

function drawTopbar() {
  const showBell = state.me?.notify_inapp !== false && state.me?.id;
  $('#topbar-actions').innerHTML = (can('viewer') ? `<button class="icon-btn desk-only" id="quickbtn" aria-label="Snel" title="Snelle acties">${icon('bolt2')}</button>` : '') + (state.me?.id || can('viewer') ? `<button class="icon-btn" id="scanbtn" aria-label="Scannen" title="Label of doos scannen">${icon('scan')}</button>` : '') + (showBell
    ? `<a class="icon-btn" href="#/meldingen" aria-label="Meldingen">${icon('bell')}${state.unread ? `<span class="badge-dot">${state.unread > 99 ? '99+' : state.unread}</span>` : ''}</a>` : '');
  $('#scanbtn')?.addEventListener('click', scanAndOpen);
  $('#quickbtn')?.addEventListener('click', quickActions);
}

async function pollUnread() {
  if (!state.token || !state.me?.id) return;
  try {
    const { unread } = await api('/notifications/count');
    if (unread > state.unread && state.unread !== null && document.visibilityState === 'visible' && pollUnread.started) {
      const r = await api('/notifications?limit=1&unread_only=true');
      if (r.items[0]) toast(`🔔 ${r.items[0].title}`);
    }
    pollUnread.started = true;
    state.unread = unread;
    drawTopbar();
  } catch { /* stil */ }
}

function parseHash() {
  const h = location.hash.replace(/^#\/?/, '');
  const [path, qs] = h.split('?');
  return { route: path || '', params: new URLSearchParams(qs || '') };
}

const VIEWS = {};
const every = (ms, fn) => state.timers.push(setInterval(() => { if (!$('.backdrop')) fn(); }, ms));

async function render() {
  state.timers.forEach(clearInterval);
  state.timers = [];
  pageScan = null;
  if (parseHash().route === 'koppel') return viewKoppel(parseHash().params);
  if (!state.token) return viewLogin();
  if (!state.me) {
    try {
      [state.me, state.meta] = await Promise.all([api('/auth/me'), api('/meta')]);
      // taal van de gebruiker (op al zijn apparaten gelijk)
      const ul = state.me?.prefs?.lang;
      if (ul && LANGS[ul] && ul !== LANG) { setLang(ul); location.reload(); return; }
      if (!ul) api('/auth/me/view', { method: 'PUT', body: { key: 'lang', value: LANG } }).catch(() => {});
      pollUnread();
      if (state.meta?.license?.valid !== false) setTimeout(whatsNew, 1200);
      if (state.meta?.license?.valid !== false) { loadFeedbackState(); setTimeout(() => loadFriendStock(), 1500); clearInterval(render._fs); render._fs = setInterval(() => loadFriendStock(true), 300000); }
      clearInterval(render._poll);
      render._poll = setInterval(pollUnread, 30000);
    } catch (e) {
      if (state.token) $('#view').innerHTML = `<div class="card empty">Server niet bereikbaar: ${esc(e.message)}<br><br><button class="btn" onclick="location.reload()">Opnieuw</button></div>`;
      return;
    }
  }
  if (state.meta?.license && !state.meta.license.valid) {
    $('#title').textContent = 'Licentie';
    drawNav('licentie', new URLSearchParams());
    $('#bottomnav').classList.add('hidden');
    return viewLicenseGate($('#view'));
  }
  const { route, params } = parseHash();
  const backTo = params.get('back');
  const bb = $('#topbar-back');
  if (bb) {
    const ok = backTo && backTo.startsWith('#/');
    bb.classList.toggle('hidden', !ok);
    if (ok) { bb.href = backTo; bb.textContent = `‹ ${backTo.startsWith('#/voorraad') ? 'Voorraad' : 'Terug'}`; }
  }
  const navEntry = NAV.find((n) => n.r === route) || (route === 'vriendvoorraad' ? { f: 'vrienden' } : null);
  if (navEntry && !featOn(navEntry.f)) { location.hash = '#/'; return; }
  const v = VIEWS[route] || VIEWS[''];
  trackView(VIEWS[route] ? route || 'overzicht' : 'overzicht');
  if (!state.cats) await loadCats().catch(() => {});
  drawNav(route, params);
  $('#title').textContent = (NAV.find((n) => n.r === route) || NAV[0]).t;
  drawTopbar();
  $('#bottomnav').classList.remove('hidden');
  try {
    await v($('#view'), params);
  } catch (e) {
    $('#view').innerHTML = `<div class="card empty">Kon niet laden: ${esc(e.message)}</div>`;
  }
}

// ================================================================== licentie
const LOGO_MARK = () => `<img src="icons/icon.svg" alt="" width="72" height="72" style="border-radius:18px">`;
function licenseCodeForm(onDone) {
  return `<form class="stack" id="licf">
    <label class="field"><span>Licentiecode</span><textarea name="code" rows="4" required placeholder="SB1.…" spellcheck="false" autocomplete="off" style="font-family:ui-monospace,monospace;font-size:13px;word-break:break-all"></textarea></label>
    <button class="btn grad block">${icon('lock')} Activeren</button></form>`;
}
function bindLicenseForm(el, onDone) {
  $('#licf', el)?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const st = await run(() => api('/license', { body: { code: e.target.code.value } }));
    toast(`Licentie geactiveerd: ${st.plan_nl}${st.expires ? ` tot ${new Date(st.expires).toLocaleDateString(LOCALE)}` : ''}`);
    state.meta = await api('/meta');
    onDone();
  });
}
async function viewLicenseGate(view) {
  const st = await api('/license').catch(() => ({ message: state.meta?.license?.message }));
  const isAdmin = can('admin');
  view.innerHTML = `<div style="max-width:520px;margin:4vh auto" class="stack">
    <div class="card stack" style="text-align:center;align-items:center;padding:26px">
      ${LOGO_MARK()}
      <h1 style="margin:6px 0 0">SpoolBunker activeren</h1>
      <div class="muted">${esc(st.message || 'Voer je licentiecode in om SpoolBunker te gebruiken.')}</div>
    </div>
    <div class="card stack">
      ${isAdmin ? `${licenseCodeForm()}<div class="small muted">Je hebt de code per e-mail ontvangen na aankoop. Plak hem hierboven in zijn geheel; spaties en regeleinden maken niet uit.</div>`
        : '<div class="muted">Vraag de beheerder van deze installatie om de licentiecode in te voeren.</div>'}
    </div>
    <div class="small muted" style="text-align:center">Installatie-ID: <span class="code" style="word-break:break-all">${esc(st.install_id || '')}</span> · versie ${esc(state.meta?.version || '')}</div>
    ${INGRESS ? '' : '<button class="btn ghost" data-logout>Uitloggen</button>'}
  </div>`;
  bindLicenseForm(view, () => { location.hash = '#/'; render(); });
  $('[data-logout]', view)?.addEventListener('click', () => logout());
}

// "Wat is er nieuw" — één keer na een update
function mdLite(t) {
  return esc(t || '').split('\n').map((l) => (/^\s*[-*] /.test(l) ? `<li>${l.replace(/^\s*[-*] /, '')}</li>` : /^#+ /.test(l) ? `<b class="wn-h">${l.replace(/^#+ /, '')}</b>` : l.trim() ? `<p>${l}</p>` : ''))
    .join('').replace(/(<li>[\s\S]*?<\/li>)+/g, (m) => `<ul>${m}</ul>`).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>').replace(/<p><b>([^<]+)<\/b><\/p>/g, '<b class="wn-h">$1</b>').replace(/\*([^*]+)\*/g, '<i>$1</i>');
}
async function whatsNew(force = false) {
  const cur = state.meta?.version;
  if (!cur) return;
  let seen = null;
  try { seen = localStorage.getItem('sb_seen_version'); } catch { /* */ }
  const save = () => { try { localStorage.setItem('sb_seen_version', cur); } catch { /* */ } };
  if (!force && !seen) return save();          // eerste keer op dit apparaat: niets tonen
  if (!force && seen === cur) return;
  const r = await api(`/whatsnew?since=${encodeURIComponent(force ? '' : seen)}`).catch(() => null);
  save();
  const rel = (r?.releases || []).slice(0, force ? 1 : 5);
  if (!rel.length) return;
  const sh = sheet(`${head('Wat is er nieuw', `SpoolBunker ${esc(cur)}${!force && seen ? ` · bijgewerkt van ${esc(seen)}` : ''}`)}
    <div class="wn" translate="no">${rel.map((x) => `<div class="wn-v"><div class="row"><span class="pill info">v${esc(x.version)}</span><b class="grow">${esc(x.title || '')}</b>${x.released_at ? `<span class="small muted">${new Date(x.released_at).toLocaleDateString(LOCALE)}</span>` : ''}</div>${mdLite(x.notes)}</div>`).join('')}</div>
    <button class="btn grad block" data-close style="margin-top:12px">Top, verder</button>`);
  sh.el.classList.add('wide');
}

async function loadRefs() {
  [state.locations, state.manufacturers] = await Promise.all([api('/locations'), api('/manufacturers')]);
}

function logout(callServer = true) {
  if (callServer) api('/auth/logout', { method: 'POST' }).catch(() => {});
  localStorage.removeItem('fv_token');
  if (callServer) { localStorage.removeItem('sb_outbox'); if ('caches' in window) caches.delete(OFF_CACHE).catch(() => {}); }   // gedeeld toestel: niets achterlaten
  state.token = null; state.me = null; state.unread = 0; state.fstock = null;
  clearInterval(render._poll);
  render();
}

// ================================================================== openbare koppelpagina (uitnodigingslink)
async function viewKoppel(params) {
  $('#sidebar').innerHTML = '';
  $('#bottomnav').classList.add('hidden');
  $('#title').textContent = '';
  $('#topbar-actions').innerHTML = '';
  const code = params.get('c') || '';
  let info = { valid: false };
  try { info = await api(`/federation/v1/invite-check?c=${encodeURIComponent(code)}`); } catch (e) { info = { valid: false, error: e.message }; }
  const until = info.expires_at ? new Date(info.expires_at).toLocaleTimeString(LOCALE, { hour: '2-digit', minute: '2-digit' }) : '';
  $('#view').innerHTML = `
    <div class="card stack login" style="padding:22px">
      <div class="row" style="margin-bottom:6px"><img src="icons/icon.svg" alt="" style="width:52px;height:52px;border-radius:14px"><div><h1>Spool<span class="mates">Bunker</span></h1><div class="small muted">Uitnodiging om te koppelen</div></div></div>
      ${info.valid ? `
        <div><b>${esc(info.name)}</b> wil zijn 3D-printvoorraad met je delen. Deze uitnodiging is geldig tot <b>${until}</b>.</div>
        <form class="stack" id="kf">
          <label class="field"><span>Adres van jouw eigen SpoolBunker</span><input type="text" name="home" required placeholder="https://spoolbunker.jouwdomein.nl" value="${esc(localStorage.getItem('sm_home') || '')}"></label>
          <button class="btn grad block" style="min-height:48px">${icon('link')} Openen in mijn SpoolBunker</button>
        </form>
        <div class="small muted">Je gaat naar je eigen app. Log daar in als beheerder en bevestig de koppeling. Lukt dat niet? Kies daar dan <i>Vrienden → Vriend koppelen</i> en vul dit in: adres <span class="code">${esc(info.url)}</span> en code <span class="code">${esc(code)}</span>.</div>`
      : `<div class="warn-t"><b>Deze uitnodiging is verlopen of al gebruikt.</b></div><div class="small muted">Een uitnodiging is één uur geldig en werkt maar één keer. Vraag ${esc(info.name || 'je vriend')} om een nieuwe link.</div>`}
    </div>`;
  $('#kf')?.addEventListener('submit', (e) => {
    e.preventDefault();
    let home = e.target.home.value.trim().replace(/\/+$/, '').replace(/\/#.*$/, '');
    if (!/^https?:\/\//.test(home)) home = `https://${home}`;
    localStorage.setItem('sm_home', home);
    location.href = `${home}/#/vrienden?koppel=${encodeURIComponent(info.url)}&code=${encodeURIComponent(code)}&naam=${encodeURIComponent(info.name)}`;
  });
}

// ================================================================== login
// taalkeuze (Nederlands, Engels, Duits, Pools)
const langSelect = (id) => `<select id="${id}" aria-label="Taal / Language">${Object.entries(LANGS).map(([k, v]) => `<option value="${k}" ${k === LANG ? 'selected' : ''}>${v}</option>`).join('')}</select>`;
function bindLangSelect(sel, save) {
  sel?.addEventListener('change', async () => {
    setLang(sel.value);
    if (save && state.me?.id) await api('/auth/me/view', { method: 'PUT', body: { key: 'lang', value: sel.value } }).catch(() => {});
    location.reload();
  });
}

function viewLogin() {
  $('#sidebar').innerHTML = '';
  $('#bottomnav').classList.add('hidden');
  $('#title').textContent = '';
  $('#topbar-actions').innerHTML = '';
  $('#view').innerHTML = `
    <form class="card stack login" id="login" style="padding:22px">
      <div class="row" style="margin-bottom:6px"><img src="icons/icon.svg" alt="" style="width:52px;height:52px;border-radius:14px"><div><h1>Spool<span class="mates">Bunker</span></h1><div class="small muted">Log in om verder te gaan</div></div></div>
      <label class="field"><span>Gebruikersnaam</span><input type="text" name="username" autocomplete="username" required autofocus></label>
      <label class="field"><span>Wachtwoord</span><input type="password" name="password" autocomplete="current-password" required></label>
      <button class="btn grad block" style="min-height:48px">Inloggen</button>
      ${langSelect('loginlang')}
    </form>`;
  bindLangSelect($('#loginlang'), false);
  $('#login').addEventListener('submit', async (e) => {
    e.preventDefault();
    let r = await run(() => api('/auth/login', { body: formData(e.target) }));
    if (r.need_2fa) {
      r = await askTwoFactor(r.ticket);
      if (!r) return;
    }
    state.token = r.token;
    localStorage.setItem('fv_token', r.token);
    state.me = null;
    if (!location.hash) location.hash = '#/';
    render();
  });
}

function askTwoFactor(ticket) {
  return new Promise((resolve) => {
    const sh = sheet(`${head('Code invullen', 'Open je authenticator-app en vul de code van 6 cijfers in')}
      <form class="stack" id="tf">
        <input type="text" name="code" inputmode="numeric" autocomplete="one-time-code" placeholder="123456" required
          style="font-size:28px;letter-spacing:8px;text-align:center" maxlength="14" autofocus>
        <button class="btn grad block" style="min-height:48px">Inloggen</button>
        <div class="small muted">Telefoon kwijt? Vul een van je herstelcodes in (bijv. a1b2-c3d4-e5f6).</div>
      </form>`);
    $('#tf', sh.body).onsubmit = async (e) => {
      e.preventDefault();
      try {
        const r = await api('/auth/login/2fa', { body: { ticket, code: e.target.code.value } });
        if (r.used_recovery) toast('Ingelogd met een herstelcode. Maak nieuwe codes bij Instellingen > Account.');
        sh.close(); resolve(r);
      } catch (err) { toast(err.message, true); e.target.code.select(); }
    };
    sh.el.addEventListener('click', (e) => { if (e.target === sh.el || e.target.closest('[data-close]')) resolve(null); });
  });
}

// ================================================================== barcodescanner (Bluetooth/USB)
// Een losse scanner (bv. Datalogic) werkt als toetsenbord: hij "typt" de code heel snel en drukt op Enter.
// Zo'n snelle reeks herkennen we overal in de app. De code gaat naar het scanvenster dat openstaat, anders naar de
// pagina (bv. Rol toevoegen), anders openen we wat het is (rol, artikel of doos).
let scanRoute = null;   // open scanvenster
let pageScan = null;    // pagina die zelf scans afhandelt
const hwScanner = () => { try { return localStorage.getItem('sb_hw_scanner') === '1'; } catch { return false; } };
const setHwScanner = (on) => { try { localStorage.setItem('sb_hw_scanner', on ? '1' : '0'); } catch { /* */ } };
const isField = (el) => !!el && (el.isContentEditable || (/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) && !/^(checkbox|radio|button|submit|range|color|file)$/i.test(el.type || '')));
const WEDGE = { buf: '', last: 0, fast: 0, target: null, timer: null, val: '' };
function wedgeScan(code, target) {
  code = code.trim();
  if (code.length < 3) return false;
  const inSheet = target?.closest?.('[data-scanfield]');
  if (isField(target) && !inSheet && !target.hasAttribute('data-scan')) return false;   // gewoon in een veld getypt/gescand
  if (inSheet) target.value = WEDGE.val;   // wat de scanner in het invulveld zette weer weghalen
  else if (isField(target) && target.hasAttribute('data-scan')) { target.dispatchEvent(new Event('change', { bubbles: true })); return true; }
  if (!hwScanner()) setHwScanner(true);
  if (navigator.vibrate) navigator.vibrate(40);
  if (scanRoute) scanRoute(code);
  else if (pageScan) pageScan(code);
  else if (state.token && state.me) openCode(code);
  return true;
}
document.addEventListener('keydown', (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return;
  const now = performance.now();
  if (e.key === 'Enter' || e.key === 'Tab') {
    const burst = WEDGE.buf.length >= 3 && WEDGE.fast >= WEDGE.buf.length - 1 && now - WEDGE.last < 100;
    clearTimeout(WEDGE.timer);
    if (burst && wedgeScan(WEDGE.buf, WEDGE.target)) { e.preventDefault(); e.stopPropagation(); }
    WEDGE.buf = '';
    return;
  }
  if (e.key.length !== 1) return;
  if (now - WEDGE.last > 50) {   // nieuwe reeks
    WEDGE.buf = ''; WEDGE.fast = 0; WEDGE.target = e.target;
    WEDGE.val = isField(e.target) ? e.target.value : '';
  } else WEDGE.fast++;
  WEDGE.buf += e.key;
  WEDGE.last = now;
  clearTimeout(WEDGE.timer);
  // scanners zonder Enter erachter: na een korte stilte is de code compleet (alleen buiten invulvelden)
  if (!isField(WEDGE.target) || WEDGE.target.closest?.('[data-scanfield]')) {
    WEDGE.timer = setTimeout(() => {
      if (WEDGE.buf.length >= 6 && WEDGE.fast >= WEDGE.buf.length - 1) { const b = WEDGE.buf; WEDGE.buf = ''; wedgeScan(b, WEDGE.target); }
    }, 150);
  }
}, true);

// ================================================================== Bambu Lab-kleurcodes (10100 = PLA Basic Jade White)
let bambuTable = null;
async function bambuColor(text) {
  const codes = String(text || '').match(/(?<!\d)\d{5}(?!\d)/g);
  if (!codes) return null;
  if (!bambuTable) bambuTable = await api('/bambu-colors').catch(() => null);
  if (!bambuTable) return null;
  const c = codes.find((x) => bambuTable[x]);
  if (!c) return { code: codes[0], unknown: true };
  const t = bambuTable[c];
  const name = t[{ nl: 2, de: 3 }[LANG] || 1] || t[1];
  return { code: c, manufacturer: 'Bambu Lab', material: t[0], color_name: name, color_hex: t[4][0], color_hexes: t[4].length > 1 ? t[4] : [], color_mode: t[5], bambu_info_idx: t[6] };
}
// Kleurcodeveld: bij een bekende Bambu-code kleur, naam (en materiaal) meteen invullen
function bindBambuCode(input, apply, hintEl) {
  let seq = 0;
  const go = async () => {
    const n = ++seq;
    const v = input.value.trim();
    const b = v ? await bambuColor(v) : null;
    if (n !== seq) return;
    if (hintEl) {
      hintEl.innerHTML = !b ? '' : b.unknown ? `<span class="warn-t">Kleurcode ${esc(b.code)} is geen bekende Bambu Lab-code</span>`
        : `<span class="swatch" style="--c:${colorBg(b)};width:14px;height:14px;vertical-align:-2px"></span> Bambu Lab ${esc(b.material)} · <b>${esc(b.color_name)}</b> ingevuld`;
    }
    if (b && !b.unknown) apply(b);
  };
  input.addEventListener('input', () => { if (/\d{5}/.test(input.value)) go(); else if (hintEl) hintEl.innerHTML = ''; });
  input.addEventListener('change', go);
}

// ================================================================== scanner (barcode/QR via camera)
let scannerLib = null;
function loadScanner() {
  if (window.Html5Qrcode) return Promise.resolve();
  if (!scannerLib) scannerLib = new Promise((ok, fail) => { const s = document.createElement('script'); s.src = 'vendor/html5-qrcode.min.js'; s.onload = ok; s.onerror = () => fail(new Error('Scanner kon niet laden')); document.head.appendChild(s); });
  return scannerLib;
}
// opts.continuous: blijft scannen en roept onCode aan per code (onCode mag een tekst teruggeven als feedback)
async function scanSheet({ title = 'Scannen', hint = 'Richt de camera op de barcode of QR-code', continuous = false, onCode } = {}) {
  return new Promise(async (resolve) => {
    const sh = sheet(`${head(title, hint)}
      <div id="reader" class="reader"></div>
      <div id="hwready" class="card hwready hidden">${icon('scan')}<div class="grow"><b>Klaar om te scannen</b><div class="small muted">Scan met je barcodescanner. Hij hoeft niet in een veld te staan.</div></div></div>
      <div class="row small" style="margin-top:6px"><a href="#" id="hwtoggle"></a></div>
      <div id="scanmsg" class="small muted" style="min-height:20px;margin-top:8px"></div>
      <form class="row" id="manual" style="margin-top:8px" data-scanfield><input type="text" name="code" class="grow" placeholder="of typ de code" autocomplete="off"><button class="btn">OK</button></form>`);
    let cam = null, last = '', lastAt = 0, done = false;
    const stop = async () => { try { if (cam?.isScanning) await cam.stop(); cam?.clear(); } catch { /* ok */ } };
    const finish = async (v) => { if (done) return; done = true; await stop(); sh.close(); resolve(v); };
    const handle = async (code, hw = false) => {
      const now = Date.now();
      if (!hw && code === last && now - lastAt < 2500) return;   // camera ziet dezelfde code vaak meerdere keren
      last = code; lastAt = now;
      if (navigator.vibrate) navigator.vibrate(60);
      if (!continuous) return finish(code);
      const msg = await onCode(code);
      if (msg) $('#scanmsg', sh.body).innerHTML = msg;
    };
    const prevRoute = scanRoute;
    const hwHandle = (code) => handle(code, true);
    scanRoute = hwHandle;   // een losse barcodescanner komt hier binnen
    const unroute = () => { if (scanRoute === hwHandle) scanRoute = prevRoute; };
    sh.el.addEventListener('click', (e) => { if (e.target === sh.el || e.target.closest('[data-close]')) { unroute(); stop(); if (!done) { done = true; resolve(null); } } });
    sh.el.addEventListener('sheetclose', () => { unroute(); stop(); if (!done) { done = true; resolve(null); } });
    $('#manual', sh.body).onsubmit = (e) => { e.preventDefault(); const v = e.target.code.value.trim(); if (v) { e.target.code.value = ''; handle(v); } };
    const camStart = async () => {
      $('#hwready', sh.body).classList.add('hidden');
      $('#reader', sh.body).classList.remove('hidden');
      $('#hwtoggle', sh.body).textContent = 'Ik gebruik een barcodescanner (camera uit)';
      try {
        await loadScanner();
        if (done) return;
        cam = new window.Html5Qrcode('reader', { verbose: false });
        await cam.start({ facingMode: 'environment' }, { fps: 10, qrbox: (w, h) => ({ width: Math.min(w, 320) * 0.9, height: Math.min(h, 220) * 0.8 }) }, handle, () => {});
      } catch (e) {
        $('#reader', sh.body).innerHTML = `<div class="card empty small">Camera niet beschikbaar (${esc(e?.message || e)}). Op de telefoon werkt de camera alleen via https. Scan met een barcodescanner of typ de code hieronder.</div>`;
      }
    };
    const hwMode = async () => {
      await stop();
      cam = null;
      $('#reader', sh.body).classList.add('hidden');
      $('#hwready', sh.body).classList.remove('hidden');
      $('#hwtoggle', sh.body).textContent = 'Camera gebruiken';
    };
    $('#hwtoggle', sh.body).onclick = (e) => {
      e.preventDefault();
      const toHw = !$('#reader', sh.body).classList.contains('hidden');
      setHwScanner(toHw);
      if (toHw) hwMode(); else camStart();
    };
    if (hwScanner()) hwMode(); else camStart();
  });
}
// één code scannen en openen wat het is
async function scanAndOpen() {
  const code = await scanSheet({ title: 'Scan label of doos' });
  if (code) openCode(code);
}
async function openCode(code) {
  const r = await run(() => api(`/barcode/${encodeURIComponent(code)}`));
  if (r.type === 'spool') return openSpool(r.spool_id, () => render());
  if (r.type === 'item') return openItem(r.item_id, () => render());
  if (r.type === 'filament') { location.hash = `#/toevoegen?f=${r.filament_id}&code=${encodeURIComponent(code)}`; return; }
  if (r.type === 'suggestion' && can('editor')) { location.hash = `#/toevoegen?code=${encodeURIComponent(code)}`; return; }
  if (can('editor') && window.confirm(`Code ${code} is nog onbekend. Nieuwe rol toevoegen en deze barcode koppelen?`)) location.hash = `#/toevoegen?code=${encodeURIComponent(code)}`;
}

// ================================================================== labels printen
async function printLabels(sel) {
  const { printers } = await api('/label-printers');
  const p = printers.find((x) => x.is_default) || printers[0];
  if (!p) { toast('Voeg eerst een labelprinter toe bij Instellingen > Labels', true); return; }
  if (p.driver !== 'browser') return run(() => api('/labels/print', { body: { printer_id: p.id, ...sel } }), (r) => `${r.printed} label(s) geprint op ${p.name}`);
  // printvenster: één afbeelding per label op het ingestelde formaat
  const ids = [...(sel.spool_ids || []).map((i) => ['spool_ids', i]), ...(sel.item_ids || []).map((i) => ['item_ids', i]), ...(sel.location_ids || []).map((i) => ['location_ids', i])];
  const imgs = [];
  for (const [k, id] of ids) {
    const res = await fetch('api/labels/preview', { method: 'POST', headers: { 'Content-Type': 'application/json', ...(state.token && !INGRESS ? { Authorization: `Bearer ${state.token}` } : {}) }, body: JSON.stringify({ printer_id: p.id, [k]: [id] }) });
    if (res.ok) imgs.push(URL.createObjectURL(await res.blob()));
  }
  const w = window.open('', '_blank');
  if (!w) { toast('Pop-up geblokkeerd: sta pop-ups toe om te printen', true); return; }
  w.document.write(`<!doctype html><title>Labels</title><style>@page{size:${p.width_mm}mm ${p.height_mm}mm;margin:0}body{margin:0}img{display:block;width:${p.width_mm}mm;height:${p.height_mm}mm;page-break-after:always}</style>${imgs.map((u) => `<img src="${u}">`).join('')}<script>window.onload=()=>{setTimeout(()=>{print()},300)}<\/script>`);
  w.document.close();
}

// ================================================================== bouwstenen
function spoolCard(s) {
  const f = s.filament;
  const badge = s.almost_empty ? '<span class="badge warn">bijna leeg</span>' : `<span class="badge ${s.status}">${s.status}</span>`;
  return `<div class="card spool" data-spool="${s.id}" style="--c:${colorBg(f, 'linear')}">
    ${spoolVis(f, s.remaining_pct, 50)}
    <div class="grow">
      <div class="name">${esc(f.name)} <span class="muted" style="font-weight:500">· ${esc(f.material)}</span></div>
      <div class="small muted" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(f.manufacturer)} · #${s.id} · ${esc(s.location?.path || 'geen locatie')}</div>
      <div class="bar"><i style="width:${Math.max(2, Math.min(100, s.remaining_pct))}%"></i></div>
    </div>
    <div class="grams num">${g(s.remaining_weight)}<div style="margin-top:3px">${badge}</div></div>
  </div>`;
}
function bindSpoolCards(root, onChange) {
  $$('[data-spool]', root).forEach((el) => el.addEventListener('click', () => openSpool(Number(el.dataset.spool), onChange)));
}
function locationOptions(selected, { none = 'Geen locatie', storageOnly = false } = {}) {
  const ls = state.locations.filter((l) => !storageOnly || !['ams', 'printer'].includes(l.kind));
  const opt = (l, label) => `<option value="${l.id}" ${Number(selected) === l.id ? 'selected' : ''}>${esc(label)}</option>`;
  return `<option value="">${none}</option>` + ls.filter((l) => !l.parent_id).map((m) => {
    const kids = ls.filter((c) => c.parent_id === m.id);
    const who = m.owner ? ` (${m.owner})` : '';
    return kids.length ? `<optgroup label="${esc(m.name + who)}">${opt(m, `${m.name} (algemeen)`)}${kids.map((k) => opt(k, k.name)).join('')}</optgroup>` : opt(m, m.name + who);
  }).join('');
}

// JS-versie van de prijsberekening (zelfde formule als de server) voor live weergave
function priceCalc({ price, incl = true, vat = 21, qty = 1, shipping = 0, discPct = 0, discTotal = 0, netG = 1000 }) {
  if (price === null || price === undefined || Number.isNaN(price)) return null;
  const f = 1 + (vat || 0) / 100;
  const ex = (v) => (incl ? (v || 0) / f : (v || 0));
  const q = Math.max(1, qty || 1);
  const list = ex(price);
  const disc = list * (discPct || 0) / 100 + ex(discTotal) / q;
  const ship = ex(shipping) / q;
  const pe = Math.max(0, list - disc + ship);
  const kg = (netG || 1000) / 1000;
  return { list, disc, ship, pe, pi: pe * f, kgE: pe / kg, kgI: pe * f / kg, totalI: pe * f * q, totalE: pe * q };
}

// ================================================================== overzicht
// ================================================================== overzicht (per gebruiker aan te passen)
const DASH_TILES = [
  ['rollen', 'Totaal aantal rollen'], ['kg', 'Filament op voorraad (kg)'], ['waarde', 'Waarde van de voorraad'],
  ['minimum', 'Onder minimumvoorraad'], ['verbruik', 'Verbruik deze week'], ['printuren', 'Printuren deze week'],
];
const DASH_BLOCKS = [
  ['printers', 'Printers'], ['bijbestellen', 'Bijbestellen'], ['onderweg', 'Bestellingen onderweg'],
  ['bijna_leeg', 'Bijna lege rollen'], ['statistieken', 'Statistieken (afgelopen week)'], ['uitgeleend', 'Uitgeleend en geleend'],
  ['materiaal', 'Per materiaal'], ['recent', 'Laatst gebruikt'], ['voorspelling', 'Binnenkort op (voorspelling)'], ['droogbox', 'Droogboxen'],
];
const DASH_OFF = ['verbruik', 'printuren', 'onderweg', 'uitgeleend'];

// startgids voor nieuwe installaties: een paar stappen, die zichzelf afvinken
async function onboardingCard(s) {
  if (!can('editor') || !state.me?.id || state.me?.prefs?.onboarding_done) return '';
  await loadRefs();
  const steps = [
    { done: (state.locations || []).some((l) => !l.printer_id), t: 'Locaties aanmaken', d: 'Waar liggen je rollen? Bijv. kast, droogbox, AMS.', href: '#/locaties' },
    { done: (state.meta?.printer_count || 0) > 0, t: 'Printer koppelen', d: 'Live status, AMS-rollen en automatisch afboeken (Bambu Lab).', href: '#/instellingen?tab=printers', opt: 1 },
    { done: s.spools_total > 0, t: 'Eerste rol toevoegen', d: 'Scan de doos of kies het filament; daarna gaat het steeds sneller.', href: '#/toevoegen' },
    { done: 'Notification' in window && Notification.permission === 'granted', t: 'Pushmeldingen aanzetten', d: 'Bericht als iets bijna op is of een print klaar is.', href: '#', id: 'gdpush', opt: 1 },
    ...(featOn('vrienden') ? [{ done: false, t: 'Vrienden koppelen', d: 'Elkaars voorraad zien en filament lenen.', href: '#/vrienden', opt: 1, check: 'fr' }] : []),
  ];
  if (featOn('vrienden')) { try { steps[steps.length - 1].done = (await api('/friends')).friends.length > 0; } catch { /* */ } }
  const req = steps.filter((x) => !x.opt);
  if (req.every((x) => x.done) && steps.filter((x) => x.done).length >= steps.length - 1) return '';
  const n = steps.filter((x) => x.done).length;
  return `<div class="card guide" id="guide" style="margin-bottom:14px"><div class="row"><b class="grow">👋 Aan de slag met SpoolBunker</b><span class="small muted">${n} van ${steps.length}</span><button class="icon-btn sm" id="gdx" title="Verbergen">✕</button></div>
    <div class="bar" style="margin:10px 0 6px"><i style="width:${Math.round(100 * n / steps.length)}%"></i></div>
    <div class="list">${steps.map((x) => `<a class="item ${x.done ? '' : 'click'}" href="${x.done ? '#' : x.href}" ${x.id && !x.done ? `id="${x.id}"` : ''} style="${x.done ? 'opacity:.6;pointer-events:none' : ''}">
      <span class="gchk ${x.done ? 'on' : ''}">${x.done ? '✓' : ''}</span><div class="grow"><b>${x.t}</b>${x.opt ? ' <span class="muted small">(optioneel)</span>' : ''}<div class="small muted">${x.d}</div></div>${x.done ? '' : '<span class="muted">›</span>'}</a>`).join('')}</div></div>`;
}

function dashLayout() {
  let saved = state.me?.prefs?.dashboard;
  if (!saved) { try { saved = JSON.parse(localStorage.getItem('fv_dashboard') || 'null'); } catch { saved = null; } }
  const merge = (all, list = []) => {
    const out = list.filter((x) => all.some(([id]) => id === x.id));
    all.forEach(([id]) => { if (!out.some((x) => x.id === id)) out.push({ id, on: !DASH_OFF.includes(id) }); });
    return out;
  };
  return { tiles: merge(DASH_TILES, saved?.tiles), blocks: merge(DASH_BLOCKS, saved?.blocks) };
}
async function saveDashLayout(layout) {
  localStorage.setItem('fv_dashboard', JSON.stringify(layout));
  if (state.me?.id) {
    const prefs = await api('/auth/me/view', { method: 'PUT', body: { key: 'dashboard', value: layout } });
    state.me.prefs = prefs;
  }
}

function dashEditor(onDone) {
  const lay = dashLayout();
  const names = Object.fromEntries([...DASH_TILES, ...DASH_BLOCKS]);
  const sh = sheet('');
  const draw = () => {
    const sec = (key, title) => `<h2>${title}</h2><div class="card list pad0">${lay[key].map((x, i) => `
      <div class="item"><label class="row grow" style="gap:10px"><input type="checkbox" data-on="${key}|${i}" ${x.on ? 'checked' : ''} style="width:20px;height:20px"><span>${esc(names[x.id])}</span></label>
      <button class="icon-btn sm" data-mv="${key}|${i}|-1" ${i ? '' : 'disabled'} aria-label="Omhoog">↑</button><button class="icon-btn sm" data-mv="${key}|${i}|1" ${i < lay[key].length - 1 ? '' : 'disabled'} aria-label="Omlaag">↓</button></div>`).join('')}</div>`;
    sh.body.innerHTML = `${head('Overzicht aanpassen', 'Alleen voor jou, op al je apparaten')}${sec('tiles', 'Tegels bovenaan')}${sec('blocks', 'Blokken')}
      <div class="row" style="margin-top:14px"><button class="btn grow" id="dreset">Standaard</button><button class="btn grad grow" id="dsave">Opslaan</button></div>`;
    $$('[data-on]', sh.body).forEach((c) => (c.onchange = () => { const [k, i] = c.dataset.on.split('|'); lay[k][i].on = c.checked; }));
    $$('[data-mv]', sh.body).forEach((b) => (b.onclick = () => { const [k, i, d] = b.dataset.mv.split('|').map((v, j) => (j ? Number(v) : v)); const a = lay[k]; [a[i], a[i + d]] = [a[i + d], a[i]]; draw(); }));
    $('#dreset', sh.body).onclick = async () => { await saveDashLayout(null).catch(() => {}); localStorage.removeItem('fv_dashboard'); if (state.me?.prefs) delete state.me.prefs.dashboard; sh.close(); onDone(); };
    $('#dsave', sh.body).onclick = async () => { await run(() => saveDashLayout(lay), 'Overzicht opgeslagen'); sh.close(); onDone(); };
  };
  draw();
}

VIEWS[''] = async (view) => {
  const lay = dashLayout();
  const BLOCK_FEAT = { uitgeleend: 'uitlenen', onderweg: 'inkoop', minimum: 'inkoop', voorspelling: 'voorspelling', droogbox: 'droogbox', statistieken: 'statistieken' };
  const on = (id) => featOn(BLOCK_FEAT[id]) && [...lay.tiles, ...lay.blocks].some((x) => x.id === id && x.on);
  const need = (...ids) => ids.some(on);
  const [s, usage, printers, wk, shop, loans] = await Promise.all([
    api('/summary'),
    on('recent') ? api('/usage?limit=6') : [],
    need('printers', 'printuren') && state.meta?.printer_count !== 0 ? api('/printers').catch(() => []) : [],
    need('statistieken', 'verbruik', 'printuren') ? api('/stats?period=7d').catch(() => null) : null,
    on('onderweg') ? api('/orders').catch(() => []) : [],
    on('uitgeleend') ? api('/loans').catch(() => []) : [],
  ]);
  const [fc, boxes] = await Promise.all([
    on('voorspelling') ? api('/forecast').catch(() => null) : null,
    on('droogbox') ? api('/drybox').catch(() => []) : [],
  ]);
  const totalG = s.per_material.reduce((a, m) => a + m.grams, 0) || 1;
  const palette = ['#18800C', '#B2B2B2', '#e07a10', '#f5b301', '#e0352b', '#d946ef', '#6b6b6b', '#a16207'];
  const TILE = {
    rollen: () => `<a href="#/voorraad" class="card stat hero">${icon('spool')}<div class="v num">${s.spools_total}</div><div class="l">rollen · ${s.spools_new} nieuw, ${s.spools_open} open</div></a>`,
    kg: () => `<div class="card stat">${icon('weight')}<div class="v num">${nf(s.remaining_kg, 1)} kg</div><div class="l">filament op voorraad</div></div>`,
    waarde: () => `<div class="card stat">${icon('euro')}<div class="v num">${eur(s.value_incl)}</div><div class="l">waarde incl. BTW${s.avg_per_kg_incl ? ` · gem. ${eur(s.avg_per_kg_incl)}/kg` : ''}</div></div>`,
    minimum: () => `<a href="#/inkoop" class="card stat ${s.low_stock_count ? 'warn' : ''}">${icon('alert')}<div class="v num">${s.low_stock_count}</div><div class="l">onder minimumvoorraad</div></a>`,
    verbruik: () => (wk ? `<a href="#/statistieken?p=7d" class="card stat">${icon('chart')}<div class="v num">${wk.total_usage_g >= 1000 ? `${nf(wk.total_usage_g / 1000, 2)} kg` : `${nf(wk.total_usage_g)} g`}</div><div class="l">verbruikt deze week${wk.change_pct != null ? ` · ${wk.change_pct > 0 ? '+' : ''}${wk.change_pct}%` : ''}</div></a>` : ''),
    printuren: () => (wk && printers.length ? `<a href="#/printers" class="card stat">${icon('printer')}<div class="v num">${nf(wk.printer_totals.hours, 1)} u</div><div class="l">geprint deze week · ${wk.printer_totals.prints} prints</div></a>` : ''),
  };
  const tiles = lay.tiles.filter((t) => t.on).map((t) => TILE[t.id]()).join('');
  const BLOCK = {
    printers: () => (printers.length ? `<h2>Printers</h2><div class="grid wide">${printers.map(printerMini).join('')}</div>` : ''),
    bijbestellen: () => (s.low_stock.length || s.low_stock_items?.length ? `<h2>Bijbestellen <a class="small" href="#/inkoop" style="font-weight:500">bestellijst ›</a></h2><div class="card list">${s.low_stock.map((f) => `
      <a class="item click" href="#/filamenten?f=${f.id}"><span class="swatch" style="--c:${colorBg(f)};width:22px;height:22px"></span>
      <div class="grow"><b>${esc(f.name)}</b> <span class="muted">${esc(f.manufacturer)} ${esc(f.material)}</span></div>
      <span class="badge warn">${f.stock_count} / ${f.min_stock}</span></a>`).join('')}${(s.low_stock_items || []).map((i) => `
      <a class="item click" href="#/voorraad?cat=${i.category_id}&item=${i.id}">${itemThumb(i, 22)}
      <div class="grow"><b>${esc(i.name)}</b> <span class="muted">${esc(i.category?.path || '')}</span></div>
      <span class="badge warn">${nf(i.quantity)} / ${nf(i.min_stock)}</span></a>`).join('')}</div>` : ''),
    onderweg: () => { const o = shop.filter((x) => x.status === 'onderweg'); return o.length ? `<h2>Onderweg</h2><div class="card list">${o.map((x) => `<a class="item click" href="#/inkoop?tab=bestellingen&order=${x.id}"><span class="thumb" style="width:30px;height:30px">${icon('cart')}</span><div class="grow"><b>${esc(x.shop || 'Bestelling')} ${esc(x.reference || '')}</b><div class="progress" style="margin-top:6px"><i style="width:${x.units ? (100 * x.units_received) / x.units : 0}%"></i></div></div><span class="small muted">${x.units_received}/${x.units}</span></a>`).join('')}</div>` : ''; },
    bijna_leeg: () => (s.almost_empty.length ? `<h2>Bijna leeg</h2><div class="grid">${s.almost_empty.map(spoolCard).join('')}</div>` : ''),
    statistieken: () => (wk ? `<h2>Afgelopen week <a class="small" href="#/statistieken" style="font-weight:500">meer ›</a></h2><div class="card stack">
      <div class="row wrap small"><span class="grow"><b>${wk.total_usage_g >= 1000 ? `${nf(wk.total_usage_g / 1000, 2)} kg` : `${nf(wk.total_usage_g)} g`}</b> verbruikt${wk.change_pct != null ? ` (${wk.change_pct > 0 ? '+' : ''}${wk.change_pct}% t.o.v. week ervoor)` : ''}</span><span>${eur(wk.total_cost)} aan filament</span>${wk.printer_totals.prints ? `<span>${wk.printer_totals.prints} prints · ${nf(wk.printer_totals.hours, 1)} u</span>` : ''}</div>
      ${statBars(wk.buckets, wk.usage_g, (v) => (v >= 1000 ? `${nf(v / 1000, 1)}kg` : `${nf(v)}g`))}</div>` : ''),
    uitgeleend: () => (loans.length ? `<h2>Uitgeleend en geleend <a class="small" href="#/uitlenen" style="font-weight:500">alles ›</a></h2><div class="card list">${loans.slice(0, 6).map((l) => `<a class="item click" href="#/uitlenen"><span class="grow"><b>${esc(l.label)}</b><div class="small muted">${l.direction === 'out' ? 'bij' : 'van'} ${esc(l.person)}</div></span>${l.overdue ? '<span class="pill warn">te laat</span>' : ''}</a>`).join('')}</div>` : ''),
    materiaal: () => `<h2>Per materiaal</h2>
    <div class="card stack">
      ${s.per_material.length ? `<div class="mat-bar">${s.per_material.map((m, i) => `<i style="width:${(m.grams / totalG) * 100}%;background:${palette[i % palette.length]}"></i>`).join('')}</div>
      <div class="list" style="margin:0 -14px -14px">${s.per_material.map((m, i) => `<div class="item"><span class="swatch" style="--c:${palette[i % palette.length]}"></span><div class="grow">${esc(m.material)}</div><span class="muted small">${m.spools} rollen</span><b class="num" style="min-width:72px;text-align:right">${nf(m.grams / 1000, 2)} kg</b></div>`).join('')}</div>`
      : `<div class="empty">Nog geen rollen. ${can('editor') ? '<a href="#/toevoegen">Voeg je eerste rol toe</a>' : ''}</div>`}
    </div>`,
    voorspelling: () => {
      const items = (fc?.items || []).filter((x) => x.days_left != null && x.days_left <= Math.max(45, 2 * (fc.days || 14))).slice(0, 6);
      return items.length ? `<h2>Binnenkort op <a class="small" href="#/inkoop?tab=niveaus" style="font-weight:500">voorraadniveaus ›</a></h2><div class="card list">${items.map((x) => `
        <a class="item click" href="#/filamenten?f=${x.filament_id}"><span class="swatch" style="--c:${colorBg({ ...x, color_hexes: x.color_hexes })};width:22px;height:22px"></span>
        <div class="grow"><b>${esc(x.name)}</b> <span class="muted">${esc(x.manufacturer)} ${esc(x.material)}</span><div class="small muted">${nf(x.per_week_g)} g per week · nog ${g(x.remaining_g)} (${x.rolls} ${x.rolls === 1 ? 'rol' : 'rollen'})</div></div>
        <span class="badge ${x.days_left <= (fc.days || 14) ? 'warn' : ''}">${x.days_left < 1 ? 'op' : `±${Math.round(x.days_left)} d`}</span></a>`).join('')}</div>` : '';
    },
    droogbox: () => (boxes.length ? `<h2>Droogboxen <a class="small" href="#/locaties" style="font-weight:500">locaties ›</a></h2><div class="grid">${boxes.map((b) => `
      <div class="card row" style="${b.too_humid ? 'border-color:var(--warn)' : ''}">${icon('drop')}<div class="grow"><b>${esc(b.name)}</b><div class="small muted">${b.sensor_at ? `bijgewerkt ${ago(b.sensor_at)}` : 'nog geen meting'}</div></div>
      <div style="text-align:right"><div class="num" style="font-size:22px;font-weight:750;${b.too_humid ? 'color:var(--warn)' : ''}">${b.humidity != null ? `${nf(b.humidity, 0)}%` : '—'}</div><div class="small muted">${b.temperature != null ? `${nf(b.temperature, 1)}°C` : ''}${b.humidity_max ? ` · max ${nf(b.humidity_max, 0)}%` : ''}</div></div></div>`).join('')}</div>` : ''),
    recent: () => `<h2>Recent verbruik</h2>
    <div class="card list">${usage.map((u) => `<div class="item"><span class="swatch" style="--c:${colorBg(u.filament)}"></span>
      <div class="grow"><div>${esc(u.filament?.label || `Rol #${u.spool_id}`)}</div><div class="small muted">${ago(u.created_at)} · ${esc(u.source)}${u.actor ? ` · ${esc(u.actor)}` : ''}</div></div>
      <b class="num">${g(u.delta)}</b></div>`).join('') || '<div class="empty">Nog geen verbruik geregistreerd</div>'}</div>`,
  };
  const guide = await onboardingCard(s);
  const annDismissed = (() => { try { return JSON.parse(localStorage.getItem('sb_ann_hidden') || '[]'); } catch { return []; } })();
  const anns = (await api('/announcements').catch(() => [])).filter((a) => !annDismissed.includes(a.id));
  const annBanner = anns.map((a) => `<div class="card ann ann-${esc(a.level)}" style="margin-bottom:12px"><div class="row" style="align-items:flex-start">${icon(a.level === 'warn' ? 'alert' : a.level === 'update' ? 'refresh' : 'bell')}
    <div class="grow"><b>${esc(a.title)}</b>${a.text ? `<div class="small" style="white-space:pre-wrap;margin-top:2px">${esc(a.text)}</div>` : ''}${a.link ? `<a class="small" href="${esc(a.link)}" target="_blank" rel="noopener">Meer informatie ›</a>` : ''}</div>
    <button class="icon-btn sm" data-annx="${a.id}" aria-label="Sluiten">✕</button></div></div>`).join('');
  const lic = state.meta?.license;
  const licBanner = lic?.expiring ? `<a class="card row" href="#/instellingen?tab=licentie" style="margin-bottom:12px;border-color:var(--warn)">${icon('alert')}<span class="grow">${esc(lic.message || `Je licentie verloopt over ${lic.days_left} dag(en).`)}${lic.message ? '' : ' Verleng hem op tijd.'}</span><b>Verlengen ›</b></a>` : '';
  view.innerHTML = `${guide}${annBanner}${licBanner}${tiles ? `<div class="stats">${tiles}</div>` : ''}
    ${lay.blocks.filter((b) => b.on).map((b) => BLOCK[b.id]()).join('')}
    <div class="row" style="justify-content:center;margin-top:18px"><button class="btn sm ghost" id="dashedit">${icon('gear')} Overzicht aanpassen</button></div>`;
  $('#dashedit', view).onclick = () => dashEditor(() => VIEWS[''](view));
  $('#gdx', view)?.addEventListener('click', async () => { await api('/auth/me/view', { method: 'PUT', body: { key: 'onboarding_done', value: true } }); state.me.prefs = { ...(state.me.prefs || {}), onboarding_done: true }; $('#guide', view)?.remove(); });
  $('#gdpush', view)?.addEventListener('click', (e) => { e.preventDefault(); location.hash = '#/instellingen?tab=meldingen'; });
  $$('[data-annx]', view).forEach((b) => (b.onclick = () => { localStorage.setItem('sb_ann_hidden', JSON.stringify([...annDismissed, Number(b.dataset.annx)].slice(-100))); b.closest('.ann').remove(); }));
  bindSpoolCards(view, render);
  every(15000, () => parseHash().route === '' && VIEWS[''](view).catch(() => {}));
};

// gewichtsverloop van een rol (lijngrafiek) + prints waarin hij gebruikt is
function spoolTimeline(tl, s) {
  const pts = (tl.points || []).map((p) => ({ t: new Date(p.at).getTime(), w: p.weight }));
  if (pts.length < 2) pts.push({ t: Date.now(), w: s.remaining_weight });
  else pts.push({ t: Date.now(), w: pts[pts.length - 1].w });
  const W = 600, H = 150, P = 6;
  const t0 = pts[0].t, t1 = Math.max(pts[pts.length - 1].t, t0 + 3600e3), wmax = Math.max(...pts.map((p) => p.w), 1);
  const short = t1 - t0 < 2 * 864e5;   // korter dan 2 dagen: gelijk verdeeld, anders op tijd
  const xi = (i) => P + (i / Math.max(1, pts.length - 1)) * (W - 2 * P);
  const x = (t, i) => (short ? xi(i) : P + ((t - t0) / (t1 - t0)) * (W - 2 * P)), y = (w) => H - P - (w / wmax) * (H - 2 * P);
  let d = `M${x(pts[0].t, 0).toFixed(1)},${y(pts[0].w).toFixed(1)}`;
  for (let i = 1; i < pts.length; i++) d += ` H${x(pts[i].t, i).toFixed(1)} V${y(pts[i].w).toFixed(1)}`;
  const area = `${d} V${H - P} H${P} Z`;
  const days = Math.max(1, Math.round((t1 - t0) / 864e5));
  const prints = tl.prints || [];
  return `<svg viewBox="0 0 ${W} ${H}" class="tlsvg" preserveAspectRatio="none" style="width:100%;height:130px;display:block">
      <path d="${area}" fill="color-mix(in srgb, var(--accent) 14%, transparent)"/><path d="${d}" fill="none" stroke="var(--accent)" stroke-width="2.2" vector-effect="non-scaling-stroke"/></svg>
    <div class="row small muted" style="justify-content:space-between"><span>${fmtDate(new Date(t0).toISOString())}</span><span>${days} ${days === 1 ? 'dag' : 'dagen'}</span><span>nu · ${g(s.remaining_weight)}</span></div>
    ${prints.length ? `<div class="small" style="margin-top:10px"><b>${prints.length} ${prints.length === 1 ? 'print' : 'prints'}</b> · ${g(tl.used_in_prints_g)}${tl.cost_in_prints ? ` · ${eur(tl.cost_in_prints)} filament` : ''}</div>
      <div class="list small" style="margin:6px -14px -14px">${prints.slice(0, 8).map((p) => `<div class="item"><div class="grow" style="min-width:0"><span class="ell" style="display:block">${esc(p.file || 'Print')}</span><span class="muted">${esc(p.printer || '')} · ${fmtDate(p.started_at)} · ${durTxt(p.minutes)}</span></div><b class="num">${g(p.grams)}</b>${p.cost != null ? `<span class="muted" style="margin-left:8px">${eur(p.cost)}</span>` : ''}</div>`).join('')}</div>` : ''}`;
}

// staafdiagram dat met elke periode werkt (labels worden uitgedund bij veel staven)
function statBars(buckets, vals, fmt, opts = {}) {
  const max = Math.max(1, ...vals);
  const step = Math.ceil(buckets.length / (opts.maxLabels || (innerWidth < 600 ? 6 : 12)));
  return `<div class="bars ${buckets.length > 16 ? 'dense' : ''}">${vals.map((v, i) => `<div class="b" title="${esc(buckets[i].label)}: ${fmt(v)}">${buckets.length <= 16 ? `<em>${v ? fmt(v) : ''}</em>` : ''}<i style="height:${(100 * v) / max}%"></i><small>${i % step === 0 || i === vals.length - 1 ? esc(buckets[i].label) : ''}</small></div>`).join('')}</div>`;
}

function printerMini(p) {
  const l = p.live || {};
  const trays = p.units.flatMap((u) => u.trays);
  return `<a class="card stack" href="#/printers?p=${p.id}" style="color:inherit">
    <div class="printer-head"><div class="printer-icon">${icon('printer')}</div>
      <div class="grow"><b>${esc(p.name)}</b><div class="small muted"><span class="dot ${p.online ? 'on' : ''}"></span> ${p.online ? esc(l.state_nl || 'Online') : 'Offline'}${l.gcode_state === 'RUNNING' && l.progress != null ? ` · ${l.progress}%` : ''}</div></div></div>
    ${l.gcode_state === 'RUNNING' || l.gcode_state === 'PAUSE' ? `<div class="progress"><i style="width:${l.progress || 0}%"></i></div>${l.eta ? `<div class="small muted">${esc(l.file || '')} · klaar ${clockTime(l.eta, true)}</div>` : ''}` : ''}
    <div class="row" style="gap:6px;flex-wrap:wrap">${trays.map((t) => `<span title="${esc(t.label)}">${t.spool ? spoolVis(t.spool.filament, t.spool.remaining_pct, 30) : spoolSvg(t.color_hex, t.remain ?? 100, 30, { empty: t.empty, dashed: t.empty })}</span>`).join('') || '<span class="small muted">Nog geen AMS-gegevens</span>'}</div>
  </a>`;
}

// ================================================================== voorraad
// ================================================================== voorraad: categorieën
async function loadCats() {
  const r = await api('/categories');
  state.cats = r.tree;
  state.printerModels = r.printer_models;
  return r.tree;
}
const SPOOL_PARAMS = ['spool', 'status', 'loc', 'filament', 'material'];
const crumbs = (top, sub) => `<div class="crumbs"><a href="#/voorraad">Voorraad</a> › ${top ? `<a href="#/voorraad?cat=${top.id}">${esc(top.name)}</a>` : ''}${sub ? ` › ${esc(sub.name)}` : ''}</div>`;
const catCount = (c) => (c.kind === 'filament' ? `${c.count} ${c.count === 1 ? 'rol' : 'rollen'} · ${nf((c.weight_g || 0) / 1000, 1)} kg` : `${c.count} ${c.count === 1 ? 'artikel' : 'artikelen'}`);

VIEWS.voorraad = async (view, params) => {
  await loadRefs();
  const tree = await loadCats();
  drawNav('voorraad', params);
  const catId = Number(params.get('cat')) || null;
  const fil = tree.find((c) => c.kind === 'filament');
  if (!catId && SPOOL_PARAMS.some((k) => params.has(k))) return viewSpools(view, params, fil);
  const top = catId && (tree.find((c) => c.id === catId) || tree.find((c) => c.children.some((x) => x.id === catId)));
  if (!top) return viewCategories(view, tree);
  const sub = top.id === catId ? null : catId;
  if (top.kind === 'filament') return viewSpools(view, params, top, sub);
  return viewItems(view, params, top, sub);
};

function viewCategories(view, tree) {
  const tops = tree.filter((c) => !c.hidden);
  view.innerHTML = `
    <div class="stack">
      <input type="search" id="gq" placeholder="Zoek in alle voorraad: kleur, naam, artikelcode, printer…">
      <div id="gres" class="stack hidden"></div>
      <div class="cats" id="cats">${tops.map((c) => `
        <a class="card cat" href="#/voorraad?cat=${c.id}">
          <div class="cat-ic">${catIcon(c.icon)}</div>
          <div class="grow" style="min-width:0"><div class="row"><b class="grow">${esc(c.name)}</b>${c.low ? `<span class="badge warn">${c.low} bijbestellen</span>` : ''}</div>
            <div class="small muted">${catCount(c)}</div>
            ${c.children.filter((x) => !x.hidden).length ? `<div class="subs">${c.children.filter((x) => !x.hidden).map((x) => `<span>${esc(x.name)}${x.count ? ` ${x.count}` : ''}</span>`).join('')}</div>` : ''}
          </div></a>`).join('')}</div>
      <div class="row wrap"><a class="btn sm" href="#/telronde">${icon('clipboard')} Telronde</a><a class="btn sm" href="#/kleur">${icon('drop2')} Kleur zoeken</a><a class="btn sm" href="#/uitlenen">${icon('hand')} Uitlenen</a><a class="btn sm" href="#/inkoop">${icon('cart')} Bestellijst</a></div>
      ${can('editor') ? `<a class="row small muted" style="gap:6px" href="#/instellingen?tab=categorieen&back=${encodeURIComponent(location.hash || '#/voorraad')}">${icon('gear')}<span>Categorieën aanpassen</span></a>` : ''}
    </div>`;
  let t;
  $('#gq').addEventListener('input', (e) => {
    clearTimeout(t);
    const q = e.target.value.trim();
    t = setTimeout(async () => {
      $('#cats').classList.toggle('hidden', !!q);
      $('#gres').classList.toggle('hidden', !q);
      if (!q) return;
      const [spools, items] = await Promise.all([api(`/spools?q=${encodeURIComponent(q)}`), api(`/items?q=${encodeURIComponent(q)}`)]);
      $('#gres').innerHTML = (spools.length ? `<h2>Rollen (${spools.length})</h2><div class="grid" id="gs">${spools.slice(0, 24).map(spoolCard).join('')}</div>` : '')
        + (items.length ? `<h2>Artikelen (${items.length})</h2><div class="card list pad0" id="gi">${items.map((i) => itemRow(i, true)).join('')}</div>` : '')
        || '<div class="card empty">Niets gevonden</div>';
      bindSpoolCards($('#gres'), () => $('#gq').dispatchEvent(new Event('input')));
      bindItemRows($('#gres'), () => $('#gq').dispatchEvent(new Event('input')));
    }, 250);
  });
}

// ================================================================== artikelen
const qtyTxt = (i) => `${nf(i.quantity, i.quantity % 1 ? 1 : 0)} ${esc(i.unit || 'st')}`;
function itemThumb(i, size = 44) {
  return i.image_url
    ? `<span class="fimg" style="width:${size}px;height:${size}px"><img src="${esc(i.image_url)}" alt="" loading="lazy"></span>`
    : `<span class="thumb" style="width:${size}px;height:${size}px">${catIcon(i.category?.icon)}</span>`;
}
function itemRow(i, showCat = false) {
  const ed = can('editor');
  const meta = [i.article_number ? `<span class="code" style="padding:1px 5px">${esc(i.article_number)}</span>` : '',
    showCat ? esc(i.category?.path || '') : '', esc(i.location || ''), esc((i.printers || []).join(', '))].filter(Boolean).join(' · ');
  return `<div class="item click" data-item="${i.id}">${itemThumb(i)}
    <div class="grow" style="min-width:0"><b>${esc(i.name)}</b><div class="small muted ell">${meta || '&nbsp;'}</div></div>
    <div class="qty">${ed ? '<button class="icon-btn sm" data-dec aria-label="Eén eraf">−</button>' : ''}<span class="badge ${i.below_min ? 'warn' : 'ok'}">${qtyTxt(i)}</span>${ed ? '<button class="icon-btn sm" data-inc aria-label="Eén erbij">+</button>' : ''}</div></div>`;
}
function bindItemRows(root, onChange) {
  $$('[data-item]', root).forEach((el) => el.addEventListener('click', async (e) => {
    const id = Number(el.dataset.item);
    const d = e.target.closest('[data-dec]') ? -1 : e.target.closest('[data-inc]') ? 1 : 0;
    if (d) {
      e.stopPropagation();
      const i = await run(() => api(`/items/${id}/adjust`, { body: { delta: d } }));
      toast(`${i.name}: ${qtyTxt(i)}`);
      return onChange();
    }
    openItem(id, onChange);
  }));
}

async function viewItems(view, params, top, sub) {
  const subs = top.children.filter((c) => !c.hidden);
  const f = { q: '', low: false, cat: sub || top.id };
  view.innerHTML = `
    <div class="stack">
      ${crumbs(top)}
      <div class="row"><input type="search" id="iq" class="grow" placeholder="Zoek naam, artikelcode, printer, locatie…">
        <button class="btn" id="low">${icon('alert')}<span class="hide-sm"> Bijbestellen</span></button>
        ${can('editor') ? `<button class="btn grad" id="add">${icon('plus')}<span class="hide-sm"> Artikel</span></button>` : ''}</div>
      ${subs.length ? '<div class="chips scroll" id="subs"></div>' : ''}
      <div class="small muted" id="count"></div>
      <div class="card list pad0" id="ilist"></div>
    </div>`;
  const drawSubs = () => subs.length && ($('#subs').innerHTML = [{ id: top.id, name: 'Alle', count: top.count }, ...subs].map((c) =>
    `<button class="chip ${f.cat === c.id ? 'on' : ''}" data-c="${c.id}">${esc(c.name)} <span class="muted">${c.count}</span></button>`).join(''));
  drawSubs();
  const load = async () => {
    const qs = new URLSearchParams({ category_id: f.cat });
    if (f.q) qs.set('q', f.q);
    if (f.low) qs.set('low', 'true');
    const list = await api(`/items?${qs}`);
    $('#count').textContent = `${list.length} ${list.length === 1 ? 'artikel' : 'artikelen'}${list.some((i) => i.below_min) ? ` · ${list.filter((i) => i.below_min).length} onder minimum` : ''}`;
    $('#ilist').innerHTML = list.map((i) => itemRow(i, f.cat === top.id && subs.length)).join('')
      || `<div class="empty">${f.low ? 'Niets bij te bestellen 🎉' : 'Nog geen artikelen'}${can('editor') && !f.low ? ' · klik op <b>+ Artikel</b>' : ''}</div>`;
    bindItemRows($('#ilist'), load);
  };
  let t;
  $('#iq').addEventListener('input', (e) => { f.q = e.target.value.trim(); clearTimeout(t); t = setTimeout(load, 250); });
  $('#low').onclick = () => { f.low = !f.low; $('#low').classList.toggle('primary', f.low); load(); };
  $('#subs')?.addEventListener('click', (e) => { const b = e.target.closest('[data-c]'); if (!b) return; f.cat = Number(b.dataset.c); drawSubs(); load(); });
  $('#add')?.addEventListener('click', () => editItem(null, f.cat, load));
  await load();
  if (params.get('item')) openItem(Number(params.get('item')), load);
}

function catById(id) {
  for (const t of state.cats || []) {
    if (t.id === id) return { top: t, cat: t };
    const c = t.children.find((x) => x.id === id);
    if (c) return { top: t, cat: c };
  }
  return {};
}
const fieldsFor = (cid) => { const { top, cat } = catById(cid); return [...(top?.fields || []), ...(cat && cat !== top ? cat.fields || [] : [])]; };
const fieldVal = (fd, v) => (fd.type === 'bool' ? (v ? 'ja' : 'nee') : `${esc(v)}${fd.unit ? ` ${esc(fd.unit)}` : ''}`);

async function openItem(id, onChange = () => {}) {
  if (!state.cats) await loadCats();
  const i = await api(`/items/${id}`);
  const ed = can('editor');
  const fields = fieldsFor(i.category_id).filter((fd) => i.extra[fd.key] !== undefined && i.extra[fd.key] !== null && i.extra[fd.key] !== '');
  const sh = sheet(`${head(esc(i.name), esc(i.category?.path || ''), itemThumb(i, 46))}
    <div class="card stack" style="align-items:center;text-align:center">
      <div class="big num ${i.below_min ? 'warn-t' : ''}">${qtyTxt(i)}</div>
      ${i.min_stock ? `<div class="small muted">minimum ${nf(i.min_stock)} ${esc(i.unit)}${i.below_min ? ' · <b class="warn-t">bijbestellen</b>' : ''}</div>` : ''}
      ${ed ? `<div class="row" style="justify-content:center">
        <button class="btn" data-d="-1">− 1</button><input type="number" id="dq" step="any" placeholder="aantal" style="width:90px;text-align:center"><button class="btn" data-d="1">+ 1</button></div>
        <div class="row" style="justify-content:center"><button class="btn sm" id="dsub">Afboeken</button><button class="btn sm primary" id="dadd">Bijboeken</button></div>` : ''}
    </div>
    <div class="card list pad0" style="margin-top:12px">
      ${i.article_number ? `<div class="item"><span class="grow muted">Artikelcode</span><span class="code" style="padding:2px 6px">${esc(i.article_number)}</span></div>` : ''}
      ${i.location ? `<div class="item"><span class="grow muted">Locatie</span>${esc(i.location)}</div>` : ''}
      ${i.printers?.length ? `<div class="item"><span class="grow muted">Geschikt voor</span>${esc(i.printers.join(', '))}</div>` : ''}
      ${fields.map((fd) => `<div class="item"><span class="grow muted">${esc(fd.label)}</span>${fieldVal(fd, i.extra[fd.key])}</div>`).join('')}
      ${i.price_excl != null ? `<div class="item"><span class="grow muted">Prijs</span>${eur(i.price_incl)} <span class="small muted">&nbsp;(${eur(i.price_excl)} excl.)</span></div>` : ''}
      ${i.supplier ? `<div class="item"><span class="grow muted">Leverancier</span>${esc(i.supplier)}</div>` : ''}
      ${i.notes ? `<div class="item"><span class="grow muted">Notitie</span>${esc(i.notes)}</div>` : ''}
    </div>
    ${i.history.length ? `<h2>Geschiedenis</h2><div class="card list pad0">${i.history.map((h) => `<div class="item small"><span class="badge ${h.delta < 0 ? 'leeg' : 'ok'}">${h.delta > 0 ? '+' : ''}${nf(h.delta, h.delta % 1 ? 1 : 0)}</span><span class="grow">${esc(h.note || '')} <span class="muted">${esc(h.by || '')}</span></span><span class="muted">${ago(h.time)}</span></div>`).join('')}</div>` : ''}
    ${ed ? `<div class="row" style="margin-top:14px"><button class="btn grow" id="iedit">Bewerken</button><button class="btn danger" id="idel">Verwijderen</button></div>` : ''}`);
  const reopen = () => { sh.close(); onChange(); openItem(id, onChange); };
  const adj = async (delta) => { if (!delta) return; await run(() => api(`/items/${id}/adjust`, { body: { delta } })); reopen(); };
  $$('[data-d]', sh.body).forEach((b) => (b.onclick = () => adj(Number(b.dataset.d))));
  $('#dsub', sh.body)?.addEventListener('click', () => adj(-Math.abs(num($('#dq', sh.body).value) || 0)));
  $('#dadd', sh.body)?.addEventListener('click', () => adj(Math.abs(num($('#dq', sh.body).value) || 0)));
  $('#iedit', sh.body)?.addEventListener('click', () => { sh.close(); editItem(i, i.category_id, () => { onChange(); openItem(id, onChange); }); });
  $('#idel', sh.body)?.addEventListener('click', async () => {
    if (!(await confirmBox(`${i.name} verwijderen?`))) return;
    const r = await run(() => api(`/items/${id}`, { method: 'DELETE' })); undoToast(`${i.name} verwijderd`, r, onChange); sh.close(); onChange();
  });
}

function editItem(i, catId, done) {
  const isNew = !i;
  i = i || { category_id: catId, quantity: 0, unit: 'st', min_stock: 0, printers: [], extra: {}, vat_rate: state.meta.vat_rate ?? 21 };
  const itemCats = (state.cats || []).filter((t) => t.kind === 'items');
  const vat = i.vat_rate ?? state.meta.vat_rate ?? 21;
  const sh = sheet(`${head(isNew ? 'Nieuw artikel' : `${esc(i.name)} bewerken`)}
    <form class="stack" id="itf">
      <label class="field"><span>Categorie</span><select name="category_id" data-num>${itemCats.map((t) => `<optgroup label="${esc(t.name)}"><option value="${t.id}">${esc(t.name)} (algemeen)</option>${t.children.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join('')}</optgroup>`).join('')}</select></label>
      <label class="field"><span>Naam</span><input type="text" name="name" required value="${esc(i.name || '')}" placeholder="bv. Textured PEI plaat"></label>
      <div class="two">
        <label class="field"><span>Artikelcode</span><input type="text" name="article_number" value="${esc(i.article_number || '')}"></label>
        <label class="field"><span>Locatie</span><select name="location_id" data-num>${locationOptions(i.location_id)}</select></label>
      </div>
      <div class="three">
        <label class="field"><span>Aantal</span><input type="number" step="any" name="quantity" value="${i.quantity ?? 0}"></label>
        <label class="field"><span>Eenheid</span><input type="text" name="unit" value="${esc(i.unit || 'st')}" list="units"><datalist id="units"><option>st</option><option>set</option><option>m</option><option>g</option><option>ml</option></datalist></label>
        <label class="field"><span>Melding onder</span><input type="number" step="any" name="min_stock" value="${i.min_stock ?? 0}"></label>
      </div>
      <div class="field"><span>Geschikt voor printer</span><div class="chips" id="prn">${[...new Set([...(state.printerModels || []), ...(i.printers || [])])].map((m) => `<button type="button" class="chip ${(i.printers || []).includes(m) ? 'on' : ''}" data-p="${esc(m)}">${esc(m)}</button>`).join('')}</div></div>
      <div id="xf" class="stack"></div>
      <div class="three">
        <label class="field"><span>Prijs incl.</span><div class="input-eur"><input type="number" step="0.01" id="ipi" value="${i.price_excl != null ? (i.price_excl * (1 + vat / 100)).toFixed(2) : ''}"></div></label>
        <label class="field"><span>excl. BTW</span><div class="input-eur"><input type="number" step="0.0001" name="price_excl" id="ipe" value="${i.price_excl ?? ''}"></div></label>
        <label class="field"><span>BTW %</span><input type="number" step="0.1" name="vat_rate" value="${vat}"></label>
      </div>
      <label class="field"><span>Leverancier</span><input type="text" name="supplier" value="${esc(i.supplier || '')}"></label>
      <label class="field"><span>Notitie</span><textarea name="notes" rows="2">${esc(i.notes || '')}</textarea></label>
      ${isNew ? '' : `<div class="row wrap">${itemThumb(i, 56)}<label class="btn">Foto uploaden<input type="file" id="ifile" accept="image/*" hidden></label>${i.image_url ? '<button type="button" class="btn danger" id="iimgdel">Foto weg</button>' : ''}</div>`}
      <button class="btn grad block">${isNew ? 'Toevoegen' : 'Opslaan'}</button>
    </form>`);
  const form = $('#itf', sh.body);
  form.category_id.value = i.category_id;
  const drawFields = () => {
    const fds = fieldsFor(Number(form.category_id.value));
    $('#xf', sh.body).innerHTML = fds.length ? `<div class="two">${fds.map((fd) => {
      const v = i.extra?.[fd.key] ?? '';
      const lbl = `${esc(fd.label)}${fd.unit ? ` (${esc(fd.unit)})` : ''}`;
      if (fd.type === 'select') return `<label class="field"><span>${lbl}</span><select data-x="${fd.key}"><option value=""></option>${fd.options.map((o) => `<option ${String(v) === o ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select></label>`;
      if (fd.type === 'bool') return `<label class="field"><span>${lbl}</span><select data-x="${fd.key}" data-bool><option value=""></option><option value="1" ${v === true ? 'selected' : ''}>ja</option><option value="0" ${v === false ? 'selected' : ''}>nee</option></select></label>`;
      return `<label class="field"><span>${lbl}</span><input type="${fd.type === 'number' ? 'number' : 'text'}" step="any" data-x="${fd.key}" value="${esc(v)}"></label>`;
    }).join('')}</div>` : '';
  };
  drawFields();
  form.category_id.onchange = drawFields;
  $('#prn', sh.body).onclick = (e) => { const b = e.target.closest('[data-p]'); if (b) b.classList.toggle('on'); };
  $('#ipi', sh.body).oninput = (e) => { const v = num(e.target.value); const r = num(form.vat_rate.value) ?? 21; $('#ipe', sh.body).value = v == null ? '' : (v / (1 + r / 100)).toFixed(4); };
  $('#ipe', sh.body).oninput = (e) => { const v = num(e.target.value); const r = num(form.vat_rate.value) ?? 21; $('#ipi', sh.body).value = v == null ? '' : (v * (1 + r / 100)).toFixed(2); };
  $('#ifile', sh.body)?.addEventListener('change', async (e) => {
    const file = e.target.files[0]; if (!file) return;
    const fd = new FormData(); fd.append('file', file);
    await run(() => api(`/items/${i.id}/image`, { body: fd }), 'Foto opgeslagen'); sh.close(); done();
  });
  $('#iimgdel', sh.body)?.addEventListener('click', async () => { await run(() => api(`/items/${i.id}/image`, { method: 'DELETE' }), 'Foto verwijderd'); sh.close(); done(); });
  form.onsubmit = async (e) => {
    e.preventDefault();
    const d = formData(form);
    d.quantity = d.quantity ?? 0; d.min_stock = d.min_stock ?? 0; d.unit = d.unit || 'st';
    d.printers = $$('#prn .chip.on', sh.body).map((b) => b.dataset.p);
    d.extra = {};
    $$('[data-x]', sh.body).forEach((el) => {
      if (el.value === '') return;
      d.extra[el.dataset.x] = el.dataset.bool !== undefined ? el.value === '1' : el.type === 'number' ? num(el.value) : el.value;
    });
    await run(() => (isNew ? api('/items', { body: d }) : api(`/items/${i.id}`, { method: 'PUT', body: d })), isNew ? 'Toegevoegd' : 'Opgeslagen');
    sh.close(); done();
  };
}

// ================================================================== categorieën beheren
async function settingsCategories(el) {
  const tree = await loadCats();
  drawNav('instellingen');
  const ed = can('editor');
  el.innerHTML = `
    <div class="small muted" style="margin-bottom:10px">Twee niveaus: hoofdcategorie en subcategorie. Filament wordt automatisch ingedeeld op materiaal (PLA Basic en PLA Matte komen onder PLA). Pas de materialen per subcategorie aan om samen te voegen of te verplaatsen.</div>
    ${tree.map((t, ti) => `
      <div class="card list pad0" style="margin-bottom:12px">
        <div class="item"><span class="cat-ic sm">${catIcon(t.icon)}</span><div class="grow"><b>${esc(t.name)}</b>${t.hidden ? ' <span class="badge">verborgen</span>' : ''}<div class="small muted">${catCount(t)}${t.fields.length ? ` · ${t.fields.length} extra velden` : ''}</div></div>
          ${ed ? `<button class="icon-btn sm" data-up="${t.id}" ${ti ? '' : 'disabled'}>▲</button><button class="icon-btn sm" data-down="${t.id}" ${ti < tree.length - 1 ? '' : 'disabled'}>▼</button><button class="btn sm" data-edit="${t.id}">Bewerken</button>` : ''}</div>
        ${t.children.map((c, ci) => `<div class="item sub"><div class="grow">${esc(c.name)} <span class="muted small">${c.count}</span>${c.hidden ? ' <span class="badge">verborgen</span>' : ''}${c.kind === 'filament' ? `<div class="small muted">${esc(c.materials.join(', ') || '—')}</div>` : c.fields.length ? `<div class="small muted">+ ${c.fields.map((x) => esc(x.label)).join(', ')}</div>` : ''}</div>
          ${ed ? `<button class="icon-btn sm" data-up="${c.id}" ${ci ? '' : 'disabled'}>▲</button><button class="icon-btn sm" data-down="${c.id}" ${ci < t.children.length - 1 ? '' : 'disabled'}>▼</button><button class="btn sm" data-edit="${c.id}">Bewerken</button>` : ''}</div>`).join('')}
        ${ed ? `<div class="item sub"><button class="btn sm ghost" data-addsub="${t.id}">${icon('plus')} Subcategorie</button></div>` : ''}
      </div>`).join('')}
    ${ed ? `<button class="btn" id="addtop">${icon('plus')} Hoofdcategorie</button>` : ''}`;
  const reload = () => settingsCategories(el);
  const siblings = (id) => { const { top, cat } = catById(id); return cat === top ? tree : top.children; };
  const move = async (id, dir) => {
    const list = siblings(id).map((c) => c.id);
    const i = list.indexOf(id), j = i + dir;
    if (j < 0 || j >= list.length) return;
    [list[i], list[j]] = [list[j], list[i]];
    await run(() => api('/categories/reorder', { body: { ids: list } }));
    reload();
  };
  $$('[data-up]', el).forEach((b) => (b.onclick = () => move(Number(b.dataset.up), -1)));
  $$('[data-down]', el).forEach((b) => (b.onclick = () => move(Number(b.dataset.down), 1)));
  $$('[data-edit]', el).forEach((b) => (b.onclick = () => editCategory(catById(Number(b.dataset.edit)), reload)));
  $$('[data-addsub]', el).forEach((b) => (b.onclick = () => editCategory({ top: catById(Number(b.dataset.addsub)).top, cat: null }, reload)));
  $('#addtop', el)?.addEventListener('click', () => editCategory({ top: null, cat: null }, reload));
}

function editCategory({ top, cat }, done) {
  const isNew = !cat;
  const isTop = isNew ? !top : cat === top;
  const kind = isTop ? (cat?.kind || 'items') : top.kind;
  const c = cat || { name: '', icon: '', hidden: false, materials: [], fields: [], kind };
  const filSub = kind === 'filament' && !isTop;
  const targets = (state.cats || []).flatMap((t) => [t, ...t.children]).filter((x) => x.kind === kind && x.id !== c.id && (!isTop || x.parent_id !== c.id) && !(kind === 'filament' && !isTop && x.parent_id === null && false));
  let fields = JSON.parse(JSON.stringify(c.fields || []));
  const sh = sheet(`${head(isNew ? (isTop ? 'Nieuwe hoofdcategorie' : `Nieuwe subcategorie in ${esc(top.name)}`) : `${esc(c.name)} bewerken`)}
    <form class="stack" id="cf">
      <label class="field"><span>Naam</span><input type="text" name="name" required value="${esc(c.name)}"></label>
      <div class="field"><span>Icoon</span><input type="hidden" name="icon" value="${esc(c.icon || 'box')}">
        <div class="iconpick" id="ipick">${CAT_ICONS.map((n) => `<button type="button" data-ic="${n}" class="${(c.icon || 'box') === n ? 'on' : ''}" title="${n}">${icon(n)}</button>`).join('')}</div></div>
      <label class="switch"><div class="grow">Verbergen in het voorraadoverzicht</div><input type="checkbox" name="hidden" ${c.hidden ? 'checked' : ''}></label>
      ${filSub ? `<label class="field"><span>Materialen in deze subcategorie</span><textarea name="materials" rows="3" placeholder="PLA Basic, PLA Matte, PLA Silk+">${esc(c.materials.join(', '))}</textarea>
        <span class="hint">Komma-gescheiden. Een materiaal dat je hier toevoegt, verhuist vanzelf uit een andere subcategorie. Nieuwe materialen worden automatisch ingedeeld op het eerste woord.</span></label>` : ''}
      ${kind === 'items' ? `<div class="field"><span>Extra velden${isTop ? '' : ` (naast die van ${esc(top.name)})`}</span><div id="fl" class="stack"></div>
        <button type="button" class="btn sm ghost" id="fadd">${icon('plus')} Veld</button></div>` : ''}
      <button class="btn grad block">${isNew ? 'Aanmaken' : 'Opslaan'}</button>
      ${!isNew && !(kind === 'filament' && isTop) ? `<details class="section"><summary>Verwijderen${filSub ? ' / samenvoegen' : ''}</summary><div class="stack">
        <label class="field"><span>${filSub ? 'Filamenten verplaatsen naar' : 'Artikelen verplaatsen naar'}</span><select id="mto"><option value="">${filSub ? 'Filament (zonder subcategorie)' : '— niets verplaatsen —'}</option>${targets.map((x) => `<option value="${x.id}">${x.parent_id ? '&nbsp;&nbsp;' : ''}${esc(x.name)}</option>`).join('')}</select></label>
        <button type="button" class="btn danger" id="cdel">${filSub ? 'Samenvoegen / verwijderen' : 'Verwijderen'}</button></div></details>` : ''}
    </form>`);
  $('#ipick', sh.body).onclick = (e) => {
    const b = e.target.closest('[data-ic]'); if (!b) return;
    $$('#ipick button', sh.body).forEach((x) => x.classList.toggle('on', x === b));
    $('#cf', sh.body).icon.value = b.dataset.ic;
  };
  const drawFl = () => {
    const fl = $('#fl', sh.body); if (!fl) return;
    fl.innerHTML = fields.map((f, i) => `<div class="fieldrow" data-i="${i}">
      <input type="text" data-k="label" value="${esc(f.label || '')}" placeholder="Naam, bv. Diameter">
      <select data-k="type">${[['text', 'Tekst'], ['number', 'Getal'], ['select', 'Keuzelijst'], ['bool', 'Ja/nee']].map(([v, t]) => `<option value="${v}" ${f.type === v ? 'selected' : ''}>${t}</option>`).join('')}</select>
      <input type="text" data-k="unit" value="${esc(f.unit || '')}" placeholder="eenheid" style="width:70px">
      <button type="button" class="icon-btn sm" data-rm>✕</button>
      ${f.type === 'select' ? `<input type="text" data-k="options" value="${esc((f.options || []).join(', '))}" placeholder="Keuzes, komma-gescheiden" style="grid-column:1/-1">` : ''}</div>`).join('') || '<div class="small muted">Geen extra velden</div>';
  };
  drawFl();
  $('#fl', sh.body)?.addEventListener('input', (e) => {
    const row = e.target.closest('[data-i]'); if (!row) return;
    const f = fields[Number(row.dataset.i)], k = e.target.dataset.k;
    f[k] = k === 'options' ? e.target.value.split(',').map((x) => x.trim()).filter(Boolean) : e.target.value;
    if (k === 'type') drawFl();
  });
  $('#fl', sh.body)?.addEventListener('change', (e) => { if (e.target.dataset.k === 'type') { fields[Number(e.target.closest('[data-i]').dataset.i)].type = e.target.value; drawFl(); } });
  $('#fl', sh.body)?.addEventListener('click', (e) => { if (e.target.closest('[data-rm]')) { fields.splice(Number(e.target.closest('[data-i]').dataset.i), 1); drawFl(); } });
  $('#fadd', sh.body)?.addEventListener('click', () => { fields.push({ label: '', type: 'text' }); drawFl(); });
  $('#cf', sh.body).onsubmit = async (e) => {
    e.preventDefault();
    const form = e.target;
    const body = { name: form.name.value.trim(), icon: form.icon.value.trim(), hidden: form.hidden.checked };
    if (kind === 'items') body.fields = fields.filter((f) => (f.label || '').trim());
    if (filSub) body.materials = form.materials.value.split(',').map((x) => x.trim()).filter(Boolean);
    if (isNew && !isTop) body.parent_id = top.id;
    await run(() => (isNew ? api('/categories', { body }) : api(`/categories/${c.id}`, { method: 'PUT', body })), 'Opgeslagen');
    sh.close(); done();
  };
  $('#cdel', sh.body)?.addEventListener('click', async () => {
    const to = $('#mto', sh.body).value;
    if (!(await confirmBox(`${c.name} ${filSub && to ? 'samenvoegen' : 'verwijderen'}?`))) return;
    await run(() => api(`/categories/${c.id}${to ? `?move_to=${to}` : ''}`, { method: 'DELETE' }), 'Klaar');
    sh.close(); done();
  });
}

async function viewSpools(view, params, top, sub = null) {
  const f = {
    q: params.get('q') || '', status: params.get('status') || 'actief', material: params.get('material') || '',
    location_id: params.get('loc') || '', filament_id: params.get('filament') || '', sort: params.get('sort') || 'kleur',
    category_id: sub || '',
  };
  view.innerHTML = `
    <div class="stack">
      ${crumbs(top)}
      <div class="row"><input type="search" id="q" class="grow" placeholder="Zoek kleur, merk, materiaal, artikelcode of #nummer" value="${esc(f.q)}">
        <div class="seg" id="grp"><button data-g="1" title="Gelijke rollen samen">Samen</button><button data-g="0" title="Elke rol los">Per rol</button></div></div>
      <div class="chips scroll" id="mats"></div>
      <div class="three" id="filters">
        <select id="loc"><option value="">Alle locaties</option><option value="0">Zonder locatie</option>${state.locations.filter((l) => !l.parent_id).map((m) => [m, ...state.locations.filter((c) => c.parent_id === m.id)]).flat().map((l) => `<option value="${l.id}">${l.parent_id ? '— ' : ''}${esc(l.name)} (${l.parent_id ? l.spool_count : l.total_spools ?? l.spool_count})</option>`).join('')}</select>
        <select id="status"><option value="actief">Op voorraad</option><option value="nieuw">Nieuw</option><option value="open">Aangebroken</option><option value="leeg">Leeg</option><option value="archief">Archief</option><option value="alle">Alles</option></select>
        <select id="sort"><option value="kleur">Materiaal/kleur</option><option value="rest">Minste over</option><option value="recent">Recent gebruikt</option><option value="merk">Merk</option><option value="id">Nummer</option></select>
      </div>
      <div class="small muted" id="count"></div>
      <div class="grid" id="list"></div>
    </div>`;
  $('#loc').value = f.location_id; $('#status').value = f.status; $('#sort').value = f.sort;
  const subs = (top?.children || []).filter((c) => !c.hidden);
  const drawMats = () => ($('#mats').innerHTML = [{ id: '', name: 'Alle', count: top?.count }, ...subs].map((c) =>
    `<button class="chip ${String(f.category_id) === String(c.id) ? 'on' : ''}" data-m="${c.id}">${esc(c.name)}${c.count != null ? ` <span class="muted">${c.count}</span>` : ''}</button>`).join(''));
  drawMats();
  const load = async () => {
    const qs = new URLSearchParams();
    Object.entries(f).forEach(([k, v]) => v !== '' && qs.set(k, v));
    const list = await api(`/spools?${qs}`);
    const grouped = localStorage.getItem('fv_group') !== '0' && !/^#?\d+$/.test(f.q.trim());
    $$('#grp [data-g]').forEach((b) => b.classList.toggle('on', (b.dataset.g === '1') === grouped));
    const groups = groupSpools(list);
    $('#count').textContent = `${list.length} ${list.length === 1 ? 'rol' : 'rollen'}${grouped ? ` · ${groups.length} ${groups.length === 1 ? 'soort' : 'soorten'}` : ''} · ${nf(list.reduce((a, s) => a + s.remaining_weight, 0) / 1000, 2)} kg`;
    $('#list').innerHTML = (grouped ? groups.map(groupCard) : list.map(spoolCard)).join('') || `<div class="card empty">Geen rollen gevonden${can('editor') ? ' · <a href="#/toevoegen">rol toevoegen</a>' : ''}</div>`;
    bindSpoolCards($('#list'), load);
    $$('[data-group]', $('#list')).forEach((el) => el.addEventListener('click', () => openGroup(groups.find((g) => g.f.id === Number(el.dataset.group)), load)));
  };
  $('#grp').addEventListener('click', (e) => { const b = e.target.closest('[data-g]'); if (!b) return; localStorage.setItem('fv_group', b.dataset.g); load(); });
  let t;
  $('#q').addEventListener('input', (e) => { f.q = e.target.value; clearTimeout(t); t = setTimeout(load, 250); });
  $('#mats').addEventListener('click', (e) => { const b = e.target.closest('[data-m]'); if (!b) return; location.hash = `#/voorraad?cat=${b.dataset.m || top?.id || ''}`; });
  $('#loc').addEventListener('change', (e) => { f.location_id = e.target.value; load(); });
  $('#status').addEventListener('change', (e) => { f.status = e.target.value; load(); });
  $('#sort').addEventListener('change', (e) => { f.sort = e.target.value; load(); });
  await load();
  if (params.get('spool')) openSpool(Number(params.get('spool')), load);
}

// Oudste eerst: open rollen (minst over eerst), daarna nieuwe op aankoopdatum
function useFirstOrder(list) {
  const t = (s) => new Date(s.purchased_at || s.created_at || 0).getTime();
  return [...list].sort((a, b) => (a.status === 'open' ? 0 : 1) - (b.status === 'open' ? 0 : 1)
    || (a.status === 'open' ? a.remaining_weight - b.remaining_weight : t(a) - t(b)) || a.id - b.id);
}
// Gelijke rollen (zelfde filament) samen tonen
function groupSpools(list) {
  const map = new Map();
  for (const s of list) {
    if (!map.has(s.filament_id)) map.set(s.filament_id, { f: s.filament, spools: [] });
    map.get(s.filament_id).spools.push(s);
  }
  return [...map.values()];
}
// "2 refill · 1 met spoel": alleen als het onderscheid er iets toe doet
function kindSummary(spools) {
  const c = { refill: 0, herbruikbaar: 0, vast: 0 };
  spools.forEach((s) => { if (s.spool_kind) c[s.spool_kind] += 1; });
  const parts = [c.refill && `${c.refill} refill`, c.herbruikbaar && `${c.herbruikbaar} herbruikbare spoel`, c.vast && `${c.vast} vaste spoel`].filter(Boolean);
  return parts.length ? parts.join(' · ') : '';
}
function groupCard(g) {
  const { f, spools } = g;
  const n = spools.length;
  const nNew = spools.filter((s) => s.status === 'nieuw').length, nOpen = spools.filter((s) => s.status === 'open').length;
  const total = spools.reduce((a, s) => a + s.remaining_weight, 0);
  const cap = spools.reduce((a, s) => a + (s.initial_weight || 0), 0);
  const pct = cap ? (total / cap) * 100 : 0;
  const locs = [...new Set(spools.map((s) => s.location?.path).filter(Boolean))];
  const st = [nNew ? `${nNew} nieuw` : '', nOpen ? `${nOpen} open` : '', n - nNew - nOpen ? `${n - nNew - nOpen} ${spools.find((s) => !['nieuw', 'open'].includes(s.status))?.status}` : ''].filter(Boolean).join(' · ');
  const low = spools.some((s) => s.almost_empty);
  const kinds = kindSummary(spools);
  return `<div class="card spool group" data-group="${f.id}" style="--c:${colorBg(f, 'linear')}">
    <div class="stackvis">${spoolVis(f, n === 1 ? spools[0].remaining_pct : 100, 50)}${n > 1 ? `<span class="nbadge">${n}×</span>` : ''}</div>
    <div class="grow" style="min-width:0">
      <div class="name">${esc(f.name)} <span class="muted" style="font-weight:500">· ${esc(f.material)}</span></div>
      <div class="small muted ell">${esc(f.manufacturer)}${f.article_number ? ` · <span class="code" style="padding:0 4px">${esc(f.article_number)}</span>` : ''} · ${esc(locs.slice(0, 2).join(', ') || 'geen locatie')}${locs.length > 2 ? ` +${locs.length - 2}` : ''}</div>
      ${kinds ? `<div class="small muted ell">${kinds}</div>` : ''}
      <div class="bar"><i style="width:${Math.max(2, Math.min(100, pct))}%"></i></div>
    </div>
    <div class="grams num">${n} ${n === 1 ? 'rol' : 'rollen'}<div class="small muted" style="margin-top:2px">${nf(total / 1000, total % 1000 ? 2 : 0)} kg</div>${low ? '<div style="margin-top:3px"><span class="badge warn">bijna leeg</span></div>' : `<div class="small muted">${st}</div>`}</div>
  </div>`;
}
function openGroup(grp, onChange = () => {}) {
  if (!grp) return;
  const { f } = grp;
  const spools = useFirstOrder(grp.spools);
  const firstId = spools.find((s) => !s.loan && !(s.reservations || []).length)?.id;
  const total = spools.reduce((a, s) => a + s.remaining_weight, 0);
  const sh = sheet(`${head(esc(f.name), `${esc(f.manufacturer)} · ${esc(f.material)}${f.article_number ? ` · ${esc(f.article_number)}` : ''}`, spoolVis(f, 100, 46))}
    <div class="row wrap" style="margin-bottom:12px">
      <span class="badge ok">${spools.length} ${spools.length === 1 ? 'rol' : 'rollen'}</span><span class="badge info">${nf(total / 1000, 2)} kg</span>${kindSummary(spools) ? `<span class="small muted">${kindSummary(spools)}</span>` : ''}
      <span class="grow"></span>
      <button class="btn sm" id="gfil">Filament</button>
      ${can('editor') ? `<a class="btn sm grad" href="#/toevoegen?f=${f.id}" data-close>${icon('plus')} Rol</a>` : ''}
    </div>
    <div class="card list pad0">${spools.map((s) => `
      <div class="item click" data-sid="${s.id}">
        <span class="code" style="min-width:46px;text-align:center">#${s.id}</span>
        <div class="grow" style="min-width:0">
          <div class="row" style="gap:8px;flex-wrap:wrap"><b class="num">${g(s.remaining_weight)}</b><span class="badge ${s.almost_empty ? 'warn' : s.status}">${s.almost_empty ? 'bijna leeg' : s.status}</span>${kindPill(s.spool_kind)}${s.id === firstId && spools.length > 1 ? '<span class="pill ok">eerst gebruiken</span>' : ''}${(s.reservations || []).length ? `<span class="pill">${icon('lock')} ${esc(s.reservations[0].project)}</span>` : ''}${s.loan ? `<span class="pill warn">bij ${esc(s.loan.person)}</span>` : ''}${s.open_days > (state.meta.open_warn_days || 90) ? `<span class="pill warn">${s.open_days} d open</span>` : ''}</div>
          <div class="small muted ell">${esc(s.location?.path || 'geen locatie')}${s.lot_nr ? ` · lot ${esc(s.lot_nr)}` : ''}${s.article_number ? ` · ${esc(s.article_number)}` : ''}${s.external_id ? ' · RFID' : ''}</div>
          <div class="bar" style="margin-top:5px"><i style="width:${Math.max(2, Math.min(100, s.remaining_pct))}%"></i></div>
        </div>
        <span class="muted">›</span>
      </div>`).join('')}</div>`);
  $$('[data-sid]', sh.body).forEach((el) => (el.onclick = () => { sh.close(); openSpool(Number(el.dataset.sid), onChange); }));
  $('#gfil', sh.body).onclick = async () => { sh.close(); await loadCats().catch(() => {}); editFilament({ ...f, ...(await api('/filaments').then((l) => l.find((x) => x.id === f.id)).catch(() => ({}))) }); };
}

// ================================================================== rol-detail
const stars = (n, editable = false, cls = '') => `<span class="stars ${cls}" ${editable ? 'data-stars' : ''}>${[1, 2, 3, 4, 5].map((i) => editable ? `<button type="button" data-star="${i}" class="${i <= (n || 0) ? 'on' : ''}">${icon('star')}</button>` : `<span class="${i <= (n || 0) ? 'on' : ''}">${icon('star')}</span>`).join('')}</span>`;
function reserveSheet(spoolId, done) {
  const sh = sheet(`${head('Rol reserveren', 'Voor een project: jij en je vrienden zien dat hij niet vrij is')}
    <form class="stack" id="rf">
      <label class="field"><span>Project</span><input type="text" name="project" required placeholder="bv. Kerstversiering"></label>
      <div class="two"><label class="field"><span>Gram nodig (optioneel)</span><input type="number" name="grams" step="1"></label>
      <label class="field"><span>Tot (optioneel)</span><input type="date" name="until"></label></div>
      <button class="btn grad block">${icon('lock')} Reserveren</button></form>`);
  $('#rf', sh.body).onsubmit = async (e) => { e.preventDefault(); const d = formData(e.target); await run(() => api(`/spools/${spoolId}/reserve`, { body: d }), 'Gereserveerd'); sh.close(); done(); };
}
async function loanSheet(target, done, direction = 'out') {
  const friends = (await api('/friends').catch(() => ({ friends: [] }))).friends;
  const due = new Date(Date.now() + (state.meta.loan_default_days || 14) * 864e5).toISOString().slice(0, 10);
  const sh = sheet(`${head(direction === 'out' ? 'Uitlenen' : 'Lenen van iemand', target.label ? esc(target.label) : '')}
    <form class="stack" id="lf">
      ${target.label ? '' : '<label class="field"><span>Wat</span><input type="text" name="label" required placeholder="bv. Rol PETG zwart"></label>'}
      <label class="field"><span>${direction === 'out' ? 'Aan wie' : 'Van wie'}</span><input type="text" name="person" required list="frl" placeholder="naam"><datalist id="frl">${friends.map((f) => `<option value="${esc(f.name)}">`).join('')}</datalist>${friends.length && direction === 'out' ? '<span class="hint">Kies je een gekoppelde vriend, dan komt het ook in zijn SpoolBunker te staan.</span>' : ''}</label>
      <div class="two"><label class="field"><span>Terug vóór</span><input type="date" name="due_at" value="${direction === 'out' ? due : ''}"></label>
      <label class="field"><span>Aantal</span><input type="number" name="quantity" value="1" step="any"></label></div>
      <label class="field"><span>Notitie</span><input type="text" name="note"></label>
      <button class="btn grad block">${icon('hand')} Opslaan</button></form>`);
  $('#lf', sh.body).onsubmit = async (e) => {
    e.preventDefault();
    const d = formData(e.target);
    const fr = friends.find((f) => f.name.toLowerCase() === (d.person || '').trim().toLowerCase());
    const res = await run(() => api('/loans', { body: { ...target, ...d, direction, friend_id: fr?.id || null, due_at: d.due_at ? `${d.due_at}T12:00:00` : null } }));
    toast(fr && direction === 'out' ? (res.synced === false ? `Opgeslagen. ${fr.name} is nu niet bereikbaar; het wordt later doorgegeven.` : `Opgeslagen; staat ook bij ${fr.name} als geleend`) : 'Opgeslagen');
    sh.close(); done();
  };
}

async function openSpool(id, onChange = () => {}) {
  if (!state.locations.length) await loadRefs();
  const sh = sheet('<div class="empty">Laden…</div>');
  let s = await api(`/spools/${id}`);
  let scales = await api('/scales');
  let weighMode = scales.length ? 'scale' : 'gross';
  let armedKey = null;
  const changed = (ns) => { s = ns; draw(); onChange(); };

  const draw = async () => {
    const f = s.filament;
    const history = await api(`/spools/${id}/history?limit=15`);
    const ed = can('editor');
    sh.body.innerHTML = `
      ${head(`${esc(f.name)} · ${esc(f.material)}`, `${esc(f.manufacturer)} · rol #${s.id} · <span class="badge ${s.status}">${s.status}</span>`, spoolVis(f, s.remaining_pct, 48))}
      <div class="card" style="--c:${colorBg(f, 'linear')}">
        <div class="row"><div class="grow"><div class="num" style="font-size:32px;font-weight:800;letter-spacing:-.02em">${g(s.remaining_weight)}</div>
        <div class="small muted">van ${g(s.initial_weight)} · bruto ${g(s.gross_weight)} (spoel ${g(s.tare)})</div></div>
        <div class="num" style="font-size:22px;font-weight:750">${nf(s.remaining_pct)}%</div></div>
        <div class="bar thick"><i style="width:${Math.max(2, Math.min(100, s.remaining_pct))}%"></i></div>
        <div class="small muted" style="margin-top:8px">${icon('pin').replace('class="ic"', 'class="ic" style="display:inline-block;vertical-align:-5px;transform:scale(.75)"')} ${esc(s.location?.path || 'Geen locatie')}</div>
      </div>
      ${s.loan ? `<div class="card row" style="margin-top:10px;border-color:var(--warn)">${icon('hand')}<div class="grow"><b>${s.loan.direction === 'out' ? `Uitgeleend aan ${esc(s.loan.person)}` : `Geleend van ${esc(s.loan.person)}`}</b><div class="small muted">${s.loan.due_at ? `terug vóór ${new Date(s.loan.due_at).toLocaleDateString(LOCALE)}` : ''}</div></div>${ed ? `<button class="btn sm" id="loanret">Terug</button>` : ''}</div>` : ''}
      ${(s.reservations || []).map((r) => `<div class="card row" style="margin-top:10px">${icon('lock')}<div class="grow"><b>Gereserveerd: ${esc(r.project)}</b><div class="small muted">${esc(r.by || '')}${r.grams ? ` · ${g(r.grams)}` : ''}${r.until ? ` · tot ${new Date(r.until).toLocaleDateString(LOCALE)}` : ''}</div></div>${ed ? `<button class="btn sm ghost" data-unres="${r.id}">Vrijgeven</button>` : ''}</div>`).join('')}
      ${s.open_days != null && s.open_days > (state.meta.open_warn_days || 90) ? `<div class="card small warn-t" style="margin-top:10px">${icon('alert')} Deze rol is al ${s.open_days} dagen open. Gebruik hem eerst, of droog hem als het vochtgevoelig materiaal is.</div>` : ''}
      ${f.rating || f.print_notes || f.print_speed ? `<div class="card small" style="margin-top:10px">${f.rating ? `${stars(f.rating, false, 'sm')} ` : ''}${f.print_speed ? `<span class="pill">${esc(f.print_speed)}</span> ` : ''}${f.nozzle_temp ? `<span class="pill">${f.nozzle_temp}°C</span>` : ''}${f.print_notes ? `<div style="margin-top:6px">${esc(f.print_notes)}</div>` : ''}</div>` : ''}
      ${ed ? `
      <h2>Verbruik afboeken</h2>
      <div class="quick-use">${[10, 25, 50, 100].map((n) => `<button class="btn" data-use="${n}">−${n} g</button>`).join('')}</div>
      <div class="row" style="margin-top:8px"><input type="number" inputmode="decimal" id="use-g" placeholder="Aantal gram"><button class="btn primary" id="use-btn">Afboeken</button></div>
      <h2>Wegen</h2>
      <div class="seg" id="wmode">
        <button data-w="scale" class="${weighMode === 'scale' ? 'on' : ''}">Weegschaal</button>
        <button data-w="gross" class="${weighMode === 'gross' ? 'on' : ''}">Bruto</button>
        <button data-w="net" class="${weighMode === 'net' ? 'on' : ''}">Rest</button>
      </div>
      <div class="card stack" style="margin-top:8px" id="wbox"></div>
      <h2>Locatie</h2>
      <select id="move">${locationOptions(s.location_id)}</select>` : ''}

      <h2>Prijs</h2>
      <div class="price-box">
        <div><div class="k">Kostprijs incl. BTW</div><div class="v">${eur(s.price_incl)}</div></div>
        <div><div class="k">Excl. BTW (${nf(s.vat_rate, 0)}%)</div><div class="v">${eur(s.price_excl)}</div></div>
        <div><div class="k">Per kg incl.</div><div class="v">${eur(s.per_kg_incl)}</div></div>
        <div><div class="k">Restwaarde incl.</div><div class="v">${eur(s.value_incl)}</div></div>
        ${s.shipping_excl ? `<div><div class="k">Verzending (excl.)</div><div class="v">${eur(s.shipping_excl)}</div></div>` : ''}
        ${s.discount_excl ? `<div><div class="k">Korting (excl.)</div><div class="v">−${eur(s.discount_excl)}</div></div>` : ''}
        ${s.supplier || s.order_ref ? `<div style="grid-column:span 2"><div class="k">Leverancier / order</div><div class="v">${esc(s.supplier || '—')} ${s.order_ref ? `· ${esc(s.order_ref)}` : ''}</div></div>` : ''}
      </div>

      <h2>Details</h2>
      <div class="card list small">
        <div class="item"><span class="grow muted">Soort</span>${s.spool_kind ? esc(SPOOL_KIND_NL[s.spool_kind]) : '<span class="muted">onbekend</span>'}</div>
        <div class="item"><span class="grow muted">Gekocht</span>${fmtDate(s.purchased_at || s.created_at)}</div>
        <div class="item"><span class="grow muted">Geopend</span>${fmtDate(s.opened_at)}</div>
        <div class="item"><span class="grow muted">Laatst gebruikt</span>${fmtDate(s.last_used_at)}</div>
        ${f.nozzle_temp ? `<div class="item"><span class="grow muted">Temperatuur</span>${f.nozzle_temp}°C / bed ${f.bed_temp ?? '—'}°C</div>` : ''}
        ${s.external_id ? `<div class="item"><span class="grow muted">RFID</span><span class="code" style="padding:2px 6px">${esc(s.external_id.slice(0, 12))}…</span></div>` : ''}
        ${s.article_code ? `<div class="item"><span class="grow muted">Artikelcode</span><span class="code" style="padding:2px 6px">${esc(s.article_code)}</span>${s.article_number ? '' : '<span class="small muted">&nbsp;(filament)</span>'}</div>` : ''}
        ${s.lot_nr ? `<div class="item"><span class="grow muted">Lot</span>${esc(s.lot_nr)}</div>` : ''}
        ${s.notes ? `<div class="item"><span class="grow muted">Notitie</span>${esc(s.notes)}</div>` : ''}
      </div>

      <h2>Verloop</h2>
      <div class="card" id="tl"><div class="small muted">Laden…</div></div>
      <h2>Geschiedenis</h2>
      <div class="card list small">${history.map((h) => `<div class="item"><div class="grow">${fmtDate(h.created_at)} · ${esc(h.source)}<div class="muted">${esc(h.actor || '')}${h.note ? ` · ${esc(h.note)}` : ''}</div></div><b class="num">${h.delta > 0 ? '+' : ''}${g(h.delta)}</b><span class="muted num" style="min-width:64px;text-align:right">${g(h.weight_after)}</span></div>`).join('') || '<div class="empty">Geen geschiedenis</div>'}</div>

      ${ed ? `<div class="row wrap" style="margin-top:16px">
        <button class="btn" id="dup">${icon('plus')} Nog zo'n rol</button>
        <button class="btn" id="edit">Bewerken</button>
        ${featOn('labels') ? `<button class="btn" id="lbl">${icon('label')} Label</button>` : ''}
        <button class="btn" id="res">${icon('lock')} Reserveren</button>
        ${!s.loan ? `<button class="btn" id="loan">${icon('hand')} Uitlenen</button>` : ''}
        ${s.status !== 'leeg' ? '<button class="btn" id="empty">Markeer leeg</button>' : ''}
        ${s.status !== 'archief' ? '<button class="btn" id="arch">Archiveren</button>' : '<button class="btn" id="unarch">Terugzetten</button>'}
        ${can('admin') ? '<button class="btn danger" id="del">Verwijderen</button>' : ''}
      </div>` : ''}`;

    api(`/spools/${id}/timeline`).then((tl) => { const box = $('#tl', sh.body); if (box) box.innerHTML = spoolTimeline(tl, s); }).catch(() => {});
    if (!ed) return;
    $$('[data-use]', sh.body).forEach((b) => (b.onclick = () => use(Number(b.dataset.use))));
    $('#use-btn', sh.body).onclick = () => { const n = num($('#use-g', sh.body).value); if (n > 0) use(n); };
    $$('[data-w]', sh.body).forEach((b) => (b.onclick = () => { weighMode = b.dataset.w; $$('[data-w]', sh.body).forEach((x) => x.classList.toggle('on', x === b)); drawWeigh(); }));
    $('#move', sh.body).onchange = async (e) => changed(await run(() => api(`/spools/${id}/move`, { body: { location_id: num(e.target.value) } }), 'Verplaatst'));
    $('#dup', sh.body).onclick = async () => { const n = await run(() => api(`/spools/${id}/duplicate`, { method: 'POST' }), (r) => `Rol #${r.id} toegevoegd`); onChange(); sh.close(); openSpool(n.id, onChange); };
    $('#edit', sh.body).onclick = () => editSpool(s, changed);
    $('#lbl', sh.body)?.addEventListener('click', () => printLabels({ spool_ids: [id] }));
    const reload = async () => changed(await api(`/spools/${id}`));
    $('#res', sh.body).onclick = () => reserveSheet(id, reload);
    $('#loan', sh.body)?.addEventListener('click', () => loanSheet({ spool_id: id, label: `#${id} ${f.manufacturer} ${f.material} ${f.name}` }, reload));
    $('#loanret', sh.body)?.addEventListener('click', async () => { await run(() => api(`/loans/${s.loan.id}/return`, { method: 'POST' }), 'Teruggebracht'); reload(); });
    $$('[data-unres]', sh.body).forEach((b) => (b.onclick = async () => { await run(() => api(`/reservations/${b.dataset.unres}`, { method: 'DELETE' }), 'Vrijgegeven'); reload(); }));
    const patch = (body, msg) => run(() => api(`/spools/${id}`, { method: 'PATCH', body }), msg).then(changed);
    $('#empty', sh.body)?.addEventListener('click', () => patch({ status: 'leeg' }, 'Gemarkeerd als leeg'));
    $('#arch', sh.body)?.addEventListener('click', () => patch({ status: 'archief' }, 'Gearchiveerd'));
    $('#unarch', sh.body)?.addEventListener('click', () => patch({ status: s.remaining_weight > 0 ? 'open' : 'leeg' }, 'Teruggezet'));
    $('#del', sh.body)?.addEventListener('click', async () => {
      if (!(await confirmBox(`Rol #${id} definitief verwijderen?`))) return;
      const r = await run(() => api(`/spools/${id}`, { method: 'DELETE' }));
      undoToast(`Rol #${id} verwijderd`, r, onChange);
      onChange(); sh.close();
    });
    drawWeigh();
  };

  const use = async (grams) => changed(await run(() => api(`/spools/${id}/use`, { body: { grams } }), `${grams} g afgeboekt`));

  const drawWeigh = () => {
    const box = $('#wbox', sh.body);
    if (!box) return;
    sh.timers.forEach(clearInterval); sh.timers.length = 0;
    if (weighMode === 'gross') {
      box.innerHTML = `<div class="small muted">Weeg de rol inclusief spoel. Het spoelgewicht (${g(s.tare)}) wordt afgetrokken.</div>
        <div class="row"><input type="number" inputmode="decimal" id="gross" placeholder="Bruto gewicht (g)"><button class="btn primary" id="wsave">Opslaan</button></div>`;
      $('#wsave', box).onclick = async () => { const v = num($('#gross', box).value); if (v != null) changed(await run(() => api(`/spools/${id}/weigh`, { body: { gross_weight: v } }), 'Gewicht bijgewerkt')); };
    } else if (weighMode === 'net') {
      box.innerHTML = `<div class="small muted">Netto filament dat nog op de rol zit.</div>
        <div class="row"><input type="number" inputmode="decimal" id="net" placeholder="Restgewicht (g)"><button class="btn primary" id="wsave">Opslaan</button></div>`;
      $('#wsave', box).onclick = async () => { const v = num($('#net', box).value); if (v != null) changed(await run(() => api(`/spools/${id}/weigh`, { body: { remaining_weight: v } }), 'Restgewicht opgeslagen')); };
    } else {
      if (!scales.length) { box.innerHTML = '<div class="small muted">Nog geen weegschaal gezien. Een ESP-weegschaal verschijnt automatisch zodra die een meting stuurt.</div>'; return; }
      const key = armedKey || scales.find((x) => x.active_spool_id === id)?.key || scales[0].key;
      if (scales.find((x) => x.active_spool_id === id)) armedKey = key;
      box.innerHTML = `
        ${scales.length > 1 ? `<select id="skey">${scales.map((x) => `<option value="${esc(x.key)}" ${x.key === key ? 'selected' : ''}>${esc(x.name)}</option>`).join('')}</select>` : `<div class="small muted">${esc(scales[0].name)}</div>`}
        <div class="scale-live" id="live">—</div>
        <div class="small muted" id="lstate" style="text-align:center"></div>
        <div class="two"><button class="btn grad" id="arm">Automatisch wegen</button><button class="btn" id="now">Huidige meting</button></div>`;
      const curKey = () => $('#skey', box)?.value || scales[0].key;
      const poll = async () => {
        try {
          scales = await api('/scales');
          const sc = scales.find((x) => x.key === curKey());
          if (!sc) return;
          $('#live', box).innerHTML = sc.last_weight != null ? `${Math.round(sc.last_weight)}<small> g</small>` : '—';
          if (armedKey && sc.key === armedKey && sc.active_spool_id !== id) {
            armedKey = null; toast(sc.last_result || 'Gewogen'); changed(await api(`/spools/${id}`)); return;
          }
          $('#lstate', box).innerHTML = `<span class="dot ${sc.online ? 'on' : ''}"></span> ${sc.online ? 'online' : 'offline'} · ${sc.last_stable ? 'stabiel' : 'meet…'}${armedKey ? ' · <b>leg de rol op de weegschaal</b>' : ''}`;
        } catch { /* stil */ }
      };
      $('#arm', box).onclick = async () => {
        const k = curKey();
        if (armedKey) { await api(`/scales/${encodeURIComponent(k)}/arm`, { body: { spool_id: null } }); armedKey = null; $('#arm', box).textContent = 'Automatisch wegen'; return; }
        await run(() => api(`/scales/${encodeURIComponent(k)}/arm`, { body: { spool_id: id } }), 'Leg de rol op de weegschaal');
        armedKey = k; $('#arm', box).textContent = 'Annuleren';
      };
      $('#now', box).onclick = async () => changed(await run(() => api(`/spools/${id}/weigh`, { body: { scale: curKey() } }), 'Gewicht overgenomen'));
      if (armedKey) $('#arm', box).textContent = 'Annuleren';
      poll();
      sh.timers.push(setInterval(poll, 1000));
    }
  };
  draw();
}

function editSpool(s, done) {
  const sh = sheet(`${head(`Rol #${s.id} bewerken`)}
    <form class="stack" id="f">
      <div class="two">
        <label class="field"><span>Status</span><select name="status">${state.meta.statuses.map((x) => `<option ${x === s.status ? 'selected' : ''}>${x}</option>`).join('')}</select></label>
        <label class="field"><span>Locatie</span><select name="location_id" data-num>${locationOptions(s.location_id)}</select></label>
      </div>
      <div class="two">
        <label class="field"><span>Netto bij aanschaf (g)</span><input type="number" name="initial_weight" value="${s.initial_weight}"></label>
        <label class="field"><span>Spoelgewicht deze rol (g)</span><input type="number" name="spool_weight" value="${s.spool_weight ?? ''}" placeholder="${s.tare}"></label>
      </div>
      <label class="field"><span>Soort</span><select name="spool_kind"><option value="">Onbekend</option>${SPOOL_KINDS.map(([k, t]) => `<option value="${k}" ${s.spool_kind === k ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
      <div class="three">
        <label class="field"><span>Kostprijs excl.</span><div class="input-eur"><input type="number" step="0.01" name="price_excl" value="${s.price_excl ?? ''}"></div></label>
        <label class="field"><span>BTW %</span><input type="number" step="0.1" name="vat_rate" value="${s.vat_rate ?? ''}"></label>
        <label class="field"><span>Lotnummer</span><input type="text" name="lot_nr" value="${esc(s.lot_nr || '')}"></label>
      </div>
      <label class="field"><span>Artikelcode van deze rol</span><input type="text" name="article_number" value="${esc(s.article_number || '')}" placeholder="${esc(f.article_number ? `leeg = ${f.article_number} (filament)` : 'optioneel')}"></label>
      <div class="two">
        <label class="field"><span>Leverancier</span><input type="text" name="supplier" value="${esc(s.supplier || '')}"></label>
        <label class="field"><span>Ordernummer</span><input type="text" name="order_ref" value="${esc(s.order_ref || '')}"></label>
      </div>
      <label class="field"><span>RFID / extern ID (Bambu)</span><input type="text" name="external_id" value="${esc(s.external_id || '')}"></label>
      <label class="field"><span>Notitie</span><textarea name="notes" rows="2">${esc(s.notes || '')}</textarea></label>
      <button class="btn primary block">Opslaan</button>
    </form>`);
  $('#f', sh.body).onsubmit = async (e) => {
    e.preventDefault();
    const d = formData(e.target);
    if (d.initial_weight == null) delete d.initial_weight;
    const r = await run(() => api(`/spools/${s.id}`, { method: 'PATCH', body: d }), 'Opgeslagen');
    sh.close(); done(r);
  };
}

// ================================================================== kleurmodus (multicolor)
const COLOR_MODES = [['single', 'Eén kleur'], ['dual', 'Dual'], ['gradient', 'Gradient'], ['multi', 'Multi']];
/** Zet onder een bestaand kleurveld (firstInput) een keuze voor multicolor met extra kleuren. */
function mountColorMode(el, firstInput, { mode = 'single', colors = [] } = {}) {
  let m = mode;
  let extra = (colors.length > 1 ? colors.slice(1) : []).slice(0, 7);
  const draw = () => {
    if (m !== 'single' && extra.length < 1) extra = [m === 'dual' ? '#ffd700' : '#1d4ed8'];
    const all = [firstInput.value, ...extra];
    el.innerHTML = `<div class="seg" style="margin-top:8px">${COLOR_MODES.map(([k, t]) => `<button type="button" data-cm="${k}" class="${m === k ? 'on' : ''}">${t}</button>`).join('')}</div>
      ${m !== 'single' ? `<div class="cm-colors">
        <span class="cm-preview" style="background:${colorBg({ color_hex: all[0], color_hexes: all, color_mode: m })}"></span>
        <span class="small muted">kleur 1 = hierboven</span>
        ${extra.map((c, i) => `<input type="color" data-ex="${i}" value="${esc(c)}">`).join('')}
        ${extra.length < (m === 'dual' ? 1 : 7) ? '<button type="button" class="btn sm" id="cm-add">+ kleur</button>' : ''}
        ${extra.length > 1 ? '<button type="button" class="btn sm ghost" id="cm-del">− kleur</button>' : ''}
      </div>` : ''}`;
    $$('[data-cm]', el).forEach((b) => (b.onclick = () => { m = b.dataset.cm; if (m === 'dual') extra = extra.slice(0, 1); draw(); }));
    $$('[data-ex]', el).forEach((inp) => (inp.oninput = () => { extra[Number(inp.dataset.ex)] = inp.value; $('.cm-preview', el).style.background = colorBg({ color_hex: firstInput.value, color_hexes: [firstInput.value, ...extra], color_mode: m }); }));
    $('#cm-add', el)?.addEventListener('click', () => { extra.push('#ffffff'); draw(); });
    $('#cm-del', el)?.addEventListener('click', () => { extra.pop(); draw(); });
  };
  firstInput.addEventListener('input', () => { if (m !== 'single') draw(); });
  draw();
  return {
    get: () => ({ color_mode: m, color_hexes: m === 'single' ? [] : [firstInput.value, ...extra] }),
    set: (mode2, cols) => { m = mode2 || 'single'; extra = (cols || []).slice(1); draw(); },
  };
}

// ================================================================== toevoegen
const QUICK_COLORS = [
  ['Zwart', '#111111'], ['Wit', '#f5f5f5'], ['Grijs', '#8a8d91'], ['Rood', '#d62828'], ['Oranje', '#f77f00'],
  ['Geel', '#fcbf49'], ['Groen', '#2a9d3f'], ['Blauw', '#1d4ed8'], ['Paars', '#7b2cbf'], ['Roze', '#f472b6'],
  ['Bruin', '#7f5539'], ['Transparant', '#d9eef5'], ['Zilver', '#c0c0c0'], ['Goud', '#d4af37'],
];

VIEWS.toevoegen = async (view, params) => {
  if (!can('editor')) { view.innerHTML = '<div class="card empty">Je hebt geen rechten om rollen toe te voegen.</div>'; return; }
  await loadRefs();
  const [recent, filaments, scales] = await Promise.all([api('/filaments/recent'), api('/filaments'), api('/scales')]);
  let selected = params.get('f') ? filaments.find((x) => x.id === Number(params.get('f'))) : null;
  const lastLoc = localStorage.getItem('fv_last_loc') || '';
  const vatDefault = state.meta.vat_rate ?? 21;
  let inclVat = localStorage.getItem('fv_incl_vat') !== null ? localStorage.getItem('fv_incl_vat') === '1' : !!state.meta.prices_include_vat;

  let scannedCode = params.get('code') || '';
  view.innerHTML = `
    <form class="stack" id="add" autocomplete="off">
      <div class="row"><button type="button" class="btn grow" id="scanbox">${icon('scan')} Doos scannen</button><a class="btn" href="#/inkoop?tab=bestellingen">${icon('upload')} Bestelling</a></div>
      <div id="scaninfo" class="small ${scannedCode ? '' : 'hidden'}">Gescande code: <span class="code">${esc(scannedCode)}</span> <span class="muted">(wordt gekoppeld aan dit filament)</span></div>
      ${recent.length ? `<div><div class="small muted" style="margin:0 2px 6px">Snel opnieuw toevoegen</div>
        <div class="chips scroll" id="recent">${recent.map((f) => `<button type="button" class="chip" data-f="${f.id}"><span class="swatch" style="--c:${colorBg(f)}"></span>${esc(f.name)} · ${esc(f.material)}</button>`).join('')}</div></div>` : ''}
      <label class="field"><span>Bestaand filament</span>
        <select id="fsel"><option value="">— Nieuw filament invoeren —</option>${filaments.map((f) => `<option value="${f.id}">${esc(f.label)}</option>`).join('')}</select></label>

      <div class="card stack" id="newf">
        <label class="field"><span>Merk</span><input type="text" name="manufacturer" list="mlist" placeholder="bv. Bambu Lab"></label>
        <datalist id="mlist">${state.manufacturers.map((m) => `<option value="${esc(m.name)}">`).join('')}</datalist>
        <div class="field"><span>Materiaal</span><div class="chips" id="mat">${state.meta.materials.slice(0, 12).map((m) => `<button type="button" class="chip" data-mat="${esc(m)}">${esc(m)}</button>`).join('')}</div>
          <input type="text" name="material" placeholder="of typ zelf, bv. PLA Basic" style="margin-top:6px"></div>
        <div class="field"><span>Kleur</span>
          <div class="chips scroll" id="qc">${QUICK_COLORS.map(([n, h]) => `<button type="button" class="chip" data-cn="${n}" data-ch="${h}"><span class="swatch" style="--c:${h}"></span>${n}</button>`).join('')}</div>
          <div class="row" style="margin-top:6px"><input type="text" name="color_name" placeholder="Kleurnaam, bv. Jade White"><input type="color" name="color_hex" value="#888888"></div>
          <div id="cmode"></div>
          <label class="field" style="margin-top:8px"><span>Kleur-/artikelcode</span><input type="text" name="article_number" inputmode="numeric" placeholder="bv. 10100: bij Bambu Lab vult de kleur zich vanzelf in" data-scan></label>
          <div class="small" id="bbhint"></div></div>
        <details class="more"><summary>Meer details (temperatuur, minimumvoorraad …)</summary>
          <div class="stack" style="margin-top:8px">
            <div class="three">
              <label class="field"><span>Diameter</span><select name="diameter" data-num><option value="1.75">1,75</option><option value="2.85">2,85</option></select></label>
              <label class="field"><span>Nozzle °C</span><input type="number" name="nozzle_temp"></label>
              <label class="field"><span>Bed °C</span><input type="number" name="bed_temp"></label>
            </div>
            <div class="three">
              <label class="field"><span>Min. voorraad</span><input type="number" name="min_stock" placeholder="0"></label>
              <label class="field"><span>Telt mee</span><select name="min_stock_mode"><option value="alle">Alle rollen</option><option value="nieuw">Alleen nieuwe</option></select></label>
            </div>
          </div>
        </details>
      </div>
      <div class="card stack hidden" id="self"></div>

      <div class="field"><span>Netto gewicht per rol</span>
        <div class="chips" id="wt">${state.meta.weights.map((w) => `<button type="button" class="chip ${w === 1000 ? 'on' : ''}" data-w="${w}">${w >= 1000 ? `${w / 1000} kg` : `${w} g`}</button>`).join('')}</div>
        <input type="hidden" name="net_weight" value="1000" data-num></div>
      <div class="three">
        <label class="field"><span>Aantal rollen</span><input type="number" name="quantity" value="1" min="1" max="50"></label>
        <label class="field"><span>Lege spoel (g)</span><input type="number" name="spool_weight" id="tare" placeholder="auto"></label>
        <label class="field"><span>Locatie</span><select name="location_id" data-num>${locationOptions(lastLoc, { storageOnly: true })}</select></label>
      </div>

      <div class="field"><span>Soort</span>
        <div class="seg" id="kindseg">${SPOOL_KINDS.map(([k, t]) => `<button type="button" data-kind="${k}">${t}</button>`).join('')}</div>
        <input type="hidden" name="spool_kind" id="spoolkind"><span class="hint" id="kindhint"></span></div>

      <details class="section" open>
        <summary>${icon('euro')} Prijs en aankoop</summary>
        <div class="stack">
          <div class="seg" id="vatmode"><button type="button" data-v="1" class="${inclVat ? 'on' : ''}">Bedragen incl. BTW</button><button type="button" data-v="0" class="${inclVat ? '' : 'on'}">Excl. BTW</button></div>
          <div class="three">
            <label class="field"><span>Prijs per rol</span><div class="input-eur"><input type="number" step="0.01" inputmode="decimal" name="price" id="price"></div></label>
            <label class="field"><span>BTW %</span><input type="number" step="0.1" name="vat_rate" id="vat" value="${vatDefault}"></label>
            <label class="field"><span>Korting %</span><input type="number" step="0.1" name="discount_pct" id="dpct" placeholder="0"></label>
          </div>
          <div class="two">
            <label class="field"><span>Verzendkosten (hele bestelling)</span><div class="input-eur"><input type="number" step="0.01" inputmode="decimal" name="shipping_total" id="ship" placeholder="0,00"></div></label>
            <label class="field"><span>Korting in € (hele bestelling)</span><div class="input-eur"><input type="number" step="0.01" inputmode="decimal" name="discount_total" id="dtot" placeholder="0,00"></div></label>
          </div>
          <div class="two">
            <label class="field"><span>Leverancier</span><input type="text" name="supplier" id="supplier" list="suplist" placeholder="bv. Bambu Lab Store"></label>
            <label class="field"><span>Ordernummer</span><input type="text" name="order_ref"></label>
          </div>
          <datalist id="suplist">${(JSON.parse(localStorage.getItem('fv_suppliers') || '[]')).map((x) => `<option value="${esc(x)}">`).join('')}</datalist>
          <div class="price-box" id="pbox"></div>
        </div>
      </details>

      <label class="row"><input type="checkbox" name="opened" id="opened"> Aangebroken rol (gewicht invoeren)</label>
      <div class="card stack hidden" id="openbox">
        <div class="two">
          <label class="field"><span>Bruto gewogen (g)</span><input type="number" name="gross_weight" id="gross" inputmode="decimal"></label>
          <label class="field"><span>of netto rest (g)</span><input type="number" name="remaining_weight" inputmode="decimal"></label>
        </div>
        ${scales.length ? `<button type="button" class="btn" id="fromscale">${icon('scale')} Gewicht van ${esc(scales[0].name)} overnemen</button>` : ''}
      </div>

      <div class="two">
        <label class="field"><span>Lotnummer / notitie</span><input type="text" name="lot_nr" placeholder="optioneel"></label>
        <label class="field"><span>Artikelcode rol</span><input type="text" name="spool_article_number" placeholder="optioneel, anders die van het filament"></label>
      </div>
      <label class="switch" id="lblsw"><div class="grow">Label printen na toevoegen</div><input type="checkbox" name="_print" ${localStorage.getItem('fv_print_after') === '1' ? 'checked' : ''}></label>
      <button class="btn grad block" style="min-height:54px;font-size:16px">${icon('plus')} Toevoegen</button>
    </form>`;

  const form = $('#add');
  $('#scanbox').onclick = async () => {
    const code = await scanSheet({ title: 'Doos scannen', hint: 'Scan de barcode op de doos' });
    if (code) useBoxCode(code);
  };
  const useBoxCode = async (code) => {
    const r = await run(() => api(`/barcode/${encodeURIComponent(code)}`));
    if (r.type === 'spool') { openSpool(r.spool_id); return; }
    scannedCode = code;
    $('#scaninfo').classList.remove('hidden');
    $('#scaninfo .code').textContent = code;
    const kindTxt = (k) => (k ? ` (${SPOOL_KIND_NL[k].toLowerCase()})` : '');
    if (r.type === 'filament') {
      const f = filaments.find((x) => x.id === r.filament_id);
      if (f) {
        select(f);
        const k = r.spool_kind || r.last?.spool_kind;
        if (k) setKind(k);
        // zelfde als vorige keer: leverancier en locatie (prijs en gewicht komen al van het filament)
        if (r.last?.supplier && !form.supplier.value) form.supplier.value = r.last.supplier;
        if (r.last?.location_id && form.location_id.querySelector(`option[value="${r.last.location_id}"]`)) form.location_id.value = String(r.last.location_id);
        toast(`Herkend: ${f.label}${kindTxt(k)}${r.source ? ` · via ${r.source}` : ''}`);
      }
    } else if (r.type === 'suggestion') {
      // nieuw filament, maar de gegevens zijn bekend (ingebouwde lijst of een vriend)
      const p = r.product;
      select(null);
      form.manufacturer.value = p.manufacturer || '';
      form.material.value = p.material || '';
      form.color_name.value = p.color_name || '';
      if (p.color_hex) { form.color_hex.value = p.color_hex; form.color_hex.dispatchEvent(new Event('input')); }
      if (p.color_mode && p.color_mode !== 'single') cmode.set(p.color_mode, p.color_hexes);
      if (p.article_number) form.article_number.value = p.article_number;
      if (p.net_weight) setWeight(p.net_weight);
      if (p.nozzle_temp && form.nozzle_temp) form.nozzle_temp.value = p.nozzle_temp;
      if (p.bed_temp && form.bed_temp) form.bed_temp.value = p.bed_temp;
      if (p.spool_kind) setKind(p.spool_kind);
      toast(`Herkend: ${p.manufacturer} ${p.material} ${p.color_name}${kindTxt(p.spool_kind)} · via ${r.source}. Controleer en voeg toe.`);
    } else toast('Nieuwe barcode: vul het filament één keer in, daarna herkent SpoolBunker hem');
  };
  const cmode = mountColorMode($('#cmode'), form.color_hex);
  bindBambuCode(form.article_number, (b) => {
    if (!form.manufacturer.value.trim() || /bambu/i.test(form.manufacturer.value)) {
      form.manufacturer.value = 'Bambu Lab';
      form.material.value = b.material;
      $$('#mat [data-mat]').forEach((c) => c.classList.toggle('on', c.dataset.mat === b.material));
    }
    form.color_name.value = b.color_name;
    form.color_hex.value = b.color_hex;
    form.color_hex.dispatchEvent(new Event('input'));
    cmode.set(b.color_mode, b.color_hexes.length ? b.color_hexes : [b.color_hex]);
  }, $('#bbhint'));
  pageScan = (code) => useBoxCode(code);   // losse scanner op deze pagina = doos scannen
  if (scannedCode && !params.get('f')) setTimeout(() => useBoxCode(scannedCode), 0);   // gescand vanaf een andere pagina
  const tareInput = $('#tare');
  let tareTouched = false;
  tareInput.addEventListener('input', () => (tareTouched = true));

  const updatePrice = () => {
    const d = formData(form);
    const p = priceCalc({ price: d.price, incl: inclVat, vat: d.vat_rate ?? vatDefault, qty: d.quantity || 1, shipping: d.shipping_total,
      discPct: d.discount_pct, discTotal: d.discount_total, netG: d.net_weight });
    $('#pbox').innerHTML = p ? `
      <div><div class="k">Per rol incl. BTW</div><div class="v">${eur(p.pi)}</div></div>
      <div><div class="k">Per rol excl. BTW</div><div class="v">${eur(p.pe)}</div></div>
      <div><div class="k">Per kg incl.</div><div class="v">${eur(p.kgI)}</div></div>
      <div><div class="k">Per kg excl.</div><div class="v">${eur(p.kgE)}</div></div>
      <div><div class="k">Bestelling incl.</div><div class="v">${eur(p.totalI)}</div></div>
      <div><div class="k">Bestelling excl.</div><div class="v">${eur(p.totalE)}</div></div>
      ${p.ship ? `<div style="grid-column:span 2" class="k">Inclusief ${eur(p.ship * (1 + (d.vat_rate ?? vatDefault) / 100))} verzendkosten per rol</div>` : ''}`
      : '<div class="k" style="grid-column:span 2">Vul een prijs in om de kosten per rol en per kg te zien.</div>';
  };
  form.addEventListener('input', updatePrice);
  $('#vatmode').addEventListener('click', (e) => {
    const b = e.target.closest('[data-v]'); if (!b) return;
    const was = inclVat; inclVat = b.dataset.v === '1';
    localStorage.setItem('fv_incl_vat', inclVat ? '1' : '0');
    $$('#vatmode button').forEach((x) => x.classList.toggle('on', x === b));
    // bedragen omrekenen zodat de werkelijke prijs gelijk blijft
    if (was !== inclVat) {
      const f = 1 + (num($('#vat').value) ?? vatDefault) / 100;
      ['#price', '#ship', '#dtot'].forEach((sel) => { const v = num($(sel).value); if (v != null) $(sel).value = (inclVat ? v * f : v / f).toFixed(2); });
    }
    updatePrice();
  });

  const setWeight = (w) => {
    form.net_weight.value = w;
    $$('#wt [data-w]').forEach((c) => c.classList.toggle('on', Number(c.dataset.w) === Number(w)));
    updatePrice();
  };
  const setKind = (k) => {
    $('#spoolkind').value = k || '';
    $$('#kindseg [data-kind]').forEach((b) => b.classList.toggle('on', b.dataset.kind === k));
    $('#kindhint').textContent = SPOOL_KIND_HINT[k] || 'Optioneel: refill, herbruikbare spoel of vaste spoel.';
  };
  $$('#kindseg [data-kind]').forEach((b) => (b.onclick = () => { const k = $('#spoolkind').value === b.dataset.kind ? '' : b.dataset.kind; setKind(k); if (k) localStorage.setItem('fv_spool_kind', k); }));
  setKind(localStorage.getItem('fv_spool_kind') || '');
  const select = (f) => {
    selected = f;
    if (f?.default_spool_kind) setKind(f.default_spool_kind);
    $('#fsel').value = f ? f.id : '';
    $('#newf').classList.toggle('hidden', !!f);
    $('#self').classList.toggle('hidden', !f);
    $$('#recent [data-f]').forEach((c) => c.classList.toggle('on', !!f && Number(c.dataset.f) === f.id));
    if (f) {
      $('#self').innerHTML = `<div class="row">${spoolVis(f, 100, 46)}<div class="grow"><b>${esc(f.name)}</b><div class="small muted">${esc(f.manufacturer)} · ${esc(f.material)} · ${f.stock_count ?? '?'} op voorraad${f.min_stock ? ` (min. ${f.min_stock})` : ''}</div></div><button type="button" class="btn sm soft" id="unsel">Wijzig</button></div>`;
      $('#unsel').onclick = () => select(null);
      setWeight(f.net_weight);
      if (f.price_excl != null && !$('#price').value) {
        const vat = num($('#vat').value) ?? vatDefault;
        $('#price').value = (inclVat ? f.price_excl * (1 + vat / 100) : f.price_excl).toFixed(2);
      }
      if (!tareTouched) tareInput.placeholder = f.spool_weight ?? state.manufacturers.find((m) => m.id === f.manufacturer_id)?.empty_spool_weight ?? 'auto';
    }
    updatePrice();
  };

  $('#recent')?.addEventListener('click', (e) => { const c = e.target.closest('[data-f]'); if (c) select(filaments.find((x) => x.id === Number(c.dataset.f)) || recent.find((x) => x.id === Number(c.dataset.f))); });
  $('#fsel').addEventListener('change', (e) => select(filaments.find((x) => x.id === Number(e.target.value)) || null));
  $('#mat').addEventListener('click', (e) => {
    const c = e.target.closest('[data-mat]'); if (!c) return;
    form.material.value = c.dataset.mat;
    $$('#mat .chip').forEach((x) => x.classList.toggle('on', x === c));
  });
  form.material.addEventListener('input', () => $$('#mat .chip').forEach((x) => x.classList.toggle('on', x.dataset.mat === form.material.value)));
  $('#qc').addEventListener('click', (e) => { const c = e.target.closest('[data-cn]'); if (!c) return; form.color_name.value = c.dataset.cn; form.color_hex.value = c.dataset.ch; });
  $('#wt').addEventListener('click', (e) => { const c = e.target.closest('[data-w]'); if (c) setWeight(c.dataset.w); });
  form.manufacturer.addEventListener('change', () => {
    const m = state.manufacturers.find((x) => x.name.toLowerCase() === form.manufacturer.value.trim().toLowerCase());
    if (m && !tareTouched) tareInput.placeholder = m.empty_spool_weight ?? 'auto';
  });
  $('#opened').addEventListener('change', (e) => $('#openbox').classList.toggle('hidden', !e.target.checked));
  $('#fromscale')?.addEventListener('click', async () => {
    const sc = (await api('/scales'))[0];
    if (sc?.last_weight != null) { $('#gross').value = Math.round(sc.last_weight); toast(`${Math.round(sc.last_weight)} g overgenomen`); } else toast('Geen meting', true);
  });
  if (selected) select(selected); else updatePrice();

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const d = formData(form);
    const body = { ...d, prices_include_vat: inclVat };
    delete body.opened; delete body._print;
    body.quantity = body.quantity || 1;
    if (!d.opened) { delete body.gross_weight; delete body.remaining_weight; }
    if (selected) {
      body.filament_id = selected.id;
      if (body.spool_weight != null) body.spool_tare_override = body.spool_weight;
      delete body.spool_weight;
      delete body.min_stock;
    } else {
      if (!d.manufacturer || !d.material || !d.color_name) return toast('Vul merk, materiaal en kleur in (of kies een bestaand filament)', true);
      Object.assign(body, cmode.get());
      const known = state.manufacturers.some((x) => x.name.toLowerCase() === d.manufacturer.toLowerCase());
      if (!known && body.spool_weight != null) body.empty_spool_weight = body.spool_weight;
    }
    if (d.supplier) {
      const sup = new Set(JSON.parse(localStorage.getItem('fv_suppliers') || '[]')); sup.add(d.supplier);
      localStorage.setItem('fv_suppliers', JSON.stringify([...sup].slice(-20)));
    }
    localStorage.setItem('fv_last_loc', d.location_id ?? '');
    const res = await run(() => api('/spools/quick', { body }), (r) => `${r.length}× ${r[0].filament.label} toegevoegd`);
    if (scannedCode) await api('/barcodes', { body: { code: scannedCode, filament_id: res[0].filament_id, spool_kind: res[0].spool_kind } }).catch(() => {});
    localStorage.setItem('fv_print_after', form._print?.checked ? '1' : '0');
    if (form._print?.checked) await printLabels({ spool_ids: res.map((s) => s.id) }).catch(() => {});
    location.hash = `#/toevoegen?f=${res[0].filament_id}&t=${Date.now()}`;
  });
};

// ================================================================== filamenten
VIEWS.filamenten = async (view, params) => {
  await loadCats().catch(() => {});
  await loadRefs();
  const list = await api('/filaments');
  let onlyLow = params.get('low') === '1';
  view.innerHTML = `
    <div class="stack">
      <div class="row"><input type="search" id="fq" placeholder="Zoek filament of artikelcode" class="grow"><button class="btn ${onlyLow ? 'primary' : ''}" id="lowbtn">${icon('alert')} Bijbestellen</button></div>
      <div class="card list" id="fl"></div>
    </div>`;
  const draw = (q = '') => {
    const ql = q.toLowerCase();
    const rows = list.filter((f) => (!ql || f.label.toLowerCase().includes(ql) || (f.article_number || '').toLowerCase().includes(ql) || (f.spool_article_numbers || []).some((a) => a.toLowerCase().includes(ql))) && (!onlyLow || f.below_min));
    $('#fl').innerHTML = rows.map((f) => `<div class="item click" data-fid="${f.id}">${spoolVis(f, 100, 38)}
        <div class="grow"><div><b>${esc(f.name)}</b> <span class="muted">${esc(f.material)}</span></div>
        <div class="small muted">${f.article_number ? `<span class="code" style="padding:1px 5px">${esc(f.article_number)}</span> · ` : ''}${esc(f.manufacturer)} · ${f.count_new} nieuw · ${f.count_open} open · ${nf(f.remaining_g / 1000, 2)} kg${f.price_incl != null ? ` · ${eur(f.price_incl)}` : ''}</div></div>
        ${f.min_stock ? `<span class="badge ${f.below_min ? 'warn' : 'ok'}">${f.stock_count}/${f.min_stock}</span>` : ''}</div>`).join('')
      || `<div class="empty">${onlyLow ? 'Niets bij te bestellen 🎉' : 'Nog geen filamenten. Ze ontstaan automatisch bij het toevoegen van een rol.'}</div>`;
    $$('[data-fid]').forEach((el) => (el.onclick = () => editFilament(list.find((x) => x.id === Number(el.dataset.fid)))));
  };
  $('#fq').addEventListener('input', (e) => draw(e.target.value));
  $('#lowbtn').onclick = () => { onlyLow = !onlyLow; $('#lowbtn').classList.toggle('primary', onlyLow); draw($('#fq').value); };
  draw();
  if (params.get('f')) { const f = list.find((x) => x.id === Number(params.get('f'))); if (f) editFilament(f); }
};

const SPOOL_KINDS = [['refill', 'Refill'], ['herbruikbaar', 'Herbruikbare spoel'], ['vast', 'Vaste spoel']];
const SPOOL_KIND_NL = { refill: 'Refill', herbruikbaar: 'Herbruikbare spoel', vast: 'Vaste spoel' };
const SPOOL_KIND_HINT = {
  refill: 'Zonder spoel: zet hem op een lege herbruikbare spoel.',
  herbruikbaar: 'Spoel die je na gebruik bewaart voor een refill.',
  vast: 'Spoel gaat weg als de rol leeg is (karton of plastic).',
};
const kindPill = (k) => (k ? `<span class="pill">${k === 'refill' ? 'refill' : k === 'herbruikbaar' ? '♻ spoel' : 'vaste spoel'}</span>` : '');

const lvlHint = (min) => (Number(min) > 0 ? `Melding bij ${Number(min) - 1} of minder` : '0 = geen melding');

function editFilament(f) {
  const ed = can('editor');
  const vat = state.meta.vat_rate ?? 21;
  const sh = sheet(`${head(esc(f.name), `${esc(f.manufacturer)} · ${esc(f.material)} · ${f.stock_count ?? 0} op voorraad`, spoolVis(f, 100, 46))}
    <div class="row wrap" style="margin-bottom:12px">
      <a class="btn sm" href="#/voorraad?filament=${f.id}&status=alle" data-close>Toon rollen</a>
      ${ed ? `<a class="btn sm grad" href="#/toevoegen?f=${f.id}" data-close>${icon('plus')} Rol toevoegen</a>` : ''}
    </div>
    <form class="stack" id="f">
      <details class="section" open><summary>${icon('alert')} Minimumvoorraad en melding</summary><div class="stack">
        <div class="two">
          <label class="field"><span>Minimum (melding onder)</span><input type="number" name="min_stock" value="${f.min_stock}" min="0"><span class="hint" id="minhint">${lvlHint(f.min_stock)}</span></label>
          <label class="field"><span>Streefvoorraad</span><input type="number" name="target_stock" value="${f.target_stock || ''}" min="0" placeholder="zelfde als minimum"><span class="hint">Hoeveel je er wilt hebben na bijbestellen</span></label>
        </div>
        <div class="two">
          <label class="field"><span>Wat telt mee</span><select name="min_stock_mode"><option value="alle" ${f.min_stock_mode !== 'nieuw' ? 'selected' : ''}>Alle rollen (ook aangebroken)</option><option value="nieuw" ${f.min_stock_mode === 'nieuw' ? 'selected' : ''}>Alleen nieuwe rollen</option></select></label>
        </div>
        </div>
        <div class="small muted">Zakt de voorraad onder het minimum, dan krijg je één melding en komt het filament op de bestellijst: minimaal aanvullen tot het minimum, met het advies hoeveel je nodig hebt voor je streefvoorraad. Alles in één keer instellen kan bij <a href="#/inkoop?tab=niveaus" data-close>Inkoop → Voorraadniveaus</a>.</div>
      </div></details>
      <label class="field"><span>Merk</span><select name="manufacturer_id" data-num>${state.manufacturers.map((m) => `<option value="${m.id}" ${m.id === f.manufacturer_id ? 'selected' : ''}>${esc(m.name)}</option>`).join('')}</select></label>
      ${state.cats ? `<label class="field"><span>Categorie</span><select name="category_id" data-num><option value="">Automatisch op materiaal${f.category_id && !f.category_manual ? ` (${esc(catById(f.category_id).cat?.name || '')})` : ''}</option>${(state.cats.find((t) => t.kind === 'filament')?.children || []).map((c) => `<option value="${c.id}" ${f.category_manual && f.category_id === c.id ? 'selected' : ''}>${esc(c.name)}</option>`).join('')}</select></label>` : ''}
      <div class="two">
        <label class="field"><span>Materiaal</span><input type="text" name="material" value="${esc(f.material)}" list="matlist" required></label>
        <label class="field"><span>Kleur / naam</span><div class="row"><input type="text" name="name" value="${esc(f.name)}" required><input type="color" name="color_hex" value="${esc(f.color_hex)}"></div></label>
      </div>
      <div id="fcmode"></div>
      <details class="section" ${f.image_url ? 'open' : ''}><summary>🖼 Productafbeelding</summary><div class="stack">
        <div class="img-box">
          ${f.image_url ? `<span class="fimg"><img src="${esc(f.image_url)}" alt=""></span>` : '<div class="img-empty">geen<br>afbeelding</div>'}
          <div class="stack grow">
            <div class="small">${f.image_source === 'bambu' ? `✨ Automatisch: <b>${esc(f.image_match || '')}</b>` : f.image_source ? 'Zelf ingesteld (wordt niet automatisch vervangen)' : f.image_match ? `<span class="muted">Automatisch zoeken: ${esc(f.image_match)}</span>` : ''}</div>
            <div class="small muted">Bambu Lab-filament krijgt automatisch de foto van de juiste kleur (Instellingen → Algemeen → Weergave). Je kunt ook zelf een foto uploaden of een link plakken.</div>
            <a class="small" target="_blank" rel="noopener" href="https://www.google.com/search?tbm=isch&q=${encodeURIComponent(`${f.manufacturer} ${f.material} ${f.name} filament`)}">Zoek afbeelding van ${esc(f.manufacturer)} ${esc(f.material)} ${esc(f.name)} ↗</a>
          </div>
        </div>
        ${ed ? `<div class="row"><input type="text" id="imgurl" placeholder="https://… (afbeeldingslink)"><button type="button" class="btn" id="imgurlbtn">Ophalen</button></div>
        <div class="row wrap">${/bambu/i.test(f.manufacturer || '') ? '<button type="button" class="btn soft" id="imgauto">✨ Automatisch zoeken</button>' : ''}<label class="btn">Foto uploaden<input type="file" id="imgfile" accept="image/*" hidden></label>${f.image_url ? '<button type="button" class="btn danger" id="imgdel">Verwijderen</button>' : ''}</div>` : ''}
      </div></details>
      <datalist id="matlist">${state.meta.materials.map((m) => `<option value="${esc(m)}">`).join('')}</datalist>
      <div class="three">
        <label class="field"><span>Netto (g)</span><input type="number" name="net_weight" value="${f.net_weight}"></label>
        <label class="field"><span>Lege spoel (g)</span><input type="number" name="spool_weight" value="${f.spool_weight ?? ''}"></label>
        <label class="field"><span>Diameter</span><input type="number" step="0.01" name="diameter" value="${f.diameter}"></label>
      </div>
      <div class="three">
        <label class="field"><span>Nozzle °C</span><input type="number" name="nozzle_temp" value="${f.nozzle_temp ?? ''}"></label>
        <label class="field"><span>Bed °C</span><input type="number" name="bed_temp" value="${f.bed_temp ?? ''}"></label>
        <label class="field"><span>Dichtheid</span><input type="number" step="0.01" name="density" value="${f.density ?? ''}"></label>
      </div>
      <div class="three">
        <label class="field"><span>Standaardprijs incl.</span><div class="input-eur"><input type="number" step="0.01" id="pincl" value="${f.price_excl != null ? (f.price_excl * (1 + vat / 100)).toFixed(2) : ''}"></div></label>
        <label class="field"><span>excl. BTW</span><div class="input-eur"><input type="number" step="0.01" name="price_excl" id="pexcl" value="${f.price_excl ?? ''}"></div></label>
        <label class="field"><span>Artikel-/kleurcode</span><input type="text" name="article_number" value="${esc(f.article_number || '')}" placeholder="bv. 11400"></label>
      </div>
      <label class="field"><span>Bambu filament-ID</span><input type="text" name="bambu_info_idx" value="${esc(f.bambu_info_idx || '')}" placeholder="bv. GFA00 (automatisch bij RFID)"></label>
      <details class="section" ${f.rating || f.print_notes ? 'open' : ''}><summary>${icon('star')} Ervaring en printinstellingen</summary><div class="stack">
        <div class="field"><span>Beoordeling</span>${stars(f.rating, ed)}<input type="hidden" name="rating" value="${f.rating ?? ''}" data-num></div>
        <label class="field"><span>Snelheid / profiel</span><input type="text" name="print_speed" value="${esc(f.print_speed || '')}" placeholder="bv. 250 mm/s, Bambu PLA Basic-profiel"></label>
        <label class="field"><span>Notities over printen</span><textarea name="print_notes" rows="3" placeholder="Wat werkte goed? Temperatuur, koeling, plaat, lijm …">${esc(f.print_notes || '')}</textarea></label>
      </div></details>
      <details class="section"><summary>${icon('cart')} Webshop en prijs</summary><div class="stack">
        <label class="field"><span>Link naar product (webshop)</span><input type="url" name="shop_url" value="${esc(f.shop_url || '')}" placeholder="https://… (bij Bambu Lab automatisch)"></label>
        ${f.shop_price != null ? `<div class="small">Webshopprijs: <b>${eur(f.shop_price)}</b>${f.shop_compare_price > f.shop_price ? ` <span class="pill warn">aanbieding, was ${eur(f.shop_compare_price)}</span>` : ''} <button type="button" class="btn sm ghost" id="phist">Prijsverloop</button></div>` : '<div class="small muted">Met een link naar een Shopify-webshop (zoals die van Bambu Lab) controleert de app elke dag de prijs en meldt aanbiedingen.</div>'}
      </div></details>
      <label class="field"><span>Notitie</span><textarea name="notes" rows="2">${esc(f.notes || '')}</textarea></label>
      ${ed ? '<button class="btn primary block">Opslaan</button>' : ''}
      ${can('admin') ? '<button type="button" class="btn danger" id="fdel">Verwijderen / archiveren</button>' : ''}
    </form>`);
  const fcm = mountColorMode($('#fcmode', sh.body), $('[name=color_hex]', sh.body), { mode: f.color_mode, colors: f.color_hexes });
  if (ed) {
    const an = $('[name=article_number]', sh.body);
    an.setAttribute('data-scan', '');
    an.insertAdjacentHTML('afterend', '<div class="small" id="ebbhint" style="margin-top:4px"></div>');
    const isBambu = () => /bambu/i.test($('[name=manufacturer_id]', sh.body).selectedOptions[0]?.textContent || '');
    bindBambuCode(an, (b) => {
      if (!isBambu()) { $('#ebbhint', sh.body).innerHTML = '<span class="muted">Merk is geen Bambu Lab: kleur niet aangepast</span>'; return; }
      $('[name=name]', sh.body).value = b.color_name;
      $('[name=material]', sh.body).value = b.material;
      const ch = $('[name=color_hex]', sh.body);
      ch.value = b.color_hex; ch.dispatchEvent(new Event('input'));
      fcm.set(b.color_mode, b.color_hexes.length ? b.color_hexes : [b.color_hex]);
      if (!$('[name=bambu_info_idx]', sh.body).value && b.bambu_info_idx) $('[name=bambu_info_idx]', sh.body).value = b.bambu_info_idx;
    }, $('#ebbhint', sh.body));
  }
  $('[data-stars]', sh.body)?.addEventListener('click', (e) => {
    const b = e.target.closest('[data-star]'); if (!b) return;
    const v = Number(b.dataset.star) === Number($('[name=rating]', sh.body).value) ? '' : b.dataset.star;
    $('[name=rating]', sh.body).value = v;
    $$('[data-star]', sh.body).forEach((x) => x.classList.toggle('on', v && Number(x.dataset.star) <= Number(v)));
  });
  $('#phist', sh.body)?.addEventListener('click', async () => {
    const h = await api(`/filaments/${f.id}/prices`);
    const s2 = sheet(`${head('Prijsverloop', `${esc(f.material)} ${esc(f.name)}`)}<div class="card list pad0">${h.history.slice().reverse().map((p) => `<div class="item"><span class="grow">${fmtDate(p.time)}</span><b>${eur(p.price)}</b>${p.compare > p.price ? `<span class="small muted">&nbsp;(was ${eur(p.compare)})</span>` : ''}</div>`).join('') || '<div class="empty">Nog geen prijsgeschiedenis</div>'}</div>
      ${h.shop_url ? `<a class="btn block" style="margin-top:12px" target="_blank" rel="noopener" href="${esc(h.shop_url)}">${icon('cart')} Naar de webshop</a>` : ''}`);
  });
  const imgDone = (nf) => { toast('Afbeelding opgeslagen'); sh.close(); editFilament(nf); };
  $('#imgurlbtn', sh.body)?.addEventListener('click', async () => {
    const url = $('#imgurl', sh.body).value.trim(); if (!url) return;
    imgDone(await run(() => api(`/filaments/${f.id}/image-url`, { body: { url } })));
  });
  $('#imgfile', sh.body)?.addEventListener('change', async (e) => {
    const file = e.target.files[0]; if (!file) return;
    const fd = new FormData(); fd.append('file', file);
    imgDone(await run(() => api(`/filaments/${f.id}/image`, { body: fd })));
  });
  $('#imgauto', sh.body)?.addEventListener('click', async () => {
    const r = await run(() => api(`/filaments/${f.id}/image-auto`, { method: 'POST' }));
    toast(r.filament.image_url ? `Gevonden: ${r.result}` : r.result, !r.filament.image_url);
    sh.close(); editFilament(r.filament);
  });
  $('#imgdel', sh.body)?.addEventListener('click', async () => { const nf = await run(() => api(`/filaments/${f.id}/image`, { method: 'DELETE' }), 'Verwijderd'); sh.close(); editFilament(nf); });
  $('#pincl', sh.body).oninput = (e) => { const v = num(e.target.value); $('#pexcl', sh.body).value = v == null ? '' : (v / (1 + vat / 100)).toFixed(4); };
  $('#pexcl', sh.body).oninput = (e) => { const v = num(e.target.value); $('#pincl', sh.body).value = v == null ? '' : (v * (1 + vat / 100)).toFixed(2); };
  $('[name=min_stock]', sh.body)?.addEventListener('input', (e) => { $('#minhint', sh.body).textContent = lvlHint(e.target.value); });
  $('#f', sh.body).onsubmit = async (e) => {
    e.preventDefault();
    const d = formData(e.target);
    d.min_stock = d.min_stock ?? 0; d.target_stock = d.target_stock ?? 0; d.net_weight = d.net_weight ?? 1000; d.diameter = d.diameter ?? 1.75;
    Object.assign(d, fcm.get());
    await run(() => api(`/filaments/${f.id}`, { method: 'PUT', body: d }), 'Opgeslagen');
    sh.close(); render();
  };
  $('#fdel', sh.body)?.addEventListener('click', async () => {
    if (!(await confirmBox('Filament verwijderen? Als er nog rollen zijn wordt het gearchiveerd.'))) return;
    const r = await run(() => api(`/filaments/${f.id}`, { method: 'DELETE' }));
    if (r.archived) toast('Gearchiveerd (er zijn nog rollen)'); else undoToast('Filament verwijderd', r);
    sh.close(); render();
  });
}

// ================================================================== printers
VIEWS.printers = async (view, params) => {
  await loadRefs();
  let printers = await api('/printers');
  const draw = () => {
    view.innerHTML = `
      ${can('admin') ? `<div class="row" style="margin-bottom:12px"><button class="btn grad" id="addp">${icon('plus')} Printer toevoegen</button></div>` : ''}
      ${printers.length ? `<div class="grid wide">${printers.map(printerCard).join('')}</div>` : `
        <div class="card stack">
          <h3>Nog geen printers</h3>
          <div class="muted">Koppel je Bambu Lab-printers (X1, P1, A1, H2D …). De app ziet dan live welke rollen in de AMS zitten, koppelt ze automatisch aan je voorraad en meldt het als je een rol wisselt.</div>
          <ol class="small" style="margin:0;padding-left:18px;line-height:1.7">
            <li>Printer: Instellingen → WLAN → <b>LAN Only</b> aan en <b>Developer Mode</b> aan</li>
            <li>Noteer het <b>IP-adres</b>, de <b>access code</b> en het <b>serienummer</b></li>
            <li>Klik op <i>Printer toevoegen</i> en test de verbinding</li>
          </ol>
        </div>`}`;
    $('#addp')?.addEventListener('click', () => editPrinter());
    $$('[data-tray]').forEach((el) => el.addEventListener('click', () => {
      const [pid, slot] = el.dataset.tray.split('|');
      openTray(printers.find((p) => p.id === Number(pid)), slot, reload);
    }));
    $$('[data-pedit]').forEach((b) => (b.onclick = () => editPrinter(printers.find((p) => p.id === Number(b.dataset.pedit)))));
    $$('[data-camopen]').forEach((b) => (b.onclick = () => camSheet(printers.find((p) => p.id === Number(b.dataset.camopen)))));
    $$('[data-camtoggle]').forEach((b) => (b.onclick = (e) => { e.preventDefault(); const id = b.dataset.camtoggle; localStorage.setItem(`fv_cam_${id}`, camOn(id) ? '0' : '1'); draw(); }));
    printers.forEach((p) => { if ($(`[data-cam="${p.id}"]`)) camStart(p.id); });
    $$('[data-pstats]').forEach((b) => (b.onclick = (e) => { e.preventDefault(); printerDetail(printers.find((p) => p.id === Number(b.dataset.pstats)), reload); }));
    $$('[data-prefresh]').forEach((b) => (b.onclick = async () => { await run(() => api(`/printers/${b.dataset.prefresh}/refresh`, { method: 'POST' }), 'Status opgevraagd'); setTimeout(reload, 1500); }));
  };
  const reload = async () => { printers = await api('/printers'); if (!$('.backdrop')) draw(); };
  draw();
  every(5000, () => parseHash().route === 'printers' && reload().catch(() => {}));
  if (params.get('p') && !params.get('slot')) {
    const p = printers.find((x) => x.id === Number(params.get('p')));
    if (p) printerDetail(p, reload);
  }
  if (params.get('slot') && params.get('p')) {
    const p = printers.find((x) => x.id === Number(params.get('p')));
    if (p) openTray(p, params.get('slot'), reload);
  }
};

// tijd als 14:35, met 'morgen'/'za' als het niet vandaag is
function clockTime(iso, future = false) {
  const d = new Date(iso), now = new Date();
  const t = d.toLocaleTimeString(LOCALE, { hour: '2-digit', minute: '2-digit' });
  const days = Math.round((new Date(d.toDateString()) - new Date(now.toDateString())) / 86400000);
  if (days === 0) return t;
  if (days === 1 && future) return `morgen ${t}`;
  if (days === -1) return `gisteren ${t}`;
  return `${d.toLocaleDateString(LOCALE, { weekday: 'short', day: 'numeric', month: 'short' })} ${t}`;
}
const durTxt = (min) => (min == null ? '—' : min >= 60 ? `${Math.floor(min / 60)}u ${String(min % 60).padStart(2, '0')}m` : `${min} min`);

async function printerDetail(p, onChange = () => {}) {
  const sh = sheet('<div class="empty">Laden…</div>');
  let days = 30;
  const JOB = { klaar: ['ok', 'gelukt'], mislukt: ['warn', 'mislukt'], geannuleerd: ['', 'gestopt'], bezig: ['info', 'bezig'], onbekend: ['', 'onbekend'] };
  const draw = async () => {
    const [st, jobs, projs, pr] = await Promise.all([api(`/printers/${p.id}/stats?days=${days}`), api(`/printers/${p.id}/jobs?limit=40`),
      featOn('projecten') ? api('/projects').catch(() => []) : [], api('/printers').then((l) => l.find((x) => x.id === p.id)).catch(() => p)]);
    const pname = (id) => projs.find((x) => x.id === id)?.name;
    const c = st.counters;
    const buckets = st.days.map((d) => { const x = new Date(d); return { key: d, label: days <= 14 ? x.toLocaleDateString(LOCALE, { weekday: 'short' }) : `${x.getDate()}/${x.getMonth() + 1}` }; });
    sh.body.innerHTML = `${head(`${esc(p.name)}`, `${esc(p.model || '')}${c.since ? ` · geteld sinds ${new Date(c.since).toLocaleDateString(LOCALE)}` : ''}`)}
      <div class="pstats">
        <div><b>${nf(c.print_hours, 1)} u</b><span>printuren totaal${c.base_print_hours ? ' (incl. beginstand)' : ''}</span></div>
        <div><b>${nf(c.online_hours, 1)} u</b><span>aan (verbonden)</span></div>
        <div><b>${c.utilisation_pct != null ? `${c.utilisation_pct}%` : '—'}</b><span>van de tijd aan het printen</span></div>
        <div><b>${c.prints}</b><span>prints (${c.ok} gelukt)</span></div>
        <div><b>${c.success_pct != null ? `${c.success_pct}%` : '—'}</b><span>gelukt · ${c.failed} mislukt, ${c.cancelled} gestopt</span></div>
        <div><b>${durTxt(c.avg_print_min)}</b><span>gemiddelde printduur</span></div>
        ${c.grams ? `<div><b>${c.grams >= 1000 ? `${nf(c.grams / 1000, 2)} kg` : `${c.grams} g`}</b><span>filament (RFID-rollen)</span></div>` : ''}
      </div>
      <div class="chips" style="margin:14px 0 6px">${[7, 30, 90, 365].map((d) => `<a href="#" class="chip ${d === days ? 'on' : ''}" data-days="${d}">${d === 7 ? 'Week' : d === 30 ? 'Maand' : d === 90 ? '3 mnd' : 'Jaar'}</a>`).join('')}</div>
      <div class="card stack"><div class="small muted">Printuren per dag · ${nf(st.hours.reduce((a, b) => a + b, 0), 1)} u, ${st.prints.reduce((a, b) => a + b, 0)} prints</div>${statBars(buckets, st.hours, (v) => `${nf(v, 1)}u`)}</div>
      ${featOn('projecten') && can('editor') ? `<div class="card row wrap" style="margin-top:12px">${icon('folder')}<div class="grow"><b>Project</b><div class="small muted">Nieuwe prints van deze printer komen automatisch bij dit project.</div></div>
        <select id="pproj" style="max-width:220px"><option value="">— geen —</option>${projs.filter((x) => x.status === 'actief').map((x) => `<option value="${x.id}" ${pr?.project_id === x.id ? 'selected' : ''}>${esc(x.name)}</option>`).join('')}<option value="new">+ Nieuw project…</option></select></div>` : ''}
      <h2>Laatste prints</h2>
      <div class="card list pad0">${jobs.map((j) => `<div class="item"><div class="grow" style="min-width:0"><b class="ell" style="display:block">${esc(j.file || 'Print')}</b>${featOn('projecten') ? `<a href="#" class="small" data-jp="${j.id}">${j.project_id ? `${icon('folder')} ${esc(pname(j.project_id) || 'project')}` : (can('editor') ? '+ project' : '')}</a>` : ''}<div class="small muted">${clockTime(j.started_at)} · ${durTxt(j.minutes)}${j.total_layers ? ` · ${j.total_layers} lagen` : ''}${j.grams ? ` · ${g(j.grams)}` : ''}${j.error ? ` · fout ${esc(j.error)}` : ''}</div>${j.cost_total != null ? `<div class="small"><b>${eur(j.cost_total)}</b> <span class="muted">(filament ${j.cost_filament != null ? eur(j.cost_filament) : '—'} · stroom ${j.cost_energy != null ? eur(j.cost_energy) : '—'})</span></div>` : ''}</div><span class="pill ${JOB[j.status]?.[0] || ''}">${JOB[j.status]?.[1] || esc(j.status)}</span></div>`).join('') || '<div class="empty">Nog geen prints geregistreerd. Ze verschijnen hier vanaf nu automatisch.</div>'}</div>
      ${can('admin') ? `<details class="section" style="margin-top:12px"><summary>Urenteller instellen</summary><form class="stack" id="cnt">
        <div class="small muted">De app telt de uren zelf vanaf het moment dat de printer gekoppeld is. Wil je het totaal laten kloppen met de printer? Vul de printuren in die de printer zelf toont (Bambu: Instellingen → Apparaat → Printtijd, of in Bambu Handy).</div>
        <label class="field"><span>Printuren volgens de printer</span><input type="number" step="0.1" min="0" name="base_print_hours" value="${c.print_hours}"></label>
        <div class="row"><button class="btn grad grow">Opslaan</button><button type="button" class="btn danger" id="creset">Tellers op nul</button></div></form></details>` : ''}`;
    $$('[data-days]', sh.body).forEach((a) => (a.onclick = (e) => { e.preventDefault(); days = Number(a.dataset.days); draw(); }));
    $('#pproj', sh.body)?.addEventListener('change', async (e) => {
      let v = e.target.value;
      if (v === 'new') { const n = await newProject(); if (!n) { e.target.value = pr?.project_id || ''; return; } v = n.id; }
      await run(() => api(`/printers/${p.id}/project`, { method: 'PUT', body: { project_id: v ? Number(v) : null } }), v ? 'Project gekoppeld' : 'Ontkoppeld');
      draw();
    });
    $$('[data-jp]', sh.body).forEach((a) => (a.onclick = async (e) => {
      e.preventDefault();
      if (!can('editor')) { const j = jobs.find((x) => x.id === Number(a.dataset.jp)); if (j?.project_id) location.hash = `#/projecten?id=${j.project_id}`; return; }
      const j = jobs.find((x) => x.id === Number(a.dataset.jp));
      const ps = sheet(`${head('Print bij project', esc(j.file || 'Print'))}<div class="card list pad0">${projs.map((x) => `<a class="item click" href="#" data-pp="${x.id}">${icon('folder')}<span class="grow">${esc(x.name)}${x.status === 'klaar' ? ' <span class="muted small">(klaar)</span>' : ''}</span>${x.id === j.project_id ? '✓' : ''}</a>`).join('')}
        <a class="item click" href="#" data-pp="new">${icon('plus')}<span class="grow">Nieuw project…</span></a>${j.project_id ? `<a class="item click" href="#" data-pp="">${icon('trash')}<span class="grow">Uit project halen</span></a>` : ''}</div>`);
      $$('[data-pp]', ps.body).forEach((b) => (b.onclick = async (ev) => {
        ev.preventDefault();
        let v = b.dataset.pp;
        if (v === 'new') { const n = await newProject(); if (!n) return; v = n.id; }
        await run(() => api(`/printjobs/${j.id}/project`, { method: 'PUT', body: { project_id: v ? Number(v) : null } }), 'Opgeslagen');
        ps.close(); draw();
      }));
    }));
    $('#cnt', sh.body)?.addEventListener('submit', async (e) => { e.preventDefault(); await run(() => api(`/printers/${p.id}/counters`, { method: 'PUT', body: { base_print_hours: num(e.target.base_print_hours.value) } }), 'Urenteller bijgewerkt'); draw(); onChange(); });
    $('#creset', sh.body)?.addEventListener('click', async () => { if (!(await confirmBox('Uren- en printtellers op nul zetten? De printgeschiedenis blijft staan.'))) return; await run(() => api(`/printers/${p.id}/counters`, { method: 'PUT', body: { reset: true } }), 'Op nul gezet'); draw(); onChange(); });
  };
  draw();
}

// ------------------------------------------------------------------ camera
// Eén lus per printer die alle <img data-cam="id"> bijwerkt zolang er een op het scherm staat.
const CAM = {};
function camStart(pid) {
  const c = (CAM[pid] ||= { seq: 0, url: null, running: false, err: null, at: 0 });
  if (c.running) return;
  c.running = true;
  (async () => {
    while ($(`[data-cam="${pid}"]`)) {
      try {
        const res = await fetch(`api/printers/${pid}/camera.jpg?after=${c.seq}`, { headers: state.token && !INGRESS ? { Authorization: `Bearer ${state.token}` } : {}, cache: 'no-store' });
        if (!res.ok) {
          let msg = `Fout ${res.status}`;
          try { msg = (await res.json()).detail || msg; } catch { /* */ }
          throw new Error(msg);
        }
        const blob = await res.blob();
        c.seq = Number(res.headers.get('X-Frame-Seq')) || c.seq + 1;
        const old = c.url;
        c.url = URL.createObjectURL(blob);
        c.err = null; c.at = Date.now();
        $$(`[data-cam="${pid}"]`).forEach((img) => { img.src = c.url; img.closest('.cam')?.classList.add('live'); });
        $$(`[data-camerr="${pid}"]`).forEach((e) => (e.textContent = ''));
        if (old) setTimeout(() => URL.revokeObjectURL(old), 2000);
        await new Promise((r) => setTimeout(r, 400));
      } catch (e) {
        c.err = e.message;
        $$(`[data-camerr="${pid}"]`).forEach((x) => (x.textContent = e.message));
        $$(`[data-cam="${pid}"]`).forEach((img) => img.closest('.cam')?.classList.remove('live'));
        await new Promise((r) => setTimeout(r, 4000));
      }
    }
    c.running = false;
  })();
}
const camOn = (id) => localStorage.getItem(`fv_cam_${id}`) !== '0';
const camBox = (p, big = false) => `<div class="cam ${big ? 'big' : ''} ${CAM[p.id]?.url ? 'live' : ''}" ${big ? '' : `data-camopen="${p.id}"`}>
  <img data-cam="${p.id}" alt="Camera ${esc(p.name)}" ${CAM[p.id]?.url ? `src="${CAM[p.id].url}"` : ''}>
  <span class="cam-badge">● LIVE</span><span class="cam-err" data-camerr="${p.id}">${esc(CAM[p.id]?.err || 'Camera starten…')}</span></div>`;
function camSheet(p) {
  const sh = sheet(`${head(`${esc(p.name)} · camera`, 'Ongeveer één beeld per seconde (Bambu Lab)')}${camBox(p, true)}`);
  camStart(p.id);
  return sh;
}

function printerCard(p) {
  const l = p.live || {};
  const running = l.gcode_state === 'RUNNING' || l.gcode_state === 'PAUSE';
  const mins = l.remaining_min;
  const rest = mins != null ? (mins >= 60 ? `${Math.floor(mins / 60)}u ${mins % 60}m` : `${mins} min`) : '';
  const statusTxt = p.enabled ? (p.online ? (l.state_nl || 'Online') : (p.status || 'Verbinden…')) : 'Koppeling uit';
  return `<div class="card stack">
    <div class="printer-head">
      <div class="printer-icon">${icon('printer')}</div>
      <div class="grow"><h3>${esc(p.name)} <span class="muted small" style="font-weight:500">${esc(p.model || '')}</span></h3>
        <div class="small muted"><span class="dot ${p.online ? 'on' : (p.enabled ? 'warn' : '')}"></span> ${esc(statusTxt)}</div></div>
      ${can('editor') ? `<button class="icon-btn" data-prefresh="${p.id}" title="Status vernieuwen">${icon('refresh')}</button>` : ''}
      ${can('admin') ? `<button class="icon-btn" data-pedit="${p.id}" title="Instellingen">${icon('gear')}</button>` : ''}
    </div>
    ${p.camera && p.camera !== 'niet_ondersteund' && p.enabled && camOn(p.id) ? camBox(p) : ''}
    ${running ? `<div><div class="row between small"><span class="muted" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(l.file || '')}</span><b class="num" style="font-size:18px">${l.progress ?? 0}%</b></div>
      <div class="progress big" style="margin-top:6px"><i style="width:${l.progress || 0}%"></i></div>
      <div class="eta"><span class="muted">${l.started_at ? `gestart ${clockTime(l.started_at)}` : ''}${l.layer ? `${l.started_at ? ' · ' : ''}laag ${l.layer}/${l.total_layers}` : ''}</span>
        <span>${rest ? `nog ${rest}` : ''}${l.eta ? ` · klaar <b>${clockTime(l.eta, true)}</b>` : ''}${l.gcode_state === 'PAUSE' ? ' · <b>gepauzeerd</b>' : ''}</span></div></div>` : ''}
    ${p.online ? `<div class="temps"><span>Nozzle <b class="num">${l.nozzle_temp != null ? Math.round(l.nozzle_temp) : '—'}°</b></span><span>Bed <b class="num">${l.bed_temp != null ? Math.round(l.bed_temp) : '—'}°</b></span>${l.chamber_temp ? `<span>Kamer <b class="num">${Math.round(l.chamber_temp)}°</b></span>` : ''}</div>` : ''}
    ${p.counters ? `<div class="row wrap small muted" style="gap:12px">
      <span><b>${nf(p.counters.print_hours, 0)}</b> printuren</span><span><b>${p.counters.prints}</b> prints${p.counters.success_pct != null ? ` · ${p.counters.success_pct}% gelukt` : ''}</span>
      ${p.camera && p.camera !== 'niet_ondersteund' && p.enabled ? `<a href="#" data-camtoggle="${p.id}">${camOn(p.id) ? 'Camera verbergen' : 'Camera tonen'}</a>` : ''}
      <a href="#" class="grow" style="text-align:right" data-pstats="${p.id}">Statistieken ›</a></div>` : ''}
    ${p.units.map((u) => `<div class="ams">
        <div class="ams-head"><span>${u.type === 'ext' ? 'Externe spoel' : u.type === 'ams_ht' ? `AMS HT ${u.unit.slice(2)}` : `AMS ${u.unit.slice(3)}`}</span>${u.humidity ? `<span>vocht ${esc(u.humidity)}</span>` : ''}</div>
        <div class="trays">${u.trays.map((t) => trayTile(p, t, l.active_slot)).join('')}</div>
      </div>`).join('') || (p.enabled ? '<div class="small muted">Wacht op AMS-gegevens van de printer…</div>' : '')}
  </div>`;
}

function trayTile(p, t, active) {
  const pct = t.spool ? t.spool.remaining_pct : (t.remain ?? 100);
  const unlinked = !t.empty && !t.spool;
  const title = t.empty ? 'Leeg' : (t.spool ? `${t.spool.filament.name}` : (t.sub_brand || t.material));
  const sub = t.empty ? '&nbsp;' : (t.spool ? `${g(t.spool.remaining_weight)}` : 'niet gekoppeld');
  return `<div class="tray ${t.slot === active ? 'active' : ''} ${unlinked ? 'unlinked' : ''}" data-tray="${p.id}|${esc(t.slot)}">
    <span class="slotno">${t.position}</span>${t.rfid ? '<span class="rfid" title="RFID">◉</span>' : ''}
    <div style="display:grid;place-items:center">${t.spool ? spoolVis(t.spool.filament, pct, 52) : spoolSvg(t.color_hex, pct, 52, { empty: t.empty, dashed: t.empty })}</div>
    <div class="mat">${esc(t.empty ? '—' : (t.sub_brand || t.material || ''))}</div>
    <div class="sub">${t.empty ? 'leeg' : esc(title)}</div>
    <div class="sub">${sub}</div>
  </div>`;
}

async function openTray(p, slot, onChange) {
  const t = p.units.flatMap((u) => u.trays).find((x) => x.slot === slot);
  if (!t) return;
  const sh = sheet('<div class="empty">Laden…</div>');
  const draw = async () => {
    const cands = !t.empty ? await api(`/printers/${p.id}/trays/${encodeURIComponent(slot)}/candidates`).catch(() => []) : [];
    sh.body.innerHTML = `${head(`${esc(p.name)} · ${esc(t.label)}`, t.empty ? 'Leeg slot' : `${esc(t.sub_brand || t.material)} ${t.rfid ? '· RFID' : ''}${t.remain != null ? ` · ${t.remain}% volgens printer` : ''}`, spoolSvg(t.color_hex, t.spool ? t.spool.remaining_pct : t.remain ?? 100, 48, { empty: t.empty }))}
      ${t.spool ? `<h2>Gekoppelde rol</h2><div id="linked">${spoolCard(t.spool)}</div>
        ${can('editor') ? `<div class="row wrap" style="margin-top:10px"><button class="btn" id="weigh">${icon('scale')} Rol wegen</button><button class="btn danger" id="unlink">Ontkoppelen</button></div>` : ''}` : ''}
      ${!t.empty && can('editor') ? `
        <h2>${t.spool ? 'Andere rol koppelen' : 'Welke rol zit hier in?'}</h2>
        <div class="card list">${cands.map((s) => `<div class="item click" data-link="${s.id}">${spoolVis(s.filament, s.remaining_pct, 36)}
          <div class="grow"><b>#${s.id} ${esc(s.filament.name)}</b> <span class="muted">${esc(s.filament.material)}</span><div class="small muted">${esc(s.filament.manufacturer)} · ${g(s.remaining_weight)} · ${esc(s.location?.path || 'geen locatie')}</div></div>
          ${s.color_distance < 60 ? '<span class="badge ok">past</span>' : ''}</div>`).join('') || '<div class="empty">Geen passende rollen op voorraad gevonden</div>'}</div>
        <button class="btn soft block" id="create" style="margin-top:10px">${icon('plus')} Nieuwe rol aanmaken met deze gegevens</button>` : ''}
      ${t.empty ? '<div class="card empty">Dit slot is leeg. Zodra je een rol plaatst, ziet de app dat automatisch.</div>' : ''}`;
    $$('[data-link]', sh.body).forEach((el) => (el.onclick = async () => {
      await run(() => api(`/printers/${p.id}/trays/${encodeURIComponent(slot)}`, { method: 'PUT', body: { spool_id: Number(el.dataset.link) } }), (r) => r.message);
      sh.close(); onChange();
    }));
    $('#unlink', sh.body)?.addEventListener('click', async () => {
      await run(() => api(`/printers/${p.id}/trays/${encodeURIComponent(slot)}`, { method: 'PUT', body: { spool_id: null } }), 'Ontkoppeld');
      sh.close(); onChange();
    });
    $('#create', sh.body)?.addEventListener('click', async () => {
      await run(() => api(`/printers/${p.id}/trays/${encodeURIComponent(slot)}/create-spool`, { method: 'POST' }), (r) => r.message);
      sh.close(); onChange();
    });
    $('#weigh', sh.body)?.addEventListener('click', () => { sh.close(); openSpool(t.spool.id, onChange); });
    $('#linked [data-spool]', sh.body)?.addEventListener('click', () => { sh.close(); openSpool(t.spool.id, onChange); });
  };
  draw();
}

async function editPrinter(p = { enabled: true, model: 'P1S' }) {
  const models = await api('/printers/models');
  const sh = sheet(`${head(p.id ? 'Printer instellen' : 'Printer toevoegen', 'Bambu Lab via LAN (MQTT)')}
    <form class="stack" id="f">
      <div class="two">
        <label class="field"><span>Naam</span><input type="text" name="name" value="${esc(p.name || '')}" placeholder="bv. P1S werkplaats" required></label>
        <label class="field"><span>Model</span><select name="model">${models.map((m) => `<option ${m === p.model ? 'selected' : ''}>${m}</option>`).join('')}</select></label>
      </div>
      <div class="two">
        <label class="field"><span>IP-adres</span><input type="text" name="host" value="${esc(p.host || '')}" placeholder="192.168.1.60" required></label>
        <label class="field"><span>Serienummer</span><input type="text" name="serial" value="${esc(p.serial || '')}" placeholder="01P00A..." required></label>
      </div>
      <label class="field"><span>Access code ${p.has_access_code ? '(ingesteld, leeg laten = ongewijzigd)' : ''}</span><input type="password" name="access_code" autocomplete="off" ${p.id ? '' : 'required'}>
        <span class="hint">Printer: Instellingen → WLAN → LAN Only (aan) → Access Code. Zet ook Developer Mode aan.</span></label>
      <label class="field"><span>Gemiddeld verbruik tijdens printen (W)</span><input type="number" name="power_w" min="0" max="3000" value="${p.power_w ?? ''}" placeholder="standaard ${p.power_default ?? 100} W">
        <span class="hint">Voor de stroomkosten per print. Stroomprijs stel je in bij Instellingen → Algemeen.</span></label>
      <label class="row"><input type="checkbox" name="enabled" ${p.enabled ? 'checked' : ''}> Koppeling actief</label>
      <input type="hidden" name="vendor" value="bambulab">
      <div class="card small hidden" id="testres"></div>
      <div class="two"><button type="button" class="btn" id="test">Verbinding testen</button><button class="btn primary">Opslaan</button></div>
      ${p.id ? '<button type="button" class="btn danger" id="pdel">Printer verwijderen</button>' : ''}
    </form>`);
  const form = $('#f', sh.body);
  $('#test', sh.body).onclick = async () => {
    const d = formData(form);
    const box = $('#testres', sh.body);
    box.classList.remove('hidden'); box.innerHTML = 'Verbinden met printer… (max. 12 seconden)';
    try {
      const r = await api('/printers/test', { body: { host: d.host, serial: d.serial, access_code: d.access_code, printer_id: p.id || null } });
      box.innerHTML = `${r.ok ? '✅' : '❌'} ${esc(r.message)}${r.state ? `<div class="muted">Status: ${esc(r.state.state_nl)}</div>` : ''}`;
    } catch (e) { box.innerHTML = `❌ ${esc(e.message)}`; }
  };
  form.onsubmit = async (e) => {
    e.preventDefault();
    const d = formData(form);
    await run(() => api(p.id ? `/printers/${p.id}` : '/printers', { method: p.id ? 'PUT' : 'POST', body: d }), 'Opgeslagen');
    state.meta = await api('/meta');
    sh.close(); if (!p.id && parseHash().route !== 'printers') location.hash = '#/printers'; else render();
  };
  $('#pdel', sh.body)?.addEventListener('click', async () => {
    if (!(await confirmBox('Printer verwijderen? Rollen gaan terug naar hun vorige locatie.'))) return;
    await run(() => api(`/printers/${p.id}`, { method: 'DELETE' }), 'Verwijderd');
    state.meta = await api('/meta');
    sh.close(); render();
  });
}

// ================================================================== meldingen
const NOTIF_ICON = { low_stock: 'alert', almost_empty: 'alert', tray_changed: 'swap', tray_unknown: 'swap', scale_weighed: 'scale', print_finished: 'printer', printer_offline: 'printer', system: 'gear' };

VIEWS.meldingen = async (view) => {
  const r = await api('/notifications?limit=100');
  if (!r.enabled) {
    view.innerHTML = `<div class="card empty">Meldingen in de app staan uit.<br><br><a class="btn" href="#/instellingen?tab=meldingen">Aanzetten in Instellingen</a></div>`;
    return;
  }
  view.innerHTML = `
    <div class="row between" style="margin-bottom:12px"><span class="muted small">${r.unread} ongelezen</span>
      <div class="row"><a class="btn sm" href="#/instellingen?tab=meldingen">Instellen</a><button class="btn sm" id="readall">${icon('check')} Alles gelezen</button></div></div>
    <div class="card pad0">${r.items.map((n) => `
      <div class="notif ${n.read ? '' : 'unread'}" data-nid="${n.id}">
        <div class="nic ${n.level === 'warn' ? 'warn' : ''}">${icon(NOTIF_ICON[n.type] || 'bell')}</div>
        <div class="grow">
          <div class="row between"><span class="t">${esc(n.title)}</span><span class="tiny muted" style="white-space:nowrap">${ago(n.created_at)}</span></div>
          ${n.message ? `<div class="small" style="margin-top:3px">${esc(n.message)}</div>` : ''}
          ${n.resolved_at ? `<div class="tiny muted" style="margin-top:4px">✓ Afgehandeld door ${esc(n.resolved_by || '')}</div>` : ''}
          ${n.actions.length && !n.resolved_at ? `<div class="acts">${n.actions.map((a, i) => a.url
            ? `<a class="btn sm" href="${esc(a.url)}">${esc(a.label)}</a>`
            : `<button class="btn sm ${i === 0 ? 'primary' : ''}" data-act="${n.id}|${esc(a.id)}">${esc(a.label)}</button>`).join('')}</div>` : ''}
        </div>
      </div>`).join('') || '<div class="empty">Geen meldingen</div>'}</div>`;
  $('#readall').onclick = async () => { await api('/notifications/read-all', { method: 'POST' }); state.unread = 0; render(); };
  $$('[data-act]').forEach((b) => (b.onclick = async (e) => {
    e.stopPropagation();
    const [nid, aid] = b.dataset.act.split('|');
    await run(() => api(`/notifications/${nid}/actions/${encodeURIComponent(aid)}`, { method: 'POST' }), (x) => x.message || 'Uitgevoerd');
    pollUnread(); render();
  }));
  // zichtbaar = gelezen
  const unread = r.items.filter((n) => !n.read).map((n) => n.id);
  setTimeout(async () => { for (const id of unread) await api(`/notifications/${id}/read`, { method: 'POST' }).catch(() => {}); pollUnread(); }, 1500);
};

// ================================================================== locaties
VIEWS.locaties = async (view) => {
  await loadRefs();
  const boxes = Object.fromEntries((await api('/drybox').catch(() => [])).map((b) => [b.id, b]));
  const kinds = { opslag: 'Opslag', droogbox: 'Droogbox', printer: 'Printer (extern)', ams: 'AMS-slot' };
  const ed = can('editor');
  const users = can('admin') ? await api('/users').catch(() => []) : [];
  const storage = state.locations.filter((l) => !['ams', 'printer'].includes(l.kind));
  const prn = state.locations.filter((l) => ['ams', 'printer'].includes(l.kind));
  const mains = storage.filter((l) => !l.parent_id);
  const cnt = (n, i) => [n ? `${n} ${n === 1 ? 'rol' : 'rollen'}` : '', i ? `${i} ${i === 1 ? 'artikel' : 'artikelen'}` : ''].filter(Boolean).join(' · ') || 'leeg';
  const row = (l, sub = false) => `
      <div class="item ${sub ? 'sub' : ''}">${sub ? '' : `<span class="cat-ic sm">${icon(l.kind === 'droogbox' ? 'drop' : 'home')}</span>`}
        <div class="grow"><a href="#/voorraad?loc=${l.id}"><b>${esc(l.name)}</b></a>
          <div class="small muted">${kinds[l.kind] || l.kind}${!sub && l.owner ? ` · eigenaar <b>${esc(l.owner)}</b>` : ''} · ${cnt(sub ? l.spool_count : l.total_spools, sub ? l.item_count : l.total_items)}</div></div>
        ${boxes[l.id] ? `<span class="pill ${boxes[l.id].too_humid ? 'warn' : 'ok'}" title="${boxes[l.id].sensor_at ? `bijgewerkt ${ago(boxes[l.id].sensor_at)}` : 'nog geen meting'}">${boxes[l.id].humidity != null ? `${nf(boxes[l.id].humidity, 0)}%` : '—'}${boxes[l.id].temperature != null ? ` · ${nf(boxes[l.id].temperature, 1)}°C` : ''}</span>` : ''}
        ${ed && l.kind === 'droogbox' && featOn('droogbox') ? `<button class="icon-btn sm" data-sens="${l.id}" title="Sensoren uit Home Assistant">${icon('drop')}</button>` : ''}
        ${ed && !l.printer_id ? `${sub ? '' : `<button class="icon-btn sm" data-addsub="${l.id}" title="Sublocatie toevoegen">${icon('plus')}</button>`}<button class="btn sm ghost" data-lid="${l.id}">Wijzig</button>` : ''}</div>`;
  view.innerHTML = `
    ${ed ? `<div class="row" style="margin-bottom:12px"><button class="btn grad" id="newloc">${icon('plus')} Hoofdlocatie</button></div>` : ''}
    <div class="small muted" style="margin-bottom:10px">Een <b>hoofdlocatie</b> is bijvoorbeeld een huis of werkplaats, met een eigenaar. Daaronder maak je <b>sublocaties</b> zoals kasten of droogboxen. Voorraad in een hoofdlocatie met eigenaar kan alleen door die eigenaar of een beheerder worden gewijzigd.</div>
    ${mains.map((m) => `<div class="card list pad0" style="margin-bottom:12px">${row(m)}${storage.filter((c) => c.parent_id === m.id).map((c) => row(c, true)).join('')}</div>`).join('') || '<div class="card empty">Geen locaties</div>'}
    ${prn.length ? `<h2>In printers (automatisch)</h2><div class="card list">${prn.map((l) => row(l, true)).join('')}</div>` : ''}`;
  const edit = (l = { name: '', kind: 'opslag', sort: 0, parent_id: null }) => {
    const isMain = !l.parent_id;
    const others = mains.filter((m) => m.id !== l.id);
    const sh = sheet(`${head(l.id ? 'Locatie wijzigen' : l.parent_id ? `Nieuwe sublocatie in ${esc(state.locations.find((x) => x.id === l.parent_id)?.name || '')}` : 'Nieuwe hoofdlocatie')}
      <form class="stack" id="f">
        <label class="field"><span>Naam</span><input type="text" name="name" value="${esc(l.name)}" required placeholder="${isMain ? 'bv. Thuis Eugene' : 'bv. Kast X'}"></label>
        <div class="two">
          <label class="field"><span>Soort</span><select name="kind">${['opslag', 'droogbox'].map((k) => `<option value="${k}" ${k === l.kind ? 'selected' : ''}>${kinds[k]}</option>`).join('')}</select></label>
          <label class="field"><span>Volgorde</span><input type="number" name="sort" value="${l.sort ?? 0}"></label>
        </div>
        <label class="field"><span>Valt onder</span><select name="parent_id" data-num id="par"><option value="">— niets: dit is een hoofdlocatie —</option>${others.map((m) => `<option value="${m.id}" ${l.parent_id === m.id ? 'selected' : ''}>${esc(m.name)}</option>`).join('')}</select></label>
        ${can('admin') ? `<label class="field" id="ownf"><span>Eigenaar</span><select name="owner_user_id" data-num><option value="">Geen (iedereen met bewerkrechten)</option>${users.map((u) => `<option value="${u.id}" ${l.owner_user_id === u.id ? 'selected' : ''}>${esc(u.display_name || u.username)}</option>`).join('')}</select></label>` : ''}
        <button class="btn primary block">Opslaan</button>
        ${l.id && can('admin') ? '<button type="button" class="btn danger" id="ldel">Verwijderen</button>' : ''}
      </form>`);
    const toggleOwner = () => $('#ownf', sh.body)?.classList.toggle('hidden', !!$('#par', sh.body).value);
    $('#par', sh.body).onchange = toggleOwner; toggleOwner();
    $('#f', sh.body).onsubmit = async (e) => {
      e.preventDefault();
      const d = { ...formData(e.target), printer_id: null, slot: null };
      d.sort = d.sort ?? 0;
      if (!can('admin')) d.owner_user_id = l.owner_user_id ?? null;
      await run(() => api(l.id ? `/locations/${l.id}` : '/locations', { method: l.id ? 'PUT' : 'POST', body: d }), 'Opgeslagen');
      sh.close(); render();
    };
    $('#ldel', sh.body)?.addEventListener('click', async () => {
      if (!(await confirmBox('Locatie verwijderen? Rollen en artikelen blijven bestaan zonder locatie; sublocaties worden zelfstandig.'))) return;
      const r = await run(() => api(`/locations/${l.id}`, { method: 'DELETE' })); undoToast('Locatie verwijderd', r); sh.close(); render();
    });
  };
  $('#newloc')?.addEventListener('click', () => edit({ name: '', kind: 'opslag', sort: 0, parent_id: null, owner_user_id: state.me?.id }));
  $$('[data-addsub]').forEach((b) => (b.onclick = () => edit({ name: '', kind: 'opslag', sort: 0, parent_id: Number(b.dataset.addsub) })));
  $$('[data-lid]').forEach((b) => (b.onclick = () => edit(state.locations.find((x) => x.id === Number(b.dataset.lid)))));
  $$('[data-sens]').forEach((b) => (b.onclick = () => sensorSheet(state.locations.find((x) => x.id === Number(b.dataset.sens)), boxes[Number(b.dataset.sens)])));
};

async function sensorSheet(l, cur = {}) {
  const sh = sheet(`${head(`${esc(l.name)}: sensoren`, 'Luchtvochtigheid en temperatuur uit Home Assistant')}<div class="empty">Sensoren ophalen…</div>`);
  let r;
  try { r = await api('/ha/sensors'); } catch (e) { sh.body.innerHTML = `${head(`${esc(l.name)}: sensoren`)}<div class="card warn-t">${esc(e.message)}</div>`; return; }
  if (!r.configured) {
    sh.body.innerHTML = `${head(`${esc(l.name)}: sensoren`)}<div class="card stack"><div>Home Assistant is nog niet gekoppeld.</div>
      <div class="small muted">Vul bij Instellingen → Home Assistant het adres en een langdurig toegangstoken in. In de Home Assistant-add-on gaat dit vanzelf.</div>
      ${can('admin') ? '<a class="btn primary" href="#/instellingen?tab=ha">Naar instellingen</a>' : ''}</div>`;
    return;
  }
  const opts = (kind, val) => `<option value="">— geen —</option>${r.sensors.filter((x) => x.kind === kind).map((x) => `<option value="${esc(x.entity_id)}" ${x.entity_id === val ? 'selected' : ''}>${esc(x.name)} (${esc(x.state)}${esc(x.unit || '')})</option>`).join('')}`;
  sh.body.innerHTML = `${head(`${esc(l.name)}: sensoren`, 'Luchtvochtigheid en temperatuur uit Home Assistant')}
    <form class="stack" id="sf">
      <label class="field"><span>Luchtvochtigheid</span><select name="humidity_entity">${opts('humidity', cur?.humidity_entity)}</select></label>
      <label class="field"><span>Temperatuur</span><select name="temp_entity">${opts('temperature', cur?.temp_entity)}</select></label>
      <label class="field"><span>Waarschuwen boven (% luchtvochtigheid)</span><input type="number" name="humidity_max" min="1" max="100" value="${cur?.humidity_max ?? 30}">
        <span class="hint">Voor de meeste filamenten is onder 20–30% goed; nylon en TPU liever onder 15%.</span></label>
      <button class="btn primary block">Opslaan</button></form>`;
  $('#sf', sh.body).onsubmit = async (e) => {
    e.preventDefault();
    const d = formData(e.target);
    const res = await run(() => api(`/locations/${l.id}/sensors`, { method: 'PUT', body: d }), 'Opgeslagen');
    sh.close(); render();
    if (res?.humidity != null) toast(`${l.name}: ${nf(res.humidity, 0)}% luchtvochtigheid`);
  };
}

// ================================================================== vrienden
const swatchOf = (x) => colorBg({ color_hex: x.color_hex, color_hexes: x.color_hexes, color_mode: x.color_mode });
function scopePicker(scope = { all: true }, id = 'scp') {
  const tops = (state.cats || []).map((c) => ({ id: c.id, name: c.name, icon: c.icon }));
  return `<div class="stack" id="${id}">
    <label class="row small"><input type="radio" name="${id}_m" value="all" ${scope.all !== false ? 'checked' : ''}> Alles</label>
    <label class="row small"><input type="radio" name="${id}_m" value="some" ${scope.all === false ? 'checked' : ''}> Alleen:</label>
    <div class="chips" data-scopecats>${tops.map((c) => `<button type="button" class="chip ${scope.all === false && (scope.categories || []).includes(c.id) ? 'on' : ''}" data-sc="${c.id}">${esc(c.name)}</button>`).join('')}</div>
  </div>`;
}
function bindScope(root, id = 'scp') {
  const el = $(`#${id}`, root);
  el.addEventListener('click', (e) => {
    const b = e.target.closest('[data-sc]'); if (!b) return;
    b.classList.toggle('on');
    $(`[name=${id}_m][value=some]`, el).checked = true;
  });
  return () => ($(`[name=${id}_m]:checked`, el).value === 'all'
    ? { all: true, categories: [] }
    : { all: false, categories: $$('[data-sc].on', el).map((b) => Number(b.dataset.sc)) });
}
function friendFilamentRow(fr, x) {
  return `<div class="item">
    <span class="swatch" style="--c:${swatchOf(x)};width:30px;height:30px"></span>
    <div class="grow" style="min-width:0"><b>${esc(x.name)}</b> <span class="muted">${esc(x.material)}</span>
      <div class="small muted ell">${esc(x.manufacturer)}${x.article_number ? ` · ${esc(x.article_number)}` : ''} · ${esc((x.locations || []).join(', ') || 'geen locatie')}</div></div>
    <div style="text-align:right"><b class="num">${x.count}×</b><div class="small muted">${nf(x.remaining_g / 1000, 2)} kg</div></div>
    <button class="btn sm" data-ask='${esc(JSON.stringify({ fid: fr.id, type: 'filament', id: x.id, label: `${x.manufacturer} ${x.material} ${x.name}${x.article_number ? ` (${x.article_number})` : ''}` }))}'>${icon('send')}<span class="hide-sm"> Vraag</span></button></div>`;
}
function friendItemRow(fr, x) {
  return `<div class="item">
    <span class="thumb" style="width:30px;height:30px">${catIcon(x.icon)}</span>
    <div class="grow" style="min-width:0"><b>${esc(x.name)}</b>
      <div class="small muted ell">${esc(x.category || '')}${x.article_number ? ` · ${esc(x.article_number)}` : ''}${x.location ? ` · ${esc(x.location)}` : ''}${x.printers?.length ? ` · ${esc(x.printers.join(', '))}` : ''}</div></div>
    <b class="num">${nf(x.quantity, x.quantity % 1 ? 1 : 0)} ${esc(x.unit || 'st')}</b>
    <button class="btn sm" data-ask='${esc(JSON.stringify({ fid: fr.id, type: 'item', id: x.id, label: x.name + (x.article_number ? ` (${x.article_number})` : '') }))}'>${icon('send')}<span class="hide-sm"> Vraag</span></button></div>`;
}
function askSheet({ fid, type, id, label }, friendName, kind = 'request') {
  const isReq = kind === 'request';
  const sh = sheet(`${head(isReq ? 'Spoedverzoek' : `Bericht aan ${esc(friendName)}`, isReq ? `aan ${esc(friendName)}` : '')}
    <form class="stack" id="ask">
      ${isReq ? `<div class="card"><b>${esc(label)}</b></div>
      <label class="field"><span>Aantal</span><input type="number" name="quantity" value="1" min="0" step="any"></label>` : ''}
      <label class="field"><span>Bericht</span><textarea name="message" rows="3" placeholder="${isReq ? 'bv. Mijn print loopt vast, kan ik vanavond een rol komen lenen?' : ''}" ${isReq ? '' : 'required'}></textarea></label>
      <label class="field"><span>Hoe kunnen ze je bereiken?</span><input type="text" name="contact" value="${esc(localStorage.getItem('fv_contact') || '')}" placeholder="telefoonnummer, e-mail …"></label>
      <button class="btn grad block">${icon('send')} Versturen</button>
    </form>`);
  $('#ask', sh.body).onsubmit = async (e) => {
    e.preventDefault();
    const d = formData(e.target);
    localStorage.setItem('fv_contact', d.contact || '');
    await run(() => api(`/friends/${fid}/message`, { body: { kind, label, ref: id ? { type, id } : null, quantity: d.quantity, message: d.message, contact: d.contact } }),
      isReq ? 'Verzoek verstuurd' : 'Bericht verstuurd');
    sh.close();
  };
}
function bindAsk(root, friends) {
  $$('[data-ask]', root).forEach((b) => (b.onclick = () => {
    const d = JSON.parse(b.dataset.ask);
    askSheet(d, friends.find((f) => f.id === d.fid)?.name || 'vriend');
  }));
}

// ================================================================== projecten
async function newProject(p = null) {
  return new Promise((resolve) => {
    const sh = sheet(`${head(p ? 'Project wijzigen' : 'Nieuw project')}<form class="stack" id="pf">
      <label class="field"><span>Naam</span><input type="text" name="name" required maxlength="120" value="${esc(p?.name || '')}" placeholder="Bijv. Cosplay helm"></label>
      <label class="field"><span>Notitie</span><textarea name="note" rows="3">${esc(p?.note || '')}</textarea></label>
      ${p ? `<label class="field"><span>Status</span><select name="status"><option value="actief" ${p.status === 'actief' ? 'selected' : ''}>Actief</option><option value="klaar" ${p.status === 'klaar' ? 'selected' : ''}>Klaar</option></select></label>` : ''}
      <button class="btn grad block">${p ? 'Opslaan' : 'Aanmaken'}</button></form>`);
    sh.el.addEventListener('sheetclose', () => resolve(null));
    $('#pf', sh.body).onsubmit = async (e) => {
      e.preventDefault();
      const d = formData(e.target);
      const r = await run(() => api(p ? `/projects/${p.id}` : '/projects', { method: p ? 'PUT' : 'POST', body: { status: 'actief', ...d } }), p ? 'Opgeslagen' : 'Project aangemaakt');
      resolve(r); sh.close();
    };
  });
}
VIEWS.projecten = async (view, params) => {
  const id = Number(params.get('id')) || null;
  if (id) return projectDetail(view, id);
  const list = await api('/projects');
  const card = (p) => `<a class="card click proj" href="#/projecten?id=${p.id}"><div class="row">${icon('folder')}<b class="grow ell">${esc(p.name)}</b>${p.status === 'klaar' ? '<span class="pill">klaar</span>' : p.printers.length ? `<span class="pill info">${esc(p.printers.join(', '))}</span>` : ''}</div>
    <div class="pmini"><div><b>${p.prints}</b><span>prints</span></div><div><b>${p.grams >= 1000 ? `${nf(p.grams / 1000, 2)} kg` : `${nf(p.grams, 0)} g`}</b><span>filament</span></div><div><b>${nf(p.hours, 1)} u</b><span>printtijd</span></div><div><b>${eur(p.cost_total)}</b><span>kosten</span></div></div></a>`;
  const act = list.filter((p) => p.status === 'actief'), done = list.filter((p) => p.status !== 'actief');
  view.innerHTML = `<div class="row" style="margin-bottom:12px"><div class="grow small muted">Groepeer prints, bijvoorbeeld "Cosplay helm". Koppel een printer aan een project, dan komen nieuwe prints er vanzelf bij.</div>${can('editor') ? `<button class="btn grad" id="pnew">${icon('plus')} Project</button>` : ''}</div>
    ${act.length ? `<div class="grid">${act.map(card).join('')}</div>` : '<div class="card empty">Nog geen actieve projecten</div>'}
    ${done.length ? `<h2>Klaar</h2><div class="grid">${done.map(card).join('')}</div>` : ''}`;
  $('#pnew', view)?.addEventListener('click', async () => { const n = await newProject(); if (n) location.hash = `#/projecten?id=${n.id}`; });
};
async function projectDetail(view, id) {
  const p = await api(`/projects/${id}`);
  $('#title').textContent = p.name;
  view.innerHTML = `<div class="row wrap" style="margin-bottom:12px"><a href="#/projecten" class="btn ghost">‹ Projecten</a><div class="grow"></div>
      ${can('editor') ? `<button class="btn" id="pedit">Wijzigen</button>${p.status === 'actief' ? '<button class="btn" id="pdone">Afronden</button>' : ''}<button class="icon-btn" id="pdel" title="Verwijderen">${icon('trash')}</button>` : ''}</div>
    ${p.note ? `<div class="card small" style="white-space:pre-wrap;margin-bottom:12px">${esc(p.note)}</div>` : ''}
    <div class="grid stats4">
      <div class="card stat">${icon('printer')}<div class="v num">${p.prints}</div><div class="l">prints · ${p.ok} gelukt${p.failed ? `, ${p.failed} mislukt` : ''}</div></div>
      <div class="card stat">${icon('weight')}<div class="v num">${p.grams >= 1000 ? `${nf(p.grams / 1000, 2)} kg` : `${nf(p.grams, 0)} g`}</div><div class="l">filament</div></div>
      <div class="card stat">${icon('chart')}<div class="v num">${nf(p.hours, 1)} u</div><div class="l">printtijd</div></div>
      <div class="card stat">${icon('euro')}<div class="v num">${eur(p.cost_total)}</div><div class="l">filament ${eur(p.cost_filament)} · stroom ${eur(p.cost_energy)}</div></div>
    </div>
    ${p.printers.length ? `<div class="small muted" style="margin:10px 4px">Nieuwe prints van <b>${esc(p.printers.join(', '))}</b> komen automatisch bij dit project.</div>` : ''}
    ${p.spools.length ? `<h2>Gebruikte rollen</h2><div class="card list">${p.spools.map((x) => `<a class="item click" href="#/voorraad?spool=${x.id}"><span class="swatch" style="--c:${colorBg(x)};width:22px;height:22px"></span><div class="grow"><b>${esc(x.name)}</b> <span class="muted">${esc(x.manufacturer)} ${esc(x.material)} · #${x.id}</span></div><b class="num">${g(x.grams)}</b></a>`).join('')}</div>` : ''}
    <h2>Prints</h2><div class="card list pad0">${p.jobs.map((j) => `<div class="item"><div class="grow" style="min-width:0"><b class="ell" style="display:block">${esc(j.file || 'Print')}</b><div class="small muted">${esc(j.printer || '')} · ${clockTime(j.started_at)} · ${durTxt(j.minutes)}${j.grams ? ` · ${g(j.grams)}` : ''}${j.cost_total != null ? ` · ${eur(j.cost_total)}` : ''}</div></div>
      ${can('editor') ? `<button class="icon-btn sm" data-jx="${j.id}" title="Uit project halen">✕</button>` : ''}</div>`).join('') || '<div class="empty">Nog geen prints. Kies het project bij een printer, of voeg een print toe vanuit de printgeschiedenis.</div>'}</div>`;
  $('#pedit', view)?.addEventListener('click', async () => { if (await newProject(p)) render(); });
  $('#pdone', view)?.addEventListener('click', async () => { await run(() => api(`/projects/${id}`, { method: 'PUT', body: { name: p.name, note: p.note, status: 'klaar' } }), 'Project afgerond'); render(); });
  $('#pdel', view)?.addEventListener('click', async () => { if (!(await confirmBox(`Project "${p.name}" verwijderen? De prints blijven bewaard.`))) return; await run(() => api(`/projects/${id}`, { method: 'DELETE' }), 'Verwijderd'); location.hash = '#/projecten'; });
  $$('[data-jx]', view).forEach((b) => (b.onclick = async () => { await run(() => api(`/printjobs/${b.dataset.jx}/project`, { method: 'PUT', body: { project_id: null } })); render(); }));
}

// ================================================================== restjes + "past dit nog?"
VIEWS.restjes = async (view, params) => {
  await loadRefs();
  const mats = [...new Set((await api('/filaments')).map((f) => f.material).filter(Boolean))].sort();
  view.innerHTML = `<div class="card stack" style="margin-bottom:14px"><div class="row">${icon('fit')}<b class="grow">Past dit nog?</b></div>
      <div class="small muted">Vul in hoeveel gram je print nodig heeft (staat in je slicer). Je ziet welke rollen genoeg hebben, de kleinste eerst, zodat restjes opgaan.</div>
      <div class="row wrap"><input type="number" id="pg" min="1" placeholder="Gram nodig" style="max-width:160px" value="${esc(params.get('g') || '')}">
        <select id="pm" style="max-width:200px"><option value="">Alle materialen</option>${mats.map((m) => `<option>${esc(m)}</option>`).join('')}</select>
        <button class="btn grad" id="pgo">Zoeken</button></div><div id="pres"></div></div>
    <div id="lres"><div class="empty">Laden…</div></div>`;
  const row = (s) => `<a class="item click" href="#/voorraad?spool=${s.id}"><span class="swatch" style="--c:${colorBg(s.filament)};width:24px;height:24px"></span>
    <div class="grow"><b>${esc(s.filament.name)}</b> <span class="muted">${esc(s.filament.manufacturer || '')} ${esc(s.filament.material)} · #${s.id}</span><div class="small muted">${s.location ? esc(s.location.name) : 'geen locatie'}</div></div>
    <div style="min-width:90px;text-align:right"><b class="num">${g(s.remaining_weight)}</b><div class="mbar"><i style="width:${Math.min(100, s.remaining_pct || 0)}%"></i></div></div></a>`;
  const lo = await api('/leftovers');
  $('#lres', view).innerHTML = `<h2>Restjes <span class="muted" style="font-weight:500">(minder dan ${nf(lo.limit, 0)} g · samen ${g(lo.total_g)})</span></h2>
    ${lo.leftovers.length ? `<div class="card list pad0">${lo.leftovers.map(row).join('')}</div>` : '<div class="card empty">Geen restjes 🎉</div>'}
    <div class="small muted" style="margin:8px 4px">Grens aanpassen: Instellingen → Algemeen → Voorspelling en kosten.</div>`;
  const go = async () => {
    const gr = num($('#pg', view).value);
    if (!gr) { $('#pres', view).innerHTML = ''; return; }
    const r = await api(`/leftovers?grams=${gr}${$('#pm', view).value ? `&material=${encodeURIComponent($('#pm', view).value)}` : ''}`);
    $('#pres', view).innerHTML = r.fits.length
      ? `<div class="small" style="margin:6px 2px">Nodig met marge: <b>${g(r.needed)}</b> · ${r.fits.length} ${r.fits.length === 1 ? 'rol past' : 'rollen passen'}</div><div class="list" style="margin:0 -14px -14px">${r.fits.slice(0, 10).map(row).join('')}</div>`
      : `<div class="small warn-t" style="margin-top:6px">Geen enkele rol heeft ${g(r.needed)}. Grootste rollen:</div><div class="list" style="margin:0 -14px -14px">${r.short.slice(0, 5).map(row).join('')}</div>`;
  };
  $('#pgo', view).onclick = go;
  $('#pg', view).addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); });
  if (params.get('past')) $('#pg', view).focus();
  if (params.get('g')) go();
};

VIEWS.vriendvoorraad = async (view, params) => {
  $('#title').textContent = 'Bij vrienden';
  const cat = params.get('cat'), mat = params.get('mat');
  view.innerHTML = `<div class="stack"><div class="row wrap"><input type="search" id="vq" class="grow" placeholder="Zoek bij al je vrienden: kleur, materiaal, nozzle, artikelcode…">
    <button class="icon-btn" id="vrf" title="Vernieuwen">${icon('refresh')}</button></div><div id="vres" class="stack"><div class="small muted">Voorraad van je vrienden ophalen…</div></div></div>`;
  let data = await loadFriendStock();
  const friends = (await api('/friends').catch(() => ({ friends: [] }))).friends;
  const draw = () => {
    if (!data) { $('#vres').innerHTML = '<div class="card empty">Kon de voorraad van je vrienden niet ophalen</div>'; return; }
    const q = $('#vq').value.trim().toLowerCase();
    const hit = (x) => !q || JSON.stringify(x).toLowerCase().includes(q);
    const showF = !cat || cat === 'filament', showI = !cat || cat !== 'filament';
    const rows = [];
    for (const fr of data.friends) {
      const f = { id: fr.friend_id, name: fr.friend };
      if (showF) fr.filaments.filter((x) => (!mat || x.material === mat) && hit(x)).forEach((x) => rows.push({ k: 'f', fr: f, x, g: x.material || 'Overig' }));
      if (showI) fr.items.filter((x) => (!cat || (x.category || 'Overig').split(' › ')[0] === cat) && hit(x)).forEach((x) => rows.push({ k: 'i', fr: f, x, g: (x.category || 'Overig').split(' › ')[0] }));
    }
    const groups = {};
    rows.forEach((r) => (groups[r.k === 'f' ? `Filament · ${r.g}` : r.g] ||= []).push(r));
    const down = data.friends.filter((fr) => !fr.ok);
    $('#vres').innerHTML = (down.length ? `<div class="small warn-t">Niet bereikbaar: ${down.map((x) => esc(x.friend)).join(', ')}</div>` : '')
      + (!data.friends.length ? `<div class="card empty">Nog geen vrienden gekoppeld. <a href="#/vrienden">Vrienden koppelen</a></div>` : '')
      + Object.entries(groups).sort((a, b) => a[0].localeCompare(b[0])).map(([g, rs]) => `<h2>${esc(g)} <span class="muted" style="font-weight:500">(${rs.length})</span></h2>
        <div class="card list pad0">${rs.map((r) => `<div class="fwrap"><div class="tiny muted" style="padding:8px 14px 0"><b>${esc(r.fr.name)}</b></div>${r.k === 'f' ? friendFilamentRow(r.fr, r.x) : friendItemRow(r.fr, r.x)}</div>`).join('')}</div>`).join('')
      + (data.friends.length && !rows.length ? '<div class="card empty">Niets gevonden bij je vrienden</div>' : '');
    bindAsk($('#vres'), friends);
  };
  draw();
  let t; $('#vq').addEventListener('input', () => { clearTimeout(t); t = setTimeout(draw, 200); });
  $('#vrf').onclick = async () => { $('#vres').innerHTML = '<div class="small muted">Vernieuwen…</div>'; data = await loadFriendStock(true); draw(); };
};

VIEWS.vrienden = async (view, params) => {
  await loadCats().catch(() => {});
  const adm = can('admin');
  const r = await api('/friends');
  const friends = r.friends;
  const fid = Number(params.get('friend')) || null;
  if (fid) return viewFriend(view, friends.find((f) => f.id === fid), friends, params);
  const invites = adm ? await api('/friends/invites').catch(() => []) : [];
  view.innerHTML = `
    <div class="stack">
      ${friends.length ? `<input type="search" id="fq" placeholder="Zoek bij al je vrienden: kleur, materiaal, nozzle, artikelcode…">
      <div id="fres" class="stack"></div>` : ''}
      <div class="grid" id="fl">${friends.map((f) => `
        <a class="card cat" href="#/vrienden?friend=${f.id}">
          <div class="cat-ic">${icon('users')}</div>
          <div class="grow" style="min-width:0"><div class="row"><b class="grow">${esc(f.name)}</b><span class="dot ${f.last_error ? 'off' : 'on'}" title="${esc(f.last_error || 'bereikbaar')}"></span></div>
            <div class="small muted ell">${esc(f.url || 'geen adres')}</div>
            <div class="small" style="margin-top:6px">Ziet bij jou: <b>${esc(f.scope_label)}</b>${f.their_scope_label ? `<br>Jij ziet bij hen: <b>${esc(f.their_scope_label)}</b>` : ''}</div>
            ${f.last_error ? `<div class="small warn-t ell">${esc(f.last_error)}</div>` : ''}
          </div></a>`).join('') || `<div class="card empty">Nog geen vrienden gekoppeld.${adm ? ' Maak een uitnodiging of koppel met de code van een vriend.' : ''}</div>`}</div>
      ${adm ? `<div class="row wrap"><button class="btn grad" id="inv">${icon('plus')} Uitnodiging maken</button><button class="btn" id="lnk">${icon('link')} Vriend koppelen</button></div>
      ${invites.length ? `<h2>Open uitnodigingen</h2><div class="card list pad0">${invites.map((i) => `<div class="item"><div class="grow">${esc(i.label || 'Uitnodiging')}<div class="small muted">geldig tot ${fmtDate(i.expires_at)}</div></div><button class="btn sm danger" data-delinv="${i.id}">Intrekken</button></div>`).join('')}</div>` : ''}
      <h2>Jouw gegevens voor vrienden</h2>
      <form class="card stack" id="me">
        <div class="two"><label class="field"><span>Jouw naam</span><input type="text" name="instance_name" value="${esc(r.me.instance_name || '')}" placeholder="${esc(r.me.name)}"></label>
        <label class="field"><span>Jouw adres (URL)</span><input type="text" name="public_url" value="${esc(r.me.public_url || '')}" placeholder="https://filament.jouwdomein.nl"></label></div>
        <div class="small muted">Het adres waarop vrienden jouw app bereiken, bijvoorbeeld via Nginx Proxy Manager, een Cloudflare Tunnel of Tailscale. Bij de Home Assistant-app is dat poort 8000. Werkt met elke installatie: Proxmox, Docker of Home Assistant.</div>
        <button class="btn">Opslaan</button>
      </form>` : ''}
    </div>`;
  let t;
  $('#fq')?.addEventListener('input', (e) => {
    clearTimeout(t);
    const q = e.target.value.trim();
    t = setTimeout(async () => {
      $('#fl').classList.toggle('hidden', !!q);
      if (!q) { $('#fres').innerHTML = ''; return; }
      $('#fres').innerHTML = '<div class="small muted">Zoeken bij vrienden…</div>';
      const res = await api(`/friends-search?q=${encodeURIComponent(q)}`);
      $('#fres').innerHTML = res.map((x) => {
        const fr = friends.find((f) => f.id === x.friend_id);
        if (!x.ok) return `<div class="card small warn-t">${esc(x.friend)}: ${esc(x.error)}</div>`;
        if (!x.filaments.length && !x.items.length) return '';
        return `<h2>${esc(x.friend)}</h2><div class="card list pad0">${x.filaments.map((y) => friendFilamentRow(fr, y)).join('')}${x.items.map((y) => friendItemRow(fr, y)).join('')}</div>`;
      }).join('') || '<div class="card empty">Niemand heeft dit liggen</div>';
      bindAsk($('#fres'), friends);
    }, 350);
  });
  $('#me')?.addEventListener('submit', async (e) => { e.preventDefault(); await run(() => api('/friends/me', { method: 'PUT', body: formData(e.target) }), 'Opgeslagen'); render(); });
  $$('[data-delinv]').forEach((b) => (b.onclick = async () => { await run(() => api(`/friends/invites/${b.dataset.delinv}`, { method: 'DELETE' }), 'Ingetrokken'); render(); }));
  $('#inv')?.addEventListener('click', () => {
    if (!r.me.url) return toast('Vul eerst onderaan je adres (URL) in en sla op', true);
    const sh = sheet(`${head('Uitnodiging maken', 'Je vriend vult jouw adres en deze code in bij Vrienden → Vriend koppelen')}
      <form class="stack" id="if">
        <label class="field"><span>Voor wie (alleen voor jezelf)</span><input type="text" name="label" placeholder="bv. Kees"></label>
        <div class="field"><span>Wat mag deze vriend bij jou zien?</span>${scopePicker({ all: true })}</div>
        <button class="btn grad block">${icon('link')} Uitnodigingslink maken</button></form>`);
    const getScope = bindScope(sh.body);
    $('#if', sh.body).onsubmit = async (e) => {
      e.preventDefault();
      const res = await run(() => api('/friends/invite', { body: { label: e.target.label.value || null, scope: getScope() } }));
      const until = new Date(res.expires_at).toLocaleTimeString(LOCALE, { hour: '2-digit', minute: '2-digit' });
      const text = `Hoi! Ik wil mijn 3D-printvoorraad met je delen in SpoolBunker. Klik vóór ${until} op deze link om te koppelen:\n${res.link}\n\n(Lukt de link niet? Vul bij Vrienden → Vriend koppelen in: adres ${res.url} en code ${res.code})`;
      $('.sheet-body', sh.el).innerHTML = `${head('Uitnodiging klaar', `Geldig tot ${until} (1 uur), één keer te gebruiken`)}
        <div class="card stack" style="text-align:center">
          <div class="small muted">Uitnodigingslink</div><div class="code" style="font-size:13px;padding:8px;word-break:break-all">${esc(res.link)}</div>
          <div class="small muted">Koppelcode (als de link niet werkt)</div><div class="bigcode">${esc(res.code)}</div></div>
        <div class="sharegrid" style="margin-top:12px">
          <a class="btn wa" target="_blank" rel="noopener" href="https://wa.me/?text=${encodeURIComponent(text)}">${icon('send')} WhatsApp</a>
          <a class="btn" href="mailto:?subject=${encodeURIComponent(`Uitnodiging voor SpoolBunker van ${res.name}`)}&body=${encodeURIComponent(text)}">${icon('send')} E-mail</a>
          <button class="btn" id="cp">${icon('copy')} Kopiëren</button>
          ${navigator.share ? `<button class="btn grad" id="sh">${icon('send')} Delen…</button>` : ''}
        </div>`;
      $('#cp', sh.el).onclick = async () => { try { await navigator.clipboard.writeText(text); toast('Gekopieerd'); } catch { prompt('Kopieer de uitnodiging:', text); } };
      $('#sh', sh.el)?.addEventListener('click', () => navigator.share({ title: 'SpoolBunker koppelen', text }).catch(() => {}));
      $('[data-close]', sh.el).onclick = () => { sh.close(); render(); };
    };
  });
  const openLink = (pre = {}) => {
    const sh = sheet(`${head(pre.code ? `Koppelen met ${esc(pre.name || 'je vriend')}` : 'Vriend koppelen', pre.code ? 'Je opende een uitnodigingslink. Kies wat je vriend bij jou mag zien en bevestig.' : 'Met het adres en de koppelcode die je vriend je stuurde')}
      <form class="stack" id="lf">
        <label class="field"><span>Adres van je vriend</span><input type="text" name="url" required placeholder="https://filament.vriend.nl" value="${esc(pre.url || '')}"></label>
        <label class="field"><span>Koppelcode</span><input type="text" name="code" required placeholder="ABCD-EFGH" style="text-transform:uppercase;letter-spacing:2px" value="${esc(pre.code || '')}"></label>
        <div class="field"><span>Wat mag deze vriend bij jou zien?</span>${scopePicker({ all: true })}</div>
        ${!r.me.url ? '<div class="small warn-t">Je hebt nog geen eigen adres ingevuld: je kunt dan wél bij je vriend kijken, maar je vriend niet bij jou.</div>' : ''}
        <button class="btn grad block">${icon('link')} Koppelen</button></form>`);
    const getScope = bindScope(sh.body);
    $('#lf', sh.body).onsubmit = async (e) => {
      e.preventDefault();
      const f = await run(() => api('/friends/link', { body: { url: e.target.url.value, code: e.target.code.value, scope: getScope() } }), 'Gekoppeld');
      sh.close(); location.hash = `#/vrienden?friend=${f.id}`;
    };
  };
  $('#lnk')?.addEventListener('click', () => openLink());
  if (params.get('koppel')) {
    if (!adm) toast('Alleen een beheerder van deze app kan een vriend koppelen', true);
    else openLink({ url: params.get('koppel'), code: params.get('code'), name: params.get('naam') });
    history.replaceState(null, '', '#/vrienden');
  }
};

async function viewFriend(view, fr, friends, params) {
  if (!fr) { view.innerHTML = '<div class="card empty">Vriend niet gevonden</div>'; return; }
  const adm = can('admin');
  view.innerHTML = `<div class="stack">
    <div class="crumbs"><a href="#/vrienden">Vrienden</a> › ${esc(fr.name)}</div>
    <div class="row wrap"><input type="search" id="q" class="grow" placeholder="Zoek bij ${esc(fr.name)}…">
      <button class="btn" id="msg">${icon('send')} Bericht</button><button class="icon-btn" id="rf" title="Vernieuwen">${icon('refresh')}</button>${adm ? '<button class="btn" id="set">Instellen</button>' : ''}</div>
    <div id="st" class="stack"><div class="small muted">Voorraad van ${esc(fr.name)} ophalen…</div></div></div>`;
  let data = null;
  const draw = () => {
    const q = $('#q').value.trim().toLowerCase();
    const hit = (x) => !q || JSON.stringify(x).toLowerCase().includes(q);
    const fil = data.filaments.filter(hit), items = data.items.filter(hit);
    const byCat = {};
    items.forEach((x) => { const k = (x.category || 'Overig').split(' › ')[0]; (byCat[k] = byCat[k] || []).push(x); });
    $('#st').innerHTML = `<div class="small muted">${esc(fr.name)} deelt: ${esc(data.scope)} · bijgewerkt ${ago(data.generated)}</div>
      ${fil.length ? `<h2>Filament (${fil.reduce((a, x) => a + x.count, 0)} rollen)</h2><div class="card list pad0">${fil.map((x) => friendFilamentRow(fr, x)).join('')}</div>` : ''}
      ${Object.entries(byCat).map(([k, xs]) => `<h2>${esc(k)}</h2><div class="card list pad0">${xs.map((x) => friendItemRow(fr, x)).join('')}</div>`).join('')}
      ${!fil.length && !items.length ? '<div class="card empty">Niets gevonden</div>' : ''}`;
    bindAsk($('#st'), friends);
  };
  const load = async (fresh = false) => {
    try {
      data = await api(`/friends/${fr.id}/stock${fresh ? '?fresh=true' : ''}`);
      draw();
    } catch (e) {
      $('#st').innerHTML = `<div class="card empty warn-t">${esc(fr.name)} is niet bereikbaar: ${esc(e.message)}</div>`;
    }
  };
  $('#q').addEventListener('input', () => data && draw());
  $('#rf').onclick = () => load(true);
  $('#msg').onclick = () => askSheet({ fid: fr.id, label: null }, fr.name, 'message');
  $('#set')?.addEventListener('click', () => {
    const sh = sheet(`${head(`${esc(fr.name)} instellen`, esc(fr.url))}
      <form class="stack" id="ef">
        <label class="field"><span>Naam</span><input type="text" name="name" value="${esc(fr.name)}"></label>
        <div class="field"><span>Wat mag ${esc(fr.name)} bij jou zien?</span>${scopePicker(fr.scope)}</div>
        <label class="switch"><div class="grow">Koppeling actief</div><input type="checkbox" name="enabled" ${fr.enabled ? 'checked' : ''}></label>
        <button class="btn primary block">Opslaan</button>
        <div class="row"><button type="button" class="btn grow" id="tst">Verbinding testen</button><button type="button" class="btn danger" id="ul">Ontkoppelen</button></div>
      </form>`);
    const getScope = bindScope(sh.body);
    $('#ef', sh.body).onsubmit = async (e) => {
      e.preventDefault();
      await run(() => api(`/friends/${fr.id}`, { method: 'PUT', body: { name: e.target.name.value, enabled: e.target.enabled.checked, scope: getScope() } }), 'Opgeslagen');
      sh.close(); render();
    };
    $('#tst', sh.body).onclick = async () => { const t = await run(() => api(`/friends/${fr.id}/test`)); toast(`Verbonden met ${t.name} · ${t.name} ziet bij jou: ${t.scope ? '' : ''}${esc(fr.scope_label)}`); };
    $('#ul', sh.body).onclick = async () => {
      if (!(await confirmBox(`Koppeling met ${fr.name} verbreken? Dat gebeurt aan beide kanten.`))) return;
      await run(() => api(`/friends/${fr.id}`, { method: 'DELETE' }), 'Ontkoppeld'); sh.close(); location.hash = '#/vrienden';
    };
  });
  await load();
  if (params.get('reply')) askSheet({ fid: fr.id, label: null }, fr.name, 'message');
}

// ================================================================== inkoop (bestellijst, bestellingen, groepsbestellingen)
const swatchHtml = (x, size = 26) => `<span class="swatch" style="--c:${colorBg({ color_hex: x.color_hex || '#888', color_hexes: x.color_hexes, color_mode: x.color_mode || 'single' })};width:${size}px;height:${size}px"></span>`;

VIEWS.inkoop = async (view, params) => {
  await loadRefs();
  const tab = params.get('tab') || (params.get('order') ? 'bestellingen' : params.get('group') ? 'groep' : 'lijst');
  view.innerHTML = `<div class="tabs">${[['lijst', 'Bestellijst'], ['niveaus', 'Voorraadniveaus'], ['bestellingen', 'Bestellingen'], ['groep', 'Groepsbestellingen']].map(([k, t]) => `<a href="#/inkoop?tab=${k}" class="${k === tab ? 'on' : ''}">${t}</a>`).join('')}</div><div id="tab"></div>`;
  const el = $('#tab');
  if (tab === 'bestellingen') return inkoopOrders(el, params);
  if (tab === 'groep') return inkoopGroups(el, params);
  if (tab === 'niveaus') return inkoopLevels(el);
  return inkoopList(el);
};

async function inkoopLevels(el) {
  const ed = can('editor');
  let fils = (await api('/filaments')).filter((f) => !f.archived);
  const changed = new Map();
  let mat = localStorage.getItem('fv_lvl_mat') || '', q = '', onlySet = false;
  const val = (f, k) => (changed.get(f.id)?.[k] ?? f[k] ?? 0);
  const draw = () => {
    const mats = [...new Set(fils.map((f) => f.material))].sort();
    const list = fils.filter((f) => (!mat || f.material === mat) && (!q || f.label.toLowerCase().includes(q)) && (!onlySet || val(f, 'min_stock') > 0))
      .sort((a, b) => a.material.localeCompare(b.material) || a.label.localeCompare(b.label));
    let lastMat = null;
    el.innerHTML = `
      <div class="small muted" style="margin-bottom:10px">Stel per filament (type + kleur) in wanneer je een melding wilt en wat er op de bestellijst komt. Zakt de voorraad onder het <b>minimum</b>, dan komt het aanvullen tot het minimum op de bestellijst, met het advies om aan te vullen tot je <b>streefvoorraad</b>.</div>
      <div class="row wrap" style="margin-bottom:10px"><input type="search" id="lq" placeholder="Zoek kleur of naam" value="${esc(q)}" class="grow" style="min-width:160px">
        <label class="row small"><input type="checkbox" id="lset" ${onlySet ? 'checked' : ''}> alleen ingesteld</label></div>
      <div class="chips" style="margin-bottom:10px"><a href="#" class="chip ${mat ? '' : 'on'}" data-mat="">Alle</a>${mats.map((m) => `<a href="#" class="chip ${m === mat ? 'on' : ''}" data-mat="${esc(m)}">${esc(m)}</a>`).join('')}</div>
      ${ed && list.length ? `<div class="card row wrap small" style="margin-bottom:10px;gap:8px"><span class="grow">Voor alle ${list.length} hieronder:</span>
        <input type="number" min="0" id="bmin" placeholder="min" style="width:64px"><input type="number" min="0" id="btar" placeholder="doel" style="width:64px"><button class="btn sm" id="bapply">Toepassen</button></div>` : ''}
      <div class="card list pad0">${ed && list.length ? '<div class="item small muted lvl-row"><span class="grow"></span><span>voorraad</span><span style="width:58px;text-align:center">min</span><span style="width:58px;text-align:center">doel</span></div>' : ''}${list.map((f) => {
        const hdr = f.material !== lastMat ? `<div class="item small muted" style="background:var(--surface-2)"><b>${esc(f.material)}</b></div>` : '';
        lastMat = f.material;
        const min = val(f, 'min_stock'), tar = val(f, 'target_stock');
        const low = min > 0 && f.stock_count < min;
        return `${hdr}<div class="item lvl-row ${changed.has(f.id) ? 'chg' : ''}">${swatchHtml(f, 24)}
          <div class="grow" style="min-width:0"><b class="ell" style="display:block">${esc(f.name)}</b><div class="lvl-hint">${esc(f.manufacturer || '')} · ${min > 0 ? `melding bij ${min - 1} of minder${tar > min ? ` · aanvullen tot ${tar}` : ''}` : 'geen melding'}</div></div>
          <span class="badge ${low ? 'warn' : ''}" title="op voorraad">${f.stock_count ?? 0}</span>
          ${ed ? `<input type="number" min="0" data-min="${f.id}" value="${min || ''}" placeholder="min" aria-label="Minimum"><input type="number" min="0" data-tar="${f.id}" value="${tar || ''}" placeholder="doel" aria-label="Streefvoorraad">`
            : `<span class="small">${min || '—'} / ${tar || '—'}</span>`}
        </div>`;
      }).join('') || '<div class="empty">Geen filamenten</div>'}</div>
      ${ed ? `<div class="row ${changed.size ? '' : 'hidden'}" id="lsavebar" style="position:sticky;bottom:calc(76px + env(safe-area-inset-bottom));margin-top:12px"><button class="btn grad block" id="lsave">Opslaan${changed.size ? ` (${changed.size} gewijzigd)` : ''}</button></div>` : ''}`;
    const set = (id, k, v) => { const c = changed.get(id) || {}; c[k] = v; changed.set(id, c); $('#lsavebar', el)?.classList.remove('hidden'); const b = $('#lsave', el); if (b) { b.textContent = `Opslaan (${changed.size} gewijzigd)`; } };
    $$('[data-min]', el).forEach((i) => (i.oninput = () => { set(Number(i.dataset.min), 'min_stock', num(i.value) || 0); const h = i.closest('.item').querySelector('.lvl-hint'); const v = num(i.value) || 0; h.textContent = v > 0 ? `melding bij ${v - 1} of minder` : 'geen melding'; }));
    $$('[data-tar]', el).forEach((i) => (i.oninput = () => set(Number(i.dataset.tar), 'target_stock', num(i.value) || 0)));
    $$('[data-mat]', el).forEach((a) => (a.onclick = (e) => { e.preventDefault(); mat = a.dataset.mat; localStorage.setItem('fv_lvl_mat', mat); draw(); }));
    $('#lq', el).oninput = (e) => { q = e.target.value.toLowerCase(); const pos = e.target.selectionStart; draw(); const n = $('#lq', el); n.focus(); n.setSelectionRange(pos, pos); };
    $('#lset', el).onchange = (e) => { onlySet = e.target.checked; draw(); };
    $('#bapply', el)?.addEventListener('click', () => {
      const mn = num($('#bmin', el).value), tr = num($('#btar', el).value);
      if (mn == null && tr == null) return toast('Vul een minimum en/of streefvoorraad in', true);
      list.forEach((f) => { if (mn != null) set(f.id, 'min_stock', mn); if (tr != null) set(f.id, 'target_stock', tr); });
      draw();
    });
    $('#lsave', el)?.addEventListener('click', async () => {
      const body = [...changed.entries()].map(([id, c]) => ({ id, ...c }));
      await run(() => api('/filaments/levels', { method: 'PUT', body }), `${body.length} filament(en) bijgewerkt`);
      changed.clear(); fils = (await api('/filaments')).filter((f) => !f.archived); draw();
    });
  };
  draw();
}

async function inkoopList(el) {
  const ed = can('editor');
  const d = await api('/shopping');
  const qty = {};
  d.lines.forEach((l) => (qty[l.key] = l.quantity));
  const draw = () => {
    el.innerHTML = `
      <div class="row wrap" style="margin-bottom:10px">
        <div class="grow small muted">Automatisch alles onder de minimumvoorraad, min wat al onderweg is. Totaal geschat: <b>${eur(d.lines.reduce((a, l) => a + (l.unit_price || 0) * (qty[l.key] || 0), 0))}</b></div>
        ${ed ? `<button class="btn sm" id="padd">${icon('plus')} Regel</button><button class="btn sm" id="pchk">${icon('refresh')} Prijzen</button>` : ''}
      </div>
      ${d.orders_open.length ? `<div class="card small" style="margin-bottom:10px">${icon('cart')} ${d.orders_open.length} bestelling(en) onderweg: ${d.orders_open.map((o) => `<a href="#/inkoop?tab=bestellingen&order=${o.id}">${esc(o.shop || 'bestelling')} ${esc(o.reference || '')}</a>`).join(', ')}</div>` : ''}
      <div class="card list pad0">${d.lines.map((l) => `
        <div class="item">
          ${ed ? `<input type="checkbox" data-sel="${l.key}" ${qty[l.key] > 0 ? 'checked' : ''} style="width:20px;height:20px">` : ''}
          ${l.color_hex ? swatchHtml(l, 28) : `<span class="thumb" style="width:28px;height:28px">${icon(l.type === 'manual' ? 'cart' : 'box')}</span>`}
          <div class="grow" style="min-width:0"><b>${esc(l.label)}</b>${l.on_sale ? ' <span class="pill warn">aanbieding</span>' : ''}
            <div class="small muted">${l.type === 'manual' ? `handmatig${l.by ? ` · ${esc(l.by)}` : ''}${l.note ? ` · ${esc(l.note)}` : ''}` : `${nf(l.stock)} op voorraad, minimum ${nf(l.min)}${l.on_order ? ` · <b>${nf(l.on_order)} onderweg</b>` : ''}`}${l.to_target > l.quantity ? ` · <a href="#" data-tt="${l.key}|${l.to_target}">advies ${nf(l.to_target)} (tot ${nf(l.target)})</a>` : ''}${l.article_number ? ` · ${esc(l.article_number)}` : ''}${l.unit_price != null ? ` · ${eur(l.unit_price)}` : ''}</div></div>
          ${l.url ? `<a class="btn sm" target="_blank" rel="noopener" href="${esc(l.url)}" title="${l.url_exact ? 'Juiste kleur in de webshop' : 'Zoeken in de webshop'}">${icon('cart')}</a>` : ''}
          ${ed ? `<input type="number" min="0" step="1" value="${qty[l.key]}" data-q="${l.key}" style="width:64px;text-align:center">` : `<b>${nf(l.quantity)}×</b>`}
          ${ed && l.type === 'manual' ? `<button class="icon-btn sm" data-mdel="${l.id}">✕</button>` : ''}
        </div>`).join('') || '<div class="empty">Niets bij te bestellen 🎉</div>'}</div>
      ${ed && d.lines.length ? `<button class="btn grad block" id="bought" style="margin-top:12px">${icon('cart')} Geselecteerde besteld (bestelling onderweg)</button>
        <div class="small muted" style="margin-top:6px">Daarna scan je bij ontvangst de dozen; de rollen komen dan met prijs op voorraad.</div>` : ''}`;
    $$('[data-q]', el).forEach((i) => (i.oninput = () => { qty[i.dataset.q] = num(i.value) || 0; $(`[data-sel="${i.dataset.q}"]`, el).checked = qty[i.dataset.q] > 0; }));
    $$('[data-tt]', el).forEach((a) => (a.onclick = (e) => { e.preventDefault(); const [k, v] = a.dataset.tt.split('|'); qty[k] = Number(v); const i = $(`[data-q="${k}"]`, el); if (i) i.value = v; const c = $(`[data-sel="${k}"]`, el); if (c) c.checked = true; }));
    $$('[data-mdel]', el).forEach((b) => (b.onclick = async () => { await run(() => api(`/shopping/${b.dataset.mdel}`, { method: 'DELETE' })); inkoopList(el); }));
    $('#pchk', el)?.addEventListener('click', async () => { const r = await run(() => api('/prices/check', { method: 'POST' })); toast(`${r.checked} prijzen gecontroleerd, ${r.alerts} aanbieding(en)`); inkoopList(el); });
    $('#padd', el)?.addEventListener('click', () => {
      const sh = sheet(`${head('Regel toevoegen')}<form class="stack" id="mf">
        <label class="field"><span>Wat</span><input type="text" name="label" required placeholder="bv. Smooth PEI plaat"></label>
        <div class="two"><label class="field"><span>Aantal</span><input type="number" name="quantity" value="1"></label>
        <label class="field"><span>Link (optioneel)</span><input type="url" name="url"></label></div>
        <label class="field"><span>Notitie</span><input type="text" name="note"></label>
        <button class="btn grad block">Toevoegen</button></form>`);
      $('#mf', sh.body).onsubmit = async (e) => { e.preventDefault(); await run(() => api('/shopping', { body: formData(e.target) }), 'Toegevoegd'); sh.close(); inkoopList(el); };
    });
    $('#bought', el)?.addEventListener('click', () => {
      const sel = d.lines.filter((l) => $(`[data-sel="${l.key}"]`, el)?.checked && qty[l.key] > 0);
      if (!sel.length) return toast('Selecteer wat je besteld hebt', true);
      const sh = sheet(`${head('Bestelling onderweg', `${sel.length} regel(s)`)}<form class="stack" id="bf">
        <div class="two"><label class="field"><span>Winkel</span><input type="text" name="shop" value="${sel.some((l) => (l.url || '').includes('bambulab')) ? 'Bambu Lab' : ''}"></label>
        <label class="field"><span>Ordernummer</span><input type="text" name="reference"></label></div>
        <div class="two"><label class="field"><span>Verzendkosten incl.</span><input type="number" step="0.01" name="shipping_incl"></label>
        <label class="field"><span>Locatie bij ontvangst</span><select name="location_id" data-num>${locationOptions(localStorage.getItem('fv_last_loc') || '', { storageOnly: true })}</select></label></div>
        <button class="btn grad block">Opslaan</button></form>`);
      $('#bf', sh.body).onsubmit = async (e) => {
        e.preventDefault();
        const f = formData(e.target);
        const o = await run(() => api('/shopping/bought', { body: { ...f, lines: sel.map((l) => ({ filament_id: l.filament_id, item_id: l.item_id, label: l.label, quantity: qty[l.key], unit_price_incl: l.unit_price, article_number: l.article_number, manual_id: l.type === 'manual' ? l.id : null })) } }), 'Bestelling staat onderweg');
        sh.close(); location.hash = `#/inkoop?tab=bestellingen&order=${o.id}`;
      };
    });
  };
  draw();
}

async function inkoopOrders(el, params) {
  const ed = can('editor');
  const orders = await api('/orders');
  el.innerHTML = `
    ${ed ? `<div class="card stack" style="margin-bottom:12px">
      <b>${icon('upload')} Bestelling uploaden</b>
      <div class="small muted">Upload de bevestigingsmail (.eml, sleep hem uit je mailprogramma), de PDF-factuur of een opgeslagen webpagina. De app leest de regels uit; jij controleert ze.</div>
      <div class="row wrap"><label class="btn grad">${icon('upload')} Bestand kiezen<input type="file" id="ofile" accept=".eml,.msg,.pdf,.html,.htm,.txt,message/rfc822,application/pdf,text/html,text/plain" hidden></label>
      <button class="btn" id="opaste">Tekst plakken</button></div>
    </div>` : ''}
    <div class="card list pad0">${orders.map((o) => `
      <div class="item click" data-oid="${o.id}">
        <span class="thumb" style="width:36px;height:36px">${icon(o.status === 'onderweg' ? 'cart' : 'clipboard')}</span>
        <div class="grow" style="min-width:0"><b>${esc(o.shop || 'Bestelling')} ${esc(o.reference || `#${o.id}`)}</b>
          <div class="small muted">${fmtDate(o.ordered_at || o.created_at)} · ${o.units_received}/${o.units} ontvangen${o.value_incl ? ` · ${eur(o.value_incl)}` : ''}</div>
          ${o.status === 'onderweg' ? `<div class="progress" style="margin-top:6px"><i style="width:${o.units ? (100 * o.units_received) / o.units : 0}%"></i></div>` : ''}</div>
        <span class="badge ${o.status === 'onderweg' ? 'warn' : 'ok'}">${o.status}</span>
      </div>`).join('') || '<div class="empty">Nog geen bestellingen</div>'}</div>`;
  $$('[data-oid]', el).forEach((r) => (r.onclick = () => openOrder(Number(r.dataset.oid), () => inkoopOrders(el, new URLSearchParams()))));
  $('#ofile', el)?.addEventListener('change', async (e) => {
    const file = e.target.files[0]; if (!file) return;
    const fd = new FormData(); fd.append('file', file);
    toast('Bestelling uitlezen…');
    const draft = await run(() => api('/orders/parse', { body: fd }));
    reviewOrder(draft, () => inkoopOrders(el, new URLSearchParams()));
  });
  $('#opaste', el)?.addEventListener('click', () => {
    const sh = sheet(`${head('Tekst van de bestelling', 'Plak de tekst van de bevestigingsmail')}<form class="stack" id="pt"><textarea name="text" rows="10" required></textarea><button class="btn grad block">Uitlezen</button></form>`);
    $('#pt', sh.body).onsubmit = async (e) => { e.preventDefault(); const draft = await run(() => api('/orders/parse-text', { body: { text: e.target.text.value } })); sh.close(); reviewOrder(draft, () => inkoopOrders(el, new URLSearchParams())); };
  });
  if (params.get('order')) openOrder(Number(params.get('order')), () => inkoopOrders(el, new URLSearchParams()));
}

async function reviewOrder(draft, done) {
  const fils = await api('/filaments');
  const opts = (sel) => `<option value="">— nieuw filament —</option>${fils.map((f) => `<option value="${f.id}" ${f.id === sel ? 'selected' : ''}>${esc(f.label)}</option>`).join('')}`;
  const sh = sheet(`${head('Bestelling controleren', esc(draft.source_name || ''))}
    <form class="stack" id="rv">
      <div class="two"><label class="field"><span>Winkel</span><input type="text" name="shop" value="${esc(draft.shop || '')}"></label>
      <label class="field"><span>Ordernummer</span><input type="text" name="reference" value="${esc(draft.reference || '')}"></label></div>
      <div class="three"><label class="field"><span>Verzending incl.</span><input type="number" step="0.01" name="shipping_incl" value="${draft.shipping_incl ?? ''}"></label>
      <label class="field"><span>Korting incl.</span><input type="number" step="0.01" name="discount_incl" value="${draft.discount_incl ?? ''}"></label>
      <label class="field"><span>Totaal incl.</span><input type="number" step="0.01" name="total_incl" value="${draft.total_incl ?? ''}"></label></div>
      <label class="field"><span>Locatie bij ontvangst</span><select name="location_id" data-num>${locationOptions(localStorage.getItem('fv_last_loc') || '', { storageOnly: true })}</select></label>
      <div class="small muted">${draft.lines.length} regel(s) gevonden. Controleer het filament, het aantal en de stuksprijs incl. BTW.</div>
      <div id="rl" class="stack">${draft.lines.map((l, i) => `
        <div class="card stack" data-i="${i}" style="padding:12px">
          <label class="row small"><input type="checkbox" data-inc checked> <b class="grow">${esc(l.description)}</b>${l.code ? `<span class="code">${esc(l.code)}</span>` : ''}</label>
          <select data-fid>${opts(l.filament_id)}</select>
          <div class="three newf ${l.filament_id ? 'hidden' : ''}"><input type="text" data-nm placeholder="Merk" value="${esc(l.new?.manufacturer || draft.shop || '')}"><input type="text" data-nmat placeholder="Materiaal" value="${esc(l.new?.material || l.material || '')}"><input type="text" data-ncol placeholder="Kleur" value="${esc(l.new?.color_name || l.color_name || '')}"></div>
          <div class="three"><label class="field"><span>Aantal</span><input type="number" min="0" data-q value="${l.quantity}"></label>
          <label class="field"><span>Stuksprijs incl.</span><input type="number" step="0.01" data-p value="${l.unit_price_incl ?? ''}"></label>
          <label class="field"><span>Soort</span><select data-k><option value="">?</option>${SPOOL_KINDS.map(([k, t]) => `<option value="${k}" ${l.spool_kind === k ? 'selected' : ''}>${t}</option>`).join('')}</select></label></div>
          ${l.match ? `<div class="small muted">Herkend via ${esc(l.match)}</div>` : ''}
        </div>`).join('') || '<div class="card empty">Geen regels herkend. Je kunt de bestelling ook handmatig aanmaken via de bestellijst.</div>'}</div>
      <details class="section"><summary>Uitgelezen tekst</summary><pre class="small" style="white-space:pre-wrap;max-height:220px;overflow:auto">${esc(draft.text_preview || '')}</pre></details>
      <button class="btn grad block" ${draft.lines.length ? '' : 'disabled'}>${icon('cart')} Bestelling aanmaken (onderweg)</button>
    </form>`);
  $$('[data-fid]', sh.body).forEach((s) => (s.onchange = () => s.closest('[data-i]').querySelector('.newf').classList.toggle('hidden', !!s.value)));
  $('#rv', sh.body).onsubmit = async (e) => {
    e.preventDefault();
    const h = formData(e.target);
    const lines = $$('[data-i]', sh.body).map((c) => {
      const l = draft.lines[Number(c.dataset.i)];
      const fid = num(c.querySelector('[data-fid]').value);
      return { description: l.description, code: l.code, include: c.querySelector('[data-inc]').checked,
        filament_id: fid, quantity: num(c.querySelector('[data-q]').value) || 0, unit_price_incl: num(c.querySelector('[data-p]').value),
        spool_kind: c.querySelector('[data-k]').value || null,
        new: fid ? null : { manufacturer: c.querySelector('[data-nm]').value.trim(), material: c.querySelector('[data-nmat]').value.trim(), color_name: c.querySelector('[data-ncol]').value.trim(), article_number: l.code } };
    });
    const o = await run(() => api('/orders', { body: { ...h, ordered_at: draft.ordered_at, source_name: draft.source_name, lines } }), 'Bestelling staat onderweg');
    sh.close(); done(); openOrder(o.id, done);
  };
}

async function openOrder(id, onChange = () => {}) {
  let o = await api(`/orders/${id}`);
  const ed = can('editor');
  const sh = sheet('');
  const draw = () => {
    sh.body.innerHTML = `${head(`${esc(o.shop || 'Bestelling')} ${esc(o.reference || `#${o.id}`)}`, `${o.status} · ${o.units_received}/${o.units} ontvangen`)}
      <div class="progress" style="margin-bottom:12px"><i style="width:${o.units ? (100 * o.units_received) / o.units : 0}%"></i></div>
      ${ed && o.status === 'onderweg' ? `<button class="btn grad block" id="scanbox" style="min-height:52px">${icon('scan')} Dozen scannen</button>
        <div class="small muted" style="margin:6px 0 12px">Scan elke doos: de rol komt meteen op voorraad${o.location_id ? '' : ''} en er wordt een label geprint als dat aan staat. Onbekende barcodes koppel je één keer aan een regel.</div>` : ''}
      <div class="card list pad0">${o.lines.map((l) => `
        <div class="item">${l.color_hex ? swatchHtml(l) : `<span class="thumb" style="width:26px;height:26px">${icon('box')}</span>`}
          <div class="grow" style="min-width:0"><b>${esc(l.label)}</b><div class="small muted">${l.spool_kind ? `${esc(SPOOL_KIND_NL[l.spool_kind])} · ` : ''}${l.unit_price_incl != null ? `${eur(l.unit_price_incl)} · ` : ''}${l.code || l.article_number ? esc(l.code || l.article_number) : ''}${l.spool_ids.length ? ` · rollen ${l.spool_ids.map((s) => `#${s}`).join(', ')}` : ''}</div></div>
          <span class="badge ${l.received >= l.quantity ? 'ok' : 'warn'}">${nf(l.received)}/${nf(l.quantity)}</span>
          ${ed && o.status === 'onderweg' && l.received < l.quantity ? `<button class="btn sm" data-recv="${l.id}">+1</button>` : ''}
        </div>`).join('')}</div>
      ${o.notes ? `<div class="card small" style="margin-top:10px">${esc(o.notes)}</div>` : ''}
      <div class="row wrap" style="margin-top:14px">
        ${featOn('labels') && o.lines.some((l) => l.spool_ids.length) ? `<button class="btn" id="olbl">${icon('label')} Labels printen</button>` : ''}
        ${ed && o.status === 'onderweg' ? '<button class="btn" id="ocomplete">Afronden</button>' : ''}
        ${ed && !o.lines.some((l) => l.spool_ids.length) ? '<button class="btn danger" id="odel">Verwijderen</button>' : ''}
      </div>`;
    $$('[data-recv]', sh.body).forEach((b) => (b.onclick = async () => { const r = await run(() => api(`/orders/${id}/scan`, { body: { line_id: Number(b.dataset.recv) } }), (x) => `Ontvangen${x.labels_printed ? ', label geprint' : ''}`); o = r.order; draw(); onChange(); }));
    $('#olbl', sh.body)?.addEventListener('click', () => printLabels({ spool_ids: o.lines.flatMap((l) => l.spool_ids) }));
    $('#ocomplete', sh.body)?.addEventListener('click', async () => {
      const missing = o.units - o.units_received;
      if (missing && !(await confirmBox(`Er ontbreken nog ${missing} stuks. Toch afronden?`))) return;
      o = await run(() => api(`/orders/${id}/complete`, { method: 'POST' }), 'Afgerond'); draw(); onChange();
    });
    $('#odel', sh.body)?.addEventListener('click', async () => { if (!(await confirmBox('Bestelling verwijderen?'))) return; await run(() => api(`/orders/${id}`, { method: 'DELETE' }), 'Verwijderd'); sh.close(); onChange(); });
    $('#scanbox', sh.body)?.addEventListener('click', () => scanSheet({
      title: 'Dozen scannen', hint: `${o.shop || ''} ${o.reference || ''}`, continuous: true,
      onCode: async (code) => {
        try {
          const r = await api(`/orders/${id}/scan`, { body: { code } });
          if (r.matched) { o = r.order; draw(); onChange(); const l = o.lines.find((x) => x.id === r.line_id); return `✅ ${esc(l?.label || '')} (${o.units_received}/${o.units})${r.labels_printed ? ' · label geprint' : ''}`; }
          const open = o.lines.filter((l) => l.received < l.quantity);
          if (!open.length) return 'Alles is al ontvangen';
          const pick = await new Promise((res) => {
            const s2 = sheet(`${head('Welke regel is dit?', `Code ${esc(code)}`)}<div class="small muted" style="margin-bottom:8px">${esc(r.message)}</div><div class="card list pad0">${(r.line_ids ? open.filter((l) => r.line_ids.includes(l.id)) : open).map((l) => `<div class="item click" data-pick="${l.id}">${l.color_hex ? swatchHtml(l) : ''}<b class="grow">${esc(l.label)}${l.spool_kind ? ` <span class="pill">${esc(SPOOL_KIND_NL[l.spool_kind])}</span>` : ''}</b><span class="badge warn">${nf(l.received)}/${nf(l.quantity)}</span></div>`).join('')}</div>`);
            $$('[data-pick]', s2.body).forEach((x) => (x.onclick = () => { s2.close(); res(Number(x.dataset.pick)); }));
            s2.el.addEventListener('click', (e) => { if (e.target === s2.el || e.target.closest('[data-close]')) res(null); });
          });
          if (!pick) return 'Overgeslagen';
          const r2 = await api(`/orders/${id}/scan`, { body: { code, line_id: pick } });
          o = r2.order; draw(); onChange();
          return `✅ Gekoppeld en ontvangen (${o.units_received}/${o.units})${r2.labels_printed ? ' · label geprint' : ''}`;
        } catch (e) { return `⚠️ ${esc(e.message)}`; }
      },
    }));
  };
  draw();
}

async function inkoopGroups(el, params) {
  const ed = can('editor');
  const [groups, fr] = await Promise.all([api('/group-orders'), api('/friends').catch(() => ({ friends: [] }))]);
  el.innerHTML = `
    ${ed ? `<button class="btn grad" id="gnew" style="margin-bottom:12px">${icon('plus')} Nieuwe groepsbestelling</button>` : ''}
    <div class="card list pad0">${groups.map((g) => `
      <div class="item click" data-gid="${g.id}"><span class="thumb" style="width:36px;height:36px">${icon('users')}</span>
        <div class="grow"><b>${esc(g.title)}</b><div class="small muted">${esc(g.shop || '')} · ${g.per_person.length} deelnemer(s) · ${eur(g.total)}${g.deadline ? ` · sluit ${new Date(g.deadline).toLocaleDateString(LOCALE)}` : ''}</div></div>
        <span class="badge ${g.status === 'open' ? 'ok' : ''}">${g.status}</span></div>`).join('') || '<div class="empty">Nog geen groepsbestellingen</div>'}</div>
    ${fr.friends.length ? `<h2>Bij vrienden</h2><div id="fg" class="stack"><button class="btn" id="fgload">${icon('refresh')} Open groepsbestellingen van vrienden ophalen</button></div>` : ''}`;
  $$('[data-gid]', el).forEach((r) => (r.onclick = () => openGroupOrder(groups.find((g) => g.id === Number(r.dataset.gid)), () => inkoopGroups(el, new URLSearchParams()))));
  $('#gnew', el)?.addEventListener('click', () => groupForm(null, () => inkoopGroups(el, new URLSearchParams())));
  $('#fgload', el)?.addEventListener('click', async () => {
    $('#fg', el).innerHTML = '<div class="small muted">Ophalen…</div>';
    const parts = await Promise.all(fr.friends.map(async (f) => { try { return { f, list: await api(`/friends/${f.id}/group-orders`) }; } catch (e) { return { f, err: e.message }; } }));
    $('#fg', el).innerHTML = parts.map((p) => p.err ? `<div class="small muted">${esc(p.f.name)}: ${esc(p.err)}</div>` : p.list.map((g) => `
      <div class="card stack"><div class="row"><b class="grow">${esc(g.title)}</b><span class="small muted">${esc(p.f.name)}</span></div>
      <div class="small muted">${esc(g.shop || '')} · ${g.per_person.length} deelnemer(s)${g.deadline ? ` · sluit ${new Date(g.deadline).toLocaleDateString(LOCALE)}` : ''}${g.shipping_incl ? ` · verzending ${eur(g.shipping_incl)} (gedeeld)` : ''}</div>
      ${ed ? `<button class="btn sm" data-join="${p.f.id}|${g.uid}">${icon('plus')} Meedoen</button>` : ''}</div>`).join('')).join('') || '<div class="small muted">Geen open groepsbestellingen bij vrienden</div>';
    $$('[data-join]', el).forEach((b) => (b.onclick = () => {
      const [fid, uid] = b.dataset.join.split('|');
      const sh = sheet(`${head('Meedoen')}<form class="stack" id="jf">
        <label class="field"><span>Wat wil je bestellen</span><input type="text" name="description" required placeholder="bv. 3× PLA Basic zwart"></label>
        <div class="three"><label class="field"><span>Aantal</span><input type="number" name="quantity" value="1"></label>
        <label class="field"><span>Stuksprijs incl.</span><input type="number" step="0.01" name="unit_price_incl"></label>
        <label class="field"><span>Naam</span><input type="text" name="person" value="${esc(state.me?.display_name || '')}"></label></div>
        <label class="field"><span>Link (optioneel)</span><input type="url" name="url"></label>
        <button class="btn grad block">Toevoegen aan groepsbestelling</button></form>`);
      $('#jf', sh.body).onsubmit = async (e) => { e.preventDefault(); const d = formData(e.target); d.quantity = d.quantity || 1; d.unit_price_incl = d.unit_price_incl || 0; await run(() => api(`/friends/${fid}/group-orders/${uid}/join`, { body: d }), 'Toegevoegd, je vriend krijgt een melding'); sh.close(); };
    }));
  });
  if (params.get('group')) { const g = groups.find((x) => x.id === Number(params.get('group'))); if (g) openGroupOrder(g, () => inkoopGroups(el, new URLSearchParams())); }
}

function groupForm(g, done) {
  const sh = sheet(`${head(g ? 'Groepsbestelling wijzigen' : 'Nieuwe groepsbestelling', 'Je vrienden kunnen meedoen vanuit hun eigen SpoolBunker')}<form class="stack" id="gf">
    <label class="field"><span>Titel</span><input type="text" name="title" required value="${esc(g?.title || '')}" placeholder="bv. Bambu sale december"></label>
    <div class="two"><label class="field"><span>Winkel</span><input type="text" name="shop" value="${esc(g?.shop || 'Bambu Lab')}"></label>
    <label class="field"><span>Sluit op</span><input type="date" name="deadline" value="${g?.deadline ? g.deadline.slice(0, 10) : ''}"></label></div>
    <div class="two"><label class="field"><span>Verzendkosten incl.</span><input type="number" step="0.01" name="shipping_incl" value="${g?.shipping_incl ?? ''}"></label>
    <label class="field"><span>Korting incl. (totaal)</span><input type="number" step="0.01" name="discount_incl" value="${g?.discount_incl ?? ''}"></label></div>
    ${g ? `<label class="field"><span>Status</span><select name="status">${['open', 'besteld', 'ontvangen', 'afgerond'].map((s) => `<option ${g.status === s ? 'selected' : ''}>${s}</option>`).join('')}</select></label>` : ''}
    <label class="switch"><div class="grow">Zichtbaar voor vrienden (zij kunnen meedoen)</div><input type="checkbox" name="shared" ${g?.shared === false ? '' : 'checked'}></label>
    <label class="field"><span>Notitie</span><textarea name="notes" rows="2">${esc(g?.notes || '')}</textarea></label>
    <button class="btn grad block">Opslaan</button></form>`);
  $('#gf', sh.body).onsubmit = async (e) => {
    e.preventDefault();
    const d = formData(e.target); d.shipping_incl = d.shipping_incl || 0; d.discount_incl = d.discount_incl || 0; d.deadline = d.deadline ? `${d.deadline}T23:00:00` : null;
    const r = await run(() => api(g ? `/group-orders/${g.id}` : '/group-orders', { method: g ? 'PUT' : 'POST', body: d }), 'Opgeslagen');
    sh.close(); done(); openGroupOrder(r, done);
  };
}

function openGroupOrder(g, onChange) {
  const ed = can('editor');
  const sh = sheet('');
  const draw = () => {
    const text = `${g.title}${g.shop ? ` (${g.shop})` : ''}\n${g.per_person.map((p) => `• ${p.person}: ${eur(p.total)}${p.paid ? ' ✅ betaald' : ''}`).join('\n')}\nTotaal ${eur(g.total)} (verzending/korting naar verhouding verdeeld)`;
    sh.body.innerHTML = `${head(esc(g.title), `${esc(g.shop || '')} · ${g.status}${g.deadline ? ` · sluit ${new Date(g.deadline).toLocaleDateString(LOCALE)}` : ''}`)}
      <div class="kpis"><div class="card kpi"><b>${eur(g.goods_total)}</b><span>producten</span></div><div class="card kpi"><b>${eur((g.shipping_incl || 0) - (g.discount_incl || 0))}</b><span>verzending − korting</span></div><div class="card kpi"><b>${eur(g.total)}</b><span>totaal</span></div></div>
      <h2>Per persoon</h2>
      <div class="card list pad0">${g.per_person.map((p) => `<div class="item"><b class="grow">${esc(p.person)}</b><span class="small muted">${eur(p.goods)} + ${eur(p.share)}</span><b>${eur(p.total)}</b>${ed ? `<button class="btn sm ${p.paid ? 'primary' : ''}" data-paid="${esc(p.person)}">${p.paid ? '✓ betaald' : 'betaald?'}</button>` : ''}</div>`).join('') || '<div class="empty">Nog niemand</div>'}</div>
      <h2>Regels</h2>
      <div class="card list pad0">${g.lines.map((l) => `<div class="item"><div class="grow" style="min-width:0"><b>${esc(l.description)}</b><div class="small muted">${esc(l.person)} · ${nf(l.quantity)}× ${eur(l.unit_price_incl)}${l.url ? ` · <a href="${esc(l.url)}" target="_blank" rel="noopener">link</a>` : ''}</div></div><b>${eur(l.quantity * l.unit_price_incl)}</b>${ed ? `<button class="icon-btn sm" data-ldel="${l.id}">✕</button>` : ''}</div>`).join('') || '<div class="empty">Nog geen regels</div>'}</div>
      ${ed ? `<form class="card stack" id="gl" style="margin-top:10px">
        <div class="two"><input type="text" name="person" required placeholder="Naam" value="${esc(state.me?.display_name || '')}"><input type="text" name="description" required placeholder="Wat"></div>
        <div class="three"><input type="number" name="quantity" value="1" placeholder="Aantal"><input type="number" step="0.01" name="unit_price_incl" placeholder="Stuksprijs incl."><button class="btn">${icon('plus')} Regel</button></div></form>` : ''}
      <div class="row wrap" style="margin-top:12px">
        <a class="btn" target="_blank" rel="noopener" href="https://wa.me/?text=${encodeURIComponent(text)}">${icon('send')} Delen via WhatsApp</a>
        ${ed ? '<button class="btn" id="gedit">Wijzigen</button><button class="btn danger" id="gdel">Verwijderen</button>' : ''}
      </div>`;
    $$('[data-paid]', sh.body).forEach((b) => (b.onclick = async () => { const p = g.per_person.find((x) => x.person === b.dataset.paid); g = await run(() => api(`/group-orders/${g.id}/paid`, { body: { person: b.dataset.paid, paid: !p.paid } })); draw(); onChange(); }));
    $$('[data-ldel]', sh.body).forEach((b) => (b.onclick = async () => { g = await run(() => api(`/group-orders/${g.id}/lines/${b.dataset.ldel}`, { method: 'DELETE' })); draw(); onChange(); }));
    $('#gl', sh.body)?.addEventListener('submit', async (e) => { e.preventDefault(); const d = formData(e.target); d.quantity = d.quantity || 1; d.unit_price_incl = d.unit_price_incl || 0; g = await run(() => api(`/group-orders/${g.id}/lines`, { body: d })); draw(); onChange(); });
    $('#gedit', sh.body)?.addEventListener('click', () => { sh.close(); groupForm(g, onChange); });
    $('#gdel', sh.body)?.addEventListener('click', async () => { if (!(await confirmBox('Groepsbestelling verwijderen?'))) return; await run(() => api(`/group-orders/${g.id}`, { method: 'DELETE' }), 'Verwijderd'); sh.close(); onChange(); });
  };
  draw();
}

// ================================================================== uitlenen / lenen
VIEWS.uitlenen = async (view, params) => {
  const ed = can('editor');
  const [open, all, reqs, sales] = await Promise.all([api('/loans'), api('/loans?open_only=false'), api('/friend-requests').catch(() => []), api('/sales').catch(() => [])]);
  const done = all.filter((l) => l.returned_at).slice(0, 20);
  const dt = (d) => new Date(d).toLocaleDateString(LOCALE);
  const sw = (hex, ic = 'hand') => (hex ? swatchHtml({ color_hex: hex }) : `<span class="thumb" style="width:26px;height:26px">${icon(ic)}</span>`);
  const row = (l) => `<div class="item">${sw(l.color_hex)}
    <div class="grow" style="min-width:0"><b>${esc(l.label)}</b><div class="small muted">${l.direction === 'out' ? `uitgeleend aan <b>${esc(l.person)}</b>` : `geleend van <b>${esc(l.person)}</b>`}${l.quantity !== 1 ? ` · ${nf(l.quantity)}×` : ''} · sinds ${dt(l.created_at)}${l.due_at && !l.returned_at ? ` · terug vóór ${dt(l.due_at)}` : ''}${l.returned_at ? ` · terug op ${dt(l.returned_at)}` : ''}${l.note ? ` · ${esc(l.note)}` : ''}</div></div>
    ${l.friend_id ? `<span class="pill" title="${l.synced === false ? 'Nog niet bij je vriend bijgewerkt' : 'Gekoppelde vriend: staat ook in zijn app'}">${icon('users')}${l.synced === false ? ' !' : ''}</span>` : ''}
    ${l.overdue ? '<span class="pill warn">te laat</span>' : ''}${ed && !l.returned_at ? `<button class="btn sm" data-ret="${l.id}">Terug</button>` : ''}</div>`;
  const STATUS = { open: ['warn', 'wacht op antwoord'], uitgeleend: ['ok', 'uitgeleend'], verkocht: ['ok', 'verkocht'], afgewezen: ['', 'afgewezen'] };
  const reqIn = reqs.filter((r) => r.direction === 'in' && r.status === 'open');
  const reqOut = reqs.filter((r) => r.direction === 'out').slice(0, 8);
  const salesOut = sales.filter((x) => x.direction === 'out');
  const salesIn = sales.filter((x) => x.direction === 'in');
  view.innerHTML = `
    ${ed ? `<div class="row wrap" style="margin-bottom:12px"><button class="btn grad" id="lout">${icon('hand')} Iets uitlenen</button><button class="btn" id="lin">${icon('plus')} Iets geleend</button></div>
      <div class="small muted" style="margin-bottom:10px">Een rol uitlenen kan ook vanuit de rol zelf. Leen je uit aan een gekoppelde vriend, dan staat het bij hem automatisch als geleend. Na de afgesproken datum krijg je een herinnering.</div>` : ''}
    ${reqIn.length ? `<h2>Verzoeken van vrienden (${reqIn.length})</h2><div class="card list pad0">${reqIn.map((r) => `
      <div class="item click" data-req="${r.id}">${sw(r.color_hex, 'bell')}<div class="grow" style="min-width:0"><b>${esc(r.label)}</b>
        <div class="small muted">${esc(r.from_user || r.friend)} (${esc(r.friend)}) vraagt ${nf(r.quantity)}× · ${ago(r.created_at)}${r.message ? ` · “${esc(r.message)}”` : ''}</div></div>
        <span class="btn sm grad">Beantwoorden</span></div>`).join('')}</div>` : ''}
    <h2>Uitgeleend (${open.filter((l) => l.direction === 'out').length})</h2>
    <div class="card list pad0">${open.filter((l) => l.direction === 'out').map(row).join('') || '<div class="empty">Niets uitgeleend</div>'}</div>
    <h2>Geleend van anderen (${open.filter((l) => l.direction === 'in').length})</h2>
    <div class="card list pad0">${open.filter((l) => l.direction === 'in').map(row).join('') || '<div class="empty">Niets geleend</div>'}</div>
    ${salesOut.length ? `<h2>Verkocht, wacht op betaling (${salesOut.length})</h2><div class="card list pad0">${salesOut.map((x) => `
      <div class="item">${sw(x.color_hex, 'cart')}<div class="grow" style="min-width:0"><b>${esc(x.label)}</b><div class="small muted">verkocht aan <b>${esc(x.person)}</b> · ${dt(x.created_at)}</div></div>
        <b>${x.price_incl != null ? eur(x.price_incl) : ''}</b>${ed ? `<button class="btn sm" data-paid="${x.id}">Betaald</button>` : ''}</div>`).join('')}</div>` : ''}
    ${salesIn.length ? `<h2>Gekocht van vrienden, nog te betalen (${salesIn.length})</h2><div class="card list pad0">${salesIn.map((x) => `
      <div class="item">${sw(x.color_hex, 'cart')}<div class="grow" style="min-width:0"><b>${esc(x.label)}</b><div class="small muted">van <b>${esc(x.person)}</b> · ${dt(x.created_at)} · staat in je voorraad</div></div>
        <b>${x.price_incl != null ? eur(x.price_incl) : ''}</b></div>`).join('')}</div>` : ''}
    ${reqOut.length ? `<h2>Mijn verzoeken</h2><div class="card list pad0">${reqOut.map((r) => `
      <div class="item">${sw(r.color_hex, 'send')}<div class="grow" style="min-width:0"><b>${esc(r.label)}</b><div class="small muted">aan ${esc(r.friend)} · ${ago(r.created_at)}${r.answer ? ` · “${esc(r.answer)}”` : ''}</div></div>
        <span class="pill ${STATUS[r.status]?.[0] || ''}">${STATUS[r.status]?.[1] || esc(r.status)}</span></div>`).join('')}</div>` : ''}
    ${done.length ? `<h2>Teruggebracht</h2><div class="card list pad0">${done.map(row).join('')}</div>` : ''}`;
  $$('[data-ret]', view).forEach((b) => (b.onclick = async () => { const r = await run(() => api(`/loans/${b.dataset.ret}/return`, { method: 'POST' })); toast(r.synced === false ? 'Teruggebracht. Je vriend is niet bereikbaar; zijn overzicht wordt niet bijgewerkt.' : 'Teruggebracht', r.synced === false); render(); }));
  $$('[data-paid]', view).forEach((b) => (b.onclick = async () => { if (!(await confirmBox('Is deze verkoop betaald? De rol verdwijnt dan uit je voorraad (archief).'))) return; const r = await run(() => api(`/sales/${b.dataset.paid}/paid`, { body: { paid: true } })); toast(r.synced === false ? 'Betaald. Je vriend is niet bereikbaar om dit door te geven.' : 'Verkoop voldaan'); render(); }));
  $$('[data-req]', view).forEach((r) => (r.onclick = () => decideRequest(Number(r.dataset.req), render)));
  $('#lout', view)?.addEventListener('click', async () => {
    const code = await scanSheet({ title: 'Welke rol leen je uit?', hint: 'Scan het label van de rol, of typ het rolnummer' });
    if (!code) return;
    const r = await run(() => api(`/barcode/${encodeURIComponent(/^\d+$/.test(code) ? `SC${code}` : code)}`));
    if (r.type === 'spool') loanSheet({ spool_id: r.spool_id }, render);
    else if (r.type === 'item') loanSheet({ item_id: r.item_id }, render);
    else loanSheet({ label: null }, render);
  });
  $('#lin', view)?.addEventListener('click', () => loanSheet({}, render, 'in'));
  if (params?.get('request')) decideRequest(Number(params.get('request')), render);
};

// Verzoek van een vriend: uitlenen, verkopen of afwijzen
async function decideRequest(id, done = () => {}) {
  const r = await api(`/friend-requests/${id}`);
  const ed = can('editor');
  if (r.status !== 'open' || r.direction !== 'in') {
    sheet(`${head(esc(r.label), `${esc(r.friend)}`)}<div class="card">Dit verzoek is al afgehandeld: <b>${esc(r.status)}</b>${r.decided_by ? ` door ${esc(r.decided_by)}` : ''}.</div>`);
    return;
  }
  const want = Math.max(1, Math.round(r.quantity || 1));
  const due = new Date(Date.now() + (state.meta.loan_default_days || 14) * 864e5).toISOString().slice(0, 10);
  const firstPrice = r.spools.find((s) => s.price_incl != null)?.price_incl;
  const sh = sheet(`${head(esc(r.label), `Verzoek van ${esc(r.from_user || r.friend)} (${esc(r.friend)}) · ${ago(r.created_at)}`)}
    <div class="card stack">
      <div><b>${nf(r.quantity)}×</b> gevraagd${r.message ? `<div class="muted" style="margin-top:4px">“${esc(r.message)}”</div>` : ''}${r.contact ? `<div class="small muted">Contact: ${esc(r.contact)}</div>` : ''}</div>
    </div>
    ${ed ? `<form class="stack" id="dq" style="margin-top:12px">
      <div class="seg" id="dmode"><button type="button" data-m="loan" class="on">${icon('hand')} Uitlenen</button><button type="button" data-m="sale">${icon('cart')} Verkopen</button><button type="button" data-m="reject">Afwijzen</button></div>
      <div id="dspools"><div class="small muted" style="margin:4px 0 6px">Welke rol(len) geef je mee? (oudste/aangebroken eerst)</div>
        <div class="card list pad0">${r.spools.map((s, i) => `<label class="item"><input type="checkbox" name="sp" value="${s.id}" ${i < want ? 'checked' : ''} style="width:20px;height:20px">
          <div class="grow"><b>#${s.id}</b> <span class="small muted">${g(s.remaining_weight)} · ${esc(s.status)}${s.location ? ` · ${esc(s.location)}` : ''}${s.spool_kind ? ` · ${esc(SPOOL_KIND_NL[s.spool_kind] || '')}` : ''}</span></div></label>`).join('') || '<div class="empty">Je hebt hier geen rollen meer van op voorraad</div>'}</div></div>
      <label class="field" id="ddue"><span>Terug vóór</span><input type="date" name="due_at" value="${due}"></label>
      <label class="field hidden" id="dprice"><span>Prijs per rol (incl. btw)</span><div class="input-eur"><input type="number" step="0.01" name="price_incl" value="${firstPrice ?? ''}"></div></label>
      <label class="field"><span>Bericht aan ${esc(r.from_user || r.friend)} (optioneel)</span><input type="text" name="message" placeholder="bv. ligt klaar in de werkplaats"></label>
      <button class="btn grad block" id="dgo">${icon('hand')} Uitlenen</button>
      <div class="small muted" id="dhint">De rol staat bij jou als uitgeleend en bij ${esc(r.friend)} als geleend.</div>
    </form>` : '<div class="muted">Alleen een gebruiker met bewerkrechten kan dit verzoek beantwoorden.</div>'}`);
  if (!ed) return;
  let mode = 'loan';
  const TXT = {
    loan: [`${icon('hand')} Uitlenen`, `De rol staat bij jou als uitgeleend en bij ${esc(r.friend)} als geleend.`],
    sale: [`${icon('cart')} Verkopen`, `De rol komt in de voorraad van ${esc(r.friend)}. Bij jou staat hij als verkocht tot je aangeeft dat er betaald is.`],
    reject: ['Afwijzen', `${esc(r.friend)} krijgt een melding, met je bericht.`],
  };
  const setMode = (m) => {
    mode = m;
    $$('#dmode [data-m]', sh.body).forEach((b) => b.classList.toggle('on', b.dataset.m === m));
    $('#dspools', sh.body).classList.toggle('hidden', m === 'reject');
    $('#ddue', sh.body).classList.toggle('hidden', m !== 'loan');
    $('#dprice', sh.body).classList.toggle('hidden', m !== 'sale');
    $('#dgo', sh.body).innerHTML = TXT[m][0];
    $('#dgo', sh.body).classList.toggle('danger', m === 'reject');
    $('#dgo', sh.body).classList.toggle('grad', m !== 'reject');
    $('#dhint', sh.body).innerHTML = TXT[m][1];
  };
  $$('#dmode [data-m]', sh.body).forEach((b) => (b.onclick = () => setMode(b.dataset.m)));
  $('#dq', sh.body).onsubmit = async (e) => {
    e.preventDefault();
    const f = e.target;
    const spool_ids = $$('[name=sp]:checked', f).map((c) => Number(c.value));
    if (mode !== 'reject' && !spool_ids.length) return toast('Kies minstens één rol', true);
    if (mode === 'sale' && !num(f.price_incl.value) && !(await confirmBox('Geen prijs ingevuld. Toch verkopen?'))) return;
    await run(() => api(`/friend-requests/${id}/decide`, { body: { decision: mode, spool_ids, due_at: f.due_at.value ? `${f.due_at.value}T12:00:00` : null, price_incl: num(f.price_incl.value), message: f.message.value || null } }),
      { loan: 'Uitgeleend; staat ook bij je vriend', sale: 'Verkocht; de rol staat nu in de voorraad van je vriend', reject: 'Afgewezen' }[mode]);
    sh.close(); done();
  };
}

// ================================================================== statistieken
VIEWS.statistieken = async (view, params) => {
  const per = params.get('p') || localStorage.getItem('fv_stats_p') || '30d';
  localStorage.setItem('fv_stats_p', per);
  const s = await api(`/stats?period=${per}`);
  const kg = (v) => (v >= 1000 ? `${nf(v / 1000, v >= 10000 ? 1 : 2)} kg` : `${nf(v)} g`);
  const short = (v) => (v >= 1000 ? `${nf(v / 1000, 1)}kg` : `${nf(v)}g`);
  const hbars = (list, fmt = kg, color) => { const max = Math.max(1, ...list.map((x) => x.grams)); return list.length ? list.map((m) => `<div><div class="row small"><span class="grow">${color ? `<span class="swatch" style="--c:${m.color_hex};width:14px;height:14px;vertical-align:-2px"></span> ` : ''}<b>${esc(m.name)}</b></span><span>${fmt(m.grams)}</span></div><div class="hbar"><i style="width:${(100 * m.grams) / max}%"></i></div></div>`).join('') : '<div class="empty">—</div>'; };
  const unitTxt = { dag: 'per dag', week: 'per week', maand: 'per maand' }[s.unit];
  const P = [['7d', 'Week'], ['14d', '2 weken'], ['30d', 'Maand'], ['3m', '3 mnd'], ['6m', '6 mnd'], ['12m', 'Jaar'], ['24m', '2 jaar']];
  const delta = s.change_pct == null ? '' : `<div class="d ${s.change_pct > 0 ? 'up' : 'down'}">${s.change_pct > 0 ? '▲' : '▼'} ${Math.abs(s.change_pct)}% t.o.v. vorige periode</div>`;
  const wdMax = Math.max(1, ...s.by_weekday.map((d) => d.grams));
  const pt = s.printer_totals;
  view.innerHTML = `
    <div class="chips" style="margin-bottom:6px">${P.map(([k, t]) => `<a class="chip ${k === per ? 'on' : ''}" href="#/statistieken?p=${k}">${t}</a>`).join('')}</div>
    <div class="small muted" style="margin-bottom:12px">${new Date(s.start).toLocaleDateString(LOCALE, { day: 'numeric', month: 'short', year: 'numeric' })} t/m ${new Date(s.end).toLocaleDateString(LOCALE, { day: 'numeric', month: 'short', year: 'numeric' })}</div>
    <div class="kpis">
      <div class="card kpi"><b>${kg(s.total_usage_g)}</b><span>verbruikt</span>${delta}</div>
      <div class="card kpi"><b>${kg(s.avg_per_day_g)}</b><span>gemiddeld per dag${s.active_days != null ? ` · ${s.active_days} actieve dagen` : ''}</span></div>
      <div class="card kpi"><b>${eur(s.total_cost)}</b><span>kosten filament (${eur(s.cost_per_day)}/dag)</span></div>
      <div class="card kpi"><b>${eur(s.total_spend)}</b><span>ingekocht${s.avg_price_kg ? ` · gem. ${eur(s.avg_price_kg)}/kg` : ''}</span></div>
      <div class="card kpi"><b>${s.spools_added} / ${s.spools_emptied}</b><span>rollen erbij / leeg${s.avg_spool_days != null ? ` · rol gaat ±${s.avg_spool_days} dagen mee` : ''}</span></div>
      <div class="card kpi"><b>${nf(s.stock.spools)}</b><span>rollen op voorraad · ${kg(s.stock.grams)} · ${eur(s.stock.value)}</span></div>
      ${s.printers.length ? `<div class="card kpi"><b>${nf(pt.hours, 1)} u</b><span>geprint · ${pt.prints} prints</span></div>
      <div class="card kpi"><b>${pt.success_pct != null ? `${pt.success_pct}%` : '—'}</b><span>gelukt · ${pt.failed} mislukt, ${pt.cancelled} gestopt</span></div>` : ''}
    </div>
    <h2>Verbruik ${unitTxt}</h2><div class="card">${statBars(s.buckets, s.usage_g, short)}</div>
    <h2>Kosten en inkoop ${unitTxt}</h2><div class="card stack"><div class="small muted">Kosten van verbruikt filament</div>${statBars(s.buckets, s.usage_cost, (v) => `€${nf(v)}`)}
      <div class="small muted">Ingekocht</div><div class="alt">${statBars(s.buckets, s.spend, (v) => `€${nf(v)}`)}</div></div>
    ${s.printers.length ? `<h2>Printen ${unitTxt}</h2><div class="card">${statBars(s.buckets, s.print_hours, (v) => `${nf(v, 1)}u`)}</div>
      <h2>Per printer</h2><div class="card list pad0">${s.printers.map((p) => `<a class="item click" href="#/printers?p=${p.id}"><span class="thumb" style="width:32px;height:32px">${icon('printer')}</span><div class="grow"><b>${esc(p.name)}</b> <span class="muted small">${esc(p.model || '')}</span><div class="small muted">${p.prints} prints · ${p.ok} gelukt · ${p.failed} mislukt · ${p.cancelled} gestopt${p.longest_min ? ` · langste ${Math.floor(p.longest_min / 60)}u${p.longest_min % 60}m` : ''}${p.grams ? ` · ${kg(p.grams)} (RFID)` : ''}</div></div><b>${nf(p.hours, 1)} u</b>${p.success_pct != null ? `<span class="pill ${p.success_pct >= 90 ? 'ok' : 'warn'}">${p.success_pct}%</span>` : ''}</a>`).join('')}</div>` : ''}
    ${s.forecast.length ? `<h2>Wanneer is het op?</h2><div class="card list pad0">${s.forecast.map((f) => `<div class="item">${swatchHtml(f)}<div class="grow" style="min-width:0"><b>${esc(f.label)}</b><div class="small muted">${nf(f.per_day, 1)} g per dag · nog ${g(f.left_g)} · op rond ${new Date(f.empty_on).toLocaleDateString(LOCALE, { day: 'numeric', month: 'short' })}</div></div><span class="pill ${f.days_left < 21 ? 'warn' : ''}">${f.days_left < 1 ? 'vandaag' : `±${f.days_left} d`}</span></div>`).join('')}</div>` : ''}
    <h2>Meest gebruikt</h2><div class="card list pad0">${s.top_filaments.map((f, i) => `<div class="item"><span class="muted" style="width:18px">${i + 1}</span>${swatchHtml(f)}<b class="grow">${esc(f.label)}</b><span>${kg(f.grams)}</span></div>`).join('') || '<div class="empty">Geen verbruik in deze periode</div>'}</div>
    <div class="grid wide" style="margin-top:4px">
      <div><h2>Per materiaal</h2><div class="card stack">${hbars(s.by_material)}</div></div>
      <div><h2>Per merk</h2><div class="card stack">${hbars(s.by_manufacturer)}</div></div>
      <div><h2>Per kleur</h2><div class="card stack">${hbars(s.by_color.map((c) => ({ ...c, name: c.name })), kg, true)}</div></div>
      <div><h2>Hoe geregistreerd</h2><div class="card stack">${hbars(s.by_source)}</div></div>
      <div><h2>Per weekdag</h2><div class="card"><div class="wd">${s.by_weekday.map((d) => `<div style="--a:${(0.12 + 0.7 * d.grams / wdMax).toFixed(2)}">${d.name}<b>${short(d.grams)}</b></div>`).join('')}</div></div></div>
      <div><h2>Voorraad per locatie</h2><div class="card stack">${hbars(s.stock.per_location)}</div></div>
    </div>`;
};

// ================================================================== telronde (inventarisatie)
VIEWS.telronde = async (view) => {
  await loadRefs();
  const ed = can('editor');
  const list = await api('/counts');
  const active = list.find((c) => c.status === 'bezig');
  if (!active) {
    view.innerHTML = `
      <div class="card stack">
        <b>${icon('clipboard')} Nieuwe telronde</b>
        <div class="small muted">Loop langs je kasten en scan het label van elke rol (of tik hem aan in de lijst). Aan het eind zie je wat ontbreekt, wat extra is gevonden en kun je meteen gewichten bijwerken.</div>
        ${ed ? `<label class="field"><span>Welke locatie</span><select id="cloc" data-num>${locationOptions('', { none: 'Alle locaties', storageOnly: true })}</select></label>
        <button class="btn grad block" id="cstart">${icon('clipboard')} Start telronde</button>` : ''}
      </div>
      ${list.length ? `<h2>Eerdere telrondes</h2><div class="card list pad0">${list.map((c) => `<div class="item"><div class="grow"><b>${esc(c.location)}</b><div class="small muted">${fmtDate(c.finished_at || c.created_at)} · ${esc(c.started_by || '')}</div></div><span class="pill ${c.missing_count ? 'warn' : 'ok'}">${c.found_count}/${c.expected_count}${c.missing_count ? ` · ${c.missing_count} weg` : ''}${c.extra_count ? ` · ${c.extra_count} extra` : ''}</span></div>`).join('')}</div>` : ''}`;
    $('#cstart', view)?.addEventListener('click', async () => { await run(() => api('/counts', { body: { location_id: num($('#cloc', view).value) } })); render(); });
    return;
  }
  let c = await api(`/counts/${active.id}`);
  const draw = () => {
    const pct = c.expected_count ? (100 * c.found_count) / c.expected_count : 100;
    view.innerHTML = `
      <div class="card stack">
        <div class="row"><b class="grow">${icon('clipboard')} Telronde: ${esc(c.location)}</b><span class="small muted">${esc(c.started_by || '')}</span></div>
        <div class="progress"><i style="width:${pct}%"></i></div>
        <div class="small">${c.found_count} van ${c.expected_count} gevonden${c.extra_count ? ` · <b>${c.extra_count} extra</b>` : ''}</div>
        ${ed ? `<div class="row wrap"><button class="btn grad grow" id="cscan">${icon('scan')} Scannen</button><button class="btn" id="cfin">Afronden</button><button class="btn danger" id="cdel">Stoppen</button></div>` : ''}
      </div>
      <h2>Nog niet gevonden (${c.rows.filter((r) => r.expected && !r.found).length})</h2>
      <div class="card list pad0">${c.rows.filter((r) => r.expected && !r.found).map((r) => `<div class="item">${r.color_hex ? swatchHtml(r) : ''}<div class="grow"><b>${esc(r.label)}</b><div class="small muted">${esc(r.location || '')} · ${g(r.remaining)}</div></div>${ed ? `<button class="btn sm" data-found="${r.spool_id}">Gevonden</button>` : ''}</div>`).join('') || '<div class="empty">Alles gevonden 🎉</div>'}</div>
      <h2>Gevonden</h2>
      <div class="card list pad0">${c.rows.filter((r) => r.found).map((r) => `<div class="item">${r.color_hex ? swatchHtml(r) : ''}<div class="grow"><b>${esc(r.label)}</b><div class="small muted">${r.expected ? esc(r.location || '') : '<b>extra: hoort hier niet</b>'}${r.weight ? ` · gewogen ${g(r.weight)} bruto` : ''}</div></div>${ed ? `<button class="icon-btn sm" data-undo="${r.spool_id}">↶</button>` : ''}</div>`).join('') || '<div class="empty">Nog niets</div>'}</div>`;
    $$('[data-found]', view).forEach((b) => (b.onclick = async () => { c = (await run(() => api(`/counts/${c.id}/scan`, { body: { spool_id: Number(b.dataset.found) } }))).count; draw(); }));
    $$('[data-undo]', view).forEach((b) => (b.onclick = async () => { c = (await run(() => api(`/counts/${c.id}/scan`, { body: { spool_id: Number(b.dataset.undo), undo: true } }))).count; draw(); }));
    $('#cdel', view)?.addEventListener('click', async () => { if (await confirmBox('Telronde stoppen zonder op te slaan?')) { await run(() => api(`/counts/${c.id}`, { method: 'DELETE' })); render(); } });
    $('#cscan', view)?.addEventListener('click', () => scanSheet({ title: 'Rollen scannen', hint: 'Scan het label van elke rol', continuous: true,
      onCode: async (code) => {
        try {
          const r = await api(`/counts/${c.id}/scan`, { body: { code: /^\d+$/.test(code) ? `SC${code}` : code } });
          if (!r.ok) return `⚠️ ${esc(r.message)}`;
          c = r.count; draw();
          return `${r.expected ? '✅' : '➕ extra:'} ${esc(r.label)} (${c.found_count}/${c.expected_count})`;
        } catch (e) { return `⚠️ ${esc(e.message)}`; }
      } }));
    $('#cfin', view)?.addEventListener('click', () => {
      const sh = sheet(`${head('Telronde afronden', `${c.missing_count} niet gevonden · ${c.extra_count} extra`)}<form class="stack" id="ff">
        <label class="field"><span>Niet gevonden rollen</span><select name="missing"><option value="keep">Laten staan (ik zoek later)</option><option value="archive">Archiveren als kwijt</option></select></label>
        ${c.location_id ? '<label class="switch"><div class="grow">Extra gevonden rollen naar deze locatie verplaatsen</div><input type="checkbox" name="move_extra" checked></label>' : ''}
        <label class="switch"><div class="grow">Ingevoerde gewichten overnemen</div><input type="checkbox" name="apply_weights" checked></label>
        <button class="btn grad block">Afronden</button></form>`);
      $('#ff', sh.body).onsubmit = async (e) => { e.preventDefault(); const d = formData(e.target); const r = await run(() => api(`/counts/${c.id}/finish`, { body: d }), 'Telronde afgerond'); sh.close(); toast(`${r.found_count}/${r.expected_count} gevonden${r.result.archived.length ? `, ${r.result.archived.length} gearchiveerd` : ''}${r.result.moved.length ? `, ${r.result.moved.length} verplaatst` : ''}`); render(); };
    });
  };
  draw();
};

// ================================================================== kleur zoeken
function hexToLab(hex) {
  const h = (hex || '#888888').replace('#', '');
  let [r, g2, b] = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) / 255);
  [r, g2, b] = [r, g2, b].map((v) => (v > 0.04045 ? ((v + 0.055) / 1.055) ** 2.4 : v / 12.92));
  let x = (r * 0.4124 + g2 * 0.3576 + b * 0.1805) / 0.95047, y = r * 0.2126 + g2 * 0.7152 + b * 0.0722, z = (r * 0.0193 + g2 * 0.1192 + b * 0.9505) / 1.08883;
  [x, y, z] = [x, y, z].map((v) => (v > 0.008856 ? Math.cbrt(v) : 7.787 * v + 16 / 116));
  return [116 * y - 16, 500 * (x - y), 200 * (y - z)];
}
function deltaE(h1, h2) { const a = hexToLab(h1), b = hexToLab(h2); return Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]); }
const matchWord = (d) => (d < 5 ? 'vrijwel gelijk' : d < 12 ? 'erg dichtbij' : d < 22 ? 'lijkt erop' : 'anders');

VIEWS.kleur = async (view) => {
  const [fils, fr] = await Promise.all([api('/filaments'), api('/friends').catch(() => ({ friends: [] }))]);
  let color = localStorage.getItem('fv_color_q') || '#18800C';
  let friendStock = null;
  view.innerHTML = `
    <div class="card stack">
      <div class="small muted">Kies een kleur, of maak een foto en tik op de kleur die je zoekt. De app zoekt de rollen die er het meest op lijken${fr.friends.length ? ', ook bij je vrienden' : ''}.</div>
      <div class="row wrap"><input type="color" id="cq" class="colorpick" value="${color}"><span class="code" id="chex">${color}</span>
        <label class="btn">${icon('scan')} Foto<input type="file" id="cphoto" accept="image/*" capture="environment" hidden></label>
        ${fr.friends.length ? '<label class="row small"><input type="checkbox" id="cfr"> ook bij vrienden</label>' : ''}</div>
      <div id="cimg"></div>
    </div>
    <div id="cres" class="stack" style="margin-top:12px"></div>`;
  const draw = () => {
    $('#chex').textContent = color;
    localStorage.setItem('fv_color_q', color);
    const mine = fils.filter((f) => (f.stock_count || 0) > 0).map((f) => ({ ...f, d: Math.min(...(f.color_hexes?.length ? f.color_hexes : [f.color_hex]).map((h) => deltaE(color, h))) })).sort((a, b) => a.d - b.d).slice(0, 8);
    const theirs = (friendStock || []).flatMap((x) => (x.filaments || []).map((f) => ({ ...f, friend: x.friend, d: Math.min(...(f.color_hexes?.length ? f.color_hexes : [f.color_hex]).map((h) => deltaE(color, h))) }))).sort((a, b) => a.d - b.d).slice(0, 8);
    $('#cres').innerHTML = `<h2>Bij jou</h2><div class="card list pad0">${mine.map((f) => `<div class="item click" data-f="${f.id}">${swatchHtml(f, 34)}<div class="grow"><b>${esc(f.label)}</b><div class="small muted">${f.stock_count} op voorraad · ${matchWord(f.d)}</div></div><span class="pill ${f.d < 12 ? 'ok' : ''}">ΔE ${nf(f.d, 0)}</span></div>`).join('') || '<div class="empty">Geen rollen op voorraad</div>'}</div>
      ${friendStock ? `<h2>Bij vrienden</h2><div class="card list pad0">${theirs.map((f) => `<div class="item">${swatchHtml(f, 34)}<div class="grow"><b>${esc(f.manufacturer)} ${esc(f.material)} ${esc(f.name)}</b><div class="small muted">${esc(f.friend)} · ${f.count}× · ${matchWord(f.d)}</div></div><span class="pill ${f.d < 12 ? 'ok' : ''}">ΔE ${nf(f.d, 0)}</span></div>`).join('') || '<div class="empty">Niets gevonden</div>'}</div>` : ''}`;
    $$('[data-f]', $('#cres')).forEach((r) => (r.onclick = () => editFilament(fils.find((f) => f.id === Number(r.dataset.f)))));
  };
  $('#cq').oninput = (e) => { color = e.target.value; draw(); };
  $('#cfr')?.addEventListener('change', async (e) => {
    if (!e.target.checked) { friendStock = null; return draw(); }
    $('#cres').insertAdjacentHTML('beforeend', '<div class="small muted">Vrienden ophalen…</div>');
    friendStock = (await Promise.all(fr.friends.map(async (f) => { try { const s = await api(`/friends/${f.id}/stock`); return { friend: f.name, filaments: s.filaments }; } catch { return { friend: f.name, filaments: [] }; } })));
    draw();
  });
  $('#cphoto').onchange = (e) => {
    const file = e.target.files[0]; if (!file) return;
    const img = new Image();
    img.onload = () => {
      const max = 900, sc = Math.min(1, max / Math.max(img.width, img.height));
      const cv = document.createElement('canvas'); cv.width = img.width * sc; cv.height = img.height * sc;
      const cx = cv.getContext('2d'); cx.drawImage(img, 0, 0, cv.width, cv.height);
      $('#cimg').innerHTML = '<div class="small muted" style="margin:6px 0">Tik op de kleur in de foto</div><div class="photo-pick"></div>';
      $('.photo-pick').appendChild(cv);
      const pick = (x, y) => {
        const d = cx.getImageData(Math.max(0, x - 3), Math.max(0, y - 3), 7, 7).data;
        let r = 0, g2 = 0, b = 0, n = 0;
        for (let i = 0; i < d.length; i += 4) { r += d[i]; g2 += d[i + 1]; b += d[i + 2]; n++; }
        color = `#${[r, g2, b].map((v) => Math.round(v / n).toString(16).padStart(2, '0')).join('')}`;
        $('#cq').value = color; draw();
      };
      cv.onclick = (ev) => { const rc = cv.getBoundingClientRect(); pick((ev.clientX - rc.left) * (cv.width / rc.width), (ev.clientY - rc.top) * (cv.height / rc.height)); };
      pick(cv.width / 2, cv.height / 2);
    };
    img.src = URL.createObjectURL(file);
  };
  draw();
};

// ================================================================== hulp & feedback
const FB_TYPES = [['bug', '🐞 Bug'], ['idee', '💡 Idee'], ['spelfout', '✏️ Spelfout'], ['vraag', '❓ Vraag'], ['overig', 'Overig']];
const FB_SEV = [['laag', 'Laag'], ['normaal', 'Normaal'], ['hoog', 'Hoog'], ['kritiek', 'Kritiek']];
const FB_STATUS = { open: ['warn', 'Open'], in_behandeling: ['info', 'In behandeling'], opgelost: ['ok', 'Opgelost'], afgewezen: ['', 'Afgewezen'], dubbel: ['', 'Dubbel'] };
const sevPill = (s) => `<span class="pill sev-${esc(s)}">${esc((FB_SEV.find((x) => x[0] === s) || [s, s])[1])}</span>`;
const stPill = (s) => `<span class="pill ${FB_STATUS[s]?.[0] || ''}">${esc(FB_STATUS[s]?.[1] || s)}</span>`;
const typeTxt = (t) => (FB_TYPES.find((x) => x[0] === t) || [t, t])[1];

async function loadFeedbackState() {
  try { state.fb = await api('/feedback/me'); } catch { state.fb = { feedback: true, online: false }; }
  const { route, params } = parseHash();
  drawNav(route, params);
}

let h2cLib = null;
function loadH2C() {
  if (window.html2canvas) return Promise.resolve();
  if (!h2cLib) h2cLib = new Promise((ok, fail) => { const s = document.createElement('script'); s.src = 'vendor/html2canvas.min.js'; s.onload = ok; s.onerror = () => fail(new Error('Schermafbeelding kon niet laden')); document.head.appendChild(s); });
  return h2cLib;
}
// color-mix() geeft "color(srgb …)", dat kent html2canvas niet: omzetten naar rgba()
const srgbToRgba = (v) => v.replace(/color\(srgb ([\d.e+-]+) ([\d.e+-]+) ([\d.e+-]+)(?: \/ ([\d.e+-]+))?\)/g, (_, r, g2, b, a) => `rgba(${Math.round(r * 255)}, ${Math.round(g2 * 255)}, ${Math.round(b * 255)}, ${a ?? 1})`);
async function captureScreen() {
  await loadH2C();
  const bg = getComputedStyle(document.body).backgroundColor;
  const canvas = await window.html2canvas(document.body, {
    backgroundColor: srgbToRgba(bg), scale: Math.min(window.devicePixelRatio || 1, 1.5), logging: false, useCORS: true,
    width: window.innerWidth, height: window.innerHeight, x: window.scrollX, y: window.scrollY,
    windowWidth: document.documentElement.clientWidth, windowHeight: window.innerHeight,
    ignoreElements: (el) => el.id === 'sheet-root' || el.classList?.contains('toast'),
    onclone: (doc) => {
      const PROPS = ['color', 'background-color', 'border-top-color', 'border-right-color', 'border-bottom-color', 'border-left-color', 'outline-color', 'fill', 'stroke', 'background-image', 'box-shadow', 'text-decoration-color'];
      doc.querySelectorAll('*').forEach((el) => {
        const cs = doc.defaultView.getComputedStyle(el);
        for (const p of PROPS) { const v = cs.getPropertyValue(p); if (v && v.includes('color(')) el.style.setProperty(p, srgbToRgba(v)); }
      });
    },
  });
  // verkleinen tot max. 1600 px breed, als JPEG (kleiner dan PNG)
  const max = 1600, sc = Math.min(1, max / canvas.width);
  const out = document.createElement('canvas');
  out.width = Math.round(canvas.width * sc); out.height = Math.round(canvas.height * sc);
  out.getContext('2d').drawImage(canvas, 0, 0, out.width, out.height);
  return out.toDataURL('image/jpeg', 0.85);
}

async function openFeedback() {
  let shot = null;
  try { shot = await captureScreen(); } catch (e) { console.warn('screenshot', e); }
  const info = state.fb || {};
  const route = parseHash().route || 'overzicht';
  const ctx = { screen: route, install: INGRESS ? 'Home Assistant' : (window.matchMedia('(display-mode: standalone)').matches ? 'PWA' : 'Browser'),
    language: LANG, browser: navigator.userAgent.slice(0, 160), window: `${innerWidth}×${innerHeight}` };
  let annotated = shot, marks = 0, type = 'bug', sev = 'normaal';
  const sh = sheet('');
  sh.el.querySelector('.sheet').classList.add('wide');
  const drawForm = () => {
    sh.body.innerHTML = `<div class="sheet-head"><div class="grow"><div style="font-size:20px;font-weight:800">Hulp &amp; feedback</div><div class="small muted">Je melding gaat rechtstreeks naar het ontwikkelteam van SpoolBunker</div></div><button class="icon-btn" data-close aria-label="Sluiten">✕</button></div>
      <div class="seg" style="margin-bottom:14px"><button class="on" data-tab="new">Nieuwe melding</button><button data-tab="mine">Mijn meldingen</button></div>
      ${info.feedback === false ? '<div class="card warn-t">Meldingen versturen staat uit voor deze licentie.</div>' : `
      <form class="stack" id="fbf">
        <div class="row" style="gap:10px;align-items:flex-start">
          <label class="field grow"><span>Titel</span><input type="text" name="title" required minlength="3" maxlength="160" placeholder="Kort: wat is er aan de hand?"></label>
          <label class="field" style="width:120px"><span>Volgnummer</span><input type="text" readonly value="${info.next_number ? `SB-${String(info.next_number).padStart(4, '0')}` : '—'}" style="font-weight:700;color:var(--accent);background:var(--surface-2)"><span class="hint">${info.online === false ? 'volgt bij verzenden' : 'automatisch toegekend'}</span></label>
        </div>
        <div class="field"><span>Soort melding</span><div class="seg wrap" id="fbtype">${FB_TYPES.map(([k, v]) => `<button type="button" data-v="${k}" class="${k === type ? 'on' : ''}">${v}</button>`).join('')}</div></div>
        <div class="field"><span>Ernst</span><div class="seg" id="fbsev">${FB_SEV.map(([k, v]) => `<button type="button" data-v="${k}" class="${k === sev ? 'on' : ''}">${v}</button>`).join('')}</div></div>
        <label class="field"><span>Omschrijving</span><textarea name="description" rows="5" maxlength="8000" placeholder="Wat gebeurde er, wat verwachtte je, en hoe kunnen we het nadoen? Of beschrijf je idee."></textarea></label>
        <div class="field"><span>Schermafbeelding</span>
          <div class="row" style="gap:10px;align-items:stretch">
            <div class="fbthumb">${annotated ? `<img src="${annotated}" alt="Schermafbeelding">` : '<span class="small muted">Geen</span>'}</div>
            <div class="stack" style="gap:8px;flex:1;min-width:0">
              <button type="button" class="btn" id="fbshot">${icon('scan')} Nieuwe schermafbeelding</button>
              ${annotated ? '<button type="button" class="btn" id="fbedit">✎ Aantekeningen maken</button><button type="button" class="btn ghost sm" id="fbdel">Schermafbeelding weglaten</button>' : ''}
              <div class="small muted">${annotated ? `Van het scherm waar je was${marks ? ` · ${marks} aantekening(en)` : ''}` : 'Maak een schermafbeelding van het scherm achter dit venster.'}</div>
            </div>
          </div></div>
        <div class="small muted" style="background:var(--surface-2);padding:10px 12px;border-radius:10px">Wordt meegestuurd: versie ${esc(state.meta?.version || '')} · ${esc(ctx.install)} · scherm ${esc(route)} · taal ${esc(LANG.toUpperCase())} · je licentienummer en gebruikersnaam. Geen wachtwoorden of voorraadgegevens.</div>
        <button class="btn grad block" style="min-height:48px">Melding versturen</button>
      </form>`}`;
    $$('[data-tab]', sh.body).forEach((b) => (b.onclick = () => (b.dataset.tab === 'mine' ? drawMine() : drawForm())));
    $$('#fbtype [data-v]', sh.body).forEach((b) => (b.onclick = () => { type = b.dataset.v; $$('#fbtype [data-v]', sh.body).forEach((x) => x.classList.toggle('on', x === b)); }));
    $$('#fbsev [data-v]', sh.body).forEach((b) => (b.onclick = () => { sev = b.dataset.v; $$('#fbsev [data-v]', sh.body).forEach((x) => x.classList.toggle('on', x === b)); }));
    const keep = () => { const f = $('#fbf', sh.body); return f ? { t: f.title.value, d: f.description.value } : null; };
    const restore = (v) => { const f = $('#fbf', sh.body); if (f && v) { f.title.value = v.t; f.description.value = v.d; } };
    $('#fbshot', sh.body)?.addEventListener('click', async () => {
      const v = keep();
      sh.el.style.visibility = 'hidden';
      await new Promise((r) => setTimeout(r, 120));
      try { shot = await captureScreen(); annotated = shot; marks = 0; } catch (e) { toast(`Schermafbeelding mislukt: ${e.message}`, true); }
      sh.el.style.visibility = '';
      drawForm(); restore(v);
    });
    $('#fbedit', sh.body)?.addEventListener('click', () => { const v = keep(); annotate(shot, (img, n) => { annotated = img; marks = n; drawForm(); restore(v); }); });
    $('#fbdel', sh.body)?.addEventListener('click', () => { const v = keep(); annotated = null; shot = null; drawForm(); restore(v); });
    $('#fbf', sh.body)?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const f = e.target;
      const btn = f.querySelector('button.grad'); btn.disabled = true; btn.textContent = 'Versturen…';
      try {
        const r = await api('/feedback', { body: { title: f.title.value.trim(), type, severity: sev, description: f.description.value.trim(), context: ctx, screenshot: annotated } });
        sh.close();
        if (r.queued) toast('De centrale server is nu niet bereikbaar. Je melding is bewaard en wordt automatisch verstuurd.');
        else toast(`Bedankt! Je melding is verstuurd als ${r.code}.`);
      } catch (err) { toast(err.message, true); btn.disabled = false; btn.textContent = 'Melding versturen'; }
    });
  };
  const drawMine = async () => {
    sh.body.innerHTML = `<div class="sheet-head"><div class="grow"><div style="font-size:20px;font-weight:800">Hulp &amp; feedback</div></div><button class="icon-btn" data-close aria-label="Sluiten">✕</button></div>
      <div class="seg" style="margin-bottom:14px"><button data-tab="new">Nieuwe melding</button><button class="on" data-tab="mine">Mijn meldingen</button></div><div id="fbmine"><div class="empty">Laden…</div></div>`;
    $$('[data-tab]', sh.body).forEach((b) => (b.onclick = () => (b.dataset.tab === 'mine' ? drawMine() : drawForm())));
    try {
      const list = await api('/feedback/mine');
      $('#fbmine', sh.body).innerHTML = list.length ? `<div class="card list pad0">${list.map((t) => `<a class="item click" href="#/feedback?ticket=${t.number}" data-close><div class="grow" style="min-width:0"><b>${esc(t.code)} · ${esc(t.title)}</b><div class="small muted">${esc(typeTxt(t.type))} · ${fmtDate(t.created_at)}${t.message_count ? ` · ${t.message_count} bericht(en)` : ''}</div></div>${stPill(t.status)}</a>`).join('')}</div>` : '<div class="card empty">Je hebt nog geen meldingen gedaan</div>';
    } catch (e) { $('#fbmine', sh.body).innerHTML = `<div class="card empty">${esc(e.message)}</div>`; }
  };
  drawForm();
}

// ------------------------------------------------------------------ aantekeningen op de schermafbeelding
function annotate(src, done) {
  const sh = sheet('');
  sh.el.querySelector('.sheet').classList.add('wide');
  const COLORS = ['#e0352b', '#f5b301', '#18800C', '#ffffff', '#111111'];
  let tool = 'pen', color = COLORS[0];
  const shapes = [];
  sh.body.innerHTML = `<div class="sheet-head"><div class="grow"><div style="font-size:20px;font-weight:800">Aantekeningen maken</div><div class="small muted">Teken, omcirkel, wijs aan, zet er tekst bij of maak iets onleesbaar</div></div><button class="icon-btn" data-close aria-label="Sluiten">✕</button></div>
    <div class="row wrap" style="gap:8px;margin-bottom:10px">
      <div class="seg wrap" id="antools" style="flex:0 1 auto">${[['pen', '✎ Pen'], ['circle', '◯ Cirkel'], ['arrow', '➜ Pijl'], ['rect', '▭ Kader'], ['text', 'T Tekst'], ['blur', '▒ Vervagen']].map(([k, v]) => `<button type="button" data-t="${k}" class="${k === tool ? 'on' : ''}">${v}</button>`).join('')}</div>
      <div class="row" style="gap:6px" id="ancolors">${COLORS.map((c) => `<button type="button" class="swb ${c === color ? 'on' : ''}" data-c="${c}" style="background:${c}" aria-label="Kleur"></button>`).join('')}</div>
      <button type="button" class="btn sm" id="anundo" style="margin-left:auto">↶ Ongedaan maken</button><button type="button" class="btn sm" id="anclear">Wissen</button>
    </div>
    <div class="anwrap"><canvas id="ancv"></canvas></div>
    <div class="row" style="margin-top:12px"><button class="btn grow" data-close>Annuleren</button><button class="btn grad grow" id="anok">Gebruiken in melding</button></div>`;
  const cv = $('#ancv', sh.body), cx = cv.getContext('2d');
  const img = new Image();
  img.onload = () => { cv.width = img.naturalWidth; cv.height = img.naturalHeight; redraw(); };
  img.src = src;
  const lw = () => Math.max(3, cv.width / 260);
  const pos = (e) => { const r = cv.getBoundingClientRect(); return [(e.clientX - r.left) * (cv.width / r.width), (e.clientY - r.top) * (cv.height / r.height)]; };
  const drawShape = (s) => {
    cx.save(); cx.strokeStyle = s.c; cx.fillStyle = s.c; cx.lineWidth = s.w; cx.lineCap = 'round'; cx.lineJoin = 'round';
    const [x1, y1] = s.a, [x2, y2] = s.b || s.a;
    if (s.t === 'pen') { cx.beginPath(); s.pts.forEach(([x, y], i) => (i ? cx.lineTo(x, y) : cx.moveTo(x, y))); cx.stroke(); }
    else if (s.t === 'rect') cx.strokeRect(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
    else if (s.t === 'circle') { cx.beginPath(); cx.ellipse((x1 + x2) / 2, (y1 + y2) / 2, Math.abs(x2 - x1) / 2 || 1, Math.abs(y2 - y1) / 2 || 1, 0, 0, Math.PI * 2); cx.stroke(); }
    else if (s.t === 'arrow') {
      cx.beginPath(); cx.moveTo(x1, y1); cx.lineTo(x2, y2); cx.stroke();
      const ang = Math.atan2(y2 - y1, x2 - x1), hl = s.w * 4.5;
      cx.beginPath(); cx.moveTo(x2, y2); cx.lineTo(x2 - hl * Math.cos(ang - 0.45), y2 - hl * Math.sin(ang - 0.45)); cx.lineTo(x2 - hl * Math.cos(ang + 0.45), y2 - hl * Math.sin(ang + 0.45)); cx.closePath(); cx.fill();
    } else if (s.t === 'blur') {
      const x = Math.min(x1, x2), y = Math.min(y1, y2), w = Math.abs(x2 - x1), h = Math.abs(y2 - y1);
      if (w > 2 && h > 2) { const px = Math.max(6, Math.round(cv.width / 120)); const tmp = document.createElement('canvas'); tmp.width = Math.max(1, Math.round(w / px)); tmp.height = Math.max(1, Math.round(h / px)); tmp.getContext('2d').drawImage(cv, x, y, w, h, 0, 0, tmp.width, tmp.height); cx.imageSmoothingEnabled = false; cx.drawImage(tmp, 0, 0, tmp.width, tmp.height, x, y, w, h); }
    } else if (s.t === 'text') {
      const fs = Math.max(18, cv.width / 45); cx.font = `700 ${fs}px Inter, system-ui, sans-serif`;
      const m = cx.measureText(s.text), pad = fs * 0.35;
      cx.fillStyle = s.c; cx.fillRect(x1, y1 - fs - pad, m.width + pad * 2, fs + pad * 2);
      cx.fillStyle = ['#ffffff', '#f5b301'].includes(s.c) ? '#111' : '#fff'; cx.fillText(s.text, x1 + pad, y1 - pad * 0.2);
    }
    cx.restore();
  };
  const redraw = (extra) => { cx.drawImage(img, 0, 0); shapes.forEach(drawShape); if (extra) drawShape(extra); };
  let cur = null;
  cv.addEventListener('pointerdown', (e) => {
    e.preventDefault(); cv.setPointerCapture(e.pointerId);
    const p = pos(e);
    if (tool === 'text') {
      const text = prompt('Tekst'); if (text) { shapes.push({ t: 'text', a: p, c: color, w: lw(), text: text.slice(0, 80) }); redraw(); }
      return;
    }
    cur = { t: tool, a: p, b: p, c: color, w: lw(), pts: [p] };
  });
  cv.addEventListener('pointermove', (e) => { if (!cur) return; const p = pos(e); cur.b = p; if (cur.t === 'pen') cur.pts.push(p); redraw(cur); });
  const end = () => { if (!cur) return; const moved = Math.hypot(cur.b[0] - cur.a[0], cur.b[1] - cur.a[1]) > 4 || cur.pts.length > 2; if (moved) shapes.push(cur); cur = null; redraw(); };
  cv.addEventListener('pointerup', end); cv.addEventListener('pointercancel', end);
  $$('#antools [data-t]', sh.body).forEach((b) => (b.onclick = () => { tool = b.dataset.t; $$('#antools [data-t]', sh.body).forEach((x) => x.classList.toggle('on', x === b)); }));
  $$('#ancolors [data-c]', sh.body).forEach((b) => (b.onclick = () => { color = b.dataset.c; $$('#ancolors [data-c]', sh.body).forEach((x) => x.classList.toggle('on', x === b)); }));
  $('#anundo', sh.body).onclick = () => { shapes.pop(); redraw(); };
  $('#anclear', sh.body).onclick = () => { shapes.length = 0; redraw(); };
  $('#anok', sh.body).onclick = () => { redraw(); done(cv.toDataURL('image/jpeg', 0.88), shapes.length); sh.close(); };
}

// ------------------------------------------------------------------ mijn meldingen (melder)
VIEWS.feedback = async (view, params) => {
  $('#title').textContent = 'Mijn meldingen';
  const list = await api('/feedback/mine');
  const sel = Number(params.get('ticket')) || list[0]?.number;
  const t = list.find((x) => x.number === sel);
  view.innerHTML = `<div class="row" style="margin-bottom:12px"><button class="btn grad" id="fbnew">Nieuwe melding</button></div>
    <div class="fbgrid">
      <div class="card list pad0">${list.map((x) => `<a class="item click ${x.number === sel ? 'on' : ''}" href="#/feedback?ticket=${x.number}"><div class="grow" style="min-width:0"><b>${esc(x.code)} · ${esc(x.title)}</b><div class="small muted">${esc(typeTxt(x.type))} · ${fmtDate(x.created_at)}</div></div>${stPill(x.status)}</a>`).join('') || '<div class="empty">Nog geen meldingen</div>'}</div>
      ${t ? ticketDetail(t, false) : '<div></div>'}
    </div>`;
  $('#fbnew', view).onclick = () => openFeedback();
  if (t) bindTicketDetail(view, t, false, () => render());
};

function ticketDetail(t, dev, devs = []) {
  return `<div class="card stack" id="tdet">
    <div class="row wrap" style="gap:8px"><div class="grow" style="font-size:19px;font-weight:800">${esc(t.code)} · ${esc(t.title)}</div>${sevPill(t.severity)}${stPill(t.status)}</div>
    <div class="small muted">${esc(typeTxt(t.type))} · gemeld door <b>${esc(t.reporter || '')}</b>${dev && t.license_id ? ` (licentie ${esc(t.license_id)})` : ''} · v${esc(t.context?.version || '?')} · ${esc(t.context?.install || '')} · scherm ${esc(t.context?.screen || '?')} · ${fmtDate(t.created_at)}${t.fixed_in ? ` · <b>opgelost in ${esc(t.fixed_in)}</b>` : ''}</div>
    ${dev ? `<div class="row wrap" style="gap:8px">
      <label class="field" style="min-width:160px"><span>Status</span><select data-p="status">${Object.entries(FB_STATUS).map(([k, v]) => `<option value="${k}" ${t.status === k ? 'selected' : ''}>${v[1]}</option>`).join('')}</select></label>
      <label class="field" style="min-width:170px"><span>Toegewezen aan</span><select data-p="assigned_to"><option value="">— niemand —</option>${devs.map((d) => `<option value="${esc(d.id)}" ${t.assigned_to === d.id ? 'selected' : ''}>${esc(d.name)} (${esc(d.id)})</option>`).join('')}</select></label>
      <label class="field" style="min-width:130px"><span>Ernst</span><select data-p="severity">${FB_SEV.map(([k, v]) => `<option value="${k}" ${t.severity === k ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      <label class="field" style="min-width:130px"><span>Soort</span><select data-p="type">${FB_TYPES.map(([k, v]) => `<option value="${k}" ${t.type === k ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      <label class="field" style="width:130px"><span>Opgelost in versie</span><input type="text" data-p="fixed_in" value="${esc(t.fixed_in || '')}" placeholder="bv. 3.8.1"></label>
    </div>` : ''}
    ${t.description ? `<div style="background:var(--surface-2);padding:12px;border-radius:12px;white-space:pre-wrap">${esc(t.description)}</div>` : ''}
    ${t.has_screenshot ? `<a href="api/feedback/tickets/${t.number}/screenshot" target="_blank" class="fbshot"><img src="api/feedback/tickets/${t.number}/screenshot" alt="Schermafbeelding" loading="lazy"></a>` : ''}
    <div class="section-title">Gesprek</div>
    <div class="chat">${(t.messages || []).map((m) => m.kind === 'note'
      ? `<div class="msg note"><b>${esc(m.author)}</b> · ${fmtDate(m.created_at)}<br>${esc(m.text)}</div>`
      : `<div class="msg ${m.is_dev === dev ? 'me' : 'them'}"><b>${esc(m.author)}</b>${m.is_dev && !dev ? ' · ontwikkelaar' : ''} · ${fmtDate(m.created_at)}<br>${esc(m.text)}</div>`).join('') || '<div class="small muted">Nog geen berichten</div>'}</div>
    <form class="row" id="tmsg" style="gap:8px"><input type="text" name="text" class="grow" required maxlength="4000" placeholder="${dev ? `Bericht aan ${esc(t.reporter || 'de melder')}…` : 'Bericht aan de ontwikkelaars…'}"><button class="btn grad">Versturen</button></form>
    ${dev ? `<div class="row wrap" style="gap:8px">${t.status === 'open' ? '<button class="btn" data-quick="in_behandeling">✓ Accorderen (in behandeling)</button>' : ''}${t.status !== 'opgelost' ? '<button class="btn" data-quick="opgelost">Opgelost melden</button>' : ''}${!['afgewezen', 'opgelost'].includes(t.status) ? '<button class="btn danger" data-quick="afgewezen">Afwijzen</button>' : ''}</div>` : ''}
  </div>`;
}
function bindTicketDetail(view, t, dev, reload) {
  const base = dev ? `/feedback/dev/tickets/${t.number}` : null;
  $('#tmsg', view).onsubmit = async (e) => { e.preventDefault(); await run(() => api(`/feedback/tickets/${t.number}/messages`, { body: { text: e.target.text.value } }), 'Verstuurd'); reload(); };
  if (!dev) return;
  $$('[data-p]', view).forEach((el) => (el.onchange = async () => { await run(() => api(base, { method: 'PATCH', body: { [el.dataset.p]: el.value } }), 'Bijgewerkt'); reload(); }));
  $$('[data-quick]', view).forEach((b) => (b.onclick = async () => {
    const body = { status: b.dataset.quick };
    if (b.dataset.quick === 'opgelost') { const v = prompt('Opgelost in versie (optioneel)', state.meta?.version || ''); if (v === null) return; if (v) body.fixed_in = v; }
    await run(() => api(base, { method: 'PATCH', body }), 'Bijgewerkt'); reload();
  }));
}

// ------------------------------------------------------------------ ontwikkelaarsscherm
VIEWS.ontwikkelaar = async (view, params) => {
  $('#title').textContent = 'Meldingen bekijken';
  const filter = params.get('f') || 'actief', q = params.get('q') || '';
  const [d, devs] = await Promise.all([api(`/feedback/dev/tickets?${new URLSearchParams({ status: filter === 'mine' ? 'actief' : filter === 'alle' ? '' : filter, mine: filter === 'mine', q })}`), api('/feedback/dev/developers').catch(() => [])]);
  const sel = Number(params.get('ticket')) || d.tickets[0]?.number;
  const t = sel ? await api(`/feedback/dev/tickets/${sel}`).catch(() => null) : null;
  const c = d.counts || {};
  const link = (f) => `#/ontwikkelaar?f=${f}${q ? `&q=${encodeURIComponent(q)}` : ''}`;
  view.innerHTML = `<div class="row wrap" style="gap:8px;margin-bottom:12px">
      <div class="chips"><a class="chip ${filter === 'actief' ? 'on' : ''}" href="${link('actief')}">Open (${(c.open || 0) + (c.in_behandeling || 0)})</a><a class="chip ${filter === 'mine' ? 'on' : ''}" href="${link('mine')}">Mij toegewezen (${d.mine || 0})</a><a class="chip ${filter === 'in_behandeling' ? 'on' : ''}" href="${link('in_behandeling')}">In behandeling</a><a class="chip ${filter === 'opgelost' ? 'on' : ''}" href="${link('opgelost')}">Opgelost</a><a class="chip ${filter === 'alle' ? 'on' : ''}" href="${link('alle')}">Alle</a></div>
      <span class="grow"></span><form id="dq"><input type="search" name="q" value="${esc(q)}" placeholder="Zoek op titel, nummer of melder" style="width:260px"></form></div>
    <div class="fbgrid">
      <div class="card list pad0">${d.tickets.map((x) => `<a class="item click ${x.number === sel ? 'on' : ''}" href="#/ontwikkelaar?f=${filter}&ticket=${x.number}${q ? `&q=${encodeURIComponent(q)}` : ''}" style="${['opgelost', 'afgewezen', 'dubbel'].includes(x.status) ? 'opacity:.6' : ''}">${['opgelost', 'afgewezen', 'dubbel'].includes(x.status) ? stPill(x.status) : sevPill(x.severity)}<div class="grow" style="min-width:0"><b>${esc(x.code)} · ${esc(x.title)}</b><div class="small muted">${esc(typeTxt(x.type))} · ${esc(x.reporter || '')}${x.assigned_name ? ` · → ${esc(x.assigned_name)}` : ''} · ${ago(x.created_at)}</div></div>${x.message_count ? `<span class="badge" style="background:var(--accent);color:#fff">${x.message_count}</span>` : ''}</a>`).join('') || '<div class="empty">Geen meldingen</div>'}</div>
      ${t ? ticketDetail(t, true, devs) : '<div class="card empty">Kies een melding</div>'}
    </div>`;
  $('#dq', view).onsubmit = (e) => { e.preventDefault(); location.hash = `#/ontwikkelaar?f=${filter}&q=${encodeURIComponent(e.target.q.value)}`; };
  if (t) bindTicketDetail(view, t, true, () => VIEWS.ontwikkelaar(view, params));
};

// ================================================================== weegschalen
VIEWS.weegschalen = async (view) => {
  const ed = can('editor');
  let shownPairing = new Set();
  const draw = async () => {
    const [scales, pairing] = await Promise.all([api('/scales'), ed ? api('/scales/pairing').catch(() => ({ requests: [] })) : { requests: [] }]);
    const fv = scales.filter((s) => s.kind === 'fvscale');
    const esp = scales.filter((s) => s.kind !== 'fvscale');
    const st = (s) => (s.connected ? '<span class="dot on"></span> verbonden (live)' : s.online ? '<span class="dot on"></span> online' : '<span class="dot"></span> offline');
    view.innerHTML = `
      ${ed ? `<div class="row" style="margin-bottom:12px"><button class="btn grad" id="pairbtn">${icon('plus')} Weegschaal koppelen</button></div>` : ''}
      ${pairing.requests.length ? `<div class="card stack" style="border-color:var(--accent);margin-bottom:12px">
        <b>${pairing.requests.length === 1 ? 'Een weegschaal wil koppelen' : `${pairing.requests.length} weegschalen willen koppelen`}</b>
        ${pairing.requests.map((r) => `<div class="row"><span class="dot on"></span><div class="grow">${esc(r.name)} <span class="muted small">${esc(r.ip || '')} · ${esc(r.firmware || '')}</span></div>
          <button class="btn sm primary" data-pairreq="${r.id}">Code invoeren</button><button class="btn sm ghost" data-reject="${r.id}">Weigeren</button></div>`).join('')}
      </div>` : ''}
      <div class="grid">${fv.map((s) => `
        <div class="card stack">
          <div class="row"><div class="printer-icon">${icon('scale')}</div><div class="grow"><b>${esc(s.name)}</b><div class="small muted">${st(s)}</div></div>
            ${ed ? `<button class="icon-btn" data-sedit="${esc(s.key)}" title="Instellingen">${icon('gear')}</button>` : ''}</div>
          <div class="scale-live">${s.last_weight != null ? `${Math.round(s.last_weight)}<small> g</small>` : '—'}</div>
          <div class="small muted" style="text-align:center">${s.last_stable ? 'stabiel' : 'meet…'} · ${ago(s.last_seen_at) || 'nog niet gezien'}</div>
          ${s.active_spool_id ? `<div class="badge open">wacht op rol #${s.active_spool_id}</div>` : ''}
          ${s.last_result ? `<div class="small">${esc(s.last_result)}</div>` : ''}
          ${ed ? `<div class="row wrap">
            <button class="btn sm" data-cmd="identify|${esc(s.key)}">Identificeren</button>
            <button class="btn sm" data-cmd="tare|${esc(s.key)}">Tarra</button>
            <button class="btn sm" data-weigh="${esc(s.key)}">Rol laten wegen</button>
            <button class="btn sm" data-msg="${esc(s.key)}">Bericht</button>
          </div>` : ''}
          <div class="tiny muted">${esc(s.model || 'FV Scale')} · firmware ${esc(s.firmware || '?')} · ${esc(s.ip || '')}${s.rssi ? ` · wifi ${s.rssi} dBm` : ''}</div>
        </div>`).join('') || `<div class="card empty">Nog geen FV Scale gekoppeld.${ed ? '<br><br>Zet de weegschaal aan in hetzelfde netwerk, kies op de weegschaal <b>Koppelen</b> en klik hierboven op <b>Weegschaal koppelen</b>.' : ''}</div>`}</div>
      ${esp.length ? `<h2>Eenvoudige ESP-weegschalen (MQTT/HTTP)</h2><div class="grid">${esp.map((s) => `
        <div class="card stack">
          <div class="row"><span class="dot ${s.online ? 'on' : ''}"></span><b class="grow">${esc(s.name)}</b><span class="small muted">${esc(s.key)}</span></div>
          <div class="scale-live">${s.last_weight != null ? `${Math.round(s.last_weight)}<small> g</small>` : '—'}</div>
          ${ed ? `<div class="row"><button class="btn sm" data-ren="${esc(s.key)}">Hernoemen</button>${can('admin') ? `<button class="btn sm danger" data-sdel="${esc(s.key)}">Verwijderen</button>` : ''}</div>` : ''}
        </div>`).join('')}</div>` : ''}
      <h2>Hoe koppelen werkt</h2>
      <div class="card stack small">
        <ol style="margin:0;padding-left:18px;line-height:1.8">
          <li>Weegschaal en server staan in <b>hetzelfde netwerk</b> (${esc(pairing.networks || 'lokaal netwerk')}).</li>
          <li>De weegschaal vindt de server zelf (mDNS) of je vult het adres <span class="code" style="padding:1px 6px">${esc(location.host)}</span> in.</li>
          <li>Kies op de weegschaal <b>Koppelen</b>: er verschijnt een code van 6 tekens.</li>
          <li>Klik hier op <b>Weegschaal koppelen</b> en vul die code in. Klaar, de weegschaal krijgt automatisch een eigen sleutel.</li>
        </ol>
        <div class="muted">Daarna werkt het twee kanten op: de weegschaal stuurt live gewicht en gelezen tags, en de app kan de weegschaal vragen een rol te wegen (bijvoorbeeld na een AMS-wissel), een bericht tonen of tarreren.</div>
      </div>`;

    $('#pairbtn')?.addEventListener('click', () => pairSheet(pairing.requests[0]));
    $$('[data-pairreq]').forEach((b) => (b.onclick = () => pairSheet(pairing.requests.find((r) => r.id === Number(b.dataset.pairreq)))));
    $$('[data-reject]').forEach((b) => (b.onclick = async () => { await run(() => api(`/scales/pairing/${b.dataset.reject}`, { method: 'DELETE' }), 'Geweigerd'); draw(); }));
    $$('[data-cmd]').forEach((b) => (b.onclick = async () => {
      const [cmd, key] = b.dataset.cmd.split('|');
      const r = await run(() => api(`/scales/${encodeURIComponent(key)}/commands`, { body: { command: cmd } }));
      toast(r.connected ? 'Verstuurd naar weegschaal' : 'Klaargezet: de weegschaal ontvangt het zodra hij verbinding heeft');
    }));
    $$('[data-msg]').forEach((b) => (b.onclick = async () => {
      const text = prompt('Bericht voor het scherm van de weegschaal'); if (!text) return;
      await run(() => api(`/scales/${encodeURIComponent(b.dataset.msg)}/commands`, { body: { command: 'show_message', payload: { title: 'Bericht', text } } }), 'Verstuurd');
    }));
    $$('[data-weigh]').forEach((b) => (b.onclick = () => weighSheet(b.dataset.weigh)));
    $$('[data-sedit]').forEach((b) => (b.onclick = () => scaleSettings(fv.find((x) => x.key === b.dataset.sedit), draw)));
    $$('[data-ren]').forEach((b) => (b.onclick = async () => {
      const n = prompt('Nieuwe naam', b.dataset.ren); if (!n) return;
      await run(() => api(`/scales/${encodeURIComponent(b.dataset.ren)}`, { method: 'PUT', body: { name: n } }), 'Hernoemd'); draw();
    }));
    $$('[data-sdel]').forEach((b) => (b.onclick = async () => {
      if (!(await confirmBox('Weegschaal verwijderen?'))) return;
      await run(() => api(`/scales/${encodeURIComponent(b.dataset.sdel)}`, { method: 'DELETE' }), 'Verwijderd'); draw();
    }));
    // nieuw koppelverzoek terwijl de pagina open staat: meteen het codevenster
    for (const r of pairing.requests) {
      if (!shownPairing.has(r.id)) { shownPairing.add(r.id); if (ed && !$('.backdrop') && shownPairing.size > 0 && draw.ready) pairSheet(r); }
    }
    draw.ready = true;
  };

  function pairSheet(req) {
    const sh = sheet(`${head('Weegschaal koppelen', req ? `${esc(req.name)} · ${esc(req.ip || '')}` : 'De weegschaal moet in hetzelfde netwerk staan')}
      <form class="stack" id="pf">
        <label class="field"><span>Code op het scherm van de weegschaal</span>
          <input type="text" name="code" autocomplete="off" autocapitalize="characters" maxlength="12" required
            style="font-size:30px;letter-spacing:.3em;text-align:center;font-family:ui-monospace,Menlo,monospace;text-transform:uppercase" placeholder="••••••" autofocus></label>
        <label class="field"><span>Naam (optioneel)</span><input type="text" name="name" placeholder="${esc(req?.name || 'bv. Werkbank')}"></label>
        <button class="btn grad block" style="min-height:50px">Koppelen</button>
        <div class="small muted">Geen code op de weegschaal? Kies op de weegschaal <b>Instellingen → Server → Koppelen</b>.</div>
      </form>`);
    $('#pf', sh.body).onsubmit = async (e) => {
      e.preventDefault();
      const d = formData(e.target);
      const sc = await run(() => api('/scales/pair', { body: { code: d.code, name: d.name } }), (r) => `${r.name} gekoppeld`);
      sh.close(); draw();
      return sc;
    };
  }

  async function weighSheet(key) {
    const list = await api('/spools?status=actief&sort=recent');
    const sh = sheet(`${head('Rol laten wegen', 'De weegschaal vraagt je deze rol erop te leggen')}
      <input type="search" id="wq" placeholder="Zoek rol" style="margin-bottom:10px">
      <div class="card list" id="wl"></div>`);
    const drawList = (q = '') => {
      const ql = q.toLowerCase();
      $('#wl', sh.body).innerHTML = list.filter((s) => !ql || `#${s.id} ${s.filament.label}`.toLowerCase().includes(ql)).slice(0, 40).map((s) =>
        `<div class="item click" data-sid="${s.id}">${spoolVis(s.filament, s.remaining_pct, 34)}<div class="grow"><b>#${s.id} ${esc(s.filament.name)}</b> <span class="muted">${esc(s.filament.material)}</span><div class="small muted">${g(s.remaining_weight)} · ${esc(s.location?.path || '')}</div></div></div>`).join('');
      $$('[data-sid]', sh.body).forEach((el) => (el.onclick = async () => {
        await run(() => api(`/scales/${encodeURIComponent(key)}/commands`, { body: { command: 'weigh_request', payload: { spool_id: Number(el.dataset.sid) } } }), 'Verzoek verstuurd naar weegschaal');
        sh.close(); draw();
      }));
    };
    $('#wq', sh.body).oninput = (e) => drawList(e.target.value);
    drawList();
  }

  async function scaleSettings(s, done) {
    const cmds = await api(`/scales/${encodeURIComponent(s.key)}/commands?limit=10`);
    const labels = { pending: 'wacht', sent: 'verstuurd', done: 'uitgevoerd', failed: 'mislukt', expired: 'vervallen' };
    const sh = sheet(`${head(esc(s.name), `${esc(s.model || 'FV Scale')} · gekoppeld ${fmtDate(s.paired_at)}`)}
      <form class="stack" id="sf">
        <label class="field"><span>Naam</span><input type="text" name="name" value="${esc(s.name)}"></label>
        <label class="row"><input type="checkbox" name="notify_on_scale" ${s.notify_on_scale ? 'checked' : ''}> Meldingen ook op het scherm van de weegschaal tonen (AMS-wissel, bijna op)</label>
        <button class="btn primary block">Opslaan</button>
      </form>
      <h2>Laatste opdrachten</h2>
      <div class="card list small">${cmds.map((c) => `<div class="item"><div class="grow">${esc(c.command)}${c.payload?.spool_id ? ` · rol #${c.payload.spool_id}` : ''}<div class="muted">${fmtDate(c.created_at)}${c.created_by ? ` · ${esc(c.created_by)}` : ''}${c.result ? ` · ${esc(c.result)}` : ''}</div></div><span class="badge ${c.status === 'done' ? 'ok' : c.status === 'failed' ? 'err' : ''}">${labels[c.status] || c.status}</span></div>`).join('') || '<div class="empty">Nog geen opdrachten</div>'}</div>
      ${can('admin') ? '<button class="btn danger block" id="unpair" style="margin-top:14px">Ontkoppelen (sleutel intrekken)</button>' : ''}`);
    $('#sf', sh.body).onsubmit = async (e) => {
      e.preventDefault();
      await run(() => api(`/scales/${encodeURIComponent(s.key)}`, { method: 'PATCH', body: formData(e.target) }), 'Opgeslagen');
      sh.close(); done();
    };
    $('#unpair', sh.body)?.addEventListener('click', async () => {
      if (!(await confirmBox(`${s.name} ontkoppelen? De weegschaal moet daarna opnieuw gekoppeld worden.`))) return;
      await run(() => api(`/scales/${encodeURIComponent(s.key)}/unpair`, { method: 'POST' }), 'Ontkoppeld');
      sh.close(); done();
    });
  }

  await draw();
  every(2000, () => parseHash().route === 'weegschalen' && draw().catch(() => {}));
};

// ================================================================== monitoren (rond printerschermpje, ook op afstand)
const remoteLine = (m) => (m.license_changed ? '<span class="warn-t">Licentie veranderd sinds het koppelen: koppel de monitor opnieuw</span>' : !m.remote ? `<span class="warn-t">Beheer op afstand: werk de monitor bij naar firmware 2.1 en koppel opnieuw</span>`
  : m.remote_off ? '<span class="warn-t">Beheer op afstand staat uit op de monitor zelf</span>'
    : m.pending ? `<span class="dot"></span> Wijzigingen ${m.online ? 'worden overgenomen…' : 'wachten tot de monitor online is'}` : '<span class="dot on"></span> Beheer op afstand: alles overgenomen');
async function refreshMetaNav() {
  try { state.meta = await api('/meta'); drawNav(parseHash().route, parseHash().params); } catch { /* */ }
}

// Monitoren: elk gekoppeld scherm aanpassen vanuit SpoolBunker (dezelfde editor als op de monitor zelf)
VIEWS.monitoren = async (view, params) => {
  const d = await api('/monitors');
  if (!d.monitors.length) {
    view.innerHTML = `<div class="card empty">Nog geen monitor gekoppeld.${can('editor') ? '<br><br><a class="btn grad" href="#/instellingen?tab=monitoren">Monitor koppelen</a>' : ''}</div>`;
    return;
  }
  const id = Number(params.get('id')) || d.monitors[0].id;
  const m = d.monitors.find((x) => x.id === id) || d.monitors[0];
  const editing = m.remote && !m.remote_off && !m.license_changed && can('editor');
  const head2 = (x) => `<div class="row wrap" style="gap:10px"><span class="dot ${x.online ? 'on' : ''}"></span><b>${x.online ? 'Online' : `Offline, gezien ${ago(x.last_seen_at)}`}</b>
      <span class="muted small">firmware ${esc(x.firmware || '?')}</span><span class="grow"></span>${editing ? '' : `<span class="small" id="mrl">${remoteLine(x)}</span>`}
      ${can('editor') ? `<a class="btn ghost sm" href="#/instellingen?tab=monitoren">${icon('gear')} Koppeling</a>` : ''}</div>`;
  view.innerHTML = `${d.monitors.length > 1 ? `<div class="tabs">${d.monitors.map((x) => `<a href="#/monitoren?id=${x.id}" class="${x.id === m.id ? 'on' : ''}"><span class="dot ${x.online ? 'on' : ''}"></span> ${esc(x.name)}</a>`).join('')}</div>` : ''}
    <div class="card" id="mhead" style="margin-bottom:12px">${head2(m)}</div>
    ${editing ? `<iframe class="moned" id="moned" src="monitor-editor.html?id=${m.id}" title="Monitor ${esc(m.name)} aanpassen"></iframe>`
    : `<div class="card stack"><b>${m.license_changed ? 'De licentie is veranderd sinds het koppelen' : m.remote_off ? 'Beheer op afstand staat uit op de monitor' : !m.remote ? 'Deze monitor kan nog niet vanuit SpoolBunker worden aangepast' : 'Alleen bekijken'}</b>
        <div class="small muted">${m.license_changed ? 'Uit veiligheid neemt de monitor alleen instellingen aan van de licentie waarmee hij gekoppeld is. Maak bij Instellingen → Monitoren een nieuwe koppelcode en koppel hem opnieuw.' : m.remote_off ? 'Zet op de webpagina van de monitor, onder Bronnen → SpoolBunker, <b>Beheer vanuit SpoolBunker</b> aan.'
          : !m.remote ? 'Hij is gekoppeld met firmware ouder dan 2.1. Werk de firmware bij en koppel hem opnieuw met een nieuwe koppelcode (Instellingen → Monitoren). Dan krijgt hij zijn eigen geheime sleutel en kun je hem hier aanpassen.'
            : 'Je hebt de rol Bewerker nodig om de monitor aan te passen.'}</div></div>`}`;
  if (d.monitors.length > 1) $('#title').textContent = 'Monitoren';
  every(8000, async () => {
    if (parseHash().route !== 'monitoren' || !document.body.contains(view)) return;
    const n = await api('/monitors').catch(() => null);
    const x = n?.monitors.find((q) => q.id === m.id);
    if (x && $('#mhead', view)) $('#mhead', view).innerHTML = head2(x);
  });
};

async function monitorAdmin(view) {
  const ed = can('editor');
  const printers = await api('/printers');
  const pick = (cur) => `<label class="field"><span>Printer</span><select name="printer_id" data-num>
    <option value="">Alle printers (kies op de monitor zelf)</option>${printers.map((p) => `<option value="${p.id}" ${p.id === cur ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}</select></label>`;
  const stock = (on) => `<label class="row"><input type="checkbox" name="show_stock" ${on ? 'checked' : ''}> Mag ook de spoelvoorraad tonen</label>`;
  const wifi = (r) => (r == null ? '' : ` · wifi ${r > -60 ? 'goed' : r > -75 ? 'matig' : 'zwak'}`);
  let last = '';
  const draw = async () => {
    const d = await api('/monitors');
    const html = `
      ${ed ? `<div class="row" style="margin-bottom:12px"><button class="btn grad" id="madd">${icon('plus')} Monitor koppelen</button></div>` : ''}
      <div class="grid">${d.monitors.map((m) => `
        <div class="card stack">
          <div class="row"><div class="printer-icon">${icon('monitor')}</div><div class="grow"><b>${esc(m.name)}</b>
            <div class="small muted"><span class="dot ${m.online ? 'on' : ''}"></span> ${!m.has_key ? 'sleutel ingetrokken, koppel opnieuw' : m.online ? 'online' : `offline, gezien ${ago(m.last_seen_at)}`}</div></div>
            ${ed ? `<button class="icon-btn" data-medit="${m.id}" title="Instellingen">${icon('gear')}</button>` : ''}</div>
          <div class="small">Mag tonen: <b>${m.printer_id ? esc(m.shows || '?') : 'alle printers'}</b>${m.show_stock ? ' en de <b>spoelvoorraad</b>' : ''}</div>
          <div class="small">${remoteLine(m)}</div>
          <div class="tiny muted">firmware ${esc(m.firmware || '?')}${wifi(m.rssi)} · gekoppeld ${fmtDate(m.paired_at)}${m.paired_by ? ` door ${esc(m.paired_by)}` : ''}</div>
        </div>`).join('') || `<div class="card empty">Nog geen monitor gekoppeld.${printers.length ? '' : '<br><br>Voeg eerst een printer toe, anders heeft de monitor niets om te tonen.'}</div>`}</div>
      <h2>Hoe koppelen werkt</h2>
      <div class="card stack small">
        <ol style="margin:0;padding-left:18px;line-height:1.8">
          <li>Klik op <b>Monitor koppelen</b>. Je krijgt een code die 15 minuten geldig is.</li>
          <li>Open het IP-adres dat op de monitor staat en log in.</li>
          <li>Kies daar <b>Bron → SpoolBunker</b> en vul het adres en de code in.</li>
          <li>Klaar. In het menu verschijnt <b>Monitoren</b>: daar pas je pagina's, kleuren en printers aan zonder naar de monitor te gaan.</li>
        </ol>
        <div class="muted">De monitor hoeft niet in hetzelfde netwerk te staan. SpoolBunker moet dan wel via internet bereikbaar zijn op een https-adres. De monitor kan alleen de printerstatus lezen, en de spoelvoorraad als je dat toestaat.</div>
      </div>`;
    if (html === last) return;
    last = view.innerHTML = html;
    $('#madd', view)?.addEventListener('click', () => addSheet(d.public_url));
    $$('[data-medit]', view).forEach((b) => (b.onclick = () => editSheet(d.monitors.find((m) => m.id === Number(b.dataset.medit)))));
  };

  function addSheet(publicUrl) {
    const sh = sheet(`${head('Monitor koppelen', 'Geef hem een naam en kies wat hij laat zien')}
      <form class="stack" id="mf">
        <label class="field"><span>Naam</span><input type="text" name="name" placeholder="bv. Bureau op het werk" maxlength="120"></label>
        ${pick(null)}
        ${stock(true)}
        <button class="btn grad block" style="min-height:50px">Maak koppelcode</button>
      </form>`);
    $('#mf', sh.body).onsubmit = async (e) => {
      e.preventDefault();
      const f = formData(e.target);
      const r = await run(() => api('/monitors/invite', { body: { name: f.name || '', printer_id: f.printer_id || null, show_stock: f.show_stock } }));
      const addr = r.public_url || (INGRESS ? '' : location.origin);
      sh.body.innerHTML = `${head('Koppelcode', `Geldig voor ${r.minutes} minuten, werkt één keer`)}
        <div class="stack">
          <div class="code" id="mcode" style="font-size:30px;letter-spacing:.12em;text-align:center">${esc(r.code)}</div>
          ${addr ? `<label class="field"><span>Adres van SpoolBunker</span><input type="text" readonly value="${esc(addr)}" onclick="this.select()"></label>` : ''}
          ${!/^https:/.test(addr) ? `<div class="small warn-t">${addr ? 'Dit adres werkt alleen in dit netwerk.' : 'Er is nog geen internetadres bekend.'} Vul je https-adres in bij Vrienden → Jouw adres (URL) om een monitor ergens anders te gebruiken.</div>` : ''}
          <div class="small muted">Vul het adres en de code in op de webpagina van de monitor, onder <b>Bron → SpoolBunker</b>.</div>
          <div class="row" id="mwait"><span class="dot"></span><span class="grow">Wachten op de monitor…</span></div>
        </div>`;
      const timer = setInterval(async () => {
        if (!document.body.contains(sh.body)) { clearInterval(timer); return; }
        const s = await api(`/monitors/invite/${r.id}`).catch(() => null);
        if (!s) return;
        if (s.used) { clearInterval(timer); sh.close(); toast(`${s.name || 'Monitor'} gekoppeld`); draw(); refreshMetaNav(); }
        else if (s.expired) { clearInterval(timer); $('#mwait', sh.body).innerHTML = '<span class="warn-t">De code is verlopen. Maak een nieuwe.</span>'; }
      }, 2000);
    };
  }

  function editSheet(m) {
    const sh = sheet(`${head(esc(m.name), `Gekoppeld ${fmtDate(m.paired_at)}`)}
      <form class="stack" id="mf">
        <label class="field"><span>Naam</span><input type="text" name="name" value="${esc(m.name)}" required maxlength="120"></label>
        ${pick(m.printer_id)}
        ${stock(m.show_stock)}
        <button class="btn primary block">Opslaan</button>
      </form>
      <button class="btn danger block" id="mdel" style="margin-top:14px">Ontkoppelen</button>`);
    $('#mf', sh.body).onsubmit = async (e) => {
      e.preventDefault();
      const f = formData(e.target);
      await run(() => api(`/monitors/${m.id}`, { method: 'PUT', body: { name: f.name, printer_id: f.printer_id || null, show_stock: f.show_stock } }), 'Opgeslagen');
      sh.close(); draw();
    };
    $('#mdel', sh.body).onclick = async () => {
      if (!(await confirmBox(`${m.name} ontkoppelen? De monitor krijgt dan geen gegevens meer.`))) return;
      await run(() => api(`/monitors/${m.id}`, { method: 'DELETE' }), 'Ontkoppeld');
      sh.close(); draw(); refreshMetaNav();
    };
  }

  await draw();
  every(5000, () => document.body.contains(view) && parseHash().route === 'instellingen' && draw().catch(() => {}));
}

// ================================================================== meer (mobiel)
VIEWS.meer = async (view) => {
  const noPrinters = state.meta && !state.meta.printer_count;
  const pins = navPins();
  const list = NAV.filter((n) => (!n.core || (!n.mob && !n.add)) && !n.hidden && n.r !== 'meer' && !n.bottom && (!n.role || can(n.role)) && featOn(n.f) && !(n.r === 'monitoren' && !state.meta?.monitor_count));
  const canPin = !!state.me?.id;
  view.innerHTML = `<div class="card list">
    ${list.map((n) => `<div class="item"><a class="row grow click" href="#/${n.r}" style="color:inherit;text-decoration:none">${icon(n.i)}<span class="grow">${n.t}</span></a>
      ${canPin && !n.core ? `<button class="icon-btn sm pinbtn ${pins.includes(n.r) ? 'on' : ''}" data-pin="${n.r}" title="${pins.includes(n.r) ? 'Uit het menu halen' : 'Vast in het menu'}">${icon('pinstar')}</button>` : ''}</div>`).join('')}
    <a class="item click" href="#/instellingen">${icon('gear')}<span class="grow">Instellingen</span><span class="muted">›</span></a>
    <a class="item click fbitem" href="#" data-feedback>${ICON_FB}<span class="grow">Hulp &amp; feedback</span><span class="muted">›</span></a>
    ${state.fb?.developer ? `<a class="item click" href="#/ontwikkelaar">${ICON_DEV}<span class="grow">Meldingen bekijken</span>${state.fb.dev_open ? `<span class="badge" style="background:var(--accent);color:#fff">${state.fb.dev_open}</span>` : ''}<span class="muted">›</span></a>
    <a class="item click" href="#" data-devhub>${ICON_HUB}<span class="grow">Ontwikkelaarshub</span>${ICON_EXT}</a>` : ''}
    <a class="item click" href="#" data-logout>${icon('logout')}<span class="grow">Uitloggen</span></a>
  </div>
  ${canPin ? '<p class="small muted" style="margin:10px 4px">Tik op ☆ om iets vast in het menu (links op de computer) te zetten.</p>' : ''}
  ${can('admin') ? '<p class="small muted" style="margin:4px">Functies die je niet gebruikt zet je uit bij <a href="#/instellingen?tab=algemeen&find=Functies">Instellingen → Algemeen → Functies</a>.</p>' : ''}
  <p class="small muted" style="margin:12px 4px">Ingelogd als ${esc(state.me.display_name || state.me.username)} · v${esc(state.meta.version)}</p>`;
  $('[data-logout]', view).onclick = (e) => { e.preventDefault(); logout(); };
  $('[data-feedback]', view).onclick = (e) => { e.preventDefault(); openFeedback(); };
  $('[data-devhub]', view)?.addEventListener('click', (e) => { e.preventDefault(); openDevhub(); });
  $$('[data-pin]', view).forEach((b) => (b.onclick = async () => {
    const r = b.dataset.pin, cur = navPins();
    const next = cur.includes(r) ? cur.filter((x) => x !== r) : [...cur, r];
    await api('/auth/me/view', { method: 'PUT', body: { key: 'nav_pins', value: next } });
    state.me.prefs = { ...(state.me.prefs || {}), nav_pins: next };
    b.classList.toggle('on', next.includes(r));
    const { route, params } = parseHash(); drawNav(route, params);
    toast(next.includes(r) ? 'Vast in het menu' : 'Uit het menu gehaald');
  }));
};

// ================================================================== 2FA + pushmeldingen
async function twoFactorBox(el) {
  const me = await api('/auth/me');
  if (!me.id) { el.innerHTML = ''; return; }
  el.innerHTML = `<div class="card stack">
    <div class="row"><b class="grow">${icon('lock')} Inloggen in twee stappen</b><span class="pill ${me.totp_enabled ? 'ok' : 'warn'}">${me.totp_enabled ? 'aan' : 'uit'}</span></div>
    <div class="small muted">${me.totp_enabled ? `Bij inloggen vraagt de app ook een code uit je authenticator-app. Nog ${me.recovery_left} herstelcode(s) over.` : 'Extra beveiliging: naast je wachtwoord een code uit een app als Google Authenticator, Microsoft Authenticator, 1Password of de ingebouwde codes van iCloud-sleutelhanger. Aanbevolen nu je app via internet bereikbaar is.'}</div>
    <div class="row wrap">${me.totp_enabled ? '<button class="btn" id="tnew">Nieuwe herstelcodes</button><button class="btn danger" id="toff">Uitzetten</button>' : `<button class="btn grad" id="ton">${icon('lock')} Aanzetten</button>`}</div></div>`;
  const showCodes = (codes) => {
    const sh = sheet(`${head('Herstelcodes', 'Bewaar ze veilig (bijv. in je wachtwoordmanager). Elke code werkt één keer.')}
      <div class="codes">${codes.map((c) => `<span>${esc(c)}</span>`).join('')}</div>
      <div class="row" style="margin-top:12px"><button class="btn grow" id="ccopy">${icon('copy')} Kopiëren</button><button class="btn grad grow" data-close>Ik heb ze bewaard</button></div>`);
    $('#ccopy', sh.body).onclick = async () => { try { await navigator.clipboard.writeText(codes.join('\n')); toast('Gekopieerd'); } catch { prompt('Herstelcodes', codes.join(' ')); } };
  };
  $('#ton', el)?.addEventListener('click', async () => {
    const s = await run(() => api('/auth/2fa/setup', { method: 'POST' }));
    const sh = sheet(`${head('Twee stappen aanzetten')}
      <div class="stack">
        <div class="small">1. Scan deze QR-code met je authenticator-app${/iPhone|Android/i.test(navigator.userAgent) ? ' (of tik op de link op deze telefoon)' : ''}.</div>
        <div class="row wrap" style="align-items:flex-start">${s.qr_svg ? `<div class="qrbox">${s.qr_svg}</div>` : ''}<div class="stack grow" style="min-width:180px"><div class="small muted">Of vul deze sleutel handmatig in:</div><span class="code" style="word-break:break-all;font-size:15px">${esc(s.secret.replace(/(.{4})/g, '$1 ').trim())}</span><a class="btn sm" href="${esc(s.uri)}">Openen in authenticator-app</a></div></div>
        <form class="stack" id="tfon"><div class="small">2. Vul de code van 6 cijfers in die de app toont.</div>
          <input type="text" name="code" inputmode="numeric" autocomplete="one-time-code" placeholder="123456" required style="font-size:26px;letter-spacing:8px;text-align:center" maxlength="7">
          <button class="btn grad block">Bevestigen</button></form>
      </div>`);
    $('#tfon', sh.body).onsubmit = async (e) => { e.preventDefault(); const r = await run(() => api('/auth/2fa/enable', { body: { code: e.target.code.value } }), '2FA staat aan'); sh.close(); showCodes(r.recovery_codes); twoFactorBox(el); };
  });
  $('#tnew', el)?.addEventListener('click', async () => { const code = prompt('Code uit je authenticator-app'); if (!code) return; const r = await run(() => api('/auth/2fa/recovery', { body: { code } })); showCodes(r.recovery_codes); twoFactorBox(el); });
  $('#toff', el)?.addEventListener('click', async () => { const code = prompt('Code uit je authenticator-app (of je wachtwoord)'); if (!code) return; await run(() => api('/auth/2fa/disable', { body: /^\d{6}$/.test(code.trim()) ? { code } : { password: code } }), '2FA staat uit'); twoFactorBox(el); });
}

const urlB64ToUint8 = (b64) => { const p = '='.repeat((4 - (b64.length % 4)) % 4); const raw = atob((b64 + p).replace(/-/g, '+').replace(/_/g, '/')); return Uint8Array.from([...raw].map((c) => c.charCodeAt(0))); };
const deviceName = () => {
  const ua = navigator.userAgent;
  const dev = /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? 'Android' : /Mac/.test(ua) ? 'Mac' : /Windows/.test(ua) ? 'Windows' : /Linux/.test(ua) ? 'Linux' : 'toestel';
  const br = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : '';
  const pwa = window.matchMedia('(display-mode: standalone)').matches || navigator.standalone;
  return `${dev}${br ? ` · ${br}` : ''}${pwa ? ' · app' : ''}`;
};
/** Zorgt dat het abonnement van dit toestel bij de server bekend is en bij de huidige sleutel hoort
 *  (na verhuizen, terugzetten van een back-up of een nieuwe installatie hoort het anders bij een oude sleutel). */
async function pushEnsure(reg, sub) {
  const { key } = await api('/push/key');
  const want = urlB64ToUint8(key);
  const have = sub?.options?.applicationServerKey ? new Uint8Array(sub.options.applicationServerKey) : null;
  if (sub && have && (have.length !== want.length || have.some((b, i) => b !== want[i]))) { await sub.unsubscribe().catch(() => {}); sub = null; }
  if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: want });
  const j = sub.toJSON();
  await api('/push/subscribe', { body: { endpoint: j.endpoint, keys: j.keys, device: deviceName() } });
  return sub;
}
async function pushBox(el) {
  const supported = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window && !INGRESS;
  let sub = null;
  if (supported) { try { const reg = await navigator.serviceWorker.ready; sub = await reg.pushManager.getSubscription(); } catch { /* */ } }
  const ios = /iPhone|iPad/.test(navigator.userAgent), standalone = window.matchMedia('(display-mode: standalone)').matches || navigator.standalone;
  el.innerHTML = `<div class="card stack">
    <div class="row"><b class="grow">${icon('bell')} Pushmeldingen op dit toestel</b><span class="pill ${sub ? 'ok' : ''}">${sub ? 'aan' : 'uit'}</span></div>
    <div class="small muted">${!supported ? (INGRESS ? 'In de Home Assistant-app regelt Home Assistant de meldingen. Open SpoolBunker via het directe adres (poort 8000) om pushmeldingen op dit toestel aan te zetten.' : 'Deze browser ondersteunt geen pushmeldingen.')
      : ios && !standalone ? 'Op de iPhone werken pushmeldingen alleen als je SpoolBunker op je beginscherm zet: deel-knop → "Zet op beginscherm", en open de app daarvandaan.'
        : 'Ontvang meldingen (bijna op, aanbiedingen, spoedverzoeken …) ook als de app dicht is. Welke soorten, stel je in bij Meldingen.'}</div>
    ${supported ? `<div class="row wrap">${sub ? '<button class="btn" id="ptest">Testmelding</button><button class="btn danger" id="poff">Uitzetten</button>' : `<button class="btn grad" id="pon">${icon('bell')} Aanzetten</button>`}</div><div id="pres" class="list"></div>` : ''}</div>`;
  if (sub && Notification.permission === 'granted') navigator.serviceWorker.ready.then((reg) => pushEnsure(reg, sub)).catch(() => {});
  $('#pon', el)?.addEventListener('click', async () => {
    try {
      const perm = await Notification.requestPermission();
      if (perm !== 'granted') return toast('Meldingen zijn geweigerd in de browser', true);
      const reg = await navigator.serviceWorker.ready;
      await pushEnsure(reg, await reg.pushManager.getSubscription());
      toast('Pushmeldingen staan aan'); pushBox(el);
    } catch (e) { toast(`Aanzetten mislukt: ${e.message}`, true); }
  });
  $('#poff', el)?.addEventListener('click', async () => { await api('/push/unsubscribe', { body: { endpoint: sub.endpoint } }).catch(() => {}); await sub.unsubscribe(); toast('Uitgezet'); pushBox(el); });
  $('#ptest', el)?.addEventListener('click', async () => {
    const out = $('#pres', el);
    out.innerHTML = '<div class="small muted">Versturen…</div>';
    try {
      if (Notification.permission !== 'granted') throw new Error('Meldingen staan uit voor deze app in de instellingen van je toestel of browser.');
      const reg = await navigator.serviceWorker.ready;
      await pushEnsure(reg, await reg.pushManager.getSubscription());   // eerst repareren als het abonnement verouderd is
      const r = await api('/push/test', { method: 'POST' });
      out.innerHTML = (r.results || []).map((x) => `<div class="item" style="padding:8px 0"><span class="pill ${x.ok ? 'ok' : 'warn'}">${x.ok ? 'gelukt' : 'mislukt'}</span>
        <div class="grow"><b>${esc(x.device || 'toestel')}</b><div class="small ${x.ok ? 'muted' : ''}">${esc(x.message)}</div></div></div>`).join('')
        + (r.ok ? '<div class="small muted">Zie je geen melding? Controleer of meldingen voor SpoolBunker aan staan in de instellingen van je toestel, en of Focus/Niet storen uit staat.</div>' : '');
    } catch (e) { out.innerHTML = `<div class="small" style="color:var(--danger)">${esc(e.message)}</div>`; }
  });
}

// ================================================================== instellingen
VIEWS.instellingen = async (view, params) => {
  const admin = can('admin');
  const tabs = [['meldingen', 'Meldingen'], ['account', 'Account'], ...(admin ? [['algemeen', 'Algemeen'], ['ha', 'Home Assistant'], ['gebruikers', 'Gebruikers'], ['systeem', 'Systeem']] : []), ...(can('editor') ? [['categorieen', 'Categorieën'], ['fabrikanten', 'Fabrikanten'], ['prullenbak', 'Prullenbak']] : []), ...(admin ? [['licentie', 'Licentie'], ['printers', 'Printers'], ...(featOn('monitoren') ? [['monitoren', 'Monitoren']] : []), ['labels', 'Labels'], ['backup', 'Back-up'], ['logboek', 'Logboek']] : [])];
  if (!featOn('labels')) tabs.splice(tabs.findIndex((t) => t[0] === 'labels'), tabs.some((t) => t[0] === 'labels') ? 1 : 0);
  const tab = tabs.find((t) => t[0] === params.get('tab'))?.[0] || 'meldingen';
  const back = params.get('back');
  const keep = back ? `&back=${encodeURIComponent(back)}` : '';
  view.innerHTML = `<div class="row" style="margin-bottom:10px"><div class="searchbox grow">${icon('search')}<input type="search" id="sset" placeholder="Zoek in instellingen, bijv. stroomprijs, back-up, push…" autocomplete="off"></div></div>
    <div id="sres" class="hidden"></div><div id="sbody"><div class="tabs">${tabs.map(([k, t]) => `<a href="#/instellingen?tab=${k}${keep}" class="${k === tab ? 'on' : ''}">${t}</a>`).join('')}</div><div id="tab"></div></div>`;
  await SETTINGS_TABS[tab]($('#tab'));
  const find = params.get('find');
  if (find) setTimeout(() => highlightSetting($('#tab'), find), 150);
  // zoeken: alle tabbladen één keer onzichtbaar opbouwen en de kopjes/velden doorzoeken
  let index = null, building = null;
  const build = async () => {
    const tmp = document.createElement('div');
    tmp.style.cssText = 'position:absolute;left:-9999px;top:0;width:800px;visibility:hidden';
    document.body.append(tmp);
    const out = [];
    for (const [k, t] of tabs) {
      const box = document.createElement('div'); tmp.append(box);
      try { await SETTINGS_TABS[k](box); } catch { continue; }
      $$('summary, h2, .field > span:first-child, label.switch b, .switch .grow > b, label.row', box).forEach((n) => {
        const txt = n.textContent.replace(/\s+/g, ' ').trim();
        if (txt && txt.length < 140) out.push({ tab: k, tabName: t, text: txt });
      });
    }
    tmp.remove();
    return out.filter((x, i, a) => a.findIndex((y) => y.tab === x.tab && y.text === x.text) === i);
  };
  let tmr;
  $('#sset').addEventListener('input', () => {
    clearTimeout(tmr);
    tmr = setTimeout(async () => {
      const q = $('#sset').value.trim().toLowerCase();
      $('#sres').classList.toggle('hidden', q.length < 2); $('#sbody').classList.toggle('hidden', q.length >= 2);
      if (q.length < 2) return;
      if (!index) { $('#sres').innerHTML = '<div class="card empty">Zoeken…</div>'; index = await (building ||= build()); }
      const hits = index.filter((x) => x.text.toLowerCase().includes(q) || x.tabName.toLowerCase().includes(q)).slice(0, 30);
      $('#sres').innerHTML = hits.length ? `<div class="card list pad0">${hits.map((h) => `<a class="item click" href="#/instellingen?tab=${h.tab}&find=${encodeURIComponent(h.text)}"><div class="grow">${esc(h.text)}<div class="small muted">${esc(h.tabName)}</div></div><span class="muted">›</span></a>`).join('')}</div>`
        : '<div class="card empty">Niets gevonden</div>';
    }, 200);
  });
};
function highlightSetting(root, text) {
  const n = $$('summary, h2, .field > span:first-child, label.switch b, .switch .grow > b, label.row', root).find((x) => x.textContent.replace(/\s+/g, ' ').trim() === text);
  if (!n) return;
  const det = n.closest('details'); if (det) det.open = true;
  const box = n.closest('.field, .switch, details, .card, label') || n;
  box.scrollIntoView({ behavior: 'smooth', block: 'center' });
  box.classList.add('finding'); setTimeout(() => box.classList.remove('finding'), 2200);
}

const SETTINGS_TABS = {
  monitoren: (el) => monitorAdmin(el),
  async licentie(el) {
    const st = await api('/license');
    const row = (k, v) => (v ? `<div class="item"><span class="grow muted">${k}</span><span>${v}</span></div>` : '');
    el.innerHTML = `<div class="card stack">
        <div class="row"><b class="grow">${icon('lock')} Licentie</b><span class="pill ${st.valid ? (st.expiring ? 'warn' : 'ok') : 'warn'}">${st.valid ? (st.expiring ? 'verloopt binnenkort' : 'actief') : 'niet actief'}</span></div>
        ${st.message ? `<div class="small ${st.valid ? 'muted' : 'warn-t'}">${esc(st.message)}</div>` : ''}
      </div>
      ${st.id ? `<div class="card list pad0" style="margin-top:12px">
        ${row('Pakket', esc(st.plan_nl || ''))}${row('Op naam van', esc(st.holder || ''))}${row('E-mail', esc(st.email || ''))}
        ${row('Geldig tot', st.expires ? `${new Date(st.expires).toLocaleDateString(LOCALE, { day: 'numeric', month: 'long', year: 'numeric' })}${st.days_left != null && st.days_left >= 0 ? ` (nog ${st.days_left} dagen)` : ''}` : 'altijd')}
        ${row('Functies', (st.features || []).includes('*') ? 'alles' : esc((st.features || []).join(', ')))}
        ${row('Licentienummer', `<span class="code">${esc(st.id)}</span>`)}
        ${row('Laatste online controle', st.last_online ? fmtDate(st.last_online) : '—')}
        ${row('Installatie-ID', `<span class="code">${esc(st.install_id || '')}</span>`)}
      </div>` : ''}
      <h2>${st.id ? 'Andere code invoeren (verlengen of upgraden)' : 'Code invoeren'}</h2>
      <div class="card">${licenseCodeForm()}</div>
      ${st.id ? '<div class="row wrap" style="margin-top:12px"><button class="btn" id="lcheck">Online controleren</button><button class="btn danger" id="ldel">Licentie verwijderen</button></div>' : ''}
      <h2>Verbetering van SpoolBunker</h2>
      <div class="card list pad0"><label class="switch"><div class="grow"><b>Foutrapporten automatisch versturen</b><div class="small muted">Gaat er iets mis, dan krijgen de ontwikkelaars anoniem de soort fout en de plek in de code. Geen namen, voorraad of instellingen.</div></div><input type="checkbox" id="errrep"></label></div>
      <div class="small muted" style="margin:8px 4px">Eén keer per dag gaan er anonieme aantallen naar de ontwikkelaars (zoals het aantal rollen en welke schermen gebruikt worden), zonder namen.</div>`;
    bindLicenseForm(el, () => SETTINGS_TABS.licentie(el));
    api('/settings').then(({ settings: s }) => { const c = $('#errrep', el); if (!c) return; c.checked = s.error_reports !== false;
      c.onchange = async () => { await api('/settings', { method: 'PUT', body: { error_reports: c.checked } }); if (state.meta) state.meta.error_reports = c.checked; toast('Opgeslagen'); }; }).catch(() => {});
    $('#lcheck', el)?.addEventListener('click', async () => { const r = await run(() => api('/license/check', { method: 'POST' })); toast(r.checked ? 'Online gecontroleerd' : 'Geen licentieserver ingesteld of niet bereikbaar; de licentie blijft gewoon werken'); SETTINGS_TABS.licentie(el); });
    $('#ldel', el)?.addEventListener('click', async () => { if (!(await confirmBox('Licentie verwijderen? Daarna is de app pas weer te gebruiken met een geldige code.'))) return; await run(() => api('/license', { method: 'DELETE' })); state.meta = await api('/meta'); render(); });
  },
  async printers(el) {
    const printers = await api('/printers');
    el.innerHTML = `<div class="small muted" style="margin-bottom:10px">Bambu Lab-printers via het lokale netwerk. Het menu-item <b>Printers</b> verschijnt zodra er minstens één printer is.</div>
      <div class="card list pad0">${printers.map((p) => `<div class="item"><span class="thumb" style="width:32px;height:32px">${icon('printer')}</span><div class="grow"><b>${esc(p.name)}</b> <span class="muted small">${esc(p.model || '')}</span><div class="small muted"><span class="dot ${p.online ? 'on' : ''}"></span> ${p.online ? 'online' : esc(p.status || 'offline')} · ${esc(p.host || '')}${p.counters ? ` · ${nf(p.counters.print_hours, 0)} printuren` : ''}</div></div><button class="btn sm ghost" data-pe="${p.id}">Wijzig</button></div>`).join('') || '<div class="empty">Nog geen printers</div>'}</div>
      <div class="row wrap" style="margin-top:12px"><button class="btn grad" id="padd">${icon('plus')} Printer toevoegen</button>${printers.length ? '<a class="btn" href="#/printers">Naar Printers</a>' : ''}</div>`;
    $('#padd', el).onclick = () => editPrinter();
    $$('[data-pe]', el).forEach((b) => (b.onclick = () => editPrinter(printers.find((x) => x.id === Number(b.dataset.pe)))));
  },
  async prullenbak(el) {
    const items = await api('/trash');
    const kinds = { spool: 'Rol', filament: 'Filament', item: 'Artikel', location: 'Locatie' };
    el.innerHTML = `<div class="small muted" style="margin-bottom:10px">Verwijderde rollen, filamenten, artikelen en locaties blijven 30 dagen bewaard.</div>
      <div class="card list pad0">${items.map((t) => `<div class="item"><span class="thumb" style="width:30px;height:30px">${icon('trash')}</span><div class="grow" style="min-width:0"><b>${esc(t.label)}</b><div class="small muted">${kinds[t.kind] || t.kind} · verwijderd ${fmtDate(t.deleted_at)}${t.deleted_by ? ` door ${esc(t.deleted_by)}` : ''} · tot ${new Date(t.expires_at).toLocaleDateString(LOCALE)}</div></div><button class="btn sm" data-rs="${t.id}">Terugzetten</button>${can('admin') ? `<button class="icon-btn sm" data-pg="${t.id}" title="Definitief verwijderen">✕</button>` : ''}</div>`).join('') || '<div class="empty">De prullenbak is leeg</div>'}</div>`;
    $$('[data-rs]', el).forEach((b) => (b.onclick = async () => { await run(() => api(`/trash/${b.dataset.rs}/restore`, { method: 'POST' }), 'Teruggezet'); SETTINGS_TABS.prullenbak(el); }));
    $$('[data-pg]', el).forEach((b) => (b.onclick = async () => { if (await confirmBox('Definitief verwijderen?')) { await run(() => api(`/trash/${b.dataset.pg}`, { method: 'DELETE' })); SETTINGS_TABS.prullenbak(el); } }));
  },
  async logboek(el) {
    const ev = await api('/audit?limit=300');
    el.innerHTML = `<div class="small muted" style="margin-bottom:10px">Wie heeft wat gewijzigd (laatste 300, een jaar bewaard).</div>
      <div class="card list pad0">${ev.map((e) => `<div class="item small"><span class="muted" style="min-width:92px">${fmtDate(e.time)}</span><div class="grow" style="min-width:0"><b>${esc(e.actor || 'systeem')}</b> ${esc(e.action)} <span class="ell">${esc(e.label)}</span>${e.detail ? `<div class="muted">${esc(e.detail)}</div>` : ''}</div></div>`).join('') || '<div class="empty">Nog niets gelogd</div>'}</div>`;
  },
  async labels(el) {
    const { printers, drivers } = await api('/label-printers');
    el.innerHTML = `<div class="small muted" style="margin-bottom:10px">Labelprinters op het netwerk. De app print direct (zonder printvenster) naar ZPL-, TSPL- en Brother QL-printers via poort 9100. Kies <b>Printvenster</b> voor elke andere printer (AirPrint, Dymo …).</div>
      <div class="card list pad0">${printers.map((p) => `<div class="item"><span class="thumb" style="width:32px;height:32px">${icon('label')}</span><div class="grow"><b>${esc(p.name)}</b>${p.is_default ? ' <span class="pill ok">standaard</span>' : ''}${p.auto_print ? ' <span class="pill">automatisch</span>' : ''}<div class="small muted">${esc(p.driver_label)}${p.host ? ` · ${esc(p.host)}:${p.port}` : ''} · ${nf(p.width_mm)}×${nf(p.height_mm)} mm · ${p.dpi} dpi</div></div><button class="btn sm" data-pt="${p.id}">Test</button><button class="btn sm ghost" data-pe="${p.id}">Wijzig</button></div>`).join('') || '<div class="empty">Nog geen labelprinter</div>'}</div>
      <button class="btn grad" id="padd" style="margin-top:12px">${icon('plus')} Labelprinter toevoegen</button>`;
    const form = (p = { name: '', driver: 'zpl', port: 9100, width_mm: 62, height_mm: 29, dpi: 300, is_default: !printers.length, auto_print: false }) => {
      const sh = sheet(`${head(p.id ? 'Labelprinter wijzigen' : 'Labelprinter toevoegen')}<form class="stack" id="lp">
        <label class="field"><span>Naam</span><input type="text" name="name" required value="${esc(p.name)}" placeholder="bv. Labelprinter werkplaats"></label>
        <label class="field"><span>Soort printer</span><select name="driver">${Object.entries(drivers).map(([k, v]) => `<option value="${k}" ${p.driver === k ? 'selected' : ''}>${esc(v)}</option>`).join('')}</select></label>
        <div class="two net"><label class="field"><span>IP-adres</span><input type="text" name="host" value="${esc(p.host || '')}" placeholder="192.168.20.50"></label>
        <label class="field"><span>Poort</span><input type="number" name="port" value="${p.port || 9100}"></label></div>
        <label class="field ql"><span>Model (Brother)</span><input type="text" name="model" value="${esc(p.model || '')}" placeholder="bv. QL-820NWB"></label>
        <div class="three"><label class="field"><span>Breedte (mm)</span><input type="number" step="0.5" name="width_mm" value="${p.width_mm}"></label>
        <label class="field"><span>Hoogte (mm)</span><input type="number" step="0.5" name="height_mm" value="${p.height_mm}"></label>
        <label class="field"><span>Resolutie</span><select name="dpi" data-num>${[203, 300, 600].map((d) => `<option ${p.dpi === d ? 'selected' : ''}>${d}</option>`).join('')}</select></label></div>
        <div class="small muted ql">Brother QL: breedte = de tape (bijv. 62 of 29 mm), hoogte = de lengte van het label.</div>
        <label class="switch"><div class="grow">Standaardprinter</div><input type="checkbox" name="is_default" ${p.is_default ? 'checked' : ''}></label>
        <label class="switch net"><div class="grow">Automatisch printen bij ontvangen of inscannen van dozen</div><input type="checkbox" name="auto_print" ${p.auto_print ? 'checked' : ''}></label>
        <img id="lprev" style="max-width:100%;border:1px solid var(--border);border-radius:8px;background:#fff" alt="">
        <button class="btn grad block">Opslaan</button>${p.id ? '<button type="button" class="btn danger" id="lpdel">Verwijderen</button>' : ''}</form>`);
      const f = $('#lp', sh.body);
      const tog = () => { const d = f.driver.value; $$('.net', sh.body).forEach((x) => x.classList.toggle('hidden', d === 'browser')); $$('.ql', sh.body).forEach((x) => x.classList.toggle('hidden', d !== 'brother_ql')); };
      f.driver.onchange = tog; tog();
      if (p.id) fetch('api/labels/preview', { method: 'POST', headers: { 'Content-Type': 'application/json', ...(state.token && !INGRESS ? { Authorization: `Bearer ${state.token}` } : {}) }, body: JSON.stringify({ printer_id: p.id, test: true }) }).then((r) => r.blob()).then((b) => ($('#lprev', sh.body).src = URL.createObjectURL(b)));
      f.onsubmit = async (e) => { e.preventDefault(); const d = formData(f); d.port = d.port || 9100; await run(() => api(p.id ? `/label-printers/${p.id}` : '/label-printers', { method: p.id ? 'PUT' : 'POST', body: d }), 'Opgeslagen'); sh.close(); SETTINGS_TABS.labels(el); };
      $('#lpdel', sh.body)?.addEventListener('click', async () => { if (await confirmBox('Printer verwijderen?')) { await run(() => api(`/label-printers/${p.id}`, { method: 'DELETE' })); sh.close(); SETTINGS_TABS.labels(el); } });
    };
    $('#padd', el).onclick = () => form();
    $$('[data-pe]', el).forEach((b) => (b.onclick = () => form(printers.find((x) => x.id === Number(b.dataset.pe)))));
    $$('[data-pt]', el).forEach((b) => (b.onclick = async () => {
      const p = printers.find((x) => x.id === Number(b.dataset.pt));
      if (p.driver === 'browser') { const res = await fetch('api/labels/preview', { method: 'POST', headers: { 'Content-Type': 'application/json', ...(state.token && !INGRESS ? { Authorization: `Bearer ${state.token}` } : {}) }, body: JSON.stringify({ printer_id: p.id, test: true }) }); const u = URL.createObjectURL(await res.blob()); const w = window.open(''); w?.document.write(`<style>@page{size:${p.width_mm}mm ${p.height_mm}mm;margin:0}body{margin:0}</style><img src="${u}" style="width:${p.width_mm}mm;height:${p.height_mm}mm" onload="print()">`); return; }
      await run(() => api('/labels/print', { body: { printer_id: p.id, test: true } }), 'Testlabel verstuurd');
    }));
  },
  async backup(el) {
    const { settings: s } = await api('/settings');
    const st = await api('/backup/status');
    const last = st.last || {};
    el.innerHTML = `<form class="card stack" id="bk">
      <div class="row"><b class="grow">${icon('upload')} Automatische back-up naar je NAS</b><span class="pill ${last.ok ? 'ok' : last.time ? 'warn' : ''}">${last.time ? (last.ok ? 'laatste gelukt' : 'laatste mislukt') : 'nog niet gedaan'}</span></div>
      ${last.time ? `<div class="small ${last.ok ? 'muted' : 'warn-t'}">${fmtDate(last.time)} · ${last.ok ? `${esc(last.file)} (${nf((last.size || 0) / 1024)} kB) naar ${esc(last.target)}` : esc(last.error)}</div>` : ''}
      <label class="switch"><div class="grow">Elke dag automatisch</div><input type="checkbox" name="backup_enabled" ${s.backup_enabled ? 'checked' : ''}></label>
      <div class="two"><label class="field"><span>Tijd</span><input type="time" name="backup_time" value="${esc(s.backup_time || '03:30')}"></label>
      <label class="field"><span>Aantal bewaren</span><input type="number" name="backup_keep" min="1" max="365" value="${s.backup_keep ?? 14}"></label></div>
      <div class="small muted">Synology: zet in DSM bij Configuratiescherm → Bestandsservices → SMB de SMB-dienst aan, maak een gedeelde map (bijv. <b>backup</b>) en een gebruiker met schrijfrechten.</div>
      <div class="two"><label class="field"><span>NAS (IP of naam)</span><input type="text" name="backup_smb_host" value="${esc(s.backup_smb_host || '')}" placeholder="192.168.20.5"></label>
      <label class="field"><span>Gedeelde map</span><input type="text" name="backup_smb_share" value="${esc(s.backup_smb_share || '')}" placeholder="backup"></label></div>
      <label class="field"><span>Map daarbinnen</span><input type="text" name="backup_smb_path" value="${esc(s.backup_smb_path || '')}" placeholder="SpoolBunker"></label>
      <div class="two"><label class="field"><span>Gebruiker</span><input type="text" name="backup_smb_user" value="${esc(s.backup_smb_user || '')}" autocomplete="off"></label>
      <label class="field"><span>Wachtwoord</span><input type="password" name="backup_smb_password" value="${esc(s.backup_smb_password || '')}" autocomplete="new-password"></label></div>
      <label class="switch"><div class="grow">Productfoto's en artikelfoto's meenemen</div><input type="checkbox" name="backup_include_media" ${s.backup_include_media !== false ? 'checked' : ''}></label>
      <div class="row wrap"><button class="btn grad">Opslaan</button><button type="button" class="btn" id="btest">Test verbinding</button><button type="button" class="btn" id="brun">Nu back-up maken</button></div>
    </form>
    <div class="card small muted" style="margin-top:12px">Terugzetten: pak de zip uit en zet <b>filament.db</b> (en de map media) terug in de datamap, of upload hem bij een nieuwe installatie. Een losse database downloaden kan ook bij Systeem.</div>`;
    const save = async () => { const d = formData($('#bk', el)); d.backup_keep = d.backup_keep || 14; await api('/settings', { method: 'PUT', body: d }); };
    $('#bk', el).onsubmit = async (e) => { e.preventDefault(); await run(save, 'Opgeslagen'); };
    $('#btest', el).onclick = async () => { await save(); const r = await run(() => api('/backup/test', { method: 'POST' })); toast(`Verbinding gelukt: ${r.target} (${r.backups} back-ups aanwezig)`); };
    $('#brun', el).onclick = async () => { await save(); toast('Back-up maken…'); const r = await run(() => api('/backup/run', { method: 'POST' })); toast(`Back-up gemaakt: ${r.file}`); SETTINGS_TABS.backup(el); };
  },
  categorieen: (el) => settingsCategories(el),
  async meldingen(el) {
    const me = await api('/auth/me');
    const types = state.meta.notify_types;
    if (!me.id) { el.innerHTML = '<div class="card empty">Alleen voor gebruikers.</div>'; return; }
    el.innerHTML = `
      <div class="card pad0">
        <label class="switch"><div class="grow"><b>Meldingen in de app</b><div class="small muted">Belletje en meldingenlijst in deze app (alleen voor jou)</div></div><input type="checkbox" id="inapp" ${me.notify_inapp ? 'checked' : ''}></label>
      </div>
      <h2>Welke meldingen wil je zien?</h2>
      <div class="card pad0" id="types">${Object.entries(types).map(([k, t]) => `
        <label class="switch"><div class="grow">${esc(t)}</div><input type="checkbox" data-t="${k}" ${me.notify_muted.includes(k) ? '' : 'checked'} ${me.notify_inapp ? '' : 'disabled'}></label>`).join('')}</div>
      <div class="card small muted" style="margin-top:14px">${icon('bell')} <b>Home Assistant</b> ontvangt altijd álle gebeurtenissen, ongeacht deze instellingen. Maak daar je eigen automatisering met de entiteit <span class="code" style="padding:1px 6px">event.filamentvoorraad_gebeurtenis</span>. Voorbeelden staan in de map <i>homeassistant/</i> van het pakket.</div>`;
    const save = async () => {
      const muted = $$('[data-t]', el).filter((c) => !c.checked).map((c) => c.dataset.t);
      const inapp = $('#inapp', el).checked;
      $$('[data-t]', el).forEach((c) => (c.disabled = !inapp));
      state.me = await run(() => api('/auth/preferences', { method: 'PUT', body: { notify_inapp: inapp, notify_muted: muted } }), 'Opgeslagen');
      state.unread = 0; pollUnread(); drawTopbar();
    };
    $$('input', el).forEach((c) => c.addEventListener('change', save));
  },

  async account(el) {
    el.innerHTML = `
      <form class="card stack" id="pw">
        <div><b>${esc(state.me.display_name || state.me.username)}</b> <span class="muted small">· ${esc(state.me.role)}</span></div>
        ${INGRESS ? `<div class="small muted">Je bent ingelogd via Home Assistant. Stel hier een wachtwoord in als je de app ook los wilt gebruiken (telefoon-app via poort 8000). Gebruikersnaam: <b>${esc(state.me.username)}</b></div>
        <input type="password" name="new_password" placeholder="Nieuw wachtwoord (min. 8)" required minlength="8">`
        : `<div class="two"><input type="password" name="current_password" placeholder="Huidig wachtwoord" required><input type="password" name="new_password" placeholder="Nieuw wachtwoord (min. 8)" required minlength="8"></div>`}
        <button class="btn">Wachtwoord wijzigen</button>
      </form>
      <div class="card stack" style="margin-top:12px"><b>Taal</b>${langSelect('acclang')}
        <div class="small muted">Menu, knoppen en de meeste vaste teksten zijn vertaald; de overige schermen volgen in volgende versies.</div></div>
      <div id="tfa" style="margin-top:12px"></div>
      <div id="pushbox" style="margin-top:12px"></div>
      <div class="card" style="margin-top:12px"><a href="#" data-logout class="btn block">${icon('logout')} Uitloggen</a></div>`;
    bindLangSelect($('#acclang', el), true);
    if (!INGRESS) twoFactorBox($('#tfa', el));
    pushBox($('#pushbox', el));
    $('#pw', el).onsubmit = async (e) => {
      e.preventDefault();
      const r = await run(() => api('/auth/password', { body: formData(e.target) }), 'Wachtwoord gewijzigd');
      if (!INGRESS) { state.token = r.token; localStorage.setItem('fv_token', r.token); }
      e.target.reset();
    };
    $('[data-logout]', el).onclick = (e) => { e.preventDefault(); logout(); };
  },

  async algemeen(el) {
    await loadRefs();
    const { settings: s } = await api('/settings');
    const scales = await api('/scales');
    const off = s.features_off || [];
    el.innerHTML = `<details class="section" open id="featbox"><summary>${icon('check')} Functies</summary><div class="stack">
        <div class="small muted">Zet uit wat je niet gebruikt: het verdwijnt uit het menu en de schermen. Je gegevens blijven bewaard; aanzetten kan altijd weer.</div>
        <div class="card list pad0">${FEATURES.map(([k, t, d]) => `<label class="switch"><div class="grow"><b>${t}</b><div class="small muted">${d}</div></div><input type="checkbox" data-feat="${k}" ${off.includes(k) ? '' : 'checked'}></label>`).join('')}</div>
      </div></details>
      <form class="stack" id="f" style="margin-top:12px">
      <details class="section" open><summary>${icon('euro')} Prijzen</summary><div class="stack">
        <div class="two">
          <label class="field"><span>BTW-percentage</span><input type="number" step="0.1" name="vat_rate" value="${s.vat_rate}"></label>
          <label class="field"><span>Standaard invoer</span><select name="prices_include_vat" data-bool><option value="1" ${s.prices_include_vat ? 'selected' : ''}>Incl. BTW</option><option value="0" ${s.prices_include_vat ? '' : 'selected'}>Excl. BTW</option></select></label>
        </div></div></details>
      <details class="section" open><summary>🎨 Weergave</summary><div class="stack">
        <label class="field"><span>Filament tonen als</span><select name="filament_display">
          <option value="color" ${s.filament_display !== 'image' ? 'selected' : ''}>Getekende spoel in de filamentkleur(en)</option>
          <option value="image" ${s.filament_display === 'image' ? 'selected' : ''}>Productafbeelding (als die is ingesteld, anders kleur)</option></select>
          <span class="hint">Bij 'Productafbeelding' haalt de server voor alle Bambu Lab-filamenten automatisch de foto van de juiste kleur op uit de Bambu Lab-webshop. Zelf ingestelde foto's blijven staan.</span></label>
        <label class="field"><span>Bambu Lab-webshop</span><select name="bambu_store_url">
          ${[['https://eu.store.bambulab.com', 'Europa (eu.store.bambulab.com)'], ['https://us.store.bambulab.com', 'Verenigde Staten (us.store.bambulab.com)'], ['https://uk.store.bambulab.com', 'Verenigd Koninkrijk (uk.store.bambulab.com)']]
            .map(([u, t]) => `<option value="${u}" ${s.bambu_store_url === u ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
        <div class="card small stack ${s.filament_display === 'image' ? '' : 'hidden'}" id="imgstatus" style="background:var(--surface-2)"></div>
      </div></details>
      <details class="section" open><summary>${icon('alert')} Voorraad</summary><div class="stack">
        <label class="field"><span>Rol is "bijna leeg" onder (gram)</span><input type="number" name="almost_empty_g" value="${s.almost_empty_g}"></label>
        <label class="field"><span>Standaard weegschaal</span><select name="default_scale"><option value="">Laatst actieve</option>${scales.map((x) => `<option value="${esc(x.key)}" ${x.key === s.default_scale ? 'selected' : ''}>${esc(x.name)}</option>`).join('')}</select></label>
        <label class="field"><span>Meldingen ouder dan (dagen) opruimen</span><input type="number" name="notification_retention_days" value="${s.notification_retention_days}"></label>
        <label class="field"><span>Netwerken waaruit weegschalen mogen koppelen</span><input type="text" name="scale_pairing_networks" value="${esc(s.scale_pairing_networks || '')}" placeholder="automatisch (netwerk van de server)"><span class="hint">Bijvoorbeeld 192.168.20.0/24. Leeg = automatisch.</span></label>
        <label class="field"><span>Koppelcode geldig (minuten)</span><input type="number" name="scale_pairing_minutes" value="${s.scale_pairing_minutes ?? 10}"></label>
        <div class="two"><label class="field"><span>Waarschuwen als een rol langer open is dan (dagen)</span><input type="number" name="open_warn_days" value="${s.open_warn_days ?? 90}"></label>
        <label class="field"><span>Uitlenen: standaard terug na (dagen)</span><input type="number" name="loan_default_days" value="${s.loan_default_days ?? 14}"></label></div>
      </div></details>
      <details class="section" open><summary>${icon('chart')} Voorspelling en kosten</summary><div class="stack">
        <div class="two"><label class="field"><span>Waarschuwen als filament op is binnen (dagen)</span><input type="number" min="1" max="365" name="forecast_days" value="${s.forecast_days ?? 14}"></label>
        <label class="field"><span>Stroomprijs (€ per kWh, incl. BTW)</span><input type="number" step="0.01" min="0" name="energy_price_kwh" value="${s.energy_price_kwh ?? 0.30}"></label></div>
        <label class="row"><input type="checkbox" name="forecast_auto_order" ${s.forecast_auto_order ? 'checked' : ''}> Filament dat binnen die tijd op is automatisch op de bestellijst zetten</label>
        <label class="field"><span>Restje: rol met minder dan (gram)</span><input type="number" min="10" max="2000" name="leftover_g" value="${s.leftover_g ?? 250}"></label>
        <div class="row wrap"><label class="row grow"><input type="checkbox" name="monthly_report" ${s.monthly_report !== false ? 'checked' : ''}> Maandoverzicht op de 1e van de maand (als melding en push)</label>
          <button type="button" class="btn sm" id="mrprev">Voorbeeld</button></div>
        <span class="hint">De voorspelling gebruikt je verbruik van de afgelopen 60 dagen. Kosten per print = gebruikte gram × kostprijs van de rol + printtijd × vermogen van de printer × stroomprijs.</span>
      </div></details>
      <details class="section" open><summary>${icon('cart')} Inkoop en prijsalarm</summary><div class="stack">
        <label class="row"><input type="checkbox" name="price_alert_enabled" ${s.price_alert_enabled !== false ? 'checked' : ''}> Prijsalarm: melding bij een aanbieding in de webshop</label>
        <div class="two"><label class="field"><span>Melding vanaf (% goedkoper)</span><input type="number" name="price_alert_min_pct" value="${s.price_alert_min_pct ?? 5}"></label>
        <label class="field"><span>Prijzen controleren om (uur)</span><input type="number" min="0" max="23" name="price_check_hour" value="${s.price_check_hour ?? 7}"></label></div>
        <span class="hint">Werkt voor filament met een webshoplink; bij Bambu Lab wordt die automatisch ingevuld. Alleen filament dat je gebruikt of een minimumvoorraad heeft geeft een melding.</span>
      </div></details>
      <details class="section" open><summary>${icon('printer')} Printers en AMS</summary><div class="stack">
        <label class="row"><input type="checkbox" name="auto_create_rfid_spools" ${s.auto_create_rfid_spools ? 'checked' : ''}> Onbekende Bambu RFID-rol automatisch aanmaken</label>
        <label class="row"><input type="checkbox" name="auto_link_single_match" ${s.auto_link_single_match ? 'checked' : ''}> Rol zonder RFID automatisch koppelen als er precies één passende rol (materiaal + kleur) is</label>
        <label class="row"><input type="checkbox" name="rfid_usage_sync" ${s.rfid_usage_sync ? 'checked' : ''}> Verbruik van Bambu RFID-rollen overnemen van de printer</label>
        <label class="row"><input type="checkbox" name="swap_ask_weigh" ${s.swap_ask_weigh ? 'checked' : ''}> Bij wisselen vragen of de oude rol gewogen moet worden</label>
        <label class="field"><span>Uitgenomen rol gaat naar</span><select name="removed_spool_location_id" data-num><option value="">Terug naar vorige locatie</option>${state.locations.filter((l) => !['ams', 'printer'].includes(l.kind)).map((l) => `<option value="${l.id}" ${l.id === s.removed_spool_location_id ? 'selected' : ''}>${esc(l.name)}</option>`).join('')}</select></label>
      </div></details>
      <button class="btn primary block">Opslaan</button></form>`;
    const imgStatus = async () => {
      const box = $('#imgstatus', el); if (!box || box.classList.contains('hidden')) return;
      const st = await api('/images/status').catch(() => null); if (!st) return;
      box.innerHTML = `<div class="row"><b class="grow">Productfoto's</b>${st.running ? '<span class="badge info">bezig…</span>' : '<span class="badge ok">klaar</span>'}</div>
        <div class="muted">${st.done} verwerkt · ${st.found} foto's gevonden${st.queued ? ` · ${st.queued} in de wachtrij` : ''}${st.last ? `<br>Laatste: ${esc(st.last)}` : ''}${st.error ? `<br>Laatste fout: ${esc(st.error)}` : ''}</div>
        <div class="row wrap"><button type="button" class="btn sm" id="imgnow">Ontbrekende foto's ophalen</button><button type="button" class="btn sm ghost" id="imgall">Alles opnieuw zoeken</button></div>`;
      $('#imgnow', box).onclick = async () => { await run(() => api('/images/refresh', { body: {} }), (r) => `${r.queued} filamenten in de wachtrij`); imgStatus(); };
      $('#imgall', box).onclick = async () => { await run(() => api('/images/refresh', { body: { force: true } }), (r) => `${r.queued} filamenten in de wachtrij`); imgStatus(); };
    };
    imgStatus();
    const imgTimer = setInterval(() => { if (!document.body.contains(el)) return clearInterval(imgTimer); imgStatus(); }, 3000);
    $('[name=filament_display]', el).addEventListener('change', (e) => $('#imgstatus', el).classList.toggle('hidden', e.target.value !== 'image'));
    $('#f', el).onsubmit = async (e) => {
      e.preventDefault();
      const d = formData(e.target);
      d.prices_include_vat = d.prices_include_vat === '1';
      await run(() => api('/settings', { method: 'PUT', body: d }), 'Opgeslagen');
      state.meta = await api('/meta');
    };
    $$('[data-feat]', el).forEach((c) => (c.onchange = async () => {
      const offNow = $$('[data-feat]', el).filter((x) => !x.checked).map((x) => x.dataset.feat);
      await run(() => api('/settings', { method: 'PUT', body: { features_off: offNow } }), c.checked ? 'Aangezet' : 'Uitgezet');
      state.meta = await api('/meta');
      const { route, params } = parseHash(); drawNav(route, params);
    }));
    $('#mrprev', el).onclick = async () => {
      const r = await api('/report/month');
      const sh = sheet(`${head(`Maandoverzicht ${esc(r.month)}`, 'Zo ziet de melding op de 1e van de maand eruit')}<div class="card" style="white-space:pre-wrap">${esc(r.text)}</div>
        <button class="btn block" id="mrsend" style="margin-top:12px">Nu als melding versturen</button>`);
      $('#mrsend', sh.body).onclick = async () => { await run(() => api('/report/month/send', { body: {} }), 'Verstuurd'); sh.close(); };
    };
  },

  async ha(el) {
    const { settings: s, mqtt } = await api('/settings');
    el.innerHTML = `
      <div class="card row" style="margin-bottom:12px"><span class="dot ${mqtt.connected ? 'on' : (mqtt.enabled ? 'warn' : '')}"></span><div class="grow"><b>MQTT ${mqtt.connected ? 'verbonden' : (mqtt.enabled ? 'niet verbonden' : 'uit')}</b>${mqtt.error ? `<div class="small muted">${esc(mqtt.error)}</div>` : ''}</div></div>
      <form class="stack" id="f">
        <details class="section" open><summary>MQTT-broker (Mosquitto)</summary><div class="stack">
          <label class="row"><input type="checkbox" name="mqtt_enabled" ${s.mqtt_enabled ? 'checked' : ''}> MQTT gebruiken</label>
          <div class="two">
            <label class="field"><span>Host / IP</span><input type="text" name="mqtt_host" value="${esc(s.mqtt_host || '')}" placeholder="192.168.1.10"></label>
            <label class="field"><span>Poort</span><input type="number" name="mqtt_port" value="${s.mqtt_port || 1883}"></label>
          </div>
          <div class="two">
            <label class="field"><span>Gebruiker</span><input type="text" name="mqtt_user" value="${esc(s.mqtt_user || '')}" autocomplete="off"></label>
            <label class="field"><span>Wachtwoord</span><input type="password" name="mqtt_password" value="${esc(s.mqtt_password || '')}" autocomplete="new-password"></label>
          </div>
          <label class="field"><span>Basis-topic</span><input type="text" name="mqtt_base" value="${esc(s.mqtt_base || 'filamentvoorraad')}"></label>
        </div></details>
        <details class="section" open><summary>Home Assistant</summary><div class="stack">
          <label class="row"><input type="checkbox" name="ha_discovery" ${s.ha_discovery ? 'checked' : ''}> Entiteiten automatisch aanmaken (MQTT discovery)</label>
          <label class="row"><input type="checkbox" name="ha_per_spool" ${s.ha_per_spool ? 'checked' : ''}> Sensor per rol (restgewicht)</label>
          <label class="field"><span>Discovery-prefix</span><input type="text" name="ha_prefix" value="${esc(s.ha_prefix || 'homeassistant')}"></label>
          <div class="small muted">Alle gebeurtenissen (rol gewisseld, bijna op, gewogen, print klaar …) gaan altijd naar <span class="code" style="padding:1px 6px">${esc(s.mqtt_base || 'filamentvoorraad')}/event</span> en de entiteit <span class="code" style="padding:1px 6px">event.filamentvoorraad_gebeurtenis</span>.</div>
        </div></details>
        <details class="section" open><summary>Sensoren uitlezen (droogbox)</summary><div class="stack">
          ${INGRESS || state.meta?.install_mode === 'homeassistant' ? '<div class="small muted">In de Home Assistant-add-on leest SpoolBunker de sensoren vanzelf uit; je hoeft hier niets in te vullen.</div>' : ''}
          <div class="two"><label class="field"><span>Adres van Home Assistant</span><input type="text" name="hass_api_url" value="${esc(s.hass_api_url || '')}" placeholder="http://192.168.1.10:8123"></label>
          <label class="field"><span>Langdurig toegangstoken</span><input type="password" name="hass_api_token" value="${esc(s.hass_api_token || '')}" autocomplete="new-password"></label></div>
          <span class="hint">Token maken in Home Assistant: je profiel → Beveiliging → Langdurige toegangstokens. Daarna koppel je bij Locaties een sensor aan een droogbox.</span>
          <div class="row"><button type="button" class="btn sm" id="hatest">Verbinding testen</button><span class="small" id="hares"></span></div>
        </div></details>
        <button class="btn primary block">Opslaan en verbinden</button>
      </form>`;
    $('#f', el).onsubmit = async (e) => {
      e.preventDefault();
      await run(() => api('/settings', { method: 'PUT', body: formData(e.target) }), 'Opgeslagen');
      setTimeout(() => SETTINGS_TABS.ha(el), 2500);
    };
    $('#hatest', el).onclick = async () => {
      await api('/settings', { method: 'PUT', body: { hass_api_url: $('[name=hass_api_url]', el).value.trim(), hass_api_token: $('[name=hass_api_token]', el).value } }).catch(() => {});
      const t = await api('/ha/test', { body: {} }).catch((e2) => ({ ok: false, message: e2.message }));
      $('#hares', el).innerHTML = t.ok ? '<span style="color:var(--accent)">✓ Verbonden</span>' : `<span class="warn-t">${esc(t.message)}</span>`;
    };
  },

  async gebruikers(el) {
    const [users, tokens] = await Promise.all([api('/users'), api('/tokens')]);
    const roles = { viewer: 'Kijker', editor: 'Bewerker', admin: 'Beheerder' };
    const tokenRole = (r) => roles[r] || 'Monitor';
    el.innerHTML = `
      <h2 style="margin-top:0">Gebruikers</h2>
      <div class="card list">${users.map((u) => `<div class="item"><div class="grow"><b>${esc(u.display_name || u.username)}</b><div class="small muted">${esc(u.username)} · ${roles[u.role]}${u.active ? '' : ' · uitgeschakeld'}</div></div><button class="btn sm ghost" data-uid="${u.id}">Wijzig</button></div>`).join('')}
        <div class="item"><button class="btn sm soft" id="newu">${icon('plus')} Gebruiker</button></div></div>
      <h2>API-tokens <span style="text-transform:none;letter-spacing:0">(Home Assistant, ESP, scripts)</span></h2>
      <div class="card list">${tokens.map((t) => `<div class="item"><div class="grow"><b>${esc(t.name)}</b><div class="small muted">${esc(t.prefix)}… · ${tokenRole(t.role)} · gebruikt ${ago(t.last_used_at) || 'nooit'}</div></div><button class="btn sm danger" data-tdel="${t.id}">Intrekken</button></div>`).join('')}
        <div class="item"><button class="btn sm soft" id="newt">${icon('plus')} Token</button></div></div>`;
    const roleSelect = (cur) => `<label class="field"><span>Rol</span><select name="role">${Object.entries(roles).map(([k, t]) => `<option value="${k}" ${k === cur ? 'selected' : ''}>${t}</option>`).join('')}</select></label>`;
    const editU = (u = { active: true, role: 'editor' }) => {
      const sh = sheet(`${head(u.id ? 'Gebruiker wijzigen' : 'Nieuwe gebruiker')}<form class="stack" id="f">
        <div class="two"><label class="field"><span>Gebruikersnaam</span><input type="text" name="username" value="${esc(u.username || '')}" required></label>
        <label class="field"><span>Weergavenaam</span><input type="text" name="display_name" value="${esc(u.display_name || '')}"></label></div>
        <label class="field"><span>Wachtwoord ${u.id ? '(leeg = ongewijzigd)' : ''}</span><input type="password" name="password" ${u.id ? '' : 'required'} minlength="8"></label>
        ${roleSelect(u.role)}
        <label class="row"><input type="checkbox" name="active" ${u.active ? 'checked' : ''}> Actief</label>
        <div class="small muted">Kijker: alleen bekijken · Bewerker: rollen, wegen, verbruik, AMS koppelen · Beheerder: alles</div>
        <button class="btn primary block">Opslaan</button>${u.id ? '<button type="button" class="btn danger" id="del">Verwijderen</button>' : ''}</form>`);
      $('#f', sh.body).onsubmit = async (e) => { e.preventDefault(); const d = formData(e.target); d.display_name = d.display_name || ''; await run(() => api(u.id ? `/users/${u.id}` : '/users', { method: u.id ? 'PUT' : 'POST', body: d }), 'Opgeslagen'); sh.close(); render(); };
      $('#del', sh.body)?.addEventListener('click', async () => { if (await confirmBox('Gebruiker verwijderen?')) { await run(() => api(`/users/${u.id}`, { method: 'DELETE' }), 'Verwijderd'); sh.close(); render(); } });
    };
    $('#newu', el).onclick = () => editU();
    $$('[data-uid]', el).forEach((b) => (b.onclick = () => editU(users.find((x) => x.id === Number(b.dataset.uid)))));
    $('#newt', el).onclick = () => {
      const sh = sheet(`${head('Nieuw API-token')}<form class="stack" id="f"><label class="field"><span>Naam</span><input type="text" name="name" placeholder="bv. Home Assistant" required></label>${roleSelect('editor')}<button class="btn primary block">Aanmaken</button></form>`);
      $('#f', sh.body).onsubmit = async (e) => {
        e.preventDefault();
        const t = await run(() => api('/tokens', { body: formData(e.target) }));
        sh.body.innerHTML = `${head('Token aangemaakt', 'Kopieer het nu, het wordt niet nogmaals getoond.')}<div class="stack"><div class="code">${esc(t.token)}</div><button class="btn primary" id="cp">Kopiëren</button></div>`;
        $('#cp', sh.body).onclick = () => navigator.clipboard?.writeText(t.token).then(() => toast('Gekopieerd'));
        sh.el.addEventListener('click', (ev) => { if (ev.target.closest('[data-close]')) render(); });
      };
    };
    $$('[data-tdel]', el).forEach((b) => (b.onclick = async () => { if (await confirmBox('Token intrekken?')) { await run(() => api(`/tokens/${b.dataset.tdel}`, { method: 'DELETE' }), 'Ingetrokken'); render(); } }));
  },

  async fabrikanten(el) {
    await loadRefs();
    el.innerHTML = `<div class="card list">${state.manufacturers.map((m) => `<div class="item"><span class="grow">${esc(m.name)}</span><span class="muted small">lege spoel ${m.empty_spool_weight ?? '?'} g</span><button class="btn sm ghost" data-mid="${m.id}">Wijzig</button></div>`).join('')}
      <div class="item"><button class="btn sm soft" id="newm">${icon('plus')} Fabrikant</button></div></div>`;
    const editM = (m = {}) => {
      const sh = sheet(`${head(m.id ? 'Fabrikant wijzigen' : 'Nieuwe fabrikant')}<form class="stack" id="f">
        <label class="field"><span>Naam</span><input type="text" name="name" value="${esc(m.name || '')}" required></label>
        <label class="field"><span>Gewicht lege spoel (g)</span><input type="number" name="empty_spool_weight" value="${m.empty_spool_weight ?? ''}"></label>
        <label class="field"><span>Website</span><input type="text" name="website" value="${esc(m.website || '')}"></label>
        <button class="btn primary block">Opslaan</button>${m.id && can('admin') ? '<button type="button" class="btn danger" id="del">Verwijderen</button>' : ''}</form>`);
      $('#f', sh.body).onsubmit = async (e) => { e.preventDefault(); await run(() => api(m.id ? `/manufacturers/${m.id}` : '/manufacturers', { method: m.id ? 'PUT' : 'POST', body: formData(e.target) }), 'Opgeslagen'); sh.close(); render(); };
      $('#del', sh.body)?.addEventListener('click', async () => { if (await confirmBox('Verwijderen?')) { await run(() => api(`/manufacturers/${m.id}`, { method: 'DELETE' }), 'Verwijderd'); sh.close(); render(); } });
    };
    $('#newm', el).onclick = () => editM();
    $$('[data-mid]', el).forEach((b) => (b.onclick = () => editM(state.manufacturers.find((x) => x.id === Number(b.dataset.mid)))));
  },

  async systeem(el) {
    const [info, upd] = await Promise.all([api('/system/info'), api('/system/update')]);
    const up = (s) => (s < 3600 ? `${Math.floor(s / 60)} min` : s < 86400 ? `${Math.floor(s / 3600)} uur` : `${Math.floor(s / 86400)} dagen`);
    el.innerHTML = `
      <div class="card list">
        <div class="item"><span class="grow muted">App</span><b>SpoolBunker</b></div>
        <div class="item"><span class="grow muted">Ontwikkelaar</span><b>Eugene Strijdonck</b></div>
        <div class="item"><span class="grow muted">Versie</span><b>${esc(info.version)}</b><a href="#" class="small" id="wnnow" style="margin-left:10px">Wat is er nieuw</a></div>
        <div class="item"><span class="grow muted">Installatie</span>${esc({ lxc: 'Proxmox LXC / Debian', docker: 'Docker-container', homeassistant: 'Home Assistant-app' }[info.install_mode] || info.install_mode)}</div>
        <div class="item"><span class="grow muted">Database</span>${nf(info.db_size_mb, 2)} MB</div>
        <div class="item"><span class="grow muted">Actief sinds</span>${up(info.uptime_s)}</div>
        <div class="item"><span class="grow muted">MQTT</span>${info.mqtt.connected ? '<span class="badge ok">verbonden</span>' : '<span class="badge">niet verbonden</span>'}</div>
        <div class="item"><span class="grow muted">Printerverbindingen</span>${info.printers_connected}</div>
      </div>
      <h2>Back-up</h2>
      <div class="card stack"><div class="small muted">Download een kopie van de complete database. Bij elke update wordt ook automatisch een back-up gemaakt op de server.</div>
        <button class="btn" id="bk">${icon('download')} Back-up downloaden</button><button class="btn" id="bkfull">${icon('download')} Met foto's (zip)</button></div>
      <div class="card stack" style="margin-top:12px"><b>${icon('upload')} Back-up terugzetten</b>
        <div class="small muted">Zet een back-up terug: een <b>.db</b>-bestand of een back-up-<b>.zip</b> (van hierboven of van je NAS). Handig bij verhuizen, bijvoorbeeld van de lokale Home Assistant-app naar de versie uit GitHub. Je huidige gegevens worden eerst apart bewaard. De app herstart daarna vanzelf.</div>
        <label class="btn">${icon('upload')} Back-up kiezen<input type="file" id="rstfile" accept=".db,.zip,.sqlite" hidden></label></div>
      <h2>Update installeren</h2>
      <div class="card stack">
        ${info.updater_enabled ? `
        <div class="small muted">Kies het bestand <b>filamentvoorraad-&lt;versie&gt;.tar.gz</b>. Dit is hetzelfde bestand als voor een nieuwe installatie. Het pakket wordt gecontroleerd, er wordt een back-up gemaakt en bij een fout wordt de vorige versie automatisch teruggezet.</div>
        <input type="file" id="pkg" accept=".gz,.tgz,application/gzip">
        <label class="row small"><input type="checkbox" id="force"> Forceren (zelfde of oudere versie opnieuw installeren)</label>
        <button class="btn grad" id="upl">${icon('upload')} Uploaden en installeren</button>`
        : `<div class="small muted">Updaten via de app is niet beschikbaar in deze ontwikkelinstallatie (<b>${esc(info.install_mode)}</b>).</div>`}
        <div id="ustate"></div>
      </div>`;
    $('#rstfile', el).onchange = async (e) => {
      const file = e.target.files[0]; if (!file) return;
      if (!(await confirmBox(`Alle huidige gegevens vervangen door "${file.name}"? Je huidige gegevens worden eerst apart bewaard.`))) { e.target.value = ''; return; }
      const fd = new FormData(); fd.append('file', file);
      const r = await run(() => api('/system/restore', { body: fd }));
      toast(`Teruggezet: ${r.spools} rollen, ${r.filaments} filamenten${r.media ? ' en foto\'s' : ''}. De app herstart…`);
      setTimeout(() => location.reload(), 6000);
    };
    $('#bkfull', el).onclick = async () => {
      toast('Back-up maken…');
      const res = await fetch('api/system/backup?full=1', { headers: state.token ? { Authorization: `Bearer ${state.token}` } : {} });
      if (!res.ok) return toast('Back-up mislukt', true);
      const blob = await res.blob();
      const name = (res.headers.get('content-disposition') || '').match(/filename="?([^"]+)"?/)?.[1] || 'spoolbunker-backup.zip';
      const a = Object.assign(document.createElement('a'), { href: URL.createObjectURL(blob), download: name });
      a.click(); URL.revokeObjectURL(a.href);
    };
    $('#wnnow', el).onclick = (e) => { e.preventDefault(); whatsNew(true); };
    $('#bk', el).onclick = async () => {
      const res = await fetch('api/system/backup', { headers: { Authorization: `Bearer ${state.token}` } });
      if (!res.ok) return toast('Back-up mislukt', true);
      const blob = await res.blob();
      const name = (res.headers.get('content-disposition') || '').match(/filename="?([^"]+)"?/)?.[1] || 'filamentvoorraad-backup.db';
      const a = Object.assign(document.createElement('a'), { href: URL.createObjectURL(blob), download: name });
      a.click(); URL.revokeObjectURL(a.href);
    };
    const showState = (u) => {
      const box = $('#ustate', el);
      if (!u || u.state === 'idle' || (!u.log?.length && u.state !== 'pending')) { box.innerHTML = ''; return; }
      const labels = { pending: 'Klaargezet, wacht op installatie…', running: 'Bezig met installeren…', done: 'Laatste update voltooid', failed: 'Laatste update mislukt (vorige versie teruggezet)' };
      box.innerHTML = `<div class="row"><span class="badge ${u.state === 'failed' ? 'err' : u.state === 'done' ? 'ok' : 'info'}">${labels[u.state] || u.state}</span>${u.version ? `<span class="small muted">${esc(u.previous || '')} → ${esc(u.version)}</span>` : ''}</div>
        ${u.log?.length ? `<pre class="log">${esc(u.log.join('\n'))}</pre>` : ''}`;
    };
    showState(upd);
    $('#upl', el)?.addEventListener('click', async () => {
      const file = $('#pkg', el).files[0];
      if (!file) return toast('Kies eerst het bestand', true);
      const fd = new FormData(); fd.append('file', file); fd.append('force', $('#force', el).checked ? 'true' : 'false');
      $('#upl', el).disabled = true; $('#upl', el).textContent = 'Uploaden en controleren…';
      let r;
      try { r = await api('/system/update', { body: fd }); } catch (e) { toast(e.message, true); $('#upl', el).disabled = false; $('#upl', el).textContent = 'Uploaden en installeren'; return; }
      toast(`Versie ${r.version} wordt geïnstalleerd`);
      $('#upl', el).textContent = 'Installeren…';
      waitForUpdate(r.version, showState);
    });
  },
};

async function waitForUpdate(version, showState) {
  const start = Date.now();
  const tick = async () => {
    try {
      const h = await fetch('api/health').then((x) => x.json());
      if (h.version === version) {
        toast(`Bijgewerkt naar ${version}`);
        setTimeout(() => location.reload(), 1200);
        return;
      }
      try { showState(await api('/system/update')); } catch { /* herstart */ }
    } catch { showState({ state: 'running', log: ['… server herstart …'] }); }
    if (Date.now() - start < 10 * 60 * 1000) setTimeout(tick, 2500);
    else toast('Update duurt lang, bekijk het logboek op de server (fvctl update-log)', true);
  };
  setTimeout(tick, 2000);
}

// ================================================================== start
window.addEventListener('hashchange', () => { $$('#sheet-root .backdrop').forEach((b) => b._close?.()); render(); });
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') pollUnread(); });
if ('serviceWorker' in navigator && !INGRESS) navigator.serviceWorker.register('sw.js').catch(() => {});
if (INGRESS) document.documentElement.classList.add('ingress');
startAutoTranslate();
render();
