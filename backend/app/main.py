"""Trade Signal Assistant backend.

Receives candles (and optional volume / order-book snapshots) collected by the Chrome extension from any
trading site, or imported from CSV. Stores them in SQLite, runs multi-timeframe SMC/ICT + indicator analysis,
sizes positions against the user's account and risk rules, and keeps two journals:
  * plan journal: every setup the engine proposes, auto-graded win/loss (measures the model)
  * trader journal: trades the user actually took, with emotions and mistakes (measures the trader)
No external market-data APIs are used, and nothing here places orders.

Run:  uvicorn app.main:app --reload --port 8000
"""
from __future__ import annotations

import base64
import copy
import csv
import io
import json
import os
import threading
import statistics
import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field, model_validator

from . import config  # noqa: F401  (loads backend/.env before anything reads the environment)
from . import context, db, econcal, feeds, invest_extra, jobs, live, marketdata, newsreact, orderflow, practice
from . import auth, backfill
from . import adapt, forward, india, indialock, intraday, invest_timing, marketwatch, ml, notify, nsewatch, oichain, optfwd, options as opt, paper, patterns, review, scanner, spreads, stability, validate
from .clean import WIN as CLEAN_WIN, clean_candles, filter_incoming
from .guard import GUARD_DEFAULTS, circuit, default_fee, gap_risk, market_kind, opts_for
from .analysis import Settings, analyze, backtest, compute_series, score_at
from .mtf import rel_volume_series, tf_label
from .orderbook import metrics as book_metrics
from .topdown import ICT_W, build_topdown, early_exit
from .plan import (CONSIDER_SCORE, TAKE_SCORE, build_plan, closed_resample, evaluate_outcome, evaluate_with_partial,
                   journal_stats, replay)
from .risk import EMOTIONS, RULE_DEFAULTS, desk_status, exposure_check, legs, trader_stats
from .smc import kill_zone
from . import fundamentals as fa
from .providers import fetch as provider_fetch, parse_screener_xlsx, provider_status
from .sizing import ACCOUNT_DEFAULTS, RISK_PRESETS, SPEC_DEFAULTS, account_outlook, position_size

_DOCS = not auth.enabled()   # with login on, don't publish the API description at /docs or /openapi.json
app = FastAPI(title="Trade Signal Assistant", version="2.0.0",
              docs_url="/docs" if _DOCS else None, redoc_url="/redoc" if _DOCS else None,
              openapi_url="/openapi.json" if _DOCS else None)


