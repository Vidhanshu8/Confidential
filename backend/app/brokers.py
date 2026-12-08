"""Forex / CFD / crypto data sources beyond the Indian brokers.

  mt5       MetaTrader 5 terminal: Exness, Vantage, IC Markets, Pepperstone, XM, FTMO and any other MT5 broker.
            Reads history and contract specs from the terminal you are logged into. Read-only: this app never
            sends orders. Needs Windows, the MT5 terminal, and `pip install MetaTrader5`.
  oanda     OANDA v20 REST (forex, metals, indices CFDs). Free practice-account token in OANDA_API_TOKEN.
  bybit     Bybit v5 public market data (no key). Perpetuals by default; "spot:BTCUSDT" for spot.
  okx       OKX public market data (no key). Symbols like BTC-USDT or BTC-USDT-SWAP.
  coinbase  Coinbase Exchange public candles (no key). Symbols like BTC-USD.
  kraken    Kraken public OHLC (no key). Only the latest 720 candles per timeframe.

Each fetcher returns (candles oldest-first as {t ms, o, h, l, c, v}, meta).
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from .config import env

UTC = timezone.utc


def _http():
    import httpx

    return httpx.Client(timeout=60, follow_redirects=True, headers={"Accept": "application/json"})


def _crypto_meta(name: str) -> dict:
    return {"name": name, "assetClass": "crypto"}


# ---------------------------------------------------------------- MetaTrader 5
_mt5_lock = threading.Lock()          # the MT5 Python API is not thread-safe
_offset_cache: dict[str, Any] = {"value": None, "at": 0.0, "how": ""}


def mt5_module():
    try:
        import MetaTrader5 as mt5  # type: ignore
    except ImportError:
        raise RuntimeError("MetaTrader 5 support needs the package: .venv\\Scripts\\pip install MetaTrader5 "
                           "(Windows only, with the MT5 terminal installed)")
    return mt5


def _mt5_connect():
    mt5 = mt5_module()
    kw: dict[str, Any] = {}
    if env("MT5_PATH"):
        kw["path"] = env("MT5_PATH")
    if env("MT5_LOGIN"):
        kw.update(login=int(env("MT5_LOGIN")), password=env("MT5_PASSWORD"), server=env("MT5_SERVER"))
    if not mt5.initialize(**kw):
        raise RuntimeError(f"Could not connect to the MetaTrader 5 terminal ({mt5.last_error()}). Open MT5 and log in "
                           "to your broker account, or set MT5_PATH / MT5_LOGIN / MT5_PASSWORD / MT5_SERVER in backend/.env.")
    return mt5


def mt5_status() -> tuple[bool, str]:
    try:
        mt5_module()
    except RuntimeError as e:
        return False, str(e)
    with _mt5_lock:
        try:
            mt5 = _mt5_connect()
        except RuntimeError as e:
            return False, str(e)
        acc = mt5.account_info()
        term = mt5.terminal_info()
    if acc is None:
        return False, "MT5 terminal is running but not logged in to an account."
    who = getattr(term, "company", None) or getattr(acc, "company", "") or "broker"
    return True, f"Connected: {who} · server {acc.server} · account currency {acc.currency}. Read-only."


def mt5_server_offset(mt5) -> tuple[int, str]:
    """Seconds to subtract from MT5 bar times to get UTC. Brokers stamp bars in server time (Exness UTC+0,
    Vantage/IC Markets UTC+2/+3). Detected from the freshest quote in Market Watch; MT5_UTC_OFFSET_HOURS overrides."""
    if env("MT5_UTC_OFFSET_HOURS"):
        return int(float(env("MT5_UTC_OFFSET_HOURS")) * 3600), "set in .env"
    if _offset_cache["value"] is not None and time.time() - _offset_cache["at"] < 3600:
        return _offset_cache["value"], _offset_cache["how"]
    latest = 0
    for s in (mt5.symbols_get() or []):
        if not getattr(s, "visible", False):
            continue
        tick = mt5.symbol_info_tick(s.name)
        if tick is not None and tick.time > latest:
            latest = tick.time
    diff = latest - time.time()
    if latest and abs(diff) < 14 * 3600:
        off = int(round(diff / 1800) * 1800)
        how = f"detected UTC{off / 3600:+g}"
    else:  # market closed and no 24/7 symbol in Market Watch: assume UTC (Exness) until quotes resume
        off, how = 0, "assumed UTC (no live quote to detect the server time; set MT5_UTC_OFFSET_HOURS to be sure)"
    _offset_cache.update(value=off, at=time.time(), how=how)
    return off, how


def _mt5_asset_class(path: str) -> str:
    p = (path or "").lower()
    for key, ac in (("crypto", "crypto"), ("forex", "forex"), ("fx", "forex"), ("metal", "forex"), ("indic", "index"),
                    ("index", "index"), ("stock", "stock"), ("share", "stock"), ("energ", "futures"), ("commod", "futures")):
        if key in p:
            return ac
    return "other"


def mt5_fetch(symbol: str, sec: int, days: int) -> tuple[list[dict], dict]:
    with _mt5_lock:
        mt5 = _mt5_connect()
        tf = {60: mt5.TIMEFRAME_M1, 300: mt5.TIMEFRAME_M5, 900: mt5.TIMEFRAME_M15, 1800: mt5.TIMEFRAME_M30,
              3600: mt5.TIMEFRAME_H1, 14400: mt5.TIMEFRAME_H4, 86400: mt5.TIMEFRAME_D1}[sec]
        info = mt5.symbol_info(symbol)
        if info is None:
            near = [s.name for s in (mt5.symbols_get(f"*{symbol[:6]}*") or [])][:8]
            hint = f" Similar: {', '.join(near)}." if near else ""
            raise RuntimeError(f"MT5: symbol '{symbol}' not found at this broker. Use the exact Market Watch name "
                               f"(Exness adds suffixes like EURUSDm).{hint}")
        if not info.visible:
            mt5.symbol_select(symbol, True)
        count = min(100_000, int(days * 86400 / sec) + 10)
        rates = mt5.copy_rates_from_pos(symbol, tf, 0, count)
        if rates is None or len(rates) == 0:
            raise RuntimeError(f"MT5 returned no bars for {symbol} ({mt5.last_error()}). Open its chart once so the "
                               "terminal downloads history, or raise Tools > Options > Charts > Max bars.")
        off, how = mt5_server_offset(mt5)
        acc = mt5.account_info()
    out = []
    for r in rates:
        real = float(r["real_volume"]) if "real_volume" in _fields(r) else 0.0
        out.append({"t": (int(r["time"]) - off) * 1000, "o": float(r["open"]), "h": float(r["high"]),
                    "l": float(r["low"]), "c": float(r["close"]), "v": real or float(r["tick_volume"])})
    tick_size = float(info.trade_tick_size or 0)
    mult = float(info.trade_tick_value) / tick_size if tick_size and info.trade_tick_value else float(info.trade_contract_size or 1)
    spec = {"assetClass": _mt5_asset_class(getattr(info, "path", "")), "lotSize": float(info.volume_step or 0.01),
            "minQty": float(info.volume_min or info.volume_step or 0.01), "multiplier": round(mult, 6)}
    # trading cost: half the current spread per side, as a % of price (commission accounts: add it in Setup)
    point, spread, px = getattr(info, "point", 0) or 0, getattr(info, "spread", 0) or 0, out[-1]["c"] if out else 0
    if point and spread and px:
        spec["feePct"] = round(spread * point / px / 2 * 100, 5)
    acc_ccy = getattr(acc, "currency", "") if acc else ""
    return out, {"name": getattr(info, "description", None) or symbol, "assetClass": spec["assetClass"], "spec": spec,
                 "currency": getattr(info, "currency_profit", None),
                 "note": f"Quantities are in lots (step {spec['lotSize']:g}, min {spec['minQty']:g}); point value "
                         f"{mult:,.4g} {acc_ccy} per 1.0 price move per lot, from the broker. Server time {how}."}


def _fields(r) -> tuple:
    names = getattr(getattr(r, "dtype", None), "names", None)
    return tuple(names) if names else tuple(r.keys()) if isinstance(r, dict) else ()


# ---------------------------------------------------------------- OANDA
_OANDA_TF = {60: "M1", 300: "M5", 900: "M15", 1800: "M30", 3600: "H1", 14400: "H4", 86400: "D"}


def oanda_instrument(symbol: str) -> str:
    s = symbol.upper().replace("/", "_").replace("-", "_").strip()
    if "_" not in s and len(s) == 6:
        s = f"{s[:3]}_{s[3:]}"
    return s


def oanda_fetch(symbol: str, sec: int, days: int) -> tuple[list[dict], dict]:
    tok = env("OANDA_API_TOKEN")
    if not tok:
        raise RuntimeError("OANDA needs OANDA_API_TOKEN in backend/.env (free with a practice account)")
    base = "https://api-fxtrade.oanda.com" if env("OANDA_ENV", "practice").lower() == "live" else "https://api-fxpractice.oanda.com"
    inst = oanda_instrument(symbol)
    start = datetime.now(UTC) - timedelta(days=days)
    out: list[dict] = []
    with _http() as h:
        frm = start
        while True:
            r = h.get(f"{base}/v3/instruments/{inst}/candles", headers={"Authorization": f"Bearer {tok}"},
                      params={"granularity": _OANDA_TF[sec], "price": "M", "count": 5000,
                              "from": frm.strftime("%Y-%m-%dT%H:%M:%SZ"), "dailyAlignment": 0, "alignmentTimezone": "UTC"})
            if r.status_code == 401:
                raise RuntimeError("OANDA rejected the token (practice vs live? set OANDA_ENV)")
            if r.status_code >= 400:
                raise RuntimeError(f"OANDA: {r.json().get('errorMessage', r.text[:200])}")
            cs = [c for c in r.json().get("candles", []) if c.get("complete")]
            # OANDA times carry nanoseconds ("2026-01-02T03:04:05.000000000Z"); seconds are enough
            out += [{"t": int(datetime.fromisoformat(c["time"][:19] + "+00:00").timestamp() * 1000),
                     "o": float(c["mid"]["o"]), "h": float(c["mid"]["h"]), "l": float(c["mid"]["l"]),
                     "c": float(c["mid"]["c"]), "v": float(c.get("volume") or 0)} for c in cs]
            if len(cs) < 4000 or len(out) >= 100_000:
                break
            frm = datetime.fromtimestamp(out[-1]["t"] / 1000 + sec, UTC)
    ac = "forex" if len(inst) == 7 or inst.startswith(("XAU", "XAG")) else "index"
    return out, {"name": inst.replace("_", "/"), "assetClass": ac}


# ---------------------------------------------------------------- Bybit
def bybit_fetch(symbol: str, sec: int, days: int) -> tuple[list[dict], dict]:
    cat, _, sym = symbol.rpartition(":")
    cat = (cat or "linear").lower()
    sym = sym.upper().replace("/", "").replace("-", "")
    iv = {60: "1", 300: "5", 900: "15", 1800: "30", 3600: "60", 14400: "240", 86400: "D"}[sec]
    start = int((time.time() - days * 86400) * 1000)
    end = int(time.time() * 1000)
    rows: list = []
    with _http() as h:
        while end > start and len(rows) < 100_000:
            r = h.get("https://api.bybit.com/v5/market/kline",
                      params={"category": cat, "symbol": sym, "interval": iv, "start": start, "end": end, "limit": 1000})
            if r.status_code in (403, 451):
                raise RuntimeError("Bybit blocked this request from your region")
            j = r.json()
            if j.get("retCode"):
                raise RuntimeError(f"Bybit: {j.get('retMsg')} (symbol like BTCUSDT; spot:BTCUSDT for spot)")
            lst = j.get("result", {}).get("list", [])
            if not lst:
                break
            rows += lst
            end = int(lst[-1][0]) - 1  # newest first; continue before the oldest one
            if len(lst) < 1000:
                break
    out = [{"t": int(k[0]), "o": float(k[1]), "h": float(k[2]), "l": float(k[3]), "c": float(k[4]), "v": float(k[5])}
           for k in rows]
    return out, _crypto_meta(f"{sym} ({'perp' if cat == 'linear' else cat})")


# ---------------------------------------------------------------- OKX
def okx_fetch(symbol: str, sec: int, days: int) -> tuple[list[dict], dict]:
    inst = symbol.upper().replace("/", "-")
    if "-" not in inst and inst.endswith(("USDT", "USDC")):
        inst = f"{inst[:-4]}-{inst[-4:]}"
    bar = {60: "1m", 300: "5m", 900: "15m", 1800: "30m", 3600: "1H", 14400: "4H", 86400: "1Dutc"}[sec]
    start = int((time.time() - days * 86400) * 1000)
    rows: list = []
    after: Optional[int] = None
    with _http() as h:
        while len(rows) < 50_000:
            p: dict[str, Any] = {"instId": inst, "bar": bar, "limit": 100}
            if after:
                p["after"] = after
            r = h.get(f"{env('OKX_BASE_URL', 'https://www.okx.com')}/api/v5/market/history-candles", params=p)
            j = r.json()
            if j.get("code") not in ("0", 0):
                raise RuntimeError(f"OKX: {j.get('msg')} (symbol like BTC-USDT or BTC-USDT-SWAP)")
            data = j.get("data", [])
            if not data:
                break
            rows += data
            after = int(data[-1][0])
            if after <= start or len(data) < 100:
                break
            time.sleep(0.11)  # public limit: 20 requests / 2 s
    out = [{"t": int(k[0]), "o": float(k[1]), "h": float(k[2]), "l": float(k[3]), "c": float(k[4]), "v": float(k[5])}
           for k in rows if int(k[0]) >= start and (len(k) < 9 or k[8] == "1")]
    return out, _crypto_meta(inst)


# ---------------------------------------------------------------- Coinbase Exchange
def coinbase_fetch(symbol: str, sec: int, days: int) -> tuple[list[dict], dict]:
    prod = symbol.upper().replace("/", "-")
    if "-" not in prod and len(prod) in (6, 7):
        prod = f"{prod[:3]}-{prod[3:]}"
    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    rows: list = []
    with _http() as h:
        while end > start and len(rows) < 50_000:
            frm = max(start, end - timedelta(seconds=sec * 300))
            r = h.get(f"https://api.exchange.coinbase.com/products/{prod}/candles",
                      params={"granularity": sec, "start": frm.isoformat(), "end": end.isoformat()},
                      headers={"User-Agent": "TradeSignalAssistant/2.0"})
            if r.status_code >= 400:
                raise RuntimeError(f"Coinbase: {r.json().get('message', r.status_code)} (symbol like BTC-USD)")
            data = r.json()
            if not data and rows:
                break
            rows += data
            end = frm
            time.sleep(0.12)  # public limit ~10 req/s
    out = [{"t": int(k[0]) * 1000, "o": float(k[3]), "h": float(k[2]), "l": float(k[1]), "c": float(k[4]), "v": float(k[5])}
           for k in rows]
    return out, _crypto_meta(prod)


# ---------------------------------------------------------------- Kraken
def kraken_fetch(symbol: str, sec: int, days: int) -> tuple[list[dict], dict]:
    pair = symbol.upper().replace("/", "").replace("-", "")
    with _http() as h:
        r = h.get("https://api.kraken.com/0/public/OHLC", params={"pair": pair, "interval": sec // 60})
        j = r.json()
    if j.get("error"):
        raise RuntimeError(f"Kraken: {', '.join(j['error'])} (symbol like XBTUSD, ETHUSD)")
    res = j.get("result", {})
    key = next((k for k in res if k != "last"), None)
    rows = res.get(key, []) if key else []
    since = (time.time() - days * 86400) * 1000
    out = [{"t": int(k[0]) * 1000, "o": float(k[1]), "h": float(k[2]), "l": float(k[3]), "c": float(k[4]), "v": float(k[6])}
           for k in rows if int(k[0]) * 1000 >= since]
    return out, _crypto_meta(key or pair)
