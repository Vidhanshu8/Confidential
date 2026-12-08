"""Economic calendar from the free Forex Factory weekly feed.

The feed (nfs.faireconomy.media/ff_calendar_thisweek.json) lists this week's events with currency and
impact (High/Medium/Low/Holiday). It updates about once an hour and blocks clients that poll too often,
so we refresh at most hourly in a background thread and serve the on-disk cache otherwise. Analysis never
waits on the network.

Forex Factory covers USD, EUR, GBP, JPY, AUD, NZD, CAD, CHF and CNY. Markets it doesn't list (e.g. India)
are mapped to USD by default, because US releases (CPI, NFP, FOMC) move global risk; override per
instrument in Setup.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from typing import Optional

from .config import USER_AGENT, cache_dir, env

FF_CURRENCIES = ["USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF", "CNY"]
EXTRA_CURRENCIES = ["INR"]  # no free feed; add RBI / India CPI etc. as manual events on the Calendar page
ALL_CURRENCIES = FF_CURRENCIES + EXTRA_CURRENCIES
REFRESH_S = 3600
RETRY_S = 900
_lock = threading.Lock()
_state: dict = {"events": None, "fetched": 0.0, "error": None, "refreshing": False, "lastTry": 0.0}


def _url() -> str:
    return env("TSA_CALENDAR_URL", "https://nfs.faireconomy.media/ff_calendar_thisweek.json")


def _cache_file():
    return cache_dir() / "ff_calendar.json"


def normalize(raw: list[dict]) -> list[dict]:
    out = []
    for e in raw:
        try:
            t = int(datetime.fromisoformat(e["date"]).timestamp() * 1000)
        except (KeyError, ValueError, TypeError):
            continue
        out.append({"t": t, "title": e.get("title", ""), "currency": (e.get("country") or "").upper(),
                    "impact": e.get("impact") or "Low", "forecast": e.get("forecast") or None,
                    "previous": e.get("previous") or None, "actual": e.get("actual") or None})
    out.sort(key=lambda x: x["t"])
    return out


def _load_disk() -> None:
    f = _cache_file()
    if _state["events"] is None and f.exists():
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            _state["events"], _state["fetched"] = d["events"], d["fetched"]
        except (ValueError, KeyError):
            pass


def refresh() -> None:
    """Fetch the feed now (blocking). Errors are recorded, the old cache is kept."""
    import httpx

    _state["lastTry"] = time.time()
    try:
        r = httpx.get(_url(), headers={"User-Agent": USER_AGENT}, timeout=20, follow_redirects=True)
        if r.status_code == 429 or "text/html" in r.headers.get("content-type", ""):
            raise RuntimeError("Forex Factory rate-limited the request; using the cached calendar")
        r.raise_for_status()
        events = normalize(r.json())
        try:  # keep a history so we can measure how each instrument reacts to each release
            from . import db

            db.save_events(events, "ff")
        except Exception:
            pass
        with _lock:
            _state.update(events=events, fetched=time.time(), error=None)
        _cache_file().write_text(json.dumps({"events": events, "fetched": _state["fetched"]}), encoding="utf-8")
    except Exception as e:  # network down, blocked, bad JSON: keep serving the cache
        with _lock:
            _state["error"] = str(e)[:300]
    finally:
        _state["refreshing"] = False


def _maybe_refresh(blocking: bool = False) -> None:
    _load_disk()
    stale = time.time() - _state["fetched"] > REFRESH_S
    recently_tried = time.time() - _state["lastTry"] < RETRY_S
    if not stale or recently_tried or _state["refreshing"]:
        return
    _state["refreshing"] = True
    if blocking:
        refresh()
    else:
        threading.Thread(target=refresh, daemon=True).start()


def manual_events() -> list[dict]:
    from . import db

    try:
        return [{**e, "manual": True} for e in db.get_events(int(time.time() * 1000) - 14 * 86400_000, source="manual")]
    except Exception:
        return []


def events(blocking: bool = False) -> list[dict]:
    _maybe_refresh(blocking)
    return sorted(list(_state["events"] or []) + manual_events(), key=lambda e: e["t"])


def status() -> dict:
    return {"source": "Forex Factory (weekly feed)", "url": _url(), "fetched": int(_state["fetched"] * 1000) or None,
            "error": _state["error"], "count": len(_state["events"] or []), "currencies": FF_CURRENCIES,
            "manualCurrencies": EXTRA_CURRENCIES}


# ---------------------------------------------------------------- instrument -> currencies
_CRYPTO = re.compile(r"\b(BTC|ETH|SOL|XRP|BNB|DOGE|ADA|USDT|USDC|CRYPTO)", re.I)
_INDIA = re.compile(r"(\.NS\b|\.BO\b|\bNSE|\bBSE|NIFTY|SENSEX|BANKNIFTY|\bINR\b|upstox|dhan|zerodha|kite|groww)", re.I)
_INDEX_CCY = {"SPX": "USD", "S&P": "USD", "NASDAQ": "USD", "NDX": "USD", "DOW": "USD", "US30": "USD", "US500": "USD",
              "NAS100": "USD", "DAX": "EUR", "GER40": "EUR", "EURO STOXX": "EUR", "FTSE": "GBP", "UK100": "GBP",
              "NIKKEI": "JPY", "JP225": "JPY", "ASX": "AUD", "XAU": "USD", "GOLD": "USD", "OIL": "USD", "WTI": "USD",
              # CFD names used by MT5 brokers (Exness, Vantage, IC Markets, Pepperstone ...)
              "USTEC": "USD", "US100": "USD", "USTECH": "USD", "SPX500": "USD", "XAG": "USD", "SILVER": "USD",
              "USOIL": "USD", "UKOIL": "USD", "BRENT": "USD", "XTI": "USD", "XBR": "USD", "DE30": "EUR", "DE40": "EUR",
              "STOXX50": "EUR", "EU50": "EUR", "FRA40": "EUR", "F40": "EUR", "ESP35": "EUR", "AUS200": "AUD",
              "HK50": "CNY", "CHINA50": "CNY", "CN50": "CNY", "SWI20": "CHF", "CA60": "CAD"}


def currencies_for(text: str, override: Optional[list[str]] = None) -> tuple[list[str], str]:
    """Which calendar currencies move this instrument. Returns (currencies, how it was decided)."""
    if override:
        return [c.upper() for c in override], "set in Setup"
    up = text.upper()
    found: list[str] = []
    for tok in re.split(r"[^A-Z]+", up):  # EUR, EURUSD, BTCUSDT -> currencies; never inside words like CADILA
        cands = [tok] if len(tok) == 3 else [tok[:3], tok[3:6]] if len(tok) in (6, 7) else []
        if len(tok) in (6, 7) and not all(c in ALL_CURRENCIES for c in cands if c):
            cands = [tok[3:6]] if tok[3:6] in FF_CURRENCIES and _CRYPTO.search(tok) else []
        for c in cands:
            if c in ALL_CURRENCIES and c not in found:
                found.append(c)
    for k, c in _INDEX_CCY.items():
        if k in up and c not in found:
            found.append(c)
    if found:
        return found, "from the symbol"
    if _CRYPTO.search(text):
        return ["USD"], "crypto follows US macro"
    if _INDIA.search(text):
        return ["INR", "USD"], "Indian market: INR (manual events such as RBI policy) plus US releases"
    return ["USD"], "default"


def window(curs: list[str], before_min: int, after_min: int, impacts=("High",), now_ms: Optional[int] = None) -> list[dict]:
    """Events for these currencies between `after_min` ago and `before_min` ahead."""
    now = now_ms or int(time.time() * 1000)
    lo, hi = now - after_min * 60_000, now + before_min * 60_000
    return [e for e in events() if e["currency"] in curs and e["impact"] in impacts and lo <= e["t"] <= hi]


def news_context(text: str, override: Optional[list[str]], before_min: int, after_min: int) -> dict:
    curs, why = currencies_for(text, override)
    now = int(time.time() * 1000)
    blackout = window(curs, before_min, after_min, ("High",), now)
    upcoming = [e for e in events() if e["currency"] in curs and e["impact"] in ("High", "Medium")
                and now < e["t"] <= now + 24 * 3_600_000][:8]
    return {"currencies": curs, "why": why, "blackout": blackout, "upcoming": upcoming,
            "beforeMin": before_min, "afterMin": after_min, "calendar": status()}
