"""Indian index / stock options: what an experienced options trader checks before buying or selling a contract.

  * Pricing & Greeks: Black-Scholes (European, as NSE index and stock options are), IV solved from the premium
    when the feed doesn't give it. Theta is per calendar day.
  * Option chain: PCR (OI and volume), max pain, call / put OI walls (where writers defend), fresh writing near the
    money, OI build-up per side (long build-up, short build-up, short covering, long unwinding), ATM IV, skew, and
    the expected move priced by the ATM straddle.
  * Time: how much premium the contract loses per day now and on each remaining day, how decay accelerates into
    expiry, and what the expiry day does to ATM / OTM premiums (gamma).
  * Volatility: is IV cheap or expensive versus what the underlying is actually moving (IV / realised vol), and
    versus its own history once enough days are stored (IV rank).
  * The trade: the underlying's direction and levels come from the chart engine (top-down SMC/ICT). They are mapped
    to an option structure (buy a ~0.6-delta option, or a debit spread when IV is expensive or time is short),
    a premium entry / stop / target that already includes the theta paid while waiting, lots sized to your risk,
    breakeven at expiry and the theta cost per day in rupees.

Advice only: nothing here places orders.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Optional

IST = timezone(timedelta(hours=5, minutes=30))
RATE = 0.065            # INR risk-free (T-bill) rate used for pricing
DAY_MS = 86_400_000
YEAR_DAYS = 365.0
BUY_DELTA = 0.6         # slightly in the money: less theta per unit of delta than ATM/OTM, still cheap
MIN_T = 1 / (YEAR_DAYS * 24 * 60)   # one minute


# ---------------------------------------------------------------- Black-Scholes
def _n(x: float) -> float:
    return math.exp(-x * x / 2) / math.sqrt(2 * math.pi)


def _cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs(s: float, k: float, t: float, iv: float, kind: str, r: float = RATE) -> float:
    """Premium. t in years, iv as a decimal (0.14 = 14 %)."""
    if t <= MIN_T or iv <= 0:
        return max(0.0, s - k) if kind == "CE" else max(0.0, k - s)
    sq = iv * math.sqrt(t)
    d1 = (math.log(s / k) + (r + iv * iv / 2) * t) / sq
    d2 = d1 - sq
    if kind == "CE":
        return s * _cdf(d1) - k * math.exp(-r * t) * _cdf(d2)
    return k * math.exp(-r * t) * _cdf(-d2) - s * _cdf(-d1)


def greeks(s: float, k: float, t: float, iv: float, kind: str, r: float = RATE) -> dict:
    """delta, gamma, theta (premium per calendar day), vega (premium per 1 IV point)."""
    t = max(t, MIN_T)
    iv = max(iv, 1e-4)
    sq = iv * math.sqrt(t)
    d1 = (math.log(s / k) + (r + iv * iv / 2) * t) / sq
    d2 = d1 - sq
    gamma = _n(d1) / (s * sq)
    vega = s * _n(d1) * math.sqrt(t) / 100
    if kind == "CE":
        delta = _cdf(d1)
        theta = (-s * _n(d1) * iv / (2 * math.sqrt(t)) - r * k * math.exp(-r * t) * _cdf(d2)) / YEAR_DAYS
    else:
        delta = _cdf(d1) - 1
        theta = (-s * _n(d1) * iv / (2 * math.sqrt(t)) + r * k * math.exp(-r * t) * _cdf(-d2)) / YEAR_DAYS
    return {"delta": delta, "gamma": gamma, "theta": theta, "vega": vega}


def implied_vol(price: float, s: float, k: float, t: float, kind: str, r: float = RATE) -> Optional[float]:
    intrinsic = max(0.0, s - k) if kind == "CE" else max(0.0, k - s)
    if price is None or price <= intrinsic + 1e-9 or t <= MIN_T:
        return None
    lo, hi = 0.005, 5.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if bs(s, k, t, mid, kind, r) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def years_to(expiry_ms: int, now_ms: int) -> float:
    return max(MIN_T, (expiry_ms - now_ms) / DAY_MS / YEAR_DAYS)


# ---------------------------------------------------------------- the chain
def _iv_of(side: dict, s: float, k: float, t: float, kind: str) -> Optional[float]:
    iv = side.get("iv")
    if iv:  # feeds give IV in percent
        return iv / 100 if iv > 3 else iv
    return implied_vol(side.get("ltp"), s, k, t, kind)


def _buildup(side: dict) -> Optional[str]:
    ltp, close, oi, prev = side.get("ltp"), side.get("close"), side.get("oi"), side.get("prevOi")
    if None in (ltp, close, oi, prev) or not close or not prev:
        return None
    up, oi_up = ltp > close, oi > prev
    return ("long build-up" if up and oi_up else "short build-up" if oi_up else
            "short covering" if up else "long unwinding")


def analyze_chain(rows: list[dict], spot: float, expiry_ms: int, now_ms: int) -> dict:
    """rows: [{strike, ce: {ltp, oi, prevOi, volume, iv, close, bid, ask, key}, pe: {...}}] (any side may be {})."""
    rows = sorted((r for r in rows if r.get("strike")), key=lambda r: r["strike"])
    if not rows or not spot:
        return {"ok": False, "error": "empty option chain"}
    t = years_to(expiry_ms, now_ms)
    for r in rows:
        for kind, key in (("CE", "ce"), ("PE", "pe")):
            side = r.setdefault(key, {}) or {}
            r[key] = side
            if side.get("ltp") is not None:
                side["ivDec"] = _iv_of(side, spot, r["strike"], t, kind)
    atm = min(rows, key=lambda r: abs(r["strike"] - spot))
    ai = rows.index(atm)
    oi = lambda r, k: (r[k].get("oi") or 0.0)  # noqa: E731
    vol = lambda r, k: (r[k].get("volume") or 0.0)  # noqa: E731
    doi = lambda r, k: ((r[k].get("oi") or 0.0) - (r[k].get("prevOi") or r[k].get("oi") or 0.0))  # noqa: E731
    ce_oi, pe_oi = sum(oi(r, "ce") for r in rows), sum(oi(r, "pe") for r in rows)
    ce_v, pe_v = sum(vol(r, "ce") for r in rows), sum(vol(r, "pe") for r in rows)
    pcr = pe_oi / ce_oi if ce_oi else None
    pcr_vol = pe_v / ce_v if ce_v else None

    def pain(k):
        return sum(oi(r, "ce") * max(0.0, k - r["strike"]) + oi(r, "pe") * max(0.0, r["strike"] - k) for r in rows)

    max_pain = min(rows, key=lambda r: pain(r["strike"]))["strike"] if ce_oi + pe_oi else None
    above = [r for r in rows if r["strike"] >= spot]
    below = [r for r in rows if r["strike"] <= spot]
    call_wall = max(above, key=lambda r: oi(r, "ce"))["strike"] if above and ce_oi else None
    put_wall = max(below, key=lambda r: oi(r, "pe"))["strike"] if below and pe_oi else None
    near = rows[max(0, ai - 5): ai + 6]
    ce_add, pe_add = sum(doi(r, "ce") for r in near), sum(doi(r, "pe") for r in near)
    fresh_call = max(above, key=lambda r: doi(r, "ce"))["strike"] if above else None
    fresh_put = max(below, key=lambda r: doi(r, "pe"))["strike"] if below else None
    straddle = (atm["ce"].get("ltp") or 0) + (atm["pe"].get("ltp") or 0)
    ivs = [x for x in (atm["ce"].get("ivDec"), atm["pe"].get("ivDec")) if x]
    atm_iv = sum(ivs) / len(ivs) if ivs else None

    # Skew: IV of the ~25-delta put minus the ~25-delta call (positive = downside protection is bid = fear).
    def nearest_delta(kind, target):
        best = None
        for r in rows:
            side = r["ce" if kind == "CE" else "pe"]
            if not side.get("ivDec"):
                continue
            dl = abs(greeks(spot, r["strike"], t, side["ivDec"], kind)["delta"])
            if best is None or abs(dl - target) < best[0]:
                best = (abs(dl - target), side["ivDec"])
        return best[1] if best else None

    p25, c25 = nearest_delta("PE", 0.25), nearest_delta("CE", 0.25)
    skew = (p25 - c25) * 100 if p25 and c25 else None
    builds = {"ce": _buildup(atm["ce"]), "pe": _buildup(atm["pe"])}

    # Sentiment, as Indian desks read it: option WRITERS are the informed side. Put writing near the money =
    # support (bullish); call writing = resistance (bearish).
    score, notes = 0, []
    if pcr is not None:
        if pcr >= 1.6:
            notes.append(f"PCR {pcr:.2f} is extreme: heavy put writing, but crowded; a squeeze down is possible")
        elif pcr >= 1.1:
            score += 1
            notes.append(f"PCR {pcr:.2f}: put writers dominate (support below)")
        elif pcr <= 0.6:
            notes.append(f"PCR {pcr:.2f} is very low: crowded call writing; a short-covering rally is possible")
        elif pcr <= 0.85:
            score -= 1
            notes.append(f"PCR {pcr:.2f}: call writers dominate (resistance above)")
    if ce_add or pe_add:
        if pe_add > 1.3 * max(ce_add, 0):
            score += 1
            notes.append(f"fresh put writing near the money (+{pe_add:,.0f} OI vs calls {ce_add:+,.0f})")
        elif ce_add > 1.3 * max(pe_add, 0):
            score -= 1
            notes.append(f"fresh call writing near the money (+{ce_add:,.0f} OI vs puts {pe_add:+,.0f})")
    sentiment = "bull" if score > 0 else "bear" if score < 0 else "neutral"
    days = (expiry_ms - now_ms) / DAY_MS
    return {
        "ok": True, "spot": spot, "atmStrike": atm["strike"], "dte": days, "pcr": pcr, "pcrVolume": pcr_vol,
        "maxPain": max_pain, "callWall": call_wall, "putWall": put_wall, "freshCallWriting": fresh_call,
        "freshPutWriting": fresh_put, "ceOiChangeNear": ce_add, "peOiChangeNear": pe_add, "atmIv": atm_iv,
        "skew": skew, "straddle": straddle, "expectedMove": straddle, "expectedRange": [spot - straddle, spot + straddle],
        "buildUp": builds, "sentiment": sentiment, "notes": notes, "rows": rows,
    }


# ---------------------------------------------------------------- time decay & expiry
def _session_close(day_ms: int) -> int:
    d = datetime.fromtimestamp(day_ms / 1000, IST).replace(hour=15, minute=30, second=0, microsecond=0)
    return int(d.timestamp() * 1000)


def theta_profile(s: float, k: float, kind: str, iv: float, expiry_ms: int, now_ms: int) -> list[dict]:
    """Premium if spot and IV stay where they are: at each remaining session close, plus intraday on expiry day."""
    pts = [("now", now_ms)]
    day = now_ms
    while True:
        day = _session_close(day) if _session_close(day) > day else _session_close(day + DAY_MS)
        if day >= expiry_ms - 60_000:
            break
        if datetime.fromtimestamp(day / 1000, IST).weekday() < 5:
            pts.append((datetime.fromtimestamp(day / 1000, IST).strftime("%a %d %b close"), day))
        day += 60_000
    e = datetime.fromtimestamp(expiry_ms / 1000, IST)
    for hh, mm in ((9, 15), (11, 0), (13, 30), (14, 45), (15, 20)):
        tt = int(e.replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp() * 1000)
        if tt > now_ms:
            pts.append((f"Expiry {hh:02d}:{mm:02d}", tt))
    pts = sorted({tt: label for label, tt in pts if tt < expiry_ms}.items())
    out, prev = [], None
    for tt, label in pts:
        t = years_to(expiry_ms, tt)
        p = bs(s, k, t, iv, kind)
        g = greeks(s, k, t, iv, kind)
        out.append({"label": label, "t": tt, "premium": p, "thetaDay": g["theta"], "gamma": g["gamma"],
                    "lostSincePrev": (prev - p) if prev is not None else None})
        prev = p
    return out


def expiry_notes(dte_days: float, now_ms: int, expiry_ms: int) -> list[str]:
    now = datetime.fromtimestamp(now_ms / 1000, IST)
    notes = []
    if dte_days > 5:
        notes.append(f"{dte_days:.0f} days to expiry: theta is slow. Buying is fine for multi-day moves.")
    elif dte_days > 2:
        notes.append(f"{dte_days:.1f} days to expiry: theta is accelerating. Buy only on a confirmed trigger with a near target, "
                     "and prefer in-the-money strikes (less of the premium is time value).")
    elif dte_days > 0.3:
        notes.append("Expiry is tomorrow or the day after: most of an OTM premium is time value and will be gone by the "
                     "close of expiry. Buy only for a fast move today; spreads or the next expiry are safer.")
    else:
        notes.append("Expiry day: ATM gamma is extreme. A 0.5 % move can double or wipe out an ATM premium within minutes. "
                     "OTM options go to zero by 15:30 unless price gets there. Use small size and a time stop.")
        if now.hour > 13 or (now.hour == 13 and now.minute >= 30):
            notes.append("After 13:30 on expiry day decay is at its fastest: don't hold bought OTM options into the close.")
    if now.weekday() == 4 and dte_days > 1:
        notes.append("Friday: holding over the weekend costs about three calendar days of theta "
                     "(the market prices part of it in on Friday afternoon).")
    return notes


# ---------------------------------------------------------------- volatility regime
def realised_vol(candles: list[dict], bar_sec: int) -> Optional[float]:
    """Annualised close-to-close volatility of the last ~5 sessions of intraday candles (NSE: 375 min a day)."""
    step = max(1, 300 // bar_sec)
    cs = [c["c"] for c in candles[-375 * 5 // max(1, bar_sec // 60):]][::step]
    if len(cs) < 30:
        return None
    rets = [math.log(b / a) for a, b in zip(cs, cs[1:]) if a > 0 and b > 0]
    m = sum(rets) / len(rets)
    var = sum((x - m) ** 2 for x in rets) / (len(rets) - 1)
    per_year = 252 * 375 * 60 / (step * bar_sec)
    return math.sqrt(var * per_year)


def iv_regime(atm_iv: Optional[float], rv: Optional[float], iv_hist: list[float]) -> dict:
    rank = None
    if atm_iv and len(iv_hist) >= 20:
        lo, hi = min(iv_hist), max(iv_hist)
        rank = 100 * (atm_iv - lo) / (hi - lo) if hi > lo else None
    ratio = atm_iv / rv if atm_iv and rv else None
    if rank is not None:
        state = "expensive" if rank >= 70 else "cheap" if rank <= 25 else "normal"
    elif ratio is not None:
        state = "expensive" if ratio >= 1.35 else "cheap" if ratio <= 0.9 else "normal"
    else:
        state = "unknown"
    return {"atmIv": atm_iv, "realisedVol": rv, "ivToRv": ratio, "ivRank": rank, "state": state,
            "historyDays": len(iv_hist)}


# ---------------------------------------------------------------- the option trade
def _pick_strike(chain: dict, kind: str, target_delta: float, t: float) -> Optional[dict]:
    s = chain["spot"]
    best = None
    for r in chain["rows"]:
        side = r["ce" if kind == "CE" else "pe"]
        iv = side.get("ivDec") or chain.get("atmIv")
        if not side.get("ltp") or not iv:
            continue
        g = greeks(s, r["strike"], t, iv, kind)
        gap = abs(abs(g["delta"]) - target_delta)
        if best is None or gap < best[0]:
            best = (gap, {"strike": r["strike"], "kind": kind, "ltp": side["ltp"], "ask": side.get("ask"),
                          "bid": side.get("bid"), "iv": iv, "oi": side.get("oi"), "volume": side.get("volume"),
                          "key": side.get("key"), **g})
    return best[1] if best else None


def _side_at(chain: dict, strike: float, kind: str) -> Optional[dict]:
    r = next((r for r in chain["rows"] if r["strike"] == strike), None)
    return r and r["ce" if kind == "CE" else "pe"]


def recommend(direction: Optional[str], under: dict, chain: dict, expiry_ms: int, now_ms: int, lot: int,
              risk_amount: Optional[float], ivr: dict) -> dict:
    """under: the underlying plan's levels {entry, stop, target, tp1, etaMin}. direction: LONG / SHORT / None."""
    s = chain["spot"]
    t = years_to(expiry_ms, now_ms)
    dte = chain["dte"]
    out: dict = {"structure": None, "legs": [], "warnings": [], "why": []}
    if not direction:
        if (ivr["state"] == "expensive" and chain.get("callWall") and chain.get("putWall")
                and chain["putWall"] < s < chain["callWall"]):
            out["structure"] = "none"
            out["why"].append(f"No directional setup on the chart. IV is expensive and price sits between the put wall "
                              f"{chain['putWall']:g} and the call wall {chain['callWall']:g}: that is the range option "
                              "sellers defend. An iron condor beyond those walls is the textbook trade, but it is "
                              "for experienced sellers with defined risk only.")
        else:
            out["structure"] = "none"
            out["why"].append("No directional setup on the chart: don't buy options and pay theta while waiting.")
        return out
    long_ = direction == "LONG"
    kind = "CE" if long_ else "PE"
    eta_days = max(0.05, (under.get("etaMin") or 120) / (60 * 6.25))   # trading days (6h15m session)
    if dte < eta_days + 0.5:
        out["warnings"].append(f"This expiry has {dte:.1f} days left but the move may need ~{eta_days:.1f} trading days: "
                               "use the next expiry.")
    spread = ivr["state"] == "expensive" or dte <= 1.0
    buy = _pick_strike(chain, kind, BUY_DELTA, t)
    if not buy:
        out["error"] = "no priced strikes in the chain"
        return out
    entry_p = buy["ask"] or buy["ltp"]
    t_stop = years_to(expiry_ms, now_ms + int(eta_days * 0.5 * DAY_MS))
    t_tgt = years_to(expiry_ms, now_ms + int(eta_days * DAY_MS))
    stop_p = bs(under["stop"], buy["strike"], t_stop, buy["iv"], kind)
    tgt_p = bs(under["target"], buy["strike"], t_tgt, buy["iv"], kind)
    tp1_p = bs(under["tp1"], buy["strike"], t_tgt, buy["iv"], kind) if under.get("tp1") else None
    theta_wait = bs(s, buy["strike"], years_to(expiry_ms, now_ms), buy["iv"], kind) - \
        bs(s, buy["strike"], t_tgt, buy["iv"], kind)
    legs = [{"action": "BUY", **buy, "premium": entry_p}]
    sell = None
    if spread:
        # Sell the strike at (or just before) the underlying target / the OI wall in the way: caps the reward where
        # price is expected to stall anyway, and the sold leg pays back most of the theta and IV.
        wall = chain.get("callWall") if long_ else chain.get("putWall")
        aim = under["target"]
        if wall and (wall - s) * (1 if long_ else -1) > 0 and (aim - wall) * (1 if long_ else -1) > 0:
            aim = wall
        strikes = [r["strike"] for r in chain["rows"] if (r["strike"] - buy["strike"]) * (1 if long_ else -1) > 0]
        if strikes:
            k2 = min(strikes, key=lambda k: abs(k - aim))
            side = _side_at(chain, k2, kind) or {}
            if side.get("ltp"):
                iv2 = side.get("ivDec") or buy["iv"]
                sell = {"action": "SELL", "strike": k2, "kind": kind, "ltp": side["ltp"], "bid": side.get("bid"),
                        "premium": side.get("bid") or side["ltp"], "iv": iv2, "oi": side.get("oi"),
                        "key": side.get("key"), **greeks(s, k2, t, iv2, kind)}
                legs.append(sell)
    if sell:
        debit = entry_p - sell["premium"]
        width = abs(sell["strike"] - buy["strike"])
        val = lambda S, tt: bs(S, buy["strike"], tt, buy["iv"], kind) - bs(S, sell["strike"], tt, sell["iv"], kind)  # noqa: E731
        stop_v, tgt_v = val(under["stop"], t_stop), val(under["target"], t_tgt)
        out.update(structure="debit spread", netPremium=debit, maxLoss=debit, maxProfit=width - debit,
                   breakeven=buy["strike"] + debit if long_ else buy["strike"] - debit,
                   premiumStop=max(0.0, stop_v), premiumTarget=tgt_v,
                   thetaPerDay=buy["theta"] - sell["theta"], deltaNet=buy["delta"] - sell["delta"])
        out["why"].append(("IV is expensive" if ivr["state"] == "expensive" else "Expiry is close") +
                          f": buying {buy['strike']:g} {kind} alone pays for inflated time value. Selling the "
                          f"{sell['strike']:g} {kind} near the target"
                          + (" / OI wall" if sell["strike"] == (chain.get('callWall') if long_ else chain.get('putWall')) else "")
                          + " cuts the cost and the daily theta.")
        per_lot_risk = (debit - out["premiumStop"]) * lot
    else:
        out.update(structure=f"buy {kind}", netPremium=entry_p, maxLoss=entry_p, maxProfit=None,
                   breakeven=buy["strike"] + entry_p if long_ else buy["strike"] - entry_p,
                   premiumStop=stop_p, premiumTarget=tgt_p, premiumTp1=tp1_p, thetaPerDay=buy["theta"],
                   deltaNet=buy["delta"])
        out["why"].append(f"IV is {ivr['state']} and there are {dte:.1f} days left: a ~{BUY_DELTA:.1f}-delta "
                          f"{buy['strike']:g} {kind} gives most of the move with less time value than an ATM/OTM strike.")
        per_lot_risk = (entry_p - stop_p) * lot
    out["legs"] = legs
    out["thetaWaitPerUnit"] = theta_wait
    out["thetaPerDayLot"] = out["thetaPerDay"] * lot
    reward = (out["premiumTarget"] - out["netPremium"]) * lot
    out["rr"] = reward / per_lot_risk if per_lot_risk > 0 else None
    out["riskPerLot"] = per_lot_risk
    out["lots"] = int(risk_amount // per_lot_risk) if risk_amount and per_lot_risk > 0 else None
    out["lotSize"] = lot
    if out["lots"] == 0:
        out["warnings"].append(f"One lot risks ₹{per_lot_risk:,.0f}, more than your per-trade risk ₹{risk_amount:,.0f}.")
    if out["rr"] is not None and out["rr"] < 1.5:
        out["warnings"].append(f"After theta, the option only pays {out['rr']:.2f}:1 on the chart's stop and target. "
                               "The underlying R:R doesn't survive the premium you pay for time.")
    if theta_wait > 0.25 * entry_p and not sell:
        out["warnings"].append(f"Waiting ~{eta_days:.1f} days for the target costs about {theta_wait:.2f} per unit in theta "
                               f"({100 * theta_wait / entry_p:.0f} % of the premium).")
    return out


def lot_and_expiries(master: list[dict], symbol: str, now_ms: int) -> dict:
    """From the Upstox instrument master: option contracts of an underlying, its expiries and lot size."""
    su = symbol.strip().upper()
    rows = [r for r in master if r.get("instrument_type") in ("CE", "PE")
            and ((r.get("underlying_symbol") or "").upper() == su or (r.get("asset_symbol") or "").upper() == su)]
    if not rows:
        return {"ok": False, "error": f"No option contracts for {symbol}"}
    # Upstox stamps expiries at 23:59:59 IST; trading (and the option's life) ends at the 15:30 close.
    by_close: dict[int, bool] = {}
    for r in rows:
        if r.get("expiry"):
            e = _session_close(r["expiry"])
            by_close[e] = by_close.get(e, False) or bool(r.get("weekly"))
    exps = sorted(e for e in by_close if e > now_ms)
    return {"ok": True, "symbol": su, "underlyingKey": rows[0].get("underlying_key"),
            "underlyingType": rows[0].get("underlying_type"), "lotSize": int(rows[0].get("lot_size") or 1),
            "expiries": [{"t": e, "date": datetime.fromtimestamp(e / 1000, IST).strftime("%Y-%m-%d"),
                          "weekly": by_close[e], "dte": (e - now_ms) / DAY_MS} for e in exps]}


def parse_upstox_chain(data: list[dict]) -> tuple[list[dict], Optional[float]]:
    """Upstox v2 /option/chain rows -> our chain rows and the spot."""
    out, spot = [], None
    for r in data or []:
        spot = r.get("underlying_spot_price") or spot
        row = {"strike": r.get("strike_price")}
        for src, dst in (("call_options", "ce"), ("put_options", "pe")):
            o = r.get(src) or {}
            md, gk = o.get("market_data") or {}, o.get("option_greeks") or {}
            row[dst] = {"key": o.get("instrument_key"), "ltp": md.get("ltp") or None, "close": md.get("close_price"),
                        "oi": md.get("oi"), "prevOi": md.get("prev_oi"), "volume": md.get("volume"),
                        "bid": md.get("bid_price") or None, "ask": md.get("ask_price") or None,
                        "iv": gk.get("iv") or None, "delta": gk.get("delta"), "theta": gk.get("theta"),
                        "pop": gk.get("pop")}
        out.append(row)
    return out, spot


def parse_nse_chain(payload: dict, expiry_date: str) -> tuple[list[dict], Optional[float], Optional[str]]:
    """nseindia.com option-chain-v3 -> our chain rows, the spot and NSE's timestamp. NSE gives the change in OI and
    in premium since the previous close, so previous OI and close are derived from them. OI is in contracts."""
    rec = payload.get("records") or {}
    want = datetime.strptime(expiry_date, "%Y-%m-%d").strftime("%d-%m-%Y")
    out, spot = [], rec.get("underlyingValue")
    for r in rec.get("data") or []:
        row = {"strike": r.get("strikePrice")}
        for src, dst in (("CE", "ce"), ("PE", "pe")):
            o = r.get(src) or {}
            if o.get("expiryDate") and o["expiryDate"] != want:
                o = {}
            ltp, chg, oi, doi = o.get("lastPrice"), o.get("change"), o.get("openInterest"), o.get("changeinOpenInterest")
            row[dst] = {"key": o.get("identifier"), "ltp": ltp or None,
                        "close": (ltp - chg) if ltp and chg is not None else None,
                        "oi": oi, "prevOi": (oi - doi) if oi is not None and doi is not None else None,
                        "volume": o.get("totalTradedVolume"), "bid": o.get("buyPrice1") or None,
                        "ask": o.get("sellPrice1") or None, "iv": o.get("impliedVolatility") or None}
            spot = spot or o.get("underlyingValue")
        if row["ce"]["ltp"] or row["pe"]["ltp"] or row["ce"]["oi"] or row["pe"]["oi"]:
            out.append(row)
    return out, spot, rec.get("timestamp")


# ---------------------------------------------------------------- intraday strike menu (index options)
SESSION_HOURS = 6.25


def _strike_step(chain: dict) -> float:
    ks = [r["strike"] for r in chain["rows"]]
    ai = next((i for i, k in enumerate(ks) if k == chain["atmStrike"]), 0)
    near = ks[max(0, ai - 3): ai + 4]
    return min((b - a for a, b in zip(near, near[1:]) if b > a), default=50)


def _leg(chain: dict, strike: float, kind: str, t: float) -> Optional[dict]:
    side = _side_at(chain, strike, kind)
    if not side or not side.get("ltp"):
        return None
    iv = side.get("ivDec") or chain.get("atmIv")
    if not iv:
        return None
    ltp, bid, ask = side["ltp"], side.get("bid"), side.get("ask")
    spread = (ask - bid) if bid and ask and ask >= bid else None
    return {"strike": strike, "kind": kind, "ltp": ltp, "bid": bid, "ask": ask, "iv": iv, "oi": side.get("oi"),
            "volume": side.get("volume"), "key": side.get("key"),
            "spreadPct": 100 * spread / ltp if spread is not None and ltp else None,
            **greeks(chain["spot"], strike, t, iv, kind)}


def _liquid(leg: dict) -> tuple[bool, Optional[str]]:
    if leg["spreadPct"] is not None and leg["spreadPct"] > 2.5:
        return False, f"wide bid-ask ({leg['spreadPct']:.1f}% of the premium)"
    if (leg.get("volume") or 0) < 500 and (leg.get("oi") or 0) < 1000:
        return False, "thin volume and OI"
    return True, None


def _buy_card(tag: str, leg: dict, u: dict, chain: dict, expiry_ms: int, now_ms: int, lot: int,
              risk_amount: Optional[float], eta_min: float) -> dict:
    """One option to buy, priced from the index plan u = {entry, stop, tp1, tp2}."""
    s, k, kind, iv = chain["spot"], leg["strike"], leg["kind"], leg["iv"]
    t_now = years_to(expiry_ms, now_ms)
    t_stop = years_to(expiry_ms, now_ms + int(eta_min * 0.5 * 60_000))   # a stop is usually hit sooner
    t_tgt = years_to(expiry_ms, now_ms + int(eta_min * 60_000))
    model_now = bs(s, k, t_now, iv, kind)
    adj = leg["ltp"] - model_now          # keep the market's price level; the model only supplies the changes
    px = lambda S, t: max(0.05, bs(S, k, t, iv, kind) + adj)  # noqa: E731
    # Everything is priced at the plan's INDEX levels: entry = the premium when the index is at the plan entry
    # (plus half the bid-ask), so entry, stop and targets are on one consistent scale.
    half = (leg["ask"] - leg["bid"]) / 2 if leg["bid"] and leg["ask"] and leg["ask"] >= leg["bid"] else 0.0
    entry = px(u["entry"], t_now) + half
    wiggle = 0.1 * abs(u["entry"] - u["stop"])
    zone = sorted([px(u["entry"] - wiggle, t_now) + half, px(u["entry"] + wiggle, t_now) + half])
    stop, tp1, tp2 = px(u["stop"], t_stop), px(u["tp1"], t_tgt), px(u["tp2"], t_tgt)
    risk_u = max(0.05, entry - stop)
    risk_lot = risk_u * lot
    ok, why_not = _liquid(leg)
    theta_hr_lot = leg["theta"] * YEAR_DAYS / 252 / SESSION_HOURS * lot   # calendar theta spread over trading hours
    return {"tag": tag, "action": "BUY", "strike": k, "kind": kind, "label": f"{k:g} {kind}",
            "ltp": leg["ltp"], "bid": leg["bid"], "ask": leg["ask"], "iv": iv, "delta": leg["delta"],
            "entry": entry, "entryZone": zone, "stop": stop, "tp1": tp1, "tp2": tp2,
            "rr1": (tp1 - entry) / risk_u, "rr2": (tp2 - entry) / risk_u, "riskPerLot": risk_lot,
            "lots": int(risk_amount // risk_lot) if risk_amount and risk_lot > 0 else None, "lotSize": lot,
            "costPerLot": entry * lot, "thetaPerHourLot": theta_hr_lot, "timeValue": max(0.0, leg["ltp"] - max(
                0.0, (s - k) if kind == "CE" else (k - s))),
            "oi": leg["oi"], "volume": leg["volume"], "spreadPct": leg["spreadPct"], "liquid": ok, "illiquid": why_not}


def _credit_spread(name: str, short_k: float, kind: str, chain: dict, step: float, expiry_ms: int, now_ms: int,
                   exit_ms: int, lot: int, risk_amount: Optional[float], stop_index: float, width_steps: int = 2) -> Optional[dict]:
    """Sell short_k, buy the strike width_steps further out (defined risk). Stop = index beyond stop_index."""
    t = years_to(expiry_ms, now_ms)
    far = short_k + width_steps * step if kind == "CE" else short_k - width_steps * step
    sl, bl = _leg(chain, short_k, kind, t), _leg(chain, far, kind, t)
    if not sl or not bl:
        return None
    sell_p = sl["bid"] or sl["ltp"]
    buy_p = bl["ask"] or bl["ltp"]
    credit = sell_p - buy_p
    if credit <= 0:
        return None
    width = abs(far - short_k)
    adj_s, adj_b = sl["ltp"] - bs(chain["spot"], short_k, t, sl["iv"], kind), bl["ltp"] - bs(chain["spot"], far, t, bl["iv"], kind)

    def value(S, ms):
        tt = years_to(expiry_ms, ms)
        return max(0.0, (bs(S, short_k, tt, sl["iv"], kind) + adj_s) - (bs(S, far, tt, bl["iv"], kind) + adj_b))

    at_stop = min(width, value(stop_index, now_ms + 30 * 60_000))
    hold_end = exit_ms if exit_ms - now_ms > 15 * 60_000 else now_ms + int(SESSION_HOURS * 3_600_000)  # preview: a session
    at_close = value(chain["spot"], hold_end)                  # price unchanged until the intraday exit
    loss_lot = max(0.05, at_stop - credit) * lot
    gain_lot = max(0.0, credit - at_close) * lot
    ok1, w1 = _liquid(sl)
    return {"name": name, "legs": [{"action": "SELL", "strike": short_k, "kind": kind, "premium": sell_p, "delta": sl["delta"],
                                    "oi": sl["oi"]},
                                   {"action": "BUY", "strike": far, "kind": kind, "premium": buy_p, "delta": bl["delta"]}],
            "label": f"SELL {short_k:g} {kind} / BUY {far:g} {kind}", "credit": credit, "width": width,
            "maxLossPerLot": (width - credit) * lot, "creditPerLot": credit * lot,
            "stopIndex": stop_index, "valueAtStop": at_stop, "lossAtStopPerLot": loss_lot,
            "decayByExitPerLot": gain_lot, "rr": gain_lot / loss_lot if loss_lot else None,
            "lots": int(risk_amount // loss_lot) if risk_amount and loss_lot > 0 else None, "lotSize": lot,
            "shortDelta": sl["delta"], "liquid": ok1, "illiquid": w1,
            "breakeven": short_k + credit if kind == "CE" else short_k - credit}


def strike_menu(direction: Optional[str], u: Optional[dict], chain: dict, expiry_ms: int, now_ms: int, lot: int,
                risk_amount: Optional[float], ivr: dict, walled: Optional[dict], atr5: float, exit_ms: int,
                eta_min: float = 60) -> dict:
    """Intraday index options: an ATM and a one-strike-ITM option to buy (when there's a direction), and hedged
    credit spreads to sell (at the OI walls when price is walled; on the side opposite the bias otherwise).
    u: the index plan {entry, stop, tp1, tp2}."""
    s = chain["spot"]
    step = _strike_step(chain)
    t = years_to(expiry_ms, now_ms)
    dte = chain["dte"]
    out: dict = {"buy": [], "sell": [], "pick": None, "notes": [], "step": step}
    is_walled = bool(walled and walled.get("walled"))

    if direction and u and not is_walled:
        kind = "CE" if direction == "LONG" else "PE"
        atm = chain["atmStrike"]
        itm = atm - step if kind == "CE" else atm + step
        for tag, k in (("ATM", atm), ("ITM", itm)):
            leg = _leg(chain, k, kind, t)
            if leg:
                out["buy"].append(_buy_card(tag, leg, u, chain, expiry_ms, now_ms, lot, risk_amount, eta_min))
        if out["buy"]:
            # ITM when time value is expensive (expiry day, rich IV) or ATM is illiquid; ATM otherwise (cheaper, more gamma).
            by = {c["tag"]: c for c in out["buy"]}
            prefer_itm = dte <= 1 or ivr.get("state") == "expensive" or ("ATM" in by and not by["ATM"]["liquid"])
            if prefer_itm:
                pick = by.get("ITM") or out["buy"][0]
                why = ("expiry is near: ITM carries less time value to lose" if dte <= 1 else
                       "IV is expensive: ITM has less inflated time value" if ivr.get("state") == "expensive" else
                       "ATM is illiquid")
            else:
                liquid = [c for c in out["buy"] if c["liquid"]] or out["buy"]
                pick = max(liquid, key=lambda c: (round(c["rr2"], 1), c["tag"] == "ATM"))
                why = (f"{pick['tag']} pays more on premium ({pick['rr2']:.2f}R to T2)" if len(liquid) > 1 else
                       f"{pick['tag']} is the liquid one")
            out["pick"] = {"side": "buy", "label": pick["label"], "tag": pick["tag"], "why": why}
            if pick["rr1"] < 1:
                out["notes"].append(f"{pick['label']}: the first target pays only {pick['rr1']:.2f}R on premium.")

    # Selling: always hedged (a far leg caps the loss); intraday, exit by 15:15.
    wall_c = walled and walled.get("resistance")
    wall_p = walled and walled.get("support")
    buf = 0.25 * atr5
    if is_walled:
        if wall_c:
            sp = _credit_spread("Bear call spread at the call wall", wall_c, "CE", chain, step, expiry_ms, now_ms,
                                exit_ms, lot, risk_amount, wall_c + buf)
            if sp:
                out["sell"].append(sp)
        if wall_p:
            sp = _credit_spread("Bull put spread at the put wall", wall_p, "PE", chain, step, expiry_ms, now_ms,
                                exit_ms, lot, risk_amount, wall_p - buf)
            if sp:
                out["sell"].append(sp)
        if len(out["sell"]) == 2:
            c = sum(x["creditPerLot"] for x in out["sell"])
            out["notes"].append(f"Both together are an iron condor: ₹{c:,.0f} credit per lot while price stays between "
                                f"{wall_p:g} and {wall_c:g}.")
        out["pick"] = {"side": "sell", "label": " + ".join(x["label"] for x in out["sell"]) or None,
                       "why": "price is walled: writers defend both sides, so time decay favours the seller"}
    elif direction and u:
        # The selling version of the same view: sell the side the bias says price won't reach.
        stop_dist = abs(u["entry"] - u["stop"])
        if direction == "LONG":
            stop_i = s - stop_dist
            k = max((r["strike"] for r in chain["rows"] if r["strike"] <= min(stop_i, s - step)), default=None)
            if k:
                sp = _credit_spread("Bull put spread below the stop", k, "PE", chain, step, expiry_ms, now_ms, exit_ms,
                                    lot, risk_amount, stop_i - buf)
                if sp:
                    out["sell"].append(sp)
        else:
            stop_i = s + stop_dist
            k = min((r["strike"] for r in chain["rows"] if r["strike"] >= max(stop_i, s + step)), default=None)
            if k:
                sp = _credit_spread("Bear call spread above the stop", k, "CE", chain, step, expiry_ms, now_ms, exit_ms,
                                    lot, risk_amount, stop_i + buf)
                if sp:
                    out["sell"].append(sp)
        if out["sell"] and ivr.get("state") == "expensive" and out["pick"]:
            out["notes"].append("IV is expensive: the credit spread collects that rich premium instead of paying it.")
    if direction and u and abs(u["entry"] - s) > 0.5 * abs(u["entry"] - u["stop"]):
        out["notes"].append(f"The chain's spot {s:,.1f} differs from the plan's entry {u['entry']:,.1f}: premiums are "
                            "priced at the plan's index levels (re-read when the index gets there).")
    for sp in out["sell"]:
        if sp["decayByExitPerLot"] < 0.1 * sp["creditPerLot"]:
            sp["warning"] = (f"Only ₹{sp['decayByExitPerLot']:,.0f}/lot of decay by 15:15 after the bid-ask cost, "
                             f"with {dte:.0f} days to expiry: intraday selling this far from expiry earns little.")
    if out["sell"]:
        out["notes"].append("Selling needs margin (hedged spreads need far less than naked options). Exit by 15:15; "
                            "stop when the index closes a 5m candle beyond the stop level.")
    return out
