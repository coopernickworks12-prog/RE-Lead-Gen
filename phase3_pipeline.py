"""Phase 3: pipeline and transactions.

Your broker's systems stay the official record for contracts, escrow and
transaction files. This tracks your side: stages, key dates, checklists and
reminders, with a link to the broker's file.
"""
import datetime as dt
from urllib.parse import urlencode

from flask import abort, flash, g, redirect, render_template, request, url_for

import audit
import core
import permissions
import security
from web import add_days, commit, local_today, now_iso, scope, to_date, to_dollars, to_float

STAGES = [
    ("lead", "Lead"),
    ("appointment", "Appointment"),
    ("active", "Active"),
    ("under_contract", "Under contract"),
    ("closed", "Closed"),
    ("lost", "Lost"),
]
STAGE_LABELS = dict(STAGES)
OPEN_STAGES = ["lead", "appointment", "active", "under_contract"]
SIDES = [
    ("buyer", "Buyer"),
    ("seller", "Seller / listing"),
    ("tenant", "Tenant (rental)"),
    ("landlord", "Landlord (rental listing)"),
    ("referral", "Referral out"),
]
SIDE_LABELS = dict(SIDES)

# Key contract dates, in the order they usually happen.
DATE_FIELDS = [
    ("effective_date", "Effective date (contract fully signed)"),
    ("escrow_due", "Initial escrow deposit due"),
    ("addl_escrow_due", "Additional deposit due"),
    ("loan_app_due", "Loan application due"),
    ("inspection_deadline", "Inspection period ends"),
    ("appraisal_date", "Appraisal"),
    ("financing_deadline", "Loan approval deadline"),
    ("closing_date", "Closing"),
]
DATE_LABELS = dict(DATE_FIELDS)

# FR/BAR "AS IS" contract defaults when the blanks are left empty (calendar days
# after the Effective Date). Always use the numbers in your actual contract.
FL_DEFAULT_OFFSETS = {
    "escrow_due": 3,
    "addl_escrow_due": 10,
    "loan_app_due": 5,
    "inspection_deadline": 15,
    "financing_deadline": 30,
}

# Checklist templates: (title, date field it hangs off, day offset)
CHECKLISTS = {
    "buyer": [
        ("Send executed contract to your broker / transaction system", "effective_date", 1),
        ("Confirm initial escrow deposit delivered", "escrow_due", 0),
        ("Schedule home inspection", "effective_date", 2),
        ("Order wind mitigation and 4-point inspections (insurance)", "effective_date", 3),
        ("Confirm loan application submitted", "loan_app_due", 0),
        ("Review inspection report with buyer; decide before period ends", "inspection_deadline", -2),
        ("Inspection period ends", "inspection_deadline", 0),
        ("Confirm additional deposit delivered", "addl_escrow_due", 0),
        ("Confirm appraisal ordered / completed", "appraisal_date", 0),
        ("Check flood zone; get flood quote if needed", "effective_date", 5),
        ("Loan approval deadline: confirm approval in writing", "financing_deadline", 0),
        ("Buyer binds homeowner's insurance", "closing_date", -10),
        ("Review title commitment and survey", "closing_date", -10),
        ("Schedule final walk-through", "closing_date", -2),
        ("Review closing disclosure / settlement statement", "closing_date", -3),
        ("Closing", "closing_date", 0),
        ("Send closing documents to your broker", "closing_date", 1),
        ("Ask for a review and referrals", "closing_date", 7),
    ],
    "seller": [
        ("Send executed contract to your broker / title company", "effective_date", 1),
        ("Confirm buyer's escrow deposit received", "escrow_due", 1),
        ("Order HOA/condo estoppel and loan payoff", "effective_date", 5),
        ("Coordinate inspection access", "effective_date", 3),
        ("Handle any repair requests before inspection period ends", "inspection_deadline", -1),
        ("Confirm additional deposit received", "addl_escrow_due", 1),
        ("Coordinate appraisal access", "appraisal_date", 0),
        ("Confirm buyer's loan approval", "financing_deadline", 0),
        ("Remind seller to schedule utility shutoff / transfer", "closing_date", -7),
        ("Review settlement statement", "closing_date", -3),
        ("Closing", "closing_date", 0),
        ("Send closing documents to your broker", "closing_date", 1),
        ("Ask for a review and referrals", "closing_date", 7),
    ],
    "tenant": [
        ("Submit rental application", "effective_date", 0),
        ("Confirm application approved", "effective_date", 3),
        ("Lease signed by all parties", "closing_date", -5),
        ("Deposit and first month's rent collected", "closing_date", -3),
        ("Move-in inspection with photos", "closing_date", 0),
        ("Keys handed over", "closing_date", 0),
        ("Send lease file to your broker", "closing_date", 1),
    ],
    "landlord": [
        ("Signed listing / leasing agreement sent to broker", "effective_date", 1),
        ("Photos and rental listing live", "effective_date", 3),
        ("Screen applicants with the same written criteria for everyone", "effective_date", 7),
        ("Lease signed by all parties", "closing_date", -5),
        ("Deposit and first month's rent collected", "closing_date", -3),
        ("Move-in inspection with photos", "closing_date", 0),
        ("Send lease file to your broker", "closing_date", 1),
    ],
    "referral": [
        ("Signed referral agreement sent to your broker", "effective_date", 1),
        ("Check in with the receiving agent", "effective_date", 14),
        ("Confirm closing and referral fee paid to your broker", "closing_date", 7),
    ],
}


