const DEFAULTS = {
  candleSec: 60, emaFast: 9, emaSlow: 21, rsiPeriod: 14, rsiLow: 30, rsiHigh: 70, notify: true,
  backendUrl: 'http://localhost:8000', dashboardUrl: 'http://localhost:4300',
};
const $ = (id) => document.getElementById(id);
// Shown inside the on-page panel (an iframe): no page-status card (the panel has it), and the panel sizes the frame to fit.
const EMBED = new URLSearchParams(location.search).has('embed');
if (EMBED) {
  document.body.classList.add('embed');
  const post = () => parent.postMessage({ tsaPopupH: document.documentElement.scrollHeight }, '*');
  new ResizeObserver(post).observe(document.body);
  post();
}
const NUM = ['candleSec', 'emaFast', 'emaSlow', 'rsiPeriod', 'rsiLow', 'rsiHigh'];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmt = (x) => (x == null || !Number.isFinite(Number(x)) ? '–' : Number(x).toLocaleString(undefined, { maximumFractionDigits: Math.abs(x) < 10 ? 5 : 2 }));

let st = null; // status from the page: price, instrument, plan, size
let acct = null;
let side = 'LONG';
let open = [];
let touched = false; // the user edited the form: stop auto-filling it

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab;
}

async function send(msg) {
  const tab = await activeTab();
  try {
    return await chrome.tabs.sendMessage(tab.id, msg);
  } catch {
    return undefined;
  }
}

async function backend() {
  const { settings } = await chrome.storage.sync.get('settings');
  return ((settings && settings.backendUrl) || DEFAULTS.backendUrl).replace(/\/+$/, '');
}

// Login token per backend URL, in chrome.storage.local (not synced to your Google account).
async function tokenFor(url) {
  const { authTokens } = await chrome.storage.local.get('authTokens');
  return (authTokens && authTokens[url]) || null;
}
async function setToken(url, token) {
  const { authTokens } = await chrome.storage.local.get('authTokens');
  const all = { ...(authTokens || {}) };
  if (token) all[url] = token; else delete all[url];
  await chrome.storage.local.set({ authTokens: all });
}

async function api(method, path, body) {
  const url = await backend();
  const token = await tokenFor(url);
  const headers = { 'Content-Type': 'application/json' };
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(url + path, { method, headers, body: body ? JSON.stringify(body) : undefined });
  let j = null;
  try { j = await res.json(); } catch {}
  if (!res.ok) {
    const err = new Error(errText(j, res.status));
    err.status = res.status;
    throw err;
  }
  return j;
}

// Backend errors in plain words: validation errors come as a list ({loc, msg}); never show raw JSON.
const FIELD = { stop: 'Stop-loss', entry: 'Entry', target: 'Target', qty: 'Size', lots: 'Size', balance: 'Amount in account',
  riskPct: 'Risk per trade', minRR: 'Minimum reward : risk', leverage: 'Leverage', username: 'User name', password: 'Password' };
function errText(j, status) {
  const d = j && j.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d) && d.length) {
    return d.slice(0, 3).map((x) => {
      const f = Array.isArray(x.loc) ? x.loc[x.loc.length - 1] : '';
      const msg = String(x.msg || 'is not valid').replace(/^Value error, /, '').replace(/^Input should be/, 'must be');
      return `${FIELD[f] || f}: ${msg}`;
    }).join(' · ');
  }
  return status === 401 ? 'Sign in first.' : `Request failed (HTTP ${status}).`;
}

// ---------------------------------------------------------------- sign in
async function signIn() {
  $('lErr').textContent = '';
  $('lGo').disabled = true;
  try {
    const r = await api('POST', '/api/auth/login', { username: $('lUser').value.trim(), password: $('lPw').value, wantToken: true });
    await setToken(await backend(), r.token);
    $('lPw').value = '';
    $('loginCard').hidden = true;
    await loadAccount();
    await loadTrades();
  } catch (e) {
    $('lErr').textContent = e.status === 401 ? 'Wrong user name or password.' : e.message || 'Sign-in failed.';
    $('lPw').value = '';
  } finally {
    $('lGo').disabled = false;
  }
}
$('lGo').onclick = signIn;
$('lPw').onkeydown = (e) => { if (e.key === 'Enter') signIn(); };

