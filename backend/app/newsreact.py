"""How does THIS instrument react to THIS release? Measured from your own candles.

For every stored calendar event that affects the instrument's currencies and falls inside its candle
history, we take the last close before the release and measure the move and the range after 15 min, 1 h and
4 h, in ATR multiples (so results compare across volatility regimes). Grouped by release title.

Actual vs forecast: Forex Factory's free feed has no "actual" values, so the surprise split only appears
for events where an actual was entered (manual events, or a feed that provides it).
"""
from __future__ import annotations

import bisect
import re
from typing import Optional

HORIZONS = [(15, "15m"), (60, "1h"), (240, "4h")]


def _num(x: Optional[str]) -> Optional[float]:
    if x is None:
        return None
    m = re.match(r"^\s*([-+]?\d+(?:\.\d+)?)\s*([KMBT%]?)", str(x).replace(",", ""))
    if not m:
        return None
    mult = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}.get(m.group(2), 1)
    return float(m.group(1)) * mult


def _atr(cs: list[dict], i: int, p: int = 14) -> Optional[float]:
    idx = range(max(1, i - p + 1), i + 1)
    if len(idx) < 5:
        return None
    trs = [max(cs[j]["h"] - cs[j]["l"], abs(cs[j]["h"] - cs[j - 1]["c"]), abs(cs[j]["l"] - cs[j - 1]["c"])) for j in idx]
    return (sum(trs) / len(trs)) or None


def reactions(candles: list[dict], base_sec: int, events: list[dict], currencies: list[str],
              impacts=("High", "Medium")) -> dict:
    hz = [(m, lbl) for m, lbl in HORIZONS if m * 60 >= base_sec]
    if not candles or not hz:
        return {"byEvent": [], "recent": [], "horizons": [lbl for _, lbl in hz],
                "note": "Needs intraday candles (1 h or shorter) to measure release reactions."}
    ts = [c["t"] for c in candles]
    step = base_sec * 1000
    rows = []
    for e in events:
        if e["currency"] not in currencies or e["impact"] not in impacts:
            continue
        i0 = bisect.bisect_right(ts, e["t"] - step) - 1  # last candle closed by the release time
        if i0 < 15 or ts[-1] < e["t"] + hz[0][0] * 60_000:
            continue
        if e["t"] - (ts[i0] + step) > 2 * step:  # market closed / gap around the release
            continue
        atr = _atr(candles, i0)
        if not atr:
            continue
        pre = candles[i0]["c"]
        r = {"t": e["t"], "title": e["title"], "currency": e["currency"], "impact": e["impact"],
             "forecast": e.get("forecast"), "actual": e.get("actual"), "previous": e.get("previous")}
        for mins, lbl in hz:
            end_t = e["t"] + mins * 60_000
            j = bisect.bisect_right(ts, end_t - step) - 1
            if j <= i0 or ts[-1] < end_t - step:
                continue
            w = candles[i0 + 1: j + 1]
            r[lbl] = {"move": (candles[j]["c"] - pre) / atr, "range": (max(c["h"] for c in w) - min(c["l"] for c in w)) / atr}
        a, f = _num(e.get("actual")), _num(e.get("forecast"))
        r["surprise"] = None if a is None or f is None or a == f else (1 if a > f else -1)
        rows.append(r)
    groups: dict[tuple, list] = {}
    for r in rows:
        groups.setdefault((r["currency"], r["title"]), []).append(r)
    main = next((lbl for m, lbl in hz if m == 60), hz[0][1])
    by = []
    for (ccy, title), rs in groups.items():
        g = {"currency": ccy, "title": title, "count": len(rs), "lastT": max(r["t"] for r in rs)}
        for _, lbl in hz:
            xs = [r[lbl] for r in rs if lbl in r]
            if xs:
                g[lbl] = {"avgAbsMove": sum(abs(x["move"]) for x in xs) / len(xs),
                          "avgRange": sum(x["range"] for x in xs) / len(xs),
                          "maxRange": max(x["range"] for x in xs),
                          "upPct": 100 * sum(1 for x in xs if x["move"] > 0) / len(xs)}
        sur = [r for r in rs if r["surprise"] and main in r]
        if sur:  # does a beat (actual > forecast) move price up?
            g["surpriseAgreementPct"] = 100 * sum(1 for r in sur if r["surprise"] * r[main]["move"] > 0) / len(sur)
            g["surpriseSamples"] = len(sur)
        by.append(g)
    by.sort(key=lambda g: -(g.get(main) or {}).get("avgRange", 0))
    return {"byEvent": by, "recent": sorted(rows, key=lambda r: -r["t"])[:15], "horizons": [lbl for _, lbl in hz],
            "measured": len(rows), "unit": "ATR", "note": None if rows else
            "No stored releases overlap this instrument's candles yet. Calendar history accumulates from now on."}


def typical_for(reacts: dict, title: str, currency: str) -> Optional[dict]:
    return next((g for g in reacts["byEvent"] if g["title"] == title and g["currency"] == currency), None)