def commission(deal):
    """Returns dict with gross, referral, your share and net (all dollars)."""
    price = deal.get("price") or 0
    gross = deal.get("commission_flat") or (price * (deal.get("commission_pct") or 0) / 100)
    referral = gross * (deal.get("referral_pct") or 0) / 100
    split = deal.get("split_pct")
    split = 100 if split is None else split
    share = (gross - referral) * split / 100
    net = share - (deal.get("fees") or 0)
    return {"gross": gross, "referral": referral, "share": share, "net": net}


def gcal_all_day(title, date_str, details=""):
    d = dt.datetime.strptime(date_str[:10], "%Y-%m-%d").date()
    q = {"action": "TEMPLATE", "text": title, "dates": f"{d:%Y%m%d}/{d + dt.timedelta(days=1):%Y%m%d}", "details": details}
    return "https://calendar.google.com/calendar/render?" + urlencode(q)


def build_checklist(conn, deal, replace=False):
    if replace:
        conn.execute("DELETE FROM deal_items WHERE deal_id=? AND done=0", (deal["id"],))
    elif conn.execute("SELECT 1 FROM deal_items WHERE deal_id=?", (deal["id"],)).fetchone():
        return 0
    n = 0
    for i, (title, field, offset) in enumerate(CHECKLISTS.get(deal["side"], [])):
        base = deal.get(field)
        due = add_days(base, offset) if base else None
        conn.execute("INSERT INTO deal_items(deal_id, title, due_date, sort) VALUES(?,?,?,?)", (deal["id"], title, due, i))
        n += 1
    return n


def deal_deadlines(conn, days=7, user_scope=("", [])):
    """Upcoming checklist items and key dates across open deals."""
    today = local_today()
    end = (today + dt.timedelta(days=days)).isoformat()
    sc, sp = user_scope
    items = conn.execute(
        "SELECT i.*, d.title AS deal_title, d.id AS did, p.address FROM deal_items i JOIN deals d ON d.id=i.deal_id "
        "LEFT JOIN properties p ON p.id=d.property_id "
        f"WHERE i.done=0 AND d.status='open' AND i.due_date IS NOT NULL AND i.due_date<=? {sc} ORDER BY i.due_date",
        (end, *sp),
    ).fetchall()
    return items


