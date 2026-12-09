"""Intraday option-chain flow for Indian index options (NIFTY, BANKNIFTY ...).

A single option-chain snapshot only shows OI change since yesterday's close. Intraday traders read what option
writers did in the last few minutes, so a background poller stores the chain every few minutes (ATM +/- 15 strikes)
and this module compares the latest snapshot with the one 5 / 15 / 30 minutes earlier:

  * Writing near the money: OI added on puts minus OI added on calls (put writers = support below = bullish).
  * Wall migration: the biggest put-OI strike below price (support) and call-OI strike above (resistance).
    Support moving up / resistance moving up = bullish; both moving down = bearish.
  * PCR trend, ATM straddle trend (rising = a move is being priced in; falling = range / decay), and the build-up
    (long / short build-up, short covering, long unwinding) at ATM +/- 2 strikes on each side.
  * Walled: price boxed between a strong put wall and a strong call wall, inside the move the straddle prices in,
    with the walls holding. Option sellers defend that box, so buying CE / PE inside it mostly pays theta.

Advice only: nothing here places orders.
"""
from __future__ import annotations

import math
import threading
import time
from datetime import datetime
from typing import Callable, Optional

from . import db
from .options import IST

KEEP = 15            # strikes stored on each side of ATM
NEAR = 5             # strikes on each side of ATM counted as "near the money"
POLL_S = 180         # NSE refreshes OI every few minutes; faster polling gains nothing and risks a block
WINDOWS = (5, 15, 30)
KEEP_DAYS = 10


# ---------------------------------------------------------------- snapshots
def compact(rows: list[dict], spot: float, n: int = KEEP) -> list[dict]:
    """Chain rows (from options.parse_*_chain) -> [{k, c: [ltp, oi, vol, iv], p: [...]}] for ATM +/- n strikes."""
    rows = sorted((r for r in rows if r.get("strike")), key=lambda r: r["strike"])
    if not rows or not spot:
        return []
    ai = min(range(len(rows)), key=lambda i: abs(rows[i]["strike"] - spot))
    out = []
    for r in rows[max(0, ai - n): ai + n + 1]:
        def side(s):
            s = s or {}
            return [s.get("ltp"), s.get("oi"), s.get("volume"), s.get("iv")]
        out.append({"k": r["strike"], "c": side(r.get("ce")), "p": side(r.get("pe"))})
    return out


def market_open(now_ms: int) -> bool:
    d = datetime.fromtimestamp(now_ms / 1000, IST)
    m = d.hour * 60 + d.minute
    return d.weekday() < 5 and 9 * 60 + 15 <= m <= 15 * 60 + 32


def _day(t: int) -> str:
    return datetime.fromtimestamp(t / 1000, IST).strftime("%Y-%m-%d")


# ---------------------------------------------------------------- flow metrics
def _oi(s: dict, side: str) -> float:
    return float(s[side][1] or 0)


def _ltp(s: dict, side: str) -> Optional[float]:
    return s[side][0]


def _walls(rows: list[dict], spot: float) -> tuple[Optional[dict], Optional[dict]]:
    above = [r for r in rows if r["k"] >= spot]
    below = [r for r in rows if r["k"] <= spot]
    cw = max(above, key=lambda r: _oi(r, "c")) if above else None
    pw = max(below, key=lambda r: _oi(r, "p")) if below else None
    return ((cw and _oi(cw, "c") > 0 and {"strike": cw["k"], "oi": _oi(cw, "c")}) or None,
            (pw and _oi(pw, "p") > 0 and {"strike": pw["k"], "oi": _oi(pw, "p")}) or None)


def _atm(rows: list[dict], spot: float) -> int:
    return min(range(len(rows)), key=lambda i: abs(rows[i]["k"] - spot))


def _straddle(rows: list[dict], spot: float) -> Optional[float]:
    r = rows[_atm(rows, spot)]
    a, b = _ltp(r, "c"), _ltp(r, "p")
    return a + b if a and b else None


