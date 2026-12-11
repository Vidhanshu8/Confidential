"""Crypto / gold / forex watch: kept live like the NSE stock scan, never loaded twice, gold only from a live source."""
from app import main, marketwatch


def _cleanup():
    for i in main.db.list_instruments():
        if i["key"].startswith(("binance:", "yahoo:", "mt5:", "oanda:", "bybit:TESTMW")):
            main.db.delete_instrument(i["id"])


def test_sync_loads_missing_markets_skips_covered_and_explains_gold(monkeypatch):
    _cleanup()
    monkeypatch.setenv("TSA_MARKET_WATCH", "1")
    for k in ("MT5_PATH", "MT5_LOGIN", "OANDA_API_TOKEN"):
        monkeypatch.setenv(k, "")
    monkeypatch.setattr(marketwatch.time, "sleep", lambda s: None)
    # BTC already followed live on 1m from another source: not loaded again
    iid = main.db.upsert_instrument("bybit:TESTMW_BTCUSDT|60", "BTCUSDT (perp)", "bybit", None, 60)
    main.db.set_spec(iid, {**main.SPEC_DEFAULTS, "feed": {"source": "bybit", "symbol": "BTCUSDT"}, "autoUpdate": True})
    made = []

    def ensure(source, symbol, days, label):
        made.append((source, symbol))
        i = main.db.upsert_instrument(f"{source}:{symbol}|60", label, source, None, 60)
        main.db.set_spec(i, {**main.SPEC_DEFAULTS, "feed": {"source": source, "symbol": symbol}, "autoUpdate": True})
        return main.db.get_instrument(i)
    marketwatch._state.update(ready={}, errors={}, skipped={})
    st = marketwatch.sync(ensure, lambda: {"marketWatch": True})
    assert ("binance", "BTCUSDT") not in made and ("binance", "ETHUSDT") in made
    assert ("yahoo", "EURUSD=X") in made and ("yahoo", "USDJPY=X") in made
    assert not any(s in ("mt5", "oanda") or sym.endswith("=F") for s, sym in made)       # no delayed gold
    assert "XAUUSD" in st["skipped"] and "MT5 or OANDA" in st["skipped"]["XAUUSD"]
    assert st["ready"]["BTCUSD"] == "BTCUSDT (perp)" and "EURUSD" in st["ready"]
    n = len(made)
    marketwatch.sync(ensure, lambda: {"marketWatch": True})
    assert len(made) == n                                                             # never loaded twice
    marketwatch.sync(ensure, lambda: {"marketWatch": False})                          # off: polling stops
    eth = next(i for i in main.db.list_instruments() if i["key"] == "binance:ETHUSDT|60")
    assert main.db.get_spec(eth)["autoUpdate"] is False
    monkeypatch.setenv("OANDA_API_TOKEN", "x")                                         # gold once a live source exists
    marketwatch.sync(ensure, lambda: {"marketWatch": True})
    assert ("oanda", "XAU_USD") in made
    _cleanup()