def init(app):
    app.jinja_env.globals.update(STAGES=STAGES, STAGE_LABELS=STAGE_LABELS, SIDES=SIDES, SIDE_LABELS=SIDE_LABELS,
                                 DATE_FIELDS=DATE_FIELDS, commission=commission, gcal_all_day=gcal_all_day)

    def _deal(did):
        r = g.db.execute("SELECT * FROM deals WHERE id=?", (did,)).fetchone()
        if not r:
            abort(404)
        if not permissions.can_see_deal(g.db, did):
            security.deny()
        return dict(r)

    @app.route("/pipeline")
    def pipeline():
        sc, sp = scope("d")
        show_closed = request.args.get("closed") == "1"
        rows = g.db.execute(
            "SELECT d.*, l.first_name, l.last_name, p.address, p.city FROM deals d LEFT JOIN leads l ON l.id=d.lead_id "
            f"LEFT JOIN properties p ON p.id=d.property_id WHERE 1=1 {sc} ORDER BY d.updated_at DESC", sp
        ).fetchall()
        cols = {k: [] for k, _ in STAGES}
        totals = {k: 0 for k, _ in STAGES}
        for r in rows:
            d = dict(r)
            d["c"] = commission(d)
            nxt = g.db.execute("SELECT title, due_date FROM deal_items WHERE deal_id=? AND done=0 AND due_date IS NOT NULL ORDER BY due_date LIMIT 1",
                               (d["id"],)).fetchone()
            d["next_item"] = dict(nxt) if nxt else None
            cols[d["stage"]].append(d)
            totals[d["stage"]] += d["c"]["net"]
        open_value = sum(totals[k] for k in OPEN_STAGES)
        return render_template("pipeline.html", cols=cols, totals=totals, open_value=open_value,
                               show_closed=show_closed, today=local_today().isoformat())

    @app.route("/deals/new", methods=["GET", "POST"])
    def deal_new():
        if request.method == "POST":
            f = request.form
            lead_id = int(f["lead_id"]) if (f.get("lead_id") or "").isdigit() else None
            if lead_id and not permissions.can_see_contact(g.db, lead_id):
                security.deny()
            if f.get("side", "buyer") not in SIDE_LABELS or f.get("stage", "lead") not in STAGE_LABELS:
                abort(400)
            pid = permissions.safe_property_upsert(g.db, {"address": f.get("address", ""), "city": f.get("city", ""), "zip": f.get("zip", "")})
            assigned = None
            if lead_id:
                lead = core.get_lead(g.db, lead_id)
                assigned = lead.get("assigned_to") if lead else None
            if permissions.current_user_id() and not permissions.can("deals.assign"):
                assigned = permissions.current_user_id()  # agents' deals are always their own
            elif permissions.current_user_id() and not assigned:
                assigned = permissions.current_user_id()
            cur = g.db.execute(
                "INSERT INTO deals(lead_id, property_id, title, side, stage, status, price, commission_pct, commission_flat, split_pct, fees, referral_pct, "
                "assigned_to, created_at, updated_at) VALUES(?,?,?,?,?,'open',?,?,?,?,?,?,?,?,?)",
                (lead_id, pid, f.get("title", "").strip(), f.get("side", "buyer"), f.get("stage", "lead"),
                 to_dollars(f.get("price")), to_float(f.get("commission_pct")), to_dollars(f.get("commission_flat")),
                 to_float(f.get("split_pct")), to_dollars(f.get("fees")) or 0, to_float(f.get("referral_pct")) or 0,
                 assigned, now_iso(), now_iso()),
            )
            did = cur.lastrowid
            if lead_id:
                core.log(g.db, lead_id, "deal", f"Deal started: {SIDE_LABELS.get(f.get('side'), '')} {f.get('address', '')}".strip())
            commit()
            flash("Deal created. Add the contract dates when it goes under contract.", "ok")
            return redirect(url_for("deal_detail", did=did))
        lead = prop = None
        if (request.args.get("lead_id") or "").isdigit() and permissions.can_see_contact(g.db, int(request.args["lead_id"])):
            lead = core.get_lead(g.db, int(request.args["lead_id"]))
        if (request.args.get("property_id") or "").isdigit() and permissions.can_see_property(g.db, int(request.args["property_id"])):
            prop = core.get_property(g.db, int(request.args["property_id"]))
        side = "buyer"
        if lead and lead["lead_type"] in ("seller", "landlord"):
            side = lead["lead_type"]
        elif lead and lead["lead_type"] == "renter":
            side = "tenant"
        sc, sp = permissions.contact_scope("l")
        contacts = g.db.execute(f"SELECT id, first_name, last_name, email, lead_type FROM leads l WHERE do_not_contact=0 {sc} "
                                "ORDER BY last_name, first_name LIMIT 1000", sp).fetchall()
        return render_template("deal_new.html", lead=lead, prop=prop or {}, side=side, contacts=contacts)

    @app.route("/deals/<int:did>", methods=["GET", "POST"])
    def deal_detail(did):
        d = _deal(did)
        if request.method == "POST":
            f = request.form
            a = "delete" if f.get("delete") else f.get("action", "save")
            if a in ("delete",) and not permissions.can("deals.delete"):
                security.deny()
            if a == "people":
                if not permissions.can("deals.assign"):
                    security.deny()
                vals = {}
                for col in ("assigned_to", "coordinator_id"):
                    v = f.get(col, "")
                    if v == "" or (v.isdigit() and g.db.execute("SELECT 1 FROM users WHERE id=? AND active=1", (int(v),)).fetchone()):
                        vals[col] = int(v) if v else None
                if vals:
                    g.db.execute(f"UPDATE deals SET {', '.join(f'{k}=?' for k in vals)}, updated_at=? WHERE id=?",
                                 (*vals.values(), now_iso(), did))
                    audit.log("deal.people_changed", entity="deal", entity_id=did,
                              detail=", ".join(f"{k}={v}" for k, v in vals.items()))
                    flash("Saved.", "ok")
            elif a == "save":
                vals = {
                    "title": f.get("title", "").strip(), "side": f.get("side", d["side"]),
                    "price": to_dollars(f.get("price")), "commission_pct": to_float(f.get("commission_pct")),
                    "commission_flat": to_dollars(f.get("commission_flat")), "split_pct": to_float(f.get("split_pct")),
                    "fees": to_dollars(f.get("fees")) or 0, "referral_pct": to_float(f.get("referral_pct")) or 0,
                    "broker_file_url": security.safe_external_url(f.get("broker_file_url", "")), "notes": f.get("notes", ""),
                    "updated_at": now_iso(),
                }
                if vals["side"] not in SIDE_LABELS:
                    vals["side"] = d["side"]
                if not permissions.can("deals.financials"):
                    # Transaction coordinators manage dates and checklists, not commission terms.
                    for k in ("price", "commission_pct", "commission_flat", "split_pct", "fees", "referral_pct"):
                        vals.pop(k, None)
                for k, _ in DATE_FIELDS:
                    vals[k] = to_date(f.get(k, ""))
                if f.get("fill_defaults") and vals.get("effective_date"):
                    for k, off in FL_DEFAULT_OFFSETS.items():
                        if not vals.get(k):
                            vals[k] = add_days(vals["effective_date"], off)
                g.db.execute(f"UPDATE deals SET {', '.join(f'{k}=?' for k in vals)} WHERE id=?", (*vals.values(), did))
                d.update(vals)
                # Re-date open checklist items that hang off a changed date
                if g.db.execute("SELECT 1 FROM deal_items WHERE deal_id=?", (did,)).fetchone() and f.get("redate"):
                    build_checklist(g.db, d, replace=True)
                flash("Saved.", "ok")
            elif a == "stage":
                st = f.get("stage")
                if st in STAGE_LABELS:
                    status = "closed" if st == "closed" else "lost" if st == "lost" else "open"
                    g.db.execute("UPDATE deals SET stage=?, status=?, closed_at=?, updated_at=? WHERE id=?",
                                 (st, status, now_iso() if status == "closed" else None, now_iso(), did))
                    if d["lead_id"]:
                        core.log(g.db, d["lead_id"], "deal", f"Deal moved to {STAGE_LABELS[st]}")
                        if st == "under_contract":
                            core.set_status(g.db, d["lead_id"], "client", "under contract")
                            import crm
                            crm.advance_to(g.db, d["lead_id"], "under_contract", "deal under contract")
                        elif st == "closed":
                            lead = core.get_lead(g.db, d["lead_id"])
                            core.set_status(g.db, d["lead_id"], "closed", "deal closed")
                            # Becomes a past client: check-ins and home anniversary from now on
                            roles = core.roles_of(lead) + ["past_client"]
                            patch = {"roles": roles}
                            if d["side"] == "buyer" and d.get("closing_date") and not lead.get("home_anniversary"):
                                patch["home_anniversary"] = d["closing_date"]
                            core.update_lead(g.db, d["lead_id"], patch)
                    d["stage"] = st
                    if st == "under_contract":
                        n = build_checklist(g.db, d)
                        if n:
                            flash(f"Under contract! Added a {n}-step checklist. Add the contract dates so each step gets a due date.", "ok")
                    if st == "closed":
                        flash("Closed! It's now in Money, and the client became a past client (anniversary and check-in reminders).", "ok")
            elif a == "checklist":
                n = build_checklist(g.db, d, replace=bool(f.get("replace")))
                flash(f"Checklist built ({n} steps)." if n else "This deal already has a checklist.", "ok")
            elif a == "item_done":
                g.db.execute("UPDATE deal_items SET done=1, done_at=? WHERE id=? AND deal_id=?", (now_iso(), int(f["item_id"]), did))
                g.db.execute("UPDATE tasks SET done=1, done_at=?, outcome='Done' WHERE deal_id=? AND done=0 AND title LIKE ?",
                             (now_iso(), did, f"%{f.get('item_title', '')}%"))
            elif a == "item_undo":
                g.db.execute("UPDATE deal_items SET done=0, done_at=NULL WHERE id=? AND deal_id=?", (int(f["item_id"]), did))
            elif a == "item_add":
                title = f.get("title", "").strip()
                if title:
                    n = g.db.execute("SELECT COUNT(*) FROM deal_items WHERE deal_id=?", (did,)).fetchone()[0]
                    g.db.execute("INSERT INTO deal_items(deal_id, title, due_date, sort) VALUES(?,?,?,?)",
                                 (did, title, to_date(f.get("due_date", "")), n))
            elif a == "item_delete":
                g.db.execute("DELETE FROM deal_items WHERE id=? AND deal_id=?", (int(f["item_id"]), did))
            elif a == "delete":
                g.db.execute("DELETE FROM deals WHERE id=?", (did,))
                audit.log("deal.deleted", entity="deal", entity_id=did, detail=d.get("title") or "")
                commit()
                flash("Deal deleted.", "ok")
                return redirect(url_for("pipeline"))
            commit()
            return redirect(url_for("deal_detail", did=did))
        lead = core.get_lead(g.db, d["lead_id"]) if d["lead_id"] and permissions.can_see_contact(g.db, d["lead_id"]) else None
        prop = core.get_property(g.db, d["property_id"]) if d["property_id"] else None
        items = g.db.execute("SELECT * FROM deal_items WHERE deal_id=? ORDER BY done, due_date IS NULL, due_date, sort", (did,)).fetchall()
        return render_template("deal_detail.html", d=d, lead=lead, prop=prop, items=items, c=commission(d),
                               today=local_today().isoformat(), defaults=FL_DEFAULT_OFFSETS)
