"""Filter model: a win probability for each setup the rules produce. Display only: it never changes a verdict, a
size or a gate; you read it next to the rules and decide.

Two models, each a logistic regression (L2-regularised, fitted by Newton's method, plain Python):
  * "chart": the rule engine's setups on crypto, metals, forex and stocks. Trained on the forward test's probe track:
    every setup that passed the hard gates, whatever its score, graded on live candles. An unbiased sample: learning
    only from setups the rules liked would just confirm the rules.
  * "india": the index-options read. Trained on the options forward test's shadow buys (real premiums).
Inputs: which checks passed (or the OI / VWAP / ... votes for India), the score, reward : risk, the session, the
market, the direction, and for India the entry style and the strike (ATM / ITM).

Honest scoring: when a shadow trade opens, the probability from the model as it stands (trained only on trades
already closed) is stored with it (ml_p). The model's record is measured only on those trades, which it had not seen,
and compared with the rules alone: all scored setups vs the ones the filter would keep (p at or above the base win
rate) vs the ones it would skip. Below MIN_TRAIN closed trades there is no model and nothing is scored.
"""
from __future__ import annotations

import json
import math
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Optional

from . import db

MIN_TRAIN = 40          # closed shadow trades before a model is fitted
MIN_EVAL = 30           # scored trades before its record is judged
RIDGE = 1.0
RETRAIN_S = 300
_lock = threading.Lock()
_mem: dict[str, dict] = {}


# ---------------------------------------------------------------- features
def _session(t_ms: int) -> str:
    h = datetime.fromtimestamp(t_ms / 1000, timezone.utc).hour
    return "asia" if h < 7 else "london" if h < 12 else "newyork" if h < 17 else "late"


def chart_features(checks: Optional[dict], score: Optional[float], rr: Optional[float], t_ms: int, kind: str,
                   direction: str) -> dict:
    f = {f"check:{k}": (1.0 if v else -1.0) for k, v in (checks or {}).items() if v is not None}
    f.update({"score": (score or 0) / 100, "rr": math.log(max(0.2, min(rr or 1.0, 20.0))),
              f"session:{_session(t_ms)}": 1.0, f"market:{kind}": 1.0, "long": 1.0 if direction == "LONG" else -1.0})
    return f


def india_features(checks: Optional[list], score: Optional[float], style: Optional[str], tag: Optional[str],
                   t_ms: int, direction: Optional[str]) -> dict:
    f = {f"vote:{c['key']}": float(c.get("vote") or 0) for c in checks or [] if c.get("vote") is not None}
    ist_min = (datetime.fromtimestamp(t_ms / 1000, timezone.utc).hour * 60 + datetime.fromtimestamp(t_ms / 1000, timezone.utc).minute
               + 330) % 1440
    part = "open" if ist_min < 10 * 60 + 30 else "midday" if ist_min < 13 * 60 + 30 else "late"
    f.update({"score": (score or 0) / 10, f"style:{style or 'market'}": 1.0, f"strike:{tag or 'ATM'}": 1.0,
              f"time:{part}": 1.0, "long": 1.0 if direction == "LONG" else -1.0})
    return f


def _rr(r: dict) -> Optional[float]:
    risk = abs(r["ref_price"] - r["stop"])
    return abs(r["target"] - r["ref_price"]) / risk if risk else None


def chart_rows(kind_of: Callable[[int], str]) -> list[dict]:
    """Probe shadow trades as {f, y, r, p, t}; y = 1 when the net R was positive."""
    out = []
    for r in db.fwd_trades():
        if r["variant"] != "probe" or r["status"] not in ("win", "loss", "expired", "pending", "open"):
            continue
        ch = json.loads(r["checks"]) if r.get("checks") else None
        out.append({"id": r["id"], "f": chart_features(ch, r["score"], _rr(r), r["plan_t"], kind_of(r["instrument_id"]),
                                                       r["direction"]),
                    "y": None if r.get("r_net") is None or r["status"] in ("pending", "open") else int(r["r_net"] > 0),
                    "r": r.get("r_net"), "p": r.get("ml_p"), "t": r["plan_t"], "open": r["status"] in ("pending", "open")})
    return out


