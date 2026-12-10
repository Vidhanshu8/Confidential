"""Entries for the India index read that don't walk into the range's liquidity grab.

The index read (india.py) says which way NIFTY / BANKNIFTY is more likely to go. That direction can be right while an
entry at market is wrong: when the index is stuck in a range, the obvious stops sit just beyond the range's high and
low, and the market usually takes them before it moves. A stop placed there gets swept, then the call works without
you. So inside a range there is no market entry. There are two ways in:

  * Sweep: price takes the range edge AGAINST the bias (below the low for a long), a 5m candle closes back inside
    within RECLAIM_N candles, then a 1m candle breaks above the high of the three before it. Entry at that 1m close,
    stop beyond the sweep's wick, TP1 the other side of the range (partials), TP2 the next level beyond it (needs
    MIN_RR2). The grab that would
    have stopped a market entry becomes the signal.
  * Breakout: BREAK_N 5m closes beyond the range edge WITH the bias, then a retest of the edge that closes back outside
    it (within RETEST_N candles). Entry at the retest close, stop back inside the range, targets a range's width on.

Outside a range (trending), the read's market entry stands. A range is RANGE_MIN+ closed 5m candles of today whose
high-low span is at most RANGE_ATR x the 5m ATR, going back and forth (net drift at most half the span, the closes
crossing the middle of the band twice or more): a slow grind in one direction is a trend, not a range. For index
options (NIFTY, BANKNIFTY ...) the read passes rotation=False: a slow grind counts as a range too, because a bought
option loses to theta while the index crawls, so it waits for the sweep or the breakout there as well.

Pure functions; the lock that holds a confirmed setup is indialock.py. Advice only: nothing here places orders.
"""
from __future__ import annotations

from typing import Optional

RANGE_MIN = 8        # 5m candles (40 min) inside a narrow band = a range
RANGE_ATR = 2.5      # ... whose span is at most this many 5m ATRs
MAX_DRIFT = 0.5      # ... that ends no more than this share of its span from where it started (not a slow grind)
RECLAIM_N = 3        # a poke beyond the range must close back inside within this many 5m candles to be a sweep
BREAK_N = 2          # 5m closes beyond the range edge (without a reclaim) = a breakout
TRIGGER_N = 6        # 5m candles after the reclaim in which the 1m trigger may come
RETEST_N = 12        # 5m candles after a breakout in which the retest may come
FRESH_MS = 10 * 60_000   # a trigger older than this when first seen is a missed entry, not a signal
MIN_RR2 = 1.5        # T2 must pay at least this (TP1, the far edge of the range, is for partials)


def _rotates(w: list[dict], hi: float, lo: float) -> bool:
    """Back and forth, not a slow grind: little net drift, and the closes cross the middle of the band 2+ times."""
    mid = (hi + lo) / 2
    if abs(w[-1]["c"] - w[0]["o"]) > MAX_DRIFT * (hi - lo):
        return False
    sides = [c["c"] > mid for c in w]
    return sum(1 for a, b in zip(sides, sides[1:]) if a != b) >= 2


def _box_ending(cs: list[dict], i: int, atr: float, rotation: bool = True) -> Optional[dict]:
    """The longest window of 5m candles ending at i that qualifies as a range."""
    hi, lo, best = float("-inf"), float("inf"), None
    for s in range(i, -1, -1):
        hi, lo = max(hi, cs[s]["h"]), min(lo, cs[s]["l"])
        if hi - lo > RANGE_ATR * atr:
            break
        if i - s + 1 >= RANGE_MIN and (not rotation or _rotates(cs[s:i + 1], hi, lo)):
            best = {"hi": hi, "lo": lo, "since": cs[s]["t"], "n": i - s + 1}
    return best


def scan(b5: list[dict], atr: float, rotation: bool = True) -> dict:
    """Walk today's closed 5m candles: form a range, then follow pokes beyond it (sweep or breakout).
    Returns {"box": active range or None, "poke": unresolved poke or None, "events": [...]}"""
    box, poke, events = None, None, []
    for i, c in enumerate(b5):
        if box is None:
            box = _box_ending(b5, i, atr, rotation)
            if box:
                box["formed"] = c["t"]
            continue
        if poke is None:
            if c["l"] >= box["lo"] and c["h"] <= box["hi"]:
                box["n"] += 1
                continue
            side = "low" if box["lo"] - c["l"] >= c["h"] - box["hi"] else "high"
            poke = {"side": side, "t": c["t"], "ext": c["l"] if side == "low" else c["h"], "closes": 0, "n": 0}
        poke["n"] += 1
        poke["ext"] = min(poke["ext"], c["l"]) if poke["side"] == "low" else max(poke["ext"], c["h"])
        edge = box["lo"] if poke["side"] == "low" else box["hi"]
        beyond = c["c"] < edge if poke["side"] == "low" else c["c"] > edge
        if not beyond:   # closed back inside: the liquidity beyond the edge was taken, the range holds
            events.append({"type": "sweep", "side": poke["side"], "ext": poke["ext"], "t": c["t"],
                           "box": {k: box[k] for k in ("hi", "lo", "since")}})
            poke = None
            continue
        poke["closes"] += 1
        if poke["closes"] >= BREAK_N or poke["n"] > RECLAIM_N:
            events.append({"type": "break", "side": poke["side"], "t": c["t"], "level": edge,
                           "box": {k: box[k] for k in ("hi", "lo", "since")}})
            box, poke = None, None
    return {"box": box, "poke": poke, "events": events}


