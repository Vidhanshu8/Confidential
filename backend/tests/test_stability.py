"""Bad price readings, stable (confirmed + locked) setups, and position size on the extension panel."""
import random
import time

from fastapi.testclient import TestClient

from app import main, stability
from app.clean import clean_candles, filter_incoming
from app.plan import closed_resample

MIN = 60_000


def _gold(n=3000, seed=1, start=3764.0):
    rnd, p, out = random.Random(seed), start, []
    for i in range(n):
        o = p
        p *= 1 + rnd.gauss(0, 0.0004)
        out.append({"t": i * MIN, "o": o, "h": max(o, p) + 0.3, "l": min(o, p) - 0.3, "c": p})
    return out


def test_bad_readings_are_removed_but_real_moves_kept():
    cs = _gold()
    cs[1000] = {**cs[1000], "h": 47668.4}                           # another quote read for one tick
    cs[1500] = {**cs[1500], "o": 17.09, "c": 17.09, "l": 17.09}     # the "change" figure read as price
    cs[2000] = {**cs[2000], "l": -6999.58}
    cs[2200] = {**cs[2200], "o": 47668.4}                           # bad first tick only
    for i in range(2500, 3000):                                       # genuine 8% drop that stays
        cs[i] = {**cs[i], **{k: cs[i][k] * 0.92 for k in "ohlc"}}
    out, dropped, clipped = clean_candles(cs)
    assert set(dropped) == {1500 * MIN, 2000 * MIN}
    assert max(c["h"] for c in out) < 4000 and min(c["l"] for c in out) > 3000
    assert next(c for c in out if c["t"] == 2200 * MIN)["o"] < 4000
    assert sum(1 for c in out if c["t"] >= 2500 * MIN) == 500            # the real move survives
    assert clipped >= 2


def test_ingest_filter_rejects_gross_errors_only():
    ok, rej = filter_incoming([{"t": 1, "o": 3765, "h": 47668, "l": 3760, "c": 3764},
                               {"t": 2, "o": 17.09, "h": 17.09, "l": 17.09, "c": 17.09},
                               {"t": 3, "o": 3764, "h": 3790, "l": 3700, "c": 3780}], [3764.0] * 30)
    assert [c["t"] for c in ok] == [1, 3] and ok[0]["h"] == 3765 and [c["t"] for c in rej] == [2]


def test_closed_resample_drops_the_forming_bucket():
    cs = [{"t": i * MIN, "o": 1, "h": 1, "l": 1, "c": 1} for i in range(12)]   # 0..11 min: 5m buckets 0, 5, 10(forming)
    assert [c["t"] for c in closed_resample(cs, 60, 300)] == [0, 300_000]
    assert [c["t"] for c in closed_resample(cs[:10], 60, 300)] == [0, 300_000]   # 5..9 complete


def _p(t, verdict="TAKE", direction="LONG", entry=100.0, stop=99.0, target=102.0, events=()):
    return {"t": t, "verdict": verdict, "direction": direction, "score": 75, "entry": entry, "limitEntry": None,
            "stop": stop, "tp1": 101.0, "tp2": 103.0, "target": target, "rr": 2.0, "rr1": 1.0, "rr2": 3.0,
            "headline": "x", "management": ["m"], "smc": {"events": list(events)}}


def _c(t, lo=99.6, hi=100.4, c=100.0):
    return {"t": t, "o": 100.0, "h": hi, "l": lo, "c": c}


def test_setup_needs_confirmation_then_stays_locked():
    iid, S = 990_101, 300
    stability.clear(iid)
    step = S * 1000
    a = stability.apply(iid, _p(0), [_c(0)], S, 2, True, 1)
    assert a["verdict"] == "WAIT" and a["lock"]["status"] == "confirming"
    assert stability.apply(iid, _p(0), [_c(0)], S, 2, True, 1)["lock"]["have"] == 1      # same candle: no double count
    b = stability.apply(iid, _p(step), [_c(0), _c(step)], S, 2, True, 2)
    assert b["verdict"] == "TAKE" and b["lock"]["status"] == "new"
    # next candle: the fresh read flips to NO TRADE SHORT with different levels -> setup and levels stay
    c = stability.apply(iid, _p(2 * step, "NO TRADE", "SHORT", 100.2, 101.0, 98.0), [_c(0), _c(step), _c(2 * step)], S, 2, True, 3)
    assert c["verdict"] == "TAKE" and c["direction"] == "LONG" and c["stop"] == 99.0 and c["lock"]["status"] == "active"
    assert c["fresh"]["verdict"] == "NO TRADE" and "not a reason to exit" in c["headline"]
    # stop hit -> ends, and a single new candle can't start a new setup at once
    d = stability.apply(iid, _p(3 * step, "NO TRADE"), [_c(0), _c(step), _c(2 * step), _c(3 * step, lo=98.5)], S, 2, True, 4)
    assert d["verdict"] == "NO TRADE" and d["lock"]["status"] == "stopped"


