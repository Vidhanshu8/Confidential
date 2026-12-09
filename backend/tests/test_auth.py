"""Login: password check, JWT checks, the API guard, logout and lockout."""
import base64
import json

import pytest
from fastapi.testclient import TestClient

from app import auth, main

PW = "correct horse battery"


@pytest.fixture
def login_on(monkeypatch):
    monkeypatch.setenv("TSA_USER", "owner")
    monkeypatch.setenv("TSA_PASSWORD", PW)
    monkeypatch.setenv("TSA_JWT_SECRET", "s" * 48)
    auth.reset_state()
    yield
    auth.reset_state()


def _b64(obj):
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")


def test_password_check(login_on, monkeypatch):
    assert auth.check_password(PW)
    assert not auth.check_password(PW + "x") and not auth.check_password("") and not auth.check_password(PW.upper())
    monkeypatch.setenv("TSA_PASSWORD", "   ")
    assert not auth.enabled() and not auth.check_password("   ")     # blank password = login off, never a match
    monkeypatch.setenv("TSA_PASSWORD", "short")
    assert auth.problems() and "shorter" in auth.problems()[0]


def test_jwt_valid_and_rejections(login_on, monkeypatch):
    tok, exp = auth.issue(now=1_000_000)
    c = auth.decode(tok, now=1_000_100)
    assert c["sub"] == "owner" and c["exp"] == exp and c["aud"] == auth.AUDIENCE and c["jti"]
    head, body, sig = tok.split(".")
    assert json.loads(base64.urlsafe_b64decode(head + "==")) == {"alg": "HS256", "typ": "JWT"}
    assert auth.decode(tok, now=exp + 1) is None                                   # expired
    assert auth.decode(tok, now=1_000_000 - 3600) is None                          # not valid yet
    forged = json.loads(base64.urlsafe_b64decode(body + "=="))
    forged["sub"] = "someone"
    assert auth.decode(f"{head}.{_b64(forged)}.{sig}", now=1_000_100) is None     # tampered claims
    assert auth.decode(f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{body}.", now=1_000_100) is None
    assert auth.decode("not.a.jwt", now=1_000_100) is None
    monkeypatch.setenv("TSA_JWT_SECRET", "t" * 48)
    assert auth.decode(tok, now=1_000_100) is None                                 # other secret
    monkeypatch.setenv("TSA_JWT_SECRET", "s" * 48)
    monkeypatch.setenv("TSA_PASSWORD", "a new password!")
    assert auth.decode(tok, now=1_000_100) is None                                 # password changed


def test_api_open_when_login_off():
    c = TestClient(main.app)
    assert c.get("/api/account").status_code == 200
    s = c.get("/api/auth/status").json()
    assert s["enabled"] is False and s["authenticated"] is True


def test_api_guard_cookie_bearer_and_logout(login_on):
    c = TestClient(main.app)
    r = c.get("/api/account")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert c.get("/api/health").status_code == 200
    assert c.get("/api/auth/status").json() == {"enabled": True, "authenticated": False, "user": None,
                                                "expires": None, "problems": []}
    assert c.post("/api/auth/login", json={"username": "owner", "password": "wrong"}).status_code == 401
    assert c.post("/api/auth/login", json={"username": "other", "password": PW}).status_code == 401

    r = c.post("/api/auth/login", json={"username": "Owner", "password": PW})
    assert r.status_code == 200 and "token" not in r.json()
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and r.headers["cache-control"] == "no-store"
    assert c.get("/api/account").status_code == 200
    assert c.get("/api/auth/status").json()["user"] == "owner"

    ext = TestClient(main.app)
    tok = ext.post("/api/auth/login", json={"username": "owner", "password": PW, "wantToken": True}).json()["token"]
    bare = TestClient(main.app)
    assert bare.get("/api/account", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    assert bare.post("/api/auth/logout", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    assert bare.get("/api/account", headers={"Authorization": f"Bearer {tok}"}).status_code == 401   # revoked
    assert c.get("/api/account").status_code == 200        # the cookie session is a different token

    c.post("/api/auth/logout")
    assert c.get("/api/account").status_code == 401


def test_lockout_after_repeated_failures(login_on):
    c = TestClient(main.app)
    for _ in range(auth.MAX_FAILS):
        assert c.post("/api/auth/login", json={"username": "owner", "password": "nope"}).status_code == 401
    r = c.post("/api/auth/login", json={"username": "owner", "password": PW})   # even the right password waits
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0


def test_cors_and_headers_for_extension(login_on):
    c = TestClient(main.app)
    origin = {"Origin": "chrome-extension://abc"}
    pre = c.options("/api/account", headers={**origin, "Access-Control-Request-Method": "GET",
                                              "Access-Control-Request-Headers": "authorization"})
    assert pre.status_code == 200
    r = c.get("/api/account", headers=origin)
    assert r.status_code == 401 and r.headers["access-control-allow-origin"] == "chrome-extension://abc"
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
