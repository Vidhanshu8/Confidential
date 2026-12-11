"""SQLite storage (stdlib only). One file at backend/data/signals.db by default."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

DB_PATH = Path(os.environ.get("TSA_DB", Path(__file__).resolve().parent.parent / "data" / "signals.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS instruments (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  key         TEXT UNIQUE NOT NULL,
  label       TEXT NOT NULL,
  host        TEXT NOT NULL,
  url         TEXT,
  candle_sec  INTEGER NOT NULL,
  last_price  REAL,
  last_action TEXT,
  last_score  INTEGER,
  created_at  INTEGER NOT NULL,
  updated_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS candles (
  instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE,
  t INTEGER NOT NULL, o REAL NOT NULL, h REAL NOT NULL, l REAL NOT NULL, c REAL NOT NULL,
  PRIMARY KEY (instrument_id, t)
);
CREATE TABLE IF NOT EXISTS signals (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE,
  t             INTEGER NOT NULL,
  action        TEXT NOT NULL,
  score         INTEGER NOT NULL,
  price         REAL NOT NULL,
  stop          REAL,
  target        REAL,
  reasons       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS signals_by_instrument ON signals(instrument_id, t DESC);
CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS orderbook (
  instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE,
  t INTEGER NOT NULL, bids TEXT NOT NULL, asks TEXT NOT NULL,
  PRIMARY KEY (instrument_id, t)
);
CREATE TABLE IF NOT EXISTS plans (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE,
  t             INTEGER NOT NULL,
  direction     TEXT NOT NULL,
  verdict       TEXT NOT NULL,
  score         INTEGER NOT NULL,
  entry REAL NOT NULL, stop REAL NOT NULL, target REAL NOT NULL, rr REAL,
  checks        TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'open',
  closed_t INTEGER, exit REAL, r REAL
);
CREATE TABLE IF NOT EXISTS trades (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  instrument_id  INTEGER REFERENCES instruments(id) ON DELETE SET NULL,
  label          TEXT NOT NULL,
  direction      TEXT NOT NULL,
  opened_t       INTEGER NOT NULL,
  entry REAL NOT NULL, stop REAL NOT NULL, target REAL, qty REAL NOT NULL, multiplier REAL NOT NULL DEFAULT 1,
  risk_amount    REAL,
  plan_score     INTEGER, plan_verdict TEXT,
  emotion_before TEXT, confidence INTEGER, followed_plan INTEGER, setup TEXT, notes TEXT,
  status         TEXT NOT NULL DEFAULT 'open',
  closed_t INTEGER, exit REAL, pnl REAL, r REAL, fees REAL,
  emotion_after TEXT, mistakes TEXT, lessons TEXT
);
CREATE TABLE IF NOT EXISTS stocks (
  symbol      TEXT PRIMARY KEY,
  name        TEXT NOT NULL,
  currency    TEXT,
  sector      TEXT,
  is_financial INTEGER NOT NULL DEFAULT 0,
  price       REAL NOT NULL,
  years       TEXT NOT NULL,
  history     TEXT,
  source      TEXT NOT NULL,
  verdict     TEXT,
  quality     INTEGER,
  valuation   TEXT,
  upside      REAL,
  updated_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS plans_by_instrument ON plans(instrument_id, t DESC);
CREATE TABLE IF NOT EXISTS cal_events (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  t         INTEGER NOT NULL,
  currency  TEXT NOT NULL,
  title     TEXT NOT NULL,
  impact    TEXT NOT NULL,
  forecast  TEXT, previous TEXT, actual TEXT,
  source    TEXT NOT NULL DEFAULT 'ff',
  UNIQUE (t, currency, title)
);
CREATE INDEX IF NOT EXISTS cal_events_by_t ON cal_events(t);
CREATE TABLE IF NOT EXISTS holdings (
  symbol    TEXT PRIMARY KEY,
  qty       REAL NOT NULL,
  avg_price REAL NOT NULL,
  currency  TEXT,
  sector    TEXT,
  target_pct REAL,
  added_t   INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS fwd_trades (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE,
  variant       TEXT NOT NULL,
  buffer        REAL NOT NULL,
  exits         TEXT NOT NULL,
  plan_t        INTEGER NOT NULL,
  issued_at     INTEGER NOT NULL,
  direction     TEXT NOT NULL,
  verdict       TEXT NOT NULL,
  score         INTEGER NOT NULL,
  ref_price     REAL NOT NULL,
  entry REAL, entry_t INTEGER,
  stop REAL NOT NULL, tp1 REAL, tp2 REAL, target REAL NOT NULL,
  fee_pct       REAL NOT NULL DEFAULT 0,
  status        TEXT NOT NULL DEFAULT 'pending',
  closed_t INTEGER, exit REAL, r_gross REAL, cost_r REAL, r_net REAL,
  UNIQUE (instrument_id, variant, plan_t)
);
CREATE INDEX IF NOT EXISTS fwd_by_status ON fwd_trades(instrument_id, status);
CREATE TABLE IF NOT EXISTS paper_trades (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  instrument_id INTEGER REFERENCES instruments(id) ON DELETE SET NULL,
  label         TEXT NOT NULL,
  direction     TEXT NOT NULL,
  opened_t      INTEGER NOT NULL,
  entry REAL NOT NULL, stop REAL NOT NULL, target REAL, qty REAL NOT NULL, multiplier REAL NOT NULL DEFAULT 1,
  lots REAL, lot_units REAL, risk_amount REAL, fee_pct REAL NOT NULL DEFAULT 0,
  plan_verdict TEXT, plan_direction TEXT, plan_score INTEGER, plan_t INTEGER, checks TEXT, patterns TEXT,
  with_plan INTEGER, notes TEXT,
  status TEXT NOT NULL DEFAULT 'open',
  closed_t INTEGER, exit REAL, exit_reason TEXT, pnl REAL, r REAL, fees REAL,
  mfe_r REAL, mae_r REAL
);
CREATE INDEX IF NOT EXISTS paper_by_status ON paper_trades(instrument_id, status);
CREATE TABLE IF NOT EXISTS opt_fwd (
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, expiry TEXT NOT NULL, expiry_ms INTEGER NOT NULL,
  side TEXT NOT NULL, tag TEXT NOT NULL, label TEXT NOT NULL, direction TEXT, legs TEXT NOT NULL, opened_t INTEGER NOT NULL,
  entry REAL NOT NULL, risk REAL NOT NULL, stop_idx REAL, tp1_idx REAL, tp2_idx REAL, be_idx REAL, lot INTEGER NOT NULL,
  picked INTEGER NOT NULL DEFAULT 0, score INTEGER, spot REAL, checks TEXT,
  status TEXT NOT NULL DEFAULT 'open', closed_t INTEGER, exit REAL, exit_idx REAL, exit_reason TEXT, half_t INTEGER,
  half_exit REAL, pnl_unit REAL, pnl_lot REAL, r REAL, price_source TEXT
);
CREATE INDEX IF NOT EXISTS opt_fwd_by_status ON opt_fwd(symbol, status);
CREATE TABLE IF NOT EXISTS oi_snaps (
  symbol TEXT NOT NULL, expiry TEXT NOT NULL, t INTEGER NOT NULL, spot REAL NOT NULL, src TEXT, rows TEXT NOT NULL,
  PRIMARY KEY (symbol, expiry, t)
);
"""

