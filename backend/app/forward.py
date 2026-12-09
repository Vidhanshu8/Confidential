"""Live forward test: shadow trades graded only on the live market.

Backtests replay history the engine has effectively already seen; they can flatter it. Here every variant is
judged only on candles that arrive *after* the setup was issued, with the data live at the time:

  * When a new candle closes on live data (the latest candle is current, not an import of old history), the plan is
    built once per stop buffer (VARIANT_BUFFERS). Each buffer is tracked with two exit styles: "target" (all-or-nothing
    at the plan's target) and "managed" (half at TP1, stop to breakeven, rest to TP2, time stop).
  * Each variant holds one shadow position per instrument at a time and opens only while it has none, exactly like a
    trader following that variant. Live conditions a trader would respect (news blackout, a blown-out spread) apply to
    every variant.
  * Entry is the OPEN of the first candle after the setup (the fill you would really get), not the signal close.
    If that open is already past the stop or the target, the trade is void (gapped through).
  * Costs: the instrument's fee % (else the account's) on both sides, converted to R.

A tenth track, "wide15m", takes the same top-down setups with the stop beyond the 15m tap/sweep extreme instead of
under the 1m pullback swing, so the live results show which stop placement actually pays.

A ninth track, "probe", takes every setup that passes the hard gates (direction, POI/sweep/OTE entry, R:R after costs,
structure, not choppy) whatever its confluence score, at the current stop buffer with single-target exits, and stores
which checks passed. That unbiased sample is what adapt.py learns the confluence weights from; learning only from
trades the model already liked would just confirm its own bias.

Top-down setups carry their 1m exit rules (topdown.early_exit); a shadow trade exits early on them exactly as the
plan tells you to, so the live results include those exits. Under managed exits they apply until TP1 is touched.

Nothing here is sent to a broker. Shadow trades live in the fwd_trades table only.
Recommendations need FWD_MIN_TRADES closed live trades for both the candidate and the current variant.
"""
from __future__ import annotations

import json
import threading
from typing import Callable, Optional

from . import db
from .config import env
from .plan import evaluate_managed, evaluate_outcome
from .topdown import early_exit

VARIANT_BUFFERS = (0.1, 0.2, 0.3, 0.5)
EXITS = ("target", "managed")
FWD_MIN_TRADES = 30
PROBE = "probe"
WIDE = "wide15m"   # same setups as your settings, but with the wide stop beyond the 15m extreme (top-down engine)
_last: dict[int, int] = {}       # instrument id -> last candle time processed for new entries
_lock = threading.Lock()


def enabled() -> bool:
    return env("TSA_FORWARD", "1") != "0"


def vkey(buffer: float, exits: str) -> str:
    return f"{buffer:g}|{exits}"


def is_live(candles: list[dict], candle_sec: int, now_ms: int) -> bool:
    """The newest candle is the latest one that could have closed (or the forming one): data is current."""
    return bool(candles) and now_ms - candles[-1]["t"] <= 3 * candle_sec * 1000 + 120_000


def grade(tr: dict, candles: list[dict], now_ms: Optional[int] = None, candle_sec: int = 60) -> Optional[dict]:
    """Advance one shadow trade with candles after its setup. Returns the fields that changed."""
    later = [c for c in candles if c["t"] > tr["plan_t"]]
    if not later:
        return None
    d = 1 if tr["direction"] == "LONG" else -1
    upd: dict = {}
    entry, entry_t = tr["entry"], tr["entry_t"]
    if tr["status"] == "pending":
        first = later[0]
        entry, entry_t = first["o"], first["t"]
        aim = tr["tp1"] if tr["exits"] == "managed" and tr["tp1"] is not None else tr["target"]
        if (entry - tr["stop"]) * d <= 0 or (aim - entry) * d <= 0:
            return {"status": "void", "entry": entry, "entry_t": entry_t, "closed_t": entry_t, "exit": entry}
        upd.update(status="open", entry=entry, entry_t=entry_t)
    path = [c for c in later if c["t"] >= entry_t]
    if tr["exits"] == "managed" and tr["tp1"] is not None and tr["tp2"] is not None:
        res = evaluate_managed(tr["direction"], entry_t - 1, tr["stop"], tr["tp1"], tr["tp2"], entry, path)
    else:
        res = evaluate_outcome(tr["direction"], entry_t - 1, tr["stop"], tr["target"], entry, path)
    rules = json.loads(tr["exit_rules"]) if tr.get("exit_rules") else None
    if rules:  # top-down setups: the 1m exit rules a trader following the plan would act on
        closed = [c for c in path if now_ms is None or c["t"] + candle_sec * 1000 <= now_ms]
        ex = early_exit(tr["direction"], rules, closed)
        if ex and (res is None or ex["t"] < res["closedT"]):
            tp1 = tr["tp1"] if tr["exits"] == "managed" else None
            if tp1 is None or not any((c["h"] >= tp1 if d > 0 else c["l"] <= tp1) for c in closed if c["t"] <= ex["t"]):
                r = (ex["exit"] - entry) * d / (abs(entry - tr["stop"]) or 1)
                res = {"status": "win" if r > 0 else "loss", "closedT": ex["t"], "exit": ex["exit"], "r": r}
                upd["exit_reason"] = "early: " + ex["reason"]
    if res:
        risk = abs(entry - tr["stop"])
        cost_r = 2 * (tr["fee_pct"] or 0.0) / 100 * abs(entry) / risk if risk else 0.0
        upd.update(status=res["status"], closed_t=res["closedT"], exit=res["exit"], r_gross=res["r"], cost_r=cost_r,
                   r_net=res["r"] - cost_r)
    return upd or None


