"""Risk desk and trading psychology rules.

Built around how consistently profitable discretionary traders actually protect themselves:
  * Capital first: fixed fractional risk, hard daily loss limit, cap on total open risk.
  * Drawdown throttle: size down automatically while the account is in drawdown.
  * Anti-tilt: cool-down after consecutive losses, max trades per day (overtrading guard).
  * Emotional state gate: no trading on FOMO / revenge / anger / exhaustion; reduced size when anxious or euphoric.
"""
from __future__ import annotations

import re
import statistics
import time
from datetime import datetime
from typing import Optional

from .smc import kill_zone

EMOTIONS = {
    # state: (allowed, size multiplier, coaching note)
    "calm": (True, 1.0, "Good state. Follow the plan exactly."),
    "focused": (True, 1.0, "Good state. Follow the plan exactly."),
    "confident": (True, 1.0, "Fine, as long as confidence comes from the checklist and not from recent wins."),
    "anxious": (True, 0.5, "Anxiety makes you cut winners early. Half size, set orders and step away."),
    "euphoric": (True, 0.5, "After a winning streak traders over-size. Half size until the feeling passes."),
    "bored": (False, 0.0, "Boredom trades are low-quality trades. Wait for an A+ setup, not any setup."),
    "fomo": (False, 0.0, "Fear of missing out means you're chasing. There is always another trade."),
    "revenge": (False, 0.0, "Trying to win back a loss is the fastest way to a big drawdown. Stop for today."),
    "angry": (False, 0.0, "Anger overrides discipline. Step away from the screen."),
    "tired": (False, 0.0, "Fatigue causes execution errors. Rest first."),
}

RULE_DEFAULTS = {
    "maxTradesPerDay": 5,
    "cooldownAfterLosses": 2,
    "cooldownMinutes": 60,
    "maxOpenRiskPct": 3.0,
    "drawdownThrottle1Pct": 5.0,   # risk x0.5 beyond this drawdown from peak
    "drawdownThrottle2Pct": 10.0,  # risk x0.25 beyond this
    "maxCurrencyRiskPct": 2.0,     # net risk on one currency / asset across open trades
    "revengeMinutes": 10,          # a trade opened this soon after a loss = revenge trade
    "sizeUpAfterLossX": 1.3,       # risk this much above your typical risk right after a loss = tilt
    "overtradeCount": 3,           # this many trades opened inside ...
    "overtradeWindowMin": 60,      # ... this window = overtrading
    "tiltLockMinutes": 120,        # lock-out after a high tilt score
}

# ---------------------------------------------------------------- currency / asset exposure
_FX = {"USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF", "CNY", "CNH", "INR", "MXN", "ZAR", "SEK", "NOK", "DKK",
       "SGD", "HKD", "TRY", "PLN", "XAU", "XAG", "XPT", "XPD"}
_CRYPTO = ("BTC", "XBT", "ETH", "SOL", "XRP", "BNB", "DOGE", "ADA", "AVAX", "LINK", "DOT", "LTC", "TRX", "TON", "SHIB")
_STABLE = {"USDT": "USD", "USDC": "USD", "USD": "USD", "BUSD": "USD", "EUR": "EUR", "INR": "INR"}


def legs(label: str) -> list[tuple[str, int]]:
    """What a LONG position in `label` is long (+1) and short (-1) of. EURUSD -> EUR +1, USD -1."""
    up = label.upper()
    for tok in re.split(r"[^A-Z0-9]+", up):
        if len(tok) in (6, 7) and tok[:3] in _FX and tok[3:6] in _FX:
            return [(tok[:3], 1), (tok[3:6], -1)]
        for base in _CRYPTO:
            if tok.startswith(base) and tok[len(base):] in _STABLE:
                return [("BTC" if base == "XBT" else base, 1), (_STABLE[tok[len(base):]], -1)]
    if re.search(r"GOLD", up):
        return [("XAU", 1), ("USD", -1)]
    name = re.sub(r"[^A-Z0-9]+", " ", up.split(":")[-1]).strip() or up
    return [(name, 1)]


def exposure(open_trades: list[dict], balance: float, extra: Optional[dict] = None) -> list[dict]:
    """Risk-weighted net exposure per currency/asset. extra: a proposed trade {label, direction, risk}."""
    rows: dict[str, dict] = {}
    items = [(t["label"], t["direction"], float(t.get("risk_amount") or 0), t.get("id")) for t in open_trades]
    if extra:
        items.append((extra["label"], extra["direction"], float(extra["risk"]), "new"))
    for label, direction, risk, tid in items:
        d = 1 if direction == "LONG" else -1
        for asset, sign in legs(label):
            r = rows.setdefault(asset, {"asset": asset, "net": 0.0, "gross": 0.0, "trades": []})
            r["net"] += sign * d * risk
            r["gross"] += risk
            r["trades"].append({"id": tid, "label": label, "side": "long" if sign * d > 0 else "short"})
    out = []
    for r in rows.values():
        r["netPct"] = r["net"] / balance * 100 if balance else None
        r["grossPct"] = r["gross"] / balance * 100 if balance else None
        out.append(r)
    return sorted(out, key=lambda r: -abs(r["net"]))


