"""Who can do what. One place for every role, permission and record filter.

Three layers, all enforced on the server:

1. ENDPOINT_PERMISSIONS: every page and form is mapped to the permission it
   needs. A page that is not in this map is refused for everyone (fail closed),
   and a test checks that every registered page is mapped.
2. Record filters (contact_scope, deal_scope, property_scope, analysis_scope):
   SQL added to queries so a list only shows the records a person may see.
3. can_see_* checks: used before showing or changing one record by its ID, so
   changing a number in the address bar or in a hand-made form post does nothing.

Role keys are stored in users.role. "assistant" is the key for Administrator:
it is kept from earlier versions so older copies of the app still recognize it.
"""
from flask import g, session

import db

# ---------------------------------------------------------------- roles
ROLES = [
    ("owner", "Owner / Broker"),
    ("assistant", "Administrator"),
    ("agent", "Agent"),
    ("tc", "Transaction coordinator"),
    ("marketing", "Marketing assistant"),
    ("property_manager", "Property manager"),
    ("investment_manager", "Investment manager"),
]
ROLE_LABELS = dict(ROLES)
ROLE_KEYS = set(ROLE_LABELS)
# Roles that versions before Phase 1 understood. Older code gives any role it
# doesn't know full access, so the newer roles can't be handed out while an
# older version shares the same database (see phase7_team).
LEGACY_ROLES = {"owner", "assistant", "agent"}

ALL = set(ROLE_KEYS)
STAFF = {"owner", "assistant"}  # see every agency record

# ---------------------------------------------------------------- permission matrix
# Rows that a role "has" are still filtered by the record scopes below
# (an agent with contacts.view only sees their own contacts).
MATRIX = {
    "dashboard.view": ALL,
    # contacts / CRM
    "contacts.view": STAFF | {"agent", "tc", "property_manager"},
    "contacts.create": STAFF | {"agent", "property_manager"},
    "contacts.edit": STAFF | {"agent", "property_manager"},
    "contacts.note": STAFF | {"agent", "tc", "property_manager"},  # notes, call logs, tasks
    "contacts.assign": STAFF,
    "contacts.delete": STAFF,
    "contacts.import": STAFF | {"agent"},
    "contacts.export": {"owner"},
    # communication
    "messages.send": STAFF | {"agent", "property_manager"},
    "outreach.run": STAFF | {"agent"},
    "sequences.view": STAFF | {"agent", "marketing"},
    "sequences.edit": STAFF,
    "broadcasts.send": STAFF | {"marketing"},
    # marketing and open houses
    "marketing.view": STAFF | {"agent", "marketing"},
    "marketing.edit": STAFF | {"agent", "marketing"},
    "open_houses.view": STAFF | {"agent"},
    "open_houses.edit": STAFF | {"agent"},
    # properties and analyses
    "properties.view": STAFF | {"agent", "tc", "marketing", "property_manager", "investment_manager"},
    "properties.edit": STAFF | {"agent", "property_manager", "investment_manager"},
    "properties.delete": STAFF,
    "analyses.view": STAFF | {"agent", "investment_manager"},
    "analyses.edit": STAFF | {"agent", "investment_manager"},
    # transactions
    "deals.view": STAFF | {"agent", "tc"},
    "deals.create": STAFF | {"agent"},
    "deals.edit": STAFF | {"agent", "tc"},
    "deals.financials": STAFF | {"agent"},  # commission, split and fee fields
    "deals.delete": STAFF,
    "deals.assign": STAFF,  # agent and transaction coordinator
    # rentals
    "rentals.view": STAFF | {"agent", "property_manager"},
    "rentals.edit": STAFF | {"agent", "property_manager"},
    # business / system (owner only unless listed)
    "finance.view": {"owner"},
    "finance.edit": {"owner"},
    "finance.export": {"owner"},
    "settings.manage": {"owner"},
    "team.view": STAFF,
    "team.manage": {"owner"},
    "backups.download": {"owner"},
    "audit.view": {"owner"},
}
PERMISSIONS = set(MATRIX)

# ---------------------------------------------------------------- pages
# Anyone, signed in or not.
PUBLIC_ENDPOINTS = {"login", "logout", "capture", "static", "cron", "open_house_signin", "open_house_qr",
                    # machine endpoints: each checks its own API key or Twilio signature
                    "api_leads", "api_check", "twilio_sms", "twilio_voice", "twilio_voice_after"}
# Any signed-in person, whatever their role.
SIGNED_IN_ENDPOINTS = {"account_password"}

