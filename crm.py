"""Phase 2 CRM: the lead pipeline (prospects, separate from deals), global
search, duplicate review and merging, and per-person preferences.

A prospect (a contact moving through the lead pipeline) and a transaction (a
deal in Pipeline) are different records on purpose: one person can have many
deals over the years, and a lead can be lost without any deal existing.
"""
import re

from flask import g

from util import iso, now_utc

# ---------------------------------------------------------------- lead pipeline
# Outreach status changes move a lead forward automatically (never backward).
STATUS_TO_STAGE = {"contacting": "contact_attempted", "replied": "engaged", "hot": "qualified",
                   "appointment": "appointment_scheduled", "client": "active_client", "closed": "closed_won",
                   "dead": "lost"}


def stages(conn, active_only=True):
    q = "SELECT * FROM lead_stages" + (" WHERE active=1" if active_only else "") + " ORDER BY sort, id"
    return [dict(r) for r in conn.execute(q).fetchall()]


def stage_map(conn):
    return {s["key"]: s for s in stages(conn, active_only=False)}


def move_stage(conn, lead_id, to_key, note="", user_id=None):
    """Move a lead to a pipeline stage, recording history. Returns True if it moved."""
    import core
    smap = stage_map(conn)
    if to_key not in smap:
        return False
    lead = conn.execute("SELECT pipeline_stage, pipeline_furthest FROM leads WHERE id=?", (lead_id,)).fetchone()
    if not lead or lead["pipeline_stage"] == to_key:
        return False
    st = smap[to_key]
    furthest = lead["pipeline_furthest"] or 0
    if st["kind"] != "lost":
        furthest = max(furthest, st["sort"])
    conn.execute("UPDATE leads SET pipeline_stage=?, pipeline_furthest=?, updated_at=? WHERE id=?",
                 (to_key, furthest, iso(now_utc()), lead_id))
    conn.execute("INSERT INTO lead_stage_history(lead_id, from_stage, to_stage, user_id, created_at) VALUES(?,?,?,?,?)",
                 (lead_id, lead["pipeline_stage"], to_key, user_id, iso(now_utc())))
    old = smap.get(lead["pipeline_stage"], {}).get("label", lead["pipeline_stage"])
    core.log(conn, lead_id, "stage", f"Lead pipeline: {old} → {st['label']}" + (f" ({note})" if note else ""))
    return True


def advance_for_status(conn, lead_id, status):
    """Called when the outreach status changes: move forward only, never out of won/lost."""
    to_key = STATUS_TO_STAGE.get(status)
    if to_key:
        advance_to(conn, lead_id, to_key, f"status {status}")


def advance_to(conn, lead_id, to_key, note=""):
    smap = stage_map(conn)
    lead = conn.execute("SELECT pipeline_stage FROM leads WHERE id=?", (lead_id,)).fetchone()
    if not lead or to_key not in smap:
        return
    cur = smap.get(lead["pipeline_stage"])
    if cur and cur["kind"] in ("won", "lost") and smap[to_key]["kind"] != "won":
        return
    if smap[to_key]["kind"] == "lost" or not cur or smap[to_key]["sort"] > cur["sort"]:
        move_stage(conn, lead_id, to_key, note)


def conversion(conn, scope_sql="", scope_params=()):
    """For each open/won stage: how many leads ever reached it, and the rate from the stage before."""
    sts = [s for s in stages(conn) if s["kind"] != "lost"]
    out, prev = [], None
    for s in sts:
        n = conn.execute(f"SELECT COUNT(*) FROM leads l WHERE pipeline_furthest>=? {scope_sql}",
                         (s["sort"], *scope_params)).fetchone()[0]
        rate = (n / prev * 100) if prev else None
        out.append({"key": s["key"], "label": s["label"], "reached": n, "rate": rate})
        prev = n
    return out


# ---------------------------------------------------------------- preferences
def pref_owner_key():
    u = getattr(g, "user", None)
    return f"u:{u['id']}" if u else "owner"


def get_pref(conn, key, default=""):
    r = conn.execute("SELECT value FROM user_prefs WHERE owner_key=? AND key=?", (pref_owner_key(), key)).fetchone()
    return r["value"] if r else default


def set_pref(conn, key, value):
    conn.execute("INSERT INTO user_prefs(owner_key, key, value) VALUES(?,?,?) "
                 "ON CONFLICT(owner_key, key) DO UPDATE SET value=excluded.value", (pref_owner_key(), key, value))


# ---------------------------------------------------------------- duplicates
def _norm_addr(a):
    a = (a or "").lower()
    a = re.sub(r"[^a-z0-9 ]", " ", a)
    for full, short in (("street", "st"), ("avenue", "ave"), ("road", "rd"), ("drive", "dr"), ("lane", "ln"),
                        ("court", "ct"), ("boulevard", "blvd"), ("circle", "cir"), ("place", "pl"), ("terrace", "ter")):
        a = re.sub(rf"\b{full}\b", short, a)
    return re.sub(r"\s+", " ", a).strip()


