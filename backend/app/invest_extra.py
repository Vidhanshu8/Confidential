"""Investing extras: peer comparison, quarterly trends, ownership, and the portfolio view.

Data: Yahoo via yfinance (cached). Promoter pledge is not published by Yahoo; enter it from the exchange
shareholding filing (NSE/BSE "Shareholding Pattern") and it will be flagged here.
"""
from __future__ import annotations

import statistics
import time
from datetime import datetime, timezone
from typing import Optional

from . import db
from .providers import MINOR_UNITS, _num, fx_rate

CACHE_S = 12 * 3600
PEER_FIELDS = {  # label, yfinance info key, scale, higher_is_better
    "pe": ("P/E", "trailingPE", 1, False),
    "pb": ("P/B", "priceToBook", 1, False),
    "evEbitda": ("EV/EBITDA", "enterpriseToEbitda", 1, False),
    "roePct": ("ROE %", "returnOnEquity", 100, True),
    "opMarginPct": ("Operating margin %", "operatingMargins", 100, True),
    "netMarginPct": ("Net margin %", "profitMargins", 100, True),
    "revGrowthPct": ("Revenue growth % (yoy)", "revenueGrowth", 100, True),
    "epsGrowthPct": ("Earnings growth % (yoy)", "earningsGrowth", 100, True),
    "debtToEquity": ("Debt / equity", "debtToEquity", 0.01, False),
    "divYieldPct": ("Dividend yield %", "dividendYield", 1, True),
}


def _cached(key: str, fn, max_age: int = CACHE_S):
    hit = db.kv_get(key)
    if hit and time.time() - hit.get("_t", 0) < max_age:
        return hit["v"]
    v = fn()
    db.kv_set(key, {"_t": time.time(), "v": v})
    return v


def _info(sym: str) -> dict:
    import yfinance as yf

    def load():
        info = yf.Ticker(sym).info or {}
        keep = {k: info.get(k) for _, k, _, _ in PEER_FIELDS.values()}
        keep.update({k: info.get(k) for k in ("shortName", "longName", "sector", "industry", "marketCap", "currency",
                                               "heldPercentInsiders", "heldPercentInstitutions", "dividendRate",
                                               "exDividendDate", "dividendDate", "currentPrice", "regularMarketPrice",
                                               "previousClose", "trailingAnnualDividendRate", "payoutRatio",
                                               "fiveYearAvgDividendYield", "floatShares", "sharesOutstanding",
                                               "financialCurrency")})
        return keep

    return _cached(f"yfinfo:{sym}", load)


def _ratios(info: dict) -> dict:
    out = {}
    for key, (_, k, scale, _) in PEER_FIELDS.items():
        v = _num(info.get(k))
        if v is not None and key == "divYieldPct" and v > 1:  # newer yfinance already returns percent
            scale = 1
        elif v is not None and key == "divYieldPct":
            scale = 100
        out[key] = v * scale if v is not None else None
    ev = out.get("evEbitda")
    if ev is not None and not 0 < ev < 150:  # Yahoo mixes currencies for some ADR/dual-listed names
        out["evEbitda"] = None
    return out


def peers(symbol: str, peer_syms: list[str]) -> dict:
    me = _info(symbol)
    rows, errors = [], []
    for p in peer_syms[:12]:
        try:
            i = _info(p)
            rows.append({"symbol": p, "name": i.get("shortName") or i.get("longName") or p, "industry": i.get("industry"),
                         "marketCap": i.get("marketCap"), **_ratios(i)})
        except Exception as e:
            errors.append(f"{p}: {str(e)[:100]}")
    mine = _ratios(me)
    medians, compare = {}, []
    for key, (label, _, _, better_high) in PEER_FIELDS.items():
        xs = [r[key] for r in rows if r.get(key) is not None]
        med = statistics.median(xs) if xs else None
        medians[key] = med
        v = mine.get(key)
        verdict = None
        if v is not None and med is not None and med != 0:
            rel = (v - med) / abs(med)
            good = rel > 0.1 if better_high else rel < -0.1
            bad = rel < -0.1 if better_high else rel > 0.1
            verdict = "better" if good else "worse" if bad else "in line"
        compare.append({"key": key, "label": label, "value": v, "median": med, "verdict": verdict, "peers": len(xs)})
    return {"symbol": symbol, "industry": me.get("industry"), "sector": me.get("sector"), "peers": rows,
            "medians": medians, "compare": compare, "errors": errors}


