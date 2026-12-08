"""Bar-by-bar replay practice: you see the chart at a past moment with the plan hidden, decide LONG / SHORT /
SKIP, then the engine's plan and both outcomes are revealed. Scores you against the engine over a session."""
from __future__ import annotations

import random
import secrets
from typing import Optional

from .plan import build_plan, evaluate_outcome

SHOW = 300
WINDOW = 2000
MIN_HISTORY, MIN_FORWARD = 300, 120


def new_session(instrument_id: int, n: int, seed: Optional[int] = None) -> dict:
    if n < MIN_HISTORY + MIN_FORWARD:
        raise ValueError(f"Need at least {MIN_HISTORY + MIN_FORWARD} candles for practice (have {n}).")
    rnd = random.Random(seed)
    i = rnd.randint(max(MIN_HISTORY, n // 3), n - MIN_FORWARD)
    return {"id": secrets.token_hex(6), "instrumentId": instrument_id, "i": i, "rounds": [], "answered": False}


def view(candles: list[dict], i: int) -> list[dict]:
    return candles[max(0, i - SHOW + 1): i + 1]


def _atr(cs: list[dict], p: int = 14) -> float:
    w = cs[-p - 1:]
    trs = [max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"])) for a, b in zip(w, w[1:])]
    return sum(trs) / len(trs) if trs else abs(cs[-1]["c"]) * 0.001


def reveal(candles: list[dict], i: int, base_sec: int, s, min_rr: float, choice: str,
           stop: Optional[float] = None, target: Optional[float] = None, weights: Optional[dict] = None) -> dict:
    hist = candles[max(0, i + 1 - WINDOW): i + 1]
    later = candles[i + 1:]
    p = build_plan(hist, base_sec, s, min_rr, weights=weights)
    price = hist[-1]["c"]
    engine_action = p["direction"] if p["verdict"] in ("TAKE", "CONSIDER") else "SKIP"
    engine_out = None
    if engine_action != "SKIP":
        engine_out = evaluate_outcome(p["direction"], hist[-1]["t"], p["stop"], p["target"], p["entry"], later)
    user = {"choice": choice, "stop": None, "target": None, "outcome": None, "r": 0.0}
    if choice in ("LONG", "SHORT"):
        d = 1 if choice == "LONG" else -1
        if stop is None or (price - stop) * d <= 0:
            stop = p["stop"] if p["direction"] == choice and p["stop"] else price - d * 1.5 * _atr(hist)
        risk = (price - stop) * d
        if target is None or (target - price) * d <= 0:
            target = price + d * max(min_rr, 1.0) * risk
        out = evaluate_outcome(choice, hist[-1]["t"], stop, target, price, later)
        user.update(stop=stop, target=target, outcome=out, r=(out or {}).get("r", 0.0))
    end_t = max((x or {}).get("closedT") or 0 for x in (engine_out, user["outcome"]))
    fwd_n = max(60, sum(1 for c in later if c["t"] <= end_t) + 10)
    return {
        "plan": p, "price": price, "t": hist[-1]["t"],
        "engine": {"action": engine_action, "verdict": p["verdict"], "score": p["score"], "outcome": engine_out,
                   "r": (engine_out or {}).get("r", 0.0)},
        "user": user, "agree": engine_action == choice,
        "forward": later[:min(fwd_n, 400)],
    }


def tally(rounds: list[dict]) -> dict:
    n = len(rounds)
    taken = [r for r in rounds if r["choice"] != "SKIP"]
    return {"rounds": n, "agreementPct": 100 * sum(1 for r in rounds if r["agree"]) / n if n else None,
            "userR": sum(r["userR"] for r in rounds), "engineR": sum(r["engineR"] for r in rounds),
            "userTrades": len(taken), "userWins": sum(1 for r in taken if r["userR"] > 0),
            "engineTrades": sum(1 for r in rounds if r["engineAction"] != "SKIP"),
            "engineWins": sum(1 for r in rounds if r["engineR"] > 0)}