def test_lock_ends_on_opposite_choch_or_staleness():
    iid, S = 990_102, 300
    step = S * 1000
    stability.clear(iid)
    stability.apply(iid, _p(0), [_c(0)], S, 1, True, 1)
    ch = {"t": 2 * step, "type": "CHoCH", "dir": "bear", "level": 99.5}
    e = stability.apply(iid, _p(2 * step, "NO TRADE", events=[ch]), [_c(0), _c(step), _c(2 * step)], S, 1, True, 2)
    assert e["lock"]["status"] == "invalidated" and "CHoCH" in e["lock"]["reason"]
    stability.clear(iid)
    stability.apply(iid, _p(0), [_c(0)], S, 1, True, 1)
    old = stability.MAX_AGE * step
    f = stability.apply(iid, _p(old, "NO TRADE"), [_c(0), _c(old)], S, 1, True, 2)
    assert f["lock"]["status"] == "expired"


def test_view_only_does_not_advance_state():
    iid, S = 990_103, 300
    stability.clear(iid)
    stability.apply(iid, _p(0), [_c(0)], S, 2, False, 1)
    assert stability.apply(iid, _p(0), [_c(0)], S, 2, False, 1)["lock"]["have"] == 1
    assert stability._get(iid)["pending"] is None


def test_extension_ingest_rejects_bad_tick_and_returns_size():
    cl = TestClient(main.app)
    main.save_account({**main.get_account(), "balance": 10_000, "riskPct": 1.0, "leverage": 100})
    now = int(time.time() * 1000) // MIN * MIN
    cs = _gold(400)
    cs = [{**c, "t": now - (400 - i) * MIN} for i, c in enumerate(cs)]
    r = cl.post("/api/ingest", json={"key": "ext-gold", "label": "XAU USD Chart Live - Investing.com", "host": "investing.com",
                                     "url": "https://x", "candleSec": 60, "candles": cs})
    assert r.status_code == 200 and r.json()["rejected"] == 0
    bad = {"t": now, "o": 47668.4, "h": 47668.4, "l": 47668.4, "c": 47668.4}
    j = cl.post("/api/ingest", json={"key": "ext-gold", "label": "XAU", "host": "investing.com", "candleSec": 60,
                                     "candles": [bad]}).json()
    assert j["rejected"] == 1
    iid = j["instrumentId"]
    assert max(c["h"] for c in main.db.get_candles(iid, 1000)) < 4000
    assert j["plan"]["planSec"] == 60 and j["plan"]["engine"] == "topdown"   # top-down: 1m entry timeframe
    assert [r["role"] for r in j["plan"]["roles"]] in ([], ["bias"], ["bias", "levels", "confirm", "entry"])
    p = {"direction": "LONG", "verdict": "TAKE", "entry": 3764.0, "stop": 3758.0, "tp1": 3776.0, "tp2": 3788.0, "target": 3776.0}
    sz = main.plan_size(main.db.get_instrument(iid), p)
    assert sz["ok"] and abs(sz["riskAmount"] - 100) < 5 and sz["contract"]["units"] == 100 and sz["stdLots"] > 0
    assert sz["preview"] is False
    # not confirmed yet (WAIT / NO TRADE): still sized, marked as a preview, so the panel can show how much to trade
    for v in ("WAIT", "NO TRADE"):
        pv = main.plan_size(main.db.get_instrument(iid), {**p, "verdict": v})
        assert pv["ok"] and pv["preview"] is True and pv["stdLots"] == sz["stdLots"]
    assert main.plan_size(main.db.get_instrument(iid), {**p, "entry": None}) is None   # no levels: nothing to size


