"""Live forward test of the index-options suggestions (NIFTY, BANKNIFTY ...): shadow trades graded on real premiums.

When the options read says TRADE, both the ATM and the ITM card are recorded (so the two can be compared); when it
says SELL (walled), each hedged spread is. Exits follow what the card tells the trader, on the INDEX's 1m candles:

  * Buy: stop when the index trades back to the plan's stop; half off at T1 and the rest's stop moves to the index
    entry (breakeven); the rest exits at T2; anything still open exits at 15:15. A candle that touches both the stop
    and a target counts as the stop (conservative).
  * Sell (credit spread): exit when a 5m candle closes beyond the stop level, else at 15:15.

Entry styles (index buys). Every read is recorded twice when the two disagree, whatever style the panel uses, so they
are compared on the same days: "market" enters at the current price whenever the read has a direction (the original
behaviour); "range" waits, inside a range, for a sweep of the edge against the bias and a reclaim, or for a breakout
and its retest (indiasetup.py), and otherwise enters like "market". Each style holds one running set per index. A
sweep / breakout trade also exits when a 5m candle closes back through its structure (the sweep's wick, the broken
edge), as the panel's lock tells you to. Hunted: a buy stopped out at its stop whose T1 was then reached the same day
before a 5m close beyond its structure (or its stop, for market entries): the stop hunt this test is measuring.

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
from .topdown import closed_beyond, closes_bucket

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
def _buys(a: dict, now_ms: int, plan: dict, cards: list[dict], pick: Optional[str], style: str) -> list[dict]:
    ib = a.get("indexBias") or {}
    base = {"symbol": a["symbol"], "expiry": a["expiry"]["date"], "expiry_ms": a["expiry"]["t"], "opened_t": now_ms,
            "lot": a["lotSize"], "score": ib.get("score"), "spot": a["spot"], "style": style,
            "struct_idx": plan.get("structure"),
            "checks": [{"key": c["key"], "vote": c["vote"]} for c in ib.get("checks") or []]}
    out = []
    for c in cards:
        entry = c.get("ask") or c["ltp"]
        # The card's premium stop is a model price at the index stop; keep its distance from the card's entry.
        risk = max(0.05, c["entry"] - c["stop"])
        out.append({**base, "side": "buy", "tag": c["tag"], "label": c["label"], "direction": plan.get("direction"),
                    "legs": [{"action": "BUY", "strike": c["strike"], "kind": c["kind"], "iv": c["iv"], "px": entry}],
                    "entry": entry, "risk": risk, "stop_idx": plan.get("stop"), "tp1_idx": plan.get("tp1"),
                    "tp2_idx": plan.get("tp2"), "be_idx": plan.get("entry"), "picked": int(c["label"] == pick)})
    return out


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
        out += _buys(a, now_ms, ib.get("plan") or {}, m.get("buy") or [], pick, "market")
    elif a["verdict"] == "SELL (walled)":
        for x in m.get("sell") or []:
            sl, bl = x["legs"]
            kind = sl["kind"]
            out.append({**base, "style": "walled", "side": "sell", "tag": "walled " + kind, "label": x["label"],
                        "direction": "SHORT" if kind == "CE" else "LONG",   # the side that loses if price breaks out
                        "legs": [{"action": "SELL", "strike": sl["strike"], "kind": kind, "iv": None, "px": sl["premium"]},
                                 {"action": "BUY", "strike": bl["strike"], "kind": kind, "iv": None, "px": bl["premium"]}],
                        "entry": x["credit"], "risk": max(0.05, x["lossAtStopPerLot"] / a["lotSize"]),
                        "stop_idx": x["stopIndex"], "tp1_idx": None, "tp2_idx": None, "be_idx": None, "picked": 1})
    return out


def record(a: dict, now_ms: int) -> list[int]:
    """Open shadow trades for this read: per entry style (a["styleTrades"]) and for the walled sell side, each only
    while that style has nothing running on this index."""
    running = {t.get("style") or "market" for t in db.optfwd_list(symbol=a["symbol"], status="open")}
    if "styleTrades" not in a:   # older shape (no entry styles): one running set per index
        return [] if running else [db.optfwd_add(t) for t in from_analysis(a, now_ms)]
    ids = []
    if a["verdict"] == "SELL (walled)" and "walled" not in running:
        ids += [db.optfwd_add(t) for t in from_analysis(a, now_ms)]
    for style, x in (a.get("styleTrades") or {}).items():
        if style not in running:
            ids += [db.optfwd_add(t) for t in _buys(a, now_ms, x["plan"], x["cards"], x.get("pick"), style)]
    return ids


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
            sx = tr.get("struct_idx")
            if sx is not None and closes_bucket(c["t"], 60, 300) and c["t"] + 60_000 <= now_ms \
                    and (c["c"] < sx if long_ else c["c"] > sx):
                exit_t, exit_idx, reason = c["t"] + 60_000, c["c"], "structure (5m close)"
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


def hunt(tr: dict, candles: list[dict], now_ms: int) -> Optional[int]:
    """For a buy stopped out at its stop: 1 if the index then reached T1 the same day before a 5m close beyond the
    structure (or the stop), 0 if not, None while the session is still running."""
    if tr.get("tp1_idx") is None or tr.get("closed_t") is None:
        return 0
    long_ = tr["direction"] == "LONG"
    level = tr.get("struct_idx") if tr.get("struct_idx") is not None else tr["stop_idx"]
    day = _day(tr["opened_t"])
    after = [c for c in candles if c["t"] >= tr["closed_t"] and _day(c["t"]) == day and _mins(c["t"]) < EXIT_MIN]
    broke = closed_beyond(tr["direction"], level, after, 60, 300, now_ms)
    for c in after:
        if broke is not None and c["t"] >= broke["t"]:
            return 0
        if (c["h"] >= tr["tp1_idx"]) if long_ else (c["l"] <= tr["tp1_idx"]):
            return 1
    return 0 if now_ms >= _exit_ms(tr["opened_t"]) else None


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
        for g in (f"{t['symbol']} · all", f"{t['symbol']} · {t['side']} {t['tag']}",
                  f"{t['symbol']} · {t.get('style') or 'market'} entry"):
            groups.setdefault(g, []).append(t)
    def style_stats(name):
        ts = [t for t in closed if (t.get("style") or "market") == name and t["side"] == "buy"]
        st = stats(ts)
        stopped = [t for t in ts if t.get("exit_reason") == "stop"]
        checked = [t for t in stopped if t.get("hunted") is not None]
        st.update(stopped=len(stopped), hunted=sum(1 for t in checked if t["hunted"]), huntChecked=len(checked),
                  huntedPct=100 * sum(1 for t in checked if t["hunted"]) / len(checked) if checked else None,
                  pickedOnly=stats([t for t in ts if t["picked"]]))
        return st

    return {"overall": stats(closed), "picked": stats([t for t in closed if t["picked"]]),
            "styles": {k: style_stats(k) for k in ("market", "range")},
            "groups": {k: stats(v) for k, v in sorted(groups.items())},
            "open": sum(1 for t in trades if t["status"] == "open")}


def to_row(t: dict) -> dict:
    return {**t, "legs": json.dumps(t["legs"]), "checks": json.dumps(t.get("checks") or [])}