def exposure_check(open_trades: list[dict], balance: float, proposed: dict, cap_pct: float) -> tuple[list[str], list[str]]:
    """(blockers, notes) for adding `proposed` to the book."""
    if not balance:
        return [], []
    before = {r["asset"]: r for r in exposure(open_trades, balance)}
    after = exposure(open_trades, balance, proposed)
    blockers, notes = [], []
    for r in after:
        if not any(t["id"] == "new" for t in r["trades"]) or len(r["trades"]) < 2:
            continue
        prev = before.get(r["asset"], {"net": 0.0})
        others = [t["label"] for t in r["trades"] if t["id"] != "new"]
        grows = abs(r["net"]) > abs(prev["net"])
        if grows and abs(r["netPct"]) > cap_pct:
            blockers.append(f"{r['asset']} exposure would be {r['netPct']:+.2f}% of the account (cap {cap_pct:g}%). "
                            f"Already {'long' if r['net'] > 0 else 'short'} {r['asset']} via {', '.join(others)}: "
                            "this is the same bet twice.")
        elif grows:
            notes.append(f"Adds to your {'long' if r['net'] > 0 else 'short'} {r['asset']} exposure "
                         f"(open: {', '.join(others)}). Net {r['netPct']:+.2f}% of the account.")
        else:
            notes.append(f"Offsets part of your {r['asset']} exposure from {', '.join(others)}.")
    return blockers, notes


# ---------------------------------------------------------------- tilt detection
def _is_crypto(label: str) -> bool:
    return any(a in _CRYPTO for a, _ in legs(label))


def _with_ids(trades: list[dict]) -> list[dict]:
    return [t if t.get("id") is not None else {**t, "id": -(i + 1)} for i, t in enumerate(trades)]


def trade_flags(trades: list[dict], rules: dict) -> dict[int, list[str]]:
    """Behavioural flags per trade id, judged only from what happened before it was opened."""
    rules = {**RULE_DEFAULTS, **rules}
    trades = _with_ids(trades)
    ordered = sorted(trades, key=lambda t: t["opened_t"])
    closed = sorted((t for t in trades if t["status"] == "closed" and t.get("closed_t")), key=lambda t: t["closed_t"])
    out: dict[int, list[str]] = {}
    for k, t in enumerate(ordered):
        f = []
        before = [c for c in closed if c["closed_t"] <= t["opened_t"] and c["id"] != t["id"]]
        last = before[-1] if before else None
        lost = last is not None and (last["pnl"] or 0) < 0
        if lost and t["opened_t"] - last["closed_t"] <= rules["revengeMinutes"] * 60_000:
            f.append("revenge")
        prior_risk = [p["risk_amount"] for p in ordered[max(0, k - 10):k] if p.get("risk_amount")]
        if lost and prior_risk and t.get("risk_amount") and \
                t["risk_amount"] > rules["sizeUpAfterLossX"] * statistics.median(prior_risk):
            f.append("size-up after loss")
        window = [p for p in ordered[:k + 1] if t["opened_t"] - p["opened_t"] <= rules["overtradeWindowMin"] * 60_000]
        if len(window) >= rules["overtradeCount"]:
            f.append("overtrading")
        if not _is_crypto(t.get("label") or "") and kill_zone(t["opened_t"]) is None:
            f.append("outside sessions")
        if f:
            out[t["id"]] = f
    return out


TILT_POINTS = {"revenge": 2.0, "size-up after loss": 2.0, "overtrading": 1.0, "outside sessions": 0.5}


def tilt_status(trades: list[dict], rules: dict, now_ms: int) -> dict:
    rules = {**RULE_DEFAULTS, **rules}
    trades = _with_ids(trades)
    flags = trade_flags(trades, rules)
    by_id = {t["id"]: t for t in trades}
    recent = [(by_id[i], f) for i, f in flags.items() if now_ms - by_id[i]["opened_t"] <= 24 * 3_600_000]
    score = sum(TILT_POINTS[x] for _, f in recent for x in f)
    level = "high" if score >= 4 else "mild" if score >= 2 else "none"
    lock_until = None
    if level == "high":
        lock_until = max(t["opened_t"] for t, _ in recent) + rules["tiltLockMinutes"] * 60_000
        if lock_until <= now_ms:
            lock_until, level = None, "mild"
    return {"score": score, "level": level, "lockUntil": lock_until,
            "recent": [{"id": t["id"], "label": t.get("label"), "t": t["opened_t"], "flags": f}
                       for t, f in sorted(recent, key=lambda x: -x[0]["opened_t"])],
            "allFlags": {str(k): v for k, v in flags.items()}}