def test_market_fee_defaults():
    from app.guard import default_fee
    assert default_fee("XAU USD Chart Live - Investing.com", {}, 0.05) == 0.006
    assert default_fee("EURUSD=X", {"feed": {"source": "yahoo", "symbol": "EURUSD=X"}, "assetClass": "forex"}, 0.05) == 0.005
    assert default_fee("BTCUSDT", {"feed": {"source": "binance", "symbol": "BTCUSDT"}}, 0.05) == 0.075
    assert default_fee("RELIANCE.NS", {"feed": {"source": "yahoo", "symbol": "RELIANCE.NS"}}, 0.05) == 0.03
    assert default_fee("AAPL", {"feed": {"source": "yahoo", "symbol": "AAPL"}}, 0.05) == 0.05     # account default
    assert default_fee("XAU", {"feePct": 0.02}, 0.05) == 0.02                                      # your Setup wins


def test_locked_setup_shows_the_reasons_it_was_confirmed_on():
    iid = 990_001
    stability.clear(iid)
    a = {**_p(MIN), "checks": [{"key": "htf", "label": "bias", "ok": True, "weight": 20, "detail": "then"}],
         "blockers": [], "roles": [{"role": "bias", "status": "ok"}]}
    out = stability.apply(iid, a, [_c(0), _c(MIN)], 60, 1, True, 2 * MIN)
    assert out["lock"]["status"] == "new" and out["whyAt"] == MIN
    b = {**_p(3 * MIN, verdict="WAIT"), "checks": [{"key": "htf", "label": "bias", "ok": False, "weight": 20, "detail": "now"}],
         "blockers": ["later blocker"], "roles": []}
    out = stability.apply(iid, b, [_c(0), _c(MIN), _c(2 * MIN), _c(3 * MIN)], 60, 1, True, 4 * MIN)
    assert out["lock"]["status"] == "active"
    assert out["checks"][0]["detail"] == "then" and out["blockers"] == [] and out["whyAt"] == MIN
    assert out["fresh"]["verdict"] == "WAIT"     # the latest read is still available alongside
    stability.clear(iid)


def test_tp1_then_reversal_is_breakeven_not_a_stop_or_a_stop_hunt():
    """The plan says: half off at TP1, stop to breakeven. A trade that reached TP1 and then came all the way back is
    closed at breakeven with half banked. It is not 'stopped out', and price returning to TP1 later is not a 'stop hunt'."""
    iid, S, M = 990_177, 60, MIN
    stability.clear(iid)
    xr = {"structure": 98.5, "confirmSec": 300, "entrySec": 60}
    p = lambda t, v="NO TRADE": {**_p(t, v, target=103.0), "exitRules": xr if v == "TAKE" else None}  # noqa: E731
    cs = [_c(0)]
    stability.apply(iid, p(0, "TAKE"), cs, S, 1, True, 1)
    cs.append(_c(M, hi=101.2))                                   # TP1 101 traded
    a = stability.apply(iid, p(M), cs, S, 1, True, 2)
    assert a["lock"]["status"] == "active" and a["lock"].get("tp1Hit") is True
    cs.append(_c(2 * M, lo=98.8, hi=100.0, c=98.9))              # all the way back through entry to the old stop
    b = stability.apply(iid, p(2 * M), cs, S, 1, True, 3)
    assert b["lock"]["status"] == "closed" and "breakeven" in b["lock"]["reason"]
    cs.append(_c(3 * M, lo=99.5, hi=101.3))                      # back to TP1 again
    c = stability.apply(iid, p(3 * M), cs, S, 1, True, 4)
    assert (c.get("lock") or {}).get("status") != "hunted"
    stability.clear(iid)


def test_a_real_stop_hunt_is_still_reported():
    iid, S, M = 990_178, 60, MIN
    stability.clear(iid)
    xr = {"structure": 98.5, "confirmSec": 300, "entrySec": 60}
    p = lambda t, v="NO TRADE": {**_p(t, v, target=103.0), "exitRules": xr if v == "TAKE" else None}  # noqa: E731
    cs = [_c(0)]
    stability.apply(iid, p(0, "TAKE"), cs, S, 1, True, 1)
    cs.append(_c(M, lo=98.9, hi=100.2, c=99.8))                  # stop 99 hit before TP1 (a wick, structure 98.5 holds)
    assert stability.apply(iid, p(M), cs, S, 1, True, 2)["lock"]["status"] in ("stopped", "stopped-valid")
    cs.append(_c(2 * M, lo=99.6, hi=101.2))                      # then TP1 without you
    assert stability.apply(iid, p(2 * M), cs, S, 1, True, 3)["lock"]["status"] == "hunted"
    stability.clear(iid)


