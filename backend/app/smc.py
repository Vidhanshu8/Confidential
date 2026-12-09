"""Smart Money Concepts / ICT primitives, computed from OHLC(V) candles.

Everything here is causal: a swing pivot needs `n` candles on its right before it is "confirmed", and all
events are recorded at the candle where they become knowable. That keeps backtests honest (no look-ahead).

Concepts implemented
  * Swing highs / lows (fractals)              * Market structure: BOS (continuation) and CHoCH (reversal)
  * Order blocks (last opposite candle before the impulse that broke structure), with invalidation
  * Fair value gaps (3-candle imbalances), with fill tracking
  * Liquidity: resting buy-side / sell-side liquidity at untaken swings, equal highs / lows, and sweeps
  * Dealing range: premium / discount / equilibrium and the OTE (62-79%) retracement zone
  * ICT kill zones and Silver Bullet hours (New York time)
  * Breaker blocks (an order block price closed through: it flips sides), inverse FVGs (a gap price closed through:
    it flips sides), balanced price ranges (overlap of a bullish and a bearish FVG), unicorns (breaker + FVG overlap),
    consequent encroachment (50% of an FVG) and displacement (the break came from a large-bodied candle / left an FVG)
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

# (name, start minute-of-day, end minute-of-day) in New York time
KILL_ZONES = [
    ("Asian session", 20 * 60, 24 * 60),
    ("London kill zone", 2 * 60, 5 * 60),
    ("New York AM kill zone", 7 * 60, 10 * 60),
    ("New York PM session", 13 * 60 + 30, 16 * 60),
]


def kill_zone(t_ms: int) -> Optional[str]:
    d = datetime.fromtimestamp(t_ms / 1000, tz=timezone.utc).astimezone(NY)
    m = d.hour * 60 + d.minute
    for name, a, b in KILL_ZONES:
        if a <= m < b:
            return name
    return None


def swings(h: list[float], l: list[float], n: int = 2) -> tuple[list[int], list[int]]:
    """Fractal pivots. A swing high at i: higher than the n candles on each side (ties on the left allowed)."""
    hi, lo = [], []
    for i in range(n, len(h) - n):
        if all(h[i] >= h[j] for j in range(i - n, i)) and all(h[i] > h[j] for j in range(i + 1, i + n + 1)):
            hi.append(i)
        if all(l[i] <= l[j] for j in range(i - n, i)) and all(l[i] < l[j] for j in range(i + 1, i + n + 1)):
            lo.append(i)
    return hi, lo


def analyze_smc(candles: list[dict], atr: list[Optional[float]], n: int = 2) -> dict:
    """Run every SMC detector over the candles. Returns events, active zones and the current context."""
    N = len(candles)
    o = [c["o"] for c in candles]
    h = [c["h"] for c in candles]
    l = [c["l"] for c in candles]
    cl = [c["c"] for c in candles]
    t = [c["t"] for c in candles]
    out = {
        "trend": None, "events": [], "orderBlocks": [], "fvgs": [], "sweeps": [],
        "bsl": [], "ssl": [], "equalHighs": [], "equalLows": [], "range": None,
        "swingHighs": [], "swingLows": [], "breakers": [], "ifvgs": [], "bprs": [], "unicorns": [],
    }
    if N < 2 * n + 3:
        return out

    sh, sl = swings(h, l, n)
    out["swingHighs"] = [{"t": t[i], "price": h[i]} for i in sh[-20:]]
    out["swingLows"] = [{"t": t[i], "price": l[i]} for i in sl[-20:]]
    confirm_hi = {i + n: i for i in sh}  # candle index at which the pivot becomes known
    confirm_lo = {i + n: i for i in sl}

    trend: Optional[str] = None
    last_hi: Optional[int] = None
    last_lo: Optional[int] = None
    hi_broken = lo_broken = True
    events: list[dict] = []
    obs: list[dict] = []
    fvgs: list[dict] = []
    sweeps: list[dict] = []
    known_hi: list[int] = []  # confirmed swing highs, for liquidity / sweeps
    known_lo: list[int] = []
    taken_hi: set[int] = set()
    taken_lo: set[int] = set()
    # Invalidated order blocks and filled FVGs never come back, so only active zones are re-checked each candle
    # (keeps the scan linear instead of quadratic in the number of zones ever formed).
    live_obs: list[dict] = []
    live_fvgs: list[dict] = []
    breakers: list[dict] = []   # flipped order blocks, still respected
    ifvgs: list[dict] = []      # flipped FVGs, still respected
    body = [abs(cl[i] - o[i]) for i in range(N)]

    def disp(i: int) -> bool:
        """Displacement candle: a large body (>= 1.2 ATR) that fills most of its range."""
        a_i = atr[i] or 0.0
        rng = h[i] - l[i]
        return bool(a_i) and body[i] >= 1.2 * a_i and rng > 0 and body[i] >= 0.6 * rng

    for k in range(N):
        if k in confirm_hi:
            last_hi, hi_broken = confirm_hi[k], False
            known_hi.append(confirm_hi[k])
        if k in confirm_lo:
            last_lo, lo_broken = confirm_lo[k], False
            known_lo.append(confirm_lo[k])
        a = atr[k] or 0.0

        # --- liquidity sweeps: wick through an untaken swing, close back inside ---
        for j in known_hi[-12:]:
            if j not in taken_hi and j < k and h[k] > h[j]:
                taken_hi.add(j)
                if cl[k] < h[j]:
                    sweeps.append({"t": t[k], "i": k, "dir": "bear", "level": h[j], "text": "Buy-side liquidity swept"})
        for j in known_lo[-12:]:
            if j not in taken_lo and j < k and l[k] < l[j]:
                taken_lo.add(j)
                if cl[k] > l[j]:
                    sweeps.append({"t": t[k], "i": k, "dir": "bull", "level": l[j], "text": "Sell-side liquidity swept"})

        # --- structure breaks (on close) ---
        if last_hi is not None and not hi_broken and cl[k] > h[last_hi]:
            kind = "CHoCH" if trend == "bear" else "BOS"
            trend, hi_broken = "bull", True
            ev = {"t": t[k], "i": k, "type": kind, "dir": "bull", "level": h[last_hi], "fromT": t[last_hi],
                  "displacement": any(disp(j) and cl[j] > o[j] for j in range(max(0, k - 2), k + 1))
                  or any(g["dir"] == "bull" and g["i"] >= k - 3 for g in fvgs[-4:])}
            events.append(ev)
            ob = _order_block(k, last_hi, "bull", o, h, l, cl, t)
            if ob:
                ob["event"] = kind
                obs.append(ob)
                live_obs.append(ob)
        if last_lo is not None and not lo_broken and cl[k] < l[last_lo]:
            kind = "CHoCH" if trend == "bull" else "BOS"
            trend, lo_broken = "bear", True
            ev = {"t": t[k], "i": k, "type": kind, "dir": "bear", "level": l[last_lo], "fromT": t[last_lo],
                  "displacement": any(disp(j) and cl[j] < o[j] for j in range(max(0, k - 2), k + 1))
                  or any(g["dir"] == "bear" and g["i"] >= k - 3 for g in fvgs[-4:])}
            events.append(ev)
            ob = _order_block(k, last_lo, "bear", o, h, l, cl, t)
            if ob:
                ob["event"] = kind
                obs.append(ob)
                live_obs.append(ob)

        # --- fair value gaps ---
        if k >= 2:
            min_gap = max(a * 0.05, abs(cl[k]) * 1e-5)
            if l[k] - h[k - 2] > min_gap:
                lo_, hi_ = h[k - 2], l[k]
                fvgs.append({"t": t[k - 1], "i": k - 1, "dir": "bull", "lo": lo_, "hi": hi_, "filled": False,
                             "lo0": lo_, "hi0": hi_, "ce": (lo_ + hi_) / 2, "displacement": disp(k - 1)})
                live_fvgs.append(fvgs[-1])
            elif l[k - 2] - h[k] > min_gap:
                lo_, hi_ = h[k], l[k - 2]
                fvgs.append({"t": t[k - 1], "i": k - 1, "dir": "bear", "lo": lo_, "hi": hi_, "filled": False,
                             "lo0": lo_, "hi0": hi_, "ce": (lo_ + hi_) / 2, "displacement": disp(k - 1)})
                live_fvgs.append(fvgs[-1])

        # --- mitigation / invalidation of existing zones by this candle ---
        dead = False
        for z in live_obs:
            if z["invalid"] or k <= z["formedI"]:
                continue
            if z["dir"] == "bull":
                if cl[k] < z["lo"]:
                    z["invalid"] = True
                    breakers.append({"t": z["t"], "i": z["i"], "formedI": k, "brokenT": t[k], "dir": "bear",
                                     "lo": z["lo"], "hi": z["hi"], "invalid": False, "tested": 0})
                elif l[k] <= z["hi"]:
                    z["tested"] += 1 if l[k - 1] > z["hi"] else 0
            else:
                if cl[k] > z["hi"]:
                    z["invalid"] = True
                    breakers.append({"t": z["t"], "i": z["i"], "formedI": k, "brokenT": t[k], "dir": "bull",
                                     "lo": z["lo"], "hi": z["hi"], "invalid": False, "tested": 0})
                elif h[k] >= z["lo"]:
                    z["tested"] += 1 if h[k - 1] < z["lo"] else 0
            dead = dead or z["invalid"]
        if dead:
            live_obs = [z for z in live_obs if not z["invalid"]]
        filled = False
        for g in live_fvgs:
            if g["filled"] or g["i"] + 1 >= k:
                continue
            if g["dir"] == "bull" and l[k] < g["hi"]:
                g["hi"] = max(g["lo"], l[k])
                g["filled"] = l[k] <= g["lo"]
                if cl[k] < g["lo0"]:
                    ifvgs.append({"t": g["t"], "i": g["i"], "formedI": k, "brokenT": t[k], "dir": "bear",
                                  "lo": g["lo0"], "hi": g["hi0"], "invalid": False})
            elif g["dir"] == "bear" and h[k] > g["lo"]:
                g["lo"] = min(g["hi"], h[k])
                g["filled"] = h[k] >= g["hi"]
                if cl[k] > g["hi0"]:
                    ifvgs.append({"t": g["t"], "i": g["i"], "formedI": k, "brokenT": t[k], "dir": "bull",
                                  "lo": g["lo0"], "hi": g["hi0"], "invalid": False})
            filled = filled or g["filled"]
        if filled:
            live_fvgs = [g for g in live_fvgs if not g["filled"]]
        for z in breakers[-12:] + ifvgs[-12:]:
            if z["invalid"] or k <= z["formedI"]:
                continue
            if (z["dir"] == "bull" and cl[k] < z["lo"]) or (z["dir"] == "bear" and cl[k] > z["hi"]):
                z["invalid"] = True
            elif z.get("tested") is not None and (l[k] <= z["hi"] if z["dir"] == "bull" else h[k] >= z["lo"]):
                z["tested"] += 1

    price = cl[-1]
    last_atr = next((x for x in reversed(atr) if x), 0.0) or (max(h[-20:]) - min(l[-20:])) / 10 or 1e-9

    out["trend"] = trend
    out["events"] = events[-12:]
    out["sweeps"] = sweeps[-8:]
    out["orderBlocks"] = [z for z in obs if not z["invalid"]][-6:]
    out["fvgs"] = [g for g in fvgs if not g["filled"]][-8:]
    out["breakers"] = [z for z in breakers if not z["invalid"]][-6:]
    out["ifvgs"] = [z for z in ifvgs if not z["invalid"]][-6:]
    out["bprs"] = _bprs(fvgs[-40:], cl)
    out["unicorns"] = [{"t": b["t"], "i": b["i"], "dir": b["dir"], "lo": max(b["lo"], g["lo"]),
                        "hi": min(b["hi"], g["hi"]), "invalid": False}
                       for b in out["breakers"] for g in out["fvgs"]
                       if g["dir"] == b["dir"] and g["i"] >= b["i"] and min(b["hi"], g["hi"]) > max(b["lo"], g["lo"])][-4:]

    # Resting liquidity: untaken swing highs above / lows below price, nearest first.
    out["bsl"] = sorted({h[j] for j in known_hi if j not in taken_hi and h[j] > price})[:5]
    out["ssl"] = sorted({l[j] for j in known_lo if j not in taken_lo and l[j] < price}, reverse=True)[:5]
    tol = last_atr * 0.15
    out["equalHighs"] = _equal_levels([h[j] for j in known_hi[-15:] if j not in taken_hi], tol)
    out["equalLows"] = _equal_levels([l[j] for j in known_lo[-15:] if j not in taken_lo], tol)

    # Dealing range = the current impulse leg. Bullish: last swing low -> highest high since it.
    # Bearish: last swing high -> lowest low since it. (Using "last swing high vs last swing low" breaks in
    # steep trends where the newest swing low sits above the previous swing high.)
    if sh and sl:
        if trend == "bull":
            rl = l[sl[-1]]
            rh = max(h[sl[-1]:])
        elif trend == "bear":
            rh = h[sh[-1]]
            rl = min(l[sh[-1]:])
        else:
            rh, rl = max(h[sh[-1]], h[sl[-1]]), min(l[sl[-1]], l[sh[-1]])
        if rh > rl:
            eq = (rh + rl) / 2
            span = rh - rl
            out["range"] = {
                "high": rh, "low": rl, "eq": eq,
                "zone": "premium" if price > eq else "discount",
                "pos": (price - rl) / span,  # 0 = range low, 1 = range high
                # OTE bands: a long retraces to 62-79% of the up-leg, a short rallies to 62-79% of the down-leg
                "oteLong": [rh - 0.79 * span, rh - 0.62 * span],
                "oteShort": [rl + 0.62 * span, rl + 0.79 * span],
            }
    return out


def _order_block(k, swing_i, direction, o, h, l, cl, t) -> Optional[dict]:
    """Last opposite-colour candle before the impulse leg that broke structure at candle k."""
    if direction == "bull":
        start = min(range(swing_i, k + 1), key=lambda i: l[i])  # origin of the up-leg
        for j in range(start, max(start - 10, -1), -1):
            if cl[j] < o[j]:
                return {"t": t[j], "i": j, "formedI": k, "dir": "bull", "lo": l[j], "hi": h[j], "invalid": False, "tested": 0}
    else:
        start = max(range(swing_i, k + 1), key=lambda i: h[i])
        for j in range(start, max(start - 10, -1), -1):
            if cl[j] > o[j]:
                return {"t": t[j], "i": j, "formedI": k, "dir": "bear", "lo": l[j], "hi": h[j], "invalid": False, "tested": 0}
    return None


def silver_bullet(t_ms: int) -> Optional[str]:
    """ICT Silver Bullet hours (New York time): 03-04, 10-11 and 14-15. An FVG entry inside one is the model."""
    d = datetime.fromtimestamp(t_ms / 1000, tz=timezone.utc).astimezone(NY)
    return {3: "London Silver Bullet (03-04 NY)", 10: "AM Silver Bullet (10-11 NY)",
            14: "PM Silver Bullet (14-15 NY)"}.get(d.hour)


def _bprs(fvgs: list[dict], cl: list[float]) -> list[dict]:
    """Balanced price range: a later FVG overlapping an earlier opposite one. Its side is the later gap's; it is dead
    once a candle closes through it against that side."""
    out = []
    for i, a in enumerate(fvgs):
        for b in fvgs[i + 1:]:
            if b["dir"] == a["dir"] or b["i"] - a["i"] > 30:
                continue
            lo, hi = max(a["lo0"], b["lo0"]), min(a["hi0"], b["hi0"])
            if hi <= lo:
                continue
            after = cl[b["i"] + 2:]
            dead = any(x < lo for x in after) if b["dir"] == "bull" else any(x > hi for x in after)
            if not dead:
                out.append({"t": b["t"], "i": b["i"], "dir": b["dir"], "lo": lo, "hi": hi, "invalid": False})
    return out[-4:]


def _equal_levels(levels: list[float], tol: float) -> list[float]:
    out: list[float] = []
    s = sorted(levels)
    for a, b in zip(s, s[1:]):
        if b - a <= tol:
            lvl = (a + b) / 2
            if not out or abs(out[-1] - lvl) > tol:
                out.append(lvl)
    return out
