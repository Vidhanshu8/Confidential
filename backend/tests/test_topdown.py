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
        if p["stage"] == "ready":
            sv = p["stopVariants"]
            st = sv["structure"]
            assert st["exitRules"]["closeLevel"] == p["exitRules"]["structure"] and st["risk"] > 0
            if "swing" in sv:   # the tight stop is tighter than the 15m one (same money = bigger size)
                assert 0 < sv["swing"]["risk"] < st["risk"]
            if "limit" in sv:   # a limit sits between market and the stop: a better price, the 15m stop
                lim, d = sv["limit"], 1 if p["direction"] == "LONG" else -1
                assert (p["entry"] - lim["entry"]) * d > 0 and 0 < lim["risk"] < st["risk"]
                assert lim["exitRules"]["limit"] == lim["entry"]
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


def _styles(t):
    rules = {"atrEntry": 0.2, "entrySec": 60, "confirmSec": 300, "structure": 97.5}
    close = {**rules, "closeLevel": 97.5, "closeSec": 300}
    return {"verdict": "TAKE", "direction": "LONG", "score": 80, "tp1": 104.0, "tp2": 106.0, "target": 106.0,
            "stopVariants": {
                "swing": {"entry": 100.0, "stop": 99.0, "exitRules": {**rules, "invalidation": None}},
                "structure": {"entry": 100.0, "stop": 97.0, "exitRules": close},
                "limit": {"entry": 99.0, "stop": 97.0, "exitRules": {**close, "limit": 99.0, "fillCandles": 30}}}}


def _flat(n, t0=0):
    return [{"t": t0 + i * MIN, "o": 100, "h": 100.2, "l": 99.8, "c": 100.0} for i in range(n)]


def test_stop_style_tracks_open_together_on_the_same_setup():
    iid = db.upsert_instrument("td-styles", "TDS", "test", None, 60)
    db.fwd_clear(iid)
    cs = _flat(50)
    plan = {**_setup_plan(cs[-1]["t"]), "checks": [], "blockers": []}
    out = forward.step({"id": iid, "candle_sec": 60}, cs, 50 * MIN, lambda b: plan, 0.0, True,
                       styles=_styles(cs[-1]["t"]), style_exits="target")
    rows = {r["variant"]: r for r in db.fwd_trades(iid)}
    assert {"stop:swing", "stop:structure", "stop:limit", "0.3|managed"} <= set(rows) and out["opened"] >= 3
    assert rows["stop:structure"]["stop"] == 97.0 and rows["stop:limit"]["ref_price"] == 99.0
    # while any style is in a trade, none of them opens again (they stay on the same setups)
    cs2 = cs + _flat(1, 50 * MIN)
    forward.step({"id": iid, "candle_sec": 60}, cs2, 51 * MIN, lambda b: plan, 0.0, True, styles=_styles(cs2[-1]["t"]))
    assert sum(1 for r in db.fwd_trades(iid) if r["variant"].startswith("stop:")) == 3
    s = forward.summary(lambda i: "0.3|managed", iid)
    assert s["stopStyles"]["limit"]["open"] == 1 and all(not v.startswith("stop:") for v in s["variants"])
    db.fwd_clear(iid)


def _tr(**kw):
    base = {"direction": "LONG", "plan_t": 0, "entry": None, "entry_t": None, "status": "pending", "exits": "target",
            "stop": 97.0, "tp1": 104.0, "tp2": 106.0, "target": 106.0, "fee_pct": 0.0}
    return {**base, **kw}


