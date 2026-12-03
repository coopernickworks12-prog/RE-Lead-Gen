"""Phase 2 dashboard data: key numbers for a date range, Priority Actions,
today's schedule and business-performance charts.

Every number comes from the database and respects the signed-in person's
record scope. Numbers worked out from deal terms are labeled "estimate" or
"calculated", never shown as money actually received.
"""
import datetime as dt

from flask import g

import crm
import permissions
from util import iso, local_day_start_utc, now_utc, parse_iso, tz_of

WIDGETS = [
    ("kpis", "Key numbers"),
    ("priority", "Priority actions"),
    ("schedule", "Today's schedule"),
    ("goals", "This week's goals"),
    ("charts", "Business performance"),
    ("replies", "Recent replies"),
    ("prospects", "Top prospects"),
    ("pipeline", "Deal pipeline and deadlines"),
    ("agents", "Team activity"),
]
RANGES = [("7d", "Last 7 days"), ("30d", "Last 30 days"), ("mtd", "This month"), ("90d", "Last 90 days"),
          ("ytd", "This year"), ("12m", "Last 12 months")]


def chosen_widgets(conn):
    raw = crm.get_pref(conn, "dashboard_widgets", "")
    if not raw:
        return [k for k, _ in WIDGETS]
    if raw == "none":
        return []
    return [k for k in raw.split(",") if k in dict(WIDGETS)]


def date_range(s, key):
    """(start_utc, end_utc, label) for a range key, in the agent's time zone."""
    tz = tz_of(s)
    today_local = now_utc().astimezone(tz).date()
    day_start = local_day_start_utc(s)
    end = day_start + dt.timedelta(days=1)
    days = {"7d": 7, "30d": 30, "90d": 90}
    if key in days:
        start = end - dt.timedelta(days=days[key])
    elif key == "ytd":
        start = dt.datetime(today_local.year, 1, 1, tzinfo=tz).astimezone(dt.timezone.utc)
    elif key == "12m":
        start = end - dt.timedelta(days=365)
    else:
        key = "mtd"
        start = dt.datetime(today_local.year, today_local.month, 1, tzinfo=tz).astimezone(dt.timezone.utc)
    return start, end, key, dict(RANGES)[key]


def _one(c, sql, params=()):
    return c.execute(sql, params).fetchone()[0] or 0


