"""Automatic history for extension pages: symbol guessing, price matching, shift, and never replacing page candles."""
from app import backfill, db

T0 = 1_765_000_000_000 - (1_765_000_000_000 % 60_000)


def _cs(n, start_t, price, step=0.5):
    return [{"t": start_t + i * 60_000, "o": price + i * step, "h": price + i * step + 1, "l": price + i * step - 1,
             "c": price + i * step + 0.2} for i in range(n)]


def _inst(key="site:example.com|#p|60"):
    iid = db.upsert_instrument(key, "BTC USD Chart", "example.com", "https://example.com/btc-usd", 60)
    return db.get_instrument(iid)


def test_candidates():
    c = backfill.candidates
    assert c("BTC USD Binance Chart - Investing.com")[0] == ("binance", "BTCUSDT")
    assert c("https://site/crypto/ethereum/chart")[0] == ("binance", "ETHUSDT")
    assert c("XAU/USD Chart Live")[-1] == ("yahoo", "GC=F") and ("oanda", "XAU_USD") in c("Gold spot")
    assert c("EUR/USD live")[0] == ("oanda", "EUR_USD") and ("yahoo", "EURUSD=X") in c("EURUSD")
    assert c("BANKNIFTY 1!") == [("upstox", "NIFTY BANK")] and c("NIFTY 50") == [("upstox", "NIFTY 50")]
    assert c("my notes page") == []


def test_wants_short_history_and_gaps(monkeypatch):
    monkeypatch.setenv("TSA_BACKFILL", "1")
    inst = _inst("site:a|#x|60")
    backfill._state.clear()
    assert backfill.wants(inst, _cs(40, T0, 100))
    full = _cs(backfill.need_candles(60), T0, 100, step=0)
    assert not backfill.wants(inst, full)
    holed = full[:3000] + [{**c, "t": c["t"] + 3 * 3600_000} for c in full[3000:]]
    assert backfill.wants(inst, holed)
    backfill._state[inst["id"]] = {"status": "loading", "at": 0}
    assert not backfill.wants(inst, _cs(40, T0, 100))          # already loading
    monkeypatch.setenv("TSA_BACKFILL", "0")
    backfill._state.clear()
    assert not backfill.wants(inst, _cs(40, T0, 100))


def test_run_shifts_and_keeps_page_candles():
    inst = _inst("site:b|#y|60")
    page = _cs(20, T0 + 300 * 60_000, 3000)                 # the page started 300 min after the source history begins
    db.add_candles(inst["id"], page)
    src = [{**c, "o": c["o"] - 12, "h": c["h"] - 12, "l": c["l"] - 12, "c": c["c"] - 12}
           for c in _cs(320, T0, 3000 - 300 * 0.5)]         # same market, 12 lower (e.g. another feed)
    calls = []

    def fetch(source, symbol, sec, days):
        calls.append((source, symbol))
        if source == "binance":
            raise RuntimeError("unknown symbol")
        return src, {}

    refreshed = []
    res = backfill.run(inst, "BTC USD", refreshed.append, fetch=fetch)
    assert res["status"] == "done" and res["symbol"] == "BTC-USD" and calls[0] == ("binance", "BTCUSDT")
    assert abs(res["shift"] - 12) < 1e-9 and res["added"] == 300 and refreshed == [inst["id"]]
    got = {c["t"]: c for c in db.get_candles(inst["id"], 1000)}
    assert len(got) == 320
    for c in page:                                          # page candles untouched
        assert got[c["t"]]["c"] == c["c"]
    first = src[0]
    assert abs(got[first["t"]]["c"] - (first["c"] + 12)) < 1e-9   # loaded candles shifted onto the page's prices
    assert db.get_spec(db.get_instrument(inst["id"]))["history"] == {"source": "yahoo", "symbol": "BTC-USD"}


def test_run_rejects_a_different_market():
    inst = _inst("site:c|#z|60")
    db.add_candles(inst["id"], _cs(20, T0, 3790))          # page shows ~3,790
    res = backfill.run(inst, "BTC USD", lambda i: None, fetch=lambda *a: (_cs(400, T0 - 100 * 60_000, 92000), {}))
    assert res["status"] == "failed" and "price differs" in res["error"]
    assert len(db.get_candles(inst["id"], 1000)) == 20
