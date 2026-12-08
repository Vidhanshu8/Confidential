// Pure technical-indicator math. No DOM, no network. Works in the browser and in Node (for tests).
(function (g) {
  'use strict';

  /** Exponential moving average series, seeded with the SMA of the first `p` values. */
  function emaSeries(values, p) {
    const out = new Array(values.length).fill(null);
    if (values.length < p || p < 1) return out;
    let sum = 0;
    for (let i = 0; i < p; i++) sum += values[i];
    let e = sum / p;
    out[p - 1] = e;
    const k = 2 / (p + 1);
    for (let i = p; i < values.length; i++) {
      e = values[i] * k + e * (1 - k);
      out[i] = e;
    }
    return out;
  }

  /** Simple moving average of the last `p` values. */
  function sma(values, p) {
    if (values.length < p || p < 1) return null;
    let sum = 0;
    for (let i = values.length - p; i < values.length; i++) sum += values[i];
    return sum / p;
  }

  /** Wilder's RSI on the full series; returns the latest value. */
  function rsi(values, p = 14) {
    if (values.length < p + 1) return null;
    let gain = 0, loss = 0;
    for (let i = 1; i <= p; i++) {
      const d = values[i] - values[i - 1];
      if (d > 0) gain += d; else loss -= d;
    }
    gain /= p; loss /= p;
    for (let i = p + 1; i < values.length; i++) {
      const d = values[i] - values[i - 1];
      gain = (gain * (p - 1) + Math.max(d, 0)) / p;
      loss = (loss * (p - 1) + Math.max(-d, 0)) / p;
    }
    if (loss === 0) return gain === 0 ? 50 : 100;
    return 100 - 100 / (1 + gain / loss);
  }

  /** MACD: returns latest {macd, signal, hist, prevHist} or null if not enough data. */
  function macd(values, fast = 12, slow = 26, sig = 9) {
    const ef = emaSeries(values, fast);
    const es = emaSeries(values, slow);
    const line = [];
    for (let i = 0; i < values.length; i++) {
      if (es[i] !== null && ef[i] !== null) line.push(ef[i] - es[i]);
    }
    if (line.length < sig + 1) return null;
    const sg = emaSeries(line, sig);
    const L = line.length;
    return {
      macd: line[L - 1],
      signal: sg[L - 1],
      hist: line[L - 1] - sg[L - 1],
      prevHist: line[L - 2] - sg[L - 2],
    };
  }

  /** Bollinger Bands on the last `p` values. */
  function bollinger(values, p = 20, mult = 2) {
    if (values.length < p) return null;
    const mid = sma(values, p);
    let v = 0;
    for (let i = values.length - p; i < values.length; i++) v += (values[i] - mid) ** 2;
    const sd = Math.sqrt(v / p);
    return { mid, upper: mid + mult * sd, lower: mid - mult * sd, sd };
  }

  /** Wilder's Average True Range on candles [{h,l,c}]. */
  function atr(candles, p = 14) {
    if (candles.length < p + 1) return null;
    const tr = [];
    for (let i = 1; i < candles.length; i++) {
      const c = candles[i], pc = candles[i - 1].c;
      tr.push(Math.max(c.h - c.l, Math.abs(c.h - pc), Math.abs(c.l - pc)));
    }
    let a = 0;
    for (let i = 0; i < p; i++) a += tr[i];
    a /= p;
    for (let i = p; i < tr.length; i++) a = (a * (p - 1) + tr[i]) / p;
    return a;
  }

  const TI = { emaSeries, sma, rsi, macd, bollinger, atr };
  g.TI = TI;
  if (typeof module !== 'undefined' && module.exports) module.exports = TI;
})(typeof globalThis !== 'undefined' ? globalThis : this);