def step(inst: dict, candles: list[dict], now_ms: int, plan_for: Callable[[float], dict], fee_pct: float,
         live_ok: bool, probe: Optional[dict] = None, probe_buffer: float = 0.3, wide: Optional[dict] = None,
         wide_exits: str = "managed") -> dict:
    """Grade open shadow trades, then open new ones for idle variants on a newly closed live candle.
    plan_for(buffer) -> plan dict (core engine verdict for that stop buffer)."""
    iid = inst["id"]
    out = {"graded": 0, "opened": 0, "closed": 0}
    if not candles:
        return out
    with _lock:
        for tr in db.fwd_active(iid):
            upd = grade(tr, candles, now_ms, inst["candle_sec"])
            if upd:
                db.fwd_update(tr["id"], **upd)
                out["graded"] += 1
                out["closed"] += int(upd.get("status") in ("win", "loss", "expired", "void"))
        last_t = candles[-1]["t"]
        if _last.get(iid) == last_t:
            return out
        _last[iid] = last_t
        if not live_ok or not is_live(candles, inst["candle_sec"], now_ms):
            return out
        busy = {tr["variant"] for tr in db.fwd_active(iid)}
        if (probe and PROBE not in busy and probe.get("direction") and probe.get("stop") is not None
                and not probe.get("blockers")):
            out["opened"] += int(db.fwd_add({
                "instrument_id": iid, "variant": PROBE, "buffer": probe_buffer, "exits": "target", "plan_t": last_t,
                "issued_at": now_ms, "direction": probe["direction"], "verdict": probe["verdict"],
                "score": probe["score"], "ref_price": probe["entry"], "stop": probe["stop"], "tp1": probe.get("tp1"),
                "tp2": probe.get("tp2"), "target": probe["target"], "fee_pct": fee_pct,
                "checks": {c["key"]: c["ok"] for c in probe.get("checks") or []}, "exit_rules": probe.get("exitRules")}))
        if (wide and WIDE not in busy and wide.get("verdict") in ("TAKE", "CONSIDER") and wide.get("stop") is not None
                and (wide.get("stopPlan") or {}).get("mode") == "structure"):
            out["opened"] += int(db.fwd_add({
                "instrument_id": iid, "variant": WIDE, "buffer": probe_buffer, "exits": wide_exits, "plan_t": last_t,
                "issued_at": now_ms, "direction": wide["direction"], "verdict": wide["verdict"], "score": wide["score"],
                "ref_price": wide["entry"], "stop": wide["stop"], "tp1": wide.get("tp1"), "tp2": wide.get("tp2"),
                "target": wide["target"], "fee_pct": fee_pct, "exit_rules": wide.get("exitRules")}))
        for b in VARIANT_BUFFERS:
            todo = [ex for ex in EXITS if vkey(b, ex) not in busy]
            if not todo:
                continue
            p = plan_for(b)
            if p.get("verdict") not in ("TAKE", "CONSIDER") or not p.get("direction") or p.get("stop") is None:
                continue
            for ex in todo:
                added = db.fwd_add({"instrument_id": iid, "variant": vkey(b, ex), "buffer": b, "exits": ex,
                                    "plan_t": last_t, "issued_at": now_ms, "direction": p["direction"],
                                    "verdict": p["verdict"], "score": p["score"], "ref_price": p["entry"],
                                    "stop": p["stop"], "tp1": p.get("tp1"), "tp2": p.get("tp2"), "target": p["target"],
                                    "fee_pct": fee_pct, "exit_rules": p.get("exitRules")})
                out["opened"] += int(added)
    return out


