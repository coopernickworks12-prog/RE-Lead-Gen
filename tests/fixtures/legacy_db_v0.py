# Frozen copy of db.py from before Phase 1 (commit 3f2034f). Used only by tests to build an
# old-format database and check that migrations keep its data. Do not edit.
"""Storage. Uses Postgres when DATABASE_URL is set (the hosted version),
otherwise a SQLite file in data/outreach.db (running on your own computer).

All app code talks to `connect()`, which returns a small wrapper so the same
SQL (with ? placeholders) works on both.
"""
import base64
import hashlib
import os
import re
import secrets
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.environ.get("OUTREACH_DB") or os.path.join(DATA_DIR, "outreach.db")


def database_url():
    for k in ("DATABASE_URL", "POSTGRES_URL", "NEON_DATABASE_URL"):
        if os.environ.get(k):
            return os.environ[k]
    return ""


IS_POSTGRES = bool(database_url())
HOSTED = bool(os.environ.get("VERCEL")) or os.environ.get("HOSTED") == "1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id {pk},
    lead_type TEXT NOT NULL DEFAULT 'seller',
    source TEXT NOT NULL DEFAULT 'manual',
    first_name TEXT DEFAULT '',
    last_name TEXT DEFAULT '',
    email TEXT DEFAULT '',
    phone TEXT DEFAULT '',
    address TEXT DEFAULT '',
    city TEXT DEFAULT '',
    state TEXT DEFAULT '',
    zip TEXT DEFAULT '',
    area TEXT DEFAULT '',
    price_min INTEGER,
    price_max INTEGER,
    timeframe_months INTEGER,
    preapproved INTEGER DEFAULT 0,
    years_owned INTEGER,
    equity_pct INTEGER,
    absentee INTEGER DEFAULT 0,
    inbound INTEGER DEFAULT 0,
    sms_consent INTEGER DEFAULT 0,
    sms_consent_at TEXT,
    consent_text TEXT DEFAULT '',
    dnc INTEGER DEFAULT 0,
    opted_out_email INTEGER DEFAULT 0,
    opted_out_sms INTEGER DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'new',
    score INTEGER DEFAULT 0,
    notes TEXT DEFAULT '',
    sequence_id INTEGER,
    sequence_step INTEGER DEFAULT 0,
    enrolled_at TEXT,
    next_action_at TEXT,
    last_contacted_at TEXT,
    last_reply_at TEXT,
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_leads_email ON leads(email);
CREATE INDEX IF NOT EXISTS ix_leads_phone ON leads(phone);
CREATE INDEX IF NOT EXISTS ix_leads_next ON leads(next_action_at);
CREATE TABLE IF NOT EXISTS sequences (
    id {pk},
    name TEXT NOT NULL,
    lead_type TEXT NOT NULL,
    sources TEXT NOT NULL DEFAULT '*',
    audience TEXT NOT NULL DEFAULT 'any',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS sequence_steps (
    id {pk},
    sequence_id INTEGER NOT NULL REFERENCES sequences(id) ON DELETE CASCADE,
    step_order INTEGER NOT NULL,
    day_offset INTEGER NOT NULL DEFAULT 0,
    channel TEXT NOT NULL,
    subject TEXT DEFAULT '',
    body TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS messages (
    id {pk},
    lead_id INTEGER REFERENCES leads(id) ON DELETE CASCADE,
    direction TEXT NOT NULL,
    channel TEXT NOT NULL,
    subject TEXT DEFAULT '',
    body TEXT DEFAULT '',
    status TEXT NOT NULL,
    error TEXT DEFAULT '',
    external_id TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_messages_lead ON messages(lead_id);
CREATE INDEX IF NOT EXISTS ix_messages_ext ON messages(external_id);
CREATE TABLE IF NOT EXISTS activities (
    id {pk},
    lead_id INTEGER REFERENCES leads(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    detail TEXT DEFAULT '',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
    id {pk},
    lead_id INTEGER REFERENCES leads(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    due_at TEXT,
    done INTEGER NOT NULL DEFAULT 0,
    done_at TEXT,
    outcome TEXT DEFAULT '',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS dnc_numbers (
    phone TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS uploads (
    token TEXT PRIMARY KEY,
    filename TEXT,
    content TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS open_houses (
    id {pk},
    code TEXT NOT NULL,
    address TEXT NOT NULL,
    city TEXT DEFAULT '',
    date TEXT,
    start_time TEXT DEFAULT '',
    end_time TEXT DEFAULT '',
    listing_agent TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS appointments (
    id {pk},
    lead_id INTEGER REFERENCES leads(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    kind TEXT DEFAULT 'meeting',
    starts_at TEXT NOT NULL,
    minutes INTEGER DEFAULT 60,
    location TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    status TEXT DEFAULT 'scheduled',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS login_attempts (
    id {pk},
    ip TEXT,
    ok INTEGER DEFAULT 0,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS properties (
    id {pk},
    address TEXT NOT NULL,
    city TEXT DEFAULT '',
    state TEXT DEFAULT 'FL',
    zip TEXT DEFAULT '',
    property_type TEXT DEFAULT '',
    beds INTEGER,
    baths REAL,
    sqft INTEGER,
    year_built INTEGER,
    list_price INTEGER,
    mls_number TEXT DEFAULT '',
    photo_url TEXT DEFAULT '',
    highlights TEXT DEFAULT '',
    for_rent INTEGER DEFAULT 0,
    rent INTEGER,
    available_date TEXT,
    pets TEXT DEFAULT '',
    landlord_lead_id INTEGER,
    own_rental INTEGER DEFAULT 0,
    notes TEXT DEFAULT '',
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS analyses (
    id {pk},
    property_id INTEGER REFERENCES properties(id) ON DELETE SET NULL,
    lead_id INTEGER REFERENCES leads(id) ON DELETE SET NULL,
    name TEXT DEFAULT '',
    strategy TEXT DEFAULT 'rental',
    inputs TEXT DEFAULT '{{}}',
    results TEXT DEFAULT '{{}}',
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS deals (
    id {pk},
    lead_id INTEGER REFERENCES leads(id) ON DELETE SET NULL,
    property_id INTEGER REFERENCES properties(id) ON DELETE SET NULL,
    title TEXT DEFAULT '',
    side TEXT NOT NULL DEFAULT 'buyer',
    stage TEXT NOT NULL DEFAULT 'lead',
    status TEXT NOT NULL DEFAULT 'open',
    price INTEGER,
    commission_pct REAL,
    commission_flat INTEGER,
    split_pct REAL,
    fees INTEGER DEFAULT 0,
    referral_pct REAL DEFAULT 0,
    effective_date TEXT,
    escrow_due TEXT,
    addl_escrow_due TEXT,
    inspection_deadline TEXT,
    loan_app_due TEXT,
    financing_deadline TEXT,
    appraisal_date TEXT,
    closing_date TEXT,
    broker_file_url TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    assigned_to INTEGER,
    closed_at TEXT,
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS deal_items (
    id {pk},
    deal_id INTEGER NOT NULL REFERENCES deals(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    due_date TEXT,
    done INTEGER NOT NULL DEFAULT 0,
    done_at TEXT,
    sort INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS incomes (
    id {pk},
    date TEXT NOT NULL,
    source TEXT DEFAULT '',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    deal_id INTEGER REFERENCES deals(id) ON DELETE SET NULL,
    notes TEXT DEFAULT '',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS expenses (
    id {pk},
    date TEXT NOT NULL,
    category TEXT DEFAULT 'Other',
    vendor TEXT DEFAULT '',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    notes TEXT DEFAULT '',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS mileage (
    id {pk},
    date TEXT NOT NULL,
    miles_tenths INTEGER NOT NULL DEFAULT 0,
    purpose TEXT DEFAULT '',
    lead_id INTEGER REFERENCES leads(id) ON DELETE SET NULL,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS content_items (
    id {pk},
    title TEXT NOT NULL,
    channel TEXT DEFAULT 'instagram',
    body TEXT DEFAULT '',
    scheduled_for TEXT,
    status TEXT DEFAULT 'idea',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS broadcasts (
    id {pk},
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    audience TEXT DEFAULT '',
    status TEXT DEFAULT 'sending',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS broadcast_recipients (
    id {pk},
    broadcast_id INTEGER NOT NULL REFERENCES broadcasts(id) ON DELETE CASCADE,
    lead_id INTEGER REFERENCES leads(id) ON DELETE CASCADE,
    status TEXT DEFAULT 'pending',
    detail TEXT DEFAULT '',
    sent_at TEXT
);
CREATE TABLE IF NOT EXISTS applications (
    id {pk},
    lead_id INTEGER REFERENCES leads(id) ON DELETE SET NULL,
    property_id INTEGER REFERENCES properties(id) ON DELETE SET NULL,
    status TEXT DEFAULT 'received',
    submitted_at TEXT,
    notes TEXT DEFAULT '',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS leases (
    id {pk},
    property_id INTEGER REFERENCES properties(id) ON DELETE SET NULL,
    tenant_lead_id INTEGER REFERENCES leads(id) ON DELETE SET NULL,
    landlord_lead_id INTEGER REFERENCES leads(id) ON DELETE SET NULL,
    start_date TEXT,
    end_date TEXT,
    rent INTEGER,
    deposit INTEGER,
    status TEXT DEFAULT 'active',
    notes TEXT DEFAULT '',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS users (
    id {pk},
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'agent',
    password_hash TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_users_email ON users(email)
"""

EXTRA_COLUMNS = {
    "tasks": {"deal_id": "INTEGER", "assigned_to": "INTEGER"},
    "appointments": {"property_id": "INTEGER"},
    "activities": {"user_id": "INTEGER"},
}

# Columns added after the first version. Added automatically to older databases.
LEAD_EXTRA_COLUMNS = {
    "roles": "TEXT DEFAULT ''",
    "next_follow_up": "TEXT",
    "birthday": "TEXT DEFAULT ''",
    "home_anniversary": "TEXT DEFAULT ''",
    "do_not_contact": "INTEGER DEFAULT 0",
    "has_agent": "INTEGER DEFAULT 0",
    "open_house_id": "INTEGER",
    "last_checkin_task_at": "TEXT",
    "assigned_to": "INTEGER",
}

DEFAULT_SETTINGS = {
    "agent_name": "",
    "agent_phone": "",
    "agent_email": "",
    "brokerage": "",
    "office_address": "",
    "timezone": "America/New_York",
    "send_hour": "10",
    "window_start": "9",
    "window_end": "20",
    "max_emails_per_day": "75",
    "max_sms_per_day": "40",
    "dry_run": "1",
    "smtp_host": "smtp.gmail.com",
    "smtp_port": "587",
    "smtp_user": "",
    "smtp_pass": "",
    "from_name": "",
    "imap_host": "imap.gmail.com",
    "imap_port": "993",
    "imap_user": "",
    "imap_pass": "",
    "twilio_sid": "",
    "twilio_token": "",
    "twilio_from": "",
    "app_password": "",
    "login_off": "1",  # 1 = no login screen (anyone with the link gets in)
    "last_reply_check": "",
    "last_engine_run": "",
    "last_nurture_date": "",
    "last_backup_at": "",
    "secret_key": "",
    # Florida licensing gate
    "license_number": "",
    "license_active": "0",
    # Nurture
    "checkin_days": "90",
    "anniversary_email": "1",
    "anniversary_subject": "Happy home anniversary, {first_name}!",
    "anniversary_body": "Hi {first_name},\n\nCan you believe it's been another year in your home at {address}? Happy home anniversary!\n\nIf you're ever curious what your home is worth today, or you have questions about anything real estate, I'm always happy to help.\n\n{agent_first}",
    # Weekly activity goals
    "goal_calls": "50",
    "goal_conversations": "15",
    "goal_appointments": "3",
    "goal_open_houses": "1",
    "goal_new_contacts": "25",
    "goal_analyses": "3",
    # Money (Phase 4)
    "tax_set_aside_pct": "30",
    "income_goal": "100000",
    "default_commission_pct": "3",
    "default_split_pct": "70",
    "default_fees": "0",
    "mileage_rate": "",
    # Team (Phase 7)
    "lead_routing": "owner",
    "last_routed_user": "",
}

SECRET_SETTINGS = ("smtp_pass", "imap_pass", "twilio_token")


def _fernet():
    key = os.environ.get("SECRET_KEY")
    if not key:
        return None
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        return None
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def _encrypt(v):
    f = _fernet()
    if not f or not v or v.startswith("enc:"):
        return v
    return "enc:" + f.encrypt(v.encode()).decode()


def _decrypt(v):
    if not v or not v.startswith("enc:"):
        return v
    f = _fernet()
    if not f:
        return ""
    try:
        return f.decrypt(v[4:].encode()).decode()
    except Exception:
        return ""


# ---------------------------------------------------------------- row type
class Row(dict):
    """A dict that can also be indexed by position, like sqlite3.Row."""

    __slots__ = ("_vals",)

    def __init__(self, names, values):
        super().__init__(zip(names, values))
        self._vals = list(values)

    def __getitem__(self, k):
        if isinstance(k, (int, slice)):
            return self._vals[k]
        return super().__getitem__(k)

    def __iter__(self):  # like sqlite3.Row: iterating gives values
        return iter(self._vals)


class Cursor:
    def __init__(self, cur, lastrowid=None):
        self._cur = cur
        self.lastrowid = lastrowid if lastrowid is not None else getattr(cur, "lastrowid", None)
        self.rowcount = cur.rowcount if cur is not None else 0

    def _wrap(self, r):
        if r is None:
            return None
        if isinstance(r, Row):
            return r
        names = [d[0] for d in self._cur.description]
        return Row(names, tuple(r))

    def fetchone(self):
        return self._wrap(self._cur.fetchone())

    def fetchall(self):
        return [self._wrap(r) for r in self._cur.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


# Tables with an auto-numbered id: on Postgres, inserts into these get "RETURNING id".
_INSERT_RE = re.compile(r"^\s*INSERT\s+INTO\s+(?!(settings|dnc_numbers|uploads)\b)\w+", re.I)


class Conn:
    """Wraps sqlite3 or psycopg so app code can use one SQL dialect."""

    def __init__(self):
        self.pg = IS_POSTGRES
        if self.pg:
            import psycopg
            self._c = psycopg.connect(database_url(), connect_timeout=15)
        else:
            os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
            self._c = sqlite3.connect(DB_PATH, timeout=30)
            self._c.execute("PRAGMA foreign_keys=ON")
            self._c.execute("PRAGMA journal_mode=WAL")

    def execute(self, sql, params=()):
        params = tuple(params or ())
        if not self.pg:
            cur = self._c.execute(sql, params)
            return Cursor(cur)
        q = sql.replace("%", "%%").replace("?", "%s") if params else sql
        returning = bool(_INSERT_RE.match(sql)) and "RETURNING" not in sql.upper()
        if returning:
            q = q.rstrip().rstrip(";") + " RETURNING id"
        cur = self._c.cursor()
        cur.execute(q, params if params else None)
        if returning:
            rid = cur.fetchone()[0]
            return Cursor(cur, lastrowid=rid)
        return Cursor(cur)

    def executescript(self, script):
        for stmt in [s.strip() for s in script.split(";") if s.strip()]:
            self.execute(stmt)

    def commit(self):
        self._c.commit()

    def rollback(self):
        self._c.rollback()

    def close(self):
        try:
            self._c.close()
        except Exception:
            pass

    # Cross-process lock so two runs never send the same message twice.
    def try_lock(self, key=4242):
        if not self.pg:
            return True
        r = self.execute("SELECT pg_try_advisory_lock(?)", (key,)).fetchone()
        self.commit()
        return bool(r[0])

    def unlock(self, key=4242):
        if self.pg:
            self.execute("SELECT pg_advisory_unlock(?)", (key,))
            self.commit()


def connect():
    return Conn()


def init():
    conn = connect()
    pk = "SERIAL PRIMARY KEY" if conn.pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    if conn.pg:  # several cloud instances can start at once; let one set up at a time
        conn.execute("SELECT pg_advisory_xact_lock(4244)")
    conn.executescript(SCHEMA.format(pk=pk))
    ensure_columns(conn, "leads", LEAD_EXTRA_COLUMNS)
    for table, cols in EXTRA_COLUMNS.items():
        ensure_columns(conn, table, cols)
    conn.execute("UPDATE leads SET roles=',' || lead_type || ',' WHERE roles IS NULL OR roles=''")
    conn.commit()
    s = get_settings(conn)
    if not s.get("secret_key"):
        set_settings(conn, {"secret_key": secrets.token_hex(32)})
    conn.commit()
    return conn


def ensure_columns(conn, table, columns):
    if conn.pg:
        for name, decl in columns.items():
            conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {decl}")
    else:
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, decl in columns.items():
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def get_settings(conn):
    out = dict(DEFAULT_SETTINGS)
    for row in conn.execute("SELECT key, value FROM settings").fetchall():
        out[row["key"]] = row["value"] if row["value"] is not None else ""
    for k in SECRET_SETTINGS:
        out[k] = _decrypt(out.get(k, ""))
    return out


def set_settings(conn, values):
    for k, v in values.items():
        if k in SECRET_SETTINGS:
            v = _encrypt("" if v is None else str(v))
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (k, "" if v is None else str(v)),
        )
    conn.commit()
