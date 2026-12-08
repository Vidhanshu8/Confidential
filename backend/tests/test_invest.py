import pytest
from fastapi.testclient import TestClient

from app import fundamentals as fa
from app.main import app


def company(rev0, g_rev, margin, roe_equity_mult, debt, shares, years=6, ocf_mult=1.2, share_growth=0.0):
    rows = []
    rev, sh = rev0, shares
    equity = rev0 * 0.5
    re_ = rev0 * 0.2
    for i in range(years):
        ni = rev * margin
        equity += ni * 0.6
        re_ += ni * 0.6
        rows.append({
            "year": 2019 + i, "revenue": rev, "operating_income": ni * 1.35, "net_income": ni, "eps": ni / sh,
            "interest_expense": debt * 0.08, "depreciation": rev * 0.03, "operating_cash_flow": ni * ocf_mult,
            "capex": -rev * 0.04, "dividends_paid": -ni * 0.3, "total_assets": equity + debt + rev * 0.3,
            "total_liabilities": debt + rev * 0.3, "current_assets": rev * 0.5, "current_liabilities": rev * 0.25,
            "total_debt": debt, "cash": rev * 0.1, "equity": equity, "retained_earnings": re_, "shares_outstanding": sh,
        })
        rev *= 1 + g_rev
        sh *= 1 + share_growth
    return rows


def to_csv(rows):
    return ",".join(fa.FIELDS) + "\n" + "\n".join(",".join(str(r[f]) for f in fa.FIELDS) for r in rows)


def test_strong_compounder_cheap_is_invest():
    rows = company(1000, 0.15, 0.18, 1, debt=50, shares=100)
    eps = rows[-1]["net_income"] / 100
    a = fa.analyze_stock(rows, price=eps * 10, s={})  # P/E 10 for a 15% grower
    assert a["qualityScore"] >= 70, a["checks"]
    assert a["valuation"] == "UNDERVALUED" and a["verdict"] == "INVEST"
    assert a["value"]["dcf"]["perShare"] > a["value"]["price"]
    assert a["ratios"]["piotroski"]["score"] >= 5  # flat margins/ratios in the synthetic data score no "improved" points


def test_same_business_expensive_is_watchlist():
    rows = company(1000, 0.15, 0.18, 1, debt=50, shares=100)
    eps = rows[-1]["net_income"] / 100
    a = fa.analyze_stock(rows, price=eps * 120, s={})
    assert a["valuation"] == "OVERVALUED" and a["verdict"] == "WATCHLIST"
    assert a["value"]["buyBelow"] < eps * 120


def test_weak_indebted_diluting_is_avoid():
    rows = company(1000, 0.01, 0.02, 1, debt=3000, shares=100, ocf_mult=0.3, share_growth=0.08)
    a = fa.analyze_stock(rows, price=5, s={})
    assert a["verdict"] == "AVOID"
    assert any("dilution" in f for f in a["redFlags"])


def test_cagr_and_csv_roundtrip():
    assert fa.cagr(100, 200, 5) == pytest.approx(2 ** 0.2 - 1)
    assert fa.cagr(-1, 100, 3) is None
    rows = company(500, 0.1, 0.1, 1, 100, 50, years=3)
    parsed = fa.parse_financials_csv(to_csv(rows))
    assert [r["year"] for r in parsed] == [2019, 2020, 2021] and parsed[0]["revenue"] == 500
    with pytest.raises(ValueError):
        fa.parse_financials_csv("year,revenue\n2020,1")


def test_financials_skip_irrelevant_checks():
    rows = company(1000, 0.12, 0.2, 1, debt=8000, shares=100)  # bank-like leverage
    a = fa.analyze_stock(rows, price=10, s={}, is_financial=True)
    de = next(c for c in a["checks"] if c["label"].startswith("Low debt"))
    assert de["ok"] is None  # not applicable to banks


def test_invest_api_flow():
    cl = TestClient(app)
    assert cl.get("/api/invest/provider").json()["enabled"] is False
    assert cl.post("/api/invest/stocks/XYZ/fetch").status_code == 503
    rows = company(1000, 0.15, 0.18, 1, debt=50, shares=100)
    prices = "date,close\n" + "\n".join(f"2020-01-{d:02d},{100 + d}" for d in range(1, 29)) + "\n" + \
             "\n".join(f"2021-{m:02d}-15,{130 + m}" for m in range(1, 13))
    r = cl.post("/api/invest/stocks/manual", json={"symbol": "demo.ns", "name": "Demo Ltd", "currency": "INR",
                                                   "price": 40, "financialsCsv": to_csv(rows), "priceCsv": prices})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stock"]["symbol"] == "DEMO.NS" and body["analysis"]["priceHistory"]["cagrPct"] > 0
    assert cl.get("/api/invest/stocks").json()[0]["verdict"] == body["analysis"]["verdict"]
    up = cl.put("/api/invest/stocks/DEMO.NS/price", json={"price": 4000}).json()
    assert up["analysis"]["valuation"] == "OVERVALUED"
    assert cl.put("/api/invest/settings", json={"discountRatePct": 10, "terminalGrowthPct": 12}).status_code == 422
    assert cl.put("/api/invest/settings", json={"discountRatePct": 10}).status_code == 200
    assert "year,revenue" in cl.get("/api/invest/template").text
    assert cl.delete("/api/invest/stocks/DEMO.NS").status_code == 200
