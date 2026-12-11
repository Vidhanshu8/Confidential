"""Trading tab, Indian markets: intraday only (entry window, 15:15 exit, targets reachable today, intraday checks)."""
import math
from datetime import datetime

from app import intraday as intra
from app import paper
from app.analysis import Settings
from app.options import IST
from app.topdown import build_topdown, early_exit

MIN = 60_000


def _ms(y, mo, d, h, m):
    return int(datetime(y, mo, d, h, m, tzinfo=IST).timestamp() * 1000)


def _days(n=15, drift=0.02):
    """n NSE sessions of 1m candles (Mon-Fri from 2026-11-09), gently trending up, with volume."""
    out, px = [], 100.0
    day = datetime(2026, 11, 9, tzinfo=IST)
    k = 0
    while k < n:
        if day.weekday() < 5:
            t0 = _ms(day.year, day.month, day.day, 9, 15)
            for i in range(375):
                o = px
                px = px + drift + 0.15 * math.sin(i / 7.0)
                out.append({"t": t0 + i * MIN, "o": o, "h": max(o, px) + 0.05, "l": min(o, px) - 0.05, "c": px, "v": 1000})
            k += 1
        day = datetime.fromtimestamp(day.timestamp() + 86400, IST)
    return out


def test_window_and_exit_time():
    cfg = intra.DEFAULTS
    assert not intra.in_window(_ms(2026, 12, 10, 9, 20), cfg)       # opening-range noise
    assert intra.in_window(_ms(2026, 12, 10, 9, 25), cfg)
    assert intra.in_window(_ms(2026, 12, 10, 14, 44), cfg)
    assert not intra.in_window(_ms(2026, 12, 10, 14, 45), cfg)      # too little time left to work
    assert not intra.in_window(_ms(2026, 12, 12, 11, 0), cfg)       # Saturday
    assert intra.exit_by_ms(_ms(2026, 12, 10, 10, 0)) == _ms(2026, 12, 10, 15, 15)
    assert intra.exit_by_ms(_ms(2026, 12, 10, 15, 20)) == _ms(2026, 12, 11, 15, 15)
    assert intra.config({"indiaFromMin": 600}) == {"fromMin": 600, "toMin": 885, "exitMin": 915}


def test_early_exit_closes_at_the_bell():
    xb = _ms(2026, 12, 10, 15, 15)
    path = [{"t": xb - 3 * MIN + i * MIN, "o": 100, "h": 101, "l": 99.5, "c": 100.5} for i in range(5)]
    ex = early_exit("LONG", {"exitBy": xb, "entrySec": 60}, path)
    assert ex and ex["time"] and ex["t"] == xb - MIN and "15:15" in ex["reason"]


def test_context_and_checks():
    cs = _days(15)
    last = cs[-1]["t"]
    now = last + MIN
    idx = [{**c, "c": c["c"] * 0.999} for c in cs]           # index flat-ish relative to the stock
    for c in idx:
        c["c"] = 100.0
    ctx = intra.context(cs, now, {"label": "NIFTY", "candles": idx})
    assert ctx["pd"] and ctx["cpr"] and ctx["or"]["complete"] and ctx["vwap"] and ctx["adr"] > 0
    assert ctx["day"]["trend"] == "up" and ctx["rs"]["diff"] > 0
    got = {k: (ok, avail) for k, _, ok, _, avail in intra.checks(ctx, cs[-1]["c"], True)}
    assert got["idVwap"] == (True, True) and got["idDay"] == (True, True) and got["idRs"] == (True, True)
    short = {k: ok for k, _, ok, _, _ in intra.checks(ctx, cs[-1]["c"], False)}
    assert short["idVwap"] is False and short["idDay"] is False


def test_reach_shrinks_as_the_day_runs_out():
    cs = _days(12)
    now = cs[-1]["t"] + MIN
    ctx = intra.context(cs, now)
    early = intra.reach(ctx, cs[-1]["c"], True, 0.2, now, now + 300 * MIN)
    late = intra.reach(ctx, cs[-1]["c"], True, 0.2, now, now + 20 * MIN)
    assert early["dist"] > late["dist"] > 0 and late["minutes"] == 20