async function signOut() {
  try { await api('POST', '/api/auth/logout'); } catch {}
  await setToken(await backend(), null);
  await loadAccount();
}

// ---------------------------------------------------------------- account
async function loadAccount() {
  try {
    const j = await api('GET', '/api/account');
    acct = (j && j.account) || j;   // the backend wraps it: { account, presets, emotions }
    $('loginCard').hidden = true;
    $('conn').innerHTML = '<span class="ok">● backend</span>';
    if (await tokenFor(await backend())) {
      $('conn').insertAdjacentHTML('beforeend', ' · <a href="#" id="signOut">Sign out</a>');
      $('signOut').onclick = (e) => { e.preventDefault(); signOut(); };
    }
  } catch (e) {
    if (e.status === 401) {
      await setToken(await backend(), null);   // expired or revoked
      $('conn').innerHTML = '<span class="warn">● sign in</span>';
      $('loginCard').hidden = false;
      $('acctView').innerHTML = '<span class="warn">Sign in to use the backend.</span>';
      $('lUser').focus();
      return;
    }
    $('conn').innerHTML = '<span class="bad">● backend offline</span>';
    $('acctView').innerHTML = '<span class="bad">Start the backend to size trades and run the terminal.</span>';
    return;
  }
  const set = acct.balance > 0;
  $('acctForm').hidden = set;
  $('aBal').value = set ? acct.balance : '';
  $('aCur').value = acct.currency || 'USD';
  $('aRisk').value = acct.riskPct || 1;
  $('aRR').value = Math.max(3, acct.minRR || 3);
  $('aLev').value = acct.leverage > 1 ? acct.leverage : '';
  $('acctView').innerHTML = set
    ? `<div class="row" style="align-items:center;margin:0"><div style="flex:1">Account <b>${fmt(acct.balance)} ${esc(acct.currency)}</b>
         <div class="sub">risk ${acct.riskPct}% = ${fmt((acct.balance * acct.riskPct) / 100)} ${esc(acct.currency)} per trade · min 1:${acct.minRR}</div></div>
         <button id="aEdit" style="flex:0 0 auto">Edit</button></div>`
    : '';
  if (set) $('aEdit').onclick = () => ($('acctForm').hidden = false);
}

$('aSave').onclick = async () => {
  const body = { balance: Number($('aBal').value), currency: $('aCur').value.trim() || 'USD', riskPct: Number($('aRisk').value),
    minRR: Number($('aRR').value) };
  if (Number($('aLev').value) >= 1) body.leverage = Number($('aLev').value);
  if (!(body.balance > 0)) return ($('aErr').textContent = 'Enter the amount in your account.');
  if (!(body.riskPct > 0 && body.riskPct <= 5)) return ($('aErr').textContent = 'Risk per trade should be between 0.1% and 5%.');
  if (!(body.minRR >= 3)) return ($('aErr').textContent = 'Minimum reward : risk is 1:3.');
  try {
    await api('POST', '/api/account/quick', body);
    $('aErr').textContent = '';
    await loadAccount();
  } catch (e) {
    $('aErr').textContent = e.message;
  }
};

// ---------------------------------------------------------------- the page's setup
function lotsOf(size) {
  return size && size.ok ? (size.stdLots != null ? size.stdLots : size.qty) : null;
}

