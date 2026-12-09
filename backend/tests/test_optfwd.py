"""Index-options forward test: shadow trades graded on index candles, exits priced from stored chain snapshots."""
from datetime import datetime, timedelta

from app import db, optfwd
from app.options import IST

D = datetime(2026, 12, 8, 10, 0, tzinfo=IST)     # Tuesday 10:00 IST
MIN = 60_000


def ms(d):
    return int(d.timestamp() * 1000)


T0 = ms(D)


def candles(path, start=T0):
    """1m index candles from a list of (low, high, close)."""
    return [{"t": start + i * MIN, "o": c, "h": h, "l": l, "c": c} for i, (l, h, c) in enumerate(path)]


def snaps(prices: dict[int, float], strike=26000.0, kind="PE"):
    """Snapshots at minute offsets with the option's last price."""
    side = "p" if kind == "PE" else "c"
    out = []
    for m, px in sorted(prices.items()):
        row = {"k": strike, "c": [None, 0, 0, None], "p": [None, 0, 0, None]}
        row[side] = [px, 1000, 100, 13.0]
        out.append({"t": T0 + m * MIN, "spot": 0, "rows": [row]})
    return out


def buy_trade(**kw):
    t = {"symbol": "NIFTY", "expiry": "2026-12-15", "expiry_ms": T0 + 7 * 86_400_000, "side": "buy", "tag": "ATM",
         "label": "26000 PE", "direction": "SHORT", "legs": [{"action": "BUY", "strike": 26000.0, "kind": "PE", "iv": 0.13, "px": 200}],
         "opened_t": T0, "entry": 200.0, "risk": 20.0, "stop_idx": 26030.0, "tp1_idx": 25950.0, "tp2_idx": 25900.0,
         "be_idx": 26000.0, "lot": 65, "picked": 1, "score": -50, "spot": 26000.0, "checks": [], "status": "open"}
    t.update(kw)
    return t


def test_short_buy_books_half_at_t1_and_rest_at_t2_on_real_premiums():
    cs = candles([(25990, 26010, 26000), (25960, 26000, 25970), (25945, 25975, 25950), (25920, 25960, 25930),
                  (25895, 25935, 25900)])
    sn = snaps({3: 240.0, 6: 290.0})          # T1 at minute 3, T2 at minute 5 -> snapshot at minute 6
    r = optfwd.grade(buy_trade(), cs, sn, T0 + 30 * MIN)
    assert r and r["exit_reason"] == "T2" and r["half_exit"] == 240.0 and r["exit"] == 290.0
    assert abs(r["pnl_unit"] - (0.5 * 40 + 0.5 * 90)) < 1e-9 and abs(r["r"] - 65 / 20) < 1e-9
    assert r["price_source"] == "snapshot" and r["pnl_lot"] == r["pnl_unit"] * 65


def test_stop_wins_when_one_candle_touches_both():
    cs = candles([(25990, 26010, 26000), (25890, 26040, 26020)])    # hits the stop 26030 and T2 25900
    r = optfwd.grade(buy_trade(), cs, snaps({3: 170.0}), T0 + 30 * MIN)
    assert r["exit_reason"] == "stop" and r["exit"] == 170.0 and r["r"] == -1.5


def test_breakeven_stop_after_t1():
    cs = candles([(25990, 26010, 26000), (25945, 26000, 25950), (25950, 26005, 26002)])
    r = optfwd.grade(buy_trade(), cs, snaps({3: 235.0, 6: 198.0}), T0 + 30 * MIN)
    assert r["exit_reason"] == "breakeven stop" and r["half_exit"] == 235.0


def test_open_until_something_happens_then_time_exit():
    quiet = candles([(25995, 26005, 26000)] * 10)
    assert optfwd.grade(buy_trade(), quiet, [], T0 + 15 * MIN) is None
    late = candles([(25995, 26005, 26000)] * 2, start=ms(D.replace(hour=15, minute=14)))
    r = optfwd.grade(buy_trade(), quiet + late, snaps({316: 150.0}), T0 + 6 * 3_600_000)
    assert r["exit_reason"] == "time (15:15)" and r["exit"] == 150.0


