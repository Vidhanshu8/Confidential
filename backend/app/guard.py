"""Manipulation and market-quality guards for the plan engine.

Big players don't need to be stopped; the goal is to avoid being their liquidity:
  * hunt-proof stops   - the stop sits a buffer beyond the structure that invalidates the idea, and beyond any obvious
                         pool of resting stops near it (equal lows/highs, previous day/week extremes, the Asian range,
                         round numbers). A stop parked at those levels is where the next hunt is aimed.
  * spike guard        - an abnormal volume burst with an outsized range and no scheduled release behind it
                         (pump, liquidation cascade, someone moving a thin book). Let it settle before trading.
  * thin-market guard  - low daily traded value or many candles with no price change: easy to push around.
  * gap risk           - how far the open has jumped past the previous close at session breaks. A stop can't protect
                         you through a gap, so size for the gap if you hold through one.
  * circuit limits     - Indian stocks near a daily price band can lock, and then you can't exit at all.

Everything here is pure (candles in, findings out) so backtests and walk-forward validation run it causally.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from statistics import mean, median, pstdev
from typing import Optional

GUARD_DEFAULTS = {
    "stopBufferAtr": 0.3,      # stop sits this many ATRs beyond the invalidating structure (at least 3x the spread)
    "spikeGuard": True,        # block trading right after an unexplained volume/price spike
    "minTurnoverUsd": 1_000_000.0,    # average daily traded value below this = thin market (USD-quoted)
    "minTurnoverInr": 50_000_000.0,   # Rs 5 crore (INR-quoted)
    "maxSpreadX": 2.0,         # stand aside while the live spread is this many times its normal level
}
SPIKE_Z, SPIKE_RANGE_ATR, SPIKE_LOOKBACK = 4.0, 2.5, 10
WICK_ATR = 3.0
FLAT_SHARE = 0.25
IST = timezone(timedelta(hours=5, minutes=30))
CIRCUIT_BANDS = (5.0, 10.0, 20.0)


# ---------------------------------------------------------------- hunt-proof stop
def round_step(atr: float) -> float:
    """Psychological round-number spacing for this volatility: the smallest 1 or 5 x 10^k that is at least 3 ATR
    (EURUSD 15m -> 0.005, BTC 15m -> 1000, NIFTY 15m -> 100)."""
    if not atr or atr <= 0:
        return 0.0
    target = 3 * atr
    k = math.floor(math.log10(target))
    for m in (1, 5, 10):
        if m * 10 ** k >= target:
            return m * 10 ** k
    return 10 ** (k + 1)


def hunt_proof_stop(price: float, raw_stop: float, long_: bool, atr: float, pools: list[tuple[Optional[float], str]],
                    buffer_atr: float = 0.3, spread: float = 0.0, avoid: bool = True) -> dict:
    """raw_stop: the structure extreme that invalidates the idea. Returns the stop plus what was avoided."""
    d = 1 if long_ else -1
    buf = max(buffer_atr * atr, 3 * (spread or 0.0))
    stop = raw_stop - d * buf
    step = round_step(atr)
    avoided: list[str] = []
    for _ in range(6 if avoid else 0):  # pushing past one pool can land on the next one
        cands = [(p, nm) for p, nm in pools if p is not None]
        if step:  # the nearest round number on the far side of (stop - buffer)
            r = math.floor((stop + buf) / step) * step if long_ else math.ceil((stop - buf) / step) * step
            cands.append((r, f"round number {r:.6g}"))
        # A pool less than one buffer inside the stop, or just beyond it, gets hunted and the hunt runs through the
        # stop. Moving to (pool - buffer) is always further out, so the stop only ever widens.
        near = [(p, nm) for p, nm in cands
                if (price - p) * d > 0.2 * atr and -buf < (stop - p) * d <= 0.25 * atr and nm not in avoided]
        if not near:
            break
        p, nm = min(near, key=lambda x: x[0] * d)  # the furthest one out
        stop = p - d * buf
        avoided.append(nm)
    return {"stop": stop, "structure": raw_stop, "buffer": buf, "avoided": avoided, "roundStep": step}


# ---------------------------------------------------------------- spikes, wicks, thin markets
def _atr_before(c: list[dict], i: int, p: int = 14) -> Optional[float]:
    w = c[max(1, i - p) : i]
    if len(w) < 5:
        return None
    return mean(max(x["h"], c[j - 1]["c"]) - min(x["l"], c[j - 1]["c"]) for j, x in enumerate(w, start=max(1, i - p)))


def anomalies(c: list[dict], base_sec: int, news_times: Optional[list[int]] = None) -> dict:
    """Unexplained spikes and abnormal wicks over the last few candles, judged against the candles before them."""
    out: dict = {"spike": None, "wick": None, "hasVolume": False}
    n = len(c)
    if n < 60:
        return out
    vols = [float(x.get("v") or 0) for x in c]
    out["hasVolume"] = sum(1 for v in vols[-200:] if v > 0) >= 0.8 * min(200, n)
    news = news_times or []
    pad = 30 * 60_000
    for i in range(n - 1, max(n - SPIKE_LOOKBACK, 50) - 1, -1):
        x = c[i]
        atr = _atr_before(c, i)
        if not atr:
            continue
        rng = x["h"] - x["l"]
        explained = any(x["t"] - pad <= t <= x["t"] + base_sec * 1000 + pad for t in news)
        if out["spike"] is None and out["hasVolume"] and vols[i] > 0 and rng >= SPIKE_RANGE_ATR * atr:
            base = [math.log(v) for v in vols[max(0, i - 110) : i - 10] if v > 0]
            if len(base) >= 30:
                sd = pstdev(base)
                z = (math.log(vols[i]) - mean(base)) / sd if sd else 0.0
                if z >= SPIKE_Z:
                    out["spike"] = {"t": x["t"], "z": z, "rangeAtr": rng / atr, "barsAgo": n - 1 - i,
                                    "up": x["c"] >= x["o"], "news": explained}
        if out["wick"] is None and i >= n - 3:
            upper, lower = x["h"] - max(x["o"], x["c"]), min(x["o"], x["c"]) - x["l"]
            w = max(upper, lower)
            if w >= WICK_ATR * atr:
                out["wick"] = {"t": x["t"], "wickAtr": w / atr, "side": "upper" if upper >= lower else "lower",
                               "barsAgo": n - 1 - i, "news": explained}
    return out


def liquidity(c: list[dict], base_sec: int, min_turnover: Optional[float] = None) -> dict:
    """Average daily traded value (close x volume) over the last week of data, and the share of dead candles."""
    w = c[-200:]
    flat = sum(1 for x in w if x["h"] == x["l"]) / len(w) if w else 0.0
    out = {"flatShare": flat, "turnover": None, "minTurnover": min_turnover, "thin": flat >= FLAT_SHARE}
    if c and min_turnover:
        start = c[-1]["t"] - 7 * 86_400_000
        days: dict[str, float] = {}
        for x in c:
            if x["t"] >= start and x.get("v"):
                k = datetime.fromtimestamp(x["t"] / 1000, timezone.utc).strftime("%Y-%m-%d")
                days[k] = days.get(k, 0.0) + float(x["v"]) * float(x["c"])
        if days:
            # a daily candle holds the whole day; intraday days at the window edges are partial, so use the median
            out["turnover"] = median(days.values())
            out["thin"] = out["thin"] or out["turnover"] < min_turnover
    return out


# ---------------------------------------------------------------- gaps and circuit limits
def gap_risk(c: list[dict], base_sec: int) -> Optional[dict]:
    """Open-vs-previous-close jumps at session breaks (overnight, weekends, halts)."""
    gaps = []
    for a, b in zip(c, c[1:]):
        if base_sec >= 86_400 or b["t"] - a["t"] > 1.5 * base_sec * 1000 + 60_000:
            gaps.append(abs(b["o"] - a["c"]))
    gaps = gaps[-120:]
    if len(gaps) < 5:
        return None
    s = sorted(gaps)
    p90 = s[min(len(s) - 1, int(0.9 * len(s)))]
    ref = c[-1]["c"] or 1
    return {"count": len(gaps), "p90": p90, "max": s[-1], "p90Pct": 100 * p90 / abs(ref), "maxPct": 100 * s[-1] / abs(ref)}


def circuit(c: list[dict]) -> Optional[dict]:
    """Move from the previous Indian session's close, and the nearest standard NSE/BSE price band."""
    if len(c) < 2:
        return None
    day = lambda x: datetime.fromtimestamp(x["t"] / 1000, IST).date()
    today = day(c[-1])
    prev = next((x for x in reversed(c) if day(x) < today), None)
    if not prev or not prev["c"]:
        return None
    move = 100 * (c[-1]["c"] / prev["c"] - 1)
    band = next((b for b in CIRCUIT_BANDS if abs(move) <= b), CIRCUIT_BANDS[-1])
    return {"movePct": move, "prevClose": prev["c"], "band": band, "toBandPct": band - abs(move),
            "near": abs(move) >= 4.0 and band - abs(move) <= 1.0, "at": band - abs(move) <= 0.25}


