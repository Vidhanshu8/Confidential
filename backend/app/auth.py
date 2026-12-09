"""Single-user login for the dashboard, the extension and the API.

Everything is set in backend/.env:
  TSA_USER            login name (default "admin")
  TSA_PASSWORD        the password (login is on when this is set; empty = app open, as before)
  TSA_JWT_SECRET      random key that signs the session tokens (48+ characters)
  TSA_SESSION_DAYS    how long a sign-in lasts (default 7)

The password is compared in constant time. Sessions are JWTs (HS256) with sub / iat / nbf / exp /
jti / iss / aud claims. The signing key mixes TSA_JWT_SECRET with the password, so changing the
password signs every device out. Signing out revokes that token's jti. The dashboard gets the token as
an HttpOnly, SameSite=Strict cookie (Secure over HTTPS); the extension sends it as
"Authorization: Bearer <token>". Only the standard library is used.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

from .config import BACKEND_DIR, env

COOKIE = "tsa_session"
ISSUER = "trade-signal-assistant"
AUDIENCE = "tsa-api"
MIN_PASSWORD = 10
MIN_SECRET = 32                 # characters of TSA_JWT_SECRET
MAX_FAILS = 8                   # failed logins in FAIL_WINDOW_S before a lockout
FAIL_WINDOW_S = 15 * 60
LOCK_S = 5 * 60
LEEWAY_S = 30                   # clock skew allowed on iat / nbf
OPEN_PATHS = {"/api/health", "/api/auth/status", "/api/auth/login", "/api/auth/logout"}

_lock = threading.Lock()
_fails: list[float] = []
_locked_until = 0.0
_revoked: dict[str, int] | None = None   # jti -> exp, persisted beside the database
_fallback_secret: bytes | None = None


# ---------------------------------------------------------------- settings
def user() -> str:
    return env("TSA_USER", "admin")


def password() -> str:
    return os.environ.get("TSA_PASSWORD", "")   # not stripped: spaces may be part of a password


def enabled() -> bool:
    return bool(password().strip())


def session_days() -> float:
    try:
        return min(90.0, max(0.05, float(env("TSA_SESSION_DAYS", "7"))))
    except ValueError:
        return 7.0


def _data_dir() -> Path:
    db = os.environ.get("TSA_DB")
    return Path(db).parent if db else BACKEND_DIR / "data"


def problems() -> list[str]:
    """Setup mistakes worth showing at startup and on /api/auth/status."""
    out = []
    if not enabled():
        return out
    if len(password()) < MIN_PASSWORD:
        out.append(f"TSA_PASSWORD is shorter than {MIN_PASSWORD} characters.")
    s = env("TSA_JWT_SECRET")
    if not s:
        out.append("TSA_JWT_SECRET is missing: a key saved in data/session.key is used instead.")
    elif len(s) < MIN_SECRET:
        out.append(f"TSA_JWT_SECRET is shorter than {MIN_SECRET} characters.")
    return out


# ---------------------------------------------------------------- password
def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def check_password(given: str) -> bool:
    """Constant-time compare of fixed-length digests, so neither the content nor the length leaks through timing."""
    want = password()
    ok = hmac.compare_digest(hashlib.sha256(given.encode()).digest(), hashlib.sha256(want.encode()).digest())
    return ok and bool(want.strip())


# ---------------------------------------------------------------- JWT (HS256)
def _secret() -> bytes:
    """TSA_JWT_SECRET from .env; if missing, a random key saved once beside the database (chmod 600)."""
    global _fallback_secret
    s = env("TSA_JWT_SECRET")
    if s:
        return s.encode()
    if _fallback_secret:
        return _fallback_secret
    path = _data_dir() / "session.key"
    with _lock:
        if path.exists():
            _fallback_secret = path.read_bytes().strip()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            key = secrets.token_urlsafe(48).encode()
            with os.fdopen(fd, "wb") as f:
                f.write(key)
            _fallback_secret = key
    return _fallback_secret


def _key() -> bytes:
    return hashlib.sha256(_secret() + b"|" + hashlib.sha256(password().encode()).digest()).digest()


def _sig(signing_input: str) -> str:
    return _b64(hmac.new(_key(), signing_input.encode(), hashlib.sha256).digest())


def _seg(obj: dict) -> str:
    return _b64(json.dumps(obj, separators=(",", ":"), sort_keys=True).encode())


def issue(now: float | None = None) -> tuple[str, int]:
    """A signed JWT for the configured user, and its expiry (unix seconds)."""
    now = int(now or time.time())
    exp = now + int(session_days() * 86400)
    claims = {"sub": user(), "iat": now, "nbf": now, "exp": exp, "jti": secrets.token_urlsafe(16),
              "iss": ISSUER, "aud": AUDIENCE}
    head = _seg({"alg": "HS256", "typ": "JWT"})
    body = _seg(claims)
    return f"{head}.{body}.{_sig(head + '.' + body)}", exp


def decode(token: str | None, now: float | None = None) -> dict | None:
    """The claims of a valid token, else None. Only HS256 is accepted (no 'none', no algorithm switching)."""
    if not token or not enabled() or len(token) > 4096:
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    head_s, body_s, sig = parts
    if not hmac.compare_digest(sig, _sig(head_s + "." + body_s)):
        return None
    try:
        head = json.loads(_unb64(head_s))
        c = json.loads(_unb64(body_s))
    except (ValueError, TypeError):
        return None
    if not isinstance(head, dict) or head.get("alg") != "HS256" or not isinstance(c, dict):
        return None
    now = now or time.time()
    try:
        if int(c["exp"]) <= now or int(c["nbf"]) > now + LEEWAY_S or int(c["iat"]) > now + LEEWAY_S:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    if c.get("iss") != ISSUER or c.get("aud") != AUDIENCE or c.get("sub") != user():
        return None
    if _is_revoked(str(c.get("jti", "")), now):
        return None
    return c


def verify(token: str | None, now: float | None = None) -> bool:
    return decode(token, now) is not None


# ---------------------------------------------------------------- logout (revoked token ids)
def _revoked_path() -> Path:
    return _data_dir() / "revoked_tokens.json"


def _load_revoked() -> dict[str, int]:
    global _revoked
    if _revoked is None:
        try:
            _revoked = {str(k): int(v) for k, v in json.loads(_revoked_path().read_text()).items()}
        except (OSError, ValueError, AttributeError):
            _revoked = {}
    return _revoked


def _is_revoked(jti: str, now: float) -> bool:
    with _lock:
        return jti in _load_revoked()


def revoke(token: str | None, now: float | None = None) -> bool:
    c = decode(token, now)
    if not c:
        return False
    now = now or time.time()
    with _lock:
        r = _load_revoked()
        for k in [k for k, exp in r.items() if exp <= now]:   # forget ids that expired anyway
            del r[k]
        r[str(c["jti"])] = int(c["exp"])
        try:
            p = _revoked_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(r))
        except OSError:
            pass
    return True


# ---------------------------------------------------------------- request helpers
def token_from(headers, cookies) -> str | None:
    h = headers.get("authorization") or ""
    if h[:7].lower() == "bearer ":
        return h[7:].strip()
    return cookies.get(COOKIE)


def is_authed(request) -> bool:
    return not enabled() or verify(token_from(request.headers, request.cookies))


def needs_auth(method: str, path: str) -> bool:
    """API calls need a session; CORS preflights, the open auth endpoints and static files don't."""
    return enabled() and method != "OPTIONS" and path.startswith("/api/") and path not in OPEN_PATHS


