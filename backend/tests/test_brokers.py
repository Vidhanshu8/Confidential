"""MT5 adapter (fake MetaTrader5 module), live candles, live feeds. Offline."""
import sys
import time
import types

from fastapi.testclient import TestClient

from app import brokers, feeds, live, marketdata
from app.main import app

cl = TestClient(app)
SERVER_OFFSET = 2 * 3600  # broker server clock UTC+2, like many MT5 brokers


def fake_mt5(n_bars=500, sec=300):
    m = types.ModuleType("MetaTrader5")
    for i, name in enumerate(["M1", "M5", "M15", "M30", "H1", "H4", "D1"]):
        setattr(m, f"TIMEFRAME_{name}", i)
    now = int(time.time())
    first = (now // sec) * sec - (n_bars - 1) * sec  # last bar = the forming one
    bars = [{"time": first + i * sec + SERVER_OFFSET, "open": 1.1 + i * 1e-5, "high": 1.1002 + i * 1e-5,
             "low": 1.0998 + i * 1e-5, "close": 1.1001 + i * 1e-5, "tick_volume": 100 + i, "spread": 8, "real_volume": 0}
            for i in range(n_bars)]
    info = types.SimpleNamespace(name="EURUSDm", visible=True, description="Euro vs US Dollar", path="Forex\\Majors\\EURUSDm",
                                 trade_contract_size=100000.0, trade_tick_value=1.0, trade_tick_size=0.00001,
                                 volume_step=0.01, volume_min=0.01, currency_profit="USD", point=0.00001, spread=8)
    m.initialize = lambda **kw: True
    m.last_error = lambda: (1, "ok")
    m.account_info = lambda: types.SimpleNamespace(server="Exness-MT5Real", currency="USD", company="Exness")
    m.terminal_info = lambda: types.SimpleNamespace(company="Exness Technologies")
    m.symbol_info = lambda s: info if s == "EURUSDm" else None
    m.symbol_select = lambda s, on: True
    m.symbols_get = lambda group=None: [info]
    m.symbol_info_tick = lambda s: types.SimpleNamespace(time=now + SERVER_OFFSET)
    m.copy_rates_from_pos = lambda s, tf, start, count: bars[-count:]
    return m


def test_mt5_history_spec_offset_and_sizing(monkeypatch):
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5())
    brokers._offset_cache.update(value=None, at=0)
    ok, note = brokers.mt5_status()
    assert ok and "Exness" in note and "Read-only" in note
    candles, meta = brokers.mt5_fetch("EURUSDm", 300, 1)
    assert abs(candles[-1]["t"] / 1000 - (int(time.time()) // 300) * 300) < 1  # server time shifted back to UTC
    fee = meta["spec"].pop("feePct")
    assert meta["spec"] == {"assetClass": "forex", "lotSize": 0.01, "minQty": 0.01, "multiplier": 100000.0}
    assert 0.003 < fee < 0.004  # 0.8 pip spread -> ~0.0036 % per side
    assert "UTC+2" in meta["note"]
    bad = None
    try:
        brokers.mt5_fetch("EURUSD", 300, 1)
    except RuntimeError as e:
        bad = str(e)
    assert bad and "EURUSDm" in bad  # suggests the broker's real symbol name

    r = cl.post("/api/history/fetch", json={"source": "mt5", "symbol": "EURUSDm", "candleSec": 300, "days": 1})
    assert r.status_code == 200, r.text
    iid = r.json()["instrumentId"]
    spec = cl.get(f"/api/instruments/{iid}").json()["instrument"]["spec"]
    assert spec["multiplier"] == 100000 and spec["lotSize"] == 0.01 and spec["feed"] == {"source": "mt5", "symbol": "EURUSDm"}
    # 1% of 10,000 = 100 risk; 50-pip stop = 0.005 x 100,000 = 500 per lot -> 0.20 lots, minus spread cost -> 0.19
    cl.put("/api/account", json={"balance": 10000, "riskPct": 1, "leverage": 100, "newsGate": False})
    s = cl.post("/api/position-size", json={"instrumentId": iid, "direction": "LONG", "entry": 1.1, "stop": 1.095}).json()
    assert s["qty"] in (0.19, 0.2), s


def test_mt5_missing_package_message(monkeypatch):
    monkeypatch.setitem(sys.modules, "MetaTrader5", None)  # import fails
    ok, note = brokers.mt5_status()
    assert not ok and "pip install MetaTrader5" in note


def test_live_from_extension_and_from_feed(monkeypatch):
    sec = 60
    now = int(time.time() * 1000)
    t0 = (now // 60000) * 60000
    hist = [{"t": t0 - (200 - i) * 60000, "o": 100 + i * .1, "h": 100.2 + i * .1, "l": 99.8 + i * .1, "c": 100.1 + i * .1, "v": 1}
            for i in range(200)]
    # extension instrument: the page posts its forming candle
    iid = cl.post("/api/ingest", json={"key": "ext:LIVE", "label": "ext", "host": "x", "candleSec": sec, "candles": hist}).json()["instrumentId"]
    assert cl.get(f"/api/instruments/{iid}/live").json()["candle"] is None
    forming = {"t": t0, "o": 120, "h": 121, "l": 119.5, "c": 120.5}
    assert cl.post("/api/live", json={"key": "ext:LIVE", "candle": forming}).status_code == 200
    lv = cl.get(f"/api/instruments/{iid}/live").json()
    assert lv["live"] and lv["source"] == "extension" and lv["candle"]["c"] == 120.5
    assert cl.post("/api/live", json={"key": "nope", "candle": forming}).status_code == 404

    # feed instrument: polled on demand, throttled per source, closed candles stored on the way
    calls = []

    def fake(sym, s, days):
        calls.append(days)
        return hist + [{"t": t0 - 60000, "o": 1, "h": 2, "l": .5, "c": 1.5, "v": 1}, {"t": t0, "o": 1.5, "h": 2.5, "l": 1.4, "c": 2.2, "v": 3}], {"name": "X"}

    monkeypatch.setitem(marketdata._FETCH, "bybit", fake)
    fid = cl.post("/api/history/fetch", json={"source": "bybit", "symbol": "LIVEUSDT", "candleSec": sec, "days": 1}).json()["instrumentId"]
    n_closed = cl.get(f"/api/instruments/{fid}").json()["totalCandles"]
    calls.clear()
    live._live.pop(fid, None)
    lv = cl.get(f"/api/instruments/{fid}/live").json()
    assert lv["live"] and lv["source"] == "bybit" and lv["candle"]["c"] == 2.2 and len(calls) == 1
    cl.get(f"/api/instruments/{fid}/live")
    assert len(calls) == 1  # within Bybit's 2 s gap: served from memory
    assert cl.get(f"/api/instruments/{fid}").json()["totalCandles"] == n_closed  # nothing new had closed


def test_feed_updater_pulls_new_candles_and_backs_off(monkeypatch):
    sec = 300
    now = int(time.time() * 1000)
    base = (now // (sec * 1000)) * sec * 1000 - 10 * sec * 1000
    hist = [{"t": base - (100 - i) * sec * 1000, "o": 1, "h": 1.1, "l": .9, "c": 1.05, "v": 1} for i in range(100)]
    new = [{"t": base + i * sec * 1000, "o": 1, "h": 1.2, "l": .95, "c": 1.1, "v": 2} for i in range(5)]
    monkeypatch.setitem(marketdata._FETCH, "kraken", lambda s, sec_, d: (hist, {"name": "K"}))
    iid = cl.post("/api/history/fetch", json={"source": "kraken", "symbol": "XBTUSD", "candleSec": sec, "days": 2}).json()["instrumentId"]
    due = {i["id"]: (i, f, t) for i, f, t in feeds.due_instruments(now)}
    assert iid in due
    refreshed = []
    monkeypatch.setitem(marketdata._FETCH, "kraken", lambda s, sec_, d: (hist + new, {"name": "K"}))
    assert feeds.update_one(*due[iid], refreshed.append, now) == 5 and refreshed == [iid]
    assert cl.get(f"/api/instruments/{iid}").json()["totalCandles"] == 105

    def boom(*a):
        raise RuntimeError("down")

    monkeypatch.setitem(marketdata._FETCH, "kraken", boom)
    assert feeds.update_one(*due[iid], refreshed.append, now) == 0
    st = feeds.status(iid)
    assert st["error"] and st["next"] > now
    # switching the feed off in Setup stops it
    spec = cl.get(f"/api/instruments/{iid}").json()["instrument"]["spec"]
    cl.put(f"/api/instruments/{iid}/spec", json={**spec, "autoUpdate": False})
    feeds._state.pop(iid, None)
    assert iid not in {i["id"] for i, _, _ in feeds.due_instruments(now + 10 ** 9)}
