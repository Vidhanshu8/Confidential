"""Extension trade terminal: account setup, paper trades with live P&L, exits, grading, and learning from them."""
import time

import pytest
from fastapi.testclient import TestClient

from app import adapt, live, main, paper

MIN = 60_000


@pytest.fixture(autouse=True)
def restore_account():
    """Terminal trades now count on the risk desk and move the balance: leave both as they were for other tests."""
    acc, subs = main.db.kv_get("account"), main.db.kv_get("accounts")
    keep = {r["id"] for r in main.db.paper_list(limit=5000)}
    yield
    for r in main.db.paper_list(limit=5000):
        if r["id"] not in keep:
            main.db.paper_delete(r["id"])
    main.db.kv_set("account", acc or {})
    main.db.kv_set("accounts", subs or {})


def _inst(n=200):
    now = int(time.time() * 1000) // MIN * MIN
    iid = main.db.upsert_instrument(f"paper-{now}", "BTCUSDT test", "test", None, 60)
    main.db.set_spec(iid, {**main.SPEC_DEFAULTS, "assetClass": "crypto", "feePct": 0.0})
    main.db.add_candles(iid, [{"t": now - (n - i) * MIN, "o": 100.0, "h": 100.2, "l": 99.8, "c": 100.0} for i in range(n)])
    return iid, now


def test_quick_account_setup_sets_balance_risk_and_min_rr():
    cl = TestClient(main.app)
    r = cl.post("/api/account/quick", json={"balance": 2500, "currency": "usd", "riskPct": 1, "minRR": 3}).json()
    assert r == {"balance": 2500.0, "currency": "USD", "riskPct": 1.0, "minRR": 3.0, "leverage": main.get_account()["leverage"]}
    assert main.get_account()["minRR"] == 3.0
    assert cl.post("/api/account/quick", json={"balance": -5}).status_code == 422


def test_paper_trade_live_pnl_manual_exit_moves_the_balance():
    cl = TestClient(main.app)
    iid, now = _inst()
    cl.post("/api/account/quick", json={"balance": 1000, "currency": "USD", "riskPct": 1, "minRR": 3, "leverage": 1})
    bal = main.get_account()["balance"]
    assert cl.post("/api/paper", json={"instrumentId": iid, "direction": "LONG", "entry": 100, "stop": 101, "qty": 1}).status_code == 422
    tr = cl.post("/api/paper", json={"instrumentId": iid, "direction": "LONG", "entry": 100, "stop": 99, "target": 103,
                                     "qty": 2}).json()
    assert tr["status"] == "open" and tr["risk_amount"] == 2 and tr["lots"] == 2
    live.push(iid, {"t": now, "o": 100, "h": 101.6, "l": 100, "c": 101.5})
    op = cl.get(f"/api/paper?instrumentId={iid}").json()["open"][0]
    assert op["mark"] == 101.5 and abs(op["live"]["pnl"] - 3.0) < 1e-9 and abs(op["live"]["r"] - 1.5) < 1e-9
    done = cl.post(f"/api/paper/{tr['id']}/close", json={}).json()
    assert done["status"] == "closed" and done["exit_reason"] == "manual" and abs(done["r"] - 1.5) < 1e-9
    assert abs(main.get_account()["balance"] - (bal + 3.0)) < 1e-9     # realised P&L moves the account
    assert abs(done["balance_after"] - (bal + 3.0)) < 1e-9
    st = cl.get(f"/api/paper?instrumentId={iid}").json()["stats"]
    assert st["trades"] >= 1 and st["winRatePct"] is not None
    assert cl.post(f"/api/paper/{tr['id']}/close", json={}).status_code == 409


def test_paper_trade_auto_closes_on_stop_and_tracks_excursions():
    iid, now = _inst()
    tid = main.db.paper_add({"instrument_id": iid, "label": "x", "direction": "SHORT", "opened_t": now - 5 * MIN,
                             "entry": 100.0, "stop": 101.0, "target": 97.0, "qty": 1.0, "multiplier": 1.0,
                             "risk_amount": 1.0, "fee_pct": 0.0, "checks": {"htf": True, "pattern": False}})
    tr = main.db.paper_get(tid)
    cs = [{"t": now - 4 * MIN, "o": 100, "h": 100.1, "l": 99.0, "c": 99.2},     # +1R in favour
          {"t": now - 3 * MIN, "o": 99.2, "h": 101.2, "l": 99.1, "c": 101.0}]   # through the stop
    g = paper.grade(tr, cs, 60, now)
    assert g["reason"] == "stop" and g["close"] == 101.0 and abs(g["mfe_r"] - 1.0) < 1e-9 and g["mae_r"] == -1.0
    main.grade_paper(main.db.get_instrument(iid), cs)
    tr = main.db.paper_get(tid)
    assert tr["status"] == "closed" and tr["exit_reason"] == "stop" and abs(tr["r"] + 1.0) < 1e-9
    rows = paper.learning_rows()
    assert any(r["checks"] == {"htf": True, "pattern": False} and r["r_net"] == -1.0 for r in rows)
    st = adapt.state()
    assert st.get("probeTrades", 0) >= 1                                  # closed paper trades feed the learning


