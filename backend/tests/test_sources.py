"""Data sources: calendar, Screener.in, SEC EDGAR parsing, history import. All offline (fakes)."""
import base64
import io
import math
import time
from datetime import datetime

from fastapi.testclient import TestClient

from app import econcal, marketdata, providers
from app.main import app

cl = TestClient(app)


def trend_candles(n=600, sec=300, start=1_700_000_000_000):
    out, p = [], 100.0
    for i in range(n):
        o = p
        p = p * (1 + 0.001 * math.sin(i / 15) + 0.0004)
        out.append({"t": start + i * sec * 1000, "o": o, "h": max(o, p) * 1.001, "l": min(o, p) * 0.999, "c": p, "v": 1000 + i})
    return out


# ---------------------------------------------------------------- economic calendar
def test_calendar_normalize_and_currency_mapping():
    raw = [{"title": "CPI m/m", "country": "USD", "date": "2026-12-10T08:30:00-05:00", "impact": "High",
            "forecast": "0.3%", "previous": "0.2%"},
           {"title": "bad", "country": "EUR", "date": "not a date", "impact": "Low"}]
    ev = econcal.normalize(raw)
    assert len(ev) == 1 and ev[0]["currency"] == "USD" and ev[0]["t"] == int(datetime.fromisoformat("2026-12-10T13:30:00+00:00").timestamp() * 1000)
    assert econcal.currencies_for("OANDA:EURUSD")[0] == ["EUR", "USD"]
    assert econcal.currencies_for("BTCUSDT")[0] == ["USD"]
    assert econcal.currencies_for("CADILA HEALTHCARE")[0] == ["USD"]   # not CAD
    assert econcal.currencies_for("upstox:INFY")[1].startswith("Indian market")
    assert econcal.currencies_for("anything", ["gbp"])[0] == ["GBP"]


def test_news_blackout_blocks_sizing_and_warns_in_plan():
    r = cl.post("/api/ingest", json={"key": "test:EURUSD", "label": "EURUSD", "host": "test", "candleSec": 300,
                                     "candles": trend_candles()})
    iid = r.json()["instrumentId"]
    cl.put("/api/account", json={"balance": 10000, "riskPct": 1})
    now = int(time.time() * 1000)
    econcal._state["events"] = [
        {"t": now + 10 * 60_000, "title": "Non-Farm Employment Change", "currency": "USD", "impact": "High"},
        {"t": now + 5 * 60_000, "title": "JPY thing", "currency": "JPY", "impact": "High"},
        {"t": now + 3 * 3_600_000, "title": "German ZEW", "currency": "EUR", "impact": "Medium"},
    ]
    body = {"instrumentId": iid, "direction": "LONG", "entry": 100, "stop": 99, "targets": [102]}
    s = cl.post("/api/position-size", json=body).json()
    assert s["allowed"] is False and any("Non-Farm" in b for b in s["blockers"])
    assert not any("JPY thing" in b for b in s["blockers"])           # not this instrument's currency
    news = cl.get(f"/api/instruments/{iid}/news").json()
    assert news["currencies"] == ["EUR", "USD"] and len(news["blackout"]) == 1
    assert any(e["title"] == "German ZEW" for e in news["upcoming"])
    d = cl.get(f"/api/instruments/{iid}").json()
    assert d["plan"]["news"]["blackout"] and "High-impact news window" in d["plan"]["warnings"][0]
    # switch the gate off -> allowed again
    acc = cl.get("/api/account").json()["account"]
    cl.put("/api/account", json={**acc, "newsGate": False})
    assert cl.post("/api/position-size", json=body).json()["allowed"] is True
    cl.put("/api/account", json={**acc, "newsGate": True})
    econcal._state["events"] = []
    assert cl.post("/api/position-size", json=body).json()["allowed"] is True
    cal = cl.get("/api/calendar?impact=High").json()
    assert "status" in cal and cal["events"] == []


