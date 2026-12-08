"""Configuration from environment variables, optionally loaded from backend/.env.

Real environment variables win over .env values. Never commit .env (it is git-ignored);
.env.example documents every key.
"""
from __future__ import annotations

import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BACKEND_DIR / ".env"

try:
    from dotenv import load_dotenv

    load_dotenv(ENV_FILE, override=False)
except ImportError:  # python-dotenv missing: fall back to real environment variables only
    pass


def env(name: str, default: str = "") -> str:
    v = os.environ.get(name)
    return v.strip() if v and v.strip() else default


def cache_dir() -> Path:
    db = os.environ.get("TSA_DB")
    base = Path(db).parent if db else BACKEND_DIR / "data"
    p = base / "cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


USER_AGENT = "TradeSignalAssistant/2.0 (personal research tool)"
