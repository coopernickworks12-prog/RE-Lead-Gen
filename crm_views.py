"""Phase 2 pages: lead pipeline, global search, duplicates and merging, lead
scoring settings, dashboard widget choices."""
import json
import secrets

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for

import audit
import core
import crm
import permissions
import scoring
import security
from web import commit, local_today


def _lead_or_deny(lead_id):
    lead = core.get_lead(g.db, lead_id)
    if not lead:
        abort(404)
    if not permissions.can_see_contact(g.db, lead_id):
        security.deny()
    return lead


def init(app):
    # ------------------------------------------------------------ search
    @app.route("/search")
    def search():
        q = request.args.get("q", "").strip()[:100]
        res = crm.search(g.db, q, permissions, limit=25)
        return render_template("search.html", q=q, res=res, total=sum(len(v) for v in res.values()))

    # ------------------------------------------------------------ lead pipeline
    @app.route("/lead-pipeline")
    def lead_pipeline():
        view = request.args.get("view") or crm.get_pref(g.db, "pipeline_view", "board")
        if view not in ("board", "table"):
            view = "board"
        if request.args.get("view"):
            crm.set_pref(g.db, "pipeline_view", view)
            commit()
        sts = crm.stages(g.db)
        sc, sp = permissions.contact_scope("l")
        where, params = ["l.do_not_contact=0 OR l.pipeline_stage IN ('lost','closed_won')"], []
        where = [f"({where[0]})"]
        f = request.args
        if f.get("agent") == "none":
            where.append("l.assigned_to IS NULL")
        elif (f.get("agent") or "").isdigit():
            where.append("l.assigned_to=?")
            params.append(int(f["agent"]))
        if f.get("source") in core.SOURCE_LABELS:
            where.append("l.source=?")
            params.append(f["source"])
        if f.get("type") in core.TYPE_LABELS:
            where.append("(l.lead_type=? OR l.roles LIKE ?)")
            params += [f["type"], f"%,{f['type']},%"]
        temp = f.get("temp")
        if temp == "hot":
            where.append("l.score>=70")
        elif temp == "warm":
            where.append("l.score>=45 AND l.score<70")
        elif temp == "cold":
            where.append("l.score<45")
        q = (f.get("q") or "").strip()
        if q:
            like = f"%{q.lower()}%"
            where.append("(lower(l.first_name || ' ' || l.last_name) LIKE ? OR lower(l.email) LIKE ? OR lower(l.address) LIKE ?)")
            params += [like, like, like]
        if not f.get("show_closed"):  # won/lost older than 30 days drop off the board
            where.append("(l.pipeline_stage NOT IN ('lost','closed_won') OR l.updated_at>=?)")
            from util import iso, now_utc
            import datetime as dt
            params.append(iso(now_utc() - dt.timedelta(days=30)))
        rows = [dict(r) for r in g.db.execute(
            "SELECT l.id, l.first_name, l.last_name, l.lead_type, l.source, l.score, l.pipeline_stage, l.assigned_to, "
            "l.next_follow_up, l.next_action_note, l.last_contacted_at, l.phone, l.email, l.updated_at, u.name AS agent_name "
            "FROM leads l LEFT JOIN users u ON u.id=l.assigned_to "
            f"WHERE {' AND '.join(where)} {sc} ORDER BY l.score DESC, l.updated_at DESC LIMIT 1500", (*params, *sp)).fetchall()]
        cols = {s["key"]: [] for s in sts}
        for r in rows:
            cols.setdefault(r["pipeline_stage"] or "new_lead", []).append(r)
        conv = crm.conversion(g.db, sc, sp)
        return render_template("lead_pipeline.html", view=view, stages=sts, cols=cols, rows=rows, conv=conv, f=f,
                               today=local_today().isoformat(), stage_labels={s["key"]: s["label"] for s in sts})

    @app.post("/lead-pipeline/move")
    def lead_pipeline_move():
        lid = request.form.get("lead_id", "")
        to = request.form.get("stage", "")
        if not lid.isdigit():
            abort(400)
        _lead_or_deny(int(lid))
        if to not in crm.stage_map(g.db):
            abort(400)
        moved = crm.move_stage(g.db, int(lid), to, user_id=permissions.current_user_id())
        core.rescore(g.db, int(lid))
        commit()
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify({"ok": True, "moved": moved})
        return redirect(security.back(url_for("lead_pipeline")))

    @app.post("/lead-pipeline/quick")
    def lead_pipeline_quick():
        lid = request.form.get("lead_id", "")
        if not lid.isdigit():
            abort(400)
        lid = int(lid)
        _lead_or_deny(lid)
        a = request.form.get("action")
        if a == "note":
            note = request.form.get("note", "").strip()[:5000]
            if note:
                core.log(g.db, lid, "note", note)
        elif a == "next":
            d = core._parse_date(request.form.get("date", ""))
            g.db.execute("UPDATE leads SET next_follow_up=?, next_action_note=? WHERE id=?",
                         (d or None, request.form.get("what", "").strip()[:200], lid))
            core.log(g.db, lid, "follow_up", f"Next action {d}: {request.form.get('what', '').strip()}" if d else "Next action cleared")
            if d and request.form.get("task"):
                import datetime as dt
                from util import tz_of
                due = dt.datetime.strptime(d, "%Y-%m-%d").replace(hour=9, tzinfo=tz_of(g.s)).astimezone(dt.timezone.utc)
                core.add_task(g.db, lid, request.form.get("what", "").strip()[:200] or "Follow up", due)
        elif a == "assign":
            if not permissions.can("contacts.assign"):
                security.deny()
            uid = request.form.get("assigned_to", "")
            uid = int(uid) if uid.isdigit() else None
            if uid and not g.db.execute("SELECT 1 FROM users WHERE id=? AND active=1", (uid,)).fetchone():
                abort(400)
            g.db.execute("UPDATE leads SET assigned_to=? WHERE id=?", (uid, lid))
            g.db.execute("UPDATE tasks SET assigned_to=? WHERE lead_id=? AND done=0", (uid, lid))
            audit.log("contact.assigned", entity="lead", entity_id=lid, detail=f"to user {uid or 'owner'}")
        else:
            abort(400)
        commit()
        flash("Saved.", "ok")
        return redirect(security.back(url_for("lead_pipeline")))

    @app.route("/lead-pipeline/stages", methods=["GET", "POST"])
    def lead_stages():
        if request.method == "POST":
            a = request.form.get("action")
            if a == "save":
                for s in crm.stages(g.db, active_only=False):
                    label = (request.form.get(f"label_{s['id']}") or "").strip()[:60]
                    try:
                        sort = int(request.form.get(f"sort_{s['id']}") or s["sort"])
                    except ValueError:
                        sort = s["sort"]
                    active = 1 if (request.form.get(f"active_{s['id']}") or s["kind"] != "open" or s["key"] == "new_lead") else 0
                    if active == 0 and g.db.execute("SELECT 1 FROM leads WHERE pipeline_stage=?", (s["key"],)).fetchone():
                        flash(f"“{s['label']}” still has leads in it, so it stays on. Move them first.", "error")
                        active = 1
                    g.db.execute("UPDATE lead_stages SET label=?, sort=?, active=? WHERE id=?",
                                 (label or s["label"], max(0, min(sort, 9999)), active, s["id"]))
                audit.log("pipeline.stages_changed")
                flash("Stages saved. (These are your lead pipeline stages only; deal stages don't change.)", "ok")
            elif a == "add":
                label = (request.form.get("label") or "").strip()[:60]
                if label:
                    n = g.db.execute("SELECT COUNT(*) FROM lead_stages").fetchone()[0]
                    after = request.form.get("after")
                    sort = 900
                    row = g.db.execute("SELECT sort FROM lead_stages WHERE key=?", (after,)).fetchone() if after else None
                    if row:
                        sort = row["sort"] + 5
                    g.db.execute("INSERT INTO lead_stages(key, label, sort, kind, active) VALUES(?,?,?,'open',1)",
                                 (f"custom_{n + 1}_{secrets.token_hex(3)}", label, sort))
                    audit.log("pipeline.stage_added", detail=label)
                    flash("Stage added.", "ok")
            else:
                abort(400)
            commit()
            return redirect(url_for("lead_stages"))
        counts = {r[0]: r[1] for r in g.db.execute("SELECT pipeline_stage, COUNT(*) FROM leads GROUP BY pipeline_stage").fetchall()}
        return render_template("lead_stages.html", stages=crm.stages(g.db, active_only=False), counts=counts)

    # ------------------------------------------------------------ duplicates
    @app.route("/contacts/duplicates")
    def duplicates():
        sc, sp = permissions.contact_scope("l")
        pairs = crm.duplicate_candidates(g.db, sc, sp)
        return render_template("duplicates.html", pairs=pairs)

    @app.post("/contacts/duplicates/dismiss")
    def dismiss_duplicate():
        a, b = request.form.get("a", ""), request.form.get("b", "")
        if not (a.isdigit() and b.isdigit()):
            abort(400)
        a, b = sorted((int(a), int(b)))
        _lead_or_deny(a)
        _lead_or_deny(b)
        from util import iso, now_utc
        g.db.execute("INSERT INTO duplicate_dismissals(a_id, b_id, user_id, created_at) VALUES(?,?,?,?) "
                     "ON CONFLICT(a_id, b_id) DO NOTHING", (a, b, permissions.current_user_id(), iso(now_utc())))
        commit()
        flash("Marked as different people.", "ok")
        return redirect(url_for("duplicates"))

    @app.route("/contacts/merge", methods=["GET", "POST"])
    def merge_contacts():
        a, b = request.values.get("a", ""), request.values.get("b", "")
        if not (a.isdigit() and b.isdigit()) or a == b:
            abort(400)
        la, lb = _lead_or_deny(int(a)), _lead_or_deny(int(b))
        if request.method == "POST":
            keep_id = int(request.form.get("keep", a))
            if keep_id not in (la["id"], lb["id"]):
                abort(400)
            drop_id = lb["id"] if keep_id == la["id"] else la["id"]
            choices = {}
            for fld in crm.MERGE_FIELDS:
                v = request.form.get(f"pick_{fld}")
                if v in (str(la["id"]), str(lb["id"])):
                    choices[fld] = "keep" if int(v) == keep_id else "drop"
            try:
                crm.merge(g.db, keep_id, drop_id, choices, permissions.current_user_id())
                audit.log("contact.merged", entity="lead", entity_id=keep_id, detail=f"merged #{drop_id} into #{keep_id}")
                commit()
            except Exception:
                g.db.rollback()
                raise
            flash("Merged. All history from both records is on this contact, and any opt-outs were kept.", "ok")
            return redirect(url_for("lead_detail", lead_id=keep_id))

        def counts(lid):
            return {t: g.db.execute(f"SELECT COUNT(*) FROM {t} WHERE lead_id=?", (lid,)).fetchone()[0]
                    for t in ("messages", "activities", "tasks", "appointments", "deals")}
        return render_template("merge.html", la=la, lb=lb, fields=crm.MERGE_FIELDS, keep_any=crm.KEEP_ANY,
                               ca=counts(la["id"]), cb=counts(lb["id"]))

    # ------------------------------------------------------------ scoring settings
    @app.route("/settings/scoring", methods=["GET", "POST"])
    def score_settings():
        if request.method == "POST":
            import db
            if request.form.get("action") == "reset":
                db.set_settings(g.db, {"score_weights": ""})
            else:
                w = {}
                for k in scoring.FACTOR_KEYS:
                    try:
                        w[k] = max(-50, min(50, int(request.form.get(k, scoring.DEFAULT_WEIGHTS[k]))))
                    except ValueError:
                        w[k] = scoring.DEFAULT_WEIGHTS[k]
                db.set_settings(g.db, {"score_weights": json.dumps(w)})
            n = core.rescore_all(g.db)
            audit.log("scoring.weights_changed", detail=f"{n} scores changed")
            commit()
            flash(f"Saved. {n} contact score(s) changed.", "ok")
            return redirect(url_for("score_settings"))
        return render_template("score_settings.html", factors=scoring.FACTORS, weights=scoring.load_weights(g.db))

    # ------------------------------------------------------------ dashboard widgets
    @app.post("/dashboard/widgets")
    def dashboard_widgets():
        from dashboard import WIDGETS
        chosen = [k for k, _ in WIDGETS if request.form.get(f"w_{k}")]
        crm.set_pref(g.db, "dashboard_widgets", ",".join(chosen) if chosen else "none")
        if request.form.get("reset"):
            g.db.execute("DELETE FROM user_prefs WHERE owner_key=? AND key='dashboard_widgets'", (crm.pref_owner_key(),))
        commit()
        return redirect(url_for("dashboard"))

    @app.context_processor
    def _score_ctx():
        def score_explain(lead):
            return scoring.explain(lead, scoring.facts_for(g.db, [lead["id"]]).get(lead["id"]), scoring.load_weights(g.db))
        return {"score_explain": score_explain}
