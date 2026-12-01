"""Lead scoring: 0-100, higher means more likely to transact soon.

The weights are deliberately simple so you can tune them. Edit the numbers
below and click "Rescore all leads" on the Settings page.
"""

SELLER_SOURCE_POINTS = {
    "expired": 20,
    "preforeclosure": 20,
    "fsbo": 15,
    "absentee": 10,
    "equity": 10,
    "longtime": 8,
    "website": 15,
    "zillow": 12,
    "realtor": 12,
    "facebook": 8,
    "referral": 20,
    "open_house": 10,
    "sphere": 12,
}

BUYER_SOURCE_POINTS = {
    "investor_list": 10,
    "rental_portal": 8,
    "referral": 15,
    "website": 10,
    "zillow": 10,
    "realtor": 10,
    "sign_call": 15,
    "open_house": 10,
    "facebook": 5,
    "sphere": 10,
}


def _timeframe_points(months):
    if months is None:
        return 0
    if months <= 3:
        return 20
    if months <= 6:
        return 12
    if months <= 12:
        return 5
    return 0


def compute(lead):
    g = lead.get
    score = 15
    if g("do_not_contact"):
        return 0
    t = g("lead_type")
    if t in ("past_client", "sphere", "referral_partner"):
        # Relationship contacts: not scored on "likely to transact soon"
        score = 30 + (25 if g("last_reply_at") else 0) + (20 if g("status") in ("hot", "appointment") else 0)
        return max(0, min(100, score))
    if t in ("buyer", "renter", "investor"):
        score += BUYER_SOURCE_POINTS.get(g("source"), 0)
        if g("preapproved"):
            score += 20
        if g("price_max") or g("price_min"):
            score += 5
        if g("area"):
            score += 3
    else:
        score += SELLER_SOURCE_POINTS.get(g("source"), 0)
        yrs = g("years_owned")
        if yrs is not None:
            score += 12 if yrs >= 15 else 8 if yrs >= 7 else 0
        eq = g("equity_pct")
        if eq is not None and eq >= 40:
            score += 8
        if g("absentee"):
            score += 5
    score += _timeframe_points(g("timeframe_months"))
    if g("inbound"):
        score += 8
    if g("sms_consent"):
        score += 4
    if g("last_reply_at"):
        score += 25
    status = g("status")
    if status in ("hot", "appointment"):
        score += 20
    if status == "dead":
        score = min(score, 5)
    if not g("email") and not g("phone"):
        score -= 15
    if g("has_agent"):
        score = min(score, 10)
    return max(0, min(100, score))


def label(score):
    if score is None:
        return "cold"
    if score >= 70:
        return "hot"
    if score >= 45:
        return "warm"
    return "cold"


# ======================================================================
# Scoring v2 (Phase 2): transparent and configurable.
#
# Every point comes with a plain-English reason shown on the contact page.
# Only facts about intent, engagement, stated financing, relationship and
# activity are used. Never protected characteristics (race, religion, sex,
# familial status, disability, national origin, age...) or stand-ins for them
# (neighborhood, ZIP, language, names). A score measures how ready someone seems
# to be to talk business soon. It says nothing about credit or ability to buy.
# ======================================================================
import json as _json

FACTORS = [
    # key, group, default points, description
    ("base", "Base", 10, "Starting points for every contact"),
    ("timeframe_3", "Intent", 15, "Wants to move within 3 months"),
    ("timeframe_6", "Intent", 10, "Wants to move within 6 months"),
    ("timeframe_12", "Intent", 4, "Wants to move within 12 months"),
    ("specific_property", "Intent", 5, "Has a specific property (seller/landlord with an address)"),
    ("valuation_request", "Intent", 10, "Asked what their home is worth (website seller form)"),
    ("budget", "Intent", 5, "Gave a price range or budget"),
    ("replied_14", "Engagement", 20, "Replied in the last 14 days"),
    ("replied_60", "Engagement", 10, "Replied in the last 60 days"),
    ("replied_ever", "Engagement", 5, "Has replied before"),
    ("multi_reply", "Engagement", 5, "Replied to 2 or more messages"),
    ("appointment", "Engagement", 15, "Booked an appointment"),
    ("showing", "Engagement", 5, "Requested or booked a showing"),
    ("preapproved", "Financial readiness", 12, "Says they're pre-approved or paying cash"),
    ("investor_criteria", "Financial readiness", 4, "Investor with a set budget and area"),
    ("referral", "Relationship", 12, "Came from a referral"),
    ("past_client", "Relationship", 10, "Past client"),
    ("sphere", "Relationship", 6, "In your sphere"),
    ("repeat", "Relationship", 8, "Has closed a deal with you before"),
    ("contacted_30", "Activity", 5, "You've been in touch in the last 30 days"),
    ("interactions_5", "Activity", 5, "5 or more logged interactions"),
    ("recent_inquiry", "Activity", 8, "Reached out on their own in the last 30 days"),
    ("inbound", "Activity", 5, "Reached out on their own (inbound)"),
    ("list_source", "Lead source", 1, "List or source type (expired, FSBO, etc.), times this number"),
    ("no_contact_info", "Adjustments", -15, "No email or phone on file"),
]
FACTOR_KEYS = [f[0] for f in FACTORS]
DEFAULT_WEIGHTS = {k: pts for k, _, pts, _ in FACTORS}
FACTOR_LABELS = {k: d for k, _, _, d in FACTORS}


