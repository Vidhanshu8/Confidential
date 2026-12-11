"""Trade plan: combines multi-timeframe SMC/ICT context with RSI, EMA, volume and order flow into a
transparent confluence checklist, then derives entry / stop / targets and a verdict.

The higher timeframe sets the direction (bias). The base timeframe must show a point of interest
(order block / FVG / OTE) or a liquidity sweep in that direction. Reward/risk must clear the user's
minimum. The score is the share of available confluence weight that passed. It is NOT a probability;
the journal measures real hit-rates per score band over time.
"""
from __future__ import annotations

from typing import Optional

from .guard import GUARD_DEFAULTS, SPIKE_LOOKBACK, anomalies, circuit, gap_risk, hunt_proof_stop, liquidity
from .levels import key_levels, raided
from .mtf import MIN_TF_CANDLES, analyze_tf, resample, timeframes
from .smc import kill_zone

W = {  # default confluence weights (walk-forward validation can tune these; see validate.py)
    "htf": 20, "ltf": 15, "zone": 10, "ote": 5, "poi": 15, "sweep": 10,
    "rsi": 5, "ema": 5, "volume": 5, "book": 5, "killzone": 5, "regime": 10, "levels": 5,
}
CHOP_ER = 0.15  # efficiency ratio below this = choppy, no trade


def regime(closes: list[float], atr: list, p: int = 20) -> dict:
    """Efficiency ratio (net move / total path) says trending vs choppy; ATR percentile says quiet vs volatile."""
    if len(closes) < p + 1:
        return {"er": None, "state": "unknown", "atrPct": None, "vol": "unknown"}
    w = closes[-p - 1 :]
    path = sum(abs(b - a) for a, b in zip(w, w[1:]))
    er = abs(w[-1] - w[0]) / path if path else 0.0
    state = "trending" if er >= 0.3 else "ranging" if er >= CHOP_ER else "choppy"
    hist = [x for x in atr[-100:] if x]
    pct = None
    vol = "unknown"
    if len(hist) >= 20 and hist[-1]:
        pct = 100 * sum(1 for x in hist if x <= hist[-1]) / len(hist)
        vol = "high" if pct >= 80 else "low" if pct <= 20 else "normal"
    return {"er": er, "state": state, "atrPct": pct, "vol": vol}
TAKE_SCORE, CONSIDER_SCORE = 70, 55
BASE_WINDOW, HTF_WINDOW = 3000, 600