def quarterly(symbol: str) -> dict:
    def load():
        import yfinance as yf

        q = yf.Ticker(symbol).quarterly_income_stmt
        if q is None or q.empty:
            return {"quarters": []}
        rows = []
        pick = lambda col, *names: next((_num(q.at[n, col]) for n in names if n in q.index and _num(q.at[n, col]) is not None), None)
        for col in sorted(q.columns):
            rows.append({"date": col.strftime("%Y-%m-%d"), "revenue": pick(col, "Total Revenue", "Operating Revenue"),
                         "operatingIncome": pick(col, "Operating Income", "EBIT"),
                         "netIncome": pick(col, "Net Income", "Net Income Common Stockholders"),
                         "eps": pick(col, "Diluted EPS", "Basic EPS")})
        return {"quarters": rows}

    data = _cached(f"yfq:{symbol}", load)
    qs = [dict(x) for x in data["quarters"] if x.get("revenue")]
    for i, x in enumerate(qs):
        x["opMarginPct"] = 100 * x["operatingIncome"] / x["revenue"] if x.get("operatingIncome") is not None else None
        x["netMarginPct"] = 100 * x["netIncome"] / x["revenue"] if x.get("netIncome") is not None else None
        prev = qs[i - 4] if i >= 4 else None
        prevq = qs[i - 1] if i >= 1 else None
        x["revYoYPct"] = (x["revenue"] / prev["revenue"] - 1) * 100 if prev and prev["revenue"] else None
        x["niYoYPct"] = (x["netIncome"] / prev["netIncome"] - 1) * 100 \
            if prev and prev.get("netIncome") and prev["netIncome"] > 0 and x.get("netIncome") is not None else None
        x["revQoQPct"] = (x["revenue"] / prevq["revenue"] - 1) * 100 if prevq and prevq["revenue"] else None
    notes = []
    yoy = [x["revYoYPct"] for x in qs if x.get("revYoYPct") is not None]
    if len(yoy) >= 2:
        notes.append(f"Revenue growth {'accelerating' if yoy[-1] > yoy[-2] else 'slowing'}: "
                     f"{yoy[-2]:+.1f}% → {yoy[-1]:+.1f}% year on year.")
    m = [x["opMarginPct"] for x in qs if x.get("opMarginPct") is not None]
    if len(m) >= 4:
        notes.append(f"Operating margin {m[-1]:.1f}% vs {statistics.mean(m[-4:]):.1f}% average of the last 4 quarters.")
    if len(qs) < 5:
        notes.append("Yahoo returns only the last 4–6 quarters, so year-on-year growth is available for the latest ones only.")
    info = _info(symbol)
    return {"symbol": symbol, "quarters": qs[-12:], "notes": notes,
            "currency": info.get("financialCurrency") or info.get("currency")}


def ownership(symbol: str, manual: Optional[dict]) -> dict:
    i = _info(symbol)
    insiders = _num(i.get("heldPercentInsiders"))
    inst = _num(i.get("heldPercentInstitutions"))
    indian = symbol.upper().endswith((".NS", ".BO"))
    flags = []
    m = manual or {}
    prom = m.get("promoterPct")
    pledge = m.get("pledgePct")
    if pledge is not None and pledge >= 10:
        flags.append(f"{pledge:g}% of promoter shares are pledged. A falling price can trigger forced selling.")
    if prom is not None and m.get("promoterPctPrev") is not None and prom < m["promoterPctPrev"] - 1:
        flags.append(f"Promoter holding fell from {m['promoterPctPrev']:g}% to {prom:g}%.")
    if insiders is not None and not indian and insiders < 0.01:
        flags.append("Insiders own under 1%: management has little skin in the game.")
    return {"insiderPct": insiders * 100 if insiders is not None else None,
            "institutionPct": inst * 100 if inst is not None else None,
            "insiderLabel": "Promoter / insider holding (Yahoo)" if indian else "Insider holding",
            "manual": m, "flags": flags,
            "pledgeNote": "Promoter pledge isn't in Yahoo's data. Enter it from the latest NSE/BSE shareholding pattern."
            if indian else None}