def market_kind(text: str, spec: dict) -> str:
    """crypto | india_stock | india_index | fx | other: decides which guards apply."""
    from .econcal import _INDIA
    from .orderflow import CRYPTO_SOURCES
    feed = spec.get("feed") or {}
    src, sym = (feed.get("source") or "").lower(), (feed.get("symbol") or "")
    ac = spec.get("assetClass")
    if ac == "crypto" or src in CRYPTO_SOURCES or src == "binance":
        return "crypto"
    if _INDIA.search(f"{text} {sym} {src}"):
        idx = sym.startswith("^") or any(k in f"{text} {sym}".upper() for k in ("NIFTY", "SENSEX")) or ac == "index"
        return "india_index" if idx else "india_stock"
    if ac == "forex" or src in ("oanda", "mt5"):
        return "fx"
    return "other"


TURNOVER_SOURCES = {"yahoo", "binance", "bybit", "okx", "coinbase", "kraken", "upstox", "dhan"}


def min_turnover_for(kind: str, spec: dict, rules: dict) -> Optional[float]:
    """Only where volume means traded quantity (not MT5 tick volume) and the quote currency is known."""
    src = ((spec.get("feed") or {}).get("source") or "").lower()
    if src not in TURNOVER_SOURCES:
        return None
    if kind == "india_stock":
        return float(rules.get("minTurnoverInr") or 0) or None
    if kind == "crypto" or (kind == "other" and src == "yahoo" and "." not in (spec.get("feed") or {}).get("symbol", "")):
        return float(rules.get("minTurnoverUsd") or 0) or None  # suffix-free Yahoo symbols are US-listed (USD)
    return None


