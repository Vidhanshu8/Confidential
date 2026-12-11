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
   After a stop-out the 15m idea may still be alive (the 1m stop was hunted): until a 5m candle closes beyond the 15m
   extreme, the panel says so ("stopped-valid"), and if price then reaches TP1 it says it was a stop hunt ("hunted").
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
from .topdown import closed_beyond, early_exit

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
WHY = ("checks", "blockers", "roles", "patterns", "rawVerdict", "headline", "poi", "intraday")


def final_target(setup: dict) -> float:
    """Where the position finally exits, as the panel's management says. Managed: half at TP1, the rest to TP2 (even
    when TP1 alone already paid the minimum R:R and is the plan's "target"). Single target: the whole position at the
    target, no partials."""
    d = 1 if setup["direction"] == "LONG" else -1
    tp1, tp2 = setup.get("tp1"), setup.get("tp2")
    if (setup.get("exitStyle") or "managed") == "managed" and tp1 is not None and tp2 is not None and (tp2 - tp1) * d > 0:
        return tp2
    return setup["target"]


def _tp1_hit(setup: dict, path: list[dict]) -> Optional[dict]:
    """The candle where TP1 traded, when TP1 is a partial (managed exits, the final target beyond it) and the stop
    wasn't hit first (a candle touching both counts as the stop, as everywhere else). From the next candle on, the
    plan's management has half off and the stop at breakeven."""
    tp1, tgt = setup.get("tp1"), final_target(setup)
    if tp1 is None or tgt is None or (setup.get("exitStyle") or "managed") != "managed":
        return None
    d = 1 if setup["direction"] == "LONG" else -1
    if (tgt - tp1) * d <= 0:
        return None
    for c in path:
        if (c["l"] <= setup["stop"]) if d > 0 else (c["h"] >= setup["stop"]):
            return None
        if (c["h"] >= tp1) if d > 0 else (c["l"] <= tp1):
            return c
    return None


def _ended(setup: dict, p: dict, candles: list[dict], plan_sec: int, now_ms: Optional[int] = None
           ) -> Optional[tuple[str, str]]:
    d = 1 if setup["direction"] == "LONG" else -1
    start = setup["t"] + plan_sec * 1000
    path = [c for c in candles if c["t"] >= start]
    final = final_target(setup)
    res = evaluate_outcome(setup["direction"], start - 1, setup["stop"], final, setup["entry"], path,
                           max_candles=10 ** 9)
    h1 = _tp1_hit(setup, path)
    if h1 is not None:
        # Half is banked at TP1 and the rest runs with the stop at breakeven: coming back to the entry closes it there.
        # That is not a stop-out, and price returning to TP1 afterwards is not a stop hunt.
        rest = evaluate_outcome(setup["direction"], h1["t"], setup["entry"], final, setup["entry"], path,
                                max_candles=10 ** 9)
        if rest and rest["status"] == "loss":
            return "closed", (f"TP1 {setup['tp1']:.6g} was taken (half off), then price came back to the entry "
                              f"{setup['entry']:.6g}: the rest closed at breakeven")
        res = rest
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
        return "target", (f"TP2 {final:.6g} was reached (TP1 {setup['tp1']:.6g} taken earlier)" if h1 is not None
                          else f"target {final:.6g} was reached")
    events = p.get("confirmEvents") if rules else (p.get("smc") or {}).get("events", [])
    for e in events or []:
        if e.get("t", 0) > setup["t"] and e.get("type") == "CHoCH" and (e.get("dir") == "bull") != (d > 0):
            return "invalidated", f"an opposite CHoCH printed at {e['level']:.6g}: the premise is broken, exit"
    if p.get("verdict") == "TAKE" and p.get("direction") and p["direction"] != setup["direction"]:
        return "invalidated", f"an opposite {p['direction']} setup now scores TAKE ({p['score']}/100)"
    age_sec = int((rules or {}).get("confirmSec") or plan_sec)
    age = (p["t"] - setup["t"]) // (age_sec * 1000) if p.get("t") else 0
    if age >= MAX_AGE:
        return "expired", (f"TP1 was taken, but the rest went nowhere in {age} candles: close it" if h1 is not None
                           else f"no stop or target in {age} candles: the idea went stale")
    return None