def _pcr(rows: list[dict]) -> Optional[float]:
    ce = sum(_oi(r, "c") for r in rows)
    return sum(_oi(r, "p") for r in rows) / ce if ce else None


def _buildup(dp: float, doi: float) -> Optional[str]:
    if not dp and not doi:
        return None
    return ("long build-up" if dp > 0 and doi > 0 else "short build-up" if doi > 0 else
            "short covering" if dp > 0 else "long unwinding")


def _then(snaps: list[dict], t: int, now: dict) -> Optional[dict]:
    """The latest snapshot at or before t, from the same session as `now`. None when the poller wasn't running
    then (the closest earlier snapshot is more than one poll interval away from t)."""
    best = None
    for s in snaps:
        if s["t"] <= t and _day(s["t"]) == _day(now["t"]):
            best = s
    if best is None or t - best["t"] > POLL_S * 1000 * 1.6:
        return None
    return best


def window(then: dict, now: dict) -> dict:
    """Compare two snapshots of the same expiry."""
    spot = now["spot"]
    rows_now = now["rows"]
    prev = {r["k"]: r for r in then["rows"]}
    ai = _atm(rows_now, spot)
    near = [r for r in rows_now[max(0, ai - NEAR): ai + NEAR + 1] if r["k"] in prev]
    d_ce = sum(_oi(r, "c") - _oi(prev[r["k"]], "c") for r in near)
    d_pe = sum(_oi(r, "p") - _oi(prev[r["k"]], "p") for r in near)
    near_total = sum(_oi(r, "c") + _oi(r, "p") for r in near) or 1.0
    top_c = max(near, key=lambda r: _oi(r, "c") - _oi(prev[r["k"]], "c"), default=None)
    top_p = max(near, key=lambda r: _oi(r, "p") - _oi(prev[r["k"]], "p"), default=None)
    cw_now, pw_now = _walls(rows_now, spot)
    cw_then, pw_then = _walls(then["rows"], then["spot"])
    st_now, st_then = _straddle(rows_now, spot), _straddle(then["rows"], then["spot"])
    pcr_now, pcr_then = _pcr(rows_now), _pcr(then["rows"])

    # Build-up at ATM +/- 2 on each side: average premium change vs OI change.
    core = [r for r in rows_now[max(0, ai - 2): ai + 3] if r["k"] in prev]
    build = {}
    for side, name in (("c", "ce"), ("p", "pe")):
        dps = [(_ltp(r, side) or 0) - (_ltp(prev[r["k"]], side) or 0) for r in core
               if _ltp(r, side) and _ltp(prev[r["k"]], side)]
        doi = sum(_oi(r, side) - _oi(prev[r["k"]], side) for r in core)
        build[name] = _buildup(sum(dps) / len(dps) if dps else 0.0, doi)

    return {
        "minutes": round((now["t"] - then["t"]) / 60000), "spotChange": spot - then["spot"],
        "ceOiChange": d_ce, "peOiChange": d_pe, "netWriting": d_pe - d_ce, "netWritingPct": 100 * (d_pe - d_ce) / near_total,
        "topCallWriting": top_c and {"strike": top_c["k"], "oi": _oi(top_c, "c") - _oi(prev[top_c["k"]], "c")},
        "topPutWriting": top_p and {"strike": top_p["k"], "oi": _oi(top_p, "p") - _oi(prev[top_p["k"]], "p")},
        "callWall": cw_now, "putWall": pw_now,
        "callWallMove": (cw_now["strike"] - cw_then["strike"]) if cw_now and cw_then else None,
        "putWallMove": (pw_now["strike"] - pw_then["strike"]) if pw_now and pw_then else None,
        "pcr": pcr_now, "pcrChange": (pcr_now - pcr_then) if pcr_now is not None and pcr_then is not None else None,
        "straddle": st_now, "straddleChangePct": 100 * (st_now / st_then - 1) if st_now and st_then else None,
        "buildUp": build,
    }


