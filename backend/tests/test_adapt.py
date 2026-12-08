"""Adaptive layer: learns only from live shadow trades, and only acts on strong evidence."""
import json
import random

from app import adapt, db, main
from app.forward import PROBE


def test_p_better_and_variant_choice_need_strong_evidence():
    rnd = random.Random(1)
    good = [rnd.gauss(0.4, 1.0) for _ in range(60)]
    meh = [rnd.gauss(0.0, 1.0) for _ in range(60)]
    assert adapt.p_better(good, meh) > 0.95 and adapt.p_better(meh, good) < 0.05
    res = adapt.choose_variant({"0.3|managed": meh, "0.1|target": good}, "0.3|managed")
    assert res["switch"] and res["variant"] == "0.1|target"
    # same edge, but too few live trades: keep learning, don't switch
    few = adapt.choose_variant({"0.3|managed": meh, "0.1|target": good[:20]}, "0.3|managed")
    assert not few["switch"] and few["variant"] == "0.3|managed"
    # a small, noisy difference isn't enough
    close = [x + 0.05 for x in meh]
    assert not adapt.choose_variant({"0.3|managed": meh, "0.2|managed": close}, "0.3|managed")["switch"]
    # an unprofitable variant never takes over, however much better than a worse one
    bad, worse = [x - 0.3 for x in meh], [x - 0.9 for x in meh]
    assert not adapt.choose_variant({"0.3|managed": worse, "0.5|target": bad}, "0.3|managed")["switch"]


def test_weights_learn_from_probe_with_shrinkage():
    rnd = random.Random(2)
    rows = []
    for i in range(120):
        sweep = i % 2 == 0
        rows.append({"status": "win", "r_net": rnd.gauss(0.6 if sweep else -0.3, 0.8), "score": 60,
                     "checks": json.dumps({"sweep": sweep, "rsi": i % 3 == 0, "ote": None})})
    lw = adapt.learn_weights(rows, {"sweep": 10, "rsi": 5, "ote": 5})
    e = {x["key"]: x for x in lw["edges"]}
    assert lw["ready"] and lw["weights"]["sweep"] > 10 and abs(e["sweep"]["shrunk"]) < abs(e["sweep"]["edge"])
    assert lw["weights"]["ote"] == 5                       # never observed: unchanged
    assert 0.25 * 5 <= lw["weights"]["rsi"] <= 2 * 5
    assert adapt.learn_weights(rows[:30], {"sweep": 10})["weights"] is None   # below MIN_PROBE: report only


def _fwd(iid, variant, r, t):
    b, ex = (0.3, "target") if variant == PROBE else adapt.parse(variant)
    db.fwd_add({"instrument_id": iid, "variant": variant, "buffer": b, "exits": ex, "plan_t": t, "issued_at": t,
                "direction": "LONG", "verdict": "TAKE", "score": 70, "ref_price": 100, "stop": 99, "tp1": 101,
                "tp2": 103, "target": 102, "fee_pct": 0, "checks": {"sweep": r > 0}})
    tr = [x for x in db.fwd_trades(iid) if x["variant"] == variant and x["plan_t"] == t][0]
    db.fwd_update(tr["id"], status="win" if r > 0 else "loss", closed_t=t + 1, r_net=r, r_gross=r, cost_r=0,
                  entry=100, entry_t=t)


def test_update_switches_logs_and_respects_user_settings(monkeypatch):
    iid = db.upsert_instrument("adapt-test", "Adapt test", "t", "", 60)
    db.fwd_clear()
    adapt.reset()
    rnd = random.Random(3)
    for k in range(50):
        _fwd(iid, "0.3|managed", rnd.gauss(-0.1, 1.0), 1000 + k)
        _fwd(iid, "0.1|target", rnd.gauss(0.6, 1.0), 1000 + k)
    st = adapt.update(lambda i: "0.3|managed", {"sweep": 10})
    assert st["instruments"][str(iid)]["active"] == "0.1|target"
    assert st["log"][-1]["to"] == "0.1|target"
    # plans now use the learned variant
    monkeypatch.setattr(main, "current_variant", lambda i: "0.3|managed")
    assert main.effective_variant(iid, {"adaptive": True}) == "0.1|target"
    assert main.effective_variant(iid, {"adaptive": False}) == "0.3|managed"
    # the user changes their own settings: learning restarts from them
    st = adapt.update(lambda i: "0.5|target", {"sweep": 10})
    assert st["instruments"][str(iid)]["configured"] == "0.5|target"
    db.fwd_clear()
    adapt.reset()


def test_learned_weights_drive_plans_only_when_adaptive(monkeypatch):
    adapt.reset()
    adapt._mem["st"] = {"weights": {**main.validate.W, "sweep": 17.0}, "instruments": {}, "log": []}
    monkeypatch.setattr(main, "get_account", lambda: {"adaptive": True})
    assert main.current_weights()["sweep"] == 17.0
    monkeypatch.setattr(main, "get_account", lambda: {"adaptive": False})
    assert main.current_weights() is None or main.current_weights().get("sweep") != 17.0
    adapt.reset()
