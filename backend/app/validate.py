"""Walk-forward validation of the plan engine, with costs, score calibration and out-of-sample weight tuning.

1. Collect: for each instrument, rebuild the plan bar by bar using only past data. Every plan that passes
   the hard gates (direction, POI/sweep/OTE, R:R, structure, not choppy) becomes a *candidate*; we store
   which confluence checks passed and the trade's outcome (stop checked before target inside a candle).
   Gates don't depend on weights, so any weight set can be re-scored later without rebuilding plans.
2. Costs: each outcome is charged the instrument's round-trip fee (spec feePct, else account feePct) plus
   slippage on entry and exit, converted to R. Results are reported gross and net.
3. Simulate: a weight set picks candidates with score >= threshold; one position per instrument at a time.
4. Walk-forward: candidates are split chronologically into K folds. For fold k, weights are tuned on folds
   1..k-1 (in-sample) and tested on fold k (out-of-sample). Only the out-of-sample numbers count.
5. Calibration: does a higher score actually mean better trades? Win rate and net R per score band.
"""
from __future__ import annotations

import math
from typing import Callable, Optional

from .plan import CONSIDER_SCORE, TAKE_SCORE, W, build_plan, evaluate_managed, evaluate_outcome

GRID = [0, 5, 10, 15, 20, 25, 30]
BANDS = [(0, 55), (55, 70), (70, 85), (85, 101)]
MIN_TRADES = 8           # minimum sample for the tuner objective
MIN_TRADES_APPLY = 30    # minimum out-of-sample trades before tuned weights are recommended


def collect(candles: list[dict], base_sec: int, s, min_rr: float, evals: int, step: int, fee_pct: float,
            slip_pct: float, window: int = 2000, tick: Optional[Callable[[], None]] = None,
            guard: Optional[dict] = None, exits: str = "target") -> list[dict]:
    """exits: "target" = all-or-nothing at the plan's target; "managed" = half at TP1, breakeven, rest to TP2,
    time stop (what the plan's management notes tell you to do)."""
    n = len(candles)
    start = max(80, n - evals)
    out = []
    for i in range(start, n - 1, step):
        if tick:
            tick()
        hist = candles[max(0, i + 1 - window): i + 1]
        p = build_plan(hist, base_sec, s, min_rr, fee_pct=fee_pct, slip_pct=slip_pct, guard=guard)
        if not p["direction"] or p["blockers"] or p["entry"] is None or not p["checks"]:
            continue
        if exits == "managed":
            res = evaluate_managed(p["direction"], hist[-1]["t"], p["stop"], p["tp1"], p["tp2"], p["entry"], candles[i + 1:])
        else:
            res = evaluate_outcome(p["direction"], hist[-1]["t"], p["stop"], p["target"], p["entry"], candles[i + 1:])
        if res is None:
            continue
        risk = abs(p["entry"] - p["stop"])
        if risk <= 0:
            continue
        cost_r = (2 * fee_pct + 2 * slip_pct) / 100 * p["entry"] / risk
        out.append({"t": p["t"], "closedT": res["closedT"], "direction": p["direction"], "status": res["status"],
                    "checks": {c["key"]: c["ok"] for c in p["checks"]}, "score": p["score"],
                    "rGross": res["r"], "rNet": res["r"] - cost_r, "costR": cost_r, "rr": p["rr"]})
    return out


def score(c: dict, w: dict) -> int:
    avail = sum(w.get(k, 0) for k, ok in c["checks"].items() if ok is not None)
    got = sum(w.get(k, 0) for k, ok in c["checks"].items() if ok)
    return round(100 * got / avail) if avail else 0


def simulate(cands_by_inst: dict[str, list[dict]], w: dict, threshold: int = CONSIDER_SCORE) -> list[dict]:
    taken = []
    for inst, cands in cands_by_inst.items():
        busy_until = -1
        for c in sorted(cands, key=lambda x: x["t"]):
            if c["t"] < busy_until or score(c, w) < threshold:
                continue
            taken.append({**c, "instrument": inst, "scoreW": score(c, w)})
            busy_until = c["closedT"]
    return taken