def today_start_ms() -> int:
    d = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return int(d.timestamp() * 1000)


def desk_status(account: dict, trades: list[dict], now_ms: Optional[int] = None) -> dict:
    """trades: all user trades, newest first (dicts from the trades table)."""
    now_ms = now_ms or int(time.time() * 1000)
    rules = {**RULE_DEFAULTS, **{k: account[k] for k in RULE_DEFAULTS if k in account}}
    bal = float(account.get("balance") or 0)
    peak = max(bal, float(account.get("peakBalance") or 0))
    t0 = today_start_ms()
    closed = [t for t in trades if t["status"] == "closed"]
    open_ = [t for t in trades if t["status"] == "open"]
    today_closed = [t for t in closed if (t["closed_t"] or 0) >= t0]
    today_opened = [t for t in trades if t["opened_t"] >= t0]
    today_pnl = sum(t["pnl"] or 0 for t in today_closed)

    streak = 0
    for t in sorted(closed, key=lambda x: x["closed_t"] or 0, reverse=True):
        if (t["pnl"] or 0) < 0:
            streak += 1
        else:
            break
    last_loss_t = next((t["closed_t"] for t in sorted(closed, key=lambda x: x["closed_t"] or 0, reverse=True)
                        if (t["pnl"] or 0) < 0), None)

    reasons: list[str] = []
    level = "green"
    can = True

    daily_limit = bal * float(account.get("maxDailyLossPct", 3)) / 100
    if bal > 0 and today_pnl <= -daily_limit:
        can, level = False, "red"
        reasons.append(f"Daily loss limit hit ({today_pnl:,.2f}). Trading is locked until tomorrow.")
    if len(today_opened) >= rules["maxTradesPerDay"]:
        can, level = False, "red"
        reasons.append(f"Max {rules['maxTradesPerDay']} trades per day reached. Overtrading erodes edge.")
    cooldown_until = None
    if streak >= rules["cooldownAfterLosses"] and last_loss_t:
        cooldown_until = last_loss_t + rules["cooldownMinutes"] * 60_000
        if now_ms < cooldown_until:
            can, level = False, "red"
            mins = (cooldown_until - now_ms) // 60_000 + 1
            reasons.append(f"{streak} losses in a row: mandatory cool-down, {mins} min left. Review the losses first.")

    dd = (peak - bal) / peak * 100 if peak > 0 else 0.0
    mult = 1.0
    if dd >= rules["drawdownThrottle2Pct"]:
        mult = 0.25
        reasons.append(f"Account {dd:.1f}% below peak: risk cut to 25% until you recover.")
    elif dd >= rules["drawdownThrottle1Pct"]:
        mult = 0.5
        reasons.append(f"Account {dd:.1f}% below peak: risk cut to 50% until you recover.")
    if mult < 1 and level == "green":
        level = "amber"

    open_risk = sum(t["risk_amount"] or 0 for t in open_)
    open_risk_pct = open_risk / bal * 100 if bal else 0.0
    if bal and open_risk_pct >= rules["maxOpenRiskPct"]:
        can, level = False, "red"
        reasons.append(f"Open risk {open_risk_pct:.1f}% is at the {rules['maxOpenRiskPct']:g}% cap. Close or de-risk positions first.")
    if len(open_) >= int(account.get("maxOpenTrades", 3)):
        can, level = False, "red"
        reasons.append(f"{len(open_)} open trades, which is your maximum.")
    if today_pnl < 0 and can and level == "green" and bal and -today_pnl >= daily_limit * 0.5:
        level = "amber"
        reasons.append("Half of today's loss limit is used. Only A+ setups from here.")
    if bal <= 0:
        can, level = False, "red"
        reasons.append("Set your account balance on the Account & Risk page.")

    tilt = tilt_status(trades, rules, now_ms)
    if tilt["level"] == "high":
        can, level = False, "red"
        mins = (tilt["lockUntil"] - now_ms) // 60_000 + 1
        kinds = sorted({x for r in tilt["recent"] for x in r["flags"]})
        reasons.append(f"Tilt detected ({', '.join(kinds)}): trading locked for {mins} min. "
                       "Write down what happened before the next trade.")
    elif tilt["level"] == "mild":
        mult *= 0.5
        if level == "green":
            level = "amber"
        kinds = sorted({x for r in tilt["recent"] for x in r["flags"]})
        reasons.append(f"Early tilt signs today ({', '.join(kinds)}): risk halved.")
    last_loss_recent = last_loss_t and now_ms - last_loss_t < rules["revengeMinutes"] * 60_000
    if last_loss_recent:
        can, level = False, "red"
        mins = (last_loss_t + rules["revengeMinutes"] * 60_000 - now_ms) // 60_000 + 1
        reasons.append(f"You closed a loss {(now_ms - last_loss_t) // 60_000} min ago. Revenge-trade guard: wait {mins} min.")

    expo = exposure(open_, bal)
    cap = rules["maxCurrencyRiskPct"]
    for r in expo:
        if r["netPct"] is not None and abs(r["netPct"]) > cap and len(r["trades"]) > 1:
            if level == "green":
                level = "amber"
            reasons.append(f"Net {r['asset']} exposure {r['netPct']:+.2f}% is above the {cap:g}% cap "
                           f"({', '.join(t['label'] for t in r['trades'])}). New trades adding to it are blocked.")

    base_risk = float(account.get("riskPct", 1))
    remaining_daily = max(0.0, daily_limit + today_pnl) if bal else 0.0
    return {
        "canTrade": can,
        "level": level,
        "reasons": reasons,
        "riskMultiplier": mult,
        "effectiveRiskPct": base_risk * mult,
        "todayPnl": today_pnl,
        "todayTrades": len(today_opened),
        "dailyLossLimit": daily_limit,
        "remainingDailyLoss": remaining_daily,
        "consecutiveLosses": streak,
        "cooldownUntil": cooldown_until if cooldown_until and cooldown_until > now_ms else None,
        "openTrades": len(open_),
        "openRisk": open_risk,
        "openRiskPct": open_risk_pct,
        "drawdownPct": dd,
        "peakBalance": peak,
        "rules": rules,
        "exposure": expo,
        "tilt": {k: v for k, v in tilt.items() if k != "allFlags"},
    }


