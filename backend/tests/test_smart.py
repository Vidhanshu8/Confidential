"""Smarter, faster plan engine: tail resampling, live-zone SMC, cost-aware R:R, evidence, headwinds, plan cache."""
import random

from app import main
from app.analysis import Settings
from app.mtf import resample
from app.plan import build_plan, resample_tail

from .test_backend import make_candles


def _gappy(n=6000, seed=3):
    """1-minute candles with weekend-like and random gaps."""
    rnd, out, t, p = random.Random(seed), [], 1_700_000_000_000, 100.0
    for i in range(n):
        t += 60_000 * (1 if rnd.random() > 0.01 else rnd.randint(2, 3000))
        o = p
        p = max(1.0, p + rnd.gauss(0, 0.3))
        out.append({"t": t, "o": o, "h": max(o, p) + 0.1, "l": min(o, p) - 0.1, "c": p})
    return out


def test_resample_tail_matches_full_resample():
    for cs in (make_candles(3000), _gappy()):
        for tf in (300, 900, 3600, 14400):
            for bars in (50, 600):
                assert resample_tail(cs, 60, tf, bars) == resample(cs, tf)[-bars:], (tf, bars)


def test_cost_gate_reports_costs_and_blocks_thin_rr():
    cs = make_candles(1500)
    s = Settings()
    free = build_plan(cs, 60, s, 2.0)
    assert free["costs"] is None
    p = build_plan(cs, 60, s, 2.0, fee_pct=0.05)
    assert p["costs"]["feePct"] == 0.05 and p["costs"]["costR"] >= 0
    if p["rr"]:
        assert abs(p["costs"]["netRR"] - (p["rr"] - p["costs"]["costR"])) < 1e-9
    # absurd costs can never yield an actionable plan
    heavy = build_plan(cs, 60, s, 2.0, fee_pct=5.0)
    assert heavy["verdict"] not in ("TAKE", "CONSIDER")


def _plan(verdict="TAKE", score=80, warnings=None, vol="normal"):
    return {"verdict": verdict, "score": score, "direction": "LONG", "blockers": [], "warnings": warnings or [],
            "headline": "", "news": {"upcoming": []}, "regime": {"vol": vol}}


def test_evidence_downgrades_losing_band(monkeypatch):
    rows = [{"score": 75, "r": -0.5, "instrument_id": 1, "status": "loss"}] * 25
    monkeypatch.setattr(main, "graded_plans", lambda: rows)
    p = _plan()
    main.apply_judgement(p, {"id": 1})
    assert p["rawVerdict"] == "TAKE" and p["verdict"] == "NO TRADE"
    assert p["evidence"]["source"].endswith("this instrument") and p["evidence"]["avgR"] == -0.5
    assert any("score band 70-85" in b for b in p["blockers"])


def test_evidence_needs_enough_samples(monkeypatch):
    monkeypatch.setattr(main, "graded_plans", lambda: [{"score": 75, "r": -1.0, "instrument_id": 1}] * 5)
    monkeypatch.setattr(main.db, "kv_get", lambda k: None)
    p = _plan()
    main.apply_judgement(p, {"id": 1})
    assert p["verdict"] == "TAKE" and p["evidence"]["avgR"] is None and p["evidence"]["needed"] == 30


def test_two_headwinds_downgrade_take(monkeypatch):
    monkeypatch.setattr(main, "graded_plans", lambda: [])
    monkeypatch.setattr(main.db, "kv_get", lambda k: None)
    one = _plan(vol="high")
    main.apply_judgement(one, {"id": 1})
    assert one["verdict"] == "TAKE" and one["headwinds"] == ["volatility in the top 20%"]
    two = _plan(vol="high", warnings=["Funding is stretched: longs crowded"])
    main.apply_judgement(two, {"id": 1})
    assert two["verdict"] == "CONSIDER" and len(two["headwinds"]) == 2


def test_journal_logs_raw_verdict(monkeypatch):
    logged = []
    monkeypatch.setattr(main.db, "open_plan", lambda i: None)
    monkeypatch.setattr(main.db, "add_plan", lambda i, p: logged.append(p))
    main.update_plan_journal({"id": 1}, [], {"verdict": "NO TRADE", "rawVerdict": "TAKE", "t": 1})
    assert logged and logged[0]["verdict"] == "TAKE"


def test_plan_cache_reuses_until_data_changes(monkeypatch):
    calls = []
    real = main.build_plan
    monkeypatch.setattr(main, "build_plan", lambda *a, **k: calls.append(1) or real(*a, **k))
    monkeypatch.setattr(main, "latest_book", lambda i: None)
    monkeypatch.setattr(main, "spec_of", lambda inst: {"feePct": None})
    main._plan_cache.clear()
    inst = {"id": 99001, "candle_sec": 60, "key": "x", "label": "x"}
    acc = {"minRR": 2.0, "feePct": 0.05, "engine": "classic"}
    cs = make_candles(800)
    a = main.core_plan(inst, cs, acc)
    a["warnings"].append("mutated")          # callers get a copy
    b = main.core_plan(inst, cs, acc)
    assert len(calls) == 1 and "mutated" not in b["warnings"]
    main.core_plan(inst, cs + make_candles(801)[-1:], acc)
    assert len(calls) == 2
    main.core_plan(inst, cs, {**acc, "feePct": 0.2})
    assert len(calls) == 3
