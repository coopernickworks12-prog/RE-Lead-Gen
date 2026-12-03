"""Sign-in, sessions, forged-form protection (CSRF), rate limits, safe redirects
and security headers.

Running without a login is allowed ONLY on your own computer: not hosted, no
Postgres, and the request comes straight from this machine (127.0.0.1) with no
proxy headers. A hosted copy always requires a login, whatever the database's
login_off setting says.
"""
import datetime as dt
import hashlib
import ipaddress
import os
import secrets
from urllib.parse import urlparse

from flask import abort, g, render_template, request, session
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

import db
from util import iso, now_utc

SESSION_ABSOLUTE_HOURS = 12   # signed out 12 hours after signing in, no matter what
SESSION_IDLE_HOURS = 3        # signed out after 3 hours without using the app
# "Remember me" on the login page: stays signed in on that device for up to
# 30 days, as long as it's used at least once a week.
REMEMBER_DAYS = 30
REMEMBER_IDLE_DAYS = 7
MAX_FAILED_PER_IP = 8         # per 15 minutes
MAX_FAILED_PER_ACCOUNT = 10   # per 15 minutes, across all IPs
MIN_PASSWORD_LENGTH = 12
# Machine-to-machine; each is protected by its own secret (CRON_SECRET, an API key, or Twilio's signature).
CSRF_EXEMPT = {"cron", "api_leads", "api_check", "twilio_sms", "twilio_voice", "twilio_voice_after"}

COMMON_PASSWORDS = {
    "password", "password1", "password12", "password123", "passw0rd", "123456789012", "1234567890",
    "qwertyuiop", "qwerty123456", "iloveyou", "letmein", "welcome", "welcome123", "admin", "admin123",
    "realestate", "realestate1", "realestate123", "changeme", "changeme123", "sarasota", "florida",
    "abcdefghijkl", "111111111111", "000000000000",
}