def _stats(rows: list[dict]) -> dict:
    closed = [r for r in rows if r["status"] in ("win", "loss", "expired")]
    rs = [r["r_net"] for r in sorted(closed, key=lambda r: r["closed_t"])]
    eq = peak = mdd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    wins = [r for r in rs if r > 0]
    loss = -sum(r for r in rs if r < 0)
    return {"closed": len(rs), "open": sum(1 for r in rows if r["status"] in ("open", "pending")),
            "void": sum(1 for r in rows if r["status"] == "void"),
            "winRatePct": 100 * len(wins) / len(rs) if rs else None, "avgR": sum(rs) / len(rs) if rs else None,
            "totalR": sum(rs), "profitFactor": sum(wins) / loss if loss else None, "maxDrawdownR": mdd,
            "avgCostR": sum(r["cost_r"] or 0 for r in closed) / len(closed) if closed else None,
            "since": min((r["issued_at"] for r in rows), default=None)}


def _recommend(by_variant: dict[str, dict], current: str) -> dict:
    cur = by_variant.get(current) or {"closed": 0, "avgR": None, "totalR": 0.0}
    ready = {k: v for k, v in by_variant.items() if v["closed"] >= FWD_MIN_TRADES and v["avgR"] is not None}
    if cur["closed"] < FWD_MIN_TRADES:
        return {"variant": None, "reason": f"Collecting live results: your current setup ({current}) has "
                                           f"{cur['closed']} of {FWD_MIN_TRADES} closed live trades."}
    best = max(ready, key=lambda k: (ready[k]["avgR"], ready[k]["totalR"]))
    b = ready[best]
    if best == current:
        return {"variant": None, "reason": f"Your current setup ({current}) is the best of the variants with "
                                           f"{FWD_MIN_TRADES}+ live trades."}
    if b["avgR"] <= 0:
        return {"variant": None, "reason": "No variant is profitable after costs on live data yet."}
    if b["avgR"] <= cur["avgR"] or b["totalR"] <= cur["totalR"]:
        return {"variant": None, "reason": f"{best} hasn't beaten {current} on both expectancy and total R."}
    return {"variant": best, "reason": f"{best} beat {current} on live data: {b['avgR']:+.2f}R vs {cur['avgR']:+.2f}R "
                                       f"per trade over {b['closed']} vs {cur['closed']} closed trades, after costs."}


def summary(current_of: Callable[[int], str], instrument_id: Optional[int] = None) -> dict:
    """current_of(instrument id) -> the variant matching that instrument's live settings."""
    rows = db.fwd_trades(instrument_id)
    probe_rows = [r for r in rows if r["variant"] == PROBE]
    wide_rows = [r for r in rows if r["variant"] == WIDE]
    rows = [r for r in rows if r["variant"] not in (PROBE, WIDE)]
    variants = [vkey(b, ex) for b in VARIANT_BUFFERS for ex in EXITS]
    overall = {v: _stats([r for r in rows if r["variant"] == v]) for v in variants}
    per = []
    for iid in sorted({r["instrument_id"] for r in rows}):
        mine = [r for r in rows if r["instrument_id"] == iid]
        bv = {v: _stats([r for r in mine if r["variant"] == v]) for v in variants}
        cur = current_of(iid)
        per.append({"id": iid, "label": mine[0]["label"], "current": cur, "variants": bv,
                    "recommendation": _recommend(bv, cur)})
    recent = sorted((r for r in rows if r["status"] not in ("pending", "open")), key=lambda r: -(r["closed_t"] or 0))[:40]
    active = [r for r in rows if r["status"] in ("pending", "open")]
    return {"variants": variants, "overall": overall, "perInstrument": per, "recent": recent, "active": active,
            "probe": _stats(probe_rows), "minTrades": FWD_MIN_TRADES, "enabled": enabled(),
            "stopCompare": {"swing": _stats([r for r in rows if r["variant"] == current_of(r["instrument_id"])
                                             and r["plan_t"] >= min((w["plan_t"] for w in wide_rows), default=1 << 62)]),
                            "wide": _stats(wide_rows)}}