def _fresh_account(cl, balance=1000, leverage=1, currency="USD", **rules):
    main.save_account({**main.get_account(), "currency": currency, "balance": balance, "peakBalance": balance, "leverage": leverage,
                               "riskPct": 1, "maxOpenTrades": 50, "maxTradesPerDay": 200, "maxOpenRiskPct": 100,
                               "revengeMinutes": 0, "tiltLockMinutes": 0, **rules})
    for r in main.db.paper_list(limit=5000):
        main.db.paper_delete(r["id"])


def test_terminal_account_equity_margin_and_delete_reverses_the_balance():
    cl = TestClient(main.app)
    iid, now = _inst()
    _fresh_account(cl, balance=1000, leverage=10)
    # notional 100 x 50 = 5000, at 1:10 it blocks 500; a second one needs 600 with 500 free: refused
    tr = cl.post("/api/paper", json={"instrumentId": iid, "direction": "LONG", "entry": 100, "stop": 99.9, "qty": 50}).json()
    assert abs(tr["margin"] - 500) < 1e-9
    live.push(iid, {"t": now, "o": 100, "h": 100.5, "l": 100, "c": 100.4})
    t = cl.get("/api/paper").json()
    acc = t["accounts"][0]
    assert abs(acc["openPnl"] - 20) < 1e-9 and abs(acc["equity"] - 1020) < 1e-9 and abs(acc["freeMargin"] - 520) < 1e-9
    r = cl.post("/api/paper", json={"instrumentId": iid, "direction": "LONG", "entry": 100, "stop": 99.9, "qty": 60})
    assert r.status_code == 422 and "free margin" in r.json()["detail"]
    done = cl.post(f"/api/paper/{tr['id']}/close", json={"exit": 100.4}).json()
    assert abs(main.get_account()["balance"] - 1020) < 1e-9 and done["exit_reason"] == "manual"
    assert cl.delete(f"/api/paper/{tr['id']}").json()["ok"]
    assert abs(main.get_account()["balance"] - 1000) < 1e-9          # a trade entered by mistake is taken back out


def test_risk_desk_counts_terminal_losses_and_records_the_broken_rule():
    cl = TestClient(main.app)
    iid, now = _inst()
    _fresh_account(cl, balance=1000, leverage=10, cooldownAfterLosses=2, cooldownMinutes=60)
    for _ in range(2):
        tr = cl.post("/api/paper", json={"instrumentId": iid, "direction": "LONG", "entry": 100, "stop": 99, "qty": 5}).json()
        cl.post(f"/api/paper/{tr['id']}/close", json={"exit": 99})
    assert abs(main.get_account()["balance"] - 990) < 1e-9
    desk = cl.get("/api/paper").json()["accounts"][0]["desk"]
    assert desk["canTrade"] is False and desk["consecutiveLosses"] == 2
    assert any("cool-down" in x for x in desk["reasons"])
    # still recorded (it mirrors what you did), with the rule it broke; sizing is blocked by the same desk
    tr = cl.post("/api/paper", json={"instrumentId": iid, "direction": "LONG", "entry": 100, "stop": 99, "qty": 50}).json()
    assert tr["rule_breaks"] and any("cool-down" in b for b in tr["rule_breaks"])
    assert any("above your" in b for b in tr["rule_breaks"])            # 50 risk = 5% vs 1% per trade
    assert any(w.startswith("Rule broken") for w in tr["warnings"])
    sz = cl.post("/api/position-size", json={"instrumentId": iid, "direction": "LONG", "entry": 100, "stop": 99}).json()
    assert sz["allowed"] is False


