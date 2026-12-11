"""Phone alerts through a Telegram bot: every new setup the app confirms (crypto, forex, metals, stocks and the India
index-options read), with the levels, the size for your account, the reasons and the evidence behind it, and when a
setup ends (target, stop, exit, invalidated). Advice only: nothing is ever traded.

Setup: create a bot with @BotFather, put its token in backend/.env as TELEGRAM_BOT_TOKEN, send the bot any message,
then press "Link Telegram" (Account & Risk) once: the chat id is read from the bot's updates and stored. Optionally
set TELEGRAM_CHAT_ID in .env instead.

Each alert is sent once (a key per setup), from a background thread, so the analysis never waits on Telegram.
"""
from __future__ import annotations

import html
import queue
import threading
import time
from typing import Optional

from . import db
from .config import env

API = "https://api.telegram.org/bot{token}/{method}"
SENT_KEEP_MS = 3 * 86_400_000
MAX_LEN = 4000
_q: "queue.Queue[tuple[str, str]]" = queue.Queue(maxsize=200)
_thread: Optional[threading.Thread] = None
_sent_lock = threading.Lock()
_status: dict = {"sent": 0, "failed": 0, "lastError": None, "lastSent": None}


def token() -> str:
    return env("TELEGRAM_BOT_TOKEN")


def chat_id() -> Optional[str]:
    return env("TELEGRAM_CHAT_ID") or (db.kv_get("tg:chat") or {}).get("id")


def configured() -> bool:
    return bool(token() and chat_id())


def _call(method: str, payload: dict, timeout: float = 20) -> dict:
    import httpx
    r = httpx.post(API.format(token=token(), method=method), json=payload, timeout=timeout)
    j = r.json()
    if not j.get("ok"):
        err = RuntimeError(j.get("description") or f"HTTP {r.status_code}")
        err.retry_after = (j.get("parameters") or {}).get("retry_after")   # type: ignore[attr-defined]
        raise err
    return j


def send_now(text: str) -> None:
    """Send immediately (raises on failure). Long messages are split."""
    cid = chat_id()
    if not token() or not cid:
        raise RuntimeError("Telegram is not set up: TELEGRAM_BOT_TOKEN in backend/.env, then Link Telegram.")
    for part in _split(text):
        _call("sendMessage", {"chat_id": cid, "text": part, "parse_mode": "HTML", "disable_web_page_preview": True})


def _split(text: str) -> list[str]:
    out, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > MAX_LEN and cur:
            out.append(cur)
            cur = ""
        cur += line[:MAX_LEN] + "\n"
    return [x.rstrip("\n") for x in out + ([cur] if cur.strip() else [])]


def _worker() -> None:
    while True:
        key, text = _q.get()
        for attempt in range(4):
            try:
                send_now(text)
                _status.update(sent=_status["sent"] + 1, lastSent=int(time.time() * 1000), lastError=None)
                break
            except Exception as e:
                _status["lastError"] = str(e)[:300]
                wait = getattr(e, "retry_after", None) or 2 ** attempt * 5
                if attempt == 3:
                    _status["failed"] += 1
                    _forget(key)          # let a later read try again
                else:
                    time.sleep(min(60, wait))


def _start() -> None:
    global _thread
    if not (_thread and _thread.is_alive()):
        _thread = threading.Thread(target=_worker, name="telegram", daemon=True)
        _thread.start()


def _forget(key: str) -> None:
    with _sent_lock:
        sent = db.kv_get("tg:sent") or {}
        sent.pop(key, None)
        db.kv_set("tg:sent", sent)


def once(key: str, text: str) -> bool:
    """Queue text unless this key was already sent. False when not configured or already sent."""
    if not configured():
        return False
    now = int(time.time() * 1000)
    with _sent_lock:
        sent = {k: t for k, t in (db.kv_get("tg:sent") or {}).items() if now - t < SENT_KEEP_MS}
        if key in sent:
            return False
        sent[key] = now
        db.kv_set("tg:sent", sent)
    _start()
    try:
        _q.put_nowait((key, text))
    except queue.Full:
        _forget(key)
        return False
    return True


