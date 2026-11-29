// DropLoop dispatcher console: live snapshot over /ws/dispatch; approve/reject and undo over REST.
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
let prev = {};

function describe(a) {
  if (!a) return '';
  const bits = [a.tool || a.name, a.order_id];
  if (a.amount_inr != null) bits.push('Rs ' + a.amount_inr);
  if (a.slot) bits.push(a.slot);
  return bits.filter(Boolean).join(' ');
}

// One Recent Writes line. A create logs field "*" with the whole record as `after`, so summarise it.
function writeText(w) {
  const id = String(w.record_path || '').split('/').pop();
  const val = (v) => (v && typeof v === 'object') ? Object.entries(v).map(([k, x]) => k + '=' + x).join(', ') : v;
  const kind = w.kind && w.kind !== 'set' ? ' (' + w.kind + ')' : '';
  const a = w.after;
  if (w.kind === 'create' && a && typeof a === 'object') {
    if (a.slot) return 'reattempt ' + (a.order_id || id) + ' \u2192 ' + String(a.slot).replace('T', ' ') + kind;
    return id + ' created: ' + val(a) + kind;
  }
  return id + ' ' + w.field + ': ' + (val(w.before) ?? '') + ' \u2192 ' + (val(a) ?? '') + kind;
}

function render(s) {
  const q = s.queue || [];
  $('qcount').textContent = q.length ? '(' + q.length + ')' : '';
  $('queue').innerHTML = q.length ? q.map((i) => {
    const id = i.item_id || i.id;
    return `<tr><td>${esc(describe(i.action))}</td><td>${esc(i.why)}</td><td>${esc(i.requested_by || i.actor)}</td>
      <td><button class="primary" data-q="${esc(id)}" data-v="approve">Approve</button> <button data-q="${esc(id)}" data-v="reject">Reject</button></td></tr>`;
  }).join('') : '<tr><td colspan="4" class="muted">Nothing waiting.</td></tr>';

  const next = {};
  $('orders').innerHTML = (s.orders || []).map((o) => {
    const key = o.order_id, sig = JSON.stringify(o); next[key] = sig;
    const changed = prev[key] && prev[key] !== sig ? ' class="flash"' : '';
    return `<tr${changed}><td class="num">${esc(o.order_id)}</td><td class="num">${esc(o.flat)}</td><td>${esc(o.area)}</td>
      <td class="status-${esc(o.status)}">${esc(String(o.status || '').replaceAll('_', ' '))}</td><td class="num">${esc(o.cod_inr)}</td>
      <td class="num">${esc(o.cash_inr ?? '')}</td><td class="num">${esc(o.reattempt_slot_id ?? '')}</td></tr>`;
  }).join('');
  prev = next;

  const log = (s.log || []).slice().reverse();
  $('log').innerHTML = log.length ? log.map((w) => {
    const undone = !!(w.undone_by || w.undoes);
    const btn = undone || !w.write_id ? '' : `<button data-u="${esc(w.write_id)}">Undo</button>`;
    return `<tr><td class="num">${esc(w.write_id)}</td><td>${esc(writeText(w))}</td>
      <td>${esc(w.actor)}</td><td>${btn}</td></tr>`;
  }).join('') : '<tr><td colspan="4" class="muted">No writes yet.</td></tr>';

  const c = s.conflicts || [];
  $('conflicts').innerHTML = c.length ? '<ul>' + c.map((x) =>
    '<li>' + esc(Object.entries(x).map(([k, v]) => k + '=' + (typeof v === 'object' ? JSON.stringify(v) : v)).join(', ')) + '</li>').join('') + '</ul>' : 'None.';
}

// Public deploy: the server wants the dispatcher token (asked once, kept in this browser).
const TOKEN_KEY = 'droploop.dispatchToken';
function storedToken() { try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; } }
function askToken() {
  const t = (window.prompt('Dispatcher token') || '').trim();
  try { if (t) localStorage.setItem(TOKEN_KEY, t); else localStorage.removeItem(TOKEN_KEY); } catch (e) { /* private mode */ }
  return t;
}
let token = storedToken();

async function post(url, retried) {
  const r = await fetch(url, { method: 'POST', headers: token ? { 'X-Dispatch-Token': token } : {} });
  if (r.status === 403 && !retried) { token = askToken(); if (token) return post(url, true); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.ok === false) alert('Not done: ' + (j.why || j.reason || j.detail || r.status));
}

if (typeof document !== 'undefined') document.addEventListener('click', (e) => {
  const b = e.target.closest('button'); if (!b) return;
  if (b.dataset.q) post(`/api/queue/${encodeURIComponent(b.dataset.q)}/${b.dataset.v}`);
  if (b.dataset.u) post(`/api/undo/${encodeURIComponent(b.dataset.u)}`);
});

function connect() {
  const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/dispatch'
    + (token ? '?token=' + encodeURIComponent(token) : ''));
  ws.onopen = () => { $('conn').classList.add('on'); $('conn').textContent = 'Live'; };
  ws.onmessage = (ev) => { const m = JSON.parse(ev.data); if (m.type === 'snapshot') render(m); };
  ws.onclose = () => { $('conn').classList.remove('on'); $('conn').textContent = 'Reconnecting'; setTimeout(connect, 1500); };
}
if (typeof module !== 'undefined') module.exports = { writeText };
else {
fetch('/healthz').then((r) => r.json()).catch(() => ({})).then((h) => {
  if (h.dispatch_token && !token) token = askToken();
  connect();
});
fetch('/api/state').then((r) => r.json()).then(render).catch(() => {});
}
