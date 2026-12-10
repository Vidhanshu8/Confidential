"""Historical candles from free sources, so analysis can start with months of history instead of
waiting for the extension to record it.

  yahoo    yfinance, no key. Stocks/indices/FX/crypto worldwide (INFY.NS, ^NSEI, AAPL, EURUSD=X, BTC-USD).
           Intraday depth is limited by Yahoo: 1m = 7 days, 5m-30m = 60 days, 1h = 2 years.
  binance  Binance public market data, no key. Crypto pairs (BTCUSDT). Years of 1m data.
  upstox   Upstox historical candles (NSE/BSE/MCX). Works without a token; UPSTOX_ACCESS_TOKEN is sent if set.
           Symbols: INFY, BSE:INFY, NIFTY 50, or a raw instrument key like NSE_EQ|INE009A01021.
  dhan     Dhan Data API. Needs DHAN_CLIENT_ID + DHAN_ACCESS_TOKEN in backend/.env.
           Symbols: INFY, BSE:INFY, NIFTY (index), or a numeric security id like NSE_EQ:1594.

All return candles as {t (ms, candle open), o, h, l, c, v}, oldest first.
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from . import brokers
from .config import cache_dir, env

MAX_CANDLES = 100_000
IST = timezone(timedelta(hours=5, minutes=30))

SOURCES: dict[str, dict] = {
    "yahoo": {"name": "Yahoo Finance", "intervals": [60, 300, 900, 1800, 3600, 86400],
              "maxDays": {60: 7, 300: 59, 900: 59, 1800: 59, 3600: 729, 86400: 3650},
              "example": "INFY.NS, ^NSEI, AAPL, EURUSD=X, BTC-USD"},
    "mt5": {"name": "MetaTrader 5 (Exness, Vantage, any MT5 broker)", "intervals": [60, 300, 900, 1800, 3600, 14400, 86400],
            "maxDays": {60: 60, 300: 365, 900: 730, 1800: 1095, 3600: 1825, 14400: 3650, 86400: 7300},
            "example": "EURUSD, EURUSDm (Exness), XAUUSD, US30, BTCUSD: exactly as in Market Watch"},
    "oanda": {"name": "OANDA (forex)", "intervals": [60, 300, 900, 1800, 3600, 14400, 86400],
              "maxDays": {60: 90, 300: 365, 900: 730, 1800: 1095, 3600: 1825, 14400: 3650, 86400: 7300},
              "example": "EUR_USD, EURUSD, XAU_USD, SPX500_USD"},
    "binance": {"name": "Binance (crypto)", "intervals": [60, 300, 900, 1800, 3600, 14400, 86400],
                "maxDays": {60: 60, 300: 365, 900: 730, 1800: 1095, 3600: 1825, 14400: 2920, 86400: 3650},
                "example": "BTCUSDT, ETHUSDT"},
    "bybit": {"name": "Bybit (crypto)", "intervals": [60, 300, 900, 1800, 3600, 14400, 86400],
              "maxDays": {60: 60, 300: 365, 900: 730, 1800: 1095, 3600: 1825, 14400: 2920, 86400: 3650},
              "example": "BTCUSDT (perpetual), spot:ETHUSDT"},
    "okx": {"name": "OKX (crypto)", "intervals": [60, 300, 900, 1800, 3600, 14400, 86400],
            "maxDays": {60: 7, 300: 60, 900: 180, 1800: 365, 3600: 730, 14400: 1825, 86400: 3650},
            "example": "BTC-USDT, ETH-USDT-SWAP"},
    "coinbase": {"name": "Coinbase (crypto)", "intervals": [60, 300, 900, 3600, 86400],
                 "maxDays": {60: 14, 300: 120, 900: 365, 3600: 1825, 86400: 3650},
                 "example": "BTC-USD, ETH-USD"},
    "kraken": {"name": "Kraken (crypto, last 720 candles)", "intervals": [60, 300, 900, 1800, 3600, 14400, 86400],
               "maxDays": {60: 1, 300: 2, 900: 7, 1800: 15, 3600: 30, 14400: 120, 86400: 720},
               "example": "XBTUSD, ETHUSD"},
    "upstox": {"name": "Upstox (NSE/BSE/MCX)", "intervals": [60, 300, 900, 1800, 3600, 86400],
               "maxDays": {60: 180, 300: 365, 900: 365, 1800: 730, 3600: 730, 86400: 3650},
               "example": "INFY, BSE:INFY, NIFTY 50, NSE_EQ|INE009A01021"},
    "dhan": {"name": "Dhan (NSE/BSE/MCX)", "intervals": [60, 300, 900, 3600, 86400],
             "maxDays": {60: 365, 300: 365, 900: 365, 3600: 365, 86400: 3650},
             "example": "INFY, BSE:INFY, NIFTY, NSE_EQ:1594"},
}


def _http():
    import httpx

    return httpx.Client(timeout=60, follow_redirects=True)


def _has_yf() -> bool:
    try:
        import yfinance  # noqa: F401
        return True
    except ImportError:
        return False


def sources_status() -> list[dict]:
    out = []
    for sid, s in SOURCES.items():
        enabled, note = True, None
        if sid == "yahoo" and not _has_yf():
            enabled, note = False, "pip install yfinance"
        if sid == "dhan" and not (env("DHAN_CLIENT_ID") and env("DHAN_ACCESS_TOKEN")):
            enabled, note = False, "Add DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN to backend/.env, then restart the backend."
        if sid == "upstox":
            note = "Using your Upstox token." if env("UPSTOX_ACCESS_TOKEN") else "No token needed for history."
        if sid == "mt5":
            enabled, note = brokers.mt5_status()
        if sid == "oanda" and not env("OANDA_API_TOKEN"):
            enabled, note = False, "Add OANDA_API_TOKEN to backend/.env (free practice account), then restart the backend."
        out.append({"id": sid, "name": s["name"], "enabled": enabled, "note": note, "example": s["example"],
                    "intervals": s["intervals"], "maxDays": {str(k): v for k, v in s["maxDays"].items()}})
    return out


def _cached(url: str, name: str, max_age_s: int = 86400) -> bytes:
    p = cache_dir() / name
    if p.exists() and time.time() - p.stat().st_mtime < max_age_s:
        return p.read_bytes()
    with _http() as h:
        r = h.get(url)
        r.raise_for_status()
    p.write_bytes(r.content)
    return r.content


def _dedupe(candles: list[dict]) -> list[dict]:
    m = {c["t"]: c for c in candles if c["o"] and c["h"] and c["l"] and c["c"]}
    return [m[t] for t in sorted(m)][-MAX_CANDLES:]


# ---------------------------------------------------------------- Yahoo
def _yahoo(symbol: str, sec: int, days: int) -> tuple[list[dict], dict]:
    import yfinance as yf

    iv = {60: "1m", 300: "5m", 900: "15m", 1800: "30m", 3600: "60m", 86400: "1d"}[sec]
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)
    t = yf.Ticker(symbol)
    df = t.history(start=start, end=end, interval=iv, auto_adjust=False, prepost=False)
    if df is None or df.empty:
        raise RuntimeError(f"Yahoo returned no data for {symbol} at {iv} (check the symbol; intraday depth is limited)")
    out = []
    for ix, r in df.iterrows():
        out.append({"t": int(ix.timestamp() * 1000), "o": float(r["Open"]), "h": float(r["High"]),
                    "l": float(r["Low"]), "c": float(r["Close"]),
                    "v": float(r["Volume"]) if r.get("Volume") is not None and r["Volume"] == r["Volume"] else None})
    meta: dict[str, Any] = {"name": symbol}
    try:
        info = t.fast_info
        meta["currency"] = getattr(info, "currency", None)
    except Exception:
        pass
    qt = ""
    try:
        qt = (t.info or {}).get("quoteType", "") or ""
        meta["name"] = (t.info or {}).get("shortName") or symbol
    except Exception:
        pass
    meta["assetClass"] = {"EQUITY": "stock", "ETF": "stock", "INDEX": "index", "CURRENCY": "forex",
                          "CRYPTOCURRENCY": "crypto", "FUTURE": "futures"}.get(qt.upper(), "other")
    return out, meta


# ---------------------------------------------------------------- Binance
def _binance(symbol: str, sec: int, days: int) -> tuple[list[dict], dict]:
    iv = {60: "1m", 300: "5m", 900: "15m", 1800: "30m", 3600: "1h", 14400: "4h", 86400: "1d"}[sec]
    base = env("BINANCE_BASE_URL", "https://api.binance.com")
    sym = symbol.upper().replace("/", "").replace("-", "")
    end = int(time.time() * 1000)
    start = end - days * 86_400_000
    out: list[dict] = []
    with _http() as h:
        cur = start
        while cur < end and len(out) < MAX_CANDLES:
            r = h.get(f"{base}/api/v3/klines", params={"symbol": sym, "interval": iv, "startTime": cur, "limit": 1000})
            if r.status_code == 400:
                raise RuntimeError(f"Binance: {r.json().get('msg', 'bad request')} (symbol like BTCUSDT)")
            if r.status_code in (403, 451):
                raise RuntimeError("Binance blocked this request from your region; set BINANCE_BASE_URL=https://data-api.binance.vision in .env")
            r.raise_for_status()
            rows = r.json()
            if not rows:
                break
            out += [{"t": int(k[0]), "o": float(k[1]), "h": float(k[2]), "l": float(k[3]), "c": float(k[4]),
                     "v": float(k[5])} for k in rows]
            cur = int(rows[-1][0]) + sec * 1000
            if len(rows) < 1000:
                break
    return out, {"name": sym, "assetClass": "crypto"}


# ---------------------------------------------------------------- Upstox
def _upstox_master(exchange: str) -> list[dict]:
    raw = _cached(f"https://assets.upstox.com/market-quote/instruments/exchange/{exchange}.json.gz",
                  f"upstox_{exchange}.json.gz")
    return json.loads(gzip.decompress(raw))


def upstox_resolve(symbol: str) -> dict:
    s = symbol.strip()
    if "|" in s:
        return {"instrument_key": s, "name": s, "lot_size": None, "segment": s.split("|")[0]}
    exch, _, sym = s.rpartition(":")
    exch = (exch or "NSE").upper()
    rows = _upstox_master(exch)
    su = sym.upper()
    pref = [f"{exch}_EQ", f"{exch}_INDEX", f"{exch}_FO", "MCX_FO"]
    hits = [r for r in rows if (r.get("trading_symbol") or "").upper() == su or (r.get("name") or "").upper() == su]
    if not hits:
        raise RuntimeError(f"Upstox: '{sym}' not found on {exch}. Use the trading symbol (INFY) or an instrument key.")
    hits.sort(key=lambda r: pref.index(r["segment"]) if r.get("segment") in pref else 9)
    return hits[0]


_masters: dict[str, tuple[float, list[dict]]] = {}


def upstox_master_cached(exchange: str) -> list[dict]:
    """The instrument master parsed once an hour (it's ~90k rows)."""
    hit = _masters.get(exchange)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    rows = _upstox_master(exchange)
    _masters[exchange] = (time.time(), rows)
    return rows


_chains: dict[tuple[str, str], tuple[float, list]] = {}


def upstox_option_chain(underlying_key: str, expiry_date: str) -> list[dict]:
    """Upstox v2 option chain (LTP, OI, previous OI, volume, bid/ask, IV and Greeks per strike). Needs a token."""
    tok = env("UPSTOX_ACCESS_TOKEN")
    if not tok:
        raise RuntimeError("The live option chain needs UPSTOX_ACCESS_TOKEN in backend/.env (Upstox developer app → "
                           "generate an access token; it expires daily). Expiries, lot sizes, chart analysis and "
                           "theta estimates work without it.")
    hit = _chains.get((underlying_key, expiry_date))
    if hit and time.time() - hit[0] < 15:
        return hit[1]
    with _http() as h:
        r = h.get("https://api.upstox.com/v2/option/chain",
                  params={"instrument_key": underlying_key, "expiry_date": expiry_date},
                  headers={"Accept": "application/json", "Authorization": f"Bearer {tok}"})
    if r.status_code == 401:
        raise RuntimeError("Upstox rejected the access token (they expire daily): generate a new one and update .env.")
    if r.status_code >= 400:
        raise RuntimeError(f"Upstox option chain error {r.status_code}: {r.text[:200]}")
    data = r.json().get("data") or []
    _chains[(underlying_key, expiry_date)] = (time.time(), data)
    return data


# ---------------------------------------------------------------- NSE website option chain
# The public option chain on nseindia.com (the same JSON the site's own page loads). NSE only serves it to a browser
# session, so the client first opens the option-chain page to get its cookies, and re-does that when they expire.
_NSE_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
_nse: dict = {"client": None, "t": 0.0}
_nse_cache: dict[tuple, tuple[float, Any]] = {}


def _nse_client(fresh: bool = False):
    import httpx

    if fresh or _nse["client"] is None or time.time() - _nse["t"] > 240:
        if _nse["client"] is not None:
            _nse["client"].close()
        c = httpx.Client(timeout=20, follow_redirects=True, headers={
            "User-Agent": _NSE_UA, "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.nseindia.com/option-chain"})
        c.get("https://www.nseindia.com/option-chain")
        _nse.update(client=c, t=time.time())
    return _nse["client"]


def _nse_get(path: str, params: dict) -> Any:
    key = (path, tuple(sorted(params.items())))
    hit = _nse_cache.get(key)
    if hit and time.time() - hit[0] < 15:
        return hit[1]
    for attempt in range(2):
        r = _nse_client(fresh=attempt > 0).get(f"https://www.nseindia.com/api/{path}", params=params)
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("application/json"):
            data = r.json()
            _nse_cache[key] = (time.time(), data)
            return data
    raise RuntimeError(f"NSE website refused the request ({r.status_code}). It blocks automated traffic at times; "
                       "try again in a minute, or set UPSTOX_ACCESS_TOKEN to use Upstox instead.")


NSE_INDEX_CSV = {"NIFTY 50": "ind_nifty50list.csv", "NIFTY BANK": "ind_niftybanklist.csv"}


def nse_index_constituents(index: str) -> list[str]:
    """The stocks in an NSE index ("NIFTY 50", "NIFTY BANK"), from NSE's published constituent list (CSV)."""
    import csv as _csv
    import httpx
    r = httpx.get(f"https://nsearchives.nseindia.com/content/indices/{NSE_INDEX_CSV[index]}", timeout=20,
                  follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                                                "(KHTML, like Gecko) Chrome/124 Safari/537.36",
                                                  "Accept": "text/csv,*/*"})
    r.raise_for_status()
    return [row["Symbol"].strip() for row in _csv.DictReader(io.StringIO(r.text)) if (row.get("Symbol") or "").strip()]