def test_managed_style_runs_to_tp2_even_when_tp1_is_the_plan_target():
    """Managed exits (the panel: half at TP1, rest to TP2): TP1 is not the end of the trade, even when TP1 alone paid
    the minimum R:R and is the plan's 'target'."""
    iid, S, M = 990_179, 60, MIN
    stability.clear(iid)
    p = lambda t, v="NO TRADE": {**_p(t, v, target=101.0), "exitStyle": "managed"}  # noqa: E731  tp1 101, tp2 103
    cs = [_c(0)]
    stability.apply(iid, p(0, "TAKE"), cs, S, 1, True, 1)
    cs.append(_c(M, hi=101.2))
    a = stability.apply(iid, p(M), cs, S, 1, True, 2)
    assert a["lock"]["status"] == "active" and a["lock"]["tp1Hit"] and "103" in a["headline"]
    cs.append(_c(2 * M, lo=100.2, hi=103.1))
    b = stability.apply(iid, p(2 * M), cs, S, 1, True, 3)
    assert b["lock"]["status"] == "target" and "TP2" in b["lock"]["reason"]
    stability.clear(iid)


def test_single_target_style_has_no_partials_or_breakeven():
    iid, S, M = 990_180, 60, MIN
    stability.clear(iid)
    p = lambda t, v="NO TRADE": {**_p(t, v, target=103.0), "exitStyle": "target"}  # noqa: E731
    cs = [_c(0)]
    stability.apply(iid, p(0, "TAKE"), cs, S, 1, True, 1)
    cs.append(_c(M, hi=101.2))
    a = stability.apply(iid, p(M), cs, S, 1, True, 2)
    assert a["lock"]["status"] == "active" and not a["lock"]["tp1Hit"]
    cs.append(_c(2 * M, lo=98.8, hi=100.0, c=98.9))             # back to the stop: a real stop-out in this style
    b = stability.apply(iid, p(2 * M), cs, S, 1, True, 3)
    assert b["lock"]["status"] in ("stopped", "stopped-valid")
    stability.clear(iid)


def test_journal_grades_tp1_then_reversal_as_half_banked():
    from app.plan import evaluate_with_partial
    later = [_c(MIN, hi=101.2), _c(2 * MIN, lo=98.8, hi=100.0, c=98.9)]
    r = evaluate_with_partial("LONG", 0, 99.0, 101.0, 103.0, 100.0, later)
    assert r["status"] == "win" and abs(r["r"] - 0.5) < 1e-9 and r["exit"] == 100.0
    full = evaluate_with_partial("LONG", 0, 99.0, 101.0, 103.0, 100.0, later + [_c(3 * MIN, lo=100.5, hi=103.2)])
    assert full["r"] == 0.5     # the rest was already out at breakeven before TP2
    win = evaluate_with_partial("LONG", 0, 99.0, 101.0, 103.0, 100.0, [_c(MIN, hi=101.2), _c(2 * MIN, lo=100.2, hi=103.2)])
    assert abs(win["r"] - (0.5 * 1 + 0.5 * 3)) < 1e-9
    stop = evaluate_with_partial("LONG", 0, 99.0, 101.0, 103.0, 100.0, [_c(MIN, lo=98.9, hi=101.2)])
    assert stop["r"] == -1.0    # stop and TP1 in one candle: the stop counts first
    assert evaluate_with_partial("LONG", 0, 99.0, None, 103.0, 100.0, later)["r"] == -1.0   # single target


def test_stopped_but_valid_alert_is_sent_once(monkeypatch):
    sent = []
    monkeypatch.setattr(main.notify, "configured", lambda: True)
    monkeypatch.setattr(main.notify, "once", lambda k, txt: (k not in [x[0] for x in sent]) and sent.append((k, txt)))
    inst = {"id": 990_181, "label": "TEST", "key": "TEST", "host": ""}
    for left in (5, 4, 3):
        lk = {"status": "stopped-valid", "direction": "LONG", "structure": 98.5,
              "reason": f"... (up to {left} more 5m candles)."}
        main.notify_plan(inst, {"lock": lk, "verdict": "WAIT", "direction": None})
    assert len(sent) == 1