def test_limit_entry_fills_on_the_pullback_or_goes_unfilled():
    rules = json.dumps({"limit": 99.0, "fillCandles": 5, "structure": 97.5, "closeLevel": 97.5, "closeSec": 300,
                        "entrySec": 60, "confirmSec": 300, "atrEntry": 5.0})
    cs = [{"t": MIN, "o": 100, "h": 100.5, "l": 99.5, "c": 100}, {"t": 2 * MIN, "o": 100, "h": 100, "l": 98.8, "c": 99.2}]
    up = forward.grade(_tr(exit_rules=rules), cs, 3 * MIN)
    assert up["status"] == "open" and up["entry"] == 99.0 and up["entry_t"] == 2 * MIN
    ran = [{"t": MIN, "o": 100, "h": 107, "l": 99.5, "c": 106.5}]
    assert forward.grade(_tr(exit_rules=rules), ran, 2 * MIN)["status"] == "unfilled"
    waited = [{"t": i * MIN, "o": 100, "h": 100.5, "l": 99.5, "c": 100} for i in range(1, 8)]
    assert forward.grade(_tr(exit_rules=rules), waited, 8 * MIN)["status"] == "unfilled"
    assert forward.grade(_tr(exit_rules=rules), waited[:3], 4 * MIN) is None      # still waiting for the pullback


def test_structure_stop_exits_on_a_5m_close_not_a_wick():
    rules = {"closeLevel": 97.5, "closeSec": 300, "entrySec": 60, "atrEntry": 5.0}
    wick = [{"t": 5 * MIN + i * MIN, "o": 99, "h": 99.5, "l": 97.2 if i == 1 else 98.5, "c": 99} for i in range(5)]
    assert early_exit("LONG", rules, wick) is None                   # wicked through 97.5, closed back above: no exit
    mid = [{**c, "c": 97.0} if i == 2 else c for i, c in enumerate(wick)]
    assert early_exit("LONG", rules, mid) is None                    # a 1m close below, but not the 5m close
    shut = [{**c, "c": 97.0} if i == 4 else c for i, c in enumerate(wick)]
    ex = early_exit("LONG", rules, shut)
    assert ex and ex["t"] == 9 * MIN and "5m candle closed below" in ex["reason"]


def test_hunt_detects_stopped_then_target():
    rules = json.dumps({"structure": 97.5, "confirmSec": 300, "entrySec": 60})
    tr = _tr(status="loss", closed_t=10 * MIN, stop=99.0, exit_rules=rules)
    went = [{"t": (11 + i) * MIN, "o": 99, "h": 100 + i, "l": 98.5, "c": 99.5 + i} for i in range(6)]
    assert forward.hunt(tr, went, 20 * MIN) == 1
    broke = [{"t": (11 + i) * MIN, "o": 99, "h": 99.2, "l": 97, "c": 97.2} for i in range(5)] + went
    assert forward.hunt(tr, broke, 40 * MIN) == 0                    # a 5m close below the 15m extreme first: real loss
    quiet = [{"t": (11 + i) * MIN, "o": 99, "h": 99.5, "l": 98.5, "c": 99} for i in range(5)]
    assert forward.hunt(tr, quiet, 16 * MIN) is None                 # still watching
    assert forward.hunt(tr, quiet, 10 * MIN + forward.HUNT_CANDLES * 300_000) == 0


def test_hunted_trades_are_counted_in_the_summary():
    iid = db.upsert_instrument("td-hunt", "TDH", "test", None, 60)
    db.fwd_clear(iid)
    rules = {"structure": 97.5, "confirmSec": 300, "entrySec": 60, "invalidation": None, "atrEntry": 0.2}
    db.fwd_add({"instrument_id": iid, "variant": "stop:swing", "buffer": 0.3, "exits": "target", "plan_t": 0,
                "issued_at": 0, "direction": "LONG", "verdict": "TAKE", "score": 80, "ref_price": 100.0, "stop": 99.0,
                "tp1": 104.0, "tp2": 106.0, "target": 106.0, "fee_pct": 0.0, "exit_rules": rules})
    cs = [{"t": MIN, "o": 100, "h": 100.2, "l": 98.9, "c": 99.0}]                      # stopped out at once
    cs += [{"t": (2 + i) * MIN, "o": 99, "h": 100 + i, "l": 98.8, "c": 99.5 + i} for i in range(6)]   # then TP1
    forward.step({"id": iid, "candle_sec": 60}, cs, 8 * MIN, lambda b: {"verdict": "WAIT"}, 0.0, False)
    forward.step({"id": iid, "candle_sec": 60}, cs, 8 * MIN, lambda b: {"verdict": "WAIT"}, 0.0, False)
    s = forward.summary(lambda i: "0.3|managed", iid)["stopStyles"]["swing"]
    assert s["losses"] == 1 and s["hunted"] == 1 and s["huntedPct"] == 100
    db.fwd_clear(iid)


