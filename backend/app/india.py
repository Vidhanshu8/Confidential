"""Intraday bias for Indian index options (NIFTY, BANKNIFTY): is the index more likely to go up or down in the next
minutes-to-hours, where are the levels, and is it trending or walled?

Built for intraday only (exit by 15:15) on fast timeframes, because index options move quickly:

  * Option writers (oichain.py): OI writing near the money over 5 / 15 / 30 min, wall shifts, PCR trend. Heaviest weight.
  * Futures VWAP: institutions benchmark the day on it. Futures above VWAP = buyers in control.
  * Futures OI build-up over the last 15 min: price up + OI up = long build-up, price down + OI up = short build-up,
    price up + OI down = short covering, price down + OI down = long unwinding.
  * Opening range (9:15-9:30): a 5m close beyond it sets the day's first direction.
  * Structure: BOS / CHoCH on 5m and 15m (smc.py), 9/21 EMA on 3m for momentum.
  * Day levels: previous day high / low / close and CPR (central pivot range). Above the CPR top = bullish day.
  * India VIX: rising fear usually comes with falling index; falling VIX with rising index (and cheaper premiums).
  * NIFTY <-> BANKNIFTY SMT: one makes a new session high / low and the other doesn't = the move is likely failing.

Each check votes +1 (bull), -1 (bear), 0 (neutral) or None (no data) with a weight. Score = weighted votes over the
weights that had data, -100..+100. Index candles carry no volume, so volume and VWAP come from the futures.

Advice only: nothing here places orders.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from .indiasetup import entry_setup
from .indicators import atr_series, ema_series
from .mtf import resample
from .options import IST
from .smc import analyze_smc

OPEN_MIN, OR_END_MIN, CLOSE_MIN = 9 * 60 + 15, 9 * 60 + 30, 15 * 60 + 30
NO_NEW_AFTER_MIN = 14 * 60 + 45      # no fresh intraday option buys after 14:45: theta and the close both work against
EXIT_BY_MIN = 15 * 60 + 15
BIAS_AT = 30                         # |score| needed to call a direction

W = {"oiflow": 20, "vwap": 15, "futoi": 12, "orb": 12, "s5": 12, "s15": 10, "cpr": 8, "ema3": 6, "pdl": 6,
     "smt": 8, "vix": 5}

STEP = {"NIFTY": 50, "BANKNIFTY": 100, "FINNIFTY": 50, "MIDCPNIFTY": 25, "SENSEX": 100, "BANKEX": 100}
ROUND = {"NIFTY": 100, "BANKNIFTY": 500, "FINNIFTY": 100, "MIDCPNIFTY": 50, "SENSEX": 500, "BANKEX": 500}


# ---------------------------------------------------------------- sessions & levels
def _ist(t: int) -> datetime:
    return datetime.fromtimestamp(t / 1000, IST)


def _mins(t: int) -> int:
    d = _ist(t)
    return d.hour * 60 + d.minute


def sessions(candles: list[dict]) -> dict[str, list[dict]]:
    """1m candles grouped by IST trading day, regular session (9:15-15:30) only."""
    out: dict[str, list[dict]] = {}
    for c in candles:
        if OPEN_MIN <= _mins(c["t"]) < CLOSE_MIN:
            out.setdefault(_ist(c["t"]).strftime("%Y-%m-%d"), []).append(c)
    return out


def day_hlc(cs: list[dict]) -> dict:
    return {"h": max(c["h"] for c in cs), "l": min(c["l"] for c in cs), "c": cs[-1]["c"], "o": cs[0]["o"]}


def cpr(h: float, l: float, c: float) -> dict:
    """Central pivot range from the previous day. A narrow CPR often precedes a trending day."""
    p = (h + l + c) / 3
    bc = (h + l) / 2
    tc = 2 * p - bc
    lo, hi = min(bc, tc), max(bc, tc)
    return {"p": p, "bc": lo, "tc": hi, "r1": 2 * p - l, "s1": 2 * p - h, "widthPct": 100 * (hi - lo) / p}


def opening_range(today: list[dict]) -> Optional[dict]:
    first = [c for c in today if _mins(c["t"]) < OR_END_MIN]
    if not first:
        return None
    return {"h": max(c["h"] for c in first), "l": min(c["l"] for c in first),
            "complete": any(_mins(c["t"]) >= OR_END_MIN for c in today)}


def vwap(cs: list[dict]) -> Optional[float]:
    pv = sum((c["h"] + c["l"] + c["c"]) / 3 * (c.get("v") or 0) for c in cs)
    v = sum(c.get("v") or 0 for c in cs)
    return pv / v if v else None


def _closed(cs: list[dict], tf: int, now_ms: int) -> list[dict]:
    """Resample 1m candles to tf seconds and drop the forming bucket."""
    out = resample(cs, tf)
    if out and now_ms < out[-1]["t"] + tf * 1000:
        out = out[:-1]
    return out


def _atr(cs: list[dict]) -> Optional[float]:
    a = atr_series([c["h"] for c in cs], [c["l"] for c in cs], [c["c"] for c in cs])
    return next((x for x in reversed(a) if x), None)


# ---------------------------------------------------------------- the checks
def _vote(sign: float) -> int:
    return 1 if sign > 0 else -1 if sign < 0 else 0


def _structure(cs: list[dict], tf: int, now_ms: int, label: str) -> tuple[Optional[int], str]:
    bars = _closed(cs, tf, now_ms)[-150:]
    if len(bars) < 20:
        return None, f"not enough {label} candles"
    a = atr_series([c["h"] for c in bars], [c["l"] for c in bars], [c["c"] for c in bars])
    smc = analyze_smc(bars, a)
    tr = smc.get("trend")
    ev = (smc.get("events") or [])[-1:]
    last = (f"; last {ev[0]['type']} {'up' if ev[0]['dir'] == 'bull' else 'down'} through {ev[0]['level']:,.1f}"
            if ev else "")
    if tr is None:
        return 0, f"{label}: no structure yet"
    return (1 if tr == "bull" else -1), f"{label} structure {'bullish' if tr == 'bull' else 'bearish'}{last}"


def _ema3(cs: list[dict], now_ms: int) -> tuple[Optional[int], str]:
    b = _closed(cs, 180, now_ms)
    if len(b) < 25:
        return None, "not enough 3m candles"
    cl = [c["c"] for c in b]
    e9, e21 = ema_series(cl, 9)[-1], ema_series(cl, 21)[-1]
    if e9 is None or e21 is None:
        return None, "EMA not ready"
    v = _vote(e9 - e21) if (cl[-1] - e21) * (e9 - e21) > 0 else 0
    return v, f"3m EMA9 {e9:,.1f} {'>' if e9 > e21 else '<'} EMA21 {e21:,.1f}, close {cl[-1]:,.1f}"


def _fut_buildup(fut_today: list[dict], minutes: int = 15) -> tuple[Optional[int], str, Optional[str]]:
    oi = [c for c in fut_today if c.get("oi")]
    if len(oi) < minutes + 1:
        return None, "futures OI not available yet", None
    a, b = oi[-minutes - 1], oi[-1]
    dp, doi = b["c"] - a["c"], b["oi"] - a["oi"]
    rel = doi / a["oi"] if a["oi"] else 0
    if abs(rel) < 0.001:            # < 0.1 % OI change: no real positioning
        return 0, f"futures OI flat over {minutes}m ({rel * 100:+.2f}%)", None
    lab = ("long build-up" if dp > 0 and doi > 0 else "short build-up" if doi > 0 else
           "short covering" if dp > 0 else "long unwinding")
    vote = {"long build-up": 1, "short covering": 1, "short build-up": -1, "long unwinding": -1}[lab]
    return vote, f"futures {lab} over {minutes}m (price {dp:+,.1f}, OI {rel * 100:+.2f}%)", lab


def _smt(a5: list[dict], b5: list[dict], partner: str, look: int = 6) -> tuple[Optional[int], str]:
    """Bars of today's session on 5m. Bullish SMT: one index makes a new session low in the last `look` bars and the
    other doesn't. Bearish: the same at the highs."""
    bt = {c["t"]: c for c in b5}
    pairs = [(c, bt[c["t"]]) for c in a5 if c["t"] in bt]
    if len(pairs) < look + 3:
        return None, f"not enough shared 5m candles with {partner}"
    early, late = pairs[:-look], pairs[-look:]
    a_hi = max(x[0]["h"] for x in late) > max(x[0]["h"] for x in early)
    b_hi = max(x[1]["h"] for x in late) > max(x[1]["h"] for x in early)
    a_lo = min(x[0]["l"] for x in late) < min(x[0]["l"] for x in early)
    b_lo = min(x[1]["l"] for x in late) < min(x[1]["l"] for x in early)
    if a_hi != b_hi:
        return -1, f"bearish SMT: {'this index' if a_hi else partner} made a new session high, the other didn't"
    if a_lo != b_lo:
        return 1, f"bullish SMT: {'this index' if a_lo else partner} made a new session low, the other didn't"
    return 0, f"in step with {partner}"


