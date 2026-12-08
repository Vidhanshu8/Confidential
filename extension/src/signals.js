// Turns candles into a BUY / SELL / HOLD suggestion with human-readable reasons.
// Suggestions only — this code never places orders.
(function (g) {
  'use strict';
  const TI = g.TI || (typeof require !== 'undefined' ? require('./indicators.js') : null);

  const MACD_FAST = 12, MACD_SLOW = 26, MACD_SIG = 9, BB_PERIOD = 20, ATR_PERIOD = 14;

  function requiredCandles(s) {
    return Math.max(s.emaSlow + 1, s.rsiPeriod + 1, MACD_SLOW + MACD_SIG, BB_PERIOD, ATR_PERIOD + 1);
  }

  /**
   * @param {Array<{t,o,h,l,c}>} candles closed candles, oldest first
   * @param {{emaFast,emaSlow,rsiPeriod,rsiLow,rsiHigh}} s settings
   */
  function analyze(candles, s) {
    const closes = candles.map((c) => c.c);
    const n = closes.length;
    const need = requiredCandles(s);
    const res = {
      have: n,
      need,
      ready: n >= need,
      price: n ? closes[n - 1] : null,
      score: 0,
      reasons: [],
      indicators: {},
      action: 'WAIT',
      stop: null,
      target: null,
    };
    const vote = (pts, text) => {
      res.score += pts;
      res.reasons.push({ pts, text });
    };

    // 1. Trend: EMA fast vs slow (+/-2 on a fresh crossover, +/-1 otherwise)
    if (n >= s.emaSlow + 1) {
      const f = TI.emaSeries(closes, s.emaFast);
      const sl = TI.emaSeries(closes, s.emaSlow);
      const fNow = f[n - 1], sNow = sl[n - 1], fPrev = f[n - 2], sPrev = sl[n - 2];
      res.indicators.emaFast = fNow;
      res.indicators.emaSlow = sNow;
      if (fPrev <= sPrev && fNow > sNow) vote(2, `Fresh bullish crossover: EMA ${s.emaFast} crossed above EMA ${s.emaSlow}`);
      else if (fPrev >= sPrev && fNow < sNow) vote(-2, `Fresh bearish crossover: EMA ${s.emaFast} crossed below EMA ${s.emaSlow}`);
      else if (fNow > sNow) vote(1, `Uptrend: EMA ${s.emaFast} is above EMA ${s.emaSlow}`);
      else if (fNow < sNow) vote(-1, `Downtrend: EMA ${s.emaFast} is below EMA ${s.emaSlow}`);
    }

    // 2. RSI: oversold / overbought
    const r = TI.rsi(closes, s.rsiPeriod);
    if (r !== null) {
      res.indicators.rsi = r;
      if (r <= s.rsiLow) vote(1, `RSI ${r.toFixed(1)} is oversold (≤ ${s.rsiLow})`);
      else if (r >= s.rsiHigh) vote(-1, `RSI ${r.toFixed(1)} is overbought (≥ ${s.rsiHigh})`);
      else vote(0, `RSI ${r.toFixed(1)} is neutral`);
    }

    // 3. Momentum: MACD histogram
    const m = TI.macd(closes, MACD_FAST, MACD_SLOW, MACD_SIG);
    if (m) {
      res.indicators.macdHist = m.hist;
      if (m.hist > 0 && m.hist >= m.prevHist) vote(1, 'MACD momentum is bullish and rising');
      else if (m.hist < 0 && m.hist <= m.prevHist) vote(-1, 'MACD momentum is bearish and falling');
      else vote(0, m.hist > 0 ? 'MACD bullish but fading' : 'MACD bearish but fading');
    }

    // 4. Volatility stretch: Bollinger Bands
    const bb = TI.bollinger(closes, BB_PERIOD, 2);
    if (bb) {
      res.indicators.bbUpper = bb.upper;
      res.indicators.bbLower = bb.lower;
      const p = res.price;
      if (p < bb.lower) vote(1, 'Price is below the lower Bollinger Band (stretched down)');
      else if (p > bb.upper) vote(-1, 'Price is above the upper Bollinger Band (stretched up)');
    }

    const a = TI.atr(candles, ATR_PERIOD);
    if (a !== null) res.indicators.atr = a;

    // Need at least the trend indicator before suggesting anything.
    if (n < s.emaSlow + 1) return res;

    const sc = res.score;
    res.action = sc >= 3 ? 'STRONG BUY' : sc >= 2 ? 'BUY' : sc <= -3 ? 'STRONG SELL' : sc <= -2 ? 'SELL' : 'HOLD';

    // Suggested risk levels: 1.5x ATR stop, 1:2 reward/risk target.
    if (a && a > 0 && res.action !== 'HOLD') {
      const dir = res.action.includes('BUY') ? 1 : -1;
      res.stop = res.price - dir * 1.5 * a;
      res.target = res.price + dir * 3 * a;
    }
    return res;
  }

  const Signals = { analyze, requiredCandles };
  g.Signals = Signals;
  if (typeof module !== 'undefined' && module.exports) module.exports = Signals;
})(typeof globalThis !== 'undefined' ? globalThis : this);
