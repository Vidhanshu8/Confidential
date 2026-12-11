"""Investing tab: WHEN to buy a long-term holding, on weekly and daily candles.

Fundamentals (fundamentals.py) answer "is this a good business at a good price?". This module answers "is now a good
time to buy it?", the way position investors time entries:

  * TREND (weekly): price vs its 30-week average and that average's slope, plus weekly swing structure
    (higher lows). Up = "stage 2" (the only stage long-term money is added in); down = "stage 4" (stay out, however
    cheap it looks); sideways = a base (buy the breakout, or the bottom of the base).
  * STRENGTH: 6- and 12-month return against the market index (NIFTY for Indian stocks). Leaders keep leading.
  * EXTENSION: how far price is stretched above its 50-day / 200-day averages. Buying stretched moves buys the top
    of the next pullback.
  * BUY ZONE: where an uptrend usually pulls back to: between the 50-day average and the 30-week average.
  * PLAN: three tranches through the zone, a weekly-close level where the thesis is wrong, the target at intrinsic
    value (or the 52-week high when there is none).

The trading tab's intraday logic never applies here, and this never feeds the intraday engine.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

EXT_200 = 30.0       # % above the 200-day average that counts as stretched
EXT_50 = 12.0        # % above the 50-day average that counts as stretched
RS_LEAD = 0.0        # % points vs the index over 6 months a leader must beat


def _sma(xs: list[float], n: int) -> Optional[float]:
    return sum(xs[-n:]) / n if len(xs) >= n else None


def weekly(daily: list[dict]) -> list[dict]:
    """Daily OHLC -> weekly (ISO weeks), each stamped with its first day."""
    out: list[dict] = []
    key = None
    for c in daily:
        k = datetime.fromtimestamp(c["t"] / 1000, timezone.utc).isocalendar()[:2]
        h, l = c.get("h", c["c"]), c.get("l", c["c"])
        if k != key:
            out.append({"t": c["t"], "o": c.get("o", c["c"]), "h": h, "l": l, "c": c["c"]})
            key = k
        else:
            w = out[-1]
            w["h"], w["l"], w["c"] = max(w["h"], h), min(w["l"], l), c["c"]
    return out


def swing_lows(bars: list[dict], k: int = 2) -> list[dict]:
    return [b for i, b in enumerate(bars[k:-k], k)
            if all(b["l"] <= bars[j]["l"] for j in range(i - k, i + k + 1))]


def swing_highs(bars: list[dict], k: int = 2) -> list[dict]:
    return [b for i, b in enumerate(bars[k:-k], k)
            if all(b["h"] >= bars[j]["h"] for j in range(i - k, i + k + 1))]


def _ret(cs: list[dict], days: int) -> Optional[float]:
    """% return over the last `days` calendar days."""
    if not cs:
        return None
    since = cs[-1]["t"] - days * 86_400_000
    base = next((c for c in cs if c["t"] >= since), None)
    return 100 * (cs[-1]["c"] / base["c"] - 1) if base and base["c"] and base["t"] < cs[-1]["t"] else None


def analyze(daily: list[dict], bench: Optional[list[dict]] = None, bench_label: str = "the index",
            fund: Optional[dict] = None, price: Optional[float] = None) -> dict:
    """daily: OHLC daily candles (oldest first), ideally 2+ years. fund: fundamentals.analyze_stock output."""
    if len(daily) < 220:
        return {"ok": False, "error": f"need about a year of daily prices for the timing read ({len(daily)} days)"}
    px = float(price or daily[-1]["c"])
    closes = [c["c"] for c in daily]
    wk = weekly(daily)
    wc = [w["c"] for w in wk]
    ma50, ma200 = _sma(closes, 50), _sma(closes, 200)
    w30, w30_prev = _sma(wc, 30), _sma(wc[:-5], 30)
    lows = [x for x in swing_lows(wk[-60:])]
    highs = [x for x in swing_highs(wk[-60:])]
    hl = len(lows) >= 2 and lows[-1]["l"] > lows[-2]["l"]
    lh = len(highs) >= 2 and highs[-1]["h"] < highs[-2]["h"]
    rising = w30 is not None and w30_prev is not None and w30 > w30_prev * 1.002
    falling = w30 is not None and w30_prev is not None and w30 < w30_prev * 0.998
    if w30 and px > w30 and rising and not lh:
        trend, stage = "up", "Stage 2 uptrend"
    elif w30 and px < w30 and falling and not hl:
        trend, stage = "down", "Stage 4 downtrend"
    else:
        trend, stage = "sideways", "base / topping (sideways)"
    year = [w for w in wk if w["t"] >= wk[-1]["t"] - 365 * 86_400_000]
    hi52, lo52 = max(w["h"] for w in year), min(w["l"] for w in year)
    base_hi = max(w["c"] for w in wk[-27:-1])   # the prior 26 weeks: a breakout is a close above them

    ext200 = 100 * (px / ma200 - 1) if ma200 else None
    ext50 = 100 * (px / ma50 - 1) if ma50 else None
    extended = (ext200 is not None and ext200 > EXT_200) or (ext50 is not None and ext50 > EXT_50)

    rs = None
    if bench:
        r6, b6, r12, b12 = _ret(daily, 182), _ret(bench, 182), _ret(daily, 365), _ret(bench, 365)
        if r6 is not None and b6 is not None:
            rs = {"r6": r6, "b6": b6, "d6": r6 - b6, "r12": r12, "b12": b12,
                  "d12": (r12 - b12) if r12 is not None and b12 is not None else None, "index": bench_label}

    anchors = [x for x in (ma50, w30) if x is not None] or [px]
    zone = {"lo": min(anchors) * 0.98, "hi": max(anchors) * 1.02}
    below = [x["l"] for x in reversed(lows) if x["l"] < min(px, zone["lo"])]
    thesis = below[0] if below else (w30 or ma200 or px) * 0.92
    thesis_why = ("the last weekly higher low" if below else "8% under the 30-week average")
    iv = ((fund or {}).get("value") or {}).get("intrinsic")
    buy_below = ((fund or {}).get("value") or {}).get("buyBelow")
    target = iv if iv and iv > px else hi52 if hi52 > px else None
    tr = [zone["hi"], (zone["hi"] + zone["lo"]) / 2, zone["lo"]]

    in_zone = zone["lo"] <= px <= zone["hi"] * 1.01
    if trend == "down":
        timing, why = "AVOID", (f"{stage}: price {px:,.2f} is under a falling 30-week average {w30:,.2f}. Long-term "
                                "money waits for the trend to turn (a base, then a weekly close back above it).")
    elif trend == "sideways":
        timing, why = "WAIT", (f"{stage}: no trend yet. Buy a weekly close above the base high {base_hi:,.2f}, or the "
                               f"bottom of the base near {zone['lo']:,.2f}.")
    elif in_zone or px < zone["lo"]:
        timing, why = "BUY", (f"{stage}, and price is in the buy zone {zone['lo']:,.2f}-{zone['hi']:,.2f} (50-day / "
                              "30-week averages): the pullback an uptrend offers.")
    elif extended:
        timing, why = "WAIT", (f"{stage} but stretched ({ext200:+.0f}% over the 200-day, {ext50:+.0f}% over the 50-day). "
                               f"Wait for a pullback into {zone['lo']:,.2f}-{zone['hi']:,.2f}.")
    else:
        timing, why = "STARTER", (f"{stage}, above the zone but not stretched: a first third now is fine; add the rest "
                                  f"in {zone['lo']:,.2f}-{zone['hi']:,.2f}.")
    leader = rs is not None and rs["d6"] > RS_LEAD
    checks = [
        {"label": "Weekly trend up (above a rising 30-week average)", "ok": trend == "up",
         "detail": f"30-week avg {w30:,.2f} ({'rising' if rising else 'falling' if falling else 'flat'}); {stage}" if w30 else "not enough weeks"},
        {"label": "Weekly higher lows", "ok": hl if len(lows) >= 2 else None,
         "detail": (f"last weekly lows {lows[-2]['l']:,.2f} → {lows[-1]['l']:,.2f}" if len(lows) >= 2 else "too few swings")},
        {"label": "Above the 200-day average", "ok": ma200 is not None and px > ma200,
         "detail": f"200-day {ma200:,.2f}, 50-day {ma50:,.2f}" if ma200 else "not enough days"},
        {"label": f"Stronger than {bench_label} over 6 months", "ok": leader if rs else None,
         "detail": (f"{rs['r6']:+.1f}% vs {rs['b6']:+.1f}% (12 m: {rs['r12']:+.1f}% vs {rs['b12']:+.1f}%)"
                    if rs and rs["r12"] is not None else f"{rs['r6']:+.1f}% vs {rs['b6']:+.1f}%" if rs else "index not available")},
        {"label": "Not stretched (≤30% over the 200-day, ≤12% over the 50-day)", "ok": not extended,
         "detail": f"{ext200:+.1f}% / {ext50:+.1f}%" if ext200 is not None and ext50 is not None else "–"},
        {"label": "In or below the buy zone", "ok": in_zone or px < zone["lo"],
         "detail": f"zone {zone['lo']:,.2f}-{zone['hi']:,.2f}, price {px:,.2f}"},
    ]
    return {"ok": True, "price": px, "trend": trend, "stage": stage, "timing": timing, "why": why, "checks": checks,
            "ma50": ma50, "ma200": ma200, "w30": w30, "hi52": hi52, "lo52": lo52, "baseHigh": base_hi,
            "ext200": ext200, "ext50": ext50, "rs": rs, "zone": zone, "inZone": in_zone,
            "tranches": [{"n": i + 1, "price": p, "part": "1/3"} for i, p in enumerate(tr)],
            "thesisStop": thesis, "thesisWhy": f"a weekly close below {thesis:,.2f} ({thesis_why})",
            "buyBelow": buy_below, "target": target, "targetWhy": "intrinsic value" if iv and iv > px else "the 52-week high" if target else None,
            "weeks": [{"t": w["t"], "c": w["c"]} for w in wk[-104:]]}


COMBINED = {
    # (fundamentals verdict group, timing) -> (verdict, action)
    ("good", "BUY"): ("BUY NOW", "Good business at a fair or cheap price, in an uptrend, inside the buy zone. Buy in three tranches."),
    ("good", "STARTER"): ("BUY A STARTER", "Good business in an uptrend. Buy the first third now; add the rest in the buy zone."),
    ("good", "WAIT"): ("GOOD BUSINESS, WAIT", "The business qualifies but the timing doesn't yet. Wait for the buy zone / breakout."),
    ("good", "AVOID"): ("GOOD BUSINESS, DOWNTREND", "Cheap can get cheaper: wait for the downtrend to end before buying."),
}


def combine(fund_verdict: Optional[str], t: dict) -> dict:
    """The Investing tab's final word: fundamentals first (what to own), then timing (when to buy it)."""
    if not t.get("ok"):
        return {"verdict": fund_verdict or "–", "action": "Timing read unavailable: " + (t.get("error") or "no prices")}
    fv = (fund_verdict or "").upper()
    if fv in ("INVEST", "ACCUMULATE"):
        v, a = COMBINED[("good", t["timing"])]
        return {"verdict": v, "action": a}
    if fv == "WATCHLIST":
        return {"verdict": "WATCHLIST", "action": "Good business, but the price is above the valuation buy level. "
                                                  f"Timing: {t['timing'].lower()} ({t['stage']})."}
    if fv.startswith("HOLD"):
        return {"verdict": "HOLD / WATCH", "action": f"Average fundamentals: small positions only. Timing: {t['timing'].lower()}."}
    if fv == "AVOID":
        return {"verdict": "AVOID", "action": "Fundamentals rule it out, whatever the chart does."}
    return {"verdict": t["timing"], "action": "No fundamentals yet: timing only. " + t["why"]}
