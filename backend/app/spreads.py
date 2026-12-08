"""Live spread vs normal spread. Brokers widen spreads at the daily rollover, around news and when liquidity is thin;
a stop that is fine at a 1-pip spread gets taken by a 6-pip spread with no real move in price.

Sources (whichever the instrument has):
  * MT5      - current bid/ask from the terminal tick; normal = median per-bar spread of the last day of M1 bars.
  * OANDA    - bid/ask candles (price=BA) for the last day of M5; normal = median close spread, current = latest.
  * exchange - crypto order book snapshots (orderflow.py) and browser-extension snapshots: samples are kept
               and the normal spread is their median once there are enough of them.
The check is cached for 10 s per instrument and never raises: no data simply means no verdict.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Optional
from zoneinfo import ZoneInfo

from .config import env

CACHE_S = 10
MIN_SAMPLES = 20
NY = ZoneInfo("America/New_York")
_cache: dict[int, tuple[float, Optional[dict]]] = {}
_samples: dict[int, deque] = {}
_lock = threading.Lock()


def record(instrument_id: int, t_ms: int, spread_pct: Optional[float]) -> None:
    if spread_pct is None or spread_pct < 0:
        return
    with _lock:
        q = _samples.setdefault(instrument_id, deque(maxlen=500))
        if not q or q[-1][0] != t_ms:
            q.append((t_ms, spread_pct))


def _from_samples(instrument_id: int, current: Optional[float], source: str) -> Optional[dict]:
    with _lock:
        q = list(_samples.get(instrument_id) or [])
    if current is None or len(q) < MIN_SAMPLES:
        return {"currentPct": current, "normalPct": None, "ratio": None, "source": source, "samples": len(q)} \
            if current is not None else None
    normal = median(s for _, s in q)
    return {"currentPct": current, "normalPct": normal, "ratio": current / normal if normal else None,
            "source": source, "samples": len(q)}


def _mt5(symbol: str) -> Optional[dict]:
    from .brokers import _mt5_connect, _mt5_lock
    with _mt5_lock:
        mt5 = _mt5_connect()
        tick = mt5.symbol_info_tick(symbol)
        info = mt5.symbol_info(symbol)
        rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_M1, 0, 1440)
    if tick is None or not tick.bid or not tick.ask:
        return None
    mid = (tick.bid + tick.ask) / 2
    cur = (tick.ask - tick.bid) / mid * 100
    point = getattr(info, "point", 0) or 0
    normal = None
    if rates is not None and len(rates) and point:
        sp = [float(r["spread"]) * point / float(r["close"]) * 100 for r in rates if r["close"]]
        normal = median(sp) if sp else None
    return {"currentPct": cur, "normalPct": normal, "ratio": cur / normal if normal else None, "source": "MT5",
            "samples": len(rates) if rates is not None else 0}


def _oanda(symbol: str) -> Optional[dict]:
    import httpx

    from .brokers import oanda_instrument
    tok = env("OANDA_API_TOKEN")
    if not tok:
        return None
    base = "https://api-fxtrade.oanda.com" if env("OANDA_ENV", "practice").lower() == "live" else "https://api-fxpractice.oanda.com"
    r = httpx.get(f"{base}/v3/instruments/{oanda_instrument(symbol)}/candles", headers={"Authorization": f"Bearer {tok}"},
                  params={"granularity": "M5", "price": "BA", "count": 288}, timeout=10)
    r.raise_for_status()
    cs = [c for c in r.json().get("candles", []) if c.get("bid") and c.get("ask")]
    if not cs:
        return None

    def pct(c):
        b, a = float(c["bid"]["c"]), float(c["ask"]["c"])
        return (a - b) / ((a + b) / 2) * 100

    done = [pct(c) for c in cs if c.get("complete")]
    cur = pct(cs[-1])
    normal = median(done) if len(done) >= MIN_SAMPLES else None
    return {"currentPct": cur, "normalPct": normal, "ratio": cur / normal if normal else None, "source": "OANDA",
            "samples": len(done)}


def check(inst: dict, spec: dict, book: Optional[dict] = None) -> Optional[dict]:
    """Current vs normal spread for an instrument, or None when there's no way to tell."""
    iid = inst["id"]
    now = time.time()
    with _lock:
        hit = _cache.get(iid)
    if hit and now - hit[0] < CACHE_S:
        return hit[1]
    feed = spec.get("feed") or {}
    src = (feed.get("source") or "").lower()
    res: Optional[dict] = None
    try:
        if src == "mt5":
            res = _mt5(feed["symbol"])
        elif src == "oanda":
            res = _oanda(feed["symbol"])
    except Exception as e:  # terminal closed, token missing, network: fall back to snapshots
        res = None
        err = str(e)[:150]
    else:
        err = None
    if res is None and book and book.get("spreadPct") is not None:
        record(iid, int(book.get("t") or now * 1000), book["spreadPct"])
        res = _from_samples(iid, book["spreadPct"], "order book snapshots")
    if res is not None:
        res["t"] = int(now * 1000)
        if err:
            res["error"] = err
    with _lock:
        _cache[iid] = (now, res)
    return res


def rollover_window(t_ms: int) -> Optional[str]:
    """The daily FX/CFD rollover (17:00 New York) widens spreads for a few minutes either side."""
    ny = datetime.fromtimestamp(t_ms / 1000, timezone.utc).astimezone(NY)
    roll = ny.replace(hour=17, minute=0, second=0, microsecond=0)
    if roll - timedelta(minutes=10) <= ny <= roll + timedelta(minutes=20):
        return "the daily rollover (17:00 New York), when brokers widen spreads"
    return None


def weekend_risk(t_ms: int, kind: str) -> Optional[str]:
    """Friday sessions: a position held over the weekend faces the Monday gap."""
    if kind == "crypto":
        return None
    if kind.startswith("india"):
        ist = datetime.fromtimestamp(t_ms / 1000, timezone(timedelta(hours=5, minutes=30)))
        return "It's Friday: Indian markets are shut until Monday" if ist.weekday() == 4 else None
    ny = datetime.fromtimestamp(t_ms / 1000, timezone.utc).astimezone(NY)
    return "It's Friday afternoon in New York: markets close for the weekend soon" if ny.weekday() == 4 and ny.hour >= 10 else None