def link() -> dict:
    """Find the chat that last messaged the bot and store it as the alert chat."""
    if not token():
        raise RuntimeError("Put the bot token from @BotFather in backend/.env as TELEGRAM_BOT_TOKEN and restart the backend.")
    ups = _call("getUpdates", {"timeout": 0, "allowed_updates": ["message"]}).get("result") or []
    chats = [u["message"]["chat"] for u in ups if u.get("message", {}).get("chat")]
    if not chats:
        raise RuntimeError("No messages found: open your bot in Telegram, send it any message (e.g. /start), then link again.")
    c = chats[-1]
    db.kv_set("tg:chat", {"id": str(c["id"]), "name": c.get("first_name") or c.get("title") or c.get("username")})
    send_now("✅ <b>Trade Signal Assistant</b> is linked. Setups and exits will arrive here. Advice only: nothing is "
             "ever traded for you.")
    return status()


def status() -> dict:
    ch = db.kv_get("tg:chat") or {}
    return {"token": bool(token()), "chat": bool(chat_id()), "chatName": ch.get("name"),
            "fromEnv": bool(env("TELEGRAM_CHAT_ID")), **_status}


# ---------------------------------------------------------------- messages
def e(x) -> str:
    return html.escape(str(x if x is not None else "–"))


def f(x, d: int = 5) -> str:
    """A price: 2 decimals from 10 up, else up to d decimals without trailing zeros."""
    if x is None:
        return "–"
    x = float(x)
    return f"{x:,.2f}" if abs(x) >= 10 else (f"{x:.{d}f}".rstrip("0").rstrip(".") or "0")


def _pct(x) -> str:
    return "–" if x is None else f"{x:.0f}%"


def _sr(x) -> str:
    return "–" if x is None else f"{x:+.2f}R"


def chart_setup(label: str, p: dict, size: Optional[dict], flt: Optional[dict], rec: Optional[dict],
                extra: Optional[list[str]] = None) -> str:
    d = p["direction"]
    arrow = "🟢 BUY" if d == "LONG" else "🔴 SELL"
    lines = [f"{arrow} <b>{e(label)}</b> · {e(p['verdict'])} · score {e(p.get('score'))}/100",
             f"<i>{e(p.get('whyHeadline') or p.get('headline'))}</i>", "",
             f"Entry <b>{f(p.get('entry'))}</b>" + (f" (limit {f(p['limitEntry'])})" if p.get("limitEntry") else ""),
             f"Stop <b>{f(p.get('stop'))}</b>",
             f"TP1 <b>{f(p.get('tp1'))}</b> · TP2 <b>{f(p.get('tp2') or p.get('target'))}</b>"
             + (f" · R:R 1:{p['rr']:.1f}" if p.get("rr") else "")]
    idy = p.get("intraday") or {}
    if idy.get("todayLimit") is not None:
        lines.append(f"Intraday: exit by {e(idy.get('exitAt'))} · today's realistic limit ≈ <b>{f(idy['todayLimit'])}</b>"
                     + (" · TP1 is beyond it: full targets need an overnight hold (your call)" if idy.get("beyondToday") == "tp1"
                        else " · TP2 is beyond it" if idy.get("beyondToday") == "tp2" else ""))
    if size and size.get("ok"):
        q = size.get("stdLots") if size.get("stdLots") is not None else size.get("qty")
        unit = "lots" if size.get("stdLots") is not None else "units"
        lines.append(f"Size <b>{f(q, 4)} {unit}</b>, risking {f(size.get('riskAmount'))} {e(size.get('currency'))}"
                     + ("" if size.get("allowed", True) else " ⛔ blocked by your risk rules"))
        lines += [f"  ⛔ {e(b)}" for b in (size.get("blockers") or [])[:2]]
    if extra:
        lines += [""] + extra
    ok = [c for c in p.get("checks") or [] if c.get("ok")]
    bad = [c for c in p.get("checks") or [] if c.get("ok") is False and (c.get("weight") or 0) >= 8]
    if ok:
        lines += ["", "<b>Why it should work</b>"] + [f"✓ {e(c['label'])}" for c in ok[:8]]
    if bad:
        lines += [f"✗ {e(c['label'])}" for c in bad[:3]]
    ev = p.get("evidence") or {}
    evid = []
    if ev.get("winRatePct") is not None:
        evid.append(f"setups scoring {e(ev['band'])}: {_pct(ev['winRatePct'])} wins, {_sr(ev.get('avgR'))} avg over "
                    f"{ev['trades']} live trades ({e(ev.get('source'))})")
    if flt and flt.get("p") is not None:
        evid.append(f"filter model: {flt['p'] * 100:.0f}% win chance (average setup {_pct(flt.get('baseWinPct'))})"
                    + ("" if flt.get("helps") else ", not proven yet"))
    if rec and rec.get("trades"):
        evid.append(f"your record on {e(rec['setup'])}: {rec['trades']} trades, {_pct(rec['winRatePct'])} wins, "
                    f"{_sr(rec.get('avgR'))} avg")
    if evid:
        lines += ["", "<b>Evidence</b>"] + [f"• {x}" for x in evid]
    warn = (p.get("warnings") or [])[:3]
    if warn:
        lines += ["", "<b>Watch out</b>"] + [f"▲ {e(w)}" for w in warn]
    lines += ["", "<i>Advice only. Check the chart before you act.</i>"]
    return "\n".join(lines)


