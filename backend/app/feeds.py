"""Live feeds: keep instruments that were loaded from a data source (MT5, OANDA, exchanges, Yahoo, Upstox, Dhan)
up to date without the browser extension. A background thread checks every few seconds and pulls new closed
candles once one is due, then re-runs the analysis.

Instruments opt in through their spec: {"feed": {"source", "symbol"}, "autoUpdate": true}. Errors back off
(1, 2, 4 ... 30 minutes) so a broken source never hammers an API.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Callable, Optional

from . import db, marketdata

TICK_S = 5
GRACE_MS = 5_000          # wait a few seconds after the close so the source has published the candle
_state: dict[int, dict] = {}  # instrument id -> {"next": ms, "fails": n, "error": str|None, "last": ms}
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def _ist_day(t: int) -> int:
    return (t + 19_800_000) // 86_400_000


def _nse_open(now_ms: int) -> bool:
    from .oichain import market_open
    return market_open(now_ms)


def status(instrument_id: int) -> Optional[dict]:
    return _state.get(instrument_id)


def due_instruments(now_ms: int) -> list[tuple[dict, dict, int]]:
    out = []
    for inst in db.list_instruments():
        spec = db.get_spec(inst)
        feed = spec.get("feed")
        if not feed or not spec.get("autoUpdate", True):
            continue
        st = _state.get(inst["id"], {})
        if now_ms < st.get("next", 0):
            continue
        if spec.get("session") == "nse" and not _nse_open(now_ms):   # NSE stocks: only during market hours
            continue
        if now_ms < st.get("polled", 0) + int(spec.get("pollSec") or 0) * 1000:   # a slower poll (rate limits)
            continue
        last = db.get_candles(inst["id"], 1)
        last_t = last[-1]["t"] if last else 0
        sec = inst["candle_sec"]
        if last_t and now_ms < last_t + 2 * sec * 1000 + GRACE_MS:  # the next candle hasn't closed yet
            continue
        out.append((inst, feed, last_t))
    return out


def update_one(inst: dict, feed: dict, last_t: int, refresh: Callable[[int], object], now_ms: int) -> int:
    """Fetch candles since `last_t`. Returns how many new candles were stored."""
    sec = inst["candle_sec"]
    st = _state.setdefault(inst["id"], {"fails": 0})
    gap_days = (now_ms - last_t) / 86_400_000 if last_t else 2
    days = max(1, math.ceil(gap_days) + 1)
    if feed["source"] == "upstox" and last_t and _ist_day(last_t) == _ist_day(now_ms):
        days = 0                  # up to date: today's candles only, one request
    st["polled"] = now_ms
    try:
        candles, _ = marketdata.fetch_candles(feed["source"], feed["symbol"], sec, days)
    except Exception as e:  # keep the loop alive; show the error on the instrument
        st["fails"] = st.get("fails", 0) + 1
        st["error"] = str(e)[:300]
        st["next"] = now_ms + min(30, 2 ** (st["fails"] - 1)) * 60_000
        return 0
    new = [c for c in candles if c["t"] > last_t]
    st.update(fails=0, error=None, last=now_ms)
    if new:
        db.add_candles(inst["id"], new)
        refresh(inst["id"])
        st.update(next=0, empty=0)
    else:  # not published yet, or market closed (weekend): back off up to 15 minutes
        st["empty"] = st.get("empty", 0) + 1
        base = max(15_000, sec * 1000 // 4)
        st["next"] = now_ms + min(15 * 60_000, base * 2 ** min(st["empty"] - 1, 8))
    return len(new)


def _loop(refresh: Callable[[int], object]) -> None:
    while not _stop.wait(TICK_S):
        now = int(time.time() * 1000)
        try:
            for inst, feed, last_t in due_instruments(now):
                if _stop.is_set():
                    break
                update_one(inst, feed, last_t, refresh, now)
        except Exception:  # database busy etc.: try again next tick
            pass


def start(refresh: Callable[[int], object]) -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(refresh,), name="live-feeds", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
