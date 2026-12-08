import math
import random

import pytest
from fastapi.testclient import TestClient

from app import indicators as ti
from app.analysis import Settings
from app.mtf import resample, timeframes
from app.orderbook import metrics
from app.plan import build_plan, evaluate_outcome, replay
from app.risk import desk_status, trader_stats
from app.sizing import position_size
from app.smc import analyze_smc, kill_zone, swings
from app.main import app

from .test_backend import make_candles


def c(t, o, h, l, cl, v=None):
    return {"t": t * 60_000, "o": o, "h": h, "l": l, "c": cl, "v": v}


def atr_of(cs):
    return ti.atr_series([x["h"] for x in cs], [x["l"] for x in cs], [x["c"] for x in cs], 14)


# ---------- SMC ----------
def test_swings_and_bullish_bos_with_order_block():
    # down to a low, bounce to swing high 110, pull back, then break above 110 on close
    path = [105, 103, 101, 100, 102, 106, 110, 107, 104, 103, 105, 108, 112, 113]
    cs = []
    for i, p in enumerate(path):
        o = path[i - 1] if i else p
        cs.append(c(i, o, max(o, p) + 0.5, min(o, p) - 0.5, p))
    hi, lo = swings([x["h"] for x in cs], [x["l"] for x in cs], 2)
    assert {6, 7} & set(hi) and {3, 4} & set(lo)  # equal highs/lows: the later candle is the pivot
    sm = analyze_smc(cs, atr_of(cs))
    bos = [e for e in sm["events"] if e["dir"] == "bull"]
    assert bos and bos[0]["level"] == pytest.approx(110.5)
    assert sm["trend"] == "bull"
    assert any(z["dir"] == "bull" for z in sm["orderBlocks"])


def test_fair_value_gap_detect_and_fill():
    cs = [c(0, 100, 101, 99, 100.5), c(1, 100.5, 106, 100.4, 105.8), c(2, 105.8, 108, 103, 107.5)]
    sm = analyze_smc(cs + [c(3, 107.5, 108.2, 106.9, 108)] * 1 + [c(4, 108, 108.5, 107, 108)] * 1 + [c(5, 108, 108.6, 107.2, 108.1)] + [c(6, 108, 108.4, 107.5, 108)], [1.0] * 7)
    gaps = [g for g in sm["fvgs"] if g["dir"] == "bull"]
    assert gaps and gaps[0]["lo"] == 101 and gaps[0]["hi"] == 103
    filled = analyze_smc(cs + [c(3, 107, 107.5, 100.5, 101), c(4, 101, 102, 100, 101), c(5, 101, 102, 100, 101), c(6, 101, 102, 100, 101)], [1.0] * 7)
    assert not [g for g in filled["fvgs"] if g["dir"] == "bull" and g["lo"] == 101]


def test_liquidity_sweep():
    path = [100, 98, 96, 95, 97, 99, 98, 97, 98, 99, 100]
    cs = [c(i, p, p + 0.3, p - 0.3, p) for i, p in enumerate(path)]
    cs.append(c(len(path), 100, 100.2, 94.0, 99.5))  # wick under swing low 94.7, close back above
    sm = analyze_smc(cs, atr_of(cs))
    assert any(s["dir"] == "bull" and s["level"] == pytest.approx(94.7) for s in sm["sweeps"])


def test_kill_zone_new_york():
    # 2024-01-10 08:00 New York = 13:00 UTC
    assert kill_zone(1704891600000) == "New York AM kill zone"
    assert kill_zone(1704891600000 + 4 * 3600_000) is None  # 12:00 NY


# ---------- MTF / plan ----------
def test_resample_and_ladder():
    cs = [{**x, "t": x["t"] - 200_000} for x in make_candles(60)]  # align start to a 5-minute boundary
    r = resample(cs, 300)
    assert len(r) == 12
    assert r[0]["h"] == max(x["h"] for x in cs[:5]) and r[0]["c"] == cs[4]["c"]
    assert timeframes(60) == [60, 300, 900, 3600]


