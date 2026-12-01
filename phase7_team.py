"""Phase 7: team. Logins for agents and assistants, roles, lead assignment and
routing of new leads.

Roles:
  owner     - everything (that's you; the original password always logs in as owner)
  assistant - all contacts, tasks, open houses, marketing, pipeline; no money, settings, team or backups
  agent     - only the contacts and deals assigned to them; no money, settings, team, backups or sequence editing
"""
from flask import abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import generate_password_hash

import db
from web import commit, now_iso

ROLES = [("owner", "Owner"), ("assistant", "Assistant"), ("agent", "Agent")]
ROLE_LABELS = dict(ROLES)

BLOCKED = {
    "assistant": {"money", "money_export", "settings", "team", "backup_zip", "export_csv"},
    "agent": {"money", "money_export", "settings", "team", "backup_zip", "export_csv", "sequence_new", "sequence_edit_post",
              "leads_bulk_delete"},
}


def load_user():
    uid = session.get("uid")
    g.user = None
    if uid:
        r = g.db.execute("SELECT id, name, email, role, active FROM users WHERE id=?", (uid,)).fetchone()
        if r and r["active"]:
            g.user = dict(r)
        else:
            session.clear()


def allowed(endpoint, method="GET"):
    u = getattr(g, "user", None)
    if not u or u["role"] == "owner":
        return True
    blocked = BLOCKED.get(u["role"], set())
    if endpoint in blocked:
        return False
    if endpoint == "sequence_edit" and method == "POST" and "sequence_edit_post" in blocked:
        return False
    return True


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
            users = active_users(g.db) if hasattr(g, "db") else []
        except Exception:  # noqa: BLE001
            users = []
        return {"team_users": users, "me": getattr(g, "user", None)}

    @app.route("/team", methods=["GET", "POST"])
    def team():
        if request.method == "POST":
            f = request.form
            a = f.get("action")
            import os
            if a == "add" and not (g.s.get("app_password") or os.environ.get("ADMIN_PASSWORD")):
                flash("First set your own login password in Settings, so the dashboard is protected before others get logins.", "error")
                return redirect(url_for("team"))
            if a == "add":
                name, email, role = f.get("name", "").strip(), f.get("email", "").strip().lower(), f.get("role", "agent")
                pw = f.get("password", "")
                if not name or "@" not in email:
                    flash("Add a name and a valid email.", "error")
                elif len(pw) < 10:
                    flash("Temporary password must be at least 10 characters.", "error")
                elif g.db.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                    flash("Someone with that email is already on the team.", "error")
                else:
                    g.db.execute("INSERT INTO users(name, email, role, password_hash, active, created_at) VALUES(?,?,?,?,1,?)",
                                 (name, email, role if role in ROLE_LABELS else "agent", generate_password_hash(pw), now_iso()))
                    flash(f"{name} added. Give them the temporary password in person or by phone, not by email.", "ok")
            elif a == "role":
                g.db.execute("UPDATE users SET role=? WHERE id=?", (f.get("role"), int(f["id"])))
            elif a == "toggle":
                g.db.execute("UPDATE users SET active=1-active WHERE id=?", (int(f["id"]),))
            elif a == "reset":
                pw = f.get("password", "")
                if len(pw) < 10:
                    flash("New password must be at least 10 characters.", "error")
                else:
                    g.db.execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(pw), int(f["id"])))
                    flash("Password reset.", "ok")
            elif a == "routing":
                mode = f.get("lead_routing", "owner")
                db.set_settings(g.db, {"lead_routing": mode})
                flash("Lead routing saved.", "ok")
            commit()
            return redirect(url_for("team"))
        users = [dict(r) for r in g.db.execute(
            "SELECT u.*, (SELECT COUNT(*) FROM leads WHERE assigned_to=u.id) AS n_leads, "
            "(SELECT COUNT(*) FROM deals WHERE assigned_to=u.id AND status='open') AS n_deals FROM users u ORDER BY u.active DESC, u.name"
        ).fetchall()]
        unassigned = g.db.execute("SELECT COUNT(*) FROM leads WHERE assigned_to IS NULL").fetchone()[0]
        return render_template("team.html", users=users, unassigned=unassigned)