def _vix(vix: list[dict]) -> tuple[Optional[int], str, Optional[float]]:
    days = sessions(vix)
    keys = sorted(days)
    if len(keys) < 2:
        return None, "India VIX not available", None
    prev_c, now = days[keys[-2]][-1]["c"], days[keys[-1]][-1]["c"]
    ch = 100 * (now / prev_c - 1) if prev_c else 0
    if abs(ch) < 3:
        return 0, f"India VIX {now:.2f} ({ch:+.1f}%): calm", now
    return (-1 if ch > 0 else 1), (f"India VIX {now:.2f} ({ch:+.1f}%): " +
                                   ("fear rising, usually with a falling index" if ch > 0 else
                                    "fear easing, usually with a rising index (and cheaper premiums)")), now


# ---------------------------------------------------------------- the trade on the index
def _levels(symbol: str, spot: float, pd: Optional[dict], cp: Optional[dict], orr: Optional[dict],
            vw: Optional[float], today: list[dict], flow: Optional[dict]) -> list[dict]:
    lv: list[tuple[str, Optional[float]]] = []
    if pd:
        lv += [("PDH", pd["h"]), ("PDL", pd["l"]), ("PDC", pd["c"])]
    if cp:
        lv += [("CPR top", cp["tc"]), ("CPR bottom", cp["bc"]), ("Pivot", cp["p"]), ("R1", cp["r1"]), ("S1", cp["s1"])]
    if orr:
        lv += [("OR high", orr["h"]), ("OR low", orr["l"])]
    if today:
        lv += [("Day high", max(c["h"] for c in today)), ("Day low", min(c["l"] for c in today))]
    lv.append(("Futures VWAP", vw))
    w = (flow or {}).get("walled") or {}
    if w.get("resistance"):
        lv.append(("Call wall", w["resistance"]))
    if w.get("support"):
        lv.append(("Put wall", w["support"]))
    r = ROUND.get(symbol, 100)
    base = round(spot / r) * r
    lv += [(f"Round {base + k * r:g}", base + k * r) for k in (-1, 0, 1)]
    seen, out = set(), []
    for name, p in sorted(((n, p) for n, p in lv if p), key=lambda x: x[1]):
        key = round(p, 1)
        if key not in seen:
            seen.add(key)
            out.append({"name": name, "price": p})
    return out