# ---------------------------------------------------------------- portfolio
PORTFOLIO_DEFAULTS = {"baseCurrency": "INR", "maxPositionPct": 15.0, "maxSectorPct": 35.0, "minPositions": 8}


def _price(sym: str) -> tuple[Optional[float], Optional[str]]:
    st = db.get_stock(sym)
    if st and time.time() * 1000 - st["updated_at"] < 3 * 86400_000:
        return st["price"], st.get("currency")
    i = _info(sym)
    raw = i.get("currency") or ""
    cur, scale = MINOR_UNITS.get(raw, (raw, 1.0))
    p = _num(i.get("currentPrice") or i.get("regularMarketPrice") or i.get("previousClose"))
    return (p * scale if p is not None else None), cur or None


def dividends(sym: str) -> dict:
    def load():
        import yfinance as yf

        d = yf.Ticker(sym).dividends
        return [{"t": int(ix.timestamp() * 1000), "amount": float(v)} for ix, v in d.items()] if d is not None else []

    hist = _cached(f"yfdiv:{sym}", load)
    i = _info(sym)
    cutoff = time.time() * 1000 - 400 * 86400_000
    last_year = [h for h in hist if h["t"] >= cutoff]
    months = sorted({datetime.fromtimestamp(h["t"] / 1000, tz=timezone.utc).month for h in last_year})
    ex = i.get("exDividendDate")
    return {"history": hist[-12:], "trailing12m": sum(h["amount"] for h in last_year) or None,
            "rate": _num(i.get("dividendRate")), "exDate": int(ex * 1000) if isinstance(ex, (int, float)) else None,
            "payMonths": months, "payoutRatio": _num(i.get("payoutRatio"))}