def weights_from_settings(raw):
    """Saved weights (JSON in settings 'score_weights') merged over the defaults."""
    w = dict(DEFAULT_WEIGHTS)
    try:
        saved = _json.loads(raw or "{}")
    except ValueError:
        saved = {}
    for k, v in saved.items():
        if k in w:
            try:
                w[k] = max(-50, min(50, int(v)))
            except (TypeError, ValueError):
                pass
    return w


def load_weights(conn):
    r = conn.execute("SELECT value FROM settings WHERE key='score_weights'").fetchone()
    return weights_from_settings(r[0] if r else "")


def facts_for(conn, ids=None):
    """Counts from history, for many contacts at once (one query per table)."""
    import datetime as _dt
    from util import iso, now_utc
    where, params = "", []
    if ids is not None:
        if not ids:
            return {}
        where = f" AND lead_id IN ({','.join('?' for _ in ids)})"
        params = list(ids)
    facts = {}

    def put(rows, key):
        for r in rows:
            facts.setdefault(r[0], {})[key] = r[1]
    put(conn.execute(f"SELECT lead_id, COUNT(*) FROM messages WHERE direction='in'{where} GROUP BY lead_id", params).fetchall(), "replies")
    put(conn.execute(f"SELECT lead_id, COUNT(*) FROM appointments WHERE status IN ('scheduled','done'){where} GROUP BY lead_id",
                     params).fetchall(), "appointments")
    put(conn.execute(f"SELECT lead_id, COUNT(*) FROM appointments WHERE kind IN ('showing','rental_showing'){where} GROUP BY lead_id",
                     params).fetchall(), "showings")
    put(conn.execute(f"SELECT lead_id, COUNT(*) FROM deals WHERE status='closed'{where} GROUP BY lead_id", params).fetchall(), "closed_deals")
    put(conn.execute(f"SELECT lead_id, COUNT(*) FROM activities WHERE kind IN ('call','note','appointment','inbound'){where} "
                     "GROUP BY lead_id", params).fetchall(), "interactions")
    since = iso(now_utc() - _dt.timedelta(days=30))
    put(conn.execute(f"SELECT lead_id, COUNT(*) FROM activities WHERE kind='inbound' AND created_at>=?{where} GROUP BY lead_id",
                     [since, *params]).fetchall(), "recent_inbound")
    return facts


def explain(lead, facts=None, weights=None):
    """(score 0-100, [(points, reason), ...]) with the reasons that applied."""
    import datetime as _dt
    from util import now_utc, parse_iso
    w = weights or DEFAULT_WEIGHTS
    f = facts or {}
    g = lead.get
    reasons = []

    def add(key, mult=1, label=None):
        pts = w.get(key, 0) * mult
        if pts:
            reasons.append((pts, label or FACTOR_LABELS[key]))

    if g("do_not_contact"):
        return 0, [(0, "Marked do not contact")]
    roles = set((g("roles") or "").strip(",").split(",")) | {g("lead_type")}
    t = g("lead_type")
    add("base")
    tf = g("timeframe_months")
    if tf is not None:
        if tf <= 3:
            add("timeframe_3")
        elif tf <= 6:
            add("timeframe_6")
        elif tf <= 12:
            add("timeframe_12")
    if t in ("seller", "landlord") and (g("address") or "").strip():
        add("specific_property")
    if t == "seller" and g("source") == "website":
        add("valuation_request")
    if g("price_min") or g("price_max"):
        add("budget")
    now = now_utc()
    last_reply = parse_iso(g("last_reply_at")) if g("last_reply_at") else None
    if last_reply:
        age = (now - last_reply).days
        add("replied_14" if age <= 14 else "replied_60" if age <= 60 else "replied_ever")
    if f.get("replies", 0) >= 2:
        add("multi_reply")
    if f.get("appointments"):
        add("appointment")
    if f.get("showings"):
        add("showing")
    if g("preapproved"):
        add("preapproved")
    if t == "investor" and g("price_max") and g("area"):
        add("investor_criteria")
    if g("source") == "referral":
        add("referral")
    if "past_client" in roles:
        add("past_client")
    elif "sphere" in roles:
        add("sphere")
    if f.get("closed_deals"):
        add("repeat")
    last_contact = parse_iso(g("last_contacted_at")) if g("last_contacted_at") else None
    if last_contact and (now - last_contact) <= _dt.timedelta(days=30):
        add("contacted_30")
    if f.get("interactions", 0) >= 5:
        add("interactions_5")
    if f.get("recent_inbound"):
        add("recent_inquiry")
    if g("inbound"):
        add("inbound")
    src_pts = (BUYER_SOURCE_POINTS if t in ("buyer", "renter", "investor") else SELLER_SOURCE_POINTS).get(g("source"), 0)
    if src_pts and g("source") not in ("referral", "website"):  # those already count above
        add("list_source", src_pts, f"Lead source: {g('source')}")
    if not g("email") and not g("phone"):
        add("no_contact_info")
    score = sum(p for p, _ in reasons)
    if g("status") == "dead" or g("pipeline_stage") == "lost":
        score = min(score, 5)
        reasons.append((0, "Marked not interested / lost (capped at 5)"))
    if g("has_agent"):
        score = min(score, 10)
        reasons.append((0, "Working with another agent (capped at 10)"))
    return max(0, min(100, int(score))), sorted(reasons, key=lambda r: -abs(r[0]))
