// Content script: lets the user pick the price element on ANY trading site, samples it,
// builds candles locally, and shows BUY / SELL / HOLD suggestions in a floating panel.
// It never clicks, types, or places orders on the page.
(() => {
  'use strict';
  if (window.top !== window) return; // top frame only
  if (window.__tsaLoaded) return;
  window.__tsaLoaded = true;

  const { parsePrice, Signals } = globalThis;

  const HOST = location.host || 'local-file';
  const SITE_KEY = 'site:' + HOST + (location.host ? '' : location.pathname);
  const DEFAULTS = { candleSec: 60, emaFast: 9, emaSlow: 21, rsiPeriod: 14, rsiLow: 30, rsiHigh: 70, notify: true };
  const SAMPLE_MS = 1000;
  const MAX_CANDLES = 500;
  const JUMP_RESET = 0.15; // a >15% jump means the page probably switched to another instrument

  let settings = { ...DEFAULTS };
  let site = null; // { selector, label }
  let candles = [];
  let current = null;
  let timer = null;
  let lastPrice = null;
  let lastResult = null;
  let lastAlerted = null;
  let notice = '';
  let ui = null;
  let picking = null;
  let backend = { ok: null, url: '' }; // dashboard sync status
  let lastPlan = null; // deep analysis from the backend (multi-timeframe SMC/ICT), confirmed + locked
  let lastSize = null; // position size for that plan, from the account's risk rules
  let lastRecord = null; // your closed terminal trades on this kind of setup
  let lastFilter = null; // the filter model's win probability for this setup (display only)
  let instrumentId = null; // this page's instrument in the backend (from the ingest reply)
  let paperOpen = []; // paper trades running on this instrument (entered in the panel's trade terminal)
  let paperTimer = null;
  let authNeeded = false; // the backend has login on and this extension isn't signed in
  let lastHist = null;    // automatic history load for this page (backend backfill.py)
  let scoreRule = { take: 70, consider: 55 }; // verdict thresholds (from the backend)
  let approach = { k: null, s: null, msg: '', t: 0 }; // "price approaching the plan's level" alert state
  // India mode: on a NIFTY / BANKNIFTY ... chart the panel shows the intraday index-options read from the backend
  // (index bias, ATM / ITM strikes to buy, hedged spreads to sell, walled) instead of the crypto / forex plan.
  const INDIA_MS = 30000;
  let indiaSym = null;       // detected (or chosen) index
  let lastOpt = null;        // /api/options/{sym} reply
  let optErr = '';
  let optAt = 0;
  let optBusy = false;
  let optKey;                // last alerted verdict (undefined = first read: no alert), so each new call notifies once
  let optEndKey;             // last alerted end of a locked India setup (undefined = first read: no alert)
  const APPROACH_ATR = 0.5; // within half a levels-TF ATR of the zone = "approaching"
  const REARM_ATR = 1.0;    // must move this far away again before the same zone can re-alert
  const PAPER_MS = 4000;
  let lastRejected = 0;
  let jumpTicks = []; // readings far from the current price, waiting to prove they're real
  const JUMP_CONFIRM = 3; // a jump must repeat on 3 readings in a row before it counts
  let lastVol = null;
  let lastBook = null; // { levels, imbalance }
  let bookTimer = null;
  const BOOK_MS = 3000;
  const LIVE_MS = 1000; // forming candle -> dashboard live chart
  let lastLiveSent = 0;

  // Send the still-forming candle so the dashboard chart moves in real time (closed candles go through sync()).
  function sendLive() {
    if (!site || !current || backend.ok === false || Date.now() - lastLiveSent < LIVE_MS) return;
    lastLiveSent = Date.now();
    const { _vl, ...c } = current;
    chrome.runtime.sendMessage({ type: 'live', payload: { key: dataKey(), candle: c } }).catch(() => {});
  }

  // ---------- backend sync (via service worker) ----------
  function sync(newCandles, reset = false) {
    if (!site) return;
    const payload = {
      key: dataKey(), label: pageLabel(), host: HOST, url: location.href,
      candleSec: settings.candleSec, candles: newCandles, reset,
    };
    chrome.runtime
      .sendMessage({ type: 'sync', payload })
      .then((r) => {
        const ok = !!(r && r.ok);
        authNeeded = !!(r && r.status === 401);
        if (ok && r.body) lastHist = r.body.history || lastHist;
        if (ok && r.body && r.body.instrumentId && r.body.instrumentId !== instrumentId) {
          instrumentId = r.body.instrumentId;
          refreshPaper();
        }
        if (ok && r.body && r.body.plan !== undefined) {
          const prevPlan = lastPlan;
          lastPlan = r.body.plan;
          lastSize = r.body.size || null;
          lastRecord = r.body.yourRecord || null;
          lastFilter = r.body.filter || null;
          if (r.body.scoreRule) scoreRule = r.body.scoreRule;
          lastRejected = r.body.rejected || 0;
          planAlert(prevPlan, lastPlan);
        }
        backend.ok = ok;
        render();
      })
      .catch(() => { if (backend.ok !== false) { backend.ok = false; render(); } });
  }

  // ---------- paper trades (entered in the panel's terminal; they run live here with P&L) ----------
  function api(method, path, body) {
    return chrome.runtime.sendMessage({ type: 'api', method, path, body });
  }
  // Chart trades on this instrument, and in India mode the option trades on this index (priced by the backend).
  async function refreshPaper() {
    if (!instrumentId && !indiaSym) return;
    try {
      const r = await api('GET', '/api/paper');
      if (r && r.ok) {
        paperOpen = ((r.body && r.body.open) || []).filter((t) => (t.opt ? indiaSym && t.opt.symbol === indiaSym : t.instrument_id === instrumentId));
      }
    } catch {}
    renderPaper();
  }
  function livePnl(tr, px) {
    const d = tr.direction === 'LONG' ? 1 : -1;
    const gross = (px - tr.entry) * d * tr.qty * tr.multiplier;
    const fees = (tr.entry + px) * tr.qty * tr.multiplier * (tr.fee_pct || 0) / 100;
    const pnl = gross - fees;
    return { pnl, r: tr.risk_amount ? pnl / tr.risk_amount : 0 };
  }
  function paperHtml() {
    if (!paperOpen.length) return '';
    return paperOpen.map((tr) => {
      const px = tr.opt ? (tr.mark || tr.last_px || tr.entry) : (lastPrice || tr.mark || tr.entry);
      const { pnl, r } = livePnl(tr, px);
      const d = tr.direction === 'LONG' ? 1 : -1;
      const span = tr.target != null ? Math.abs(tr.target - tr.stop) : null;
      const pos = span ? Math.max(0, Math.min(100, ((px - tr.stop) * d) / span * 100)) : null;
      const cur = tr.ccy || (lastSize && lastSize.currency) || '';
      return `<div class="paper" data-tid="${tr.id}">
        <div><b class="${d > 0 ? 'pos' : 'neg'}">${d > 0 ? 'BUY' : 'SELL'}</b> ${tr.opt ? esc(tr.label) + ' · ' : ''}${fmtN(tr.lots)} lot${tr.lots === 1 ? '' : 's'} @ ${fmt(tr.entry)}
          <span class="sub">terminal${tr.setup ? ' · ' + esc(tr.setup) : tr.with_plan === 0 ? ' · against the engine' : ''}</span></div>
        <div class="pnl ${pnl >= 0 ? 'pos' : 'neg'}">${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)} ${esc(cur)} <span>(${r >= 0 ? '+' : ''}${r.toFixed(2)}R)</span></div>
        <div class="sub">SL ${fmt(tr.stop)}${tr.target != null ? ` · TP ${fmt(tr.target)}` : ''}${tr.mfe_r != null ? ` · best ${tr.mfe_r.toFixed(2)}R / worst ${(tr.mae_r || 0).toFixed(2)}R` : ''}</div>
        ${pos != null ? `<div class="bar sltp" title="stop ← price → target"><i style="margin-left:${pos}%"></i></div>` : ''}
        <div class="btns"><button class="danger" data-a="exit" data-id="${tr.id}">Exit at ${fmt(px)}</button></div>
      </div>`;
    }).join('');
  }
  function renderPaper() {
    if (!ui) return;
    const el = ui.body.querySelector('.paperbox');
    if (!el) return;
    const shown = [...el.querySelectorAll('.paper')].map((x) => Number(x.dataset.tid)).join(',');
    if (shown !== paperOpen.map((t) => t.id).join(',')) {
      el.innerHTML = paperHtml();
      return;
    }
    // Same trades: update the numbers in place so a click on Exit is never lost to a re-render.
    const tmp = document.createElement('div');
    tmp.innerHTML = paperHtml();
    el.querySelectorAll('.paper').forEach((box, i) => {
      const nb = tmp.querySelectorAll('.paper')[i];
      for (const sel of ['.pnl', '.bar.sltp']) {
        const a = box.querySelector(sel), b = nb.querySelector(sel);
        if (a && b) a.outerHTML = b.outerHTML;
      }
      const btn = box.querySelector('[data-a="exit"]'), nbtn = nb.querySelector('[data-a="exit"]');
      if (btn && nbtn) btn.textContent = nbtn.textContent;
    });
  }
  async function exitPaper(id) {
    const tr = paperOpen.find((t) => t.id === id);
    // an option is priced from its chain by the backend; a chart trade exits at the price on this page
    const r = await api('POST', `/api/paper/${id}/close`, lastPrice && !(tr && tr.opt) ? { exit: lastPrice } : {});
    if (r && !r.ok) notice = 'Could not exit the paper trade: ' + ((r.body && r.body.detail) || r.error || 'backend offline');
    await refreshPaper();
    render();
  }
  // An option card from the India read, into the terminal: entry at the live ask, the card's stop and T2.
  async function takeOption(label, btn) {
    const a = lastOpt;
    const c = a && ((a.menu && a.menu.buy) || []).find((x) => x.label === label);
    if (!c) return;
    btn.disabled = true;
    const r = await api('POST', '/api/paper', { option: { symbol: a.symbol, expiry: a.expiry.date, strike: c.strike, kind: c.kind },
      direction: 'LONG', entry: c.ask || c.ltp, stop: c.stop, target: c.tp2, lots: c.lots || 1 });
    notice = r && r.ok
      ? `In the terminal: BUY ${a.symbol} ${c.label} · ${c.lots || 1} lot(s). Nothing is sent to your broker; this tracks it against your account.${
        (r.body.warnings || []).length ? ' ' + r.body.warnings.join(' ') : ''}`
      : 'Could not add the option trade: ' + ((r && r.body && r.body.detail) || (r && r.error) || 'backend offline');
    await refreshPaper();
    render();
  }
  const fmtN = (x) => (x == null ? '–' : Number(x).toLocaleString(undefined, { maximumFractionDigits: 4 }));

  // ---------- storage ----------
  const get = (area, key) => new Promise((r) => chrome.storage[area].get(key, (v) => r(v[key])));
  const set = (area, obj) => new Promise((r) => chrome.storage[area].set(obj, r));
  // Each chart page keeps its own candles: sites like investing.com show every market at the same price element, so
  // keying by site alone mixed one market's history into another's when you switched charts.
  let curPath = location.pathname.replace(/\/+$/, '') || '/';
  const dataKey = () => `data:${SITE_KEY}|${curPath}|${site.selector}|${settings.candleSec}`;
  const pageLabel = () => (document.title || (site && site.label) || HOST).slice(0, 80);
  async function checkPageChange() {
    const p = location.pathname.replace(/\/+$/, '') || '/';
    if (p === curPath || !site) return false;
    if (current) { candles.push(current); current = null; }
    saveData();                       // the old page's candles, under the old key
    curPath = p;
    await loadData();
    lastPlan = lastSize = lastRecord = lastFilter = null;
    lastHist = null;
    instrumentId = null;
    paperOpen = [];
    jumpTicks = [];
    notice = '';
    site.label = pageLabel();
    sync(candles.slice());
    render();
    return true;
  }

  async function loadData() {
    candles = (site && (await get('local', dataKey()))) || [];
    current = null;
    lastResult = null;
  }
  function saveData() {
    if (site) set('local', { [dataKey()]: candles });
  }

  // ---------- sampling ----------
  function startWatching() {
    stopTimer();
    timer = setInterval(sample, SAMPLE_MS);
    if (paperTimer) clearInterval(paperTimer);
    paperTimer = setInterval(refreshPaper, PAPER_MS);
    if (bookTimer) clearInterval(bookTimer);
    bookTimer = site.bidsSelector && (site.asksSelector || site.bookBoth) ? setInterval(sampleBook, BOOK_MS) : null;
    sync(candles.slice()); // idempotent: backend upserts by timestamp
    sample();
    analyzeAndRender();
  }
  function stopTimer() {
    if (timer) clearInterval(timer);
    if (bookTimer) clearInterval(bookTimer);
    if (paperTimer) clearInterval(paperTimer);
    timer = bookTimer = paperTimer = null;
  }

  const q = (sel) => {
    try {
      return sel ? document.querySelector(sel) : null;
    } catch {
      return null;
    }
  };

  // ---------- order book reading ----------
  // Rows can carry extra columns (Kite: Bid | Orders | Qty), or both sides in one row (Bid | Orders | Qty | Offer |
  // Orders | Qty), or each side in its own table. In every row the price is the number nearest the live price and the
  // quantity is the largest of the others: a level's quantity is never below its order count.
  const numsIn = (t) => String(t || '').split(/[\s|]+/).map(parsePrice).filter((v) => v !== null && v >= 0);
  const nearPx = (v) => !lastPrice || Math.abs(v / lastPrice - 1) < 0.1;
  function bookLevel(ns) {
    if (ns.length < 2) return null;
    let pi = 0;
    if (lastPrice) ns.forEach((v, i) => { if (Math.abs(v - lastPrice) < Math.abs(ns[pi] - lastPrice)) pi = i; });
    if (!nearPx(ns[pi])) return null;              // a "Total" row or a header, not a price level
    const rest = ns.filter((_, i) => i !== pi);
    return [ns[pi], Math.max(...rest)];
  }
  const headText = (el) => {
    const h = el.querySelector('thead') || (el.querySelector('th') && el.querySelector('th').closest('tr'));
    return ((h && h.innerText) || '').slice(0, 300);
  };
  const asksFirst = (t) => /offer|ask|sell/i.test(t) && (!/bid|buy/i.test(t) || t.search(/offer|ask|sell/i) < t.search(/bid|buy/i));
  /** { bids, asks, both }: one side's levels (in bids), or both sides when the container holds both. */
  function readBook(el) {
    const none = { bids: [], asks: [], both: false };
    if (!el || !el.children) return none;
    let node = el;
    while (node.children.length === 1) node = node.children[0];
    const tables = node.tagName === 'TABLE' ? [] : [...node.querySelectorAll('table')];
    if (tables.length === 2) {                     // bid table and offer table side by side
      const side = (t) => [...(t.tBodies[0] || t).rows].slice(0, 60).map((r) => bookLevel(numsIn(r.innerText))).filter(Boolean);
      const a = side(tables[0]), b = side(tables[1]);
      return asksFirst(headText(tables[0])) ? { bids: b, asks: a, both: true } : { bids: a, asks: b, both: true };
    }
    const rows = node.tagName === 'TABLE' ? [...(node.tBodies[0] || node).rows] : [...node.children];
    const sets = rows.slice(0, 60).map((r) => numsIn(r.innerText || r.textContent)).filter((s) => s.length >= 2);
    const wide = sets.filter((s) => s.length >= 4 && s.filter(nearPx).length >= 2);
    if (wide.length >= 2 && wide.length * 2 >= sets.length) {   // both sides in each row
      const bids = [], asks = [];
      for (const s of wide) {
        const h = Math.floor(s.length / 2);
        const l = bookLevel(s.slice(0, h)), r = bookLevel(s.slice(h));
        if (l) bids.push(l);
        if (r) asks.push(r);
      }
      return asksFirst(headText(node)) ? { bids: asks, asks: bids, both: true } : { bids, asks, both: true };
    }
    return { bids: sets.map(bookLevel).filter(Boolean), asks: [], both: false };
  }
  const bookRows = (bk) => (bk.both ? Math.min(bk.bids.length, bk.asks.length) : bk.bids.length);

  // Volume figures: "6,48,77,435", "Vol 12.3M", "1.2 Cr", "45.6K". With a label and several numbers, the largest is
  // the volume (prices and counts beside it are far smaller).
  const VOL_X = { k: 1e3, m: 1e6, b: 1e9, l: 1e5, lac: 1e5, lakh: 1e5, lakhs: 1e5, cr: 1e7, crore: 1e7 };
  function parseVol(text) {
    let best = null;
    for (const m of String(text || '').matchAll(/(\d[\d,.' ]*)\s*(k|m|b|l|lac|lakhs?|cr|crore)?(?![a-z])/gi)) {
      const v = parsePrice(m[1].trim());
      if (v == null) continue;
      const x = v * (m[2] ? VOL_X[m[2].toLowerCase()] || 1 : 1);
      if (best == null || x > best) best = x;
    }
    return best;
  }

  function sampleBook() {
    if (!site || !site.bidsSelector) return;
    let bids, asks;
    if (site.bookBoth) ({ bids, asks } = readBook(q(site.bidsSelector)));
    else {
      bids = readBook(q(site.bidsSelector)).bids;
      asks = readBook(q(site.asksSelector)).bids;
    }
    if (bids.length < 2 || asks.length < 2) {
      lastBook = { levels: 0, imbalance: null };
      return;
    }
    const sum = (rows) => rows.slice(0, 10).reduce((s, r) => s + r[1], 0);
    const bq = sum(bids), aq = sum(asks);
    lastBook = { levels: Math.min(bids.length, asks.length), imbalance: bq + aq ? (bq - aq) / (bq + aq) : 0 };
    chrome.runtime
      .sendMessage({ type: 'orderbook', payload: { key: dataKey(), t: Date.now(), bids, asks } })
      .catch(() => {});
  }

  function sample() {
    if (!site) return;
    if ((location.pathname.replace(/\/+$/, '') || '/') !== curPath) { checkPageChange(); return; }
    let el;
    try {
      el = document.querySelector(site.selector);
    } catch {
      el = null;
    }
    if (!el) return setStatus('Price element not found on this page. Re-pick it if the layout changed.');
    const price = parsePrice(el.textContent);
    if (price === null) return setStatus('Picked element has no readable number right now.');
    if (!(price > 0)) return; // a negative or zero "price" is the change figure or a blank, not a quote
    setStatus('');

    const prevClose = current ? current.c : candles.length ? candles[candles.length - 1].c : null;
    if (prevClose && Math.abs(price / prevClose - 1) > JUMP_RESET) {
      // One odd reading is almost always the page showing something else for a moment (another quote, the day's
      // change, a half-rendered number). Ignore it unless the new level repeats on JUMP_CONFIRM readings in a row.
      jumpTicks.push(price);
      const same = jumpTicks.every((x) => Math.abs(x / jumpTicks[0] - 1) < 0.02);
      if (!same) jumpTicks = [price];
      if (jumpTicks.length < JUMP_CONFIRM) return;
      jumpTicks = [];
      candles = [];
      current = null;
      saveData();
      sync([], true);
      notice = 'Price moved over 15% and stayed there. Looks like a different instrument, so history was reset.';
    } else {
      jumpTicks = [];
    }

    lastPrice = price;
    let vol = null;
    if (site.volSelector) {
      const ve = q(site.volSelector);
      vol = ve ? parseVol(ve.textContent) : null;
      lastVol = vol;
    }
    const ms = settings.candleSec * 1000;
    const t = Math.floor(Date.now() / ms) * ms;
    if (!current || current.t !== t) {
      const carry = current ? current._vl : null;
      if (current) {
        const { _vl, ...done } = current;
        candles.push(done);
        if (candles.length > MAX_CANDLES) candles.splice(0, candles.length - MAX_CANDLES);
        saveData();
        sync([candles[candles.length - 1]]);
        analyzeAndRender();
      }
      current = { t, o: price, h: price, l: price, c: price };
      if (site.volSelector) {
        current.v = 0;
        current._vl = carry ?? vol;
      }
    } else {
      current.h = Math.max(current.h, price);
      current.l = Math.min(current.l, price);
      current.c = price;
    }
    if (site.volSelector && vol !== null) {
      if (site.volMode === 'bar') current.v = vol; // element shows the current bar's volume
      else {
        // element shows cumulative (e.g. day) volume: add the increase since the last reading
        if (current._vl != null && vol >= current._vl) current.v += vol - current._vl;
        current._vl = vol;
      }
    }
    renderLive();
    sendLive();
  }

  function analyzeAndRender() {
    if (!site) return;
    const res = Signals.analyze(candles, settings);
    const prev = lastResult && lastResult.action;
    lastResult = res;
    // The quick indicator read changes with every candle, so it no longer drives the badge or alerts: the
    // confirmed deep plan does (see planAlert). It only fills the badge until the dashboard is connected.
    if (!lastPlan) chrome.runtime.sendMessage({ type: 'badge', action: res.action === 'WAIT' ? 'WAIT' : 'HOLD' }).catch(() => {});
    void prev;
    render();
  }

  // Badge + desktop alert from the stable plan: a newly confirmed setup, or the end of one. Never per candle.
  function planAlert(prev, p) {
    if (!p) return;
    const lock = p.lock || {};
    const badge = lock.status === 'exit' ? 'EXIT' : p.verdict === 'TAKE' || p.verdict === 'CONSIDER' ? (p.direction === 'LONG' ? 'BUY' : 'SELL') : lock.status === 'confirming' ? 'WAIT' : 'HOLD';
    chrome.runtime.sendMessage({ type: 'badge', action: badge }).catch(() => {});
    if (!settings.notify) return;
    const key = `${lock.status}|${p.direction}|${p.entry}|${lock.tp1Hit ? 1 : 0}`;
    if (key === lastAlerted) return;
    if (lock.status === 'active' && lock.tp1Hit && prev && prev.lock && !prev.lock.tp1Hit) {
      lastAlerted = key;
      chrome.runtime.sendMessage({ type: 'notify', action: `TP1 hit · ${p.direction}`, site: site.label || HOST,
        price: `TP1 ${fmt(p.tp1)} · stop to breakeven ${fmt(p.entry)}`,
        reason: 'Take half off; the rest runs on with the stop at breakeven.' }).catch(() => {});
    } else if (lock.status === 'new') {
      lastAlerted = key;
      chrome.runtime.sendMessage({ type: 'notify', action: `${p.verdict} ${p.direction}`, site: site.label || HOST,
        price: `Entry ${fmt(p.entry)} · Stop ${fmt(p.stop)} · Target ${fmt(p.target)}`,
        reason: lastSize && lastSize.ok ? `Size ${fmtQty(lastSize)}` : (p.headline || '') }).catch(() => {});
    } else if (['stopped', 'stopped-valid', 'target', 'closed', 'invalidated', 'expired', 'exit'].includes(lock.status) && prev && prev.lock && ['active', 'new'].includes(prev.lock.status)) {
      lastAlerted = key;
      const urgent = lock.status === 'exit' || lock.status === 'invalidated';
      chrome.runtime.sendMessage({ type: 'notify', action: urgent ? `EXIT ${lock.direction || ''} NOW` : lock.status === 'stopped-valid' ? 'Stopped out, setup still valid' : `Setup ended (${lock.status})`, site: site.label || HOST,
        price: fmt(lastPrice), reason: lock.reason || '' }).catch(() => {});
    }
  }

  function fmtQty(s) {
    if (!s || !s.ok) return '–';
    const q = s.qty >= 100 ? Math.round(s.qty).toLocaleString() : (+s.qty.toPrecision(4)).toString();
    const std = s.stdLots != null ? ` ≈ ${s.stdLots >= 1 ? s.stdLots.toFixed(2) : s.stdLots.toFixed(3)} std lots` : '';
    const lots = s.lotSize && s.lotSize !== 1 ? ` (${(+s.lots.toPrecision(4))} lots)` : '';
    return `${q} ${s.contract ? s.contract.unit : 'units'}${lots}${std}`;
  }

  // ---------- picker ----------
  const PICK = {
    price: { tip: 'Click to watch price', hint: 'Hover over the <b>live price</b> on the page and click it.' },
    volume: { tip: 'Click to read volume', hint: 'Hover over the <b>volume</b> figure (day volume or current-bar volume) and click it. In Kite, use <b>Volume</b> in the market depth: the chart is a separate frame the extension cannot read. 12.3M / 1.2 Cr style figures are understood. Use ↑ / ↓ if the box misses the number.' },
    bids: { tip: 'Click to use this order book', hint: 'Hover any price in the <b>order book / market depth</b> (bid side) and click. The whole block is picked for you; extra columns such as Orders are fine, and if bids and offers sit in one block both are read at once. Use ↑ / ↓ to widen or narrow the box.' },
    asks: { tip: 'Click to use as ASKS', hint: 'Now hover any price on the <b>offer (sell) side</b> and click.' },
  };

  function startPicker(target = 'price') {
    if (picking) return;
    if (target !== 'price' && !site) target = 'price';
    showPanel();
    const box = document.createElement('div');
    box.style.cssText =
      'position:fixed;z-index:2147483646;pointer-events:none;border:2px solid #4f8cff;background:rgba(79,140,255,.12);border-radius:3px;transition:all .05s';
    const tip = document.createElement('div');
    tip.style.cssText =
      'position:fixed;z-index:2147483647;pointer-events:none;background:#111;color:#fff;font:12px/1.4 system-ui,sans-serif;padding:4px 8px;border-radius:4px;max-width:320px';
    document.documentElement.append(box, tip);

    const isOurs = (e) => ui && e.composedPath().includes(ui.host);
    const block = (e) => {
      if (isOurs(e)) return;
      e.preventDefault();
      e.stopImmediatePropagation();
    };
    const isBook = target === 'bids' || target === 'asks';
    const read = (el) => (target === 'volume' ? parseVol(el.textContent) : parsePrice(el.textContent));
    // What the pointer is on: overlays, tooltips and wrappers often sit on top of the number (Kite does this), so
    // look through everything under the pointer for the smallest element that shows a number. For the order book,
    // climb from the hovered cell to the nearest container that holds at least 2 price levels.
    const auto = (e) => {
      if (isBook) {
        for (let n = e.target, i = 0; n && n !== document.body && i < 12; n = n.parentElement, i++) if (bookRows(readBook(n)) >= 2) return n;
        return e.target;
      }
      const stack = document.elementsFromPoint(e.clientX, e.clientY).filter((x) => x !== box && x !== tip && !(ui && x === ui.host));
      return stack.find((x) => (x.innerText || x.textContent || '').trim().length <= 40 && read(x) !== null) || e.target;
    };
    let cur = null, base = null, path = [];   // path: elements below cur, so ↓ can step back down
    const show = (x, y) => {
      if (!cur) return;
      const r = cur.getBoundingClientRect();
      Object.assign(box.style, { left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px' });
      const keys = ' · ↑ ↓ to widen / narrow';
      if (cur.tagName === 'IFRAME') tip.textContent = 'This is inside an embedded frame (e.g. the chart), which the extension cannot read. Pick the value from the page around it (in Kite: the market depth).';
      else if (isBook) {
        const bk = readBook(cur), n = bookRows(bk);
        tip.textContent = n >= 2 ? `${PICK[target].tip}: ${bk.both ? `bids and asks, ${n} levels each` : `${n} levels`}${keys}` : `No order-book rows here. Hover a price in the book${keys}`;
      } else {
        const p = read(cur);
        tip.textContent = p === null ? `No number here${keys}` : `${PICK[target].tip}: ${p.toLocaleString()}${keys}`;
      }
      if (x != null) {
        tip.style.left = Math.min(x + 12, innerWidth - 330) + 'px';
        tip.style.top = Math.min(y + 16, innerHeight - 30) + 'px';
      }
    };
    const over = (e) => {
      if (isOurs(e)) return;
      const a = auto(e);
      if (a !== base) { base = cur = a; path = []; }
      show(e.clientX, e.clientY);
    };
    const click = async (e) => {
      if (isOurs(e)) return;
      block(e);
      const el = cur || auto(e);
      if (isBook) {
        const bk = readBook(el);
        if (bookRows(bk) < 2) {
          tip.textContent = 'Need at least 2 order-book rows with a price and a quantity. Press ↑ to take a larger area.';
          return;
        }
        stop();
        site[target + 'Selector'] = cssPath(el);
        if (target === 'bids') {
          site.bookBoth = bk.both;
          if (bk.both) site.asksSelector = null;
          else {
            await set('local', { [SITE_KEY]: site });
            return startPicker('asks');
          }
        }
        await set('local', { [SITE_KEY]: site });
        notice = `Order book connected${site.bookBoth ? ' (bids and asks from one block)' : ''}. Snapshots go to the dashboard every 3s.`;
        startWatching();
        return;
      }
      if (read(el) === null) {
        tip.textContent = 'That element has no number. Press ↑ / ↓ to try the area around it.';
        return;
      }
      stop();
      if (target === 'volume') {
        const mode = confirm('Does this number show TOTAL volume for the day/session (it only grows)?\n\nOK = cumulative day volume\nCancel = volume of the current bar')
          ? 'cumulative'
          : 'bar';
        site.volSelector = cssPath(el);
        site.volMode = mode;
        await set('local', { [SITE_KEY]: site });
        notice = `Volume connected (${mode === 'bar' ? 'current-bar' : 'cumulative'}). It applies from the next candle.`;
        render();
        return;
      }
      await setSite({ selector: cssPath(el), label: (document.title || HOST).slice(0, 60) });
    };
    const key = (e) => {
      if (e.key === 'Escape') {
        block(e);
        stop();
        render();
      } else if (cur && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) {
        block(e);
        if (e.key === 'ArrowUp' && cur.parentElement && cur.parentElement !== document.body) { path.push(cur); cur = cur.parentElement; }
        if (e.key === 'ArrowDown') cur = path.length ? path.pop() : cur.firstElementChild || cur;
        show();
      }
    };
    const evs = { mouseover: over, click, keydown: key, mousedown: block, mouseup: block, pointerdown: block, pointerup: block };
    for (const [k, fn] of Object.entries(evs)) document.addEventListener(k, fn, true);
    function stop() {
      for (const [k, fn] of Object.entries(evs)) document.removeEventListener(k, fn, true);
      box.remove();
      tip.remove();
      picking = null;
    }
    picking = { stop, target };
    render();
  }

  function cssPath(el) {
    const uniqueId = (e) => e.id && !/\d{4,}/.test(e.id) && document.querySelectorAll('#' + CSS.escape(e.id)).length === 1;
    const parts = [];
    let node = el;
    while (node && node.nodeType === 1 && node !== document.body && node !== document.documentElement) {
      if (uniqueId(node)) {
        parts.unshift('#' + CSS.escape(node.id));
        return parts.join(' > ');
      }
      let part = node.localName;
      const parent = node.parentElement;
      if (parent) {
        const sibs = Array.from(parent.children).filter((c) => c.localName === node.localName);
        if (sibs.length > 1) part += `:nth-of-type(${sibs.indexOf(node) + 1})`;
      }
      parts.unshift(part);
      node = parent;
    }
    return 'body > ' + parts.join(' > ');
  }

  async function setSite(cfg) {
    site = { ...cfg, india: site && site.india };
    notice = '';
    await set('local', { [SITE_KEY]: site });
    await loadData();
    startWatching();
  }

  async function forgetSite() {
    stopTimer();
    if (site) await chrome.storage.local.remove([SITE_KEY, dataKey()]);
    site = null;
    candles = [];
    current = null;
    lastResult = null;
    lastPlan = lastSize = lastRecord = lastFilter = null;
    instrumentId = null;
    paperOpen = [];
    chrome.runtime.sendMessage({ type: 'badge', action: null }).catch(() => {});
    render();
  }

  async function resetData() {
    candles = [];
    current = null;
    lastPlan = lastSize = lastRecord = lastFilter = null;
    jumpTicks = [];
    notice = 'History cleared.';
    saveData();
    sync([], true);
    analyzeAndRender();
  }

  // ---------- UI ----------
  const COLORS = {
    'STRONG BUY': '#0f9d58', BUY: '#34a853', HOLD: '#6b7280', SELL: '#ea4335', 'STRONG SELL': '#b31412', WAIT: '#6b7280',
  };

  function fmt(x) {
    if (x === null || x === undefined || !isFinite(x)) return '–';
    const a = Math.abs(x);
    const d = a >= 100 ? 2 : a >= 1 ? 4 : 6;
    return x.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: d });
  }
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);

  function showPanel() {
    if (ui) {
      ui.host.style.display = '';
      return;
    }
    const host = document.createElement('div');
    host.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:2147483645;';
    const root = host.attachShadow({ mode: 'open' });
    root.innerHTML = `
      <style>
        :host{all:initial}
        .p{--bg:#0f1521;--bg2:#161e2c;--bg3:#1e293b;--line:#263247;--tx:#e5e7eb;--tx2:#9aa4b2;--tx3:#6b7585;--up:#4ade80;--dn:#f87171;--wn:#fbbf24;--ac:#3b82f6;
          position:relative;width:320px;min-width:260px;max-width:calc(100vw - 16px);min-height:160px;display:flex;flex-direction:column;max-height:calc(100vh - 32px);
          font:13px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--tx);background:var(--bg);border:1px solid var(--line);border-radius:12px;
          box-shadow:0 12px 40px rgba(0,0,0,.5);overflow:hidden;container-type:inline-size;container-name:p}
        .h{flex:none;display:flex;align-items:center;gap:8px;padding:7px 6px 7px 12px;background:var(--bg2);border-bottom:1px solid var(--line);cursor:move;user-select:none}
        .h .ttl{flex:1;min-width:0;display:flex;flex-direction:column;line-height:1.25}
        .h .nm{font-size:12px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
        .h .st{font-size:10.5px;color:var(--tx2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
        .h .hp{font-size:16px;font-weight:700;font-variant-numeric:tabular-nums;white-space:nowrap}
        .h .hv{font-size:10.5px;font-weight:700;border-radius:999px;padding:2px 8px;white-space:nowrap;color:#fff;background:var(--tone)}
        .h .hv:empty{display:none}
        .h button{background:none;border:0;color:var(--tx2);font-size:16px;line-height:1;cursor:pointer;width:26px;height:26px;border-radius:6px;flex:none}
        .h button:hover{background:var(--bg3);color:#fff}
        .dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--tx3);margin-right:5px;vertical-align:1px}
        .dot.ok{background:#22c55e;box-shadow:0 0 0 3px rgba(34,197,94,.18)}.dot.bad{background:#ef4444}
        .b{padding:10px 12px 12px;flex:1 1 auto;min-height:0;overflow-y:auto;overscroll-behavior:contain;scrollbar-width:thin;scrollbar-color:#3b475c transparent}
        .b::-webkit-scrollbar{width:8px}.b::-webkit-scrollbar-thumb{background:#3b475c;border-radius:4px}.b::-webkit-scrollbar-track{background:transparent}
        .min .b{display:none}
        .min .rz{display:none}
        .p.min{height:auto !important;min-height:0}
        .rz{position:absolute;z-index:5}
        .rz.w{left:0;top:8px;bottom:8px;width:6px;cursor:ew-resize}
        .rz.e{right:0;top:8px;bottom:8px;width:6px;cursor:ew-resize}
        .rz.s{left:8px;right:8px;bottom:0;height:6px;cursor:ns-resize}
        .rz.sw{left:0;bottom:0;width:12px;height:12px;cursor:nesw-resize}
        .rz.se{right:0;bottom:0;width:14px;height:14px;cursor:nwse-resize;
          background:linear-gradient(135deg,transparent 0 55%,#6b7280 55% 62%,transparent 62% 72%,#6b7280 72% 79%,transparent 79%)}
        .rz:hover{background-color:rgba(79,140,255,.25)}
        .p.resizing .tools iframe,.p.resizing{user-select:none}
        .p.resizing .tools iframe{pointer-events:none}
        b{font-weight:650}
        .sub{color:var(--tx2);font-size:11.5px;overflow-wrap:anywhere}
        .sec{font-size:10.5px;font-weight:600;text-transform:uppercase;letter-spacing:.05em;color:var(--tx3);margin:12px 0 4px}
        .sec:first-child{margin-top:2px}
        .t-long{--tone:#16a34a}.t-short{--tone:#dc2626}.t-wait{--tone:#d97706}.t-exit{--tone:#ef4444}.t-none{--tone:#4b5563}
        .card{background:var(--bg2);border:1px solid var(--line);border-radius:10px;padding:10px;margin:6px 0}
        .vcard{border-left:4px solid var(--tone);background:linear-gradient(100deg,color-mix(in srgb,var(--tone) 22%,var(--bg2)),var(--bg2) 75%)}
        .vrow{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
        .vt{font-size:18px;font-weight:800;letter-spacing:.01em;color:#fff}
        .vm{margin-left:auto;font-size:11px;color:var(--tx2);font-variant-numeric:tabular-nums}
        .vh{font-size:12.5px;color:#d6dae1;margin-top:6px;word-break:normal}
        .vcard .sub{margin-top:4px;word-break:normal}
        .meter{position:relative;height:5px;border-radius:3px;background:rgba(255,255,255,.08);margin:8px 0 2px}
        .meter i{position:absolute;left:0;top:0;bottom:0;border-radius:3px;background:var(--tone)}
        .meter u{position:absolute;top:-3px;bottom:-3px;width:2px;margin-left:-1px;background:var(--tx2);border-radius:1px}
        .steps{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:4px;margin:8px 0 4px}
        .step{background:var(--bg2);border:1px solid var(--line);border-radius:8px;padding:4px 6px;font-size:10.5px;color:var(--tx3);min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
        .step b{display:block;font-size:11.5px;color:var(--tx2);overflow:hidden;text-overflow:ellipsis}
        .step.ok{border-color:rgba(74,222,128,.35)}.step.ok b{color:var(--tx)}.step.ok b::before{content:"✓ ";color:var(--up)}
        .step.wait{border-color:rgba(251,191,36,.55);background:rgba(251,191,36,.07)}.step.wait b{color:var(--wn)}
        .step.fail{border-color:rgba(248,113,113,.5)}.step.fail b::before{content:"✗ ";color:var(--dn)}
        .step-d{word-break:normal;margin:2px 0}
        .lvg{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px;margin:8px 0 4px}
        @container p (min-width:440px){.lvg{grid-template-columns:repeat(4,minmax(0,1fr))}}
        .lc{background:var(--bg2);border:1px solid var(--line);border-radius:8px;padding:6px 8px;min-width:0}
        .lc .k{font-size:10px;color:var(--tx2);text-transform:uppercase;letter-spacing:.05em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
        .lc .v{font-size:15px;font-weight:700;font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#fff}
        .lc .d{font-size:10.5px;color:var(--tx3);font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
        .lc.sl{border-color:rgba(248,113,113,.35)}.lc.sl .v{color:var(--dn)}
        .lc.tp{border-color:rgba(74,222,128,.3)}.lc.tp .v{color:var(--up)}
        .rail{position:relative;height:26px;margin:6px 6px 4px}
        .rail .tr{position:absolute;left:0;right:0;top:6px;height:4px;border-radius:2px;background:var(--bg3)}
        .rail .tr i{position:absolute;top:0;bottom:0}.rail .tr .rd{background:rgba(248,113,113,.55);border-radius:2px 0 0 2px}.rail .tr .gr{background:rgba(74,222,128,.5);border-radius:0 2px 2px 0}
        .rail .mk{position:absolute;top:0;transform:translateX(-50%);font-size:9.5px;color:var(--tx3);padding-top:12px;white-space:nowrap}
        .rail .mk::before{content:"";position:absolute;left:50%;top:3px;width:2px;height:10px;margin-left:-1px;background:var(--tx3);border-radius:1px}
        .rail .mk.sl::before{background:var(--dn)}.rail .mk.tp::before{background:var(--up)}.rail .mk.en::before{background:#e5e7eb}
        .rail .now{position:absolute;top:3px;width:10px;height:10px;margin-left:-5px;border-radius:50%;background:#fff;box-shadow:0 0 0 2px var(--bg),0 0 0 4px var(--ac)}
        ul{margin:8px 0;padding-left:16px}
        li{margin:2px 0}
        .pos{color:var(--up)}.neg{color:var(--dn)}.neu{color:var(--tx2)}
        table{width:100%;border-collapse:collapse;font-size:12px;margin:6px 0}
        td{padding:3px 0;border-bottom:1px solid rgba(255,255,255,.04)}td:last-child{text-align:right;font-variant-numeric:tabular-nums}
        .lv{display:flex;gap:6px;margin:6px 0}.lv div{flex:1;min-width:0;background:var(--bg3);border-radius:8px;padding:5px 7px;font-size:11.5px;color:var(--tx2)}.lv b{color:var(--tx);font-size:13px;font-variant-numeric:tabular-nums}
        .bar{height:6px;background:var(--bg3);border-radius:3px;overflow:hidden;margin:6px 0}.bar i{display:block;height:100%;background:var(--ac)}
        .btns{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
        .btns button{flex:1;min-height:30px;background:var(--bg3);color:var(--tx);border:1px solid var(--line);border-radius:8px;padding:5px 8px;cursor:pointer;font:inherit;font-size:12px}
        .btns button:hover{background:#273449}
        .btns.small button{flex:1 1 auto;min-height:26px;font-size:11px;color:var(--tx2);background:transparent}
        .btns.small button:hover{color:var(--tx);background:var(--bg3)}
        button:focus-visible,.chip:focus-visible{outline:2px solid var(--ac);outline-offset:1px}
        .chips{display:flex;gap:4px;flex-wrap:wrap;margin-top:6px}
        .chip{background:var(--bg2);color:var(--tx2);border:1px solid var(--line);border-radius:999px;padding:2px 10px;cursor:pointer;font:inherit;font-size:11px}
        .chip.on{background:#1e3a8a;color:#dbeafe;border-color:#3b82f6}
        .warn{background:rgba(217,119,6,.14);border:1px solid rgba(217,119,6,.45);color:#fde68a;border-radius:8px;padding:6px 8px;font-size:12px;margin:6px 0}
        .warn.approach{background:rgba(59,130,246,.15);border-color:rgba(59,130,246,.5);color:#dbeafe}
        .why{margin-top:12px;border-top:1px solid var(--line);padding-top:8px}
        .sec-h{font-weight:650;font-size:12px;color:var(--tx);margin-bottom:2px}
        .why-d{font-size:12px;color:var(--tx);margin:6px 0 4px;word-break:normal}
        .why-h{font-size:10.5px;font-weight:600;margin:8px 0 2px;text-transform:uppercase;letter-spacing:.05em;color:var(--tx3)}
        .why-r{display:flex;gap:6px;align-items:baseline;font-size:12px;margin:3px 0;word-break:normal}
        .why-r b{width:14px;flex:none;text-align:center}
        .why-r span{flex:1;min-width:0}
        .why-r i{font-style:normal;color:var(--tx3);font-size:11px;flex:none;font-variant-numeric:tabular-nums}
        .btns .primary{background:#2563eb;border-color:#2563eb}.btns .primary:hover{background:#1d4ed8}
        .disc{color:var(--tx3);font-size:10px;margin-top:10px;text-align:center}
        .size{background:var(--bg2);border:1px solid var(--line);border-radius:10px;padding:8px 10px;margin:8px 0;font-size:12px}
        .size .qty{font-size:17px;font-weight:750;color:#fff;font-variant-numeric:tabular-nums}
        .ghost{opacity:.55}
        .warn-t{color:var(--wn)}
        .paper{background:var(--bg2);border:1px solid var(--line);border-radius:10px;padding:8px 10px;margin:6px 0}
        .paper .pnl{font-size:18px;font-weight:750;margin:2px 0;font-variant-numeric:tabular-nums}.paper .pnl span{font-size:12px;font-weight:400}
        .bar.sltp{background:linear-gradient(90deg,#7f1d1d,#374151 33%,#14532d)}.bar.sltp i{background:#e5e7eb;width:3px}
        .btns .danger{background:#b91c1c;border-color:#b91c1c}.btns .danger:hover{background:#991b1b}
        .pat{font-size:11.5px;margin:6px 0}
        .paper.picked{border-color:#22c55e;box-shadow:0 0 0 1px #22c55e inset}
        .quick{margin-top:12px;border-top:1px solid var(--line);padding-top:8px}
        .kv{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px 12px;font-size:11.5px;margin:6px 0}
        .kv div{display:flex;justify-content:space-between;gap:6px;color:var(--tx2);min-width:0}.kv b{color:var(--tx);font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap}
        .tools{margin:12px -12px -12px;border-top:1px solid var(--line)}
        .tools iframe{display:block;width:100%;height:600px;border:0;background:var(--bg)}
        @container p (max-width:290px){.vt{font-size:16px}.lc .v{font-size:13.5px}.h .hp{font-size:14px}.step{padding:3px 4px}}
        @media (max-width:600px){.p{width:calc(100vw - 16px) !important;max-height:75vh}}
        @media (pointer:coarse){.btns button,.chip{min-height:36px}.h button{width:34px;height:34px}}
      </style>
      <div class="p">
        <div class="h"><div class="ttl"><span class="nm">Trade Signal Assistant</span><span class="st"></span></div><span class="hv"></span><span class="hp"></span><button data-a="min" title="Minimize">–</button><button data-a="close" title="Hide">×</button></div>
        <div class="rz w" data-rz="w" title="Drag to resize · double-click to reset"></div><div class="rz e" data-rz="e" title="Drag to resize · double-click to reset"></div>
        <div class="rz s" data-rz="s" title="Drag to resize · double-click to reset"></div><div class="rz sw" data-rz="sw" title="Drag to resize · double-click to reset"></div>
        <div class="rz se" data-rz="se" title="Drag to resize · double-click to reset"></div>
        <div class="b"><div class="dyn"></div><div class="tools"><iframe title="Account, trade terminal and settings"></iframe></div></div>
      </div>`;
    document.documentElement.appendChild(host);
    const panel = root.querySelector('.p');
    const body = root.querySelector('.b');

    root.addEventListener('click', (e) => {
      const a = e.target.closest('[data-a]');
      if (!a) return;
      const act = a.dataset.a;
      if (act === 'min') panel.classList.toggle('min');
      if (act === 'close') host.style.display = 'none';
      if (act === 'pick') startPicker('price');
      if (act === 'pickvol') startPicker('volume');
      if (act === 'pickbook') startPicker('bids');
      if (act === 'cancel' && picking) {
        picking.stop();
        render();
      }
      if (act === 'reset') resetData();
      if (act === 'exit') exitPaper(Number(a.dataset.id));
      if (act === 'optTake') takeOption(a.dataset.label, a);
      if (act === 'forget') forgetSite();
      if (act === 'imode' && site) {
        site.india = a.dataset.m;
        set('local', { [SITE_KEY]: site }).then(() => tickIndia(true));
      }
    });

    // Keep the whole panel on screen: its body scrolls when the content is taller than the space left.
    const fit = () => {
      // narrow window: the panel spans the width (CSS), so keep it centred unless it was dragged somewhere
      if (!host.style.left || host.style.left === 'auto') host.style.right = innerWidth <= 600 ? '8px' : '16px';
      const r = host.getBoundingClientRect();
      const free = host.style.top && host.style.top !== 'auto' ? innerHeight - r.top - 8 : innerHeight - 32;
      panel.style.maxHeight = Math.max(120, free) + 'px';
    };
    addEventListener('resize', fit);
    // Scrolling inside the panel must not zoom or scroll the chart underneath.
    body.addEventListener('wheel', (e) => e.stopPropagation(), { passive: true });

    // drag
    const header = root.querySelector('.h');
    header.addEventListener('mousedown', (e) => {
      if (e.target.closest('button')) return;
      const r = host.getBoundingClientRect();
      const dx = e.clientX - r.left, dy = e.clientY - r.top;
      panel.classList.add('resizing');   // the embedded page would swallow mouse moves passing over it
      const move = (ev) => {
        host.style.left = Math.max(0, Math.min(innerWidth - 60, ev.clientX - dx)) + 'px';
        host.style.top = Math.max(0, Math.min(innerHeight - 30, ev.clientY - dy)) + 'px';
        host.style.right = host.style.bottom = 'auto';
        fit();
      };
      const up = () => {
        panel.classList.remove('resizing');
        fit();
        removeEventListener('mousemove', move, true);
        removeEventListener('mouseup', up, true);
      };
      addEventListener('mousemove', move, true);
      addEventListener('mouseup', up, true);
      e.preventDefault();
    });

    // Account, sign-in, trade terminal, open trades, results and settings: the extension's own page, embedded so what
    // you type there (the password especially) stays out of reach of the trading site's scripts.
    const tools = root.querySelector('.tools');
    const frame = tools.querySelector('iframe');
    frame.src = chrome.runtime.getURL('popup/popup.html?embed=1');
    addEventListener('message', (e) => {
      if (e.source === frame.contentWindow && e.data && Number.isFinite(e.data.tsaPopupH)) frame.style.height = Math.min(4000, e.data.tsaPopupH) + 'px';
    });
    // resize: drag the left / right / bottom edge or a bottom corner; the size is remembered, double-click resets it
    const SIZE_KEY = 'panelSize';
    const applySize = (sz) => {
      panel.style.width = sz && sz.w ? sz.w + 'px' : '';
      panel.style.height = sz && sz.h ? sz.h + 'px' : '';
      fit();
    };
    get('local', SIZE_KEY).then(applySize);
    for (const h of root.querySelectorAll('[data-rz]')) {
      h.addEventListener('dblclick', () => { applySize(null); set('local', { [SIZE_KEY]: null }); });
      h.addEventListener('pointerdown', (e) => {
        e.preventDefault();
        e.stopPropagation();
        const dir = h.dataset.rz;
        const r0 = panel.getBoundingClientRect();
        // pin the panel by its top-left corner while resizing, so every edge moves the way it is dragged
        host.style.left = r0.left + 'px';
        host.style.top = r0.top + 'px';
        host.style.right = host.style.bottom = 'auto';
        panel.classList.add('resizing');
        h.setPointerCapture(e.pointerId);
        const minW = 260, maxW = innerWidth - 16, minH = 160;
        const move = (ev) => {
          let w = r0.width, hgt = r0.height, left = r0.left;
          if (dir.includes('e')) w = ev.clientX - r0.left;
          if (dir.includes('w')) { w = r0.right - ev.clientX; }
          if (dir.includes('s')) hgt = ev.clientY - r0.top;
          w = Math.max(minW, Math.min(maxW, w));
          hgt = Math.max(minH, Math.min(innerHeight - r0.top - 8, hgt));
          if (dir.includes('w')) left = Math.max(0, r0.right - w);
          host.style.left = left + 'px';
          panel.style.width = w + 'px';
          if (dir.includes('s')) panel.style.height = hgt + 'px';
          fit();
        };
        const up = () => {
          panel.classList.remove('resizing');
          h.removeEventListener('pointermove', move);
          h.removeEventListener('pointerup', up);
          h.removeEventListener('pointercancel', up);
          const b = panel.getBoundingClientRect();
          set('local', { [SIZE_KEY]: { w: Math.round(b.width), h: panel.style.height ? Math.round(b.height) : null } });
        };
        h.addEventListener('pointermove', move);
        h.addEventListener('pointerup', up);
        h.addEventListener('pointercancel', up);
      });
    }

    ui = { host, body: root.querySelector('.dyn'), panel, tools, nm: root.querySelector('.nm'), st: root.querySelector('.st'), hp: root.querySelector('.hp'), hv: root.querySelector('.hv') };
    render();
    fit();
  }

  function hidePanel() {
    if (ui) ui.host.style.display = 'none';
  }

  // ---------- plan building blocks ----------
  let headVerdict = null;   // { text, tone } for the header pill, so a minimized panel still shows the call
  const sgn = (x, d = 2) => (x >= 0 ? '+' : '−') + Math.abs(x).toFixed(d);
  const awayPct = (v) => (lastPrice && v != null ? `${sgn(((v - lastPrice) / lastPrice) * 100)}%` : '');
  function meterHtml(score) {
    if (score == null) return '';
    const s = Math.max(0, Math.min(100, score));
    return `<div class="meter" title="score ${score}/100 · CONSIDER ≥ ${scoreRule.consider} · TAKE ≥ ${scoreRule.take}"><i style="width:${s}%"></i><u style="left:${scoreRule.consider}%"></u><u style="left:${scoreRule.take}%"></u></div>`;
  }
  // Bias → levels → confirm → entry as four tiles; the step(s) still open are spelled out under them.
  function stepsHtml(roles) {
    if (!roles || !roles.length) return '';
    const cls = (s) => (s === 'ok' ? 'ok' : s === 'wait' ? 'wait' : s === 'fail' ? 'fail' : '');
    const tiles = roles.map((r) => `<div class="step ${cls(r.status)}" title="${esc(r.label)} ${esc(r.name)}: ${esc(r.detail)}"><b>${esc(r.name)}</b>${esc(r.label)}</div>`).join('');
    let open = roles.filter((r) => r.status === 'wait' || r.status === 'fail');
    if (!open.length) open = roles.filter((r) => r.status !== 'ok').slice(0, 1);
    const lines = open.map((r) => `<div class="sub step-d"><b class="${r.status === 'fail' ? 'neg' : r.status === 'wait' ? 'warn-t' : ''}">${esc(r.name)} ${esc(r.label)}:</b> ${esc(r.detail)}</div>`).join('');
    return `<div class="steps">${tiles}</div>${lines}`;
  }
  function targetsOf(p) {
    return p.tp1 != null && p.tp2 != null && p.tp2 !== p.tp1 ? [['TP1', p.tp1], ['TP2', p.tp2]] : [['Target', p.target ?? p.tp1]];
  }
  // Entry / stop / targets with their distance from the live price and in R.
  function levelsHtml(p) {
    const d = p.direction === 'LONG' ? 1 : -1;
    const risk = Math.abs(p.entry - p.stop);
    const rOf = (v) => (risk ? ((v - p.entry) * d) / risk : 0);
    const cell = (k, v, cls, sub) => `<div class="lc ${cls}"><div class="k">${k}</div><div class="v">${fmt(v)}</div><div class="d">${sub || '&nbsp;'}</div></div>`;
    const tps = targetsOf(p);
    const cells = [
      cell(`Entry · ${d > 0 ? 'buy' : 'sell'}`, p.entry, 'en', awayPct(p.entry) && `${awayPct(p.entry)} from now`),
      cell('Stop-loss', p.stop, 'sl', `−1R${awayPct(p.stop) ? ' · ' + awayPct(p.stop) : ''}`),
      ...tps.map(([k, v]) => cell(k, v, 'tp', v != null ? `${sgn(rOf(v), 1)}R${awayPct(v) ? ' · ' + awayPct(v) : ''}` : '')),
    ];
    if (tps.length === 1) cells.push(`<div class="lc"><div class="k">Reward : risk</div><div class="v">${p.rr != null ? p.rr.toFixed(2) : '–'}</div><div class="d">confluence ${p.score ?? '–'}/100</div></div>`);
    return `<div class="lvg">${cells.join('')}</div>${railHtml(p)}`;
  }
  // Where price sits between the stop and the targets, measured in R from the entry (same layout long or short).
  function railHtml(p) {
    if (!p || !p.direction || p.entry == null || p.stop == null) return '';
    const d = p.direction === 'LONG' ? 1 : -1;
    const risk = Math.abs(p.entry - p.stop);
    if (!risk) return '';
    const rOf = (v) => ((v - p.entry) * d) / risk;
    const marks = [['SL', -1, 'sl'], ['Entry', 0, 'en'], ...targetsOf(p).filter(([, v]) => v != null).map(([k, v]) => [k === 'Target' ? 'TP' : k, rOf(v), 'tp'])];
    const pr = lastPrice != null ? rOf(lastPrice) : null;
    const top = Math.max(...marks.map((m) => m[1]));
    const lo = Math.min(-1, pr ?? 0) - 0.15, hi = Math.max(top, pr ?? 0) + 0.15;
    const x = (r) => (((r - lo) / (hi - lo)) * 100).toFixed(2);
    return `<div class="rail rl" title="Price between the stop and the targets, in R from the entry">
      <div class="tr"><i class="rd" style="left:${x(-1)}%;width:${x(0) - x(-1)}%"></i><i class="gr" style="left:${x(0)}%;width:${x(top) - x(0)}%"></i></div>
      ${marks.map(([k, r, c]) => `<span class="mk ${c}" style="left:${x(r)}%">${k}</span>`).join('')}
      ${pr != null ? `<span class="now" style="left:${x(pr)}%" title="now ${fmt(lastPrice)} (${sgn(pr)}R)"></span>` : ''}</div>`;
  }

  function planHtml() {
    const extras = `<div class="sub">Volume: ${site.volSelector ? (lastVol != null ? fmt(lastVol) : 'not readable') : 'not connected'} ·
      Order book: ${site.bidsSelector ? (lastBook && lastBook.levels ? `${lastBook.levels} levels, imbalance ${(Math.round(lastBook.imbalance * 100) || 0) > 0 ? '+' : ''}${Math.round(lastBook.imbalance * 100) || 0}%` : 'not readable') : 'not connected'}</div>`;
    const p = lastPlan;
    headVerdict = null;
    if (!p) return (backend.ok ? '<div class="sub">Trade plan: waiting for the next candle…</div>' : authNeeded
      ? '<div class="warn">The backend needs a sign-in: sign in further down this panel to get the trade plan and its reasons.</div>'
      : '<div class="warn">Start the backend for the trade plan (entry, stop, target, size) and its reasons.</div>') + extras;
    const lock = p.lock || {};
    const live = p.verdict === 'TAKE' || p.verdict === 'CONSIDER';
    const forming = lock.status === 'confirming';
    const exitNow = lock.status === 'exit' || lock.status === 'invalidated';
    const tone = exitNow ? 't-exit' : live || lock.status === 'active' ? (p.direction === 'LONG' ? 't-long' : 't-short') : forming ? 't-wait' : 't-none';
    const tf = p.planSec ? (p.planSec >= 3600 ? p.planSec / 3600 + 'h' : p.planSec / 60 + 'm') : '';
    const title = exitNow ? `EXIT ${lock.direction || ''} NOW` : forming ? `FORMING ${lock.have}/${lock.need} · ${p.direction}` : `${p.verdict}${p.direction && live ? ' · ' + p.direction : ''}`;
    const status = lock.status === 'active'
      ? `<div class="sub pos">Locked setup · ${lock.candles} of ${lock.maxAge} candles · now ${lock.progressR >= 0 ? '+' : ''}${(lock.progressR || 0).toFixed(2)}R${lock.tp1Hit ? ` · <b>TP1 taken: half off, stop at breakeven ${fmt(p.entry)}</b>` : ''}</div>`
      : lock.status === 'new' ? '<div class="sub pos">New setup, confirmed on candle close</div>'
      : lock.status === 'stopped-valid' ? `<div class="sub warn-t" style="word-break:normal"><b>Stopped, but still valid.</b> ${esc(lock.reason || '')}</div>`
      : lock.status === 'hunted' ? `<div class="sub warn-t" style="word-break:normal">${esc(lock.reason || '')}</div>`
      : ['stopped', 'target', 'closed', 'invalidated', 'expired', 'exit'].includes(lock.status) ? `<div class="sub ${exitNow ? 'neg' : ''}">${exitNow ? 'Get out: ' : 'Last setup ended: '}${esc(lock.reason || lock.status)}</div>` : '';
    const ladder = stepsHtml(p.roles);
    const xr = p.exitRules;
    const exits = xr && p.direction && (live || lock.status === 'active')
      ? `<div class="sub" style="word-break:normal">1m exits: ${xr.invalidation != null ? `close ${p.direction === 'LONG' ? 'below' : 'above'} <b>${fmt(xr.invalidation)}</b> · ` : ''}crash candle ≥ ${fmt(2.5 * xr.atrEntry)} against · opposite 5m CHoCH</div>` : '';
    // Entry / stop / target and the lot size are shown whenever the engine has levels; when it hasn't confirmed the
    // trade (WAIT / NO TRADE) they are marked as "if it confirms", so a preview is never mistaken for a signal.
    const showLv = !!(p.direction && p.entry != null && p.stop != null);
    const preview = showLv && !live && !forming;
    const poi = p.poi;
    const lv = showLv
      ? `${preview ? `<div class="sub warn-t" style="margin-top:6px">Not a trade yet (${esc(p.verdict || 'WAIT')}): the levels below apply only if the setup confirms.</div>` : ''}
         <div class="${forming || preview ? 'ghost' : ''}">${levelsHtml(p)}</div>
         ${p.limitEntry != null ? `<div class="sub">Limit-order idea: ${fmt(p.limitEntry)}</div>` : ''}
         ${p.intraday && p.intraday.todayLimit != null ? `<div class="sub ${p.intraday.beyondToday ? 'warn-t' : ''}">Intraday: exit by ${esc(p.intraday.exitAt)} · today's realistic limit ≈ <b>${fmt(p.intraday.todayLimit)}</b>${p.intraday.beyondToday === 'tp1' ? ` · TP1 is beyond it: TP1 ${fmt(p.tp1)} / TP2 ${fmt(p.tp2)} need an overnight hold (your call, gap risk)` : p.intraday.beyondToday === 'tp2' ? ` · TP2 ${fmt(p.tp2)} is beyond it (overnight only)` : ''}</div>` : ''}`
      : poi && poi.lo != null
        ? `<div class="size">Watching <b>${esc(poi.kind)}</b> ${fmt(poi.lo)} – ${fmt(poi.hi)}${p.direction ? ` for a <b>${p.direction === 'LONG' ? 'buy' : 'sell'}</b>` : ''}. Entry, stop-loss and lot size appear when price gets there.</div>`
        : p.stage === 'data'
          ? `<div class="size">No entry, stop-loss or lot size yet: the engine first needs about 5 days of candles on this market (30 closed 4H candles), and it only has what this page has sent so far.${histHtml()}</div>`
          : `<div class="size">No entry, stop-loss or lot size yet: the engine has no setup with levels right now${
            (p.checks || []).length || (p.blockers || []).length || (p.roles || []).length ? ' (reasons below)' : ''}.</div>`;
    const head = p.engine === 'topdown' ? 'Trade plan · top-down SMC/ICT' : `Trade plan${tf ? ` · ${tf} closed candles` : ''}`;
    const scored = !(p.verdict === 'WAIT' || (p.stage && p.stage !== 'ready'));
    const meta = [showLv && p.rr != null ? `R:R ${p.rr.toFixed(2)}` : '', scored && p.score != null ? `score ${p.score}` : ''].filter(Boolean).join(' · ');
    headVerdict = { text: exitNow ? 'EXIT' : forming ? 'FORMING' : live ? `${p.verdict === 'TAKE' ? 'TAKE' : 'CONSIDER'} ${p.direction === 'LONG' ? '▲' : '▼'}` : lock.status === 'active' ? `IN ${p.direction === 'LONG' ? '▲' : '▼'}` : p.verdict || '', tone };
    return `<div class="sec">${head}</div>
      <div class="card vcard ${tone}">
        <div class="vrow"><span class="vt">${esc(title)}</span><span class="vm">${meta}</span></div>
        ${scored ? meterHtml(p.score) : ''}${status}
        ${p.headline ? `<div class="vh">${esc(p.headline)}</div>` : ''}
      </div>
      ${ladder}${patHtml(p)}${lv}${exits}${showLv ? sizeHtml() : ''}
      ${whyHtml(p)}
      <div class="sub" style="margin-top:8px">Took a trade? Enter it in the <b>Trade terminal</b> further down this panel to track it with live P&amp;L.</div>
      ${lastRejected ? `<div class="sub warn-t">Ignored ${lastRejected} bad price reading(s) from the page.</div>` : ''}${extras}`;
  }

  // ---------- automatic history load (so the engine doesn't have to wait days for the page to send candles) ----------
  function histHtml() {
    const h = lastHist;
    if (!h) return '<br><span class="sub">Past candles will be loaded automatically.</span>';
    if (h.status === 'loading') return '<br><span class="sub">Loading past candles for this market automatically…</span>';
    if (h.status === 'done') return `<br><span class="sub pos">History loaded from ${esc(h.source)} (${esc(h.symbol)}): ${h.added} candles${
      h.shift ? ` · shifted ${h.shift > 0 ? '+' : ''}${fmt(h.shift)} to match this page's price` : ''}. The plan appears with the next candle.</span>`;
    return `<br><span class="warn-t">Couldn't load past candles automatically: ${esc(h.error || 'unknown error')}. Until it has enough, the engine waits for this page to collect them live (about 5 days).</span>`;
  }

  // ---------- "Why this call": the exact checks, blockers and rule that produced the verdict on screen ----------
  function whyHtml(p) {
    const checks = p.checks || [];
    const blockers = p.blockers || [];
    if (!checks.length && !blockers.length && !(p.roles || []).length) return '';
    const pass = checks.filter((c) => c.ok === true).sort((a, b) => b.weight - a.weight);
    const fail = checks.filter((c) => c.ok === false).sort((a, b) => b.weight - a.weight);
    const na = checks.filter((c) => c.ok === null || c.ok === undefined);
    const got = pass.reduce((s, c) => s + c.weight, 0);
    const avail = got + fail.reduce((s, c) => s + c.weight, 0);
    const v = p.verdict;
    const side = p.direction ? ' ' + p.direction : '';
    const lock = p.lock || {};
    const waitRole = (p.roles || []).find((r) => r.status === 'wait' || r.status === 'fail');
    // The engine scores a setup only once all four steps are done; before that, show progress instead of "0/100".
    const scored = !(v === 'WAIT' || (p.stage && p.stage !== 'ready'));
    const pct = avail ? Math.round((100 * got) / avail) : 0;

    // the decision itself, in one line, from the same rule the engine applies
    let decide;
    if (lock.status === 'confirming') decide = `Forming: the setup has to hold on the next candle close before it counts (${lock.have}/${lock.need}).`;
    else if (v === 'WAIT') decide = waitRole ? `WAIT: the ${esc(waitRole.label)} ${esc(waitRole.name.toLowerCase())} step isn't done yet: ${esc(waitRole.detail)}.` : 'WAIT: the setup is not complete yet.';
    else if (blockers.length) decide = `NO TRADE because ${blockers.length === 1 ? 'of a hard rule' : blockers.length + ' hard rules'} (a blocker overrides any score):`;
    else if (v === 'TAKE') decide = `TAKE${side}: score ${p.score} ≥ ${scoreRule.take} and no blockers.`;
    else if (v === 'CONSIDER') decide = `CONSIDER${side} (half size): score ${p.score} is between ${scoreRule.consider} and ${scoreRule.take}` +
      (p.rawVerdict === 'TAKE' ? ', or it scored TAKE but was downgraded (see below).' : '.');
    else if (v === 'NO TRADE' && p.stage === 'bias') decide = 'NO TRADE: the higher-timeframe bias is neutral, so there is no side to trade.';
    else decide = `NO TRADE: score ${p.score} is below ${scoreRule.consider}.`;
    const adjusted = p.rawVerdict && p.rawVerdict !== v && !['WAIT'].includes(v) && lock.status !== 'confirming'
      ? `<div class="sub warn-t">The engine scored it ${esc(p.rawVerdict)}; risk / track-record rules changed it to ${esc(v)}.</div>` : '';

    const row = (c, mark, cls, pts) => `<div class="why-r"><b class="${cls}">${mark}</b><span>${esc(c.label)}<span class="sub"> · ${esc(c.detail || '')}</span></span><i>${pts}</i></div>`;
    const ts = p.whyAt ? new Date(p.whyAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
    const asOf = lock.status === 'active' && p.whyAt
      ? `<div class="sub">These are the reasons from when the setup confirmed (${ts} candle). The latest candle alone reads ${esc((p.fresh && p.fresh.verdict) || '–')}${p.fresh && p.fresh.direction ? ' ' + esc(p.fresh.direction) : ''}; the locked call stands until its stop, target or an exit rule.</div>` : '';
    const warns = (p.warnings || []).slice(0, 4);
    return `<div class="why"><div class="sec-h">Why ${esc(v || '')}${esc(side)}: ${pass.length} for · ${fail.length} against${checks.length ? (scored ? ` · score ${p.score}/100` : ` · ${pct}% so far`) : ''}</div>
      <div class="why-d">${decide}</div>
      ${blockers.map((b) => `<div class="why-r"><b class="neg">⛔</b><span>${esc(b)}</span><i></i></div>`).join('')}
      ${adjusted}${asOf}
      ${pass.length ? `<div class="why-h pos">For the trade (${got} pts)</div>${pass.map((c) => row(c, '✓', 'pos', '+' + c.weight)).join('')}` : ''}
      ${fail.length ? `<div class="why-h neg">Against / missing (${avail - got} pts not earned)</div>${fail.map((c) => row(c, '✗', 'neg', '0/' + c.weight)).join('')}` : ''}
      ${na.length ? `<div class="why-h">Not counted (no data)</div>${na.map((c) => row(c, '–', '', '')).join('')}` : ''}
      ${warns.length ? `<div class="why-h warn-t">Warnings</div>${warns.map((w) => `<div class="why-r"><b class="warn-t">⚠</b><span>${esc(w)}</span><i></i></div>`).join('')}` : ''}
      <div class="sub" style="margin-top:4px">${scored ? '' : `Not scored yet: the score is set when all four steps are done. So far ${got}/${avail} pts (${pct}%). `}Score = points of passed checks ÷ points of checks that could be judged${scored ? ` (${got}/${avail || 0})` : ''}. TAKE ≥ ${scoreRule.take}, CONSIDER ≥ ${scoreRule.consider}; any ⛔ blocker means NO TRADE. Weights adapt from graded live and paper trades.</div>
    </div>`;
  }

  function patHtml(p) {
    const ps = (p.patterns || []).slice(0, 4);
    if (!ps.length) return '';
    return `<div class="pat">Chart: ${ps.map((x) => `<b class="${x.dir === 'bull' ? 'pos' : x.dir === 'bear' ? 'neg' : ''}">${esc(x.name)}</b> ${esc(x.tf)} ${x.status === 'confirmed' ? '✓' : '(forming)'}`).join(' · ')}</div>`;
  }

  function sizeHtml() {
    const s = lastSize;
    if (!s) return '';
    if (!s.ok) return `<div class="size"><b>Position size</b><br><span class="neg">${esc(s.error || 'not available')}</span>${
      /balance/i.test(s.error || '') ? '<br><span class="sub">Enter your account amount in <b>Your account</b> further down this panel.</span>' : ''}</div>`;
    const blockers = (s.blockers || []).map((b) => `<div class="neg">■ ${esc(b)}</div>`).join('');
    const notes = (s.notes || []).map((n) => `<div class="sub" style="word-break:normal">▲ ${esc(n)}</div>`).join('');
    const hint = !s.contract && s.lotSize === 1 ? '<div class="sub" style="word-break:normal">Units = 1 per price point. Set lot size / point value in the dashboard Setup for broker lots.</div>' : '';
    const fit = s.maxStopAtMinSize != null && s.stopDistance != null
      ? (s.stopDistance > s.maxStopAtMinSize
        ? `<div class="neg">Your account can afford a stop of at most ${fmt(s.maxStopAtMinSize)} at the smallest size; this setup needs ${fmt(s.stopDistance)}. Skip it.</div>`
        : `<div class="sub">Fits your account: stop ${fmt(s.stopDistance)} (max ${fmt(s.maxStopAtMinSize)} at the smallest size) · min R:R 1:${s.minRR}</div>`)
      : '';
    return `<div class="size"><b>How much to trade</b>${s.preview ? ' <span class="sub">(if it confirms)</span>' : ''} ${s.allowed ? '' : '<span class="neg">(blocked)</span>'}<br>${fit}
      <span class="qty">${fmtQty(s)}</span><br>
      <span class="sub">risk ${s.riskAmount != null ? s.riskAmount.toFixed(2) : '–'} ${esc(s.currency || '')} (${s.riskPctUsed != null ? s.riskPctUsed.toFixed(2) : '–'}% of account)</span>
      ${blockers}${notes}${hint}${recordHtml()}${filterHtml(lastFilter)}</div>`;
  }
  // The filter model's view of this setup. Information only: the rules make the call, you decide.
  function filterHtml(x) {
    if (!x) return '';
    const sg = (v) => (v == null ? '–' : (v >= 0 ? '+' : '') + v.toFixed(2) + 'R');
    if (x.p == null) return `<div class="sub" style="word-break:normal">Filter model: learning (${x.trained} of ${x.minTrain} closed shadow trades).</div>`;
    const pct = Math.round(x.p * 100), base = x.baseWinPct != null ? Math.round(x.baseWinPct) : null;
    const tone = base == null ? '' : pct >= base ? 'pos' : 'warn-t';
    const rec = x.scored < x.minEval ? `record: ${x.scored} of ${x.minEval} scored trades so far`
      : x.helps ? `<span class="pos">its picks ${sg(x.keepsAvgR)} vs rules ${sg(x.rulesAvgR)} per trade</span>`
      : `<span class="warn-t">not beating the rules yet (${sg(x.keepsAvgR)} vs ${sg(x.rulesAvgR)}): ignore it</span>`;
    return `<div class="sub" style="word-break:normal">Filter model: <b class="${tone}">${pct}% win chance</b>${base != null ? ` (average setup ${base}%)` : ''} · ${rec} · info only</div>`;
  }
  function recordHtml() {
    const x = lastRecord;
    if (!x || !x.trades) return '';
    return `<div class="sub" style="word-break:normal">Your record on <b>${esc(x.setup)}</b>: ${x.trades} trade${x.trades === 1 ? '' : 's'} · ${Math.round(x.winRatePct)}% wins · ${x.avgR >= 0 ? '+' : ''}${x.avgR.toFixed(2)}R avg${x.trades < 10 ? ' (too few to judge yet)' : ''}</div>`;
  }

  let statusMsg = '';
  function setStatus(msg) {
    if (msg !== statusMsg) {
      statusMsg = msg;
      render();
    }
  }

  // ---------- "price is approaching your level" alert ----------
  // While the plan waits for price to reach its 15m level (stage "levels"), alert once when price comes within
  // half an ATR of the zone, and once more when it trades into it. Re-arms after price moves 1 ATR away.
  function chime(high) {
    try {
      const ac = new (window.AudioContext || window.webkitAudioContext)();
      [0, 0.18].forEach((dt, i) => {
        const o = ac.createOscillator(), g = ac.createGain();
        o.frequency.value = (high ? 880 : 660) * (i ? 1.25 : 1);
        g.gain.setValueAtTime(0.0001, ac.currentTime + dt);
        g.gain.exponentialRampToValueAtTime(0.15, ac.currentTime + dt + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, ac.currentTime + dt + 0.16);
        o.connect(g).connect(ac.destination);
        o.start(ac.currentTime + dt);
        o.stop(ac.currentTime + dt + 0.18);
      });
      setTimeout(() => ac.close(), 800);
    } catch {}
  }
  function checkApproach() {
    if (indiaSym) return;
    const p = lastPlan, z = p && p.poi;
    if (!z || lastPrice == null || !z.atr) return;
    const k = `${z.kind}|${z.lo}|${z.hi}`;
    if (p.stage !== 'levels' || z.status !== 'next') {
      if (approach.k === k && approach.msg && Date.now() - approach.t > 120000) { approach.msg = ''; render(); }
      return;
    }
    const long = z.dir === 'bull';
    const gap = long ? lastPrice - z.hi : z.lo - lastPrice; // > 0: price still outside the zone
    const state = gap <= 0 ? 'in' : gap <= APPROACH_ATR * z.atr ? 'near' : null;
    if (!state) {
      if (approach.k === k && gap > REARM_ATR * z.atr) approach = { k: null, s: null, msg: '', t: 0 };
      return;
    }
    if (approach.k === k && (approach.s === state || approach.s === 'in')) return;
    const what = `${z.tfLabel || ''} ${z.kind} ${fmt(z.lo)}–${fmt(z.hi)}`.trim();
    const side = long ? 'LONG' : 'SHORT';
    const msg = state === 'in'
      ? `Price is IN the ${what}. Now wait for the ${side} confirmation break; don't enter on the touch.`
      : `Price is approaching the ${what} (${fmt(Math.abs(gap))} away). Get ready: the plan looks for a ${side} reaction there.`;
    approach = { k, s: state, msg, t: Date.now() };
    if (settings.notify) {
      chime(state === 'in');
      chrome.runtime.sendMessage({ type: 'notify', action: state === 'in' ? `At your level: ${side} setup` : `Approaching your level (${side})`,
        site: site ? site.label || HOST : HOST, price: fmt(lastPrice), reason: msg }).catch(() => {});
    }
    render();
  }
  function approachHtml() {
    if (!approach.msg) return '';
    return `<div class="warn approach">${approach.s === 'in' ? '◎' : '⟶'} ${esc(approach.msg)}</div>`;
  }

  // ---------- India mode (index options) ----------
  const INDIA_RX = [
    ['BANKNIFTY', /\bBANK\s?NIFTY\b|\bNIFTY\s?BANK\b|CNXBANK/],
    ['FINNIFTY', /\bFIN\s?NIFTY\b|\bNIFTY\s?FIN/],
    ['MIDCPNIFTY', /\bMIDCP\s?NIFTY\b|\bNIFTY\s?MID\s?SELECT\b/],
    ['BANKEX', /\bBANKEX\b/],
    ['SENSEX', /\bSENSEX\b/],
    ['NIFTY', /\bNIFTY(\s?50)?\b|\^NSEI\b|CNXNIFTY/],
  ];
  function detectGuess() { return 'NIFTY'; }
  function detectIndia() {
    const mode = (site && site.india) || 'auto';
    if (mode === 'off' || !site) return null;
    if (mode !== 'auto') return mode;
    let url = location.href;
    try { url = decodeURIComponent(url); } catch {}
    const text = [site.label, document.title, url].join(' ').toUpperCase().replace(/[_:%]/g, ' ');
    for (const [sym, rx] of INDIA_RX) if (rx.test(text)) return sym;
    return null;
  }
  async function tickIndia(force) {
    const sym = detectIndia();
    if (sym !== indiaSym) {
      indiaSym = sym;
      lastOpt = null;
      optErr = '';
      optAt = 0;
      optKey = undefined;
      optEndKey = undefined;
      render();
    }
    if (!sym || optBusy || backend.ok === false && !force || (!force && Date.now() - optAt < INDIA_MS) || document.hidden) return;
    optBusy = true;
    try {
      const r = await api('GET', `/api/options/${encodeURIComponent(sym)}`);
      if (sym !== indiaSym) return;
      if (r && r.ok && r.body) {
        lastOpt = r.body;
        optErr = '';
        indiaAlert(r.body);
      } else optErr = (r && r.body && r.body.detail) || (r && r.error) || 'backend unavailable';
    } catch (e) {
      optErr = String(e);
    } finally {
      optBusy = false;
      optAt = Date.now();
      render();
    }
  }
  function indiaAlert(a) {
    const m = a.menu || {};
    const lk = (a.indexBias && a.indexBias.lock) || {};
    const endKey = ['stopped-valid', 'stopped', 'target', 'closed', 'invalidated', 'exit', 'expired'].includes(lk.status) ? `E|${lk.status}|${lk.direction}` : null;
    if (endKey && optEndKey !== undefined && endKey !== optEndKey && settings.notify) {
      chime(['exit', 'invalidated'].includes(lk.status));
      chrome.runtime.sendMessage({ type: 'notify', action: ['exit', 'invalidated'].includes(lk.status) ? `${a.symbol}: EXIT ${lk.direction} NOW`
        : lk.status === 'stopped-valid' ? `${a.symbol}: stopped, setup still valid` : `${a.symbol}: setup ended (${lk.status})`,
        site: site ? site.label || HOST : HOST, price: fmt(a.spot), reason: lk.reason || '' }).catch(() => {});
    }
    optEndKey = endKey;
    const key = a.verdict === 'TRADE' ? `T|${(m.pick || {}).label}` : a.verdict === 'SELL (walled)' ? `S|${a.flow && a.flow.walled && a.flow.walled.support}|${a.flow && a.flow.walled && a.flow.walled.resistance}` : null;
    if (key && optKey !== undefined && key !== optKey && settings.notify) {
      chime(true);
      chrome.runtime.sendMessage({ type: 'notify', action: a.verdict === 'TRADE' ? `${a.symbol}: BUY ${(m.pick || {}).label || ''}` : `${a.symbol}: walled, sell side`,
        site: site ? site.label || HOST : HOST, price: fmt(a.spot), reason: a.headline }).catch(() => {});
    }
    optKey = key;
  }
  // The page may show the index or its futures (TradingView NIFTY1!): futures trade at a premium (the basis), so the
  // index levels are shifted onto the page's scale when the page price is closer to the futures.
  function indiaShift() {
    const b = lastOpt && lastOpt.indexBias;
    if (!b || lastPrice == null || !b.day || !b.day.basis) return 0;
    return Math.abs(lastPrice - (b.spot + b.day.basis)) < Math.abs(lastPrice - b.spot) ? b.day.basis : 0;
  }
  function indiaHtml() {
    const modes = ['auto', 'NIFTY', 'BANKNIFTY', 'off'];
    const cur = (site && site.india) || 'auto';
    const chips = `<div class="chips">${modes.map((m) => `<button class="chip${m === cur ? ' on' : ''}" data-a="imode" data-m="${m}">${m === 'auto' ? 'Auto-detect' : m === 'off' ? 'Off' : m}</button>`).join('')}</div>`;
    const a = lastOpt;
    if (!a) return `<div class="sub" style="margin-top:4px">India options · ${esc(indiaSym)}</div>${chips}
      <div class="${optErr ? 'warn' : 'sub'}">${optErr ? esc(optErr) : 'Loading the index read and option chain…'}</div>`;
    const b = a.indexBias || {}, m = a.menu || { buy: [], sell: [], notes: [] }, f = a.flow || {};
    const pick = m.pick || {};
    const long = b.plan && b.plan.direction === 'LONG';
    const tone = a.verdict === 'TRADE' || a.verdict === 'HOLD' ? (long ? 't-long' : 't-short') : a.verdict === 'SELL (walled)' || a.verdict === 'WAIT' ? 't-wait' : 't-none';
    headVerdict = { text: `${a.symbol} ${a.verdict}${(a.verdict === 'TRADE' || a.verdict === 'HOLD') && b.plan ? (long ? ' ▲' : ' ▼') : ''}`, tone };
    const lk = b.lock || {}, es = b.entrySetup || {}, rg = es.range;
    const kindTxt = { sweep: 'range sweep', breakout: 'breakout retest', market: 'market entry' };
    const lockHtml = ['new', 'active'].includes(lk.status)
      ? `<div class="sub pos" style="word-break:normal"><b>Locked ${esc(lk.direction)}</b> (${esc(kindTxt[lk.kind] || lk.kind || '')}) · ${lk.minutes || 0} min · now ${(lk.progressR || 0) >= 0 ? '+' : ''}${(lk.progressR || 0).toFixed(2)}R${lk.tp1Hit ? ' · T1 hit, stop at breakeven' : ''}${lk.pick ? ` · strike ${esc(lk.pick)}` : ''}</div>
         ${b.fresh ? `<div class="sub">Latest read alone: ${esc(b.fresh.bias)} ${b.fresh.score > 0 ? '+' : ''}${b.fresh.score}${b.fresh.plan ? ` (${esc(b.fresh.plan.direction)} from ${idx(b.fresh.plan.entry)})` : ''}: not a reason to exit; your stop is.</div>` : ''}`
      : lk.status === 'stopped-valid' ? `<div class="sub warn-t" style="word-break:normal"><b>Stopped, but still valid.</b> ${esc(lk.reason || '')}</div>`
      : lk.status === 'hunted' ? `<div class="sub warn-t" style="word-break:normal">${esc(lk.reason || '')}</div>`
      : lk.status ? `<div class="sub ${['exit', 'invalidated'].includes(lk.status) ? 'neg' : ''}" style="word-break:normal">${['exit', 'invalidated'].includes(lk.status) ? 'Get out: ' : 'Last setup ended: '}${esc(lk.reason || lk.status)}</div>` : '';
    const setupHtml = rg || (es.stage && es.stage !== 'trend')
      ? `<div class="sub" style="word-break:normal">${rg ? `Range <b>${idx(rg.lo)}–${idx(rg.hi)}</b> (${rg.candles * 5} min, ${esc(rg.state)}) · ` : ''}entry style: <b>${b.entryStyle === 'range' ? 'range (sweep / retest)' : 'market'}</b>${es.note && !(a.headline || '').includes(es.note) ? ` · ${esc(es.note)}` : ''}</div>` : '';
    const sh = indiaShift();
    const idx = (x) => (x == null ? '–' : fmt(x + sh));
    const card = (c) => `<div class="paper${pick.label === c.label ? ' picked' : ''}">
        <div><b>BUY ${esc(a.symbol)} ${esc(c.label)}</b> <span class="sub">${c.tag}${pick.label === c.label ? ' · suggested' : ''} · Δ ${c.delta.toFixed(2)}</span></div>
        <div class="lv"><div>Buy at<br><b>₹${fmt(c.entryZone[0])}–${fmt(c.entryZone[1])}</b></div><div>Stop<br><b class="neg">₹${fmt(c.stop)}</b></div>
          <div>T1 / T2<br><b class="pos">₹${fmt(c.tp1)} / ${fmt(c.tp2)}</b></div></div>
        <div class="sub">when ${esc(a.symbol)} is at ${idx(c.indexEntry)} · SL if back ${long ? 'below' : 'above'} ${idx(c.indexStop)} (${esc(c.stopAt || '')}) ·
          T1 ${esc(c.tp1At || '')} · ${c.rr1.toFixed(2)}R / ${c.rr2.toFixed(2)}R · ${c.lots ?? '–'} lot(s) · ₹${fmt(c.riskPerLot)} risk/lot · θ ₹${fmt(-c.thetaPerHourLot)}/lot/hr</div>
        ${c.liquid ? '' : `<div class="sub warn-t">▲ ${esc(c.illiquid)}</div>`}
        <div class="btns"><button class="primary" data-a="optTake" data-label="${esc(c.label)}">I took this: ${c.lots || 1} lot(s) at ₹${fmt(c.ask || c.ltp)}</button></div></div>`;
    const spread = (x) => `<div class="paper"><div><b>${esc(x.label)}</b> <span class="sub">${esc(x.name)}</span></div>
        <div class="sub">credit ₹${fmt(x.creditPerLot)}/lot · max loss ₹${fmt(x.maxLossPerLot)}/lot · exit if ${esc(a.symbol)} closes 5m beyond ${idx(x.stopIndex)} ·
          decay by 15:15 ≈ ₹${fmt(x.decayByExitPerLot)}/lot · ${x.lots ?? '–'} lot(s)</div>
        ${x.warning ? `<div class="sub warn-t">▲ ${esc(x.warning)}</div>` : ''}</div>`;
    const votes = (b.checks || []).map((c) => `<div class="why-r"><b class="${c.vote === 1 ? 'pos' : c.vote === -1 ? 'neg' : ''}">${c.vote === 1 ? '▲' : c.vote === -1 ? '▼' : c.vote === 0 ? '•' : '–'}</b>
        <span>${esc(c.label)}: ${esc(c.detail)}</span><i>w${c.weight}</i></div>`).join('');
    const optChecks = (a.checks || []).map((c) => `<div class="why-r"><b class="${c.ok === true ? 'pos' : c.ok === false ? 'neg' : ''}">${c.ok === true ? '✓' : c.ok === false ? '✗' : '–'}</b>
        <span>${esc(c.label)}${c.hard ? ' (must pass)' : ''}: ${esc(c.detail)}</span></div>`).join('');
    const pro = (b.checks || []).filter((c) => c.vote && Math.sign(c.vote) === Math.sign(b.score || 0)).length;
    const con = (b.checks || []).filter((c) => c.vote && Math.sign(c.vote) !== Math.sign(b.score || 0)).length;
    const keyLv = (b.levels || []).filter((l) => ['PDH', 'PDL', 'CPR top', 'CPR bottom', 'OR high', 'OR low', 'Futures VWAP', 'Call wall', 'Put wall'].includes(l.name))
      .map((l) => `<span class="${l.price > b.spot ? 'neg' : 'pos'}">${esc(l.name)} ${idx(l.price)}</span>`).join(' · ');
    const pageNote = lastPrice != null && b.spot && Math.abs(lastPrice - b.spot) / b.spot > 0.004 && !sh
      ? `<div class="sub warn-t">The page shows ${fmt(lastPrice)} but ${esc(a.symbol)} is at ${fmt(b.spot)}: is this chart ${esc(a.symbol)}? Pick another index above if not.</div>` : '';
    return `<div class="sec">India options · ${esc(a.symbol)}</div>
      <div class="sub">Expiry ${esc(a.expiry.date)} (${a.expiry.dte.toFixed(1)}d${a.expiry.weekly ? ', weekly' : ', monthly'}) · lot ${a.lotSize}${sh ? ` · page = futures (+${fmt(sh)})` : ''}</div>
      ${chips}
      <div class="card vcard ${tone}">
        <div class="vrow"><span class="vt">${esc(a.verdict)}${m.preview ? ' · preview' : ''}</span><span class="vm">bias ${esc(b.bias || '–')} ${b.score > 0 ? '+' : ''}${b.score ?? ''}</span></div>
        ${a.headline ? `<div class="vh">${esc(a.headline)}</div>` : ''}
        ${lockHtml}
      </div>
      ${setupHtml}${filterHtml(a.filter)}
      ${(b.gates || []).filter((g) => !(a.headline || '').includes(g)).map((g) => `<div class="sub warn-t">▲ ${esc(g)}</div>`).join('')}
      <div class="sub">Index bias <b class="${b.bias === 'BULLISH' ? 'pos' : b.bias === 'BEARISH' ? 'neg' : ''}">${esc(b.bias || '–')} ${b.score > 0 ? '+' : ''}${b.score ?? ''}</b> ·
        OI flow ${esc(f.ok && !f.warming ? f.bias : 'warming up')}${f.walled && f.walled.walled ? ` · <b class="warn-t">WALLED ${fmt(f.walled.support + sh)}–${fmt(f.walled.resistance + sh)}</b>` : ''}</div>
      ${pageNote}
      ${m.buy.length ? m.buy.map(card).join('') : ''}
      ${m.sell.length ? `<div class="sub" style="margin-top:4px">Selling (hedged, defined risk)</div>${m.sell.map(spread).join('')}` : ''}
      ${(m.notes || []).map((n) => `<div class="sub">${esc(n)}</div>`).join('')}
      <div class="why"><div class="sec-h">Why ${esc(b.bias || '')}: ${pro} for · ${con} against · ${b.coverage ?? 0}% of checks have data</div>
        ${votes}<div class="sub" style="margin-top:4px">Option checklist</div>${optChecks}
        <div class="sub">Score = weighted votes (▲ +1, ▼ −1) over the checks with data; ±${(b.rule && b.rule.biasAt) || 30} calls a direction.
          No new trades after ${(b.rule && b.rule.noNewAfter) || '14:45'}, exit by ${(b.rule && b.rule.exitBy) || '15:15'}.</div></div>
      <div class="sub" style="word-break:normal">Levels: ${keyLv}</div>
      <div class="sub">Updated ${new Date(optAt || Date.now()).toLocaleTimeString()} · refreshes every 30 s${optErr ? ` · <span class="neg">${esc(optErr)}</span>` : ''}</div>`;
  }

  function renderLive() {
    if (!ui) return;
    if (site && lastPrice != null) ui.hp.textContent = fmt(lastPrice);
    const rl = ui.body.querySelector('.rl');
    if (rl && lastPlan) rl.outerHTML = railHtml(lastPlan) || '<div class="rl"></div>';
    checkApproach();
    renderPaper();
  }

  // Header: page, dashboard link status, live price and the current call (all still visible when minimized).
  function renderHead() {
    ui.nm.textContent = site ? pageLabel() : 'Trade Signal Assistant';
    ui.nm.title = ui.nm.textContent;
    ui.st.innerHTML = !site ? 'Not watching this page' : backend.ok === null ? '<i class="dot"></i>connecting…'
      : backend.ok ? '<i class="dot ok"></i>synced with dashboard' : authNeeded ? '<i class="dot bad"></i>sign in needed' : '<i class="dot bad"></i>backend offline';
    ui.hp.textContent = site && lastPrice != null ? fmt(lastPrice) : '';
    ui.hv.textContent = headVerdict && headVerdict.text ? headVerdict.text : '';
    ui.hv.className = 'hv ' + (headVerdict ? headVerdict.tone : '');
  }

  function render() {
    if (!ui) return;
    const b = ui.body;
    renderHead();
    ui.tools.hidden = !!picking;
    if (picking) {
      b.innerHTML = `<p>${PICK[picking.target].hint}</p>
        <p class="sub">Press Esc to cancel. Nothing on the page is clicked while picking.</p>
        <div class="btns"><button data-a="cancel">Cancel</button></div>`;
      return;
    }
    if (!site) {
      headVerdict = null;
      renderHead();
      b.innerHTML = `<p>This page isn't being watched yet.</p>
        <p class="sub">Works on any platform: click the price shown on the page, and signals are computed from it locally.</p>
        <div class="btns"><button class="primary" data-a="pick">Pick price element</button></div>
        <div class="disc">Suggestions only. Never places trades.</div>`;
      return;
    }
    const r = lastResult || Signals.analyze(candles, settings);
    const color = COLORS[r.action] || '#6b7280';
    const pct = Math.min(100, Math.round((r.have / r.need) * 100));
    const I = r.indicators;
    const reasons = r.reasons
      .map((x) => `<li class="${x.pts > 0 ? 'pos' : x.pts < 0 ? 'neg' : 'neu'}">${x.pts > 0 ? '▲' : x.pts < 0 ? '▼' : '•'} ${esc(x.text)}</li>`)
      .join('');
    const candleLbl = settings.candleSec >= 60 ? `${settings.candleSec / 60}m` : `${settings.candleSec}s`;

    const main = indiaSym ? indiaHtml() + `<div class="quick"><div class="sec-h">Generic chart plan (crypto / forex engine)</div>${planHtml()}</div>` : planHtml();
    b.innerHTML = `
      ${approachHtml()}
      <div class="paperbox">${paperHtml()}</div>
      ${statusMsg ? `<div class="warn">${esc(statusMsg)}</div>` : ''}
      ${notice ? `<div class="warn">${esc(notice)}</div>` : ''}
      ${main}
      ${indiaSym ? '' : `<div class="chips"><button class="chip" data-a="imode" data-m="${detectGuess()}">India options mode</button></div>`}
      <div class="quick"><div class="sec-h">Indicator snapshot: <b style="color:${color}">${r.action === 'WAIT' ? 'collecting' : esc(r.action)}</b>
        <span class="sub">(${candleLbl}, changes every candle; not a trade signal)</span></div>
      <div class="sub">score ${r.score > 0 ? '+' : ''}${r.score} · ${candleLbl} candles · ${r.have} collected</div>
      ${
        !r.ready
          ? `<div class="bar"><i style="width:${pct}%"></i></div><div class="sub">Warming up: ${r.have}/${r.need} candles${
              r.action === 'WAIT' ? ' (first read after ' + (settings.emaSlow + 1) + ')' : ''
            }</div>`
          : ''
      }
      ${reasons ? `<ul>${reasons}</ul>` : ''}
      <div class="kv">
        <div>EMA ${settings.emaFast}<b>${fmt(I.emaFast)}</b></div><div>EMA ${settings.emaSlow}<b>${fmt(I.emaSlow)}</b></div>
        <div>RSI ${settings.rsiPeriod}<b>${I.rsi != null ? I.rsi.toFixed(1) : '–'}</b></div><div>MACD hist<b>${fmt(I.macdHist)}</b></div>
        <div>BB low<b>${fmt(I.bbLower)}</b></div><div>BB high<b>${fmt(I.bbUpper)}</b></div>
        <div>ATR 14<b>${fmt(I.atr)}</b></div>
      </div></div>
      <div class="sec">This page</div>
      <div class="btns small">
        <button data-a="pick">Re-pick price</button>
        <button data-a="pickvol">${site.volSelector ? 'Re-pick' : 'Add'} volume</button>
        <button data-a="pickbook">${site.bidsSelector ? 'Re-pick' : 'Add'} order book</button>
        <button data-a="reset">Clear history</button>
        <button data-a="forget">Stop watching</button>
      </div>
      <div class="disc">Suggestions only, not financial advice. This extension never places trades.</div>`;
    renderHead();   // again: the plan above just set the header's verdict pill
  }

  // ---------- messages & settings ----------
  chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
    if (msg.type === 'pick') startPicker(msg.target || 'price');
    if (msg.type === 'togglePanel') {
      if (ui && ui.host.style.display !== 'none') hidePanel();
      else showPanel();
    }
    if (msg.type === 'status') {
      reply({
        host: HOST,
        watching: !!site,
        price: lastPrice,
        action: lastResult ? lastResult.action : null,
        have: lastResult ? lastResult.have : candles.length,
        need: Signals.requiredCandles(settings),
        instrumentId,
        label: site ? site.label : null,
        plan: lastPlan && { verdict: lastPlan.verdict, direction: lastPlan.direction, entry: lastPlan.entry, stop: lastPlan.stop,
          target: lastPlan.target, tp1: lastPlan.tp1, tp2: lastPlan.tp2, rr: lastPlan.rr, score: lastPlan.score,
          headline: lastPlan.headline, lock: lastPlan.lock },
        size: lastSize,
      });
    }
  });

  chrome.storage.onChanged.addListener(async (changes, area) => {
    if (area === 'sync' && changes.settings) {
      const prevCandle = settings.candleSec;
      settings = { ...DEFAULTS, ...(changes.settings.newValue || {}) };
      if (site && settings.candleSec !== prevCandle) {
        await loadData();
        startWatching();
      } else if (site) {
        analyzeAndRender();
      }
    }
  });

  (async function init() {
    settings = { ...DEFAULTS, ...((await get('sync', 'settings')) || {}) };
    site = (await get('local', SITE_KEY)) || null;
    if (site) {
      await loadData();
      showPanel();
      startWatching();
    }
    tickIndia(true);
    setInterval(() => tickIndia(false), 5000);   // re-detects the index (the page title changes with the symbol)
  })();
})();
