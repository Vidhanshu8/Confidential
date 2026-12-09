"""Position sizing and account-level risk math."""
from __future__ import annotations

import math
from typing import Optional

RISK_PRESETS = {
    "conservative": {"riskPct": 0.5, "maxDailyLossPct": 2.0, "minRR": 3.5, "maxOpenTrades": 2},
    "moderate": {"riskPct": 1.0, "maxDailyLossPct": 3.0, "minRR": 3.0, "maxOpenTrades": 3},
    "aggressive": {"riskPct": 2.0, "maxDailyLossPct": 5.0, "minRR": 3.0, "maxOpenTrades": 5},
}

ACCOUNT_DEFAULTS = {
    "balance": 0.0,
    "currency": "USD",
    "riskAppetite": "moderate",
    "riskPct": 1.0,
    "maxDailyLossPct": 3.0,
    "maxOpenTrades": 3,
    "minRR": 3.0,   # trades must pay at least 1:3: fewer, longer-lasting, safer for a small account
    "monthlyTargetPct": 5.0,
    "expectedWinRatePct": 45.0,
    "tradesPerMonth": 20,
    "leverage": 1.0,
    "maxPositionPct": 100.0,
    "feePct": 0.05,
}

SPEC_DEFAULTS = {"assetClass": "other", "lotSize": 1.0, "multiplier": 1.0, "minQty": None, "feePct": None}


def position_size(
    account: dict,
    spec: dict,
    direction: str,
    entry: float,
    stop: float,
    targets: list[Optional[float]],
    risk_pct: Optional[float] = None,
) -> dict:
    bal = float(account.get("balance") or 0)
    rp = float(risk_pct if risk_pct is not None else account.get("riskPct", 1.0))
    lev = max(1.0, float(account.get("leverage") or 1))
    max_pos_pct = float(account.get("maxPositionPct") or 100)
    fee = float(spec.get("feePct") if spec.get("feePct") is not None else account.get("feePct", 0)) / 100
    lot = float(spec.get("lotSize") or 1)
    mult = float(spec.get("multiplier") or 1)
    min_qty = float(spec.get("minQty") or lot)
    d = 1 if direction == "LONG" else -1
    warnings: list[str] = []

    if bal <= 0:
        return {"ok": False, "error": "Set your account balance first."}
    risk_per_unit = (entry - stop) * d
    if risk_per_unit <= 0:
        return {"ok": False, "error": "Stop-loss must be below entry for a long and above entry for a short."}

    fee_per_unit = (entry + stop) * fee * mult
    cost_per_unit = risk_per_unit * mult + fee_per_unit
    risk_budget = bal * rp / 100
    raw_qty = risk_budget / cost_per_unit
    qty = math.floor(raw_qty / lot + 1e-9) * lot

    margin_cap = bal * max_pos_pct / 100 * lev
    max_by_margin = math.floor(margin_cap / (entry * mult) / lot + 1e-9) * lot
    if qty > max_by_margin:
        qty = max_by_margin
        warnings.append("Quantity reduced to fit your buying power / max position size.")

    if qty < min_qty:
        risk_at_min = min_qty * cost_per_unit / bal * 100
        return {
            "ok": False,
            "error": (
                f"Account too small for this stop: the minimum size ({min_qty:g}) would risk "
                f"{risk_at_min:.2f}% of the account (limit {rp:g}%). Skip the trade or find a tighter stop."
            ),
            "riskAtMinPct": risk_at_min,
        }

    notional = qty * entry * mult
    actual_risk = qty * cost_per_unit
    outs = []
    for tp in targets:
        if tp is None:
            continue
        gross = (tp - entry) * d * qty * mult
        fees = (entry + tp) * fee * mult * qty
        outs.append({"target": tp, "profit": gross - fees, "rr": (gross - fees) / actual_risk if actual_risk else None})
    rr = outs[0]["rr"] if outs else None
    if rr is not None and rr < float(account.get("minRR", 0)):
        warnings.append(f"Reward/risk {rr:.2f} is below your minimum of {account.get('minRR')}.")
    return {
        "ok": True,
        "qty": qty,
        "lots": qty / lot if lot else qty,
        "lotSize": lot,
        "notional": notional,
        "marginRequired": notional / lev,
        "riskAmount": actual_risk,
        "riskPctActual": actual_risk / bal * 100,
        "riskBudget": risk_budget,
        "targets": outs,
        "breakevenWinRatePct": (100 / (1 + rr)) if rr and rr > 0 else None,
        "warnings": warnings,
    }


def account_outlook(acc: dict, measured_win_rate: Optional[float] = None, measured_avg_r: Optional[float] = None) -> dict:
    """How realistic is the monthly target given risk per trade, R:R and win rate?"""
    rp = float(acc.get("riskPct", 1))
    rr = float(acc.get("minRR", 2))
    w = (measured_win_rate if measured_win_rate is not None else float(acc.get("expectedWinRatePct", 45))) / 100
    trades = float(acc.get("tradesPerMonth", 20))
    expectancy_r = w * rr - (1 - w)  # average R per trade if every winner hits the minimum R:R
    monthly_pct = expectancy_r * rp * trades
    target = float(acc.get("monthlyTargetPct", 5))
    needed_trades = target / (expectancy_r * rp) if expectancy_r > 0 else None
    # probability of a losing streak of length L within `trades` is roughly 1 - (1 - (1-w)^L)^(trades)
    streak = next((L for L in range(1, 50) if 1 - (1 - (1 - w) ** L) ** max(trades, 1) < 0.5), None)
    notes = []
    if expectancy_r <= 0:
        notes.append("At this win rate and R:R the strategy loses money on average. Raise R:R or improve win rate first.")
    elif needed_trades and needed_trades > trades * 1.5:
        notes.append("The monthly target is ambitious for this risk level. Hitting it would need more trades or more risk per trade.")
    if rp > 2:
        notes.append("Risking more than 2% per trade makes drawdowns deep quickly. 10 losses in a row cost about " f"{(1 - (1 - rp / 100) ** 10) * 100:.0f}%.")
    return {
        "winRateUsedPct": w * 100,
        "winRateSource": "journal" if measured_win_rate is not None else "your estimate",
        "breakevenWinRatePct": 100 / (1 + rr),
        "expectancyR": expectancy_r,
        "expectedMonthlyPct": monthly_pct,
        "tradesNeededForTarget": needed_trades,
        "likelyLosingStreak": streak,
        "drawdownAfterStreakPct": (1 - (1 - rp / 100) ** streak) * 100 if streak else None,
        "dailyLossLimit": float(acc.get("balance", 0)) * float(acc.get("maxDailyLossPct", 3)) / 100,
        "riskPerTrade": float(acc.get("balance", 0)) * rp / 100,
        "notes": notes,
        "measuredAvgR": measured_avg_r,
    }
