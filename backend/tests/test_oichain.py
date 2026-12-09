"""Intraday option-chain flow: OI writing, wall shifts, walled range, the poller's dedupe."""
from datetime import datetime

from app import oichain
from app.options import IST

T0 = int(datetime(2026, 12, 8, 10, 0, tzinfo=IST).timestamp() * 1000)   # a Tuesday, 10:00 IST
MIN = 60_000


def chain(spot, ce_oi, pe_oi, ce_ltp=None, pe_ltp=None, step=50, n=10):
    """Chain rows around 26650. ce_oi / pe_oi: {strike: oi} overrides on a flat base of 100k."""
    rows = []
    for i in range(-n, n + 1):
        k = 26650 + i * step
        rows.append({"strike": k,
                     "ce": {"ltp": (ce_ltp or {}).get(k, max(5.0, 120 - i * 40)), "oi": ce_oi.get(k, 100_000)},
                     "pe": {"ltp": (pe_ltp or {}).get(k, max(5.0, 120 + i * 40)), "oi": pe_oi.get(k, 100_000)}})
    return rows


def snap(t, spot, rows):
    return {"t": t, "spot": spot, "rows": oichain.compact(rows, spot)}


def test_put_writing_and_support_moving_up_reads_bullish():
    s0 = snap(T0, 26650, chain(26650, {26800: 400_000}, {26500: 400_000}))
    s1 = snap(T0 + 15 * MIN, 26660, chain(26660, {26800: 400_000}, {26500: 400_000, 26600: 450_000}))
    s2 = snap(T0 + 30 * MIN, 26670, chain(26670, {26800: 400_000},
                                          {26500: 400_000, 26600: 700_000, 26650: 300_000}))
    f = oichain.flow([s0, s1, s2])
    assert f["ok"] and f["bias"] == "bull", f
    w15 = f["windows"][15]
    assert w15["peOiChange"] > 0 and w15["netWriting"] > 0
    assert f["windows"][30]["putWallMove"] == 100   # support shifted 26500 -> 26600 over 30 min
    assert any("support" in r for r in f["reasons"])


def test_call_writing_reads_bearish():
    s0 = snap(T0, 26650, chain(26650, {26800: 400_000}, {26500: 400_000}))
    s1 = snap(T0 + 15 * MIN, 26630, chain(26630, {26800: 400_000, 26700: 500_000}, {26500: 400_000}))
    s2 = snap(T0 + 30 * MIN, 26620, chain(26620, {26800: 400_000, 26700: 800_000, 26650: 350_000}, {26500: 400_000}))
    f = oichain.flow([s0, s1, s2])
    assert f["bias"] == "bear", f
    assert f["windows"][30]["callWallMove"] == -100   # resistance shifted 26800 -> 26700 over 30 min


def test_walled_between_strong_walls_with_flat_straddle():
    walls = ({26750: 600_000}, {26550: 600_000})
    s0 = snap(T0, 26650, chain(26650, *walls))
    s1 = snap(T0 + 30 * MIN, 26655, chain(26655, *walls))
    f = oichain.flow([s0, s1])
    w = f["walled"]
    assert w["walled"] and w["support"] == 26550 and w["resistance"] == 26750, w
    assert "WALLED" in w["note"]


def test_not_walled_when_a_wall_retreats():
    s0 = snap(T0, 26650, chain(26650, {26750: 600_000}, {26550: 600_000}))
    s1 = snap(T0 + 30 * MIN, 26700, chain(26700, {26850: 600_000}, {26550: 600_000}))
    w = oichain.flow([s0, s1])["walled"]
    assert not w["walled"] and "moving" in w["note"]


def test_first_snapshot_of_the_day_is_warming_up_and_yesterday_is_ignored():
    yday = snap(T0 - 20 * 60 * MIN, 26600, chain(26600, {}, {}))
    now = snap(T0, 26650, chain(26650, {}, {}))
    f = oichain.flow([yday, now])
    assert f["ok"] and f["warming"] and all(v is None for v in f["windows"].values())


def test_market_hours():
    assert oichain.market_open(T0)
    assert not oichain.market_open(int(datetime(2026, 12, 8, 9, 0, tzinfo=IST).timestamp() * 1000))
    assert not oichain.market_open(int(datetime(2026, 12, 12, 11, 0, tzinfo=IST).timestamp() * 1000))  # Saturday


def test_poller_stores_and_skips_unchanged_source():
    oichain._state.clear()
    calls = []

    def fetch(tg):
        calls.append(tg)
        return chain(26650, {}, {}), 26650.0, "08-Dec-2026 10:00:00", "nse"

    targets = lambda: [{"symbol": "TESTIDX", "expiry": "2026-12-15"}]  # noqa: E731
    assert oichain.poll_once(targets, fetch, T0) == 1
    assert oichain.poll_once(targets, fetch, T0 + 60_000) == 0           # not due yet
    assert oichain.poll_once(targets, fetch, T0 + oichain.POLL_S * 1000) == 0   # same NSE timestamp: skipped
    assert len(calls) == 2
    snaps = oichain.session_snaps("TESTIDX", "2026-12-15", T0)
    assert len(snaps) == 1 and len(snaps[0]["rows"]) == 2 * oichain.KEEP + 1 - 10   # chain() has only 21 strikes


def test_box_too_wide_for_one_session_is_not_walled():
    walls = ({26750: 600_000}, {26550: 600_000})       # 200-point box; ATM straddle 240 priced over 30 days
    f = oichain.flow([snap(T0, 26650, chain(26650, *walls)), snap(T0 + 30 * MIN, 26655, chain(26655, *walls))], dte=30)
    assert not f["walled"]["walled"] and "too wide" in f["walled"]["note"]
