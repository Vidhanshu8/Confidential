"""History for pages watched through the extension, loaded automatically.

The extension only sees prices from the moment you start watching, but the top-down engine needs 30 closed candles
on 4H, 15m and 5m before it can judge a setup (about 5 days). So when an extension instrument is short of history,
or has gaps (the tab was closed), the symbol is worked out from the page title / URL and the missing candles are
loaded from a free source (Binance / Yahoo for crypto, OANDA / MT5 / Yahoo for gold, silver and forex, Upstox for
NIFTY / BANKNIFTY), in a background thread.

Safety: a source is only used if its price matches the page (within 2 %). The difference that remains (spot vs
futures, broker feed vs exchange) is measured on the candles both have and the loaded candles are shifted by it,
so levels line up with the page. Only candles the page did not send are added; page candles are never replaced.
Set TSA_BACKFILL=0 to turn it off.
"""
from __future__ import annotations

import math
import os
import re
import statistics
import threading
import time
from typing import Callable, Optional

from . import db, marketdata

NEED_4H = 30                 # closed 4H candles the top-down bias step needs
DAYS = 10                    # history to ask for (capped by what each source keeps)
MAX_DIFF = 0.02              # a source more than 2 % away from the page price is a different market
RETRY_S = 30 * 60            # after a failure, or between gap checks
GAP_MIN_S = 30 * 60          # a hole longer than this (and > 10 candles) is filled
_state: dict[int, dict] = {}
_lock = threading.Lock()

CRYPTO = {"BTC": "BITCOIN", "ETH": "ETHEREUM", "SOL": "SOLANA", "XRP": "RIPPLE", "BNB": "BNB", "DOGE": "DOGECOIN",
          "ADA": "CARDANO", "AVAX": "AVALANCHE", "LINK": "CHAINLINK", "LTC": "LITECOIN", "DOT": "POLKADOT",
          "TRX": "TRON", "TON": "TONCOIN", "SUI": "SUI", "PEPE": "PEPE", "SHIB": "SHIBA"}
FX = ("EUR", "GBP", "USD", "JPY", "AUD", "CAD", "CHF", "NZD")
INDICES = [(r"\bBANK\s?NIFTY\b|\bNIFTY\s?BANK\b", [("upstox", "NIFTY BANK")]),
           (r"\bNIFTY\b", [("upstox", "NIFTY 50")]),
           (r"\bUS\s?30\b|\bDOW\b|\bDJI\b", [("yahoo", "YM=F"), ("yahoo", "^DJI")]),
           (r"\bNAS(DAQ)?\s?100\b|\bUS\s?TECH\s?100\b|\bNDX\b|\bUSTEC\b", [("yahoo", "NQ=F"), ("yahoo", "^NDX")]),
           (r"\bS&?P\s?500\b|\bSPX\b|\bUS\s?500\b", [("yahoo", "ES=F"), ("yahoo", "^GSPC")])]


def enabled() -> bool:
    return os.environ.get("TSA_BACKFILL", "1") != "0"


def candidates(text: str) -> list[tuple[str, str]]:
    """Data sources to try for a page, best first. `text` = page label + URL."""
    t = re.sub(r"[_\-/%:.]+", " ", (text or "").upper())
    out: list[tuple[str, str]] = []
    # metals first ("XAU USD" must not look like a forex pair)
    if re.search(r"\bXAU\s?USD\b|\bGOLD\b", t):
        out += [("oanda", "XAU_USD"), ("mt5", "XAUUSD"), ("mt5", "XAUUSDm"), ("yahoo", "GC=F")]
    if re.search(r"\bXAG\s?USD\b|\bSILVER\b", t):
        out += [("oanda", "XAG_USD"), ("mt5", "XAGUSD"), ("mt5", "XAGUSDm"), ("yahoo", "SI=F")]
    hits = []   # crypto named on the page, in the order they appear (the pair's base comes first)
    for base, name in CRYPTO.items():
        m = re.search(rf"\b{base}\s?(USDT|USDC|USD|PERP)?\b", t) or re.search(rf"\b{name}\b", t)
        if m:
            hits.append((m.start(), base))
    for _, base in sorted(hits):
        out += [("binance", f"{base}USDT"), ("yahoo", f"{base}-USD")]
    if not out:
        m = re.search(rf"\b({'|'.join(FX)})\s?({'|'.join(FX)})\b", t)
        if m and m.group(1) != m.group(2):
            a, b = m.group(1), m.group(2)
            out += [("oanda", f"{a}_{b}"), ("mt5", f"{a}{b}"), ("mt5", f"{a}{b}m"), ("yahoo", f"{a}{b}=X")]
    if not out:
        for rx, srcs in INDICES:
            if re.search(rx, t):
                out += srcs
                break
    return out


def _available() -> set[str]:
    try:
        return {s["id"] for s in marketdata.sources_status() if s["enabled"]}
    except Exception:
        return set()


