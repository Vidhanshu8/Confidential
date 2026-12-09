"""The live (still-forming) candle for each instrument, so the dashboard chart moves in real time.

Two producers:
  * the browser extension posts its forming candle about once a second (POST /api/live);
  * instruments with a data feed (MT5, exchanges, Yahoo, ...) are polled on demand while someone is looking at
    them (GET /api/instruments/{id}/live), no faster than each source allows.
Live candles are kept in memory only; closed candles go to the database as before.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Callable, Optional

from . import marketdata

# minimum milliseconds between polls of one instrument, per source (respect public rate limits)
MIN_GAP_MS = {"mt5": 1000, "binance": 2000, "bybit": 2000, "okx": 2000, "oanda": 2000, "coinbase": 3000,
              "kraken": 3000, "upstox": 4000, "dhan": 5000, "yahoo": 10000}
EXTENSION_STALE_MS = 15_000
_live: dict[int, dict] = {}
_busy: set[int] = set()
_lock = threading.Lock()


def now_ms() -> int:
    return int(time.time() * 1000)


def push(instrument_id: int, candle: dict, source: str = "extension") -> None:
    with _lock:
        _live[instrument_id] = {"candle": candle, "at": now_ms(), "source": source, "error": None}


def _poll(instrument_id: int, sec: int, feed: dict, last_closed_t: int,
          store_closed: Callable[[int, list[dict]], None]) -> None:
    days = max(1, math.ceil(3 * sec / 86400))
    try:
        candles, _ = marketdata.fetch_candles(feed["source"], feed["symbol"], sec, days, include_forming=True)
    except Exception as e:
        with _lock:
            prev = _live.get(instrument_id) or {"candle": None, "source": feed["source"]}
            _live[instrument_id] = {**prev, "at": now_ms(), "error": str(e)[:200]}
        return
    t_now = now_ms()
    closed = [c for c in candles if c["t"] + sec * 1000 <= t_now and c["t"] > last_closed_t]
    forming = candles[-1] if candles and candles[-1]["t"] + sec * 1000 > t_now else None
    if closed:
        store_closed(instrument_id, closed)
    with _lock:
        _live[instrument_id] = {"candle": forming or (candles[-1] if candles else None), "at": t_now,
                                "source": feed["source"], "error": None, "forming": forming is not None}


def get(instrument_id: int, sec: int, spec: dict, last_closed_t: int,
        store_closed: Callable[[int, list[dict]], None]) -> dict:
    feed = spec.get("feed")
    t = now_ms()
    cur = _live.get(instrument_id)
    if feed and spec.get("autoUpdate", True):
        gap = MIN_GAP_MS.get(feed["source"], 5000)
        fresh_ext = cur and cur.get("source") == "extension" and t - cur["at"] < EXTENSION_STALE_MS
        if not fresh_ext and (not cur or t - cur["at"] >= gap) and instrument_id not in _busy:
            _busy.add(instrument_id)
            try:
                _poll(instrument_id, sec, feed, last_closed_t, store_closed)
            finally:
                _busy.discard(instrument_id)
            cur = _live.get(instrument_id)
    if not cur:
        return {"candle": None, "source": None, "ageMs": None, "live": False, "error": None}
    age = now_ms() - cur["at"]
    c = cur.get("candle")
    is_live = bool(c) and age < (EXTENSION_STALE_MS if cur["source"] == "extension" else 60_000) \
        and c["t"] + sec * 1000 > now_ms() - 1000
    return {"candle": c, "source": cur["source"], "ageMs": age, "live": is_live, "error": cur.get("error")}


def latest_price(instrument_id: int, max_age_ms: int = EXTENSION_STALE_MS) -> Optional[float]:
    """The last live tick (forming candle close) if it is recent, else None."""
    with _lock:
        x = _live.get(instrument_id)
    if x and now_ms() - x["at"] <= max_age_ms and x.get("candle"):
        return x["candle"].get("c")
    return None
