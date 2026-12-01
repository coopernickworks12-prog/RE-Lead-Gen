"""Small helpers shared by the web routes (all phases)."""
import datetime as dt
import re

from flask import g

from util import iso, now_utc, tz_of


def commit():
    g.db.commit()


def local_today():
    return now_utc().astimezone(tz_of(g.s)).date()


def to_dollars(v):
    """'$350,000' -> 350000 (int) or None."""
    s = re.sub(r"[^\d.\-]", "", str(v or ""))
    if s in ("", "-", ".", "-."):
        return None
    try:
        return int(round(float(s)))
    except ValueError:
        return None


def to_cents(v):
    s = re.sub(r"[^\d.\-]", "", str(v or ""))
    if s in ("", "-", ".", "-."):
        return None
    try:
        return int(round(float(s) * 100))
    except ValueError:
        return None


def to_float(v):
    s = re.sub(r"[^\d.\-]", "", str(v or ""))
    if s in ("", "-", ".", "-."):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def to_date(v):
    v = (v or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return dt.datetime.strptime(v, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def add_days(date_str, days):
    if not date_str:
        return None
    d = dt.datetime.strptime(date_str[:10], "%Y-%m-%d").date() + dt.timedelta(days=days)
    return d.isoformat()


# ---------------------------------------------------------------- team scoping
# Thin wrappers kept for older code; the rules live in permissions.py.
def current_user():
    return getattr(g, "user", None)


def role():
    import permissions
    return permissions.current_role()


def is_owner():
    return role() == "owner"


def scope(alias="l", col="assigned_to"):
    """SQL + params limiting rows to what the signed-in person may see.
    alias 'd' means deals; anything else means contacts."""
    import permissions
    return permissions.deal_scope(alias) if alias == "d" else permissions.contact_scope(alias)


def can_see_lead(lead):
    import permissions
    if not lead:
        return False
    return permissions.can_see_contact(g.db, lead.get("id"))


def now_iso():
    return iso(now_utc())