def india_rows() -> list[dict]:
    out = []
    for r in db.optfwd_list(limit=100000):
        if r["side"] != "buy":
            continue
        closed = r["status"] == "closed" and r.get("r") is not None
        out.append({"id": r["id"], "f": india_features(r.get("checks"), r.get("score"), r.get("style"), r.get("tag"),
                                                       r["opened_t"], r.get("direction")),
                    "y": int(r["r"] > 0) if closed else None, "r": r.get("r"), "p": r.get("ml_p"), "t": r["opened_t"],
                    "open": r["status"] == "open"})
    return out


# ---------------------------------------------------------------- the model
def _sig(z: float) -> float:
    return 1 / (1 + math.exp(-max(-35.0, min(35.0, z))))


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        piv = max(range(c, n), key=lambda i: abs(m[i][c]))
        m[c], m[piv] = m[piv], m[c]
        if abs(m[c][c]) < 1e-12:
            continue
        for i in range(n):
            if i != c and m[i][c]:
                k = m[i][c] / m[c][c]
                m[i] = [x - k * y for x, y in zip(m[i], m[c])]
    return [m[i][n] / m[i][i] if abs(m[i][i]) > 1e-12 else 0.0 for i in range(n)]


def fit(rows: list[dict], ridge: float = RIDGE, iters: int = 25) -> Optional[dict]:
    """Logistic regression on {f, y}. Returns {names, w (intercept first), n, base} or None below MIN_TRAIN."""
    rows = [r for r in rows if r["y"] is not None]
    if len(rows) < MIN_TRAIN:
        return None
    names = sorted({k for r in rows for k in r["f"]})
    xs = [[1.0] + [r["f"].get(k, 0.0) for k in names] for r in rows]
    ys = [r["y"] for r in rows]
    d = len(names) + 1
    w = [0.0] * d
    for _ in range(iters):
        ps = [_sig(sum(a * b for a, b in zip(w, x))) for x in xs]
        g = [sum((y - p) * x[j] for x, y, p in zip(xs, ys, ps)) - (ridge * w[j] if j else 0.0) for j in range(d)]
        h = [[sum(p * (1 - p) * x[i] * x[j] for x, p in zip(xs, ps)) + (ridge if i == j and i else 0.0)
              for j in range(d)] for i in range(d)]
        step = _solve(h, g)
        w = [a + b for a, b in zip(w, step)]
        if max(abs(s) for s in step) < 1e-6:
            break
    base = sum(ys) / len(ys)
    effects = sorted(({"name": k, "w": w[i + 1]} for i, k in enumerate(names)), key=lambda e: -abs(e["w"]))
    return {"names": names, "w": w, "n": len(rows), "base": base, "effects": effects[:8], "t": int(time.time() * 1000)}


def predict(model: Optional[dict], f: dict) -> Optional[float]:
    if not model:
        return None
    w = model["w"]
    return _sig(w[0] + sum(w[i + 1] * f.get(k, 0.0) for i, k in enumerate(model["names"])))


def model(kind: str, rows: list[dict]) -> Optional[dict]:
    """The fitted model for kind ('chart' / 'india'), refitted when new trades closed (at most every RETRAIN_S)."""
    n = sum(1 for r in rows if r["y"] is not None)
    with _lock:
        m = _mem.get(kind) or db.kv_get(f"ml:{kind}")
        now = time.time()
        if m is not None and (m.get("closed") == n or now - m.get("fitted", 0) < RETRAIN_S):
            _mem[kind] = m
            return m.get("model")
        m = {"model": fit(rows), "closed": n, "fitted": now}
        _mem[kind] = m
        db.kv_set(f"ml:{kind}", m)
        return m["model"]


