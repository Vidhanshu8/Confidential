"""Classic chart patterns on any timeframe: double top / bottom, head & shoulders (and inverse), triangles, flags,
volume-backed range breakouts, and the SMC Quasimodo (QM) reversal.

Each pattern is reported with its direction, status ("forming" = the shape is there but the trigger line hasn't
broken; "confirmed" = a candle CLOSED through the neckline / trendline / range), the trigger level and the textbook
measured-move target. A forming pattern is context; only a confirmed one is a signal. Patterns are built from fractal
swing points (smc.swings) and judged in ATRs, so the same rules work on NIFTY, a stock, gold or BTC.
"""
from __future__ import annotations

from typing import Optional

from . import indicators as ti
from .smc import swings

LOOKBACK = 220


def _slope(pts: list[tuple[int, float]]) -> tuple[float, float]:
    """Least-squares line through (index, price) points: (slope per bar, intercept)."""
    n = len(pts)
    mx = sum(i for i, _ in pts) / n
    my = sum(p for _, p in pts) / n
    den = sum((i - mx) ** 2 for i, _ in pts) or 1.0
    m = sum((i - mx) * (p - my) for i, p in pts) / den
    return m, my - m * mx


def detect(candles: list[dict], tf_label: str = "") -> dict:
    """Returns {"patterns": [...], "bias": "bull"|"bear"|None, "summary": str}."""
    c = candles[-LOOKBACK:]
    out: list[dict] = []
    if len(c) < 40:
        return {"patterns": out, "bias": None, "summary": "not enough candles for chart patterns"}
    h, l, cl, t = [x["h"] for x in c], [x["l"] for x in c], [x["c"] for x in c], [x["t"] for x in c]
    v = [x.get("v") or 0.0 for x in c]
    n = len(c)
    atr_s = ti.atr_series(h, l, cl, 14)
    atr = next((x for x in reversed(atr_s) if x), None) or abs(cl[-1]) * 0.002
    sh, sl = swings(h, l, n=3)
    last = cl[-1]

    def add(name, d, status, level, target, i, detail):
        out.append({"name": name, "dir": d, "status": status, "level": level, "target": target, "t": t[i],
                    "barsAgo": n - 1 - i, "tf": tf_label, "detail": detail})

    def closed_beyond(level, start, d):
        return next((j for j in range(start, n) if (cl[j] - level) * d > 0), None)

    # ---- double top / bottom
    for d, pts, ext in ((-1, sh, h), (1, sl, l)):
        if len(pts) >= 2:
            a, b = pts[-2], pts[-1]
            if b - a >= 5 and abs(ext[a] - ext[b]) <= 0.6 * atr and n - 1 - b <= 40:
                mid = range(a, b + 1)
                neck = min(l[j] for j in mid) if d < 0 else max(h[j] for j in mid)
                height = abs(ext[b] - neck)
                if height >= 1.5 * atr:
                    j = closed_beyond(neck, b, d)
                    nm = "Double bottom" if d > 0 else "Double top"
                    add(nm, "bull" if d > 0 else "bear", "confirmed" if j is not None else "forming", neck,
                        neck + d * height, j if j is not None else b,
                        f"two {'lows' if d > 0 else 'highs'} at {ext[a]:.6g} / {ext[b]:.6g}, neckline {neck:.6g}")

    # ---- head & shoulders (top) / inverse (bottom)
    for d, pts, ext, opp in ((-1, sh, h, sl), (1, sl, l, sh)):
        if len(pts) >= 3:
            a, b, k = pts[-3], pts[-2], pts[-1]
            head_out = (ext[a] - ext[b]) * d > 0.5 * atr and (ext[k] - ext[b]) * d > 0.5 * atr
            if head_out and abs(ext[a] - ext[k]) <= 1.2 * atr and n - 1 - k <= 40:
                n1 = [j for j in opp if a < j < b]
                n2 = [j for j in opp if b < j < k]
                if n1 and n2:
                    p1 = (h if d > 0 else l)[n1[-1]]
                    p2 = (h if d > 0 else l)[n2[-1]]
                    neck = (p1 + p2) / 2
                    height = abs(ext[b] - neck)
                    j = closed_beyond(neck, k, d)
                    nm = "Inverse head & shoulders" if d > 0 else "Head & shoulders"
                    add(nm, "bull" if d > 0 else "bear", "confirmed" if j is not None else "forming", neck,
                        neck + d * height, j if j is not None else k, f"head {ext[b]:.6g}, neckline {neck:.6g}")

    # ---- triangles: last 3 swing highs and 3 swing lows within the last 90 bars
    hs = [(i, h[i]) for i in sh if i >= n - 90][-3:]
    ls = [(i, l[i]) for i in sl if i >= n - 90][-3:]
    if len(hs) >= 3 and len(ls) >= 3:
        mh, bh = _slope(hs)
        ml, bl = _slope(ls)
        span = max(hs[-1][0], ls[-1][0]) - min(hs[0][0], ls[0][0])
        flat_h, flat_l = abs(mh * span) < 0.6 * atr, abs(ml * span) < 0.6 * atr
        kind = None
        if flat_h and ml * span > 0.6 * atr:
            kind, d0 = "Ascending triangle", "bull"
        elif flat_l and mh * span < -0.6 * atr:
            kind, d0 = "Descending triangle", "bear"
        elif mh * span < -0.6 * atr and ml * span > 0.6 * atr:
            kind, d0 = "Symmetrical triangle", None
        if kind:
            up, lo = mh * (n - 1) + bh, ml * (n - 1) + bl
            start = min(hs[0][0], ls[0][0])
            height = (mh * start + bh) - (ml * start + bl)
            if up > lo and height > 0:
                if last > up + 0.1 * atr:
                    add(kind, "bull", "confirmed", up, up + height, n - 1, f"closed above the upper line {up:.6g}")
                elif last < lo - 0.1 * atr:
                    add(kind, "bear", "confirmed", lo, lo - height, n - 1, f"closed below the lower line {lo:.6g}")
                else:
                    add(kind, d0, "forming", up if d0 == "bull" else lo if d0 == "bear" else None, None, n - 1,
                        f"price coiling between {lo:.6g} and {up:.6g}; trade the close outside it")

    # ---- flags: a strong pole (≥4 ATR in ≤10 bars) then a tight, shallow pause
    best = None
    for end in range(max(10, n - 45), n - 5):
        for ln in range(3, 11):
            st = end - ln
            move = cl[end] - cl[st]
            if abs(move) >= 4 * atr and (best is None or abs(move) > abs(best[2])):
                best = (st, end, move)
    if best:
        st, end, move = best
        d = 1 if move > 0 else -1
        pause = c[end + 1:]
        if 5 <= len(pause) <= 25:
            ph, pl = max(x["h"] for x in pause), min(x["l"] for x in pause)
            retrace = ((cl[end] - pl) if d > 0 else (ph - cl[end])) / abs(move)
            if ph - pl <= 0.5 * abs(move) and retrace <= 0.5:
                trig = ph if d > 0 else pl
                nm = "Bull flag" if d > 0 else "Bear flag"
                ok = (last - trig) * d > 0
                add(nm, "bull" if d > 0 else "bear", "confirmed" if ok else "forming", trig, trig + move,
                    n - 1 if ok else end, f"pole {abs(move):.6g} ({abs(move) / atr:.1f} ATR), pause {pl:.6g}–{ph:.6g}")

    # ---- Quasimodo (QM, SMC reversal): a sweep to a new extreme, then a close through the last opposite swing.
    # Bullish: low A, high H, lower low B (the sweep), then a close above H. The QM level to buy a retrace is A.
    for d, pts, opp in ((1, sl, sh), (-1, sh, sl)):
        ext, oext = (l, h) if d > 0 else (h, l)
        if len(pts) >= 2:
            a_, b_ = pts[-2], pts[-1]
            mid = [j for j in opp if a_ < j < b_]
            if mid and (ext[a_] - ext[b_]) * d > 0.3 * atr and n - 1 - b_ <= 40:
                hj = mid[-1]
                j = closed_beyond(oext[hj], b_, d)
                if j is not None:
                    height = abs(oext[hj] - ext[b_])
                    add("Quasimodo (QM)", "bull" if d > 0 else "bear", "confirmed", ext[a_], oext[hj] + d * height, j,
                        f"swept {ext[b_]:.6g}, broke {oext[hj]:.6g}; QM level {ext[a_]:.6g} for the retrace")

    # ---- range breakout on volume
    rng = c[-21:-1]
    hi, lo = max(x["h"] for x in rng), min(x["l"] for x in rng)
    avg_v = sum(v[-21:-1]) / 20
    rv = (v[-1] / avg_v) if avg_v > 0 else None
    if hi - lo <= 4 * atr and (last > hi or last < lo):
        d = 1 if last > hi else -1
        vol_ok = rv is not None and rv >= 1.5
        add("Range breakout" + (" on volume" if vol_ok else ""), "bull" if d > 0 else "bear",
            "confirmed" if vol_ok or rv is None else "forming", hi if d > 0 else lo, (hi if d > 0 else lo) + d * (hi - lo),
            n - 1, f"closed {'above' if d > 0 else 'below'} the 20-bar range {lo:.6g}–{hi:.6g}"
            + (f", volume {rv:.1f}× average" if rv is not None else ", no volume data"))

    conf = [p for p in out if p["status"] == "confirmed" and p["dir"]]
    bull = sum(1 for p in conf if p["dir"] == "bull")
    bear = sum(1 for p in conf if p["dir"] == "bear")
    bias: Optional[str] = "bull" if bull > bear else "bear" if bear > bull else None
    summary = ("; ".join(f"{p['name']} ({p['status']})" for p in out) or "no clear chart pattern")
    return {"patterns": out, "bias": bias, "summary": summary}