# ---------------------------------------------------------------- splits / currency
def test_split_adjustment_and_currency_conversion():
    years = [{"year": 2018, "shares_outstanding": 1000, "eps": 8.0}, {"year": 2019, "shares_outstanding": 1010, "eps": 8.4},
             {"year": 2020, "shares_outstanding": 4030, "eps": 2.2}, {"year": 2021, "shares_outstanding": 4000, "eps": 2.5}]
    notes = providers.adjust_splits(years)
    assert len(notes) == 1 and "4:1 between 2019 and 2020" in notes[0]
    assert years[0]["shares_outstanding"] == 4000 and years[0]["eps"] == 2.0
    conv = providers.convert_years([{"year": 2024, "revenue": 10.0, "shares_outstanding": 5.0, "eps": 1.0, "capex": None}], 80)
    assert conv[0]["revenue"] == 800 and conv[0]["shares_outstanding"] == 5.0 and conv[0]["eps"] == 80 and conv[0]["capex"] is None


# ---------------------------------------------------------------- SEC EDGAR (fake company facts)
def test_sec_years_parsing(monkeypatch):
    def dur(vals, unit="USD", form="10-K"):
        return {"units": {unit: [{"start": f"{y - 1}-10-01", "end": f"{y}-09-30", "val": v, "form": form,
                                  "filed": f"{y}-11-01"} for y, v in vals.items()]}}

    def inst(vals, unit="USD"):
        return {"units": {unit: [{"end": f"{y}-09-30", "val": v, "form": "10-K", "filed": f"{y}-11-01"} for y, v in vals.items()]}}

    ys = range(2015, 2021)
    facts = {"facts": {"us-gaap": {
        "Revenues": dur({y: 1000 + 100 * i for i, y in enumerate(ys)}),
        "NetIncomeLoss": dur({y: 100 + 10 * i for i, y in enumerate(ys)}),
        "OperatingIncomeLoss": dur({y: 150 for y in ys}),
        "NetCashProvidedByUsedInOperatingActivities": dur({y: 130 for y in ys}),
        "PaymentsToAcquirePropertyPlantAndEquipment": dur({y: 40 for y in ys}),
        "StockholdersEquity": inst({y: 500 for y in ys}),
        "Assets": inst({y: 900 for y in ys}),
        "LongTermDebtNoncurrent": inst({y: 100 for y in ys}),
        "WeightedAverageNumberOfDilutedSharesOutstanding": dur({y: 50 for y in ys}, unit="shares"),
    }}}
    # a quarterly 10-Q entry must be ignored
    facts["facts"]["us-gaap"]["Revenues"]["units"]["USD"].append(
        {"start": "2020-07-01", "end": "2020-09-30", "val": 999999, "form": "10-Q", "filed": "2020-11-01"})
    monkeypatch.setattr(providers, "sec_cik", lambda s: (123, "Fake Corp"))
    monkeypatch.setattr(providers, "_sec_get", lambda *a, **k: facts)
    years, title = providers.sec_years("FAKE")
    assert title == "Fake Corp" and [y["year"] for y in years] == list(ys)
    y = years[-1]
    assert y["revenue"] == 1500 and y["net_income"] == 150 and y["capex"] == -40 and y["total_debt"] == 100
    assert y["total_liabilities"] == 400 and y["shares_outstanding"] == 50


