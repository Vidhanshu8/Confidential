"""Inter-market context: what the dollar, volatility, yields and gold are doing, plus CFTC COT positioning.

  * Markets (Yahoo daily): DXY, VIX, US 10-year yield, gold, S&P 500, WTI crude: last, 1-day and 5-day
    change, and trend vs the 20-day average.
  * CFTC Commitments of Traders (legacy futures-only report, publicreporting.cftc.gov dataset 6dca-aqww):
    large speculators' net position per market, its weekly change, and the COT index = where today's net
    sits inside its 3-year range (0 = most short, 100 = most long). Extremes mark crowded trades.

Refreshed in the background (markets every 30 min, COT every 12 h; the report is weekly) and cached on
disk, so plans never wait on the network. Disable with TSA_CONTEXT=0.
"""
from __future__ import annotations

import json
import re
import threading
import time
from typing import Optional

from .config import USER_AGENT, cache_dir, env

MARKETS = {
    "DXY": ("DX-Y.NYB", "US Dollar Index"),
    "VIX": ("^VIX", "VIX (S&P volatility)"),
    "US10Y": ("^TNX", "US 10-year yield"),
    "GOLD": ("GC=F", "Gold futures"),
    "SPX": ("^GSPC", "S&P 500"),
    "OIL": ("CL=F", "WTI crude"),
}
COT = {  # asset -> CFTC contract market code
    "USD": "098662", "EUR": "099741", "GBP": "096742", "JPY": "097741", "CHF": "092741", "CAD": "090741",
    "AUD": "232741", "NZD": "112741", "MXN": "095741", "GOLD": "088691", "SILVER": "084691", "OIL": "067651",
    "SPX": "13874A", "NASDAQ": "209742", "DOW": "124603", "BTC": "133741", "ETH": "146021",
}
COT_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"
MARKETS_S, COT_S, RETRY_S = 1800, 12 * 3600, 600
_lock = threading.Lock()
_state: dict = {"markets": None, "marketsT": 0.0, "cot": None, "cotT": 0.0, "error": None, "refreshing": False,
                "lastTry": 0.0, "loaded": False}


def enabled() -> bool:
    return env("TSA_CONTEXT", "1") != "0"


def _file():
    return cache_dir() / "market_context.json"


def _load() -> None:
    if _state["loaded"]:
        return
    _state["loaded"] = True
    f = _file()
    if f.exists():
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            for k in ("markets", "marketsT", "cot", "cotT"):
                _state[k] = d.get(k, _state[k])
        except ValueError:
            pass


def _save() -> None:
    _file().write_text(json.dumps({k: _state[k] for k in ("markets", "marketsT", "cot", "cotT")}), encoding="utf-8")


def market_row(key: str, candles: list[dict]) -> Optional[dict]:
    cl = [c["c"] for c in candles if c.get("c") is not None]
    if len(cl) < 6:
        return None
    sma20 = sum(cl[-20:]) / len(cl[-20:])
    ch1 = (cl[-1] / cl[-2] - 1) * 100 if cl[-2] else None
    ch5 = (cl[-1] / cl[-6] - 1) * 100 if cl[-6] else None
    trend = "up" if cl[-1] > sma20 and (ch5 or 0) > 0 else "down" if cl[-1] < sma20 and (ch5 or 0) < 0 else "flat"
    return {"key": key, "symbol": MARKETS[key][0], "name": MARKETS[key][1], "last": cl[-1], "change1dPct": ch1,
            "change5dPct": ch5, "sma20": sma20, "trend": trend, "t": candles[-1]["t"],
            "spark": [round(x, 6) for x in cl[-30:]]}


def cot_rows(raw: list[dict]) -> dict:
    by: dict[str, list] = {}
    for r in raw:
        try:
            by.setdefault(r["cftc_contract_market_code"], []).append(
                (r["report_date_as_yyyy_mm_dd"][:10], int(r["noncomm_positions_long_all"]),
                 int(r["noncomm_positions_short_all"]), int(r["open_interest_all"]), r.get("market_and_exchange_names", "")))
        except (KeyError, ValueError, TypeError):
            continue
    out = {}
    for asset, code in COT.items():
        rows = sorted(by.get(code, []))[-156:]  # 3 years of weekly reports
        if len(rows) < 2:
            continue
        nets = [lg - sh for _, lg, sh, _, _ in rows]
        lo, hi = min(nets), max(nets)
        d, lg, sh, oi, name = rows[-1]
        out[asset] = {"asset": asset, "market": name.split(" - ")[0].title(), "date": d, "long": lg, "short": sh,
                      "net": nets[-1], "change": nets[-1] - nets[-2], "netPctOI": 100 * nets[-1] / oi if oi else None,
                      "index": 100 * (nets[-1] - lo) / (hi - lo) if hi > lo else 50.0, "weeks": len(rows),
                      "history": [{"date": r[0], "net": n} for r, n in zip(rows[-26:], nets[-26:])]}
    return out


