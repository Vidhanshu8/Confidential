"""Adaptive layer: the model keeps learning from the live market, and only from the live market.

Every closed live shadow trade (forward.py) is new evidence. update() re-runs after each one (and on demand), so the
model moves as soon as the market tells it something; but it only *changes behaviour* when the evidence is strong,
because reacting to noise makes a strategy worse, not better.

1. Stop buffer and exit style, per instrument. The 8 variants are compared with the one in use. A variant takes
   over only when it has MIN_SWITCH+ closed live trades, a positive average R after costs, and at least P_SWITCH
   probability of beating the active one (normal approximation of the difference in mean R). Because the challenger
   must beat whatever is active, a switch back needs the same proof (hysteresis: no flip-flopping on noise).
2. Confluence weights, from the probe track (every setup that passed the hard gates, whatever its score, with the
   checks that passed). For each check: average R when it passed minus when it failed, shrunk toward zero by sample
   size (PRIOR_N pseudo-trades), mapped to a factor 0.25x-2x of the default weight. Used only after MIN_PROBE closed
   probe trades.
3. Score calibration on live probe trades: does a higher score actually do better? Reported, not acted on.

Every change is logged with its evidence. Nothing here touches a broker.
"""
from __future__ import annotations

import json
import math
import threading
import time
from typing import Callable, Optional

from . import db
from .forward import EXITS, PROBE, VARIANT_BUFFERS, vkey

MIN_SWITCH = 30
P_SWITCH = 0.90
MIN_PROBE = 60
MIN_SIDE = 10          # a check needs this many passed AND failed probe trades before its weight moves
PRIOR_N = 20
VAR_FLOOR = 0.5        # R-multiples are noisy; never trust a sample variance below this
LOG_KEEP = 200
_lock = threading.Lock()
CLOSED = ("win", "loss", "expired")


def _mv(rs: list[float]) -> tuple[float, float]:
    m = sum(rs) / len(rs)
    v = sum((r - m) ** 2 for r in rs) / (len(rs) - 1) if len(rs) > 1 else VAR_FLOOR
    return m, max(v, VAR_FLOOR)


def p_better(a: list[float], b: list[float]) -> Optional[float]:
    """P(mean R of a > mean R of b), normal approximation. None without samples on both sides."""
    if len(a) < 2 or len(b) < 2:
        return None
    ma, va = _mv(a)
    mb, vb = _mv(b)
    z = (ma - mb) / math.sqrt(va / len(a) + vb / len(b))
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def choose_variant(rs_by_variant: dict[str, list[float]], active: str) -> dict:
    cur = rs_by_variant.get(active) or []
    best = None
    for v, rs in rs_by_variant.items():
        if v == active or len(rs) < MIN_SWITCH:
            continue
        m = sum(rs) / len(rs)
        if m <= 0:
            continue
        p = p_better(rs, cur) if len(cur) >= MIN_SWITCH else None
        if p is not None and p >= P_SWITCH and (best is None or m > best[1]):
            best = (v, m, p, len(rs))
    if best:
        cm = sum(cur) / len(cur)
        return {"variant": best[0], "switch": True, "p": best[2], "n": best[3],
                "reason": f"{best[0]} beat {active} on live trades: {best[1]:+.2f}R vs {cm:+.2f}R per trade "
                          f"({best[3]} vs {len(cur)} trades, {best[2] * 100:.0f}% probability it's really better)."}
    if len(cur) < MIN_SWITCH:
        why = f"Learning: {active} has {len(cur)} of {MIN_SWITCH} closed live trades needed before anything can replace it."
    else:
        why = f"Keeping {active}: no variant has beaten it with {P_SWITCH * 100:.0f}%+ confidence on live trades yet."
    return {"variant": active, "switch": False, "p": None, "n": len(cur), "reason": why}


def learn_weights(probe_rows: list[dict], base: dict) -> dict:
    rows = [r for r in probe_rows if r["status"] in CLOSED and r.get("checks") and r.get("r_net") is not None]
    out = {"n": len(rows), "ready": len(rows) >= MIN_PROBE, "weights": None, "edges": []}
    if not rows:
        return out
    parsed = [(json.loads(r["checks"]) if isinstance(r["checks"], str) else r["checks"], r["r_net"]) for r in rows]
    w = {}
    for k, base_w in base.items():
        yes = [r for c, r in parsed if c.get(k) is True]
        no = [r for c, r in parsed if c.get(k) is False]
        edge = shrunk = None
        factor = 1.0
        if len(yes) >= MIN_SIDE and len(no) >= MIN_SIDE:
            edge = sum(yes) / len(yes) - sum(no) / len(no)
            n_eff = 2 / (1 / len(yes) + 1 / len(no))
            shrunk = edge * n_eff / (n_eff + PRIOR_N)
            factor = min(2.0, max(0.25, 1 + shrunk / 0.5))
        w[k] = round(base_w * factor, 1)
        out["edges"].append({"key": k, "passed": len(yes), "failed": len(no), "edge": edge, "shrunk": shrunk,
                             "factor": factor, "base": base_w, "learned": w[k]})
    if out["ready"] and sum(w.values()) > 0:
        out["weights"] = w
    return out


