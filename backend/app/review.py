"""Weekly review: what worked, what didn't, and which rules were broken. Built from the trade journal, the
plan journal (the engine's own graded setups) and the stored economic calendar."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from . import econcal
from .plan import journal_stats
from .risk import trade_flags
from .smc import kill_zone

WEEK_MS = 7 * 86400_000
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def week_start(t_ms: int) -> int:
    d = datetime.fromtimestamp(t_ms / 1000)
    d = (d - timedelta(days=d.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(d.timestamp() * 1000)


def agg(rows: list[dict]) -> Optional[dict]:
    if not rows:
        return None
    wins = [r for r in rows if (r["pnl"] or 0) > 0]
    gw = sum(r["pnl"] for r in wins)
    gl = -sum(r["pnl"] for r in rows if (r["pnl"] or 0) < 0)
    rs = [r["r"] for r in rows if r.get("r") is not None]
    return {"trades": len(rows), "winRatePct": 100 * len(wins) / len(rows), "pnl": sum(r["pnl"] or 0 for r in rows),
            "avgR": sum(rs) / len(rs) if rs else None, "totalR": sum(rs), "profitFactor": gw / gl if gl else None}


def _group(rows: list[dict], key) -> list[dict]:
    g: dict[str, list] = {}
    for r in rows:
        g.setdefault(key(r), []).append(r)
    return sorted(({"name": k, **agg(v)} for k, v in g.items()), key=lambda x: -x["pnl"])


def news_breaks(trades: list[dict], events: list[dict], before_min: int, after_min: int) -> dict[int, str]:
    out = {}
    hi = [e for e in events if e["impact"] == "High"]
    for t in trades:
        curs, _ = econcal.currencies_for(t["label"])
        for e in hi:
            if e["currency"] in curs and e["t"] - before_min * 60_000 <= t["opened_t"] <= e["t"] + after_min * 60_000:
                out[t["id"]] = f"opened around {e['currency']} {e['title']}"
                break
    return out


def weekly(trades: list[dict], plans: list[dict], account: dict, start_ms: int, events: list[dict]) -> dict:
    end_ms = start_ms + WEEK_MS
    closed = [t for t in trades if t["status"] == "closed" and start_ms <= (t["closed_t"] or 0) < end_ms]
    prev = [t for t in trades if t["status"] == "closed" and start_ms - WEEK_MS <= (t["closed_t"] or 0) < start_ms]
    opened = [t for t in trades if start_ms <= t["opened_t"] < end_ms]
    flags = trade_flags(trades, account)
    news = news_breaks(opened, events, int(account.get("newsBeforeMin", 30)), int(account.get("newsAfterMin", 15)))

    breaks = []
    for t in sorted(opened + [t for t in closed if t not in opened], key=lambda x: x["opened_t"]):
        b = []
        if t.get("followed_plan") == 0:
            b.append("broke own plan")
        if t.get("plan_verdict") and t["plan_verdict"] not in ("TAKE", "CONSIDER"):
            b.append(f"engine said {t['plan_verdict']}")
        b += flags.get(t["id"], [])
        if t["id"] in news:
            b.append(news[t["id"]])
        if (t.get("emotion_before") or "") in ("fomo", "revenge", "angry", "tired", "bored"):
            b.append(f"traded while {t['emotion_before']}")
        b += [f"mistake: {m}" for m in t.get("mistakes") or []]
        if b:
            breaks.append({"id": t["id"], "label": t["label"], "t": t["opened_t"], "r": t.get("r"), "pnl": t.get("pnl"),
                           "breaks": b})
    counts: dict[str, int] = {}
    for x in breaks:
        for b in x["breaks"]:
            k = b.split(":")[0] if b.startswith("mistake") else b.split(" around ")[0]
            counts[k] = counts.get(k, 0) + 1
    broken_ids = {x["id"] for x in breaks}
    clean = [t for t in closed if t["id"] not in broken_ids]
    dirty = [t for t in closed if t["id"] in broken_ids]

    week_plans = [p for p in plans if p["status"] != "open" and start_ms <= (p.get("closed_t") or 0) < end_ms]
    overall, before = agg(closed), agg(prev)
    rs = sorted((t for t in closed if t.get("r") is not None), key=lambda t: t["r"])
    summary = []
    if overall:
        summary.append(f"{overall['trades']} closed trades, {overall['winRatePct']:.0f}% winners, "
                       f"{overall['totalR']:+.2f}R, P&L {overall['pnl']:+,.2f}.")
        if before:
            summary.append(f"Previous week: {before['trades']} trades, {before['totalR']:+.2f}R.")
    else:
        summary.append("No closed trades this week.")
    if clean and dirty:
        a, b = agg(clean), agg(dirty)
        summary.append(f"Clean trades averaged {a['avgR'] or 0:+.2f}R; trades with rule breaks {b['avgR'] or 0:+.2f}R "
                       f"({b['totalR']:+.2f}R in total).")
    elif dirty:
        summary.append(f"Every trade this week broke at least one rule ({agg(dirty)['totalR']:+.2f}R).")
    if counts:
        top = max(counts.items(), key=lambda kv: kv[1])
        summary.append(f"Most common break: {top[0]} ({top[1]}×). Make that next week's one focus.")
    by_session = _group(closed, lambda t: kill_zone(t["opened_t"]) or "Outside kill zones")
    if len(by_session) > 1 and by_session[-1]["pnl"] < 0:
        summary.append(f"Weakest session: {by_session[-1]['name']} ({by_session[-1]['pnl']:+,.2f}).")
    ms = journal_stats(week_plans)
    if ms["trades"]:
        summary.append(f"Engine plans graded this week: {ms['trades']}, {ms['winRatePct']:.0f}% winners, "
                       f"{ms['totalR']:+.2f}R.")
    return {
        "weekStart": start_ms, "weekEnd": end_ms, "overall": overall, "previousWeek": before,
        "bySetup": _group(closed, lambda t: t.get("setup") or "untagged"),
        "bySession": by_session,
        "byInstrument": _group(closed, lambda t: t["label"]),
        "byEmotion": _group(closed, lambda t: t.get("emotion_before") or "unknown"),
        "byDirection": _group(closed, lambda t: t["direction"]),
        "byWeekday": _group(closed, lambda t: DAYS[datetime.fromtimestamp(t["opened_t"] / 1000).weekday()]),
        "ruleBreaks": breaks, "breakCounts": counts,
        "cleanTrades": agg(clean), "tradesWithBreaks": agg(dirty),
        "best": rs[-1] if rs else None, "worst": rs[0] if rs else None,
        "model": ms, "summary": summary,
    }