ENDS = {"target": "🎯 Target reached", "stopped": "🛑 Stopped out", "exit": "🚪 EXIT now", "invalidated": "❌ Setup invalidated",
        "expired": "⌛ Setup expired", "closed": "✅ Setup closed", "stopped-valid": "🛑 Stopped, but the 15m setup is still valid",
        "hunted": "⚠️ Stop hunt: price reached TP1 after the stop"}


def tp1_hit(label: str, p: dict) -> str:
    """Chart setups: TP1 traded. The plan's management: half off, stop to breakeven, the rest to the final target."""
    return (f"✅ TP1 hit · <b>{e(label)}</b> {e(p.get('direction') or '')}\n"
            f"TP1 {f(p.get('tp1'))} reached: take half off and move the stop to breakeven {f(p.get('entry'))}. "
            f"The rest runs to {f(p.get('tp2') if (p.get('exitStyle') or 'managed') == 'managed' and p.get('tp2') else p.get('target'))}.")


def setup_end(label: str, lock: dict) -> str:
    return (f"{ENDS.get(lock.get('status'), e(lock.get('status')))} · <b>{e(label)}</b> {e(lock.get('direction') or '')}\n"
            f"{e(lock.get('reason') or '')}")


def india_trade(a: dict) -> str:
    ib = a.get("indexBias") or {}
    ip = ib.get("plan") or {}
    m = a.get("menu") or {}
    pick = m.get("pick") or {}
    lk = ib.get("lock") or {}
    long_ = ip.get("direction") == "LONG"
    sell = (a.get("verdict") or "").startswith("SELL")
    head = ("🟠 SELL (walled)" if sell else ("🟢 BUY CALL" if long_ else "🔴 BUY PUT"))
    lines = [f"{head} · <b>{e(a['symbol'])}</b> {e(a['expiry']['date'])} · spot {f(a.get('spot'))}",
             f"<i>{e(a.get('headline'))}</i>", ""]
    if not sell:
        kind = lk.get("kind") or ip.get("kind") or "market"
        lines.append(f"Index plan ({e(kind)}): entry {f(ip.get('entry'))} · stop {f(ip.get('stop'))} · "
                     f"T1 {f(ip.get('tp1'))} · T2 {f(ip.get('tp2'))}")
        for c in m.get("buy") or []:
            star = " ⭐ suggested" if c.get("label") == pick.get("label") else ""
            lines.append(f"<b>{e(a['symbol'])} {e(c['label'])}</b> ({e(c['tag'])}){star}: buy ₹{f(c['entryZone'][0])}–"
                         f"{f(c['entryZone'][1])} · SL ₹{f(c['stop'])} · T1 ₹{f(c['tp1'])} / T2 ₹{f(c['tp2'])} · "
                         f"{c['rr2']:.1f}R · {c.get('lots') or '–'} lot(s)")
        if pick.get("why"):
            lines.append(f"Why {e(pick.get('label'))}: {e(pick['why'])}")
    else:
        for x in (m.get("sell") or [])[:2]:
            lines.append(f"<b>{e(x['label'])}</b> {e(x.get('name'))}: credit ₹{f(x.get('creditPerLot'))}/lot · max loss "
                         f"₹{f(x.get('maxLossPerLot'))}/lot · exit if 5m closes beyond {f(x.get('stopIndex'))}")
    sc = ib.get("score") or 0
    pro = [c for c in ib.get("checks") or [] if c.get("vote") and (c["vote"] > 0) == (sc > 0)]
    con = [c for c in ib.get("checks") or [] if c.get("vote") and (c["vote"] > 0) != (sc > 0)]
    lines += ["", f"<b>Why it should work</b> (index bias {e(ib.get('bias'))} {sc:+})"]
    lines += [f"✓ {e(c['label'])}: {e(c.get('detail'))}" for c in pro[:7]]
    lines += [f"✗ {e(c['label'])}: {e(c.get('detail'))}" for c in con[:3]]
    flt = a.get("filter") or {}
    if flt.get("p") is not None:
        lines += ["", f"• filter model: {flt['p'] * 100:.0f}% win chance (average setup {_pct(flt.get('baseWinPct'))})"
                  + ("" if flt.get("helps") else ", not proven yet")]
    gates = [g for g in ib.get("gates") or [] if g not in (a.get("headline") or "")][:3]
    if gates:
        lines += ["", "<b>Watch out</b>"] + [f"▲ {e(g)}" for g in gates]
    lines += ["", "<i>Advice only. Exit by 15:15. Check the chain before you act.</i>"]
    return "\n".join(lines)


