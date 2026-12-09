"""Price-data hygiene. Screen-scraped prices (the browser extension) occasionally read the wrong number for a moment:
another instrument's quote, the day's change ("-17.09"), a volume figure, a half-rendered value. One such tick
inside a candle is enough to put a 47,668 high on a 3,764 gold chart, and every level the engine derives from the
history (structure, liquidity targets, ATR, stops) is then garbage.

clean_candles() compares every candle with the median close of its neighbours. A close or open far away from it is
a bad reading and the candle is dropped. A wick far away from it (one bad tick inside an otherwise fine candle) is
clipped back to the body. "Far" adapts to the instrument: max(MIN_TOL, K x the median candle-to-candle move), so
crypto's normal volatility is never mistaken for an error.
"""
from __future__ import annotations

import math
from statistics import median

WIN = 10           # neighbours on each side
MIN_TOL = 0.04     # never flag moves under 4 %
K = 40             # ... or under 40x the typical candle-to-candle move


def _ok(x) -> bool:
    return isinstance(x, (int, float)) and math.isfinite(x) and x > 0


def tolerance(closes: list[float], candles: list[dict] = ()) -> float:
    """Typical move = the larger of the median close-to-close change and the median candle range."""
    rets = [abs(b / a - 1) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    typical = median(rets) if rets else 0.0
    rngs = [(c["h"] - c["l"]) / c["c"] for c in candles if c.get("c")]
    if rngs:
        typical = max(typical, median(rngs) / 2)
    return max(MIN_TOL, K * typical)


def clean_candles(candles: list[dict]) -> tuple[list[dict], list[int], int]:
    """Returns (clean candles, timestamps of dropped candles, number of clipped wicks).
    A candle is a bad reading only if it is far from BOTH the candles before it and the candles after it: a real
    crash or level shift agrees with what follows; a bad tick agrees with nothing. The newest candles have no
    "after" yet, so they are judged on the candles before with 3x the tolerance (gross errors only)."""
    good = [c for c in candles if all(_ok(c.get(k)) for k in ("o", "h", "l", "c"))]
    dropped = [c["t"] for c in candles if not all(_ok(c.get(k)) for k in ("o", "h", "l", "c"))]
    n = len(good)
    if n < 5:
        return good, dropped, 0
    closes = [c["c"] for c in good]
    tol = tolerance(closes, good)
    out, clipped = [], 0
    for i, c in enumerate(good):
        left, right = closes[max(0, i - WIN) : i], closes[i + 1 : i + 1 + WIN]
        refs = []
        if len(left) >= 3:
            refs.append(median(left))
        if len(right) >= 3:
            refs.append(median(right))
        if not refs:
            out.append(c)
            continue
        t = tol if len(right) >= 3 else 3 * tol

        def near(x):
            return any(r * (1 - t) <= x <= r * (1 + t) for r in refs)

        if not near(c["c"]):
            dropped.append(c["t"])
            continue
        hi, lo = max(refs) * (1 + t), min(refs) * (1 - t)
        o = c["o"]
        if not near(o):  # a bad first tick: the candle opened where the previous one closed
            o, clipped = (out[-1]["c"] if out else c["c"]), clipped + 1
            c = {**c, "o": o}
        h, l = c["h"], c["l"]
        top, bot = max(c["o"], c["c"]), min(c["o"], c["c"])
        if h > hi or h < top:
            h, clipped = top, clipped + 1
        if l < lo or l > bot:
            l, clipped = bot, clipped + 1
        out.append(c if (h == c["h"] and l == c["l"]) else {**c, "h": h, "l": l})
    return out, dropped, clipped


INGEST_MIN_TOL = 0.15   # at ingest only gross errors are rejected (another instrument's price, a % change)


def filter_incoming(new: list[dict], recent_closes: list[float]) -> tuple[list[dict], list[dict]]:
    """At ingest: reject incoming candles that are grossly inconsistent with the stored history.
    Returns (accepted, rejected). With no stored history, the batch is judged on its own."""
    ref_series = [c for c in recent_closes if _ok(c)][-50:]
    batch = [c for c in new if all(_ok(c.get(k)) for k in ("o", "h", "l", "c"))]
    bad = [c for c in new if not all(_ok(c.get(k)) for k in ("o", "h", "l", "c"))]
    if not ref_series:
        cleaned, _, _ = clean_candles(batch)
        keep_t = {c["t"] for c in cleaned}
        return cleaned, bad + [c for c in batch if c["t"] not in keep_t]
    tol = max(INGEST_MIN_TOL, 3 * tolerance(ref_series))
    series = list(ref_series)
    ok, rej = [], bad
    for c in batch:
        ref = median(series[-21:])
        lo, hi = ref * (1 - tol), ref * (1 + tol)
        if lo <= c["c"] <= hi and lo <= c["o"] <= hi:
            top, bot = max(c["o"], c["c"]), min(c["o"], c["c"])
            ok.append({**c, "h": c["h"] if c["h"] <= hi else top, "l": c["l"] if c["l"] >= lo else bot})
            series.append(c["c"])
        else:
            rej.append(c)
    return ok, rej