function renderStatus() {
  if (!st) {
    $('status').innerHTML = 'Not available on this page. <span class="sub">Reload the tab (the extension only loads into pages opened after it was installed).</span>';
    return;
  }
  if (!st.watching) {
    $('status').innerHTML = `<b>${esc(st.host)}</b><div class="sub">Not watching. Click "Pick price element", then the price on the page.</div>`;
    return;
  }
  const p = st.plan;
  const live = p && (p.verdict === 'TAKE' || p.verdict === 'CONSIDER');
  const s = st.size;
  const lots = lotsOf(s);
  const unitName = s && s.contract ? 'lots' : 'units';
  $('tSizeLbl').textContent = s && s.contract ? `Lots (${s.contract.units} ${s.contract.unit || 'units'})` : 'Size (units)';
  $('status').innerHTML = `<div class="row" style="justify-content:space-between;margin:0"><b>${esc(st.label || st.host)}</b><span class="big">${fmt(st.price)}</span></div>
    ${p ? `<div><b class="${live ? (p.direction === 'LONG' ? 'pos' : 'neg') : ''}">${esc(p.verdict)}${p.direction ? ' · ' + p.direction : ''}</b>
      <span class="sub">${esc((p.headline || '').slice(0, 140))}</span></div>` : '<div class="sub">Waiting for the backend plan…</div>'}
    ${live ? `<div class="lv" style="margin-top:4px"><div>Entry<b>${fmt(p.entry)}</b></div><div>Stop<b class="neg">${fmt(p.stop)}</b></div>
      <div>Target<b class="pos">${fmt(p.target)}</b></div><div>R:R<b>1:${p.rr != null ? p.rr.toFixed(1) : '–'}</b></div></div>
      <div class="sub">${lots != null ? `Safe size for your account: <b>${fmt(lots)} ${unitName}</b>, risking ${fmt(s.riskAmount)} ${esc(s.currency || '')}`
        : s && s.error ? `<span class="bad">${esc(s.error)}</span>` : ''}</div>` : ''}`;
  if (!touched && st.price && !$('tEntry').value) $('tEntry').value = st.price;
  check();
}

function useSetup() {
  const p = st && st.plan;
  if (!p || !p.direction || p.stop == null) return ($('tErr').textContent = 'No engine setup to copy right now.');
  setSide(p.direction);
  $('tEntry').value = st.price || p.entry;
  $('tStop').value = p.stop;
  $('tTgt').value = p.target ?? '';
  const lots = lotsOf(st.size);
  if (lots != null) $('tLots').value = lots;
  touched = true;
  $('tErr').textContent = '';
  check();
}

function setSide(s) {
  side = s;
  $('tBuy').classList.toggle('on', s === 'LONG');
  $('tSell').classList.toggle('on', s === 'SHORT');
  check();
}

// Live risk check of the ticket: money at risk vs the account, and reward : risk vs the 1:3 minimum.
function check() {
  const e = Number($('tEntry').value), sl = Number($('tStop').value), tp = Number($('tTgt').value), lots = Number($('tLots').value);
  const d = side === 'LONG' ? 1 : -1;
  const out = [];
  if (e > 0 && sl > 0) {
    if ((e - sl) * d <= 0) out.push(`<span class="bad">The stop must be ${d > 0 ? 'below' : 'above'} entry for a ${d > 0 ? 'buy' : 'sell'}.</span>`);
    else {
      if (tp > 0) {
        const rr = ((tp - e) * d) / ((e - sl) * d);
        const min = (acct && acct.minRR) || 3;
        out.push(rr >= min ? `<span class="ok">R:R 1:${rr.toFixed(2)}</span>` : `<span class="warn">R:R 1:${rr.toFixed(2)} is below your 1:${min}</span>`);
      }
      const s = st && st.size;
      const unit = s && s.lotUnits ? s.lotUnits : 1;
      if (lots > 0 && acct && acct.balance > 0) {
        const risk = Math.abs(e - sl) * lots * unit;
        const pct = (risk / acct.balance) * 100;
        out.push(`${pct <= acct.riskPct * 1.05 ? '<span class="ok">' : '<span class="bad">'}risk ${fmt(risk)} ${esc(acct.currency)} = ${pct.toFixed(2)}% of account</span>`);
      }
    }
  }
  $('tCheck').innerHTML = out.join(' · ');
}

