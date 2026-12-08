"""Technical indicators as full series (aligned with the input; None until enough data).

Pure Python, no third-party deps. The math intentionally matches extension/src/indicators.js
so the dashboard and the in-page panel agree when they use the same settings.
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

Series = list[Optional[float]]


def ema_series(values: Sequence[float], p: int) -> Series:
    out: Series = [None] * len(values)
    if p < 1 or len(values) < p:
        return out
    e = sum(values[:p]) / p
    out[p - 1] = e
    k = 2 / (p + 1)
    for i in range(p, len(values)):
        e = values[i] * k + e * (1 - k)
        out[i] = e
    return out


def rsi_series(values: Sequence[float], p: int = 14) -> Series:
    out: Series = [None] * len(values)
    if len(values) < p + 1:
        return out
    gain = loss = 0.0
    for i in range(1, p + 1):
        d = values[i] - values[i - 1]
        if d > 0:
            gain += d
        else:
            loss -= d
    gain /= p
    loss /= p
    out[p] = _rsi(gain, loss)
    for i in range(p + 1, len(values)):
        d = values[i] - values[i - 1]
        gain = (gain * (p - 1) + max(d, 0.0)) / p
        loss = (loss * (p - 1) + max(-d, 0.0)) / p
        out[i] = _rsi(gain, loss)
    return out


def _rsi(gain: float, loss: float) -> float:
    if loss == 0:
        return 50.0 if gain == 0 else 100.0
    return 100 - 100 / (1 + gain / loss)


def macd_series(values: Sequence[float], fast: int = 12, slow: int = 26, sig: int = 9):
    """Returns (macd_line, signal_line, histogram), each aligned with `values`."""
    n = len(values)
    ef, es = ema_series(values, fast), ema_series(values, slow)
    line: Series = [None] * n
    idx = [i for i in range(n) if ef[i] is not None and es[i] is not None]
    for i in idx:
        line[i] = ef[i] - es[i]  # type: ignore[operator]
    compact = [line[i] for i in idx]
    sg_compact = ema_series(compact, sig)  # type: ignore[arg-type]
    signal: Series = [None] * n
    hist: Series = [None] * n
    for j, i in enumerate(idx):
        if sg_compact[j] is not None:
            signal[i] = sg_compact[j]
            hist[i] = line[i] - sg_compact[j]  # type: ignore[operator]
    return line, signal, hist


def bollinger_series(values: Sequence[float], p: int = 20, mult: float = 2.0):
    """Returns (mid, upper, lower)."""
    n = len(values)
    mid: Series = [None] * n
    up: Series = [None] * n
    lo: Series = [None] * n
    for i in range(p - 1, n):
        w = values[i - p + 1 : i + 1]
        m = sum(w) / p
        sd = math.sqrt(sum((x - m) ** 2 for x in w) / p)
        mid[i], up[i], lo[i] = m, m + mult * sd, m - mult * sd
    return mid, up, lo


def atr_series(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], p: int = 14) -> Series:
    n = len(closes)
    out: Series = [None] * n
    if n < p + 1:
        return out
    tr = [
        max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        for i in range(1, n)
    ]
    a = sum(tr[:p]) / p
    out[p] = a
    for j in range(p, len(tr)):
        a = (a * (p - 1) + tr[j]) / p
        out[j + 1] = a
    return out
