"""Key levels, order flow, market context, news reaction, exposure, tilt, validation, scanner, practice,
weekly review, investing extras."""
import random
import time
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app import context, newsreact, orderflow, practice, review, validate
from app.analysis import Settings
from app.levels import key_levels, trading_date
from app.main import app
from app.plan import W, build_plan
from app.risk import desk_status, exposure, exposure_check, legs, tilt_status, trade_flags

from .test_backend import make_candles

MIN = 60_000


def utc(*a) -> int:
    return int(datetime(*a, tzinfo=timezone.utc).timestamp() * 1000)


# ---------------------------------------------------------------- ICT key levels
def _level_candles():
    out, t, end = [], utc(2025, 12, 31, 22), utc(2026, 1, 7, 10)
    while t < end:
        out.append({"t": t, "o": 100.0, "h": 100.5, "l": 99.5, "c": 100.0})
        t += 15 * MIN
    def at(ts, **k):
        next(c for c in out if c["t"] == ts).update(k)
    at(utc(2026, 1, 2, 15), h=120.0)                 # previous week high
    at(utc(2026, 1, 6, 14), h=110.0)                 # previous day (trading date Jan 6) high
    at(utc(2026, 1, 6, 16), l=90.0)                  # previous day low
    at(utc(2026, 1, 7, 2), h=105.0)                  # Asian session (20:00-24:00 NY = 01:00-05:00 UTC in winter)
    at(utc(2026, 1, 7, 3), l=97.0)
    at(utc(2026, 1, 7, 5), o=101.0)                  # 00:00 NY
    at(utc(2026, 1, 7, 7), o=102.0)                  # 02:00 NY
    return out


def test_key_levels():
    kl = key_levels(_level_candles(), 900)
    assert trading_date(utc(2026, 1, 6, 22)).isoformat() == "2026-01-07"   # 17:00 NY rolls the day
    assert (kl["pdh"], kl["pdl"]) == (110.0, 90.0)
    assert kl["pwh"] == 120.0
    assert kl["asian"]["high"] == 105.0 and kl["asian"]["low"] == 97.0 and kl["asian"]["complete"]
    assert kl["midnightOpen"] == 101.0 and kl["londonOpen"] == 102.0
    keys = {x["key"] for x in kl["levels"]}
    assert {"pdh", "pdl", "pwh", "pwl", "asiaHigh", "asiaLow", "midnightOpen", "londonOpen", "dailyOpen"} <= keys
    assert key_levels(_level_candles(), 86400)["asian"] is None


def test_plan_has_key_levels_and_levels_check():
    cs = make_candles(900)
    p = build_plan(cs, 60, Settings())
    assert "keyLevels" in p and p["ict"] is not None
    if p["checks"]:
        assert any(c["key"] == "levels" for c in p["checks"])


def test_custom_weights_change_score():
    cs = make_candles(900, seed=3)
    a = build_plan(cs, 60, Settings())
    if not a["checks"]:
        return
    only = {k: 0 for k in W}
    passed = next((c["key"] for c in a["checks"] if c["ok"]), None)
    if passed:
        only[passed] = 10
        b = build_plan(cs, 60, Settings(), weights=only)
        assert b["score"] == 100


# ---------------------------------------------------------------- order flow
def test_orderflow_symbol_mapping_and_cvd():
    assert orderflow.exchange_symbol({"label": "BTCUSD"}, {"assetClass": "crypto"}) == "BTCUSDT"
    assert orderflow.exchange_symbol({"label": "XBT/USD"}, {"feed": {"source": "kraken", "symbol": "XBTUSD"}}) == "BTCUSDT"
    assert orderflow.exchange_symbol({"label": "ETH"}, {}) is None            # bare token, not marked crypto
    assert orderflow.exchange_symbol({"label": "EURUSD"}, {}) is None
    assert orderflow.exchange_symbol({"label": "x"}, {"feed": {"source": "bybit", "symbol": "spot:SOLUSDT"}}) == "SOLUSDT"
    # price makes a higher high while CVD makes a lower high -> bearish divergence
    pts = [(i, 100 + i * 0.1, 5.0) for i in range(20)] + [(20 + i, 102 + i * 0.1, -4.0) for i in range(20)]
    cv = orderflow._cvd(pts)
    assert cv["divergence"] == "bearish" and cv["slope"] < 0
    b = orderflow._band([["100", "50"], ["99.9", "40"], ["90", "999"]], [["100.1", "10"], ["100.2", "10"]])
    assert b["imbalance"] > 0.5 and b["depthLevels"] == 4                  # 90 is outside the ±0.5% band