def score_open(kind: str, rows: list[dict], save: Callable[[int, float], None]) -> int:
    """Store the current model's probability on open shadow trades that have none yet (only when they open)."""
    m = model(kind, rows)
    if not m:
        return 0
    n = 0
    for r in rows:
        if r["open"] and r["p"] is None:
            save(r["id"], predict(m, r["f"]))
            n += 1
    return n


def cached(kind: str) -> Optional[dict]:
    """The last fitted model, without reloading the trades (for the panel, on every tick)."""
    m = _mem.get(kind) or db.kv_get(f"ml:{kind}")
    if m is not None:
        _mem[kind] = m
    return (m or {}).get("model")


_rec: dict[str, tuple[float, dict]] = {}


def record_cached(kind: str, rows_fn: Callable[[], list[dict]], ttl: float = RETRAIN_S) -> dict:
    hit = _rec.get(kind)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    r = record(kind, rows_fn())
    _rec[kind] = (time.time(), r)
    return r


def panel(kind: str, f: dict, rows_fn: Callable[[], list[dict]]) -> dict:
    """What the panel shows for the setup on screen: its probability and the model's record so far."""
    rec = record_cached(kind, rows_fn)
    m = cached(kind)
    return {"p": predict(m, f), "baseWinPct": rec.get("baseWinPct"), "trained": rec["trained"], "minTrain": MIN_TRAIN,
            "scored": rec["scored"], "minEval": MIN_EVAL, "helps": rec.get("helps"), "verdict": rec["verdict"],
            "keepsAvgR": rec["filterKeeps"]["avgR"], "rulesAvgR": rec["rulesOnly"]["avgR"]}


# ---------------------------------------------------------------- its record vs the rules
def _grp(rs: list[float]) -> dict:
    return {"trades": len(rs), "winRatePct": 100 * sum(1 for x in rs if x > 0) / len(rs) if rs else None,
            "avgR": sum(rs) / len(rs) if rs else None, "totalR": sum(rs)}


def record(kind: str, rows: list[dict]) -> dict:
    """Scored trades only (probability stored at open, outcome known): rules alone vs with the filter."""
    m = model(kind, rows)
    scored = [r for r in rows if r["p"] is not None and r["y"] is not None and r["r"] is not None]
    cut = m["base"] if m else 0.5
    keep = [r for r in scored if r["p"] >= cut]
    skip = [r for r in scored if r["p"] < cut]
    out = {"kind": kind, "trained": m["n"] if m else sum(1 for r in rows if r["y"] is not None),
           "minTrain": MIN_TRAIN, "ready": bool(m), "baseWinPct": 100 * m["base"] if m else None,
           "effects": m["effects"] if m else [], "scored": len(scored), "minEval": MIN_EVAL, "cutPct": 100 * cut,
           "rulesOnly": _grp([r["r"] for r in scored]), "filterKeeps": _grp([r["r"] for r in keep]),
           "filterSkips": _grp([r["r"] for r in skip])}
    if scored:
        base = sum(r["y"] for r in scored) / len(scored)
        brier = sum((r["p"] - r["y"]) ** 2 for r in scored) / len(scored)
        brier0 = sum((base - r["y"]) ** 2 for r in scored) / len(scored)
        out["skill"] = 1 - brier / brier0 if brier0 else None     # > 0: better than always guessing the base rate
    if len(scored) < MIN_EVAL:
        out["verdict"] = (f"Collecting: {len(scored)} of {MIN_EVAL} scored trades." if m else
                          f"Learning: {out['trained']} of {MIN_TRAIN} closed shadow trades before the first model.")
    else:
        k, a = out["filterKeeps"]["avgR"], out["rulesOnly"]["avgR"]
        helps = k is not None and a is not None and k > a and (out.get("skill") or 0) > 0
        out["verdict"] = ("The filter is adding value: the setups it rates well did better than the rules alone."
                          if helps else "The filter is not beating the rules alone yet: ignore its number.")
        out["helps"] = helps
    return out
