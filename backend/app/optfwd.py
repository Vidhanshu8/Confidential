"""Live forward test of the index-options suggestions (NIFTY, BANKNIFTY ...): shadow trades graded on real premiums.

When the options read says TRADE, both the ATM and the ITM card are recorded (so the two can be compared); when it
says SELL (walled), each hedged spread is. Exits follow what the card tells the trader, on the INDEX's 1m candles:

  * Buy: stop when the index trades back to the plan's stop; half off at T1 and the rest's stop moves to the index
    entry (breakeven); the rest exits at T2; anything still open exits at 15:15. A candle that touches both the stop
    and a target counts as the stop (conservative).
  * Sell (credit spread): exit when a 5m candle closes beyond the stop level, else at 15:15.

Prices are real: the buy entry is the ask (the credit: short bid - long ask) at the signal; each exit uses the option's
last traded price in the first stored chain snapshot at or after the exit time (snapshots every 3 minutes). Only when
a strike isn't in the snapshot is it priced with Black-Scholes at the entry IV. R = P&L per unit / premium at risk.

Advice only: nothing here places orders.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from . import db
from .options import IST, bs, years_to

EXIT_MIN = 15 * 60 + 15
SNAP_WAIT_MS = 7 * 60_000     # use a snapshot at most this long after the exit trigger


def _mins(t: int) -> int:
    d = datetime.fromtimestamp(t / 1000, IST)
    return d.hour * 60 + d.minute


def _day(t: int) -> str:
    return datetime.fromtimestamp(t / 1000, IST).strftime("%Y-%m-%d")


def _exit_ms(t: int) -> int:
    d = datetime.fromtimestamp(t / 1000, IST).replace(hour=15, minute=15, second=0, microsecond=0)
    return int(d.timestamp() * 1000)


# ---------------------------------------------------------------- recording
def from_analysis(a: dict, now_ms: int) -> list[dict]:
    """Shadow trades to open for one options read (empty unless it's a live TRADE or SELL (walled))."""
    m, ib = a.get("menu") or {}, a.get("indexBias") or {}
    if not m or m.get("preview") or ib.get("blocked"):
        return []
    out = []
    base = {"symbol": a["symbol"], "expiry": a["expiry"]["date"], "expiry_ms": a["expiry"]["t"], "opened_t": now_ms,
            "lot": a["lotSize"], "score": ib.get("score"), "spot": a["spot"],
            "checks": [{"key": c["key"], "vote": c["vote"]} for c in ib.get("checks") or []]}
    pick = (m.get("pick") or {}).get("label")
    if a["verdict"] == "TRADE":
        p = ib.get("plan") or {}
        for c in m.get("buy") or []:
            entry = c.get("ask") or c["ltp"]
            # The card's premium stop is a model price at the index stop; keep its distance from the card's entry.
            risk = max(0.05, c["entry"] - c["stop"])
            out.append({**base, "side": "buy", "tag": c["tag"], "label": c["label"], "direction": p.get("direction"),
                        "legs": [{"action": "BUY", "strike": c["strike"], "kind": c["kind"], "iv": c["iv"], "px": entry}],
                        "entry": entry, "risk": risk, "stop_idx": p.get("stop"), "tp1_idx": p.get("tp1"),
                        "tp2_idx": p.get("tp2"), "be_idx": p.get("entry"), "picked": int(c["label"] == pick)})
    elif a["verdict"] == "SELL (walled)":
        for x in m.get("sell") or []:
            sl, bl = x["legs"]
            kind = sl["kind"]
            out.append({**base, "side": "sell", "tag": "walled " + kind, "label": x["label"],
                        "direction": "SHORT" if kind == "CE" else "LONG",   # the side that loses if price breaks out
                        "legs": [{"action": "SELL", "strike": sl["strike"], "kind": kind, "iv": None, "px": sl["premium"]},
                                 {"action": "BUY", "strike": bl["strike"], "kind": kind, "iv": None, "px": bl["premium"]}],
                        "entry": x["credit"], "risk": max(0.05, x["lossAtStopPerLot"] / a["lotSize"]),
                        "stop_idx": x["stopIndex"], "tp1_idx": None, "tp2_idx": None, "be_idx": None, "picked": 1})
    return out


def record(a: dict, now_ms: int) -> list[int]:
    """Open shadow trades for this read, unless this symbol already has one running."""
    if db.optfwd_list(symbol=a["symbol"], status="open"):
        return []
    return [db.optfwd_add(t) for t in from_analysis(a, now_ms)]


# ---------------------------------------------------------------- grading
def _px_at(snaps: list[dict], t: int, strike: float, kind: str) -> Optional[float]:
    side = "c" if kind == "CE" else "p"
    for s in snaps:
        if t <= s["t"] <= t + SNAP_WAIT_MS:
            r = next((r for r in s["rows"] if r["k"] == strike), None)
            return r[side][0] if r and r[side][0] else None
        if s["t"] > t + SNAP_WAIT_MS:
            return None
    return None


def _value(tr: dict, snaps: list[dict], t: int, index_px: float) -> tuple[float, str]:
    """Net value per unit of the position's legs at time t (bought legs +, sold legs -) and where it came from."""
    total, src = 0.0, "snapshot"
    for lg in tr["legs"]:
        px = _px_at(snaps, t, lg["strike"], lg["kind"])
        if px is None:
            src = "model"
            iv = lg.get("iv") or 0.15
            px = bs(index_px, lg["strike"], years_to(tr["expiry_ms"], t), iv, lg["kind"])
        total += px if lg["action"] == "BUY" else -px
    return total, src


def grade(tr: dict, candles: list[dict], snaps: list[dict], now_ms: int) -> Optional[dict]:
    """The exit of an open shadow trade, or None while it's still running. candles: index 1m (any span)."""
    # Candles that start after the signal, same session, regular hours only.
    cs = [c for c in candles if c["t"] >= tr["opened_t"] and _day(c["t"]) == _day(tr["opened_t"])
          and _mins(c["t"]) < 15 * 60 + 30]
    long_ = tr["direction"] == "LONG"
    stop = tr["stop_idx"]
    half = None
    exit_t, exit_idx, reason = None, None, None
    if tr["side"] == "buy":
        for c in cs:
            if _mins(c["t"]) >= EXIT_MIN:
                exit_t, exit_idx, reason = c["t"], c["o"], "time (15:15)"
                break
            hit_stop = c["l"] <= stop if long_ else c["h"] >= stop
            if hit_stop:
                exit_t, exit_idx, reason = c["t"] + 60_000, stop, "breakeven stop" if half else "stop"
                break
            if half is None and tr["tp1_idx"] is not None and (c["h"] >= tr["tp1_idx"] if long_ else c["l"] <= tr["tp1_idx"]):
                half = (c["t"] + 60_000, tr["tp1_idx"])
                stop = tr["be_idx"]
            if tr["tp2_idx"] is not None and (c["h"] >= tr["tp2_idx"] if long_ else c["l"] <= tr["tp2_idx"]):
                exit_t, exit_idx, reason = c["t"] + 60_000, tr["tp2_idx"], "T2"
                break
    else:
        # Credit spread: out when a 5m candle CLOSES beyond the stop level (direction = the losing breakout side).
        buckets: dict[int, dict] = {}
        for c in cs:
            b = (c["t"] // 300_000) * 300_000
            k = buckets.setdefault(b, {"t": b, "c": c["c"], "last": c["t"]})
            k["c"], k["last"] = c["c"], c["t"]
        for b in sorted(buckets.values(), key=lambda x: x["t"]):
            if _mins(b["last"]) >= EXIT_MIN:
                exit_t, exit_idx, reason = b["last"], b["c"], "time (15:15)"
                break
            if b["last"] < b["t"] + 240_000:      # the 5m candle hasn't closed yet
                continue
            if (b["c"] > stop) if not long_ else (b["c"] < stop):
                exit_t, exit_idx, reason = b["t"] + 300_000, b["c"], "stop (5m close beyond)"
                break
    if exit_t is None:
        # Still running, unless the session is over (no candles after 15:15 arrived, e.g. a data gap).
        if now_ms < _exit_ms(tr["opened_t"]) + 20 * 60_000:
            return None
        last = cs[-1] if cs else None
        exit_t, exit_idx, reason = _exit_ms(tr["opened_t"]), (last["c"] if last else tr["spot"]), "time (session end)"
    val, src = _value(tr, snaps, exit_t, exit_idx)
    if tr["side"] == "buy":
        pnl = val - tr["entry"]
        hv = None
        if half:
            hv, hsrc = _value(tr, snaps, half[0], half[1])
            src = "snapshot" if src == hsrc == "snapshot" else "model"
            pnl = 0.5 * (hv - tr["entry"]) + 0.5 * (val - tr["entry"])
        exit_px = val
    else:
        cost = -val                      # the position is short: closing it costs the short leg minus the long leg
        pnl = tr["entry"] - cost         # credit received minus the cost to close
        hv, exit_px = None, cost
    return {"status": "closed", "closed_t": exit_t, "exit": exit_px, "exit_idx": exit_idx, "exit_reason": reason,
            "half_t": half[0] if half else None, "half_exit": hv, "pnl_unit": pnl, "pnl_lot": pnl * tr["lot"],
            "r": pnl / tr["risk"] if tr["risk"] else None, "price_source": src}


# ---------------------------------------------------------------- summary
def summary(trades: list[dict]) -> dict:
    closed = [t for t in trades if t["status"] == "closed" and t["r"] is not None]

    def stats(ts):
        if not ts:
            return {"n": 0}
        rs = [t["r"] for t in ts]
        return {"n": len(ts), "winRate": 100 * sum(1 for r in rs if r > 0) / len(ts), "avgR": sum(rs) / len(ts),
                "totalR": sum(rs), "pnlPerLot": sum(t["pnl_lot"] for t in ts)}

    groups: dict[str, list] = {}
    for t in closed:
        for g in (f"{t['symbol']} · all", f"{t['symbol']} · {t['side']} {t['tag']}"):
            groups.setdefault(g, []).append(t)
    return {"overall": stats(closed), "picked": stats([t for t in closed if t["picked"]]),
            "groups": {k: stats(v) for k, v in sorted(groups.items())},
            "open": sum(1 for t in trades if t["status"] == "open")}


def to_row(t: dict) -> dict:
    return {**t, "legs": json.dumps(t["legs"]), "checks": json.dumps(t.get("checks") or [])}