@app.middleware("http")
async def _require_login(request, call_next):
    """With login on (TSA_PASSWORD set), every /api call needs a valid session token.
    Registered before CORS so CORS wraps it and the extension can read the 401."""
    if auth.needs_auth(request.method, request.url.path) and not auth.is_authed(request):
        return JSONResponse({"detail": "Sign in required"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^(http://(localhost|127\.0\.0\.1)(:\d+)?|chrome-extension://.*)$",
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def _no_index(request, call_next):
    """Private app: every response tells search engines not to index it or follow its links."""
    resp = await call_next(request)
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/auth/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/robots.txt", response_class=PlainTextResponse, include_in_schema=False)
def robots_txt():
    return "User-agent: *\nDisallow: /\n"


@app.on_event("startup")
def _start_live_feeds():
    if not auth.enabled():
        print("login: OFF (no TSA_PASSWORD in backend/.env). Set it before exposing the app beyond this PC.")
    for p in auth.problems():
        print("login:", p)
    if os.environ.get("TSA_AUTO_UPDATE", "1") != "0":
        feeds.start(lambda iid: _refresh(iid))
        orderflow.start_sampler(lambda: [(i, db.get_spec(i)) for i in db.list_instruments()])
        if os.environ.get("TSA_OI_POLL", "1") != "0":
            oichain.start(_oi_targets, _oi_fetch,
                          _opt_forward_tick if os.environ.get("TSA_OPT_FORWARD", "1") != "0" else None)
        nsewatch.start(_nse_ensure, get_account)     # NIFTY 50 + NIFTY BANK stocks: analysed live, alerts on setups
        marketwatch.start(_market_ensure, get_account)   # crypto, gold, forex: the same, around the clock
        if os.environ.get("TSA_INVEST_TIMING", "1") != "0":
            threading.Thread(target=_invest_watch_loop, name="invest-watch", daemon=True).start()


@app.on_event("shutdown")
def _stop_live_feeds():
    feeds.stop()
    orderflow.stop_sampler()
    oichain.stop()
    nsewatch.stop()
    marketwatch.stop()
    _invest_stop.set()


def _nse_ensure(sym: str) -> dict:
    """An NSE stock as a live 1m instrument (the same one its options page uses)."""
    return _opt_underlying(_opt_meta(sym), sym)


def _market_ensure(source: str, symbol: str, days: int, label: str) -> dict:
    """A crypto / metals / forex market as a live 1m instrument (history loaded, feed on)."""
    r = history_fetch(HistoryFetch(source=source, symbol=symbol, candleSec=60, days=days, label=label))
    return db.get_instrument(r["instrumentId"])


@app.get("/api/marketwatch")
def marketwatch_status():
    return marketwatch.status()


@app.post("/api/marketwatch/sync")
def marketwatch_sync():
    """Apply the on/off switch and load any missing markets now (in the background)."""
    threading.Thread(target=marketwatch.sync, args=(_market_ensure, get_account), daemon=True).start()
    return marketwatch.status()


@app.get("/api/nsewatch")
def nsewatch_status():
    return nsewatch.status()


@app.post("/api/nsewatch/sync")
def nsewatch_sync():
    """Apply the on/off switch and load any missing stocks now (in the background)."""
    threading.Thread(target=nsewatch.sync, args=(_nse_ensure, get_account), daemon=True).start()
    return nsewatch.status()


BOOK_MAX_AGE_MS = 120_000
ANALYSIS_CANDLES = 20_000


# ---------- models ----------
class Candle(BaseModel):
    t: int
    o: float
    h: float
    l: float
    c: float
    v: Optional[float] = None


class IngestRequest(BaseModel):
    key: str = Field(min_length=1, max_length=1000)
    label: str = Field(max_length=200)
    host: str = Field(max_length=300)
    url: Optional[str] = Field(default=None, max_length=2000)
    candleSec: int = Field(ge=1, le=86400)
    candles: list[Candle] = Field(default_factory=list, max_length=1000)
    reset: bool = False


class OrderBookRequest(BaseModel):
    key: str
    t: Optional[int] = None
    bids: list[list[float]] = Field(max_length=200)
    asks: list[list[float]] = Field(max_length=200)


class ImportRequest(BaseModel):
    label: str = Field(min_length=1, max_length=200)
    csv: str = Field(max_length=20_000_000)
    candleSec: Optional[int] = Field(default=None, ge=1, le=86400 * 7)
    instrumentId: Optional[int] = None  # append to an existing instrument instead of creating one


class SettingsModel(BaseModel):
    emaFast: int = Field(9, ge=2, le=200)
    emaSlow: int = Field(21, ge=3, le=400)
    rsiPeriod: int = Field(14, ge=2, le=100)
    rsiLow: float = Field(30, ge=1, le=99)
    rsiHigh: float = Field(70, ge=1, le=99)

    @model_validator(mode="after")
    def check(self):
        if self.emaFast >= self.emaSlow:
            raise ValueError("emaFast must be smaller than emaSlow")
        if self.rsiLow >= self.rsiHigh:
            raise ValueError("rsiLow must be smaller than rsiHigh")
        return self


class AccountModel(BaseModel):
    balance: float = Field(0, ge=0)
    currency: str = Field("USD", max_length=10)
    riskAppetite: Literal["conservative", "moderate", "aggressive", "custom"] = "moderate"
    riskPct: float = Field(1.0, gt=0, le=10)
    maxDailyLossPct: float = Field(3.0, gt=0, le=50)
    maxOpenTrades: int = Field(3, ge=1, le=50)
    minRR: float = Field(3.0, ge=0.5, le=20)
    monthlyTargetPct: float = Field(5.0, ge=0, le=1000)
    expectedWinRatePct: float = Field(45, gt=0, lt=100)
    tradesPerMonth: int = Field(20, ge=1, le=2000)
    leverage: float = Field(1.0, ge=1, le=500)
    maxPositionPct: float = Field(100.0, gt=0, le=100)
    feePct: float = Field(0.05, ge=0, le=5)
    maxTradesPerDay: int = Field(RULE_DEFAULTS["maxTradesPerDay"], ge=1, le=200)
    cooldownAfterLosses: int = Field(RULE_DEFAULTS["cooldownAfterLosses"], ge=1, le=20)
    cooldownMinutes: int = Field(RULE_DEFAULTS["cooldownMinutes"], ge=0, le=1440)
    maxOpenRiskPct: float = Field(RULE_DEFAULTS["maxOpenRiskPct"], gt=0, le=100)
    maxCurrencyRiskPct: float = Field(RULE_DEFAULTS["maxCurrencyRiskPct"], gt=0, le=100)
    revengeMinutes: int = Field(RULE_DEFAULTS["revengeMinutes"], ge=0, le=1440)
    sizeUpAfterLossX: float = Field(RULE_DEFAULTS["sizeUpAfterLossX"], ge=1, le=10)
    overtradeCount: int = Field(RULE_DEFAULTS["overtradeCount"], ge=2, le=100)
    overtradeWindowMin: int = Field(RULE_DEFAULTS["overtradeWindowMin"], ge=5, le=1440)
    tiltLockMinutes: int = Field(RULE_DEFAULTS["tiltLockMinutes"], ge=0, le=2880)
    drawdownThrottle1Pct: float = Field(RULE_DEFAULTS["drawdownThrottle1Pct"], gt=0, le=100)
    drawdownThrottle2Pct: float = Field(RULE_DEFAULTS["drawdownThrottle2Pct"], gt=0, le=100)
    stopBufferAtr: float = Field(GUARD_DEFAULTS["stopBufferAtr"], ge=0, le=3)
    spikeGuard: bool = True
    minTurnoverUsd: float = Field(GUARD_DEFAULTS["minTurnoverUsd"], ge=0)
    minTurnoverInr: float = Field(GUARD_DEFAULTS["minTurnoverInr"], ge=0)
    maxSpreadX: float = Field(GUARD_DEFAULTS["maxSpreadX"], ge=1, le=50)
    forwardTest: bool = True                    # live shadow-trade test of stop/exit variants (no orders)
    exitStyle: Literal["managed", "target"] = "managed"   # how the plan tells you to exit
    adaptive: bool = True                       # let live shadow-trade results tune stops, exits and weights
    planMinTfSec: int = Field(300, ge=60, le=14400)   # plans use closed candles of at least this timeframe
    confirmCandles: int = Field(2, ge=1, le=5)        # closes a new setup must survive before it is shown
    engine: Literal["topdown", "classic"] = "topdown"  # topdown: bias -> levels -> confirm -> entry (role TFs below)
    tfBias: int = Field(14400, ge=60, le=86400)
    tfLevels: int = Field(900, ge=60, le=14400)
    tfConfirm: int = Field(300, ge=60, le=3600)
    tfEntry: int = Field(60, ge=60, le=900)
    # Indian stocks / indices trade one 9:15-15:30 session, so their top-down read runs on intraday timeframes
    # (candles anchored to 9:15): a 4h bias barely moves within the day and blocks most intraday setups.
    tfBiasIndia: int = Field(900, ge=60, le=86400)
    tfLevelsIndia: int = Field(300, ge=60, le=14400)
    tfConfirmIndia: int = Field(180, ge=60, le=3600)
    tfEntryIndia: int = Field(60, ge=60, le=900)
    # Trading tab, Indian stocks / indices: intraday only. Entries between these IST minutes of the day, everything
    # closed at indiaExitMin (setups, forward test, terminal stock trades). Swing ideas live on the Investing tab.
    indiaIntraday: bool = True
    indiaFromMin: int = Field(9 * 60 + 25, ge=9 * 60 + 15, le=15 * 60 + 30)
    indiaToMin: int = Field(14 * 60 + 45, ge=9 * 60 + 15, le=15 * 60 + 30)
    indiaExitMin: int = Field(15 * 60 + 15, ge=9 * 60 + 15, le=15 * 60 + 30)
    topdownStop: Literal["swing", "structure"] = "swing"  # swing: under the 1m pullback; structure: beyond the 15m extreme
    indiaEntry: Literal["market", "range"] = "market"  # India index options: market entry, or range sweep / breakout retest
    optionsIntraday: bool = True                # terminal option trades are closed at 15:15 IST
    nseWatch: bool = True                       # keep analysing the NIFTY 50 + NIFTY BANK stocks live
    marketWatch: bool = True                    # keep BTC, ETH, gold, silver, EURUSD, GBPUSD, USDJPY loaded live
    tgEnabled: bool = True                      # phone alerts through Telegram (when the bot is set up)
    tgChart: bool = True                        # crypto / forex / metals / stocks setups
    tgIndia: bool = True                        # India index-options calls
    tgConsider: bool = True                     # also CONSIDER setups (else TAKE only)
    tgExits: bool = True                        # setup ends: target, stop, exit, invalidated
    tgInvest: bool = True                       # Investing: a stock newly in its long-term buy zone (daily, 16:00 IST)
    newsGate: bool = True                       # block sizing around high-impact releases
    newsBeforeMin: int = Field(30, ge=0, le=720)
    newsAfterMin: int = Field(15, ge=0, le=720)


class SpecModel(BaseModel):
    assetClass: Literal["stock", "futures", "options", "forex", "crypto", "index", "other"] = "other"
    lotSize: float = Field(1.0, gt=0)
    multiplier: float = Field(1.0, gt=0)
    minQty: Optional[float] = Field(None, gt=0)
    feePct: Optional[float] = Field(None, ge=0, le=5)
    newsCurrencies: Optional[list[str]] = Field(None, max_length=9)  # override auto-detected calendar currencies
    stopBufferAtr: Optional[float] = Field(None, ge=0, le=3)  # per-instrument stop buffer; account default if empty
    autoUpdate: bool = True                     # live feed for instruments loaded from a data source
    feed: Optional[dict] = None                 # {"source", "symbol"} set by /api/history/fetch


class SizeRequest(BaseModel):
    instrumentId: Optional[int] = None
    direction: Literal["LONG", "SHORT"]
    entry: float = Field(gt=0)
    stop: float = Field(gt=0)
    targets: list[Optional[float]] = Field(default_factory=list, max_length=5)
    riskPct: Optional[float] = Field(None, gt=0, le=10)
    # pre-trade psychology / context
    emotion: Optional[str] = None
    confidence: Optional[int] = Field(None, ge=1, le=5)
    newsSoon: bool = False
    planVerdict: Optional[str] = None


class TradeOpen(BaseModel):
    instrumentId: Optional[int] = None
    label: str = Field(min_length=1, max_length=200)
    direction: Literal["LONG", "SHORT"]
    entry: float = Field(gt=0)
    stop: float = Field(gt=0)
    target: Optional[float] = Field(None, gt=0)
    qty: float = Field(gt=0)
    planScore: Optional[int] = None
    planVerdict: Optional[str] = None
    emotion: str
    confidence: int = Field(3, ge=1, le=5)
    followedPlan: bool = True
    setup: Optional[str] = Field(None, max_length=100)
    notes: Optional[str] = Field(None, max_length=4000)
    openedT: Optional[int] = None


class TradeClose(BaseModel):
    exit: float = Field(gt=0)
    closedT: Optional[int] = None
    emotionAfter: Optional[str] = None
    mistakes: list[str] = Field(default_factory=list, max_length=20)
    lessons: Optional[str] = Field(None, max_length=4000)
    followedPlan: Optional[bool] = None


# ---------- helpers ----------
def now_ms() -> int:
    return int(time.time() * 1000)


def current_settings() -> Settings:
    return Settings.from_dict(db.get_settings())


NEWS_DEFAULTS = {"newsGate": True, "newsBeforeMin": 30, "newsAfterMin": 15, "forwardTest": True, "exitStyle": "managed",
                 "adaptive": True, "planMinTfSec": 300, "confirmCandles": 2,
                 "engine": "topdown", "tfBias": 14400, "tfLevels": 900, "tfConfirm": 300, "tfEntry": 60,
                 "tfBiasIndia": 900, "tfLevelsIndia": 300, "tfConfirmIndia": 180, "tfEntryIndia": 60,
                 "indiaIntraday": True, "indiaFromMin": 565, "indiaToMin": 885, "indiaExitMin": 915,
                 "topdownStop": "swing", "indiaEntry": "market", "optionsIntraday": True,
                 "nseWatch": True, "marketWatch": True, "tgEnabled": True, "tgChart": True, "tgIndia": True, "tgConsider": True, "tgExits": True,
                 "tgInvest": True}


# One account per currency (USD for crypto, metals, forex and US markets; INR for Indian stocks, indices and options):
# its own balance, peak, leverage and risk %, so P&L in different currencies never mixes. Everything else (risk rules,
# engine, minimum R:R ...) is shared. kv "account" keeps the shared settings and the default currency.
SUB_KEYS = ("balance", "peakBalance", "leverage", "riskPct")
CURRENCIES = ("USD", "INR")


def accounts() -> dict:
    a = db.kv_get("accounts")
    if a is None:     # first run after the split: the single account becomes the one in its currency
        base = {**ACCOUNT_DEFAULTS, **(db.kv_get("account") or {})}
        ccy = (base.get("currency") or "USD").upper()
        a = {ccy: {k: base.get(k) for k in SUB_KEYS}} if float(base.get("balance") or 0) > 0 else {}
        db.kv_set("accounts", a)
    return a


def set_sub(ccy: str, **fields) -> dict:
    a = accounts()
    sub = {**a.get(ccy.upper(), {}), **{k: v for k, v in fields.items() if k in SUB_KEYS and v is not None}}
    sub["peakBalance"] = max(float(sub.get("peakBalance") or 0), float(sub.get("balance") or 0))
    a[ccy.upper()] = sub
    db.kv_set("accounts", a)
    return sub


def get_account(ccy: Optional[str] = None) -> dict:
    """Shared settings + the account in ccy (default: the default currency). No account in ccy = balance 0."""
    acc = {**ACCOUNT_DEFAULTS, **RULE_DEFAULTS, **GUARD_DEFAULTS, **NEWS_DEFAULTS, **(db.kv_get("account") or {})}
    c = (ccy or acc.get("currency") or "USD").upper()
    sub = accounts().get(c)
    if sub:
        acc.update({k: v for k, v in sub.items() if v is not None})
    elif ccy:
        acc.update(balance=0.0, peakBalance=0.0)
    acc["currency"] = c
    return acc


def ml_kind(instrument_id: int) -> str:
    """The market a shadow trade was on, as the filter model sees it."""
    inst = db.get_instrument(instrument_id)
    if not inst:
        return "other"
    k = market_kind(inst_text(inst), spec_of(inst))
    return "india" if k.startswith("india") else k


def ml_chart_view(inst: dict, p: dict) -> Optional[dict]:
    if not p or not p.get("direction") or p.get("entry") is None or p.get("stop") is None:
        return None
    risk = abs(p["entry"] - p["stop"])
    rr = abs((p.get("target") or p["entry"]) - p["entry"]) / risk if risk else None
    f = ml.chart_features({c["key"]: c["ok"] for c in p.get("checks") or []}, p.get("score"), rr, now_ms(),
                          ml_kind(inst["id"]), p["direction"])
    return ml.panel("chart", f, lambda: ml.chart_rows(ml_kind))


# ---------- phone alerts (Telegram): new setups and their ends, once each. Never blocks the analysis.
def notify_plan(inst: dict, p: dict) -> None:
    try:
        acc = get_account()
        if not acc.get("tgEnabled", True) or not notify.configured():
            return
        lk = p.get("lock") or {}
        ok_verdicts = ("TAKE", "CONSIDER") if acc.get("tgConsider", True) else ("TAKE",)
        if lk.get("status") == "new" and p.get("verdict") in ok_verdicts and p.get("direction") and acc.get("tgChart", True):
            sym = nsewatch.symbol_of(spec_of(inst))
            notify.once(f"setup:{inst['id']}:{lk.get('since')}:{p['direction']}",
                        notify.chart_setup(sym + " (NSE)" if sym else inst["label"], p, plan_size(inst, p),
                                           ml_chart_view(inst, p),
                                           paper.record_for(db.paper_list(status="closed", limit=2000), setup_name(p)),
                                           _stock_option_lines(sym) if sym else None))
        elif lk.get("status") == "active" and lk.get("tp1Hit") and acc.get("tgExits", True):
            notify.once(f"tp1:{inst['id']}:{lk.get('since')}", notify.tp1_hit(inst["label"], p))
        elif lk.get("status") in notify.ENDS and lk.get("status") not in ("new", "active") and acc.get("tgExits", True):
            # Keyed on the setup's level, not the text: "stopped but still valid" counts down the candles left in
            # its reason, which would otherwise send the same alert again every candle.
            what = lk.get("structure") if lk.get("status") in ("stopped-valid", "hunted") else lk.get("reason")
            notify.once(f"end:{inst['id']}:{lk['status']}:{lk.get('direction')}:{what}",
                        notify.setup_end(inst["label"], lk))
    except Exception as e:      # an alert must never break the analysis
        print(f"telegram alert error ({inst.get('label')}): {e}")


def _stock_option_lines(sym: str) -> list[str]:
    """The option to buy for a stock setup, from its live chain (best effort: an empty list if the chain fails)."""
    try:
        a = options_analysis(sym)
    except Exception:
        return []
    m = a.get("menu") or {}
    pick = m.get("pick") or {}
    cards = [c for c in m.get("buy") or [] if c.get("label") == pick.get("label")] or (m.get("buy") or [])[:1]
    out = [f"<b>Option ({notify.e(a['expiry']['date'])}, lot {a.get('lotSize')})</b>"]
    for c in cards:
        out.append(f"BUY {notify.e(sym)} {notify.e(c['label'])} ({notify.e(c['tag'])}): ₹{notify.f(c['entryZone'][0])}–"
                   f"{notify.f(c['entryZone'][1])} · SL ₹{notify.f(c['stop'])} · T1 ₹{notify.f(c['tp1'])} / "
                   f"T2 ₹{notify.f(c['tp2'])} · {c['rr2']:.1f}R · {c.get('lots') or '–'} lot(s)"
                   + ("" if c.get("liquid", True) else f" ▲ {notify.e(c.get('illiquid'))}"))
    if pick.get("why"):
        out.append(f"Why this strike: {notify.e(pick['why'])}")
    return out if len(out) > 1 else []


def notify_india(a: dict) -> None:
    try:
        acc = get_account()
        ib = a.get("indexBias")
        if not ib or not acc.get("tgEnabled", True) or not acc.get("tgIndia", True) or not notify.configured():
            return
        ip, lk = ib.get("plan") or {}, ib.get("lock") or {}
        day = datetime.now(opt.IST).strftime("%Y-%m-%d")
        if a["verdict"] == "TRADE" and ip.get("direction"):
            notify.once(f"india:{a['symbol']}:{day}:{ip['direction']}:{round(ip.get('entry') or 0)}:{round(ip.get('stop') or 0)}",
                        notify.india_trade(a))
        elif a["verdict"] == "SELL (walled)":
            w = (a.get("flow") or {}).get("walled") or {}
            notify.once(f"india-sell:{a['symbol']}:{day}:{w.get('support')}:{w.get('resistance')}", notify.india_trade(a))
        elif lk.get("status") in notify.ENDS and lk.get("status") not in ("new", "active") and acc.get("tgExits", True):
            notify.once(f"india-end:{a['symbol']}:{day}:{lk['status']}:{lk.get('direction')}:{lk.get('reason')}",
                        notify.setup_end(f"{a['symbol']} options", lk))
    except Exception as e:
        print(f"telegram alert error ({a.get('symbol')}): {e}")


@app.get("/api/telegram")
def telegram_status():
    return notify.status()


@app.post("/api/telegram/link")
def telegram_link():
    try:
        return notify.link()
    except Exception as e:
        raise HTTPException(422, str(e))


@app.post("/api/telegram/test")
def telegram_test():
    try:
        notify.send_now("🔔 Test alert from <b>Trade Signal Assistant</b>. Setups will look like the next message.")
        demo = {"direction": "LONG", "verdict": "TAKE", "score": 78, "whyHeadline": "Example only: not a live setup.",
                "entry": 100.0, "stop": 99.0, "tp1": 102.0, "tp2": 104.0, "rr": 4.0,
                "checks": [{"label": "4h bias bullish", "ok": True}, {"label": "15m POI tapped", "ok": True},
                           {"label": "5m break of structure", "ok": True}], "warnings": []}
        notify.send_now(notify.chart_setup("EXAMPLE", demo, None, None, None))
    except Exception as e:
        raise HTTPException(422, str(e))
    return notify.status()


def save_account(acc: dict) -> dict:
    """Store a full account dict: balance / peak / leverage / risk % in its currency's account, the rest shared."""
    ccy = (acc.get("currency") or get_account()["currency"]).upper()
    a = accounts()
    a[ccy] = {**a.get(ccy, {}), **{k: acc[k] for k in SUB_KEYS if acc.get(k) is not None}}
    db.kv_set("accounts", a)
    db.kv_set("account", {**{k: v for k, v in acc.items() if k not in SUB_KEYS}, "currency": ccy})
    return get_account(ccy)


def ccy_of(inst: Optional[dict]) -> str:
    """The account a market's trades belong to: INR for Indian markets, USD for the rest."""
    if not inst:
        return (get_account().get("currency") or "USD").upper()
    return "INR" if market_kind(inst_text(inst), spec_of(inst)).startswith("india") else "USD"


def trade_ccy(t: dict, insts: Optional[dict] = None) -> str:
    if t.get("ccy"):
        return t["ccy"]
    if t.get("opt"):
        return "INR"
    iid = t.get("instrument_id")
    inst = (insts or {}).get(iid) if insts is not None else (db.get_instrument(iid) if iid else None)
    return ccy_of(inst)


def trades_in(ccy: str) -> list[dict]:
    insts = {i["id"]: i for i in db.list_instruments()}
    return [t for t in all_trades() if trade_ccy(t, insts) == ccy]


def desk_for(ccy: Optional[str] = None) -> dict:
    acc = get_account(ccy)
    return desk_status(acc, trades_in(acc["currency"]))


def news_for(inst: dict, acc: Optional[dict] = None) -> dict:
    acc = acc or get_account()
    spec = spec_of(inst)
    return econcal.news_context(f"{inst['key']} {inst['label']} {inst.get('host') or ''}", spec.get("newsCurrencies"),
                                int(acc["newsBeforeMin"]), int(acc["newsAfterMin"]))


def _fmt_event(e: dict) -> str:
    mins = round((e["t"] - now_ms()) / 60000)
    when = f"in {mins} min" if mins > 0 else f"{-mins} min ago" if mins < 0 else "now"
    return f"{e['currency']} {e['title']} ({when})"


def _require(instrument_id: int) -> dict:
    inst = db.get_instrument(instrument_id)
    if not inst:
        raise HTTPException(404, "Instrument not found")
    return inst


def spec_of(inst: Optional[dict]) -> dict:
    return {**SPEC_DEFAULTS, **(db.get_spec(inst) if inst else {})}


def latest_book(instrument_id: int) -> Optional[dict]:
    snaps = db.get_orderbooks(instrument_id, 10)
    if not snaps or now_ms() - snaps[0]["t"] > BOOK_MAX_AGE_MS:
        return None
    m = book_metrics(snaps[0]["bids"], snaps[0]["asks"])
    if not m:
        return None
    recent = [book_metrics(s["bids"], s["asks"]) for s in snaps if now_ms() - s["t"] <= 5 * 60_000]
    imbs = [x["imbalance"] for x in recent if x]
    m["avgImbalance"] = sum(imbs) / len(imbs) if imbs else None
    m["t"] = snaps[0]["t"]
    m["snapshots"] = len(imbs)
    return m


def base_weights() -> dict:
    """Weights you set (Lab / API) or the defaults: the starting point the adaptive layer learns from."""
    w = db.kv_get("weights")
    # Top-down extras: the 1m trigger, chart patterns and the ICT checks (POI grade, displacement, inducement, PO3, SMT)
    return {**validate.W, **ICT_W, **(w.get("weights") if w else {})}


def current_weights() -> Optional[dict]:
    if get_account().get("adaptive", True) and (lw := adapt.state().get("weights")):
        return lw  # learned from live probe trades (see adapt.py)
    w = db.kv_get("weights")
    return w.get("weights") if w else None


def effective_variant(instrument_id: int, acc: Optional[dict] = None) -> str:
    """The stop/exit variant in force: the adaptive layer's choice when it has one, else your settings."""
    acc = acc or get_account()
    configured = current_variant(instrument_id)
    if acc.get("adaptive", True):
        st = (adapt.state().get("instruments") or {}).get(str(instrument_id)) or {}
        if st.get("configured") == configured and st.get("active"):
            return st["active"]
    return configured


def inst_text(inst: dict) -> str:
    return f"{inst['key']} {inst['label']} {inst.get('host') or ''}"


def fee_of(inst: Optional[dict], acc: Optional[dict] = None) -> float:
    """Per-side fee % used for this instrument: its Setup fee, else a typical cost for its market, else the account's."""
    acc = acc or get_account()
    if not inst:
        return float(acc["feePct"])
    spec = spec_of(inst)
    return default_fee(inst_text(inst), spec, float(acc["feePct"]))


# ---------- plan cache: the dashboard polls every 5 s and the feed refreshes every 5 s; the engine only needs to
# run again when candles, order flow or a setting actually changed.
_plan_cache: dict[int, tuple[str, float, dict]] = {}
_plan_lock = threading.Lock()
PLAN_TTL_S = 30


def _plan_key(inst: dict, candles: list[dict], acc: dict, spec: dict, book: Optional[dict], flow: Optional[dict],
              gopts: dict) -> str:
    cfg = json.dumps([acc.get("minRR"), acc.get("feePct"), acc.get("engine"), roles_for(inst, acc), intraday_on(inst, acc) and intraday.config(acc),
                      acc.get("planMinTfSec"), spec,
                      asdict(current_settings()), current_weights(), gopts],
                     sort_keys=True, default=str)
    return f"{candles[-1]['t']}|{candles[-1]['c']}|{len(candles)}|{(book or {}).get('t')}|{(flow or {}).get('t')}|{hash(cfg)}"


def _normal_spread(inst: dict, spec: dict, book: Optional[dict], flow: Optional[dict], price: float) -> Optional[float]:
    """Typical spread in price units, rounded so the plan cache isn't invalidated by every tick."""
    sp = spreads.check(inst, spec, book or (flow or {}).get("book"))
    pct = (sp or {}).get("normalPct")
    return float(f"{pct * abs(price) / 100:.2g}") if pct and price else None


def plan_input(inst: dict, candles: list[dict], acc: dict) -> tuple[list[dict], int]:
    """Plans run on CLOSED candles of at least planMinTfSec: 1-minute candles (e.g. built by the extension) are
    resampled to 5-minute ones and the forming bucket is left out, so the plan only changes when a candle closes."""
    base = inst["candle_sec"]
    floor = int(acc.get("planMinTfSec") or base)
    if floor > base and floor % base == 0:
        return closed_resample(candles, base, floor), floor
    return candles, base


def roles_of(acc: dict, suffix: str = "") -> dict:
    return {"bias": acc.get("tfBias" + suffix), "levels": acc.get("tfLevels" + suffix),
            "confirm": acc.get("tfConfirm" + suffix), "entry": acc.get("tfEntry" + suffix)}


NSE_OPEN_ANCHOR_MS = (3 * 3600 + 45 * 60) * 1000   # 9:15 IST = 03:45 UTC: where Indian session candles start


def is_india(inst: dict) -> bool:
    return market_kind(inst_text(inst), spec_of(inst)).startswith("india")


def intraday_on(inst: dict, acc: dict) -> bool:
    """Trading-tab rules for Indian markets: intraday only (entry window, 15:15 exit, targets reachable today)."""
    return is_india(inst) and bool(acc.get("indiaIntraday", True))


INDEX_KEYS = {"NIFTY": "UPSTOX:NSE_INDEX|NIFTY 50|", "BANKNIFTY": "UPSTOX:NSE_INDEX|NIFTY BANK|"}


def index_candles(inst: dict) -> Optional[dict]:
    """The index an Indian stock is measured against today (BANKNIFTY for bank stocks, else NIFTY), if loaded."""
    if market_kind(inst_text(inst), spec_of(inst)) != "india_stock":
        return None
    sym = nsewatch.symbol_of(spec_of(inst)) or (inst.get("label") or inst["key"]).split()[0]
    bench = nsewatch.benchmark_of(sym)
    pre = INDEX_KEYS[bench]
    ix = next((i for i in db.list_instruments() if i["key"].upper().startswith(pre)), None)
    cs = db.get_candles(ix["id"], 4000) if ix else None
    return {"label": bench, "candles": cs} if cs else None


def roles_for(inst: dict, acc: dict) -> dict:
    """Top-down role timeframes: the intraday set for Indian markets, the account's set for everything else."""
    return roles_of(acc, "India") if is_india(inst) else roles_of(acc)


def engine_plan(inst: dict, candles: list[dict], acc: dict, book, flow, fee: float, gopts: dict) -> dict:
    """One plan from the engine selected in Account settings. Top-down reads raw base candles (it resamples per role
    and drops forming candles itself); classic reads closed plan-timeframe candles."""
    if acc.get("engine", "topdown") == "topdown":
        gopts = {"stopMode": acc.get("topdownStop", "swing"), **gopts}
        p = build_topdown(candles, inst["candle_sec"], current_settings(), float(acc["minRR"]), book, flow=flow,
                          weights=current_weights(), fee_pct=fee, guard=gopts, roles=roles_for(inst, acc), now_ms=now_ms(),
                          smt=smt_partner(inst), session_anchor_ms=NSE_OPEN_ANCHOR_MS if is_india(inst) else 0,
                          intraday={"cfg": intraday.config(acc), "index": index_candles(inst)}
                          if intraday_on(inst, acc) else None)
        return p
    cs, plan_sec = plan_input(inst, candles, acc)
    p = build_plan(cs, plan_sec, current_settings(), float(acc["minRR"]), book, flow=flow,
                   weights=current_weights(), fee_pct=fee, guard=gopts)
    p["planSec"] = plan_sec
    return p


# SMT pairs: (this market, its correlated partner). Checked in order; NIFTY after BANKNIFTY so the substring can't clash.
SMT_PAIRS = [("BTC", "ETH"), ("ETH", "BTC"), ("XAU", "XAG"), ("GOLD", "SILVER"), ("GC=F", "SI=F"), ("XAG", "XAU"),
             ("SILVER", "GOLD"), ("SI=F", "GC=F"), ("EURUSD", "GBPUSD"), ("GBPUSD", "EURUSD"), ("BANKNIFTY", "NIFTY"),
             ("NIFTY", "BANKNIFTY"), ("NQ", "ES"), ("ES=F", "NQ=F")]


def smt_partner(inst: dict) -> Optional[dict]:
    """Candles of the correlated market for SMT divergence, if you have it loaded as an instrument."""
    up = lambda x: inst_text(x).upper().replace("/", "").replace(" ", "")
    me = up(inst)
    for a, b in SMT_PAIRS:
        if a in me and not (a == "NIFTY" and "BANKNIFTY" in me):
            for o in db.list_instruments():
                ot = up(o)
                if o["id"] != inst["id"] and b in ot and not (b == "NIFTY" and "BANKNIFTY" in ot) and a not in ot:
                    cs = db.get_candles(o["id"], 3000)
                    if cs:
                        return {"label": o["label"] or o["key"], "candles": cs, "baseSec": o["candle_sec"]}
            return None
    return None


def core_plan(inst: dict, candles: list[dict], acc: dict) -> dict:
    if not candles:
        return build_plan([], inst["candle_sec"], current_settings())
    spec = spec_of(inst)
    book = latest_book(inst["id"])
    flow = orderflow.for_instrument(inst, spec)
    gopts = opts_for(inst_text(inst), spec, acc,
                     _normal_spread(inst, spec, book, flow, candles[-1]["c"] if candles else 0))
    gopts["stopBufferAtr"] = adapt.parse(effective_variant(inst["id"], acc))[0]
    key = _plan_key(inst, candles, acc, spec, book, flow, gopts)
    with _plan_lock:
        hit = _plan_cache.get(inst["id"])
        if hit and hit[0] == key and time.time() - hit[1] < PLAN_TTL_S:
            return copy.deepcopy(hit[2])
    p = engine_plan(inst, candles, acc, book, flow, fee_of(inst, acc), gopts)
    with _plan_lock:
        _plan_cache[inst["id"]] = (key, time.time(), p)
    return copy.deepcopy(p)


# ---------- evidence: what graded history says about this score band
EVIDENCE_MIN_OWN, EVIDENCE_MIN_ALL = 20, 30
_graded: dict = {"t": 0.0, "rows": []}
BANDS = ((55, 70), (70, 85), (85, 101))


def graded_plans() -> list[dict]:
    if time.time() - _graded["t"] > 60:
        _graded.update(t=time.time(), rows=[p for p in db.get_plans(limit=5000) if p["status"] != "open"])
    return _graded["rows"]


def evidence(instrument_id: int, score: int) -> Optional[dict]:
    band = next(((lo, hi) for lo, hi in BANDS if lo <= score < hi), None)
    if not band:
        return None
    name = f"{band[0]}-{min(band[1], 100)}"
    rows = [p for p in graded_plans() if band[0] <= (p["score"] or 0) < band[1] and p["r"] is not None]

    def summ(rs, source, net):
        return {"band": name, "source": source, "trades": len(rs), "net": net,
                "winRatePct": 100 * sum(1 for r in rs if r > 0) / len(rs), "avgR": sum(rs) / len(rs)}

    own = [p["r"] for p in rows if p["instrument_id"] == instrument_id]
    if len(own) >= EVIDENCE_MIN_OWN:
        return summ(own, "live plan journal, this instrument", False)
    if len(rows) >= EVIDENCE_MIN_ALL:
        return summ([p["r"] for p in rows], "live plan journal, all instruments", False)
    # Live results only: replayed history is not used as evidence (it can flatter the engine).
    n = max(len(own), len(rows))
    return {"band": name, "source": None, "trades": n, "net": False, "winRatePct": None, "avgR": None,
            "needed": EVIDENCE_MIN_ALL}


def apply_judgement(p: dict, inst: dict) -> None:
    """The engine's checklist is the first opinion. A professional then asks two more questions before acting:
    has this kind of setup actually paid (evidence), and is anything outside the chart working against it (headwinds)?"""
    p.setdefault("rawVerdict", p["verdict"])
    if p["verdict"] not in ("TAKE", "CONSIDER"):
        return
    ev = evidence(inst["id"], p["score"])
    p["evidence"] = ev
    side = p["direction"]
    if ev and ev.get("avgR") is not None and ev["avgR"] < 0:
        p["blockers"].append(f"score band {ev['band']} has averaged {ev['avgR']:+.2f}R over {ev['trades']} graded setups "
                             f"({ev['source']})")
        p.update(verdict="NO TRADE", headline=f"{side} setup scores {p['score']}, but setups in this score band have lost money "
                                              f"({ev['avgR']:+.2f}R over {ev['trades']}). Pass until the evidence improves.")
        return
    headwinds = []
    news = p.get("news") or {}
    soon = [e for e in news.get("upcoming", []) if e["impact"] == "High" and e["t"] - now_ms() <= 2 * 3_600_000]
    if soon:
        headwinds.append(f"{soon[0]['currency']} {soon[0]['title']} within 2 h")
    headwinds += [w.split(":")[0] for w in (p.get("context") or {}).get("warnings", [])]
    flow_w = [w for w in p["warnings"] if w.startswith(("Funding", "CVD", "Open interest fell", "Spoofing",
                                                          "Abnormal wick", "Near a circuit", "Spread"))]
    headwinds += [w.split(":")[0] for w in flow_w]
    if (p.get("regime") or {}).get("vol") == "high":
        headwinds.append("volatility in the top 20%")
    p["headwinds"] = headwinds
    if p["verdict"] == "TAKE" and len(headwinds) >= 2:
        p.update(verdict="CONSIDER", headline=f"{side} setup with high confluence ({p['score']}/100), downgraded: "
                                              f"{len(headwinds)} headwinds ({'; '.join(headwinds[:3])}). Half size or wait.")


def live_market_risks(inst: dict, acc: dict, spec: dict, price: Optional[float] = None) -> dict:
    """Time- and quote-dependent risks the cached plan can't know: live spread, rollover, the weekend."""
    book = latest_book(inst["id"])
    flow = orderflow.for_instrument(inst, spec) if orderflow.enabled() else None
    sp = spreads.check(inst, spec, book or (flow or {}).get("book"))
    kind = market_kind(inst_text(inst), spec)
    t = now_ms()
    out = {"spread": sp, "kind": kind, "blockers": [], "warnings": []}
    lim = float(acc.get("maxSpreadX", GUARD_DEFAULTS["maxSpreadX"]))
    if sp and sp.get("ratio") and sp["ratio"] >= lim:
        out["blockers"].append(f"spread is {sp['ratio']:.1f}x its normal level ({sp['currentPct']:.3f}% vs "
                               f"{sp['normalPct']:.3f}%, {sp['source']}): rollover, news or thin liquidity. Wait for it to normalise")
    elif sp and sp.get("ratio") and sp["ratio"] >= 1.5:
        out["warnings"].append(f"Spread is {sp['ratio']:.1f}x normal ({sp['source']}). Entries and stops cost more right now.")
    if kind in ("fx", "other") and (why := spreads.rollover_window(t)):
        out["warnings"].append(f"Spread risk: {why}. Avoid entering or placing tight stops for a few minutes.")
    if (why := spreads.weekend_risk(t, kind)):
        out["warnings"].append(f"{why}. A position held through it faces the Monday gap; close it or size for the gap.")
    return out


def apply_market_guards(p: dict, inst: dict, acc: dict) -> None:
    risks = live_market_risks(inst, acc, spec_of(inst))
    p["spread"] = risks["spread"]
    p["warnings"].extend(risks["warnings"])
    if risks["blockers"]:
        p["blockers"].extend(risks["blockers"])
        if p["verdict"] in ("TAKE", "CONSIDER"):
            p.update(verdict="NO TRADE", headline=f"{p['direction']} setup ({p['score']}/100) on hold: "
                                                  + "; ".join(risks["blockers"]) + ".")


def make_plan(inst: dict, candles: list[dict]) -> dict:
    acc = get_account()
    p = core_plan(inst, candles, acc)
    news = news_for(inst, acc)
    p["news"] = news
    if context.enabled():
        ctx = context.for_instrument(inst_text(inst), news["currencies"], p["direction"])
        p["context"] = {k: ctx[k] for k in ("assets", "cot", "riskRegime", "warnings", "cotT")}
        p["warnings"].extend(ctx["warnings"])
    p["rawVerdict"] = p["verdict"]
    apply_market_guards(p, inst, acc)
    apply_judgement(p, inst)
    ev = effective_variant(inst["id"], acc)
    if ev != current_variant(inst["id"]):
        st = (adapt.state().get("instruments") or {}).get(str(inst["id"])) or {}
        p["adaptive"] = {"variant": ev, "configured": current_variant(inst["id"]), "reason": st.get("reason"),
                         "since": st.get("since")}
    p["exitStyle"] = adapt.parse(ev)[1]       # the lock, alerts and plan journal follow the style the panel shows
    if adapt.parse(ev)[1] == "target" and p.get("direction") and p.get("target") is not None:
        p["management"] = [m for m in p["management"] if not m.startswith(("Take 50%", "Trail the rest", "Time stop"))]
        p["management"].insert(2, f"Hold the full position to the target {p['target']:.6g} ({p['rr']:.1f}R). No partials, "
                                  "no moving the stop to breakeven: the exit style in force is single target.")
    if news["blackout"]:
        p["warnings"].insert(0, "High-impact news window: " + "; ".join(_fmt_event(e) for e in news["blackout"][:3])
                             + ". Stand aside until the release has been digested.")
    return p


def update_plan_journal(inst: dict, candles: list[dict], plan: dict) -> None:
    """Grade the open engine plan against new candles; log a new plan when there is none open."""
    op = db.open_plan(inst["id"])
    if op:
        # Graded as the panel follows it: half off at TP1 with the stop to breakeven, and the plan's early exits
        # (1m invalidation, crash candle, the 15:15 close for Indian markets). These grades feed the evidence check
        # that can turn a TAKE into NO TRADE, so they must not count a TP1-then-reversal as a full loss.
        d = 1 if op["direction"] == "LONG" else -1
        risk = abs(op["entry"] - op["stop"]) or 1
        managed = (op.get("exits") or "target") == "managed" and op.get("tp1") is not None
        final = stability.final_target({"direction": op["direction"], "tp1": op.get("tp1"), "tp2": op.get("tp2"),
                                        "target": op["target"], "exitStyle": "managed" if managed else "target"})
        res = evaluate_with_partial(op["direction"], op["t"], op["stop"], op.get("tp1") if managed else None, final,
                                    op["entry"], candles)
        rules = json.loads(op["exit_rules"]) if op.get("exit_rules") else None
        if rules:
            sec = int(rules.get("entrySec") or inst["candle_sec"])
            closed = [c for c in candles if c["t"] > op["t"] and c["t"] + sec * 1000 <= now_ms()]
            ex = early_exit(op["direction"], rules, closed)
            if ex and (res is None or ex["t"] < res["closedT"]):
                tp1 = op.get("tp1") if managed else None
                half = tp1 is not None and (final - tp1) * d > 0 and any(
                    (c["h"] >= tp1 if d > 0 else c["l"] <= tp1) for c in closed if c["t"] <= ex["t"])
                if not half:
                    r = (ex["exit"] - op["entry"]) * d / risk
                    res = {"status": "win" if r > 0 else "loss", "closedT": ex["t"], "exit": ex["exit"], "r": r}
                elif ex.get("time"):
                    r = 0.5 * (tp1 - op["entry"]) * d / risk + 0.5 * max((ex["exit"] - op["entry"]) * d / risk, 0.0)
                    res = {"status": "win" if r > 0 else "loss", "closedT": ex["t"], "exit": ex["exit"], "r": r}
        acc = get_account()
        if not rules and intraday_on(inst, acc):   # older rows without exit rules: the 15:15 close
            xb = intraday.exit_by_ms(op["t"], intraday.config(acc)["exitMin"])
            if res is None or res["closedT"] >= xb:
                bell = next((c for c in candles if c["t"] > op["t"] and c["t"] + inst["candle_sec"] * 1000 >= xb), None)
                if bell:
                    risk = abs(op["entry"] - op["stop"]) or 1
                    r = (bell["c"] - op["entry"]) * (1 if op["direction"] == "LONG" else -1) / risk
                    res = {"status": "expired", "closedT": bell["t"], "exit": bell["c"], "r": r}
        if res:
            db.close_plan(op["id"], res)
            op = None
    # Log the engine's own verdict, not the evidence-adjusted one, so a band that was paused keeps being measured.
    raw = plan.get("rawVerdict", plan["verdict"])
    if op is None and raw in ("TAKE", "CONSIDER") and plan["t"]:
        db.add_plan(inst["id"], {**plan, "verdict": raw, "t": candles[-1]["t"] if candles else plan["t"],
                                 "exits": plan.get("exitStyle") or "managed"})


def run_forward(inst: dict, candles: list[dict], p: dict) -> None:
    """Shadow-trade the stop/exit variants on live data (see forward.py). Never raises into the refresh."""
    acc = get_account()
    if not forward.enabled() or not acc.get("forwardTest", True):
        return
    try:
        spec = spec_of(inst)
        gopts = opts_for(inst_text(inst), spec, acc, _normal_spread(inst, spec, latest_book(inst["id"]), None,
                                                                     candles[-1]["c"]))
        gopts["stopBufferAtr"] = adapt.parse(effective_variant(inst["id"], acc))[0]
        fee = fee_of(inst, acc)
        flow = orderflow.for_instrument(inst, spec)

        def plan_for(b: float) -> dict:
            if abs(b - gopts["stopBufferAtr"]) < 1e-9:
                return {**p, "verdict": p.get("rawVerdict", p["verdict"])}
            return engine_plan(inst, candles, acc, latest_book(inst["id"]), flow, fee, {**gopts, "stopBufferAtr": b})

        # Conditions a trader following any variant would respect: news blackout and a blown-out spread.
        live_ok = not (p.get("news") or {}).get("blackout") and not any(b.startswith("spread is") for b in p["blockers"])
        probe = core_plan(inst, candles, acc)  # hard gates only (no score cut-off, no evidence/headwind overrides)
        styles = None
        if p.get("stopVariants"):  # top-down: the fresh setup (not the locked one) traded with each stop style
            f = p.get("fresh") or p
            styles = {"stopVariants": p["stopVariants"], "verdict": f.get("rawVerdict", f.get("verdict")),
                      "direction": f.get("direction"), "score": f.get("score"), "tp1": f.get("tp1"),
                      "tp2": f.get("tp2"), "target": f.get("target")}
        res = forward.step(inst, candles, now_ms(), plan_for, fee, live_ok, probe=probe,
                           probe_buffer=gopts["stopBufferAtr"], styles=styles,
                           style_exits=adapt.parse(effective_variant(inst["id"], acc))[1])
        if res["closed"]:  # new live evidence: learn from it straight away
            adapt.update(current_variant, base_weights())
        if res["opened"] or res["closed"]:   # the filter model scores new shadow trades as they open (display only)
            ml.score_open("chart", ml.chart_rows(ml_kind), lambda i, p_: db.fwd_update(i, ml_p=p_))
    except Exception as e:  # the forward test must never break live analysis
        print(f"forward test error ({inst['label']}): {e}")


def current_variant(instrument_id: int) -> str:
    inst = db.get_instrument(instrument_id)
    acc = get_account()
    spec = spec_of(inst) if inst else {}
    b = spec.get("stopBufferAtr")
    b = float(b if b is not None else acc.get("stopBufferAtr", GUARD_DEFAULTS["stopBufferAtr"]))
    b = min(forward.VARIANT_BUFFERS, key=lambda x: abs(x - b))
    return forward.vkey(b, acc.get("exitStyle", "managed"))


def load_candles(instrument_id: int, limit: int = None) -> list[dict]:
    """Stored candles with bad readings removed. Candles proven bad (judged on both neighbours) are also deleted
    from the database so charts and every other consumer stop seeing them."""
    raw = db.get_candles(instrument_id, limit or ANALYSIS_CANDLES)
    cs, dropped, _ = clean_candles(raw)
    settled = [t for t in dropped if raw and t < raw[-1 - min(CLEAN_WIN, len(raw) - 1)]["t"]]
    if settled:
        db.delete_candles(instrument_id, settled)
    return cs


def stable_view(inst: dict, candles: list[dict], p: dict, commit: bool) -> dict:
    acc = get_account()
    return stability.apply(inst["id"], p, candles, int(p.get("planSec") or inst["candle_sec"]),
                           int(acc.get("confirmCandles") or 1), commit, now_ms())


def _refresh(instrument_id: int, with_plan: bool = True) -> dict:
    inst = db.get_instrument(instrument_id)
    candles = load_candles(instrument_id)
    a = analyze(candles[-2000:], current_settings())
    db.update_latest(instrument_id, a["price"], a["action"], a["score"])
    if a["action"] != "WAIT" and candles and db.last_signal_action(instrument_id) != a["action"]:
        db.add_signal(instrument_id, candles[-1]["t"], a)
    out = {"signal": a, "plan": None}
    if with_plan and inst and candles:
        p = make_plan(inst, candles)
        update_plan_journal(inst, candles, p)   # the engine's raw read is what gets measured ...
        run_forward(inst, candles, p)
        grade_paper(inst, candles)
        p = stable_view(inst, candles, p, commit=True)   # ... the confirmed, locked view is what you see
        db.update_plan_summary(instrument_id, p)
        notify_plan(inst, p)
        out["plan"] = p
    return out


# ---------- ingest ----------
@app.get("/api/health")
def health():
    return {"ok": True}


# ---------------------------------------------------------------- login
class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    wantToken: bool = False   # the extension asks for the token itself; the dashboard only gets the cookie


def _https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"


@app.get("/api/auth/status")
def auth_status(request: Request):
    c = auth.decode(auth.token_from(request.headers, request.cookies)) if auth.enabled() else None
    return {"enabled": auth.enabled(), "authenticated": (not auth.enabled()) or c is not None,
            "user": c["sub"] if c else None, "expires": c["exp"] if c else None, "problems": auth.problems()}


@app.post("/api/auth/login")
def auth_login(body: LoginIn, request: Request, response: Response):
    if not auth.enabled():
        raise HTTPException(400, "Login is not set up: add TSA_PASSWORD to backend/.env and restart.")
    wait = auth.locked_for()
    if wait:
        raise HTTPException(429, f"Too many failed sign-ins. Try again in {wait // 60 + 1} min.",
                            headers={"Retry-After": str(wait)})
    if not auth.attempt(body.username, body.password):
        raise HTTPException(401, "Wrong user name or password.")
    token, exp = auth.issue()
    response.set_cookie(auth.COOKIE, token, max_age=int(exp - time.time()), httponly=True, samesite="strict",
                        secure=_https(request), path="/")
    out = {"ok": True, "user": auth.user(), "expires": exp}
    if body.wantToken:
        out["token"] = token
    return out


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response):
    auth.revoke(auth.token_from(request.headers, request.cookies))
    response.delete_cookie(auth.COOKIE, path="/", httponly=True, samesite="strict", secure=_https(request))
    return {"ok": True}


@app.post("/api/ingest")
def ingest(req: IngestRequest):
    iid = db.upsert_instrument(req.key, req.label or req.host, req.host, req.url, req.candleSec)
    if req.reset:
        db.clear_candles(iid)
        stability.clear(iid)
        _rejected.pop(iid, None)
    rejected = 0
    if req.candles:
        incoming = [c.model_dump() for c in req.candles]
        ok, rej = filter_incoming(incoming, [c["c"] for c in db.get_candles(iid, 50)])
        ok += _accept_shift(iid, rej)
        rejected = len(incoming) - len(ok)
        if ok:
            db.add_candles(iid, ok)
    r = _refresh(iid)
    p = r["plan"]
    inst = db.get_instrument(iid)
    # not enough history (or gaps): load it from a free source in the background (backfill.py)
    hist = backfill.ensure(inst, db.get_candles(iid, backfill.need_candles(inst["candle_sec"])),
                           f"{req.label} {req.url or ''}", _refresh)
    return {
        "instrumentId": iid,
        "history": hist,
        "action": r["signal"]["action"],
        "score": r["signal"]["score"],
        "rejected": rejected,
        "plan": p and {k: p.get(k) for k in ("verdict", "direction", "score", "headline", "entry", "limitEntry", "stop",
                                             "tp1", "tp2", "target", "rr", "lock", "fresh", "planSec", "adaptive",
                                             "engine", "roles", "stage", "exitRules", "patterns", "rr1", "rr2", "poi",
                                             "checks", "blockers", "warnings", "rawVerdict", "whyAt", "whyHeadline",
                                             "fresh", "killZone")},
        "scoreRule": {"take": TAKE_SCORE, "consider": CONSIDER_SCORE},
        "size": plan_size(inst, p) if p else None,
        # your own closed terminal trades on this kind of setup, shown next to the signal
        "filter": ml_chart_view(inst, p) if p and p.get("verdict") in ("TAKE", "CONSIDER") else None,
        "yourRecord": paper.record_for(db.paper_list(status="closed", limit=2000), setup_name(p))
        if p and p.get("verdict") in ("TAKE", "CONSIDER") else None,
    }


_rejected: dict[int, list[dict]] = {}


def _accept_shift(iid: int, rej: list[dict]) -> list[dict]:
    """Rejected candles that keep agreeing with each other for 3 candles in a row are a real move (or a changed
    instrument), not a bad reading: accept them."""
    buf = (_rejected.get(iid) or []) + [c for c in rej if c.get("c")]
    buf = buf[-5:]
    _rejected[iid] = buf
    if len(buf) >= 3:
        last = buf[-3:]
        ref = statistics.median(c["c"] for c in last)
        if all(abs(c["c"] / ref - 1) <= 0.02 for c in last):
            _rejected[iid] = []
            return last
    return []


def contract_hint(inst: dict, spec: dict) -> Optional[dict]:
    """Standard-lot size for common CFDs when the instrument spec hasn't been set (lot 1, point value 1)."""
    if float(spec.get("lotSize") or 1) != 1 or float(spec.get("multiplier") or 1) != 1:
        return None
    up = inst_text(inst).upper().replace("/", "").replace(" ", "")
    if "XAU" in up or "GOLD" in up:
        return {"units": 100, "unit": "oz", "name": "standard lot"}
    if "XAG" in up or "SILVER" in up:
        return {"units": 5000, "unit": "oz", "name": "standard lot"}
    import re as _re
    for tok in _re.findall(r"[A-Z]{6}", up):
        if tok[:3] in econcal.ALL_CURRENCIES and tok[3:] in econcal.ALL_CURRENCIES:
            return {"units": 100_000, "unit": "units", "name": "standard lot"}
    return None


def plan_size(inst: dict, p: dict) -> Optional[dict]:
    """Position size for the plan on screen, with your account's risk rules (same as the Size panel)."""
    if not p.get("direction") or p.get("entry") is None or p.get("stop") is None:
        return None
    # Sized for every setup with levels, so the panel always shows how much to trade; "preview" marks one the
    # engine hasn't confirmed (WAIT / NO TRADE): what the size would be if it triggers.
    live = p.get("verdict") in ("TAKE", "CONSIDER") or (p.get("lock") or {}).get("status") == "confirming"
    try:
        res = size(SizeRequest(instrumentId=inst["id"], direction=p["direction"], entry=p["entry"], stop=p["stop"],
                               targets=[x for x in (p.get("tp1"), p.get("tp2")) if x is not None] or [p.get("target")],
                               planVerdict=p["verdict"] if live and p.get("verdict") != "WAIT" else None))
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    hint = contract_hint(inst, spec_of(inst))
    keep = ("ok", "error", "qty", "lots", "lotSize", "riskAmount", "riskPctUsed", "notional", "allowed", "blockers", "notes")
    out = {k: res.get(k) for k in keep}
    out["blockers"] = (res.get("blockers") or [])[:3]
    out["preview"] = not live
    out["notes"] = ((res.get("warnings") or []) + (res.get("notes") or []))[:4]
    acc = get_account(ccy_of(inst))
    out["currency"] = acc.get("currency")
    out["minRR"] = float(acc.get("minRR") or 3)
    spec = spec_of(inst)
    unit = (hint or {}).get("units") or float(spec.get("lotSize") or 1)
    min_qty = float(spec.get("minQty") or spec.get("lotSize") or 1)
    budget = float(acc.get("balance") or 0) * float(out.get("riskPctUsed") or acc.get("riskPct") or 1) / 100
    if budget > 0:
        # The widest stop your account can afford with the smallest position: the chart decides the stop, the
        # account decides whether you can take it.
        out["riskBudget"] = budget
        out["minQty"] = min_qty
        out["maxStopAtMinSize"] = budget / (min_qty * float(spec.get("multiplier") or 1))
        out["stopDistance"] = abs(p["entry"] - p["stop"])
    if hint:
        out["lotUnits"] = unit
    if hint and res.get("qty"):
        out["stdLots"] = res["qty"] / hint["units"]
        out["contract"] = hint
    return out


@app.post("/api/orderbook")
def ingest_orderbook(req: OrderBookRequest):
    inst = db.instrument_by_key(req.key)
    if not inst:
        raise HTTPException(404, "Unknown instrument key; send candles first")
    m = book_metrics(req.bids, req.asks)
    if not m:
        raise HTTPException(422, "Could not read bids/asks (need price and quantity per row)")
    db.add_orderbook(inst["id"], req.t or now_ms(), req.bids, req.asks)
    return {"ok": True, "imbalance": m["imbalance"], "spread": m["spread"]}


def parse_csv(text: str) -> list[dict]:
    sample = text[:5000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    if len(rows) < 2:
        raise HTTPException(422, "CSV has no data rows")
    head = [h.strip().lower() for h in rows[0]]

    def col(*names):
        for i, h in enumerate(head):
            if any(h == n or h.startswith(n) for n in names):
                return i
        return None

    it = col("time", "timestamp", "datetime", "date")
    idate, itime = col("date"), None
    if it is not None and head[it] == "date":
        itime = next((i for i, h in enumerate(head) if h == "time"), None)
    io_, ih, il, ic = col("open", "o"), col("high", "h"), col("low", "l"), col("close", "c", "last", "price")
    iv = col("volume", "vol", "v")
    if None in (it, io_, ih, il, ic):
        raise HTTPException(422, f"CSV needs time/date, open, high, low, close columns. Found: {', '.join(head)}")

    def num(x: str) -> float:
        return float(x.replace(",", "").strip())

    def ts(r) -> int:
        raw = r[it].strip()
        if itime is not None:
            raw = f"{r[idate].strip()} {r[itime].strip()}"
        try:
            v = float(raw)
            return int(v * 1000) if v < 1e11 else int(v)
        except ValueError:
            pass
        d = datetime.fromisoformat(raw.replace("Z", "+00:00").replace("/", "-"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return int(d.timestamp() * 1000)

    out, bad = [], 0
    for r in rows[1:]:
        if not r or len(r) < len(head) - 1:
            continue
        try:
            c = {"t": ts(r), "o": num(r[io_]), "h": num(r[ih]), "l": num(r[il]), "c": num(r[ic]),
                 "v": num(r[iv]) if iv is not None and r[iv].strip() else None}
            out.append(c)
        except (ValueError, IndexError):
            bad += 1
    if not out:
        raise HTTPException(422, "No rows could be parsed (check the time format)")
    out.sort(key=lambda c: c["t"])
    return out


@app.post("/api/import")
def import_csv(req: ImportRequest):
    candles = parse_csv(req.csv)
    if len(candles) > 100_000:
        raise HTTPException(422, "Max 100,000 rows per import")
    diffs = [b["t"] - a["t"] for a, b in zip(candles, candles[1:]) if b["t"] > a["t"]]
    sec = req.candleSec or (int(statistics.median(diffs) / 1000) if diffs else 60)
    if req.instrumentId:
        inst = _require(req.instrumentId)
        if inst["candle_sec"] != sec:
            raise HTTPException(422, f"CSV interval {sec}s does not match the instrument's {inst['candle_sec']}s candles")
        iid = inst["id"]
    else:
        iid = db.upsert_instrument(f"import:{req.label}|{sec}", req.label, "csv-import", None, sec)
    db.add_candles(iid, candles)
    _refresh(iid)
    return {"instrumentId": iid, "imported": len(candles), "candleSec": sec,
            "from": candles[0]["t"], "to": candles[-1]["t"]}


# ---------- instruments ----------
@app.get("/api/instruments")
def instruments():
    return db.list_instruments()


@app.get("/api/instruments/{instrument_id}")
def instrument_detail(instrument_id: int, limit: int = Query(300, ge=10, le=2000)):
    inst = _require(instrument_id)
    s = current_settings()
    all_candles = load_candles(instrument_id)
    candles = all_candles[-2000:]
    series = compute_series(candles, s)
    a = analyze(candles, s, series)
    series["action"] = [score_at(i, series, s)[2] for i in range(len(candles))]
    series["relVol"] = rel_volume_series(candles)
    tail = {k: v[-limit:] for k, v in series.items()}
    plan = stable_view(inst, all_candles, make_plan(inst, all_candles), commit=False) if all_candles else None
    return {
        "instrument": {**inst, "spec": spec_of(inst)},
        "analysis": a,
        "plan": plan,
        "orderbook": latest_book(instrument_id),
        "series": tail,
        "settings": asdict(s),
        "totalCandles": len(all_candles),
        "feed": feeds.status(instrument_id),
    }


@app.put("/api/instruments/{instrument_id}/spec")
def put_spec(instrument_id: int, body: SpecModel):
    _require(instrument_id)
    db.set_spec(instrument_id, body.model_dump())
    return body.model_dump()


class StopBufferBody(BaseModel):
    stopBufferAtr: Optional[float] = Field(None, ge=0, le=3)


@app.put("/api/instruments/{instrument_id}/stop-buffer")
def put_stop_buffer(instrument_id: int, body: StopBufferBody):
    """Set (or clear, with null) this instrument's stop buffer, e.g. from a Lab recommendation. Keeps the rest of the spec."""
    inst = _require(instrument_id)
    spec = db.get_spec(inst)
    spec["stopBufferAtr"] = body.stopBufferAtr
    db.set_spec(instrument_id, spec)
    return {"stopBufferAtr": body.stopBufferAtr}


@app.get("/api/instruments/{instrument_id}/signals")
def instrument_signals(instrument_id: int, limit: int = Query(100, ge=1, le=1000)):
    _require(instrument_id)
    return db.get_signals(instrument_id, limit)


@app.get("/api/instruments/{instrument_id}/backtest")
def instrument_backtest(instrument_id: int, feePct: float = Query(0.0, ge=0, le=5)):
    _require(instrument_id)
    return backtest(db.get_candles(instrument_id, 2000), current_settings(), feePct)


@app.get("/api/instruments/{instrument_id}/plan-backtest")
def plan_backtest(instrument_id: int, evals: int = Query(300, ge=20, le=2000),
                  minVerdict: Literal["TAKE", "CONSIDER"] = "CONSIDER"):
    inst = _require(instrument_id)
    candles = db.get_candles(instrument_id, ANALYSIS_CANDLES)
    if len(candles) < 80:
        raise HTTPException(422, "Need at least 80 candles to backtest")
    step = max(1, evals // 300)
    return replay(candles, inst["candle_sec"], current_settings(), float(get_account()["minRR"]),
                  evals=evals, step=step, min_verdict=minVerdict, weights=current_weights())


@app.delete("/api/instruments/{instrument_id}")
def remove_instrument(instrument_id: int):
    if not db.delete_instrument(instrument_id):
        raise HTTPException(404, "Instrument not found")
    return {"ok": True}


# ---------- settings / account ----------
@app.get("/api/settings")
def get_settings():
    return asdict(current_settings())


@app.put("/api/settings")
def put_settings(body: SettingsModel):
    db.save_settings(body.model_dump())
    for inst in db.list_instruments():
        _refresh(inst["id"], with_plan=False)
    return asdict(current_settings())


@app.get("/api/account")
def account(currency: Optional[str] = None):
    """Shared settings + the account in currency (default: the default currency), and the list of accounts."""
    return {"account": get_account(currency.upper() if currency else None), "presets": RISK_PRESETS,
            "emotions": {k: v[2] for k, v in EMOTIONS.items()},
            "accounts": [{"currency": c, **{k: get_account(c).get(k) for k in SUB_KEYS}} for c in accounts()]}


@app.put("/api/account")
def put_account(body: AccountModel):
    data = body.model_dump()
    data["currency"] = (data.get("currency") or "USD").upper()
    # Balance, leverage and risk % belong to the account in that currency; manual balance edits keep its peak (so
    # drawdown throttling still applies); reset via /api/account/reset-peak.
    set_sub(data["currency"], **{k: data[k] for k in SUB_KEYS if k in data})
    db.kv_set("account", {k: v for k, v in data.items() if k not in SUB_KEYS})
    return get_account()


@app.post("/api/account/reset-peak")
def reset_peak(currency: Optional[str] = None):
    acc = get_account(currency.upper() if currency else None)
    set_sub(acc["currency"], peakBalance=0.0, balance=acc["balance"])
    return get_account(acc["currency"])


@app.get("/api/account/outlook")
def outlook(currency: Optional[str] = None):
    acc = get_account(currency.upper() if currency else None)
    st = journal_stats([{**p, "r": p["r"]} for p in db.get_plans() if p["status"] != "open"])
    ts = trader_stats(db.get_trades())
    measured = ts["overall"]
    win = measured["winRatePct"] if measured and measured["trades"] >= 20 else None
    avg_r = measured["avgR"] if measured and measured["trades"] >= 20 else None
    return {"outlook": account_outlook(acc, win, avg_r), "modelStats": st, "desk": desk_for(acc["currency"])}


# ---------- risk desk, sizing & pre-trade gate ----------
@app.get("/api/risk")
def risk_status(currency: Optional[str] = None):
    return desk_for(currency.upper() if currency else None)


@app.post("/api/position-size")
def size(req: SizeRequest):
    inst = db.get_instrument(req.instrumentId) if req.instrumentId else None
    acc = get_account(ccy_of(inst) if inst else None)
    trades = trades_in(acc["currency"])
    desk = desk_status(acc, trades)
    gate_reasons = list(desk["reasons"]) if not desk["canTrade"] else []
    closed = sorted((t for t in trades if t["status"] == "closed" and t["closed_t"]), key=lambda t: t["closed_t"])
    if closed and (closed[-1]["pnl"] or 0) < 0 and req.riskPct is not None and req.riskPct > float(acc["riskPct"]):
        gate_reasons.append(f"Raising risk to {req.riskPct:g}% right after a loss (normal {acc['riskPct']:g}%) is the "
                            "classic tilt pattern. Use your normal risk.")
    mult = desk["riskMultiplier"]
    coaching = None
    if req.emotion:
        e = EMOTIONS.get(req.emotion.lower())
        if not e:
            raise HTTPException(422, f"Unknown emotion. Use one of: {', '.join(EMOTIONS)}")
        allowed, emult, coaching = e
        if not allowed:
            gate_reasons.append(f"Emotional state '{req.emotion}': {coaching}")
        mult *= emult if allowed else 1
    if req.confidence is not None and req.confidence <= 2:
        mult *= 0.5
        gate_reasons_soft = "Low conviction: size halved."
    else:
        gate_reasons_soft = None
    if req.newsSoon:
        gate_reasons.append("High-impact news is due soon. Professionals stand aside around releases.")
    news = news_for(inst, acc) if inst else None
    if news and news["blackout"] and acc.get("newsGate", True):
        gate_reasons.append("Economic calendar: " + "; ".join(_fmt_event(e) for e in news["blackout"][:3])
                            + f". No new trades from {acc['newsBeforeMin']} min before to {acc['newsAfterMin']} min after high-impact releases.")
    if req.planVerdict and req.planVerdict not in ("TAKE", "CONSIDER"):
        gate_reasons.append("The analysis engine does not support this trade (verdict: NO TRADE).")
    risk_pct = (req.riskPct if req.riskPct is not None else float(acc["riskPct"])) * mult
    risk_pct = min(risk_pct, max(0.0, desk["remainingDailyLoss"] / acc["balance"] * 100) if acc["balance"] else risk_pct)
    res = position_size(acc, {**spec_of(inst), "feePct": fee_of(inst, acc)} if inst else spec_of(inst),
                        req.direction, req.entry, req.stop, req.targets, risk_pct)
    notes = [n for n in [gate_reasons_soft, coaching if not gate_reasons else None] if n]
    label = inst["label"] if inst else None
    if label and res.get("ok") and res.get("riskAmount"):
        open_ = [t for t in trades if t["status"] == "open"]
        xb, xn = exposure_check(open_, float(acc["balance"] or 0),
                                {"label": label, "direction": req.direction, "risk": res["riskAmount"]},
                                float(acc.get("maxCurrencyRiskPct", RULE_DEFAULTS["maxCurrencyRiskPct"])))
        gate_reasons += xb
        notes += xn
    if label and kill_zone(now_ms()) is None and spec_of(inst).get("assetClass") != "crypto"             and not any(a in ("BTC", "ETH", "SOL") for a, _ in legs(label)):
        notes.append("Outside the London / New York kill zones: liquidity is thinner and moves are less reliable.")
    if inst:
        spec = spec_of(inst)
        risks = live_market_risks(inst, acc, spec)
        gate_reasons += [b[0].upper() + b[1:] + "." for b in risks["blockers"]]
        notes += risks["warnings"]
        cs = db.get_candles(inst["id"], 3000)
        stop_dist = abs(req.entry - req.stop)
        gr = gap_risk(cs, inst["candle_sec"]) if risks["kind"] != "crypto" and cs else None
        if gr and res.get("ok") and res.get("qty") and stop_dist and gr["p90"] > stop_dist:
            safe = res["qty"] * stop_dist / gr["p90"]
            notes.append(f"Gap risk: 1 in 10 session opens jumped {gr['p90']:.6g}, {gr['p90'] / stop_dist:.1f}x your stop "
                         f"distance. If you hold through a session break, about {safe:,.4g} keeps the same worst-case "
                         f"loss (vs {res['qty']:,.4g}).")
        if risks["kind"] == "india_stock" and cs and (cb := circuit(cs)):
            if cb["at"]:
                gate_reasons.append(f"At the {cb['band']:g}% circuit limit ({cb['movePct']:+.1f}%): the stock can lock "
                                    "and you may not be able to exit.")
            elif cb["near"]:
                notes.append(f"{cb['toBandPct']:.1f}% from the {cb['band']:g}% circuit limit: exits can freeze if it locks.")
    if mult < 1:
        notes.append(f"Risk scaled to {mult * 100:.0f}% of normal ({risk_pct:.2f}% of account).")
    return {**res, "allowed": not gate_reasons and res.get("ok", False), "blockers": gate_reasons,
            "notes": notes, "riskPctUsed": risk_pct, "desk": desk, "news": news}


# ---------- journals ----------
@app.get("/api/journal/plans")
def plan_journal(instrumentId: Optional[int] = None):
    rows = db.get_plans(instrumentId)
    return {"plans": rows, "stats": journal_stats(rows)}


@app.get("/api/trades")
def list_trades():
    rows = db.get_trades()
    return {"trades": rows, "stats": trader_stats(rows), "desk": desk_for(),
            "emotions": list(EMOTIONS)}


@app.post("/api/trades")
def open_trade(t: TradeOpen):
    if t.emotion.lower() not in EMOTIONS:
        raise HTTPException(422, f"Unknown emotion. Use one of: {', '.join(EMOTIONS)}")
    if (t.entry - t.stop) * (1 if t.direction == "LONG" else -1) <= 0:
        raise HTTPException(422, "Stop must be on the losing side of entry")
    inst = db.get_instrument(t.instrumentId) if t.instrumentId else None
    spec = spec_of(inst)
    mult = float(spec["multiplier"])
    risk = abs(t.entry - t.stop) * t.qty * mult
    tid = db.add_trade({
        "instrument_id": t.instrumentId, "label": t.label, "direction": t.direction, "opened_t": t.openedT or now_ms(),
        "entry": t.entry, "stop": t.stop, "target": t.target, "qty": t.qty, "multiplier": mult, "risk_amount": risk,
        "plan_score": t.planScore, "plan_verdict": t.planVerdict, "emotion_before": t.emotion.lower(),
        "confidence": t.confidence, "followed_plan": int(t.followedPlan), "setup": t.setup, "notes": t.notes,
    })
    return db.get_trade(tid)


@app.post("/api/trades/{trade_id}/close")
def close_trade(trade_id: int, body: TradeClose):
    tr = db.get_trade(trade_id)
    if not tr:
        raise HTTPException(404, "Trade not found")
    if tr["status"] != "open":
        raise HTTPException(409, "Trade already closed")
    d = 1 if tr["direction"] == "LONG" else -1
    inst = db.get_instrument(tr["instrument_id"]) if tr["instrument_id"] else None
    acc = get_account(ccy_of(inst) if inst else None)
    fee_pct = fee_of(inst, acc) / 100
    gross = (body.exit - tr["entry"]) * d * tr["qty"] * tr["multiplier"]
    fees = (tr["entry"] + body.exit) * tr["qty"] * tr["multiplier"] * fee_pct
    pnl = gross - fees
    r = pnl / tr["risk_amount"] if tr["risk_amount"] else None
    db.close_trade(trade_id, {
        "closed_t": body.closedT or now_ms(), "exit": body.exit, "pnl": pnl, "r": r, "fees": fees,
        "emotion_after": body.emotionAfter, "mistakes": body.mistakes, "lessons": body.lessons,
        "followed_plan": None if body.followedPlan is None else int(body.followedPlan),
    })
    # realised P&L flows into the balance and the drawdown tracker of the account in the trade's currency
    paper.apply_balance(pnl, acc["currency"])
    return db.get_trade(trade_id)


@app.delete("/api/trades/{trade_id}")
def remove_trade(trade_id: int):
    if not db.delete_trade(trade_id):
        raise HTTPException(404, "Trade not found")
    return {"ok": True}


# ======================================================================== investing
class InvestSettingsModel(BaseModel):
    discountRatePct: float = Field(12.0, gt=1, le=40)
    terminalGrowthPct: float = Field(3.0, ge=0, le=8)
    marginOfSafetyPct: float = Field(25.0, ge=0, le=80)
    riskFreePct: float = Field(7.0, ge=0, le=30)
    maxGrowthPct: float = Field(15.0, ge=0, le=50)

    @model_validator(mode="after")
    def check(self):
        if self.terminalGrowthPct >= self.discountRatePct:
            raise ValueError("terminal growth must be below the discount rate")
        return self


class ManualStock(BaseModel):
    symbol: str = Field(min_length=1, max_length=40)
    name: Optional[str] = Field(None, max_length=200)
    currency: Optional[str] = Field(None, max_length=10)
    sector: Optional[str] = Field(None, max_length=100)
    isFinancial: bool = False
    price: float = Field(gt=0)
    financialsCsv: str = Field(min_length=10, max_length=2_000_000)
    priceCsv: Optional[str] = Field(None, max_length=20_000_000)


class PriceUpdate(BaseModel):
    price: float = Field(gt=0)


def invest_settings() -> dict:
    return {**fa.INVEST_DEFAULTS, **(db.kv_get("invest") or {})}


def _norm_symbol(s: str) -> str:
    return s.strip().upper()


def _analyze_and_store(sym: str, d: dict) -> dict:
    a = fa.analyze_stock(d["years"], d["price"], invest_settings(), bool(d.get("isFinancial")), d.get("history"))
    d.update(verdict=a["verdict"], quality=a["qualityScore"], valuation=a["valuation"], upside=a["value"]["upsidePct"])
    db.save_stock(sym, d)
    return a


def _stock_response(sym: str) -> dict:
    st = db.get_stock(sym)
    if not st:
        raise HTTPException(404, "Stock not analysed yet")
    a = fa.analyze_stock(st["years"], st["price"], invest_settings(), bool(st["is_financial"]), st["history"])
    meta = {k: st.get(k) for k in ("symbol", "name", "currency", "sector", "price", "source", "updated_at", "note")}
    meta["isFinancial"] = bool(st["is_financial"])
    t, comb = invest_timing_for(st, a)
    return {"stock": meta, "analysis": a, "timing": t, "combined": comb}


# ---------- Investing: long-term timing on weekly / daily candles (invest_timing.py) ----------
def _bench_of(sym: str) -> tuple[str, str]:
    """(Yahoo symbol, label) of the market index a stock is measured against."""
    return ("^NSEI", "NIFTY 50") if sym.upper().endswith((".NS", ".BO")) else ("^GSPC", "S&P 500")


def invest_daily(sym: str) -> list[dict]:
    """About 5 years of daily OHLC from Yahoo, fetched at most once a day per symbol. [] when offline."""
    if os.environ.get("TSA_INVEST_TIMING", "1") == "0":
        return []
    day = datetime.now(opt.IST).strftime("%Y-%m-%d")
    key = f"invdaily:{sym.upper()}"
    hit = db.kv_get(key) or {}
    if hit.get("day") == day and hit.get("candles"):
        return hit["candles"]
    try:
        cs, _ = marketdata.fetch_candles("yahoo", sym, 86400, 1825)
    except Exception:
        return hit.get("candles") or []
    cs = [{k: c[k] for k in ("t", "o", "h", "l", "c")} for c in cs if c.get("c")]
    db.kv_set(key, {"day": day, "candles": cs})
    return cs


def invest_timing_for(st: dict, a: dict) -> tuple[dict, dict]:
    sym = st["symbol"]
    daily = invest_daily(sym)
    if len(daily) < 220 and st.get("history"):      # offline / no Yahoo: the stored daily closes
        daily = [{"t": h["t"], "o": h["c"], "h": h["c"], "l": h["c"], "c": h["c"]} for h in st["history"]]
    bsym, blabel = _bench_of(sym)
    bench = invest_daily(bsym)
    t = invest_timing.analyze(daily, bench or None, blabel, a, st.get("price"))
    if t.get("ok"):
        # One balance for trading and investing: the stock's currency account sizes the long-term position.
        acc = get_account("INR" if sym.upper().endswith((".NS", ".BO")) else "USD")
        cap = float(acc.get("balance") or 0) * float(portfolio_settings().get("maxPositionPct") or 15) / 100
        for x in t["tranches"]:
            x["qty"] = int(cap / 3 / x["price"]) if x["price"] > 0 else 0
        t["sizing"] = {"currency": acc["currency"], "balance": acc.get("balance"), "positionCap": cap,
                       "maxPositionPct": float(portfolio_settings().get("maxPositionPct") or 15)}
    return t, invest_timing.combine(a.get("verdict"), t)


INVEST_ALERT = {"BUY NOW", "BUY A STARTER"}


def invest_watch_once(force: bool = False) -> dict:
    """Once a day after the Indian close (16:00 IST): re-read every Investing stock and alert on Telegram when one
    newly becomes a buy (enters its buy zone in an uptrend, with qualifying fundamentals)."""
    day = datetime.now(opt.IST).strftime("%Y-%m-%d")
    stt = db.kv_get("invwatch") or {}
    if not force and stt.get("day") == day:
        return stt
    prev = stt.get("verdicts") or {}
    acc = get_account()
    now_v, sent = {}, []
    for row in db.list_stocks():
        st = db.get_stock(row["symbol"])
        if not st:
            continue
        try:
            a = fa.analyze_stock(st["years"], st["price"], invest_settings(), bool(st["is_financial"]), st["history"])
            t, comb = invest_timing_for(st, a)
        except Exception:
            continue
        now_v[st["symbol"]] = comb["verdict"]
        if comb["verdict"] in INVEST_ALERT and prev.get(st["symbol"]) not in INVEST_ALERT \
                and acc.get("tgEnabled", True) and acc.get("tgInvest", True) and notify.configured():
            notify.once(f"inv:{st['symbol']}:{day}", notify.invest_buy(st["symbol"], st.get("name"), comb, t, a,
                                                                       "₹" if st["symbol"].upper().endswith((".NS", ".BO")) else "$"))
            sent.append(st["symbol"])
    stt = {"day": day, "verdicts": now_v, "sent": sent, "t": now_ms()}
    db.kv_set("invwatch", stt)
    return stt


def _invest_watch_loop() -> None:
    while not _invest_stop.wait(1800):
        try:
            n = datetime.now(opt.IST)
            if n.hour >= 16:
                invest_watch_once()
        except Exception as e:
            print("invest watch:", e)


_invest_stop = threading.Event()


@app.post("/api/invest/watch/run")
def invest_watch_run():
    """Run the daily long-term buy-zone check now (alerts only for stocks that newly became buys)."""
    return invest_watch_once(force=True)


@app.get("/api/invest/provider")
def invest_provider():
    return provider_status()


@app.get("/api/invest/template", response_class=PlainTextResponse)
def invest_template():
    return fa.TEMPLATE


@app.get("/api/invest/settings")
def get_invest_settings():
    return invest_settings()


@app.put("/api/invest/settings")
def put_invest_settings(body: InvestSettingsModel):
    db.kv_set("invest", body.model_dump())
    for st in db.list_stocks():
        full = db.get_stock(st["symbol"])
        _analyze_and_store(st["symbol"], {**full, "isFinancial": bool(full["is_financial"])})
    return invest_settings()


@app.get("/api/invest/stocks")
def invest_list():
    return db.list_stocks()


@app.get("/api/invest/stocks/{symbol}")
def invest_get(symbol: str):
    return _stock_response(_norm_symbol(symbol))


@app.post("/api/invest/stocks/manual")
def invest_manual(body: ManualStock):
    sym = _norm_symbol(body.symbol)
    try:
        years = fa.parse_financials_csv(body.financialsCsv)
        hist = fa.parse_price_csv(body.priceCsv) if body.priceCsv else None
    except ValueError as e:
        raise HTTPException(422, str(e))
    _analyze_and_store(sym, {"name": body.name or sym, "currency": body.currency, "sector": body.sector,
                             "isFinancial": body.isFinancial, "price": body.price, "years": years,
                             "history": hist, "source": "manual"})
    return _stock_response(sym)


class ScreenerUpload(BaseModel):
    symbol: Optional[str] = Field(None, max_length=40)
    fileBase64: str = Field(min_length=10, max_length=15_000_000)
    price: Optional[float] = Field(None, gt=0)
    isFinancial: bool = False


@app.post("/api/invest/stocks/screener")
def invest_screener(body: ScreenerUpload):
    try:
        raw = base64.b64decode(body.fileBase64.split(",")[-1], validate=False)
        d = parse_screener_xlsx(raw)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if body.price:
        d["price"] = body.price
    if not d.get("price"):
        raise HTTPException(422, "No current price in the file; enter it in the price box.")
    sym = _norm_symbol(body.symbol or (d.get("name") or "").split()[0] if (body.symbol or d.get("name")) else "")
    if not sym:
        raise HTTPException(422, "Enter a symbol (the file has no company name).")
    d["name"] = d.get("name") or sym
    d["isFinancial"] = body.isFinancial
    _analyze_and_store(sym, d)
    return _stock_response(sym)


@app.post("/api/invest/stocks/{symbol}/fetch")
def invest_fetch(symbol: str, source: Literal["auto", "yfinance", "sec"] = "auto"):
    sym = _norm_symbol(symbol)
    st = provider_status()
    if not st["enabled"]:
        raise HTTPException(503, st["note"])
    try:
        d = provider_fetch(sym, source)
    except Exception as e:  # provider errors are surfaced to the user as-is
        raise HTTPException(502, f"Data provider error: {e}")
    _analyze_and_store(sym, d)
    return _stock_response(sym)


@app.put("/api/invest/stocks/{symbol}/price")
def invest_price(symbol: str, body: PriceUpdate):
    sym = _norm_symbol(symbol)
    st = db.get_stock(sym)
    if not st:
        raise HTTPException(404, "Stock not analysed yet")
    _analyze_and_store(sym, {**st, "price": body.price, "isFinancial": bool(st["is_financial"])})
    return _stock_response(sym)


@app.delete("/api/invest/stocks/{symbol}")
def invest_delete(symbol: str):
    if not db.delete_stock(_norm_symbol(symbol)):
        raise HTTPException(404, "Not found")
    return {"ok": True}


# ---------- the trade terminal: every market, live P&L, the account balance, journal -> learning. No orders.
class OptLeg(BaseModel):
    symbol: str = Field(min_length=1, max_length=40)       # NIFTY, BANKNIFTY, RELIANCE ...
    expiry: Optional[str] = Field(None, max_length=10)     # YYYY-MM-DD; default the nearest
    strike: float = Field(gt=0)
    kind: Literal["CE", "PE"]


class PaperOpen(BaseModel):
    instrumentId: Optional[int] = None              # a chart instrument (crypto, forex, stocks, indices)
    option: Optional[OptLeg] = None                 # or an Indian option (premium prices)
    direction: Literal["LONG", "SHORT"]             # for an option: LONG = you bought it, SHORT = you sold it
    entry: float = Field(gt=0)
    stop: float = Field(gt=0)
    target: Optional[float] = Field(None, gt=0)
    qty: Optional[float] = Field(None, gt=0)       # units (oz, coins, shares); or give lots
    lots: Optional[float] = Field(None, gt=0)
    margin: Optional[float] = Field(None, gt=0)    # what your broker blocked, if you know it
    notes: Optional[str] = Field(None, max_length=1000)

    @model_validator(mode="after")
    def one_market(self):
        if (self.instrumentId is None) == (self.option is None):
            raise ValueError("Give either instrumentId (a chart) or option (an Indian option), not both.")
        return self


class PaperClose(BaseModel):
    exit: Optional[float] = Field(None, gt=0)       # default: the live price


def mark_price(inst: dict) -> Optional[float]:
    px = live.latest_price(inst["id"])
    if px is None:
        cs = db.get_candles(inst["id"], 1)
        px = cs[-1]["c"] if cs else None
    return px


def setup_name(p: dict) -> Optional[str]:
    """A stable name for the kind of setup a plan is, so your results can be grouped by it."""
    if not p or not p.get("direction"):
        return None
    if p.get("engine") == "topdown":
        k = (p.get("poi") or {}).get("kind")
        return f"top-down {k}" if k else "top-down"
    return p.get("engine") or "classic"


_opt_live: dict = {}     # (symbol, expiry) -> (t, raw chain rows): a live read for open option trades, 30 s


def _opt_rows(sym: str, expiry: str) -> Optional[list[dict]]:
    key = (sym, expiry)
    hit = _opt_live.get(key)
    if hit and now_ms() - hit[0] < 30_000:
        return hit[1]
    try:
        meta = _opt_meta(sym)
        ex = next((e for e in meta["expiries"] if e["date"] == expiry), None)
        if not ex:
            return None
        rows, spot, _ts, src = _fetch_chain(sym, meta, ex)
    except Exception:
        return hit[1] if hit else None
    _opt_live[key] = (now_ms(), rows)
    if oichain.market_open(now_ms()) and spot:
        oichain.store(sym, expiry, now_ms(), spot, src, rows)    # also a data point for the OI flow and the grading
    return rows


def opt_mark(o: dict) -> Optional[float]:
    rows = _opt_rows(o["symbol"], o["expiry"])
    r = next((r for r in rows or [] if r.get("strike") == o["strike"]), None)
    side = r and r.get("ce" if o["kind"] == "CE" else "pe")
    return float(side["ltp"]) if side and side.get("ltp") else None


def _close_terminal(tr: dict, px: float, reason: str, t: int, mfe: Optional[float] = None, mae: Optional[float] = None):
    out = paper.close({**tr, **({"mfe_r": mfe, "mae_r": mae} if mfe is not None else {})}, px, reason, t)
    if not paper.is_opt(tr):
        adapt.update(current_variant, base_weights())
    return out


def grade_paper(inst: dict, candles: list[dict]) -> None:
    acc = get_account()
    idy = intraday_on(inst, acc)
    for tr in db.paper_list(inst["id"], "open"):
        xb = intraday.exit_by_ms(tr["opened_t"], intraday.config(acc)["exitMin"]) if idy else None
        g = paper.grade(tr, candles, inst["candle_sec"], now_ms(), exit_by=xb)
        if not g:
            continue
        db.paper_update(tr["id"], mfe_r=g["mfe_r"], mae_r=g["mae_r"])
        if g.get("close") is not None:
            _close_terminal(tr, g["close"], g["reason"], g["t"], g["mfe_r"], g["mae_r"])


def grade_paper_options(sym: Optional[str] = None, live_px: bool = False) -> None:
    """Option trades: stop / target / 15:15 on the stored chain snapshots (and a live read when live_px)."""
    intraday = bool(get_account().get("optionsIntraday", True))
    for tr in db.paper_list(status="open"):
        o = tr.get("opt")
        if not o or (sym and o["symbol"] != sym):
            continue
        prices = paper.snap_prices(db.oi_snaps(o["symbol"], o["expiry"], tr["opened_t"]), o["strike"], o["kind"])
        if live_px and (px := opt_mark(o)) is not None:
            prices.append((now_ms(), px))
        g = paper.grade_option(tr, prices, now_ms(), intraday)
        if not g:
            continue
        db.paper_update(tr["id"], mfe_r=g["mfe_r"], mae_r=g["mae_r"], last_px=g.get("last"))
        if g.get("close") is not None:
            _close_terminal(tr, g["close"], g["reason"], g["t"], g["mfe_r"], g["mae_r"])


def fill_shadows(rows: list[dict]) -> None:
    """Store the forward test's R for the same setup next to each closed trade (once that shadow trade has closed)."""
    for r in rows:
        if r["status"] != "closed" or r.get("shadow_r") is not None or r.get("with_plan") != 1:
            continue
        o = r.get("opt")
        if o:
            sr = db.shadow_opt(o["symbol"], f"{o['strike']:g} {o['kind']}", r["opened_t"]) if r["direction"] == "LONG" else None
        elif r.get("instrument_id") and r.get("plan_t"):
            sr = db.shadow_spot(r["instrument_id"], r["plan_t"], current_variant(r["instrument_id"]))
        else:
            sr = None
        if sr is not None:
            db.paper_update(r["id"], shadow_r=sr)
            r["shadow_r"] = sr


def _paper_view(tr: dict, inst: Optional[dict]) -> dict:
    out = dict(tr)
    if tr["status"] == "open":
        px = (opt_mark(tr["opt"]) or tr.get("last_px")) if tr.get("opt") else (mark_price(inst) if inst else None)
        if px is not None:
            out.update(mark=px, live=paper.pnl(tr, px))
        out["slipR"] = paper.slip_r(tr)
    return out


def all_trades() -> list[dict]:
    """Journal trades plus the terminal's: the risk desk counts both (daily loss, open risk, streaks, tilt)."""
    return sorted(db.get_trades() + db.paper_list(limit=5000), key=lambda t: -t["opened_t"])


DESK_KEYS = ("canTrade", "level", "reasons", "effectiveRiskPct", "todayPnl", "todayTrades", "remainingDailyLoss",
             "drawdownPct", "consecutiveLosses")


def _terminal(rows: list[dict], insts: dict) -> dict:
    """Open trades with live P&L, and per currency account: balance, equity, margin and its risk desk."""
    open_ = [{**_paper_view(r, insts.get(r["instrument_id"])), "ccy": trade_ccy(r, insts)} for r in rows if r["status"] == "open"]
    have = set(accounts()) | {r["ccy"] for r in open_}
    out = []
    for c in [x for x in CURRENCIES if x in have] + sorted(have - set(CURRENCIES)):
        acc = get_account(c)
        desk = desk_status(acc, trades_in(c))
        out.append({**paper.account_view(acc, [r for r in open_ if r["ccy"] == c]),
                    "desk": {k: desk[k] for k in DESK_KEYS}})
    return {"open": open_, "accounts": out}


def _acct_of(term: dict, ccy: str) -> dict:
    return next((a for a in term["accounts"] if a["currency"] == ccy),
                {**paper.account_view(get_account(ccy), []), "desk": {k: None for k in DESK_KEYS} | {"canTrade": True, "reasons": [], "effectiveRiskPct": get_account(ccy)["riskPct"]}})


def _option_signal(o: OptLeg, direction: str) -> dict:
    """What the options read said for this contract when you took it (best effort: no chain, no signal)."""
    try:
        a = options_analysis(o.symbol, o.expiry)
    except Exception:
        return {}
    label = f"{o.strike:g} {o.kind}"
    card = next((c for c in (a.get("menu") or {}).get("buy") or [] if c["label"] == label), None)
    ib = a.get("indexBias") or {}
    if ib:
        kind = ((ib.get("lock") or {}).get("kind") if (ib.get("lock") or {}).get("status") in ("new", "active")
                else None) or (ib.get("plan") or {}).get("kind") or "market"
        setup = f"index option {kind}"
    else:
        setup = "stock option " + (setup_name(a.get("plan") or {}) or "").strip() if a.get("plan") else "stock option"
    v = a.get("verdict") or ""
    with_plan = (1 if card and v in ("TRADE", "HOLD") else 0) if direction == "LONG" else (1 if v.startswith("SELL") else 0)
    if direction == "SHORT" and with_plan:
        setup = "index option walled sell" if ib else "stock option sell"
    # without a live call the card is only a preview priced at a far-off entry: no signal to compare your fill with
    return {"a": a, "card": card if with_plan and direction == "LONG" else None, "setup": setup.strip() if with_plan else None,
            "verdict": v, "with_plan": with_plan,
            "checks": [{"key": c["key"], "vote": c.get("vote")} for c in ib.get("checks") or []] or None}


@app.post("/api/paper")
def paper_open(req: PaperOpen):
    d = 1 if req.direction == "LONG" else -1
    if (req.entry - req.stop) * d <= 0:
        raise HTTPException(422, "The stop-loss must be below entry for a buy and above entry for a sell.")
    if req.target is not None and (req.target - req.entry) * d <= 0:
        raise HTTPException(422, "The target must be above entry for a buy and below entry for a sell.")
    ccy = "INR" if req.option else ccy_of(db.get_instrument(req.instrumentId))
    acc = get_account(ccy)
    lev = float(acc.get("leverage") or 1)
    warnings: list[str] = []
    if req.option:
        o = req.option
        sym = o.symbol.strip().upper()
        meta = _opt_meta(sym)
        ex = next((e for e in meta["expiries"] if e["date"] == o.expiry), None) if o.expiry else meta["expiries"][0]
        if not ex:
            raise HTTPException(422, f"{sym} has no expiry on {o.expiry}.")
        lot = float(meta["lotSize"])
        qty = req.qty or ((req.lots or 0) * lot)
        if not qty:
            raise HTTPException(422, "Give the size: lots or quantity.")
        sig = _option_signal(OptLeg(symbol=sym, expiry=ex["date"], strike=o.strike, kind=o.kind), req.direction)
        a, card = sig.get("a") or {}, sig.get("card")
        try:
            inst_id = _opt_underlying(meta, sym)["id"]
        except Exception:
            inst_id = None
        opt_d = {"symbol": sym, "expiry": ex["date"], "expiryMs": ex["t"], "strike": o.strike, "kind": o.kind,
                 "lot": lot, "underlyingType": meta["underlyingType"], "spot": a.get("spot")}
        margin, note = paper.margin_for(req.direction, req.entry, qty, 1.0, lev, opt_d, a.get("spot"), req.margin)
        row = {"instrument_id": inst_id, "label": f"{sym} {o.strike:g} {o.kind} {ex['date'][5:]}", "opt": opt_d,
               "multiplier": 1.0, "lots": qty / lot, "lot_units": lot, "fee_pct": 0.0,
               "plan_verdict": sig.get("verdict"), "plan_direction": "LONG" if card else None,
               "plan_score": (a.get("indexBias") or {}).get("score"), "checks": None, "setup": sig.get("setup"),
               "plan_entry": card["entry"] if card and req.direction == "LONG" else None,
               "plan_stop": card["stop"] if card and req.direction == "LONG" else None,
               "with_plan": sig.get("with_plan") if sig else None}
    else:
        inst = _require(req.instrumentId)
        spec = spec_of(inst)
        hint = contract_hint(inst, spec)
        unit = (hint or {}).get("units") or float(spec.get("lotSize") or 1)
        qty = req.qty or ((req.lots or 0) * unit)
        if not qty:
            raise HTTPException(422, "Give the size: lots or units.")
        mult = float(spec.get("multiplier") or 1)
        candles = load_candles(inst["id"])
        p = stable_view(inst, candles, make_plan(inst, candles), commit=False) if candles else {}
        live_ = p.get("verdict") in ("TAKE", "CONSIDER")
        margin, note = paper.margin_for(req.direction, req.entry, qty, mult, lev, None, None, req.margin)
        row = {"instrument_id": inst["id"], "label": inst["label"], "multiplier": mult, "lots": qty / unit,
               "lot_units": unit, "fee_pct": fee_of(inst, acc), "plan_verdict": p.get("verdict"),
               "plan_direction": p.get("direction"), "plan_score": p.get("score"), "plan_t": p.get("t"),
               "checks": {c["key"]: c["ok"] for c in p.get("checks") or []} or None,
               "patterns": [{k: x.get(k) for k in ("name", "tf", "status", "dir")} for x in p.get("patterns") or []][:6] or None,
               "with_plan": (1 if live_ and p.get("direction") == req.direction else 0) if p.get("direction") else None,
               "setup": setup_name(p) if live_ and p.get("direction") == req.direction else None,
               "plan_entry": p.get("entry") if live_ else None, "plan_stop": p.get("stop") if live_ else None}
    if note:
        warnings.append(note)
    # The account: margin against free margin (refused, as a broker would), and the risk desk's rules (recorded).
    rows = db.paper_list(limit=5000)
    insts = {i["id"]: i for i in db.list_instruments()}
    term = _terminal(rows, insts)
    risk_amt = abs(req.entry - req.stop) * qty * row["multiplier"]
    av = _acct_of(term, ccy)
    if av["balance"] > 0:
        if margin > av["freeMargin"] + 1e-9:
            raise HTTPException(422, f"Not enough free margin: this trade needs {margin:,.2f} {av['currency']}, "
                                     f"{max(0.0, av['freeMargin']):,.2f} is free (equity {av['equity']:,.2f}, "
                                     f"{av['marginUsed']:,.2f} in use, leverage 1:{av['leverage']:g}).")
        risk_pct = 100 * risk_amt / av["balance"]
    else:
        risk_pct = None
        warnings.append(f"Set your {ccy} account balance so the terminal can track margin, P&L and the risk rules "
                        "for this trade.")
    breaks = list(av["desk"]["reasons"]) if not av["desk"]["canTrade"] else []
    allowed_pct = float(av["desk"]["effectiveRiskPct"] or acc["riskPct"])
    if risk_pct is not None and risk_pct > allowed_pct * 1.05:
        breaks.append(f"Risk {risk_pct:.2f}% of the account is above your {allowed_pct:.2f}% per trade.")
    if row.get("with_plan") == 0:
        warnings.append("This trade is not the engine's setup: it is recorded as against the engine.")
    tid = db.paper_add({**row, "direction": req.direction, "opened_t": now_ms(), "entry": req.entry,
                        "stop": req.stop, "target": req.target, "qty": qty, "risk_amount": risk_amt,
                        "margin": margin, "rule_breaks": breaks or None, "notes": req.notes, "ccy": ccy})
    out = _paper_view(db.paper_get(tid), insts.get(row["instrument_id"]))
    return {**out, "warnings": warnings + [f"Rule broken: {b}" for b in breaks],
            "record": paper.record_for(rows, row.get("setup"))}


@app.get("/api/paper")
def paper_list(instrumentId: Optional[int] = None, setup: Optional[str] = None):
    """The terminal: open trades with live P&L, the account (balance, equity, margin), the risk desk, results."""
    grade_paper_options(live_px=True)
    rows = db.paper_list(limit=5000)
    fill_shadows(rows)
    insts = {i["id"]: i for i in db.list_instruments()}
    for r in rows:
        r["ccy"] = trade_ccy(r, insts)
    term = _terminal(rows, insts)
    if instrumentId is not None:
        term["open"] = [r for r in term["open"] if r["instrument_id"] == instrumentId]
    return {**term, "closed": [r for r in rows if r["status"] == "closed"][:50], "stats": paper.stats(rows),
            "record": paper.record_for(rows, setup)}


@app.post("/api/paper/{trade_id}/close")
def paper_close(trade_id: int, body: PaperClose):
    tr = db.paper_get(trade_id)
    if not tr:
        raise HTTPException(404, "Trade not found")
    if tr["status"] != "open":
        raise HTTPException(409, "Trade already closed")
    if tr.get("opt"):
        px = body.exit or opt_mark(tr["opt"]) or tr.get("last_px")
    else:
        inst = db.get_instrument(tr["instrument_id"]) if tr["instrument_id"] else None
        px = body.exit or (mark_price(inst) if inst else None)
    if px is None:
        raise HTTPException(422, "No live price: give the exit price.")
    return _close_terminal(tr, px, "manual", now_ms())


@app.delete("/api/paper/{trade_id}")
def paper_remove(trade_id: int):
    tr = db.paper_get(trade_id)
    if not tr:
        raise HTTPException(404, "Trade not found")
    paper.remove(tr)
    return {"ok": True}


class QuickAccount(BaseModel):
    balance: float = Field(gt=0)
    currency: str = Field("USD", min_length=1, max_length=10)
    riskPct: float = Field(1.0, gt=0, le=10)
    minRR: float = Field(3.0, ge=1, le=20)
    leverage: Optional[float] = Field(None, ge=1, le=3000)


@app.post("/api/account/quick")
def account_quick(body: QuickAccount):
    """The extension's account setup: just what sizing needs. Everything else keeps its current value."""
    ccy = body.currency.upper()
    set_sub(ccy, balance=body.balance, riskPct=body.riskPct, leverage=body.leverage)
    shared = db.kv_get("account") or {}
    shared.update(minRR=body.minRR)
    if not accounts().get(shared.get("currency") or "") or shared.get("currency") is None:
        shared["currency"] = ccy       # the first account set becomes the default one
    db.kv_set("account", {k: v for k, v in shared.items() if k not in SUB_KEYS})
    with _plan_lock:
        _plan_cache.clear()
    acc = get_account(ccy)
    return {k: acc.get(k) for k in ("balance", "currency", "riskPct", "minRR", "leverage")}


@app.get("/api/accounts")
def list_accounts():
    """Every currency account: balance, peak, leverage and risk %."""
    return {"accounts": [{"currency": c, **{k: get_account(c).get(k) for k in SUB_KEYS}} for c in accounts()],
            "default": get_account()["currency"], "currencies": list(CURRENCIES)}


@app.delete("/api/accounts/{currency}")
def remove_account(currency: str):
    a = accounts()
    if a.pop(currency.upper(), None) is None:
        raise HTTPException(404, "No account in that currency")
    db.kv_set("accounts", a)
    return {"ok": True}


# ---------- Indian options (Upstox): chart direction -> option chain -> theta / expiry -> the contract to trade
OPT_INDICES = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX", "BANKEX"]


def _opt_master() -> list[dict]:
    rows = list(marketdata.upstox_master_cached("NSE"))
    try:
        rows += marketdata.upstox_master_cached("BSE")
    except Exception:  # BSE master unavailable: NSE options still work
        pass
    return rows


def _opt_meta(symbol: str) -> dict:
    try:
        meta = opt.lot_and_expiries(_opt_master(), symbol, now_ms())
    except Exception as e:
        raise HTTPException(502, f"Upstox instrument list: {e}")
    if not meta["ok"]:
        raise HTTPException(404, meta["error"])
    return meta


@app.get("/api/options/symbols")
def options_symbols():
    try:
        rows = _opt_master()
    except Exception as e:
        raise HTTPException(502, f"Upstox instrument list: {e}")
    syms = {(r.get("underlying_symbol") or "").upper(): r.get("underlying_type") for r in rows
            if r.get("instrument_type") in ("CE", "PE") and r.get("underlying_symbol")}
    idx = [x for x in OPT_INDICES if x in syms]
    stocks = sorted(k for k, v in syms.items() if v == "EQUITY")
    return {"indices": idx, "stocks": stocks, "tokenSet": bool(os.environ.get("UPSTOX_ACCESS_TOKEN"))}


@app.get("/api/options/{symbol}/expiries")
def options_expiries(symbol: str):
    return _opt_meta(symbol)


def _opt_underlying(meta: dict, symbol: str) -> dict:
    """The underlying as a normal live instrument (1m Upstox candles, auto-updated), so it gets the full top-down
    plan, the stability lock and the live forward test like any other market."""
    key = f"upstox:{meta['underlyingKey'].upper()}|60"
    inst = next((i for i in db.list_instruments() if i["key"] == key), None)
    if inst is None:
        history_fetch(HistoryFetch(source="upstox", symbol=meta["underlyingKey"], candleSec=60, days=25,
                                   label=f"{symbol} (options underlying)"))
        inst = next(i for i in db.list_instruments() if i["key"] == key)
    return inst


def _iv_history(symbol: str, atm_iv: Optional[float]) -> list[float]:
    h = db.kv_get(f"ivhist:{symbol}") or {}
    if atm_iv:
        h[datetime.now(opt.IST).strftime("%Y-%m-%d")] = atm_iv
        h = dict(sorted(h.items())[-260:])
        db.kv_set(f"ivhist:{symbol}", h)
    return list(h.values())


def _fetch_chain(sym: str, meta: dict, ex: dict) -> tuple[list[dict], Optional[float], Optional[str], str]:
    """The option chain for one expiry: the NSE website (no account needed), else Upstox when a token is set.
    Returns (rows, spot, source timestamp, source)."""
    errs = []
    for src in ("nse", "upstox"):
        if src == "upstox" and not os.environ.get("UPSTOX_ACCESS_TOKEN"):
            continue
        try:
            if src == "nse":
                rows, spot, ts = opt.parse_nse_chain(
                    marketdata.nse_option_chain(sym, ex["date"], meta["underlyingType"] == "INDEX"), ex["date"])
            else:
                rows, spot = opt.parse_upstox_chain(marketdata.upstox_option_chain(meta["underlyingKey"], ex["date"]))
                ts = None
            if rows:
                return rows, spot, ts, src
            errs.append(f"{src}: empty option chain")
        except Exception as e:
            errs.append(f"{src}: {e}")
    raise RuntimeError("; ".join(errs) or "no option-chain source available")


# The intraday OI poller: which chains to store (TSA_OI_SYMBOLS, default NIFTY and BANKNIFTY, nearest expiry).
_oi_meta: dict = {}


def _oi_targets() -> list[dict]:
    day = datetime.now(opt.IST).strftime("%Y-%m-%d")
    out = []
    for sym in [x.strip().upper() for x in os.environ.get("TSA_OI_SYMBOLS", "NIFTY,BANKNIFTY").split(",") if x.strip()]:
        m = _oi_meta.get(sym)
        if not m or m["day"] != day:
            try:
                meta = opt.lot_and_expiries(_opt_master(), sym, now_ms())
            except Exception:
                continue
            if not meta.get("ok") or not meta["expiries"]:
                continue
            m = _oi_meta[sym] = {"day": day, "meta": meta}
        ex = next((e for e in m["meta"]["expiries"] if e["t"] > now_ms()), None)
        if ex:
            out.append({"symbol": sym, "expiry": ex["date"], "ex": ex, "meta": m["meta"]})
    return out


def _oi_fetch(tg: dict):
    return _fetch_chain(tg["symbol"], tg["meta"], tg["ex"])


def _oi_flow(sym: str, expiry: str) -> dict:
    exp = datetime.strptime(expiry, "%Y-%m-%d").replace(hour=15, minute=30, tzinfo=opt.IST)
    dte = (exp.timestamp() * 1000 - now_ms()) / opt.DAY_MS
    return oichain.flow(oichain.session_snaps(sym, expiry, now_ms()), dte)


# ---------- live forward test of the index-options read (shadow trades on real premiums)
def _optfwd_grade(sym: Optional[str] = None) -> int:
    """Close the open shadow trades whose exit has happened. Returns how many closed."""
    n, now = 0, now_ms()
    by_sym: dict[str, list[dict]] = {}
    for t in db.optfwd_list(symbol=sym, status="open"):
        by_sym.setdefault(t["symbol"], []).append(t)
    for s_, trades in by_sym.items():
        try:
            candles = load_candles(_opt_underlying(_opt_meta(s_), s_)["id"])
        except Exception:
            continue
        for t in trades:
            res = optfwd.grade(t, candles, db.oi_snaps(s_, t["expiry"], t["opened_t"] - 60_000), now)
            if res:
                db.optfwd_close(t["id"], **res)
                n += 1
    for t in db.optfwd_hunt_watch(sym):    # stopped buys: did the index reach T1 anyway (a stop hunt)?
        try:
            h = optfwd.hunt(t, load_candles(_opt_underlying(_opt_meta(t["symbol"]), t["symbol"])["id"]), now)
        except Exception:
            continue
        if h is not None:
            db.optfwd_close(t["id"], hunted=h)
    return n


def _opt_forward_tick(tg: dict, now: int) -> None:
    """After each poller snapshot: grade the open shadow trades, then record the read's new suggestion (if any)."""
    _optfwd_grade(tg["symbol"])
    grade_paper_options(tg["symbol"])          # terminal option trades on the new snapshot
    a = options_analysis(tg["symbol"], tg["expiry"])
    if optfwd.record(a, now_ms()):
        ml.score_open("india", ml.india_rows(), lambda i, p_: db.optfwd_close(i, ml_p=p_))


@app.get("/api/ml")
def ml_status():
    """The filter models (display only): what they learned and their record against the rules alone."""
    return {"chart": ml.record("chart", ml.chart_rows(ml_kind)), "india": ml.record("india", ml.india_rows())}


@app.get("/api/options/forward")
def options_forward(symbol: Optional[str] = None, limit: int = Query(200, ge=1, le=2000)):
    """Shadow trades of the index-options read graded on real premiums, with win rate / R per index, side and strike."""
    _optfwd_grade(symbol.upper() if symbol else None)
    trades = db.optfwd_list(symbol=symbol, limit=limit)
    return {"summary": optfwd.summary(trades), "trades": trades,
            "running": bool(oichain.status()["running"]) and os.environ.get("TSA_OPT_FORWARD", "1") != "0"}


@app.delete("/api/options/forward")
def options_forward_clear():
    return {"deleted": db.optfwd_clear()}


@app.get("/api/options/{symbol}/flow")
def options_flow(symbol: str, expiry: Optional[str] = None):
    """Intraday option-chain flow (OI change over 5 / 15 / 30 minutes, wall shifts, PCR and straddle trend, walled)."""
    sym = symbol.strip().upper()
    if not expiry:
        meta = _opt_meta(sym)
        if not meta["expiries"]:
            raise HTTPException(404, "No upcoming expiries")
        expiry = meta["expiries"][0]["date"]
    return {"symbol": sym, "expiry": expiry, "poller": oichain.status(), **_oi_flow(sym, expiry)}


# Index bias inputs fetched straight from Upstox (public candles, no token needed), cached for a minute.
INDEX_PARTNER = {"NIFTY": "BANKNIFTY", "BANKNIFTY": "NIFTY", "FINNIFTY": "BANKNIFTY", "SENSEX": "NIFTY",
                 "BANKEX": "BANKNIFTY", "MIDCPNIFTY": "NIFTY"}
_up_cache: dict[str, tuple[float, list]] = {}


def _up_candles(key: str, days: int = 3, ttl: float = 55) -> list[dict]:
    hit = _up_cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        c, _ = marketdata.fetch_candles("upstox", key, 60, days)
    except Exception:
        c = hit[1] if hit else []
    _up_cache[key] = (time.time(), c)
    return c


def _near_future(sym: str) -> Optional[str]:
    futs = [r for r in _opt_master() if r.get("instrument_type") == "FUT"
            and (r.get("underlying_symbol") or "").upper() == sym and (r.get("expiry") or 0) > now_ms()]
    return min(futs, key=lambda r: r["expiry"])["instrument_key"] if futs else None


def _india_bias(sym: str, meta: dict, candles: list[dict], ex: dict, flow: Optional[dict] = None,
                entry_style: Optional[str] = None) -> dict:
    fut_key = _near_future(sym)
    partner = INDEX_PARTNER.get(sym)
    pc = None
    if partner:
        try:
            pm = opt.lot_and_expiries(_opt_master(), partner, now_ms())
            pc = (partner, _up_candles(pm["underlyingKey"])) if pm.get("ok") else None
        except Exception:
            pc = None
    return india.analyze(sym, candles, now_ms(), fut=_up_candles(fut_key) if fut_key else None,
                         vix=_up_candles("NSE_INDEX|India VIX", 4), partner=pc,
                         flow=flow if flow is not None else _oi_flow(sym, ex["date"]),
                         entry_style=entry_style or get_account().get("indiaEntry", "market"))


@app.get("/api/options/{symbol}/bias")
def options_bias(symbol: str):
    """Intraday bias of an index (NIFTY, BANKNIFTY ...) with the levels and an index-level entry / stop / targets."""
    sym = symbol.strip().upper()
    meta = _opt_meta(sym)
    if meta["underlyingType"] != "INDEX":
        raise HTTPException(422, f"{sym} is not an index: the intraday index bias is for NIFTY, BANKNIFTY ...")
    if not meta["expiries"]:
        raise HTTPException(404, "No upcoming expiries")
    inst = _opt_underlying(meta, sym)
    candles = load_candles(inst["id"])
    if not candles:
        raise HTTPException(502, "No candles for the index yet")
    return {"expiry": meta["expiries"][0], **_india_bias(sym, meta, candles, meta["expiries"][0])}


@app.get("/api/options/{symbol}")
def options_analysis(symbol: str, expiry: Optional[str] = None):
    sym = symbol.strip().upper()
    meta = _opt_meta(sym)
    if not meta["expiries"]:
        raise HTTPException(404, "No upcoming expiries")
    ex = next((e for e in meta["expiries"] if e["date"] == expiry), None) or meta["expiries"][0]
    now = now_ms()
    acc = get_account()
    try:
        inst = _opt_underlying(meta, sym)
    except HTTPException as e:
        raise HTTPException(e.status_code, f"Underlying candles: {e.detail}")
    candles = load_candles(inst["id"])
    if not candles:
        raise HTTPException(502, "No candles for the underlying yet")
    p = stable_view(inst, candles, make_plan(inst, candles), commit=False)
    spot_chart = candles[-1]["c"]

    # Chart patterns on closed 15m and 1h candles.
    pats = []
    for tf, lab in ((900, "15m"), (3600, "1h")):
        pats += patterns.detect(closed_resample(candles, inst["candle_sec"], tf), lab)["patterns"]
    conf = [x for x in pats if x["status"] == "confirmed" and x["dir"]]
    pat_bias = None
    if conf:
        b = sum(1 if x["dir"] == "bull" else -1 for x in conf)
        pat_bias = "bull" if b > 0 else "bear" if b < 0 else None

    # Option chain: the NSE website (no account needed), else Upstox when a token is set.
    chain, chain_err, chain_src, chain_ts = None, None, None, None
    try:
        rows, spot0, chain_ts, chain_src = _fetch_chain(sym, meta, ex)
        chain = opt.analyze_chain(rows, spot0 or spot_chart, ex["t"], now)
        if not chain.get("ok"):
            chain_err, chain = f"{chain_src}: {chain.get('error')}", None
        elif oichain.market_open(now) and now - oichain._state.get(sym, {}).get("last", 0) > 60_000:
            # every chain read during the session is also an OI-flow data point (unless the poller just stored one)
            if oichain.store(sym, ex["date"], now, chain["spot"], chain_src, rows):
                oichain._state.setdefault(sym, {"fails": 0})["last"] = now
    except Exception as e:
        chain_err = str(e)
    flow = _oi_flow(sym, ex["date"])
    spot = chain["spot"] if chain else spot_chart
    rv = opt.realised_vol(candles, inst["candle_sec"])
    ivr = opt.iv_regime(chain and chain.get("atmIv"), rv, _iv_history(sym, chain and chain.get("atmIv")))

    # Theta / expiry: the ATM contract (or the recommended one), with the live IV or, without a chain, realised vol.
    dte = (ex["t"] - now) / opt.DAY_MS
    step = min((abs(a["strike"] - b["strike"]) for a, b in zip(chain["rows"], chain["rows"][1:])), default=50) \
        if chain else 50
    atm_k = chain["atmStrike"] if chain else round(spot / step) * step
    iv_for = (chain and chain.get("atmIv")) or rv or 0.15
    direction = p.get("direction") if p.get("verdict") in ("TAKE", "CONSIDER") else None
    u = {"entry": p.get("entry"), "stop": p.get("stop"), "target": p.get("target"), "tp1": p.get("tp1")}
    ib = None
    if meta["underlyingType"] == "INDEX":
        # Index options are traded intraday on the index's own read (OI flow, futures VWAP / OI, opening range,
        # fast structure, CPR, VIX, SMT), not the top-down chart plan.
        ib = _india_bias(sym, meta, candles, ex, flow, acc.get("indiaEntry", "market"))
        indialock.check(sym, ib, candles, now)     # a locked setup replaces the fresh plan (its levels never move)
        ip = ib.get("plan")
        held = (ib.get("lock") or {}).get("status") in ("active", "new")
        # A walled market only rules out a market entry: a sweep or breakout setup is the way through the walls.
        direction = ip["direction"] if ip and (held or not ib["blocked"] and (
            ib["regime"] != "walled" or ip.get("kind") in ("sweep", "breakout"))) else None
        if ip:
            u = {"entry": ip["entry"], "stop": ip["stop"], "target": ip["tp2"], "tp1": ip["tp1"]}
    kind = "PE" if direction == "SHORT" else "CE"

    # Fundamentals for stock options (from Investing mode).
    fund = None
    if meta["underlyingType"] == "EQUITY":
        st = db.get_stock(f"{sym}.NS") or db.get_stock(sym)
        if st:
            a = fa.analyze_stock(st["years"], st["price"], invest_settings(), bool(st["is_financial"]), st["history"])
            fund = {"symbol": st["symbol"], "verdict": a["verdict"], "quality": a["qualityScore"],
                    "valuation": a["valuation"], "updated": st.get("updated_at")}
        else:
            fund = {"symbol": f"{sym}.NS", "verdict": None,
                    "note": f"Not analysed yet: open Investing and fetch {sym}.NS for the fundamentals check."}

    rec = None
    menu = None
    pick_buy = None
    style_trades: dict = {}
    if chain:
        inr = get_account("INR")          # Indian options are sized from the INR account
        risk_amt = float(inr.get("balance") or 0) * float(inr.get("riskPct") or 0) / 100 or None
        eta = None
        a1 = (p.get("exitRules") or {}).get("atrEntry")
        if ib and direction:
            # Covering D ATRs of 5m candles takes about 5 * D² minutes; intraday, so never past 15:15.
            left = max(15, india.EXIT_BY_MIN - (datetime.now(opt.IST).hour * 60 + datetime.now(opt.IST).minute))
            eta = min(left, max(15, 5 * (abs(u["target"] - u["entry"]) / ib["atr5"]) ** 2))
        elif direction and p.get("target") is not None and a1:
            # Rough time to target: covering D ATRs of 1m candles takes about D² / 2 minutes, clamped to 15 min-3 days
            # (intraday stock options: to the time left before the 15:15 exit).
            cap = 3 * 375
            if intraday_on(inst, acc):
                cap = max(15, (intraday.exit_by_ms(now, intraday.config(acc)["exitMin"]) - now) / 60_000)
            eta = min(cap, max(15, (abs(p["target"] - p["entry"]) / a1) ** 2 / 2))
        rec = opt.recommend(direction, {**u, "etaMin": eta}, chain, ex["t"], now,
                            meta["lotSize"], risk_amt, ivr)
        k_theta = rec["legs"][0]["strike"] if rec.get("legs") else atm_k
        iv_theta = rec["legs"][0]["iv"] if rec.get("legs") else iv_for
        if ib:
            # Index options: ATM and ITM to buy, hedged spreads to sell. Built from the index plan even when the
            # time of day blocks a trade (marked as a preview), so the levels can be studied before / after hours.
            ip = ib.get("plan")
            pdir = ip["direction"] if ip else None
            n_ist = datetime.now(opt.IST)
            exit_ms = int(n_ist.replace(hour=15, minute=15, second=0, microsecond=0).timestamp() * 1000)
            m_eta = 60.0
            if ip:
                left = max(15, india.EXIT_BY_MIN - (n_ist.hour * 60 + n_ist.minute))
                m_eta = min(left, max(15, 5 * (abs(ip["tp2"] - ip["entry"]) / ib["atr5"]) ** 2))
            menu = opt.strike_menu(pdir, ip and {k: ip[k] for k in ("entry", "stop", "tp1", "tp2")}, chain, ex["t"], now,
                                   meta["lotSize"], risk_amt, ivr, flow.get("walled"), ib["atr5"], exit_ms, m_eta)
            menu["preview"] = bool(ib["blocked"])
            if ip:
                for c in menu["buy"]:
                    c.update(tp1At=ip.get("tp1At"), tp2At=ip.get("tp2At"), stopAt=ip.get("stopAt"), indexStop=ip["stop"],
                             indexTp1=ip["tp1"], indexTp2=ip["tp2"], indexEntry=ip["entry"])
            # The live test's two entry styles, each from its own plan, priced on the same chain (optfwd.py).
            es, mp = ib.get("entrySetup") or {}, ib.get("marketPlan")
            rp = es.get("plan") if es.get("stage") == "ready" else mp if es.get("stage") == "trend" else None
            walled_now = ib["regime"] == "walled"
            for name, pl in (("market", mp if not walled_now else None),
                             ("range", rp if rp and (not walled_now or rp.get("kind") in ("sweep", "breakout")) else None)):
                if not pl or ib["blocked"]:
                    continue
                left = max(15, india.EXIT_BY_MIN - (n_ist.hour * 60 + n_ist.minute))
                mm = opt.strike_menu(pl["direction"], {k: pl[k] for k in ("entry", "stop", "tp1", "tp2")}, chain, ex["t"],
                                     now, meta["lotSize"], risk_amt, ivr, flow.get("walled"), ib["atr5"], exit_ms,
                                     min(left, max(15, 5 * (abs(pl["tp2"] - pl["entry"]) / ib["atr5"]) ** 2)))
                pk = next((c for c in mm["buy"] if mm.get("pick") and c["label"] == mm["pick"].get("label")), None)
                if pk and pk["rr2"] >= 1.5:
                    style_trades[name] = {"plan": pl, "cards": mm["buy"], "pick": pk["label"]}
            pick_buy = next((c for c in menu["buy"] if menu["pick"] and c["label"] == menu["pick"].get("label")), None)
            if pick_buy:
                k_theta, iv_theta = pick_buy["strike"], pick_buy["iv"]
        elif intraday_on(inst, acc):
            # Stock options on the Trading tab are intraday too: ATM and one-ITM to buy, priced for the hours left
            # before 15:15 (theta over hours, not days), on the stock's own intraday plan.
            b5 = closed_resample(candles, inst["candle_sec"], 300, NSE_OPEN_ANCHOR_MS)[-60:]
            atr5 = india._atr(b5) or abs(spot) * 0.002
            exit_ms = intraday.exit_by_ms(now, intraday.config(acc)["exitMin"])
            lv = {"entry": p.get("entry"), "stop": p.get("stop"), "tp1": p.get("tp1"), "tp2": p.get("tp2") or p.get("target")}
            have = all(lv[k] is not None for k in lv)
            menu = opt.strike_menu(direction if have else None, lv if have else None, chain, ex["t"], now,
                                   meta["lotSize"], risk_amt, ivr, flow.get("walled"), atr5, exit_ms,
                                   min(max(15, (exit_ms - now) / 60_000), eta or 60))
            menu["preview"] = direction is None
            if have:
                for c in menu["buy"]:
                    c.update(indexStop=lv["stop"], indexTp1=lv["tp1"], indexTp2=lv["tp2"], indexEntry=lv["entry"])
            pick_buy = next((c for c in menu["buy"] if menu["pick"] and c["label"] == menu["pick"].get("label")), None)
            if pick_buy:
                k_theta, iv_theta = pick_buy["strike"], pick_buy["iv"]
    else:
        k_theta, iv_theta = atm_k, iv_for
    decay = opt.theta_profile(spot, k_theta, kind, iv_theta, ex["t"], now)

    # The checklist an options desk runs before the order.
    checks = []

    def chk(label, ok, detail, hard=False):
        checks.append({"label": label, "ok": ok, "detail": detail, "hard": hard})

    dir_word = {"LONG": "bull", "SHORT": "bear"}.get(direction or "", None)
    if ib:
        chk("Index bias (intraday: OI flow, futures VWAP / OI, opening range, structure, CPR, VIX, SMT)",
            direction is not None, f"{ib['bias']} {ib['score']:+d}: {ib['headline'][:200]}", hard=True)
    else:
        rt = p.get("roleTfs") or {}
        chk("Chart setup (top-down: " + " → ".join(f"{tf_label(rt[k])} {n}" for k, n in (
            ("bias", "bias"), ("levels", "level"), ("confirm", "confirm"), ("entry", "entry")) if rt.get(k)) + ")",
            direction is not None,
            f"{p['verdict']}{' ' + p['direction'] if p.get('direction') else ''}: {p.get('headline', '')[:160]}", hard=True)
    chk("Chart patterns don't contradict", None if not conf else (pat_bias in (None, dir_word) if dir_word else None),
        "; ".join(f"{x['name']} {x['tf']} ({x['status']})" for x in pats[:5]) or "no clear pattern")
    if chain:
        chk("Option chain agrees (writers' positioning)",
            None if chain["sentiment"] == "neutral" or not dir_word else chain["sentiment"] == dir_word,
            f"{chain['sentiment']}: " + ("; ".join(chain["notes"]) or "no strong positioning"))
        wall = chain.get("callWall") if direction == "LONG" else chain.get("putWall") if direction == "SHORT" else None
        if wall and u.get("target") is not None:
            d = 1 if direction == "LONG" else -1
            room = (wall - spot) * d > 0 and (u["target"] - wall) * d > 0
            chk("No OI wall between price and the target", not room,
                f"{'call' if d > 0 else 'put'} wall {wall:g} {'blocks' if room else 'is beyond'} the target {u['target']:.6g}")
        chk("IV suits the trade", None if direction is None else
            ivr["state"] != "expensive" or (rec or {}).get("structure") == "debit spread",
            f"ATM IV {100 * (ivr['atmIv'] or 0):.1f}%" + (f", {ivr['ivToRv']:.2f}× realised" if ivr["ivToRv"] else "")
            + (f", IV rank {ivr['ivRank']:.0f}" if ivr["ivRank"] is not None else "") + f": {ivr['state']}")
        if pick_buy and direction:
            chk("Option reward/risk after theta ≥ 1.5", pick_buy["rr2"] >= 1.5,
                f"{pick_buy['label']}: {pick_buy['rr1']:.2f}R to T1, {pick_buy['rr2']:.2f}R to T2 on premium", hard=True)
        elif rec and rec.get("rr") is not None and not ib:
            chk("Option reward/risk after theta ≥ 1.5", rec["rr"] >= 1.5, f"{rec['rr']:.2f}:1 on premium", hard=True)
    if flow.get("ok") and not flow.get("warming"):
        if ib is None:  # stock options; for indices the OI flow is already part of the index bias
            chk("Intraday OI flow agrees (last 5-30 min)",
                None if flow["bias"] == "neutral" or not dir_word else flow["bias"] == dir_word,
                f"{flow['bias']}: " + ("; ".join(flow["reasons"][:4]) or "no clear writing either way"))
        wl = flow["walled"]
        if wl.get("walled"):
            chk("Price not walled between OI walls", False if direction else None, wl["note"])
    chk("Enough time to expiry", dte >= 1 or (direction is not None and dte > 0.1),
        f"{dte:.1f} days to {ex['date']}{' (weekly)' if ex['weekly'] else ''}")
    if fund is not None:
        chk("Fundamentals (stock options)", None if not fund.get("verdict") else
            (fund["verdict"] != "AVOID" if direction == "LONG" else True), fund.get("verdict") or fund.get("note"))
    vol_note = None
    if meta["underlyingType"] == "INDEX":
        vol_note = "Index candles carry no volume; option-chain volume and OI stand in for it."
    if chain and chain.get("pcrVolume") is not None:
        chk("Options volume", True, f"put/call volume ratio {chain['pcrVolume']:.2f}")

    hard_fail = any(c["hard"] and c["ok"] is False for c in checks)
    conflicts = sum(1 for c in checks if not c["hard"] and c["ok"] is False)
    if not chain:
        verdict = "CHART ONLY"
        head = f"Chart: {p.get('headline', '')}. Option chain unavailable ({chain_err})."
    elif hard_fail or direction is None:
        verdict = "NO TRADE"
        head = (rec or {}).get("why", [""])[0] if direction is None else \
            "The chart setup is there, but the option doesn't pay enough after theta."
        if direction is None and (flow.get("walled") or {}).get("walled"):
            head = flow["walled"]["note"]
        elif direction is None and ib:
            head = ib["headline"]
    elif conflicts >= 2:
        verdict = "WAIT"
        head = f"{direction} on the chart, but {conflicts} option-side checks disagree. Wait for them to line up."
    elif pick_buy:
        verdict = "TRADE"
        b = pick_buy
        alt = next((c for c in menu["buy"] if c is not b), None)
        head = (f"BUY {sym} {b['label']} ({b['tag']}, {ex['date']}) at ₹{b['entryZone'][0]:.1f}–{b['entryZone'][1]:.1f} · "
                f"SL ₹{b['stop']:.1f} · T1 ₹{b['tp1']:.1f} · T2 ₹{b['tp2']:.1f} · {b['lots'] or 0} lot(s) of {meta['lotSize']}"
                + (f". Or {alt['tag']} {alt['label']} at ₹{alt['entry']:.1f}" if alt else ""))
    else:
        verdict = "TRADE"
        lg = rec["legs"]
        head = (f"{rec['structure'].upper()}: " + " / ".join(f"{x['action']} {sym} {x['strike']:g} {x['kind']}" for x in lg)
                + f" ({ex['date']}) · {rec['lots'] or 0} lot(s) of {meta['lotSize']}")
    if ib and menu and menu["sell"] and (flow.get("walled") or {}).get("walled") and not ib["blocked"] and not direction:
        verdict = "SELL (walled)"
        head = (f"WALLED {flow['walled']['support']:g}–{flow['walled']['resistance']:g}: "
                + " and ".join(f"{x['label']} (₹{x['creditPerLot']:,.0f}/lot credit)" for x in menu["sell"])
                + ". Buying CE/PE inside the walls mostly pays theta.")
    if ib:
        lk = ib.get("lock") or {}
        strike = f" Strike chosen at entry: {lk['pick']}." if lk.get("pick") else ""
        if lk.get("status") == "active":
            # Holding a locked setup: not a new signal. The menu still prices the options at the live chain.
            verdict, head = "HOLD", ib["headline"] + strike
        elif lk.get("status") == "new":       # locked in the last 5 minutes (by an earlier read)
            verdict, head = "TRADE", f"NEW {lk['direction']} setup. " + ib["headline"] + strike
        elif verdict in ("TRADE", "WAIT", "NO TRADE") and ib.get("plan"):
            st = indialock.confirm(sym, ib, verdict == "TRADE" and (menu or {}).get("buy") is not None,
                                   (pick_buy or {}).get("label"), now)
            if st == "forming":
                verdict = "WAIT"
                head = (f"{ib['plan']['direction']} forming: the read has to hold its direction at the next 5m close "
                        "before it counts. Levels below are a preview.")
            elif st == "new":
                head = f"NEW {ib['plan']['direction']} setup locked ({ib['plan'].get('kind')}). " + head
    if chain:
        db.kv_set(f"ivlast:{sym}", {"t": now, "iv": chain.get("atmIv")})
    res = {
        "symbol": sym, "verdict": verdict, "headline": head, "expiry": ex, "expiries": meta["expiries"],
        "lotSize": meta["lotSize"], "underlyingType": meta["underlyingType"], "instrumentId": inst["id"],
        "spot": spot, "plan": {k: p.get(k) for k in ("engine", "poi", "verdict", "direction", "score", "headline", "entry", "stop",
                                                    "tp1", "tp2", "target", "rr", "roles", "stage", "lock",
                                                    "exitRules", "warnings")},
        "patterns": pats, "patternBias": pat_bias, "chain": chain and {k: v for k, v in chain.items() if k != "rows"},
        "chainRows": chain and _chain_window(chain), "chainError": chain_err, "iv": ivr, "recommendation": rec,
        "decay": decay, "decayFor": {"strike": k_theta, "kind": kind, "iv": iv_theta,
                                     "ivSource": "live" if chain else "realised volatility (no live chain)"},
        "expiryNotes": opt.expiry_notes(dte, now, ex["t"]), "checks": checks, "fundamentals": fund,
        "volumeNote": vol_note, "tokenSet": bool(os.environ.get("UPSTOX_ACCESS_TOKEN")),
        "chainSource": chain_src, "chainTime": chain_ts, "flow": flow, "indexBias": ib, "menu": menu,
        **({"styleTrades": style_trades} if ib else {}),
        "filter": ml.panel("india", ml.india_features(
            [{"key": c["key"], "vote": c.get("vote")} for c in ib.get("checks") or []], ib.get("score"),
            ib.get("entryStyle") or "market", ((menu or {}).get("pick") or {}).get("tag"), now, direction),
            ml.india_rows) if ib and direction else None,
    }
    notify_india(res)
    return res


def _chain_window(chain: dict, n: int = 10) -> list[dict]:
    rows = chain["rows"]
    i = next((j for j, r in enumerate(rows) if r["strike"] == chain["atmStrike"]), 0)
    keep = ("ltp", "oi", "prevOi", "volume", "ivDec", "bid", "ask")
    return [{"strike": r["strike"], "ce": {k: r["ce"].get(k) for k in keep}, "pe": {k: r["pe"].get(k) for k in keep}}
            for r in rows[max(0, i - n): i + n + 1]]


# ---------- historical candles from free sources ----------
class HistoryFetch(BaseModel):
    source: Literal["yahoo", "mt5", "oanda", "binance", "bybit", "okx", "coinbase", "kraken", "upstox", "dhan"]
    symbol: str = Field(min_length=1, max_length=100)
    candleSec: int = Field(300, ge=60, le=86400)
    days: int = Field(60, ge=1, le=7300)
    label: Optional[str] = Field(None, max_length=200)
    autoUpdate: bool = True


@app.get("/api/history/sources")
def history_sources():
    return marketdata.sources_status()


@app.post("/api/history/fetch")
def history_fetch(req: HistoryFetch):
    try:
        candles, meta = marketdata.fetch_candles(req.source, req.symbol, req.candleSec, req.days)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except Exception as e:  # network / provider errors are shown to the user as-is
        raise HTTPException(502, str(e))
    sym = req.symbol.strip()
    label = req.label or f"{meta.get('name') or sym} ({sym})"
    key = f"{req.source}:{sym.upper()}|{req.candleSec}"
    iid = db.upsert_instrument(key, label, req.source, None, req.candleSec)
    db.add_candles(iid, candles)
    inst = db.get_instrument(iid)
    spec = db.get_spec(inst)
    if not spec:  # first load: take contract details from the source; later edits in Setup are kept
        spec = dict(SPEC_DEFAULTS)
        if meta.get("assetClass"):
            spec["assetClass"] = meta["assetClass"]
        if meta.get("lotSize"):
            spec["lotSize"] = float(meta["lotSize"])
        spec.update(meta.get("spec") or {})
    spec["feed"] = {"source": req.source, "symbol": sym}
    spec["autoUpdate"] = req.autoUpdate
    db.set_spec(iid, spec)
    _refresh(iid)
    return {"instrumentId": iid, "imported": len(candles), "candleSec": req.candleSec, "days": meta["days"],
            "from": candles[0]["t"], "to": candles[-1]["t"], "name": meta.get("name"), "note": meta.get("note")}


# ---------- economic calendar (Forex Factory) ----------
@app.get("/api/calendar")
def calendar(currencies: Optional[str] = None, impact: str = "High,Medium,Low,Holiday", refresh: bool = False):
    if refresh:
        econcal.refresh()
    evs = econcal.events(blocking=True)
    want = {i.strip().capitalize() for i in impact.split(",") if i.strip()}
    curs = {c.strip().upper() for c in currencies.split(",")} if currencies else None
    evs = [e for e in evs if e["impact"] in want and (curs is None or e["currency"] in curs)]
    return {"status": econcal.status(), "events": evs}


@app.get("/api/instruments/{instrument_id}/news")
def instrument_news(instrument_id: int):
    return news_for(_require(instrument_id))


# ---------- live (forming) candle ----------
class LiveCandle(BaseModel):
    key: str = Field(min_length=1, max_length=1000)
    candle: Candle


@app.post("/api/live")
def post_live(req: LiveCandle):
    inst = db.instrument_by_key(req.key)
    if not inst:
        raise HTTPException(404, "Unknown instrument key; send candles first")
    live.push(inst["id"], req.candle.model_dump())
    return {"ok": True}


def _store_closed(iid: int, candles: list[dict]) -> None:
    db.add_candles(iid, candles)
    _refresh(iid)


@app.get("/api/instruments/{instrument_id}/live")
def instrument_live(instrument_id: int):
    inst = _require(instrument_id)
    last = db.get_candles(instrument_id, 1)
    return live.get(instrument_id, inst["candle_sec"], spec_of(inst), last[-1]["t"] if last else 0, _store_closed)


# ======================================================================== market context & order flow
@app.get("/api/context")
def market_context(refresh: bool = False):
    if refresh and context.enabled():
        context.refresh(force=True)
    return context.snapshot()


@app.get("/api/instruments/{instrument_id}/context")
def instrument_context(instrument_id: int):
    inst = _require(instrument_id)
    news = news_for(inst)
    plan = db.get_instrument(instrument_id)
    return context.for_instrument(inst_text(inst), news["currencies"], plan.get("plan_direction"))


@app.get("/api/instruments/{instrument_id}/orderflow")
def instrument_orderflow(instrument_id: int):
    inst = _require(instrument_id)
    spec = spec_of(inst)
    sym = orderflow.exchange_symbol(inst, spec)
    if not sym:
        return {"available": False, "reason": "Exchange order flow is only available for crypto instruments."}
    if not orderflow.enabled():
        return {"available": False, "reason": "Order flow is disabled (TSA_ORDERFLOW=0)."}
    return {"available": True, **orderflow.get(sym, "bybit" if (spec.get("feed") or {}).get("source") == "bybit" else "binance")}


# ======================================================================== news reaction & manual events
class ManualEvent(BaseModel):
    t: int = Field(gt=0)
    currency: str = Field(min_length=3, max_length=3)
    title: str = Field(min_length=1, max_length=200)
    impact: Literal["High", "Medium", "Low", "Holiday"] = "High"
    forecast: Optional[str] = Field(None, max_length=40)
    previous: Optional[str] = Field(None, max_length=40)
    actual: Optional[str] = Field(None, max_length=40)


@app.get("/api/calendar/events")
def calendar_events(source: Optional[Literal["ff", "manual"]] = None, days: int = Query(60, ge=1, le=3650)):
    return db.get_events(now_ms() - days * 86400_000, source=source)


@app.post("/api/calendar/events")
def add_calendar_event(e: ManualEvent):
    db.save_events([{**e.model_dump(), "currency": e.currency.upper()}], "manual")
    return {"ok": True}


@app.delete("/api/calendar/events/{event_id}")
def delete_calendar_event(event_id: int):
    if not db.delete_event(event_id):
        raise HTTPException(404, "Manual event not found (feed events can't be deleted)")
    return {"ok": True}


@app.get("/api/instruments/{instrument_id}/news-reaction")
def news_reaction(instrument_id: int):
    inst = _require(instrument_id)
    candles = db.get_candles(instrument_id, ANALYSIS_CANDLES)
    news = news_for(inst)
    if not candles:
        return {"byEvent": [], "recent": [], "horizons": [], "currencies": news["currencies"]}
    evs = db.get_events(candles[0]["t"], candles[-1]["t"])
    out = newsreact.reactions(candles, inst["candle_sec"], evs, news["currencies"])
    upcoming = []
    for e in news["upcoming"]:
        typ = newsreact.typical_for(out, e["title"], e["currency"])
        upcoming.append({**e, "typical": typ})
    return {**out, "currencies": news["currencies"], "upcoming": upcoming,
            "actualsNote": "Forex Factory's free feed has no actual values; add actuals to manual events to see surprise effects."}


# ======================================================================== walk-forward validation
class ValidationRun(BaseModel):
    instrumentIds: list[int] = Field(default_factory=list, max_length=30)
    evals: int = Field(800, ge=100, le=5000)
    step: int = Field(2, ge=1, le=20)
    slippagePct: float = Field(0.01, ge=0, le=2)
    folds: int = Field(4, ge=2, le=8)
    tuneStops: bool = False      # also test stop buffers per instrument (runs the engine once per buffer)
    exits: Literal["target", "managed"] = "target"   # how trades are graded (see validate.collect)


@app.post("/api/validation/run")
def validation_run(body: ValidationRun):
    acc = get_account()
    insts = [db.get_instrument(i) for i in body.instrumentIds] if body.instrumentIds else db.list_instruments()
    insts = [i for i in insts if i]
    s, min_rr, cur = current_settings(), float(acc["minRR"]), current_weights()

    def work(progress):
        by: dict[str, list] = {}
        per = []
        loaded = []
        for inst in insts:
            cs = db.get_candles(inst["id"], ANALYSIS_CANDLES)
            if len(cs) >= 300:
                loaded.append((inst, cs))
        runs = 1 + (len(validate.STOP_BUFFERS) if body.tuneStops else 0)
        total = runs * sum(len(range(max(80, len(cs) - body.evals), len(cs) - 1, body.step)) for _, cs in loaded)
        done = [0]

        def tick():
            done[0] += 1
            if done[0] % 10 == 0:
                progress(done[0], total, "rebuilding plans")

        for inst, cs in loaded:
            fee = fee_of(inst, acc)
            gopts = opts_for(inst_text(inst), spec_of(inst), acc)
            cands = validate.collect(cs, inst["candle_sec"], s, min_rr, body.evals, body.step, fee, body.slippagePct,
                                     tick=tick, guard=gopts, exits=body.exits)
            by[inst["label"]] = cands
            row = {"instrument": inst["label"], "id": inst["id"], "candidates": len(cands), "feePct": fee,
                   "avgCostR": sum(c["costR"] for c in cands) / len(cands) if cands else None,
                   "stopBufferAtr": gopts["stopBufferAtr"],
                   "current": validate.stats(validate.simulate({inst["label"]: cands}, {**validate.W, **(cur or {})}))}
            if body.tuneStops:
                cur_b = gopts["stopBufferAtr"]
                by_buf = {cur_b: cands}
                for b in validate.STOP_BUFFERS:
                    if b != cur_b:
                        by_buf[b] = validate.collect(cs, inst["candle_sec"], s, min_rr, body.evals, body.step, fee,
                                                     body.slippagePct, tick=tick, guard={**gopts, "stopBufferAtr": b},
                                                     exits=body.exits)
                    else:
                        done[0] += len(range(max(80, len(cs) - body.evals), len(cs) - 1, body.step))
                row["stopStudy"] = validate.stop_study(by_buf, cur_b, {**validate.W, **(cur or {})}, body.folds)
            per.append(row)
        if not by:
            raise RuntimeError("No instrument has 300+ candles. Load history first.")
        progress(total, total, "tuning weights")
        res = validate.walk_forward(by, body.folds, cur)
        res.update(perInstrument=per, settings=body.model_dump(), t=now_ms(),
                   liveJournal=journal_stats([p for p in db.get_plans() if p["status"] != "open"]))
        db.kv_set("validation:last", res)
        return res

    return jobs.start("validation", work, {"instruments": [i["label"] for i in insts]})


@app.get("/api/forward")
def forward_results(instrumentId: Optional[int] = None):
    return forward.summary(effective_variant, instrumentId)


@app.get("/api/adapt")
def adapt_state(refresh: bool = False):
    st = adapt.update(current_variant, base_weights()) if refresh else adapt.state()
    return {**st, "enabled": bool(get_account().get("adaptive", True)), "baseWeights": base_weights()}


@app.delete("/api/adapt")
def adapt_reset():
    adapt.reset()
    return {"ok": True}


@app.delete("/api/forward")
def forward_reset(instrumentId: Optional[int] = None):
    return {"deleted": db.fwd_clear(instrumentId)}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    j = jobs.get(job_id)
    if not j:
        raise HTTPException(404, "Job not found (jobs are kept in memory until the backend restarts)")
    return j


@app.get("/api/validation/latest")
def validation_latest():
    return {"job": jobs.latest("validation"), "result": db.kv_get("validation:last"),
            "weights": current_weights(), "defaults": validate.W}


class WeightsBody(BaseModel):
    weights: dict[str, float]


@app.put("/api/weights")
def put_weights(body: WeightsBody):
    w = {k: float(v) for k, v in body.weights.items() if k in validate.W and 0 <= float(v) <= 100}
    if not w or sum(w.values()) <= 0:
        raise HTTPException(422, "Weights must include at least one known check with a positive weight")
    db.kv_set("weights", {"weights": {**validate.W, **w}, "t": now_ms()})
    return {"weights": current_weights()}


@app.delete("/api/weights")
def reset_weights():
    db.kv_set("weights", {})
    return {"weights": None, "defaults": validate.W}


# ======================================================================== scanner
class Watchlist(BaseModel):
    id: str = Field(min_length=1, max_length=40, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(min_length=1, max_length=100)
    source: Literal["yahoo", "mt5", "oanda", "binance", "bybit", "okx", "coinbase", "kraken", "upstox", "dhan"]
    sec: int = Field(3600, ge=60, le=86400)
    days: int = Field(120, ge=5, le=3650)
    feePct: Optional[float] = Field(None, ge=0, le=5)   # per-side cost for this list; account default if empty
    symbols: list[str] = Field(min_length=1, max_length=scanner.MAX_SYMBOLS)


def watchlists() -> list[dict]:
    saved = db.kv_get("watchlists")
    return saved["items"] if saved and saved.get("items") else scanner.DEFAULT_WATCHLISTS


@app.get("/api/scanner/watchlists")
def get_watchlists():
    return watchlists()


@app.put("/api/scanner/watchlists")
def put_watchlists(items: list[Watchlist]):
    for w in items:
        if w.sec not in marketdata.SOURCES[w.source]["intervals"]:
            raise HTTPException(422, f"{w.name}: {w.source} doesn't support {w.sec}s candles")
    db.kv_set("watchlists", {"items": [w.model_dump() for w in items]})
    return watchlists()


@app.post("/api/scanner/run/{watchlist_id}")
def scanner_run(watchlist_id: str):
    wl = next((w for w in watchlists() if w["id"] == watchlist_id), None)
    if not wl:
        raise HTTPException(404, "Watchlist not found")
    acc = get_account()
    s, min_rr, w = current_settings(), float(acc["minRR"]), current_weights()

    def work(progress):
        res = scanner.run(wl, s, min_rr, w, int(acc["newsBeforeMin"]), int(acc["newsAfterMin"]), progress,
                          float(acc["feePct"]), acc)
        db.kv_set(f"scan:{watchlist_id}", res)
        return res

    return jobs.start("scanner", work, {"watchlist": wl["name"]})


@app.get("/api/scanner/latest/{watchlist_id}")
def scanner_latest(watchlist_id: str):
    return {"job": jobs.latest("scanner"), "result": db.kv_get(f"scan:{watchlist_id}")}


# ======================================================================== replay practice
class PracticeStart(BaseModel):
    instrumentId: int
    seed: Optional[int] = None


class PracticeAnswer(BaseModel):
    choice: Literal["LONG", "SHORT", "SKIP"]
    stop: Optional[float] = Field(None, gt=0)
    target: Optional[float] = Field(None, gt=0)


def _practice(sid: str) -> dict:
    ses = db.kv_get(f"practice:{sid}")
    if not ses:
        raise HTTPException(404, "Practice session not found")
    return ses


def _practice_view(ses: dict, candles: list[dict]) -> dict:
    inst = db.get_instrument(ses["instrumentId"])
    return {"session": {k: ses[k] for k in ("id", "instrumentId", "i", "answered")}, "label": inst["label"] if inst else "",
            "candleSec": inst["candle_sec"] if inst else None, "candles": practice.view(candles, ses["i"]),
            "remaining": len(candles) - 1 - ses["i"], "score": practice.tally(ses["rounds"]), "rounds": ses["rounds"][-20:]}


@app.post("/api/practice/start")
def practice_start(body: PracticeStart):
    _require(body.instrumentId)
    candles = db.get_candles(body.instrumentId, ANALYSIS_CANDLES)
    try:
        ses = practice.new_session(body.instrumentId, len(candles), body.seed)
    except ValueError as e:
        raise HTTPException(422, str(e))
    db.kv_set(f"practice:{ses['id']}", ses)
    return _practice_view(ses, candles)


@app.get("/api/practice/{sid}")
def practice_get(sid: str):
    ses = _practice(sid)
    return _practice_view(ses, db.get_candles(ses["instrumentId"], ANALYSIS_CANDLES))


@app.post("/api/practice/{sid}/answer")
def practice_answer(sid: str, body: PracticeAnswer):
    ses = _practice(sid)
    if ses["answered"]:
        raise HTTPException(409, "Already answered; step forward first")
    inst = _require(ses["instrumentId"])
    candles = db.get_candles(inst["id"], ANALYSIS_CANDLES)
    rv = practice.reveal(candles, ses["i"], inst["candle_sec"], current_settings(), float(get_account()["minRR"]),
                         body.choice, body.stop, body.target, current_weights())
    ses["rounds"].append({"t": rv["t"], "choice": body.choice, "engineAction": rv["engine"]["action"],
                          "engineScore": rv["engine"]["score"], "agree": rv["agree"], "userR": rv["user"]["r"] or 0.0,
                          "engineR": rv["engine"]["r"] or 0.0})
    ses["answered"] = True
    db.kv_set(f"practice:{sid}", ses)
    return {**rv, "score": practice.tally(ses["rounds"])}


@app.post("/api/practice/{sid}/next")
def practice_next(sid: str, bars: int = Query(0, ge=0, le=500)):
    ses = _practice(sid)
    candles = db.get_candles(ses["instrumentId"], ANALYSIS_CANDLES)
    import random

    ses["i"] = min(len(candles) - practice.MIN_FORWARD // 4, ses["i"] + (bars or random.randint(8, 40)))
    ses["answered"] = False
    if len(candles) - 1 - ses["i"] < 30:
        ses["i"] = practice.new_session(ses["instrumentId"], len(candles))["i"]  # ran out of future: jump elsewhere
    db.kv_set(f"practice:{sid}", ses)
    return _practice_view(ses, candles)


# ======================================================================== weekly review
@app.get("/api/review/weekly")
def weekly_review(weekStart: Optional[int] = None):
    start = review.week_start(weekStart or now_ms())
    acc = get_account()
    return review.weekly(db.get_trades(5000), db.get_plans(limit=5000), acc, start,
                         db.get_events(start - 86400_000, start + review.WEEK_MS + 86400_000))


# ======================================================================== investing extras & portfolio
class PeersBody(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=12)


class OwnershipBody(BaseModel):
    promoterPct: Optional[float] = Field(None, ge=0, le=100)
    promoterPctPrev: Optional[float] = Field(None, ge=0, le=100)
    pledgePct: Optional[float] = Field(None, ge=0, le=100)


def _yf_guard(fn, *a):
    try:
        return fn(*a)
    except ImportError:
        raise HTTPException(503, "yfinance is not installed")
    except Exception as e:
        raise HTTPException(502, f"Yahoo: {str(e)[:200]}")


@app.get("/api/invest/stocks/{symbol}/peers")
def stock_peers(symbol: str):
    sym = _norm_symbol(symbol)
    st = db.get_stock(sym)
    extra = db.get_stock_extra(sym) if st else {}
    peers = extra.get("peers")
    if not peers and st:
        peers = [x["symbol"] for x in db.list_stocks() if x["symbol"] != sym and x.get("sector") and x["sector"] == st.get("sector")]
    if not peers:
        return {"symbol": sym, "peers": [], "compare": [], "medians": {}, "errors": [],
                "note": "Add peer symbols (same industry) to compare valuation and returns against."}
    return _yf_guard(invest_extra.peers, sym, peers)


@app.put("/api/invest/stocks/{symbol}/peers")
def put_stock_peers(symbol: str, body: PeersBody):
    sym = _norm_symbol(symbol)
    if not db.get_stock(sym):
        raise HTTPException(404, "Stock not analysed yet")
    extra = db.get_stock_extra(sym)
    extra["peers"] = [_norm_symbol(x) for x in body.symbols if x.strip()]
    db.set_stock_extra(sym, extra)
    return stock_peers(sym)


@app.get("/api/invest/stocks/{symbol}/quarterly")
def stock_quarterly(symbol: str):
    return _yf_guard(invest_extra.quarterly, _norm_symbol(symbol))


@app.get("/api/invest/stocks/{symbol}/ownership")
def stock_ownership(symbol: str):
    sym = _norm_symbol(symbol)
    return _yf_guard(invest_extra.ownership, sym, db.get_stock_extra(sym).get("ownership"))


@app.put("/api/invest/stocks/{symbol}/ownership")
def put_stock_ownership(symbol: str, body: OwnershipBody):
    sym = _norm_symbol(symbol)
    if not db.get_stock(sym):
        raise HTTPException(404, "Stock not analysed yet")
    extra = db.get_stock_extra(sym)
    extra["ownership"] = body.model_dump()
    db.set_stock_extra(sym, extra)
    return stock_ownership(sym)


class PortfolioSettings(BaseModel):
    baseCurrency: str = Field("INR", min_length=3, max_length=3)
    maxPositionPct: float = Field(15, gt=0, le=100)
    maxSectorPct: float = Field(35, gt=0, le=100)
    minPositions: int = Field(8, ge=1, le=100)


class HoldingBody(BaseModel):
    qty: float = Field(gt=0)
    avgPrice: float = Field(gt=0)
    currency: Optional[str] = Field(None, max_length=3)
    sector: Optional[str] = Field(None, max_length=80)
    targetPct: Optional[float] = Field(None, ge=0, le=100)


def portfolio_settings() -> dict:
    return {**invest_extra.PORTFOLIO_DEFAULTS, **(db.kv_get("portfolio:settings") or {})}


@app.get("/api/portfolio")
def get_portfolio():
    return invest_extra.portfolio(portfolio_settings())


@app.put("/api/portfolio/settings")
def put_portfolio_settings(body: PortfolioSettings):
    db.kv_set("portfolio:settings", {**body.model_dump(), "baseCurrency": body.baseCurrency.upper()})
    return portfolio_settings()


@app.put("/api/portfolio/holdings/{symbol}")
def put_holding(symbol: str, body: HoldingBody):
    db.upsert_holding(_norm_symbol(symbol), {**body.model_dump(), "currency": body.currency.upper() if body.currency else None})
    return {"ok": True}


@app.delete("/api/portfolio/holdings/{symbol}")
def delete_holding(symbol: str):
    if not db.delete_holding(_norm_symbol(symbol)):
        raise HTTPException(404, "Holding not found")
    return {"ok": True}