# ---------------------------------------------------------------- environment
def is_hosted():
    """Any sign that this is running in the cloud counts as hosted."""
    return bool(db.HOSTED or db.IS_POSTGRES or os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV")
                or os.environ.get("VERCEL_URL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))


def config_problems():
    """(fatal, warnings) about the hosting environment. Never includes secret values."""
    fatal, warn = [], []
    key = os.environ.get("SECRET_KEY", "")
    if is_hosted():
        if not key:
            fatal.append("no_secret_key")
        elif len(key) < 32:
            warn.append("SECRET_KEY is shorter than 32 characters. Replace it with a longer random value "
                        "(see README: rotating the secret key).")
        if not os.environ.get("CRON_SECRET"):
            warn.append("CRON_SECRET is not set, so the daily scheduled follow-up run is switched off.")
    return fatal, warn


def _is_loopback(addr):
    try:
        return ipaddress.ip_address((addr or "").split("%")[0]).is_loopback
    except ValueError:
        return False


ONLINE_LOGIN_OFF_ENV = "LOGIN_OFF_ONLINE"


def online_login_off():
    """The owner's switch to run the live site without a login: environment
    variable LOGIN_OFF_ONLINE=1 in Vercel (Production only). Never applies to
    preview links. Delete the variable and redeploy to require a login again."""
    return (is_hosted() and os.environ.get(ONLINE_LOGIN_OFF_ENV) == "1"
            and os.environ.get("VERCEL_ENV") != "preview")


def local_bypass_allowed(settings):
    """No-login mode: on your own computer (from that computer only), or on the
    live site when the owner has switched the login off there."""
    if is_hosted():
        return online_login_off()
    if not _is_loopback(request.remote_addr):
        return False
    if any(request.headers.get(h) for h in ("X-Forwarded-For", "X-Real-IP", "Forwarded", "X-Forwarded-Host")):
        return False
    host = (request.host or "").rsplit(":", 1)[0].strip("[]").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        return False
    # Explicitly switched off in Settings, or no password set up yet on this computer.
    return settings.get("login_off") == "1" or not owner_password_configured(settings)


# ---------------------------------------------------------------- passwords
def password_problem(pw, name="", email=""):
    """None if the password is strong enough, else a plain-English reason."""
    pw = pw or ""
    if len(pw) < MIN_PASSWORD_LENGTH:
        return f"Use at least {MIN_PASSWORD_LENGTH} characters. A short sentence works well."
    low = pw.lower()
    if low in COMMON_PASSWORDS or low.rstrip("!0123456789") in COMMON_PASSWORDS:
        return "That password is too common. Pick something only you would think of."
    if len(set(pw)) < 6:
        return "Use more varied characters."
    for part in [email.split("@")[0].lower() if email else "", *(name or "").lower().split()]:
        if len(part) >= 4 and part in low:
            return "Don't include your name or email in the password."
    return None


def owner_password_configured(settings):
    return bool(settings.get("app_password") or os.environ.get("ADMIN_PASSWORD"))


def check_owner_password(settings, typed):
    """The password saved in the app (hashed) wins over ADMIN_PASSWORD from the
    hosting environment. Set ADMIN_PASSWORD_RESET=1 in the environment to make
    ADMIN_PASSWORD work again if you forget the saved one."""
    from werkzeug.security import check_password_hash
    typed = typed or ""
    env = os.environ.get("ADMIN_PASSWORD", "")
    stored = settings.get("app_password") or ""
    if os.environ.get("ADMIN_PASSWORD_RESET") == "1" and env:
        return secrets.compare_digest(typed.encode(), env.encode())
    if stored:
        if stored.startswith(("pbkdf2:", "scrypt:")):
            return check_password_hash(stored, typed)
        return secrets.compare_digest(typed.encode(), stored.encode())  # pre-hashing value; migrations hash it
    return bool(env) and secrets.compare_digest(typed.encode(), env.encode())


def password_fingerprint(password_hash):
    """Changes whenever the password changes, which signs out old sessions."""
    return hashlib.sha256((password_hash or "").encode()).hexdigest()[:16]


# ---------------------------------------------------------------- sessions
def start_session(settings, user=None, weak_password=False, remember=False):
    """Call after a correct password. A brand-new session (no fixation).
    Without "remember me" the cookie is deleted when the browser closes."""
    session.clear()
    session.permanent = bool(remember)
    if remember:
        session["remember"] = True
    now = now_utc()
    session["login_at"] = iso(now)
    session["seen"] = iso(now)
    session["csrf"] = secrets.token_urlsafe(32)
    if user:
        session["uid"] = user["id"]
        session["pwfp"] = password_fingerprint(user["password_hash"])
    else:
        session["owner"] = True
        session["sv"] = settings.get("session_version") or "1"
    if weak_password:
        session["must_change_pw"] = True


def load_principal(conn, settings):
    """Sets g.user (team member) or g.owner_session (owner). Ends sessions that
    are expired, belong to a deactivated user, or predate a password change."""
    from util import parse_iso
    g.user = None
    g.owner_session = False
    if not (session.get("uid") or session.get("owner")):
        return
    now = now_utc()
    try:
        login_at = parse_iso(session.get("login_at"))
        seen = parse_iso(session.get("seen")) or login_at
    except (TypeError, ValueError):
        login_at = seen = None
    if session.get("remember"):
        max_age, max_idle = dt.timedelta(days=REMEMBER_DAYS), dt.timedelta(days=REMEMBER_IDLE_DAYS)
    else:
        max_age, max_idle = dt.timedelta(hours=SESSION_ABSOLUTE_HOURS), dt.timedelta(hours=SESSION_IDLE_HOURS)
    if not login_at or now - login_at > max_age or now - seen > max_idle:
        end_session("expired")
        return
    if session.get("uid"):
        r = conn.execute("SELECT id, name, email, role, active, password_hash FROM users WHERE id=?",
                         (session["uid"],)).fetchone()
        if not r or not r["active"] or password_fingerprint(r["password_hash"]) != session.get("pwfp"):
            end_session("revoked")
            return
        u = dict(r)
        u.pop("password_hash", None)
        g.user = u
    else:
        if session.get("sv") != (settings.get("session_version") or "1"):
            end_session("revoked")
            return
        g.owner_session = True
    if now - seen > dt.timedelta(minutes=1):
        session["seen"] = iso(now)


def end_session(reason=""):
    keep_csrf = session.get("csrf")
    session.clear()
    if keep_csrf:
        session["csrf"] = keep_csrf
    g.session_ended = reason


def is_authenticated():
    return bool(getattr(g, "user", None) or getattr(g, "owner_session", False))


# ---------------------------------------------------------------- CSRF
def csrf_token():
    tok = session.get("csrf")
    if not tok:
        tok = session["csrf"] = secrets.token_urlsafe(32)
    return tok


def csrf_ok():
    expected = session.get("csrf") or ""
    supplied = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
    return bool(expected) and secrets.compare_digest(expected.encode(), supplied.encode())


def same_origin():
    """Second layer: refuse form posts whose Origin/Referer is another website."""
    origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
    if not origin or origin == "null":
        return not request.headers.get("Origin") == "null"
    return urlparse(origin).netloc == request.host


# ---------------------------------------------------------------- safe redirects
def is_safe_path(target):
    """Only paths on this site, like '/leads?x=1'. Blocks //evil.com, /\\evil.com, http://..."""
    if not target or not isinstance(target, str):
        return False
    if any(c in target for c in "\\\r\n\t") or not target.startswith("/") or target.startswith("//"):
        return False
    p = urlparse(target)
    return not p.scheme and not p.netloc


def back(default):
    """Where to send someone after a form: the page they came from if it's on
    this site, otherwise `default`."""
    ref = request.referrer or ""
    if ref:
        p = urlparse(ref)
        if p.netloc == request.host and p.scheme in ("http", "https"):
            path = p.path + (f"?{p.query}" if p.query else "")
            if is_safe_path(path):
                return path
    return default


def safe_external_url(url):
    """Links and images supplied by users must be plain http(s) web addresses."""
    url = (url or "").strip()
    if not url:
        return ""
    if not url.lower().startswith(("http://", "https://")):
        import re
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+\-]*:", url):  # another scheme (javascript:, data:, mailto:...)
            return ""
        url = "https://" + url
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.netloc or any(c in url for c in " \"'<>\\\r\n"):
        return ""
    return url


# ---------------------------------------------------------------- rate limits & bot checks
def rate_limited(conn, bucket, limit, window_minutes):
    """Record one event in `bucket`; True if the bucket is over its limit."""
    now = now_utc()
    since = iso(now - dt.timedelta(minutes=window_minutes))
    n = conn.execute("SELECT COUNT(*) FROM rate_events WHERE bucket=? AND created_at>=?", (bucket, since)).fetchone()[0]
    if n >= limit:
        return True
    conn.execute("INSERT INTO rate_events(bucket, created_at) VALUES(?,?)", (bucket, iso(now)))
    if secrets.randbelow(50) == 0:  # occasional cleanup
        conn.execute("DELETE FROM rate_events WHERE created_at<?", (iso(now - dt.timedelta(days=2)),))
    conn.commit()
    return False


def _form_signer(app_secret):
    return URLSafeTimedSerializer(app_secret, salt="public-form-time")


def form_timestamp(app_secret):
    return _form_signer(app_secret).dumps(iso(now_utc()))


def form_time_problem(app_secret, token, min_seconds=2, max_hours=12):
    """'bot' if the form came back impossibly fast or forged, 'stale' if the page
    was open too long, None if fine."""
    if not token:
        return "bot"
    try:
        _form_signer(app_secret).loads(token, max_age=max_hours * 3600)
        ts = _form_signer(app_secret).loads(token)
    except SignatureExpired:
        return "stale"
    except BadSignature:
        return "bot"
    from util import parse_iso
    age = (now_utc() - parse_iso(ts)).total_seconds()
    return "bot" if age < min_seconds else None


# ---------------------------------------------------------------- headers
CSP = ("default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; "
       "script-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'self'; form-action 'self'; "
       "frame-ancestors 'self'")


def add_security_headers(resp):
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "SAMEORIGIN")
    h.setdefault("Referrer-Policy", "same-origin")
    h.setdefault("Content-Security-Policy", CSP)
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if is_hosted():
        h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if request.endpoint != "static":
        # pages hold client data: don't let the browser or a shared computer keep copies
        h["Cache-Control"] = "no-store"
    return resp


def forbidden_page():
    return render_template("forbidden.html"), 403


def deny():
    """Refuse and record it. Use instead of abort(403) inside routes."""
    import audit
    audit.log("access.denied", detail=f"{request.method} {request.path}")
    abort(403)


# ---------------------------------------------------------------- CSV safety
_FORMULA_START = ("=", "@", "\t", "\r")


def csv_safe(v):
    """Stop spreadsheet formulas in exported cells (=HYPERLINK(...) etc.).
    Phone numbers like +19415551234 and negative numbers are left alone."""
    if not isinstance(v, str) or not v:
        return v
    if v.startswith(_FORMULA_START):
        return "'" + v
    if v[0] in "+-" and len(v) > 1 and not (v[1].isdigit() or v[1] in " ."):
        return "'" + v
    return v
