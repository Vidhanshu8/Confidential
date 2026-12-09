"""Paper trades from the extension's trade terminal: you enter the trade you took (or would take), it runs live on the
panel with P&L, and you can exit it there. Nothing is sent to a broker and your account balance is not touched.

Each trade stores a snapshot of what the engine said when you opened it (verdict, direction, which checks passed,
the chart patterns), and while it runs it records how far it went for you (MFE) and against you (MAE) in R. When it
closes (your exit, or the stop / target traded through on a closed candle) it becomes a labelled example: the checks
that were true when the trade was opened, and the R it made. adapt.py learns the confluence weights from these
together with the live probe trades, so the trades you actually took teach the model what works.
"""
from __future__ import annotations

from typing import Optional

from . import db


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


def grade(tr: dict, candles: list[dict], candle_sec: int, now_ms: int) -> Optional[dict]:
    """Track MFE / MAE and close the trade if its stop or target traded on a candle after it was opened.
    The opening candle only counts from the next one (we don't know where in it you got filled); when a candle
    touches both, the stop is assumed first."""
    if tr["status"] != "open":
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
    return {"mfe_r": mfe, "mae_r": mae}


def close(tr: dict, price: float, reason: str, t: int) -> dict:
    p = pnl(tr, price)
    db.paper_update(tr["id"], status="closed", closed_t=t, exit=price, exit_reason=reason, pnl=p["pnl"], r=p["r"],
                    fees=p["fees"])
    return db.paper_get(tr["id"])


def stats(rows: list[dict]) -> dict:
    closed = [r for r in rows if r["status"] == "closed" and r["r"] is not None]
    rs = [r["r"] for r in closed]

    def summ(xs):
        return {"trades": len(xs), "winRatePct": 100 * sum(1 for x in xs if x > 0) / len(xs) if xs else None,
                "avgR": sum(xs) / len(xs) if xs else None, "totalR": sum(xs)}

    with_ = [r["r"] for r in closed if r.get("with_plan") == 1]
    against = [r["r"] for r in closed if r.get("with_plan") == 0]
    mfe = [r["mfe_r"] for r in closed if r.get("mfe_r") is not None]
    mae = [r["mae_r"] for r in closed if r.get("mae_r") is not None]
    return {**summ(rs), "pnl": sum(r["pnl"] or 0 for r in closed), "open": sum(1 for r in rows if r["status"] == "open"),
            "withEngine": summ(with_), "againstEngine": summ(against),
            "avgMfeR": sum(mfe) / len(mfe) if mfe else None, "avgMaeR": sum(mae) / len(mae) if mae else None,
            "byExit": {k: sum(1 for r in closed if r["exit_reason"] == k) for k in ("target", "stop", "manual")}}


def learning_rows() -> list[dict]:
    """Closed paper trades in the shape adapt.learn_weights reads (checks at entry + net R)."""
    out = []
    for r in db.paper_list(status="closed", limit=5000):
        if r.get("checks") and r.get("r") is not None:
            out.append({"status": "win" if r["r"] > 0 else "loss", "checks": r["checks"], "r_net": r["r"],
                        "score": r.get("plan_score"), "source": "paper"})
    return out
