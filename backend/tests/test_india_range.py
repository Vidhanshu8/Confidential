"""India index read: range detection, sweep / breakout entries, the setup lock, and the per-style forward test."""
from datetime import datetime

from app import db, india, indialock, optfwd
from app.indiasetup import entry_setup, scan
from app.options import IST

MIN = 60_000
ATR = 30.0


def ms(h, m, day=8):
    return int(datetime(2026, 12, day, h, m, tzinfo=IST).timestamp() * 1000)


def bars(start, closes, wick=3.0, lows=None, highs=None):
    """1m candles from closes; lows / highs override the wick at given indexes."""
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        lo, hi = min(prev, c) - wick, max(prev, c) + wick
        out.append({"t": start + i * MIN, "o": prev, "h": (highs or {}).get(i, hi), "l": (lows or {}).get(i, lo), "c": c})
        prev = c
    return out


def ranging(start=ms(10, 0), n=60):
    """An hour going back and forth between about 24,305 and 24,370."""
    pat = [24350, 24365, 24355, 24340, 24360, 24330, 24315, 24310, 24325, 24318]   # 5m closes 24360, 24318, ...
    return bars(start, [pat[i % len(pat)] for i in range(n)])


def b5(m1, now):
    return india._closed(m1, 300, now)


def setup(m1, now, direction="LONG", levels=()):
    closed = [c for c in m1 if c["t"] + MIN <= now]
    return entry_setup(direction, b5(closed, now), closed, ATR, list(levels), now)


def test_inside_a_range_there_is_no_market_entry():
    m1 = ranging()
    now = ms(11, 0)
    sc = scan(b5(m1, now), ATR)
    assert sc["box"] and sc["box"]["lo"] < 24310 < 24350 < sc["box"]["hi"]
    s = setup(m1, now)
    assert s["stage"] == "range" and s["plan"] is None and "no market entry" in s["note"]
    assert "Expect the stops below" in s["note"]
    # trending (no range): the market entry stands, even a slow grind that stays inside 2.5 ATR for 40 minutes
    trend = bars(ms(10, 0), [24300 + 6 * i for i in range(60)])
    assert setup(trend, ms(11, 0))["stage"] == "trend"
    grind = bars(ms(10, 0), [24300 + (1.5 * i if i % 5 else 1.5 * i - 4) for i in range(60)])
    closed = [c for c in grind if c["t"] + MIN <= ms(11, 0)]
    assert entry_setup("LONG", b5(closed, ms(11, 0)), closed, ATR, [], ms(11, 0))["stage"] == "trend"
    # index options: a slow grind inside the band is treated as a range (theta), so no market entry there either
    assert entry_setup("LONG", b5(closed, ms(11, 0)), closed, ATR, [], ms(11, 0), rotation=False)["stage"] == "range"


def test_sweep_of_the_low_then_reclaim_then_1m_break_is_the_entry():
    m1 = ranging()
    lo = min(c["l"] for c in m1)
    # 11:00-11:04: a flush below the range low, the 5m candle closes back inside
    flush = bars(ms(11, 0), [24300, 24292, 24296, 24305, 24312], lows={1: lo - 20})
    ext = min(c["l"] for c in flush)
    m1 += flush
    s = setup(m1, ms(11, 6))
    assert s["stage"] == "trigger" and "swept" in s["note"]
    # 11:05-11:08: quiet, then a 1m close above the high of the three before it
    m1 += bars(ms(11, 5), [24311, 24313, 24312, 24322])
    s = setup(m1, ms(11, 9))
    p = s["plan"]
    assert s["stage"] == "ready" and p["kind"] == "sweep" and p["direction"] == "LONG"
    assert p["entry"] == 24322 and p["stop"] < ext == lo - 20 and p["structure"] == ext
    assert p["tp1"] == s["range"]["hi"] and p["rr2"] >= 1.5 and p["tp2"] > p["tp1"]
    # seen 20 minutes later it is a missed entry, not a signal
    assert setup(m1, ms(11, 29))["stage"] == "missed"
    # against the bias (a SHORT read) the same sweep is not an entry
    assert setup(m1, ms(11, 9), direction="SHORT")["stage"] == "range"


