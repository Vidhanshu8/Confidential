"""Indian options: pricing, theta / expiry, option-chain reading, the trade, and chart patterns."""
import math

from app import options as opt
from app.patterns import detect

DAY = opt.DAY_MS
NOW = 1_797_000_000_000


def test_black_scholes_parity_greeks_and_iv():
    s, k, t, iv = 25000.0, 25000.0, 7 / 365, 0.13
    c, p = opt.bs(s, k, t, iv, "CE"), opt.bs(s, k, t, iv, "PE")
    assert abs((c - p) - (s - k * math.exp(-opt.RATE * t))) < 1e-6          # put-call parity
    g = opt.greeks(s, k, t, iv, "CE")
    assert 0.5 < g["delta"] < 0.6 and g["theta"] < 0 and g["gamma"] > 0 and g["vega"] > 0
    assert abs(opt.implied_vol(c, s, k, t, "CE") - iv) < 1e-4
    # ATM theta per day grows as expiry approaches (the decay curve steepens)
    th = [abs(opt.greeks(s, k, d / 365, iv, "CE")["theta"]) for d in (30, 7, 2, 0.5)]
    assert th == sorted(th)
    assert opt.bs(s, 25500, 1e-9, iv, "CE") == 0 and opt.bs(s, 24500, 1e-9, iv, "CE") == 500


def test_theta_profile_decays_into_expiry():
    exp = opt._session_close(NOW + 3 * DAY) - 1000   # expiries end at 15:29:59 IST
    prof = opt.theta_profile(25000, 25000, "CE", 0.13, exp, NOW)
    prem = [x["premium"] for x in prof]
    assert prem == sorted(prem, reverse=True) and prem[0] > 100 and prem[-1] < 0.25 * prem[0]
    assert any(x["label"].startswith("Expiry") for x in prof)


def _chain(spot=25000.0, iv=0.13, exp=NOW + 4 * DAY, put_heavy=True):
    t = opt.years_to(exp, NOW)
    rows = []
    for k in range(24000, 26050, 50):
        ce, pe = opt.bs(spot, k, t, iv, "CE"), opt.bs(spot, k, t, iv, "PE")
        ce_oi = 50_000 + (400_000 if k == 25500 else 0) + (k - 24000) * 20
        pe_oi = 50_000 + (600_000 if k == 24700 else 0) + (26000 - k) * (60 if put_heavy else 10)
        rows.append({"strike": float(k),
                     "ce": {"ltp": ce, "close": ce * 1.05, "oi": ce_oi, "prevOi": ce_oi * 0.98, "volume": 1000, "iv": iv * 100},
                     "pe": {"ltp": pe, "close": pe * 1.05, "oi": pe_oi, "prevOi": pe_oi * (0.8 if put_heavy else 1.0),
                            "volume": 1500, "iv": iv * 100}})
    return rows, exp


def test_chain_reading():
    rows, exp = _chain()
    ch = opt.analyze_chain(rows, 25000.0, exp, NOW)
    assert ch["atmStrike"] == 25000 and ch["callWall"] == 25500 and ch["putWall"] == 24700
    assert ch["pcr"] > 1.1 and ch["sentiment"] == "bull"
    assert abs(ch["atmIv"] - 0.13) < 1e-6 and ch["expectedRange"][0] < 25000 < ch["expectedRange"][1]
    assert ch["buildUp"]["pe"] == "short build-up"       # put premium down, OI up = put writing
    assert 24000 <= ch["maxPain"] <= 26000


