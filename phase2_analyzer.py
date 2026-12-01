"""Phase 2: investor deal analyzer and property records."""
import json

from flask import abort, flash, g, redirect, render_template, request, url_for

import analyzer
import audit
import core
import permissions
import security
from web import commit, now_iso


def _contacts_for_picker():
    if not permissions.can("contacts.view"):
        return []
    sc, sp = permissions.contact_scope("l")
    return g.db.execute(
        "SELECT id, first_name, last_name, email, lead_type FROM leads l "
        f"WHERE (lead_type='investor' OR roles LIKE '%,investor,%' OR lead_type IN ('buyer','seller','landlord')) {sc} "
        "ORDER BY (lead_type='investor') DESC, last_name, first_name LIMIT 500", sp
    ).fetchall()


def _analysis_or_deny(aid):
    row = g.db.execute("SELECT * FROM analyses WHERE id=?", (aid,)).fetchone()
    if not row:
        abort(404)
    if not permissions.can_see_analysis(g.db, aid):
        security.deny()
    return row


def _property_or_deny(pid):
    prop = core.get_property(g.db, pid)
    if not prop:
        abort(404)
    if not permissions.can_see_property(g.db, pid):
        security.deny()
    return prop


def init(app):
    @app.route("/analyzer")
    def analyzer_list():
        sc, sp = permissions.analysis_scope("a")
        rows = g.db.execute(
            "SELECT a.*, p.address, p.city, l.first_name, l.last_name FROM analyses a "
            "LEFT JOIN properties p ON p.id=a.property_id LEFT JOIN leads l ON l.id=a.lead_id "
            f"WHERE 1=1 {sc} ORDER BY a.updated_at DESC LIMIT 300", sp
        ).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            d["res"] = json.loads(r["results"] or "{}")
            items.append(d)
        return render_template("analyzer_list.html", items=items)

    def _save(aid, form):
        inputs = analyzer.clean_inputs(form)
        results = analyzer.analyze(inputs)
        pid = None
        if form.get("address", "").strip():
            pid = permissions.safe_property_upsert(
                g.db, {k: form.get(k, "") for k in ("address", "city", "zip", "beds", "baths", "sqft", "year_built", "property_type")}
                | {"list_price": form.get("purchase_price", "")})
        lead_id = int(form["lead_id"]) if (form.get("lead_id") or "").isdigit() else None
        if lead_id and not permissions.can_see_contact(g.db, lead_id):
            security.deny()
        name = form.get("name", "").strip() or (form.get("address", "").strip() or "Untitled deal")
        strategy = form.get("strategy", "rental")
        if aid:
            g.db.execute(
                "UPDATE analyses SET property_id=?, lead_id=?, name=?, strategy=?, inputs=?, results=?, updated_at=? WHERE id=?",
                (pid, lead_id, name, strategy, json.dumps(inputs), json.dumps(results), now_iso(), aid),
            )
        else:
            cur = g.db.execute(
                "INSERT INTO analyses(property_id, lead_id, name, strategy, inputs, results, created_by, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (pid, lead_id, name, strategy, json.dumps(inputs), json.dumps(results), permissions.current_user_id(),
                 now_iso(), now_iso()),
            )
            aid = cur.lastrowid
            if lead_id:
                core.log(g.db, lead_id, "analysis", f"Deal analysis created: {name}")
        commit()
        return aid

    @app.route("/analyzer/new", methods=["GET", "POST"])
    def analyzer_new():
        if request.method == "POST":
            aid = _save(None, request.form)
            flash("Analysis saved.", "ok")
            return redirect(url_for("analyzer_edit", aid=aid))
        inputs = dict(analyzer.DEFAULTS)
        prop = {}
        if (request.args.get("property_id") or "").isdigit() and permissions.can_see_property(g.db, int(request.args["property_id"])):
            prop = core.get_property(g.db, int(request.args["property_id"])) or {}
            if prop.get("list_price"):
                inputs["purchase_price"] = prop["list_price"]
            if prop.get("rent"):
                inputs["rent"] = prop["rent"]
        a = {"id": None, "name": "", "strategy": request.args.get("strategy", "rental"),
             "lead_id": int(request.args["lead_id"]) if (request.args.get("lead_id") or "").isdigit() else None}
        return render_template("analyzer_form.html", a=a, inputs=inputs, prop=prop, res=analyzer.analyze(inputs),
                               fields=analyzer.FIELDS, groups=analyzer.GROUPS, contacts=_contacts_for_picker(), saved=False)

    @app.route("/analyzer/<int:aid>", methods=["GET", "POST"])
    def analyzer_edit(aid):
        row = _analysis_or_deny(aid)
        if request.method == "POST":
            if request.form.get("action") == "delete":
                g.db.execute("DELETE FROM analyses WHERE id=?", (aid,))
                audit.log("analysis.deleted", entity="analysis", entity_id=aid, detail=row["name"])
                commit()
                flash("Analysis deleted.", "ok")
                return redirect(url_for("analyzer_list"))
            _save(aid, request.form)
            flash("Saved and recalculated.", "ok")
            return redirect(url_for("analyzer_edit", aid=aid))
        a = dict(row)
        inputs = {**analyzer.DEFAULTS, **json.loads(a["inputs"] or "{}")}
        prop = core.get_property(g.db, a["property_id"]) if a["property_id"] else {}
        return render_template("analyzer_form.html", a=a, inputs=inputs, prop=prop or {}, res=analyzer.analyze(inputs),
                               fields=analyzer.FIELDS, groups=analyzer.GROUPS, contacts=_contacts_for_picker(), saved=True)

    @app.route("/analyzer/<int:aid>/summary")
    def analyzer_summary(aid):
        a = dict(_analysis_or_deny(aid))
        inputs = {**analyzer.DEFAULTS, **json.loads(a["inputs"] or "{}")}
        prop = core.get_property(g.db, a["property_id"]) if a["property_id"] else {}
        lead = core.get_lead(g.db, a["lead_id"]) if a["lead_id"] and permissions.can_see_contact(g.db, a["lead_id"]) else None
        return render_template("analyzer_summary.html", a=a, inputs=inputs, prop=prop or {}, lead=lead,
                               res=analyzer.analyze(inputs), fields=analyzer.FIELDS)

    # ------------------------------------------------------------ properties
    @app.route("/properties", methods=["GET", "POST"])
    def properties():
        if request.method == "POST":
            form = request.form.to_dict()
            form["photo_url"] = security.safe_external_url(form.get("photo_url"))
            pid = permissions.safe_property_upsert(g.db, form)
            if not pid:
                flash("Add an address." if not form.get("address", "").strip()
                      else "That address is already on file under someone else's records. Ask the owner for access.", "error")
                return redirect(url_for("properties"))
            commit()
            return redirect(url_for("property_detail", pid=pid))
        q = request.args.get("q", "").strip().lower()
        sql = ("SELECT p.*, (SELECT COUNT(*) FROM analyses WHERE property_id=p.id) AS n_analyses, "
               "(SELECT COUNT(*) FROM deals WHERE property_id=p.id) AS n_deals FROM properties p")
        sc, sp = permissions.property_scope("p")
        sql += f" WHERE 1=1 {sc}"
        params = list(sp)
        if q:
            sql += " AND (lower(p.address) LIKE ? OR lower(p.city) LIKE ? OR p.zip LIKE ? OR lower(p.mls_number) LIKE ?)"
            params += [f"%{q}%"] * 4
        rows = g.db.execute(sql + " ORDER BY p.updated_at DESC LIMIT 500", params).fetchall()
        return render_template("properties.html", rows=rows, q=q)

    @app.route("/properties/<int:pid>", methods=["GET", "POST"])
    def property_detail(pid):
        prop = _property_or_deny(pid)
        if request.method == "POST":
            if request.form.get("action") == "delete":
                if not permissions.can("properties.delete"):
                    security.deny()
                g.db.execute("DELETE FROM properties WHERE id=?", (pid,))
                audit.log("property.deleted", entity="property", entity_id=pid, detail=prop["address"])
                commit()
                flash("Property deleted.", "ok")
                return redirect(url_for("properties"))
            d = core.clean_property(request.form.to_dict())
            if "photo_url" in d:
                d["photo_url"] = security.safe_external_url(d["photo_url"])
            ll = request.form.get("landlord_lead_id", "")
            if "landlord_lead_id" in request.form:
                d["landlord_lead_id"] = int(ll) if ll.isdigit() and permissions.can_see_contact(g.db, int(ll)) else (
                    prop.get("landlord_lead_id") if ll.isdigit() else None)
            if "for_rent" not in request.form:
                d["for_rent"] = 0
            if "own_rental" not in request.form:
                d["own_rental"] = 0
            d["updated_at"] = now_iso()
            g.db.execute(f"UPDATE properties SET {', '.join(f'{k}=?' for k in d)} WHERE id=?", (*d.values(), pid))
            commit()
            flash("Saved.", "ok")
            return redirect(url_for("property_detail", pid=pid))
        asc, asp = permissions.analysis_scope("a")
        analyses = [dict(r, res=json.loads(r["results"] or "{}")) for r in g.db.execute(
            f"SELECT * FROM analyses a WHERE property_id=? {asc} ORDER BY updated_at DESC", (pid, *asp)).fetchall()]
        dsc, dsp = permissions.deal_scope("d")
        deals = g.db.execute(
            "SELECT d.*, l.first_name, l.last_name FROM deals d LEFT JOIN leads l ON l.id=d.lead_id "
            f"WHERE d.property_id=? {dsc} ORDER BY d.created_at DESC", (pid, *dsp)).fetchall()
        csub, csp = permissions.visible_contact_ids_sql("v")
        if not permissions.can("rentals.view"):
            csub, csp = "SELECT NULL", []
        leases = g.db.execute(
            "SELECT s.*, t.first_name AS t_first, t.last_name AS t_last FROM leases s LEFT JOIN leads t ON t.id=s.tenant_lead_id "
            f"WHERE s.property_id=? AND (s.tenant_lead_id IN ({csub}) OR s.landlord_lead_id IN ({csub})) ORDER BY s.start_date DESC",
            (pid, *csp, *csp)).fetchall()
        apps = g.db.execute(
            "SELECT a.*, l.first_name, l.last_name FROM applications a LEFT JOIN leads l ON l.id=a.lead_id "
            f"WHERE a.property_id=? AND a.lead_id IN ({csub}) ORDER BY a.created_at DESC", (pid, *csp)).fetchall()
        lsc, lsp = permissions.contact_scope("l")
        landlords = g.db.execute(
            f"SELECT id, first_name, last_name FROM leads l WHERE (lead_type='landlord' OR roles LIKE '%,landlord,%') {lsc} "
            "ORDER BY last_name", lsp).fetchall() if permissions.can("contacts.view") else []
        return render_template("property_detail.html", p=prop, analyses=analyses, deals=deals, leases=leases,
                               apps=apps, landlords=landlords)

    # analyses shown on a contact's page
    @app.context_processor
    def _analyses_for_contact():
        def analyses_for(lead_id):
            sc, sp = permissions.analysis_scope("a")
            return [dict(r, res=json.loads(r["results"] or "{}")) for r in g.db.execute(
                "SELECT a.*, p.address FROM analyses a LEFT JOIN properties p ON p.id=a.property_id "
                f"WHERE a.lead_id=? {sc} ORDER BY a.updated_at DESC", (lead_id, *sp)).fetchall()]
        return {"analyses_for": analyses_for}