def need_candles(base_sec: int) -> int:
    return math.ceil(NEED_4H * 14400 / base_sec)


def wants(inst: dict, candles: list[dict], now_ms: Optional[int] = None) -> bool:
    """Short of history, or a hole in the recent history the engine reads."""
    if not enabled() or (inst.get("host") or "") in marketdata.SOURCES:   # dashboard-loaded instruments have feeds
        return False
    now = (now_ms or int(time.time() * 1000)) / 1000
    st = _state.get(inst["id"], {})
    if st.get("status") == "loading" or now - st.get("at", 0) < (RETRY_S if st else 0):
        return False
    base = inst["candle_sec"]
    if len(candles) < need_candles(base):
        return True
    gap = max(GAP_MIN_S, 10 * base) * 1000
    recent = candles[-need_candles(base):]
    return any(b["t"] - a["t"] > gap and not _weekend_gap(a["t"], b["t"]) for a, b in zip(recent, recent[1:]))


def _weekend_gap(t1: int, t2: int) -> bool:
    """Forex / metals / indices pause at the weekend: that gap is normal, not missing data."""
    d1, d2 = time.gmtime(t1 / 1000), time.gmtime(t2 / 1000)
    return (t2 - t1) < 3 * 86_400_000 and (d1.tm_wday >= 4 and d2.tm_wday in (6, 0))


def _offset(page: list[dict], src: list[dict]) -> Optional[float]:
    """page − source price on the candles both have (median); None if they are not the same market."""
    by_t = {c["t"]: c["c"] for c in src}
    diffs = [c["c"] - by_t[c["t"]] for c in page if c["t"] in by_t]
    if len(diffs) >= 3:
        off = statistics.median(diffs)
        ref = page[-1]["c"]
    else:   # no overlap yet: compare the newest prices
        if not page or not src or abs(page[-1]["t"] - src[-1]["t"]) > 6 * 3600_000:
            return None if page else 0.0
        off, ref = page[-1]["c"] - src[-1]["c"], page[-1]["c"]
    return off if ref and abs(off) / abs(ref) <= MAX_DIFF else None


def run(inst: dict, text: str, refresh: Callable[[int], object], fetch=None) -> dict:
    """Load the missing history for one extension instrument. Returns the status shown in the panel."""
    fetch = fetch or marketdata.fetch_candles
    iid, base = inst["id"], inst["candle_sec"]
    spec = db.get_spec(db.get_instrument(iid) or inst)   # fresh: the spec may have changed since `inst` was read
    tried = []
    remembered = spec.get("history")
    cands = ([(remembered["source"], remembered["symbol"])] if remembered else []) + candidates(text)
    avail = _available() if fetch is marketdata.fetch_candles else None
    page = db.get_candles(iid, 200_000)
    for source, symbol in dict.fromkeys(cands):
        if avail is not None and source not in avail:
            continue
        if base not in marketdata.SOURCES[source]["intervals"]:
            continue
        try:
            src, _ = fetch(source, symbol, base, DAYS)
        except Exception as e:  # not available / unknown symbol: try the next
            tried.append(f"{source} {symbol}: {str(e)[:80]}")
            continue
        off = _offset(page[-500:], src)
        if off is None:
            tried.append(f"{source} {symbol}: price differs from the page by more than {MAX_DIFF:.0%}")
            continue
        have = {c["t"] for c in page}
        shift = off if page and abs(off) / abs(page[-1]["c"]) > 0.0002 else 0.0
        new = [{**c, "o": c["o"] + shift, "h": c["h"] + shift, "l": c["l"] + shift, "c": c["c"] + shift}
               for c in src if c["t"] not in have]
        if new:
            db.add_candles(iid, new)
        spec["history"] = {"source": source, "symbol": symbol}
        db.set_spec(iid, spec)
        refresh(iid)
        return {"status": "done", "source": marketdata.SOURCES[source]["name"], "symbol": symbol, "added": len(new),
                "shift": round(shift, 6), "at": time.time()}
    return {"status": "failed", "at": time.time(),
            "error": "No free history source matched this page." if not tried else "No source matched: " + "; ".join(tried[:4])}


def ensure(inst: dict, candles: list[dict], text: str, refresh: Callable[[int], object]) -> Optional[dict]:
    """Start a background load if this instrument needs one. Returns the current status (None = never needed)."""
    iid = inst["id"]
    with _lock:
        if wants(inst, candles):
            _state[iid] = {"status": "loading", "at": time.time()}

            def work():
                try:
                    res = run(inst, text, refresh)
                except Exception as e:  # never let a provider error escape the thread
                    res = {"status": "failed", "error": str(e)[:200], "at": time.time()}
                with _lock:
                    _state[iid] = res

            threading.Thread(target=work, name=f"backfill-{iid}", daemon=True).start()
        return _state.get(iid)
