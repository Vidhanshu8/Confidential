"""Hold an India index setup once it is confirmed, so the levels you acted on never quietly move.

The index read (india.py) is rebuilt from scratch on every refresh, and its market entry is always the current price:
left alone, a dip toward the stop just re-anchors the plan lower and the panel never says you were stopped. This lock
fixes that:

  * Confirmation. A sweep or breakout setup (indiasetup.py) is its own confirmation and locks when the options read
    first says TRADE on it. A market-entry plan must hold its direction over two consecutive closed 5m candles first
    (the panel says "forming" meanwhile), so a score wobbling around the threshold doesn't flip it.
  * Lock. Entry, stop, T1, T2 and the suggested strike stay fixed. A score dip or a fresh read that disagrees does
    NOT end it (the fresh read is shown beside it). It ends on: the stop (after T1, the stop is the entry), T2, a 5m
    close back through the setup's structure (the sweep's wick, or the broken range edge), the read giving the
    opposite trade, 15:15, or two hours without reaching T1.
  * After a stop-out on a sweep / breakout setup: "stopped-valid" while no 5m candle has closed beyond the structure
    (the stop was only a wick: re-enter only on a new trigger), "hunted" if price then reaches T1.

State is per index, in memory and in the kv table so a restart keeps an open setup. Advice only: no orders.
"""
from __future__ import annotations

import copy
import threading
from datetime import datetime
from typing import Optional

from . import db
from .options import IST
from .topdown import closed_beyond, closes_bucket

EXIT_MIN = 15 * 60 + 15
STALE_MS = 120 * 60_000
AFTER_STOP_MS = 60 * 60_000      # how long "stopped, but still valid" is offered after a stop-out
_mem: dict[str, dict] = {}
_lock = threading.Lock()
KEEP = ("direction", "kind", "entry", "stop", "stopAt", "risk", "tp1", "tp1At", "tp2", "tp2At", "rr1", "rr2",
        "structure", "triggerT", "blockedBy")


def _mins(t: int) -> int:
    d = datetime.fromtimestamp(t / 1000, IST)
    return d.hour * 60 + d.minute


def _day(t: int) -> str:
    return datetime.fromtimestamp(t / 1000, IST).strftime("%Y-%m-%d")


def _get(sym: str) -> dict:
    if sym not in _mem:
        _mem[sym] = db.kv_get(f"ilock:{sym}") or {"setup": None, "last": None, "pending": None}
    return copy.deepcopy(_mem[sym])


def _put(sym: str, st: dict) -> None:
    _mem[sym] = copy.deepcopy(st)
    db.kv_set(f"ilock:{sym}", st)


def clear(sym: str) -> None:
    with _lock:
        _put(sym, {"setup": None, "last": None, "pending": None})


def _ended(su: dict, path: list[dict], fresh_dir: Optional[str]) -> tuple[Optional[tuple], bool]:
    """(status, reason, t, exit) when the locked setup ended on these closed 1m candles, and whether T1 was reached."""
    d = 1 if su["direction"] == "LONG" else -1
    stop, tp1_hit = su["stop"], False
    for c in path:
        if _mins(c["t"]) >= EXIT_MIN:
            return ("exit", "15:15: close intraday positions now", c["t"], c["o"]), tp1_hit
        if (c["l"] <= stop) if d > 0 else (c["h"] >= stop):
            if tp1_hit:
                return ("closed", f"T1 {su['tp1']:,.1f} was taken, the rest stopped at breakeven", c["t"], stop), True
            return ("stopped", f"stop {stop:,.1f} was hit", c["t"], stop), False
        if (c["h"] >= su["tp2"]) if d > 0 else (c["l"] <= su["tp2"]):
            return ("target", f"T2 {su['tp2']:,.1f} was reached", c["t"], su["tp2"]), True
        if not tp1_hit and ((c["h"] >= su["tp1"]) if d > 0 else (c["l"] <= su["tp1"])):
            tp1_hit, stop = True, su["entry"]
        if (su.get("structure") is not None and closes_bucket(c["t"], 60, 300)
                and (c["c"] - su["structure"]) * d < 0):
            return ("invalidated", f"a 5m candle closed {'below' if d > 0 else 'above'} {su['structure']:,.1f} "
                                   f"({su['stopAt']}): the setup broke, exit now", c["t"], c["c"]), tp1_hit
    if fresh_dir and fresh_dir != su["direction"]:
        t = path[-1]["t"] if path else su["t"]
        return ("invalidated", f"the read now gives a {fresh_dir} trade: exit the {su['direction']}", t, None), tp1_hit
    if path and path[-1]["t"] - su["t"] >= STALE_MS and not tp1_hit:
        return ("expired", "two hours without reaching T1: the idea went stale", path[-1]["t"], path[-1]["c"]), False
    return None, tp1_hit


def _after_stop(last: dict, m1: list[dict], now_ms: int) -> Optional[dict]:
    d = 1 if last["direction"] == "LONG" else -1
    after = [c for c in m1 if c["t"] > last["t"]]
    broke = closed_beyond(last["direction"], last["structure"], after, 60, 300, now_ms)
    hit = next((c for c in after if (broke is None or c["t"] < broke["t"])
                and ((c["h"] >= last["tp1"]) if d > 0 else (c["l"] <= last["tp1"]))), None)
    if hit is not None:
        if now_ms - hit["t"] > 15 * 60_000:
            return None
        return {"status": "hunted", "direction": last["direction"],
                "reason": f"Stop hunt: after stopping the {last['direction']} out at {last['stop']:,.1f}, the index went on "
                          f"to T1 {last['tp1']:,.1f}. The options live test counts these per entry style."}
    if broke is not None or now_ms - last["t"] > AFTER_STOP_MS or _mins(now_ms) >= EXIT_MIN:
        return None
    return {"status": "stopped-valid", "direction": last["direction"], "structure": last["structure"],
            "reason": f"Stopped out of the {last['direction']} at {last['stop']:,.1f}, but the setup is still valid: no "
                      f"5m candle has closed {'below' if d > 0 else 'above'} {last['structure']:,.1f} ({last['stopAt']}), "
                      "so the stop was only a wick. Don't average down or re-enter blindly: take it again only on a NEW "
                      "trigger, with fresh size."}