$('tBuy').onclick = () => { touched = true; setSide('LONG'); };
$('tSell').onclick = () => { touched = true; setSide('SHORT'); };
for (const id of ['tEntry', 'tStop', 'tTgt', 'tLots']) $(id).addEventListener('input', () => { touched = true; check(); });
$('tUse').onclick = useSetup;
$('tOpen').onclick = async () => {
  if (!st || !st.instrumentId) return ($('tErr').textContent = 'Watch this page first and let it sync to the backend.');
  const entry = Number($('tEntry').value), stop = Number($('tStop').value), tgt = Number($('tTgt').value);
  const d = side === 'LONG' ? 1 : -1, word = side === 'LONG' ? 'buy' : 'sell';
  if (!(entry > 0)) return ($('tErr').textContent = 'Enter the entry price.');
  if (!$('tStop').value.trim() || !(stop > 0)) return ($('tErr').textContent = 'Enter a stop-loss: every trade needs one, it is how the risk is measured. "Use engine setup" fills it in when the engine has a setup.');
  if ((entry - stop) * d <= 0) return ($('tErr').textContent = `For a ${word} the stop-loss must be ${d > 0 ? 'below' : 'above'} the entry.`);
  if ($('tTgt').value.trim() && (!(tgt > 0) || (tgt - entry) * d <= 0)) return ($('tErr').textContent = `For a ${word} the target must be ${d > 0 ? 'above' : 'below'} the entry (or leave it empty).`);
  const body = { instrumentId: st.instrumentId, direction: side, entry, stop };
  if (tgt > 0) body.target = tgt;
  const lots = Number($('tLots').value);
  if (!(lots > 0)) return ($('tErr').textContent = 'Enter the size.');
  if (st.size && st.size.lotUnits) body.lots = lots; else body.qty = lots;
  try {
    await api('POST', '/api/paper', body);
    $('tErr').textContent = '';
    touched = false;
    $('tStop').value = $('tTgt').value = $('tLots').value = '';
    await loadTrades();
  } catch (e) {
    $('tErr').textContent = e.message;
  }
};

// ---------------------------------------------------------------- open trades, live P&L, exit
function pnlAt(tr, px) {
  const d = tr.direction === 'LONG' ? 1 : -1;
  const gross = (px - tr.entry) * d * tr.qty * tr.multiplier;
  const fees = ((tr.entry + px) * tr.qty * tr.multiplier * (tr.fee_pct || 0)) / 100;
  const pnl = gross - fees;
  return { pnl, r: tr.risk_amount ? pnl / tr.risk_amount : 0 };
}

function renderTrades() {
  const cur = (acct && acct.currency) || '';
  $('openList').innerHTML = open.length ? open.map((tr) => {
    const here = st && st.instrumentId === tr.instrument_id && st.price;
    const px = here ? st.price : tr.mark;
    const v = px != null ? pnlAt(tr, px) : null;
    return `<div class="trade"><div class="row" style="margin:0;align-items:center">
        <div style="flex:1"><b class="${tr.direction === 'LONG' ? 'pos' : 'neg'}">${tr.direction === 'LONG' ? 'BUY' : 'SELL'}</b> ${fmt(tr.lots)} · ${esc(tr.label.slice(0, 22))}
          <div class="sub">@ ${fmt(tr.entry)} · SL ${fmt(tr.stop)}${tr.target != null ? ' · TP ' + fmt(tr.target) : ''} · now ${fmt(px)}</div></div>
        <div style="text-align:right">${v ? `<div class="big ${v.pnl >= 0 ? 'pos' : 'neg'}">${v.pnl >= 0 ? '+' : ''}${v.pnl.toFixed(2)}</div>
          <div class="sub">${esc(cur)} · ${v.r >= 0 ? '+' : ''}${v.r.toFixed(2)}R</div>` : ''}</div>
        <button class="danger" data-exit="${tr.id}" data-px="${px ?? ''}">Exit</button></div></div>`;
  }).join('') : 'None.';
  for (const b of document.querySelectorAll('[data-exit]')) {
    b.onclick = async () => {
      b.disabled = true;
      try {
        await api('POST', `/api/paper/${b.dataset.exit}/close`, b.dataset.px ? { exit: Number(b.dataset.px) } : {});
        await loadTrades();
      } catch (e) {
        $('tErr').textContent = e.message;
        b.disabled = false;
      }
    };
  }
}

