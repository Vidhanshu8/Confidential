"""Send simulated candles to the backend, exactly like the extension does, so the dashboard has data.

Usage:  .venv\\Scripts\\python scripts\\seed_demo.py [--url http://localhost:8000] [--candles 240]
The instrument is labelled "(simulated)" so it is never mistaken for real market data.
"""
import argparse
import json
import math
import random
import time
import urllib.request


def candles(n: int, start: float, seed: int, sec: int):
    rnd = random.Random(seed)
    t0 = (int(time.time()) // sec - n) * sec * 1000
    p, out = start, []
    for i in range(n):
        drift = start * 0.0009 * math.sin(i / 18)
        o, ticks = p, [p]
        for _ in range(6):
            p = max(0.01, p + drift + rnd.gauss(0, start * 0.0015))
            ticks.append(p)
        out.append({"t": t0 + i * sec * 1000, "o": o, "h": max(ticks), "l": min(ticks), "c": p})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--candles", type=int, default=240)
    a = ap.parse_args()
    demos = [
        ("DEMO-COIN / USD (simulated)", "demo.local", 1234.56, 1),
        ("DEMO-STOCK (simulated)", "demo.local", 87.2, 2),
        ("DEMO-FX EUR/XYZ (simulated)", "demo.local", 1.0842, 3),
    ]
    for label, host, start, seed in demos:
        body = {
            "key": f"demo:{label}", "label": label, "host": host, "url": None, "candleSec": 60,
            "candles": candles(a.candles, start, seed, 60), "reset": True,
        }
        req = urllib.request.Request(
            a.url.rstrip("/") + "/api/ingest", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
        )
        print(label, "->", urllib.request.urlopen(req).read().decode())


if __name__ == "__main__":
    main()