def check(sym: str, ib: dict, m1: list[dict], now_ms: int) -> None:
    """Before the options verdict: overlay an active locked setup on the read (ib, modified in place), or end it."""
    if not ib.get("ok"):
        return
    today = [c for c in m1 if _day(c["t"]) == _day(now_ms) and c["t"] + 60_000 <= now_ms]
    fresh = ib.get("plan")
    with _lock:
        st = _get(sym)
        su = st.get("setup")
        if su and su["day"] != _day(now_ms):
            st["setup"], su = None, None
        if su:
            end, tp1_hit = _ended(su, [c for c in today if c["t"] >= su["t"]], fresh and fresh["direction"])
            if end is None:
                d = 1 if su["direction"] == "LONG" else -1
                price = today[-1]["c"] if today else su["entry"]
                ib["fresh"] = {"bias": ib["bias"], "score": ib["score"], "plan": fresh, "headline": ib["headline"]}
                ib["plan"] = {k: su.get(k) for k in KEEP}
                agree = fresh is not None and fresh["direction"] == su["direction"]
                new = now_ms - su["lockedAt"] < 5 * 60_000
                ib["lock"] = {"status": "new" if new else "active", "since": su["t"], "kind": su["kind"],
                              "direction": su["direction"], "pick": su.get("pick"), "tp1Hit": tp1_hit,
                              "minutes": max(0, (now_ms - su["t"]) // 60_000),
                              "progressR": (price - su["entry"]) * d / (su["risk"] or 1)}
                ib["headline"] = (
                    f"{su['direction']} {sym} locked {_hhmm(su['t'])} ({_kind(su['kind'])}): entry {su['entry']:,.1f}, "
                    f"stop {(su['entry'] if tp1_hit else su['stop']):,.1f}{' (breakeven after T1)' if tp1_hit else ''}, "
                    f"T1 {su['tp1']:,.1f}, T2 {su['tp2']:,.1f}. Levels are fixed. "
                    + ("The latest read agrees." if agree else
                       f"The latest read alone says {ib['bias']} {ib['score']:+d}; that is not a reason to exit. Your stop is."))
                _put(sym, st)
                return
            st["setup"] = None
            st["last"] = {"status": end[0], "reason": end[1], "t": end[2], "direction": su["direction"],
                          "structure": su.get("structure"), "stop": su["stop"], "tp1": su["tp1"],
                          "stopAt": su.get("stopAt")}
            st["pending"] = None
        last = st.get("last")
        if last and _day(last["t"]) == _day(now_ms):
            info = None
            if last["status"] == "stopped" and last.get("structure") is not None:
                info = _after_stop(last, today, now_ms)
            if info:
                ib["lock"] = info
                ib["headline"] = info["reason"] + " " + ib["headline"]
            elif now_ms - last["t"] <= 15 * 60_000:
                ib["lock"] = {"status": last["status"], "reason": last["reason"], "direction": last["direction"]}
                if last["status"] in ("exit", "invalidated"):
                    ib["headline"] = f"EXIT the {last['direction']} now: {last['reason']}. " + ib["headline"]
        _put(sym, st)


def confirm(sym: str, ib: dict, trade: bool, pick: Optional[str], now_ms: int) -> Optional[str]:
    """After the options verdict: lock a new setup. Returns "new" (locked now), "forming" (market entry waiting for
    its second 5m close) or None. Never called with an active lock in place (check() put its plan on the read)."""
    p = ib.get("plan")
    if (ib.get("lock") or {}).get("status") in ("active", "new"):
        return None
    with _lock:
        st = _get(sym)
        if not trade or not p:
            if st.get("pending") and (not p or p["direction"] != st["pending"]["direction"]):
                st["pending"] = None
                _put(sym, st)
            return None
        bucket = (now_ms // 300_000) * 300_000
        if p.get("kind") == "market":
            pend = st.get("pending")
            if not pend or pend["direction"] != p["direction"] or bucket - pend["bucket"] > 300_000:
                st["pending"] = {"direction": p["direction"], "bucket": bucket}
                _put(sym, st)
                return "forming"
            if pend["bucket"] == bucket:
                return "forming"
        st["setup"] = {**{k: p.get(k) for k in KEEP}, "t": now_ms, "lockedAt": now_ms, "day": _day(now_ms),
                       "pick": pick}
        st["pending"] = None
        _put(sym, st)
    ib["lock"] = {"status": "new", "since": now_ms, "kind": p.get("kind"), "direction": p["direction"], "pick": pick,
                  "tp1Hit": False, "minutes": 0, "progressR": 0.0}
    return "new"


def _hhmm(t: int) -> str:
    return datetime.fromtimestamp(t / 1000, IST).strftime("%H:%M")


def _kind(k: Optional[str]) -> str:
    return {"sweep": "range sweep", "breakout": "breakout retest", "market": "market entry"}.get(k or "", k or "")
