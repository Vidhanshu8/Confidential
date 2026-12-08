"""Fundamental analysis for long-term investing.

Input: several years of annual financials (oldest -> newest), current price, optional price history.
Output: growth / profitability / cash-quality / balance-sheet metrics, Piotroski F-score, Altman Z-score,
intrinsic value (DCF on free cash flow + Graham formula), margin of safety, red flags, and a verdict.

The checklist mirrors how long-term investors screen businesses: first "is this a good business?"
(growth, returns on capital, cash conversion, balance sheet), then "is it a good price?" (valuation vs
intrinsic value with a margin of safety). A great business at a bad price is a watchlist item, not a buy.
"""
from __future__ import annotations

import csv
import io
import math
import statistics
from typing import Optional

FIELDS = [
    "year", "revenue", "operating_income", "net_income", "eps", "interest_expense", "depreciation",
    "operating_cash_flow", "capex", "dividends_paid", "total_assets", "total_liabilities", "current_assets",
    "current_liabilities", "total_debt", "cash", "equity", "retained_earnings", "shares_outstanding",
]
REQUIRED = ["year", "revenue", "net_income", "equity", "shares_outstanding"]

INVEST_DEFAULTS = {
    "discountRatePct": 12.0,    # required annual return
    "terminalGrowthPct": 3.0,
    "marginOfSafetyPct": 25.0,  # buy only this far below intrinsic value
    "riskFreePct": 7.0,         # long government bond yield in your market
    "maxGrowthPct": 15.0,       # cap on growth assumed in valuation
}

TEMPLATE = ",".join(FIELDS) + "\n" + "2021,1000,180,120,12,10,40,150,-60,-30,2000,900,700,400,300,150,1100,600,10\n"


def parse_financials_csv(text: str) -> list[dict]:
    rows = list(csv.DictReader(io.StringIO(text.strip())))
    if not rows:
        raise ValueError("CSV has no rows")
    norm = lambda k: (k or "").strip().lower().replace(" ", "_")
    out = []
    for r in rows:
        r = {norm(k): (v or "").strip() for k, v in r.items()}
        missing = [f for f in REQUIRED if not r.get(f)]
        if missing:
            raise ValueError(f"Row {r.get('year', '?')} is missing: {', '.join(missing)}")
        y = {}
        for f in FIELDS:
            v = r.get(f, "")
            if v == "":
                y[f] = None
                continue
            try:
                y[f] = float(v.replace(",", ""))
            except ValueError:
                raise ValueError(f"Bad number for {f} in year {r.get('year')}: {v!r}")
        y["year"] = int(y["year"])
        out.append(y)
    out.sort(key=lambda x: x["year"])
    if len(out) < 2:
        raise ValueError("Need at least 2 years of data (5-10 recommended)")
    return out


