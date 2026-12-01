"""Phase 7: team. Logins for team members, roles, lead assignment and routing
of new leads. The roles and what each may do are defined in permissions.py.
"""
from flask import abort, flash, g, redirect, render_template, request, url_for
from werkzeug.security import generate_password_hash

import audit
import db
import permissions
import security
from permissions import ROLE_LABELS, ROLES
from web import commit, now_iso


def active_users(conn):
    return [dict(r) for r in conn.execute("SELECT id, name, email, role FROM users WHERE active=1 ORDER BY name").fetchall()]


def route_new_lead(conn, s, lead_id):
    """Assign a brand-new inbound lead according to Settings → Team → lead routing."""
    mode = s.get("lead_routing") or "owner"
    if mode == "owner":
        return None
    agents = [u for u in active_users(conn) if u["role"] == "agent"]
    target = None
    if mode == "round_robin" and agents:
        last = s.get("last_routed_user") or ""
        ids = [a["id"] for a in agents]
        nxt = 0
        if last.isdigit() and int(last) in ids:
            nxt = (ids.index(int(last)) + 1) % len(ids)
        target = ids[nxt]
        db.set_settings(conn, {"last_routed_user": str(target)})
    elif mode.startswith("user:") and mode[5:].isdigit():
        target = int(mode[5:])
    if target:
        conn.execute("UPDATE leads SET assigned_to=? WHERE id=? AND assigned_to IS NULL", (target, lead_id))
        conn.execute("UPDATE tasks SET assigned_to=? WHERE lead_id=? AND assigned_to IS NULL", (target, lead_id))
    return target


def init(app):
    app.jinja_env.globals.update(ROLES=ROLES, ROLE_LABELS=ROLE_LABELS)

    @app.context_processor
    def _team_ctx():
        try:
            users = active_users(g.db) if hasattr(g, "db") and permissions.current_role() else []
        except Exception:  # noqa: BLE001
            users = []
        me = getattr(g, "user", None)
        if not me and permissions.current_role() == "owner":
            me = {"id": None, "name": g.s.get("agent_name") or "Owner", "role": "owner"}
        return {"team_users": users, "me": me}

    @app.route("/team", methods=["GET", "POST"])
    def team():
        on_preview = permissions.is_preview_deployment()
        allowed_roles = dict(permissions.assignable_roles(on_preview))
        if request.method == "POST":
            f = request.form
            a = f.get("action")
            target_id = int(f["id"]) if (f.get("id") or "").isdigit() else None
            if a in ("role", "toggle", "reset") and (
                    not target_id or not g.db.execute("SELECT 1 FROM users WHERE id=?", (target_id,)).fetchone()):
                abort(400)
            if a == "add" and not security.owner_password_configured(g.s):
                flash("First set your own login password, so the app is protected before others get logins.", "error")
                return redirect(url_for("team"))
            if a == "add":
                name, email, role = f.get("name", "").strip()[:120], f.get("email", "").strip().lower()[:200], f.get("role", "agent")
                pw = f.get("password", "")
                problem = security.password_problem(pw, name, email)
                if not name or "@" not in email:
                    flash("Add a name and a valid email.", "error")
                elif role not in allowed_roles:
                    flash("That role can't be given out yet" + (" on a preview link (your live site runs older code that "
                          "doesn't know it). It becomes available once this version is live." if on_preview else "."), "error")
                elif problem:
                    flash("Temporary password: " + problem, "error")
                elif g.db.execute("SELECT 1 FROM users WHERE lower(email)=?", (email,)).fetchone():
                    flash("Someone with that email is already on the team.", "error")
                else:
                    g.db.execute("INSERT INTO users(name, email, role, password_hash, active, created_at) VALUES(?,?,?,?,1,?)",
                                 (name, email, role, generate_password_hash(pw), now_iso()))
                    audit.log("team.user_added", entity="user", detail=f"{email} as {role}")
                    flash(f"{name} added. Give them the temporary password in person or by phone, not by email. "
                          "They'll be asked to choose their own if it's weak.", "ok")
            elif a == "role":
                role = f.get("role")
                if role not in allowed_roles:
                    flash("That role can't be given out here.", "error")
                else:
                    g.db.execute("UPDATE users SET role=? WHERE id=?", (role, target_id))
                    audit.log("team.role_changed", entity="user", entity_id=target_id, detail=f"now {role}")
            elif a == "toggle":
                g.db.execute("UPDATE users SET active=1-active WHERE id=?", (target_id,))
                audit.log("team.active_toggled", entity="user", entity_id=target_id)
            elif a == "reset":
                pw = f.get("password", "")
                u = g.db.execute("SELECT name, email FROM users WHERE id=?", (target_id,)).fetchone()
                problem = security.password_problem(pw, u["name"], u["email"])
                if problem:
                    flash("Password not changed: " + problem, "error")
                else:
                    # changing the password also signs that person out everywhere
                    g.db.execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(pw), target_id))
                    audit.log("team.password_reset", entity="user", entity_id=target_id)
                    flash("Password reset. They've been signed out of any other devices.", "ok")
            elif a == "routing":
                mode = f.get("lead_routing", "owner")
                valid = mode in ("owner", "round_robin") or (mode.startswith("user:") and mode[5:].isdigit())
                if valid:
                    db.set_settings(g.db, {"lead_routing": mode})
                    audit.log("team.routing_changed", detail=mode)
                    flash("Lead routing saved.", "ok")
                else:
                    abort(400)
            else:
                abort(400)
            commit()
            return redirect(url_for("team"))
        users = [dict(r) for r in g.db.execute(
            "SELECT u.id, u.name, u.email, u.role, u.active, u.created_at, "
            "(SELECT COUNT(*) FROM leads WHERE assigned_to=u.id) AS n_leads, "
            "(SELECT COUNT(*) FROM deals WHERE (assigned_to=u.id OR coordinator_id=u.id) AND status='open') AS n_deals "
            "FROM users u ORDER BY u.active DESC, u.name"
        ).fetchall()]
        unassigned = g.db.execute("SELECT COUNT(*) FROM leads WHERE assigned_to IS NULL").fetchone()[0]
        return render_template("team.html", users=users, unassigned=unassigned, assignable=list(allowed_roles.items()),
                               on_preview=on_preview, can_manage=permissions.can("team.manage"),
                               min_len=security.MIN_PASSWORD_LENGTH, matrix=permissions.MATRIX)
