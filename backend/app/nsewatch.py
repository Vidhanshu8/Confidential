"""NSE stock watch: the NIFTY 50 and NIFTY BANK stocks are kept as live instruments while the backend runs, so each
gets the full top-down analysis on its own 1m candles (Upstox), the stability lock, the live forward test, and a
Telegram alert the moment a setup is confirmed (with the stock-option contract to trade).

The lists come from NSE's published index constituent files once a day (FALLBACK below if NSE can't be reached). Each stock is polled every
POLL_S during market hours only (09:15-15:30 IST, weekdays), one request per poll, to stay well inside Upstox's free
rate limits. Stocks that leave the index stop updating; their history stays. Turn the whole watch off on Account &
Risk ("Scan NIFTY 50 + BANKNIFTY stocks") or with TSA_NSE_WATCH=0.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from . import db, marketdata

IST = timezone(timedelta(hours=5, minutes=30))
INDICES = ("NIFTY 50", "NIFTY BANK")
POLL_S = 120
CHECK_S = 1800
# Used only when nseindia.com can't be reached (index membership changes; the live list wins).
FALLBACK = {
    "NIFTY 50": ["ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK", "BSE", "BAJAJ-AUTO", "BAJFINANCE",
                 "BAJAJFINSV", "BEL", "BHARTIARTL", "CIPLA", "COALINDIA", "DRREDDY", "EICHERMOT", "ETERNAL", "GRASIM",
                 "HCLTECH", "HDFCBANK", "HDFCLIFE", "HINDALCO", "HINDUNILVR", "ICICIBANK", "ITC", "INFY", "INDIGO",
                 "JSWSTEEL", "JIOFIN", "KOTAKBANK", "LT", "M&M", "MARUTI", "MAXHEALTH", "NTPC", "NESTLEIND", "ONGC",
                 "POWERGRID", "RELIANCE", "SBILIFE", "SHRIRAMFIN", "SBIN", "SUNPHARMA", "TCS", "TATACONSUM", "TMPV",
                 "TATASTEEL", "TECHM", "TITAN", "TRENT", "ULTRACEMCO"],
    "NIFTY BANK": ["AUBANK", "AXISBANK", "BANKBARODA", "CANBK", "FEDERALBNK", "HDFCBANK", "ICICIBANK", "IDFCFIRSTB",
                   "INDUSINDBK", "KOTAKBANK", "PNB", "SBIN", "UNIONBANK", "YESBANK"],
}
_state: dict = {"running": False, "symbols": [], "ready": [], "errors": {}, "listSource": None, "listDay": None,
                "enabled": None}
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def _today() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


def constituents() -> tuple[list[str], str]:
    """Today's NIFTY 50 + NIFTY BANK stocks (deduplicated) and where the list came from."""
    cached = db.kv_get("nsewatch:list") or {}
    if cached.get("day") == _today() and cached.get("symbols"):
        return cached["symbols"], cached.get("source", "nse")
    syms, src, by = [], "nse", {}
    for idx in INDICES:
        try:
            got = marketdata.nse_index_constituents(idx)
        except Exception:
            got = []
        if not got:
            got, src = FALLBACK[idx], "built-in list (NSE unreachable)"
        by[idx] = got
        syms += [s for s in got if s not in syms]
    db.kv_set("nsewatch:list", {"day": _today(), "symbols": syms, "source": src, "byIndex": by})
    return syms, src


BENCHMARKS = ("NIFTY", "BANKNIFTY")   # kept live too: each stock's intraday strength is measured against its index


def benchmark_of(sym: str) -> str:
    """The index a stock is compared with: BANKNIFTY for NIFTY BANK members, else NIFTY."""
    by = (db.kv_get("nsewatch:list") or {}).get("byIndex") or FALLBACK
    return "BANKNIFTY" if sym.upper() in (by.get("NIFTY BANK") or FALLBACK["NIFTY BANK"]) else "NIFTY"


def enabled(get_account: Callable[[], dict]) -> bool:
    return os.environ.get("TSA_NSE_WATCH", "1") != "0" and bool(get_account().get("nseWatch", True))


def sync(ensure: Callable[[str], dict], get_account: Callable[[], dict]) -> dict:
    """Make sure every listed stock is a live instrument (and only those are auto-updated)."""
    on = enabled(get_account)
    _state["enabled"] = on
    syms, src = constituents()
    _state.update(symbols=syms, listSource=src, listDay=_today())
    watched = {}
    for inst in db.list_instruments():
        spec = db.get_spec(inst)
        if spec.get("watch") == "nse":
            watched[spec.get("watchSymbol")] = (inst, spec)
    for sym, (inst, spec) in watched.items():          # off, or no longer in the index: stop polling it
        want = on and sym in syms
        if bool(spec.get("autoUpdate", True)) != want:
            db.set_spec(inst["id"], {**spec, "autoUpdate": want})
    if not on:
        return status()
    for b in BENCHMARKS:
        if not _stop.is_set():
            try:
                ensure(b)
            except Exception as e:
                _state["errors"][b] = str(e)[:200]
    for sym in syms:
        if _stop.is_set():
            break
        if sym in watched:
            if sym not in _state["ready"]:
                _state["ready"].append(sym)
            continue
        try:
            inst = ensure(sym)          # loads ~25 days of 1m candles the first time
            spec = db.get_spec(inst)
            db.set_spec(inst["id"], {**spec, "watch": "nse", "watchSymbol": sym, "session": "nse",
                                     "pollSec": POLL_S, "autoUpdate": True})
            _state["ready"].append(sym)
            _state["errors"].pop(sym, None)
        except Exception as e:
            _state["errors"][sym] = str(e)[:200]
        time.sleep(1.0)                 # gentle on the data source while loading history
    return status()


def _loop(ensure: Callable[[str], dict], get_account: Callable[[], dict]) -> None:
    _state["running"] = True
    try:
        while not _stop.is_set():
            try:
                sync(ensure, get_account)
            except Exception as e:
                _state["errors"]["_list"] = str(e)[:200]
            _stop.wait(CHECK_S)
    finally:
        _state["running"] = False


def start(ensure: Callable[[str], dict], get_account: Callable[[], dict]) -> None:
    global _thread
    if os.environ.get("TSA_NSE_WATCH", "1") == "0" or (_thread and _thread.is_alive()):
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(ensure, get_account), name="nse-watch", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()


def status() -> dict:
    return {**_state, "ready": len(_state["ready"]), "total": len(_state["symbols"]), "pollSec": POLL_S,
            "errors": dict(list(_state["errors"].items())[:20])}


def symbol_of(spec: dict) -> Optional[str]:
    return spec.get("watchSymbol") if spec.get("watch") == "nse" else None
