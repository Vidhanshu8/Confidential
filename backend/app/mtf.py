"""Multi-timeframe: resample base candles into higher timeframes and summarise each one."""
from __future__ import annotations

from typing import Optional

from . import indicators as ti
from .smc import analyze_smc

TF_LADDER = [60, 300, 900, 3600, 4 * 3600, 86400]
MIN_TF_CANDLES = 30


def tf_label(sec: int) -> str:
    if sec >= 86400:
        return f"{sec // 86400}D"
    if sec >= 3600:
        return f"{sec // 3600}H"
    if sec >= 60:
        return f"{sec // 60}m"
    return f"{sec}s"


def timeframes(base_sec: int, max_higher: int = 3) -> list[int]:
    higher = [tf for tf in TF_LADDER if tf > base_sec and tf % base_sec == 0]
    return [base_sec] + higher[:max_higher]


def resample(candles: list[dict], tf_sec: int, anchor_ms: int = 0) -> list[dict]:
    """anchor_ms: any time a bucket must start at (e.g. a session open), so 1h candles of a market opening at 9:15
    run 9:15-10:15 instead of starting on the UTC hour. 0 = buckets on the epoch grid."""
    ms = tf_sec * 1000
    off = anchor_ms % ms if anchor_ms else 0
    out: list[dict] = []
    for c in candles:
        b = ((c["t"] - off) // ms) * ms + off
        v = c.get("v")
        if out and out[-1]["t"] == b:
            x = out[-1]
            x["h"] = max(x["h"], c["h"])
            x["l"] = min(x["l"], c["l"])
            x["c"] = c["c"]
            if v is not None:
                x["v"] = (x["v"] or 0) + v
        else:
            out.append({"t": b, "o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"], "v": v})
    return out


def has_volume(candles: list[dict]) -> bool:
    vs = [c.get("v") for c in candles[-50:]]
    return sum(1 for v in vs if v) >= max(5, len(vs) // 2)


def rel_volume_series(candles: list[dict], p: int = 20) -> list[Optional[float]]:
    v = [c.get("v") or 0.0 for c in candles]
    out: list[Optional[float]] = [None] * len(v)
    if not has_volume(candles):
        return out
    for i in range(p, len(v)):
        avg = sum(v[i - p : i]) / p
        out[i] = v[i] / avg if avg > 0 else None
    return out


def analyze_tf(candles: list[dict], tf_sec: int, s) -> dict:
    """Full per-timeframe analysis: SMC + EMA/RSI/volume. `s` is analysis.Settings."""
    closes = [c["c"] for c in candles]
    n = len(candles)
    atr = ti.atr_series([c["h"] for c in candles], [c["l"] for c in candles], closes, 14)
    smc = analyze_smc(candles, atr, n=2)
    ef, es = ti.ema_series(closes, s.emaFast), ti.ema_series(closes, s.emaSlow)
    rsi = ti.rsi_series(closes, s.rsiPeriod)
    rv = rel_volume_series(candles)
    ema_trend = None
    if n and ef[-1] is not None and es[-1] is not None:
        ema_trend = "bull" if ef[-1] > es[-1] else "bear" if ef[-1] < es[-1] else None
    st = smc["trend"]
    if st and st == ema_trend:
        bias, strength = st, "strong"
    elif st:
        bias, strength = st, "weak"  # structure says one thing, EMAs disagree or are flat
    else:
        bias, strength = "neutral", None
    last = smc["events"][-1] if smc["events"] else None
    summary = {
        "tf": tf_sec,
        "label": tf_label(tf_sec),
        "candles": n,
        "enough": n >= MIN_TF_CANDLES,
        "bias": bias,
        "strength": strength,
        "structure": st,
        "emaTrend": ema_trend,
        "lastEvent": f"{last['type']} {'↑' if last['dir'] == 'bull' else '↓'}" if last else None,
        "rsi": rsi[-1] if n else None,
        "relVol": rv[-2] if n >= 2 else None,  # last completed candle
        "zone": smc["range"]["zone"] if smc["range"] else None,
        "price": closes[-1] if n else None,
    }
    return {"summary": summary, "smc": smc, "atr": atr, "ema": (ef, es), "rsi": rsi, "relVol": rv}