def kpis(c, s, start, end):
    """Key numbers. kind: actual = counted records; estimate = projected from deal terms;
    calculated = worked out from deal terms of closed deals (not money received)."""
    from phase3_pipeline import commission
    sc, sp = permissions.contact_scope("l")
    dsc, dsp = permissions.deal_scope("d")
    S, E = iso(start), iso(end)
    today = now_utc().astimezone(tz_of(s)).date().isoformat()
    out = []
    if permissions.can("contacts.view"):
        out += [
            {"label": "Total contacts", "value": _one(c, f"SELECT COUNT(*) FROM leads l WHERE 1=1 {sc}", sp), "kind": "actual", "url": "leads"},
            {"label": "New leads", "value": _one(c, f"SELECT COUNT(*) FROM leads l WHERE created_at>=? AND created_at<? {sc}", (S, E, *sp)),
             "kind": "actual", "url": "leads", "args": {"sort": "new"}, "in_range": True},
            {"label": "Hot leads", "value": _one(c, f"SELECT COUNT(*) FROM leads l WHERE score>=70 AND do_not_contact=0 "
                                                    f"AND pipeline_stage NOT IN ('lost','closed_won') {sc}", sp),
             "kind": "actual", "url": "leads", "args": {"temp": "hot"}},
            {"label": "Follow-ups due", "value": _one(c, f"SELECT COUNT(*) FROM leads l WHERE next_follow_up IS NOT NULL AND next_follow_up<>'' "
                                                         f"AND next_follow_up<=? AND do_not_contact=0 {sc}", (today, *sp))
             + _one(c, f"SELECT COUNT(*) FROM tasks t JOIN leads l ON l.id=t.lead_id WHERE t.done=0 AND t.due_at<? {sc}",
                    (iso(local_day_start_utc(s) + dt.timedelta(days=1)), *sp)),
             "kind": "actual", "url": "tasks"},
            _speed_kpi(c, start, end, sc, sp),
            {"label": "Appointments booked", "value": _one(c, f"SELECT COUNT(*) FROM appointments a JOIN leads l ON l.id=a.lead_id "
                                                              f"WHERE a.created_at>=? AND a.created_at<? {sc}", (S, E, *sp)),
             "kind": "actual", "in_range": True},
            {"label": "Active clients", "value": _one(c, f"SELECT COUNT(*) FROM leads l WHERE pipeline_stage IN ('active_client','under_contract') {sc}", sp),
             "kind": "actual", "url": "lead_pipeline"},
        ]
    if permissions.can("deals.view"):
        deals = [dict(r) for r in c.execute(f"SELECT * FROM deals d WHERE 1=1 {dsc}", dsp).fetchall()]
        open_ = [d for d in deals if d["status"] == "open"]
        closed = [d for d in deals if d["status"] == "closed" and d.get("closed_at") and S <= d["closed_at"] < E]
        out += [
            {"label": "Active transactions", "value": sum(1 for d in open_ if d["stage"] != "under_contract"), "kind": "actual", "url": "pipeline"},
            {"label": "Pending (under contract)", "value": sum(1 for d in open_ if d["stage"] == "under_contract"), "kind": "actual", "url": "pipeline"},
            {"label": "Closed transactions", "value": len(closed), "kind": "actual", "url": "pipeline", "args": {"closed": "1"}, "in_range": True},
        ]
        if permissions.can("deals.financials"):
            out += [
                {"label": "Commission pipeline", "value": sum(commission(d)["net"] for d in open_), "money": True, "kind": "estimate",
                 "url": "pipeline", "note": "Net to you from open deals' terms, if they all close"},
                {"label": "Closed commission", "value": sum(commission(d)["net"] for d in closed), "money": True, "kind": "calculated",
                 "in_range": True, "note": "Worked out from closed deals' terms, not payments received"},
            ]
    if permissions.can("finance.view"):
        out.append({"label": "Income recorded", "value": _one(c, "SELECT SUM(amount_cents) FROM incomes WHERE date>=? AND date<?",
                                                             (start.astimezone(tz_of(s)).date().isoformat(), today + "~")) / 100,
                    "money": True, "kind": "actual", "url": "money", "in_range": True, "note": "Other income you logged in Money"})
    if permissions.can("contacts.view"):
        sent = _one(c, f"SELECT COUNT(*) FROM messages m JOIN leads l ON l.id=m.lead_id WHERE m.direction='out' AND m.status='sent' "
                       f"AND m.created_at>=? AND m.created_at<? {sc}", (S, E, *sp))
        out.append({"label": "Messages sent", "value": sent, "kind": "actual", "url": "inbox", "in_range": True,
                    "note": "Handed to your email/text provider (not confirmed delivered)"})
    return out


def _speed_kpi(c, start, end, sc, sp):
    import speed
    st = speed.speed_stats(c, start, end, sc, sp)
    note = (f"Median time from a lead arriving to the first call, text or email by a person. "
            f"{st['answered']} reached, {st['under_5']} within 5 minutes, {st['waiting']} not reached yet.")
    return {"label": "Speed to lead (median)", "value": speed.fmt_minutes(st["median_minutes"]), "kind": "actual",
            "in_range": True, "note": note, "url": "leads", "args": {"sort": "new"}}


