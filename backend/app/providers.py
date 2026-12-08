"""Fundamentals sources for the investing side.

All sources fill the same structure: {name, currency, sector, isFinancial, price, years[], history[], source, note}.

- yfinance  (free, no key; unofficial Yahoo data). Usually 4 annual statements + 10y prices. Any exchange
            (Indian stocks: INFY.NS / INFY.BO). Enabled with TSA_FUNDAMENTALS_PROVIDER=yfinance.
- sec       (free, no key; SEC EDGAR XBRL "company facts"). US-listed filers, 10-15 years of audited
            annual figures. Price and price history still come from yfinance.
- screener  Screener.in "Export to Excel" file (upload). Indian stocks, 10 years, values in Rs crore.
"""
from __future__ import annotations

import io
import json
import math
import time
from datetime import date, datetime
from typing import Any, Optional

from .config import USER_AGENT, cache_dir, env
from .fundamentals import FIELDS

MONEY_FIELDS = [f for f in FIELDS if f not in ("year", "shares_outstanding")]
# Yahoo quotes a few markets in minor units (pence, cents, agorot).
MINOR_UNITS = {"GBp": ("GBP", 0.01), "GBX": ("GBP", 0.01), "ZAc": ("ZAR", 0.01), "ILA": ("ILS", 0.01)}


def _provider() -> str:
    return env("TSA_FUNDAMENTALS_PROVIDER").lower()


def _has_yf() -> bool:
    try:
        import yfinance  # noqa: F401
        return True
    except ImportError:
        return False


def provider_status() -> dict:
    yf_on = _provider() == "yfinance" and _has_yf()
    sources = [
        {"id": "yfinance", "name": "Yahoo Finance", "enabled": yf_on,
         "note": "Any exchange (INFY.NS, RELIANCE.BO, AAPL). About 4 years of statements, 10 years of prices."},
        {"id": "sec", "name": "SEC EDGAR", "enabled": yf_on,
         "note": "US filers only. 10-15 years of audited annual data; price from Yahoo."},
        {"id": "screener", "name": "Screener.in Excel", "enabled": True,
         "note": "Upload the file from Screener.in > company page > Export to Excel. Indian stocks, 10 years."},
    ]
    if yf_on:
        note = "Fetch by symbol: US tickers use SEC EDGAR (10+ years) with Yahoo prices; others use Yahoo Finance."
    elif _provider() == "yfinance":
        note = "TSA_FUNDAMENTALS_PROVIDER=yfinance is set but the package is not installed (pip install yfinance)."
    else:
        note = "Symbol fetch is off. Upload a Screener.in Excel or CSV, or set TSA_FUNDAMENTALS_PROVIDER=yfinance in backend/.env."
    return {"enabled": yf_on, "name": "yfinance" if yf_on else None, "note": note, "sources": sources}


