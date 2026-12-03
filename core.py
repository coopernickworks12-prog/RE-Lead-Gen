"""Lead management: create/merge leads, Do-Not-Call checks, scoring, sequence enrollment."""
import datetime as dt
import re

import scoring
from util import UTC, iso, normalize_phone, now_utc, parse_iso, to_int, tz_of

# A contact's main type decides which follow-up sequence they get. They can
# also carry other roles (an investor who is also a past client, etc.).
TYPES = [
    ("buyer", "Buyer"),
    ("seller", "Seller"),
    ("renter", "Renter"),
    ("landlord", "Landlord"),
    ("investor", "Investor"),
    ("past_client", "Past client"),
    ("sphere", "Sphere / friend"),
    ("referral_partner", "Referral partner"),
]
TYPE_LABELS = dict(TYPES)
# These get relationship check-ins instead of sales sequences.
NURTURE_TYPES = {"past_client", "sphere", "referral_partner"}

STATUSES = [
    ("new", "New"),
    ("contacting", "Contacting"),
    ("replied", "Replied"),
    ("hot", "Hot"),
    ("appointment", "Appointment set"),
    ("client", "Active client"),
    ("closed", "Closed"),
    ("dead", "Not interested"),
]
STATUS_LABELS = dict(STATUSES)
# Automated follow-up stops once a lead reaches any of these.
STOP_STATUSES = {"replied", "hot", "appointment", "client", "closed", "dead"}

SOURCES = [
    ("expired", "Expired listing", "seller"),
    ("investor_list", "Investor list / meetup", "investor"),
    ("rental_portal", "Rental site (Zillow Rentals, etc.)", "renter"),
    ("fsbo", "For sale by owner", "seller"),
    ("absentee", "Absentee owner", "seller"),
    ("longtime", "Long-time owner", "seller"),
    ("equity", "High equity", "seller"),
    ("preforeclosure", "Pre-foreclosure", "seller"),
    ("website", "My website / capture form", "both"),
    ("zillow", "Zillow", "both"),
    ("realtor", "Realtor.com", "both"),
    ("facebook", "Facebook / Instagram ad", "both"),
    ("referral", "Referral", "both"),
    ("open_house", "Open house", "both"),
    ("sign_call", "Sign call", "buyer"),
    ("sphere", "Sphere / past client", "both"),
    ("homes", "Homes.com", "both"),
    ("voice_agent", "AI receptionist / phone call", "both"),
    ("call_in", "Called in", "both"),
    ("text_in", "Texted in", "both"),
    ("api", "Other app (webhook)", "both"),
    ("manual", "Other", "both"),
]
SOURCE_LABELS = {k: v for k, v, _ in SOURCES}
# Sources where the person reached out to you (or already knows you).
INBOUND_SOURCES = {"website", "zillow", "realtor", "facebook", "referral", "open_house", "sign_call", "sphere", "rental_portal",
                   "homes", "voice_agent", "call_in", "text_in", "api"}

TEXT_FIELDS = ["first_name", "last_name", "email", "phone", "address", "city", "state", "zip", "area", "notes"]
INT_FIELDS = ["price_min", "price_max", "timeframe_months", "years_owned", "equity_pct", "open_house_id"]
BOOL_FIELDS = ["preapproved", "absentee", "inbound", "sms_consent", "do_not_contact", "has_agent"]
DATE_FIELDS = ["next_follow_up", "home_anniversary"]