def test_trade_choice_follows_iv_and_time():
    rows, exp = _chain()
    ch = opt.analyze_chain(rows, 25000.0, exp, NOW)
    under = {"entry": 25000.0, "stop": 24900.0, "target": 25300.0, "tp1": 25150.0, "etaMin": 120}
    cheap = opt.recommend("LONG", under, ch, exp, NOW, 65, 5000.0, {"state": "cheap"})
    assert cheap["structure"] == "buy CE" and len(cheap["legs"]) == 1
    assert 0.5 <= cheap["legs"][0]["delta"] <= 0.7
    assert cheap["premiumTarget"] > cheap["netPremium"] > cheap["premiumStop"]
    assert cheap["lots"] == int(5000 // cheap["riskPerLot"]) and cheap["thetaPerDayLot"] < 0
    pricey = opt.recommend("LONG", under, ch, exp, NOW, 65, 5000.0, {"state": "expensive"})
    assert pricey["structure"] == "debit spread" and [x["action"] for x in pricey["legs"]] == ["BUY", "SELL"]
    assert pricey["maxLoss"] < cheap["maxLoss"] and abs(pricey["thetaPerDay"]) < abs(cheap["thetaPerDay"])
    flat = opt.recommend(None, under, ch, exp, NOW, 65, 5000.0, {"state": "normal"})
    assert flat["structure"] == "none" and not flat["legs"]
    short = opt.recommend("SHORT", {**under, "stop": 25100.0, "target": 24750.0, "tp1": 24850.0}, ch, exp, NOW, 65,
                          5000.0, {"state": "normal"})
    assert short["legs"][0]["kind"] == "PE" and short["legs"][0]["delta"] < 0


def test_iv_regime_and_expiry_notes():
    assert opt.iv_regime(0.20, 0.12, [])["state"] == "expensive"
    assert opt.iv_regime(0.10, 0.12, [])["state"] == "cheap"
    assert opt.iv_regime(0.14, 0.12, [0.10 + i * 0.005 for i in range(30)])["ivRank"] is not None
    assert "Expiry day" in opt.expiry_notes(0.2, NOW, NOW + DAY // 5)[0]


def test_master_and_upstox_parsing():
    master = [{"instrument_type": "CE", "underlying_symbol": "NIFTY", "underlying_key": "NSE_INDEX|Nifty 50",
               "underlying_type": "INDEX", "lot_size": 65, "expiry": NOW + 2 * DAY, "weekly": True},
              {"instrument_type": "PE", "underlying_symbol": "NIFTY", "underlying_key": "NSE_INDEX|Nifty 50",
               "underlying_type": "INDEX", "lot_size": 65, "expiry": NOW + 9 * DAY, "weekly": True},
              {"instrument_type": "CE", "underlying_symbol": "NIFTY", "lot_size": 65, "expiry": NOW - DAY}]
    m = opt.lot_and_expiries(master, "nifty", NOW)
    assert m["lotSize"] == 65 and len(m["expiries"]) == 2
    assert all(opt.datetime.fromtimestamp(e["t"] / 1000, opt.IST).strftime("%H:%M") == "15:30" for e in m["expiries"])
    rows, spot = opt.parse_upstox_chain([{"strike_price": 25000, "underlying_spot_price": 25010.5,
                                          "call_options": {"instrument_key": "NSE_FO|1", "market_data": {"ltp": 120, "oi": 10, "prev_oi": 8},
                                                           "option_greeks": {"iv": 12.5}},
                                          "put_options": {"market_data": {"ltp": 95}}}])
    assert spot == 25010.5 and rows[0]["ce"]["iv"] == 12.5 and rows[0]["pe"]["ltp"] == 95


def _pts(path, start=100.0):
    """Candles following a list of (bars, move-per-bar) legs."""
    out, p, t = [], start, 0
    for bars, step in path:
        for _ in range(bars):
            o = p
            p += step
            out.append({"t": t, "o": o, "h": max(o, p) + 0.05, "l": min(o, p) - 0.05, "c": p, "v": 100})
            t += 60_000
    return out


def test_double_top_confirmed_on_neckline_close():
    cs = _pts([(30, 0.02), (10, 0.5), (8, -0.5), (8, 0.5), (14, -0.5)])
    names = {(x["name"], x["status"], x["dir"]) for x in detect(cs, "15m")["patterns"]}
    assert ("Double top", "confirmed", "bear") in names
    assert detect(cs[:-8], "15m")["patterns"] == [] or all(
        x["status"] == "forming" for x in detect(cs[:-8], "15m")["patterns"] if x["name"] == "Double top")


def test_options_endpoint_with_a_chain(monkeypatch):
    import time
    from fastapi.testclient import TestClient
    from app import main
    now = int(time.time() * 1000)
    exp = opt._session_close(now + 4 * DAY)
    rows, _ = _chain(exp=exp)
    iid = main.db.upsert_instrument("opt-test", "NIFTY test", "test", None, 60)
    main.db.add_candles(iid, [{"t": now - (300 - i) * 60_000, "o": 25000, "h": 25005, "l": 24995, "c": 25000 + (i % 7)}
                              for i in range(300)])
    meta = {"ok": True, "symbol": "NIFTY", "underlyingKey": "NSE_INDEX|Nifty 50", "underlyingType": "INDEX", "lotSize": 65,
            "expiries": [{"t": exp, "date": "2099-01-01", "weekly": True, "dte": (exp - now) / DAY}]}
    take = {"verdict": "TAKE", "direction": "LONG", "score": 80, "headline": "LONG", "entry": 25000.0, "stop": 24900.0,
            "tp1": 25150.0, "tp2": 25300.0, "target": 25300.0, "rr": 3.0, "roles": [], "stage": "ready", "warnings": [],
            "exitRules": {"atrEntry": 12.0}}
    monkeypatch.setattr(main, "_opt_meta", lambda s: meta)
    monkeypatch.setattr(main, "_opt_underlying", lambda m, s: main.db.get_instrument(iid))
    monkeypatch.setattr(main, "make_plan", lambda inst, cs: dict(take))
    monkeypatch.setattr(main, "stable_view", lambda inst, cs, p, commit: p)
    # Index options take direction and levels from the intraday index bias, not the top-down plan.
    monkeypatch.setattr(main, "_india_bias", lambda *a, **k: {
        "bias": "BULLISH", "score": 60, "headline": "NIFTY BULLISH", "blocked": False, "regime": "trend", "atr5": 12.0,
        "plan": {"direction": "LONG", "entry": 25000.0, "stop": 24900.0, "tp1": 25150.0, "tp2": 25300.0}})
    nse_date = opt.datetime.strptime("2099-01-01", "%Y-%m-%d").strftime("%d-%m-%Y")

    def side(q):
        return {"expiryDate": nse_date, "lastPrice": q["ltp"], "change": q["ltp"] - q["close"], "openInterest": q["oi"],
                "changeinOpenInterest": q["oi"] - q["prevOi"], "totalTradedVolume": 1000, "impliedVolatility": 13.0,
                "underlyingValue": 25000.0}
    monkeypatch.setattr(main.marketdata, "nse_option_chain", lambda sym, d, index: {"records": {
        "underlyingValue": 25000.0, "timestamp": "09-Dec-2026 12:00:00",
        "data": [{"strikePrice": r["strike"], "CE": side(r["ce"]), "PE": side(r["pe"])} for r in rows]}})
    main.db.kv_set("account", {**main.get_account(), "balance": 500_000, "riskPct": 1.0})
    j = TestClient(main.app).get("/api/options/NIFTY").json()
    assert j["chain"]["callWall"] == 25500 and j["recommendation"]["legs"][0]["kind"] == "CE"
    assert {c["tag"] for c in j["menu"]["buy"]} == {"ATM", "ITM"} and all(c["kind"] == "CE" for c in j["menu"]["buy"])
    assert j["verdict"] in ("TRADE", "WAIT", "NO TRADE") and j["checks"][0]["ok"] is True
    assert any("OI wall" in c["label"] and c["ok"] for c in j["checks"])   # the 25500 call wall is beyond the 25300 target
    assert j["decay"] and j["decayFor"]["ivSource"] == "live" and j["chainSource"] == "nse"
    main.db.kv_set("ivhist:NIFTY", {})


# ---------------------------------------------------------------- intraday strike menu
def _menu_chain(spot=25000.0):
    exp = NOW + 4 * DAY
    rows, _ = _chain(spot=spot, exp=exp)
    for r in rows:   # quotes: a tight bid / ask around the model price
        for k in ("ce", "pe"):
            r[k]["bid"], r[k]["ask"] = r[k]["ltp"] - 0.5, r[k]["ltp"] + 0.5
    return opt.analyze_chain(rows, spot, exp, NOW), exp


def test_menu_buys_atm_and_itm_priced_from_the_index_plan():
    ch, exp = _menu_chain()
    u = {"entry": 25000.0, "stop": 24960.0, "tp1": 25060.0, "tp2": 25120.0}
    m = opt.strike_menu("LONG", u, ch, exp, NOW, 65, 10_000, {"state": "normal"}, None, 20.0, NOW + 3 * 3_600_000, 60)
    tags = {c["tag"]: c for c in m["buy"]}
    assert set(tags) == {"ATM", "ITM"}
    assert tags["ATM"]["strike"] == 25000 and tags["ITM"]["strike"] == 24950 and tags["ITM"]["kind"] == "CE"
    for c in m["buy"]:
        assert c["stop"] < c["entryZone"][0] <= c["entry"] <= c["entryZone"][1] + 0.5 < c["tp1"] < c["tp2"]
        assert c["rr2"] > c["rr1"] > 0 and c["lots"] == int(10_000 // c["riskPerLot"])
        assert c["thetaPerHourLot"] < 0 and c["liquid"]
    assert abs(tags["ITM"]["delta"]) > abs(tags["ATM"]["delta"])
    assert m["pick"]["side"] == "buy" and m["pick"]["label"] in (tags["ATM"]["label"], tags["ITM"]["label"])
    # the selling version of a LONG view: a bull put spread below the stop
    assert m["sell"] and m["sell"][0]["legs"][0]["kind"] == "PE" and m["sell"][0]["legs"][0]["strike"] <= 24950


def test_menu_short_buys_puts_with_itm_above():
    ch, exp = _menu_chain()
    u = {"entry": 25000.0, "stop": 25040.0, "tp1": 24940.0, "tp2": 24880.0}
    m = opt.strike_menu("SHORT", u, ch, exp, NOW, 65, None, {"state": "expensive"}, None, 20.0, NOW + 3 * 3_600_000)
    tags = {c["tag"]: c for c in m["buy"]}
    assert tags["ITM"]["strike"] == 25050 and tags["ITM"]["kind"] == "PE"
    assert m["pick"]["tag"] == "ITM" and "expensive" in m["pick"]["why"]


def test_walled_menu_sells_spreads_at_the_walls_and_buys_nothing():
    ch, exp = _menu_chain()
    walled = {"walled": True, "support": 24700.0, "resistance": 25500.0}
    m = opt.strike_menu("LONG", {"entry": 25000.0, "stop": 24960.0, "tp1": 25060.0, "tp2": 25120.0}, ch, exp, NOW, 65,
                        10_000, {"state": "normal"}, walled, 20.0, NOW + 3 * 3_600_000)
    assert m["buy"] == [] and m["pick"]["side"] == "sell"
    short = {(x["legs"][0]["strike"], x["legs"][0]["kind"]) for x in m["sell"]}
    assert short == {(25500.0, "CE"), (24700.0, "PE")}
    for x in m["sell"]:
        assert x["legs"][0]["action"] == "SELL" and x["legs"][1]["action"] == "BUY"
        assert 0 < x["credit"] < x["width"] and x["maxLossPerLot"] == (x["width"] - x["credit"]) * 65
    assert any("iron condor" in n for n in m["notes"])


def test_index_setup_forms_locks_and_holds_through_the_endpoint(monkeypatch):
    """Market entry: WAIT (forming) on first sight, TRADE once it holds into the next 5m candle, then HOLD with the
    locked levels even when the fresh read re-anchors. Both entry styles are offered to the live test."""
    import time
    from fastapi.testclient import TestClient
    from app import indialock, main
    now = (int(time.time() * 1000) // 300_000) * 300_000 + 30_000
    exp = opt._session_close(now + 4 * DAY)
    rows, _ = _chain(exp=exp)
    iid = main.db.upsert_instrument("opt-lock", "NIFTY lock test", "test", None, 60)
    main.db.add_candles(iid, [{"t": now - (300 - i) * 60_000, "o": 25000, "h": 25005, "l": 24995, "c": 25000}
                              for i in range(300)])
    meta = {"ok": True, "symbol": "NIFTY", "underlyingKey": "NSE_INDEX|Nifty 50", "underlyingType": "INDEX", "lotSize": 65,
            "expiries": [{"t": exp, "date": "2099-01-01", "weekly": True, "dte": (exp - now) / DAY}]}
    take = {"verdict": "TAKE", "direction": "LONG", "score": 80, "headline": "LONG", "entry": 25000.0, "stop": 24900.0,
            "tp1": 25150.0, "tp2": 25300.0, "target": 25300.0, "rr": 3.0, "roles": [], "stage": "ready", "warnings": [],
            "exitRules": {"atrEntry": 12.0}}
    entry = {"v": 25000.0}

    def bias(*a, **k):
        mp = {"direction": "LONG", "kind": "market", "entry": entry["v"], "stop": entry["v"] - 60, "stopAt": "PDL",
              "risk": 60.0, "tp1": entry["v"] + 150, "tp1At": "R1", "tp2": entry["v"] + 300, "tp2At": "R2", "rr1": 2.5,
              "rr2": 5.0, "structure": None, "triggerT": None, "blockedBy": None}
        return {"ok": True, "bias": "BULLISH", "score": 60, "headline": "NIFTY BULLISH", "blocked": False,
                "regime": "trend", "atr5": 12.0, "plan": mp, "marketPlan": mp,
                "entrySetup": {"stage": "trend", "note": "", "range": None, "plan": None}, "checks": []}
    monkeypatch.setattr(main, "_opt_meta", lambda s: meta)
    monkeypatch.setattr(main, "_opt_underlying", lambda m, s: main.db.get_instrument(iid))
    monkeypatch.setattr(main, "make_plan", lambda inst, cs: dict(take))
    monkeypatch.setattr(main, "stable_view", lambda inst, cs, p, commit: p)
    monkeypatch.setattr(main, "_india_bias", bias)
    nse_date = opt.datetime.strptime("2099-01-01", "%Y-%m-%d").strftime("%d-%m-%Y")

    def side(q):
        return {"expiryDate": nse_date, "lastPrice": q["ltp"], "change": q["ltp"] - q["close"], "openInterest": q["oi"],
                "changeinOpenInterest": q["oi"] - q["prevOi"], "totalTradedVolume": 1000, "impliedVolatility": 13.0,
                "underlyingValue": 25000.0}
    monkeypatch.setattr(main.marketdata, "nse_option_chain", lambda sym, d, index: {"records": {
        "underlyingValue": 25000.0, "timestamp": "09-Dec-2026 12:00:00",
        "data": [{"strikePrice": r["strike"], "CE": side(r["ce"]), "PE": side(r["pe"])} for r in rows]}})
    main.db.kv_set("account", {**main.get_account(), "balance": 500_000, "riskPct": 1.0})
    indialock.clear("NIFTY")
    c = TestClient(main.app)
    clock = {"t": now}
    monkeypatch.setattr(main, "now_ms", lambda: clock["t"])
    j = c.get("/api/options/NIFTY").json()
    assert set(j["styleTrades"]) == {"market", "range"}          # trend: both styles would enter here
    if j["verdict"] != "WAIT":                                     # option-side checks may veto; then nothing locks
        assert j["verdict"] == "NO TRADE"
        return
    assert "forming" in j["headline"]
    clock["t"] = now + 300_000
    j = c.get("/api/options/NIFTY").json()
    assert j["verdict"] == "TRADE" and j["indexBias"]["lock"]["status"] == "new"
    clock["t"] = now + 11 * 60_000                                # past the 5 "new" minutes
    entry["v"] = 24990.0                                           # the fresh read re-anchors lower
    j = c.get("/api/options/NIFTY").json()
    assert j["verdict"] == "HOLD" and j["indexBias"]["plan"]["entry"] == 25000.0
    assert j["indexBias"]["fresh"]["plan"]["entry"] == 24990.0 and "Levels are fixed" in j["headline"]
    indialock.clear("NIFTY")
    main.db.kv_set("ivhist:NIFTY", {})
