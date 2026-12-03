"""Versioned database migrations.

Each migration runs once, in order, and is recorded in schema_migrations.
Rules for writing one:
  * Additive and backward compatible: add tables, columns and indexes; never
    drop or rename. Your preview builds share the live database, so the live
    (older) code must keep working after a preview runs these.
  * Repeatable: safe to run twice (IF NOT EXISTS, guarded UPDATEs), in case a
    run is interrupted after the change but before it is recorded.
  * Works on SQLite (your computer) and Postgres (hosted). Tests run both.

On your own computer, a copy of the database file is saved to
data/backups/ before any new migration runs.
"""
import datetime as dt
import logging
import os
import shutil
import sqlite3

import db

log = logging.getLogger(__name__)
LOCK_KEY = 4244


def _m001_baseline(conn):
    """Everything up to and including the pre-Phase-1 app (tables and late-added columns)."""
    pk = "SERIAL PRIMARY KEY" if conn.pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    conn.executescript(db.SCHEMA.format(pk=pk))
    db.ensure_columns(conn, "leads", db.LEAD_EXTRA_COLUMNS)
    for table, cols in db.EXTRA_COLUMNS.items():
        db.ensure_columns(conn, table, cols)
    conn.execute("UPDATE leads SET roles=',' || lead_type || ',' WHERE roles IS NULL OR roles=''")


