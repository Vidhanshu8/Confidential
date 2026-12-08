"""Manipulation guards: hunt-proof stops, spoofing filter, spike / thin-market / gap / circuit guards, live spreads."""
import math
from datetime import datetime, timedelta, timezone

from app import guard, main, orderflow, spreads
from app.analysis import Settings
from app.guard import anomalies, circuit, gap_risk, hunt_proof_stop, liquidity, market_kind, min_turnover_for, round_step
from app.plan import build_plan

from .test_backend import make_candles

MIN = 60_000


def test_round_step_scales_with_volatility():
    assert math.isclose(round_step(0.0008), 0.005)     # EURUSD 15m
    assert round_step(200) == 1000                     # BTC 15m
    assert round_step(30) == 100                       # NIFTY 15m
    assert round_step(0) == 0


def test_stop_gets_buffer_and_skips_stop_pools():
    # long at 103, structure low 100.1, ATR 1: buffer 0.3 -> 99.8; equal lows at 99.7 sit just beyond -> 99.4;
    # the round number 100 (step 5) is above 99.4 + buffer, so it's no threat.
    hp = hunt_proof_stop(103, 100.1, True, 1.0, [(99.7, "equal lows"), (95.0, "PDL")], 0.3)
    assert math.isclose(hp["stop"], 99.4) and hp["avoided"] == ["equal lows"]
    # short mirror, with a spread wider than the ATR buffer
    hs = hunt_proof_stop(97, 99.9, False, 1.0, [], 0.3, spread=0.2)
    assert math.isclose(hs["buffer"], 0.6) and math.isclose(hs["stop"], 100.6)  # 99.9 + 0.6 = 100.5 sits on 100 + buffer: pushed past it
    assert hs["avoided"] == ["round number 100"]


def test_stop_never_moves_closer():
    for raw in (100.0, 100.2, 100.45, 99.95):
        hp = hunt_proof_stop(103, raw, True, 1.0, [(raw + 0.1, "equal lows"), (raw - 0.2, "PDL")], 0.3)
        assert hp["stop"] <= raw - 0.3 + 1e-12


def test_plan_reports_stop_plan_and_guards():
    p = build_plan(make_candles(1500), 60, Settings(), 2.0)
    if p["direction"]:
        sp = p["stopPlan"]
        d = 1 if p["direction"] == "LONG" else -1
        assert (sp["structure"] - p["stop"]) * d >= sp["buffer"] - 1e-9 or (p["entry"] - p["stop"]) * d > 0
        assert p["guards"]["kind"] == "other" and "liquidity" in p["guards"]


def _quiet(n=300, v=100.0):
    return [{"t": i * MIN, "o": 100.0, "h": 100.5, "l": 99.5, "c": 100.0 + (0.01 if i % 2 else 0), "v": v * (1 + (i % 7) / 10)}
            for i in range(n)]


def test_unexplained_spike_blocks_and_news_explains_it():
    cs = _quiet()
    cs[-3] = {**cs[-3], "h": 104.0, "c": 103.5, "v": 1e6}
    an = anomalies(cs, 60)
    assert an["spike"] and an["spike"]["barsAgo"] == 2 and not an["spike"]["news"]
    assert anomalies(cs, 60, [cs[-3]["t"] + 5 * MIN])["spike"]["news"]
    assert anomalies(_quiet(), 60)["spike"] is None


def test_abnormal_wick():
    cs = _quiet()
    cs[-1] = {**cs[-1], "l": 95.0}
    w = anomalies(cs, 60)["wick"]
    assert w and w["side"] == "lower" and w["wickAtr"] >= 3


def test_thin_market_by_turnover_and_dead_candles():
    cs = _quiet(v=10.0)                                     # ~100 x 10 x 1440 bars/day ~ 1.6M/day at most
    assert liquidity(cs, 60, 50_000_000)["thin"]
    assert not liquidity(cs, 60, 1_000)["thin"]
    dead = [{**x, "h": x["c"], "l": x["c"], "o": x["c"]} for x in cs]
    assert liquidity(dead, 60, None)["thin"]


def test_gap_risk_and_circuit():
    cs, t = [], 0
    for day in range(10):
        for i in range(10):
            o = 100 + day * 3 if i == 0 else cs[-1]["c"]    # each session opens 3 above the previous close
            cs.append({"t": t, "o": o, "h": o + 0.2, "l": o - 0.2, "c": o})
            t += 3600_000
        t += 14 * 3600_000                                  # overnight break
    gr = gap_risk(cs, 3600)
    assert gr["count"] == 9 and math.isclose(gr["p90"], 3.0)
    ist = timezone(timedelta(hours=5, minutes=30))
    t0 = int(datetime(2026, 3, 2, 10, tzinfo=ist).timestamp() * 1000)
    day2 = int(datetime(2026, 3, 3, 10, tzinfo=ist).timestamp() * 1000)
    c = [{"t": t0, "o": 100, "h": 100, "l": 100, "c": 100.0}, {"t": day2, "o": 109, "h": 110, "l": 109, "c": 109.9}]
    cb = circuit(c)
    assert cb["band"] == 10 and cb["at"] and cb["near"]
    assert not circuit([c[0], {**c[1], "c": 103.0}])["near"]


