"""Extension trade terminal: account setup, paper trades with live P&L, exits, grading, and learning from them."""
import time

from fastapi.testclient import TestClient

from app import adapt, live, main, paper

MIN = 60_000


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


def test_paper_trade_live_pnl_manual_exit_and_balance_untouched():
    cl = TestClient(main.app)
    iid, now = _inst()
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
    assert main.get_account()["balance"] == bal                       # paper: the real balance is never changed
    st = cl.get(f"/api/paper?instrumentId={iid}").json()["stats"]
    assert st["trades"] == 1 and st["winRatePct"] == 100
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