def nse_option_chain(symbol: str, expiry_date: str, index: bool) -> dict:
    """expiry_date YYYY-MM-DD. Returns NSE's {records: {data, underlyingValue, timestamp, ...}, filtered: ...}."""
    d = datetime.strptime(expiry_date, "%Y-%m-%d").strftime("%d-%b-%Y")
    return _nse_get("option-chain-v3", {"type": "Indices" if index else "Equity", "symbol": symbol.upper(), "expiry": d})


def _upstox(symbol: str, sec: int, days: int) -> tuple[list[dict], dict]:
    inst = upstox_resolve(symbol)
    key = inst["instrument_key"]
    unit, n = ("days", 1) if sec == 86400 else ("hours", sec // 3600) if sec >= 3600 else ("minutes", sec // 60)
    chunk = 3650 if unit == "days" else 28 if (unit == "minutes" and n <= 15) else 88
    headers = {"Accept": "application/json"}
    if env("UPSTOX_ACCESS_TOKEN"):
        headers["Authorization"] = f"Bearer {env('UPSTOX_ACCESS_TOKEN')}"
    from urllib.parse import quote

    k = quote(key, safe="")
    today = datetime.now(IST).date()
    start = today - timedelta(days=days)
    rows: list = []
    with _http() as h:
        to = today
        while to > start:
            frm = max(start, to - timedelta(days=chunk))
            r = h.get(f"https://api.upstox.com/v3/historical-candle/{k}/{unit}/{n}/{to.isoformat()}/{frm.isoformat()}",
                      headers=headers)
            if r.status_code >= 400:
                msg = (r.json().get("errors") or [{}])[0].get("message") if r.headers.get("content-type", "").startswith("application/json") else r.text[:200]
                if rows:  # older history not available: keep what we have
                    break
                raise RuntimeError(f"Upstox: {msg or r.status_code}")
            rows += r.json().get("data", {}).get("candles", [])
            to = frm - timedelta(days=1)
        if unit != "days":  # today's session is served by the intraday endpoint
            r = h.get(f"https://api.upstox.com/v3/historical-candle/intraday/{k}/{unit}/{n}", headers=headers)
            if r.status_code < 400:
                rows += r.json().get("data", {}).get("candles", [])
    out = [{"t": int(datetime.fromisoformat(c[0]).timestamp() * 1000), "o": float(c[1]), "h": float(c[2]),
            "l": float(c[3]), "c": float(c[4]), "v": float(c[5]) if len(c) > 5 and c[5] is not None else None,
            **({"oi": float(c[6])} if len(c) > 6 and c[6] else {})}   # futures / options carry open interest
           for c in rows]
    seg = inst.get("segment", "")
    ac = "index" if "INDEX" in seg else "futures" if seg.endswith("_FO") else "stock" if seg.endswith("_EQ") else "other"
    return out, {"name": inst.get("name") or symbol, "lotSize": inst.get("lot_size"), "assetClass": ac, "currency": "INR"}


# ---------------------------------------------------------------- Dhan
_DHAN_SEG = {("NSE", "E"): "NSE_EQ", ("BSE", "E"): "BSE_EQ", ("NSE", "D"): "NSE_FNO", ("BSE", "D"): "BSE_FNO",
             ("NSE", "I"): "IDX_I", ("BSE", "I"): "IDX_I", ("MCX", "M"): "MCX_COMM", ("NSE", "C"): "NSE_CURRENCY"}


def dhan_resolve(symbol: str) -> dict:
    s = symbol.strip()
    exch, _, sym = s.rpartition(":")
    exch = (exch or "NSE").upper()
    if sym.isdigit():  # NSE_EQ:1594 style
        seg = exch if "_" in exch else f"{exch}_EQ"
        return {"securityId": sym, "exchangeSegment": seg, "instrument": "INDEX" if seg == "IDX_I" else "EQUITY",
                "name": s, "lot": None}
    raw = _cached("https://images.dhan.co/api-data/api-scrip-master.csv", "dhan_scrip_master.csv")
    rows = csv.DictReader(io.StringIO(raw.decode("utf-8", errors="replace")))
    su = sym.upper()
    best = None
    for r in rows:
        if r["SEM_EXM_EXCH_ID"] != exch or r["SEM_TRADING_SYMBOL"].upper() != su:
            continue
        seg = _DHAN_SEG.get((r["SEM_EXM_EXCH_ID"], r["SEM_SEGMENT"]))
        if not seg:
            continue
        rank = {"NSE_EQ": 0, "BSE_EQ": 0, "IDX_I": 1}.get(seg, 2)
        if r.get("SEM_SERIES") not in ("EQ", "A", "B", "", None) and seg.endswith("_EQ"):
            rank += 1
        if best is None or rank < best[0]:
            best = (rank, r, seg)
    if not best:
        raise RuntimeError(f"Dhan: '{sym}' not found on {exch}")
    _, r, seg = best
    return {"securityId": r["SEM_SMST_SECURITY_ID"], "exchangeSegment": seg, "instrument": r["SEM_INSTRUMENT_NAME"],
            "name": r.get("SM_SYMBOL_NAME") or sym, "lot": float(r["SEM_LOT_UNITS"]) if r.get("SEM_LOT_UNITS") else None}


def _dhan(symbol: str, sec: int, days: int) -> tuple[list[dict], dict]:
    cid, tok = env("DHAN_CLIENT_ID"), env("DHAN_ACCESS_TOKEN")
    if not (cid and tok):
        raise RuntimeError("Dhan needs DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN in backend/.env")
    inst = dhan_resolve(symbol)
    headers = {"access-token": tok, "client-id": cid, "Content-Type": "application/json", "Accept": "application/json"}
    base = {"securityId": inst["securityId"], "exchangeSegment": inst["exchangeSegment"],
            "instrument": inst["instrument"], "oi": False}
    now = datetime.now(IST)
    start = now - timedelta(days=days)
    data: dict[str, list] = {k: [] for k in ("open", "high", "low", "close", "volume", "timestamp")}
    with _http() as h:
        if sec == 86400:
            body = {**base, "expiryCode": 0, "fromDate": start.strftime("%Y-%m-%d"),
                    "toDate": (now + timedelta(days=1)).strftime("%Y-%m-%d")}
            chunks = [("https://api.dhan.co/v2/charts/historical", body)]
        else:
            chunks, to = [], now
            while to > start:
                frm = max(start, to - timedelta(days=89))
                chunks.append(("https://api.dhan.co/v2/charts/intraday",
                               {**base, "interval": str(sec // 60), "fromDate": frm.strftime("%Y-%m-%d %H:%M:%S"),
                                "toDate": to.strftime("%Y-%m-%d %H:%M:%S")}))
                to = frm
        for url, body in chunks:
            r = h.post(url, headers=headers, json=body)
            if r.status_code in (401, 403):
                raise RuntimeError("Dhan rejected the credentials (token expired? regenerate it on web.dhan.co)")
            if r.status_code >= 400:
                raise RuntimeError(f"Dhan: {r.text[:200]}")
            j = r.json()
            for k in data:
                data[k] += j.get(k) or []
    out = [{"t": int(ts * 1000), "o": o, "h": hi, "l": lo, "c": c, "v": v}
           for o, hi, lo, c, v, ts in zip(data["open"], data["high"], data["low"], data["close"],
                                          data["volume"] or [None] * len(data["open"]), data["timestamp"])]
    seg = inst["exchangeSegment"]
    ac = "index" if seg == "IDX_I" else "futures" if "FNO" in seg or "COMM" in seg else "stock"
    return out, {"name": inst["name"], "lotSize": inst["lot"], "assetClass": ac, "currency": "INR"}


_FETCH = {"yahoo": _yahoo, "binance": _binance, "upstox": _upstox, "dhan": _dhan,
          "mt5": brokers.mt5_fetch, "oanda": brokers.oanda_fetch, "bybit": brokers.bybit_fetch,
          "okx": brokers.okx_fetch, "coinbase": brokers.coinbase_fetch, "kraken": brokers.kraken_fetch}


def fetch_candles(source: str, symbol: str, sec: int, days: int, include_forming: bool = False) -> tuple[list[dict], dict]:
    if source not in SOURCES:
        raise ValueError(f"Unknown source {source}")
    cfg = SOURCES[source]
    if sec not in cfg["intervals"]:
        raise ValueError(f"{cfg['name']} supports intervals {cfg['intervals']} (seconds)")
    # days 0: today only (Upstox: the intraday endpoint alone, one request), for live feeds that are up to date
    days = max(0 if source == "upstox" else 1, min(days, cfg["maxDays"][sec]))
    import httpx

    try:
        candles, meta = _FETCH[source](symbol.strip(), sec, days)
    except httpx.TransportError as e:
        raise RuntimeError(f"Could not reach {cfg['name']} ({e.__class__.__name__}). The service may be down or blocked "
                           "on your network or in your region.")
    now = int(time.time() * 1000)
    candles = _dedupe(candles)
    if not include_forming:
        candles = [c for c in candles if c["t"] + sec * 1000 <= now]  # drop the still-forming candle
    if not candles:
        raise RuntimeError(f"No candles returned for {symbol}")
    meta["days"] = days
    return candles, meta