def invest_buy(sym: str, name: Optional[str], comb: dict, t: dict, fund: Optional[dict], ccy: str = "") -> str:
    """Investing tab: a long-term holding reached its buy zone (checked once a day after the close)."""
    head = "💼 LONG-TERM BUY" if comb.get("verdict") == "BUY NOW" else "💼 LONG-TERM STARTER"
    z, rs = t.get("zone") or {}, t.get("rs")
    lines = [f"{head} · <b>{e(sym)}</b>{' · ' + e(name) if name and name != sym else ''} · {e(ccy)}{f(t.get('price'), 6)}",
             f"<i>{e(comb.get('action'))}</i>", "",
             f"Timing: {e(t.get('stage'))}. {e(t.get('why'))}",
             f"Buy zone {f(z.get('lo'), 6)}–{f(z.get('hi'), 6)} · tranches "
             + " / ".join(f(x["price"], 6) for x in t.get("tranches") or []),
             f"Thesis wrong on {e(t.get('thesisWhy'))}"]
    if t.get("target"):
        lines.append(f"Target {f(t['target'], 6)} ({e(t.get('targetWhy'))})")
    if rs:
        lines.append(f"vs {e(rs['index'])}: {rs['r6']:+.1f}% vs {rs['b6']:+.1f}% over 6 months")
    if fund:
        lines.append(f"Fundamentals: {e(fund.get('verdict'))} · quality {fund.get('qualityScore')}/100 · "
                     f"{e(fund.get('valuation'))}")
    lines += ["", "Long-term idea (Investing), not an intraday trade. Advice only: nothing is traded."]
    return "\n".join(lines)