def test_market_kind_and_turnover_rules():
    rules = {"minTurnoverUsd": 1e6, "minTurnoverInr": 5e7}
    nse = {"feed": {"source": "yahoo", "symbol": "SUZLON.NS"}}
    assert market_kind("SUZLON.NS", nse) == "india_stock" and min_turnover_for("india_stock", nse, rules) == 5e7
    assert market_kind("^NSEI NIFTY 50", {"feed": {"source": "yahoo", "symbol": "^NSEI"}}) == "india_index"
    bn = {"feed": {"source": "binance", "symbol": "PEPEUSDT"}}
    assert market_kind("PEPEUSDT", bn) == "crypto" and min_turnover_for("crypto", bn, rules) == 1e6
    mt5 = {"feed": {"source": "mt5", "symbol": "EURUSDm"}, "assetClass": "forex"}
    assert market_kind("EURUSDm", mt5) == "fx" and min_turnover_for("fx", mt5, rules) is None
    assert min_turnover_for("other", {"feed": {"source": "yahoo", "symbol": "VOD.L"}}, rules) is None  # pence-quoted


def test_spoof_filter_ages_walls_and_logs_pulls():
    orderflow._walls.pop("TESTUSDT", None)
    orderflow._pulled.pop("TESTUSDT", None)

    def book(walls_bid):
        b = [[100.0 - i * 0.01, 1.0] for i in range(40)]
        for p, q in walls_bid:
            b = [[x, q if math.isclose(x, p) else y] for x, y in b]
        a = [[100.02 + i * 0.01, 1.0] for i in range(40)]
        return orderflow._band(b, a)

    t = 1_000.0
    for k in range(3):                                         # a 50-lot bid at 99.9 rests for 30 s
        bk = book([(99.9, 50.0)])
        orderflow.track_walls("TESTUSDT", bk, t + 15 * k)
    w = bk["bidWalls"][0]
    assert w["persistent"] and w["ageS"] == 30 and bk["imbalanceReal"] is not None
    bk = book([(99.8, 60.0)])                                  # 99.9 vanishes untouched, a fresh wall appears
    orderflow.track_walls("TESTUSDT", bk, t + 45)
    assert bk["spoof"]["pulledBid"] == 1
    assert not bk["bidWalls"][0]["persistent"]
    assert bk["imbalanceReal"] < bk["imbalance"]               # the unproven wall doesn't count


def test_spread_samples_and_rollover():
    iid = 990_001
    spreads._samples.pop(iid, None)
    spreads._cache.pop(iid, None)
    for i in range(25):
        spreads.record(iid, i, 0.01)
    r = spreads._from_samples(iid, 0.035, "test")
    assert math.isclose(r["ratio"], 3.5)
    ny_roll = datetime(2026, 3, 4, 22, 5, tzinfo=timezone.utc)   # 17:05 New York (EST)
    assert spreads.rollover_window(int(ny_roll.timestamp() * 1000))
    assert spreads.rollover_window(int((ny_roll + timedelta(hours=2)).timestamp() * 1000)) is None
    fri = int(datetime(2026, 3, 6, 18, tzinfo=timezone.utc).timestamp() * 1000)
    assert spreads.weekend_risk(fri, "fx") and spreads.weekend_risk(fri, "crypto") is None


def test_wide_spread_puts_plan_on_hold(monkeypatch):
    monkeypatch.setattr(main.spreads, "check", lambda *a, **k: {"currentPct": 0.03, "normalPct": 0.01, "ratio": 3.0,
                                                                   "source": "test"})
    monkeypatch.setattr(main, "latest_book", lambda i: None)
    monkeypatch.setattr(main, "spec_of", lambda inst: {})
    p = {"verdict": "TAKE", "direction": "LONG", "score": 80, "blockers": [], "warnings": [], "headline": ""}
    main.apply_market_guards(p, {"id": 1, "key": "EURUSD", "label": "EUR/USD"}, {"maxSpreadX": 2.0})
    assert p["verdict"] == "NO TRADE" and "3.0x its normal" in p["blockers"][0]
    q = {**p, "verdict": "TAKE", "blockers": [], "warnings": []}
    main.apply_market_guards(q, {"id": 1, "key": "EURUSD", "label": "EUR/USD"}, {"maxSpreadX": 4.0})
    assert q["verdict"] == "TAKE" and any(w.startswith("Spread is 3.0x") for w in q["warnings"])