def news_times(text: str, override: Optional[list[str]] = None) -> list[int]:
    """Times of this week's High/Medium releases (plus manual events) for this instrument's currencies."""
    from . import econcal
    curs = econcal.currencies_for(text, override)[0]
    return sorted(e["t"] for e in econcal.events() if e["currency"] in curs and e["impact"] in ("High", "Medium"))


def opts_for(text: str, spec: dict, rules: dict, spread: Optional[float] = None) -> dict:
    """Guard options for build_plan from an instrument (or a scanner symbol) and the account rules."""
    kind = market_kind(text, spec)
    return {"kind": kind, "minTurnover": min_turnover_for(kind, spec, rules),
            "stopBufferAtr": float(spec["stopBufferAtr"] if spec.get("stopBufferAtr") is not None
                                   else rules.get("stopBufferAtr", GUARD_DEFAULTS["stopBufferAtr"])),
            "spikeGuard": bool(rules.get("spikeGuard", True)), "spread": spread,
            "newsTimes": news_times(text, spec.get("newsCurrencies"))}


# Typical per-side cost (% of price: half the spread plus commission) for instruments without a fee in Setup.
# The account fee (default 0.05 %, a stock-broker figure) is ~10x too high for gold or major FX and would wrongly
# fail every short-timeframe setup on the after-cost R:R gate.
MARKET_FEES = [(r"XAU|GOLD|GC=F", 0.006), (r"XAG|SILVER|SI=F", 0.02)]
KIND_FEES = {"fx": 0.005, "crypto": 0.075, "india_stock": 0.03, "india_index": 0.01}


def default_fee(text: str, spec: dict, account_fee: float) -> float:
    import re
    if spec.get("feePct") is not None:
        return float(spec["feePct"])
    up = f"{text} {(spec.get('feed') or {}).get('symbol', '')}".upper()
    for pat, fee in MARKET_FEES:
        if re.search(pat, up):
            return fee
    return KIND_FEES.get(market_kind(text, spec), float(account_fee))
