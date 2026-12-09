// Chart overlay: draws the backend's SMC / ICT zones and levels (order blocks, FVGs, breakers, inverse FVGs, BPRs,
// unicorns, opening gaps, liquidity, key levels, entry / stop / targets) on top of the trading site's own chart.
//
// The site's chart is a canvas we can't read, so its price scale is calibrated once by the user: drag a box over
// the chart's plot area, then click two price levels and type their prices. Prices map linearly between them.
// The box is stored relative to the chart element, so it follows the chart when the page resizes. When the chart
// auto-rescales, "Re-align" (one click on the live price) shifts the scale back in place. Draws only; never clicks
// or types on the page.
(() => {
  'use strict';
  if (window.top !== window) return;

  const Z = 2147483000; // below the panel, above the site
  const DIR = { bull: [38, 166, 91], bear: [229, 57, 53] };
  const KIND = { Breaker: [156, 39, 176], IFVG: [255, 143, 0], BPR: [30, 136, 229], Unicorn: [255, 193, 7],
    NDOG: [140, 140, 140], NWOG: [140, 140, 140] };
  const LINE = {
    bsl: ['#f5a623', 'dotted', 1], ssl: ['#f5a623', 'dotted', 1], eqh: ['#f5a623', 'dashed', 1],
    eql: ['#f5a623', 'dashed', 1], eq: ['#9aa4b2', 'dashed', 1], key: ['#7f8ea3', 'dashed', 1],
    entry: ['#4f8cff', 'solid', 2], limit: ['#4f8cff', 'dashed', 1], stop: ['#e53935', 'solid', 2],
    tp: ['#26a65b', 'solid', 2], live: ['#ffffff', 'solid', 1],
    cwall: ['#e53935', 'dashed', 2], pwall: ['#26a65b', 'dashed', 2], vwap: ['#a78bfa', 'solid', 1],
  };
  // Layers you can switch off in the panel. Zones map by kind; lines by kind.
  const LAYERS = ['OB', 'FVG', 'Breaker', 'IFVG', 'BPR', 'Unicorn', 'Gaps', 'Liquidity', 'Levels', 'OI walls', 'Trade'];
  const zoneLayer = (k) => (k === 'NDOG' || k === 'NWOG' ? 'Gaps' : k);
  const lineLayer = (k) => (['bsl', 'ssl', 'eqh', 'eql', 'eq'].includes(k) ? 'Liquidity' : k === 'cwall' || k === 'pwall' ? 'OI walls' : 'Levels');
  const WHAT = {
    OB: 'Order block: the last opposite candle before the move that broke structure. Resting institutional orders; price often reacts on the first return.',
    FVG: 'Fair value gap: a 3-candle imbalance price moved through too fast. Price tends to come back into it; the 50% line (CE) is the key level.',
    Breaker: 'Breaker block: an order block price closed through. It flipped sides: old support is now resistance, and vice versa.',
    IFVG: 'Inverse FVG: a gap price closed through. It flipped sides and now works from the other side.',
    BPR: 'Balanced price range: a bullish and a bearish FVG overlapping. A strong reaction zone.',
    Unicorn: 'Unicorn: a breaker overlapping an FVG on the same side. One of the highest-probability ICT entry zones.',
    NDOG: 'New Day Opening Gap: from the previous close to today\'s open. Its edges and 50% act as draws on price.',
    NWOG: 'New Week Opening Gap: from last week\'s close to this week\'s open. Its edges and 50% act as draws on price.',
  };
  const ago = (ms) => {
    if (!ms) return '';
    const m = Math.round((Date.now() - ms) / 60000);
    return m < 60 ? m + 'm ago' : m < 2880 ? Math.round(m / 60) + 'h ago' : Math.round(m / 1440) + 'd ago';
  };
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const rgba = (c, a) => `rgba(${c[0]},${c[1]},${c[2]},${a})`;
  const tfLbl = (s) => (!s ? '' : s >= 86400 ? s / 86400 + 'D' : s >= 3600 ? s / 3600 + 'h' : s / 60 + 'm');
  const fmt = (x) => (x == null || !isFinite(x) ? '–' : Math.abs(x) >= 1000 ? x.toFixed(2) : Math.abs(x) >= 1 ? x.toFixed(4) : x.toPrecision(5));

  function create({ getCfg, saveCfg, cssPath, onChange }) {
    let marks = null;
    let price = null;
    let layer = null;   // drawing surface
    let liveEl = null;  // the live price line (moves every tick, kept out of the main redraw)
    let tip = null;     // hover tooltip
    let lastHtml = '';
    let tips = [];
    let busy = false;   // calibrating
    let timer = null;

    // ---------- geometry ----------
    function box() {
      const c = getCfg();
      if (!c || !c.cal) return null;
      let r = null;
      if (c.sel) {
        let el = null;
        try { el = document.querySelector(c.sel); } catch {}
        if (el) r = el.getBoundingClientRect();
      }
      if (!r) return c.abs ? { ...c.abs } : null;
      const b = { left: r.left + c.ins.l, top: r.top + c.ins.t, width: r.width - c.ins.l - c.ins.r, height: r.height - c.ins.t - c.ins.b };
      return b.width > 20 && b.height > 20 ? b : null;
    }
    function yOf(p, H) {
      const { f1, p1, f2, p2 } = getCfg().cal;
      return H * (f1 + ((p - p1) * (f2 - f1)) / (p2 - p1));
    }
    function pOf(f) {
      const { f1, p1, f2, p2 } = getCfg().cal;
      return p1 + ((f - f1) * (p2 - p1)) / (f2 - f1);
    }

    // ---------- drawing ----------
    function ensureLayer() {
      if (layer) return layer;
      layer = document.createElement('div');
      layer.setAttribute('data-tsa-overlay', '');
      layer.style.cssText = `position:fixed;z-index:${Z};pointer-events:none;overflow:hidden;font:11px/1.2 system-ui,sans-serif`;
      liveEl = document.createElement('div');
      liveEl.style.cssText = 'position:absolute;left:0;right:0;border-top:1px solid #fff;opacity:.85;display:none';
      liveEl.innerHTML = '<span style="position:absolute;right:4px;top:2px;color:#fff;background:rgba(0,0,0,.6);padding:0 4px;border-radius:2px;white-space:nowrap"></span>';
      const main = document.createElement('div');
      main.className = 'm';
      layer.append(main, liveEl);
      tip = document.createElement('div');
      tip.style.cssText = `position:fixed;z-index:${Z + 5};display:none;max-width:300px;background:#111;color:#eee;font:12px/1.45 system-ui,sans-serif;` +
        'padding:8px 10px;border-radius:6px;box-shadow:0 4px 16px rgba(0,0,0,.45);pointer-events:none';
      // Labels take the mouse (the rest of the overlay lets clicks through to the chart).
      layer.addEventListener('mouseover', (e) => {
        const el = e.target.closest && e.target.closest('[data-tip]');
        if (!el) return;
        tip.innerHTML = tips[+el.dataset.tip] || '';
        const r = el.getBoundingClientRect();
        tip.style.display = 'block';
        tip.style.left = Math.max(4, Math.min(r.left - 310, innerWidth - 310)) + 'px';
        tip.style.top = Math.min(r.top, innerHeight - tip.offsetHeight - 8) + 'px';
      });
      layer.addEventListener('mouseout', (e) => {
        if (e.target.closest && e.target.closest('[data-tip]')) tip.style.display = 'none';
      });
      document.documentElement.append(layer, tip);
      lastHtml = '';
      return layer;
    }
    function clear() {
      if (layer) { layer.remove(); layer = null; }
      if (tip) { tip.remove(); tip = null; }
      lastHtml = '';
    }
    const layerOn = (name) => { const l = (getCfg() || {}).layers; return !l || l[name] !== false; };
    function draw() {
      const c = getCfg();
      if (busy || !c || !c.on || !c.cal || !marks) return clear();
      const b = box();
      if (!b) return clear();
      const L = ensureLayer();
      Object.assign(L.style, { left: b.left + 'px', top: b.top + 'px', width: b.width + 'px', height: b.height + 'px' });
      const H = b.height;
      const vis = (y) => y > -2 && y < H + 2;
      const tf = tfLbl(marks.tf);
      const near = (lo, hi) => (price == null ? 0 : Math.min(Math.abs(lo - price), Math.abs(hi - price)));
      const parts = [];

      // zones: nearest first, at most 10 on screen
      tips = [];
      const zones = (marks.zones || [])
        .filter((z) => z.lo != null && z.hi != null && z.hi > z.lo && layerOn(zoneLayer(z.kind)))
        .sort((a, b2) => near(a.lo, a.hi) - near(b2.lo, b2.hi))
        .slice(0, 10);
      for (const z of zones) {
        let y1 = yOf(z.hi, H), y2 = yOf(z.lo, H);
        if (y1 > y2) [y1, y2] = [y2, y1];
        if (y2 < 0 || y1 > H) continue;
        y1 = Math.max(y1, 0); y2 = Math.min(y2, H);
        const dc = DIR[z.dir] || [140, 140, 140];
        const kc = KIND[z.kind] || dc;
        const fvg = z.kind === 'FVG';
        const arrow = z.dir === 'bull' ? '▲' : z.dir === 'bear' ? '▼' : '';
        const key = !!z.role;   // the level the plan is waiting for / working from
        const bw = key ? 2 : 1;
        const side = z.dir === 'bull' ? 'Bullish (support: buy reactions)' : z.dir === 'bear' ? 'Bearish (resistance: sell reactions)' : 'Neutral';
        const dist = price != null ? (price > z.hi ? (price - z.hi) / price : price < z.lo ? (z.lo - price) / price : 0) * 100 : null;
        tips.push(`<b>${tf} ${esc(z.kind)} ${arrow}</b>${key ? ` · <b style="color:#4f8cff">${z.role === 'next' ? 'the plan is waiting for price here' : 'the plan\'s level (tapped)'}</b>` : ''}<br>` +
          `${side}<br>${fmt(z.lo)} – ${fmt(z.hi)}${z.ce != null ? ` · CE (50%) ${fmt(z.ce)}` : ''}<br>` +
          (dist != null ? (dist === 0 ? 'Price is inside it.<br>' : `${dist.toFixed(2)}% from price.<br>`) : '') +
          (z.t ? `Formed ${ago(z.t)}` : '') + (z.brokenT ? ` · flipped ${ago(z.brokenT)}` : '') +
          (z.tested != null ? ` · tested ${z.tested}×` : '') +
          `<div style="color:#aab;margin-top:4px">${esc(WHAT[z.kind] || '')}</div>`);
        parts.push(`<div style="position:absolute;left:0;right:0;top:${y1}px;height:${Math.max(2, y2 - y1)}px;` +
          `background:${rgba(kc, key ? 0.24 : fvg ? 0.1 : 0.16)};border-top:${bw}px ${fvg ? 'dashed' : 'solid'} ${rgba(kc, key ? 1 : 0.7)};` +
          `border-bottom:${bw}px ${fvg ? 'dashed' : 'solid'} ${rgba(kc, key ? 1 : 0.7)};border-left:4px solid ${rgba(dc, 0.85)}"></div>` +
          `<div data-tip="${tips.length - 1}" style="position:absolute;right:4px;top:${Math.max(0, y1)}px;color:${rgba(kc, 1)};background:rgba(0,0,0,.6);` +
          `padding:0 4px;border-radius:2px;white-space:nowrap;pointer-events:auto;cursor:help${key ? ';outline:1px solid #4f8cff' : ''}">` +
          `${key ? (z.role === 'next' ? '◎ ' : '✓ ') : ''}${tf} ${z.kind} ${arrow} ⓘ</div>`);
      }

      // lines
      const lines = [];
      for (const x of marks.lines || []) if (layerOn(lineLayer(x.kind))) lines.push({ ...x, style: LINE[x.kind] || LINE.key });
      const t = layerOn('Trade') ? marks.trade || {} : {};
      if (t.entry != null && t.direction) {
        const tag = t.verdict && t.verdict !== 'NO TRADE' ? `${t.verdict} ${t.direction}` : t.direction;
        lines.push({ price: t.entry, label: `Entry (${tag})`, style: LINE.entry, prio: 1 });
        if (t.stop != null) lines.push({ price: t.stop, label: 'Stop', style: LINE.stop, prio: 1 });
        if (t.tp1 != null) lines.push({ price: t.tp1, label: 'TP1', style: LINE.tp, prio: 1 });
        if (t.tp2 != null && t.tp2 !== t.tp1) lines.push({ price: t.tp2, label: 'TP2', style: LINE.tp, prio: 1 });
      }
      if (t.limitEntry != null) lines.push({ price: t.limitEntry, label: 'Limit idea', style: LINE.limit, prio: 1 });
      const taken = [];
      for (const x of lines.sort((a, b2) => (b2.prio || 0) - (a.prio || 0))) {
        const y = yOf(x.price, H);
        if (!vis(y)) continue;
        const [col, st, w] = x.style;
        parts.push(`<div style="position:absolute;left:0;right:0;top:${y}px;border-top:${w}px ${st} ${col};opacity:${x.prio ? 1 : 0.8}"></div>`);
        if (taken.some((v) => Math.abs(v - y) < 12)) continue; // keep labels readable
        taken.push(y);
        parts.push(`<div style="position:absolute;left:6px;top:${y - 14}px;color:${col};background:rgba(0,0,0,.55);padding:0 4px;border-radius:2px;white-space:nowrap">` +
          `${x.label} ${fmt(x.price)}</div>`);
      }
      const html = parts.join('');
      if (html !== lastHtml) { L.querySelector('.m').innerHTML = html; lastHtml = html; }
      // live price line: the calibration check
      const yl = price != null ? yOf(price, H) : null;
      if (yl != null && vis(yl)) {
        liveEl.style.display = 'block';
        liveEl.style.top = yl + 'px';
        liveEl.firstChild.textContent = `live ${fmt(price)}: should sit on the chart's price`;
      } else liveEl.style.display = 'none';
    }

    // ---------- calibration ----------
    function capture(text) {
      const cap = document.createElement('div');
      cap.style.cssText = `position:fixed;inset:0;z-index:${Z + 10};cursor:crosshair;background:rgba(79,140,255,.04)`;
      const bar = document.createElement('div');
      bar.style.cssText = `position:fixed;left:50%;top:10px;transform:translateX(-50%);z-index:${Z + 11};background:#111;color:#fff;` +
        'font:13px/1.4 system-ui,sans-serif;padding:8px 12px;border-radius:6px;box-shadow:0 4px 16px rgba(0,0,0,.4);max-width:560px;text-align:center';
      bar.textContent = text + '  (Esc to cancel)';
      const rect = document.createElement('div');
      rect.style.cssText = `position:fixed;z-index:${Z + 10};border:2px dashed #4f8cff;background:rgba(79,140,255,.1);pointer-events:none;display:none`;
      const hline = document.createElement('div');
      hline.style.cssText = `position:fixed;left:0;right:0;z-index:${Z + 10};border-top:1px dashed #4f8cff;pointer-events:none;display:none`;
      document.documentElement.append(cap, bar, rect, hline);
      return { cap, bar, rect, hline, done() { cap.remove(); bar.remove(); rect.remove(); hline.remove(); } };
    }

    function onEsc(ui, reject) {
      const k = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); cleanup(); reject(new Error('cancelled')); } };
      const cleanup = () => { document.removeEventListener('keydown', k, true); ui.done(); };
      document.addEventListener('keydown', k, true);
      return cleanup;
    }

    function dragBox() {
      return new Promise((resolve, reject) => {
        const ui = capture('Step 1 of 2: drag a box over the chart’s plot area (candles only, not the price axis or time axis).');
        const cleanup = onEsc(ui, reject);
        let s = null;
        ui.cap.addEventListener('mousedown', (e) => { e.preventDefault(); s = { x: e.clientX, y: e.clientY }; });
        ui.cap.addEventListener('mousemove', (e) => {
          if (!s) return;
          const l = Math.min(s.x, e.clientX), t = Math.min(s.y, e.clientY);
          Object.assign(ui.rect.style, { display: 'block', left: l + 'px', top: t + 'px', width: Math.abs(e.clientX - s.x) + 'px', height: Math.abs(e.clientY - s.y) + 'px' });
        });
        ui.cap.addEventListener('mouseup', (e) => {
          if (!s) return;
          const r = { left: Math.min(s.x, e.clientX), top: Math.min(s.y, e.clientY), width: Math.abs(e.clientX - s.x), height: Math.abs(e.clientY - s.y) };
          s = null;
          if (r.width < 60 || r.height < 60) { ui.bar.textContent = 'Too small. Drag over the whole chart area.  (Esc to cancel)'; ui.rect.style.display = 'none'; return; }
          cleanup();
          resolve(r);
        });
      });
    }

    function clickLevel(text, r) {
      return new Promise((resolve, reject) => {
        const ui = capture(text);
        const cleanup = onEsc(ui, reject);
        Object.assign(ui.rect.style, { display: 'block', left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px' });
        ui.cap.addEventListener('mousemove', (e) => Object.assign(ui.hline.style, { display: 'block', top: e.clientY + 'px' }));
        ui.cap.addEventListener('click', (e) => {
          e.preventDefault();
          cleanup();
          resolve((e.clientY - r.top) / r.height);
        });
      });
    }

    // The chart element: the smallest element under the box that contains all of it. The box is stored as insets
    // from that element's edges, so it moves and resizes with the chart.
    function anchor(r) {
      let el = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      while (el && el !== document.documentElement) {
        const b = el.getBoundingClientRect();
        if (b.left <= r.left + 4 && b.top <= r.top + 4 && b.right >= r.left + r.width - 4 && b.bottom >= r.top + r.height - 4) break;
        el = el.parentElement;
      }
      if (!el || el === document.documentElement || el === document.body) return null;
      const b = el.getBoundingClientRect();
      let sel = null;
      try { sel = cssPath(el); } catch {}
      if (!sel) return null;
      return { sel, ins: { l: r.left - b.left, t: r.top - b.top, r: b.right - (r.left + r.width), b: b.bottom - (r.top + r.height) } };
    }

    function askPrice(msg, guess) {
      const v = prompt(msg, guess != null ? fmt(guess) : '');
      if (v == null) throw new Error('cancelled');
      const p = parseFloat(String(v).replace(/[,\s]/g, ''));
      if (!isFinite(p)) throw new Error('That is not a price.');
      return p;
    }

    async function calibrate(full = true) {
      if (busy) return;
      busy = true;
      clear();
      try {
        const old = getCfg() || {};
        let r = !full && old.cal ? box() : null;
        let geo = null;
        if (!r) {
          r = await dragBox();
          geo = anchor(r);
        }
        const f1 = await clickLevel('Step 2 of 2: click a price level near the TOP of the chart (a price-axis label or grid line).', r);
        const p1 = askPrice('Price at the level you clicked (read it off the price axis):', price);
        const f2 = await clickLevel('Now click a price level near the BOTTOM of the chart (far from the first one).', r);
        const p2 = askPrice('Price at this second level:', null);
        if (Math.abs(f2 - f1) < 0.05 || p1 === p2) throw new Error('Pick two levels further apart with different prices.');
        const cfg = { ...old, on: true, cal: { f1, p1, f2, p2 } };
        if (geo) Object.assign(cfg, geo, { abs: null });
        else if (!old.sel || full) Object.assign(cfg, { sel: null, ins: null, abs: r });
        await saveCfg(cfg);
      } catch (e) {
        if (e && e.message && e.message !== 'cancelled') alert('Chart overlay: ' + e.message);
      } finally {
        busy = false;
        draw();
        onChange && onChange();
      }
    }

    // Charts auto-scale: when the drawing drifts, one click on where the live price is shifts it back.
    async function realign() {
      const c = getCfg();
      if (busy || !c || !c.cal || price == null) return;
      const r = box();
      if (!r) return calibrate(true);
      busy = true;
      clear();
      try {
        const f = await clickLevel(`Click where the live price ${fmt(price)} is on the chart (the last candle’s close).`, r);
        const shift = f - yOf(price, 1);
        const cal = { ...c.cal, f1: c.cal.f1 + shift, f2: c.cal.f2 + shift };
        await saveCfg({ ...c, cal });
      } catch {}
      busy = false;
      draw();
      onChange && onChange();
    }

    function start() {
      if (timer) return;
      timer = setInterval(draw, 500); // follows the chart element as the page resizes / scrolls
      addEventListener('resize', draw);
    }
    start();

    return {
      setMarks(m, p) { if (m !== undefined) marks = m; if (p != null) price = p; draw(); },
      setPrice(p) { price = p; draw(); },
      layers: () => LAYERS.map((name) => ({ name, on: layerOn(name) })),
      async setLayer(name, on) { const c = getCfg(); if (!c) return; await saveCfg({ ...c, layers: { ...(c.layers || {}), [name]: on } }); draw(); },
      calibrate, realign,
      async toggle(on) { const c = getCfg(); if (!c || !c.cal) return calibrate(true); await saveCfg({ ...c, on }); draw(); },
      calibrated: () => !!(getCfg() && getCfg().cal),
      on: () => !!(getCfg() && getCfg().cal && getCfg().on),
      busy: () => busy,
      priceAt: pOf,
      destroy() { clearInterval(timer); timer = null; removeEventListener('resize', draw); clear(); },
    };
  }

  globalThis.TSAOverlay = { create };
})();
