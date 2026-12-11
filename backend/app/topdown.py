"""Top-down SMC / ICT engine: 4h bias -> 15m levels -> 5m confirmation -> 1m entry.

Each timeframe has one job:

  1. BIAS (4h):          which side to trade. Structure + EMA trend on closed 4h candles. Neutral = no trade.
  2. LEVELS (15m):       where to trade. Price must tap a 15m order block / FVG in the bias direction, or sweep 15m
                         sell-side (longs) / buy-side (shorts) liquidity or a key level (PDL/PDH, Asia range, PWL/PWH).
  3. CONFIRMATION (5m):  a 5m CHoCH / BOS in the bias direction AFTER that tap or sweep: the level held.
  4. ENTRY (1m):         after the 5m break, price pulls back (into the 5m FVG / OB of the confirmation leg, or a 1m
                         counter-move) and a 1m break in the bias direction ends the pullback. That 1m break is the
                         trigger; the 1m pullback low (longs) / high (shorts) is where the entry premise dies.

While a stage is incomplete the verdict is WAIT and nobody is in a trade, so waiting on the 5m costs nothing. Once a
trade is on, the exits run on 1m (see early_exit): a 1m close through the entry low/high, a 1m displacement candle
against the position, or an opposite 5m CHoCH all mean "get out now", well before a slow stop or target.

All timeframes use CLOSED candles only, so a forming candle can't flip the read. Levels come out in the same plan
shape as plan.build_plan, so the journal, forward test, stability lock and UI work with either engine.
"""
from __future__ import annotations

from typing import Optional

from . import intraday as intra
from .guard import GUARD_DEFAULTS, hunt_proof_stop
from .levels import key_levels, raided
from .mtf import MIN_TF_CANDLES, analyze_tf, tf_label
from .plan import (BASE_WINDOW, CONSIDER_SCORE, TAKE_SCORE, W, _flow_summary, _overlay, book_check, closed_resample,
                   market_guards, regime)
from .patterns import detect as detect_patterns
from .smc import kill_zone, silver_bullet

# Weights of the ICT checks the top-down engine adds on top of plan.W (the adaptive layer tunes them like the rest).
ICT_W = {"entry": 10, "pattern": 10, "poiq": 5, "displacement": 8, "inducement": 5, "po3": 5, "smt": 8}

ROLE_DEFAULTS = {"bias": 14400, "levels": 900, "confirm": 300, "entry": 60}
ROLE_NAMES = {"bias": "Bias", "levels": "Levels", "confirm": "Confirmation", "entry": "Entry"}
BARS = {"bias": 300, "levels": 500, "confirm": 600, "entry": 600}
TAP_WINDOW = 16        # levels-TF candles: a tap / sweep older than this (4h on 15m) is no longer "the" setup
CONFIRM_WINDOW = 24    # confirm-TF candles allowed between the tap and the confirming break (2h on 5m)
ENTRY_WINDOW = 30      # entry-TF candles: a 1m trigger older than this is a missed entry
DISPLACE_ATR = 2.5     # an entry-TF candle this many ATRs long, closing against you, is a crash candle
LIMIT_FILL = 30        # entry-TF candles a limit order in the 5m FVG/OB waits to be filled (30 min on 1m)
MAX_AGE_CONFIRM = 20   # an open setup expires after this many confirm-TF candles without stop or target


