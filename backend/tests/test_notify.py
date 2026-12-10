"""Telegram phone alerts: linking, one message per setup, the message content, and never breaking the analysis."""
import time

from fastapi.testclient import TestClient

from app import main, notify


def _fake(monkeypatch, updates=None):
    sent = []

    def call(method, payload, timeout=20):
        if method == "getUpdates":
            return {"ok": True, "result": updates or []}
        sent.append(payload["text"])
        return {"ok": True, "result": {}}
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setattr(notify, "_call", call)
    return sent


def _wait(sent, n, s=3.0):
    t = time.time()
    while len(sent) < n and time.time() - t < s:
        time.sleep(0.02)


def test_link_finds_the_chat_and_test_alert_sends(monkeypatch):
    main.db.kv_set("tg:chat", None)
    sent = _fake(monkeypatch, [{"message": {"chat": {"id": 42, "first_name": "Me"}, "text": "/start"}}])
    cl = TestClient(main.app)
    st = cl.post("/api/telegram/link").json()
    assert st["chat"] and st["chatName"] == "Me" and notify.chat_id() == "42" and "linked" in sent[0]
    assert cl.post("/api/telegram/test").status_code == 200 and "EXAMPLE" in sent[-1]


def test_link_without_a_message_or_token_explains(monkeypatch):
    _fake(monkeypatch, [])
    r = TestClient(main.app).post("/api/telegram/link")
    assert r.status_code == 422 and "send it any message" in r.json()["detail"]
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    assert "BotFather" in TestClient(main.app).post("/api/telegram/link").json()["detail"]


def test_each_setup_is_sent_once_with_levels_reasons_and_evidence(monkeypatch):
    sent = _fake(monkeypatch)
    main.db.kv_set("tg:chat", {"id": "42"})
    main.db.kv_set("tg:sent", {})
    p = {"direction": "SHORT", "verdict": "TAKE", "score": 81, "headline": "SHORT: 4h bearish, 15m OB held",
         "entry": 2650.5, "stop": 2656.0, "tp1": 2640.0, "tp2": 2630.0, "rr": 3.7,
         "checks": [{"label": "4h bias bearish", "ok": True, "weight": 10}, {"label": "SMT divergence", "ok": False, "weight": 9}],
         "evidence": {"band": "80-100", "winRatePct": 52, "avgR": 0.8, "trades": 25, "source": "live plan journal"},
         "warnings": ["US CPI in 50 min"], "lock": {"status": "new", "since": 1000}}
    txt = notify.chart_setup("XAUUSD", p, {"ok": True, "stdLots": 0.12, "riskAmount": 10, "currency": "USD", "allowed": True},
                             {"p": 0.61, "baseWinPct": 44, "helps": True}, {"setup": "top-down OB", "trades": 8, "winRatePct": 50, "avgR": 0.6})
    for s in ("SELL", "XAUUSD", "2,650.50", "2,656.00", "0.12 lots", "4h bias bearish", "SMT divergence", "52% wins",
              "61% win chance", "your record", "US CPI", "Advice only"):
        assert s in txt, s
    assert notify.once("k1", txt) and not notify.once("k1", txt)          # once per setup
    _wait(sent, 1)
    assert sent == [txt]


def test_plan_hook_sends_new_setups_and_ends_but_never_raises(monkeypatch):
    sent = _fake(monkeypatch)
    main.db.kv_set("tg:chat", {"id": "42"})
    main.db.kv_set("tg:sent", {})
    inst = {"id": 777, "label": "BTCUSDT"}
    monkeypatch.setattr(main, "plan_size", lambda i, p: None)
    monkeypatch.setattr(main, "ml_chart_view", lambda i, p: None)
    p = {"direction": "LONG", "verdict": "TAKE", "score": 70, "entry": 1, "stop": 0.9, "lock": {"status": "new", "since": 5}}
    main.notify_plan(inst, p)
    main.notify_plan(inst, p)                                            # same setup again: no second message
    main.notify_plan(inst, {"lock": {"status": "target", "reason": "TP2 reached", "direction": "LONG"}})
    main.notify_plan(inst, {"verdict": "WAIT", "lock": {"status": "active"}})   # nothing to say
    _wait(sent, 2)
    assert len(sent) == 2 and "BUY" in sent[0] and "Target reached" in sent[1]
    main.save_account({**main.get_account(), "tgChart": False})
    main.notify_plan(inst, {**p, "lock": {"status": "new", "since": 6}})
    main.save_account({**main.get_account(), "tgChart": True})
    monkeypatch.setattr(main, "plan_size", lambda i, p: 1 / 0)          # a broken alert must not break analysis
    main.notify_plan(inst, {**p, "lock": {"status": "new", "since": 7}})
    time.sleep(0.2)
    assert len(sent) == 2


def test_india_trade_message():
    a = {"symbol": "NIFTY", "expiry": {"date": "2026-12-15"}, "spot": 25710, "verdict": "TRADE",
         "headline": "NEW LONG setup locked (sweep).",
         "indexBias": {"bias": "BULLISH", "score": 5, "plan": {"direction": "LONG", "entry": 25705, "stop": 25660,
                                                               "tp1": 25760, "tp2": 25820, "kind": "sweep"},
                       "checks": [{"label": "OI flow", "vote": 1, "detail": "puts written"},
                                  {"label": "VIX", "vote": -1, "detail": "rising"}], "gates": [], "lock": {"status": "new"}},
         "menu": {"buy": [{"label": "25700 CE", "tag": "ATM", "entryZone": [120, 126], "stop": 98, "tp1": 150,
                           "tp2": 185, "rr2": 2.6, "lots": 2}], "pick": {"label": "25700 CE", "why": "ATM pays more"}},
         "filter": {"p": 0.55, "baseWinPct": 40, "helps": False}}
    t = notify.india_trade(a)
    for s in ("BUY CALL", "NIFTY 25700 CE", "suggested", "120", "OI flow", "VIX", "sweep", "55% win chance",
              "not proven yet", "15:15"):
        assert s in t, s
