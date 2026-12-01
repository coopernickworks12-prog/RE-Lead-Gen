"""Phase 6: rentals and leasing. Rental listings, matching renters, showings,
applications and leases (with renewal reminders 60 days out). Also covers your
own rental properties later: tick "my own rental" on a property.
"""
from flask import abort, flash, g, redirect, render_template, request, url_for

import audit
import core
import engine
import permissions
import security
from web import commit, local_today, now_iso, to_date, to_dollars

APP_STATUSES = [("received", "Received"), ("screening", "Screening"), ("approved", "Approved"),
                ("denied", "Denied"), ("withdrawn", "Withdrawn"), ("leased", "Leased")]


def matching_renters(conn, prop):
    """Renters whose budget covers the rent and whose area mentions the city (if they gave one).
    Only contacts the signed-in person may see."""
    sc, sp = permissions.contact_scope("l")
    rows = conn.execute(
        "SELECT * FROM leads l WHERE (lead_type='renter' OR roles LIKE '%,renter,%') AND do_not_contact=0 "
        f"AND status NOT IN ('dead','closed') AND has_agent=0 {sc}", sp
    ).fetchall()
    out = []
    city = (prop.get("city") or "").lower()
    for r in rows:
        budget = r["price_max"]
        if prop.get("rent") and budget and budget < prop["rent"]:
            continue
        area = (r["area"] or "").lower()
        if city and area and city not in area and area not in city:
            continue
        out.append(dict(r))
    return out


