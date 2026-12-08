"""Signal scoring, latest analysis, and a simple backtest.

Scoring rules (same as extension/src/signals.js):
  * EMA fast vs slow: +/-2 on a fresh crossover, otherwise +/-1 for trend direction
  * RSI: +1 oversold, -1 overbought
  * MACD histogram: +1 positive and rising, -1 negative and falling
  * Bollinger: +1 close below lower band, -1 close above upper band
  score >= 3 STRONG BUY, >= 2 BUY, <= -3 STRONG SELL, <= -2 SELL, else HOLD.
Suggestions only. Nothing here places orders.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from . import indicators as ti

MACD_FAST, MACD_SLOW, MACD_SIG = 12, 26, 9
BB_PERIOD, ATR_PERIOD = 20, 14


@dataclass
class Settings:
    emaFast: int = 9
    emaSlow: int = 21
    rsiPeriod: int = 14
    rsiLow: float = 30
    rsiHigh: float = 70

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "Settings":
        d = d or {}
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


def required_candles(s: Settings) -> int:
    return max(s.emaSlow + 1, s.rsiPeriod + 1, MACD_SLOW + MACD_SIG, BB_PERIOD, ATR_PERIOD + 1)


def compute_series(candles: list[dict], s: Settings) -> dict[str, list]:
    closes = [c["c"] for c in candles]
    highs = [c["h"] for c in candles]
    lows = [c["l"] for c in candles]
    macd, macd_sig, macd_hist = ti.macd_series(closes, MACD_FAST, MACD_SLOW, MACD_SIG)
    bb_mid, bb_up, bb_lo = ti.bollinger_series(closes, BB_PERIOD, 2)
    return {
        "t": [c["t"] for c in candles],
        "o": [c["o"] for c in candles],
        "h": highs,
        "l": lows,
        "c": closes,
        "v": [c.get("v") for c in candles],
        "emaFast": ti.ema_series(closes, s.emaFast),
        "emaSlow": ti.ema_series(closes, s.emaSlow),
        "rsi": ti.rsi_series(closes, s.rsiPeriod),
        "macd": macd,
        "macdSignal": macd_sig,
        "macdHist": macd_hist,
        "bbMid": bb_mid,
        "bbUpper": bb_up,
        "bbLower": bb_lo,
        "atr": ti.atr_series(highs, lows, closes, ATR_PERIOD),
    }


def score_at(i: int, S: dict[str, list], s: Settings) -> tuple[int, list[dict], str]:
    """Score candle index i using only data up to i. Returns (score, reasons, action)."""
    score = 0
    reasons: list[dict] = []

    def vote(pts: int, text: str) -> None:
        nonlocal score
        score += pts
        reasons.append({"pts": pts, "text": text})

    ef, es = S["emaFast"], S["emaSlow"]
    trend_ready = i >= 1 and ef[i] is not None and es[i] is not None and es[i - 1] is not None
    if trend_ready:
        f_now, s_now, f_prev, s_prev = ef[i], es[i], ef[i - 1], es[i - 1]
        if f_prev <= s_prev and f_now > s_now:
            vote(2, f"Fresh bullish crossover: EMA {s.emaFast} crossed above EMA {s.emaSlow}")
        elif f_prev >= s_prev and f_now < s_now:
            vote(-2, f"Fresh bearish crossover: EMA {s.emaFast} crossed below EMA {s.emaSlow}")
        elif f_now > s_now:
            vote(1, f"Uptrend: EMA {s.emaFast} is above EMA {s.emaSlow}")
        elif f_now < s_now:
            vote(-1, f"Downtrend: EMA {s.emaFast} is below EMA {s.emaSlow}")

    r = S["rsi"][i]
    if r is not None:
        if r <= s.rsiLow:
            vote(1, f"RSI {r:.1f} is oversold (≤ {s.rsiLow:g})")
        elif r >= s.rsiHigh:
            vote(-1, f"RSI {r:.1f} is overbought (≥ {s.rsiHigh:g})")
        else:
            vote(0, f"RSI {r:.1f} is neutral")

    h = S["macdHist"]
    if h[i] is not None and i >= 1 and h[i - 1] is not None:
        if h[i] > 0 and h[i] >= h[i - 1]:
            vote(1, "MACD momentum is bullish and rising")
        elif h[i] < 0 and h[i] <= h[i - 1]:
            vote(-1, "MACD momentum is bearish and falling")
        else:
            vote(0, "MACD bullish but fading" if h[i] > 0 else "MACD bearish but fading")

    up, lo = S["bbUpper"][i], S["bbLower"][i]
    if up is not None:
        price = S["c"][i]
        if price < lo:
            vote(1, "Price is below the lower Bollinger Band (stretched down)")
        elif price > up:
            vote(-1, "Price is above the upper Bollinger Band (stretched up)")

    if not trend_ready:
        return score, reasons, "WAIT"
    return score, reasons, action_for(score)


def action_for(score: int) -> str:
    if score >= 3:
        return "STRONG BUY"
    if score >= 2:
        return "BUY"
    if score <= -3:
        return "STRONG SELL"
    if score <= -2:
        return "SELL"
    return "HOLD"


def levels(action: str, price: float, atr: Optional[float]) -> tuple[Optional[float], Optional[float]]:
    """1.5x ATR stop, 1:2 reward/risk target."""
    if not atr or atr <= 0 or action in ("HOLD", "WAIT"):
        return None, None
    d = 1 if "BUY" in action else -1
    return price - d * 1.5 * atr, price + d * 3 * atr


def analyze(candles: list[dict], s: Settings, series: Optional[dict] = None) -> dict:
    n = len(candles)
    need = required_candles(s)
    base = {
        "have": n, "need": need, "ready": n >= need, "price": None, "score": 0,
        "reasons": [], "indicators": {}, "action": "WAIT", "stop": None, "target": None,
    }
    if n == 0:
        return base
    S = series or compute_series(candles, s)
    i = n - 1
    score, reasons, action = score_at(i, S, s)
    stop, target = levels(action, S["c"][i], S["atr"][i])
    return {
        **base,
        "price": S["c"][i],
        "score": score,
        "reasons": reasons,
        "action": action,
        "stop": stop,
        "target": target,
        "indicators": {
            k: S[k][i] for k in ("emaFast", "emaSlow", "rsi", "macdHist", "bbUpper", "bbLower", "atr")
        },
    }


def backtest(candles: list[dict], s: Settings, fee_pct: float = 0.0) -> dict:
    """Long-only replay of the signals: enter at close on BUY/STRONG BUY, exit on SELL/STRONG SELL
    or when the suggested stop-loss / target is touched by a later candle's low/high."""
    S = compute_series(candles, s)
    n = len(candles)
    trades: list[dict] = []
    pos: Optional[dict] = None
    equity, peak, max_dd = 1.0, 1.0, 0.0
    fee = fee_pct / 100

    def close(i: int, price: float, why: str) -> None:
        nonlocal pos, equity, peak, max_dd
        ret = price / pos["entry"] - 1 - 2 * fee
        equity *= 1 + ret
        peak = max(peak, equity)
        max_dd = max(max_dd, 1 - equity / peak)
        trades.append({**pos, "exitT": S["t"][i], "exit": price, "exitReason": why, "returnPct": ret * 100})
        pos = None

    for i in range(n):
        if pos:
            lo, hi = S["l"][i], S["h"][i]
            if pos["stop"] is not None and lo <= pos["stop"]:
                close(i, pos["stop"], "stop-loss")
                continue
            if pos["target"] is not None and hi >= pos["target"]:
                close(i, pos["target"], "target")
                continue
        _, _, action = score_at(i, S, s)
        if pos is None and action in ("BUY", "STRONG BUY"):
            stop, target = levels(action, S["c"][i], S["atr"][i])
            pos = {"entryT": S["t"][i], "entry": S["c"][i], "entryAction": action, "stop": stop, "target": target}
        elif pos is not None and action in ("SELL", "STRONG SELL"):
            close(i, S["c"][i], action.lower())

    open_trade = None
    if pos:
        last = S["c"][-1]
        open_trade = {**pos, "mark": last, "returnPct": (last / pos["entry"] - 1) * 100}

    wins = [t for t in trades if t["returnPct"] > 0]
    return {
        "candles": n,
        "trades": trades,
        "openTrade": open_trade,
        "stats": {
            "trades": len(trades),
            "winRatePct": (len(wins) / len(trades) * 100) if trades else None,
            "totalReturnPct": (equity - 1) * 100,
            "maxDrawdownPct": max_dd * 100,
            "avgTradePct": (sum(t["returnPct"] for t in trades) / len(trades)) if trades else None,
            "buyHoldPct": ((S["c"][-1] / S["c"][0] - 1) * 100) if n >= 2 else None,
        },
    }
