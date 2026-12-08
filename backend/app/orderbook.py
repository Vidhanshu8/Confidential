"""Order book snapshot metrics: spread, depth imbalance, and liquidity walls."""
from __future__ import annotations

from statistics import median
from typing import Optional


def clean_side(rows: list[list[float]]) -> list[tuple[float, float]]:
    out = []
    for r in rows:
        if len(r) >= 2 and r[0] is not None and r[1] is not None and r[0] > 0 and r[1] > 0:
            out.append((float(r[0]), float(r[1])))
    return out


def metrics(bids_raw: list[list[float]], asks_raw: list[list[float]], depth: int = 10) -> Optional[dict]:
    bids = sorted(clean_side(bids_raw), key=lambda x: -x[0])
    asks = sorted(clean_side(asks_raw), key=lambda x: x[0])
    if not bids or not asks:
        return None
    if bids[0][0] > asks[0][0]:  # user picked the sides the other way round
        bids, asks = sorted(asks, key=lambda x: -x[0]), sorted(bids, key=lambda x: x[0])
    b, a = bids[:depth], asks[:depth]
    bq, aq = sum(q for _, q in b), sum(q for _, q in a)
    best_bid, best_ask = b[0][0], a[0][0]
    mid = (best_bid + best_ask) / 2

    def walls(side):
        if len(side) < 3:
            return []
        m = median(q for _, q in side)
        return [{"price": p, "qty": q, "x": q / m} for p, q in side if m > 0 and q >= 3 * m]

    return {
        "bestBid": best_bid,
        "bestAsk": best_ask,
        "mid": mid,
        "spread": best_ask - best_bid,
        "spreadPct": (best_ask - best_bid) / mid * 100 if mid else None,
        "bidQty": bq,
        "askQty": aq,
        "imbalance": (bq - aq) / (bq + aq) if bq + aq else 0.0,  # +1 all bids, -1 all asks
        "levels": min(len(b), len(a)),
        "bidWalls": walls(b),
        "askWalls": walls(a),
        "bids": b,
        "asks": a,
    }
