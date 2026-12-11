"""Intraday rules for Indian stocks and indices on the Trading tab.

The NSE trades one session (9:15-15:30 IST), and trades taken from the Trading tab are intraday only: nothing is
carried overnight. So on top of the top-down read (15m bias -> 5m levels -> 3m confirm -> 1m entry, candles anchored
to 9:15) every Indian setup must:

  * start inside the entry window (default 9:25-14:45: not in the opening-range noise, and with time left to work);
  * be closed by 15:15 (exitBy in its exit rules: the forward test, the panel lock and the terminal all honour it);
  * aim at targets that are reachable today: TP1 beyond today's realistic move is no trade, TP2 is capped to it;
  * be scored on the intraday context a day trader reads: VWAP, opening range, today's open, CPR, previous-day
    high / low, relative strength against its index, and the daily trend (scored, never a gate).

Swing / positional ideas belong to the Investing tab (weekly / daily timing, invest_timing.py).
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Optional

from .india import CLOSE_MIN, OPEN_MIN, OR_END_MIN, cpr, day_hlc, opening_range, sessions, vwap
from .options import IST

DEFAULTS = {"fromMin": 9 * 60 + 25, "toMin": 14 * 60 + 45, "exitMin": 15 * 60 + 15}
SESSION_MIN = CLOSE_MIN - OPEN_MIN                     # 375
# Weights of the intraday checks (the adaptive layer can tune them like the rest).
W = {"idVwap": 10, "idOrb": 8, "idOpen": 5, "idCpr": 5, "idPd": 6, "idRs": 10, "idDay": 8}
# Checks of the top-down engine that read the New York / forex clock: not used on the NSE.
NY_KEYS = ("killzone", "levels", "po3")
RS_MIN = 0.2          # % points the stock must lead (long) / lag (short) its index by today


def ist(t: int) -> datetime:
    return datetime.fromtimestamp(t / 1000, IST)


def ist_min(t: int) -> int:
    d = ist(t)
    return d.hour * 60 + d.minute


def hhmm(m: int) -> str:
    return f"{m // 60}:{m % 60:02d}"


def exit_by_ms(t: int, exit_min: int = DEFAULTS["exitMin"]) -> int:
    """exit_min IST of the day of t (of the next day when t is already past it)."""
    d = ist(t).replace(hour=exit_min // 60, minute=exit_min % 60, second=0, microsecond=0)
    if d.timestamp() * 1000 <= t:
        d += timedelta(days=1)
    return int(d.timestamp() * 1000)


def config(acc: dict) -> dict:
    return {k: int(acc.get("india" + k[0].upper() + k[1:]) or v) for k, v in DEFAULTS.items()}


def in_window(now_ms: int, cfg: dict) -> bool:
    d = ist(now_ms)
    return d.weekday() < 5 and cfg["fromMin"] <= d.hour * 60 + d.minute < cfg["toMin"]


def _change(cs: list[dict], now_ms: int) -> tuple[Optional[float], Optional[dict]]:
    """Today's % change (last price vs the previous session's close) and the previous session's H/L/C."""
    ss = sessions([c for c in cs if c["t"] <= now_ms])
    days = sorted(ss)
    today_key = ist(now_ms).strftime("%Y-%m-%d")
    done = [k for k in days if k != today_key]
    if not done or today_key not in ss:
        return None, (day_hlc(ss[done[-1]]) if done else None)
    pd = day_hlc(ss[done[-1]])
    return 100 * (ss[today_key][-1]["c"] / pd["c"] - 1), pd


def context(candles: list[dict], now_ms: int, index: Optional[dict] = None) -> dict:
    """Everything the intraday checks need, from base candles (1m) of the stock and, optionally, of its index
    ({"label", "candles"})."""
    ss = sessions([c for c in candles if c["t"] <= now_ms])
    days = sorted(ss)
    today_key = ist(now_ms).strftime("%Y-%m-%d")
    today = ss.get(today_key) or []
    done = [k for k in days if k != today_key]
    ctx: dict = {"today": today, "pd": None, "cpr": None, "or": None, "vwap": None, "adr": None, "day": None,
                 "gapPct": None, "rs": None, "index": (index or {}).get("label")}
    if done:
        pd = day_hlc(ss[done[-1]])
        ctx["pd"], ctx["cpr"] = pd, cpr(pd["h"], pd["l"], pd["c"])
        rng = [day_hlc(ss[k]) for k in done[-10:]]
        ctx["adr"] = sum(x["h"] - x["l"] for x in rng) / len(rng)
        closes = [day_hlc(ss[k])["c"] for k in done[-25:]]
        if len(closes) >= 13:
            sma = lambda xs: sum(xs) / len(xs)
            now_s, then_s = sma(closes[-10:]), sma(closes[-13:-3])
            up = closes[-1] > now_s and now_s > then_s
            dn = closes[-1] < now_s and now_s < then_s
            ctx["day"] = {"trend": "up" if up else "down" if dn else "flat", "sma10": now_s, "close": closes[-1]}
        if today:
            ctx["gapPct"] = 100 * (today[0]["o"] / pd["c"] - 1)
    if today:
        ctx["or"] = opening_range(today)
        ctx["vwap"] = vwap(today)
        ctx["open"] = today[0]["o"]
        ctx["hi"], ctx["lo"] = max(c["h"] for c in today), min(c["l"] for c in today)
        mine, _ = _change(candles, now_ms)
        theirs, _ = _change(index["candles"], now_ms) if index and index.get("candles") else (None, None)
        if mine is not None and theirs is not None:
            ctx["rs"] = {"stock": mine, "index": theirs, "diff": mine - theirs}
    return ctx


