"""Top-down engine (4h bias, 15m levels, 5m confirmation, 1m entry) and its 1m exits."""
import json
import random

from app import db, forward, stability
from app.analysis import Settings
from app.topdown import build_topdown, early_exit, role_tfs

MIN = 60_000


def _walk(n, seed=3, start=100.0, drift=0.0):
    rnd, p, out = random.Random(seed), start, []
    for i in range(n):
        o = p
        p *= 1 + rnd.gauss(drift, 0.0012)
        out.append({"t": i * MIN, "o": o, "h": max(o, p) * 1.0004, "l": min(o, p) * 0.9996, "c": p, "v": 100 + rnd.random() * 50})
    return out


def test_role_timeframes_default_and_clamp():
    assert role_tfs(60) == {"entry": 60, "confirm": 300, "levels": 900, "bias": 14400}
    # 5m data can't give a 1m entry: every role is at least the base candle, a whole multiple of it, and ordered
    assert role_tfs(300) == {"entry": 300, "confirm": 300, "levels": 900, "bias": 14400}
    r = role_tfs(3600, {"entry": 60, "confirm": 300, "levels": 900, "bias": 14400})
    assert r == {"entry": 3600, "confirm": 3600, "levels": 3600, "bias": 14400}


def test_collecting_data_then_valid_plans_only_when_every_stage_passes():
    s = Settings()
    p = build_topdown(_walk(200), 60, s)
    assert p["verdict"] == "WAIT" and p["direction"] is None and "Not enough history" in p["headline"]
    cs = _walk(12000, seed=7, drift=0.00004)
    seen = set()
    for k in range(9000, 12000, 25):
        p = build_topdown(cs[:k], 60, s, 1.5, fee_pct=0.02)
        seen.add(p["stage"])
        assert p["planSec"] == 60 and p["engine"] == "topdown"
        if p["verdict"] in ("TAKE", "CONSIDER"):
            assert [r["status"] for r in p["roles"]] == ["ok", "ok", "ok", "ok"] and not p["blockers"]
            d = 1 if p["direction"] == "LONG" else -1
            assert (p["entry"] - p["stop"]) * d > 0 and (p["target"] - p["entry"]) * d > 0
            inv = p["exitRules"]["invalidation"]
            assert inv is None or (p["entry"] - inv) * d > 0 > (p["stop"] - inv) * d
        elif p["stage"] in ("levels", "confirm", "entry"):
            # waiting on a lower timeframe: never actionable, never has a stop to lose to
            assert p["verdict"] == "WAIT" and p["stop"] is None
            assert any(r["status"] == "wait" for r in p["roles"])
    assert seen & {"levels", "confirm", "entry", "ready"}


def test_forming_candle_is_ignored():
    cs = _walk(9000, seed=11)
    now = cs[-1]["t"] + 30_000          # the last 1m candle is still forming
    a = build_topdown(cs, 60, Settings(), now_ms=now)
    b = build_topdown(cs[:-1] + [{**cs[-1], "c": cs[-1]["c"] * 1.01, "h": cs[-1]["h"] * 1.01}], 60, Settings(), now_ms=now)
    assert a["t"] == cs[-2]["t"] and a["headline"] == b["headline"] and a["verdict"] == b["verdict"]


def test_early_exit_rules():
    rules = {"invalidation": 99.0, "atrEntry": 0.2, "entrySec": 60}
    calm = [{"t": i, "o": 100, "h": 100.2, "l": 99.8, "c": 100.1} for i in range(5)]
    assert early_exit("LONG", rules, calm) is None
    assert early_exit("LONG", None, calm) is None
    # a 1m CLOSE through the entry low ends it (a wick alone does not)
    wick = calm + [{"t": 9, "o": 100, "h": 100.1, "l": 98.9, "c": 99.5}]
    assert early_exit("LONG", rules, wick) is None
    out = early_exit("LONG", rules, wick + [{"t": 10, "o": 99.4, "h": 99.4, "l": 98.8, "c": 98.9}])
    assert out["t"] == 10 and "closed below" in out["reason"]
    # a crash candle: 2.5x ATR long, closing against the position, exits even above the invalidation
    crash = calm + [{"t": 11, "o": 100.2, "h": 100.25, "l": 99.55, "c": 99.6}]
    out = early_exit("LONG", {**rules, "invalidation": None}, crash)
    assert out["t"] == 11 and "displacement" in out["reason"]
    assert early_exit("SHORT", {**rules, "invalidation": None}, crash) is None  # same candle is in a short's favour


def _setup_plan(t, verdict="TAKE"):
    return {"engine": "topdown", "verdict": verdict, "direction": "LONG", "score": 80, "entry": 100.0, "limitEntry": None,
            "stop": 98.0, "tp1": 104.0, "tp2": 106.0, "target": 106.0, "rr": 3.0, "rr1": 2.0, "rr2": 3.0, "t": t,
            "headline": "LONG", "management": ["m"], "confirmEvents": [],
            "exitRules": {"invalidation": 99.0, "atrEntry": 0.2, "entrySec": 60, "confirmSec": 300}}