def _parse_date(v):
    """Accept 2026-05-14, 5/14/2026, 05/14/26 -> '2026-05-14' (or '' if unreadable)."""
    v = (v or "").strip()
    if not v:
        return ""
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y"):
        try:
            return dt.datetime.strptime(v, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return ""


def _parse_birthday(v):
    """Store birthdays as MM-DD (year not needed)."""
    v = (v or "").strip()
    if not v:
        return ""
    full = _parse_date(v)
    if full:
        return full[5:]
    m = re.match(r"^(\d{1,2})[/-](\d{1,2})$", v)
    if m and 1 <= int(m.group(1)) <= 12 and 1 <= int(m.group(2)) <= 31:
        return f"{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return ""


def roles_of(lead):
    return [r for r in (lead.get("roles") or "").split(",") if r]


def roles_str(roles):
    clean = [r for r in dict.fromkeys(roles) if r in TYPE_LABELS]
    return "," + ",".join(clean) + "," if clean else ""

SMS_CONSENT_TEXT = (
    "By checking this box, I agree to receive text messages from {agent_name}{brokerage_part} "
    "about real estate at the number provided. Message frequency varies. Msg & data rates may apply. "
    "Reply STOP to opt out, HELP for help. Consent is not a condition of any purchase."
)


def consent_text(s):
    b = s.get("brokerage")
    return SMS_CONSENT_TEXT.format(
        agent_name=s.get("agent_name") or "the agent",
        brokerage_part=f" with {b}" if b else "",
    )


# ---------------------------------------------------------------- activity log
def _current_user_id():
    try:
        from flask import g, has_request_context
        if has_request_context() and getattr(g, "user", None):
            return g.user["id"]
    except Exception:  # noqa: BLE001
        pass
    return None


# Timeline entries written by the follow-up engine rather than a person.
AUTOMATION_KINDS = {"sequence", "error", "nurture", "checkin", "reply"}


def actor_label():
    """Who is acting right now, in words, for the timeline."""
    try:
        from flask import g, has_request_context
        if not has_request_context():
            return "Automation"
        if getattr(g, "actor_override", None):
            return g.actor_override
        u = getattr(g, "user", None)
        if u:
            return u.get("name") or u.get("email") or f"User {u['id']}"
        if getattr(g, "owner_session", False):
            return "Owner"
        return "Website form"
    except Exception:  # noqa: BLE001
        return ""


def log(conn, lead_id, kind, detail=""):
    actor = "Automation" if kind in AUTOMATION_KINDS else actor_label()
    if kind == "call" and not detail.startswith("Missed call"):
        import speed
        speed.mark_human_contact(conn, lead_id, actor)  # a logged phone call is human contact
    conn.execute(
        "INSERT INTO activities(lead_id, kind, detail, created_at, user_id, actor) VALUES(?,?,?,?,?,?)",
        (lead_id, kind, detail, iso(now_utc()), _current_user_id(), actor),
    )


def add_task(conn, lead_id, title, due=None):
    conn.execute(
        "INSERT INTO tasks(lead_id, title, due_at, created_at) VALUES(?,?,?,?)",
        (lead_id, title, iso(due or now_utc()), iso(now_utc())),
    )


# ---------------------------------------------------------------- normalizing
def clean_lead_data(raw):
    """Turn form/CSV values into typed lead fields. Unknown keys are ignored."""
    d = {}
    for f in TEXT_FIELDS:
        if f in raw and raw[f] is not None:
            d[f] = str(raw[f]).strip()
    for f in ("first_name", "last_name", "city"):
        if d.get(f) and d[f].isupper():  # "JOHN" from county records -> "John"
            d[f] = d[f].title()
    if "email" in d:
        d["email"] = d["email"].lower()
        if "@" not in d["email"]:
            d["email"] = ""
    if "phone" in d:
        d["phone"] = normalize_phone(d["phone"])
    if "state" in d:
        d["state"] = d["state"].upper()[:2] if len(d["state"]) <= 3 else d["state"]
    for f in INT_FIELDS:
        if f in raw:
            d[f] = to_int(raw[f])
    for f in BOOL_FIELDS:
        if f in raw:
            v = raw[f]
            d[f] = 1 if str(v).strip().lower() in ("1", "true", "yes", "y", "on", "x") else 0
    for f in DATE_FIELDS:
        if f in raw:
            d[f] = _parse_date(raw[f]) or None
    if "birthday" in raw:
        d["birthday"] = _parse_birthday(raw["birthday"])
    if raw.get("lead_type") in TYPE_LABELS:
        d["lead_type"] = raw["lead_type"]
    if "roles" in raw:
        r = raw["roles"]
        r = r if isinstance(r, (list, tuple)) else str(r).replace(";", ",").split(",")
        d["roles"] = [x.strip() for x in r if x.strip()]
    if raw.get("source") in SOURCE_LABELS:
        d["source"] = raw["source"]
    if raw.get("status") in STATUS_LABELS:
        d["status"] = raw["status"]
    return d


# ---------------------------------------------------------------- DNC
def is_dnc(conn, phone):
    if not phone:
        return False
    return conn.execute("SELECT 1 FROM dnc_numbers WHERE phone=?", (phone,)).fetchone() is not None


def load_dnc(conn, text):
    """Accepts one number per line, including the FTC format '201,5551234'."""
    added = 0
    for line in text.splitlines():
        p = normalize_phone(line)
        if p:
            cur = conn.execute("INSERT INTO dnc_numbers(phone) VALUES(?) ON CONFLICT DO NOTHING", (p,))
            added += cur.rowcount
    conn.execute(
        "UPDATE leads SET dnc = CASE WHEN phone IN (SELECT phone FROM dnc_numbers) THEN 1 ELSE 0 END"
    )
    conn.commit()
    return added


# ---------------------------------------------------------------- leads
def get_lead(conn, lead_id):
    row = conn.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
    return dict(row) if row else None


def find_duplicate(conn, d):
    if d.get("email"):
        r = conn.execute("SELECT id FROM leads WHERE lower(email)=?", (d["email"].lower(),)).fetchone()
        if r:
            return r["id"]
    if d.get("phone"):
        r = conn.execute("SELECT id FROM leads WHERE phone=?", (d["phone"],)).fetchone()
        if r:
            return r["id"]
    if d.get("address") and d.get("zip"):
        r = conn.execute(
            "SELECT id FROM leads WHERE lower(address)=? AND zip=?",
            (d["address"].lower(), d["zip"]),
        ).fetchone()
        if r:
            return r["id"]
    return None


def rescore(conn, lead_id):
    lead = get_lead(conn, lead_id)
    if lead:
        score, _ = scoring.explain(lead, scoring.facts_for(conn, [lead_id]).get(lead_id), scoring.load_weights(conn))
        conn.execute("UPDATE leads SET score=? WHERE id=?", (score, lead_id))


def rescore_all(conn):
    """Recalculate every score with a handful of queries (recency changes daily)."""
    weights = scoring.load_weights(conn)
    facts = scoring.facts_for(conn)
    n = 0
    for lead in conn.execute("SELECT * FROM leads").fetchall():
        lead = dict(lead)
        score, _ = scoring.explain(lead, facts.get(lead["id"]), weights)
        if score != lead["score"]:
            conn.execute("UPDATE leads SET score=? WHERE id=?", (score, lead["id"]))
            n += 1
    conn.commit()
    return n


def update_lead(conn, lead_id, d):
    if not d:
        return
    d = dict(d)
    if isinstance(d.get("roles"), list):
        cur = get_lead(conn, lead_id) or {}
        d["roles"] = roles_str([d.get("lead_type") or cur.get("lead_type"), *d["roles"]])
    d["updated_at"] = iso(now_utc())
    if "phone" in d:
        d["dnc"] = 1 if is_dnc(conn, d["phone"]) else 0
    if d.get("sms_consent") == 1:
        cur = get_lead(conn, lead_id)
        if cur and not cur["sms_consent"]:
            d["sms_consent_at"] = iso(now_utc())
    cols = ", ".join(f"{k}=?" for k in d)
    conn.execute(f"UPDATE leads SET {cols} WHERE id=?", (*d.values(), lead_id))
    rescore(conn, lead_id)


def upsert_lead(conn, raw, defaults=None):
    """Create a lead, or merge into an existing one (matched by email, phone,
    or address+zip). Returns (lead_id, created)."""
    d = clean_lead_data(raw)
    for k, v in (defaults or {}).items():
        if d.get(k) in (None, ""):
            d[k] = v
    d.setdefault("lead_type", "seller")
    d.setdefault("source", "manual")
    d["roles"] = roles_str([d["lead_type"], *(d.get("roles") or [])])
    if "inbound" not in d or d["inbound"] is None:
        d["inbound"] = 1 if d["source"] in INBOUND_SOURCES else 0

    existing_id = find_duplicate(conn, d)
    now = iso(now_utc())
    if existing_id:
        cur = get_lead(conn, existing_id)
        patch = {}
        merged_roles = roles_str(roles_of(cur) + roles_of(d))
        if merged_roles != (cur.get("roles") or ""):
            patch["roles"] = merged_roles
        for k, v in d.items():
            if k in ("lead_type", "source", "status", "roles"):
                continue
            if k in BOOL_FIELDS:
                if v and not cur.get(k):
                    patch[k] = 1
            elif v not in (None, "") and cur.get(k) in (None, ""):
                patch[k] = v
        if patch:
            update_lead(conn, existing_id, patch)
            log(conn, existing_id, "merged", "Updated from a duplicate record: " + ", ".join(sorted(patch)))
        return existing_id, False

    d["created_at"] = now
    d["updated_at"] = now
    d["dnc"] = 1 if is_dnc(conn, d.get("phone")) else 0
    if d.get("sms_consent"):
        d["sms_consent_at"] = now
    cols = ", ".join(d)
    qs = ", ".join("?" for _ in d)
    cur = conn.execute(f"INSERT INTO leads({cols}) VALUES({qs})", tuple(d.values()))
    lead_id = cur.lastrowid
    rescore(conn, lead_id)
    log(conn, lead_id, "created", f"Lead added ({SOURCE_LABELS.get(d['source'], d['source'])})")
    return lead_id, True


def set_do_not_contact(conn, lead_id, why="Marked do not contact"):
    """Stops every channel: email, texts, call tasks and automation."""
    lead = get_lead(conn, lead_id)
    if not lead:
        return
    conn.execute(
        "UPDATE leads SET do_not_contact=1, opted_out_email=1, opted_out_sms=1, next_action_at=NULL, updated_at=? WHERE id=?",
        (iso(now_utc()), lead_id),
    )
    if lead["phone"]:
        conn.execute("INSERT INTO dnc_numbers(phone) VALUES(?) ON CONFLICT DO NOTHING", (lead["phone"],))
        conn.execute("UPDATE leads SET dnc=1 WHERE phone=?", (lead["phone"],))
    conn.execute("UPDATE tasks SET done=1, done_at=?, outcome='Cancelled: do not contact' WHERE lead_id=? AND done=0",
                 (iso(now_utc()), lead_id))
    log(conn, lead_id, "opt_out", why + ". All email, texts, calls and automation are off.")


def set_status(conn, lead_id, status, note=""):
    lead = get_lead(conn, lead_id)
    if not lead or status not in STATUS_LABELS or lead["status"] == status:
        return
    conn.execute(
        "UPDATE leads SET status=?, updated_at=? WHERE id=?", (status, iso(now_utc()), lead_id)
    )
    detail = f"{STATUS_LABELS.get(lead['status'], lead['status'])} → {STATUS_LABELS[status]}"
    if note:
        detail += f" ({note})"
    log(conn, lead_id, "status", detail)
    if status in STOP_STATUSES and lead["next_action_at"]:
        conn.execute("UPDATE leads SET next_action_at=NULL WHERE id=?", (lead_id,))
        log(conn, lead_id, "sequence", "Automated follow-up paused because status changed")
    import crm
    crm.advance_for_status(conn, lead_id, status)
    rescore(conn, lead_id)


# ---------------------------------------------------------------- sequences
def _audience_ok(seq, lead):
    a = seq["audience"]
    return a == "any" or (a == "inbound" and lead["inbound"]) or (a == "cold" and not lead["inbound"])


def pick_sequence(conn, lead):
    if lead["lead_type"] in NURTURE_TYPES or lead.get("do_not_contact") or lead.get("has_agent"):
        return None
    seqs = [dict(r) for r in conn.execute(
        "SELECT * FROM sequences WHERE active=1 AND lead_type=? ORDER BY id", (lead["lead_type"],)
    )]
    seqs = [s for s in seqs if _audience_ok(s, lead)]
    # Most specific match wins: a sequence made only for open houses beats a
    # general one that also lists open houses.
    exact = [s for s in seqs if lead["source"] in [x.strip() for x in s["sources"].split(",")]]
    if exact:
        exact.sort(key=lambda s: (len(s["sources"].split(",")), s["id"]))
        return exact[0]["id"]
    for s in seqs:
        if "*" in [x.strip() for x in s["sources"].split(",")]:
            return s["id"]
    return None


def get_steps(conn, seq_id):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM sequence_steps WHERE sequence_id=? ORDER BY step_order, id", (seq_id,)
    )]