def role_tfs(base_sec: int, roles: Optional[dict] = None) -> dict:
    """Role timeframes, each a whole multiple of the base candle and never below it, and non-decreasing upward."""
    r = {**ROLE_DEFAULTS, **{k: int(v) for k, v in (roles or {}).items() if v}}
    out, floor = {}, base_sec
    for k in ("entry", "confirm", "levels", "bias"):
        tf = max(r[k], floor)
        tf = -(-tf // base_sec) * base_sec
        out[k] = floor = tf
    return out


def _series(candles: list[dict], base_sec: int, tf: int, bars: int, anchor: int = 0) -> list[dict]:
    if tf <= base_sec:
        return candles[-bars:]
    need = (bars + 2) * (tf // base_sec)
    return closed_resample(candles[-need:], base_sec, tf, anchor)[-bars:]


def _last_atr(a: dict, price: float) -> float:
    return next((x for x in reversed(a["atr"]) if x), None) or abs(price) * 0.001


def closes_bucket(t: int, candle_sec: int, bucket_sec: int) -> bool:
    """True if the candle starting at t (candle_sec long) is the last one of its bucket_sec candle: its close is the
    bucket's close."""
    if bucket_sec <= candle_sec:
        return True
    end = (t // (bucket_sec * 1000) + 1) * bucket_sec * 1000
    return t + candle_sec * 1000 >= end


def closed_beyond(direction: str, level: float, candles: list[dict], candle_sec: int, bucket_sec: int,
                  now_ms: Optional[int] = None) -> Optional[dict]:
    """First closed bucket_sec candle (built from candle_sec candles) that closes beyond `level` against the
    direction, or None."""
    d = 1 if direction == "LONG" else -1
    for c in candles:
        if now_ms is not None and c["t"] + candle_sec * 1000 > now_ms:
            break
        if closes_bucket(c["t"], candle_sec, bucket_sec) and (c["c"] - level) * d < 0:
            return c
    return None


def early_exit(direction: str, rules: Optional[dict], path: list[dict]) -> Optional[dict]:
    """1m exit rules for an open position, checked on closed entry-TF candles after entry (oldest first).
    rules: {"invalidation": price, "atrEntry": float, "entrySec": int} and optionally {"closeLevel", "closeSec"}: exit
    when a closeSec candle closes beyond closeLevel (wicks through it don't count). Returns {t, exit, reason} or None.
    Opposite 5m CHoCHs are handled by the stability lock, which sees the live 5m structure."""
    if not rules:
        return None
    d = 1 if direction == "LONG" else -1
    inv, atr = rules.get("invalidation"), rules.get("atrEntry")
    cl, csec, esec = rules.get("closeLevel"), int(rules.get("closeSec") or 0), int(rules.get("entrySec") or 60)
    for c in path:
        if inv is not None and (c["c"] - inv) * d < 0:
            return {"t": c["t"], "exit": c["c"], "reason": f"a {tf_label(rules.get('entrySec') or 60)} candle closed "
                                                            f"{'below' if d > 0 else 'above'} the entry low/high {inv:.6g}"}
        if cl is not None and csec and closes_bucket(c["t"], esec, csec) and (c["c"] - cl) * d < 0:
            return {"t": c["t"], "exit": c["c"], "reason": f"a {tf_label(csec)} candle closed "
                                                            f"{'below' if d > 0 else 'above'} the 15m extreme {cl:.6g} "
                                                            "(a close, not a wick: the level really broke)"}
        xb = rules.get("exitBy")
        if xb and c["t"] + esec * 1000 >= xb:
            return {"t": c["t"], "exit": c["c"], "time": True,
                    "reason": f"intraday exit at {intra.hhmm(intra.ist_min(xb))} IST: nothing is held overnight"}
        rng = c["h"] - c["l"]
        if atr and rng >= DISPLACE_ATR * atr and (c["c"] - c["o"]) * d < 0 and abs(c["c"] - c["o"]) >= 0.6 * rng:
            return {"t": c["t"], "exit": c["c"], "reason": f"a {rng / atr:.1f}x ATR displacement candle against the "
                                                            "position (crash / squeeze)"}
    return None


def build_topdown(candles: list[dict], base_sec: int, s, min_rr: float = 2.0, book: Optional[dict] = None,
                  flow: Optional[dict] = None, weights: Optional[dict] = None, fee_pct: Optional[float] = None,
                  slip_pct: float = 0.0, guard: Optional[dict] = None, roles: Optional[dict] = None,
                  now_ms: Optional[int] = None, smt: Optional[dict] = None, session_anchor_ms: int = 0,
                  intraday: Optional[dict] = None) -> dict:
    """Same arguments and plan shape as plan.build_plan, plus role timeframes. now_ms drops a forming base candle.
    smt: {"label", "candles", "baseSec"} of a correlated market (ETH for BTC, silver for gold...) for SMT divergence.
    session_anchor_ms: a session open (e.g. NSE 9:15 IST) that higher-timeframe candles start from; 0 = UTC grid.
    intraday: {"cfg": intraday.config(acc), "index": {"label", "candles"} or None} for Indian markets on the Trading
    tab: entry window, 15:15 exit, targets reachable today, intraday context checks (see intraday.py)."""
    ax = int(session_anchor_ms or 0)
    wt = {**W, **ICT_W, **intra.W, **(weights or {})}
    g = {**GUARD_DEFAULTS, **(guard or {})}
    if book is None and flow and flow.get("book"):
        book = flow["book"]
    if now_ms is not None and candles and candles[-1]["t"] + base_sec * 1000 > now_ms:
        candles = candles[:-1]  # forming candle: the plan only changes when a candle closes
    tfs = role_tfs(base_sec, roles)
    plan = {
        "engine": "topdown", "verdict": "WAIT", "direction": None, "score": 0, "headline": "", "checks": [],
        "warnings": [], "entry": None, "limitEntry": None, "stop": None, "tp1": None, "tp2": None, "target": None,
        "rr1": None, "rr2": None, "rr": None, "mtf": [], "killZone": None, "regime": None, "blockers": [],
        "management": [], "smc": None, "t": candles[-1]["t"] if candles else None, "keyLevels": [], "ict": None,
        "flow": _flow_summary(flow), "costs": None, "stopPlan": None, "guards": None, "roles": [], "stage": "data", "stopVariants": None,
        "roleTfs": tfs, "planSec": tfs["entry"], "exitRules": None, "patterns": [], "poi": None,
    }
    if not candles:
        plan["headline"] = "No candles yet."
        return plan
    idy = None
    if intraday:
        t_now = now_ms if now_ms is not None else candles[-1]["t"] + base_sec * 1000
        cfg = {**intra.DEFAULTS, **(intraday.get("cfg") or {})}
        idy = {"cfg": cfg, "now": t_now, "open": intra.in_window(t_now, cfg),
               "exitBy": intra.exit_by_ms(t_now, cfg["exitMin"]),
               "ctx": intra.context(candles, t_now, intraday.get("index"))}
        plan["intraday"] = {"window": f"{intra.hhmm(cfg['fromMin'])}-{intra.hhmm(cfg['toMin'])}",
                            "exitAt": intra.hhmm(cfg["exitMin"]), "open": idy["open"], "exitBy": idy["exitBy"]}
        if not idy["open"]:
            plan["warnings"].append(f"Intraday: new entries only {plan['intraday']['window']} IST on market days; "
                                    f"everything is closed by {plan['intraday']['exitAt']}.")
    A = {k: analyze_tf(_series(candles, base_sec, tf, BARS[k], ax), tf, s) for k, tf in tfs.items()}
    bias_key = "bias"
    if not A["bias"]["summary"]["enough"]:  # not enough 4h history: fall back to 1h, say so
        alt = max(tfs["levels"], 3600)
        if alt < tfs["bias"]:
            a1 = analyze_tf(_series(candles, base_sec, alt, BARS["bias"], ax), alt, s)
            if a1["summary"]["enough"]:
                plan["warnings"].append(f"Only {A['bias']['summary']['candles']} closed {tf_label(tfs['bias'])} candles: "
                                        f"bias is read from {tf_label(alt)} until there are {MIN_TF_CANDLES}. Load more "
                                        f"history for a proper {tf_label(tfs['bias'])} bias.")
                A["bias"] = a1
    S = {k: a["summary"] for k, a in A.items()}
    plan["mtf"] = [S[k] for k in ("entry", "confirm", "levels", "bias")]
    E, C, L, B = A["entry"], A["confirm"], A["levels"], A["bias"]
    ec, cc, lc = (_series(candles, base_sec, tfs[k], BARS[k], ax) for k in ("entry", "confirm", "levels"))
    plan["smc"] = _overlay(L["smc"])
    plan["confirmEvents"] = [{k: e[k] for k in ("t", "type", "dir", "level")} for e in C["smc"]["events"][-8:]]
    plan["t"] = ec[-1]["t"] if ec else plan["t"]
    kl = key_levels(candles[-BASE_WINDOW:], base_sec)
    if kl:
        plan["keyLevels"] = kl["levels"]
        plan["ict"] = {k: kl[k] for k in ("asian", "midnightOpen", "dailyOpen", "londonOpen", "pdh", "pdl", "pwh", "pwl",
                                       "london", "ndog", "nwog")}
    roles_out = plan["roles"]

    def role(k, status, detail):
        roles_out.append({"role": k, "name": ROLE_NAMES[k], "tf": S[k]["tf"], "label": S[k]["label"],
                          "status": status, "detail": detail})

    missing = [k for k in ("levels", "confirm", "entry") if not S[k]["enough"]]
    if missing or not S["bias"]["enough"]:
        need = ", ".join(f"{S[k]['label']} {S[k]['candles']}/{MIN_TF_CANDLES}" for k in ("bias", *missing)
                         if not S[k]["enough"])
        plan["headline"] = f"Not enough history yet: {need} closed candles."
        return plan

    # ---------------------------------------------------------------- 1. bias
    bias = S["bias"]["bias"]
    if bias == "neutral":
        role("bias", "fail", "no clear structure: stay flat")
        plan.update(verdict="NO TRADE", stage="bias", headline=f"No clear direction on {S['bias']['label']}. Stay flat.")
        return plan
    long_ = bias == "bull"
    d = 1 if long_ else -1
    side = "LONG" if long_ else "SHORT"
    price = ec[-1]["c"]
    role("bias", "ok", f"{bias} ({S['bias']['strength']}), last {S['bias']['lastEvent'] or '–'}; trade {side}s only")

    checks: list[dict] = []

    def check(key, label, ok, detail, available=True):
        checks.append({"key": key, "label": label, "ok": bool(ok) if available else None, "weight": wt.get(key, 5),
                       "detail": detail})

    check("htf", f"{S['bias']['label']} bias is strong (structure and EMAs agree)", S["bias"]["strength"] == "strong",
          f"{S['bias']['label']} {bias} ({S['bias']['strength']})")
    brng = B["smc"]["range"]
    if brng:
        check("zone", f"Price in the {'discount' if long_ else 'premium'} of the {S['bias']['label']} range",
              brng["zone"] == ("discount" if long_ else "premium"),
              f"{brng['zone']} ({brng['pos'] * 100:.0f}% of {brng['low']:.6g}–{brng['high']:.6g})")
    else:
        check("zone", "Price in discount/premium", False, "no dealing range yet", available=False)

    # ---------------------------------------------------------------- chart patterns (15m and 1h, closed candles)
    pats = []
    for ptf in sorted({tfs["levels"], max(tfs["levels"], 3600)}):
        pats += detect_patterns(_series(candles, base_sec, ptf, 220, ax), tf_label(ptf))["patterns"]
    plan["patterns"] = pats
    fresh = [x for x in pats if x["status"] == "confirmed" and x["dir"] and x["barsAgo"] <= 12]
    with_us = [x for x in fresh if x["dir"] == bias]
    against_us = [x for x in fresh if x["dir"] != bias]
    check("pattern", f"A confirmed chart pattern agrees ({'bullish' if long_ else 'bearish'})", bool(with_us) and not against_us,
          "; ".join(f"{x['name']} {x['tf']} ({x['status']})" for x in pats[:4]) or "no clear chart pattern",
          available=bool(fresh))

    # ---------------------------------------------------------------- 2. levels (15m)
    lsm, ln = L["smc"], len(lc)
    latr = _last_atr(L, price)
    pad = 0.25 * latr
    tap_from = lc[max(0, ln - TAP_WINDOW)]["t"]
    pois = [dict(z, kind="order block") for z in lsm["orderBlocks"] if z["dir"] == bias] + \
           [dict(z, kind="FVG") for z in lsm["fvgs"] if z["dir"] == bias] + \
           [dict(z, kind="breaker") for z in lsm["breakers"] if z["dir"] == bias] + \
           [dict(z, kind="inverse FVG") for z in lsm["ifvgs"] if z["dir"] == bias] + \
           [dict(z, kind="BPR") for z in lsm["bprs"] if z["dir"] == bias] + \
           [dict(z, kind="unicorn") for z in lsm["unicorns"] if z["dir"] == bias]
    taps = []
    for z in pois:
        for c in lc[-TAP_WINDOW:]:
            if c["t"] > z["t"] and (c["l"] <= z["hi"] + pad if long_ else c["h"] >= z["lo"] - pad):
                taps.append({**z, "tapT": c["t"]})
                break
    # Most recent tap; on a tie prefer the higher-grade zone (unicorn > BPR > breaker > OB > IFVG > FVG).
    grade = {"unicorn": 5, "BPR": 4, "breaker": 3, "order block": 2, "inverse FVG": 1, "FVG": 0}
    tap = max(taps, key=lambda z: (z["tapT"], grade[z["kind"]])) if taps else None
    sweep = next((x for x in reversed(lsm["sweeps"]) if x["dir"] == bias and x["t"] >= tap_from), None)
    if sweep is None and kl:
        names = (("pdl", "PDL"), ("pwl", "PWL")) if long_ else (("pdh", "PDH"), ("pwh", "PWH"))
        pairs = [(kl[k], nm) for k, nm in names]
        if kl["asian"] and kl["asian"]["complete"]:
            pairs.append((kl["asian"]["low" if long_ else "high"], "Asia low" if long_ else "Asia high"))
        for lvl, nm in pairs:
            if lvl is not None and (hit := raided(lc, lvl, "low" if long_ else "high", lookback=TAP_WINDOW)):
                sweep = {"t": hit["t"], "level": lvl, "dir": bias, "keyLevel": nm}
                break
    check("poi", f"Price tapped a {S['levels']['label']} POI (OB / FVG / breaker / IFVG / BPR)", tap is not None,
          f"{tap['kind']} {tap['lo']:.6g}–{tap['hi']:.6g}" if tap else f"{len(pois)} {bias} zone(s), none tapped recently")
    check("sweep", f"{S['levels']['label']} {'sell' if long_ else 'buy'}-side liquidity swept", sweep is not None,
          (f"raided {sweep['keyLevel']} {sweep['level']:.6g}" if sweep and sweep.get("keyLevel")
           else f"swept {sweep['level']:.6g}" if sweep else "no recent sweep"))
    if tap:
        confl = [z["kind"] for z in pois if z is not tap and z["kind"] != tap["kind"]
                 and min(z["hi"], tap["hi"]) > max(z["lo"], tap["lo"])]
        ce_held = None
        if tap["kind"] == "FVG" and tap.get("ce") is not None:
            ce_held = all((c["c"] - tap["ce"]) * d >= 0 for c in lc if c["t"] >= tap["tapT"])
        good = tap["kind"] in ("unicorn", "BPR") or bool(confl) or bool(ce_held)
        check("poiq", "High-grade POI (unicorn / BPR / stacked zones / FVG held its 50% CE)", good,
              f"{tap['kind']}" + (f" + {', '.join(sorted(set(confl)))}" if confl else "")
              + ("; closes held the CE" if ce_held else "; closed through the CE" if ce_held is False else ""))
    else:
        check("poiq", "High-grade POI", False, "no POI tapped yet")
    t_lvl = max([x["tapT"] for x in ([tap] if tap else [])] + [x["t"] for x in ([sweep] if sweep else [])], default=None)
    # Inducement: the first pullback swing after the last structure break in our direction, taken out on the way
    # into the POI. Retail stops there are the fuel; a POI reached WITHOUT taking it is more likely to fail.
    brk = next((e for e in reversed(lsm["events"]) if e["dir"] == bias and (t_lvl is None or e["t"] < t_lvl)), None)
    if brk and t_lvl is not None:
        sw = [x for x in (lsm["swingLows"] if long_ else lsm["swingHighs"]) if brk["t"] < x["t"] < t_lvl]
        idm = next((x for x in sw if any(c["t"] > x["t"] and c["t"] <= t_lvl and (c["l"] < x["price"] if long_
                                                                                  else c["h"] > x["price"])
                                         for c in lc)), None)
        check("inducement", "Inducement taken before the level", idm is not None,
              f"swept the {'low' if long_ else 'high'} {idm['price']:.6g} on the way in" if idm else
              "no internal swing taken on the way in")
    else:
        check("inducement", "Inducement", False, "no structure break to measure from", available=False)
    smt_res = _smt(lc, smt, tfs["levels"], long_, ax) if smt else None
    if smt_res is not None:
        check("smt", f"SMT divergence with {smt['label']}", smt_res["ok"], smt_res["detail"])
    else:
        check("smt", "SMT divergence", False, "no correlated market loaded" if not smt else
              f"not enough overlapping {smt['label']} data", available=False)
    lrng = lsm["range"]
    if lrng:
        ote = lrng["oteLong"] if long_ else lrng["oteShort"]
        check("ote", f"Pullback reached the {S['levels']['label']} OTE (62–79%)",
              any(ote[0] <= (c["l"] if long_ else c["h"]) <= ote[1] for c in lc[-TAP_WINDOW:]),
              f"OTE {ote[0]:.6g}–{ote[1]:.6g}")
    else:
        check("ote", "OTE", False, "no dealing range yet", available=False)

    # Limit preview while waiting: the nearest untapped 15m zone on our side of price.
    ahead = [z for z in pois if (price - (z["hi"] if long_ else z["lo"])) * d > 0]
    nearest = min(ahead, key=lambda z: abs(price - (z["hi"] if long_ else z["lo"]))) if ahead else None
    t_tap = max([x["tapT"] for x in ([tap] if tap else [])] + [x["t"] for x in ([sweep] if sweep else [])], default=None)
    # The level the plan is working from (tapped) or waiting for (next): drives the "approaching" alert and the
    # highlight on the chart overlay.
    z_ = tap or nearest
    if z_:
        plan["poi"] = {"status": "tapped" if tap else "next", "kind": z_["kind"], "dir": z_["dir"], "lo": z_["lo"],
                       "hi": z_["hi"], "atr": latr, "tf": tfs["levels"], "tfLabel": S["levels"]["label"]}

    # Targets: opposite liquidity on the levels and bias timeframes, plus the obvious daily/weekly draws.
    liq = (lsm["bsl"] + lsm["equalHighs"] + ([lrng["high"]] if lrng else []) + B["smc"]["bsl"][:2]) if long_ else \
          (lsm["ssl"] + lsm["equalLows"] + ([lrng["low"]] if lrng else []) + B["smc"]["ssl"][:2])
    if kl:
        liq += [kl[k] for k in (("pdh", "pwh") if long_ else ("pdl", "pwl")) if kl[k] is not None]
        if kl["asian"]:
            liq.append(kl["asian"]["high" if long_ else "low"])
        if kl.get("london") and kl["london"]["complete"]:
            liq.append(kl["london"]["high" if long_ else "low"])
        for gk in ("ndog", "nwog"):
            gp = kl.get(gk)
            if gp and gp["hi"] - gp["lo"] >= 0.1 * latr:   # opening gaps: CE and far edge are draws
                liq += [gp["ce"], gp["hi"] if long_ else gp["lo"]]

    reg = regime([c["c"] for c in cc], C["atr"])
    plan["regime"] = reg
    kz = kill_zone(ec[-1]["t"])
    plan["killZone"] = kz

    def wait(stage, headline, limit=None):
        plan.update(verdict="WAIT", stage=stage, direction=side, checks=checks, limitEntry=limit, headline=headline)
        return plan

    if t_tap is None:
        role("levels", "wait", f"waiting for price to reach a {S['levels']['label']} {bias} zone or sweep liquidity")
        role("confirm", "pending", "after the level")
        role("entry", "pending", "after confirmation")
        return wait("levels", f"{side} bias on {S['bias']['label']}. Waiting for price to reach a "
                              f"{S['levels']['label']} level" + (f" ({nearest['kind']} {nearest['lo']:.6g}–{nearest['hi']:.6g})"
                                                                 if nearest else "") + ". No position until then.",
                    ((nearest["lo"] + nearest["hi"]) / 2) if nearest else None)
    lvl_txt = (f"tapped {tap['kind']} {tap['lo']:.6g}–{tap['hi']:.6g}" if tap else "") + \
              ("; " if tap and sweep else "") + \
              ((f"raided {sweep['keyLevel']} {sweep['level']:.6g}" if sweep.get("keyLevel") else
                f"swept liquidity {sweep['level']:.6g}") if sweep else "")
    role("levels", "ok", lvl_txt)

    # ---------------------------------------------------------------- 3. confirmation (5m)
    csm, cn = C["smc"], len(cc)
    c_from = cc[max(0, cn - CONFIRM_WINDOW)]["t"]
    conf = next((e for e in reversed(csm["events"]) if e["dir"] == bias and e["t"] >= t_tap and e["t"] >= c_from), None)
    c_against = next((e for e in reversed(csm["events"]) if e["dir"] != bias), None)
    if conf and c_against and c_against["t"] > conf["t"]:
        conf = None
    rv = C["relVol"]
    if any(x is not None for x in rv):
        if conf:
            peak = max((x for x in rv[max(0, conf["i"] - 3): conf["i"] + 1] if x is not None), default=None)
            check("volume", "Confirmation break came with volume (≥1.5×)", peak is not None and peak >= 1.5,
                  f"peak relative volume {peak:.2f}×" if peak else "no volume on the break")
        else:
            check("volume", "Confirmation break volume", False, "no break yet")
    else:
        check("volume", "Volume", False, "no volume data", available=False)
    check("ltf", f"{S['confirm']['label']} {'bullish' if long_ else 'bearish'} CHoCH/BOS after the level", conf is not None,
          f"{conf['type']} at {conf['level']:.6g}" if conf else "not yet")
    check("displacement", f"The {S['confirm']['label']} break came with displacement (big body / left an FVG)",
          bool(conf and conf.get("displacement")),
          ("displacement on the break" if conf.get("displacement") else "weak break, no displacement") if conf
          else "no break yet")
    if conf is None:
        role("confirm", "wait", f"waiting for a {S['confirm']['label']} {'bullish' if long_ else 'bearish'} break after the level"
             + (f" (last break was {c_against['type']} against)" if c_against and c_against["t"] >= t_tap else ""))
        role("entry", "pending", "after confirmation")
        return wait("confirm", f"{side} bias, price {lvl_txt}. Waiting for a {S['confirm']['label']} break to confirm "
                               "the level held. No position, so nothing to lose while waiting.")
    role("confirm", "ok", f"{conf['type']} {'↑' if long_ else '↓'} at {conf['level']:.6g}")

    # ---------------------------------------------------------------- 4. entry (1m)
    esm, en = E["smc"], len(ec)
    eatr = _last_atr(E, price)
    catr = _last_atr(C, price)
    czones = [z for z in csm["orderBlocks"] + csm["fvgs"] + csm["breakers"] + csm["ifvgs"]
              if z["dir"] == bias and z["t"] >= t_tap]
    after = [c for c in ec if c["t"] > conf["t"]]
    pull_t = next((c["t"] for c in after if any((c["l"] <= z["hi"] if long_ else c["h"] >= z["lo"]) for z in czones)),
                  None)
    e_from = ec[max(0, en - ENTRY_WINDOW)]["t"]
    trig = None
    for e in reversed(esm["events"]):
        if e["dir"] != bias or e["t"] <= conf["t"] or e["t"] < e_from:
            continue
        if (pull_t is not None and e["t"] > pull_t) or e["type"] == "CHoCH":
            trig = e
            break
    e_against = next((e for e in reversed(esm["events"]) if e["dir"] != bias), None)
    if trig and e_against and e_against["t"] > trig["t"]:
        trig = None
    zone_mid = None
    if czones:
        z = max(czones, key=lambda z: z["t"])
        zone_mid = (z["lo"] + z["hi"]) / 2
        if (price - zone_mid) * d <= 0:
            zone_mid = None
    check("entry", f"{S['entry']['label']} entry trigger after the pullback", trig is not None,
          f"{trig['type']} at {trig['level']:.6g}" if trig else "waiting for the pullback and a 1m break")
    rsi = S["confirm"]["rsi"]
    if rsi is not None:
        check("rsi", f"{S['confirm']['label']} RSI not {'overbought' if long_ else 'oversold'}",
              rsi < s.rsiHigh if long_ else rsi > s.rsiLow, f"RSI {rsi:.1f}")
    es = L["ema"][1]
    if es[-1] is not None:
        check("ema", f"Price {'above' if long_ else 'below'} the {S['levels']['label']} EMA {s.emaSlow}",
              (price - es[-1]) * d > 0, f"EMA {es[-1]:.6g}")
    bk = book_check(book, flow, long_)
    check("book", bk["label"], bk["ok"], bk["detail"], available=bk["available"])
    plan["warnings"].extend(bk["warnings"])
    sb = silver_bullet(ec[-1]["t"])
    check("killzone", "Inside an ICT kill zone / Silver Bullet hour", kz is not None or sb is not None,
          " + ".join(x for x in (kz, sb) if x) or "outside kill zones")
    if reg["er"] is not None:
        check("regime", f"{S['confirm']['label']} is trending or cleanly ranging", reg["state"] != "choppy",
              f"{reg['state']} (efficiency {reg['er']:.2f}), volatility {reg['vol']}")
    mo = kl["midnightOpen"] if kl else None
    if mo is not None:
        check("levels", f"Price {'below' if long_ else 'above'} the NY midnight open", (mo - price) * d > 0,
              f"midnight open {mo:.6g}")
    mo_t = next((x["t"] for x in (kl["levels"] if kl else []) if x["key"] == "midnightOpen"), None)
    if mo is not None and mo_t is not None:
        day = [c for c in candles if c["t"] >= mo_t]
        ext_ = min(c["l"] for c in day) if long_ else max(c["h"] for c in day)
        judas = (mo - ext_) * d >= 0.3 * catr
        check("po3", f"Power of 3: a Judas swing {'below' if long_ else 'above'} the midnight open came first",
              judas, (f"manipulation leg to {ext_:.6g} ({abs(mo - ext_) / catr:.1f} ATR past the open)" if judas
                      else "no manipulation leg against the bias yet today"))
    else:
        check("po3", "Power of 3 (Judas swing)", False, "no NY midnight open yet", available=False)
    if reg["vol"] == "high":
        plan["warnings"].append("Volatility is in the top 20% of recent history. Expect wider swings and slippage; consider half size.")
    if trig is None:
        role("entry", "wait", f"waiting for a pullback{' into the ' + S['confirm']['label'] + ' FVG/OB' if czones else ''} "
                              f"and a {S['entry']['label']} break back {'up' if long_ else 'down'}")
        return wait("entry", f"{side} confirmed on {S['confirm']['label']} ({conf['type']} at {conf['level']:.6g}). Waiting "
                             f"for the {S['entry']['label']} entry: a pullback then a {S['entry']['label']} break"
                             + (f"; limit idea {zone_mid:.6g}" if zone_mid else "") + ".", zone_mid)
    role("entry", "ok", f"{trig['type']} {'↑' if long_ else '↓'} at {trig['level']:.6g}")

    # ---------------------------------------------------------------- levels
    since_tap = [c for c in candles if c["t"] >= t_tap]
    struct = min(c["l"] for c in since_tap) if long_ else max(c["h"] for c in since_tap)   # the 15m tap/sweep extreme
    pools = [(x, "equal lows" if long_ else "equal highs") for x in (lsm["equalLows"] if long_ else lsm["equalHighs"])]
    pools += [(x, "swing liquidity") for x in (lsm["ssl"] if long_ else lsm["bsl"])]
    if kl:
        for k, nm in ((("pdl", "PDL"), ("pwl", "PWL")) if long_ else (("pdh", "PDH"), ("pwh", "PWH"))):
            pools.append((kl[k], nm))
    buf_atr, spread = float(g["stopBufferAtr"]), float(g.get("spread") or 0.0)
    avoid = bool(g.get("avoidPools", True))
    # The 1m pullback swing the entry came from. Closer than 1 ATR and ordinary 1m noise would take it out, so step
    # back to the nearest 1m swing at least 1 ATR away (never beyond the 15m extreme).
    leg = [c for c in ec if (pull_t or conf["t"]) <= c["t"] <= trig["t"]] or ec[-3:]
    cands = [min(c["l"] for c in leg) if long_ else max(c["h"] for c in leg)]
    cands += [x["price"] for x in reversed(esm["swingLows"] if long_ else esm["swingHighs"]) if x["t"] <= trig["t"]]
    swing = next((x for x in cands if (price - x) * d >= 1.0 * eatr and (x - struct) * d >= 0), None)
    wide = hunt_proof_stop(price, struct, long_, catr, pools, buf_atr, spread, avoid=avoid)
    mode = g.get("stopMode") or "swing"
    hp = wide
    if mode == "swing" and swing is not None:
        tight = hunt_proof_stop(price, swing, long_, catr, pools, buf_atr, spread, avoid=avoid)
        if (tight["stop"] - wide["stop"]) * d > 0:   # only if it really is tighter than the 15m stop
            hp = tight
    mode = "swing" if hp is not wide else "structure"
    stop = hp["stop"]
    if (price - stop) * d < 0.5 * eatr:
        stop = price - d * 0.5 * eatr
    plan["stopPlan"] = {**hp, "stop": stop, "mode": mode, "wideStop": wide["stop"]}
    # The three stop styles the live forward test runs side by side on this setup (forward.py). The panel shows only
    # the style in your settings; the live results decide whether another one should replace it.
    #   swing:     tight stop beyond the 1m pullback swing; a wick through it ends the trade (the stop hunts target).
    #   structure: stop beyond the 15m tap/sweep extreme (same money risk = smaller size); the trade ends early only
    #              when a confirmation-TF candle CLOSES beyond that extreme, so a wick-and-reclaim doesn't stop you.
    #   limit:     the structure stop and close rule, but entered on a limit in the 5m FVG/OB instead of at market.
    floor = lambda x: x if (price - x) * d >= 0.5 * eatr else price - d * 0.5 * eatr
    close_rule = {"closeLevel": struct, "closeSec": tfs["confirm"], "atrEntry": eatr, "entrySec": tfs["entry"],
                  "confirmSec": tfs["confirm"], "structure": struct}
    styles = {}
    if swing is not None:
        sw = hunt_proof_stop(price, swing, long_, catr, pools, buf_atr, spread, avoid=avoid)
        if (sw["stop"] - wide["stop"]) * d > 0:
            styles["swing"] = {"entry": price, "stop": floor(sw["stop"]),
                               "exitRules": {"invalidation": None, "atrEntry": eatr, "entrySec": tfs["entry"],
                                             "confirmSec": tfs["confirm"], "structure": struct, "stopMode": "swing"}}
    styles["structure"] = {"entry": price, "stop": floor(wide["stop"]), "exitRules": {**close_rule, "stopMode": "structure"}}
    if zone_mid is not None and (price - zone_mid) * d > 0 and (zone_mid - wide["stop"]) * d >= 0.5 * eatr:
        styles["limit"] = {"entry": zone_mid, "stop": wide["stop"], "limit": True,
                           "exitRules": {**close_rule, "stopMode": "limit", "limit": zone_mid, "fillCandles": LIMIT_FILL}}
    risk = (price - stop) * d
    # With the stop already under the 1m swing, the stop is the 1m invalidation. With the wide 15m stop, a 1m close
    # through the swing is the early exit.
    inv = None
    if mode == "structure":
        inv = next((x for x in cands if (price - x) * d >= 1.0 * eatr and (x - stop) * d > 0.25 * eatr), None)
    plan["exitRules"] = {"invalidation": inv, "atrEntry": eatr, "entrySec": tfs["entry"], "confirmSec": tfs["confirm"],
                         "structure": struct, "stopMode": mode}
    # TP1: the nearest pool (internal liquidity, take partials). TP2: the next EXTERNAL pool the bias is drawing
    # price to: the 15m dealing-range extreme, the 4h liquidity, the previous day / week extreme.
    tps = sorted({x for x in liq if (x - price) * d > 0.2 * catr}, key=lambda x: (x - price) * d)
    tp1 = tps[0] if tps else price + d * 2 * risk
    ext = [lrng["high" if long_ else "low"]] if lrng else []
    ext += (B["smc"]["bsl"] if long_ else B["smc"]["ssl"])[:2]
    if kl:
        ext += [kl[k] for k in (("pdh", "pwh") if long_ else ("pdl", "pwl")) if kl[k] is not None]
    ext += [x["target"] for x in with_us if x.get("target") is not None]   # measured moves of agreeing patterns
    ext = sorted({x for x in ext if (x - tp1) * d > 0.5 * catr}, key=lambda x: (x - price) * d)
    cost_r = 2 * ((fee_pct or 0.0) + slip_pct) / 100 * abs(price) / risk if fee_pct is not None else 0.0
    # The final target is the nearest external pool that pays your minimum R:R (looking no further than the next
    # three pools: beyond that it is a wish, not a draw on liquidity).
    paying = [x for x in ext[:3] if (x - price) * d / risk - cost_r >= min_rr]
    tp2 = paying[0] if paying else ext[0] if ext else (tps[1] if len(tps) > 1 else price + d * 3 * risk)
    plan["targetPlan"] = {"tp1": "nearest liquidity", "tp2": "external liquidity" if ext else "next liquidity"}
    if (tp2 - tp1) * d <= 0:
        tp2 = tp1 + d * risk
    id_gates = []
    if idy:
        # Intraday: the trade must be able to pay before the 15:15 exit, and it never outlives it.
        for xr in [plan["exitRules"], *(v["exitRules"] for v in styles.values())]:
            xr["exitBy"] = idy["exitBy"]
        rc = intra.reach(idy["ctx"], price, long_, eatr, idy["now"], idy["exitBy"])
        plan["intraday"]["reach"] = rc
        plan["intraday"]["beyondToday"] = None
        if rc:
            # Targets beyond today's realistic move are not hidden: the setup is shown with today's limit, and the
            # full targets stay as the levels of an overnight trade, should you choose to hold one.
            lim = price + d * rc["dist"]
            ex_at = plan["intraday"]["exitAt"]
            plan["intraday"]["todayLimit"] = lim
            if (tp1 - price) * d > rc["dist"]:
                plan["intraday"]["beyondToday"] = "tp1"
                plan["warnings"].append(
                    f"Beyond today: TP1 {tp1:.6g} is further than price usually travels in the {rc['minutes']} min left "
                    f"before {ex_at} (about {lim:.6g}). Intraday, expect to exit near {lim:.6g} or at {ex_at}. As an "
                    f"overnight trade (your choice, gap risk): stop {stop:.6g}, TP1 {tp1:.6g}, TP2 {tp2:.6g}.")
            elif (tp2 - price) * d > rc["dist"]:
                plan["intraday"]["beyondToday"] = "tp2"
                plan["warnings"].append(
                    f"TP2 {tp2:.6g} is beyond today's realistic move (about {lim:.6g} by {ex_at}). Intraday: take TP1, "
                    f"then exit the rest near {lim:.6g} or at {ex_at}. Holding overnight for TP2 is your call (gap risk).")
        if not idy["open"]:
            id_gates.append(f"outside the intraday entry window ({plan['intraday']['window']} IST)")
        for k, label, ok, detail, avail in intra.checks(idy["ctx"], price, long_, tp1):
            check(k, label, ok, detail, available=avail)
        for x in checks:
            if x["key"] in intra.NY_KEYS:
                x.update(ok=None, detail="New York session check: not used on the NSE")
    rr1, rr2 = (tp1 - price) * d / risk, (tp2 - price) * d / risk
    target, rr = (tp1, rr1) if rr1 - cost_r >= min_rr else (tp2, rr2)
    opp = [(z, k) for k, zs in (("order block", lsm["orderBlocks"]), ("breaker", lsm["breakers"]),
                                ("unicorn", lsm["unicorns"]), ("BPR", lsm["bprs"]), ("inverse FVG", lsm["ifvgs"]))
           for z in zs if z["dir"] != bias]
    block = [(z, k) for z, k in opp if 0 < ((z["lo"] if long_ else z["hi"]) - price) * d < (tp1 - price) * d]
    if block:
        z, k = min(block, key=lambda x: ((x[0]["lo"] if long_ else x[0]["hi"]) - price) * d)
        plan["warnings"].append(f"An opposing {S['levels']['label']} {k} at {z['lo']:.6g}–{z['hi']:.6g} sits before TP1: "
                                "expect a reaction there; consider partials before it.")
    if fee_pct is not None:
        plan["costs"] = {"feePct": fee_pct, "slipPct": slip_pct, "costR": cost_r, "netRR": rr - cost_r}
        if cost_r >= 0.2:
            plan["warnings"].append(f"Fees and spread cost {cost_r:.2f}R on this stop. That eats a big share of a "
                                    f"{S['entry']['label']} entry's edge.")
    levels_bad = stop <= 0 or risk > 10 * catr or risk > 0.25 * abs(price)
    plan.update(direction=side, entry=price, limitEntry=zone_mid, stop=stop, tp1=tp1, tp2=tp2, rr1=rr1, rr2=rr2,
                target=target, rr=rr, checks=checks, stage="ready")
    gates = market_guards(plan, ec, tfs["entry"], g, risk, eatr)
    if levels_bad:
        gates.append(f"levels look wrong (stop {stop:.6g} is {risk / catr:.0f}x {S['confirm']['label']} ATR from price): "
                     "the price history probably holds bad readings")
    if rr - cost_r < min_rr:
        gates.append(f"reward/risk {rr - cost_r:.2f}" + (" after costs" if cost_r else "") + f" is below your minimum "
                     f"{min_rr:g} (price already ran from the level, or liquidity is close)")
    gates += id_gates
    if against_us:
        x = against_us[0]
        gates.append(f"a confirmed {x['name'].lower()} on {x['tf']} points the other way (trigger {x['level']:.6g})"
                     if x.get("level") is not None else f"a confirmed {x['name'].lower()} on {x['tf']} points the other way")
    # Choppy is scored, not gated: a sweep-and-reverse is a V on the 5m, which reads as choppy by construction.
    avail = sum(x["weight"] for x in checks if x["ok"] is not None)
    score = round(100 * sum(x["weight"] for x in checks if x["ok"]) / avail) if avail else 0
    plan["score"] = score
    plan["blockers"] = gates
    el, cl = S["entry"]["label"], S["confirm"]["label"]
    plan["management"] = [
        f"Entry: market {price:.6g} on the {el} trigger" + (f", or a limit at {zone_mid:.6g} in the {cl} FVG/OB"
                                                            if zone_mid is not None else ""),
        (f"Hard stop {stop:.6g}: beyond the {el} pullback {'low' if long_ else 'high'} {hp['structure']:.6g} the entry "
         f"came from, plus a {hp['buffer']:.6g} buffer" if mode == "swing" else
         f"Hard stop {stop:.6g}: beyond the {S['levels']['label']} tap/sweep extreme {struct:.6g} plus a "
         f"{hp['buffer']:.6g} buffer") + (f", pushed past {', '.join(hp['avoided'])}" if hp["avoided"] else "")
        + ". Never widen it.",
        (f"If price comes back through the {el} swing, the entry was wrong: the stop takes you out small. The "
         f"{S['levels']['label']} idea is only dead beyond {struct:.6g}; you can re-enter on a new {el} trigger."
         if mode == "swing" else
         f"Early exit on {el}: if a {el} candle closes {'below' if long_ else 'above'} {inv:.6g} (the pullback "
         f"{'low' if long_ else 'high'} the entry came from), get out; don't wait for the stop."
         if inv is not None else f"Early exit on {el}: watch the {el} structure; a break against you means get out."),
        f"Crash rule: a {el} candle of {DISPLACE_ATR:g}x ATR ({DISPLACE_ATR * eatr:.6g}+) closing against you = exit at market.",
        f"Exit if an opposite {cl} CHoCH prints. The confirmation that put you in is gone.",
        f"Take 50% at TP1 {tp1:.6g} ({rr1:.1f}R), move the stop to breakeven, trail behind {cl} swings to TP2 {tp2:.6g} ({rr2:.1f}R).",
    ]
    if idy:
        lim = plan["intraday"].get("todayLimit")
        plan["management"].append(f"Intraday: close whatever is left by {plan['intraday']['exitAt']} IST, target or "
                                  "not" + (f"; today's realistic limit is about {lim:.6g}" if lim is not None else "")
                                  + ". Holding past it is an overnight trade: your decision, with gap risk.")
    for v in styles.values():
        v["risk"] = (v["entry"] - v["stop"]) * d
        v["rr"] = (target - v["entry"]) * d / v["risk"] if v["risk"] > 0 else None
    plan["stopVariants"] = {k: v for k, v in styles.items() if v["risk"] > 0}
    if gates:
        plan.update(verdict="NO TRADE", headline=f"{side} entry triggered, but no trade: " + "; ".join(gates) + ".")
    elif score >= TAKE_SCORE:
        plan.update(verdict="TAKE", headline=f"{side}: {S['bias']['label']} bias, {S['levels']['label']} level held, "
                                             f"{cl} confirmed, {el} entry triggered ({score}/100).")
    elif score >= CONSIDER_SCORE:
        plan.update(verdict="CONSIDER", headline=f"{side}: all four timeframes line up, moderate confluence ({score}/100). "
                                                 "Half size.")
    else:
        plan.update(verdict="NO TRADE", headline=f"{side} entry triggered but confluence is low ({score}/100). Pass.")
    if idy and plan["intraday"].get("beyondToday") == "tp1" and plan["verdict"] in ("TAKE", "CONSIDER"):
        plan["headline"] += (f" TP1 is unlikely before {plan['intraday']['exitAt']}: today's limit is about "
                             f"{plan['intraday']['todayLimit']:.6g}; the full targets need an overnight hold.")
    return plan


def _smt(lc: list[dict], smt: dict, tf: int, long_: bool, anchor: int = 0) -> Optional[dict]:
    """SMT divergence on the levels timeframe: of two correlated markets, one sweeps its prior low (high) while the
    other holds it. That split shows the sweep was a liquidity grab, not real selling (buying)."""
    other = _series(smt.get("candles") or [], int(smt.get("baseSec") or tf), tf, BARS["levels"], anchor) \
        if int(smt.get("baseSec") or tf) <= tf else []
    w = TAP_WINDOW
    ot = {c["t"]: c for c in other}
    pairs = [(c, ot[c["t"]]) for c in lc[-3 * w:] if c["t"] in ot]
    if len(pairs) < int(2.4 * w):
        return None
    pr, rc = pairs[:-w], pairs[-w:]
    k = "l" if long_ else "h"
    ext = min if long_ else max
    a_p, a_r = ext(x[0][k] for x in pr), ext(x[0][k] for x in rc)
    b_p, b_r = ext(x[1][k] for x in pr), ext(x[1][k] for x in rc)
    beyond = (lambda r, p: r < p) if long_ else (lambda r, p: r > p)
    a_s, b_s = beyond(a_r, a_p), beyond(b_r, b_p)
    word = "low" if long_ else "high"
    if a_s != b_s:
        who, held = ("this market", smt["label"]) if a_s else (smt["label"], "this market")
        return {"ok": True, "detail": f"{'bullish' if long_ else 'bearish'} SMT: {who} took its prior {word}, {held} held"}
    return {"ok": False, "detail": f"both {'took' if a_s else 'held'} their prior {word}: no divergence"}
