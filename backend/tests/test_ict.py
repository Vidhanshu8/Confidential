from datetime import datetime
from zoneinfo import ZoneInfo

from app.smc import analyze_smc, silver_bullet
from app.topdown import TAP_WINDOW, _smt


def _c(i, o, h, l, c):
    return {"t": 1_700_000_000_000 + i * 60_000, "o": o, "h": h, "l": l, "c": c, "v": 1.0}


def test_fvg_closed_through_becomes_inverse_fvg_and_bpr():
    rows = [(9.5, 10, 9, 9.5)] * 4 + [(10, 13, 10, 13), (12.5, 12.5, 11.5, 12), (12, 12, 9.4, 9.5)] + [(9.5, 9.8, 9.2, 9.5)] * 3
    cs = [_c(i, *r) for i, r in enumerate(rows)]
    sm = analyze_smc(cs, [1.0] * len(cs))
    inv = [z for z in sm["ifvgs"] if z["dir"] == "bear"]
    assert inv and inv[0]["lo"] == 10 and inv[0]["hi"] == 11.5      # bullish gap closed through -> resistance
    assert any(b["dir"] == "bear" and b["lo"] >= 10 and b["hi"] <= 11.5 for b in sm["bprs"])


def test_silver_bullet_hours():
    ny = ZoneInfo("America/New_York")
    ms = lambda h, m: int(datetime(2026, 12, 9, h, m, tzinfo=ny).timestamp() * 1000)
    assert "AM" in silver_bullet(ms(10, 30))
    assert "London" in silver_bullet(ms(3, 5))
    assert silver_bullet(ms(12, 0)) is None


def test_smt_divergence():
    n = 3 * TAP_WINDOW
    t0 = 1_700_000_000_000
    ours = [{"t": t0 + i * 900_000, "o": 101, "h": 102, "l": 100 if i < n - TAP_WINDOW else 99, "c": 101} for i in range(n)]
    other = [{"t": t0 + i * 900_000, "o": 51, "h": 52, "l": 50 if i < n - TAP_WINDOW else 51, "c": 51} for i in range(n)]
    r = _smt(ours, {"label": "ETH", "candles": other, "baseSec": 900}, 900, True)
    assert r["ok"] and "bullish SMT" in r["detail"]
    same = [dict(c, l=c["l"] - 2) if i >= n - TAP_WINDOW else c for i, c in enumerate(other)]
    assert _smt(ours, {"label": "ETH", "candles": same, "baseSec": 900}, 900, True)["ok"] is False