# ---------------------------------------------------------------- stop-buffer study
def _cand(t, r, score=80):
    return {"t": t, "closedT": t + 1, "checks": {"htf": True}, "score": score, "rNet": r, "rGross": r, "costR": 0.0,
            "status": "win" if r > 0 else "loss", "direction": "LONG", "rr": 2.0}


def test_stop_study_recommends_only_with_out_of_sample_proof():
    from app import validate
    w = {**validate.W}
    wide = [_cand(t, 0.5) for t in range(0, 200, 2)]              # 100 steady winners at 0.5 ATR
    tight = [_cand(t, -0.2 if t % 4 else 0.3) for t in range(0, 200, 2)]
    st = validate.stop_study({0.3: tight, 0.5: wide}, 0.3, w, folds=4)
    assert st["best"] == 0.5 and st["recommend"] == 0.5 and st["outOfSample"]["picked"]["trades"] >= 30
    few = validate.stop_study({0.3: tight[:10], 0.5: wide[:10]}, 0.3, w, folds=4)
    assert few["recommend"] is None and "out-of-sample trades" in few["reason"]
    same = validate.stop_study({0.3: wide, 0.5: tight}, 0.3, w, folds=4)
    assert same["recommend"] is None and "already the best" in same["reason"]
    assert validate.stop_study({0.3: [], 0.5: []}, 0.3, w)["recommend"] is None


def test_instrument_stop_buffer_overrides_account():
    spec = {"feed": {"source": "yahoo", "symbol": "EURUSD=X"}, "assetClass": "forex"}
    assert guard.opts_for("EURUSD", spec, {"stopBufferAtr": 0.3})["stopBufferAtr"] == 0.3
    assert guard.opts_for("EURUSD", {**spec, "stopBufferAtr": 0.1}, {"stopBufferAtr": 0.3})["stopBufferAtr"] == 0.1


def test_stop_buffer_endpoint_keeps_spec_and_lab_runs_study():
    import time as _t
    from fastapi.testclient import TestClient
    from .test_v3 import _import_instrument
    cl = TestClient(main.app)
    iid = _import_instrument(cl, "Stop study test")
    cl.put(f"/api/instruments/{iid}/spec", json={"assetClass": "forex", "lotSize": 1, "multiplier": 1, "feePct": 0.01})
    assert cl.put(f"/api/instruments/{iid}/stop-buffer", json={"stopBufferAtr": 0.2}).json()["stopBufferAtr"] == 0.2
    spec = main.db.get_spec(main.db.get_instrument(iid))
    assert spec["stopBufferAtr"] == 0.2 and spec["feePct"] == 0.01 and spec["assetClass"] == "forex"
    job = cl.post("/api/validation/run", json={"instrumentIds": [iid], "evals": 150, "step": 15, "folds": 2,
                                               "tuneStops": True}).json()
    for _ in range(600):
        j = cl.get(f"/api/jobs/{job['id']}").json()
        if j["state"] != "running":
            break
        _t.sleep(0.1)
    assert j["state"] == "done", j.get("error")
    row = j["result"]["perInstrument"][0]
    assert row["stopBufferAtr"] == 0.2 and set(row["stopStudy"]["buffers"]) == {"0.1", "0.2", "0.3", "0.5"}
    assert j["done"] == j["total"] or j["total"] >= j["done"]
    assert cl.put(f"/api/instruments/{iid}/stop-buffer", json={"stopBufferAtr": None}).status_code == 200


# ---------------------------------------------------------------- managed exits
def _bars(path, t0=1):
    return [{"t": t0 + i, "o": a, "h": max(a, b) + 0.01, "l": min(a, b) - 0.01, "c": b}
            for i, (a, b) in enumerate(zip(path, path[1:]))]


def test_managed_exit_paths():
    from app.plan import evaluate_managed
    # long 100, stop 99, TP1 101 (1R), TP2 103 (3R)
    loss = evaluate_managed("LONG", 0, 99, 101, 103, 100, _bars([100, 99.5, 98.5]))
    assert loss["r"] == -1.0
    full = evaluate_managed("LONG", 0, 99, 101, 103, 100, _bars([100, 100.5, 101.2, 102, 103.2]))
    assert math.isclose(full["r"], 0.5 * 1 + 0.5 * 3)
    be = evaluate_managed("LONG", 0, 99, 101, 103, 100, _bars([100, 101.2, 100.5, 99.9]))
    assert math.isclose(be["r"], 0.5) and be["status"] == "win"            # half banked, rest out at breakeven
    stale = evaluate_managed("LONG", 0, 99, 101, 103, 100, _bars([100] + [100.1, 100.2] * 15), time_stop=20)
    assert stale["status"] == "expired" and abs(stale["r"]) < 0.3            # time stop: never got half-way to TP1
    short = evaluate_managed("SHORT", 0, 101, 99, 97, 100, _bars([100, 99.5, 98.8, 98, 96.8]))
    assert math.isclose(short["r"], 2.0)


