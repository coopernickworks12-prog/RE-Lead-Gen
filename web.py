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


# ---------------------------------------------------------------- team scoping (Phase 7)
def current_user():
    return getattr(g, "user", None)


def role():
    u = current_user()
    return u["role"] if u else "owner"


def is_owner():
    return role() == "owner"


def scope(alias="l", col="assigned_to"):
    """SQL + params limiting rows to the signed-in agent's own contacts/deals.
    Owners and assistants see everything."""
    u = current_user()
    if u and u["role"] == "agent":
        return f" AND {alias}.{col}=?", [u["id"]]
    return "", []


def can_see_lead(lead):
    u = current_user()
    if not u or u["role"] != "agent":
        return True
    return lead.get("assigned_to") == u["id"]


def now_iso():
    return iso(now_utc())
