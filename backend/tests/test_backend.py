import json
import math
import os
import random
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

# TSA_DB is set in conftest.py

from fastapi.testclient import TestClient  # noqa: E402

from app.analysis import Settings, analyze, backtest  # noqa: E402
from app.main import app  # noqa: E402

EXT = Path(__file__).resolve().parents[2] / "extension" / "src"


def make_candles(n=200, seed=7, start=100.0):
    rnd = random.Random(seed)
    out, p = [], start
    for i in range(n):
        drift = 0.3 * math.sin(i / 15)
        o = p
        ticks = [o]
        for _ in range(5):
            p = max(1.0, p + drift + rnd.gauss(0, 0.6))
            ticks.append(p)
        out.append({"t": 1_700_000_000_000 + i * 60_000, "o": o, "h": max(ticks), "l": min(ticks), "c": p})
    return out


def test_warmup_then_signal():
    s = Settings()
    c = make_candles()
    assert analyze(c[:10], s)["action"] == "WAIT"
    a = analyze(c, s)
    assert a["ready"] and a["action"] in {"STRONG BUY", "BUY", "HOLD", "SELL", "STRONG SELL"}
    assert a["indicators"]["rsi"] is not None


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_python_matches_extension_js():
    candles = make_candles(150)
    script = f"""
      require({json.dumps(str(EXT / 'indicators.js'))});
      const S = require({json.dumps(str(EXT / 'signals.js'))});
      const c = JSON.parse(require('fs').readFileSync(0, 'utf8'));
      const s = {{emaFast:9, emaSlow:21, rsiPeriod:14, rsiLow:30, rsiHigh:70}};
      const out = [];
      for (let i = 1; i <= c.length; i++) {{ const r = S.analyze(c.slice(0, i), s); out.push([r.action, r.score, r.indicators.rsi ?? null]); }}
      console.log(JSON.stringify(out));
    """
    js = json.loads(subprocess.run(["node", "-e", script], input=json.dumps(candles), capture_output=True, text=True, check=True).stdout)
    s = Settings()
    for i in range(1, len(candles) + 1):
        a = analyze(candles[:i], s)
        assert [a["action"], a["score"]] == js[i - 1][:2], f"mismatch at {i}"
        if js[i - 1][2] is not None:
            assert a["indicators"]["rsi"] == pytest.approx(js[i - 1][2])


def test_backtest_runs():
    r = backtest(make_candles(300), Settings())
    assert r["stats"]["trades"] >= 1
    for t in r["trades"]:
        assert t["exitT"] >= t["entryT"]


def test_api_flow():
    client = TestClient(app)
    candles = make_candles(80)
    body = {"key": "k1", "label": "Demo", "host": "example.com", "candleSec": 60, "candles": candles}
    r = client.post("/api/ingest", json=body)
    assert r.status_code == 200
    iid = r.json()["instrumentId"]

    lst = client.get("/api/instruments").json()
    assert lst[0]["candle_count"] == 80

    d = client.get(f"/api/instruments/{iid}").json()
    assert d["analysis"]["ready"] and len(d["series"]["c"]) == 80
    assert client.get(f"/api/instruments/{iid}/signals").json()
    assert "stats" in client.get(f"/api/instruments/{iid}/backtest").json()

    assert client.put("/api/settings", json={"emaFast": 30, "emaSlow": 10}).status_code == 422
    assert client.put("/api/settings", json={"emaFast": 5, "emaSlow": 13}).json()["emaFast"] == 5

    r = client.post("/api/ingest", json={**body, "candles": candles[-1:], "reset": True})
    assert client.get("/api/instruments").json()[0]["candle_count"] == 1

    assert client.delete(f"/api/instruments/{iid}").status_code == 200
    assert client.get(f"/api/instruments/{iid}").status_code == 404


def test_bars_endpoint_resamples_closed_candles():
    client = TestClient(app)
    cs = make_candles(130, seed=3)
    iid = client.post("/api/ingest", json={"key": "bars-test", "label": "Bars", "host": "t", "candleSec": 60,
                                           "candles": cs, "reset": True}).json()["instrumentId"]
    r = client.get(f"/api/instruments/{iid}/bars?tf=900&limit=50").json()
    assert r["tf"] == 900 and r["baseSec"] == 60
    bars = r["candles"]
    assert bars and all(b["t"] % 900_000 == 0 for b in bars)
    assert all(b["l"] <= min(b["o"], b["c"]) and b["h"] >= max(b["o"], b["c"]) for b in bars)
    assert bars[-1]["t"] + 900_000 <= cs[-1]["t"] + 60_000          # the forming 15m bucket is left out
    assert client.get(f"/api/instruments/{iid}/bars?tf=30").json()["tf"] == 60   # never below the base candle
