"""Crypto, gold and forex watch: like the NIFTY 50 / BANKNIFTY scan (nsewatch.py), the main 24-hour markets are kept
loaded as live 1m instruments while the backend runs, so their setups are analysed and alerted (Telegram, the panel)
without opening a chart or adding them by hand.

Sources are the free ones already used elsewhere, picked for being live (not delayed):
  * crypto: Binance (real time);
  * forex: Yahoo Finance (about a minute behind);
  * gold / silver: MT5 or OANDA only, when configured in backend/.env. Yahoo has no spot gold, only futures that are
    ~10 minutes delayed and priced off spot: alerts on those would be late and at the wrong price, so they're not used.

A market you already have on a live 1m feed (from any source) is not loaded twice.
"""
from __future__ import annotations

import os
import re
import threading
import time
from typing import Callable, Optional

from . import db

CHECK_S = 1800
# pair: what identifies the market in any instrument's key / label; sources: tried in order, when available.
WATCH = [
    {"pair": "BTCUSD", "group": "crypto", "sources": [("binance", "BTCUSDT")]},
    {"pair": "ETHUSD", "group": "crypto", "sources": [("binance", "ETHUSDT")]},
    {"pair": "XAUUSD", "group": "metals", "sources": [("mt5", "XAUUSD"), ("oanda", "XAU_USD")]},
    {"pair": "XAGUSD", "group": "metals", "sources": [("mt5", "XAGUSD"), ("oanda", "XAG_USD")]},
    {"pair": "EURUSD", "group": "forex", "sources": [("yahoo", "EURUSD=X")]},
    {"pair": "GBPUSD", "group": "forex", "sources": [("yahoo", "GBPUSD=X")]},
    {"pair": "USDJPY", "group": "forex", "sources": [("yahoo", "USDJPY=X")]},
]
DAYS = {"binance": 10, "yahoo": 7, "mt5": 10, "oanda": 10}   # enough 1m history for the 4h bias (30 closed 4h)
NEEDS = {"mt5": ("MT5_PATH", "MT5_LOGIN"), "oanda": ("OANDA_API_TOKEN",)}

_state: dict = {"enabled": None, "ready": {}, "errors": {}, "skipped": {}, "running": False}
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def enabled(get_account: Callable[[], dict]) -> bool:
    return os.environ.get("TSA_MARKET_WATCH", "1") != "0" and bool(get_account().get("marketWatch", True))


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z]", "", (s or "").upper())


def available(source: str) -> bool:
    keys = NEEDS.get(source)
    return not keys or any(os.environ.get(k) for k in keys)


def covered(pair: str) -> Optional[dict]:
    """An instrument already following this market live on 1m candles (any source), if there is one."""
    for inst in db.list_instruments():
        spec = db.get_spec(inst)
        if inst["candle_sec"] != 60 or not spec.get("feed") or not spec.get("autoUpdate", True):
            continue
        if spec.get("watch") == "market" and spec.get("watchPair") != pair:
            continue
        if pair in _norm(f"{inst['key']} {inst['label']} {(spec.get('feed') or {}).get('symbol')}"):
            return inst
    return None


def sync(ensure: Callable[[str, str, int, str], dict], get_account: Callable[[], dict]) -> dict:
    """ensure(source, symbol, days, label) -> instrument: loads history and turns its live feed on."""
    on = enabled(get_account)
    _state["enabled"] = on
    for inst in db.list_instruments():               # switched off: stop polling the ones this watch created
        spec = db.get_spec(inst)
        if spec.get("watch") == "market" and bool(spec.get("autoUpdate", True)) != on:
            db.set_spec(inst["id"], {**spec, "autoUpdate": on})
    if not on:
        return status()
    for w in WATCH:
        if _stop.is_set():
            break
        have = covered(w["pair"])
        if have:
            _state["ready"][w["pair"]] = have["label"] or have["key"]
            _state["errors"].pop(w["pair"], None)
            _state["skipped"].pop(w["pair"], None)
            continue
        src = next(((s, sym) for s, sym in w["sources"] if available(s)), None)
        if src is None:
            _state["skipped"][w["pair"]] = ("needs MT5 or OANDA in backend/.env (Yahoo only has ~10-minute-delayed "
                                            "futures, too late for 1m entries)")
            continue
        try:
            inst = ensure(src[0], src[1], DAYS.get(src[0], 7), f"{w['pair']} ({src[0]})")
            spec = db.get_spec(inst)
            db.set_spec(inst["id"], {**spec, "watch": "market", "watchPair": w["pair"], "autoUpdate": True})
            _state["ready"][w["pair"]] = inst["label"] or inst["key"]
            _state["errors"].pop(w["pair"], None)
            _state["skipped"].pop(w["pair"], None)
        except Exception as e:
            _state["errors"][w["pair"]] = str(getattr(e, "detail", e))[:200]
        time.sleep(1.0)
    return status()


def _loop(ensure, get_account) -> None:
    _state["running"] = True
    try:
        while not _stop.is_set():
            try:
                sync(ensure, get_account)
            except Exception as e:
                _state["errors"]["_watch"] = str(e)[:200]
            _stop.wait(CHECK_S)
    finally:
        _state["running"] = False


def start(ensure, get_account) -> None:
    global _thread
    if os.environ.get("TSA_MARKET_WATCH", "1") == "0" or (_thread and _thread.is_alive()):
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(ensure, get_account), name="market-watch", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()


def status() -> dict:
    return {"enabled": _state["enabled"], "running": _state["running"], "ready": dict(_state["ready"]),
            "errors": dict(_state["errors"]), "skipped": dict(_state["skipped"]),
            "markets": [w["pair"] for w in WATCH]}
