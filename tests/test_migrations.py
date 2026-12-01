"""Migrations keep existing data, run once, and leave the database usable by
the previous version of the app (your preview links share the live database)."""
import importlib.util
import os
import uuid

import pytest

import app as appmod
import db
import migrations
from tests.conftest import OWNER_PW, TEST_SECRET, login_owner

LEGACY = os.path.join(os.path.dirname(__file__), "fixtures", "legacy_db_v0.py")


def load_legacy(monkeypatch, sqlite_path=None, pg_url=None):
    """Import the pre-Phase-1 db.py as its own module, pointed at a test database."""
    for k in ("DATABASE_URL", "POSTGRES_URL", "NEON_DATABASE_URL"):
        monkeypatch.delenv(k, raising=False)
    if pg_url:
        monkeypatch.setenv("DATABASE_URL", pg_url)
    if sqlite_path:
        monkeypatch.setenv("OUTREACH_DB", sqlite_path)
    spec = importlib.util.spec_from_file_location(f"legacy_db_{uuid.uuid4().hex}", LEGACY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # (DATABASE_URL stays set: the old code reads it on every connect)
    return mod


def fill_with_legacy_data(legacy):
    """What a real pre-Phase-1 database looks like: contacts, history, a deal,
    money, a team member, and passwords stored the old way."""
    conn = legacy.init()
    for i in range(25):
        conn.execute("INSERT INTO leads(first_name, last_name, email, phone, lead_type, source, status, roles, "
                     "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (f"Person{i}", "Legacy", f"p{i}@example.com", f"+1941555{i:04d}", "seller", "manual", "new",
                      ",seller,", "2025-06-01T00:00:00Z", "2025-06-01T00:00:00Z"))
    lead1 = conn.execute("SELECT id FROM leads ORDER BY id").fetchone()[0]
    conn.execute("UPDATE leads SET status='replied' WHERE id=?", (lead1 + 1,))
    conn.execute("INSERT INTO activities(lead_id, kind, detail, created_at) VALUES(?,?,?,?)",
                 (lead1, "note", "Met at open house", "2025-06-02T00:00:00Z"))
    conn.execute("INSERT INTO deals(lead_id, title, side, stage, status, price, assigned_to, created_at, updated_at) "
                 "VALUES(?,?,?,?,?,?,?,?,?)", (lead1, "Old deal", "seller", "active", "open", 350000, None, "x", "x"))
    conn.execute("INSERT INTO expenses(date, category, amount_cents, created_at) VALUES(?,?,?,?)",
                 ("2025-06-03", "Marketing", 4999, "x"))
    conn.execute("INSERT INTO users(name, email, role, password_hash, active, created_at) VALUES(?,?,?,?,1,?)",
                 ("Old Agent", "old@example.com", "agent", "pbkdf2:sha256:1$x$y", "x"))
    conn.commit()
    # how very early versions stored things: a plain login password and an unencrypted SMTP password
    for k, v in (("app_password", "plain old password"), ("smtp_pass", "plain-smtp-pass"), ("agent_name", "Sam")):
        conn.execute("INSERT INTO settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
    conn.commit()
    conn.close()


def check_migrated(conn):
    assert conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 25
    assert conn.execute("SELECT detail FROM activities").fetchone()[0] == "Met at open house"
    assert conn.execute("SELECT price FROM deals").fetchone()[0] == 350000
    assert conn.execute("SELECT amount_cents FROM expenses").fetchone()[0] == 4999
    assert conn.execute("SELECT email FROM users").fetchone()[0] == "old@example.com"
    assert migrations.applied_versions(conn) == {v for v, _, _ in migrations.MIGRATIONS}
    # new columns and tables exist
    conn.execute("SELECT coordinator_id FROM deals").fetchall()
    conn.execute("SELECT created_by FROM analyses").fetchall()
    conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()
    # phase 2: existing contacts land in the lead pipeline according to their status
    stages = [r[0] for r in conn.execute("SELECT pipeline_stage FROM leads ORDER BY id").fetchall()]
    assert stages[1] == "engaged" and stages[0] == "new_lead" and None not in stages
    raw = {r[0]: r[1] for r in conn.execute("SELECT key, value FROM settings").fetchall()}
    assert raw["app_password"].startswith(("scrypt:", "pbkdf2:"))  # plain password was hashed
    assert raw["smtp_pass"].startswith("enc:")                       # plain secret was encrypted
    assert db.get_settings(conn)["smtp_pass"] == "plain-smtp-pass"
    assert db.get_settings(conn)["agent_name"] == "Sam"


def test_sqlite_legacy_database_migrates_without_losing_data(tmp_path, monkeypatch):
    path = str(tmp_path / "outreach.db")
    fill_with_legacy_data(load_legacy(monkeypatch, sqlite_path=path))
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "KEY_FILE", str(tmp_path / "secret.key"))
    appmod.setup()
    assert appmod.SETUP_ERROR is None
    conn = db.connect()
    check_migrated(conn)
    conn.close()
    # a copy of the database was saved before anything changed
    backups = os.listdir(tmp_path / "backups")
    assert len(backups) == 1 and backups[0].startswith("before-migration-1-")
    import sqlite3
    old = sqlite3.connect(str(tmp_path / "backups" / backups[0]))
    assert old.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 25
    assert old.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='schema_migrations'").fetchone()[0] == 0
    old.close()
    # the old login password still works (now hashed)
    c = appmod.app.test_client()
    assert login_owner(c, "plain old password").status_code == 302


