"""Crypto order flow from public exchange endpoints (no keys, read-only).

For a crypto instrument we pull, from Binance (falling back to Bybit):
  * L2 depth (500 levels): imbalance within ±0.5% of mid, and liquidity walls
  * CVD (cumulative volume delta) from taker-buy volume on 5-minute klines, with price/CVD divergence
  * Perpetual funding rate and open interest change (crowding / conviction)

Spoofing filter: every snapshot's walls are tracked. A wall counts as real only after it has rested for
PERSIST_S seconds; walls that vanish near price without being traded through are logged as pulled. The book
imbalance is also given without walls that haven't proven themselves (imbalanceReal). A background sampler
(start_sampler) snapshots crypto instruments with live feeds every CACHE_S seconds so this works with no page open.

Results are cached for 15 s per symbol so the 5-second live feed doesn't hammer the exchanges. Analysis
never fails because of order flow: errors are reported in the result and the plan simply has less data.
Disable with TSA_ORDERFLOW=0.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from typing import Callable, Optional

from .config import env
from .orderbook import metrics as book_metrics

CACHE_S = 15
BAND_PCT = 0.5
_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()
PERSIST_S = 30          # a wall must rest this long to count
PULL_WINDOW_S = 600     # pulled walls are remembered this long
NEAR_PCT = 0.25         # a wall within this % of price that disappears untouched = pulled
_walls: dict[str, deque] = {}
_pulled: dict[str, deque] = {}
CRYPTO_SOURCES = {"binance", "bybit", "okx", "coinbase", "kraken"}
_BASES = ("BTC", "XBT", "ETH", "SOL", "XRP", "BNB", "DOGE", "ADA", "AVAX", "LINK", "DOT", "MATIC", "POL", "LTC", "TRX",
          "TON", "SHIB", "BCH", "NEAR", "APT", "ARB", "OP", "SUI", "PEPE", "ATOM", "UNI", "FIL", "INJ", "SEI", "WIF")


def enabled() -> bool:
    return env("TSA_ORDERFLOW", "1") != "0"


def exchange_symbol(inst: dict, spec: dict) -> Optional[str]:
    """Map an instrument to a Binance/Bybit USDT symbol, or None if it isn't crypto."""
    feed = spec.get("feed") or {}
    src, sym = (feed.get("source") or "").lower(), (feed.get("symbol") or "")
    if src in ("binance", "bybit"):
        return sym.rpartition(":")[2].upper().replace("/", "").replace("-", "")
    text = " ".join(x for x in (sym, inst.get("label") or "", inst.get("key") or "") if x).upper()
    is_crypto = src in CRYPTO_SOURCES or spec.get("assetClass") == "crypto"
    for tok in re.split(r"[^A-Z0-9]+", text):
        for base in _BASES:
            if tok.startswith(base) and tok[len(base):] in ("", "USD", "USDT", "USDC", "PERP", "USDTPERP", "USDM"):
                if tok[len(base):] == "" and not is_crypto:
                    continue
                return ("BTC" if base == "XBT" else base) + "USDT"
    return None


def _band(bids: list, asks: list) -> Optional[dict]:
    if not bids or not asks:
        return None
    mid = (float(bids[0][0]) + float(asks[0][0])) / 2
    lo, hi = mid * (1 - BAND_PCT / 100), mid * (1 + BAND_PCT / 100)
    b = [[float(p), float(q)] for p, q, *_ in bids if float(p) >= lo]
    a = [[float(p), float(q)] for p, q, *_ in asks if float(p) <= hi]
    m = book_metrics(b, a, depth=max(len(b), len(a), 1))
    if m:
        m.pop("bids", None)
        m.pop("asks", None)
        for key, side in (("bidWalls", b), ("askWalls", a)):  # deep books: biggest resting orders vs the average
            avg = sum(q for _, q in side) / len(side) if side else 0
            big = sorted((x for x in side if avg and x[1] >= 5 * avg), key=lambda x: -x[1])[:3]
            m[key] = [{"price": p, "qty": q, "x": q / avg} for p, q in big]
        m["bandPct"] = BAND_PCT
        m["depthLevels"] = len(b) + len(a)
        m["_b"], m["_a"] = b, a  # raw levels for the spoofing filter; removed in track_walls
    return m


def _same(w: dict, ws: list[dict], tol: float) -> Optional[dict]:
    return next((x for x in ws if abs(x["price"] - w["price"]) <= tol and x["qty"] >= 0.5 * w["qty"]), None)