def calibration(probe_rows: list[dict]) -> list[dict]:
    rows = [r for r in probe_rows if r["status"] in CLOSED and r.get("r_net") is not None]
    out = []
    for lo, hi in ((0, 55), (55, 70), (70, 85), (85, 101)):
        rs = [r["r_net"] for r in rows if lo <= (r["score"] or 0) < hi]
        out.append({"band": f"{lo}-{min(hi, 100)}", "trades": len(rs), "avgR": sum(rs) / len(rs) if rs else None,
                    "winRatePct": 100 * sum(1 for x in rs if x > 0) / len(rs) if rs else None})
    return out


_mem: dict = {}


def state() -> dict:
    if "st" not in _mem:  # plans read this on every refresh; the database is only read once per process
        _mem["st"] = db.kv_get("adapt:state") or {"t": None, "instruments": {}, "weights": None, "log": []}
    return _mem["st"]


def reset() -> None:
    db.kv_set("adapt:state", {})
    _mem.pop("st", None)


def update(configured_of: Callable[[int], str], base_weights: dict) -> dict:
    """Re-learn from every closed live shadow trade. configured_of(iid) -> the variant from the user's settings."""
    with _lock:
        st = state()
        rows = db.fwd_trades()
        now = int(time.time() * 1000)
        log = st.get("log") or []
        insts = st.get("instruments") or {}
        for iid in sorted({r["instrument_id"] for r in rows}):
            mine = [r for r in rows if r["instrument_id"] == iid and r["status"] in CLOSED and r["r_net"] is not None]
            by = {vkey(b, ex): [r["r_net"] for r in sorted(mine, key=lambda r: r["closed_t"]) if r["variant"] == vkey(b, ex)]
                  for b in VARIANT_BUFFERS for ex in EXITS}
            prev = insts.get(str(iid)) or {}
            configured = configured_of(iid)
            # the user changed their own settings: start from them again
            if prev.get("configured") != configured:
                prev = {"active": configured, "since": now}
            res = choose_variant(by, prev.get("active") or configured)
            entry = {"active": res["variant"], "configured": configured, "since": prev.get("since", now),
                     "reason": res["reason"], "n": res["n"], "p": res["p"],
                     "label": next((r["label"] for r in rows if r["instrument_id"] == iid), str(iid))}
            if res["switch"]:
                entry["since"] = now
                log.append({"t": now, "instrument": entry["label"], "what": "stop/exit variant",
                            "from": prev.get("active") or configured, "to": res["variant"], "why": res["reason"]})
            insts[str(iid)] = entry
        probe = [r for r in rows if r["variant"] == PROBE]
        # Trades you ran in the extension terminal are live, labelled examples too (checks at entry + the R they made).
        from . import paper
        probe = probe + paper.learning_rows()
        lw = learn_weights(probe, base_weights)
        if lw["weights"] and lw["weights"] != st.get("weights"):
            moved = [f"{e['key']} {e['base']:g}->{e['learned']:g}" for e in lw["edges"] if e["learned"] != e["base"]]
            log.append({"t": now, "instrument": "all", "what": "confluence weights", "from": st.get("weights") and "learned"
                        or "default", "to": "learned", "why": f"{lw['n']} live probe trades; " + (", ".join(moved) or "no change")})
        st.update(t=now, instruments=insts, weights=lw["weights"], weightEdges=lw["edges"], probeTrades=lw["n"],
                  calibration=calibration(probe), log=log[-LOG_KEEP:],
                  rules={"minSwitch": MIN_SWITCH, "pSwitch": P_SWITCH, "minProbe": MIN_PROBE, "minSide": MIN_SIDE,
                         "priorN": PRIOR_N})
        db.kv_set("adapt:state", st)
        _mem["st"] = st
        return st


def active_variant(instrument_id: int) -> Optional[str]:
    return ((state().get("instruments") or {}).get(str(instrument_id)) or {}).get("active")


def parse(variant: str) -> tuple[float, str]:
    b, ex = variant.split("|")
    return float(b), ex