def test_option_trade_priced_on_premiums_closes_at_target_and_at_1515():
    from app import options as opt
    now = int(time.time() * 1000)
    o = {"symbol": "NIFTY", "expiry": "2099-01-01", "expiryMs": now + 10 * 86400_000, "strike": 26000.0, "kind": "CE", "lot": 75}
    tr = {"id": 0, "status": "open", "opt": o, "direction": "LONG", "opened_t": now - 30 * MIN, "entry": 100.0,
          "stop": 80.0, "target": 140.0, "qty": 75, "multiplier": 1.0, "risk_amount": 1500.0, "fee_pct": 0.0}
    g = paper.grade_option(tr, [(now - 40 * MIN, 10.0), (now - 20 * MIN, 120.0), (now - 10 * MIN, 145.0)], now,
                           intraday=False)
    assert g["reason"] == "target" and g["close"] == 140.0 and abs(g["mfe_r"] - 2.0) < 1e-9   # the pre-open 10 ignored
    g = paper.grade_option(tr, [(now - 20 * MIN, 79.0)], now, intraday=False)
    assert g["reason"] == "stop" and g["close"] == 80.0
    g = paper.grade_option(tr, [(now - 20 * MIN, 110.0)], now, intraday=False)
    assert "close" not in g and g["last"] == 110.0
    # intraday: anything still open is out at 15:15 IST of the day it was opened
    day = paper._exit_ms(now - 30 * MIN)
    assert day > now - 30 * MIN and day - (now - 30 * MIN) <= 86400_000
    tr2 = {**tr, "opened_t": day - 60 * MIN}
    g = paper.grade_option(tr2, [(day - 30 * MIN, 112.0), (day + 3 * MIN, 90.0)], day + 10 * MIN, intraday=True)
    assert g["reason"] == "time" and g["close"] == 90.0 and g["t"] == day
    snaps = [{"t": now, "rows": [{"k": 26000.0, "c": [101.5, 1, 1, 0.1], "p": [90.0, 1, 1, 0.1]}]}]
    assert paper.snap_prices(snaps, 26000.0, "CE") == [(now, 101.5)] and paper.snap_prices(snaps, 26000.0, "PE") == [(now, 90.0)]
    assert opt is not None


def test_option_trade_through_the_endpoint_uses_the_signal_and_moves_the_balance(monkeypatch):
    cl = TestClient(main.app)
    _fresh_account(cl, balance=100000, leverage=1, currency="INR", optionsIntraday=False)
    now = int(time.time() * 1000)
    meta = {"ok": True, "lotSize": 75, "underlyingType": "INDEX",
            "expiries": [{"date": "2099-01-01", "t": now + 5 * 86400_000}]}
    monkeypatch.setattr(main, "_opt_meta", lambda s: meta)
    monkeypatch.setattr(main, "_opt_underlying", lambda m, s: (_ for _ in ()).throw(RuntimeError("no candles")))
    px = {"v": 100.0}
    monkeypatch.setattr(main, "_fetch_chain", lambda s, m, e: (
        [{"strike": 26000.0, "ce": {"ltp": px["v"]}, "pe": {"ltp": 50.0}}], 26010.0, None, "nse"))
    main._opt_live.clear()
    card = {"label": "26000 CE", "entry": 98.0, "stop": 78.0, "tp1": 130, "tp2": 150}
    monkeypatch.setattr(main, "options_analysis", lambda s, e=None: {
        "verdict": "TRADE", "spot": 26010.0, "menu": {"buy": [card]},
        "indexBias": {"score": 4, "plan": {"kind": "sweep"}, "lock": {"status": "new", "kind": "sweep"},
                      "checks": [{"key": "oi", "vote": 1}]}})
    tr = cl.post("/api/paper", json={"option": {"symbol": "nifty", "strike": 26000, "kind": "CE"}, "direction": "LONG",
                                     "entry": 100, "stop": 80, "target": 150, "lots": 2}).json()
    assert tr["qty"] == 150 and tr["margin"] == 15000 and tr["setup"] == "index option sweep" and tr["with_plan"] == 1
    assert tr["plan_entry"] == 98.0 and abs(tr["slipR"] - 0.1) < 1e-9     # filled 2 above the card's 98 (20 risk)
    assert tr["label"].startswith("NIFTY 26000 CE")
    px["v"] = 120.0
    main._opt_live.clear()
    t = cl.get("/api/paper").json()
    op = t["open"][0]
    assert op["mark"] == 120.0 and abs(op["live"]["pnl"] - 3000) < 1e-9 and abs(next(a for a in t["accounts"] if a["currency"] == "INR")["equity"] - 103000) < 1e-9
    done = cl.post(f"/api/paper/{tr['id']}/close", json={}).json()
    assert done["exit"] == 120.0 and abs(main.get_account("INR")["balance"] - 103000) < 1e-9
    st = cl.get("/api/paper?setup=index option sweep").json()
    assert st["record"]["trades"] == 1 and st["stats"]["bySetup"][0]["setup"] == "index option sweep"
    # both or neither market: refused
    assert cl.post("/api/paper", json={"direction": "LONG", "entry": 1, "stop": 0.5, "qty": 1}).status_code == 422