def test_flow_feeds_book_check_and_warnings():
    cs = make_candles(900, seed=11)
    flow = {"source": "test", "book": None, "funding": {"rate": 0.001}, "cvd": {"slope": 10.0, "divergence": None, "bars": 20}}
    p = build_plan(cs, 60, Settings(), flow=flow)
    if p["direction"]:
        bk = next(c for c in p["checks"] if c["key"] == "book")
        assert bk["ok"] is not None                                           # CVD makes the check available
        assert any("Funding" in w for w in p["warnings"])
        assert p["flow"]["funding"]["rate"] == 0.001


# ---------------------------------------------------------------- market context
def test_context_cot_and_instrument_warnings():
    raw = []
    for wk in range(10):
        d = f"2026-{1 + wk // 4:02d}-{1 + (wk % 4) * 7:02d}T00:00:00.000"
        raw.append({"cftc_contract_market_code": "099741", "report_date_as_yyyy_mm_dd": d, "market_and_exchange_names":
                    "EURO FX - CHICAGO MERCANTILE EXCHANGE", "noncomm_positions_long_all": str(1000 + wk * 100),
                    "noncomm_positions_short_all": "1000", "open_interest_all": "5000"})
    cot = context.cot_rows(raw)
    assert cot["EUR"]["index"] == 100 and cot["EUR"]["change"] == 100 and cot["EUR"]["market"] == "Euro Fx"
    assert context.exposure_assets("USDJPY", []) == [("USD", 1), ("JPY", -1)]
    assert context.exposure_assets("XAUUSD", []) == [("GOLD", 1)]
    dxy = context.market_row("DXY", [{"t": i, "c": 100 + i * 0.2} for i in range(30)])
    assert dxy["trend"] == "up"
    old = dict(context._state)
    try:
        context._state.update(loaded=True, cot=cot, cotT=time.time(), markets={"DXY": dxy}, marketsT=time.time())
        r = context.for_instrument("EURUSD", ["EUR", "USD"], "LONG")
        assert any("COT" in w for w in r["warnings"]) and any("Dollar index" in w for w in r["warnings"])
        assert not any("COT" in w for w in context.for_instrument("EURUSD", ["EUR", "USD"], "SHORT")["warnings"])
    finally:
        context._state.update(old)


# ---------------------------------------------------------------- news reaction
def test_news_reaction_measures_moves_in_atr():
    cs = []
    t0 = utc(2026, 3, 2, 0)
    for i in range(400):
        p = 100 + (5 if i >= 200 else 0)                                    # a 5-point jump at the release
        cs.append({"t": t0 + i * 15 * MIN, "o": p, "h": p + 0.5, "l": p - 0.5, "c": p})
    ev = [{"t": t0 + 200 * 15 * MIN, "currency": "USD", "title": "CPI m/m", "impact": "High", "forecast": "0.2%", "actual": "0.4%"}]
    r = newsreact.reactions(cs, 900, ev, ["USD"])
    g = r["byEvent"][0]
    assert g["title"] == "CPI m/m" and g["count"] == 1
    assert g["1h"]["avgAbsMove"] > 4 and g["1h"]["upPct"] == 100
    assert g["surpriseAgreementPct"] == 100
    assert newsreact.reactions(cs, 900, ev, ["EUR"])["byEvent"] == []


# ---------------------------------------------------------------- exposure & tilt
def test_currency_exposure_netting():
    assert legs("EURUSD") == [("EUR", 1), ("USD", -1)]
    assert legs("BTCUSDT") == [("BTC", 1), ("USD", -1)]
    assert legs("NSE:RELIANCE") == [("RELIANCE", 1)]
    open_ = [{"id": 1, "label": "EURUSD", "direction": "LONG", "risk_amount": 150}]
    usd = next(r for r in exposure(open_, 10_000) if r["asset"] == "USD")
    assert usd["netPct"] == -1.5
    blk, _ = exposure_check(open_, 10_000, {"label": "GBPUSD", "direction": "LONG", "risk": 100}, 2.0)
    assert blk and "USD" in blk[0]
    blk, notes = exposure_check(open_, 10_000, {"label": "USDJPY", "direction": "LONG", "risk": 100}, 2.0)
    assert not blk and any("Offsets" in n for n in notes)