def _targets(direction: str, entry: float, risk: float, first: float, levels: list[dict], width: float,
             first_name: str) -> tuple[dict, dict]:
    d = 1 if direction == "LONG" else -1
    t1 = {"name": first_name, "price": first}
    ahead = sorted((x for x in levels if (x["price"] - first) * d > 0.25 * width), key=lambda x: (x["price"] - entry) * d)
    t2 = next((x for x in ahead if (x["price"] - entry) * d >= 2 * risk), None) \
        or {"name": "range width", "price": first + d * width}
    return t1, t2


def _plan(direction: str, kind: str, entry: float, stop: float, t1: dict, t2: dict, structure: float, t: int,
          stop_at: str) -> dict:
    risk = abs(entry - stop)
    return {"direction": direction, "kind": kind, "entry": entry, "stop": stop, "stopAt": stop_at, "risk": risk,
            "tp1": t1["price"], "tp1At": t1["name"], "tp2": t2["price"], "tp2At": t2["name"],
            "rr1": abs(t1["price"] - entry) / risk if risk else None, "rr2": abs(t2["price"] - entry) / risk if risk else None,
            "blockedBy": None, "structure": structure, "triggerT": t}


def entry_setup(direction: Optional[str], b5: list[dict], m1: list[dict], atr: float, levels: list[dict],
                now_ms: int, rotation: bool = True) -> dict:
    """How to get into the read's direction right now. rotation=False: a slow grind inside the band counts as a range
    too (index options: see the module notes).
    b5 / m1: today's CLOSED 5m / 1m index candles. Returns {"stage", "note", "range", "plan"} where stage is one of
      trend       - no range: the market entry stands (plan None here; the caller uses its own market plan)
      range       - inside a range: no entry, waiting for a sweep or a breakout
      trigger     - swept and reclaimed: waiting for the 1m trigger
      retest      - broke out with the bias: waiting for the retest
      against     - the range broke against the read: no trade
      missed      - the setup triggered too long ago, or price already ran: no chase
      ready       - plan holds the entry, stop and targets"""
    sc = scan(b5, atr, rotation) if atr and b5 else {"box": None, "poke": None, "events": []}
    box, poke, events = sc["box"], sc["poke"], sc["events"]
    rng = None
    if box:
        rng = {"hi": box["hi"], "lo": box["lo"], "since": box["since"], "candles": box["n"],
               "state": f"testing the {poke['side']}" if poke else "inside"}
    out = {"stage": "trend", "note": "", "range": rng, "plan": None}
    if not direction:
        out["note"] = "No direction from the read."
        if box:
            out["stage"] = "range"
        return out
    d = 1 if direction == "LONG" else -1
    against_side, with_side = ("low", "high") if d > 0 else ("high", "low")
    last = events[-1] if events else None
    word = "below" if d > 0 else "above"

    # 1. Swept against the bias and reclaimed: wait for the 1m trigger.
    if box and last and last["type"] == "sweep" and last["side"] == against_side and last["t"] >= box["since"] and not poke:
        bx = last["box"]
        reclaim_close = last["t"] + 300_000
        after = [c for c in m1 if c["t"] >= reclaim_close]
        trig = None
        for k, c in enumerate(after):
            if c["t"] > reclaim_close + TRIGGER_N * 300_000:
                break
            prev = (m1[:len(m1) - len(after) + k])[-3:]
            if len(prev) == 3 and (c["c"] - (max(x["h"] for x in prev) if d > 0 else min(x["l"] for x in prev))) * d > 0:
                trig = c
                break
        edge_far = bx["hi"] if d > 0 else bx["lo"]
        if trig is None:
            if now_ms > reclaim_close + TRIGGER_N * 300_000:
                out.update(stage="range", note=f"The {against_side} sweep to {last['ext']:,.1f} got no 1m follow-through: "
                                               "back to waiting.")
            else:
                out.update(stage="trigger", note=f"The range {against_side} was swept to {last['ext']:,.1f} and a 5m candle "
                                                 f"closed back inside. Waiting for a 1m break "
                                                 f"{'up' if d > 0 else 'down'} to enter.")
            return out
        entry = trig["c"]
        stop = last["ext"] - d * 0.2 * atr
        if (entry - stop) * d < 0.4 * atr:
            stop = entry - d * 0.4 * atr
        risk = (entry - stop) * d
        t1, t2 = _targets(direction, entry, risk, edge_far, levels, bx["hi"] - bx["lo"],
                          f"range {'high' if d > 0 else 'low'}")
        plan = _plan(direction, "sweep", entry, stop, t1, t2, last["ext"], trig["t"] + 60_000,
                     f"sweep {'low' if d > 0 else 'high'} {last['ext']:,.1f}")
        if now_ms - plan["triggerT"] > FRESH_MS or (plan["rr2"] or 0) < MIN_RR2:
            why = ("it triggered more than 10 minutes ago" if now_ms - plan["triggerT"] > FRESH_MS
                   else f"only {plan['rr2']:.1f}R to T2 ({plan['tp2At']})")
            out.update(stage="missed", note=f"Sweep setup, but {why}: no chase. Wait for the next one.")
            return out
        out.update(stage="ready", plan=plan,
                   note=f"Range {against_side} swept to {last['ext']:,.1f}, reclaimed on 5m, 1m broke "
                        f"{'up' if d > 0 else 'down'}: enter, stop {word} the sweep, TP1 the other side of the range.")
        return out

    # 2. Broke out: with the bias -> wait for the retest; against it -> no trade.
    if not box and last and last["type"] == "break":
        bx, lvl = last["box"], last["level"]
        width = bx["hi"] - bx["lo"]
        later = [c for c in b5 if c["t"] > last["t"]]
        if last["side"] == against_side:
            if len(later) <= RETEST_N:
                out.update(stage="against", note=f"The range broke {word} {lvl:,.1f}, against the read: no trade "
                                                 "until it reclaims the range or the read turns.")
                return out
        else:
            if any((c["c"] - lvl) * d < 0 for c in later):
                if len(later) <= RETEST_N:
                    out.update(stage="against", note=f"The breakout through {lvl:,.1f} failed (closed back inside): "
                                                     "no trade.")
                    return out
            else:
                rt = next((c for c in later[:RETEST_N] if (c["l"] - (lvl + 0.25 * atr) if d > 0
                                                            else (lvl - 0.25 * atr) - c["h"]) <= 0), None)
                if rt is None:
                    if len(later) <= RETEST_N:
                        out.update(stage="retest", note=f"Broke out {'above' if d > 0 else 'below'} the range at "
                                                        f"{lvl:,.1f}. Waiting for a retest of that level; no chase.")
                        return out
                else:
                    entry = rt["c"]
                    stop = (min(rt["l"], lvl - 0.3 * atr) if d > 0 else max(rt["h"], lvl + 0.3 * atr)) - d * 0.2 * atr
                    if (entry - stop) * d < 0.4 * atr:
                        stop = entry - d * 0.4 * atr
                    risk = (entry - stop) * d
                    t1, t2 = _targets(direction, entry, risk, lvl + d * width, levels, width, "range width")
                    plan = _plan(direction, "breakout", entry, stop, t1, t2, lvl, rt["t"] + 300_000,
                                 "back inside the range")
                    if now_ms - plan["triggerT"] > FRESH_MS or (plan["rr2"] or 0) < MIN_RR2:
                        out.update(stage="missed", note="Breakout retest came, but "
                                   + ("more than 10 minutes ago" if now_ms - plan["triggerT"] > FRESH_MS
                                      else f"only {plan['rr2']:.1f}R to T2") + ": no chase.")
                        return out
                    out.update(stage="ready", plan=plan,
                               note=f"Broke out of the range at {lvl:,.1f} and the retest held: enter, stop back inside "
                                    "the range, TP1 a range's width on.")
                    return out

    # 3. Inside a range (or testing an edge): no market entry.
    if box:
        span = (box["hi"] - box["lo"])
        out.update(stage="range", note=(
            f"Ranging {box['lo']:,.1f}–{box['hi']:,.1f} ({box['n'] * 5} min, {span / atr:.1f} ATR): no market entry. "
            f"Expect the stops {word} {(box['lo'] if d > 0 else box['hi']):,.1f} to be taken first. Waiting for a sweep "
            f"of the {against_side} and a 5m close back inside, or a breakout {'above' if d > 0 else 'below'} "
            f"{(box['hi'] if d > 0 else box['lo']):,.1f} and a retest."))
        return out
    out["note"] = "Not in a range: the market entry stands."
    return out
