"""Filter model (display only): learns which setups win, scores trades only when they open, judged vs the rules."""
import random

from app import ml

T0 = 1_760_000_000_000


def _rows(n, seed=1):
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        good = rnd.random() < 0.5
        win = rnd.random() < (0.7 if good else 0.2)       # the "sweep" check really matters; "noise" doesn't
        f = ml.chart_features({"sweep": good, "noise": rnd.random() < 0.5}, 60, 3.0, T0 + i * 3600_000, "crypto", "LONG")
        out.append({"id": i, "f": f, "y": int(win), "r": 3.0 if win else -1.0, "p": None, "t": T0 + i, "open": False})
    return out


def test_fit_learns_the_check_that_matters_and_needs_enough_trades():
    assert ml.fit(_rows(ml.MIN_TRAIN - 1)) is None
    m = ml.fit(_rows(400))
    w = dict(zip(m["names"], m["w"][1:]))
    assert w["check:sweep"] > 0.5 and abs(w["check:noise"]) < 0.4
    good = ml.chart_features({"sweep": True, "noise": False}, 60, 3.0, T0, "crypto", "LONG")
    bad = ml.chart_features({"sweep": False, "noise": False}, 60, 3.0, T0, "crypto", "LONG")
    assert ml.predict(m, good) > 0.55 > 0.3 > ml.predict(m, bad)
    assert m["effects"][0]["name"] == "check:sweep"


def test_record_compares_the_filter_with_the_rules_on_scored_trades_only():
    rows = _rows(400)
    m = ml.fit(rows)
    test = _rows(120, seed=7)
    for r in test:
        r["p"] = ml.predict(m, r["f"])                       # stored at open: the model never saw these outcomes
    ml._mem["chart"] = {"model": m, "closed": 520, "fitted": 1e18}
    rec = ml.record("chart", rows + test)
    assert rec["scored"] == 120 and rec["ready"]
    assert rec["filterKeeps"]["avgR"] > rec["rulesOnly"]["avgR"] > rec["filterSkips"]["avgR"]
    assert rec["skill"] > 0 and rec["helps"] is True and "adding value" in rec["verdict"]
    ml._mem.pop("chart", None)


def test_score_open_only_scores_open_trades_without_a_probability():
    rows = _rows(100)
    rows.append({"id": 999, "f": rows[0]["f"], "y": None, "r": None, "p": None, "t": T0, "open": True})
    rows.append({"id": 998, "f": rows[0]["f"], "y": None, "r": None, "p": 0.4, "t": T0, "open": True})
    ml._mem.pop("t1", None)
    saved = {}
    assert ml.score_open("t1", rows, lambda i, p: saved.__setitem__(i, p)) == 1 and list(saved) == [999]
    ml._mem.pop("t1", None)


def test_india_features_use_votes_style_strike_and_time():
    f = ml.india_features([{"key": "oi", "vote": 1}, {"key": "vwap", "vote": -1}, {"key": "x", "vote": None}], 4,
                          "range", "ITM", T0, "SHORT")
    assert f["vote:oi"] == 1 and f["vote:vwap"] == -1 and "vote:x" not in f
    assert f["style:range"] == 1 and f["strike:ITM"] == 1 and f["long"] == -1 and f["score"] == 0.4
    assert sum(1 for k in f if k.startswith("time:")) == 1


def test_ml_endpoint_reports_both_models():
    from fastapi.testclient import TestClient
    from app import main
    j = TestClient(main.app).get("/api/ml").json()
    assert set(j) == {"chart", "india"} and "verdict" in j["chart"] and j["india"]["minTrain"] == ml.MIN_TRAIN