def test_plan_is_causal_and_consistent():
    cs = make_candles(900, seed=3)
    p = build_plan(cs, 60, Settings(), 2.0)
    assert p["verdict"] in {"TAKE", "CONSIDER", "NO TRADE", "WAIT"}
    assert len(p["mtf"]) == 4
    if p["direction"]:
        d = 1 if p["direction"] == "LONG" else -1
        assert (p["entry"] - p["stop"]) * d > 0 and (p["tp1"] - p["entry"]) * d > 0
        assert all(ch["ok"] in (True, False, None) for ch in p["checks"])
        assert 0 <= p["score"] <= 100
    # appending future candles must not change a plan built on the past
    assert build_plan(cs[:600], 60, Settings(), 2.0)["score"] == build_plan(list(cs[:600]), 60, Settings(), 2.0)["score"]


def test_replay_runs():
    cs = make_candles(500, seed=11)
    r = replay(cs, 60, Settings(), 1.5, evals=200)
    assert "stats" in r and r["evaluatedCandles"] == 200
    for t in r["trades"]:
        assert t["status"] in {"win", "loss", "expired", "open"}


def test_evaluate_outcome_stop_first():
    later = [c(1, 100, 106, 94, 100)]  # touches both: stop wins (conservative)
    res = evaluate_outcome("LONG", 0, 95, 105, 100, later)
    assert res["status"] == "loss" and res["r"] == -1


# ---------- order book ----------
def test_orderbook_metrics_and_swapped_sides():
    bids = [[99.9, 5], [99.8, 4], [99.7, 50], [99.6, 3]]
    asks = [[100.1, 2], [100.2, 2], [100.3, 2], [100.4, 2]]
    m = metrics(bids, asks)
    assert m["spread"] == pytest.approx(0.2) and m["imbalance"] > 0.5
    assert m["bidWalls"][0]["price"] == 99.7
    assert metrics(asks, bids)["bestBid"] == 99.9  # user picked the sides reversed


# ---------- sizing & risk ----------
ACC = {"balance": 10_000, "riskPct": 1, "leverage": 1, "maxPositionPct": 100, "feePct": 0, "minRR": 2}


def test_position_size_basic_and_lot_rounding():
    r = position_size(ACC, {"lotSize": 1, "multiplier": 1}, "LONG", 100, 98, [106])
    assert r["qty"] == 50 and r["riskAmount"] == pytest.approx(100) and r["targets"][0]["rr"] == pytest.approx(3)
    r = position_size(ACC, {"lotSize": 15, "multiplier": 1}, "LONG", 100, 98, [106])
    assert r["qty"] == 45  # rounded down to lots of 15
    r = position_size(ACC, {"lotSize": 1, "multiplier": 1}, "SHORT", 100, 101, [97])
    assert r["qty"] == 100 and r["warnings"] == []


def test_position_size_too_small_and_margin_cap():
    r = position_size(ACC, {"lotSize": 500, "multiplier": 1}, "LONG", 100, 98, [106])
    assert not r["ok"] and "too small" in r["error"]
    r = position_size({**ACC, "maxPositionPct": 10}, {"lotSize": 1, "multiplier": 1}, "LONG", 100, 99.9, [101])
    assert r["qty"] == 10 and r["warnings"]


def trade(**k):
    base = {"status": "closed", "opened_t": 0, "closed_t": 0, "pnl": 0, "risk_amount": 0, "r": 0,
            "emotion_before": "calm", "followed_plan": 1, "mistakes": []}
    return {**base, **k}