def test_migrations_run_once(local_app):
    conn = db.connect()
    assert migrations.migrate(conn) == []
    # even if the record of a migration were lost, re-running it is harmless
    conn.execute("DELETE FROM schema_migrations WHERE version IN (2, 3, 4)")
    conn.commit()
    assert migrations.migrate(conn) == [2, 3, 4]
    conn.close()


def test_failed_migration_is_not_recorded(local_app, monkeypatch):
    def broken(conn):
        raise RuntimeError("boom")
    monkeypatch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS + [(999, "broken", broken)])
    conn = db.connect()
    with pytest.raises(migrations.MigrationError):
        migrations.migrate(conn)
    assert 999 not in migrations.applied_versions(conn)
    conn.close()
    monkeypatch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:-1])


def test_legacy_code_still_works_after_migration(tmp_path, monkeypatch):
    """Your live site runs the old code while a preview migrates the shared database."""
    path = str(tmp_path / "outreach.db")
    legacy = load_legacy(monkeypatch, sqlite_path=path)
    fill_with_legacy_data(legacy)
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "KEY_FILE", str(tmp_path / "secret.key"))
    appmod.setup()
    old = legacy.init()  # the old code's own startup on the migrated database
    old.execute("INSERT INTO leads(first_name, lead_type, source, status, created_at, updated_at) "
                "VALUES('Fresh','buyer','manual','new','x','x')")
    old.commit()
    assert old.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 26
    old.close()


# ---------------------------------------------------------------- Postgres
def test_postgres_legacy_database_migrates(pg_url, monkeypatch, tmp_path):
    monkeypatch.setenv("SECRET_KEY", TEST_SECRET)
    legacy = load_legacy(monkeypatch, pg_url=pg_url)
    fill_with_legacy_data(legacy)
    monkeypatch.setattr(db, "IS_POSTGRES", True)
    monkeypatch.setattr(db, "database_url", lambda: pg_url)
    monkeypatch.setattr(db, "HOSTED", True)
    monkeypatch.setenv("ADMIN_PASSWORD", OWNER_PW)
    appmod.setup()
    assert appmod.SETUP_ERROR is None
    conn = db.connect()
    check_migrated(conn)
    assert migrations.migrate(conn) == []
    conn.close()
    # old code keeps working on the migrated Postgres database
    old = legacy.init()
    assert old.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 25
    assert legacy.get_settings(old)["smtp_pass"] == "plain-smtp-pass"  # same SECRET_KEY, so it can still read it
    old.close()
