"""Multi-symbol scanner: fetch candles for a watchlist and rank the plan engine's TAKE / CONSIDER setups.

Read-only: it fetches public candles and runs the same plan engine as the dashboard. Nothing is stored
unless you open a result as an instrument.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from . import econcal, marketdata
from .guard import default_fee, opts_for
from .plan import build_plan

DEFAULT_WATCHLISTS = [
    {"id": "fx-majors", "name": "Forex majors & gold (Yahoo, 1h)", "source": "yahoo", "sec": 3600, "days": 120,
     "symbols": ["EURUSD=X", "GBPUSD=X", "USDJPY=X", "AUDUSD=X", "USDCAD=X", "USDCHF=X", "NZDUSD=X", "EURJPY=X",
                 "GBPJPY=X", "EURGBP=X", "AUDJPY=X", "EURAUD=X", "GC=F", "SI=F"]},
    {"id": "crypto", "name": "Crypto majors (Binance, 1h)", "source": "binance", "sec": 3600, "days": 120,
     "symbols": ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT",
                 "DOTUSDT", "LTCUSDT", "TRXUSDT", "TONUSDT", "NEARUSDT", "APTUSDT", "SUIUSDT"]},
    {"id": "indices", "name": "Indices & commodities (Yahoo, 1h)", "source": "yahoo", "sec": 3600, "days": 120,
     "symbols": ["^GSPC", "^NDX", "^DJI", "^GDAXI", "^FTSE", "^N225", "^NSEI", "^NSEBANK", "CL=F", "NG=F"]},
    {"id": "nifty", "name": "NIFTY large caps (Yahoo, 1h)", "source": "yahoo", "sec": 3600, "days": 120,
     "symbols": ["RELIANCE.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS", "TCS.NS", "SBIN.NS", "BHARTIARTL.NS",
                 "ITC.NS", "LT.NS", "KOTAKBANK.NS", "AXISBANK.NS", "HINDUNILVR.NS", "BAJFINANCE.NS", "MARUTI.NS",
                 "SUNPHARMA.NS", "TATAMOTORS.NS", "M&M.NS", "TITAN.NS", "NTPC.NS", "ULTRACEMCO.NS"]},
]
MAX_SYMBOLS = 60
WORKERS = 4


def scan_one(source: str, symbol: str, sec: int, days: int, s, min_rr: float, weights: dict | None,
             before_min: int, after_min: int, fee_pct: float | None = None, rules: dict | None = None) -> dict:
    t0 = time.time()
    try:
        candles, meta = marketdata.fetch_candles(source, symbol, sec, days)
    except Exception as e:
        return {"symbol": symbol, "error": str(e)[:200]}
    if len(candles) < 60:
        return {"symbol": symbol, "error": f"only {len(candles)} candles"}
    spec = {"feed": {"source": source, "symbol": symbol}, "assetClass": meta.get("assetClass")}
    gopts = opts_for(f"{symbol} {meta.get('name') or ''}", spec, rules or {})
    if fee_pct is None:  # no cost set on the watchlist: typical cost for this market, else the account's
        fee_pct = default_fee(f"{symbol} {meta.get('name') or ''}", spec, float((rules or {}).get("feePct", 0.05)))
    p = build_plan(candles, sec, s, min_rr, weights=weights, fee_pct=fee_pct, guard=gopts)
    news = econcal.news_context(f"{symbol} {meta.get('name') or ''}", None, before_min, after_min)
    return {
        "symbol": symbol, "name": meta.get("name") or symbol, "source": source, "sec": sec,
        "verdict": p["verdict"], "direction": p["direction"], "score": p["score"], "headline": p["headline"],
        "entry": p["entry"], "limitEntry": p["limitEntry"], "stop": p["stop"], "target": p["target"], "rr": p["rr"],
        "costR": (p["costs"] or {}).get("costR"),
        "killZone": p["killZone"], "regime": (p["regime"] or {}).get("state"), "blockers": p["blockers"],
        "warnings": p["warnings"][:3], "price": candles[-1]["c"], "t": candles[-1]["t"],
        "newsBlackout": [f"{e['currency']} {e['title']}" for e in news["blackout"][:2]],
        "htf": next((m["bias"] for m in reversed(p["mtf"]) if m.get("enough")), None),
        "guards": {k: (p["guards"] or {}).get(k) for k in ("kind", "spike", "wick", "liquidity", "circuit")},
        "stopAvoided": (p["stopPlan"] or {}).get("avoided") or [],
        "ms": int((time.time() - t0) * 1000),
    }


def run(wl: dict, s, min_rr: float, weights: dict | None, before_min: int, after_min: int,
        progress: Callable[[int, int, str], None], fee_pct: float | None = None, rules: dict | None = None) -> dict:
    syms = [x.strip() for x in wl["symbols"] if x.strip()][:MAX_SYMBOLS]
    results, done = [], 0
    progress(0, len(syms), "fetching")
    with ThreadPoolExecutor(WORKERS) as ex:
        futs = [ex.submit(scan_one, wl["source"], sym, int(wl["sec"]), int(wl.get("days") or 120), s, min_rr, weights,
                          before_min, after_min,
                          wl["feePct"] if wl.get("feePct") is not None else None, rules) for sym in syms]
        for f in futs:
            results.append(f.result())
            done += 1
            progress(done, len(syms), results[-1]["symbol"])
    rank = {"TAKE": 0, "CONSIDER": 1}
    ok = [r for r in results if not r.get("error")]
    setups = sorted((r for r in ok if r["verdict"] in rank), key=lambda r: (rank[r["verdict"]], -r["score"]))
    others = sorted((r for r in ok if r["verdict"] not in rank), key=lambda r: -r["score"])
    return {"watchlist": {k: wl[k] for k in ("id", "name", "source", "sec")}, "setups": setups, "others": others,
            "errors": [r for r in results if r.get("error")], "scanned": len(syms), "t": int(time.time() * 1000)}
