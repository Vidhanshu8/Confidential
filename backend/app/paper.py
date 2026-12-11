"""The trade terminal: the trades you take (in any market: crypto, forex, stocks, index and stock options) run live
here against your account. Nothing is sent to a broker; it is your account's mirror.

* Account: each closed trade's P&L after fees moves the balance (and the peak that drawdown throttling uses).
  Equity = balance + open P&L; margin = notional / leverage (an option you buy blocks its full premium; an option you
  sell blocks the margin you give, or an estimate). A trade that needs more than the free margin is refused, as a
  broker would. The risk desk (daily loss limit, max open trades, cool-down after losses, tilt, open-risk cap)
  counts these trades, so the size the panel suggests follows what your account is actually doing.
* Journal: each trade stores the signal it was taken on (setup, the engine's entry and stop, verdict, the checks
  that passed) and any risk rule it broke. Once the forward test's shadow trade of the same setup closes, its R is
  stored next to yours: the gap between them is your execution (entry slippage, early exits), not the model.
* Learning: a closed chart trade (crypto, forex, stocks) becomes a labelled example (checks at entry + the R it made)
  that adapt.py learns the confluence weights from, together with the live probe trades. Option trades feed the
  per-setup record and the you-vs-signal comparison; the index-options read has no learned weights.

Chart trades close when a closed candle after the open trades through the stop / target (stop first when both).
Option trades are priced from the option chain (the stored 3-minute snapshots, plus a live chain read while the
terminal is open) and close at the stop / target on those prices, or at 15:15 IST when intraday is set.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Optional

from . import db

IST = timezone(timedelta(hours=5, minutes=30))
EXIT_MIN = 15 * 60 + 15            # intraday options: out by 15:15 IST
SELL_MARGIN = {"INDEX": 0.12, "EQUITY": 0.20}   # rough SPAN + exposure for a naked short, share of spot x qty
_bal_lock = threading.Lock()
CLOSED_REASONS = ("target", "stop", "manual", "time", "expiry")


def is_opt(tr: dict) -> bool:
    return bool(tr.get("opt"))


def _r(tr: dict, price: float) -> float:
    d = 1 if tr["direction"] == "LONG" else -1
    risk = abs(tr["entry"] - tr["stop"]) or 1.0
    return (price - tr["entry"]) * d / risk


def pnl(tr: dict, price: float) -> dict:
    """Money P&L after round-trip fees (fee_pct per side), and R."""
    d = 1 if tr["direction"] == "LONG" else -1
    gross = (price - tr["entry"]) * d * tr["qty"] * tr["multiplier"]
    fees = (tr["entry"] + price) * tr["qty"] * tr["multiplier"] * (tr.get("fee_pct") or 0.0) / 100
    return {"pnl": gross - fees, "fees": fees, "r": (gross - fees) / tr["risk_amount"] if tr.get("risk_amount") else _r(tr, price)}


# ---------------------------------------------------------------- margin and account
def margin_for(direction: str, entry: float, qty: float, mult: float, leverage: float, opt: Optional[dict] = None,
               spot: Optional[float] = None, given: Optional[float] = None) -> tuple[float, Optional[str]]:
    """Money the trade blocks, and a note when it is an estimate."""
    if given:
        return given, None
    if opt:
        if direction == "LONG":
            return entry * qty * mult, None          # a bought option costs its premium, no leverage
        share = SELL_MARGIN.get(opt.get("underlyingType") or "INDEX", 0.15)
        base = (spot or opt.get("spot") or entry) * qty * mult
        return base * share, (f"Margin for a sold option is estimated at {share:.0%} of spot x "
                                                       "quantity; enter your broker's figure for the exact amount.")
    return entry * qty * mult / max(1.0, leverage or 1.0), None


def account_view(acc: dict, open_rows: list[dict]) -> dict:
    """Balance, open P&L, equity and margin from the terminal's open trades (each with 'live' when priced)."""
    bal = float(acc.get("balance") or 0)
    open_pnl = sum((r.get("live") or {}).get("pnl", 0.0) for r in open_rows)
    used = sum(r.get("margin") or 0.0 for r in open_rows)
    eq = bal + open_pnl
    return {"balance": bal, "currency": acc.get("currency") or "", "openPnl": open_pnl, "equity": eq,
            "marginUsed": used, "freeMargin": eq - used, "leverage": float(acc.get("leverage") or 1),
            "riskPct": float(acc.get("riskPct") or 1), "openTrades": len(open_rows),
            "peakBalance": max(bal, float(acc.get("peakBalance") or 0))}


def apply_balance(delta: float, ccy: str) -> Optional[float]:
    """Add realised P&L to the balance (and peak) of the account in ccy. None when that account has no balance."""
    with _bal_lock:
        subs = db.kv_get("accounts") or {}
        acc = subs.get(ccy.upper())
        if not acc or not acc.get("balance"):
            return None
        acc["balance"] = round(float(acc["balance"]) + delta, 8)
        acc["peakBalance"] = max(float(acc.get("peakBalance") or 0), acc["balance"])
        db.kv_set("accounts", subs)
        return acc["balance"]