def priority_actions(c, s, limit=30):
    """Things that need a person today, most urgent first. Each item links straight to the record."""
    sc, sp = permissions.contact_scope("l")
    tz = tz_of(s)
    now = now_utc()
    today = now.astimezone(tz).date().isoformat()
    items = []
    if permissions.can("contacts.view"):
        for r in c.execute(f"SELECT id, first_name, last_name, last_reply_at FROM leads l WHERE last_reply_at IS NOT NULL "
                           f"AND (last_contacted_at IS NULL OR last_contacted_at<last_reply_at) AND do_not_contact=0 "
                           f"AND pipeline_stage NOT IN ('lost','closed_won') {sc} ORDER BY last_reply_at DESC LIMIT 10", sp).fetchall():
            items.append({"rank": 1, "kind": "Replied", "title": _name(r), "detail": "Replied and hasn't heard back from you",
                          "endpoint": "lead_detail", "args": {"lead_id": r["id"]}, "when": r["last_reply_at"]})
        week_ago = iso(now - dt.timedelta(days=7))
        for r in c.execute(f"SELECT id, first_name, last_name, score, last_contacted_at FROM leads l WHERE score>=70 AND do_not_contact=0 "
                           f"AND has_agent=0 AND pipeline_stage NOT IN ('lost','closed_won') "
                           f"AND (last_contacted_at IS NULL OR last_contacted_at<?) {sc} ORDER BY score DESC LIMIT 8",
                           (week_ago, *sp)).fetchall():
            items.append({"rank": 2, "kind": "Hot lead", "title": _name(r), "detail": f"Score {r['score']}, no contact in 7+ days",
                          "endpoint": "lead_detail", "args": {"lead_id": r["id"]}})
        for r in c.execute(f"SELECT id, first_name, last_name, next_follow_up, next_action_note FROM leads l WHERE next_follow_up IS NOT NULL "
                           f"AND next_follow_up<>'' AND next_follow_up<=? AND do_not_contact=0 {sc} ORDER BY next_follow_up LIMIT 10",
                           (today, *sp)).fetchall():
            late = r["next_follow_up"] < today
            items.append({"rank": 2 if late else 3, "kind": "Overdue follow-up" if late else "Follow-up today", "title": _name(r),
                          "detail": r["next_action_note"] or f"Follow-up date {r['next_follow_up']}",
                          "endpoint": "lead_detail", "args": {"lead_id": r["id"]}})
        day_end = iso(local_day_start_utc(s) + dt.timedelta(days=1))
        for r in c.execute(f"SELECT t.id, t.title, t.due_at, t.lead_id, l.first_name, l.last_name FROM tasks t JOIN leads l ON l.id=t.lead_id "
                           f"WHERE t.done=0 AND t.due_at<? {sc} ORDER BY t.due_at LIMIT 10", (day_end, *sp)).fetchall():
            items.append({"rank": 3, "kind": "Task", "title": r["title"], "detail": _name(r), "task_id": r["id"],
                          "endpoint": "lead_detail", "args": {"lead_id": r["lead_id"]}, "when": r["due_at"]})
        soon = iso(now + dt.timedelta(hours=48))
        for r in c.execute(f"SELECT a.id, a.title, a.starts_at, a.lead_id, l.first_name, l.last_name FROM appointments a JOIN leads l ON l.id=a.lead_id "
                           f"WHERE a.status='scheduled' AND a.starts_at>=? AND a.starts_at<? {sc} ORDER BY a.starts_at LIMIT 8",
                           (iso(now), soon, *sp)).fetchall():
            items.append({"rank": 3, "kind": "Appointment", "title": r["title"], "detail": "Coming up in the next 48 hours",
                          "endpoint": "lead_detail", "args": {"lead_id": r["lead_id"]}, "when": r["starts_at"]})
        two_weeks = iso(now - dt.timedelta(days=14))
        for r in c.execute(f"SELECT m.lead_id, m.channel, m.error, m.created_at, l.first_name, l.last_name FROM messages m "
                           f"JOIN leads l ON l.id=m.lead_id WHERE m.status='failed' AND m.created_at>=? {sc} "
                           f"ORDER BY m.created_at DESC LIMIT 6", (two_weeks, *sp)).fetchall():
            items.append({"rank": 2, "kind": "Failed message", "title": _name(r),
                          "detail": f"{'Email' if r['channel'] == 'email' else 'Text'} didn't send: {(r['error'] or '')[:80]}",
                          "endpoint": "lead_detail", "args": {"lead_id": r["lead_id"]}, "when": r["created_at"]})
    if permissions.can("contacts.assign") and c.execute("SELECT 1 FROM users WHERE active=1 AND role='agent'").fetchone():
        for r in c.execute("SELECT id, first_name, last_name, created_at FROM leads WHERE assigned_to IS NULL AND created_at>=? "
                           "AND do_not_contact=0 ORDER BY created_at DESC LIMIT 6", (iso(now - dt.timedelta(days=14)),)).fetchall():
            items.append({"rank": 4, "kind": "Unassigned", "title": _name(r), "detail": "New lead with no agent",
                          "endpoint": "lead_detail", "args": {"lead_id": r["id"]}, "when": r["created_at"]})
    if permissions.can("deals.view"):
        dsc, dsp = permissions.deal_scope("d")
        week = (now.astimezone(tz).date() + dt.timedelta(days=7)).isoformat()
        for r in c.execute(f"SELECT i.title, i.due_date, d.id AS did, d.title AS deal_title FROM deal_items i JOIN deals d ON d.id=i.deal_id "
                           f"WHERE i.done=0 AND d.status='open' AND i.due_date IS NOT NULL AND i.due_date<=? {dsc} ORDER BY i.due_date LIMIT 10",
                           (week, *dsp)).fetchall():
            late = r["due_date"] < today
            items.append({"rank": 1 if late else 3, "kind": "Overdue checklist item" if late else "Deal deadline",
                          "title": r["title"], "detail": f"{r['deal_title'] or 'Deal'} · due {r['due_date']}",
                          "endpoint": "deal_detail", "args": {"did": r["did"]}})
    if permissions.can("rentals.view"):
        csub, csp = permissions.visible_contact_ids_sql("v")
        horizon = (now.astimezone(tz).date() + dt.timedelta(days=60)).isoformat()
        for r in c.execute("SELECT s.end_date, s.property_id, p.address FROM leases s LEFT JOIN properties p ON p.id=s.property_id "
                           f"WHERE s.status='active' AND s.end_date IS NOT NULL AND s.end_date<=? "
                           f"AND (s.tenant_lead_id IN ({csub}) OR s.landlord_lead_id IN ({csub})) ORDER BY s.end_date LIMIT 6",
                           (horizon, *csp, *csp)).fetchall():
            items.append({"rank": 3, "kind": "Lease ending", "title": r["address"] or "Lease",
                          "detail": f"Ends {r['end_date']}", "endpoint": "rental_detail", "args": {"pid": r["property_id"]}})
    items.sort(key=lambda x: (x["rank"], x.get("when") or ""))
    return items[:limit]