def _num(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(str(v).replace(",", "")) if isinstance(v, str) else float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


# ---------------------------------------------------------------- yfinance
_YF_MAP = {
    "revenue": ["Total Revenue", "Operating Revenue"],
    "operating_income": ["Operating Income", "EBIT"],
    "net_income": ["Net Income", "Net Income Common Stockholders"],
    "eps": ["Diluted EPS", "Basic EPS"],
    "interest_expense": ["Interest Expense"],
    "depreciation": ["Depreciation And Amortization", "Reconciled Depreciation"],
    "operating_cash_flow": ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"],
    "capex": ["Capital Expenditure"],
    "dividends_paid": ["Cash Dividends Paid", "Common Stock Dividend Paid"],
    "total_assets": ["Total Assets"],
    "total_liabilities": ["Total Liabilities Net Minority Interest"],
    "current_assets": ["Current Assets"],
    "current_liabilities": ["Current Liabilities"],
    "total_debt": ["Total Debt"],
    "cash": ["Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"],
    "equity": ["Stockholders Equity", "Common Stock Equity"],
    "retained_earnings": ["Retained Earnings"],
    "shares_outstanding": ["Ordinary Shares Number", "Share Issued"],
}


def fx_rate(src: str, dst: str) -> float:
    """Latest src->dst rate from Yahoo (e.g. USD->INR)."""
    if src == dst:
        return 1.0
    import yfinance as yf

    h = yf.Ticker(f"{src}{dst}=X").history(period="10d", interval="1d")
    if h is None or h.empty:
        raise RuntimeError(f"No FX rate {src}->{dst} available to convert the statements")
    return float(h["Close"].dropna().iloc[-1])


def _yf_quote(symbol: str) -> dict:
    """Price, 10y daily closes and company info from Yahoo, in major currency units."""
    import yfinance as yf

    t = yf.Ticker(symbol)
    info = t.info or {}
    raw_cur = info.get("currency") or ""
    cur, scale = MINOR_UNITS.get(raw_cur, (raw_cur, 1.0))
    price = _num(info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose"))
    hist = t.history(period="10y", interval="1d", auto_adjust=True)
    history = [{"t": int(ix.timestamp() * 1000), "c": float(row["Close"]) * scale}
               for ix, row in hist.iterrows() if _num(row["Close"]) is not None]
    if price is not None:
        price *= scale
    elif history:
        price = history[-1]["c"]
    fin = info.get("financialCurrency") or cur
    fin = MINOR_UNITS.get(fin, (fin, 1.0))[0]
    return {"ticker": t, "info": info, "currency": cur, "financialCurrency": fin, "price": price, "history": history}


def _yf_meta(q: dict, symbol: str) -> dict:
    info = q["info"]
    sector = info.get("sector")
    return {"name": info.get("longName") or info.get("shortName") or symbol, "currency": q["currency"],
            "sector": sector, "isFinancial": (sector or "").lower().startswith("financial"),
            "price": q["price"], "history": q["history"]}


def convert_years(years: list[dict], rate: float) -> list[dict]:
    if rate == 1.0:
        return years
    return [{k: (v * rate if k in MONEY_FIELDS and v is not None else v) for k, v in y.items()} for y in years]


def fetch_yfinance(symbol: str) -> dict:
    q = _yf_quote(symbol)
    t = q["ticker"]
    frames = [t.income_stmt, t.balance_sheet, t.cashflow]
    cols = sorted({c for f in frames if f is not None and not f.empty for c in f.columns})
    years = []
    for col in cols:
        y: dict[str, Optional[float]] = {"year": col.year}
        for field, names in _YF_MAP.items():
            y[field] = None
            for f in frames:
                if f is None or f.empty or col not in f.columns:
                    continue
                for nm in names:
                    if nm in f.index and (v := _num(f.at[nm, col])) is not None:
                        y[field] = v
                        break
                if y[field] is not None:
                    break
        if all(y.get(k) is not None for k in ("revenue", "net_income", "equity", "shares_outstanding")):
            years.append(y)
    years.sort(key=lambda x: x["year"])
    if not years or not q["price"]:
        raise RuntimeError(f"Not enough data for {symbol} from Yahoo (check the symbol, e.g. INFY.NS)")
    note = None
    if q["financialCurrency"] and q["currency"] and q["financialCurrency"] != q["currency"]:
        rate = fx_rate(q["financialCurrency"], q["currency"])
        years = convert_years(years, rate)
        note = (f"Statements are reported in {q['financialCurrency']}; converted to {q['currency']} "
                f"at today's rate {rate:,.4f}.")
    return {**_yf_meta(q, symbol), "years": years, "source": "yfinance", "note": note}


# ---------------------------------------------------------------- SEC EDGAR
_SEC_DUR = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax"],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "interest_expense": ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt"],
    "depreciation": ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
                     "DepreciationAmortizationAndAccretionNet", "Depreciation"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "dividends_paid": ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock"],
}
_SEC_INST = {
    "total_assets": ["Assets"],
    "total_liabilities": ["Liabilities"],
    "current_assets": ["AssetsCurrent"],
    "current_liabilities": ["LiabilitiesCurrent"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
    "equity": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "retained_earnings": ["RetainedEarningsAccumulatedDeficit"],
}
_SEC_DEBT = ["LongTermDebtNoncurrent", "LongTermDebtCurrent", "ShortTermBorrowings", "CommercialPaper"]
_SPLIT_RATIOS = [1.5, 2, 3, 4, 5, 6, 7, 8, 10, 15, 20, 25, 50]
_ANNUAL_FORMS = ("10-K", "10-K/A", "10-KT")


def _sec_get(url: str, cache_name: str, max_age_s: int) -> Any:
    import httpx

    p = cache_dir() / cache_name
    if p.exists() and time.time() - p.stat().st_mtime < max_age_s:
        return json.loads(p.read_text(encoding="utf-8"))
    r = httpx.get(url, headers={"User-Agent": env("SEC_USER_AGENT", USER_AGENT)}, timeout=60, follow_redirects=True)
    if r.status_code == 404:
        raise RuntimeError("Not found on SEC EDGAR")
    r.raise_for_status()
    p.write_text(r.text, encoding="utf-8")
    return r.json()


def sec_cik(symbol: str) -> Optional[tuple[int, str]]:
    data = _sec_get("https://www.sec.gov/files/company_tickers.json", "sec_tickers.json", 86400)
    s = symbol.upper().replace("-", ".")
    for row in data.values():
        if row["ticker"].upper().replace("-", ".") == s:
            return int(row["cik_str"]), row["title"]
    return None


def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def _annual(facts: dict, tag: str, unit: str, duration: bool) -> dict[str, tuple[float, str]]:
    """{period end date: (value, filed date)} from annual reports; the latest filing wins (restated figures)."""
    node = facts.get(tag, {}).get("units", {}).get(unit, [])
    out: dict[str, tuple[float, str]] = {}
    for e in node:
        if e.get("form") not in _ANNUAL_FORMS:
            continue
        if duration:
            if not e.get("start") or not 340 <= _days(e["start"], e["end"]) <= 380:
                continue
        elif e.get("start"):
            continue
        prev = out.get(e["end"])
        if prev is None or e.get("filed", "") > prev[1]:
            out[e["end"]] = (float(e["val"]), e.get("filed", ""))
    return out


def _near(end: str, series: dict[str, tuple[float, str]]) -> Optional[float]:
    """Value at the same fiscal year end (filers sometimes date balances a few days apart)."""
    if end in series:
        return series[end][0]
    for k, (v, _) in series.items():
        if abs(_days(k, end)) <= 10:
            return v
    return None


def adjust_splits(years: list[dict]) -> list[str]:
    """Restate earlier years for stock splits / bonus issues that old filings report unadjusted."""
    notes = []
    for i in range(len(years) - 1, 0, -1):
        a, b = years[i - 1].get("shares_outstanding"), years[i].get("shares_outstanding")
        if not a or not b:
            continue
        r = b / a
        hit = next((x for x in _SPLIT_RATIOS if abs(r - x) / x < 0.06 or abs(1 / r - x) / x < 0.06), None)
        if not hit:
            continue
        f = hit if r > 1 else 1 / hit
        for y in years[:i]:
            if y.get("shares_outstanding"):
                y["shares_outstanding"] *= f
            if y.get("eps"):
                y["eps"] /= f
        notes.append(f"Share count changes ~{hit:g}:1 between {years[i - 1]['year']} and {years[i]['year']} figures "
                     f"({'split/bonus' if f > 1 else 'reverse split'} not restated in older filings); earlier years adjusted.")
    return notes


def sec_years(symbol: str) -> tuple[list[dict], str]:
    hit = sec_cik(symbol)
    if not hit:
        raise RuntimeError(f"{symbol} is not an SEC filer")
    cik, title = hit
    data = _sec_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json", f"sec_{cik}.json", 86400)
    gaap = data.get("facts", {}).get("us-gaap", {})
    if not gaap:
        raise RuntimeError(f"{symbol}: no US-GAAP data (foreign filers report in IFRS; use Yahoo)")

    def first(tags, unit, dur):
        best: dict[str, tuple[float, str]] = {}
        for t in tags:  # earlier tags take priority; later ones fill missing years
            for k, v in _annual(gaap, t, unit, dur).items():
                if not any(abs(_days(k, e)) <= 10 for e in best):
                    best[k] = v
        return best

    ni = first(_SEC_DUR["net_income"], "USD", True)
    if not ni:
        raise RuntimeError(f"{symbol}: no annual net income in SEC data")
    dur = {f: first(tags, "USD", True) for f, tags in _SEC_DUR.items()}
    inst = {f: first(tags, "USD", False) for f, tags in _SEC_INST.items()}
    debt = {t: _annual(gaap, t, "USD", False) for t in _SEC_DEBT + ["LongTermDebt"]}
    shares_i = first(["CommonStockSharesOutstanding"], "shares", False)
    shares_w = first(["WeightedAverageNumberOfDilutedSharesOutstanding",
                      "WeightedAverageNumberOfSharesOutstandingBasic"], "shares", True)
    eps = first(["EarningsPerShareDiluted", "EarningsPerShareBasic"], "USD/shares", True)

    years = []
    for end in sorted(ni):
        y: dict[str, Any] = {"year": int(end[:4])}
        for f in dur:
            y[f] = _near(end, dur[f])
        for f in inst:
            y[f] = _near(end, inst[f])
        parts = [_near(end, debt[t]) for t in _SEC_DEBT]
        tot = sum(p for p in parts if p is not None) if any(p is not None for p in parts) else _near(end, debt["LongTermDebt"])
        y["total_debt"] = tot if tot is not None else 0.0
        y["shares_outstanding"] = _near(end, shares_w) or _near(end, shares_i)
        y["eps"] = _near(end, eps)
        if y["capex"] is not None:
            y["capex"] = -abs(y["capex"])
        if y["dividends_paid"] is not None:
            y["dividends_paid"] = -abs(y["dividends_paid"])
        if y["total_liabilities"] is None and y["total_assets"] is not None and y["equity"] is not None:
            y["total_liabilities"] = y["total_assets"] - y["equity"]
        if all(y.get(k) is not None for k in ("revenue", "net_income", "equity", "shares_outstanding")):
            years.append(y)
    years = list({y["year"]: y for y in years}.values())[-15:]  # one row per year, latest 15
    return years, title


def fetch_sec(symbol: str) -> dict:
    years, title = sec_years(symbol)
    if len(years) < 2:
        raise RuntimeError(f"{symbol}: fewer than 2 complete years in SEC data")
    notes = adjust_splits(years)
    q = _yf_quote(symbol.replace(".", "-"))
    if not q["price"]:
        raise RuntimeError(f"No price for {symbol} from Yahoo")
    meta = _yf_meta(q, symbol)
    if q["currency"] and q["currency"] != "USD":
        rate = fx_rate("USD", q["currency"])
        years = convert_years(years, rate)
        notes.append(f"Converted USD statements to {q['currency']} at {rate:,.4f}.")
    meta["name"] = meta["name"] or title
    notes.insert(0, f"{len(years)} fiscal years from SEC 10-K filings.")
    return {**meta, "years": years, "source": "sec", "note": " ".join(notes)}


def fetch(symbol: str, source: str = "auto") -> dict:
    st = provider_status()
    if not st["enabled"]:
        raise RuntimeError(st["note"])
    if source == "yfinance":
        return fetch_yfinance(symbol)
    if source == "sec":
        return fetch_sec(symbol)
    # auto: US tickers (no exchange suffix) get SEC's longer audited history; fall back to Yahoo
    if "." not in symbol or symbol.upper().endswith((".A", ".B")):
        try:
            if sec_cik(symbol):
                return fetch_sec(symbol)
        except Exception:
            pass
    return fetch_yfinance(symbol)


# ---------------------------------------------------------------- Screener.in Excel export
def _year_of(v: Any) -> Optional[int]:
    if isinstance(v, (datetime, date)):
        return v.year
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 1990 <= v <= 2100:
        return int(v)
    if isinstance(v, str):
        for fmt in ("%b-%y", "%b %Y", "%Y-%m-%d", "%d-%m-%Y", "%Y"):
            try:
                return datetime.strptime(v.strip(), fmt).year
            except ValueError:
                pass
    return None


_HEADINGS = [("PROFIT & LOSS", "pl"), ("PROFIT AND LOSS", "pl"), ("QUARTERS", "quarters"),
             ("BALANCE SHEET", "bs"), ("CASH FLOW", "cf"), ("DERIVED", "derived"), ("META", "meta")]


def parse_screener_xlsx(content: bytes) -> dict:
    """Parse Screener.in 'Export to Excel'. Uses its 'Data Sheet' (amounts in Rs crore)."""
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as e:
        raise ValueError(f"Not a readable Excel file ({e.__class__.__name__})")
    ws = next((wb[n] for n in wb.sheetnames if n.strip().lower() == "data sheet"), None)
    if ws is None:
        raise ValueError("No 'Data Sheet' tab. Use Screener.in > company page > Export to Excel.")
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    meta: dict[str, Any] = {}
    sections: dict[str, dict[str, list]] = {}
    sec = "meta"
    order = ["pl", "quarters", "bs", "cf"]
    seen = 0
    for r in rows:
        if not r or r[0] is None or str(r[0]).strip() == "":
            continue
        label = str(r[0]).strip()
        up = label.upper().rstrip(":").strip()
        head = next((code for h, code in _HEADINGS if up.startswith(h)), None)
        if head and not any(_num(v) is not None for v in r[1:]):
            sec = head
            continue
        if up == "COMPANY NAME":
            meta[up] = r[1] if len(r) > 1 else None
            continue
        if up == "REPORT DATE":
            if sec == "meta":  # headings missing: fall back to the standard order
                sec = order[min(seen, len(order) - 1)]
            seen += 1
            sections.setdefault(sec, {})["__dates__"] = [_year_of(v) for v in r[1:]]
            continue
        if up == "PRICE":
            sections.setdefault("price", {})["PRICE"] = list(r[1:])
            continue
        if sec == "meta":
            meta[up] = r[1] if len(r) > 1 else None
            continue
        sections.setdefault(sec, {})[up] = list(r[1:])

    pl, bs, cf = sections.get("pl", {}), sections.get("bs", {}), sections.get("cf", {})
    der = sections.get("derived", {})
    if "__dates__" not in pl or ("SALES" not in pl and "REVENUE" not in pl):
        raise ValueError("Could not find the Profit & Loss table in the Data Sheet.")

    def get(table: dict, *names: str):
        for n in names:
            for k, v in table.items():
                if k == n or k.startswith(n):
                    return v
        return None

    def at(series, i):
        return _num(series[i]) if series is not None and 0 <= i < len(series) else None

    sales = get(pl, "SALES", "REVENUE")
    net = get(pl, "NET PROFIT")
    pbt = get(pl, "PROFIT BEFORE TAX")
    intr = get(pl, "INTEREST")
    dep = get(pl, "DEPRECIATION")
    div = get(pl, "DIVIDEND AMOUNT")
    cap, res = get(bs, "EQUITY SHARE CAPITAL"), get(bs, "RESERVES")
    borrow, oth_l = get(bs, "BORROWINGS"), get(bs, "OTHER LIABILITIES")
    total = get(bs, "TOTAL")
    net_block, cwip = get(bs, "NET BLOCK"), get(bs, "CAPITAL WORK IN PROGRESS")
    oth_a, cash = get(bs, "OTHER ASSETS"), get(bs, "CASH & BANK", "CASH")
    nshares = get(bs, "NO. OF EQUITY SHARES")
    adj_sh = get(der, "ADJUSTED EQUITY SHARES IN CR")
    cfo = get(cf, "CASH FROM OPERATING ACTIVITY")
    price_row = sections.get("price", {}).get("PRICE")

    bs_dates, cf_dates = bs.get("__dates__") or [], cf.get("__dates__") or []
    years: list[dict] = []
    prev_fixed = None
    for i, yr in enumerate(pl["__dates__"]):
        if yr is None or at(sales, i) is None:
            continue
        bi = bs_dates.index(yr) if yr in bs_dates else i
        ci = cf_dates.index(yr) if yr in cf_dates else i
        eq = None
        if at(cap, bi) is not None or at(res, bi) is not None:
            eq = (at(cap, bi) or 0) + (at(res, bi) or 0)
        sh = at(adj_sh, i)                       # already in crore
        if sh is None and at(nshares, bi):
            sh = at(nshares, bi) / 1e7           # count -> crore, matching Rs crore amounts
        fixed = (at(net_block, bi) or 0) + (at(cwip, bi) or 0)
        d = at(dep, i)
        capex = -(fixed - prev_fixed + (d or 0)) if prev_fixed is not None else None
        prev_fixed = fixed
        tot = at(total, bi)
        y = {
            "year": yr, "revenue": at(sales, i), "net_income": at(net, i),
            "operating_income": (at(pbt, i) or 0) + (at(intr, i) or 0) if at(pbt, i) is not None else None,
            "interest_expense": at(intr, i), "depreciation": d,
            "operating_cash_flow": at(cfo, ci), "capex": capex if capex is not None and capex <= 0 else None,
            "dividends_paid": -abs(at(div, i)) if at(div, i) is not None else None,
            "total_assets": tot, "total_liabilities": tot - eq if tot is not None and eq is not None else None,
            "current_assets": at(oth_a, bi), "current_liabilities": at(oth_l, bi),
            "total_debt": at(borrow, bi) or 0.0, "cash": at(cash, bi), "equity": eq,
            "retained_earnings": at(res, bi), "shares_outstanding": sh,
        }
        y["eps"] = y["net_income"] / sh if sh and y["net_income"] is not None else None
        if all(y.get(k) is not None for k in ("revenue", "net_income", "equity", "shares_outstanding")):
            years.append(y)
    if len(years) < 2:
        raise ValueError("Found fewer than 2 complete years (need sales, net profit, equity and shares).")
    price = _num(meta.get("CURRENT PRICE"))
    if price is None and price_row:
        price = next((_num(v) for v in reversed(price_row) if _num(v)), None)
    history = []
    if price_row:
        for yr, p in zip(pl["__dates__"], price_row):
            if yr and _num(p):
                history.append({"t": int(datetime(yr, 3, 31).timestamp() * 1000), "c": _num(p)})
    return {"name": meta.get("COMPANY NAME"), "currency": "INR", "price": price, "years": years,
            "history": history or None, "source": "screener",
            "note": "Screener amounts are in Rs crore (shares converted to crore). Capex is estimated from the change "
                    "in net block + CWIP + depreciation; current assets/liabilities from 'other' assets/liabilities."}