MIGRATIONS = [
    ("candles", "v", "ALTER TABLE candles ADD COLUMN v REAL"),
    ("instruments", "spec", "ALTER TABLE instruments ADD COLUMN spec TEXT"),
    ("instruments", "plan_verdict", "ALTER TABLE instruments ADD COLUMN plan_verdict TEXT"),
    ("instruments", "plan_direction", "ALTER TABLE instruments ADD COLUMN plan_direction TEXT"),
    ("instruments", "plan_score", "ALTER TABLE instruments ADD COLUMN plan_score INTEGER"),
    ("stocks", "note", "ALTER TABLE stocks ADD COLUMN note TEXT"),
    ("stocks", "extra", "ALTER TABLE stocks ADD COLUMN extra TEXT"),
    ("plans", "tp1", "ALTER TABLE plans ADD COLUMN tp1 REAL"),
    ("plans", "exit_rules", "ALTER TABLE plans ADD COLUMN exit_rules TEXT"),
    ("plans", "tp2", "ALTER TABLE plans ADD COLUMN tp2 REAL"),
    ("plans", "exits", "ALTER TABLE plans ADD COLUMN exits TEXT"),
    ("fwd_trades", "checks", "ALTER TABLE fwd_trades ADD COLUMN checks TEXT"),
    ("fwd_trades", "exit_rules", "ALTER TABLE fwd_trades ADD COLUMN exit_rules TEXT"),
    ("fwd_trades", "exit_reason", "ALTER TABLE fwd_trades ADD COLUMN exit_reason TEXT"),
    ("fwd_trades", "hunted", "ALTER TABLE fwd_trades ADD COLUMN hunted INTEGER"),
    ("opt_fwd", "style", "ALTER TABLE opt_fwd ADD COLUMN style TEXT"),
    ("opt_fwd", "struct_idx", "ALTER TABLE opt_fwd ADD COLUMN struct_idx REAL"),
    ("opt_fwd", "hunted", "ALTER TABLE opt_fwd ADD COLUMN hunted INTEGER"),
    # the terminal as an account: options, margin, the signal it was taken on, rules broken, balance after
    ("paper_trades", "opt", "ALTER TABLE paper_trades ADD COLUMN opt TEXT"),
    ("paper_trades", "setup", "ALTER TABLE paper_trades ADD COLUMN setup TEXT"),
    ("paper_trades", "plan_entry", "ALTER TABLE paper_trades ADD COLUMN plan_entry REAL"),
    ("paper_trades", "plan_stop", "ALTER TABLE paper_trades ADD COLUMN plan_stop REAL"),
    ("paper_trades", "margin", "ALTER TABLE paper_trades ADD COLUMN margin REAL"),
    ("paper_trades", "rule_breaks", "ALTER TABLE paper_trades ADD COLUMN rule_breaks TEXT"),
    ("paper_trades", "balance_after", "ALTER TABLE paper_trades ADD COLUMN balance_after REAL"),
    ("paper_trades", "shadow_r", "ALTER TABLE paper_trades ADD COLUMN shadow_r REAL"),
    ("paper_trades", "last_px", "ALTER TABLE paper_trades ADD COLUMN last_px REAL"),
    ("paper_trades", "ccy", "ALTER TABLE paper_trades ADD COLUMN ccy TEXT"),
    # the filter model's win probability, stored when the shadow trade opens (scored only on unseen trades)
    ("fwd_trades", "ml_p", "ALTER TABLE fwd_trades ADD COLUMN ml_p REAL"),
    ("opt_fwd", "ml_p", "ALTER TABLE opt_fwd ADD COLUMN ml_p REAL"),
]

