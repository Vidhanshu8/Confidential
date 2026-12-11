"""NSE stock watch: NIFTY 50 + NIFTY BANK stocks as live instruments, polled in market hours only, alerts with the option."""
import time

from app import feeds, main, marketdata, notify, nsewatch

MIN = 60_000


def test_constituents_from_nse_deduplicated_with_a_fallback(monkeypatch):
    main.db.kv_set("nsewatch:list", None)
    monkeypatch.setattr(marketdata, "nse_index_constituents",
                        lambda idx: ["RELIANCE", "HDFCBANK"] if idx == "NIFTY 50" else ["HDFCBANK", "PNB"])
    syms, src = nsewatch.constituents()
    assert syms == ["RELIANCE", "HDFCBANK", "PNB"] and src == "nse"
    main.db.kv_set("nsewatch:list", None)
    monkeypatch.setattr(marketdata, "nse_index_constituents", lambda idx: (_ for _ in ()).throw(RuntimeError("403")))
    syms, src = nsewatch.constituents()
    assert "SBIN" in syms and "PNB" in syms and "built-in" in src and len(syms) == len(set(syms))
    main.db.kv_set("nsewatch:list", None)


def test_sync_creates_watched_instruments_and_the_switch_stops_them(monkeypatch):
    main.db.kv_set("nsewatch:list", {"day": nsewatch._today(), "symbols": ["AAA", "BBB"], "source": "nse"})
    monkeypatch.setattr(nsewatch.time, "sleep", lambda s: None)
    monkeypatch.setenv("TSA_NSE_WATCH", "1")
    made = []

    def ensure(sym):
        if sym == "BBB":
            raise RuntimeError("not on Upstox")
        iid = main.db.upsert_instrument(f"upstox:TEST_{sym}|60", f"{sym} (options underlying)", "upstox", None, 60)
        main.db.set_spec(iid, {**main.SPEC_DEFAULTS, "feed": {"source": "upstox", "symbol": f"NSE_EQ|{sym}"}})
        made.append(sym)
        return main.db.get_instrument(iid)
    nsewatch._state.update(ready=[], errors={})
    st = nsewatch.sync(ensure, lambda: {"nseWatch": True})
    # the two indices are loaded first (stocks are measured against them), but are not scan members
    assert made == ["NIFTY", "BANKNIFTY", "AAA"] and st["ready"] == 1 and "BBB" in st["errors"]
    assert nsewatch.benchmark_of("HDFCBANK") == "BANKNIFTY" and nsewatch.benchmark_of("TCS") == "NIFTY"
    inst = next(i for i in main.db.list_instruments() if i["key"] == "upstox:TEST_AAA|60")
    spec = main.db.get_spec(inst)
    assert spec["watch"] == "nse" and spec["session"] == "nse" and spec["pollSec"] == nsewatch.POLL_S and spec["autoUpdate"]
    assert nsewatch.symbol_of(spec) == "AAA"
    nsewatch.sync(ensure, lambda: {"nseWatch": False})                 # switched off: polling stops
    fresh = lambda: main.db.get_spec(main.db.get_instrument(inst["id"]))  # noqa: E731
    assert fresh()["autoUpdate"] is False and made == ["NIFTY", "BANKNIFTY", "AAA"]
    nsewatch.sync(ensure, lambda: {"nseWatch": True})
    assert fresh()["autoUpdate"] is True and made.count("AAA") == 1   # a stock is not loaded twice
    main.db.set_spec(inst["id"], {**fresh(), "autoUpdate": False})
    main.db.kv_set("nsewatch:list", None)


def test_feed_polls_nse_stocks_only_in_market_hours_and_slower(monkeypatch):
    iid = main.db.upsert_instrument("upstox:TEST_POLL|60", "POLL", "upstox", None, 60)
    main.db.set_spec(iid, {**main.SPEC_DEFAULTS, "feed": {"source": "upstox", "symbol": "x"}, "autoUpdate": True,
                           "session": "nse", "pollSec": 120})
    now = int(time.time() * 1000)
    main.db.add_candles(iid, [{"t": now - 10 * MIN, "o": 1, "h": 1, "l": 1, "c": 1}])
    due = lambda: [i["id"] for i, _, _ in feeds.due_instruments(now)]  # noqa: E731
    monkeypatch.setattr(feeds, "_nse_open", lambda t: False)
    assert iid not in due()
    monkeypatch.setattr(feeds, "_nse_open", lambda t: True)
    feeds._state.pop(iid, None)
    assert iid in due()
    feeds._state[iid] = {"polled": now - 60_000}                       # polled a minute ago: wait for 2 minutes
    assert iid not in due()
    feeds._state[iid] = {"polled": now - 130_000}
    assert iid in due()
    # an up-to-date Upstox feed asks for today's candles only (one request)
    asked = {}
    monkeypatch.setattr(marketdata, "fetch_candles", lambda src, sym, sec, days: (asked.update(days=days), ([], {}))[1])
    feeds.update_one(main.db.get_instrument(iid), {"source": "upstox", "symbol": "x"}, now - 10 * MIN, lambda i: None, now)
    assert asked["days"] == 0
    main.db.set_spec(iid, {**main.db.get_spec(main.db.get_instrument(iid)), "autoUpdate": False})
    feeds._state.pop(iid, None)


def test_stock_setup_alert_carries_the_option_contract(monkeypatch):
    monkeypatch.setattr(main, "options_analysis", lambda s, e=None: {
        "expiry": {"date": "2026-12-30"}, "lotSize": 500,
        "menu": {"buy": [{"label": "2900 CE", "tag": "ATM", "entryZone": [40, 42], "stop": 30, "tp1": 55, "tp2": 70,
                          "rr2": 2.6, "lots": 1, "liquid": True}], "pick": {"label": "2900 CE", "why": "ATM is liquid"}}})
    lines = main._stock_option_lines("RELIANCE")
    assert "BUY RELIANCE 2900 CE" in lines[1] and "lot 500" in lines[0] and "ATM is liquid" in lines[-1]
    p = {"direction": "LONG", "verdict": "TAKE", "score": 70, "entry": 2890, "stop": 2870, "checks": []}
    txt = notify.chart_setup("RELIANCE (NSE)", p, None, None, None, lines)
    assert "RELIANCE (NSE)" in txt and "2900 CE" in txt
    monkeypatch.setattr(main, "options_analysis", lambda s, e=None: 1 / 0)
    assert main._stock_option_lines("RELIANCE") == []