def test_tilt_detection_locks_after_revenge_and_size_up():
    now = int(time.time() * 1000)
    base = {"status": "closed", "emotion_before": "calm", "followed_plan": 1, "mistakes": [], "r": 0, "direction": "LONG"}
    ts = [
        {**base, "id": 1, "label": "EURUSD", "opened_t": now - 300 * MIN, "closed_t": now - 290 * MIN, "pnl": 50, "risk_amount": 100},
        {**base, "id": 2, "label": "EURUSD", "opened_t": now - 200 * MIN, "closed_t": now - 60 * MIN, "pnl": -100, "risk_amount": 100},
        {**base, "id": 3, "label": "EURUSD", "opened_t": now - 55 * MIN, "closed_t": None, "pnl": None, "risk_amount": 300,
         "status": "open"},
    ]
    flags = trade_flags(ts, {})
    assert "revenge" in flags[3] and "size-up after loss" in flags[3]
    t = tilt_status(ts, {}, now)
    assert t["level"] == "high" and t["lockUntil"] > now
    st = desk_status({"balance": 10_000, "riskPct": 1, "maxOpenTrades": 5, "maxOpenRiskPct": 50}, ts, now)
    assert not st["canTrade"] and any("Tilt" in r for r in st["reasons"])


# ---------------------------------------------------------------- walk-forward validation
def _synthetic_candidates(n=400, seed=1):
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        checks = {k: rnd.random() < 0.6 for k in W}
        win = checks["rsi"] if rnd.random() < 0.9 else not checks["rsi"]   # RSI is the real edge here
        r = 2.0 if win else -1.0
        out.append({"t": i * 10, "closedT": i * 10 + 5, "checks": checks, "score": 0, "rGross": r, "rNet": r - 0.05,
                    "status": "win" if win else "loss"})
    return out


def test_walk_forward_tunes_out_of_sample():
    by = {"A": _synthetic_candidates(seed=1), "B": _synthetic_candidates(seed=2)}
    res = validate.walk_forward(by, folds=4)
    assert res["tunedWeights"]["rsi"] >= W["rsi"]
    oos = res["outOfSample"]
    assert oos["tuned"]["avgR"] > oos["current"]["avgR"]
    assert len(res["folds"]) == 3 and res["calibration"][0]["band"] == "0-55"
    edge = next(e for e in res["checkEdges"] if e["key"] == "rsi")
    assert edge["edge"] > 1


def test_collect_charges_costs():
    cs = make_candles(700, seed=4)
    cands = validate.collect(cs, 60, Settings(), 1.5, evals=200, step=10, fee_pct=0.05, slip_pct=0.01)
    for c in cands:
        assert c["rNet"] < c["rGross"] and c["costR"] > 0


# ---------------------------------------------------------------- practice, review
def test_practice_reveal_scores_user_and_engine():
    cs = make_candles(800, seed=9)
    ses = practice.new_session(1, len(cs), seed=1)
    rv = practice.reveal(cs, ses["i"], 60, Settings(), 2.0, "LONG")
    assert rv["user"]["choice"] == "LONG" and rv["user"]["stop"] < rv["price"] < rv["user"]["target"]
    assert rv["engine"]["action"] in ("LONG", "SHORT", "SKIP") and rv["forward"]
    s = practice.tally([{"choice": "LONG", "engineAction": "SKIP", "agree": False, "userR": -1.0, "engineR": 0.0}])
    assert s["userR"] == -1 and s["agreementPct"] == 0


def test_weekly_review_flags_rule_breaks():
    start = review.week_start(utc(2026, 3, 4, 12))
    base = {"status": "closed", "emotion_before": "calm", "followed_plan": 1, "mistakes": [], "setup": "OB retest",
            "direction": "LONG", "plan_verdict": "TAKE"}
    ts = [
        {**base, "id": 1, "label": "EURUSD", "opened_t": start + 3600_000 * 13, "closed_t": start + 3600_000 * 14, "pnl": -100, "r": -1, "risk_amount": 100},
        {**base, "id": 2, "label": "EURUSD", "opened_t": start + 3600_000 * 14 + 5 * MIN, "closed_t": start + 3600_000 * 16,
         "pnl": -150, "r": -1, "risk_amount": 150, "followed_plan": 0, "emotion_before": "revenge", "mistakes": ["chased entry"]},
        {**base, "id": 3, "label": "GBPUSD", "opened_t": start + 86400_000 + 3600_000 * 13, "closed_t": start + 86400_000 * 2,
         "pnl": 200, "r": 2, "risk_amount": 100, "setup": "Sweep"},
    ]
    ev = [{"t": start + 86400_000 + 3600_000 * 13 + 10 * MIN, "currency": "USD", "title": "CPI m/m", "impact": "High"}]
    w = review.weekly(ts, [], {"newsBeforeMin": 30, "newsAfterMin": 15}, start, ev)
    assert w["overall"]["trades"] == 3
    br = {b["id"]: b["breaks"] for b in w["ruleBreaks"]}
    assert "broke own plan" in br[2] and "revenge" in br[2] and "traded while revenge" in br[2]
    assert any("CPI" in x for x in br[3])
    assert {g["name"] for g in w["bySetup"]} == {"OB retest", "Sweep"}
    assert w["best"]["id"] == 3 and w["summary"]