# ---------------------------------------------------------------- live forward test
def _live_series(n=400, sec=60, end_ms=None):
    import time as _t
    end = end_ms or int(_t.time() * 1000) // (sec * 1000) * sec * 1000
    cs = make_candles(n, seed=21)
    return [{**c, "t": end - (n - 1 - i) * sec * 1000} for i, c in enumerate(cs)]


def test_forward_only_opens_on_live_data_and_enters_next_open(monkeypatch):
    from app import db, forward
    monkeypatch.setattr(forward, "_last", {})
    cl_iid = db.upsert_instrument("fwd-test", "FWD test", "test", "", 60)
    db.fwd_clear(cl_iid)
    inst = {"id": cl_iid, "candle_sec": 60, "label": "FWD test"}
    cs = _live_series()
    px = cs[-1]["c"]
    plan = {"verdict": "TAKE", "direction": "LONG", "score": 80, "entry": px, "stop": px - 1, "tp1": px + 1,
            "tp2": px + 3, "target": px + 2}
    now = cs[-1]["t"] + 60_000
    # stale history (an import of old data) never opens shadow trades
    old = [{**c, "t": c["t"] - 30 * 86_400_000} for c in cs]
    assert forward.step(inst, old, now, lambda b: plan, 0.01, True)["opened"] == 0
    # news blackout / blown spread: no new entries
    assert forward.step(inst, cs, now, lambda b: plan, 0.01, False)["opened"] == 0
    forward._last.clear()
    r = forward.step(inst, cs, now, lambda b: plan, 0.01, True)
    assert r["opened"] == len(forward.VARIANT_BUFFERS) * 2
    assert forward.step(inst, cs, now, lambda b: plan, 0.01, True)["opened"] == 0      # same candle: nothing new
    # next candle opens at px + 0.2 and runs to the target
    nxt = [{"t": cs[-1]["t"] + 60_000, "o": px + 0.2, "h": px + 0.5, "l": px + 0.1, "c": px + 0.4},
           {"t": cs[-1]["t"] + 120_000, "o": px + 0.4, "h": px + 3.5, "l": px + 0.3, "c": px + 3.2}]
    forward.step(inst, cs + nxt, now + 120_000, lambda b: {**plan, "verdict": "NO TRADE"}, 0.01, True)
    rows = db.fwd_trades(cl_iid)
    tgt = next(r for r in rows if r["exits"] == "target")
    man = next(r for r in rows if r["exits"] == "managed")
    assert tgt["entry"] == px + 0.2 and tgt["status"] == "win"
    assert math.isclose(tgt["r_gross"], (px + 2 - (px + 0.2)) / 1.2)               # R measured from the real fill
    assert man["status"] == "win" and tgt["r_net"] < tgt["r_gross"]
    s = forward.summary(lambda iid: "0.3|managed", cl_iid)
    assert s["overall"]["0.3|target"]["closed"] == 1 and s["perInstrument"][0]["recommendation"]["variant"] is None
    assert "Collecting live results" in s["perInstrument"][0]["recommendation"]["reason"]


def test_forward_void_when_next_open_gaps_past_stop(monkeypatch):
    from app import forward
    tr = {"plan_t": 100, "direction": "LONG", "status": "pending", "entry": None, "entry_t": None, "stop": 99.0,
          "tp1": 101.0, "tp2": 103.0, "target": 102.0, "exits": "target", "fee_pct": 0.0}
    upd = forward.grade(tr, [{"t": 160, "o": 98.5, "h": 99, "l": 98, "c": 98.7}])
    assert upd["status"] == "void"


def test_forward_recommendation_needs_live_sample():
    from app import forward
    good = {"closed": 40, "avgR": 0.3, "totalR": 12.0}
    meh = {"closed": 35, "avgR": 0.05, "totalR": 1.75}
    assert forward._recommend({"0.3|managed": meh, "0.1|target": good}, "0.3|managed")["variant"] == "0.1|target"
    assert forward._recommend({"0.3|managed": {**meh, "closed": 12}, "0.1|target": good}, "0.3|managed")["variant"] is None
    assert forward._recommend({"0.3|managed": meh, "0.1|target": {**good, "closed": 10}}, "0.3|managed")["variant"] is None