def trader_stats(trades: list[dict]) -> dict:
    """Performance of the trader (not the model): by emotion, by plan adherence, common mistakes."""
    closed = [t for t in trades if t["status"] == "closed"]

    def agg(rows):
        if not rows:
            return None
        wins = [r for r in rows if (r["pnl"] or 0) > 0]
        gross_win = sum(r["pnl"] for r in wins)
        gross_loss = -sum(r["pnl"] for r in rows if (r["pnl"] or 0) < 0)
        rs = [r["r"] for r in rows if r["r"] is not None]
        return {
            "trades": len(rows),
            "winRatePct": 100 * len(wins) / len(rows),
            "pnl": sum(r["pnl"] or 0 for r in rows),
            "avgR": sum(rs) / len(rs) if rs else None,
            "profitFactor": gross_win / gross_loss if gross_loss else None,
        }

    by_emotion = {}
    for e in sorted({t["emotion_before"] for t in closed if t["emotion_before"]}):
        by_emotion[e] = agg([t for t in closed if t["emotion_before"] == e])
    mistakes: dict[str, int] = {}
    for t in closed:
        for m in t.get("mistakes") or []:
            mistakes[m] = mistakes.get(m, 0) + 1
    followed = [t for t in closed if t["followed_plan"]]
    broke = [t for t in closed if t["followed_plan"] == 0]
    # equity curve in currency
    eq, curve = 0.0, []
    for t in sorted(closed, key=lambda x: x["closed_t"] or 0):
        eq += t["pnl"] or 0
        curve.append({"t": t["closed_t"], "equity": eq})
    insights = []
    if followed and broke:
        a, b = agg(followed), agg(broke)
        insights.append(f"Following the plan: avg {a['avgR'] or 0:+.2f}R vs breaking it: {b['avgR'] or 0:+.2f}R.")
    worst = min(by_emotion.items(), key=lambda kv: kv[1]["pnl"], default=None)
    if worst and worst[1]["pnl"] < 0:
        insights.append(f"You lose the most when you feel '{worst[0]}' ({worst[1]['pnl']:,.2f}).")
    if mistakes:
        m = max(mistakes.items(), key=lambda kv: kv[1])
        insights.append(f"Most frequent mistake: {m[0]} ({m[1]}×).")
    return {
        "overall": agg(closed),
        "byEmotion": by_emotion,
        "followedPlan": agg(followed),
        "brokePlan": agg(broke),
        "disciplinePct": 100 * len(followed) / len(closed) if closed else None,
        "mistakes": mistakes,
        "equityCurve": curve,
        "insights": insights,
    }
