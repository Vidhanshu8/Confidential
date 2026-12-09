// Built-in chart for the panel: the instrument's candles with the backend's SMC / ICT zones (order blocks, FVGs,
// breakers, inverse FVGs, BPRs, unicorns, opening gaps), liquidity and key levels, India levels (CPR, VWAP, OI walls)
// and the plan's entry / stop / targets. It draws its own price scale, so nothing has to be calibrated against the
// site's chart and nothing drifts when that chart zooms or scrolls. Wheel = zoom, drag = pan, double-click = reset.
(() => {
  'use strict';
  if (window.top !== window) return;

  const DIR = { bull: [38, 166, 91], bear: [229, 57, 53] };
  const KIND = { Breaker: [156, 39, 176], IFVG: [255, 143, 0], BPR: [30, 136, 229], Unicorn: [255, 193, 7],
    NDOG: [140, 140, 140], NWOG: [140, 140, 140] };
  const LINE = {
    bsl: ['#f5a623', [2, 3], 1], ssl: ['#f5a623', [2, 3], 1], eqh: ['#f5a623', [6, 4], 1],
    eql: ['#f5a623', [6, 4], 1], eq: ['#9aa4b2', [6, 4], 1], key: ['#7f8ea3', [6, 4], 1],
    entry: ['#4f8cff', [], 2], limit: ['#4f8cff', [6, 4], 1], stop: ['#e53935', [], 2],
    tp: ['#26a65b', [], 2], cwall: ['#e53935', [6, 4], 2], pwall: ['#26a65b', [6, 4], 2], vwap: ['#a78bfa', [], 1],
  };
  const LAYERS = ['OB', 'FVG', 'Breaker', 'IFVG', 'BPR', 'Unicorn', 'Gaps', 'Liquidity', 'Levels', 'OI walls', 'Trade'];
  const zoneLayer = (k) => (k === 'NDOG' || k === 'NWOG' ? 'Gaps' : k);
  const lineLayer = (k) => (['bsl', 'ssl', 'eqh', 'eql', 'eq'].includes(k) ? 'Liquidity' : k === 'cwall' || k === 'pwall' ? 'OI walls' : 'Levels');
  const WHAT = {
    OB: 'Order block: last opposite candle before the move that broke structure.',
    FVG: 'Fair value gap: 3-candle imbalance; price tends to return, 50% (CE) is key.',
    Breaker: 'Breaker: an order block price closed through; it flipped sides.',
    IFVG: 'Inverse FVG: a gap price closed through; it now works from the other side.',
    BPR: 'Balanced price range: bullish and bearish FVGs overlapping.',
    Unicorn: 'Unicorn: a breaker overlapping an FVG on the same side.',
    NDOG: 'New Day Opening Gap: previous close to today\'s open.',
    NWOG: 'New Week Opening Gap: last week\'s close to this week\'s open.',
  };
  const BG = '#0b1220', GRID = 'rgba(148,163,184,.08)', TXT = '#9ca3af', UP = '#26a65b', DN = '#e53935';
  const AXIS_W = 58, TIME_H = 16;
  const rgba = (c, a) => `rgba(${c[0]},${c[1]},${c[2]},${a})`;
  const fmt = (x) => (x == null || !isFinite(x) ? '–' : Math.abs(x) >= 1000 ? x.toFixed(2) : Math.abs(x) >= 1 ? x.toFixed(4) : x.toPrecision(5));
  const tfLbl = (s) => (!s ? '' : s >= 86400 ? s / 86400 + 'D' : s >= 3600 ? s / 3600 + 'h' : s >= 60 ? s / 60 + 'm' : s + 's');
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  function niceStep(range, n) {
    const raw = range / Math.max(1, n);
    const p = Math.pow(10, Math.floor(Math.log10(raw)));
    const m = raw / p;
    return (m < 1.5 ? 1 : m < 3 ? 2 : m < 7 ? 5 : 10) * p;
  }

  function create(container) {
    const wrap = document.createElement('div');
    wrap.style.cssText = 'position:relative;width:100%;height:100%;user-select:none';
    const cv = document.createElement('canvas');
    cv.style.cssText = 'display:block;width:100%;height:100%;cursor:crosshair;touch-action:none';
    const legend = document.createElement('div');
    legend.style.cssText = 'position:absolute;left:6px;top:4px;right:' + (AXIS_W + 6) + 'px;font:11px/1.35 system-ui,sans-serif;' +
      'color:#cbd5e1;pointer-events:none;text-shadow:0 0 3px #000';
    const empty = document.createElement('div');
    empty.style.cssText = 'position:absolute;inset:0;display:none;align-items:center;justify-content:center;text-align:center;' +
      'padding:12px;font:12px/1.4 system-ui,sans-serif;color:#9ca3af';
    wrap.append(cv, legend, empty);
    container.appendChild(wrap);
    const ctx = cv.getContext('2d');

    let data = { candles: [], tf: 0, marks: null, price: null, layers: {}, note: '' };
    let nBars = 80;        // visible bars
    let offset = 0;        // bars hidden on the right (0 = following the latest bar)
    let hover = null;      // {x, y}
    let geo = null;        // last layout, for hit-testing
    let W = 0, H = 0;

    const layerOn = (name) => data.layers[name] !== false;

    function size() {
      const r = wrap.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      W = Math.max(50, Math.round(r.width));
      H = Math.max(50, Math.round(r.height));
      if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) {
        cv.width = Math.round(W * dpr);
        cv.height = Math.round(H * dpr);
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    function zonesList() {
      const m = data.marks || {};
      const price = data.price;
      const near = (z) => (price == null ? 0 : Math.min(Math.abs(z.lo - price), Math.abs(z.hi - price)));
      return (m.zones || [])
        .filter((z) => z.lo != null && z.hi != null && z.hi > z.lo && layerOn(zoneLayer(z.kind)))
        .sort((a, b) => near(a) - near(b))
        .slice(0, 10);
    }
    function linesList() {
      const m = data.marks || {};
      const out = [];
      for (const x of m.lines || []) if (x.price != null && layerOn(lineLayer(x.kind))) out.push({ ...x, st: LINE[x.kind] || LINE.key });
      const t = layerOn('Trade') ? m.trade || {} : {};
      if (t.entry != null && t.direction) {
        const tag = t.verdict && t.verdict !== 'NO TRADE' ? `${t.verdict} ${t.direction}` : t.direction;
        out.push({ price: t.entry, label: `Entry (${tag})`, st: LINE.entry, prio: 1 });
        if (t.stop != null) out.push({ price: t.stop, label: 'Stop', st: LINE.stop, prio: 1 });
        if (t.tp1 != null) out.push({ price: t.tp1, label: 'TP1', st: LINE.tp, prio: 1 });
        if (t.tp2 != null && t.tp2 !== t.tp1) out.push({ price: t.tp2, label: 'TP2', st: LINE.tp, prio: 1 });
      }
      if (t.limitEntry != null) out.push({ price: t.limitEntry, label: 'Limit idea', st: LINE.limit, prio: 1 });
      return out;
    }

    function draw() {
      size();
      ctx.fillStyle = BG;
      ctx.fillRect(0, 0, W, H);
      const cs = data.candles;
      if (!cs.length) {
        empty.style.display = 'flex';
        empty.textContent = data.note || 'Collecting candles… the chart fills in as prices arrive.';
        legend.textContent = '';
        geo = null;
        return;
      }
      empty.style.display = 'none';
      const pw = W - AXIS_W, ph = H - TIME_H;
      nBars = Math.max(15, Math.min(nBars, Math.max(15, cs.length)));
      offset = Math.max(0, Math.min(offset, Math.max(0, cs.length - 15)));
      const end = cs.length - Math.round(offset);
      const start = Math.max(0, end - nBars);
      const vis = cs.slice(start, end);
      const bw = pw / nBars;
      const xOf = (i) => pw - (end - i - 0.5) * bw;   // i: index into cs

      // price range: visible candles, plus the trade levels and live price when they are reasonably close
      let lo = Infinity, hi = -Infinity;
      for (const c of vis) { lo = Math.min(lo, c.l); hi = Math.max(hi, c.h); }
      const span0 = Math.max(hi - lo, Math.abs(hi) * 1e-4);
      const extra = [data.price];
      for (const x of linesList()) if (x.prio) extra.push(x.price);
      for (const p of extra) if (p != null && p > lo - span0 * 1.5 && p < hi + span0 * 1.5) { lo = Math.min(lo, p); hi = Math.max(hi, p); }
      const pad = (hi - lo || span0) * 0.08;
      lo -= pad; hi += pad;
      const yOf = (p) => ph * (hi - p) / (hi - lo);
      const pOf = (y) => hi - (y / ph) * (hi - lo);
      geo = { pw, ph, bw, start, end, xOf, yOf, pOf };

      // grid + price axis
      const step = niceStep(hi - lo, Math.max(3, Math.floor(ph / 42)));
      ctx.font = '10px system-ui,sans-serif';
      ctx.textBaseline = 'middle';
      for (let p = Math.ceil(lo / step) * step; p <= hi; p += step) {
        const y = Math.round(yOf(p)) + 0.5;
        ctx.strokeStyle = GRID; ctx.lineWidth = 1; ctx.setLineDash([]);
        ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(pw, y); ctx.stroke();
        ctx.fillStyle = TXT; ctx.textAlign = 'left';
        ctx.fillText(fmt(p), pw + 5, y);
      }
      ctx.strokeStyle = '#374151';
      ctx.beginPath(); ctx.moveTo(pw + 0.5, 0); ctx.lineTo(pw + 0.5, H); ctx.moveTo(0, ph + 0.5); ctx.lineTo(pw, ph + 0.5); ctx.stroke();

      // zones: from where they formed to the right edge
      ctx.save();
      ctx.beginPath(); ctx.rect(0, 0, pw, ph); ctx.clip();
      const zs = zonesList();
      const zoneBoxes = [];
      for (const z of zs) {
        let y1 = yOf(z.hi), y2 = yOf(z.lo);
        if (y2 < 0 || y1 > ph) continue;
        let x1 = 0;
        if (z.t) {
          const k = cs.findIndex((c) => c.t >= z.t);
          if (k >= 0) x1 = Math.max(0, xOf(k) - bw / 2);
          else x1 = pw;   // formed after the last bar: keep a stub
        }
        x1 = Math.min(x1, pw - 24);
        const dc = DIR[z.dir] || [140, 140, 140];
        const kc = KIND[z.kind] || dc;
        const key = !!z.role, fvg = z.kind === 'FVG';
        ctx.fillStyle = rgba(kc, key ? 0.26 : fvg ? 0.12 : 0.18);
        ctx.fillRect(x1, y1, pw - x1, Math.max(2, y2 - y1));
        ctx.strokeStyle = rgba(kc, key ? 1 : 0.75);
        ctx.lineWidth = key ? 2 : 1;
        ctx.setLineDash(fvg ? [4, 3] : []);
        ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(pw, y1); ctx.moveTo(x1, y2); ctx.lineTo(pw, y2); ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = rgba(dc, 0.9);
        ctx.fillRect(x1, y1, 3, Math.max(2, y2 - y1));
        zoneBoxes.push({ z, x1, y1, y2 });
      }

      // candles
      const body = Math.max(1, Math.min(bw * 0.7, bw - 1));
      for (let i = start; i < end; i++) {
        const c = cs[i];
        const x = xOf(i);
        const up = c.c >= c.o;
        ctx.strokeStyle = ctx.fillStyle = c.forming ? (up ? 'rgba(38,166,91,.55)' : 'rgba(229,57,53,.55)') : up ? UP : DN;
        ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(Math.round(x) + 0.5, yOf(c.h)); ctx.lineTo(Math.round(x) + 0.5, yOf(c.l)); ctx.stroke();
        const yo = yOf(c.o), yc = yOf(c.c);
        ctx.fillRect(x - body / 2, Math.min(yo, yc), body, Math.max(1, Math.abs(yc - yo)));
      }

      // zone labels (on top of candles, right side)
      ctx.font = '10px system-ui,sans-serif';
      ctx.textAlign = 'right';
      ctx.textBaseline = 'top';
      const tf = tfLbl((data.marks && data.marks.tf) || 0);
      const zl = [];
      for (const { z, y1, y2 } of zoneBoxes) {
        const y = Math.max(1, y1 + 1);
        if (zl.some((v) => Math.abs(v - y) < 12) || y > ph - 10) continue;
        zl.push(y);
        const kc = KIND[z.kind] || DIR[z.dir] || [140, 140, 140];
        const t = `${z.role ? (z.role === 'next' ? '◎ ' : '✓ ') : ''}${tf} ${z.kind} ${z.dir === 'bull' ? '▲' : z.dir === 'bear' ? '▼' : ''}`;
        const w = ctx.measureText(t).width + 6;
        ctx.fillStyle = 'rgba(0,0,0,.6)'; ctx.fillRect(pw - w - 3, y, w, 12);
        ctx.fillStyle = rgba(kc, 1); ctx.fillText(t, pw - 6, y + 1);
        void y2;
      }

      // lines
      ctx.textAlign = 'left';
      ctx.textBaseline = 'bottom';
      const taken = [];
      for (const x of linesList().sort((a, b) => (b.prio || 0) - (a.prio || 0))) {
        const y = yOf(x.price);
        if (y < -1 || y > ph + 1) continue;
        const [col, dash, w] = x.st;
        ctx.strokeStyle = col; ctx.lineWidth = w; ctx.setLineDash(dash);
        ctx.globalAlpha = x.prio ? 1 : 0.85;
        ctx.beginPath(); ctx.moveTo(0, Math.round(y) + 0.5); ctx.lineTo(pw, Math.round(y) + 0.5); ctx.stroke();
        ctx.setLineDash([]); ctx.globalAlpha = 1;
        if (taken.some((v) => Math.abs(v - y) < 12)) continue;
        taken.push(y);
        const t = `${x.label} ${fmt(x.price)}`;
        const tw = ctx.measureText(t).width + 6;
        ctx.fillStyle = 'rgba(0,0,0,.6)'; ctx.fillRect(4, y - 12, tw, 12);
        ctx.fillStyle = col; ctx.fillText(t, 7, y - 1);
      }
      ctx.restore();

      // live price: line + label on the axis
      if (data.price != null) {
        const y = yOf(data.price);
        if (y >= 0 && y <= ph) {
          const last = cs[cs.length - 1];
          const col = last && data.price < last.o ? DN : UP;
          ctx.strokeStyle = col; ctx.lineWidth = 1; ctx.setLineDash([1, 2]);
          ctx.beginPath(); ctx.moveTo(0, Math.round(y) + 0.5); ctx.lineTo(pw, Math.round(y) + 0.5); ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillStyle = col; ctx.fillRect(pw + 1, y - 8, AXIS_W - 1, 16);
          ctx.fillStyle = '#fff'; ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
          ctx.font = 'bold 10px system-ui,sans-serif';
          ctx.fillText(fmt(data.price), pw + 4, y);
        }
      }

      // time labels
      ctx.font = '10px system-ui,sans-serif'; ctx.fillStyle = TXT; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
      const every = Math.max(1, Math.ceil(70 / bw));
      for (let i = end - 1; i >= start; i -= every) {
        const d = new Date(cs[i].t);
        const intraday = (data.tf || 60) < 86400;
        const t = intraday ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : d.toLocaleDateString([], { day: '2-digit', month: 'short' });
        const x = xOf(i);
        if (x < 20 || x > pw - 20) continue;
        ctx.fillText(t, x, ph + TIME_H / 2);
      }

      // crosshair + legend
      let leg = `<b>${tfLbl(data.tf)}</b>${offset > 0.5 ? ' · <span style="color:#fbbf24">scrolled back (double-click to return)</span>' : ''}`;
      if (hover && hover.x < pw && hover.y < ph) {
        const i = Math.max(start, Math.min(end - 1, Math.floor(end - (pw - hover.x) / bw)));
        const c = cs[i];
        ctx.strokeStyle = 'rgba(203,213,225,.35)'; ctx.lineWidth = 1; ctx.setLineDash([3, 3]);
        ctx.beginPath(); ctx.moveTo(Math.round(xOf(i)) + 0.5, 0); ctx.lineTo(Math.round(xOf(i)) + 0.5, ph);
        ctx.moveTo(0, Math.round(hover.y) + 0.5); ctx.lineTo(pw, Math.round(hover.y) + 0.5); ctx.stroke(); ctx.setLineDash([]);
        const hp = pOf(hover.y);
        ctx.fillStyle = '#374151'; ctx.fillRect(pw + 1, hover.y - 8, AXIS_W - 1, 16);
        ctx.fillStyle = '#e5e7eb'; ctx.textAlign = 'left'; ctx.textBaseline = 'middle'; ctx.font = '10px system-ui,sans-serif';
        ctx.fillText(fmt(hp), pw + 4, hover.y);
        if (c) {
          const d = new Date(c.t);
          leg += ` · ${d.toLocaleString([], { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })}` +
            ` · O ${fmt(c.o)} H ${fmt(c.h)} L ${fmt(c.l)} C <span style="color:${c.c >= c.o ? UP : DN}">${fmt(c.c)}</span>`;
        }
        const inZ = zoneBoxes.filter((b) => hover.y >= b.y1 - 2 && hover.y <= b.y2 + 2 && hover.x >= b.x1);
        for (const { z } of inZ.slice(0, 2)) {
          leg += `<div style="margin-top:2px;background:rgba(0,0,0,.55);padding:2px 4px;border-radius:3px">` +
            `<b>${esc(z.kind)} ${z.dir === 'bull' ? '▲ bullish' : z.dir === 'bear' ? '▼ bearish' : ''}</b>` +
            `${z.role ? ` · <b style="color:#4f8cff">${z.role === 'next' ? 'plan waits here' : 'plan level'}</b>` : ''}` +
            ` · ${fmt(z.lo)} – ${fmt(z.hi)}${z.ce != null ? ` · CE ${fmt(z.ce)}` : ''}${z.tested != null ? ` · tested ${z.tested}×` : ''}` +
            `<br><span style="color:#9ca3af">${esc(WHAT[z.kind] || '')}</span></div>`;
        }
      }
      legend.innerHTML = leg;
    }

    // ---------- interaction ----------
    let drag = null;
    cv.addEventListener('pointerdown', (e) => {
      if (!geo) return;
      drag = { x: e.clientX, off: offset };
      cv.setPointerCapture(e.pointerId);
      cv.style.cursor = 'grabbing';
    });
    cv.addEventListener('pointermove', (e) => {
      const r = cv.getBoundingClientRect();
      hover = { x: e.clientX - r.left, y: e.clientY - r.top };
      if (drag && geo) offset = drag.off + (e.clientX - drag.x) / geo.bw;
      draw();
    });
    const endDrag = () => { drag = null; cv.style.cursor = 'crosshair'; };
    cv.addEventListener('pointerup', endDrag);
    cv.addEventListener('pointercancel', endDrag);
    cv.addEventListener('pointerleave', () => { hover = null; if (!drag) draw(); });
    cv.addEventListener('wheel', (e) => {
      e.preventDefault();
      e.stopPropagation();
      nBars = Math.round(nBars * (e.deltaY > 0 ? 1.15 : 1 / 1.15));
      draw();
    }, { passive: false });
    cv.addEventListener('dblclick', () => { nBars = 80; offset = 0; draw(); });
    const ro = new ResizeObserver(() => draw());
    ro.observe(wrap);

    return {
      set(d) {
        const prevLen = data.candles.length;
        data = { ...data, ...d };
        // keep the view anchored on the same bars when new candles arrive while scrolled back
        if (offset > 0.5 && d.candles && prevLen && d.candles.length > prevLen) offset += d.candles.length - prevLen;
        draw();
      },
      resetView() { nBars = 80; offset = 0; draw(); },
      layers: () => LAYERS.map((name) => ({ name, on: layerOn(name) })),
      redraw: draw,
      destroy() { ro.disconnect(); wrap.remove(); },
    };
  }

  globalThis.TSAChart = { create, LAYERS };
})();