def stats(trades: list[dict], key: str = "rNet") -> dict:
    if not trades:
        return {"trades": 0, "winRatePct": None, "avgR": None, "totalR": 0.0, "profitFactor": None, "maxDrawdownR": 0.0}
    rs = [t[key] for t in sorted(trades, key=lambda x: x["t"])]
    wins = [r for r in rs if r > 0]
    loss = -sum(r for r in rs if r < 0)
    eq = peak = mdd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    return {"trades": len(rs), "winRatePct": 100 * len(wins) / len(rs), "avgR": sum(rs) / len(rs), "totalR": sum(rs),
            "profitFactor": sum(wins) / loss if loss else None, "maxDrawdownR": mdd}


def objective(trades: list[dict]) -> float:
    if len(trades) < MIN_TRADES:
        return -1e9 + len(trades)
    st = stats(trades)
    return st["avgR"] * math.sqrt(len(trades))  # expectancy, rewarded for sample size


def tune(cands_by_inst: dict[str, list[dict]], start: Optional[dict] = None, passes: int = 2) -> dict:
    """Coordinate ascent over the weight grid. Cheap: candidates are re-scored, plans are not rebuilt."""
    w = dict(start or W)
    best = objective(simulate(cands_by_inst, w))
    for _ in range(passes):
        improved = False
        for k in W:
            for v in GRID:
                if v == w[k]:
                    continue
                trial = {**w, k: v}
                if sum(trial.values()) == 0:
                    continue
                o = objective(simulate(cands_by_inst, trial))
                if o > best + 1e-9:
                    best, w, improved = o, trial, True
        if not improved:
            break
    return w


def _split(cands_by_inst: dict[str, list[dict]], k: int, folds: int) -> dict[str, list[dict]]:
    out = {}
    for inst, cs in cands_by_inst.items():
        cs = sorted(cs, key=lambda x: x["t"])
        lo, hi = len(cs) * k // folds, len(cs) * (k + 1) // folds
        out[inst] = cs[lo:hi]
    return out