def refresh(force: bool = False) -> None:
    import httpx

    from . import marketdata

    _state["lastTry"] = time.time()
    errs = []
    try:
        now = time.time()
        if force or now - _state["marketsT"] > MARKETS_S:
            rows = {}
            for key, (sym, _) in MARKETS.items():
                try:
                    cs, _m = marketdata.fetch_candles("yahoo", sym, 86400, 90)
                    if (row := market_row(key, cs)):
                        rows[key] = row
                except Exception as e:
                    errs.append(f"{key}: {str(e)[:100]}")
            if rows:
                with _lock:
                    _state.update(markets=rows, marketsT=now)
        if force or now - _state["cotT"] > COT_S:
            codes = ",".join(f"'{c}'" for c in COT.values())
            params = {"$select": "market_and_exchange_names,cftc_contract_market_code,report_date_as_yyyy_mm_dd,"
                                 "noncomm_positions_long_all,noncomm_positions_short_all,open_interest_all",
                      "$where": f"cftc_contract_market_code in({codes}) AND report_date_as_yyyy_mm_dd > "
                                f"'{time.strftime('%Y-%m-%d', time.gmtime(now - 3.1 * 365 * 86400))}'",
                      "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": 5000}
            try:
                r = httpx.get(COT_URL, params=params, headers={"User-Agent": USER_AGENT}, timeout=30)
                r.raise_for_status()
                cot = cot_rows(r.json())
                if cot:
                    with _lock:
                        _state.update(cot=cot, cotT=now)
            except Exception as e:
                errs.append(f"COT: {str(e)[:150]}")
        _save()
    finally:
        _state["error"] = "; ".join(errs) or None
        _state["refreshing"] = False


def snapshot(blocking: bool = False) -> dict:
    _load()
    if enabled():
        stale = time.time() - _state["marketsT"] > MARKETS_S or time.time() - _state["cotT"] > COT_S
        if stale and not _state["refreshing"] and time.time() - _state["lastTry"] > RETRY_S:
            _state["refreshing"] = True
            if blocking:
                refresh()
            else:
                threading.Thread(target=refresh, daemon=True).start()
    return {"markets": list((_state["markets"] or {}).values()), "cot": _state["cot"] or {},
            "marketsT": int(_state["marketsT"] * 1000) or None, "cotT": int(_state["cotT"] * 1000) or None,
            "error": _state["error"], "enabled": enabled(), "refreshing": _state["refreshing"]}


# ---------------------------------------------------------------- per instrument
_ASSET_TOKENS = [
    (r"XAU|GOLD|\bGC\b", "GOLD"), (r"XAG|SILVER", "SILVER"), (r"WTI|USOIL|XTI|CRUDE|\bCL\b|\bOIL\b|UKOIL|BRENT", "OIL"),
    (r"BTC|XBT|BITCOIN", "BTC"), (r"\bETH", "ETH"), (r"US500|SPX|S&P|\bES\b|GSPC", "SPX"),
    (r"NAS|NDX|USTEC|US100|USTECH", "NASDAQ"), (r"US30|DOW|DJI|\bYM\b", "DOW"),
]


def exposure_assets(text: str, currencies: list[str]) -> list[tuple[str, int]]:
    """(asset, sign): sign +1 if a LONG trade is long that asset, -1 if a LONG trade is short it."""
    up = text.upper()
    for pat, asset in _ASSET_TOKENS:
        if re.search(pat, up):
            return [(asset, 1)]
    pair = next((t for t in re.split(r"[^A-Z]+", up) if len(t) in (6, 7) and t[:3] in COT and t[3:6] in COT), None)
    if pair:
        return [(pair[:3], 1), (pair[3:6], -1)]
    return [(c, 1) for c in currencies[:1] if c in COT and c != "USD"]


def for_instrument(text: str, currencies: list[str], direction: Optional[str]) -> dict:
    snap = snapshot()
    assets = exposure_assets(text, currencies)
    cot = snap["cot"]
    rows, warnings = [], []
    d = 1 if direction == "LONG" else -1 if direction == "SHORT" else 0
    for asset, sign in assets:
        c = cot.get(asset)
        if not c:
            continue
        rows.append({**c, "sign": sign})
        side = sign * d  # +1: the trade is long this asset
        if side > 0 and c["index"] >= 90:
            warnings.append(f"COT: speculators are near a 3-year extreme long in {c['market']} (index {c['index']:.0f}). "
                            "You'd be buying from a crowded side; trail stops tightly.")
        elif side < 0 and c["index"] <= 10:
            warnings.append(f"COT: speculators are near a 3-year extreme short in {c['market']} (index {c['index']:.0f}). "
                            "Selling into crowded shorts risks a squeeze.")
    mk = {m["key"]: m for m in snap["markets"]}
    usd_sign = next((s for a, s in assets if a == "USD"), None)
    dxy = mk.get("DXY")
    if dxy and usd_sign is not None and d and dxy["trend"] != "flat":
        usd_long = usd_sign * d > 0
        if (dxy["trend"] == "up") != usd_long:
            warnings.append(f"Dollar index is trending {dxy['trend']} ({dxy['change5dPct']:+.2f}% in 5 days), "
                            f"against this trade's {'long' if usd_long else 'short'}-USD exposure.")
    vix = mk.get("VIX")
    risky = any(a in ("SPX", "NASDAQ", "DOW", "BTC", "ETH") for a, _ in assets) or not assets
    if vix and vix["last"] >= 25 and d > 0 and risky:
        warnings.append(f"VIX {vix['last']:.1f}: markets are stressed (risk-off). Long risk assets need smaller size.")
    regime = None
    if vix:
        regime = "stressed" if vix["last"] >= 25 else "calm" if vix["last"] < 15 else "normal"
    return {"assets": [a for a, _ in assets], "cot": rows, "markets": snap["markets"], "warnings": warnings,
            "riskRegime": regime, "marketsT": snap["marketsT"], "cotT": snap["cotT"], "error": snap["error"]}