def test_lock_confirms_at_once_and_exits_on_a_1m_reversal():
    iid = 990001
    stability.clear(iid)
    cs = [{"t": i * MIN, "o": 100, "h": 100.2, "l": 99.8, "c": 100.0} for i in range(10)]
    out = stability.apply(iid, _setup_plan(cs[-1]["t"]), cs, 60, confirm=3, commit=True, now_ms=cs[-1]["t"] + MIN)
    assert out["lock"]["status"] == "new"                       # the 5m break already confirmed it: no 3-candle wait
    cs.append({"t": 10 * MIN, "o": 100, "h": 100.1, "l": 98.7, "c": 98.8})   # 1m closes through 99 (stop 98 not hit)
    wait = {**_setup_plan(cs[-1]["t"], "WAIT"), "stop": None}
    out = stability.apply(iid, wait, cs, 60, confirm=3, commit=True, now_ms=cs[-1]["t"] + MIN)
    assert out["lock"]["status"] == "exit" and out["headline"].startswith("EXIT the LONG position")
    assert "-0.60R" in out["lock"]["reason"]
    stability.clear(iid)


def test_lock_ends_on_opposite_5m_choch():
    iid = 990002
    stability.clear(iid)
    cs = [{"t": i * MIN, "o": 100, "h": 100.2, "l": 99.8, "c": 100.0} for i in range(10)]
    stability.apply(iid, _setup_plan(cs[-1]["t"]), cs, 60, confirm=1, commit=True, now_ms=cs[-1]["t"] + MIN)
    cs.append({"t": 10 * MIN, "o": 100, "h": 100.1, "l": 99.7, "c": 99.9})
    p = {**_setup_plan(cs[-1]["t"], "WAIT"), "confirmEvents": [{"t": 10 * MIN, "type": "CHoCH", "dir": "bear", "level": 99.8}]}
    out = stability.apply(iid, p, cs, 60, confirm=1, commit=True, now_ms=cs[-1]["t"] + MIN)
    assert out["lock"]["status"] == "invalidated" and "CHoCH" in out["lock"]["reason"]
    stability.clear(iid)


def test_forward_shadow_trade_takes_the_early_exit():
    iid = db.upsert_instrument("td-fwd", "TD", "test", None, 60)
    tr = {"id": 1, "direction": "LONG", "status": "pending", "plan_t": 0, "entry": None, "entry_t": None, "stop": 98.0,
          "tp1": 104.0, "tp2": 106.0, "target": 106.0, "exits": "target", "fee_pct": 0.0,
          "exit_rules": json.dumps({"invalidation": 99.0, "atrEntry": 0.2, "entrySec": 60})}
    cs = [{"t": 0, "o": 100, "h": 100, "l": 100, "c": 100},
          {"t": MIN, "o": 100.0, "h": 100.3, "l": 99.8, "c": 100.1},
          {"t": 2 * MIN, "o": 100.1, "h": 100.1, "l": 98.8, "c": 98.9},   # closes through 99: out at 98.9
          {"t": 3 * MIN, "o": 98.9, "h": 98.9, "l": 97.0, "c": 97.2}]     # the stop would have been hit next
    upd = forward.grade(tr, cs, now_ms=10 * MIN)
    assert upd["status"] == "loss" and abs(upd["r_net"] - (-0.55)) < 1e-9 and upd["exit_reason"].startswith("early")
    assert iid


def test_wide_stop_comparison_track_opens_alongside():
    iid = db.upsert_instrument("td-wide", "TDW", "test", None, 60)
    db.fwd_clear(iid)
    now = 50 * MIN
    cs = [{"t": i * MIN, "o": 100, "h": 100.2, "l": 99.8, "c": 100.0} for i in range(50)]
    plan = {**_setup_plan(cs[-1]["t"]), "checks": [], "blockers": []}
    wide = {**plan, "stop": 96.0, "stopPlan": {"mode": "structure"}}
    out = forward.step({"id": iid, "candle_sec": 60}, cs, now, lambda b: {**plan, "stopPlan": {"mode": "swing"}}, 0.0,
                       True, wide=wide, wide_exits="managed")
    rows = db.fwd_trades(iid)
    assert {r["variant"] for r in rows} >= {forward.WIDE, "0.3|managed"}
    assert next(r for r in rows if r["variant"] == forward.WIDE)["stop"] == 96.0 and out["opened"] >= 2
    s = forward.summary(lambda i: "0.3|managed", iid)
    assert s["stopCompare"]["wide"]["open"] == 1 and s["stopCompare"]["swing"]["open"] == 1
    db.fwd_clear(iid)