# ---------------------------------------------------------------- API
def _import_instrument(cl, label="V3 test", n=900):
    rows = "\n".join(f"{c['t']},{c['o']},{c['h']},{c['l']},{c['c']},100" for c in make_candles(n, seed=12))
    r = cl.post("/api/import", json={"label": label, "csv": "time,open,high,low,close,volume\n" + rows})
    assert r.status_code == 200, r.text
    return r.json()["instrumentId"]


def test_api_v3_endpoints():
    cl = TestClient(app)
    iid = _import_instrument(cl)
    # manual calendar events (e.g. RBI)
    t = int(time.time() * 1000) + 3600_000
    assert cl.post("/api/calendar/events", json={"t": t, "currency": "inr", "title": "RBI policy rate", "impact": "High"}).status_code == 200
    evs = cl.get("/api/calendar/events?source=manual").json()
    assert evs[0]["currency"] == "INR"
    cal = cl.get("/api/calendar?currencies=INR").json()
    assert any(e["title"] == "RBI policy rate" for e in cal["events"])
    assert cl.delete(f"/api/calendar/events/{evs[0]['id']}").status_code == 200
    # news reaction / context / order flow (disabled in tests)
    assert "byEvent" in cl.get(f"/api/instruments/{iid}/news-reaction").json()
    assert cl.get(f"/api/instruments/{iid}/orderflow").json()["available"] is False
    assert cl.get("/api/context").json()["enabled"] is False
    # weights
    assert cl.put("/api/weights", json={"weights": {"rsi": 30}}).json()["weights"]["rsi"] == 30
    assert cl.get("/api/validation/latest").json()["weights"]["rsi"] == 30
    cl.delete("/api/weights")
    assert cl.get("/api/validation/latest").json()["weights"] is None
    # validation job
    job = cl.post("/api/validation/run", json={"instrumentIds": [iid], "evals": 150, "step": 15, "folds": 2}).json()
    for _ in range(300):
        j = cl.get(f"/api/jobs/{job['id']}").json()
        if j["state"] != "running":
            break
        time.sleep(0.1)
    assert j["state"] == "done", j.get("error")
    assert "outOfSample" in j["result"] and j["result"]["perInstrument"][0]["id"] == iid
    # practice
    ses = cl.post("/api/practice/start", json={"instrumentId": iid, "seed": 3}).json()
    assert len(ses["candles"]) == practice.SHOW
    sid = ses["session"]["id"]
    rv = cl.post(f"/api/practice/{sid}/answer", json={"choice": "SKIP"}).json()
    assert rv["score"]["rounds"] == 1 and rv["user"]["r"] == 0
    assert cl.post(f"/api/practice/{sid}/answer", json={"choice": "LONG"}).status_code == 409
    nxt = cl.post(f"/api/practice/{sid}/next").json()
    assert nxt["session"]["i"] > ses["session"]["i"] or nxt["session"]["answered"] is False
    # review, scanner watchlists, portfolio (no holdings -> no network)
    assert "summary" in cl.get("/api/review/weekly").json()
    wls = cl.get("/api/scanner/watchlists").json()
    assert len(wls) >= 3 and all(len(w["symbols"]) <= 60 for w in wls)
    bad = {**wls[0], "sec": 7}
    assert cl.put("/api/scanner/watchlists", json=[bad]).status_code == 422
    pf = cl.get("/api/portfolio").json()
    assert pf["holdings"] == [] and pf["settings"]["maxPositionPct"] == 15
    # desk exposes exposure + tilt
    desk = cl.get("/api/risk").json()
    assert "exposure" in desk and "tilt" in desk


def test_dcf_grid():
    from app import fundamentals as fa
    g = fa.dcf_grid(100.0, 0.10, {"discountRatePct": 12, "terminalGrowthPct": 3}, 0.0, 10.0, 150.0)
    assert len(g["rows"]) == 5 and len(g["growthsPct"]) == 5
    v = [[c["value"] for c in r["cells"]] for r in g["rows"]]
    assert v[0][2] > v[-1][2]          # lower discount rate -> higher value
    assert v[2][-1] > v[2][0]          # higher growth -> higher value