def init(app):
    app.jinja_env.globals.update(APP_STATUSES=APP_STATUSES)

    @app.route("/rentals", methods=["GET", "POST"])
    def rentals():
        if request.method == "POST":
            f = request.form
            form = {**f.to_dict(), "for_rent": "1"}
            form["photo_url"] = security.safe_external_url(form.get("photo_url"))
            if (form.get("landlord_lead_id") or "").isdigit() and not permissions.can_see_contact(g.db, int(form["landlord_lead_id"])):
                form.pop("landlord_lead_id")
            pid = permissions.safe_property_upsert(g.db, form)
            if not pid:
                flash("Add the property address." if not form.get("address", "").strip()
                      else "That address is already on file under someone else's records. Ask the owner for access.", "error")
                return redirect(url_for("rentals"))
            g.db.execute("UPDATE properties SET for_rent=1 WHERE id=?", (pid,))
            commit()
            flash("Rental listed. Check the matching renters below.", "ok")
            return redirect(url_for("rental_detail", pid=pid))
        psc, psp = permissions.property_scope("p")
        csub, csp = permissions.visible_contact_ids_sql("v")
        listings = g.db.execute(
            "SELECT p.*, (SELECT COUNT(*) FROM applications WHERE property_id=p.id AND status IN ('received','screening')) AS open_apps, "
            "l.first_name AS ll_first, l.last_name AS ll_last FROM properties p LEFT JOIN leads l ON l.id=p.landlord_lead_id "
            f"WHERE p.for_rent=1 {psc} ORDER BY p.available_date", psp
        ).fetchall()
        today = local_today().isoformat()
        leases = g.db.execute(
            "SELECT s.*, p.address, p.own_rental, t.first_name AS t_first, t.last_name AS t_last FROM leases s "
            "LEFT JOIN properties p ON p.id=s.property_id LEFT JOIN leads t ON t.id=s.tenant_lead_id "
            f"WHERE s.status='active' AND (s.tenant_lead_id IN ({csub}) OR s.landlord_lead_id IN ({csub})) ORDER BY s.end_date",
            (*csp, *csp)).fetchall()
        showings = g.db.execute(
            "SELECT a.*, l.first_name, l.last_name, p.address FROM appointments a LEFT JOIN leads l ON l.id=a.lead_id "
            "LEFT JOIN properties p ON p.id=a.property_id WHERE a.kind='rental_showing' AND a.status='scheduled' AND a.starts_at>=? "
            f"AND (a.lead_id IN ({csub}) OR (a.lead_id IS NULL AND a.property_id IN (SELECT p.id FROM properties p WHERE 1=1 {psc}))) "
            "ORDER BY a.starts_at LIMIT 20",
            (now_iso(), *csp, *psp),
        ).fetchall()
        apps = g.db.execute(
            "SELECT a.*, l.first_name, l.last_name, p.address FROM applications a LEFT JOIN leads l ON l.id=a.lead_id "
            "LEFT JOIN properties p ON p.id=a.property_id WHERE a.status IN ('received','screening','approved') "
            f"AND a.lead_id IN ({csub}) ORDER BY a.created_at DESC", csp
        ).fetchall()
        sc, sp = permissions.contact_scope("l")
        renters = g.db.execute(f"SELECT COUNT(*) FROM leads l WHERE (lead_type='renter' OR roles LIKE '%,renter,%') {sc}", sp).fetchone()[0]
        return render_template("rentals.html", listings=listings, leases=leases, showings=showings, apps=apps,
                               renters=renters, today=today)

    @app.route("/rentals/<int:pid>", methods=["GET", "POST"])
    def rental_detail(pid):
        p = core.get_property(g.db, pid)
        if not p:
            abort(404)
        if not permissions.can_see_property(g.db, pid):
            security.deny()

        def contact_id(field):
            """A contact picked in the form, only if this person may see it."""
            v = request.form.get(field) or ""
            if not v.isdigit():
                return None
            if not permissions.can_see_contact(g.db, int(v)):
                security.deny()
            return int(v)

        if request.method == "POST":
            f = request.form
            a = f.get("action")
            if a == "showing":
                lead_id = contact_id("lead_id")
                import datetime as dt
                from util import iso, tz_of
                try:
                    when = dt.datetime.strptime(f.get("when", ""), "%Y-%m-%dT%H:%M").replace(tzinfo=tz_of(g.s))
                except ValueError:
                    flash("Pick a date and time.", "error")
                    return redirect(url_for("rental_detail", pid=pid))
                name = ""
                if lead_id:
                    ld = core.get_lead(g.db, lead_id)
                    name = f"{ld['first_name']} {ld['last_name']}".strip()
                g.db.execute(
                    "INSERT INTO appointments(lead_id, property_id, title, kind, starts_at, minutes, location, created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (lead_id, pid, f"Rental showing: {p['address']}" + (f" with {name}" if name else ""), "rental_showing",
                     iso(when), 30, p["address"], now_iso()),
                )
                if lead_id:
                    core.log(g.db, lead_id, "appointment", f"Rental showing booked at {p['address']}")
                flash("Showing booked.", "ok")
            elif a == "application":
                lead_id = contact_id("lead_id")
                g.db.execute("INSERT INTO applications(lead_id, property_id, status, submitted_at, notes, created_at) VALUES(?,?,?,?,?,?)",
                             (lead_id, pid, "received", to_date(f.get("submitted_at", "")) or local_today().isoformat(), f.get("notes", ""), now_iso()))
                if lead_id:
                    core.log(g.db, lead_id, "application", f"Rental application received for {p['address']}")
                flash("Application added.", "ok")
            elif a == "app_status":
                aid = int(f["id"]) if (f.get("id") or "").isdigit() else 0
                st = f.get("status")
                ap = g.db.execute("SELECT * FROM applications WHERE id=? AND property_id=?", (aid, pid)).fetchone()
                if not ap or st not in dict(APP_STATUSES):
                    abort(400)
                if ap["lead_id"] and not permissions.can_see_contact(g.db, ap["lead_id"]):
                    security.deny()
                g.db.execute("UPDATE applications SET status=? WHERE id=? AND property_id=?", (st, aid, pid))
                if ap and ap["lead_id"]:
                    core.log(g.db, ap["lead_id"], "application", f"Application for {p['address']}: {st}")
            elif a == "lease":
                tenant = contact_id("tenant_lead_id")
                g.db.execute(
                    "INSERT INTO leases(property_id, tenant_lead_id, landlord_lead_id, start_date, end_date, rent, deposit, status, notes, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (pid, tenant, p.get("landlord_lead_id"), to_date(f.get("start_date", "")), to_date(f.get("end_date", "")),
                     to_dollars(f.get("rent")) or p.get("rent"), to_dollars(f.get("deposit")), "active", f.get("notes", ""), now_iso()),
                )
                if f.get("unlist"):
                    g.db.execute("UPDATE properties SET for_rent=0 WHERE id=?", (pid,))
                g.db.execute("UPDATE applications SET status='leased' WHERE property_id=? AND lead_id=? AND status IN ('received','screening','approved')",
                             (pid, tenant))
                if tenant:
                    core.log(g.db, tenant, "lease", f"Lease recorded for {p['address']}")
                    lead = core.get_lead(g.db, tenant)
                    core.update_lead(g.db, tenant, {"roles": core.roles_of(lead) + ["past_client"]})
                flash("Lease saved. You'll get a reminder 60 days before it ends.", "ok")
            elif a == "lease_end":
                lid = int(f["id"]) if (f.get("id") or "").isdigit() else 0
                ls = g.db.execute("SELECT * FROM leases WHERE id=? AND property_id=?", (lid, pid)).fetchone()
                if not ls or f.get("status", "ended") not in ("ended", "renewed", "active", "terminated"):
                    abort(400)
                if not permissions.sees_all_contacts() and not any(
                        x and permissions.can_see_contact(g.db, x) for x in (ls["tenant_lead_id"], ls["landlord_lead_id"])):
                    security.deny()
                g.db.execute("UPDATE leases SET status=? WHERE id=? AND property_id=?", (f.get("status", "ended"), lid, pid))
            elif a == "email_matches":
                allowed = {r["id"] for r in matching_renters(g.db, p)}
                ids = [int(x) for x in f.getlist("match_ids") if x.isdigit() and int(x) in allowed]
                if not ids:
                    flash("Select at least one renter.", "error")
                else:
                    subject = f"Rental available: {p['address']}"
                    rent = f"${p['rent']:,}/month" if p.get("rent") else ""
                    facts = " · ".join(x for x in [f"{p['beds']} bd" if p.get("beds") else "", f"{p['baths']:g} ba" if p.get("baths") else "", rent] if x)
                    body = (f"Hi {{first_name}},\n\nA rental just came up that may fit what you're looking for:\n\n{p['address']}, {p.get('city') or ''}\n{facts}\n"
                            + (f"Available {p['available_date']}\n" if p.get("available_date") else "")
                            + (f"Pets: {p['pets']}\n" if p.get("pets") else "")
                            + "\nWant to see it? Just reply with a couple of times that work for you.\n\n{agent_first}")
                    cur = g.db.execute("INSERT INTO broadcasts(subject, body, audience, status, created_at) VALUES(?,?,?,?,?)",
                                       (subject, body, f"rental match {pid}", "sending", now_iso()))
                    bid = cur.lastrowid
                    for i in ids:
                        g.db.execute("INSERT INTO broadcast_recipients(broadcast_id, lead_id, status) VALUES(?,?,'pending')", (bid, i))
                    commit()
                    n = engine.run_broadcasts(max_seconds=15)
                    flash(f"Emailed {n} renter(s){' (preview mode)' if g.s.get('dry_run') == '1' else ''}. Anyone left goes out on the next run.", "ok")
            commit()
            return redirect(url_for("rental_detail", pid=pid))
        matches = matching_renters(g.db, p)
        csub, csp = permissions.visible_contact_ids_sql("v")
        apps = g.db.execute("SELECT a.*, l.first_name, l.last_name, l.email, l.phone FROM applications a LEFT JOIN leads l ON l.id=a.lead_id "
                            f"WHERE a.property_id=? AND a.lead_id IN ({csub}) ORDER BY a.created_at DESC", (pid, *csp)).fetchall()
        leases = g.db.execute("SELECT s.*, t.first_name AS t_first, t.last_name AS t_last FROM leases s LEFT JOIN leads t ON t.id=s.tenant_lead_id "
                              f"WHERE s.property_id=? AND (s.tenant_lead_id IN ({csub}) OR s.landlord_lead_id IN ({csub})) "
                              "ORDER BY s.start_date DESC", (pid, *csp, *csp)).fetchall()
        showings = g.db.execute("SELECT a.*, l.first_name, l.last_name FROM appointments a LEFT JOIN leads l ON l.id=a.lead_id "
                                f"WHERE a.property_id=? AND (a.lead_id IS NULL OR a.lead_id IN ({csub})) ORDER BY a.starts_at DESC",
                                (pid, *csp)).fetchall()
        sc, sp = permissions.contact_scope("l")
        renters = g.db.execute("SELECT id, first_name, last_name, email FROM leads l WHERE (lead_type='renter' OR roles LIKE '%,renter,%') "
                               f"AND do_not_contact=0 {sc} ORDER BY last_name, first_name", sp).fetchall()
        landlord = (core.get_lead(g.db, p["landlord_lead_id"])
                    if p.get("landlord_lead_id") and permissions.can_see_contact(g.db, p["landlord_lead_id"]) else None)
        return render_template("rental_detail.html", p=p, matches=matches, apps=apps, leases=leases, showings=showings,
                               renters=renters, landlord=landlord)
