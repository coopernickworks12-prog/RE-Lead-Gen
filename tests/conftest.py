"""Test setup. Every test gets its own empty database (SQLite by default).

Nothing here can send a real email or text: the sending functions are replaced
with ones that fail the test if they're ever called.

Postgres tests run when TEST_DATABASE_URL points at a server where the test
user may create databases, e.g.
    TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5433/postgres pytest
Otherwise they're skipped.
"""
import os
import sys
import tempfile
import uuid

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# Clean environment BEFORE the app is imported (db.py reads it at import time).
for _k in ("VERCEL", "VERCEL_ENV", "VERCEL_URL", "AWS_LAMBDA_FUNCTION_NAME", "DATABASE_URL", "POSTGRES_URL",
           "NEON_DATABASE_URL", "ADMIN_PASSWORD", "ADMIN_PASSWORD_RESET", "SECRET_KEY", "SECRET_KEY_PREVIOUS",
           "CRON_SECRET", "HOSTED"):
    os.environ.pop(_k, None)
_BOOT = tempfile.mkdtemp(prefix="hub-boot-")
os.environ["OUTREACH_DB"] = os.path.join(_BOOT, "boot.db")
os.environ["NO_ENGINE"] = "1"
os.environ["NO_BROWSER"] = "1"

import app as appmod  # noqa: E402
import channels  # noqa: E402
import core  # noqa: E402
import db  # noqa: E402

OWNER_PW = "blue heron sunset 2026"
TEST_SECRET = "test-secret-key-that-is-long-enough-1234567890"


@pytest.fixture(autouse=True)
def no_real_sending(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("a test tried to send a real email/text")
    monkeypatch.setattr(channels, "send_email", boom)
    monkeypatch.setattr(channels, "send_sms", boom)
    monkeypatch.setattr(channels, "fetch_email_replies", lambda *a, **k: [])
    monkeypatch.setattr(channels, "fetch_sms_replies", lambda *a, **k: [])
    import requests
    monkeypatch.setattr(requests, "post", boom)
    monkeypatch.setattr(requests, "get", boom)


@pytest.fixture
def local_app(tmp_path, monkeypatch):
    """The app as it runs on your own computer (SQLite, not hosted)."""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "hub.db"))
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "KEY_FILE", str(tmp_path / "secret.key"))
    appmod.setup()
    assert appmod.SETUP_ERROR is None, appmod.SETUP_ERROR
    appmod.app.config["TESTING"] = True
    return appmod.app


@pytest.fixture
def hosted_app(local_app, monkeypatch):
    """The app as it runs on Vercel: always requires a login."""
    monkeypatch.setattr(db, "HOSTED", True)
    monkeypatch.setenv("SECRET_KEY", TEST_SECRET)
    monkeypatch.setenv("ADMIN_PASSWORD", OWNER_PW)
    monkeypatch.setenv("CRON_SECRET", "cron-secret-for-tests-0123456789")
    return local_app


@pytest.fixture
def pg_url():
    base = os.environ.get("TEST_DATABASE_URL")
    if not base:
        pytest.skip("set TEST_DATABASE_URL to run Postgres tests")
    import psycopg
    name = "hubtest_" + uuid.uuid4().hex[:10]
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    url = base.rsplit("/", 1)[0] + "/" + name
    yield url
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


@pytest.fixture
def pg_app(pg_url, monkeypatch, tmp_path):
    """The app on Postgres, as hosted."""
    monkeypatch.setattr(db, "IS_POSTGRES", True)
    monkeypatch.setattr(db, "database_url", lambda: pg_url)
    monkeypatch.setattr(db, "HOSTED", True)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "unused.db"))
    monkeypatch.setenv("SECRET_KEY", TEST_SECRET)
    monkeypatch.setenv("ADMIN_PASSWORD", OWNER_PW)
    appmod.setup()
    assert appmod.SETUP_ERROR is None, appmod.SETUP_ERROR
    appmod.app.config["TESTING"] = True
    return appmod.app


# ---------------------------------------------------------------- helpers
def csrf(client):
    with client.session_transaction() as s:
        return s.setdefault("csrf", "test-csrf-token-" + uuid.uuid4().hex)


def post(client, url, data=None, with_csrf=True, **kw):
    data = dict(data or {})
    if with_csrf:
        data.setdefault("csrf_token", csrf(client))
    return client.post(url, data=data, **kw)


def login_owner(client, password=OWNER_PW):
    return post(client, "/login", {"email": "", "password": password})


def login_user(client, email, password):
    return post(client, "/login", {"email": email, "password": password})


def sql(query, params=()):
    """Run SQL against the test database and commit."""
    c = db.connect()
    try:
        cur = c.execute(query, params)
        rows = cur.fetchall() if cur._cur is not None and cur._cur.description else []
        c.commit()
        return rows
    finally:
        c.close()


def make_user(role, email=None, password="team member pass 4821", name=None):
    from werkzeug.security import generate_password_hash
    email = email or f"{role}-{uuid.uuid4().hex[:6]}@example.com"
    c = db.connect()
    try:
        cur = c.execute("INSERT INTO users(name, email, role, password_hash, active, created_at) VALUES(?,?,?,?,1,?)",
                        (name or role.title(), email, role, generate_password_hash(password), "2026-01-01T00:00:00Z"))
        c.commit()
        return {"id": cur.lastrowid, "email": email, "password": password, "role": role}
    finally:
        c.close()


def make_lead(assigned_to=None, **kw):
    data = {"first_name": "Pat", "last_name": "Client", "email": f"{uuid.uuid4().hex[:8]}@example.com",
            "lead_type": "seller", "source": "manual"}
    data.update(kw)
    c = db.connect()
    try:
        lid, _ = core.upsert_lead(c, data)
        if assigned_to is not None:
            c.execute("UPDATE leads SET assigned_to=? WHERE id=?", (assigned_to, lid))
        c.commit()
        return lid
    finally:
        c.close()


def make_deal(lead_id=None, assigned_to=None, coordinator_id=None, title="Test deal"):
    c = db.connect()
    try:
        cur = c.execute("INSERT INTO deals(lead_id, title, side, stage, status, price, commission_pct, assigned_to, "
                        "coordinator_id, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (lead_id, title, "buyer", "active", "open", 400000, 3.0, assigned_to, coordinator_id,
                         "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"))
        c.commit()
        return cur.lastrowid
    finally:
        c.close()


def audit_actions():
    return [r["action"] for r in sql("SELECT action FROM audit_events ORDER BY id")]