def _m002_security_tables(conn):
    pk = "SERIAL PRIMARY KEY" if conn.pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    conn.execute(f"""CREATE TABLE IF NOT EXISTS audit_events (
        id {pk},
        created_at TEXT NOT NULL,
        user_id INTEGER,
        actor TEXT DEFAULT '',
        role TEXT DEFAULT '',
        ip TEXT DEFAULT '',
        action TEXT NOT NULL,
        entity TEXT DEFAULT '',
        entity_id INTEGER,
        detail TEXT DEFAULT '',
        path TEXT DEFAULT ''
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_audit_created ON audit_events(created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_audit_action ON audit_events(action)")
    conn.execute(f"""CREATE TABLE IF NOT EXISTS rate_events (
        id {pk},
        bucket TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_rate_bucket ON rate_events(bucket, created_at)")
    db.ensure_columns(conn, "login_attempts", {"account": "TEXT DEFAULT ''"})
    conn.execute("CREATE INDEX IF NOT EXISTS ix_login_attempts ON login_attempts(created_at)")


def _m003_ownership_columns(conn):
    """Who a record belongs to, so permissions can be checked per record."""
    db.ensure_columns(conn, "deals", {"coordinator_id": "INTEGER"})
    db.ensure_columns(conn, "analyses", {"created_by": "INTEGER"})
    db.ensure_columns(conn, "properties", {"created_by": "INTEGER"})
    for sql in (
        "CREATE INDEX IF NOT EXISTS ix_leads_assigned ON leads(assigned_to)",
        "CREATE INDEX IF NOT EXISTS ix_deals_assigned ON deals(assigned_to)",
        "CREATE INDEX IF NOT EXISTS ix_deals_coordinator ON deals(coordinator_id)",
        "CREATE INDEX IF NOT EXISTS ix_deals_lead ON deals(lead_id)",
        "CREATE INDEX IF NOT EXISTS ix_tasks_lead ON tasks(lead_id)",
        "CREATE INDEX IF NOT EXISTS ix_appointments_lead ON appointments(lead_id)",
        "CREATE INDEX IF NOT EXISTS ix_analyses_lead ON analyses(lead_id)",
        "CREATE INDEX IF NOT EXISTS ix_activities_lead ON activities(lead_id)",
    ):
        conn.execute(sql)


def _m004_protect_stored_secrets(conn):
    """Hash a login password stored in plain text by very early versions, and
    encrypt any email/Twilio password stored without encryption."""
    from werkzeug.security import generate_password_hash
    r = conn.execute("SELECT value FROM settings WHERE key='app_password'").fetchone()
    if r and r["value"] and not r["value"].startswith(("pbkdf2:", "scrypt:")):
        conn.execute("UPDATE settings SET value=? WHERE key='app_password'", (generate_password_hash(r["value"]),))
    for key in db.SECRET_SETTINGS:
        r = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if r and r["value"] and not r["value"].startswith("enc:"):
            conn.execute("UPDATE settings SET value=? WHERE key=?", (db.encrypt_secret(r["value"]), key))


LEAD_STAGES = [  # key, label, kind. Keys never change; owners can rename, reorder and add stages.
    ("new_lead", "New lead", "open"),
    ("contact_attempted", "Contact attempted", "open"),
    ("contacted", "Contacted", "open"),
    ("engaged", "Engaged", "open"),
    ("qualified", "Qualified", "open"),
    ("appointment_scheduled", "Appointment scheduled", "open"),
    ("active_client", "Active client", "open"),
    ("under_contract", "Under contract", "open"),
    ("closed_won", "Closed won", "won"),
    ("lost", "Lost / not interested", "lost"),
]
# Where existing contacts start, based on their outreach status.
STATUS_TO_STAGE = {"contacting": "contact_attempted", "replied": "engaged", "hot": "qualified",
                   "appointment": "appointment_scheduled", "client": "active_client", "closed": "closed_won",
                   "dead": "lost"}


def _m005_crm(conn):
    """Phase 2: lead pipeline (separate from deals), per-user dashboard choices,
    and 'not a duplicate' decisions."""
    pk = "SERIAL PRIMARY KEY" if conn.pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    conn.execute(f"""CREATE TABLE IF NOT EXISTS lead_stages (
        id {pk}, key TEXT NOT NULL, label TEXT NOT NULL, sort INTEGER NOT NULL DEFAULT 0,
        kind TEXT NOT NULL DEFAULT 'open', active INTEGER NOT NULL DEFAULT 1)""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_lead_stages_key ON lead_stages(key)")
    for i, (key, label, kind) in enumerate(LEAD_STAGES):
        conn.execute("INSERT INTO lead_stages(key, label, sort, kind, active) VALUES(?,?,?,?,1) "
                     "ON CONFLICT(key) DO NOTHING", (key, label, i * 10, kind))
    conn.execute(f"""CREATE TABLE IF NOT EXISTS lead_stage_history (
        id {pk}, lead_id INTEGER REFERENCES leads(id) ON DELETE CASCADE, from_stage TEXT, to_stage TEXT NOT NULL,
        user_id INTEGER, created_at TEXT NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_stage_hist_lead ON lead_stage_history(lead_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_stage_hist_created ON lead_stage_history(created_at)")
    db.ensure_columns(conn, "leads", {"pipeline_stage": "TEXT DEFAULT 'new_lead'", "pipeline_furthest": "INTEGER DEFAULT 0",
                                      "next_action_note": "TEXT DEFAULT ''"})
    conn.execute("UPDATE leads SET pipeline_stage='new_lead' WHERE pipeline_stage IS NULL OR pipeline_stage=''")
    for status, stage in STATUS_TO_STAGE.items():  # only touches contacts still at the starting stage
        conn.execute("UPDATE leads SET pipeline_stage=? WHERE pipeline_stage='new_lead' AND status=?", (stage, status))
    conn.execute("UPDATE leads SET pipeline_stage='under_contract' WHERE pipeline_stage NOT IN ('closed_won','lost') "
                 "AND id IN (SELECT lead_id FROM deals WHERE stage='under_contract' AND status='open' AND lead_id IS NOT NULL)")
    conn.execute("UPDATE leads SET pipeline_furthest=(SELECT s.sort FROM lead_stages s WHERE s.key=leads.pipeline_stage) "
                 "WHERE (pipeline_furthest IS NULL OR pipeline_furthest=0) AND pipeline_stage<>'lost'")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_leads_stage ON leads(pipeline_stage)")
    conn.execute(f"""CREATE TABLE IF NOT EXISTS user_prefs (
        id {pk}, owner_key TEXT NOT NULL, key TEXT NOT NULL, value TEXT DEFAULT '')""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_user_prefs ON user_prefs(owner_key, key)")
    conn.execute(f"""CREATE TABLE IF NOT EXISTS duplicate_dismissals (
        id {pk}, a_id INTEGER NOT NULL, b_id INTEGER NOT NULL, user_id INTEGER, created_at TEXT)""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_dup_dismiss ON duplicate_dismissals(a_id, b_id)")
    # who did it (a team member's name, "Owner", "Automation" or "Website form"), for the contact timeline
    db.ensure_columns(conn, "activities", {"actor": "TEXT DEFAULT ''"})
    db.ensure_columns(conn, "messages", {"actor": "TEXT DEFAULT ''"})
    conn.execute("CREATE INDEX IF NOT EXISTS ix_leads_last_name ON leads(last_name)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_messages_created ON messages(created_at)")


def _m006_speed_to_lead(conn):
    """Speed to lead: when a lead arrived and when a person first reached out,
    alerts to the owner, API keys for the lead webhook, and which lead emails
    were already read."""
    pk = "SERIAL PRIMARY KEY" if conn.pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    db.ensure_columns(conn, "leads", {"received_at": "TEXT", "first_human_contact_at": "TEXT"})
    conn.execute("CREATE INDEX IF NOT EXISTS ix_leads_received ON leads(received_at)")
    # Existing inbound leads: arrival = when they were created (best information available).
    conn.execute("UPDATE leads SET received_at=created_at WHERE received_at IS NULL AND inbound=1")
    conn.execute(f"""CREATE TABLE IF NOT EXISTS lead_alerts (
        id {pk}, lead_id INTEGER REFERENCES leads(id) ON DELETE CASCADE, reason TEXT DEFAULT '',
        created_at TEXT NOT NULL, due_at TEXT, sent_at TEXT, channels TEXT DEFAULT '', status TEXT DEFAULT 'pending',
        detail TEXT DEFAULT '')""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_lead_alerts_status ON lead_alerts(status, due_at)")
    conn.execute(f"""CREATE TABLE IF NOT EXISTS api_keys (
        id {pk}, name TEXT NOT NULL, prefix TEXT NOT NULL, key_hash TEXT NOT NULL, purpose TEXT DEFAULT 'leads',
        created_at TEXT NOT NULL, last_used_at TEXT, revoked_at TEXT)""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_api_keys_hash ON api_keys(key_hash)")
    conn.execute(f"""CREATE TABLE IF NOT EXISTS processed_lead_emails (
        id {pk}, message_id TEXT NOT NULL, source TEXT DEFAULT '', lead_id INTEGER, result TEXT DEFAULT '',
        created_at TEXT NOT NULL)""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_processed_lead_emails ON processed_lead_emails(message_id)")


MIGRATIONS = [
    (1, "baseline schema", _m001_baseline),
    (2, "audit log, rate limits, per-account login limits", _m002_security_tables),
    (3, "record ownership columns and indexes", _m003_ownership_columns),
    (4, "hash plain login password, encrypt stored secrets", _m004_protect_stored_secrets),
    (5, "lead pipeline, dashboard preferences, duplicate decisions", _m005_crm),
    (6, "speed to lead: arrival/first-contact times, alerts, API keys, lead emails", _m006_speed_to_lead),
]
LATEST = MIGRATIONS[-1][0]


def _ensure_table(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT)")
    conn.commit()


def applied_versions(conn):
    _ensure_table(conn)
    return {r[0] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}


def _backup_sqlite(pending):
    """Copy the local database file before changing it. Keeps the 10 newest copies."""
    if not os.path.exists(db.DB_PATH) or os.path.getsize(db.DB_PATH) == 0:
        return None
    folder = os.path.join(os.path.dirname(db.DB_PATH), "backups")
    os.makedirs(folder, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(folder, f"before-migration-{min(pending)}-{stamp}.db")
    src = sqlite3.connect(db.DB_PATH)
    try:
        out = sqlite3.connect(dest)
        with out:
            src.backup(out)  # consistent copy even while the app is writing
        out.close()
    finally:
        src.close()
    copies = sorted(f for f in os.listdir(folder) if f.startswith("before-migration-"))
    for old in copies[:-10]:
        try:
            os.remove(os.path.join(folder, old))
        except OSError:
            pass
    return dest


def _peek_versions_sqlite():
    c = sqlite3.connect(db.DB_PATH)
    try:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone():
            return set()
        return {r[0] for r in c.execute("SELECT version FROM schema_migrations").fetchall()}
    finally:
        c.close()


def has_user_data():
    """True if the local database file already has tables (i.e. isn't brand new)."""
    if not os.path.exists(db.DB_PATH):
        return False
    c = sqlite3.connect(db.DB_PATH)
    try:
        return c.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='leads'").fetchone()[0] > 0
    finally:
        c.close()


def migrate(conn):
    """Apply pending migrations. Returns the list of versions applied."""
    if conn.pg:
        conn.execute("SELECT pg_advisory_lock(?)", (LOCK_KEY,))  # one cloud instance at a time
        conn.commit()
    try:
        if not conn.pg and has_user_data():
            # Copy the file before touching it at all (even before adding the tracking table).
            pending = [m[0] for m in MIGRATIONS if m[0] not in _peek_versions_sqlite()]
            if pending:
                _backup_sqlite(pending)
        done = applied_versions(conn)
        pending = [m for m in MIGRATIONS if m[0] not in done]
        if not pending:
            return []
        applied = []
        for version, name, fn in pending:
            try:
                fn(conn)
                conn.execute("INSERT INTO schema_migrations(version, name, applied_at) VALUES(?,?,?)",
                             (version, name, dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
                conn.commit()
                applied.append(version)
                log.info("migration %s applied: %s", version, name)
            except Exception:
                conn.rollback()
                log.exception("migration %s failed: %s", version, name)
                raise MigrationError(version, name)
        return applied
    finally:
        if conn.pg:
            try:
                conn.rollback()
                conn.execute("SELECT pg_advisory_unlock(?)", (LOCK_KEY,))
                conn.commit()
            except Exception:  # noqa: BLE001
                pass


class MigrationError(RuntimeError):
    def __init__(self, version, name):
        super().__init__(f"migration {version} ({name}) failed")
        self.version = version