def test_engine_gates_outside_the_window_and_sets_exit_rules():
    cs = _days(15)
    after = cs[-1]["t"] + MIN                                   # 15:30: market closed
    p = build_topdown(cs, 60, Settings(), roles={"bias": 900, "levels": 300, "confirm": 180, "entry": 60},
                      now_ms=after, session_anchor_ms=(3 * 3600 + 45 * 60) * 1000, intraday={"cfg": {}})
    assert p["intraday"]["open"] is False and p["intraday"]["window"] == "9:25-14:45"
    assert p["verdict"] not in ("TAKE", "CONSIDER")
    if p.get("exitRules"):
        assert p["exitRules"]["exitBy"] == p["intraday"]["exitBy"]
    for c in p["checks"]:
        if c["key"] in intra.NY_KEYS:
            assert c["ok"] is None


def test_terminal_trade_closes_at_the_bell():
    xb = _ms(2026, 12, 10, 15, 15)
    tr = {"status": "open", "direction": "LONG", "entry": 100.0, "stop": 99.0, "target": 105.0, "opened_t": xb - 30 * MIN}
    cs = [{"t": xb - 30 * MIN + i * MIN, "o": 100, "h": 100.5, "l": 99.6, "c": 100.2} for i in range(40)]
    g = paper.grade(tr, cs, 60, xb + 60 * MIN, exit_by=xb)
    assert g["reason"] == "time" and g["t"] == xb - MIN and g["close"] == 100.2
    assert paper.grade(tr, cs, 60, xb + 60 * MIN).get("close") is None     # crypto etc.: no bell


def test_forward_test_closes_after_tp1_at_the_bell():
    """Half taken at TP1, the rest is closed at 15:15 even though TP2 was never reached."""
    import json
    from app import forward
    xb = _ms(2026, 12, 10, 15, 15)
    t0 = xb - 20 * MIN
    tr = {"plan_t": t0 - MIN, "direction": "LONG", "status": "open", "entry": 100.0, "entry_t": t0, "stop": 99.0,
          "tp1": 101.0, "tp2": 104.0, "target": 104.0, "exits": "managed", "fee_pct": 0.0,
          "exit_rules": json.dumps({"exitBy": xb, "entrySec": 60})}
    cs = [{"t": t0 + i * MIN, "o": 100.5, "h": 101.2 if i == 2 else 100.9, "l": 100.3, "c": 100.6} for i in range(30)]
    u = forward.grade(tr, cs, now_ms=xb + 30 * MIN)
    assert u["status"] == "win" and "15:15" in u["exit_reason"]
    assert abs(u["r_gross"] - (0.5 * 1.0 + 0.5 * 0.6)) < 1e-9


def test_targets_beyond_today_are_shown_with_todays_limit(monkeypatch):
    """TP1 out of reach before 15:15 is not hidden: the setup keeps its verdict, today's limit is given, and the full
    targets stay as the levels of an overnight hold."""
    import sys
    sys.path.insert(0, "tests")
    from test_topdown import _walk
    monkeypatch.setattr(intra, "in_window", lambda now, cfg: True)
    monkeypatch.setattr(intra, "reach", lambda ctx, price, long_, atr, now, xb: {"dist": 1e-6, "minutes": 10, "adr": None})
    cs = _walk(12000, seed=7, drift=0.00004)
    ready = []
    for k in range(9000, 12000, 25):
        p = build_topdown(cs[:k], 60, Settings(), 1.5, fee_pct=0.02, intraday={"cfg": {}})
        if p["stage"] == "ready":
            ready.append(p)
    assert ready
    for p in ready:
        idy = p["intraday"]
        assert idy["beyondToday"] == "tp1" and idy["todayLimit"] is not None
        assert not any("realistic" in b or "beyond" in b for b in p["blockers"])      # never a gate
        assert any(w.startswith("Beyond today") for w in p["warnings"])
        assert p["exitRules"]["exitBy"] == idy["exitBy"] and p["tp2"] is not None
    live = [p for p in ready if p["verdict"] in ("TAKE", "CONSIDER")]
    for p in live:
        assert "overnight hold" in p["headline"]