def resample_tail(candles: list[dict], base_sec: int, tf: int, bars: int = HTF_WINDOW) -> list[dict]:
    """The last `bars` higher-timeframe candles without resampling the whole history. Market gaps only make each
    bucket hold fewer base candles, so this tail always spans at least `bars` buckets; the first (possibly
    partial) bucket is dropped."""
    need = (bars + 2) * max(1, tf // base_sec)
    if need >= len(candles):
        return resample(candles, tf)[-bars:]
    return resample(candles[-need:], tf)[1:][-bars:]


def closed_resample(candles: list[dict], base_sec: int, tf: int, anchor_ms: int = 0) -> list[dict]:
    """Resample to `tf` and drop the last bucket unless its final base candle has arrived: a plan built on a forming
    candle changes with every tick, which is exactly the flip-flopping a trader can't act on. anchor_ms: see
    mtf.resample (session-aligned buckets)."""
    if tf <= base_sec or not candles:
        return candles
    out = resample(candles, tf, anchor_ms)
    if out and candles[-1]["t"] < out[-1]["t"] + tf * 1000 - base_sec * 1000:
        out = out[:-1]
    return out


def build_plan(candles: list[dict], base_sec: int, s, min_rr: float = 2.0, book: Optional[dict] = None,
               flow: Optional[dict] = None, weights: Optional[dict] = None, fee_pct: Optional[float] = None,
               slip_pct: float = 0.0, guard: Optional[dict] = None) -> dict:
    """flow: exchange order flow (orderflow.py) for crypto; weights: tuned confluence weights;
    fee_pct / slip_pct: per-side costs in % of price. When given, reward/risk is judged after costs.
    guard: manipulation guards (guard.py): stopBufferAtr, spread (price units), spikeGuard, minTurnover,
    kind (crypto / india_stock / india_index / fx / other), newsTimes (ms of scheduled releases)."""
    wt = {**W, **(weights or {})}
    g = {**GUARD_DEFAULTS, **(guard or {})}
    if book is None and flow and flow.get("book"):
        book = flow["book"]
    tfs = timeframes(base_sec)
    per_tf = []
    for tf in tfs:
        cs = candles[-BASE_WINDOW:] if tf == base_sec else resample_tail(candles, base_sec, tf)
        per_tf.append(analyze_tf(cs, tf, s))
    summaries = [x["summary"] for x in per_tf]
    base = per_tf[0]
    bs = base["summary"]
    plan = {
        "verdict": "WAIT", "direction": None, "score": 0, "headline": "", "checks": [], "warnings": [],
        "entry": None, "limitEntry": None, "stop": None, "tp1": None, "tp2": None, "target": None,
        "rr1": None, "rr2": None, "rr": None, "mtf": summaries, "killZone": None,
        "regime": None, "blockers": [], "management": [],
        "smc": _overlay(base["smc"]), "t": candles[-1]["t"] if candles else None,
        "keyLevels": [], "ict": None, "flow": _flow_summary(flow), "costs": None, "stopPlan": None, "guards": None,
    }
    kl = key_levels(candles[-BASE_WINDOW:], base_sec) if candles else None
    if kl:
        plan["keyLevels"] = kl["levels"]
        plan["ict"] = {k: kl[k] for k in ("asian", "midnightOpen", "dailyOpen", "londonOpen", "pdh", "pdl", "pwh", "pwl")}
    if not bs["enough"]:
        plan["headline"] = f"Collecting data: {bs['candles']}/{30} candles on the base timeframe."
        return plan

    usable_htf = [x for x in per_tf[1:] if x["summary"]["enough"]]
    htf = usable_htf[-1]["summary"] if usable_htf else None
    bias_src = htf or bs
    bias = bias_src["bias"]
    if not htf:
        plan["warnings"].append(
            "Only the base timeframe has enough data. Import history (CSV) or wait for higher-timeframe confirmation."
        )
    if bias == "neutral":
        plan.update(verdict="NO TRADE", headline=f"No clear direction on {bias_src['label']}. Stay flat.")
        return plan

    long_ = bias == "bull"
    d = 1 if long_ else -1
    direction = "LONG" if long_ else "SHORT"
    sm = base["smc"]
    c = candles[-BASE_WINDOW:]
    price = c[-1]["c"]
    atr = next((x for x in reversed(base["atr"]) if x), None) or abs(price) * 0.001
    n = len(c)
    checks: list[dict] = []
    reg = regime([x["c"] for x in c], base["atr"])
    plan["regime"] = reg

    def check(key, label, ok, detail, available=True):
        checks.append({"key": key, "label": label, "ok": bool(ok) if available else None, "weight": wt[key], "detail": detail})

    # 1. Higher-timeframe alignment
    if htf:
        aligned = [x["summary"]["label"] for x in per_tf if x["summary"]["enough"] and x["summary"]["bias"] == bias]
        check("htf", "Higher timeframe bias agrees", htf["bias"] == bias,
              f"{htf['label']} bias {htf['bias']} ({htf['strength'] or '–'}); aligned: {', '.join(aligned) or 'none'}")
    else:
        check("htf", "Higher timeframe bias agrees", False, "no higher timeframe data", available=False)

    # 2. Base-timeframe structure shift in our direction recently
    recent = [e for e in sm["events"] if e["i"] >= n - 30]
    ltf_ev = next((e for e in reversed(recent) if e["dir"] == bias), None)
    against = next((e for e in reversed(recent) if e["dir"] != bias), None)
    ltf_ok = ltf_ev is not None and (against is None or ltf_ev["i"] > against["i"])
    check("ltf", f"{bs['label']} structure confirms ({'bullish' if long_ else 'bearish'} BOS/CHoCH)", ltf_ok,
          f"last: {ltf_ev['type']} at {ltf_ev['level']:.6g}" if ltf_ev else "no recent break in this direction")

    # 3. Premium / discount, 4. OTE
    rng = sm["range"]
    if rng:
        in_zone = rng["zone"] == ("discount" if long_ else "premium")
        check("zone", f"Price in {'discount' if long_ else 'premium'} of the dealing range", in_zone,
              f"{rng['zone']} ({rng['pos'] * 100:.0f}% of range {rng['low']:.6g}–{rng['high']:.6g})")
        ote = rng["oteLong"] if long_ else rng["oteShort"]
        check("ote", "Price inside OTE zone (62–79% retracement)", ote[0] <= price <= ote[1], f"OTE {ote[0]:.6g}–{ote[1]:.6g}")
    else:
        check("zone", "Price in discount/premium", False, "no dealing range yet", available=False)
        check("ote", "Price inside OTE zone", False, "no dealing range yet", available=False)

    # 5. Point of interest: unmitigated order block or FVG in our direction at/near price
    pad = 0.5 * atr
    pois = [dict(z, kind="Order block") for z in sm["orderBlocks"] if z["dir"] == bias] + \
           [dict(g, kind="Fair value gap") for g in sm["fvgs"] if g["dir"] == bias]
    at_poi = [z for z in pois if z["lo"] - pad <= price <= z["hi"] + pad]
    poi = max(at_poi, key=lambda z: z["t"]) if at_poi else None
    check("poi", "Price at an unmitigated order block / FVG", poi is not None,
          f"{poi['kind']} {poi['lo']:.6g}–{poi['hi']:.6g}" if poi else f"{len(pois)} active zone(s), none at price")

    # 6. Liquidity sweep in our favour (stop hunt before the move)
    sweep = next((x for x in reversed(sm["sweeps"]) if x["dir"] == bias and x["i"] >= n - 15), None)
    # ICT key levels count as liquidity too: a raid of PDL / Asia low / PWL (longs) or PDH / Asia high / PWH (shorts)
    key_raid = None
    if kl:
        names = (("pdl", "PDL"), ("pwl", "PWL")) if long_ else (("pdh", "PDH"), ("pwh", "PWH"))
        pairs = [(kl[k], nm) for k, nm in names]
        if kl["asian"] and kl["asian"]["complete"]:
            pairs.append((kl["asian"]["low" if long_ else "high"], "Asia low" if long_ else "Asia high"))
        for lvl, nm in pairs:
            if lvl is not None and (hit := raided(c, lvl, "low" if long_ else "high")):
                key_raid = {**hit, "name": nm, "i": next(j for j in range(n - 1, -1, -1) if c[j]["t"] == hit["t"])}
                break
    if sweep is None and key_raid:
        sweep = {"i": key_raid["i"], "level": key_raid["level"], "dir": bias, "keyLevel": key_raid["name"]}
    check("sweep", f"{'Sell' if long_ else 'Buy'}-side liquidity swept recently", sweep is not None,
          (f"raided {sweep['keyLevel']} {sweep['level']:.6g}" if sweep.get("keyLevel") else f"swept {sweep['level']:.6g}")
          if sweep else "no recent sweep")

    # 7. RSI, 8. EMA
    rsi = bs["rsi"]
    if rsi is not None:
        ok = rsi < s.rsiHigh if long_ else rsi > s.rsiLow
        check("rsi", f"RSI not {'overbought' if long_ else 'oversold'}", ok, f"RSI {rsi:.1f}")
    else:
        check("rsi", "RSI", False, "not enough data", available=False)
    ef, es = base["ema"]
    if es[-1] is not None:
        check("ema", f"Price {'above' if long_ else 'below'} EMA {s.emaSlow}", (price - es[-1]) * d > 0, f"EMA {es[-1]:.6g}")
    else:
        check("ema", "EMA", False, "not enough data", available=False)

    # 9. Volume: displacement on the structure break
    rv = base["relVol"]
    if any(x is not None for x in rv):
        if ltf_ev:
            lo_i = max(0, ltf_ev["i"] - 5)
            peak = max((x for x in rv[lo_i : ltf_ev["i"] + 1] if x is not None), default=None)
            check("volume", "Break came with above-average volume (≥1.5×)", peak is not None and peak >= 1.5,
                  f"peak relative volume {peak:.2f}×" if peak else "no volume on the break")
        else:
            check("volume", "Break came with above-average volume", False, "no break to confirm")
    else:
        check("volume", "Volume confirmation", False, "no volume data (pick a volume element or import CSV with volume)", available=False)

    # 10. Order flow: book imbalance, or (exchange feeds) cumulative volume delta agreeing without divergence
    bk = book_check(book, flow, long_)
    check("book", bk["label"], bk["ok"], bk["detail"], available=bk["available"])
    plan["warnings"].extend(bk["warnings"])

    # 11. ICT kill zone
    kz = kill_zone(c[-1]["t"])
    plan["killZone"] = kz
    check("killzone", "Inside an ICT kill zone (high-liquidity session)", kz is not None, kz or "outside kill zones")

    # 12. Market regime: trade trends and clean ranges, not chop
    if reg["er"] is not None:
        check("regime", "Market is trending or cleanly ranging (not choppy)", reg["state"] != "choppy",
              f"{reg['state']} (efficiency {reg['er']:.2f}), volatility {reg['vol']}")
    else:
        check("regime", "Market regime", False, "not enough data", available=False)
    if reg["vol"] == "high":
        plan["warnings"].append("Volatility is in the top 20% of recent history. Expect wider swings and slippage; consider half size.")

    # 13. ICT daily reference: buy below the NY midnight open (discount of the day), sell above it
    mo = kl["midnightOpen"] if kl else None
    if mo is not None:
        check("levels", f"Price {'below' if long_ else 'above'} the NY midnight open", (mo - price) * d > 0,
              f"midnight open {mo:.6g}" + (f"; Asia {kl['asian']['low']:.6g}–{kl['asian']['high']:.6g}" if kl["asian"] else ""))
    else:
        check("levels", "NY midnight open reference", False, "intraday data needed", available=False)

    avail = sum(x["weight"] for x in checks if x["ok"] is not None)
    got = sum(x["weight"] for x in checks if x["ok"])
    score = round(100 * got / avail) if avail else 0

    # ---- levels ----
    stop_cands = []
    if poi:
        stop_cands.append(poi["lo"] if long_ else poi["hi"])
    if sweep:
        window = c[sweep["i"] : n]
        stop_cands.append(min(x["l"] for x in window) if long_ else max(x["h"] for x in window))
    raw = (min(stop_cands) if long_ else max(stop_cands)) if stop_cands else price - d * 1.2 * atr
    # Resting stops that hunters aim for: equal lows/highs, swing liquidity, previous day/week extremes, Asia range.
    pools = [(x, "equal lows" if long_ else "equal highs") for x in (sm["equalLows"] if long_ else sm["equalHighs"])]
    pools += [(x, "swing liquidity") for x in (sm["ssl"] if long_ else sm["bsl"])]
    if kl:
        for k, nm in ((("pdl", "PDL"), ("pwl", "PWL")) if long_ else (("pdh", "PDH"), ("pwh", "PWH"))):
            pools.append((kl[k], nm))
        if kl["asian"]:
            pools.append((kl["asian"]["low" if long_ else "high"], "Asia low" if long_ else "Asia high"))
    hp = hunt_proof_stop(price, raw, long_, atr, pools, float(g["stopBufferAtr"]), float(g.get("spread") or 0.0),
                         avoid=bool(g.get("avoidPools", True)))
    stop = hp["stop"]
    if (price - stop) * d < 0.3 * atr:  # too tight for noise
        stop = price - d * 0.5 * atr
    plan["stopPlan"] = {**hp, "stop": stop}
    if (price - stop) * d > 3 * atr:
        plan["warnings"].append("Stop is wider than 3× ATR, so position size will be small.")
    # Sanity: levels a human would never accept mean the history holds bad prices (e.g. a mis-read tick).
    levels_bad = stop <= 0 or (price - stop) * d > 10 * atr or (price - stop) * d > 0.25 * abs(price)

    liq = (sm["bsl"] + sm["equalHighs"] + ([rng["high"]] if rng else [])) if long_ else \
          (sm["ssl"] + sm["equalLows"] + ([rng["low"]] if rng else []))
    if kl:  # previous day / week extremes and the Asian range are the obvious draws on liquidity
        side = ("pdh", "pwh") if long_ else ("pdl", "pwl")
        liq = liq + [kl[k] for k in side if kl[k] is not None]
        if kl["asian"]:
            liq.append(kl["asian"]["high" if long_ else "low"])
    tps = sorted({x for x in liq if (x - price) * d > 0.2 * atr}, key=lambda x: (x - price) * d)
    risk = (price - stop) * d
    tp1 = tps[0] if tps else price + d * 2 * risk
    tp2 = tps[1] if len(tps) > 1 else price + d * 3 * risk
    if (tp2 - tp1) * d <= 0:
        tp2 = tp1 + d * risk
    rr1, rr2 = (tp1 - price) * d / risk, (tp2 - price) * d / risk
    # Round-trip costs in R: a tight stop makes the same spread/fee a much bigger share of the risk.
    cost_r = 2 * ((fee_pct or 0.0) + slip_pct) / 100 * abs(price) / risk if fee_pct is not None else 0.0
    target, rr = (tp1, rr1) if rr1 - cost_r >= min_rr else (tp2, rr2)
    if fee_pct is not None:
        plan["costs"] = {"feePct": fee_pct, "slipPct": slip_pct, "costR": cost_r, "netRR": rr - cost_r}
        if cost_r >= 0.2:
            plan["warnings"].append(f"Fees and spread cost {cost_r:.2f}R on this stop. A wider-timeframe stop or a cheaper "
                                    "instrument keeps more of the edge.")

    limit = None
    if poi:
        limit = (poi["lo"] + poi["hi"]) / 2
    elif rng:
        o = rng["oteLong"] if long_ else rng["oteShort"]
        limit = (o[0] + o[1]) / 2
    if limit is not None and (price - limit) * d <= 0:
        limit = None  # a "limit" entry must be better than market

    plan.update(direction=direction, score=score, checks=checks, entry=price, limitEntry=limit, stop=stop,
                tp1=tp1, tp2=tp2, rr1=rr1, rr2=rr2, target=target, rr=rr)

    # ---- manipulation & market-quality guards ----
    guard_gates = market_guards(plan, c, base_sec, g, risk, atr)

    # ---- gates & verdict ----
    gates = list(guard_gates)
    if levels_bad:
        gates.append(f"levels look wrong (stop {stop:.6g} is {(price - stop) * d / atr:.0f}x ATR from price): the price "
                     "history probably holds bad readings; clear the history or re-pick the price element")
    if not htf:
        nxt = next((tf for tf in tfs[1:]), None)
        need = (MIN_TF_CANDLES * nxt // base_sec - len(candles)) if nxt else None
        gates.append("no higher-timeframe confirmation yet" + (f": about {need} more {bs['label']} candles needed, or load "
                                                               "history on the dashboard" if need and need > 0 else ""))
    if htf and htf["bias"] != bias:
        gates.append("higher timeframe disagrees")
    if not (poi or sweep or (rng and next(x for x in checks if x["key"] == "ote")["ok"])):
        gates.append("no point of interest, sweep or OTE entry")
    if rr - cost_r < min_rr:
        gates.append(f"reward/risk {rr - cost_r:.2f} after costs is below your minimum {min_rr:g}" if cost_r
                     else f"reward/risk {rr:.2f} below your minimum {min_rr:g}")
    if not ltf_ok and against is not None:
        gates.append(f"latest {bs['label']} structure break is against the bias")
    if reg["state"] == "choppy":
        gates.append("market is choppy (no directional efficiency)")
    plan["blockers"] = gates
    plan["management"] = [
        f"Entry: market {price:.6g}" + (f", or a better fill with a limit at {limit:.6g} (inside the POI)" if limit is not None else ""),
        f"Hard stop {stop:.6g}: beyond the structure that invalidates the idea ({hp['structure']:.6g}) plus a "
        f"{hp['buffer']:.6g} buffer" + (f", pushed past {', '.join(hp['avoided'])} so it isn't parked where stops are hunted"
                                        if hp["avoided"] else "") + ". Never widen it.",
        f"Take 50% at TP1 {tp1:.6g} ({rr1:.1f}R) and move the stop to breakeven.",
        f"Trail the rest behind each new {bs['label']} swing {'low' if long_ else 'high'}; final target TP2 {tp2:.6g} ({rr2:.1f}R).",
        f"Time stop: if price hasn't moved toward TP1 within ~20 {bs['label']} candles, the idea is stale, so exit.",
        "If an opposite CHoCH prints on the base timeframe before TP1, exit early. The premise has changed.",
    ]
    side = "LONG" if long_ else "SHORT"
    if gates:
        plan.update(verdict="NO TRADE", headline=f"{side} bias, but no trade: " + "; ".join(gates) + ".")
    elif score >= TAKE_SCORE:
        plan.update(verdict="TAKE", headline=f"{side} setup with high confluence ({score}/100).")
    elif score >= CONSIDER_SCORE:
        plan.update(verdict="CONSIDER", headline=f"{side} setup with moderate confluence ({score}/100). Wait for a lower-timeframe confirmation.")
    else:
        plan.update(verdict="NO TRADE", headline=f"{side} bias but confluence is low ({score}/100). Wait.")
    return plan


def _flow_summary(flow: Optional[dict]) -> Optional[dict]:
    if not flow:
        return None
    return {k: flow.get(k) for k in ("source", "symbol", "book", "cvd", "funding", "openInterest", "error", "t")}


def _flow_warnings(flow: Optional[dict], long_: bool) -> list[str]:
    out = []
    if not flow:
        return out
    f = (flow.get("funding") or {}).get("rate")
    if f is not None and abs(f) >= 0.0005:
        crowd = "longs" if f > 0 else "shorts"
        against = (f > 0) == long_
        out.append(f"Funding {f * 100:+.3f}% per 8h: {crowd} are crowded"
                   + (" and you'd be joining them. Squeezes start from here; size down." if against else
                      ". You're on the other side, which can pay if they unwind."))
    cvd = flow.get("cvd") or {}
    div = cvd.get("divergence")
    if div and ((div == "bearish") == long_):
        out.append(f"CVD {div} divergence: price made a new {'high' if div == 'bearish' else 'low'} without "
                   f"{'buyers' if div == 'bearish' else 'sellers'} following through (absorption).")
    oi = flow.get("openInterest") or {}
    if oi.get("changePct") is not None and oi["changePct"] <= -5:
        out.append(f"Open interest fell {oi['changePct']:.1f}% recently: the move is positions closing, not new conviction.")
    return out


def _overlay(sm: dict) -> dict:
    """Chart-friendly subset of the SMC result (timestamps, not indices)."""
    strip = lambda z: {k: v for k, v in z.items() if k not in ("i", "formedI")}
    return {
        "trend": sm["trend"],
        "events": [strip(e) for e in sm["events"]],
        "orderBlocks": [strip(z) for z in sm["orderBlocks"]],
        "fvgs": [strip(g) for g in sm["fvgs"]],
        "sweeps": [strip(x) for x in sm["sweeps"]],
        "bsl": sm["bsl"], "ssl": sm["ssl"], "equalHighs": sm["equalHighs"], "equalLows": sm["equalLows"],
        "range": sm["range"],
        "breakers": [strip(z) for z in sm.get("breakers", [])], "ifvgs": [strip(z) for z in sm.get("ifvgs", [])],
        "bprs": [strip(z) for z in sm.get("bprs", [])], "unicorns": [strip(z) for z in sm.get("unicorns", [])],
    }


def evaluate_outcome(direction: str, entry_t: int, stop: float, target: float, entry: float,
                     later: list[dict], max_candles: int = 200) -> Optional[dict]:
    """Walk forward from the entry candle. Stop is checked before target inside one candle (conservative)."""
    d = 1 if direction == "LONG" else -1
    risk = abs(entry - stop)
    seen = 0
    for k in later:
        if k["t"] <= entry_t:
            continue
        seen += 1
        hit_stop = k["l"] <= stop if d > 0 else k["h"] >= stop
        hit_tp = k["h"] >= target if d > 0 else k["l"] <= target
        if hit_stop:
            return {"status": "loss", "closedT": k["t"], "exit": stop, "r": -1.0}
        if hit_tp:
            return {"status": "win", "closedT": k["t"], "exit": target, "r": abs(target - entry) / risk if risk else 0}
        if seen >= max_candles:
            r = (k["c"] - entry) * d / risk if risk else 0
            return {"status": "expired", "closedT": k["t"], "exit": k["c"], "r": r}
    return None


def evaluate_with_partial(direction: str, entry_t: int, stop: float, tp1: Optional[float], target: float,
                          entry: float, later: list[dict], max_candles: int = 200) -> Optional[dict]:
    """Grade a setup the way the panel's lock follows it: when TP1 is a partial (the target lies beyond it) and trades
    before the stop, half is banked there and the rest runs with the stop at breakeven. Without that, a trade that
    reached TP1 and then reversed would count as a full -1R loss. r is in units of the original risk."""
    res = evaluate_outcome(direction, entry_t, stop, target, entry, later, max_candles)
    d = 1 if direction == "LONG" else -1
    risk = abs(entry - stop)
    if tp1 is None or not risk or (target - tp1) * d <= 0:
        return res
    hit, seen = None, 0
    for k in later:
        if k["t"] <= entry_t:
            continue
        seen += 1
        if seen > max_candles or ((k["l"] <= stop) if d > 0 else (k["h"] >= stop)):
            break
        if (k["h"] >= tp1) if d > 0 else (k["l"] <= tp1):
            hit = k
            break
    if hit is None:
        return res
    rest = evaluate_outcome(direction, hit["t"], entry, target, entry, later, max(1, max_candles - seen))
    if rest is None:
        return None
    r = 0.5 * (tp1 - entry) * d / risk + 0.5 * (rest["exit"] - entry) * d / risk
    return {"status": "win" if r > 0 else "loss", "closedT": rest["closedT"],
            "exit": rest["exit"], "r": r, "tp1Hit": True}


def evaluate_managed(direction: str, entry_t: int, stop: float, tp1: float, tp2: float, entry: float,
                     later: list[dict], time_stop: int = 20, max_candles: int = 200) -> Optional[dict]:
    """Grade a trade the way the plan says to manage it: half off at TP1 and the stop to breakeven, the rest to TP2;
    a time stop if price hasn't gone half-way to TP1 within `time_stop` candles. Inside one candle the stop is
    checked first, and the breakeven stop only applies from the candle after TP1 (we can't see intrabar order)."""
    d = 1 if direction == "LONG" else -1
    risk = abs(entry - stop)
    if not risk:
        return None
    r1, r2 = (tp1 - entry) * d / risk, (tp2 - entry) * d / risk
    half_way = entry + d * 0.5 * abs(tp1 - entry)
    seen, banked, sl, reached_half = 0, None, stop, False
    for k in later:
        if k["t"] <= entry_t:
            continue
        seen += 1
        hit_stop = k["l"] <= sl if d > 0 else k["h"] >= sl
        if banked is None:
            if hit_stop:
                return {"status": "loss", "closedT": k["t"], "exit": stop, "r": -1.0}
            reached_half = reached_half or (k["h"] >= half_way if d > 0 else k["l"] <= half_way)
            if (k["h"] >= tp1 if d > 0 else k["l"] <= tp1):
                banked, sl = 0.5 * r1, entry
                if (k["h"] >= tp2 if d > 0 else k["l"] <= tp2):
                    return {"status": "win", "closedT": k["t"], "exit": tp2, "r": banked + 0.5 * r2}
                continue
            if seen >= time_stop and not reached_half:
                r = (k["c"] - entry) * d / risk
                return {"status": "expired", "closedT": k["t"], "exit": k["c"], "r": r}
        else:
            if hit_stop:
                return {"status": "win", "closedT": k["t"], "exit": entry, "r": banked}
            if (k["h"] >= tp2 if d > 0 else k["l"] <= tp2):
                return {"status": "win", "closedT": k["t"], "exit": tp2, "r": banked + 0.5 * r2}
        if seen >= max_candles:
            rest = (k["c"] - entry) * d / risk
            return {"status": "expired", "closedT": k["t"], "exit": k["c"],
                    "r": (banked + 0.5 * rest) if banked is not None else rest}
    return None


def replay(candles: list[dict], base_sec: int, s, min_rr: float, window: int = 2000, evals: int = 300,
           step: int = 1, min_verdict: str = "CONSIDER", weights: Optional[dict] = None) -> dict:
    """Backtest the plan engine: rebuild the plan at each step using only past data, one position at a time."""
    allowed = {"TAKE"} if min_verdict == "TAKE" else {"TAKE", "CONSIDER"}
    n = len(candles)
    start = max(60, n - evals)
    trades = []
    i = start
    while i < n:
        hist = candles[max(0, i + 1 - window) : i + 1]
        p = build_plan(hist, base_sec, s, min_rr, weights=weights)
        if p["verdict"] in allowed:
            res = evaluate_outcome(p["direction"], hist[-1]["t"], p["stop"], p["target"], p["entry"], candles[i + 1 :])
            tr = {"t": hist[-1]["t"], "direction": p["direction"], "score": p["score"], "verdict": p["verdict"],
                  "entry": p["entry"], "stop": p["stop"], "target": p["target"], "rr": p["rr"]}
            if res is None:
                tr["status"] = "open"
                trades.append(tr)
                break
            tr.update(res)
            trades.append(tr)
            # skip to the candle where this trade closed
            while i < n and candles[i]["t"] < res["closedT"]:
                i += 1
        i += step
    return {"trades": trades, "stats": journal_stats(trades), "evaluatedCandles": n - start}


def journal_stats(rows: list[dict]) -> dict:
    closed = [r for r in rows if r.get("status") in ("win", "loss", "expired")]
    wins = [r for r in closed if r["r"] > 0]
    total_r = sum(r["r"] for r in closed)
    bands = {}
    for lo, hi in ((55, 70), (70, 85), (85, 101)):
        b = [r for r in closed if lo <= (r.get("score") or 0) < hi]
        if b:
            bands[f"{lo}-{min(hi, 100)}"] = {"trades": len(b), "winRatePct": 100 * sum(1 for r in b if r["r"] > 0) / len(b),
                                             "avgR": sum(r["r"] for r in b) / len(b)}
    # max drawdown in R
    eq = peak = mdd = 0.0
    for r in closed:
        eq += r["r"]
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    return {
        "trades": len(closed),
        "open": sum(1 for r in rows if r.get("status") == "open"),
        "winRatePct": 100 * len(wins) / len(closed) if closed else None,
        "avgR": total_r / len(closed) if closed else None,
        "totalR": total_r,
        "maxDrawdownR": mdd,
        "byScore": bands,
    }


def book_check(book: Optional[dict], flow: Optional[dict], long_: bool) -> dict:
    """Order-flow confluence for one side: book imbalance (proven walls only, when spoof tracking has them) or CVD."""
    d = 1 if long_ else -1
    if book is None and flow and flow.get("book"):
        book = flow["book"]
    out = {"label": "Order book confirmation", "ok": None, "detail": "no recent order book snapshot",
           "available": False, "warnings": list(_flow_warnings(flow, long_))}
    cvd = (flow or {}).get("cvd")
    spoof = (book or {}).get("spoof") or {}
    pulled_for = spoof.get("pulledBid" if long_ else "pulledAsk", 0)
    if book and book.get("imbalance") is not None:
        real = book.get("imbalanceReal")
        imb = real if real is not None else book["imbalance"]
        ok = imb * d >= 0.15
        detail = (f"imbalance {imb * 100:+.0f}%" + (" (proven walls only)" if real is not None else "")
                  + f" over {book.get('levels')} levels")
        if cvd and cvd.get("slope") is not None:
            cvd_ok = cvd["slope"] * d > 0 and cvd.get("divergence") != ("bearish" if long_ else "bullish")
            ok = ok or cvd_ok
            detail += f"; CVD {'rising' if cvd['slope'] > 0 else 'falling'}"
        if pulled_for >= 2:  # the support you'd be leaning on keeps disappearing
            ok = False
            detail += f"; {pulled_for} {'bid' if long_ else 'ask'} walls pulled in {spoof['windowS'] // 60} min"
        out.update(label=f"Order flow leans {'bid' if long_ else 'ask'} (book imbalance ≥ 15% or CVD agrees)",
                   ok=ok, detail=detail, available=True)
    elif cvd and cvd.get("slope") is not None:
        out.update(label="Cumulative volume delta agrees", ok=cvd["slope"] * d > 0, available=True,
                   detail=f"CVD {'rising' if cvd['slope'] > 0 else 'falling'} over {cvd.get('bars')} bars")
    if pulled_for >= 2:
        out["warnings"].append(f"Spoofing: {pulled_for} large {'bid' if long_ else 'ask'} orders near price were pulled "
                               f"before being traded in the last {spoof['windowS'] // 60} min. Book support on your "
                               "side is not real; don't lean on it.")
    return out


def market_guards(plan: dict, c: list[dict], base_sec: int, g: dict, risk: float, atr: float) -> list[str]:
    """Manipulation & market-quality guards: fills plan["guards"], appends warnings, returns hard gates."""
    kind = g.get("kind") or "other"
    an = anomalies(c, base_sec, g.get("newsTimes"))
    lq = liquidity(c, base_sec, g.get("minTurnover"))
    gr = gap_risk(c, base_sec) if kind != "crypto" else None
    circ = circuit(c) if kind == "india_stock" else None
    plan["guards"] = {"kind": kind, "spike": an["spike"], "wick": an["wick"], "liquidity": lq, "gaps": gr, "circuit": circ}
    sp = an["spike"]
    if sp and sp["news"]:
        plan["warnings"].append(f"Volume burst {sp['barsAgo']} bar(s) ago lines up with a scheduled release. "
                                "Fine to trade the follow-through, not the spike itself.")
    if an["wick"]:
        w = an["wick"]
        plan["warnings"].append(f"Abnormal wick: a {w['side']} wick of {w['wickAtr']:.1f}x ATR {w['barsAgo']} bar(s) ago "
                                "(stop run or a thin book being pushed). Expect it to be revisited; don't chase.")
    if gr and risk > 0 and gr["p90"] > risk:
        plan["warnings"].append(f"Session gaps: 1 in 10 session opens jumped {gr['p90']:.6g} ({gr['p90Pct']:.2f}%), "
                                f"{gr['p90'] / risk:.1f}x this stop distance. A stop can't protect you through a gap: "
                                "close before the session ends or size for the gap.")
    if circ and circ["near"] and not circ["at"]:
        plan["warnings"].append(f"Near a circuit limit: {circ['movePct']:+.1f}% from the previous close, "
                                f"{circ['toBandPct']:.1f}% from the {circ['band']:g}% band. If it locks you can't exit.")
    gates = []
    if sp and not sp["news"] and g.get("spikeGuard", True) and sp["barsAgo"] < SPIKE_LOOKBACK:
        gates.append(f"abnormal {'up' if sp['up'] else 'down'} spike {sp['barsAgo']} bar(s) ago (volume z {sp['z']:.1f}, "
                     f"range {sp['rangeAtr']:.1f}x ATR) with no scheduled news: possible pump, liquidation cascade or "
                     "manipulation; let it settle")
    feed_flat = kind == "fx" and lq.get("flatShare") is not None and lq["flatShare"] >= 0.9
    if feed_flat:
        plan["warnings"].append("This feed gives one price per candle (no high/low range), common for free 1m FX data. "
                                "Sweeps and wicks are invisible on it; a broker feed (MT5 / OANDA) is more precise.")
    if lq["thin"] and kind != "fx":   # major FX is never thin; flat candles there are the feed, not the market
        gates.append(f"thin market: {lq['flatShare'] * 100:.0f}% of recent candles had no price change" if lq["turnover"] is None
                     or lq["turnover"] >= (lq["minTurnover"] or 0) else
                     f"thin market: about {lq['turnover']:,.0f} traded per day, below your minimum {lq['minTurnover']:,.0f}; "
                     "thin books are easy to push around")
    if circ and circ["at"]:
        gates.append(f"at the {circ['band']:g}% circuit limit ({circ['movePct']:+.1f}%): the stock can lock and exits may be impossible")
    return gates