def portfolio(settings: dict) -> dict:
    s = {**PORTFOLIO_DEFAULTS, **settings}
    base = s["baseCurrency"]
    rows, errors, fx_cache = [], [], {}
    for h in db.get_holdings():
        sym = h["symbol"]
        try:
            price, cur = _price(sym)
        except Exception as e:
            price, cur = None, h.get("currency")
            errors.append(f"{sym}: {str(e)[:100]}")
        cur = cur or h.get("currency") or base
        if cur not in fx_cache:
            try:
                fx_cache[cur] = fx_rate(cur, base)
            except Exception as e:
                fx_cache[cur] = None
                errors.append(f"FX {cur}->{base}: {str(e)[:80]}")
        fx = fx_cache[cur]
        st = db.get_stock(sym)
        sector = h.get("sector") or (st or {}).get("sector")
        if not sector:
            try:
                sector = _info(sym).get("sector")
            except Exception:
                sector = None
        try:
            div = dividends(sym)
        except Exception:
            div = None
        value = price * h["qty"] if price is not None else None
        rows.append({"symbol": sym, "name": (st or {}).get("name") or sym, "qty": h["qty"], "avgPrice": h["avg_price"],
                     "price": price, "currency": cur, "fx": fx, "sector": sector or "Unknown",
                     "value": value, "valueBase": value * fx if value is not None and fx else None,
                     "cost": h["avg_price"] * h["qty"], "pnlPct": (price / h["avg_price"] - 1) * 100 if price and h["avg_price"] else None,
                     "targetPct": h.get("target_pct"), "verdict": (st or {}).get("verdict"),
                     "valuation": (st or {}).get("valuation"), "upside": (st or {}).get("upside"),
                     "dividend": div,
                     "incomeBase": (div["rate"] or div["trailing12m"] or 0) * h["qty"] * fx if div and fx else None})
    total = sum(r["valueBase"] or 0 for r in rows)
    for r in rows:
        r["weightPct"] = 100 * r["valueBase"] / total if total and r["valueBase"] else None
    sectors: dict[str, float] = {}
    for r in rows:
        sectors[r["sector"]] = sectors.get(r["sector"], 0) + (r["weightPct"] or 0)
    hints = []
    for r in sorted(rows, key=lambda x: -(x["weightPct"] or 0)):
        w = r["weightPct"] or 0
        tgt = r["targetPct"]
        if w > s["maxPositionPct"]:
            trim = total * (w - s["maxPositionPct"]) / 100
            hints.append({"symbol": r["symbol"], "kind": "trim",
                          "text": f"{r['symbol']} is {w:.1f}% of the portfolio (limit {s['maxPositionPct']:g}%). "
                                  f"Trim about {trim:,.0f} {base} or stop adding."})
        elif tgt is not None and abs(w - tgt) >= 2:
            diff = total * (tgt - w) / 100
            hints.append({"symbol": r["symbol"], "kind": "add" if diff > 0 else "trim",
                          "text": f"{r['symbol']} {w:.1f}% vs target {tgt:g}%: {'add' if diff > 0 else 'trim'} about {abs(diff):,.0f} {base}."})
        if r["verdict"] == "AVOID":
            hints.append({"symbol": r["symbol"], "kind": "review",
                          "text": f"{r['symbol']}: the fundamentals check says AVOID. Re-read the red flags and decide whether the thesis still holds."})
        elif r["valuation"] == "OVERVALUED" and w >= s["maxPositionPct"] * 0.7:
            hints.append({"symbol": r["symbol"], "kind": "review",
                          "text": f"{r['symbol']} looks overvalued and is a large position ({w:.1f}%). Consider taking some profit."})
        elif r["verdict"] in ("INVEST", "ACCUMULATE") and w < s["maxPositionPct"] / 2:
            hints.append({"symbol": r["symbol"], "kind": "add",
                          "text": f"{r['symbol']} rates {r['verdict']} and is only {w:.1f}% of the portfolio. Room to add on dips."})
    for sec, w in sorted(sectors.items(), key=lambda kv: -kv[1]):
        if w > s["maxSectorPct"]:
            hints.append({"symbol": None, "kind": "trim",
                          "text": f"{sec} is {w:.1f}% of the portfolio (sector limit {s['maxSectorPct']:g}%). New money should go elsewhere."})
    if 0 < len(rows) < s["minPositions"]:
        hints.append({"symbol": None, "kind": "diversify",
                      "text": f"{len(rows)} holdings: one bad outcome can dominate. Aim for at least {s['minPositions']}."})
    top = sorted((r["weightPct"] or 0 for r in rows), reverse=True)
    hhi = sum((w / 100) ** 2 for w in top)
    now = time.time() * 1000
    calendar = []
    for r in rows:
        d = r["dividend"]
        if not d:
            continue
        if d["exDate"] and d["exDate"] >= now - 7 * 86400_000:
            calendar.append({"symbol": r["symbol"], "t": d["exDate"], "kind": "ex-date",
                             "amount": (d["history"][-1]["amount"] if d["history"] else None)})
        for mth in d["payMonths"]:
            calendar.append({"symbol": r["symbol"], "month": mth, "kind": "usual month"})
    return {
        "settings": s, "holdings": sorted(rows, key=lambda x: -(x["valueBase"] or 0)), "totalBase": total,
        "costBase": sum(r["cost"] * (r["fx"] or 0) for r in rows),
        "sectors": [{"sector": k, "weightPct": v} for k, v in sorted(sectors.items(), key=lambda kv: -kv[1])],
        "concentration": {"top1Pct": top[0] if top else None, "top3Pct": sum(top[:3]) if top else None,
                          "effectivePositions": 1 / hhi if hhi else None},
        "hints": hints, "dividendCalendar": sorted(calendar, key=lambda c: (c.get("t") or 0, c.get("month") or 0)),
        "annualIncomeBase": sum(r["incomeBase"] or 0 for r in rows), "errors": errors,
    }