def track_walls(sym: str, book: Optional[dict], t: float) -> None:
    """Age every wall against earlier snapshots, log walls pulled near price, and give the imbalance without
    unproven walls. Mutates `book`."""
    if not book:
        return
    b, a = book.pop("_b", None), book.pop("_a", None)
    mid = book.get("mid") or 0
    tol = mid * 0.0005
    hist = _walls.setdefault(sym, deque(maxlen=80))
    pulled = _pulled.setdefault(sym, deque(maxlen=200))
    prev = hist[-1] if hist else None
    for key in ("bidWalls", "askWalls"):
        for w in book.get(key) or []:
            first = t
            for snap_t, snap in reversed(hist):  # consecutive run of snapshots holding this wall
                if not _same(w, snap[key], tol):
                    break
                first = snap_t
            w["ageS"] = t - first
            w["persistent"] = w["ageS"] >= PERSIST_S
        if prev and t - prev[0] <= 120:  # walls from the last snapshot that vanished without price reaching them
            for w in prev[1][key]:
                if _same(w, book.get(key) or [], tol):
                    continue
                untouched = w["price"] < mid if key == "bidWalls" else w["price"] > mid
                if untouched and abs(w["price"] - mid) / mid * 100 <= NEAR_PCT:
                    pulled.append({"side": "bid" if key == "bidWalls" else "ask", "price": w["price"], "qty": w["qty"],
                                   "t": int(t * 1000)})
    hist.append((t, {"bidWalls": [dict(w) for w in book.get("bidWalls") or []],
                     "askWalls": [dict(w) for w in book.get("askWalls") or []]}))
    recent = [p for p in pulled if t * 1000 - p["t"] <= PULL_WINDOW_S * 1000]
    span = t - hist[0][0]
    book["spoof"] = {"pulledBid": sum(1 for p in recent if p["side"] == "bid"),
                     "pulledAsk": sum(1 for p in recent if p["side"] == "ask"),
                     "pulled": recent[-6:], "historyS": span, "windowS": PULL_WINDOW_S}
    book["imbalanceReal"] = None
    if b is not None and a is not None and span >= PERSIST_S:
        fake = [(w["price"], w["qty"]) for k in ("bidWalls", "askWalls") for w in book.get(k) or [] if not w["persistent"]]
        bq = sum(q for p, q in b) - sum(q for p, q in fake if any(p == x for x, _ in b))
        aq = sum(q for p, q in a) - sum(q for p, q in fake if any(p == x for x, _ in a))
        book["imbalanceReal"] = (bq - aq) / (bq + aq) if bq + aq > 0 else 0.0


def _cvd(points: list[tuple[int, float, float]]) -> Optional[dict]:
    """points: (t, close, delta). Slope = CVD change over the last 20 bars; divergence over the last 40."""
    if len(points) < 10:
        return None
    cum, series = 0.0, []
    for t, c, dlt in points:
        cum += dlt
        series.append({"t": t, "c": c, "delta": dlt, "cvd": cum})
    k = min(20, len(series) - 1)
    slope = series[-1]["cvd"] - series[-1 - k]["cvd"]
    w = series[-40:]
    half = len(w) // 2
    a, b = w[:half], w[half:]
    div = None
    if a and b:
        if max(x["c"] for x in b) > max(x["c"] for x in a) and max(x["cvd"] for x in b) < max(x["cvd"] for x in a):
            div = "bearish"
        elif min(x["c"] for x in b) < min(x["c"] for x in a) and min(x["cvd"] for x in b) > min(x["cvd"] for x in a):
            div = "bullish"
    gross = sum(abs(x["delta"]) for x in series[-k:])
    return {"slope": slope, "divergence": div, "bars": k, "barSec": 300,
            "netPct": 100 * slope / gross if gross else None,  # +100 = every bar net-buying
            "series": series[-100:]}


def _binance(sym: str, h) -> dict:
    out: dict = {"source": "binance", "symbol": sym}
    r = h.get("https://api.binance.com/api/v3/depth", params={"symbol": sym, "limit": 500})
    if r.status_code in (403, 451):
        raise RuntimeError("Binance blocked this request from your region")
    r.raise_for_status()
    j = r.json()
    out["book"] = _band(j.get("bids") or [], j.get("asks") or [])
    k = h.get("https://api.binance.com/api/v3/klines", params={"symbol": sym, "interval": "5m", "limit": 100}).json()
    if isinstance(k, list):  # [t, o, h, l, c, vol, closeT, quoteVol, trades, takerBuyBase, ...]
        out["cvd"] = _cvd([(int(x[0]), float(x[4]), 2 * float(x[9]) - float(x[5])) for x in k])
    try:  # perpetual futures: may be blocked in some regions; spot data is still useful
        p = h.get("https://fapi.binance.com/fapi/v1/premiumIndex", params={"symbol": sym}).json()
        if "lastFundingRate" in p:
            out["funding"] = {"rate": float(p["lastFundingRate"]), "nextT": int(p.get("nextFundingTime") or 0) or None}
        oi = h.get("https://fapi.binance.com/futures/data/openInterestHist",
                   params={"symbol": sym, "period": "5m", "limit": 30}).json()
        if isinstance(oi, list) and len(oi) >= 2:
            first, last = float(oi[0]["sumOpenInterest"]), float(oi[-1]["sumOpenInterest"])
            out["openInterest"] = {"value": last, "valueUsd": float(oi[-1].get("sumOpenInterestValue") or 0) or None,
                                   "changePct": (last / first - 1) * 100 if first else None, "windowMin": 5 * (len(oi) - 1)}
    except Exception as e:
        out["futuresError"] = str(e)[:200]
    return out