def _after_stop(last: dict, candles: list[dict], now_ms: int) -> Optional[dict]:
    """After a stop-out: is the 15m setup still valid (no confirm-TF close beyond its extreme yet), or did price go on
    to TP1 without you (a stop hunt)? None once neither applies any more (the panel moves on)."""
    d = 1 if last["direction"] == "LONG" else -1
    csec, esec = int(last["confirmSec"]), int(last["entrySec"])
    after = [c for c in candles if c["t"] > last["stoppedT"]]
    broke = closed_beyond(last["direction"], last["structure"], after, esec, csec, now_ms)
    hit = next((c for c in after if (broke is None or c["t"] < broke["t"])
                and ((c["h"] >= last["tp1"]) if d > 0 else (c["l"] <= last["tp1"]))), None)
    side, word = last["direction"], "below" if d > 0 else "above"
    if hit is not None:
        if now_ms - hit["t"] > 3 * csec * 1000:
            return None
        return {"status": "hunted", "direction": side, "structure": last["structure"],
                "reason": f"Stop hunt: after stopping the {side} out at {last['stop']:.6g}, price went on to TP1 "
                          f"{last['tp1']:.6g}. The live test counts these to decide whether a wider stop pays."}
    if broke is not None:
        return None
    end = last["stoppedT"] + MAX_AGE * csec * 1000
    if now_ms >= end:
        return None
    left = max(1, (end - now_ms) // (csec * 1000))
    return {"status": "stopped-valid", "direction": side, "structure": last["structure"], "until": end,
            "reason": f"Stopped out of the {side} at {last['stop']:.6g}, but the 15m setup is still valid: no "
                      f"{_tf(csec)} candle has closed {word} {last['structure']:.6g} (the 15m extreme), so that stop "
                      f"was only a wick. Don't re-enter blindly or average down: take it again only on a NEW "
                      f"{_tf(esec)} trigger with fresh size (up to {left} more {_tf(csec)} candles)."}


def _tf(sec: int) -> str:
    return f"{sec // 3600}h" if sec >= 3600 and sec % 3600 == 0 else f"{sec // 60}m"


def apply(iid: int, p: dict, candles: list[dict], plan_sec: int, confirm: int, commit: bool, now_ms: int) -> dict:
    """Overlay the stable view on a freshly built plan. Returns a new dict; `p` is not modified."""
    out = copy.deepcopy(p)
    fresh = {k: p.get(k) for k in LEVELS}
    fresh["headline"] = p.get("headline")
    fresh["rawVerdict"] = p.get("rawVerdict", p.get("verdict"))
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
                h1 = _tp1_hit(setup, [c for c in candles if c["t"] >= setup["t"] + plan_sec * 1000])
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
                               "candles": age, "maxAge": MAX_AGE, "progressR": (price - setup["entry"]) * d / risk,
                               "tp1Hit": h1 is not None, "tp1At": h1["t"] if h1 else None}
                if h1 is not None:
                    out["headline"] = (f"TP1 {setup['tp1']:.6g} reached: take half off and move the stop to breakeven "
                                       f"{setup['entry']:.6g}; the rest runs to {final_target(setup):.6g}. "
                                       + out["headline"])
                return out
            st["setup"] = None
            st["last"] = {"status": end[0], "reason": end[1], "t": t, "direction": setup["direction"]}
            xr = setup.get("exitRules") or {}
            if end[0] == "stopped" and xr.get("structure") is not None:
                # Remember the 15m idea: a stop-out under the 1m swing doesn't kill it (see _after_stop).
                st["last"].update(structure=xr["structure"], confirmSec=xr.get("confirmSec") or plan_sec,
                                  entrySec=xr.get("entrySec") or plan_sec, stop=setup["stop"],
                                  tp1=setup.get("tp1") or setup["target"], stoppedT=t)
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
                st["setup"] = {**{k: fresh[k] for k in LEVELS}, "exitStyle": p.get("exitStyle") or "managed",
                               "t": t, "confirmedAt": now_ms,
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
            after = _after_stop(last, candles, now_ms) if last and last.get("structure") is not None else None
            if after:
                out["lock"] = after
                out["headline"] = ("Stopped out, but the 15m setup is still valid. " if after["status"] == "stopped-valid"
                                   else "Stop hunt: price reached TP1 after the stop. ") + (out.get("headline") or "")
            elif last and t - last["t"] <= 3 * plan_sec * 1000:
                out["lock"] = {"status": last["status"], "reason": last["reason"], "direction": last["direction"]}
                if last["status"] in ("exit", "invalidated"):
                    out["headline"] = (f"EXIT the {last['direction']} position: {last['reason']}. "
                                       + (out.get("headline") or ""))
        if commit:
            _put(iid, st)
    return out
