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