# ---------------------------------------------------------------- Screener.in export
def screener_xlsx() -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    wb.active.title = "Profit & Loss"
    ws = wb.create_sheet("Data Sheet")
    yrs = [datetime(2016 + i, 3, 31) for i in range(8)]
    sales = [1000 * 1.12 ** i for i in range(8)]
    rows = [
        ["COMPANY NAME", "TESTCO LTD"], [], ["META"], ["Number of shares", 10_000_000], ["Face Value", 10],
        ["Current Price", 950], ["Market Capitalization", 950], [],
        ["PROFIT & LOSS"], ["Report Date", *yrs], ["Sales", *sales],
        ["Depreciation", *[s * 0.03 for s in sales]], ["Interest", *[5] * 8],
        ["Profit before tax", *[s * 0.2 for s in sales]], ["Tax", *[s * 0.05 for s in sales]],
        ["Net profit", *[s * 0.15 for s in sales]], ["Dividend Amount", *[s * 0.04 for s in sales]], [],
        ["Quarters"], ["Report Date", *yrs[:4]], ["Sales", 1, 2, 3, 4], [],
        ["BALANCE SHEET"], ["Report Date", *yrs], ["Equity Share Capital", *[10] * 8],
        ["Reserves", *[300 + 100 * i for i in range(8)]], ["Borrowings", *[50] * 8], ["Other Liabilities", *[200] * 8],
        ["Total", *[560 + 100 * i for i in range(8)]], ["Net Block", *[200 + 20 * i for i in range(8)]],
        ["Capital Work in Progress", *[10] * 8], ["Investments", *[50] * 8], ["Other Assets", *[300 + 80 * i for i in range(8)]],
        ["Total", *[560 + 100 * i for i in range(8)]], ["Receivables", *[100] * 8], ["Inventory", *[80] * 8],
        ["Cash & Bank", *[60] * 8], ["No. of Equity Shares", *[10_000_000] * 8], [],
        ["CASH FLOW:"], ["Report Date", *yrs], ["Cash from Operating Activity", *[s * 0.17 for s in sales]], [],
        ["PRICE:", *[400 + 60 * i for i in range(8)]], [],
        ["DERIVED:"], ["Adjusted Equity Shares in Cr", *[1.0] * 8],
    ]
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_screener_parse_and_api():
    d = providers.parse_screener_xlsx(screener_xlsx())
    assert d["name"] == "TESTCO LTD" and d["price"] == 950 and len(d["years"]) == 8
    y = d["years"][-1]
    assert y["year"] == 2023 and y["equity"] == 1010 and y["shares_outstanding"] == 1.0
    assert abs(y["eps"] - y["net_income"]) < 1e-9 and y["total_debt"] == 50
    assert y["capex"] is not None and y["capex"] < 0 and d["years"][0]["capex"] is None
    assert d["history"] and d["history"][-1]["c"] == 820
    b64 = base64.b64encode(screener_xlsx()).decode()
    r = cl.post("/api/invest/stocks/screener", json={"fileBase64": b64, "symbol": "testco"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["stock"]["symbol"] == "TESTCO" and j["stock"]["source"] == "screener" and "crore" in j["stock"]["note"]
    assert j["analysis"]["verdict"]
    bad = cl.post("/api/invest/stocks/screener", json={"fileBase64": base64.b64encode(b"not excel at all").decode()})
    assert bad.status_code == 422


# ---------------------------------------------------------------- history import
def test_history_fetch_endpoint(monkeypatch):
    candles = trend_candles(800, 300, 1_600_000_000_000)
    monkeypatch.setitem(marketdata._FETCH, "upstox",
                        lambda sym, sec, days: (candles + [candles[-1]], {"name": "Infosys", "lotSize": 1, "assetClass": "stock"}))
    r = cl.post("/api/history/fetch", json={"source": "upstox", "symbol": "INFY", "candleSec": 300, "days": 30})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["imported"] == 800 and j["name"] == "Infosys"
    d = cl.get(f"/api/instruments/{j['instrumentId']}").json()
    assert d["totalCandles"] == 800 and d["instrument"]["spec"]["assetClass"] == "stock" and d["plan"]
    # same symbol again -> same instrument, no duplicates
    assert cl.post("/api/history/fetch", json={"source": "upstox", "symbol": "infy", "candleSec": 300, "days": 30}).json()["instrumentId"] == j["instrumentId"]
    assert cl.post("/api/history/fetch", json={"source": "binance", "symbol": "BTCUSDT", "candleSec": 120, "days": 3}).status_code == 422
    src = {s["id"]: s for s in cl.get("/api/history/sources").json()}
    assert src["dhan"]["enabled"] is False and src["binance"]["enabled"] is True


# ---------------------------------------------------------------- concurrency (regression: shared sqlite connection)
def test_concurrent_reads_do_not_collide():
    from concurrent.futures import ThreadPoolExecutor

    iid = cl.post("/api/ingest", json={"key": "test:conc", "label": "conc", "host": "test", "candleSec": 300,
                                       "candles": trend_candles(400)}).json()["instrumentId"]
    paths = [f"/api/instruments/{iid}?limit=300", f"/api/instruments/{iid}/signals", f"/api/journal/plans?instrumentId={iid}",
             "/api/instruments", "/api/risk", f"/api/instruments/{iid}/news"] * 8
    with ThreadPoolExecutor(12) as ex:
        codes = list(ex.map(lambda p: cl.get(p).status_code, paths))
    assert set(codes) == {200}