_lock = threading.Lock()        # serialises writers (SQLite allows one writer at a time)
_init_lock = threading.Lock()
_initialised = False
_local = threading.local()      # one connection per thread: a shared connection is not safe for concurrent reads


def _init_schema(c: sqlite3.Connection) -> None:
    c.execute("PRAGMA journal_mode = WAL")
    c.executescript(SCHEMA)
    for table, col, sql in MIGRATIONS:
        cols = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            c.execute(sql)
    c.commit()


def conn() -> sqlite3.Connection:
    global _initialised
    c = getattr(_local, "conn", None)
    if c is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        with _init_lock:
            if not _initialised:
                _init_schema(c)
                _initialised = True
        _local.conn = c
    return c


def now_ms() -> int:
    return int(time.time() * 1000)


def upsert_instrument(key: str, label: str, host: str, url: Optional[str], candle_sec: int) -> int:
    with _lock, conn() as c:
        row = c.execute("SELECT id FROM instruments WHERE key = ?", (key,)).fetchone()
        if row:
            c.execute(
                "UPDATE instruments SET label = ?, url = COALESCE(?, url), updated_at = ? WHERE id = ?",
                (label, url, now_ms(), row["id"]),
            )
            return row["id"]
        cur = c.execute(
            "INSERT INTO instruments (key, label, host, url, candle_sec, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (key, label, host, url, candle_sec, now_ms(), now_ms()),
        )
        return int(cur.lastrowid)


def add_candles(instrument_id: int, candles: list[dict]) -> None:
    with _lock, conn() as c:
        c.executemany(
            "INSERT OR REPLACE INTO candles (instrument_id, t, o, h, l, c, v) VALUES (?,?,?,?,?,?,?)",
            [(instrument_id, int(k["t"]), k["o"], k["h"], k["l"], k["c"], k.get("v")) for k in candles],
        )


def clear_candles(instrument_id: int) -> None:
    with _lock, conn() as c:
        c.execute("DELETE FROM candles WHERE instrument_id = ?", (instrument_id,))