def _merge(parts: list[dict[str, list[dict]]]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for p in parts:
        for inst, cs in p.items():
            out.setdefault(inst, []).extend(cs)
    return out


def calibration(cands: list[dict], key: str = "score") -> list[dict]:
    rows = []
    for lo, hi in BANDS:
        b = [c for c in cands if lo <= c[key] < hi]
        rows.append({"band": f"{lo}-{min(hi, 100)}", "candidates": len(b),
                     "winRatePct": 100 * sum(1 for c in b if c["rNet"] > 0) / len(b) if b else None,
                     "avgRGross": sum(c["rGross"] for c in b) / len(b) if b else None,
                     "avgRNet": sum(c["rNet"] for c in b) / len(b) if b else None})
    return rows


def check_edges(cands: list[dict]) -> list[dict]:
    """Per confluence check: average net R when it passed vs when it failed (its standalone value)."""
    out = []
    for k in W:
        yes = [c["rNet"] for c in cands if c["checks"].get(k) is True]
        no = [c["rNet"] for c in cands if c["checks"].get(k) is False]
        out.append({"key": k, "passed": len(yes), "failed": len(no),
                    "avgRPassed": sum(yes) / len(yes) if yes else None, "avgRFailed": sum(no) / len(no) if no else None,
                    "edge": (sum(yes) / len(yes) - sum(no) / len(no)) if yes and no else None})
    return out


def walk_forward(cands_by_inst: dict[str, list[dict]], folds: int = 4, current: Optional[dict] = None) -> dict:
    current = {**W, **(current or {})}
    fold_rows, oos_default, oos_tuned = [], [], []
    for k in range(1, folds):
        train = _merge([_split(cands_by_inst, j, folds) for j in range(k)])
        test = _split(cands_by_inst, k, folds)
        w = tune(train, current)
        d_tr, t_tr = simulate(test, current), simulate(test, w)
        oos_default += d_tr
        oos_tuned += t_tr
        fold_rows.append({"fold": k + 1, "trainCandidates": sum(len(v) for v in train.values()),
                          "testCandidates": sum(len(v) for v in test.values()), "weights": w,
                          "default": stats(d_tr), "tuned": stats(t_tr)})
    all_cands = [c for cs in cands_by_inst.values() for c in cs]
    for c in all_cands:
        c["score"] = score(c, current)  # calibrate the weights actually in use
    final = tune(cands_by_inst, current)
    d, t = stats(oos_default), stats(oos_tuned)
    better = t["trades"] >= MIN_TRADES_APPLY and d["avgR"] is not None and t["avgR"] is not None \
        and t["avgR"] > d["avgR"] and t["totalR"] > d["totalR"] and t["avgR"] > 0
    if t["trades"] < MIN_TRADES_APPLY:
        why = f"Only {t['trades']} out-of-sample trades with tuned weights; {MIN_TRADES_APPLY}+ are needed to trust a difference."
    elif t["avgR"] is None or t["avgR"] <= 0:
        why = ("Tuned weights are still unprofitable out of sample after costs. Changing weights won't fix that; "
               "check costs, timeframe and instruments.")
    elif not better:
        why = "Tuned weights did not beat the current ones out of sample; the difference is likely noise."
    else:
        why = "Tuned weights beat the current ones out of sample on expectancy and total R, after costs."
    return {
        "folds": fold_rows,
        "outOfSample": {"current": d, "tuned": t, "currentGross": stats(oos_default, "rGross")},
        "tunedWeights": final,
        "currentWeights": current,
        "recommendApply": bool(better),
        "recommendReason": why,
        "calibration": calibration(all_cands),
        "checkEdges": check_edges(all_cands),
        "candidates": len(all_cands),
        "thresholds": {"take": TAKE_SCORE, "consider": CONSIDER_SCORE},
    }


# ---------------------------------------------------------------- stop-buffer study (per instrument)
STOP_BUFFERS = (0.1, 0.2, 0.3, 0.5)


def stop_study(cands_by_buf: dict[float, list[dict]], current: float, w: dict, folds: int = 4) -> dict:
    """Which stop buffer (ATR multiples beyond the invalidating structure) suits this instrument?

    Candidates were collected once per buffer. Folds are equal slices of calendar time, so every buffer is judged on
    the same market. For fold k the buffer with the best in-sample objective on folds 1..k-1 is picked and tested on
    fold k. A new buffer is recommended only if those picks beat the current buffer out of sample, after costs,
    over MIN_TRADES_APPLY+ trades."""
    bufs = sorted(cands_by_buf)
    allc = [c for cs in cands_by_buf.values() for c in cs]
    full = {str(b): stats(simulate({"x": cands_by_buf[b]}, w)) for b in bufs}
    if not allc:
        return {"buffers": full, "folds": [], "current": current, "recommend": None,
                "reason": "No setups passed the gates at any buffer.", "outOfSample": None}
    t0, t1 = min(c["t"] for c in allc), max(c["t"] for c in allc) + 1
    edges = [t0 + (t1 - t0) * k / folds for k in range(folds + 1)]

    def part(cs, lo, hi):
        return [c for c in cs if edges[lo] <= c["t"] < edges[hi]]

    oos_pick, oos_cur, rows = [], [], []
    for k in range(1, folds):
        best = max(bufs, key=lambda b: (objective(simulate({"x": part(cands_by_buf[b], 0, k)}, w)), -abs(b - current)))
        tp = simulate({"x": part(cands_by_buf[best], k, k + 1)}, w)
        tc = simulate({"x": part(cands_by_buf[current], k, k + 1)}, w)
        oos_pick += tp
        oos_cur += tc
        rows.append({"fold": k + 1, "buffer": best, "picked": stats(tp), "current": stats(tc)})
    final = max(bufs, key=lambda b: (objective(simulate({"x": cands_by_buf[b]}, w)), -abs(b - current)))
    p, c = stats(oos_pick), stats(oos_cur)
    if final == current:
        rec, why = None, f"The current buffer ({current:g} ATR) is already the best on this history."
    elif p["trades"] < MIN_TRADES_APPLY:
        rec, why = None, (f"{final:g} ATR looked best, but only {p['trades']} out-of-sample trades; "
                          f"{MIN_TRADES_APPLY}+ are needed to trust it.")
    elif p["avgR"] is None or p["avgR"] <= 0 or c["avgR"] is None or p["avgR"] <= c["avgR"] or p["totalR"] <= c["totalR"]:
        rec, why = None, f"Picking the buffer on past folds did not beat {current:g} ATR out of sample after costs."
    else:
        rec, why = final, (f"{final:g} ATR beat {current:g} ATR out of sample: {p['avgR']:+.2f}R vs {c['avgR']:+.2f}R "
                           f"per trade over {p['trades']} trades, after costs.")
    return {"buffers": full, "folds": rows, "current": current, "best": final, "recommend": rec, "reason": why,
            "outOfSample": {"picked": p, "current": c}}