def _norm_phone(p):
    d = re.sub(r"\D", "", p or "")
    return d[-10:] if len(d) >= 10 else ""


def duplicate_candidates(conn, scope_sql="", scope_params=(), limit=200):
    """Pairs of contacts that look like the same person. Strong = same email or
    phone; possible = same name with the same address, city or ZIP. Never merged
    automatically."""
    rows = [dict(r) for r in conn.execute(
        f"SELECT id, first_name, last_name, email, phone, address, city, zip, lead_type, created_at FROM leads l WHERE 1=1 {scope_sql}",
        scope_params).fetchall()]
    dismissed = {(r[0], r[1]) for r in conn.execute("SELECT a_id, b_id FROM duplicate_dismissals").fetchall()}
    buckets = {}
    for r in rows:
        keys = []
        if (r["email"] or "").strip():
            keys.append(("strong", "same email", "e:" + r["email"].strip().lower()))
        if _norm_phone(r["phone"]):
            keys.append(("strong", "same phone", "p:" + _norm_phone(r["phone"])))
        name = f"{(r['first_name'] or '').strip().lower()} {(r['last_name'] or '').strip().lower()}".strip()
        if (r["last_name"] or "").strip() and _norm_addr(r["address"]):
            keys.append(("possible", "same last name and address", f"a:{(r['last_name'] or '').strip().lower()}|{_norm_addr(r['address'])}"))
        if (r["first_name"] or "").strip() and (r["last_name"] or "").strip():
            place = (r["zip"] or "").strip() or (r["city"] or "").strip().lower()
            if place:
                keys.append(("possible", "same name and city/ZIP", f"n:{name}|{place}"))
        for k in keys:
            buckets.setdefault(k[2], []).append((k[0], k[1], r))
    pairs = {}
    for items in buckets.values():
        if len(items) < 2:
            continue
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i][2], items[j][2]
                key = (min(a["id"], b["id"]), max(a["id"], b["id"]))
                if key in dismissed:
                    continue
                strength, why = items[i][0], items[i][1]
                p = pairs.setdefault(key, {"a": a if a["id"] == key[0] else b, "b": b if b["id"] == key[1] else a,
                                           "strength": strength, "why": set()})
                p["why"].add(why)
                if strength == "strong":
                    p["strength"] = "strong"
    out = sorted(pairs.values(), key=lambda p: (p["strength"] != "strong", p["a"]["id"]))
    return out[:limit]


# Fields a person picks between when merging; everything else is combined by rules.
MERGE_FIELDS = ["first_name", "last_name", "email", "phone", "address", "city", "state", "zip", "area", "lead_type",
                "source", "status", "price_min", "price_max", "timeframe_months", "years_owned", "equity_pct",
                "birthday", "home_anniversary", "next_follow_up", "assigned_to", "pipeline_stage"]
# Opt-outs and restrictions: if either record has one, the merged contact keeps it.
KEEP_ANY = ["dnc", "do_not_contact", "opted_out_email", "opted_out_sms", "has_agent"]
# Tables whose rows move to the surviving contact.
CHILD_TABLES = [("messages", "lead_id"), ("activities", "lead_id"), ("tasks", "lead_id"), ("appointments", "lead_id"),
                ("deals", "lead_id"), ("analyses", "lead_id"), ("mileage", "lead_id"), ("applications", "lead_id"),
                ("leases", "tenant_lead_id"), ("leases", "landlord_lead_id"), ("properties", "landlord_lead_id"),
                ("broadcast_recipients", "lead_id"), ("lead_stage_history", "lead_id")]


