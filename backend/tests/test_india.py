"""Intraday index bias (india.py) on synthetic NIFTY sessions."""
from datetime import datetime, timedelta

from app import india
from app.options import IST

D1 = datetime(2026, 12, 7, 9, 15, tzinfo=IST)     # Monday
D2 = datetime(2026, 12, 8, 9, 15, tzinfo=IST)     # Tuesday


def ms(d):
    return int(d.timestamp() * 1000)


def session(start, path, oi0=None, oi_step=0.0, vol=1000.0):
    """1m candles 9:15 onward following `path` (a list of closes)."""
    out, prev = [], path[0]
    for i, c in enumerate(path):
        t = ms(start + timedelta(minutes=i))
        k = {"t": t, "o": prev, "h": max(prev, c) + 2, "l": min(prev, c) - 2, "c": c, "v": vol}
        if oi0 is not None:
            k["oi"] = oi0 + oi_step * i
        out.append(k)
        prev = c
    return out


def flat_day():
    return session(D1, [26000 + (8 if i % 2 else -8) for i in range(375)])


def up_day(n=240, base=26000.0):
    # 15 quiet minutes, then a steady climb with small pullbacks
    path = [base + (3 if i % 2 else -3) for i in range(15)]
    for i in range(n - 15):
        path.append(path[-1] + (4 if i % 5 else -6))
    return path


def test_trending_up_day_reads_bullish_with_a_long_plan():
    idx = flat_day() + session(D2, up_day())
    fut = session(D2, [x + 120 for x in up_day()], oi0=10_000_000, oi_step=2_000)
    now = idx[-1]["t"] + 60_000
    r = india.analyze("NIFTY", idx, now, fut=fut)
    assert r["ok"] and r["live"]
    votes = {c["key"]: c["vote"] for c in r["checks"]}
    assert votes["orb"] == 1 and votes["cpr"] == 1 and votes["vwap"] == 1 and votes["futoi"] == 1, votes
    assert r["bias"] == "BULLISH" and r["score"] >= india.BIAS_AT
    p = r["plan"]
    assert p["direction"] == "LONG" and p["stop"] < p["entry"] < p["tp1"] < p["tp2"]
    assert p["risk"] >= 0.6 * r["atr5"] * 0.99


def test_only_regular_session_candles_count():
    idx = flat_day() + session(D2, up_day(375))
    last_trade = idx[-1]["c"]
    after = {"t": ms(D2.replace(hour=15, minute=35)), "o": 1, "h": 99999, "l": 1, "c": 12345.0, "v": 0}
    r = india.analyze("NIFTY", idx + [after], idx[-1]["t"] + 60_000)
    assert r["spot"] == last_trade


def test_before_930_is_blocked():
    idx = flat_day() + session(D2, up_day(10))
    now = ms(D2 + timedelta(minutes=10))
    r = india.analyze("NIFTY", idx, now)
    assert r["ok"] and r["live"] and r["blocked"] and r["gates"][0].startswith("Before 9:30")
    assert india.opening_range(session(D2, up_day(10)))["complete"] is False


def test_cpr_and_opening_range():
    c = india.cpr(26100, 25900, 26050)
    assert c["bc"] <= c["p"] <= c["tc"] and c["r1"] > c["tc"] and c["s1"] < c["bc"]
    orr = india.opening_range(session(D2, up_day(40)))
    assert orr["complete"] and orr["l"] < orr["h"]


def test_futures_buildup_labels():
    up_oi_up = session(D2, [26000 + i for i in range(30)], oi0=1e7, oi_step=5_000)
    dn_oi_up = session(D2, [26000 - i for i in range(30)], oi0=1e7, oi_step=5_000)
    up_oi_dn = session(D2, [26000 + i for i in range(30)], oi0=1e7, oi_step=-5_000)
    assert india._fut_buildup(up_oi_up)[2] == "long build-up"
    assert india._fut_buildup(dn_oi_up)[2] == "short build-up"
    assert india._fut_buildup(up_oi_dn)[2] == "short covering"


def test_smt_divergence_at_the_highs():
    a = india.resample(session(D2, [26000 + i for i in range(60)]), 300)          # keeps making new highs
    b_path = [64000 + 3 * i for i in range(30)] + [64070 - 2 * i for i in range(30)]
    b = india.resample(session(D2, b_path), 300)                                   # fails to
    vote, txt = india._smt(a, b, "BANKNIFTY")
    assert vote == -1 and "bearish SMT" in txt


def test_index_plan_targets_levels_beyond_one_r():
    lv = [{"name": "PDL", "price": 25874.0}, {"name": "PDC", "price": 25931.2}, {"name": "Day low", "price": 25840.2}]
    p = india.index_plan("SHORT", 25911.7, 20.0, lv, None)
    assert p["stopAt"] == "PDC" and p["tp1At"] == "PDL" and p["tp2At"] == "Day low"
    assert p["rr1"] >= 1
