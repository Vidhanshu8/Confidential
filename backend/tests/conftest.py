"""Hermetic test setup: temp database, no .env providers, no network calls."""
import os
import tempfile
import time
from pathlib import Path

# must run before app modules are imported (they read the environment at import)
os.environ["TSA_DB"] = str(Path(tempfile.mkdtemp()) / "test.db")
os.environ["TSA_FUNDAMENTALS_PROVIDER"] = ""   # set-but-empty: .env cannot override it
os.environ["TSA_CALENDAR_URL"] = "http://127.0.0.1:9/disabled"
os.environ["TSA_AUTO_UPDATE"] = "0"           # no background feed thread in tests
os.environ["TSA_ORDERFLOW"] = "0"             # no exchange calls
os.environ["TSA_CONTEXT"] = "0"               # no Yahoo / CFTC calls
os.environ["TSA_BACKFILL"] = "0"           # no automatic history loads
os.environ["TSA_NSE_WATCH"] = "0"          # no NIFTY 50 / BANK stock watch thread
os.environ["TSA_MARKET_WATCH"] = "0"       # no crypto / forex watch thread
os.environ["TSA_FORWARD"] = "0"               # live shadow test off unless a test turns it on
os.environ["TSA_INVEST_TIMING"] = "0"         # no Yahoo daily candles for the Investing timing read
for k in ("UPSTOX_ACCESS_TOKEN", "DHAN_CLIENT_ID", "DHAN_ACCESS_TOKEN", "SEC_USER_AGENT", "OANDA_API_TOKEN",
          "MT5_PATH", "MT5_LOGIN", "MT5_PASSWORD", "MT5_SERVER", "MT5_UTC_OFFSET_HOURS",
          "TSA_USER", "TSA_PASSWORD", "TSA_JWT_SECRET", "TSA_SESSION_DAYS", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):  # login off unless a test turns it on
    os.environ[k] = ""

import pytest  # noqa: E402

from app import econcal  # noqa: E402


@pytest.fixture(autouse=True)
def quiet_calendar():
    """Empty, fresh calendar so plan/sizing code never starts a network refresh."""
    econcal._state.update(events=[], fetched=time.time(), error=None, refreshing=False, lastTry=time.time())
    yield