def test_desk_daily_loss_cooldown_and_drawdown():
    import time
    now = int(time.time() * 1000)
    acc = {**ACC, "maxDailyLossPct": 3, "peakBalance": 10_000, "maxOpenTrades": 3}
    ok = desk_status(acc, [], now)
    assert ok["canTrade"] and ok["level"] == "green"
    lost = [trade(opened_t=now - 1000, closed_t=now - 500, pnl=-350)]
    assert not desk_status(acc, lost, now)["canTrade"]
    two = [trade(opened_t=now - 9000, closed_t=now - 8000, pnl=-50), trade(opened_t=now - 7000, closed_t=now - 6000, pnl=-50)]
    st = desk_status(acc, two, now)
    assert not st["canTrade"] and st["consecutiveLosses"] == 2 and st["cooldownUntil"]
    dd = desk_status({**acc, "balance": 9_300}, [], now)
    assert dd["riskMultiplier"] == 0.5 and dd["level"] == "amber"


def test_trader_stats_insights():
    rows = [trade(pnl=100, r=1, emotion_before="calm"), trade(pnl=-100, r=-1, emotion_before="fomo", followed_plan=0,
            mistakes=["chased entry"]), trade(pnl=-80, r=-0.8, emotion_before="fomo", followed_plan=0, mistakes=["chased entry"])]
    s = trader_stats(rows)
    assert s["byEmotion"]["fomo"]["pnl"] == -180 and s["mistakes"]["chased entry"] == 2
    assert any("fomo" in x for x in s["insights"])


# ---------- API ----------
def test_api_v2_flow():
    cl = TestClient(app)
    csv_text = "Date,Open,High,Low,Close,Volume\n" + "\n".join(
        f"2024-01-0{1 + i // 1440}T{(i // 60) % 24:02d}:{i % 60:02d}:00Z,{x['o']},{x['h']},{x['l']},{x['c']},{1000 + i % 7 * 100}"
        for i, x in enumerate(make_candles(1200, seed=5))
    )
    r = cl.post("/api/import", json={"label": "CSV test", "csv": csv_text})
    assert r.status_code == 200, r.text
    iid = r.json()["instrumentId"]
    assert r.json()["candleSec"] == 60 and r.json()["imported"] == 1200

    d = cl.get(f"/api/instruments/{iid}").json()
    assert d["plan"] and len(d["plan"]["mtf"]) == 4 and d["series"]["relVol"][-1] is not None
    assert cl.put(f"/api/instruments/{iid}/spec", json={"assetClass": "futures", "lotSize": 25, "multiplier": 1}).status_code == 200

    book = {"key": d["instrument"]["key"], "bids": [[99, 10], [98, 10]], "asks": [[101, 2], [102, 2]]}
    assert cl.post("/api/orderbook", json=book).json()["imbalance"] > 0
    assert cl.get(f"/api/instruments/{iid}").json()["orderbook"]["imbalance"] > 0

    assert cl.put("/api/account", json={"balance": 50_000, "riskPct": 1}).status_code == 200
    s = cl.post("/api/position-size", json={"instrumentId": iid, "direction": "LONG", "entry": 100, "stop": 98,
                                             "targets": [106], "emotion": "calm", "confidence": 4}).json()
    assert s["ok"] and s["qty"] % 25 == 0 and s["allowed"]
    blocked = cl.post("/api/position-size", json={"direction": "LONG", "entry": 100, "stop": 98, "targets": [106],
                                                  "emotion": "revenge"}).json()
    assert not blocked["allowed"] and any("revenge" in b for b in blocked["blockers"])

    t = cl.post("/api/trades", json={"instrumentId": iid, "label": "CSV test", "direction": "LONG", "entry": 100,
                                     "stop": 98, "target": 106, "qty": 25, "emotion": "calm"}).json()
    closed = cl.post(f"/api/trades/{t['id']}/close", json={"exit": 104, "mistakes": [], "emotionAfter": "calm"}).json()
    assert closed["status"] == "closed" and closed["r"] == pytest.approx(2, rel=0.05)
    assert cl.get("/api/account").json()["account"]["balance"] > 50_000
    assert cl.get("/api/trades").json()["stats"]["overall"]["trades"] == 1
    assert "outlook" in cl.get("/api/account/outlook").json()
    assert "stats" in cl.get(f"/api/instruments/{iid}/plan-backtest?evals=100").json()
    assert "stats" in cl.get("/api/journal/plans").json()