def checks(ctx: dict, price: float, long_: bool, tp1: Optional[float] = None) -> list[tuple]:
    """(key, label, ok, detail, available) for the intraday read of a LONG (long_) or SHORT at price."""
    d = 1 if long_ else -1
    up, side = ("above", "LONG") if long_ else ("below", "SHORT")
    out = []
    v = ctx.get("vwap")
    out.append(("idVwap", f"Price {up} today's VWAP", v is not None and (price - v) * d > 0,
                f"VWAP {v:.6g}, price {price:.6g}" if v else "no volume yet today", v is not None))
    o = ctx.get("or")
    if o and o["complete"]:
        brk = (price > o["h"]) if long_ else (price < o["l"])
        inside = o["l"] <= price <= o["h"]
        out.append(("idOrb", f"Opening range (9:15-9:30) broken {'up' if long_ else 'down'}", brk,
                    f"OR {o['l']:.6g}-{o['h']:.6g}: price {'inside' if inside else 'beyond it ' + ('up' if price > o['h'] else 'down')}",
                    True))
    else:
        out.append(("idOrb", "Opening range broken", False, "opening range still forming", False))
    op = ctx.get("open")
    out.append(("idOpen", f"Price {up} today's open", op is not None and (price - op) * d > 0,
                (f"open {op:.6g}" + (f", gap {ctx['gapPct']:+.2f}%" if ctx.get("gapPct") is not None else ""))
                if op is not None else "no session yet", op is not None))
    cp = ctx.get("cpr")
    if cp:
        ok = price > cp["tc"] if long_ else price < cp["bc"]
        where = "above" if price > cp["tc"] else "below" if price < cp["bc"] else "inside"
        out.append(("idCpr", f"Price {up} the CPR", ok,
                    f"CPR {cp['bc']:.6g}-{cp['tc']:.6g} (width {cp['widthPct']:.2f}%): price {where}", True))
    else:
        out.append(("idCpr", "CPR", False, "no previous session", False))
    pd = ctx.get("pd")
    if pd:
        lvl = pd["h"] if long_ else pd["l"]
        nm = "PDH" if long_ else "PDL"
        broken = (price - lvl) * d > 0
        blocks = not broken and tp1 is not None and (tp1 - lvl) * d > 0
        out.append(("idPd", f"Previous day's {'high' if long_ else 'low'} not in the way", not blocks,
                    f"{nm} {lvl:.6g} " + ("already broken" if broken else
                                          "sits before TP1: expect a reaction there" if blocks else "is beyond TP1"),
                    True))
    else:
        out.append(("idPd", "Previous day's high / low", False, "no previous session", False))
    rs = ctx.get("rs")
    if rs:
        lead = rs["diff"] * d
        out.append(("idRs", f"{'Stronger' if long_ else 'Weaker'} than {ctx.get('index') or 'the index'} today",
                    lead >= RS_MIN, f"stock {rs['stock']:+.2f}% vs {ctx.get('index') or 'index'} {rs['index']:+.2f}% "
                                    f"({rs['diff']:+.2f} pts)", True))
    else:
        out.append(("idRs", "Relative strength vs the index", False,
                    "index not loaded (open NIFTY / BANKNIFTY on the Options page once)", False))
    day = ctx.get("day")
    if day and day["trend"] != "flat":
        out.append(("idDay", f"Daily trend agrees ({'up' if long_ else 'down'})", (day["trend"] == "up") == long_,
                    f"daily trend {day['trend']}: last close {day['close']:.6g} vs 10-day average {day['sma10']:.6g}"
                    + ("" if (day["trend"] == "up") == long_ else f"; a {side} here is against the day trend"), True))
    else:
        out.append(("idDay", "Daily trend", False, "daily trend flat" if day else "not enough sessions", False))
    return out


def reach(ctx: dict, price: float, long_: bool, atr1: Optional[float], now_ms: int, exit_ms: int) -> Optional[dict]:
    """How far price can realistically travel before the 15:15 exit: the 1m ATR scaled by the square root of the
    minutes left (a random walk's typical excursion), and no further than today's average daily range allows from
    today's low (longs) / high (shorts). None when there's nothing to measure it with."""
    mins = max(0.0, (exit_ms - now_ms) / 60_000)
    parts = []
    if atr1:
        parts.append(atr1 * math.sqrt(mins))
    adr = ctx.get("adr")
    if adr and ctx.get("today"):
        room = (ctx["lo"] + adr - price) if long_ else (price - (ctx["hi"] - adr))
        parts.append(max(room, 0.25 * adr * math.sqrt(mins / SESSION_MIN)))
    if not parts:
        return None
    return {"dist": max(0.0, min(parts)), "minutes": round(mins), "adr": adr}