def parse_price_csv(text: str) -> list[dict]:
    from datetime import datetime, timezone

    rows = list(csv.reader(io.StringIO(text.strip())))
    head = [h.strip().lower() for h in rows[0]]
    it = next((i for i, h in enumerate(head) if h in ("date", "time", "timestamp", "datetime")), 0)
    ic = next((i for i, h in enumerate(head) if h in ("close", "adj close", "adj_close", "price", "c")), None)
    if ic is None:
        raise ValueError("Price CSV needs a date and a close column")
    out = []
    for r in rows[1:]:
        try:
            raw = r[it].strip()
            try:
                v = float(raw)
                t = int(v * 1000) if v < 1e11 else int(v)
            except ValueError:
                d = datetime.fromisoformat(raw.replace("/", "-"))
                t = int((d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp() * 1000)
            out.append({"t": t, "c": float(r[ic].replace(",", ""))})
        except (ValueError, IndexError):
            continue
    out.sort(key=lambda x: x["t"])
    return out


# ---------------------------------------------------------------- helpers
def _v(y: dict, k: str) -> Optional[float]:
    return y.get(k)


def cagr(first: Optional[float], last: Optional[float], years: int) -> Optional[float]:
    if first is None or last is None or years <= 0 or first <= 0 or last <= 0:
        return None
    return (last / first) ** (1 / years) - 1


def _div(a, b) -> Optional[float]:
    if a is None or b is None or b == 0:
        return None
    return a / b


def _avg(xs) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def fcf(y: dict) -> Optional[float]:
    ocf, capex = y.get("operating_cash_flow"), y.get("capex")
    if ocf is None:
        return None
    return ocf - abs(capex or 0)


# ---------------------------------------------------------------- scores
def piotroski(prev: dict, cur: dict) -> Optional[dict]:
    """Piotroski F-score (0-9): profitability, leverage/liquidity, operating efficiency."""
    ta0, ta1 = prev.get("total_assets"), cur.get("total_assets")
    if not ta0 or not ta1:
        return None
    roa1, roa0 = _div(cur["net_income"], ta1), _div(prev["net_income"], ta0)
    ocf1 = cur.get("operating_cash_flow")
    tests = {
        "Positive net income": cur["net_income"] > 0,
        "Positive operating cash flow": ocf1 is not None and ocf1 > 0,
        "ROA improved": roa1 is not None and roa0 is not None and roa1 > roa0,
        "Cash flow exceeds net income": ocf1 is not None and ocf1 > cur["net_income"],
        "Leverage fell": _lev(cur) is not None and _lev(prev) is not None and _lev(cur) <= _lev(prev),
        "Current ratio improved": _cr(cur) is not None and _cr(prev) is not None and _cr(cur) > _cr(prev),
        "No new shares issued": cur["shares_outstanding"] <= prev["shares_outstanding"] * 1.005,
        "Margin improved": _div(cur["net_income"], cur["revenue"]) is not None
        and _div(cur["net_income"], cur["revenue"]) > (_div(prev["net_income"], prev["revenue"]) or 0),
        "Asset turnover improved": _div(cur["revenue"], ta1) > _div(prev["revenue"], ta0),
    }
    return {"score": sum(1 for v in tests.values() if v), "tests": tests}


def _lev(y):
    return _div(y.get("total_debt"), y.get("total_assets"))


def _cr(y):
    return _div(y.get("current_assets"), y.get("current_liabilities"))


def altman_z(y: dict, market_cap: Optional[float]) -> Optional[float]:
    """Altman Z-score (public manufacturing form). >3 safe, 1.8-3 grey, <1.8 distress."""
    ta, tl = y.get("total_assets"), y.get("total_liabilities")
    need = [ta, tl, y.get("current_assets"), y.get("current_liabilities"), y.get("retained_earnings"),
            y.get("operating_income"), market_cap]
    if any(v is None for v in need) or not ta or not tl:
        return None
    wc = y["current_assets"] - y["current_liabilities"]
    return (1.2 * wc / ta + 1.4 * y["retained_earnings"] / ta + 3.3 * y["operating_income"] / ta
            + 0.6 * market_cap / tl + 1.0 * y["revenue"] / ta)


def dcf_value(base_fcf: float, growth: float, s: dict, net_cash: float, shares: float) -> Optional[dict]:
    """10-year two-stage DCF on free cash flow: `growth` for 5 years, fading linearly to terminal growth."""
    r, tg = s["discountRatePct"] / 100, s["terminalGrowthPct"] / 100
    if base_fcf <= 0 or shares <= 0 or r <= tg:
        return None
    pv, f = 0.0, base_fcf
    for yr in range(1, 11):
        g = growth if yr <= 5 else growth - (growth - tg) * (yr - 5) / 5
        f *= 1 + g
        pv += f / (1 + r) ** yr
    terminal = f * (1 + tg) / (r - tg)
    pv_term = terminal / (1 + r) ** 10
    equity = pv + pv_term + net_cash
    return {"perShare": equity / shares, "pvCashFlows": pv, "pvTerminal": pv_term,
            "terminalSharePct": 100 * pv_term / (pv + pv_term), "growthUsedPct": growth * 100}


def dcf_grid(base_fcf: float, growth: float, s: dict, net_cash: float, shares: float, price: float) -> Optional[dict]:
    """Sensitivity of the DCF value to the two assumptions that matter most: discount rate and growth."""
    r0, tg = s["discountRatePct"], s["terminalGrowthPct"]
    rates = [x for x in (r0 - 2, r0 - 1, r0, r0 + 1, r0 + 2) if x > tg + 0.5]
    growths = sorted({round(max(-0.05, growth + d), 4) for d in (-0.04, -0.02, 0.0, 0.02, 0.04)})
    rows = []
    for r in rates:
        cells = []
        for g in growths:
            v = dcf_value(base_fcf, g, {**s, "discountRatePct": r}, net_cash, shares)
            ps = v["perShare"] if v else None
            cells.append({"growthPct": g * 100, "value": ps, "upsidePct": (ps / price - 1) * 100 if ps and price else None})
        rows.append({"discountRatePct": r, "cells": cells})
    return {"growthsPct": [g * 100 for g in growths], "rows": rows, "basePct": {"discount": r0, "growth": growth * 100}}


def price_stats(hist: list[dict]) -> Optional[dict]:
    if len(hist) < 30:
        return None
    c = [h["c"] for h in hist]
    t = [h["t"] for h in hist]
    years = (t[-1] - t[0]) / (365.25 * 86400_000)
    peak, mdd = c[0], 0.0
    for x in c:
        peak = max(peak, x)
        mdd = max(mdd, 1 - x / peak)
    rets = [math.log(b / a) for a, b in zip(c, c[1:]) if a > 0 and b > 0]
    per_year = len(c) / years if years > 0 else 252
    vol = statistics.pstdev(rets) * math.sqrt(per_year) if len(rets) > 2 else None
    last_year = [h["c"] for h in hist if h["t"] >= t[-1] - 365 * 86400_000]
    n200 = max(1, min(len(c), int(per_year * 200 / 252)))
    ma200 = sum(c[-n200:]) / n200
    return {
        "from": t[0], "to": t[-1], "years": years,
        "cagrPct": (cagr(c[0], c[-1], years) or 0) * 100 if years >= 1 else None,
        "maxDrawdownPct": mdd * 100,
        "volatilityPct": vol * 100 if vol is not None else None,
        "fromHighPct": (c[-1] / max(last_year) - 1) * 100 if last_year else None,
        "above200d": c[-1] > ma200,
        "ma200": ma200,
        "series": [{"t": h["t"], "c": h["c"]} for h in hist[:: max(1, len(hist) // 600)]],
    }


# ---------------------------------------------------------------- main analysis
def analyze_stock(years: list[dict], price: float, s: dict, is_financial: bool = False,
                  history: Optional[list[dict]] = None) -> dict:
    s = {**INVEST_DEFAULTS, **(s or {})}
    first, last = years[0], years[-1]
    n = last["year"] - first["year"]
    shares = last["shares_outstanding"]
    mcap = price * shares
    eps_series = [y.get("eps") if y.get("eps") is not None else _div(y["net_income"], y["shares_outstanding"]) for y in years]

    per_year = []
    for y in years:
        cap_employed = (y["equity"] or 0) + (y.get("total_debt") or 0)
        per_year.append({
            "year": y["year"],
            "revenue": y["revenue"],
            "netIncome": y["net_income"],
            "eps": _div(y["net_income"], y["shares_outstanding"]) if y.get("eps") is None else y["eps"],
            "fcf": fcf(y),
            "netMarginPct": (_div(y["net_income"], y["revenue"]) or 0) * 100,
            "opMarginPct": (_div(y.get("operating_income"), y["revenue"]) * 100) if y.get("operating_income") is not None else None,
            "roePct": (_div(y["net_income"], y["equity"]) or 0) * 100 if y["equity"] and y["equity"] > 0 else None,
            "rocePct": (_div(y.get("operating_income"), cap_employed) * 100) if y.get("operating_income") is not None and cap_employed > 0 else None,
            "debtToEquity": _div(y.get("total_debt"), y["equity"]) if y["equity"] and y["equity"] > 0 else None,
            "currentRatio": _cr(y),
            "interestCover": _div(y.get("operating_income"), abs(y["interest_expense"])) if y.get("interest_expense") else None,
            "cashConversion": _div(y.get("operating_cash_flow"), y["net_income"]) if y["net_income"] and y["net_income"] > 0 else None,
            "shares": y["shares_outstanding"],
        })
    L = per_year[-1]
    rev_cagr = cagr(first["revenue"], last["revenue"], n)
    eps_cagr = cagr(eps_series[0], eps_series[-1], n)
    ni_cagr = cagr(first["net_income"], last["net_income"], n)
    share_cagr = cagr(first["shares_outstanding"], last["shares_outstanding"], n)
    up_years = sum(1 for a, b in zip(years, years[1:]) if b["revenue"] > a["revenue"])
    fcfs = [p["fcf"] for p in per_year if p["fcf"] is not None]
    avg_roe = _avg(p["roePct"] for p in per_year)
    avg_roce = _avg(p["rocePct"] for p in per_year)
    avg_conv = _avg(p["cashConversion"] for p in per_year)
    avg_margin = _avg(p["netMarginPct"] for p in per_year)

    checks: list[dict] = []

    def check(group, label, ok, weight, detail, available=True):
        checks.append({"group": group, "label": label, "ok": bool(ok) if available else None, "weight": weight, "detail": detail})

    pct = lambda x: f"{x * 100:.1f}%" if x is not None else "n/a"
    check("Growth", "Revenue growing ≥ 8% a year", rev_cagr is not None and rev_cagr >= 0.08, 10, f"revenue CAGR {pct(rev_cagr)} over {n}y", rev_cagr is not None)
    g_e = eps_cagr if eps_cagr is not None else ni_cagr
    check("Growth", "Earnings per share growing ≥ 10% a year", g_e is not None and g_e >= 0.10, 10, f"EPS CAGR {pct(g_e)}", g_e is not None)
    check("Growth", "Revenue rose in most years (consistency)", n and up_years / n >= 0.75, 5, f"{up_years}/{n} years up", n > 0)
    roe_bar = 12 if is_financial else 15  # lenders run on leverage; 12%+ ROE is good for a bank
    check("Profitability", f"Return on equity ≥ {roe_bar}% (average)", avg_roe is not None and avg_roe >= roe_bar, 10, f"avg ROE {avg_roe:.1f}%" if avg_roe is not None else "n/a", avg_roe is not None)
    if is_financial:
        roas = [_div(y["net_income"], y.get("total_assets")) for y in years if y.get("total_assets")]
        avg_roa = _avg(r * 100 for r in roas if r is not None)
        check("Profitability", "Return on assets ≥ 1% (bank quality benchmark)", avg_roa is not None and avg_roa >= 1.0, 10,
              f"avg ROA {avg_roa:.2f}%" if avg_roa is not None else "needs total assets", avg_roa is not None)
    check("Profitability", "Return on capital employed ≥ 15%", avg_roce is not None and avg_roce >= 15, 10,
          f"avg ROCE {avg_roce:.1f}%" if avg_roce is not None else "needs operating income", avg_roce is not None and not is_financial)
    check("Profitability", "Net margin stable or improving", avg_margin is not None and L["netMarginPct"] >= avg_margin * 0.9, 5,
          f"latest {L['netMarginPct']:.1f}% vs avg {avg_margin:.1f}%" if avg_margin is not None else "n/a", avg_margin is not None)
    check("Cash quality", "Profits backed by cash (OCF ≥ 80% of net income)", avg_conv is not None and avg_conv >= 0.8, 10,
          f"avg cash conversion {avg_conv:.2f}×" if avg_conv is not None else "needs operating cash flow", avg_conv is not None and not is_financial)
    check("Cash quality", "Free cash flow positive in most years", fcfs and sum(1 for f in fcfs if f > 0) / len(fcfs) >= 0.75, 5,
          f"{sum(1 for f in fcfs if f > 0)}/{len(fcfs)} years positive" if fcfs else "needs cash flow data", bool(fcfs) and not is_financial)
    de = L["debtToEquity"]
    check("Balance sheet", "Low debt (debt/equity ≤ 0.5)", de is not None and de <= 0.5, 10, f"D/E {de:.2f}" if de is not None else "n/a", de is not None and not is_financial)
    ic = L["interestCover"]
    check("Balance sheet", "Interest comfortably covered (≥ 5×)", ic is None or ic >= 5, 5,
          f"interest cover {ic:.1f}×" if ic is not None else "no interest expense", not is_financial and last.get("operating_income") is not None)
    cr = L["currentRatio"]
    check("Balance sheet", "Short-term liquidity (current ratio ≥ 1.2)", cr is not None and cr >= 1.2, 5, f"current ratio {cr:.2f}" if cr is not None else "n/a", cr is not None and not is_financial)
    check("Shareholders", "No heavy dilution (shares +≤ 2% a year)", share_cagr is not None and share_cagr <= 0.02, 5, f"share count CAGR {pct(share_cagr)}", share_cagr is not None)
    pf = piotroski(years[-2], years[-1])
    check("Scores", "Piotroski F-score ≥ 6 (improving fundamentals)", pf is not None and pf["score"] >= 6, 5, f"F-score {pf['score']}/9" if pf else "needs balance sheet data", pf is not None and not is_financial)
    z = altman_z(last, mcap)
    check("Scores", "Altman Z-score in safe zone (≥ 3)", z is not None and z >= 3, 5, f"Z {z:.2f}" if z is not None else "needs balance sheet data", z is not None and not is_financial)

    avail = sum(c["weight"] for c in checks if c["ok"] is not None)
    quality = round(100 * sum(c["weight"] for c in checks if c["ok"]) / avail) if avail else 0

    # ---- valuation
    eps_now = L["eps"]
    bvps = _div(last["equity"], shares)
    pe = _div(price, eps_now) if eps_now and eps_now > 0 else None
    pb = _div(price, bvps) if bvps and bvps > 0 else None
    fcf_recent = [f for f in fcfs[-3:]]
    base_fcf = sum(fcf_recent) / len(fcf_recent) if fcf_recent else None
    fcf_yield = _div(base_fcf, mcap) if base_fcf is not None else None
    earn_yield = _div(eps_now, price) if eps_now else None
    growth_candidates = [x for x in (rev_cagr, g_e) if x is not None]
    g = max(0.0, min(min(growth_candidates) if growth_candidates else 0.0, s["maxGrowthPct"] / 100))
    peg = _div(pe, g * 100) if pe and g > 0 else None
    net_cash = (last.get("cash") or 0) - (last.get("total_debt") or 0)
    dcf = dcf_value(base_fcf, g, s, net_cash, shares) if base_fcf and not is_financial else None
    grid = dcf_grid(base_fcf, g, s, net_cash, shares, price) if dcf else None
    graham_formula = eps_now * (8.5 + 2 * g * 100) if eps_now and eps_now > 0 else None
    graham_number = math.sqrt(22.5 * eps_now * bvps) if eps_now and bvps and eps_now > 0 and bvps > 0 else None
    justified_pb = None
    if is_financial and bvps and bvps > 0 and avg_roe is not None:
        r_, gt = s["discountRatePct"] / 100, min(g, s["discountRatePct"] / 100 - 0.01, 0.10)
        roe_ = min(avg_roe / 100, 0.30)
        if roe_ > gt and r_ > gt:
            justified_pb = (roe_ - gt) / (r_ - gt) * bvps
    estimates = [x for x in ((dcf or {}).get("perShare"), graham_formula, justified_pb) if x]
    iv = statistics.median(estimates) if estimates else None
    mos = s["marginOfSafetyPct"] / 100
    buy_below = iv * (1 - mos) if iv else None
    upside = (iv / price - 1) * 100 if iv else None
    if iv is None:
        val = "UNKNOWN"
    elif price <= buy_below:
        val = "UNDERVALUED"
    elif price <= iv * 1.1:
        val = "FAIR"
    else:
        val = "OVERVALUED"

    # ---- red flags (any of these overrides a positive verdict)
    flags = []
    if last["equity"] <= 0:
        flags.append("Negative shareholders' equity")
    if z is not None and z < 1.8 and not is_financial:
        flags.append(f"Altman Z {z:.2f} is in the distress zone (bankruptcy risk)")
    if not is_financial and fcfs and sum(1 for f in fcfs[-3:] if f < 0) >= 2 and (last.get("total_debt") or 0) > (first.get("total_debt") or 0):
        flags.append("Burning cash while debt is rising")
    if avg_conv is not None and avg_conv < 0.5 and not is_financial:
        flags.append("Reported profits are not turning into cash (possible earnings quality issue)")
    if share_cagr is not None and share_cagr > 0.05:
        flags.append(f"Share count growing {share_cagr * 100:.1f}% a year (heavy dilution)")
    if last["net_income"] < 0 and years[-2]["net_income"] < 0:
        flags.append("Loss-making for 2+ years")
    if earn_yield is not None and earn_yield * 100 < s["riskFreePct"] * 0.5 and val != "UNDERVALUED":
        flags.append(f"Earnings yield {earn_yield * 100:.1f}% is far below the {s['riskFreePct']:g}% risk-free rate")

    severe = [f for f in flags if not f.startswith("Earnings yield")]
    if severe and quality < 70:
        verdict, action = "AVOID", "Red flags outweigh the positives. Don't invest."
    elif quality >= 70 and val == "UNDERVALUED":
        verdict, action = "INVEST", "High-quality business trading below intrinsic value with a margin of safety."
    elif quality >= 70 and val == "FAIR":
        verdict, action = "ACCUMULATE", f"Good business at a fair price. Build the position gradually; add more below {buy_below:,.2f}." if buy_below else "Good business at a fair price."
    elif quality >= 70:
        verdict, action = "WATCHLIST", f"Good business but expensive. Wait for the price to fall below {buy_below:,.2f}." if buy_below else "Good business; valuation unclear."
    elif quality >= 50:
        verdict, action = "HOLD / WATCH", "Average fundamentals. Only consider at a clear discount, and keep the position small."
    else:
        verdict, action = "AVOID", "Weak fundamentals for a long-term investment."
    if severe and verdict in ("INVEST", "ACCUMULATE"):
        verdict, action = "WATCHLIST", "Strong numbers but with red flags. Investigate them before investing."

    return {
        "verdict": verdict,
        "action": action,
        "qualityScore": quality,
        "valuation": val,
        "checks": checks,
        "redFlags": flags,
        "years": per_year,
        "growth": {"revenueCagrPct": _p(rev_cagr), "epsCagrPct": _p(g_e), "shareCagrPct": _p(share_cagr), "years": n},
        "ratios": {
            "pe": pe, "pb": pb, "peg": peg, "fcfYieldPct": _p(fcf_yield), "earningsYieldPct": _p(earn_yield),
            "marketCap": mcap, "avgRoePct": avg_roe, "avgRocePct": avg_roce, "debtToEquity": de, "currentRatio": cr,
            "interestCover": ic, "piotroski": pf, "altmanZ": z,
        },
        "value": {
            "price": price, "intrinsic": iv, "buyBelow": buy_below, "upsidePct": upside, "dcf": dcf, "dcfGrid": grid,
            "grahamFormula": graham_formula, "grahamNumber": graham_number, "justifiedPb": justified_pb, "growthAssumedPct": g * 100,
            "assumptions": s,
        },
        "priceHistory": price_stats(history) if history else None,
        "isFinancial": is_financial,
    }


def _p(x):
    return x * 100 if x is not None else None
