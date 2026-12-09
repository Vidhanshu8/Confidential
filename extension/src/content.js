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
      key: dataKey(), label: site.label || HOST, host: HOST, url: location.href,
      candleSec: settings.candleSec, candles: newCandles, reset,
    };
    chrome.runtime
      .sendMessage({ type: 'sync', payload })
      .then((r) => {
        const ok = !!(r && r.ok);
        if (ok && r.body && r.body.plan !== undefined) {
          const prevPlan = lastPlan;
          lastPlan = r.body.plan;
          lastSize = r.body.size || null;
          lastRejected = r.body.rejected || 0;
          planAlert(prevPlan, lastPlan);
        }
        backend.ok = ok;
        render();
      })
      .catch(() => { if (backend.ok !== false) { backend.ok = false; render(); } });
  }

  // ---------- storage ----------
  const get = (area, key) => new Promise((r) => chrome.storage[area].get(key, (v) => r(v[key])));
  const set = (area, obj) => new Promise((r) => chrome.storage[area].set(obj, r));
  const dataKey = () => `data:${SITE_KEY}|${site.selector}|${settings.candleSec}`;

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
    if (bookTimer) clearInterval(bookTimer);
    bookTimer = site.bidsSelector && site.asksSelector ? setInterval(sampleBook, BOOK_MS) : null;
    sync(candles.slice()); // idempotent: backend upserts by timestamp
    sample();
    analyzeAndRender();
  }
  function stopTimer() {
    if (timer) clearInterval(timer);
    if (bookTimer) clearInterval(bookTimer);
    timer = bookTimer = null;
  }

  const q = (sel) => {
    try {
      return sel ? document.querySelector(sel) : null;
    } catch {
      return null;
    }
  };

  /** Read [price, qty] rows from an order-book side container. Works with tables, lists and div grids. */
  function readRows(el) {
    if (!el) return [];
    let node = el;
    while (node.children.length === 1) node = node.children[0];
    if (node.tagName === 'TABLE' && node.tBodies[0]) node = node.tBodies[0];
    const rows = [];
    for (const row of Array.from(node.children).slice(0, 60)) {
      const nums = (row.innerText || row.textContent || '')
        .split(/[\s|]+/)
        .map(parsePrice)
        .filter((v) => v !== null && v >= 0);
      if (nums.length < 2) continue;
      let [a, b] = nums;
      // Columns can be price/size or size/price; the one closer to the live price is the price.
      if (lastPrice && Math.abs(b - lastPrice) < Math.abs(a - lastPrice)) [a, b] = [b, a];
      rows.push([a, b]);
    }
    return rows;
  }

  function sampleBook() {
    if (!site || !site.bidsSelector) return;
    const bids = readRows(q(site.bidsSelector));
    const asks = readRows(q(site.asksSelector));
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
      vol = ve ? parsePrice(ve.textContent) : null;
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
    const key = `${lock.status}|${p.direction}|${p.entry}`;
    if (key === lastAlerted) return;
    if (lock.status === 'new') {
      lastAlerted = key;
      chrome.runtime.sendMessage({ type: 'notify', action: `${p.verdict} ${p.direction}`, site: site.label || HOST,
        price: `Entry ${fmt(p.entry)} · Stop ${fmt(p.stop)} · Target ${fmt(p.target)}`,
        reason: lastSize && lastSize.ok ? `Size ${fmtQty(lastSize)}` : (p.headline || '') }).catch(() => {});
    } else if (['stopped', 'target', 'invalidated', 'expired', 'exit'].includes(lock.status) && prev && prev.lock && ['active', 'new'].includes(prev.lock.status)) {
      lastAlerted = key;
      const urgent = lock.status === 'exit' || lock.status === 'invalidated';
      chrome.runtime.sendMessage({ type: 'notify', action: urgent ? `EXIT ${lock.direction || ''} NOW` : `Setup ended (${lock.status})`, site: site.label || HOST,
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
    volume: { tip: 'Click to read volume', hint: 'Hover over the <b>volume</b> figure (day volume or current-bar volume) and click it.' },
    bids: { tip: 'Click to use as BIDS', hint: 'Click the container holding the <b>bid (buy) rows</b> of the order book. Pick the whole list, not one row.' },
    asks: { tip: 'Click to use as ASKS', hint: 'Now click the container holding the <b>ask (sell) rows</b>.' },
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
    const over = (e) => {
      if (isOurs(e)) return;
      const el = e.target;
      const r = el.getBoundingClientRect();
      Object.assign(box.style, { left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px' });
      if (target === 'bids' || target === 'asks') {
        const n = readRows(el).length;
        tip.textContent = n >= 2 ? `${PICK[target].tip}: ${n} rows found` : 'No order-book rows here. Hover the whole list';
      } else {
        const p = parsePrice(el.textContent);
        tip.textContent = p === null ? 'No number here' : `${PICK[target].tip}: ${p}`;
      }
      tip.style.left = Math.min(e.clientX + 12, innerWidth - 330) + 'px';
      tip.style.top = Math.min(e.clientY + 16, innerHeight - 30) + 'px';
    };
    const click = async (e) => {
      if (isOurs(e)) return;
      block(e);
      const el = e.target;
      if (target === 'bids' || target === 'asks') {
        if (readRows(el).length < 2) {
          tip.textContent = 'Need a container with at least 2 rows of price + quantity.';
          return;
        }
        stop();
        site[target + 'Selector'] = cssPath(el);
        await set('local', { [SITE_KEY]: site });
        if (target === 'bids') return startPicker('asks');
        notice = 'Order book connected. Snapshots go to the dashboard every 3s.';
        startWatching();
        return;
      }
      if (parsePrice(el.textContent) === null) {
        tip.textContent = 'That element has no number.';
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
    site = cfg;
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
    lastPlan = lastSize = null;
    chrome.runtime.sendMessage({ type: 'badge', action: null }).catch(() => {});
    render();
  }

  async function resetData() {
    candles = [];
    current = null;
    lastPlan = lastSize = null;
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
        .p{width:300px;font:13px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;color:#e5e7eb;background:#111827;border:1px solid #374151;border-radius:10px;box-shadow:0 8px 30px rgba(0,0,0,.45);overflow:hidden}
        .h{display:flex;align-items:center;gap:6px;padding:8px 10px;background:#1f2937;cursor:move;user-select:none}
        .h b{flex:1;font-size:13px}
        .h button{background:none;border:0;color:#9ca3af;font-size:16px;cursor:pointer;padding:0 4px}
        .h button:hover{color:#fff}
        .b{padding:10px}
        .min .b{display:none}
        .sub{color:#9ca3af;font-size:11px;overflow-wrap:anywhere}
        .price{font-size:20px;font-weight:600;margin:4px 0}
        .sig{border-radius:8px;padding:8px;text-align:center;font-size:18px;font-weight:700;color:#fff;margin:8px 0 4px}
        .sc{text-align:center;font-size:11px;color:#9ca3af}
        ul{margin:8px 0;padding-left:16px}
        li{margin:2px 0}
        .pos{color:#4ade80}.neg{color:#f87171}.neu{color:#9ca3af}
        table{width:100%;border-collapse:collapse;font-size:12px;margin:6px 0}
        td{padding:2px 0}td:last-child{text-align:right;font-variant-numeric:tabular-nums}
        .lv{display:flex;gap:8px;margin:6px 0}.lv div{flex:1;background:#1f2937;border-radius:6px;padding:4px 6px;font-size:12px}
        .bar{height:6px;background:#374151;border-radius:3px;overflow:hidden;margin:6px 0}.bar i{display:block;height:100%;background:#4f8cff}
        .btns{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
        .btns button{flex:1;background:#374151;color:#e5e7eb;border:0;border-radius:6px;padding:6px;cursor:pointer;font:inherit;font-size:12px}
        .btns button:hover{background:#4b5563}
        .btns .primary{background:#2563eb}.btns .primary:hover{background:#1d4ed8}
        .warn{background:#78350f;color:#fde68a;border-radius:6px;padding:6px;font-size:12px;margin:6px 0}
        .disc{color:#6b7280;font-size:10px;margin-top:8px;text-align:center}
        .size{background:#1f2937;border-radius:6px;padding:6px 8px;margin:6px 0;font-size:12px}
        .size .qty{font-size:16px;font-weight:700;color:#fff}
        .ghost{opacity:.55}
        .warn-t{color:#fbbf24}
        details.quick{margin-top:8px;border-top:1px solid #374151;padding-top:6px}
        details.quick summary{cursor:pointer;font-size:12px}
      </style>
      <div class="p">
        <div class="h"><b>Trade Signal Assistant</b><button data-a="min" title="Minimize">–</button><button data-a="close" title="Hide">×</button></div>
        <div class="b"></div>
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
      if (act === 'forget') forgetSite();
    });

    // drag
    const header = root.querySelector('.h');
    header.addEventListener('mousedown', (e) => {
      if (e.target.closest('button')) return;
      const r = host.getBoundingClientRect();
      const dx = e.clientX - r.left, dy = e.clientY - r.top;
      const move = (ev) => {
        host.style.left = Math.max(0, Math.min(innerWidth - 60, ev.clientX - dx)) + 'px';
        host.style.top = Math.max(0, Math.min(innerHeight - 30, ev.clientY - dy)) + 'px';
        host.style.right = host.style.bottom = 'auto';
      };
      const up = () => {
        removeEventListener('mousemove', move, true);
        removeEventListener('mouseup', up, true);
      };
      addEventListener('mousemove', move, true);
      addEventListener('mouseup', up, true);
      e.preventDefault();
    });

    ui = { host, body };
    render();
  }

  function hidePanel() {
    if (ui) ui.host.style.display = 'none';
  }

  function planHtml() {
    const extras = `<div class="sub">Volume: ${site.volSelector ? (lastVol != null ? fmt(lastVol) : 'not readable') : 'not connected'} ·
      Order book: ${site.bidsSelector ? (lastBook && lastBook.levels ? `${lastBook.levels} levels, imbalance ${(Math.round(lastBook.imbalance * 100) || 0) > 0 ? '+' : ''}${Math.round(lastBook.imbalance * 100) || 0}%` : 'not readable') : 'not connected'}</div>`;
    const p = lastPlan;
    if (!p) return (backend.ok ? '<div class="sub">Trade plan: waiting for the next candle…</div>' : '<div class="warn">Start the backend for the trade plan (entry, stop, target, size).</div>') + extras;
    const lock = p.lock || {};
    const live = p.verdict === 'TAKE' || p.verdict === 'CONSIDER';
    const forming = lock.status === 'confirming';
    const exitNow = lock.status === 'exit' || lock.status === 'invalidated';
    const col = exitNow ? '#dc2626' : live ? (p.direction === 'LONG' ? '#0f9d58' : '#b31412') : forming ? '#b45309' : '#4b5563';
    const tf = p.planSec ? (p.planSec >= 3600 ? p.planSec / 3600 + 'h' : p.planSec / 60 + 'm') : '';
    const title = exitNow ? `EXIT ${lock.direction || ''} NOW` : forming ? `FORMING ${lock.have}/${lock.need} · ${p.direction}` : `${p.verdict}${p.direction && live ? ' · ' + p.direction : ''}`;
    const status = lock.status === 'active'
      ? `<div class="sub pos">Locked setup · ${lock.candles} of ${lock.maxAge} candles · now ${lock.progressR >= 0 ? '+' : ''}${(lock.progressR || 0).toFixed(2)}R</div>`
      : lock.status === 'new' ? '<div class="sub pos">New setup, confirmed on candle close</div>'
      : ['stopped', 'target', 'invalidated', 'expired', 'exit'].includes(lock.status) ? `<div class="sub ${exitNow ? 'neg' : ''}">${exitNow ? 'Get out: ' : 'Last setup ended: '}${esc(lock.reason || lock.status)}</div>` : '';
    const ladder = (p.roles || []).map((r) => `<div class="sub rung"><b class="${r.status === 'ok' ? 'pos' : r.status === 'fail' ? 'neg' : r.status === 'wait' ? 'warn-t' : ''}">${r.status === 'ok' ? '✓' : r.status === 'wait' ? '…' : r.status === 'fail' ? '✗' : '○'}</b> ${esc(r.label)} ${esc(r.name)}: ${esc(r.detail)}</div>`).join('');
    const xr = p.exitRules;
    const exits = xr && p.direction && (live || lock.status === 'active')
      ? `<div class="sub" style="word-break:normal">1m exits: ${xr.invalidation != null ? `close ${p.direction === 'LONG' ? 'below' : 'above'} <b>${fmt(xr.invalidation)}</b> · ` : ''}crash candle ≥ ${fmt(2.5 * xr.atrEntry)} against · opposite 5m CHoCH</div>` : '';
    const showLv = p.direction && p.entry != null && (live || forming);
    const lv = showLv
      ? `<div class="lv ${forming ? 'ghost' : ''}"><div>Entry<br><b>${fmt(p.entry)}</b></div><div>Stop-loss<br><b class="neg">${fmt(p.stop)}</b></div><div>Target<br><b class="pos">${fmt(p.target)}</b></div></div>
         <div class="sub">R:R ${p.rr != null ? p.rr.toFixed(2) : '–'} · confluence ${p.score}/100${p.tp2 != null && p.tp1 != null ? ` · TP1 ${fmt(p.tp1)} · TP2 ${fmt(p.tp2)}` : ''}</div>`
      : '';
    const head = p.engine === 'topdown' ? 'Trade plan · top-down SMC/ICT (bias → levels → confirm → entry)' : `Trade plan${tf ? ` · ${tf} closed candles` : ''} (multi-timeframe SMC/ICT)`;
    return `<div class="sub" style="margin-top:4px">${head}</div>
      <div class="sig" style="background:${col};font-size:16px">${esc(title)}</div>
      ${status}
      <div class="sub" style="color:#d1d5db;word-break:normal">${esc(p.headline || '')}</div>${ladder}${lv}${exits}${showLv ? sizeHtml() : ''}
      ${lastRejected ? `<div class="sub warn-t">Ignored ${lastRejected} bad price reading(s) from the page.</div>` : ''}${extras}`;
  }

  function sizeHtml() {
    const s = lastSize;
    if (!s) return '';
    if (!s.ok) return `<div class="size"><b>Position size</b><br><span class="neg">${esc(s.error || 'not available')}</span>${
      /balance/i.test(s.error || '') ? '<br><span class="sub">Set your balance on the dashboard: Account &amp; Risk.</span>' : ''}</div>`;
    const blockers = (s.blockers || []).map((b) => `<div class="neg">■ ${esc(b)}</div>`).join('');
    const notes = (s.notes || []).map((n) => `<div class="sub" style="word-break:normal">▲ ${esc(n)}</div>`).join('');
    const hint = !s.contract && s.lotSize === 1 ? '<div class="sub" style="word-break:normal">Units = 1 per price point. Set lot size / point value in the dashboard Setup for broker lots.</div>' : '';
    return `<div class="size"><b>Position size</b> ${s.allowed ? '' : '<span class="neg">(blocked)</span>'}<br>
      <span class="qty">${fmtQty(s)}</span><br>
      <span class="sub">risk ${s.riskAmount != null ? s.riskAmount.toFixed(2) : '–'} ${esc(s.currency || '')} (${s.riskPctUsed != null ? s.riskPctUsed.toFixed(2) : '–'}% of account)</span>
      ${blockers}${notes}${hint}</div>`;
  }

  let statusMsg = '';
  function setStatus(msg) {
    if (msg !== statusMsg) {
      statusMsg = msg;
      render();
    }
  }

  function renderLive() {
    if (!ui) return;
    const el = ui.body.querySelector('.price');
    if (el) el.textContent = fmt(lastPrice);
  }

  function render() {
    if (!ui) return;
    const b = ui.body;
    if (picking) {
      b.innerHTML = `<p>${PICK[picking.target].hint}</p>
        <p class="sub">Press Esc to cancel. Nothing on the page is clicked while picking.</p>
        <div class="btns"><button data-a="cancel">Cancel</button></div>`;
      return;
    }
    if (!site) {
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

    b.innerHTML = `
      <div class="sub">${esc(site.label)}</div>
      <div class="sub">Dashboard: ${
        backend.ok === null ? 'connecting…' : backend.ok ? '<span class="pos">● synced</span>' : '<span class="neg">● offline</span> (start the backend to keep history)'
      }</div>
      <div class="price">${fmt(lastPrice)}</div>
      ${statusMsg ? `<div class="warn">${esc(statusMsg)}</div>` : ''}
      ${notice ? `<div class="warn">${esc(notice)}</div>` : ''}
      ${planHtml()}
      <details class="quick"><summary>Indicator snapshot: <b style="color:${color}">${r.action === 'WAIT' ? 'collecting' : esc(r.action)}</b>
        <span class="sub">(${candleLbl}, changes every candle; not a trade signal)</span></summary>
      <div class="sc">score ${r.score > 0 ? '+' : ''}${r.score} · ${candleLbl} candles · ${r.have} collected</div>
      ${
        !r.ready
          ? `<div class="bar"><i style="width:${pct}%"></i></div><div class="sub">Warming up: ${r.have}/${r.need} candles${
              r.action === 'WAIT' ? ' (first read after ' + (settings.emaSlow + 1) + ')' : ''
            }</div>`
          : ''
      }
      ${reasons ? `<ul>${reasons}</ul>` : ''}
      <table>
        <tr><td>EMA ${settings.emaFast} / ${settings.emaSlow}</td><td>${fmt(I.emaFast)} / ${fmt(I.emaSlow)}</td></tr>
        <tr><td>RSI ${settings.rsiPeriod}</td><td>${I.rsi != null ? I.rsi.toFixed(1) : '–'}</td></tr>
        <tr><td>MACD hist</td><td>${fmt(I.macdHist)}</td></tr>
        <tr><td>Bollinger</td><td>${fmt(I.bbLower)} – ${fmt(I.bbUpper)}</td></tr>
        <tr><td>ATR 14</td><td>${fmt(I.atr)}</td></tr>
      </table></details>
      <div class="btns">
        <button data-a="pick">Re-pick price</button>
        <button data-a="pickvol">${site.volSelector ? 'Re-pick' : 'Add'} volume</button>
        <button data-a="pickbook">${site.bidsSelector ? 'Re-pick' : 'Add'} order book</button>
      </div>
      <div class="btns">
        <button data-a="reset">Clear history</button>
        <button data-a="forget">Stop watching</button>
      </div>
      <div class="disc">Suggestions only, not financial advice. This extension never places trades.</div>`;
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
  })();
})();
