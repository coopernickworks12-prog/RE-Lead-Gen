"""Florida + federal rules, in one place.

These checks are a safety net, not legal advice. Confirm anything you're
unsure about with your broker.
"""
import datetime as dt
import re

from util import UTC, iso, now_utc, tz_of

# Florida Telephone Solicitation Act: sales calls/texts only 8 a.m.-8 p.m. local
# time, and no more than 3 on the same subject to one person in 24 hours.
FL_EARLIEST_HOUR = 8
FL_LATEST_HOUR = 20
FL_MAX_ATTEMPTS_24H = 3


# ---------------------------------------------------------------- license gate
def license_problems(s):
    """What's missing before anything can go out to the public."""
    missing = []
    if not (s.get("agent_name") or "").strip():
        missing.append("your name")
    if not (s.get("brokerage") or "").strip():
        missing.append("your brokerage's licensed name")
    if not (s.get("license_number") or "").strip():
        missing.append("your license number")
    if not (s.get("office_address") or "").strip():
        missing.append("your brokerage's office address")
    return missing


def outreach_allowed(s):
    return s.get("license_active") == "1" and not license_problems(s)


# ---------------------------------------------------------------- calling hours
def window_hours(s):
    try:
        start = int(s.get("window_start") or 9)
        end = int(s.get("window_end") or 20)
    except ValueError:
        start, end = 9, 20
    start = max(FL_EARLIEST_HOUR, min(start, FL_LATEST_HOUR - 1))
    end = min(FL_LATEST_HOUR, max(end, start + 1))
    return start, end


def in_contact_window(s, when=None):
    start, end = window_hours(s)
    local = (when or now_utc()).astimezone(tz_of(s))
    return start <= local.hour < end


def next_window_open(s, when=None):
    start, end = window_hours(s)
    local = (when or now_utc()).astimezone(tz_of(s))
    if start <= local.hour < end:
        return None
    nxt = local.replace(hour=start, minute=0, second=0, microsecond=0)
    if local.hour >= end:
        nxt += dt.timedelta(days=1)
    return nxt.astimezone(UTC)


# ---------------------------------------------------------------- 3 attempts / 24h
def attempts_last_24h(conn, lead_id, when=None):
    """Phone calls you've logged plus texts sent to this person in the last 24 hours."""
    since = iso((when or now_utc()) - dt.timedelta(hours=24))
    texts = conn.execute(
        "SELECT created_at FROM messages WHERE lead_id=? AND channel='sms' AND direction='out' "
        "AND status IN ('sent','dry_run') AND created_at>=?",
        (lead_id, since),
    ).fetchall()
    calls = conn.execute(
        "SELECT created_at FROM activities WHERE lead_id=? AND kind='call' AND created_at>=?",
        (lead_id, since),
    ).fetchall()
    return sorted([r[0] for r in texts] + [r[0] for r in calls])


def attempts_ok(conn, lead_id, when=None):
    """(ok, next_allowed_time)."""
    times = attempts_last_24h(conn, lead_id, when)
    if len(times) < FL_MAX_ATTEMPTS_24H:
        return True, None
    oldest = dt.datetime.strptime(times[-FL_MAX_ATTEMPTS_24H], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    return False, oldest + dt.timedelta(hours=24, minutes=1)


# ---------------------------------------------------------------- fair housing
# Phrases that commonly raise fair-housing concerns in real estate advertising.
# (pattern, why, suggestion, level) — level "high" = likely a violation,
# "check" = depends on context.
_FH = [
    (r"\bno (kids|children|families)\b", "Excludes families with children (familial status)", "Describe the property, not who should live there", "high"),
    (r"\badults? only\b|\badult (community|building)\b", "Excludes families with children (familial status)", "Only allowed for qualifying 55+ housing", "high"),
    (r"\b(perfect|ideal|great) for (families|kids|couples|singles|retirees|seniors|students|young professionals|empty[- ]nesters|newlyweds)\b", "Describes the 'right' kind of buyer or renter", "Describe features instead (e.g. 'large fenced yard')", "high"),
    (r"\bfamily[- ]friendly\b|\bfamily neighborhood\b", "Suggests a preference for families", "Describe features instead", "check"),
    (r"\b(singles|couples|bachelors?) only\b|\bbachelor pad\b|\bgentleman'?s\b", "Suggests a preference by sex or familial status", "Describe the property instead", "high"),
    (r"\bempty[- ]nesters?\b|\bnewlyweds?\b|\bmature (person|couple|adults?)\b", "Suggests a preference by age or familial status", "Describe the property instead", "check"),
    (r"\b(christian|catholic|jewish|muslim|hindu|buddhist|mormon)s?\b", "Religion is a protected class", "Remove religious references about people or the area", "high"),
    (r"\b(white|black|hispanic|latino|latina|asian|african[- ]american|caucasian|ethnic|integrated|segregated|minority|minorities)\b(?! (granite|marble|quartz|cabinets?|appliances?|kitchen|trim|walls?|tile|fence|shutters?))", "Race, color or national origin is a protected class", "Remove references to the people or makeup of the area", "high"),
    (r"\benglish[- ]speaking\b|\bamericans? only\b|\bno (immigrants|foreigners)\b", "National origin is a protected class", "Remove", "high"),
    (r"\bno (wheelchairs?|disabled|handicapped)\b|\bable[- ]bodied\b|\bmentally ill\b|\bphysically fit\b", "Disability is a protected class", "Remove", "high"),
    (r"\bhandicap(ped)?\b", "Outdated wording around disability", "Use 'accessible' and describe the feature (e.g. 'no-step entry')", "check"),
    (r"\bno section 8\b|\bno vouchers\b", "Source of income is protected in some Florida counties and cities", "Check your local rules with your broker", "check"),
    (r"\bsafe (neighborhood|area|community)\b|\bexclusive (neighborhood|area|community)\b|\bdesirable (neighborhood|area)\b", "Can imply who lives there (steering)", "Share objective facts and let clients research", "check"),
    (r"\b(good|great|best|top) schools?\b|\bschool district\b", "Can lead to steering if used to describe people", "Name the assigned schools and point to official ratings", "check"),
    (r"\b(55|62)\+|\bseniors? only\b|\bsenior community\b|\bretirement community\b", "Only OK for communities that legally qualify as housing for older persons", "Confirm the community qualifies", "check"),
    (r"\bmaster (bedroom|suite|bath)\b", "Many MLSs now prefer neutral wording", "Use 'primary bedroom'", "check"),
]
_FH_RE = [(re.compile(p, re.I), why, tip, lvl) for p, why, tip, lvl in _FH]


def fair_housing_flags(text):
    out, seen = [], set()
    for rx, why, tip, lvl in _FH_RE:
        for m in rx.finditer(text or ""):
            phrase = m.group(0)
            if phrase.lower() in seen:
                continue
            seen.add(phrase.lower())
            out.append({"phrase": phrase, "why": why, "tip": tip, "level": lvl})
    return out