def test_panel_says_stopped_but_still_valid_then_hunted():
    iid = 990077
    stability.clear(iid)
    plan = {**_setup_plan(10 * MIN), "exitRules": {"invalidation": None, "atrEntry": 0.2, "entrySec": 60,
                                                    "confirmSec": 300, "structure": 97.5}}
    cs = _flat(11)
    assert stability.apply(iid, plan, cs, 60, 1, True, 11 * MIN)["lock"]["status"] == "new"
    cs += [{"t": 11 * MIN, "o": 100, "h": 100, "l": 97.8, "c": 99.0}]                 # wick through the 98 stop
    wait = {**_setup_plan(11 * MIN, verdict="WAIT"), "direction": None}
    out = stability.apply(iid, wait, cs, 60, 1, True, 12 * MIN)
    assert out["lock"]["status"] == "stopped-valid" and "still valid" in out["headline"]
    cs += [{"t": (12 + i) * MIN, "o": 99, "h": 100 + i, "l": 98.8, "c": 99.5 + i} for i in range(6)]
    out = stability.apply(iid, {**wait, "t": 17 * MIN}, cs, 60, 1, True, 18 * MIN)
    assert out["lock"]["status"] == "hunted" and "Stop hunt" in out["headline"]
    stability.clear(iid)


def test_session_anchored_resample():
    """NSE 1h candles start at 9:15 IST (03:45 UTC), not on the UTC hour; 15m candles are unchanged."""
    from app.mtf import resample
    day = 1_765_000_000_000 // 86_400_000 * 86_400_000
    open_ms = day + (3 * 3600 + 45 * 60) * 1000
    cs = [{"t": open_ms + i * 60_000, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1} for i in range(375)]
    h = resample(cs, 3600, open_ms)
    assert h[0]["t"] == open_ms and len(h) == 7          # 9:15, 10:15 ... 14:15, 15:15 (15-min stub)
    assert [c["t"] for c in resample(cs, 900, open_ms)] == [c["t"] for c in resample(cs, 900)]
    assert resample(cs, 3600)[0]["t"] == open_ms - 45 * 60_000   # unanchored: the UTC hour


def test_india_uses_intraday_timeframes(monkeypatch):
    from app import main
    specs = {1: {"feed": {"source": "upstox", "symbol": "NSE_EQ|INE062A01020"}, "assetClass": "stock"},
             2: {"feed": {"source": "binance", "symbol": "BTCUSDT"}, "assetClass": "crypto"}}
    monkeypatch.setattr(main, "spec_of", lambda inst: specs[inst["id"]])
    acc = {**main.NEWS_DEFAULTS}
    india = {"id": 1, "key": "SBIN", "label": "SBIN NSE", "host": ""}
    other = {"id": 2, "key": "BTCUSDT", "label": "BTCUSDT", "host": ""}
    assert main.is_india(india) and not main.is_india(other)
    assert main.roles_for(india, acc) == {"bias": 900, "levels": 300, "confirm": 180, "entry": 60}
    assert main.roles_for(other, acc) == {"bias": 14400, "levels": 900, "confirm": 300, "entry": 60}
    p = build_topdown(_walk(3000), 60, Settings(), roles=main.roles_for(india, acc),
                      session_anchor_ms=main.NSE_OPEN_ANCHOR_MS)
    assert p["roleTfs"] == {"entry": 60, "confirm": 180, "levels": 300, "bias": 900}