def test_missing_snapshot_falls_back_to_the_model():
    cs = candles([(25990, 26010, 26000), (25990, 26035, 26032)])
    r = optfwd.grade(buy_trade(), cs, [], T0 + 30 * MIN)
    assert r["exit_reason"] == "stop" and r["price_source"] == "model" and r["exit"] > 0


def test_credit_spread_stops_on_a_5m_close_beyond_and_prices_both_legs():
    tr = buy_trade(side="sell", tag="walled CE", label="SELL 26100 CE / BUY 26200 CE", direction="SHORT",
                   legs=[{"action": "SELL", "strike": 26100.0, "kind": "CE", "iv": None, "px": 60},
                         {"action": "BUY", "strike": 26200.0, "kind": "CE", "iv": None, "px": 25}],
                   entry=35.0, risk=30.0, stop_idx=26120.0, tp1_idx=None, tp2_idx=None, be_idx=None)
    # a wick above 26120 doesn't count; the second 5m candle closes at 26130
    path = [(26050, 26125, 26100)] * 5 + [(26100, 26135, 26130)] * 5
    rows = lambda a, b: [{"k": 26100.0, "c": [a, 1, 1, None], "p": [None, 0, 0, None]},  # noqa: E731
                         {"k": 26200.0, "c": [b, 1, 1, None], "p": [None, 0, 0, None]}]
    sn = [{"t": T0 + 11 * MIN, "spot": 0, "rows": rows(95.0, 40.0)}]
    r = optfwd.grade(tr, candles(path), sn, T0 + 30 * MIN)
    assert r["exit_reason"].startswith("stop") and r["exit"] == 55.0 and r["pnl_unit"] == -20.0


def _analysis(verdict="TRADE", preview=False):
    card = lambda tag, k, ltp: {"tag": tag, "label": f"{k} PE", "strike": k, "kind": "PE", "ltp": ltp, "ask": ltp + 0.5,  # noqa: E731
                                "iv": 0.13, "entry": ltp, "stop": ltp - 15}
    return {"symbol": "NIFTY", "verdict": verdict, "spot": 26000.0, "lotSize": 65,
            "expiry": {"date": "2026-12-15", "t": T0 + 7 * 86_400_000},
            "indexBias": {"blocked": preview, "score": -50, "checks": [{"key": "vwap", "vote": -1}],
                          "plan": {"direction": "SHORT", "entry": 26000.0, "stop": 26030.0, "tp1": 25950.0, "tp2": 25900.0}},
            "menu": {"preview": preview, "pick": {"label": "26050 PE"}, "buy": [card("ATM", 26000, 200.0), card("ITM", 26050, 230.0)],
                     "sell": []}}


def test_records_both_atm_and_itm_once_and_skips_previews():
    db.optfwd_clear()
    assert optfwd.record(_analysis(preview=True), T0) == []
    assert optfwd.record(_analysis(verdict="NO TRADE"), T0) == []
    ids = optfwd.record(_analysis(), T0)
    assert len(ids) == 2
    rows = db.optfwd_list(symbol="NIFTY")
    assert {r["tag"] for r in rows} == {"ATM", "ITM"} and sum(r["picked"] for r in rows) == 1
    assert all(r["entry"] == r["legs"][0]["px"] for r in rows) and rows[0]["legs"][0]["kind"] == "PE"
    assert optfwd.record(_analysis(), T0 + MIN) == []     # one running set per index


def test_summary_and_endpoint():
    db.optfwd_clear()
    optfwd.record(_analysis(), T0)
    for t in db.optfwd_list():
        db.optfwd_close(t["id"], status="closed", closed_t=T0 + 5 * MIN, exit=250.0, exit_reason="T2",
                        pnl_unit=50.0, pnl_lot=3250.0, r=2.5 if t["tag"] == "ATM" else -1.0, price_source="snapshot")
    s = optfwd.summary(db.optfwd_list())
    assert s["overall"]["n"] == 2 and s["overall"]["winRate"] == 50 and s["groups"]["NIFTY · buy ATM"]["avgR"] == 2.5
    from fastapi.testclient import TestClient
    from app import main
    j = TestClient(main.app).get("/api/options/forward").json()
    assert j["summary"]["overall"]["n"] == 2 and len(j["trades"]) == 2
    assert TestClient(main.app).delete("/api/options/forward").json()["deleted"] == 2