def step_time(s, enrolled_at, day_offset):
    """Day 0 runs right away; later days run at the agent's send hour, local time."""
    if not day_offset:
        return enrolled_at
    tz = tz_of(s)
    local = enrolled_at.astimezone(tz) + dt.timedelta(days=int(day_offset))
    try:
        hour = int(s.get("send_hour") or 10)
    except ValueError:
        hour = 10
    local = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    return local.astimezone(UTC)


def enroll(conn, s, lead_id, seq_id=None):
    lead = get_lead(conn, lead_id)
    if not lead:
        return None
    if seq_id is None:
        seq_id = pick_sequence(conn, lead)
    if not seq_id:
        return None
    steps = get_steps(conn, seq_id)
    if not steps:
        return None
    now = now_utc()
    first = step_time(s, now, steps[0]["day_offset"])
    conn.execute(
        "UPDATE leads SET sequence_id=?, sequence_step=0, enrolled_at=?, next_action_at=?, updated_at=? WHERE id=?",
        (seq_id, iso(now), iso(first), iso(now), lead_id),
    )
    name = conn.execute("SELECT name FROM sequences WHERE id=?", (seq_id,)).fetchone()["name"]
    log(conn, lead_id, "sequence", f"Started sequence: {name}")
    return seq_id


def stop_sequence(conn, lead_id, reason="Stopped manually"):
    conn.execute("UPDATE leads SET next_action_at=NULL WHERE id=?", (lead_id,))
    log(conn, lead_id, "sequence", reason)


