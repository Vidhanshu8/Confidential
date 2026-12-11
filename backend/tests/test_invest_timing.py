"""Investing tab: long-term timing on weekly / daily candles (never the intraday engine)."""
import math

from app import invest_timing as it
from app import main, notify

DAY = 86_400_000
T0 = 1_600_000_000_000


def _daily(fn, n=600):
    out = []
    for i in range(n):
        c = fn(i)
        out.append({"t": T0 + i * DAY, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c})
    return out


def up_pullback(i):     # steady uptrend with waves, ending in a pullback to the averages
    base = 100 * math.exp(0.0012 * i) + 6 * math.sin(i / 15)
    return base * (0.93 if i > 585 else 1.0)


def test_uptrend_pullback_is_a_buy():
    d = _daily(up_pullback)
    t = it.analyze(d, _daily(lambda i: 100 + 0.01 * i), "NIFTY 50")
    assert t["ok"] and t["trend"] == "up"
    assert t["rs"]["d6"] > 0
    assert len(t["tranches"]) == 3 and t["tranches"][0]["price"] >= t["tranches"][2]["price"]
    assert t["thesisStop"] < t["price"]
    assert t["timing"] in ("BUY", "STARTER")


def test_downtrend_is_avoid_whatever_the_fundamentals():
    d = _daily(lambda i: 300 * math.exp(-0.0015 * i) + 3 * math.sin(i / 9))
    t = it.analyze(d)
    assert t["trend"] == "down" and t["timing"] == "AVOID"
    assert it.combine("INVEST", t)["verdict"] == "GOOD BUSINESS, DOWNTREND"
    assert it.combine("AVOID", t)["verdict"] == "AVOID"


def test_stretched_uptrend_waits():
    d = _daily(lambda i: 100 * math.exp(0.004 * i))       # parabolic: far above its averages
    t = it.analyze(d)
    assert t["trend"] == "up" and t["timing"] == "WAIT" and t["ext200"] > it.EXT_200
    assert it.combine("ACCUMULATE", t)["verdict"] == "GOOD BUSINESS, WAIT"


def test_not_enough_history():
    t = it.analyze(_daily(lambda i: 100, n=100))
    assert not t["ok"] and it.combine("INVEST", t)["verdict"] == "INVEST"


def test_weekly_resample():
    w = it.weekly(_daily(lambda i: 100 + i, n=21))
    assert 3 <= len(w) <= 4 and w[-1]["c"] == 120


def test_daily_watch_alerts_once_on_a_new_buy(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "configured", lambda: True)
    monkeypatch.setattr(notify, "once", lambda k, txt: sent.append((k, txt)) or True)
    st = {"symbol": "DEMO.NS", "name": "Demo", "price": 100.0, "years": [], "is_financial": 0, "history": []}
    monkeypatch.setattr(main.db, "list_stocks", lambda: [{"symbol": "DEMO.NS"}])
    monkeypatch.setattr(main.db, "get_stock", lambda s: st)
    monkeypatch.setattr(main.fa, "analyze_stock", lambda *a, **k: {"verdict": "INVEST", "qualityScore": 80,
                                                                   "valuation": "UNDERVALUED", "value": {}})
    verdict = {"v": "BUY NOW"}
    monkeypatch.setattr(main, "invest_timing_for", lambda s, a: (
        {"ok": True, "zone": {"lo": 95, "hi": 100}, "tranches": [], "price": 100, "stage": "Stage 2 uptrend",
         "why": "x", "thesisWhy": "y"}, {"verdict": verdict["v"], "action": "Buy in three tranches."}))
    main.db.kv_set("invwatch", None)
    main.invest_watch_once(force=True)
    main.invest_watch_once(force=True)              # still a buy: no second alert
    assert len(sent) == 1 and "LONG-TERM BUY" in sent[0][1] and "DEMO.NS" in sent[0][1]
    verdict["v"] = "GOOD BUSINESS, WAIT"
    main.invest_watch_once(force=True)
    verdict["v"] = "BUY NOW"
    main.invest_watch_once(force=True)              # back into the zone: alert again
    assert len(sent) == 2
    main.db.kv_set("invwatch", None)