def merge(conn, keep_id, drop_id, choices, user_id=None):
    """Merge drop_id into keep_id in one transaction. `choices` maps field ->
    'keep' or 'drop' (which record's value to use). Opt-outs are never lost."""
    import core
    keep = dict(conn.execute("SELECT * FROM leads WHERE id=?", (keep_id,)).fetchone())
    drop = dict(conn.execute("SELECT * FROM leads WHERE id=?", (drop_id,)).fetchone())
    patch = {}
    for f in MERGE_FIELDS:
        if choices.get(f) == "drop":
            patch[f] = drop.get(f)
        elif keep.get(f) in (None, "") and drop.get(f) not in (None, ""):
            patch[f] = drop.get(f)  # fill blanks
    for f in KEEP_ANY:
        if drop.get(f) and not keep.get(f):
            patch[f] = 1
    # texting consent survives only if not opted out; the record of how consent was given is kept
    if drop.get("sms_consent") and not keep.get("sms_consent") and not (patch.get("opted_out_sms") or keep.get("opted_out_sms")):
        patch["sms_consent"] = 1
        patch["sms_consent_at"] = drop.get("sms_consent_at")
    consent = "\n".join(x for x in [(keep.get("consent_text") or "").strip(), (drop.get("consent_text") or "").strip()] if x)
    if consent != (keep.get("consent_text") or ""):
        patch["consent_text"] = consent
    notes = "\n".join(x for x in [(keep.get("notes") or "").strip(), (drop.get("notes") or "").strip()] if x)
    if notes != (keep.get("notes") or ""):
        patch["notes"] = notes
    patch["roles"] = core.roles_str(core.roles_of(keep) + core.roles_of(drop))
    for f in ("last_contacted_at", "last_reply_at"):
        vals = [v for v in (keep.get(f), drop.get(f)) if v]
        if vals:
            patch[f] = max(vals)
    patch["pipeline_furthest"] = max(keep.get("pipeline_furthest") or 0, drop.get("pipeline_furthest") or 0)
    patch["updated_at"] = iso(now_utc())
    conn.execute(f"UPDATE leads SET {', '.join(f'{k}=?' for k in patch)} WHERE id=?", (*patch.values(), keep_id))
    for table, col in CHILD_TABLES:
        conn.execute(f"UPDATE {table} SET {col}=? WHERE {col}=?", (keep_id, drop_id))
    if drop.get("sequence_id") and not keep.get("sequence_id") and not patch.get("do_not_contact"):
        pass  # automation is not carried over; re-enroll on purpose if wanted
    who = f"{drop.get('first_name') or ''} {drop.get('last_name') or ''}".strip() or f"#{drop_id}"
    core.log(conn, keep_id, "merged", f"Merged duplicate record {who} (#{drop_id}) into this contact. "
                                      f"Opt-outs from either record were kept.")
    conn.execute("DELETE FROM leads WHERE id=?", (drop_id,))
    conn.execute("DELETE FROM duplicate_dismissals WHERE a_id IN (?,?) OR b_id IN (?,?)", (keep_id, drop_id, keep_id, drop_id))
    core.rescore(conn, keep_id)
    return patch


# ---------------------------------------------------------------- search
def search(conn, q, perms, limit=8):
    """Search everything the person may see. `perms` is the permissions module."""
    q = (q or "").strip()
    out = {"contacts": [], "properties": [], "deals": [], "notes": []}
    if len(q) < 2:
        return out
    like = f"%{q.lower()}%"
    digits = re.sub(r"\D", "", q)
    if perms.can("contacts.view"):
        sc, sp = perms.contact_scope("l")
        cond = ["lower(l.first_name || ' ' || l.last_name) LIKE ?", "lower(l.email) LIKE ?", "lower(l.address) LIKE ?",
                "lower(l.city) LIKE ?"]
        params = [like, like, like, like]
        if len(digits) >= 4:
            cond.append("l.phone LIKE ?")
            params.append(f"%{digits}%")
        out["contacts"] = [dict(r) for r in conn.execute(
            f"SELECT l.id, l.first_name, l.last_name, l.email, l.phone, l.lead_type, l.score, l.address FROM leads l "
            f"WHERE ({' OR '.join(cond)}) {sc} ORDER BY l.score DESC LIMIT ?", (*params, *sp, limit)).fetchall()]
        notes_sql = (f"SELECT a.id, a.lead_id, a.detail, a.created_at, l.first_name, l.last_name FROM activities a "
                     f"JOIN leads l ON l.id=a.lead_id WHERE a.kind IN ('note','call') AND lower(a.detail) LIKE ? {sc} "
                     "ORDER BY a.created_at DESC LIMIT ?")
        out["notes"] = [dict(r) for r in conn.execute(notes_sql, (like, *sp, limit)).fetchall()]
    if perms.can("properties.view"):
        ps, pp = perms.property_scope("p")
        out["properties"] = [dict(r) for r in conn.execute(
            f"SELECT p.id, p.address, p.city, p.zip, p.mls_number, p.for_rent FROM properties p "
            f"WHERE (lower(p.address) LIKE ? OR lower(p.city) LIKE ? OR p.zip LIKE ? OR lower(p.mls_number) LIKE ?) {ps} "
            "ORDER BY p.updated_at DESC LIMIT ?", (like, like, like, like, *pp, limit)).fetchall()]
    if perms.can("deals.view"):
        ds, dp = perms.deal_scope("d")
        cond, params = ["lower(d.title) LIKE ?", "lower(p.address) LIKE ?",
                        "lower(l.first_name || ' ' || l.last_name) LIKE ?"], [like, like, like]
        m = re.fullmatch(r"#?(\d+)", q)
        if m:
            cond.append("d.id=?")
            params.append(int(m.group(1)))
        out["deals"] = [dict(r) for r in conn.execute(
            "SELECT d.id, d.title, d.stage, d.side, p.address, l.first_name, l.last_name FROM deals d "
            "LEFT JOIN properties p ON p.id=d.property_id LEFT JOIN leads l ON l.id=d.lead_id "
            f"WHERE ({' OR '.join(cond)}) {ds} ORDER BY d.updated_at DESC LIMIT ?", (*params, *dp, limit)).fetchall()]
    return out