def next_time_after(conn, s, lead, steps, new_idx):
    enrolled = parse_iso(lead["enrolled_at"]) or now_utc()
    t = step_time(s, enrolled, steps[new_idx]["day_offset"])
    return max(t, now_utc())


# ---------------------------------------------------------------- properties (Phase 2+)
PROPERTY_TEXT = ["address", "city", "state", "zip", "property_type", "mls_number", "photo_url", "highlights", "pets", "notes", "available_date"]
PROPERTY_INT = ["beds", "sqft", "year_built", "list_price", "rent", "landlord_lead_id"]


def clean_property(raw):
    d = {}
    for f in PROPERTY_TEXT:
        if f in raw and raw[f] is not None:
            d[f] = str(raw[f]).strip()
    for f in PROPERTY_INT:
        if f in raw:
            d[f] = to_int(raw[f])
    if "baths" in raw:
        try:
            d["baths"] = float(str(raw["baths"]).strip()) if str(raw["baths"]).strip() else None
        except ValueError:
            d["baths"] = None
    for f in ("for_rent", "own_rental"):
        if f in raw:
            d[f] = 1 if str(raw[f]).lower() in ("1", "on", "true", "yes") else 0
    if d.get("available_date"):
        d["available_date"] = _parse_date(d["available_date"]) or None
    if d.get("state"):
        d["state"] = d["state"].upper()[:2]
    return d


