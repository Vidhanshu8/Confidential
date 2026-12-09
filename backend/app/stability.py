"""Signal stability: confirm a setup before showing it, then hold it until the market — not the next candle — ends it.

A plan rebuilt from scratch on every candle flips whenever the score wobbles around a threshold, and on a fast,
liquid instrument it wobbles all the time. Traders can't act on that. Two rules fix it:

1. Confirmation. A new TAKE / CONSIDER must appear on `confirm` consecutive closed plan candles, in the same
   direction, before it is shown as actionable. Until then the panel says "forming 1/2" and shows the levels as a
   preview only.
2. Lock. Once confirmed, the setup and its levels (entry, stop, targets) stay fixed. It ends only when:
     * the stop is hit, or the target is hit (graded on candles after it was confirmed),
     * an opposite CHoCH prints on the plan timeframe (the premise is broken),
     * an opposite setup scores TAKE, or
     * MAX_AGE plan candles pass without either level being hit (stale).
   Top-down engine (topdown.py): the 5m break is the confirmation, so a setup locks on its first TAKE/CONSIDER, and
   the 1m exit rules (close through the entry swing, a crash candle against you) end it before the stop; the opposite
   CHoCH that ends it is read on the 5m confirmation timeframe and staleness is counted in 5m candles.
   A score dip, a check flipping, or the latest candle alone disagreeing does NOT end it; the panel shows the fresh
   read next to the locked setup so nothing is hidden.

State is per instrument, kept in memory and in the kv table so a restart doesn't drop an active setup. commit=False
(the dashboard's read-only view) computes the same overlay without advancing the state.
"""
from __future__ import annotations

import copy
import threading
from typing import Optional

from . import db
from .plan import evaluate_outcome
from .topdown import early_exit

MAX_AGE = 20
ACTIONABLE = ("TAKE", "CONSIDER")
_mem: dict[int, dict] = {}
_lock = threading.Lock()


def _get(iid: int) -> dict:
    if iid not in _mem:
        _mem[iid] = db.kv_get(f"lock:{iid}") or {"setup": None, "pending": None, "last": None}
    return copy.deepcopy(_mem[iid])


def _put(iid: int, st: dict) -> None:
    _mem[iid] = copy.deepcopy(st)
    db.kv_set(f"lock:{iid}", st)


def clear(iid: int) -> None:
    with _lock:
        _put(iid, {"setup": None, "pending": None, "last": None})


LEVELS = ("verdict", "direction", "score", "entry", "limitEntry", "stop", "tp1", "tp2", "target", "rr", "rr1", "rr2")
# The reasons behind a call. Saved with a confirmed setup so that, while it is locked, the panel explains the call it
# shows (the setup's checks and score), not whatever the latest candle reads.
WHY = ("checks", "blockers", "roles", "patterns", "rawVerdict", "headline", "poi")


def _ended(setup: dict, p: dict, candles: list[dict], plan_sec: int, now_ms: Optional[int] = None
           ) -> Optional[tuple[str, str]]:
    d = 1 if setup["direction"] == "LONG" else -1
    start = setup["t"] + plan_sec * 1000
    path = [c for c in candles if c["t"] >= start]
    res = evaluate_outcome(setup["direction"], start - 1, setup["stop"], setup["target"], setup["entry"], path,
                           max_candles=10 ** 9)
    rules = setup.get("exitRules")
    if rules:  # top-down engine: 1m exits run on every closed entry candle, before the stop is reached
        sec = int(rules.get("entrySec") or plan_sec)
        closed = [c for c in path if now_ms is None or c["t"] + sec * 1000 <= now_ms]
        ex = early_exit(setup["direction"], rules, closed)
        if ex and (res is None or ex["t"] < res["closedT"]):
            r = (ex["exit"] - setup["entry"]) * d / (abs(setup["entry"] - setup["stop"]) or 1)
            return "exit", f"exit now at about {ex['exit']:.6g} ({r:+.2f}R): {ex['reason']}"
    if res and res["status"] == "loss":
        return "stopped", f"stop {setup['stop']:.6g} was hit"
    if res and res["status"] == "win":
        return "target", f"target {setup['target']:.6g} was reached"
    events = p.get("confirmEvents") if rules else (p.get("smc") or {}).get("events", [])
    for e in events or []:
        if e.get("t", 0) > setup["t"] and e.get("type") == "CHoCH" and (e.get("dir") == "bull") != (d > 0):
            return "invalidated", f"an opposite CHoCH printed at {e['level']:.6g}: the premise is broken, exit"
    if p.get("verdict") == "TAKE" and p.get("direction") and p["direction"] != setup["direction"]:
        return "invalidated", f"an opposite {p['direction']} setup now scores TAKE ({p['score']}/100)"
    age_sec = int((rules or {}).get("confirmSec") or plan_sec)
    age = (p["t"] - setup["t"]) // (age_sec * 1000) if p.get("t") else 0
    if age >= MAX_AGE:
        return "expired", f"no stop or target in {age} candles: the idea went stale"
    return None