def index_plan(direction: str, spot: float, atr5: float, levels: list[dict], swing: Optional[float]) -> dict:
    """Entry, stop and two targets on the INDEX. Stop sits beyond the nearest support (long) / resistance (short)
    at least 0.6 ATR(5m) away; targets are the next levels at >= 1R and >= 2R (else 1.5R / 3R)."""
    long_ = direction == "LONG"
    d = 1 if long_ else -1
    min_risk = 0.6 * atr5
    behind = sorted((x for x in levels if (spot - x["price"]) * d >= min_risk), key=lambda x: abs(spot - x["price"]))
    cands = ([{"name": "5m swing", "price": swing}] if swing and (spot - swing) * d >= min_risk else []) + behind
    base = min(cands, key=lambda x: abs(spot - x["price"])) if cands else {"name": "1.2 ATR", "price": spot - d * 1.2 * atr5}
    stop = base["price"] - d * 0.25 * atr5
    risk = abs(spot - stop)
    ahead = sorted((x for x in levels if (x["price"] - spot) * d > 0), key=lambda x: abs(x["price"] - spot))
    t1 = next((x for x in ahead if abs(x["price"] - spot) >= risk), None) or {"name": "1.5R", "price": spot + d * 1.5 * risk}
    t2 = next((x for x in ahead if abs(x["price"] - spot) >= max(2 * risk, abs(t1["price"] - spot) + 0.5 * risk)), None) \
        or {"name": "3R", "price": spot + d * 3 * risk}
    blocker = next((x for x in ahead if abs(x["price"] - spot) < 0.5 * risk and x["name"] in
                    ("Call wall", "Put wall", "PDH", "PDL", "OR high", "OR low", "CPR top", "CPR bottom")), None)
    return {"direction": direction, "entry": spot, "stop": stop, "stopAt": base["name"], "risk": risk,
            "tp1": t1["price"], "tp1At": t1["name"], "tp2": t2["price"], "tp2At": t2["name"],
            "rr1": abs(t1["price"] - spot) / risk if risk else None, "rr2": abs(t2["price"] - spot) / risk if risk else None,
            "blockedBy": blocker and {"name": blocker["name"], "price": blocker["price"]}}