def _score(w: dict) -> tuple[int, list[str]]:
    """+ = bullish, - = bearish, with the reasons in plain words."""
    sc, why = 0, []
    m = w["minutes"]
    if w["netWritingPct"] >= 1.5:
        sc += 1
        why.append(f"{m}m: puts written faster than calls near the money ({w['peOiChange']:+,.0f} vs {w['ceOiChange']:+,.0f})")
    elif w["netWritingPct"] <= -1.5:
        sc -= 1
        why.append(f"{m}m: calls written faster than puts near the money ({w['ceOiChange']:+,.0f} vs {w['peOiChange']:+,.0f})")
    for key, name in (("putWallMove", "support (put wall)"), ("callWallMove", "resistance (call wall)")):
        mv = w[key]
        if mv:
            sc += 1 if mv > 0 else -1
            wall = w["putWall" if key == "putWallMove" else "callWall"]
            why.append(f"{m}m: {name} shifted {'up' if mv > 0 else 'down'} to {wall['strike']:g}")
    if w["pcrChange"] is not None and abs(w["pcrChange"]) >= 0.05:
        sc += 1 if w["pcrChange"] > 0 else -1
        why.append(f"{m}m: PCR {'rising' if w['pcrChange'] > 0 else 'falling'} to {w['pcr']:.2f} ({w['pcrChange']:+.2f})")
    return sc, why