# ---------------------------------------------------------------- grading
def grade(tr: dict, candles: list[dict], candle_sec: int, now_ms: int, exit_by: Optional[int] = None) -> Optional[dict]:
    """Chart trades: track MFE / MAE and close the trade if its stop or target traded on a candle after it was opened.
    The opening candle only counts from the next one (we don't know where in it you got filled); when a candle
    touches both, the stop is assumed first. exit_by: intraday trades are closed on the candle that ends at this time
    (Indian stocks / indices: 15:15 IST)."""
    if tr["status"] != "open" or is_opt(tr):
        return None
    d = 1 if tr["direction"] == "LONG" else -1
    start = (tr["opened_t"] // (candle_sec * 1000) + 1) * candle_sec * 1000
    path = [c for c in candles if c["t"] >= start]
    if not path:
        return None
    mfe, mae = tr.get("mfe_r") or 0.0, tr.get("mae_r") or 0.0
    for c in path:
        hit_stop = (c["l"] <= tr["stop"]) if d > 0 else (c["h"] >= tr["stop"])
        hit_tgt = tr.get("target") is not None and ((c["h"] >= tr["target"]) if d > 0 else (c["l"] <= tr["target"]))
        fav, adv = (c["h"], c["l"]) if d > 0 else (c["l"], c["h"])
        if hit_stop:
            mae = min(mae, -1.0)
            return {"mfe_r": max(mfe, _r(tr, fav)) if not hit_tgt else mfe, "mae_r": mae, "close": tr["stop"],
                    "reason": "stop", "t": c["t"]}
        if hit_tgt:
            return {"mfe_r": max(mfe, _r(tr, tr["target"])), "mae_r": min(mae, _r(tr, adv)), "close": tr["target"],
                    "reason": "target", "t": c["t"]}
        mfe, mae = max(mfe, _r(tr, fav)), min(mae, _r(tr, adv))
        if exit_by and c["t"] + candle_sec * 1000 >= exit_by and c["t"] + candle_sec * 1000 <= now_ms:
            return {"mfe_r": mfe, "mae_r": mae, "close": c["c"], "reason": "time", "t": c["t"]}
    return {"mfe_r": mfe, "mae_r": mae}


def _exit_ms(t: int) -> int:
    """15:15 IST of the day the trade was opened (of the next day when it was opened after 15:15)."""
    d = datetime.fromtimestamp(t / 1000, IST).replace(hour=EXIT_MIN // 60, minute=EXIT_MIN % 60, second=0, microsecond=0)
    if d.timestamp() * 1000 <= t:
        d += timedelta(days=1)
    return int(d.timestamp() * 1000)


def snap_prices(snaps: list[dict], strike: float, kind: str) -> list[tuple[int, float]]:
    """(t, last traded price) of one option from stored chain snapshots (rows {k, c: [ltp, ...], p: [...]})."""
    side = "c" if kind == "CE" else "p"
    out = []
    for s in snaps:
        r = next((r for r in s["rows"] if r["k"] == strike), None)
        if r and r.get(side) and r[side][0]:
            out.append((s["t"], float(r[side][0])))
    return out


def grade_option(tr: dict, prices: list[tuple[int, float]], now_ms: int, intraday: bool = True) -> Optional[dict]:
    """Option trades on premium prices: stop / target on the prices seen after the open, 15:15 IST exit when
    intraday, and the expiry. Returns {mfe_r, mae_r, last} and, when it ended, {close, reason, t}."""
    if tr["status"] != "open" or not is_opt(tr):
        return None
    d = 1 if tr["direction"] == "LONG" else -1
    o = tr["opt"]
    end = min(_exit_ms(tr["opened_t"]) if intraday else 2 ** 62, int(o.get("expiryMs") or 2 ** 62))
    path = sorted((t, p) for t, p in prices if t > tr["opened_t"])
    mfe, mae, last = tr.get("mfe_r") or 0.0, tr.get("mae_r") or 0.0, tr.get("last_px")
    for t, px in path:
        if t >= end:
            break
        last = px
        if (px - tr["stop"]) * d <= 0:
            return {"mfe_r": mfe, "mae_r": min(mae, -1.0), "last": px, "close": tr["stop"], "reason": "stop", "t": t}
        if tr.get("target") is not None and (px - tr["target"]) * d >= 0:
            return {"mfe_r": max(mfe, _r(tr, tr["target"])), "mae_r": mae, "last": px, "close": tr["target"],
                    "reason": "target", "t": t}
        mfe, mae = max(mfe, _r(tr, px)), min(mae, _r(tr, px))
    if now_ms >= end:
        px = next((p for t, p in path if t >= end), None) or last or tr["entry"]
        return {"mfe_r": mfe, "mae_r": mae, "last": px, "close": px,
                "reason": "expiry" if end == int(o.get("expiryMs") or -1) else "time", "t": end}
    return {"mfe_r": mfe, "mae_r": mae, "last": last}


def close(tr: dict, price: float, reason: str, t: int) -> dict:
    """Close the trade at price and move the account balance by its P&L after fees."""
    p = pnl(tr, price)
    bal = apply_balance(p["pnl"], tr.get("ccy") or "USD")
    db.paper_update(tr["id"], status="closed", closed_t=t, exit=price, exit_reason=reason, pnl=p["pnl"], r=p["r"],
                    fees=p["fees"], balance_after=bal)
    return db.paper_get(tr["id"])


def remove(tr: dict) -> None:
    """Delete a trade; a closed one's P&L is taken back out of the balance (it was entered by mistake)."""
    if tr["status"] == "closed" and tr.get("pnl") and tr.get("balance_after") is not None:
        apply_balance(-tr["pnl"], tr.get("ccy") or "USD")
    db.paper_delete(tr["id"])


# ---------------------------------------------------------------- results
def slip_r(tr: dict) -> Optional[float]:
    """How far your fill was from the signal's entry, in the signal's R (positive = a worse price than the signal)."""
    pe, ps = tr.get("plan_entry"), tr.get("plan_stop")
    if pe is None or ps is None or pe == ps:
        return None
    d = 1 if tr["direction"] == "LONG" else -1
    return (tr["entry"] - pe) * d / abs(pe - ps)


def _summ(xs: list[float]) -> dict:
    return {"trades": len(xs), "winRatePct": 100 * sum(1 for x in xs if x > 0) / len(xs) if xs else None,
            "avgR": sum(xs) / len(xs) if xs else None, "totalR": sum(xs)}


def setup_of(tr: dict) -> str:
    return tr.get("setup") or ("against the engine" if tr.get("with_plan") == 0 else "no engine setup")


def stats(rows: list[dict]) -> dict:
    closed = [r for r in rows if r["status"] == "closed" and r["r"] is not None]
    rs = [r["r"] for r in closed]
    with_ = [r["r"] for r in closed if r.get("with_plan") == 1]
    against = [r["r"] for r in closed if r.get("with_plan") == 0]
    mfe = [r["mfe_r"] for r in closed if r.get("mfe_r") is not None]
    mae = [r["mae_r"] for r in closed if r.get("mae_r") is not None]
    groups: dict[str, list[float]] = {}
    for r in closed:
        groups.setdefault(setup_of(r), []).append(r["r"])
    by_setup = sorted(({"setup": k, **_summ(v)} for k, v in groups.items()), key=lambda x: -x["trades"])
    paired = [r for r in closed if r.get("shadow_r") is not None]
    slips = [s for r in closed if (s := slip_r(r)) is not None]
    early = [r for r in paired if r["exit_reason"] == "manual"]
    broke = [r["r"] for r in closed if r.get("rule_breaks")]
    kept = [r["r"] for r in closed if not r.get("rule_breaks")]
    vs = {"paired": len(paired),
          "yourAvgR": sum(r["r"] for r in paired) / len(paired) if paired else None,
          "signalAvgR": sum(r["shadow_r"] for r in paired) / len(paired) if paired else None,
          "avgSlipR": sum(slips) / len(slips) if slips else None, "slipTrades": len(slips),
          "manualExits": len(early),
          "manualExitCostR": sum(r["shadow_r"] - r["r"] for r in early) / len(early) if early else None}
    if vs["paired"]:
        vs["gapR"] = vs["yourAvgR"] - vs["signalAvgR"]
    by_ccy: dict[str, float] = {}
    for r in closed:
        c = r.get("ccy") or "USD"
        by_ccy[c] = by_ccy.get(c, 0.0) + (r["pnl"] or 0)
    return {**_summ(rs), "pnlByCcy": by_ccy, "open": sum(1 for r in rows if r["status"] == "open"),
            "withEngine": _summ(with_), "againstEngine": _summ(against),
            "avgMfeR": sum(mfe) / len(mfe) if mfe else None, "avgMaeR": sum(mae) / len(mae) if mae else None,
            "byExit": {k: sum(1 for r in closed if r["exit_reason"] == k) for k in CLOSED_REASONS},
            "bySetup": by_setup, "vsSignal": vs, "rulesBroken": _summ(broke), "rulesKept": _summ(kept)}


def record_for(rows: list[dict], setup: Optional[str]) -> Optional[dict]:
    """Your closed results on one setup, for the panel next to the live signal."""
    if not setup:
        return None
    xs = [r["r"] for r in rows if r["status"] == "closed" and r["r"] is not None and r.get("setup") == setup]
    return {"setup": setup, **_summ(xs)} if xs else None


def learning_rows() -> list[dict]:
    """Closed chart trades in the shape adapt.learn_weights reads (checks at entry + net R)."""
    out = []
    for r in db.paper_list(status="closed", limit=5000):
        if r.get("checks") and r.get("r") is not None and not is_opt(r):
            out.append({"status": "win" if r["r"] > 0 else "loss", "checks": r["checks"], "r_net": r["r"],
                        "score": r.get("plan_score"), "source": "paper"})
    return out