# ---------------------------------------------------------------- the read
def analyze(symbol: str, idx: list[dict], now_ms: int, fut: Optional[list[dict]] = None,
            vix: Optional[list[dict]] = None, partner: Optional[tuple[str, list[dict]]] = None,
            flow: Optional[dict] = None, entry_style: str = "market") -> dict:
    """idx / fut / vix / partner candles are 1m. flow: oichain.flow() for this symbol's nearest expiry.
    entry_style: "market" (enter at the current price whenever the read has a direction) or "range" (inside a range,
    only on a sweep-and-reclaim or a breakout-and-retest: indiasetup.py). The read reports the range either way."""
    sym = symbol.upper()
    # Regular session only: after 15:30 NSE runs its closing-price window and the candles then show the official
    # close (a 30-minute average), not trading. Mixing the two gives two different "last prices".
    reg = lambda cs: [c for c in (cs or []) if OPEN_MIN <= _mins(c["t"]) < CLOSE_MIN]  # noqa: E731
    idx, fut, vix = reg(idx), reg(fut), reg(vix)
    partner = (partner[0], reg(partner[1])) if partner else None
    days = sessions(idx)
    keys = sorted(days)
    if not keys:
        return {"ok": False, "error": "No index candles in the regular session yet."}
    today_key = _ist(now_ms).strftime("%Y-%m-%d")
    live = keys[-1] == today_key
    today = days[keys[-1]]
    pd = day_hlc(days[keys[-2]]) if len(keys) >= 2 else None
    cp = cpr(pd["h"], pd["l"], pd["c"]) if pd else None
    orr = opening_range(today)
    spot = today[-1]["c"]
    m_now = _mins(now_ms) if live else CLOSE_MIN
    fut_today = sessions(fut).get(keys[-1], []) if fut else []
    vw = vwap(fut_today)
    basis = fut_today[-1]["c"] - spot if fut_today else 0.0
    b5 = _closed(today if len(today) > 60 else idx[-600:], 300, now_ms)
    atr5 = _atr(_closed(idx[-1500:], 300, now_ms)) or (max(c["h"] for c in today) - min(c["l"] for c in today)) / 4 or 1

    checks: list[dict] = []

    def add(key, label, vote, detail):
        checks.append({"key": key, "label": label, "vote": vote, "weight": W[key], "detail": detail})

    # Option writers
    if flow and flow.get("ok") and not flow.get("warming"):
        add("oiflow", "Option writers (OI flow 5-30 min)", {"bull": 1, "bear": -1}.get(flow["bias"], 0),
            "; ".join(flow["reasons"][:3]) or "no clear writing either way")
    else:
        add("oiflow", "Option writers (OI flow 5-30 min)", None,
            (flow or {}).get("warming") or (flow or {}).get("error") or "no option-chain snapshots")
    # Futures VWAP (compare futures price with futures VWAP: same instrument, no basis)
    if vw and fut_today:
        f = fut_today[-1]["c"]
        dist = (f - vw) / atr5
        add("vwap", "Futures vs VWAP", _vote(f - vw) if abs(dist) >= 0.15 else 0,
            f"futures {f:,.1f} {'above' if f > vw else 'below'} VWAP {vw:,.1f} ({dist:+.1f} ATR5)")
    else:
        add("vwap", "Futures vs VWAP", None, "no futures volume yet")
    v, txt, build = _fut_buildup(fut_today) if fut_today else (None, "no futures candles", None)
    add("futoi", "Futures OI build-up (15m)", v, txt)
    # Opening range
    if orr and orr["complete"] and b5:
        c = b5[-1]["c"]
        vote = 1 if c > orr["h"] else -1 if c < orr["l"] else 0
        add("orb", "Opening range (9:15-9:30)", vote,
            f"5m close {c:,.1f} {'above OR high' if vote > 0 else 'below OR low' if vote < 0 else 'inside the range'} "
            f"{orr['l']:,.1f}-{orr['h']:,.1f}")
    else:
        add("orb", "Opening range (9:15-9:30)", None, "opening range still forming")
    for key, tf, lab in (("s5", 300, "5m"), ("s15", 900, "15m")):
        vote, txt = _structure(idx[-6000:], tf, now_ms, lab)
        add(key, f"{lab} structure", vote, txt)
    vote, txt = _ema3(idx[-3000:], now_ms)
    add("ema3", "3m momentum (EMA 9/21)", vote, txt)
    if cp:
        vote = 1 if spot > cp["tc"] else -1 if spot < cp["bc"] else 0
        add("cpr", "CPR", vote, f"price {'above' if vote > 0 else 'below' if vote < 0 else 'inside'} CPR "
            f"{cp['bc']:,.1f}-{cp['tc']:,.1f} (width {cp['widthPct']:.2f}%{', narrow: trend day likely' if cp['widthPct'] < 0.15 else ''})")
        vote = 1 if spot > pd["h"] else -1 if spot < pd["l"] else _vote(spot - pd["c"]) if abs(spot - pd["c"]) > 0.3 * atr5 else 0
        add("pdl", "Previous day levels", vote,
            f"PDH {pd['h']:,.1f} · PDL {pd['l']:,.1f} · PDC {pd['c']:,.1f}; price {spot:,.1f}")
    else:
        add("cpr", "CPR", None, "no previous session")
        add("pdl", "Previous day levels", None, "no previous session")
    if partner and partner[1]:
        pdays = sessions(partner[1])
        vote, txt = _smt(b5, _closed(pdays.get(keys[-1], []), 300, now_ms), partner[0])
    else:
        vote, txt = None, "partner index not loaded"
    add("smt", "SMT vs partner index", vote, txt)
    vote, txt, vix_now = _vix(vix) if vix else (None, "India VIX not loaded", None)
    add("vix", "India VIX", vote, txt)

    have = [c for c in checks if c["vote"] is not None]
    wsum = sum(c["weight"] for c in have)
    score = round(100 * sum(c["weight"] * c["vote"] for c in have) / wsum) if wsum else 0
    bias = "BULLISH" if score >= BIAS_AT else "BEARISH" if score <= -BIAS_AT else "NEUTRAL"
    coverage = round(100 * wsum / sum(W.values()))

    # Regime: walled range vs trend, and the time of day.
    walled = (flow or {}).get("walled") or {}
    regime = "walled" if walled.get("walled") else "trend" if bias != "NEUTRAL" else "unclear"
    gates = []
    if live and m_now < OR_END_MIN:
        gates.append("Before 9:30: the opening range is still forming. Wait for it.")
    if live and m_now >= CLOSE_MIN:
        gates.append("Market closed: this is today's read at the close.")
    elif live and m_now >= EXIT_BY_MIN:
        gates.append("After 15:15: intraday positions should be closed. No new trades.")
    elif live and m_now >= NO_NEW_AFTER_MIN:
        gates.append("After 14:45: no fresh option buys; theta and the close work against new positions.")
    if not live:
        gates.append(f"Market closed: this is the read at the {keys[-1]} close.")
    if coverage < 50:
        gates.append(f"Only {coverage}% of the checks have data: treat the bias as provisional.")

    levels = _levels(sym, spot, pd, cp, orr, vw and vw - basis, today, flow)   # VWAP moved onto the index scale
    swings5 = analyze_smc(b5[-150:], atr_series([c["h"] for c in b5[-150:]], [c["l"] for c in b5[-150:]],
                                                [c["c"] for c in b5[-150:]])) if len(b5) >= 10 else {}
    plan = None
    if bias != "NEUTRAL":
        long_ = bias == "BULLISH"
        sw = (swings5.get("swingLows") if long_ else swings5.get("swingHighs")) or []
        plan = index_plan("LONG" if long_ else "SHORT", spot, atr5, levels, sw[-1]["price"] if sw else None)

    market_plan = plan and {**plan, "kind": "market", "structure": None, "triggerT": None}
    b5_today = _closed(today, 300, now_ms)
    m1_today = [c for c in today if c["t"] + 60_000 <= now_ms]
    # rotation=False: for index options a slow grind is as bad as a range (theta eats the premium while it crawls).
    setup = entry_setup(plan and plan["direction"], b5_today, m1_today, atr5, levels, now_ms, rotation=False)
    ranging = setup["stage"] != "trend"
    plan = market_plan
    if entry_style == "range" and ranging:
        plan = setup["plan"]            # None until a sweep or breakout setup is ready
    elif ranging and market_plan and setup.get("range"):
        r = setup["range"]
        gates.append(f"Ranging {r['lo']:,.1f}–{r['hi']:,.1f}: a market entry here is exposed to the sweep of the "
                     f"{'low' if market_plan['direction'] == 'LONG' else 'high'} before the move. The range entry style "
                     "(Account & Risk) waits for the sweep or a breakout retest.")

    pro = [c for c in checks if c["vote"] and (c["vote"] > 0) == (score > 0) and score != 0]
    con = [c for c in checks if c["vote"] and (c["vote"] > 0) != (score > 0) and score != 0]
    if regime == "walled":
        head = walled.get("note", "Price is walled.")
    elif bias == "NEUTRAL":
        head = f"{sym} has no clear intraday direction (score {score:+d}). Don't buy options and pay theta while waiting."
    else:
        head = (f"{sym} {bias} (score {score:+d}): " + "; ".join(c["label"] for c in pro[:4])
                + (f". Against: {', '.join(c['label'] for c in con[:3])}" if con else ""))
    if entry_style == "range" and ranging and bias != "NEUTRAL" and regime != "walled":
        head = f"{sym} {bias} (score {score:+d}). " + setup["note"]
    if gates and not gates[0].startswith("Ranging"):
        head = gates[0] + " " + head

    return {
        "ok": True, "symbol": sym, "t": today[-1]["t"], "live": live, "spot": spot, "bias": bias, "score": score,
        "coverage": coverage, "regime": regime, "walled": walled or None, "headline": head, "gates": gates,
        "blocked": any(g.startswith(("Before 9:30", "After 15:15", "After 14:45", "Market closed")) for g in gates),
        "checks": checks, "levels": levels, "plan": plan, "atr5": atr5, "entryStyle": entry_style,
        "entrySetup": {k: setup[k] for k in ("stage", "note", "range")} | {"plan": setup["plan"]},
        "marketPlan": market_plan,
        "day": {"prev": pd, "cpr": cp, "openingRange": orr, "vwap": vw, "vwapIndex": vw and vw - basis,
                "basis": basis, "futBuildUp": build, "vix": vix_now,
                "gap": (today[0]["o"] - pd["c"]) if pd else None},
        "rule": {"biasAt": BIAS_AT, "weights": W, "noNewAfter": "14:45", "exitBy": "15:15"},
    }