def _bybit(sym: str, h) -> dict:
    out: dict = {"source": "bybit", "symbol": sym}
    base = "https://api.bybit.com/v5/market"
    r = h.get(f"{base}/orderbook", params={"category": "linear", "symbol": sym, "limit": 200})
    if r.status_code in (403, 451):
        raise RuntimeError("Bybit blocked this request from your region")
    res = r.json().get("result") or {}
    out["book"] = _band(res.get("b") or [], res.get("a") or [])
    tr = (h.get(f"{base}/recent-trade", params={"category": "linear", "symbol": sym, "limit": 1000}).json()
          .get("result") or {}).get("list") or []
    buckets: dict[int, list[float]] = {}
    for x in tr:  # 1000 most recent trades -> 1-minute delta bars
        t = int(x["time"]) // 60_000 * 60_000
        b = buckets.setdefault(t, [0.0, 0.0])
        b[0] += float(x["size"]) * (1 if x["side"] == "Buy" else -1)
        b[1] = float(x["price"])
    pts = [(t, v[1], v[0]) for t, v in sorted(buckets.items())]
    out["cvd"] = _cvd(pts)
    if out["cvd"]:
        out["cvd"]["barSec"] = 60
    tk = ((h.get(f"{base}/tickers", params={"category": "linear", "symbol": sym}).json().get("result") or {})
          .get("list") or [{}])[0]
    if tk.get("fundingRate"):
        out["funding"] = {"rate": float(tk["fundingRate"]), "nextT": int(tk.get("nextFundingTime") or 0) or None}
    oi = ((h.get(f"{base}/open-interest", params={"category": "linear", "symbol": sym, "intervalTime": "5min",
                                               "limit": 30}).json().get("result") or {}).get("list") or [])
    if len(oi) >= 2:  # newest first
        last, first = float(oi[0]["openInterest"]), float(oi[-1]["openInterest"])
        out["openInterest"] = {"value": last, "changePct": (last / first - 1) * 100 if first else None,
                               "windowMin": 5 * (len(oi) - 1)}
    return out


def get(sym: str, prefer: str = "binance") -> dict:
    now = time.time()
    with _lock:
        hit = _cache.get(sym)
        if hit and now - hit[0] < CACHE_S:
            return hit[1]
    import httpx

    errors = []
    order = [_bybit, _binance] if prefer == "bybit" else [_binance, _bybit]
    res: dict = {"symbol": sym, "error": None}
    with httpx.Client(timeout=6, follow_redirects=True) as h:
        for fn in order:
            try:
                res = fn(sym, h)
                res["error"] = None
                break
            except Exception as e:
                errors.append(f"{fn.__name__.strip('_')}: {str(e)[:150] or type(e).__name__}")
        else:
            res = {"symbol": sym, "error": "Order flow unavailable (" + "; ".join(errors) + ")"}
    res["t"] = int(now * 1000)
    with _lock:
        track_walls(sym, res.get("book"), now)
        _cache[sym] = (now, res)
    return res


_sampler_stop = threading.Event()


def start_sampler(instruments: Callable[[], list[tuple[dict, dict]]]) -> None:
    """Snapshot the book of every crypto instrument with a live feed every CACHE_S seconds, so wall ages and pulls
    are measured even when nobody has the page open. instruments() -> [(inst, spec)]."""
    if not enabled():
        return

    def loop():
        while not _sampler_stop.wait(CACHE_S):
            try:
                for inst, spec in instruments():
                    if spec.get("feed") and spec.get("autoUpdate", True) and (sym := exchange_symbol(inst, spec)):
                        get(sym, "bybit" if (spec.get("feed") or {}).get("source") == "bybit" else "binance")
            except Exception:
                pass

    _sampler_stop.clear()
    threading.Thread(target=loop, name="orderflow-sampler", daemon=True).start()


def stop_sampler() -> None:
    _sampler_stop.set()


def for_instrument(inst: dict, spec: dict) -> Optional[dict]:
    if not enabled():
        return None
    sym = exchange_symbol(inst, spec)
    if not sym:
        return None
    feed = spec.get("feed") or {}
    return get(sym, "bybit" if feed.get("source") == "bybit" else "binance")