# endpoint -> permission, or (permission for GET, permission for POST)
ENDPOINT_PERMISSIONS = {
    "dashboard": "dashboard.view",
    "run_now": "outreach.run",
    "check_replies_now": "outreach.run",
    # contacts
    "leads": "contacts.view",
    "leads_bulk": "contacts.edit",
    "lead_new": "contacts.create",
    "lead_detail": "contacts.view",
    "lead_edit": ("contacts.edit", "contacts.edit"),
    "lead_action": "contacts.note",  # each action re-checks a stricter permission
    "appointment_update": "contacts.note",
    "export_csv": "contacts.export",
    "backup_zip": "backups.download",
    "import_leads": "contacts.import",
    "import_confirm": "contacts.import",
    "tasks": "contacts.view",
    "task_done": "contacts.note",
    "task_add": "contacts.note",
    "inbox": "contacts.view",
    # outreach
    "sequences": "sequences.view",
    "sequence_new": "sequences.edit",
    "sequence_edit": ("sequences.view", "sequences.edit"),
    # system
    "settings": "settings.manage",
    "team": ("team.view", "team.manage"),
    "audit_log": "audit.view",
    # open houses
    "open_houses": ("open_houses.view", "open_houses.edit"),
    "open_house_detail": ("open_houses.view", "open_houses.edit"),
    # analyzer and properties
    "analyzer_list": "analyses.view",
    "analyzer_new": ("analyses.edit", "analyses.edit"),
    "analyzer_edit": ("analyses.view", "analyses.edit"),
    "analyzer_summary": "analyses.view",
    "properties": ("properties.view", "properties.edit"),
    "property_detail": ("properties.view", "properties.edit"),
    # pipeline
    "pipeline": "deals.view",
    "deal_new": ("deals.create", "deals.create"),
    "deal_detail": ("deals.view", "deals.edit"),
    # money
    "money": ("finance.view", "finance.edit"),
    "money_export": "finance.export",
    # marketing
    "marketing": ("marketing.view", "marketing.edit"),
    "fair_housing_check": ("marketing.view", "marketing.view"),
    "market_update": ("marketing.view", "marketing.view"),  # sending re-checks broadcasts.send
    "flyer": "properties.view",
    # Phase 2: CRM
    "search": "dashboard.view",  # results are filtered per type
    "lead_pipeline": "contacts.view",
    "lead_pipeline_move": "contacts.edit",
    "lead_pipeline_quick": "contacts.note",  # assigning re-checks contacts.assign
    "lead_stages": ("settings.manage", "settings.manage"),
    "duplicates": "contacts.delete",  # merging removes a record
    "dismiss_duplicate": "contacts.delete",
    "merge_contacts": ("contacts.delete", "contacts.delete"),
    "score_settings": ("settings.manage", "settings.manage"),
    "speed_settings": ("settings.manage", "settings.manage"),
    "dashboard_widgets": "dashboard.view",
    # rentals
    "rentals": ("rentals.view", "rentals.edit"),
    "rental_detail": ("rentals.view", "rentals.edit"),
}


# ---------------------------------------------------------------- who is signed in
def current_role():
    """The signed-in person's role, or None for an anonymous visitor."""
    u = getattr(g, "user", None)
    if u:
        return u["role"] if u["role"] in ROLE_KEYS else None
    if getattr(g, "owner_session", False):
        return "owner"
    return None


def current_user_id():
    u = getattr(g, "user", None)
    return u["id"] if u else None


_CURRENT = object()


def can(permission, role=_CURRENT):
    """Does the signed-in person (or the given role; None = anonymous) have this permission?"""
    if permission not in PERMISSIONS:
        raise KeyError(f"unknown permission {permission!r}")
    if role is _CURRENT:
        role = current_role()
    return role in MATRIX[permission]


def endpoint_permission(endpoint, method="GET"):
    p = ENDPOINT_PERMISSIONS.get(endpoint)
    if isinstance(p, tuple):
        return p[1] if method not in ("GET", "HEAD", "OPTIONS") else p[0]
    return p


def endpoint_allowed(endpoint, method="GET", role=_CURRENT):
    """Fail closed: a page that isn't mapped is refused."""
    if endpoint in PUBLIC_ENDPOINTS:
        return True
    if role is _CURRENT:
        role = current_role()
    if role is None:
        return False
    if endpoint in SIGNED_IN_ENDPOINTS:
        return True
    perm = endpoint_permission(endpoint, method)
    return bool(perm) and can(perm, role)


# ---------------------------------------------------------------- record filters
NONE = (" AND 1=0", [])
EVERYTHING = ("", [])