def get_candles(instrument_id: int, limit: int = 2000) -> list[dict]:
    rows = conn().execute(
        "SELECT t, o, h, l, c, v FROM (SELECT * FROM candles WHERE instrument_id = ? ORDER BY t DESC LIMIT ?) ORDER BY t",
        (instrument_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def update_latest(instrument_id: int, price: Optional[float], action: str, score: int) -> None:
    with _lock, conn() as c:
        c.execute(
            "UPDATE instruments SET last_price = ?, last_action = ?, last_score = ?, updated_at = ? WHERE id = ?",
            (price, action, score, now_ms(), instrument_id),
        )


def add_signal(instrument_id: int, t: int, a: dict) -> None:
    with _lock, conn() as c:
        c.execute(
            "INSERT INTO signals (instrument_id, t, action, score, price, stop, target, reasons) VALUES (?,?,?,?,?,?,?,?)",
            (instrument_id, t, a["action"], a["score"], a["price"], a["stop"], a["target"], json.dumps(a["reasons"])),
        )


def last_signal_action(instrument_id: int) -> Optional[str]:
    row = conn().execute(
        "SELECT action FROM signals WHERE instrument_id = ? ORDER BY t DESC, id DESC LIMIT 1", (instrument_id,)
    ).fetchone()
    return row["action"] if row else None


def get_signals(instrument_id: int, limit: int = 100) -> list[dict]:
    rows = conn().execute(
        "SELECT * FROM signals WHERE instrument_id = ? ORDER BY t DESC, id DESC LIMIT ?", (instrument_id, limit)
    ).fetchall()
    return [{**dict(r), "reasons": json.loads(r["reasons"])} for r in rows]


def list_instruments() -> list[dict]:
    rows = conn().execute(
        """SELECT i.*, (SELECT COUNT(*) FROM candles c WHERE c.instrument_id = i.id) AS candle_count
           FROM instruments i ORDER BY i.updated_at DESC"""
    ).fetchall()
    return [dict(r) for r in rows]


def get_instrument(instrument_id: int) -> Optional[dict]:
    row = conn().execute("SELECT * FROM instruments WHERE id = ?", (instrument_id,)).fetchone()
    return dict(row) if row else None


def delete_instrument(instrument_id: int) -> bool:
    with _lock, conn() as c:
        return c.execute("DELETE FROM instruments WHERE id = ?", (instrument_id,)).rowcount > 0


def get_settings() -> dict[str, Any]:
    row = conn().execute("SELECT data FROM settings WHERE id = 1").fetchone()
    return json.loads(row["data"]) if row else {}


def save_settings(data: dict[str, Any]) -> None:
    with _lock, conn() as c:
        c.execute("INSERT OR REPLACE INTO settings (id, data) VALUES (1, ?)", (json.dumps(data),))


# ---------- key/value (account profile) ----------
def kv_get(key: str) -> Optional[dict]:
    row = conn().execute("SELECT data FROM kv WHERE key = ?", (key,)).fetchone()
    return json.loads(row["data"]) if row else None


def kv_set(key: str, data: dict) -> None:
    with _lock, conn() as c:
        c.execute("INSERT OR REPLACE INTO kv (key, data) VALUES (?, ?)", (key, json.dumps(data)))


# ---------- instrument spec ----------
def set_spec(instrument_id: int, spec: dict) -> None:
    with _lock, conn() as c:
        c.execute("UPDATE instruments SET spec = ? WHERE id = ?", (json.dumps(spec), instrument_id))


def get_spec(inst: dict) -> dict:
    return json.loads(inst["spec"]) if inst.get("spec") else {}


# ---------- order book ----------
def add_orderbook(instrument_id: int, t: int, bids: list, asks: list, keep: int = 200) -> None:
    with _lock, conn() as c:
        c.execute("INSERT OR REPLACE INTO orderbook (instrument_id, t, bids, asks) VALUES (?,?,?,?)",
                  (instrument_id, t, json.dumps(bids), json.dumps(asks)))
        c.execute("""DELETE FROM orderbook WHERE instrument_id = ? AND t NOT IN
                     (SELECT t FROM orderbook WHERE instrument_id = ? ORDER BY t DESC LIMIT ?)""",
                  (instrument_id, instrument_id, keep))


def get_orderbooks(instrument_id: int, limit: int = 20) -> list[dict]:
    rows = conn().execute("SELECT t, bids, asks FROM orderbook WHERE instrument_id = ? ORDER BY t DESC LIMIT ?",
                          (instrument_id, limit)).fetchall()
    return [{"t": r["t"], "bids": json.loads(r["bids"]), "asks": json.loads(r["asks"])} for r in rows]


def instrument_by_key(key: str) -> Optional[dict]:
    row = conn().execute("SELECT * FROM instruments WHERE key = ?", (key,)).fetchone()
    return dict(row) if row else None


# ---------- plan journal ----------
def open_plan(instrument_id: int) -> Optional[dict]:
    row = conn().execute("SELECT * FROM plans WHERE instrument_id = ? AND status = 'open' ORDER BY t DESC LIMIT 1",
                         (instrument_id,)).fetchone()
    return dict(row) if row else None


def add_plan(instrument_id: int, p: dict) -> None:
    with _lock, conn() as c:
        c.execute("""INSERT INTO plans (instrument_id, t, direction, verdict, score, entry, stop, target, rr, checks,
                                        tp1, exit_rules, tp2, exits)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (instrument_id, p["t"], p["direction"], p["verdict"], p["score"], p["entry"], p["stop"],
                   p["target"], p["rr"], json.dumps(p["checks"]), p.get("tp1"),
                   json.dumps(p["exitRules"]) if p.get("exitRules") else None, p.get("tp2"), p.get("exits")))


def close_plan(plan_id: int, res: dict) -> None:
    with _lock, conn() as c:
        c.execute("UPDATE plans SET status = ?, closed_t = ?, exit = ?, r = ? WHERE id = ?",
                  (res["status"], res["closedT"], res["exit"], res["r"], plan_id))


def get_plans(instrument_id: Optional[int] = None, limit: int = 500) -> list[dict]:
    q = """SELECT p.*, i.label FROM plans p JOIN instruments i ON i.id = p.instrument_id"""
    args: tuple = ()
    if instrument_id is not None:
        q += " WHERE p.instrument_id = ?"
        args = (instrument_id,)
    q += " ORDER BY p.t DESC LIMIT ?"
    rows = conn().execute(q, args + (limit,)).fetchall()
    return [{**dict(r), "checks": json.loads(r["checks"])} for r in rows]


# ---------- trader journal ----------
TRADE_COLS = ["instrument_id", "label", "direction", "opened_t", "entry", "stop", "target", "qty", "multiplier",
              "risk_amount", "plan_score", "plan_verdict", "emotion_before", "confidence", "followed_plan", "setup", "notes"]


def _trade_row(r) -> dict:
    d = dict(r)
    d["mistakes"] = json.loads(d["mistakes"]) if d.get("mistakes") else []
    return d


def add_trade(t: dict) -> int:
    with _lock, conn() as c:
        cur = c.execute(f"INSERT INTO trades ({', '.join(TRADE_COLS)}) VALUES ({', '.join('?' * len(TRADE_COLS))})",
                        [t.get(k) for k in TRADE_COLS])
        return int(cur.lastrowid)


def close_trade(trade_id: int, upd: dict) -> None:
    with _lock, conn() as c:
        c.execute("""UPDATE trades SET status='closed', closed_t=?, exit=?, pnl=?, r=?, fees=?, emotion_after=?,
                     mistakes=?, lessons=?, followed_plan=COALESCE(?, followed_plan) WHERE id=?""",
                  (upd["closed_t"], upd["exit"], upd["pnl"], upd["r"], upd["fees"], upd.get("emotion_after"),
                   json.dumps(upd.get("mistakes") or []), upd.get("lessons"), upd.get("followed_plan"), trade_id))


def get_trade(trade_id: int) -> Optional[dict]:
    r = conn().execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
    return _trade_row(r) if r else None


def get_trades(limit: int = 1000) -> list[dict]:
    return [_trade_row(r) for r in conn().execute("SELECT * FROM trades ORDER BY opened_t DESC LIMIT ?", (limit,))]


def delete_trade(trade_id: int) -> bool:
    with _lock, conn() as c:
        return c.execute("DELETE FROM trades WHERE id = ?", (trade_id,)).rowcount > 0


def update_plan_summary(instrument_id: int, p: dict) -> None:
    with _lock, conn() as c:
        c.execute("UPDATE instruments SET plan_verdict = ?, plan_direction = ?, plan_score = ? WHERE id = ?",
                  (p["verdict"], p["direction"], p["score"], instrument_id))


# ---------- investing ----------
def save_stock(sym: str, d: dict) -> None:
    with _lock, conn() as c:
        c.execute("""INSERT OR REPLACE INTO stocks (symbol, name, currency, sector, is_financial, price, years, history,
                     source, verdict, quality, valuation, upside, updated_at, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (sym, d["name"], d.get("currency"), d.get("sector"), int(bool(d.get("isFinancial"))), d["price"],
                   json.dumps(d["years"]), json.dumps(d.get("history")) if d.get("history") else None, d["source"],
                   d.get("verdict"), d.get("quality"), d.get("valuation"), d.get("upside"), now_ms(), d.get("note")))


def get_stock(sym: str) -> Optional[dict]:
    r = conn().execute("SELECT * FROM stocks WHERE symbol = ?", (sym,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["years"] = json.loads(d["years"])
    d["history"] = json.loads(d["history"]) if d["history"] else None
    return d


def list_stocks() -> list[dict]:
    rows = conn().execute("""SELECT symbol, name, currency, sector, price, source, verdict, quality, valuation, upside,
                             updated_at FROM stocks ORDER BY updated_at DESC""").fetchall()
    return [dict(r) for r in rows]


def get_stock_extra(sym: str) -> dict:
    r = conn().execute("SELECT extra FROM stocks WHERE symbol = ?", (sym,)).fetchone()
    return json.loads(r["extra"]) if r and r["extra"] else {}


def set_stock_extra(sym: str, extra: dict) -> None:
    with _lock, conn() as c:
        c.execute("UPDATE stocks SET extra = ? WHERE symbol = ?", (json.dumps(extra), sym))


# ---------- economic calendar history ----------
def save_events(events: list[dict], source: str = "ff") -> None:
    """Upsert: forecast/actual can change after the first fetch."""
    with _lock, conn() as c:
        c.executemany("""INSERT INTO cal_events (t, currency, title, impact, forecast, previous, actual, source)
                         VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(t, currency, title) DO UPDATE SET impact=excluded.impact,
                         forecast=excluded.forecast, previous=excluded.previous,
                         actual=COALESCE(excluded.actual, cal_events.actual)""",
                      [(e["t"], e["currency"], e["title"], e["impact"], e.get("forecast"), e.get("previous"),
                        e.get("actual"), source) for e in events])


def get_events(t_from: int = 0, t_to: int = 2 ** 62, source: Optional[str] = None) -> list[dict]:
    q, args = "SELECT * FROM cal_events WHERE t BETWEEN ? AND ?", [t_from, t_to]
    if source:
        q += " AND source = ?"
        args.append(source)
    return [dict(r) for r in conn().execute(q + " ORDER BY t", args)]


def delete_event(event_id: int) -> bool:
    with _lock, conn() as c:
        return c.execute("DELETE FROM cal_events WHERE id = ? AND source = 'manual'", (event_id,)).rowcount > 0


# ---------- portfolio ----------
def get_holdings() -> list[dict]:
    return [dict(r) for r in conn().execute("SELECT * FROM holdings ORDER BY symbol")]


def upsert_holding(sym: str, h: dict) -> None:
    with _lock, conn() as c:
        c.execute("""INSERT INTO holdings (symbol, qty, avg_price, currency, sector, target_pct, added_t) VALUES (?,?,?,?,?,?,?)
                     ON CONFLICT(symbol) DO UPDATE SET qty=excluded.qty, avg_price=excluded.avg_price,
                     currency=COALESCE(excluded.currency, holdings.currency), sector=COALESCE(excluded.sector, holdings.sector),
                     target_pct=excluded.target_pct""",
                  (sym, h["qty"], h["avgPrice"], h.get("currency"), h.get("sector"), h.get("targetPct"), now_ms()))


def delete_holding(sym: str) -> bool:
    with _lock, conn() as c:
        return c.execute("DELETE FROM holdings WHERE symbol = ?", (sym,)).rowcount > 0


def delete_stock(sym: str) -> bool:
    with _lock, conn() as c:
        return c.execute("DELETE FROM stocks WHERE symbol = ?", (sym,)).rowcount > 0


# ---------- live forward test (shadow trades, never sent anywhere) ----------
def fwd_add(tr: dict) -> bool:
    with _lock, conn() as c:
        cur = c.execute("""INSERT OR IGNORE INTO fwd_trades (instrument_id, variant, buffer, exits, plan_t, issued_at,
                           direction, verdict, score, ref_price, stop, tp1, tp2, target, fee_pct, checks, exit_rules)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (tr["instrument_id"], tr["variant"], tr["buffer"], tr["exits"], tr["plan_t"], tr["issued_at"],
                         tr["direction"], tr["verdict"], tr["score"], tr["ref_price"], tr["stop"], tr.get("tp1"),
                         tr.get("tp2"), tr["target"], tr.get("fee_pct") or 0.0,
                         json.dumps(tr["checks"]) if tr.get("checks") is not None else None,
                         json.dumps(tr["exit_rules"]) if tr.get("exit_rules") else None))
        return cur.rowcount > 0


def fwd_active(instrument_id: int) -> list[dict]:
    return [dict(r) for r in conn().execute(
        "SELECT * FROM fwd_trades WHERE instrument_id = ? AND status IN ('pending', 'open') ORDER BY id", (instrument_id,))]


def fwd_hunt_watch(instrument_id: int, since_ms: int) -> list[dict]:
    """Recent losing shadow trades not yet checked for a stop hunt (did price reach TP1 after stopping them out?)."""
    return [dict(r) for r in conn().execute(
        "SELECT * FROM fwd_trades WHERE instrument_id = ? AND status = 'loss' AND hunted IS NULL AND exit_rules IS NOT NULL"
        " AND closed_t >= ? ORDER BY id", (instrument_id, since_ms))]


def fwd_update(tr_id: int, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    with _lock, conn() as c:
        c.execute(f"UPDATE fwd_trades SET {cols} WHERE id = ?", (*fields.values(), tr_id))


def fwd_trades(instrument_id: Optional[int] = None) -> list[dict]:
    q = "SELECT f.*, i.label FROM fwd_trades f JOIN instruments i ON i.id = f.instrument_id"
    args: tuple = ()
    if instrument_id is not None:
        q += " WHERE f.instrument_id = ?"
        args = (instrument_id,)
    return [dict(r) for r in conn().execute(q + " ORDER BY f.plan_t", args)]


def fwd_clear(instrument_id: Optional[int] = None) -> int:
    with _lock, conn() as c:
        if instrument_id is None:
            return c.execute("DELETE FROM fwd_trades").rowcount
        return c.execute("DELETE FROM fwd_trades WHERE instrument_id = ?", (instrument_id,)).rowcount


def delete_candles(instrument_id: int, ts: list[int]) -> int:
    with _lock, conn() as c:
        return c.executemany("DELETE FROM candles WHERE instrument_id = ? AND t = ?",
                             [(instrument_id, int(t)) for t in ts]).rowcount


# ---------------------------------------------------------------- paper trades (extension terminal)
PAPER_COLS = ("instrument_id", "label", "direction", "opened_t", "entry", "stop", "target", "qty", "multiplier", "lots",
              "lot_units", "risk_amount", "fee_pct", "plan_verdict", "plan_direction", "plan_score", "plan_t", "checks",
              "patterns", "with_plan", "notes", "opt", "setup", "plan_entry", "plan_stop", "margin", "rule_breaks", "ccy")
PAPER_JSON = ("checks", "patterns", "opt", "rule_breaks")


def _paper_row(r) -> dict:
    d = dict(r)
    for k in PAPER_JSON:
        d[k] = json.loads(d[k]) if d.get(k) else None
    return d


def paper_add(t: dict) -> int:
    vals = [json.dumps(t.get(k)) if k in PAPER_JSON and t.get(k) is not None else t.get(k) for k in PAPER_COLS]
    with _lock, conn() as c:
        cur = c.execute(f"INSERT INTO paper_trades ({', '.join(PAPER_COLS)}) VALUES ({', '.join('?' * len(PAPER_COLS))})", vals)
        return int(cur.lastrowid)


def paper_get(tid: int) -> Optional[dict]:
    r = conn().execute("SELECT * FROM paper_trades WHERE id = ?", (tid,)).fetchone()
    return _paper_row(r) if r else None


def paper_list(instrument_id: Optional[int] = None, status: Optional[str] = None, limit: int = 500) -> list[dict]:
    q, args = "SELECT * FROM paper_trades WHERE 1=1", []
    if instrument_id is not None:
        q += " AND instrument_id = ?"
        args.append(instrument_id)
    if status:
        q += " AND status = ?"
        args.append(status)
    return [_paper_row(r) for r in conn().execute(q + " ORDER BY opened_t DESC LIMIT ?", (*args, limit))]


def paper_update(tid: int, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    with _lock, conn() as c:
        c.execute(f"UPDATE paper_trades SET {cols} WHERE id = ?", (*fields.values(), tid))


def paper_delete(tid: int) -> bool:
    with _lock, conn() as c:
        return c.execute("DELETE FROM paper_trades WHERE id = ?", (tid,)).rowcount > 0


# ---------- option-chain snapshots (intraday OI flow) ----------
def oi_snap_add(symbol: str, expiry: str, t: int, spot: float, src: str, rows: list[dict]) -> bool:
    if not rows or not spot:
        return False
    with _lock, conn() as c:
        c.execute("INSERT OR REPLACE INTO oi_snaps (symbol, expiry, t, spot, src, rows) VALUES (?,?,?,?,?,?)",
                  (symbol.upper(), expiry, t, spot, src, json.dumps(rows, separators=(",", ":"))))
    return True


def oi_snaps(symbol: str, expiry: str, since_ms: int = 0) -> list[dict]:
    rs = conn().execute("SELECT t, spot, src, rows FROM oi_snaps WHERE symbol = ? AND expiry = ? AND t >= ? ORDER BY t",
                        (symbol.upper(), expiry, since_ms)).fetchall()
    return [{"t": r["t"], "spot": r["spot"], "src": r["src"], "rows": json.loads(r["rows"])} for r in rs]


def oi_snap_prune(before_ms: int) -> int:
    with _lock, conn() as c:
        return c.execute("DELETE FROM oi_snaps WHERE t < ?", (before_ms,)).rowcount


# ---------- index-options forward test (shadow trades on real premiums) ----------
OPTFWD_COLS = ["symbol", "expiry", "expiry_ms", "side", "tag", "label", "direction", "legs", "opened_t", "entry", "risk",
               "stop_idx", "tp1_idx", "tp2_idx", "be_idx", "lot", "picked", "score", "spot", "checks", "style",
               "struct_idx"]


def _optfwd_row(r) -> dict:
    d = dict(r)
    d["legs"] = json.loads(d["legs"]) if d.get("legs") else []
    d["checks"] = json.loads(d["checks"]) if d.get("checks") else []
    return d


def optfwd_add(t: dict) -> int:
    vals = [json.dumps(t[c]) if c in ("legs", "checks") else t.get(c) for c in OPTFWD_COLS]
    with _lock, conn() as c:
        cur = c.execute(f"INSERT INTO opt_fwd ({', '.join(OPTFWD_COLS)}) VALUES ({', '.join('?' * len(OPTFWD_COLS))})", vals)
        return int(cur.lastrowid)


def optfwd_list(symbol: Optional[str] = None, status: Optional[str] = None, limit: int = 1000) -> list[dict]:
    q, args = "SELECT * FROM opt_fwd WHERE 1=1", []
    if symbol:
        q += " AND symbol = ?"
        args.append(symbol.upper())
    if status:
        q += " AND status = ?"
        args.append(status)
    q += " ORDER BY opened_t DESC, id DESC LIMIT ?"
    args.append(limit)
    return [_optfwd_row(r) for r in conn().execute(q, args).fetchall()]


def optfwd_close(tid: int, **fields) -> None:
    keys = [k for k in fields if k in ("status", "closed_t", "exit", "exit_idx", "exit_reason", "half_t", "half_exit",
                                       "pnl_unit", "pnl_lot", "r", "price_source", "hunted", "ml_p")]
    with _lock, conn() as c:
        c.execute(f"UPDATE opt_fwd SET {', '.join(k + ' = ?' for k in keys)} WHERE id = ?", [fields[k] for k in keys] + [tid])


def optfwd_hunt_watch(symbol: Optional[str] = None) -> list[dict]:
    """Bought options closed at their stop and not yet checked for a stop hunt."""
    q, args = "SELECT * FROM opt_fwd WHERE status = 'closed' AND side = 'buy' AND exit_reason = 'stop' AND hunted IS NULL", []
    if symbol:
        q += " AND symbol = ?"
        args.append(symbol.upper())
    return [_optfwd_row(r) for r in conn().execute(q, args).fetchall()]


def optfwd_clear() -> int:
    with _lock, conn() as c:
        return c.execute("DELETE FROM opt_fwd").rowcount


# ---------- the terminal vs the signal: the shadow trade of the same setup ----------
def shadow_spot(instrument_id: int, plan_t: int, variant: str) -> Optional[float]:
    """Net R of the forward test's shadow trade on the same plan (the active stop / exit variant), once closed."""
    r = conn().execute("SELECT r_net FROM fwd_trades WHERE instrument_id = ? AND plan_t = ? AND variant = ? "
                       "AND status IN ('win', 'loss', 'expired')", (instrument_id, plan_t, variant)).fetchone()
    return r["r_net"] if r and r["r_net"] is not None else None


def shadow_opt(symbol: str, label: str, t: int, window_ms: int = 15 * 60_000) -> Optional[float]:
    """R of the options forward test's shadow buy of the same strike opened closest to t (within window_ms)."""
    r = conn().execute("SELECT r FROM opt_fwd WHERE symbol = ? AND label = ? AND side = 'buy' AND status = 'closed' "
                       "AND opened_t BETWEEN ? AND ? ORDER BY ABS(opened_t - ?) LIMIT 1",
                       (symbol.upper(), label, t - window_ms, t + window_ms, t)).fetchone()
    return r["r"] if r and r["r"] is not None else None