def schedule(c, s):
    """Today's appointments (showings, meetings, closings...) and tasks, in time order."""
    sc, sp = permissions.contact_scope("l")
    start = local_day_start_utc(s)
    end = start + dt.timedelta(days=1)
    rows = []
    if permissions.can("contacts.view"):
        for a in c.execute(f"SELECT a.*, l.first_name, l.last_name, l.phone, l.email FROM appointments a LEFT JOIN leads l ON l.id=a.lead_id "
                           f"WHERE a.status='scheduled' AND a.starts_at>=? AND a.starts_at<? AND (a.lead_id IS NULL OR 1=1 {sc}) "
                           "ORDER BY a.starts_at", (iso(start), iso(end), *sp)).fetchall():
            if a["lead_id"] is None and not permissions.sees_all_contacts():
                continue
            rows.append({"type": "appt", **dict(a)})
    return rows


def _weekly(dates, weeks=12, tz=None):
    now = now_utc().astimezone(tz) if tz else now_utc()
    start = (now - dt.timedelta(days=now.weekday())).date() - dt.timedelta(weeks=weeks - 1)
    buckets = [0] * weeks
    for d in dates:
        p = parse_iso(d) if d and "T" in d else None
        if not p:
            continue
        day = p.astimezone(tz).date() if tz else p.date()
        i = (day - start).days // 7
        if 0 <= i < weeks:
            buckets[i] += 1
    labels = [(start + dt.timedelta(weeks=i)).strftime("%b %d").replace(" 0", " ") for i in range(weeks)]
    return labels, buckets