def walled(now: dict, w30: Optional[dict], dte: Optional[float] = None) -> dict:
    """Is price boxed between strong OI walls that option writers are defending today?
    dte: days to expiry; the ATM straddle prices the move to expiry, so one session's move is about straddle / sqrt(dte)."""
    rows, spot = now["rows"], now["spot"]
    cw, pw = _walls(rows, spot)
    st = _straddle(rows, spot)
    out: dict = {"walled": False, "support": pw and pw["strike"], "resistance": cw and cw["strike"]}
    if not cw or not pw or not st:
        out["note"] = "Not enough OI on both sides to call a range."
        return out
    width = cw["strike"] - pw["strike"]
    ai = _atm(rows, spot)
    near = rows[max(0, ai - NEAR): ai + NEAR + 1]
    med_c = sorted(_oi(r, "c") for r in near)[len(near) // 2] or 1
    med_p = sorted(_oi(r, "p") for r in near)[len(near) // 2] or 1
    strong = cw["oi"] >= 1.5 * med_c and pw["oi"] >= 1.5 * med_p
    day_move = st / math.sqrt(dte) if dte and dte > 1 else st
    inside = width <= 3 * day_move                 # the box is narrow enough to matter within one session
    holding = True
    decaying = None
    if w30:
        # A wall that retreats (call wall up, put wall down) means writers are giving way: a trend, not a range.
        holding = (w30["callWallMove"] or 0) <= 0 and (w30["putWallMove"] or 0) >= 0
        decaying = w30["straddleChangePct"] is not None and w30["straddleChangePct"] <= 3
    out.update(width=width, straddle=st, dayMove=day_move, strong=strong, holding=holding, straddleFalling=decaying,
               position=(spot - pw["strike"]) / width if width else None)
    if strong and inside and holding and decaying is not False:
        out["walled"] = True
        pos = out["position"]
        edge = (" Price is pressing the resistance wall: a break needs call unwinding there." if pos is not None and pos > 0.8
                else " Price is pressing the support wall: a break needs put unwinding there." if pos is not None and pos < 0.2
                else "")
        out["note"] = (f"Price is WALLED between {pw['strike']:g} (put writers) and {cw['strike']:g} (call writers), "
                       f"a {width:g}-point box. Writers are defending both sides, so buying CE or PE inside it mostly pays "
                       f"time decay. Sell premium outside the walls, or buy only on a break with the wall unwinding.{edge}")
    else:
        miss = [x for x, ok in (("walls not dominant", strong), ("box too wide to matter today", inside),
                                ("a wall is moving", holding), ("straddle rising", decaying is not False)) if not ok]
        out["note"] = "Not walled: " + ", ".join(miss) + "."
    return out


def flow(snaps: list[dict], dte: Optional[float] = None) -> dict:
    """snaps: [{t, spot, rows}] of one symbol + expiry, oldest first. dte: days to expiry."""
    if not snaps:
        return {"ok": False, "error": "No option-chain snapshots stored yet (the poller runs during market hours)."}
    now = snaps[-1]
    wins = {}
    for m in WINDOWS:
        then = _then(snaps[:-1], now["t"] - m * 60_000, now)
        wins[m] = window(then, now) if then else None
    score, why = 0, []
    for m in (5, 15):            # intraday: the fastest windows drive the read; 30m only confirms
        if wins.get(m):
            s, w = _score(wins[m])
            score += s
            why += w
    if wins.get(30):
        s, w = _score(wins[30])
        if s and (score == 0 or (s > 0) == (score > 0)):
            score += 1 if s > 0 else -1
            why += w
    bias = "bull" if score >= 2 else "bear" if score <= -2 else "neutral"
    have = [m for m in WINDOWS if wins[m]]
    return {
        "ok": True, "t": now["t"], "spot": now["spot"], "snapshots": len(snaps), "windows": wins,
        "bias": bias, "score": score, "reasons": why, "walled": walled(now, wins.get(30), dte),
        "warming": None if have else
        f"Only {len(snaps)} snapshot(s) this session: OI flow needs at least {POLL_S // 60 + 2} minutes of history.",
    }


# ---------------------------------------------------------------- storage helpers
def store(symbol: str, expiry: str, t: int, spot: float, src: str, rows: list[dict]) -> bool:
    return db.oi_snap_add(symbol, expiry, t, spot, src, compact(rows, spot))


def session_snaps(symbol: str, expiry: str, now_ms: int) -> list[dict]:
    """Today's (IST) snapshots, oldest first."""
    d = datetime.fromtimestamp(now_ms / 1000, IST).replace(hour=0, minute=0, second=0, microsecond=0)
    return db.oi_snaps(symbol, expiry, int(d.timestamp() * 1000))


# ---------------------------------------------------------------- the poller
_state: dict[str, dict] = {}
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def status() -> dict:
    return {"running": bool(_thread and _thread.is_alive()), "symbols": _state}


def poll_once(targets: Callable[[], list[dict]], fetch: Callable[[dict], tuple[list[dict], float, Optional[str], str]],
              now_ms: int, after: Optional[Callable[[dict, int], None]] = None) -> int:
    """targets(): [{symbol, expiry}]. fetch(target) -> (rows, spot, source_timestamp, source). Returns snapshots stored.
    after(target, now_ms) runs once a new snapshot is stored (the live forward test of the options read)."""
    n = 0
    for tg in targets():
        st = _state.setdefault(tg["symbol"], {"fails": 0})
        if now_ms < st.get("next", 0):
            continue
        try:
            rows, spot, src_ts, src = fetch(tg)
        except Exception as e:
            st["fails"] = st.get("fails", 0) + 1
            st.update(error=str(e)[:300], next=now_ms + min(15, 2 ** (st["fails"] - 1)) * 60_000)
            continue
        st.update(fails=0, error=None, next=now_ms + POLL_S * 1000, expiry=tg["expiry"])
        if src_ts and src_ts == st.get("srcTs"):   # the source hasn't refreshed (holiday, or between OI updates)
            continue
        if store(tg["symbol"], tg["expiry"], now_ms, spot, src, rows):
            st.update(srcTs=src_ts, last=now_ms, source=src)
            n += 1
            if after:
                try:
                    after(tg, now_ms)
                except Exception as e:  # never let the forward test stop the poller
                    st["afterError"] = str(e)[:300]
    return n


def _loop(targets, fetch, after=None) -> None:
    last_prune = 0.0
    while not _stop.wait(20):
        now = int(time.time() * 1000)
        try:
            if market_open(now):
                poll_once(targets, fetch, now, after)
            if time.time() - last_prune > 6 * 3600:
                db.oi_snap_prune(now - KEEP_DAYS * 86_400_000)
                last_prune = time.time()
        except Exception:  # database busy, instrument list down ...: try again next tick
            pass


def start(targets, fetch, after=None) -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(targets, fetch, after), name="oi-chain", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