def test_breakout_waits_for_the_retest():
    m1 = ranging()
    hi = max(c["h"] for c in m1)
    up = bars(ms(11, 0), [24378 + 3 * i for i in range(10)] + [24410] * 5)    # two 5m closes above the range
    s = setup(m1 + up, ms(11, 15))
    assert s["stage"] == "retest" and s["plan"] is None
    back = bars(ms(11, 15), [24395, 24385, 24378, 24380, 24382], lows={2: hi + 2})   # dips to the edge, holds
    s = setup(m1 + up + back, ms(11, 21))
    assert s["stage"] == "ready" and s["plan"]["kind"] == "breakout" and s["plan"]["stop"] < hi
    # a breakout against the read is no trade
    assert setup(m1 + up, ms(11, 15), direction="SHORT")["stage"] == "against"


def _ib(plan, bias="BULLISH", score=45):
    return {"ok": True, "bias": bias, "score": score, "headline": "read", "plan": dict(plan) if plan else None}


SWEEP = {"direction": "LONG", "kind": "sweep", "entry": 24322.0, "stop": 24285.0, "stopAt": "sweep low 24291.0",
         "risk": 37.0, "tp1": 24363.0, "tp1At": "range high", "tp2": 24420.0, "tp2At": "PDH", "rr1": 1.1, "rr2": 2.6,
         "structure": 24291.0, "triggerT": ms(11, 9), "blockedBy": None}


def test_lock_holds_levels_then_says_stopped_but_valid_then_hunted():
    indialock.clear("NIFTY")
    t0 = ms(11, 10)
    ib = _ib(SWEEP)
    assert indialock.confirm("NIFTY", ib, True, "24300 CE", t0) == "new"
    # the fresh read re-anchors lower and the score dips: the locked levels don't move
    m1 = bars(t0, [24318, 24310, 24305])
    ib = _ib({**SWEEP, "kind": "market", "entry": 24305.0, "stop": 24270.0}, score=28)
    indialock.check("NIFTY", ib, m1, t0 + 3 * MIN)
    assert ib["plan"]["entry"] == 24322.0 and ib["plan"]["stop"] == 24285.0 and ib["lock"]["status"] == "new"
    assert "Levels are fixed" in ib["headline"]
    # 11:15: a wick through the stop, the 5m candle closes back above the sweep low
    m1 += bars(ms(11, 13), [24300, 24296, 24301, 24299, 24304, 24302, 24300], lows={1: 24280.0})
    ib = _ib(None, bias="NEUTRAL", score=5)
    indialock.check("NIFTY", ib, m1, ms(11, 21))
    assert ib["lock"]["status"] == "stopped-valid" and "still valid" in ib["headline"]
    # then the index runs to T1: a stop hunt
    m1 += bars(ms(11, 20), [24310, 24330, 24350, 24366, 24360])
    ib = _ib(None)
    indialock.check("NIFTY", ib, m1, ms(11, 26))
    assert ib["lock"]["status"] == "hunted" and "Stop hunt" in ib["headline"]
    indialock.clear("NIFTY")


def test_lock_ends_on_a_5m_close_through_the_structure():
    indialock.clear("NIFTY")
    t0 = ms(11, 10)
    indialock.confirm("NIFTY", _ib(SWEEP), True, None, t0)
    m1 = bars(t0, [24310, 24300, 24295, 24292, 24288], lows={4: 24286.0})   # 11:14 closes below 24291, stop holds
    ib = _ib(SWEEP)
    indialock.check("NIFTY", ib, m1, ms(11, 16))
    assert ib["lock"]["status"] == "invalidated" and ib["headline"].startswith("EXIT the LONG")
    indialock.clear("NIFTY")