def charts(c, s, start, end):
    tz = tz_of(s)
    sc, sp = permissions.contact_scope("l")
    out = {}
    twelve_weeks = iso(now_utc() - dt.timedelta(weeks=13))
    if permissions.can("contacts.view"):
        labels, vals = _weekly([r[0] for r in c.execute(f"SELECT created_at FROM leads l WHERE created_at>=? {sc}",
                                                         (twelve_weeks, *sp)).fetchall()], tz=tz)
        out["new_leads"] = {"labels": labels, "vals": vals}
        labels, vals = _weekly([r[0] for r in c.execute(f"SELECT a.created_at FROM appointments a JOIN leads l ON l.id=a.lead_id "
                                                         f"WHERE a.created_at>=? {sc}", (twelve_weeks, *sp)).fetchall()], tz=tz)
        out["appointments"] = {"labels": labels, "vals": vals}
        from core import SOURCE_LABELS
        out["sources"] = [{"label": SOURCE_LABELS.get(r[0], r[0]), "value": r[1]} for r in c.execute(
            f"SELECT source, COUNT(*) FROM leads l WHERE created_at>=? AND created_at<? {sc} GROUP BY source ORDER BY COUNT(*) DESC",
            (iso(start), iso(end), *sp)).fetchall()]
        out["funnel"] = crm.conversion(c, sc, sp)
        msgs = c.execute(f"SELECT m.direction, m.created_at FROM messages m JOIN leads l ON l.id=m.lead_id WHERE m.created_at>=? "
                         f"AND (m.direction='in' OR m.status='sent') {sc}", (twelve_weeks, *sp)).fetchall()
        _, sent = _weekly([r[1] for r in msgs if r[0] == "out"], tz=tz)
        labels, got = _weekly([r[1] for r in msgs if r[0] == "in"], tz=tz)
        out["outreach"] = {"labels": labels, "sent": sent, "replies": got,
                           "rate": round(sum(got) / sum(sent) * 100, 1) if sum(sent) else None}
    if permissions.can("deals.view"):
        dsc, dsp = permissions.deal_scope("d")
        from phase3_pipeline import commission
        months, closed_n, closed_c = [], [], []
        today = now_utc().astimezone(tz).date()
        for i in range(11, -1, -1):
            y, m = today.year, today.month - i
            while m <= 0:
                m += 12
                y -= 1
            months.append((y, m))
        rows = [dict(r) for r in c.execute(f"SELECT * FROM deals d WHERE status='closed' AND closed_at IS NOT NULL {dsc}", dsp).fetchall()]
        for y, m in months:
            inm = [d for d in rows if (parse_iso(d["closed_at"]) or now_utc()).astimezone(tz).date().replace(day=1) == dt.date(y, m, 1)]
            closed_n.append(len(inm))
            closed_c.append(round(sum(commission(d)["net"] for d in inm)))
        out["closed"] = {"labels": [dt.date(y, m, 1).strftime("%b") for y, m in months], "count": closed_n,
                         "commission": closed_c if permissions.can("deals.financials") else None}
    return out


def agent_activity(c, start, end):
    if not permissions.can("team.view"):
        return []
    return [dict(r) for r in c.execute(
        "SELECT u.name, u.role, "
        "(SELECT COUNT(*) FROM activities a WHERE a.user_id=u.id AND a.kind='call' AND a.created_at>=? AND a.created_at<?) AS calls, "
        "(SELECT COUNT(*) FROM activities a WHERE a.user_id=u.id AND a.kind='note' AND a.created_at>=? AND a.created_at<?) AS notes, "
        "(SELECT COUNT(*) FROM activities a WHERE a.user_id=u.id AND a.kind='appointment' AND a.created_at>=? AND a.created_at<?) AS appts, "
        "(SELECT COUNT(*) FROM leads l WHERE l.assigned_to=u.id) AS contacts "
        "FROM users u WHERE u.active=1 ORDER BY u.name", (iso(start), iso(end)) * 3).fetchall()]


def _name(r):
    n = f"{r['first_name'] or ''} {r['last_name'] or ''}".strip()
    return n or "(no name)"
