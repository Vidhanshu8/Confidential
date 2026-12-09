"""ICT key levels: the reference prices institutional traders mark every day.

All times are New York time. The trading day rolls at 17:00 NY (the FX convention), which keeps every
market's session inside one "day": Indian cash (22:45-05:00 NY) and US cash (09:30-16:00 NY) included.

  * PDH / PDL       previous trading day high / low (classic liquidity pools)
  * PWH / PWL       previous week high / low
  * Asian range     20:00-00:00 NY high / low (London often raids one side of it)
  * NY midnight open  00:00 NY open: ICT's reference for premium (above) vs discount (below) for the day
  * Daily open      first price of the trading day (17:00 NY)
  * London open     02:00 NY open
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Optional
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
ROLL_HOURS = 7  # 17:00 NY + 7h = midnight -> the next trading date


@lru_cache(maxsize=50_000)
def _ny_hour(hour: int) -> datetime:
    return datetime.fromtimestamp(hour * 3600, tz=timezone.utc).astimezone(NY).replace(tzinfo=None)


def _ny(t_ms: int) -> datetime:
    """Naive New York wall-clock time (only hour / date are used). The UTC offset only changes on the hour, so the
    time-zone conversion is done once per hour."""
    h, rem = divmod(t_ms, 3_600_000)
    return _ny_hour(h) + timedelta(milliseconds=rem)


def trading_date(t_ms: int) -> date:
    return (_ny(t_ms) + timedelta(hours=ROLL_HOURS)).date()


def _hl(cs: list[dict]) -> Optional[tuple[float, float]]:
    return (max(c["h"] for c in cs), min(c["l"] for c in cs)) if cs else None


def key_levels(candles: list[dict], base_sec: int) -> dict:
    """Returns {"levels": [{key, label, price, t}], "asian": {...}|None, "midnightOpen": float|None, ...}."""
    out: dict = {"levels": [], "asian": None, "midnightOpen": None, "dailyOpen": None, "londonOpen": None,
                 "pdh": None, "pdl": None, "pwh": None, "pwl": None, "london": None, "ndog": None, "nwog": None}
    if len(candles) < 2:
        return out
    days: dict[date, list[dict]] = {}
    for c in candles[-6000:]:
        days.setdefault(trading_date(c["t"]), []).append(c)
    order = sorted(days)
    today = order[-1]
    cur = days[today]

    def add(key, label, price, t=None):
        if price is not None:
            out["levels"].append({"key": key, "label": label, "price": price, "t": t})

    if len(order) >= 2:
        prev = days[order[-2]]
        out["pdh"], out["pdl"] = _hl(prev)
        add("pdh", "PDH", out["pdh"], prev[0]["t"])
        add("pdl", "PDL", out["pdl"], prev[0]["t"])
    week = lambda d: d.isocalendar()[:2]
    this_week = week(today)
    prev_weeks = sorted({week(d) for d in order if week(d) < this_week})
    if prev_weeks:
        pw = [c for d in order if week(d) == prev_weeks[-1] for c in days[d]]
        out["pwh"], out["pwl"] = _hl(pw)
        add("pwh", "PWH", out["pwh"], pw[0]["t"])
        add("pwl", "PWL", out["pwl"], pw[0]["t"])
        # New Week Opening Gap: last close of the previous week -> first open of this week (FX / gold / indices).
        wk = [c for d in order if week(d) == this_week for c in days[d]]
        if wk and pw[-1]["c"] != wk[0]["o"]:
            lo, hi = sorted((pw[-1]["c"], wk[0]["o"]))
            out["nwog"] = {"lo": lo, "hi": hi, "ce": (lo + hi) / 2, "t": wk[0]["t"]}
    if len(order) >= 2 and base_sec < 86400:
        prev = days[order[-2]]
        if prev[-1]["c"] != cur[0]["o"]:   # New Day Opening Gap
            lo, hi = sorted((prev[-1]["c"], cur[0]["o"]))
            out["ndog"] = {"lo": lo, "hi": hi, "ce": (lo + hi) / 2, "t": cur[0]["t"]}

    if base_sec < 86400:
        out["dailyOpen"] = cur[0]["o"]
        add("dailyOpen", "Daily open", cur[0]["o"], cur[0]["t"])
        if base_sec <= 4 * 3600:
            asian = [c for c in cur if _ny(c["t"]).hour >= 20]
            mid = next((c for c in cur if 0 <= _ny(c["t"]).hour < 17), None)
            lon = next((c for c in cur if 2 <= _ny(c["t"]).hour < 17), None)
            if asian and base_sec <= 3600:
                hi, lo = _hl(asian)
                done = any(_ny(c["t"]).hour < 17 for c in cur)
                out["asian"] = {"high": hi, "low": lo, "complete": done, "t": asian[0]["t"]}
                add("asiaHigh", "Asia high", hi, asian[0]["t"])
                add("asiaLow", "Asia low", lo, asian[0]["t"])
            if mid:
                out["midnightOpen"] = mid["o"]
                add("midnightOpen", "NY midnight open", mid["o"], mid["t"])
            if lon and base_sec <= 3600:
                out["londonOpen"] = lon["o"]
                add("londonOpen", "London open", lon["o"], lon["t"])
            ls = [c for c in cur if 2 <= _ny(c["t"]).hour < 5]
            if ls and base_sec <= 3600:   # London session range: NY session's first draw on liquidity
                hi, lo = _hl(ls)
                out["london"] = {"high": hi, "low": lo, "complete": any(_ny(c["t"]).hour >= 5 and _ny(c["t"]).hour < 17
                                                                         for c in cur), "t": ls[0]["t"]}
                add("londonHigh", "London high", hi, ls[0]["t"])
                add("londonLow", "London low", lo, ls[0]["t"])
    return out


def raided(candles: list[dict], level: float, side: str, lookback: int = 15) -> Optional[dict]:
    """Did a recent candle trade through `level` and close back inside? side='low' = sell-side raid."""
    for c in reversed(candles[-lookback:]):
        if side == "low" and c["l"] < level <= c["c"]:
            return {"t": c["t"], "level": level}
        if side == "high" and c["h"] > level >= c["c"]:
            return {"t": c["t"], "level": level}
    return None