async function loadTrades() {
  try {
    const j = await api('GET', '/api/paper');
    open = j.open;
    renderTrades();
    const s = j.stats;
    const cur = (acct && acct.currency) || '';
    const row = (name, x) => `<tr><td>${name}</td><td>${x.trades} · ${x.winRatePct != null ? x.winRatePct.toFixed(0) + '% wins' : '–'} · ${x.avgR != null ? (x.avgR >= 0 ? '+' : '') + x.avgR.toFixed(2) + 'R avg' : '–'}</td></tr>`;
    $('statsBox').innerHTML = `<b>Your paper results</b> <span class="sub">(journalled; the model learns from them)</span>
      <table>${row('All closed', s)}${row('With the engine', s.withEngine)}${row('Against the engine', s.againstEngine)}
      <tr><td>P&amp;L</td><td class="${s.pnl >= 0 ? 'pos' : 'neg'}">${s.pnl >= 0 ? '+' : ''}${s.pnl.toFixed(2)} ${esc(cur)}</td></tr>
      ${s.avgMfeR != null ? `<tr><td>Avg best / worst</td><td>+${s.avgMfeR.toFixed(2)}R / ${s.avgMaeR.toFixed(2)}R</td></tr>` : ''}
      <tr><td>Exits</td><td>target ${s.byExit.target} · stop ${s.byExit.stop} · manual ${s.byExit.manual}</td></tr></table>
      ${j.closed.slice(0, 5).map((t) => `<div class="sub">${t.direction === 'LONG' ? 'BUY' : 'SELL'} ${esc(t.label.slice(0, 18))} · ${t.exit_reason} · <span class="${t.r >= 0 ? 'pos' : 'neg'}">${t.r >= 0 ? '+' : ''}${t.r.toFixed(2)}R</span></div>`).join('')}`;
  } catch {}
}

// ---------------------------------------------------------------- page status + settings
async function refreshStatus() {
  st = (await send({ type: 'status' })) || null;
  renderStatus();
  renderTrades();
}

async function loadSettings() {
  const { settings } = await chrome.storage.sync.get('settings');
  const s = { ...DEFAULTS, ...(settings || {}) };
  for (const k of NUM) $(k).value = s[k];
  $('notify').checked = s.notify;
  $('backendUrl').value = s.backendUrl;
  $('dashboardUrl').value = s.dashboardUrl;
  return s;
}

$('pick').onclick = async () => {
  await send({ type: 'pick' });
  window.close();
};
$('toggle').onclick = () => send({ type: 'togglePanel' });
$('dash').onclick = async () => {
  const s = await loadSettings();
  chrome.tabs.create({ url: s.dashboardUrl });
};
$('save').onclick = async () => {
  const s = {};
  for (const k of NUM) s[k] = Number($(k).value);
  s.notify = $('notify').checked;
  s.backendUrl = $('backendUrl').value.trim() || DEFAULTS.backendUrl;
  s.dashboardUrl = $('dashboardUrl').value.trim() || DEFAULTS.dashboardUrl;
  if (NUM.some((k) => !Number.isFinite(s[k]) || s[k] <= 0)) return ($('err').textContent = 'All numbers must be positive.');
  if (s.emaFast >= s.emaSlow) return ($('err').textContent = 'EMA fast must be smaller than EMA slow.');
  if (s.rsiLow >= s.rsiHigh) return ($('err').textContent = 'RSI oversold must be below overbought.');
  $('err').textContent = '';
  await chrome.storage.sync.set({ settings: s });
  $('save').textContent = 'Saved ✓';
  setTimeout(() => ($('save').textContent = 'Save'), 1200);
};

(async () => {
  await loadSettings();
  await loadAccount();
  await refreshStatus();
  await loadTrades();
  setInterval(refreshStatus, 1000);   // live price + P&L while the popup is open
  setInterval(loadTrades, 5000);      // stop / target closes done by the backend
})();