def test_you_vs_the_signal_pairs_with_the_shadow_trade():
    rows = [
        {"status": "closed", "r": 0.5, "shadow_r": 2.0, "exit_reason": "manual", "direction": "LONG", "entry": 101.0,
         "plan_entry": 100.0, "plan_stop": 98.0, "setup": "top-down OB", "with_plan": 1, "pnl": 5, "rule_breaks": None},
        {"status": "closed", "r": -1.0, "shadow_r": -1.0, "exit_reason": "stop", "direction": "SHORT", "entry": 100.0,
         "plan_entry": 100.0, "plan_stop": 101.0, "setup": "top-down OB", "with_plan": 1, "pnl": -10,
         "rule_breaks": ["cool-down"]},
    ]
    st = paper.stats(rows)
    vs = st["vsSignal"]
    assert vs["paired"] == 2 and abs(vs["yourAvgR"] + 0.25) < 1e-9 and abs(vs["signalAvgR"] - 0.5) < 1e-9
    assert abs(vs["gapR"] + 0.75) < 1e-9 and abs(vs["avgSlipR"] - 0.25) < 1e-9
    assert vs["manualExits"] == 1 and abs(vs["manualExitCostR"] - 1.5) < 1e-9
    assert st["rulesBroken"]["trades"] == 1 and st["rulesKept"]["avgR"] == 0.5
    assert st["bySetup"][0]["setup"] == "top-down OB" and st["bySetup"][0]["trades"] == 2
    # the options shadow: same strike, opened within 15 min
    now = int(time.time() * 1000)
    tid = main.db.optfwd_add({"symbol": "NIFTY", "expiry": "2099-01-01", "expiry_ms": now, "side": "buy", "tag": "ATM",
                              "label": "26000 CE", "direction": "LONG", "legs": [], "opened_t": now - 5 * MIN,
                              "entry": 100, "risk": 20, "lot": 75, "picked": 1, "checks": []})
    main.db.optfwd_close(tid, status="closed", r=1.7)
    assert main.db.shadow_opt("nifty", "26000 CE", now) == 1.7 and main.db.shadow_opt("NIFTY", "26000 CE", now - 3600_000) is None


def test_usd_and_inr_accounts_stay_separate():
    cl = TestClient(main.app)
    iid, now = _inst()                                   # a crypto instrument: the USD account
    main.db.kv_set("accounts", {})
    cl.post("/api/account/quick", json={"balance": 1000, "currency": "USD", "riskPct": 1, "minRR": 3, "leverage": 10})
    cl.post("/api/account/quick", json={"balance": 500000, "currency": "INR", "riskPct": 2, "minRR": 3, "leverage": 5})
    accs = {a["currency"]: a for a in cl.get("/api/accounts").json()["accounts"]}
    assert accs["USD"]["balance"] == 1000 and accs["INR"]["balance"] == 500000 and accs["INR"]["riskPct"] == 2
    assert main.ccy_of(main.db.get_instrument(iid)) == "USD"
    tr = cl.post("/api/paper", json={"instrumentId": iid, "direction": "LONG", "entry": 100, "stop": 99, "qty": 5}).json()
    assert tr["ccy"] == "USD" and abs(tr["margin"] - 50) < 1e-9          # USD leverage 1:10
    cl.post(f"/api/paper/{tr['id']}/close", json={"exit": 99})
    assert main.get_account("USD")["balance"] == 995 and main.get_account("INR")["balance"] == 500000
    t = cl.get("/api/paper").json()
    by = {a["currency"]: a for a in t["accounts"]}
    assert by["USD"]["desk"]["todayPnl"] == -5 and by["INR"]["desk"]["todayPnl"] == 0   # each desk counts its own
    sz = cl.post("/api/position-size", json={"instrumentId": iid, "direction": "LONG", "entry": 100, "stop": 99}).json()
    assert 5 < sz["riskAmount"] <= 9.95                              # 1% of the USD balance (whole units), not INR
    # an Indian instrument sizes from the INR account
    nse = main.db.upsert_instrument(f"nse-{now}", "RELIANCE.NS", "test", None, 60)
    main.db.set_spec(nse, {**main.SPEC_DEFAULTS, "assetClass": "stock", "feed": {"source": "yahoo", "symbol": "RELIANCE.NS"}})
    assert main.ccy_of(main.db.get_instrument(nse)) == "INR"
    assert cl.delete("/api/accounts/INR").json()["ok"] and main.get_account("INR")["balance"] == 0