def test_market_entry_must_hold_over_two_5m_closes():
    indialock.clear("BANKNIFTY")
    mk = {**SWEEP, "kind": "market", "structure": None}
    assert indialock.confirm("BANKNIFTY", _ib(mk), True, None, ms(11, 1)) == "forming"
    assert indialock.confirm("BANKNIFTY", _ib(mk), True, None, ms(11, 3)) == "forming"    # same 5m candle
    assert indialock.confirm("BANKNIFTY", _ib(mk), True, None, ms(11, 6)) == "new"
    indialock.clear("BANKNIFTY")
    assert indialock.confirm("BANKNIFTY", _ib(mk), True, None, ms(11, 1)) == "forming"
    assert indialock.confirm("BANKNIFTY", _ib({**mk, "direction": "SHORT"}), True, None, ms(11, 6)) == "forming"
    indialock.clear("BANKNIFTY")


def _a(style_trades):
    card = lambda tag, k, ltp: {"tag": tag, "label": f"{k} CE", "strike": k, "kind": "CE", "ltp": ltp, "ask": ltp + 0.5,  # noqa: E731
                                "iv": 0.13, "entry": ltp, "stop": ltp - 15}
    st = {k: {"plan": p, "cards": [card("ATM", 24300, 150.0), card("ITM", 24250, 180.0)], "pick": "24300 CE"}
          for k, p in style_trades.items()}
    return {"symbol": "NIFTY", "verdict": "NO TRADE", "spot": 24320.0, "lotSize": 65,
            "expiry": {"date": "2026-12-15", "t": ms(15, 30, 15)}, "indexBias": {"score": 45, "checks": []},
            "menu": {"buy": [], "sell": []}, "styleTrades": st}


def test_forward_test_records_each_entry_style_separately():
    db.optfwd_clear()
    mk = {**SWEEP, "kind": "market", "structure": None, "entry": 24330.0, "stop": 24300.0}
    ids = optfwd.record(_a({"market": mk, "range": SWEEP}), ms(11, 10))
    rows = db.optfwd_list(symbol="NIFTY")
    assert len(ids) == 4 and {r["style"] for r in rows} == {"market", "range"}
    assert next(r for r in rows if r["style"] == "range")["struct_idx"] == 24291.0
    assert optfwd.record(_a({"market": mk}), ms(11, 12)) == []                  # market already running
    db.optfwd_clear()


def test_forward_grading_exits_on_structure_close_and_counts_hunts():
    tr = {"symbol": "NIFTY", "expiry": "2026-12-15", "expiry_ms": ms(15, 30, 15), "side": "buy", "tag": "ATM",
          "label": "24300 CE", "direction": "LONG", "legs": [{"action": "BUY", "strike": 24300.0, "kind": "CE", "iv": 0.13, "px": 150}],
          "opened_t": ms(11, 10), "entry": 150.0, "risk": 20.0, "stop_idx": 24285.0, "tp1_idx": 24363.0,
          "tp2_idx": 24420.0, "be_idx": 24322.0, "lot": 65, "picked": 1, "score": 45, "spot": 24322.0, "checks": [],
          "status": "open", "style": "range", "struct_idx": 24291.0}
    m1 = bars(ms(11, 10), [24310, 24300, 24295, 24292, 24288], lows={4: 24286.0})
    r = optfwd.grade(tr, m1, [], ms(11, 16))
    assert r["exit_reason"] == "structure (5m close)" and r["exit_idx"] == 24288
    # stopped by a wick, then T1: hunted; a 5m close below the structure first: not hunted
    closed = {**tr, "status": "closed", "exit_reason": "stop", "closed_t": ms(11, 14)}
    run = bars(ms(11, 15), [24300, 24320, 24345, 24366])
    assert optfwd.hunt(closed, run, ms(11, 20)) == 1
    broke = bars(ms(11, 15), [24288, 24286, 24285, 24284, 24283]) + bars(ms(11, 20), [24320, 24345, 24370])
    assert optfwd.hunt(closed, broke, ms(11, 30)) == 0
    assert optfwd.hunt(closed, bars(ms(11, 15), [24300, 24305]), ms(11, 20)) is None
