"""Audit log: a permanent record of sign-ins, permission refusals, exports,
deletions, setting changes and other sensitive actions.

Events are collected during a request and written at the end of it (after the
page's own changes are saved or discarded), so a failed page can't leave half
its work behind just because something was logged. Never put passwords or
other secrets in `detail`.
"""
from flask import g, has_request_context, render_template, request

from util import iso, now_utc

PAGE_SIZE = 100


def _actor():
    u = getattr(g, "user", None)
    if u:
        return u["id"], u.get("email") or u.get("name") or f"user {u['id']}", u.get("role", "")
    if getattr(g, "local_bypass", False):  # checked first: no-login visitors also count as owner
        from security import is_hosted
        label = "anyone with the link (login turned off)" if is_hosted() else "owner (no login, this computer)"
        return None, label, "owner"
    if getattr(g, "owner_session", False):
        return None, "owner", "owner"
    return None, "anonymous", ""


def log(action, entity="", entity_id=None, detail="", conn=None, actor=None):
    """Record an event. Inside a web request it's saved when the request ends;
    pass `conn` to save it right away (background jobs)."""
    detail = (detail or "")[:500]
    if has_request_context() and conn is None:
        uid, label, role = _actor() if actor is None else actor
        ip = request.remote_addr or ""
        path = request.path[:200]
        g.setdefault("audit_events", []).append(
            (iso(now_utc()), uid, label, role, ip, action, entity, entity_id, detail, path))
        return
    uid, label, role = actor or (None, "system", "")
    conn.execute(
        "INSERT INTO audit_events(created_at, user_id, actor, role, ip, action, entity, entity_id, detail, path) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (iso(now_utc()), uid, label, role, "", action, entity, entity_id, detail, ""),
    )


def flush(conn):
    events = g.pop("audit_events", None)
    if not events or conn is None:
        return
    for e in events:
        conn.execute(
            "INSERT INTO audit_events(created_at, user_id, actor, role, ip, action, entity, entity_id, detail, path) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)", e)
    conn.commit()


def init(app):
    @app.route("/audit")
    def audit_log():
        page = max(1, int(request.args.get("page") or 1)) if (request.args.get("page") or "1").isdigit() else 1
        action = (request.args.get("action") or "").strip()
        where, params = "", []
        if action:
            where, params = "WHERE action LIKE ?", [action.replace("%", "") + "%"]
        rows = g.db.execute(
            f"SELECT * FROM audit_events {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE),
        ).fetchall()
        more = len(rows) > PAGE_SIZE
        actions = [r[0] for r in g.db.execute("SELECT DISTINCT action FROM audit_events ORDER BY action").fetchall()]
        return render_template("audit.html", rows=rows[:PAGE_SIZE], page=page, more=more, action=action, actions=actions)