def contact_scope(alias="l"):
    """SQL (starting with ' AND') limiting a query to contacts the person may see."""
    role, uid = current_role(), current_user_id()
    if role in STAFF:
        return EVERYTHING
    if role == "agent":
        return f" AND {alias}.assigned_to=?", [uid]
    if role == "tc":
        return (f" AND {alias}.id IN (SELECT lead_id FROM deals WHERE coordinator_id=? AND lead_id IS NOT NULL)", [uid])
    if role == "property_manager":
        return (f" AND ({alias}.assigned_to=? OR {alias}.lead_type IN ('renter','landlord') "
                f"OR {alias}.id IN (SELECT tenant_lead_id FROM leases WHERE tenant_lead_id IS NOT NULL) "
                f"OR {alias}.id IN (SELECT landlord_lead_id FROM leases WHERE landlord_lead_id IS NOT NULL) "
                f"OR {alias}.id IN (SELECT lead_id FROM applications WHERE lead_id IS NOT NULL) "
                f"OR {alias}.id IN (SELECT landlord_lead_id FROM properties WHERE landlord_lead_id IS NOT NULL))", [uid])
    return NONE


def deal_scope(alias="d"):
    role, uid = current_role(), current_user_id()
    if role in STAFF:
        return EVERYTHING
    if role == "agent":
        return f" AND {alias}.assigned_to=?", [uid]
    if role == "tc":
        return f" AND {alias}.coordinator_id=?", [uid]
    return NONE


def property_scope(alias="p"):
    role, uid = current_role(), current_user_id()
    if role in STAFF or role in ("property_manager", "investment_manager"):
        return EVERYTHING
    if role == "agent":
        return (f" AND ({alias}.created_by=? "
                f"OR {alias}.id IN (SELECT property_id FROM deals WHERE assigned_to=? AND property_id IS NOT NULL) "
                f"OR {alias}.id IN (SELECT a.property_id FROM analyses a WHERE a.property_id IS NOT NULL AND "
                f"(a.created_by=? OR a.lead_id IN (SELECT id FROM leads WHERE assigned_to=?))) "
                f"OR ({alias}.for_rent=1 AND COALESCE({alias}.own_rental,0)=0))", [uid, uid, uid, uid])
    if role == "tc":
        return f" AND {alias}.id IN (SELECT property_id FROM deals WHERE coordinator_id=? AND property_id IS NOT NULL)", [uid]
    if role == "marketing":  # agency listings, never the owner's own rentals
        return f" AND COALESCE({alias}.own_rental,0)=0", []
    return NONE


def analysis_scope(alias="a"):
    role, uid = current_role(), current_user_id()
    if role in STAFF or role == "investment_manager":
        return EVERYTHING
    if role == "agent":
        return f" AND ({alias}.created_by=? OR {alias}.lead_id IN (SELECT id FROM leads WHERE assigned_to=?))", [uid, uid]
    return NONE


def _visible(conn, table, alias, scope_fn, row_id):
    if row_id is None:
        return False
    sc, sp = scope_fn(alias)
    return conn.execute(f"SELECT 1 FROM {table} {alias} WHERE {alias}.id=?{sc}", (row_id, *sp)).fetchone() is not None


def can_see_contact(conn, lead_id):
    return _visible(conn, "leads", "l", contact_scope, lead_id)


def can_see_deal(conn, deal_id):
    return _visible(conn, "deals", "d", deal_scope, deal_id)


def can_see_property(conn, pid):
    return _visible(conn, "properties", "p", property_scope, pid)


def can_see_analysis(conn, aid):
    return _visible(conn, "analyses", "a", analysis_scope, aid)


def sees_all_contacts():
    return contact_scope() == EVERYTHING


def visible_contact_ids_sql(alias="l"):
    """('SELECT l.id FROM leads l WHERE 1=1 ...', params) for use inside IN (...)."""
    sc, sp = contact_scope(alias)
    return f"SELECT {alias}.id FROM leads {alias} WHERE 1=1{sc}", sp


def safe_property_upsert(conn, raw):
    """core.upsert_property, but never changes a property the person can't see.
    Returns the property id, or None if nothing was saved or linked."""
    import core
    d = core.clean_property(raw)
    if not d.get("address"):
        return None
    existing = core.find_property(conn, d["address"], d.get("zip", ""))
    if existing and not can_see_property(conn, existing):
        return None
    pid = core.upsert_property(conn, raw)
    if pid and not existing and current_user_id():
        conn.execute("UPDATE properties SET created_by=? WHERE id=?", (current_user_id(), pid))
    return pid


def session_is_owner_login():
    return bool(session.get("owner"))


def assignable_roles(on_preview):
    """Roles the owner may hand out right now."""
    keys = [k for k, _ in ROLES]
    if on_preview:  # older live code shares this database; it only knows the legacy roles
        keys = [k for k in keys if k in LEGACY_ROLES]
    return [(k, ROLE_LABELS[k]) for k in keys]


def is_preview_deployment():
    import os
    return db.HOSTED and os.environ.get("VERCEL_ENV") == "preview"