def find_property(conn, address, zip_code=""):
    if not address:
        return None
    if zip_code:
        r = conn.execute("SELECT id FROM properties WHERE lower(address)=? AND zip=?",
                         (address.strip().lower(), zip_code.strip())).fetchone()
    else:
        r = conn.execute("SELECT id FROM properties WHERE lower(address)=?", (address.strip().lower(),)).fetchone()
    return r["id"] if r else None


def upsert_property(conn, raw):
    """Create or update a property matched by address (+ ZIP). Returns its id, or None without an address."""
    d = clean_property(raw)
    if not d.get("address"):
        return None
    pid = find_property(conn, d["address"], d.get("zip", ""))
    now = iso(now_utc())
    if pid:
        patch = {k: v for k, v in d.items() if v not in (None, "")}
        if patch:
            patch["updated_at"] = now
            cols = ", ".join(f"{k}=?" for k in patch)
            conn.execute(f"UPDATE properties SET {cols} WHERE id=?", (*patch.values(), pid))
        return pid
    d["created_at"] = d["updated_at"] = now
    cols = ", ".join(d)
    cur = conn.execute(f"INSERT INTO properties({cols}) VALUES({', '.join('?' for _ in d)})", tuple(d.values()))
    return cur.lastrowid


def get_property(conn, pid):
    r = conn.execute("SELECT * FROM properties WHERE id=?", (pid,)).fetchone()
    return dict(r) if r else None