def apply(iid: int, p: dict, candles: list[dict], plan_sec: int, confirm: int, commit: bool, now_ms: int) -> dict:
    """Overlay the stable view on a freshly built plan. Returns a new dict; `p` is not modified."""
    out = copy.deepcopy(p)
    fresh = {k: p.get(k) for k in LEVELS}
    fresh["headline"] = p.get("headline")
    out["fresh"] = fresh
    t = p.get("t")
    if t is None:
        return out
    with _lock:
        st = _get(iid)
        setup = st.get("setup")
        if setup:
            end = _ended(setup, p, candles, plan_sec, now_ms)
            if end is None:
                age = (t - setup["t"]) // (int((setup.get("exitRules") or {}).get("confirmSec") or plan_sec) * 1000)
                d = 1 if setup["direction"] == "LONG" else -1
                risk = abs(setup["entry"] - setup["stop"]) or 1
                price = candles[-1]["c"] if candles else setup["entry"]
                out.update({k: setup.get(k) for k in LEVELS})
                out["management"] = setup.get("management") or out.get("management")
                out["exitRules"] = setup.get("exitRules")
                why = setup.get("why")
                if why:
                    out.update({k: why.get(k) for k in WHY if k != "headline"})
                    out["whyHeadline"] = why.get("headline")
                out["whyAt"] = setup["t"]
                agree = fresh["direction"] == setup["direction"] and fresh["verdict"] in ACTIONABLE
                out["headline"] = (f"{setup['direction']} setup confirmed {age} candle(s) ago is still valid; levels are "
                                   f"unchanged. " + ("The latest candle agrees." if agree else
                                                     f"The latest candle alone reads {fresh['verdict']}"
                                                     f"{' ' + fresh['direction'] if fresh['direction'] else ''}; that is not "
                                                     "a reason to exit. Your stop is."))
                out["lock"] = {"status": "active", "since": setup["t"], "confirmedAt": setup.get("confirmedAt"),
                               "candles": age, "maxAge": MAX_AGE, "progressR": (price - setup["entry"]) * d / risk}
                return out
            st["setup"] = None
            st["last"] = {"status": end[0], "reason": end[1], "t": t, "direction": setup["direction"]}
        pend = st.get("pending")
        if p.get("engine") == "topdown":
            confirm = 1  # the 5m break after the 15m level IS the confirmation; the 1m trigger is the entry
        if fresh["verdict"] in ACTIONABLE and fresh["direction"]:
            if pend and pend["direction"] == fresh["direction"] and pend["t"] == t:
                count = pend["count"]
            elif pend and pend["direction"] == fresh["direction"] and pend["t"] < t:
                count = pend["count"] + 1
            else:
                count = 1
            if count >= confirm:
                st["setup"] = {**{k: fresh[k] for k in LEVELS}, "t": t, "confirmedAt": now_ms,
                               "management": p.get("management"), "exitRules": p.get("exitRules"),
                               "why": {k: p.get(k) for k in WHY}}
                out["whyAt"] = t
                st["pending"] = None
                out["lock"] = {"status": "new", "since": t, "confirmedAt": now_ms, "candles": 0, "maxAge": MAX_AGE,
                               "confirmedOver": count}
                if confirm > 1:
                    out["headline"] = f"Confirmed over {count} candle closes. " + (p.get("headline") or "")
            else:
                st["pending"] = {"direction": fresh["direction"], "t": t, "count": count}
                out["verdict"] = "WAIT"
                out["lock"] = {"status": "confirming", "have": count, "need": confirm}
                out["headline"] = (f"{fresh['direction']} setup forming ({count}/{confirm}): wait for the next candle "
                                   "close to confirm it. Levels below are a preview, not a signal.")
        else:
            if pend and pend["t"] < t:
                st["pending"] = None
            last = st.get("last")
            if last and t - last["t"] <= 3 * plan_sec * 1000:
                out["lock"] = {"status": last["status"], "reason": last["reason"], "direction": last["direction"]}
                if last["status"] in ("exit", "invalidated"):
                    out["headline"] = (f"EXIT the {last['direction']} position: {last['reason']}. "
                                       + (out.get("headline") or ""))
        if commit:
            _put(iid, st)
    return out