# ---------------------------------------------------------------- login throttle
def locked_for(now: float | None = None) -> int:
    """Seconds left on a lockout after too many failed logins. One global counter: behind nginx and
    Tailscale every request arrives from 127.0.0.1, so per-IP counting would mean nothing."""
    now = now or time.time()
    return max(0, int(_locked_until - now + 0.999))


def attempt(username: str, password: str, now: float | None = None) -> bool:
    """Check a login. Both parts are always compared, so a wrong user name takes as long as a wrong password."""
    global _locked_until
    now = now or time.time()
    ok_pw = check_password(password or "")
    ok_user = hmac.compare_digest((username or "").strip().lower().encode(), user().lower().encode())
    ok = ok_pw and ok_user
    with _lock:
        _fails[:] = [t for t in _fails if now - t < FAIL_WINDOW_S]
        if ok:
            _fails.clear()
        else:
            _fails.append(now)
            if len(_fails) >= MAX_FAILS:
                _locked_until = now + LOCK_S
                _fails.clear()
    return ok


def reset_state() -> None:
    """Tests: clear the throttle and the cached revocation list."""
    global _locked_until, _revoked, _fallback_secret
    with _lock:
        _fails.clear()
        _locked_until = 0.0
        _revoked = None
        _fallback_secret = None
