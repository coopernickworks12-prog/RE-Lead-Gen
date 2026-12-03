"""Real Estate Outreach: lead generation and automated follow-up for agents.

Run:  python app.py   then open http://127.0.0.1:5050
"""
import csv
import datetime as dt
import io
import os
import re
import secrets
import sys
import threading
import webbrowser
from functools import wraps

from flask import (Flask, Response, abort, flash, g, redirect, render_template,
                   request, session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix

import channels
import audit
import compliance
import core
import crm_views
import db
import engine
import scoring
import phase2_analyzer
import phase3_pipeline
import phase4_money
import phase5_marketing
import phase6_rentals
import phase7_team
import permissions
import security
import seed
import speed
import speed_views
import ui
import web
from util import (MERGE_FIELD_NAMES, iso, local_day_start_utc, now_utc, parse_iso,
                  pretty_phone, render, tz_of)
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
if db.HOSTED:
    # Vercel sits in front of the app and passes on the visitor's real address.
    # Never trust these headers on your own computer: anyone could fake them.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.jinja_env.globals["temp"] = scoring.label
app.jinja_env.globals["HOSTED"] = db.HOSTED
app.jinja_env.globals["IS_POSTGRES"] = db.IS_POSTGRES
app.jinja_env.globals["TYPE_LABELS"] = core.TYPE_LABELS
app.jinja_env.globals["roles_of"] = core.roles_of
app.jinja_env.globals["csrf_token"] = security.csrf_token
app.jinja_env.globals["can"] = permissions.can
app.jinja_env.globals["ROLE_LABELS"] = permissions.ROLE_LABELS
app.config.update(
    # Upper limit for "remember me" cookies; shorter limits are checked on the server (security.load_principal).
    PERMANENT_SESSION_LIFETIME=dt.timedelta(days=security.REMEMBER_DAYS),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    MAX_CONTENT_LENGTH=4 * 1024 * 1024,
)
if db.HOSTED:
    # "__Host-" cookies can only be set over HTTPS by this exact site.
    app.config.update(SESSION_COOKIE_SECURE=True, SESSION_COOKIE_NAME="__Host-hub")


@app.template_global()
def csrf_field():
    from markupsafe import Markup
    return Markup(f'<input type="hidden" name="csrf_token" value="{security.csrf_token()}">')


SETUP_ERROR = None
CONFIG_WARNINGS = []


# ---------------------------------------------------------------- request plumbing
@app.before_request
def before():
    if SETUP_ERROR and SETUP_ERROR.startswith("db_error"):
        setup()  # the database may have been asleep; try again
    if SETUP_ERROR:
        if request.endpoint == "static":
            return None
        return render_template("setup_needed.html", error=SETUP_ERROR), 503
    g.db = db.connect()
    g.s = db.get_settings(g.db)
    security.load_principal(g.db, g.s)
    ep = request.endpoint
    if request.method not in ("GET", "HEAD", "OPTIONS") and ep not in security.CSRF_EXEMPT:
        if not security.same_origin() or not security.csrf_ok():
            audit.log("security.csrf_failed", detail=f"{request.method} {request.path}")
            return render_template("csrf_failed.html", back=security.back(url_for("dashboard"))), 400
    if ep is None or ep in permissions.PUBLIC_ENDPOINTS:
        return None
    if not security.is_authenticated():
        if security.local_bypass_allowed(g.s):
            g.owner_session = True  # running on your own computer without a login
            g.local_bypass = True
        elif security.owner_password_configured(g.s) or g.db.execute("SELECT 1 FROM users WHERE active=1").fetchone():
            if request.method in ("GET", "HEAD"):
                return redirect(url_for("login", next=request.full_path.rstrip("?")))
            return redirect(url_for("login"))
        elif security.is_hosted():  # never leave a hosted dashboard open to the internet
            return render_template("setup_needed.html", error="no_password"), 503
        else:
            # Your own computer, reached from another device: set a password first.
            return render_template("setup_needed.html", error="local_remote"), 403
    if session.get("must_change_pw") and ep not in ("account_password", "logout"):
        flash("Your password is too weak for an app that holds client information. Choose a new one to continue.", "error")
        return redirect(url_for("account_password"))
    if not permissions.endpoint_allowed(ep, request.method):
        audit.log("access.denied", detail=f"{request.method} {request.path}")
        return security.forbidden_page()
    return None


@app.after_request
def security_headers(resp):
    return security.add_security_headers(resp)


@app.teardown_request
def teardown(exc):
    conn = g.pop("db", None)
    if conn is not None:
        try:
            conn.rollback()  # anything the page didn't save on purpose is discarded
            audit.flush(conn)
        except Exception:  # noqa: BLE001
            app.logger.exception("could not write audit events")
        conn.close()


@app.context_processor
def inject():
    open_tasks = 0
    if hasattr(g, "db") and permissions.can("contacts.view") if permissions.current_role() else False:
        sc, sp = permissions.contact_scope("l")
        open_tasks = g.db.execute(
            f"SELECT COUNT(*) FROM tasks t JOIN leads l ON l.id=t.lead_id WHERE t.done=0 AND t.due_at<=?{sc}",
            (iso(now_utc()), *sp)).fetchone()[0]
    setup_missing = []
    s = getattr(g, "s", {})
    if s:
        setup_missing = compliance.license_problems(s)
        if not channels.email_configured(s):
            setup_missing.append("your email account")
    return {
        "s": s,
        "STATUSES": core.STATUSES,
        "STATUS_LABELS": core.STATUS_LABELS,
        "SOURCES": core.SOURCES,
        "SOURCE_LABELS": core.SOURCE_LABELS,
        "TYPES": core.TYPES,
        "TYPE_LABELS": core.TYPE_LABELS,
        "open_task_count": open_tasks,
        "setup_missing": setup_missing,
        "outreach_allowed": compliance.outreach_allowed(s) if s else False,
        "my_role": permissions.current_role(),
        "local_no_login": getattr(g, "local_bypass", False),
        "online_login_off": getattr(g, "local_bypass", False) and security.is_hosted(),
        "config_warnings": CONFIG_WARNINGS,
        "temp": scoring.label,
        "roles_of": core.roles_of,
    }


@app.template_filter("local")
def fmt_local(value, fmt="%b %-d, %-I:%M %p"):
    d = parse_iso(value) if isinstance(value, str) else value
    if not d:
        return ""
    loc = d.astimezone(tz_of(g.s))
    if sys.platform.startswith("win"):
        fmt = fmt.replace("%-", "%#")
    return loc.strftime(fmt)


@app.template_filter("datefmt")
def fmt_date(value, fmt="%b %-d, %Y"):
    if not value:
        return ""
    try:
        d = dt.datetime.strptime(str(value)[:10], "%Y-%m-%d")
    except ValueError:
        return value
    if sys.platform.startswith("win"):
        fmt = fmt.replace("%-", "%#")
    return d.strftime(fmt)


@app.template_filter("phone")
def fmt_phone(v):
    return pretty_phone(v)


@app.template_filter("usd")
def fmt_usd(v, decimals=0):
    if v is None or v == "":
        return "—"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)
    sign = "−" if v < 0 else ""
    return f"{sign}${abs(v):,.{decimals}f}"


@app.template_filter("pct")
def fmt_pct(v, decimals=1):
    if v is None:
        return "—"
    return f"{v:.{decimals}f}%"


@app.template_filter("money")
def fmt_money(v):
    return f"${v:,.0f}" if v else ""


def commit():
    g.db.commit()


def local_today():
    return now_utc().astimezone(tz_of(g.s)).date()


# ---------------------------------------------------------------- login
@app.route("/login", methods=["GET", "POST"])
def login():
    if security.is_authenticated() and request.method == "GET":
        return redirect(url_for("dashboard"))
    if request.method == "GET" and security.local_bypass_allowed(g.s):
        return redirect(url_for("dashboard"))  # no login on this computer
    if request.method == "POST":
        ip = request.remote_addr or "?"
        email = request.form.get("email", "").strip().lower()[:200]
        account = email or "owner"
        since = iso(now_utc() - dt.timedelta(minutes=15))
        ip_fails = g.db.execute("SELECT COUNT(*) FROM login_attempts WHERE ip=? AND ok=0 AND created_at>=?",
                                (ip, since)).fetchone()[0]
        acct_fails = g.db.execute("SELECT COUNT(*) FROM login_attempts WHERE account=? AND ok=0 AND created_at>=?",
                                  (account, since)).fetchone()[0]
        if ip_fails >= security.MAX_FAILED_PER_IP or acct_fails >= security.MAX_FAILED_PER_ACCOUNT:
            audit.log("login.locked", detail=f"account {account}")
            flash("Too many wrong passwords. Wait 15 minutes and try again.", "error")
            return render_template("login.html"), 429
        typed = request.form.get("password", "")
        user = None
        if email:
            u = g.db.execute("SELECT * FROM users WHERE lower(email)=? AND active=1", (email,)).fetchone()
            good = bool(u) and check_password_hash(u["password_hash"], typed)
            user = dict(u) if good else None
            if not u:
                check_password_hash(generate_password_hash("x"), typed)  # same timing either way
        else:
            good = security.check_owner_password(g.s, typed)
        g.db.execute("INSERT INTO login_attempts(ip, ok, account, created_at) VALUES(?,?,?,?)",
                     (ip, 1 if good else 0, account, iso(now_utc())))
        g.db.execute("DELETE FROM login_attempts WHERE created_at<?", (iso(now_utc() - dt.timedelta(days=7)),))
        commit()
        if good:
            weak = security.password_problem(typed, (user or {}).get("name", ""), email) is not None
            remember = request.form.get("remember") == "1"
            security.start_session(g.s, user=user, weak_password=weak, remember=remember)
            g.user = {k: v for k, v in user.items() if k != "password_hash"} if user else None
            g.owner_session = not user
            audit.log("login.success", detail="remember me (30 days)" if remember else "")
            if weak:
                return redirect(url_for("account_password"))
            nxt = request.args.get("next") or "/"
            return redirect(nxt if security.is_safe_path(nxt) else "/")
        audit.log("login.failed", detail=f"account {account}")
        flash("Wrong email or password.", "error")
    return render_template("login.html")


@app.route("/logout", methods=["GET", "POST"])
def logout():
    if request.method == "POST":
        if security.is_authenticated():
            audit.log("logout")
        session.clear()
        return redirect(url_for("login"))
    # A plain link can't sign you out (another site could trigger it); show a button instead.
    return render_template("logout.html")


@app.route("/account/password", methods=["GET", "POST"])
def account_password():
    forced = bool(session.get("must_change_pw"))
    u = g.user
    if request.method == "POST":
        current, new, again = (request.form.get(k, "") for k in ("current", "new", "again"))
        if getattr(g, "local_bypass", False) and not security.owner_password_configured(g.s):
            current_ok = True  # first password on this computer
        elif u:
            row = g.db.execute("SELECT password_hash FROM users WHERE id=?", (u["id"],)).fetchone()
            current_ok = bool(row) and check_password_hash(row["password_hash"], current)
        else:
            current_ok = security.check_owner_password(g.s, current)
        problem = security.password_problem(new, (u or {}).get("name", "") or g.s.get("agent_name", ""),
                                            (u or {}).get("email", "") or g.s.get("agent_email", ""))
        if not current_ok:
            flash("Your current password isn't right.", "error")
        elif new != again:
            flash("The two new passwords don't match.", "error")
        elif problem:
            flash(problem, "error")
        elif new == current:
            flash("Choose a password different from the current one.", "error")
        else:
            h = generate_password_hash(new)
            if u:
                g.db.execute("UPDATE users SET password_hash=? WHERE id=?", (h, u["id"]))
                session["pwfp"] = security.password_fingerprint(h)  # stay signed in here only
            else:
                sv = str(int(g.s.get("session_version") or "1") + 1)
                db.set_settings(g.db, {"app_password": h, "session_version": sv})
                if not getattr(g, "local_bypass", False):
                    session["sv"] = sv
            commit()
            session.pop("must_change_pw", None)
            audit.log("password.changed", detail="other sessions signed out")
            flash("Password changed. Any other devices signed in with the old password have been signed out.", "ok")
            return redirect(url_for("dashboard"))
    return render_template("account_password.html", forced=forced,
                           first_local=getattr(g, "local_bypass", False) and not security.owner_password_configured(g.s),
                           min_len=security.MIN_PASSWORD_LENGTH)


# ---------------------------------------------------------------- dashboard
@app.route("/")
def dashboard():
    if db.HOSTED:
        # No always-on process in the cloud, so catch up whenever you open the dashboard.
        try:
            engine.run_cycle(max_seconds=20, min_gap_minutes=10)
        except Exception as e:  # noqa: BLE001
            app.logger.exception("catch-up run failed")
            flash("The background follow-up run hit an error. It will try again on the next run.", "error")
    else:
        engine.run_nurture()
    g.s = db.get_settings(g.db)
    c = g.db
    tz = tz_of(g.s)
    now = now_utc()
    today = local_today()
    day_start = local_day_start_utc(g.s)
    day_end = day_start + dt.timedelta(days=1)
    week_start = day_start - dt.timedelta(days=today.weekday())  # Monday
    week_start_s = iso(week_start)

    # --- Today (agents only see their own contacts)
    sc, sp = web.scope("l")
    tasks = c.execute(
        "SELECT t.*, l.first_name, l.last_name, l.phone, l.email, l.lead_type, l.score FROM tasks t JOIN leads l ON l.id=t.lead_id "
        f"WHERE t.done=0 AND t.due_at<? {sc} ORDER BY l.score DESC, t.due_at LIMIT 25", (iso(day_end), *sp)
    ).fetchall()
    follow_ups = c.execute(
        "SELECT * FROM leads l WHERE next_follow_up IS NOT NULL AND next_follow_up<>'' AND next_follow_up<=? "
        f"AND do_not_contact=0 {sc} ORDER BY next_follow_up, score DESC LIMIT 25", (today.isoformat(), *sp)
    ).fetchall()
    appts = c.execute(
        "SELECT a.*, l.first_name, l.last_name, l.phone, l.email FROM appointments a LEFT JOIN leads l ON l.id=a.lead_id "
        f"WHERE a.status='scheduled' AND a.starts_at>=? AND a.starts_at<? {sc} ORDER BY a.starts_at",
        (iso(day_start), iso(day_start + dt.timedelta(days=7)), *sp),
    ).fetchall()
    new_contacts = c.execute(
        f"SELECT * FROM leads l WHERE created_at>=? {sc} ORDER BY created_at DESC LIMIT 10",
        (iso(now - dt.timedelta(hours=24)), *sp),
    ).fetchall()
    replies = c.execute(
        "SELECT m.*, l.first_name, l.last_name FROM messages m JOIN leads l ON l.id=m.lead_id "
        f"WHERE m.direction='in' {sc} ORDER BY m.created_at DESC LIMIT 6", sp
    ).fetchall()
    hot = c.execute(
        "SELECT * FROM leads l WHERE status NOT IN ('dead','closed') AND do_not_contact=0 "
        f"AND lead_type NOT IN ('past_client','sphere','referral_partner') {sc} ORDER BY score DESC, updated_at DESC LIMIT 8", sp
    ).fetchall()
    deadlines = phase3_pipeline.deal_deadlines(c, 7, web.scope("d"))
    dsc, dsp = web.scope("d")
    pipe = [dict(r) for r in c.execute(f"SELECT * FROM deals d WHERE status='open' {dsc}", dsp).fetchall()]
    pipeline_value = sum(phase3_pipeline.commission(d)["net"] for d in pipe)
    pipeline_counts = {k: sum(1 for d in pipe if d["stage"] == k) for k in phase3_pipeline.OPEN_STAGES}

    # --- Weekly activity goals (Monday to Sunday)
    def goal(key, default):
        try:
            return max(0, int(g.s.get(key) or default))
        except ValueError:
            return default

    # Counts only cover contacts this person can see.
    calls = c.execute(f"SELECT COUNT(*) FROM activities x JOIN leads l ON l.id=x.lead_id WHERE x.kind='call' AND x.created_at>=? {sc}",
                      (week_start_s, *sp)).fetchone()[0]
    talked = c.execute(f"SELECT COUNT(*) FROM activities x JOIN leads l ON l.id=x.lead_id WHERE x.kind='call' "
                       f"AND x.detail LIKE 'Call: Talked%' AND x.created_at>=? {sc}", (week_start_s, *sp)).fetchone()[0]
    replied = c.execute(f"SELECT COUNT(DISTINCT m.lead_id) FROM messages m JOIN leads l ON l.id=m.lead_id "
                        f"WHERE m.direction='in' AND m.created_at>=? {sc}", (week_start_s, *sp)).fetchone()[0]
    appts_set = c.execute(f"SELECT COUNT(*) FROM appointments a JOIN leads l ON l.id=a.lead_id WHERE a.created_at>=? {sc}",
                          (week_start_s, *sp)).fetchone()[0]
    week_end_date = (today + dt.timedelta(days=6 - today.weekday())).isoformat()
    week_start_date = (today - dt.timedelta(days=today.weekday())).isoformat()
    ohs = c.execute("SELECT COUNT(*) FROM open_houses WHERE date>=? AND date<=?", (week_start_date, week_end_date)).fetchone()[0]
    new_week = c.execute(f"SELECT COUNT(*) FROM leads l WHERE created_at>=? {sc}", (week_start_s, *sp)).fetchone()[0]
    asc, asp = permissions.analysis_scope("a")
    analyses_week = c.execute(f"SELECT COUNT(*) FROM analyses a WHERE created_at>=? {asc}", (week_start_s, *asp)).fetchone()[0]
    goals = [
        {"label": "Calls made", "done": calls, "goal": goal("goal_calls", 50)},
        {"label": "Conversations", "done": talked + replied, "goal": goal("goal_conversations", 15)},
        {"label": "Appointments set", "done": appts_set, "goal": goal("goal_appointments", 3)},
        {"label": "Open houses", "done": ohs, "goal": goal("goal_open_houses", 1)},
        {"label": "New contacts", "done": new_week, "goal": goal("goal_new_contacts", 25)},
        {"label": "Deal analyses", "done": analyses_week, "goal": goal("goal_analyses", 3)},
    ]
    stats = {
        "total": c.execute(f"SELECT COUNT(*) FROM leads l WHERE 1=1 {sc}", sp).fetchone()[0],
        "hot": c.execute(f"SELECT COUNT(*) FROM leads l WHERE score>=70 AND status NOT IN ('dead','closed') AND do_not_contact=0 {sc}", sp).fetchone()[0],
        "in_sequence": c.execute(f"SELECT COUNT(*) FROM leads l WHERE next_action_at IS NOT NULL {sc}", sp).fetchone()[0],
        "emails_today": engine.sent_today(c, g.s, "email"),
        "sms_today": engine.sent_today(c, g.s, "sms"),
    }
    by_type = {r[0]: r[1] for r in c.execute(f"SELECT lead_type, COUNT(*) FROM leads l WHERE 1=1 {sc} GROUP BY lead_type", sp).fetchall()}
    last_backup = parse_iso(g.s.get("last_backup_at"))
    backup_due = permissions.can("backups.download") and stats["total"] > 0 and (not last_backup or now - last_backup > dt.timedelta(days=7))
    hour = now.astimezone(tz).hour
    greeting = "Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening"
    # Phase 2: date range, key numbers, priority actions, schedule, charts, per-person widget choices
    import crm
    import dashboard as dash
    rng = request.args.get("range") or crm.get_pref(c, "dashboard_range", "mtd")
    r_start, r_end, rng, rng_label = dash.date_range(g.s, rng)
    if request.args.get("range"):
        crm.set_pref(c, "dashboard_range", rng)
        commit()
    widgets = dash.chosen_widgets(c)
    return render_template("dashboard.html", stats=stats, tasks=tasks, follow_ups=follow_ups, appts=appts,
                           new_contacts=new_contacts, replies=replies, hot=hot, goals=goals, by_type=by_type,
                           backup_due=backup_due, greeting=greeting, today=today, deadlines=deadlines,
                           pipeline_value=pipeline_value, pipeline_counts=pipeline_counts,
                           in_window=compliance.in_contact_window(g.s), widgets=widgets, all_widgets=dash.WIDGETS,
                           ranges=dash.RANGES, rng=rng, rng_label=rng_label,
                           kpis=dash.kpis(c, g.s, r_start, r_end) if "kpis" in widgets else [],
                           actions=dash.priority_actions(c, g.s) if "priority" in widgets else [],
                           schedule=dash.schedule(c, g.s) if "schedule" in widgets else [],
                           charts=dash.charts(c, g.s, r_start, r_end) if "charts" in widgets else {},
                           agents=dash.agent_activity(c, r_start, r_end) if "agents" in widgets else [])


@app.post("/run")
def run_now():
    r = engine.run_sequences(max_seconds=40)
    bulk = engine.run_broadcasts(max_seconds=15)
    if bulk:
        flash(f"{bulk} queued email(s) from your email blasts went out.", "ok")
    if r.get("busy"):
        flash("A follow-up run is already in progress. Try again in a minute.", "error")
        return redirect(security.back(url_for("dashboard")))
    done = r.get("sent", 0) + r.get("dry_run", 0)
    parts = [f"{done} message{'s' if done != 1 else ''} {'previewed' if g.s.get('dry_run') == '1' else 'sent'}"]
    if r.get("task"):
        parts.append(f"{r['task']} call task(s) created")
    if r.get("deferred"):
        parts.append(f"{r['deferred']} text(s) held until your texting window opens")
    if r.get("skipped"):
        parts.append(f"{r['skipped']} step(s) skipped for compliance (see each lead's timeline)")
    if r.get("limit"):
        parts.append("daily limit reached; the rest go out tomorrow")
    if r.get("failed"):
        parts.append(f"{r['failed']} failed (see lead timelines)")
    if r.get("more"):
        parts.append("more are due; click again or they'll go out on the next run")
    flash("Follow-ups run: " + ", ".join(parts) + ".", "error" if r.get("failed") else "ok")
    return redirect(security.back(url_for("dashboard")))


@app.post("/check-replies")
def check_replies_now():
    if not channels.email_configured(g.s) and not channels.sms_configured(g.s):
        flash("Connect your email or Twilio in Settings first, then I can check for replies.", "error")
        return redirect(security.back(url_for("dashboard")))
    r = engine.check_replies()
    msg = f"Found {r['replies']} new repl{'y' if r['replies'] == 1 else 'ies'}"
    if r["opt_outs"]:
        msg += f" and {r['opt_outs']} opt-out(s)"
    flash(msg + ".", "ok")
    for e in r["errors"]:
        flash(e, "error")
    return redirect(security.back(url_for("dashboard")))


# ---------------------------------------------------------------- leads
@app.route("/leads")
def leads():
    q = request.args.get("q", "").strip()
    lt = request.args.get("type", "")
    st = request.args.get("status", "")
    src = request.args.get("source", "")
    temp = request.args.get("temp", "")
    sort = request.args.get("sort", "score")
    where, params = ["1=1"], []
    if q:
        like = f"%{q.lower()}%"
        digits = re.sub(r"\D", "", q)
        where.append("(lower(l.first_name||' '||l.last_name) LIKE ? OR lower(l.email) LIKE ? OR l.phone LIKE ? OR lower(l.address) LIKE ? OR lower(l.city) LIKE ? OR lower(l.area) LIKE ?)")
        params += [like, like, f"%{digits or q}%", like, like, like]
    if lt in core.TYPE_LABELS:
        where.append("(l.lead_type=? OR l.roles LIKE ?)")
        params += [lt, f"%,{lt},%"]
    if st in core.STATUS_LABELS:
        where.append("l.status=?")
        params.append(st)
    if src in core.SOURCE_LABELS:
        where.append("l.source=?")
        params.append(src)
    if temp == "hot":
        where.append("l.score>=70")
    elif temp == "warm":
        where.append("l.score>=45 AND l.score<70")
    elif temp == "cold":
        where.append("l.score<45")
    elif temp == "followup":
        where.append("l.next_follow_up IS NOT NULL AND l.next_follow_up<>'' AND l.next_follow_up<=?")
        params.append(local_today().isoformat())
    assigned = request.args.get("assigned", "")
    if assigned == "none":
        where.append("l.assigned_to IS NULL")
    elif assigned.isdigit():
        where.append("l.assigned_to=?")
        params.append(int(assigned))
    sc, sp = web.scope("l")
    if sc:
        where.append(sc.replace(" AND ", "", 1))
        params += sp
    order = {"score": "l.score DESC, l.updated_at DESC", "new": "l.created_at DESC", "name": "l.last_name, l.first_name",
             "next": "l.next_action_at IS NULL, l.next_action_at",
             "followup": "l.next_follow_up IS NULL, l.next_follow_up"}.get(sort, "l.score DESC")
    rows = g.db.execute(
        f"SELECT l.*, s.name AS seq_name FROM leads l LEFT JOIN sequences s ON s.id=l.sequence_id "
        f"WHERE {' AND '.join(where)} ORDER BY {order} LIMIT 1000", params
    ).fetchall()
    seqs = g.db.execute("SELECT * FROM sequences WHERE active=1 ORDER BY lead_type, name").fetchall()
    return render_template("leads.html", leads=rows, seqs=seqs, args=request.args)


@app.post("/leads/bulk")
def leads_bulk():
    ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()][:2000]
    action = request.form.get("action") or ""
    if ids:  # only contacts this person can see; anything else in the form is ignored
        sc, sp = permissions.contact_scope("l")
        marks = ",".join("?" for _ in ids)
        ids = [r[0] for r in g.db.execute(f"SELECT l.id FROM leads l WHERE l.id IN ({marks}){sc}", (*ids, *sp)).fetchall()]
    if not ids:
        flash("Select at least one contact first.", "error")
        return redirect(security.back(url_for("leads")))
    if action == "delete" and not permissions.can("contacts.delete"):
        security.deny()
    if action.startswith("assign:") and not permissions.can("contacts.assign"):
        security.deny()
    uid = None
    if action.startswith("assign:"):
        target = action[7:]
        uid = int(target) if target.isdigit() else None
        if uid and not g.db.execute("SELECT 1 FROM users WHERE id=? AND active=1", (uid,)).fetchone():
            flash("That team member isn't active.", "error")
            return redirect(security.back(url_for("leads")))
    n = 0
    for lid in ids:
        if action == "auto_enroll":
            n += 1 if core.enroll(g.db, g.s, lid) else 0
        elif action.startswith("seq:") and action[4:].isdigit():
            n += 1 if core.enroll(g.db, g.s, lid, int(action[4:])) else 0
        elif action == "stop":
            core.stop_sequence(g.db, lid)
            n += 1
        elif action.startswith("status:") and action[7:] in core.STATUS_LABELS:
            core.set_status(g.db, lid, action[7:])
            n += 1
        elif action.startswith("assign:"):
            g.db.execute("UPDATE leads SET assigned_to=? WHERE id=?", (uid, lid))
            g.db.execute("UPDATE tasks SET assigned_to=? WHERE lead_id=? AND done=0", (uid, lid))
            n += 1
        elif action.startswith("role:") and action[5:] in core.TYPE_LABELS:
            lead = core.get_lead(g.db, lid)
            core.update_lead(g.db, lid, {"roles": core.roles_of(lead) + [action[5:]]})
            n += 1
        elif action == "delete":
            g.db.execute("DELETE FROM leads WHERE id=?", (lid,))
            n += 1
    if action == "delete" or action.startswith("assign:"):
        audit.log("contacts.bulk_" + action.split(":")[0], entity="lead",
                  detail=f"{n} contact(s): ids {', '.join(map(str, ids[:50]))}" + (f"; to user {uid}" if action.startswith("assign:") else ""))
    commit()
    flash(f"Updated {n} contact(s).", "ok")
    return redirect(security.back(url_for("leads")))


def _claim_new_lead(lead_id):
    """Contacts created by someone who only sees their own records are assigned to them."""
    if not permissions.sees_all_contacts() and permissions.current_user_id():
        uid = permissions.current_user_id()
        g.db.execute("UPDATE leads SET assigned_to=? WHERE id=? AND assigned_to IS NULL", (uid, lead_id))
        g.db.execute("UPDATE tasks SET assigned_to=? WHERE lead_id=? AND assigned_to IS NULL", (uid, lead_id))


def _hidden_duplicate(data):
    """For people who don't see every contact: an existing contact (matched by
    email, phone or address) that belongs to someone else. Merging into it would
    change a record they're not allowed to see."""
    if permissions.sees_all_contacts():
        return None
    dup = core.find_duplicate(g.db, core.clean_lead_data(dict(data)))
    if dup and not permissions.can_see_contact(g.db, dup):
        return dup
    return None


def _form_lead_data():
    data = request.form.to_dict()
    for f in core.BOOL_FIELDS:
        data[f] = "1" if request.form.get(f) else "0"
    data["roles"] = request.form.getlist("roles")
    return data


@app.route("/leads/new", methods=["GET", "POST"])
def lead_new():
    if request.method == "POST":
        data = _form_lead_data()
        if not request.form.get("inbound"):
            data.pop("inbound", None)  # let the lead source decide
        dnc_all = data.pop("do_not_contact", "0") == "1"
        if _hidden_duplicate(data):
            flash("A contact with that email, phone or address already exists and is assigned to someone else. "
                  "Ask the owner to assign it to you.", "error")
            return render_template("lead_form.html", lead={**data, "roles": ",".join(data.get("roles") or [])}, new=True)
        lead_id, created = core.upsert_lead(g.db, data)
        if created:
            _claim_new_lead(lead_id)
        if data.get("sms_consent") == "1":
            g.db.execute("UPDATE leads SET consent_text=? WHERE id=? AND consent_text=''",
                         ("Recorded manually by agent: " + (request.form.get("consent_note") or "consent on file"), lead_id))
        if dnc_all:
            core.set_do_not_contact(g.db, lead_id)
        elif request.form.get("enroll"):
            if not core.enroll(g.db, g.s, lead_id):
                lead = core.get_lead(g.db, lead_id)
                if lead["lead_type"] in core.NURTURE_TYPES:
                    flash("Relationship contacts don't get a sales sequence. They'll get check-in reminders instead.", "ok")
                elif not lead.get("has_agent"):
                    flash("No matching sequence was found. Pick one from the contact page.", "error")
        commit()
        if request.form.get("enroll") and not dnc_all:
            engine.run_sequences(lead_id=lead_id, max_seconds=20)
        flash("Contact added." if created else "That contact already existed, so I merged the new details into it.", "ok")
        return redirect(url_for("lead_detail", lead_id=lead_id))
    t = request.args.get("type", "seller")
    return render_template("lead_form.html", lead={"lead_type": t, "source": "manual", "roles": f",{t},"}, new=True)


@app.route("/leads/<int:lead_id>")
def lead_detail(lead_id):
    lead = core.get_lead(g.db, lead_id)
    if not lead:
        abort(404)
    if not web.can_see_lead(lead):
        security.deny()
    timeline, cat_counts = _contact_timeline(lead_id, request.args.get("t", "all"))
    tasks = g.db.execute("SELECT * FROM tasks WHERE lead_id=? ORDER BY done, due_at", (lead_id,)).fetchall()
    appts = g.db.execute("SELECT * FROM appointments WHERE lead_id=? ORDER BY starts_at DESC", (lead_id,)).fetchall()
    seqs = g.db.execute("SELECT * FROM sequences WHERE active=1 AND lead_type=? ORDER BY name", (lead["lead_type"],)).fetchall()
    lead_r = engine._with_open_house(g.db, lead)
    seq, steps = None, []
    if lead["sequence_id"]:
        seq = g.db.execute("SELECT * FROM sequences WHERE id=?", (lead["sequence_id"],)).fetchone()
        for i, st in enumerate(core.get_steps(g.db, lead["sequence_id"])):
            st["rendered_subject"] = render(st["subject"], lead_r, g.s)
            st["rendered_body"] = render(st["body"], lead_r, g.s)
            st["done"] = i < (lead["sequence_step"] or 0)
            st["current"] = i == (lead["sequence_step"] or 0) and lead["next_action_at"]
            st["blocked"] = {"email": engine.can_email, "sms": engine.can_text, "call": engine.can_call}[st["channel"]](lead)
            steps.append(st)
    checks = {"email": engine.can_email(lead), "sms": engine.can_text(lead), "call": engine.can_call(lead)}
    attempts = compliance.attempts_last_24h(g.db, lead_id)
    open_house = None
    if lead.get("open_house_id"):
        open_house = g.db.execute("SELECT * FROM open_houses WHERE id=?", (lead["open_house_id"],)).fetchone()
    deals = [dict(r, c=phase3_pipeline.commission(dict(r))) for r in g.db.execute(
        "SELECT d.*, p.address FROM deals d LEFT JOIN properties p ON p.id=d.property_id WHERE d.lead_id=?"
        + permissions.deal_scope("d")[0] + " ORDER BY d.created_at DESC",
        (lead_id, *permissions.deal_scope("d")[1])).fetchall()]
    assignee = g.db.execute("SELECT name FROM users WHERE id=?", (lead["assigned_to"],)).fetchone() if lead.get("assigned_to") else None
    import crm
    rel = _contact_relationships(lead)
    consent_history = g.db.execute("SELECT kind, detail, created_at, actor FROM activities WHERE lead_id=? AND kind IN "
                                   "('opt_out','opt_in','consent') ORDER BY created_at DESC", (lead_id,)).fetchall()
    campaigns = g.db.execute("SELECT b.subject, r.status, r.sent_at, b.created_at FROM broadcast_recipients r "
                             "JOIN broadcasts b ON b.id=r.broadcast_id WHERE r.lead_id=? ORDER BY b.id DESC LIMIT 20", (lead_id,)).fetchall()
    engagement = {
        "sent": g.db.execute("SELECT COUNT(*) FROM messages WHERE lead_id=? AND direction='out' AND status='sent'", (lead_id,)).fetchone()[0],
        "replies": g.db.execute("SELECT COUNT(*) FROM messages WHERE lead_id=? AND direction='in'", (lead_id,)).fetchone()[0],
        "calls": g.db.execute("SELECT COUNT(*) FROM activities WHERE lead_id=? AND kind='call'", (lead_id,)).fetchone()[0],
        "appointments": len(appts),
    }
    return render_template("lead_detail.html", lead=lead, timeline=timeline, cat_counts=cat_counts,
                           timeline_filter=request.args.get("t", "all"), rel=rel, TIMELINE_CATEGORIES=TIMELINE_CATEGORIES,
                           now_iso=iso(now_utc()), consent_history=consent_history,
                           campaigns=campaigns, engagement=engagement, stages=crm.stages(g.db),
                           stage_label=crm.stage_map(g.db).get(lead.get("pipeline_stage") or "new_lead", {}).get("label", ""),
                           tasks=tasks, appts=appts, seqs=seqs,
                           deals=deals, assignee=assignee["name"] if assignee else None,
                           seq=seq, steps=steps, checks=checks, consent_text=core.consent_text(g.s),
                           attempts=len(attempts), max_attempts=compliance.FL_MAX_ATTEMPTS_24H,
                           in_window=compliance.in_contact_window(g.s), window=compliance.window_hours(g.s),
                           open_house=open_house, today=local_today().isoformat())


TIMELINE_CATEGORIES = [("all", "All"), ("email", "Email"), ("sms", "Texts"), ("call", "Calls"), ("note", "Notes"),
                       ("appointment", "Appointments"), ("task", "Tasks"), ("deal", "Deals & pipeline"), ("system", "System")]
_ACT_CATEGORY = {"call": "call", "note": "note", "appointment": "appointment", "task": "task", "deal": "deal",
                 "stage": "deal", "analysis": "deal", "lease": "deal", "application": "deal"}


def _contact_timeline(lead_id, only="all"):
    """Every email, text, call, note, appointment, task and milestone for one contact, newest first,
    with who did it."""
    items = []
    for m in g.db.execute("SELECT * FROM messages WHERE lead_id=?", (lead_id,)).fetchall():
        m = dict(m)
        items.append({"type": "msg", "cat": m["channel"] if m["channel"] in ("email", "sms") else "system", "at": m["created_at"],
                      "who": m.get("actor") or ("" if m["direction"] == "in" else "not recorded"), **m})
    for a in g.db.execute("SELECT * FROM activities WHERE lead_id=?", (lead_id,)).fetchall():
        a = dict(a)
        items.append({"type": "act", "cat": _ACT_CATEGORY.get(a["kind"], "system"), "at": a["created_at"],
                      "who": a.get("actor") or "not recorded", **a})
    for t in g.db.execute("SELECT * FROM tasks WHERE lead_id=?", (lead_id,)).fetchall():
        t = dict(t)
        items.append({"type": "task", "cat": "task", "at": t["created_at"], "who": "", **t})
    counts = {}
    for it in items:
        counts[it["cat"]] = counts.get(it["cat"], 0) + 1
    counts["all"] = len(items)
    if only != "all":
        items = [it for it in items if it["cat"] == only]
    items.sort(key=lambda x: (x["at"] or "", x.get("id") or 0), reverse=True)
    return items, counts


def _contact_relationships(lead):
    """Properties, rentals, analyses and past transactions connected to a contact (only what this person may see)."""
    lid = lead["id"]
    out = {"properties": [], "leases": [], "applications": [], "purchases": [], "sales": []}
    if permissions.can("properties.view"):
        ps, pp = permissions.property_scope("p")
        props = {r["id"]: dict(r, why="Landlord / owner") for r in g.db.execute(
            f"SELECT p.* FROM properties p WHERE p.landlord_lead_id=? {ps}", (lid, *pp)).fetchall()}
        if (lead.get("address") or "").strip():
            pid = core.find_property(g.db, lead["address"], lead.get("zip") or "")
            if pid and pid not in props and permissions.can_see_property(g.db, pid):
                props[pid] = dict(core.get_property(g.db, pid), why="Their address")
        for r in g.db.execute(f"SELECT p.* FROM properties p WHERE p.id IN (SELECT property_id FROM deals WHERE lead_id=?) {ps}",
                              (lid, *pp)).fetchall():
            props.setdefault(r["id"], dict(r, why="On a deal"))
        out["properties"] = list(props.values())
    if permissions.can("rentals.view"):
        out["leases"] = [dict(r) for r in g.db.execute(
            "SELECT s.*, p.address FROM leases s LEFT JOIN properties p ON p.id=s.property_id "
            "WHERE s.tenant_lead_id=? OR s.landlord_lead_id=? ORDER BY s.start_date DESC", (lid, lid)).fetchall()]
        out["applications"] = [dict(r) for r in g.db.execute(
            "SELECT a.*, p.address FROM applications a LEFT JOIN properties p ON p.id=a.property_id WHERE a.lead_id=? "
            "ORDER BY a.created_at DESC", (lid,)).fetchall()]
    if permissions.can("deals.view"):
        dsc, dsp = permissions.deal_scope("d")
        for r in g.db.execute(f"SELECT d.*, p.address FROM deals d LEFT JOIN properties p ON p.id=d.property_id "
                              f"WHERE d.lead_id=? AND d.status='closed' {dsc} ORDER BY d.closed_at DESC", (lid, *dsp)).fetchall():
            (out["purchases"] if r["side"] in ("buyer", "tenant") else out["sales"]).append(dict(r))
    return out


@app.route("/leads/<int:lead_id>/edit", methods=["GET", "POST"])
def lead_edit(lead_id):
    lead = core.get_lead(g.db, lead_id)
    if not lead:
        abort(404)
    if not web.can_see_lead(lead):
        security.deny()
    if request.method == "POST":
        data = _form_lead_data()
        clean = core.clean_lead_data(data)
        if clean.get("sms_consent") and not lead["sms_consent"]:
            clean_note = request.form.get("consent_note") or "consent on file"
            g.db.execute("UPDATE leads SET consent_text=? WHERE id=?", ("Recorded manually by agent: " + clean_note, lead_id))
        status = clean.pop("status", None)
        dnc_all = clean.pop("do_not_contact", 0)
        core.update_lead(g.db, lead_id, clean)
        if status:
            core.set_status(g.db, lead_id, status)
        if dnc_all and not lead["do_not_contact"]:
            core.set_do_not_contact(g.db, lead_id)
        elif not dnc_all and lead["do_not_contact"]:
            g.db.execute("UPDATE leads SET do_not_contact=0 WHERE id=?", (lead_id,))
            core.log(g.db, lead_id, "edited", "Do-not-contact removed. Email/text opt-outs stay in place until you change them.")
        if clean.get("has_agent") and lead["next_action_at"]:
            core.stop_sequence(g.db, lead_id, "Automated follow-up stopped: working with another agent")
        core.log(g.db, lead_id, "edited", "Contact details updated")
        core.rescore(g.db, lead_id)
        commit()
        flash("Saved.", "ok")
        return redirect(url_for("lead_detail", lead_id=lead_id))
    return render_template("lead_form.html", lead=lead, new=False)


@app.post("/leads/<int:lead_id>/action")
def lead_action(lead_id):
    lead = core.get_lead(g.db, lead_id)
    if not lead:
        abort(404)
    if not web.can_see_lead(lead):
        security.deny()
    a = request.form.get("action")
    needs = {"assign": "contacts.assign", "delete": "contacts.delete", "send": "messages.send",
             "note": "contacts.note", "call_log": "contacts.note"}.get(a, "contacts.edit")
    if not permissions.can(needs):
        security.deny()
    if a == "assign":
        uid = request.form.get("assigned_to", "")
        uid = int(uid) if uid.isdigit() else None
        if uid and not g.db.execute("SELECT 1 FROM users WHERE id=? AND active=1", (uid,)).fetchone():
            abort(400)
        audit.log("contact.assigned", entity="lead", entity_id=lead_id, detail=f"to user {uid or 'owner'}")
        g.db.execute("UPDATE leads SET assigned_to=? WHERE id=?", (uid, lead_id))
        g.db.execute("UPDATE tasks SET assigned_to=? WHERE lead_id=? AND done=0", (uid, lead_id))
        who = g.db.execute("SELECT name FROM users WHERE id=?", (uid,)).fetchone() if uid else None
        core.log(g.db, lead_id, "assigned", f"Assigned to {who['name'] if who else 'owner'}")
        commit()
        return redirect(url_for("lead_detail", lead_id=lead_id))
    if a == "status":
        core.set_status(g.db, lead_id, request.form.get("status"))
    elif a == "note":
        note = request.form.get("note", "").strip()
        if note:
            core.log(g.db, lead_id, "note", note)
            g.db.execute("UPDATE leads SET last_contacted_at=COALESCE(last_contacted_at, ?) WHERE id=?", (iso(now_utc()), lead_id))
    elif a == "follow_up":
        d = core._parse_date(request.form.get("next_follow_up", ""))
        g.db.execute("UPDATE leads SET next_follow_up=? WHERE id=?", (d or None, lead_id))
        core.log(g.db, lead_id, "follow_up", f"Next follow-up set for {d}" if d else "Next follow-up cleared")
    elif a == "call_log":
        outcome = request.form.get("outcome", "")
        note = request.form.get("note", "").strip()
        warn = []
        if not compliance.in_contact_window(g.s):
            warn.append("outside 8 a.m.–8 p.m.")
        if len(compliance.attempts_last_24h(g.db, lead_id)) >= compliance.FL_MAX_ATTEMPTS_24H:
            warn.append(f"more than {compliance.FL_MAX_ATTEMPTS_24H} attempts in 24 hours")
        core.log(g.db, lead_id, "call", f"Call: {outcome}" + (f". {note}" if note else ""))
        g.db.execute("UPDATE leads SET last_contacted_at=? WHERE id=?", (iso(now_utc()), lead_id))
        if warn and lead["lead_type"] not in core.NURTURE_TYPES and not lead["inbound"]:
            flash("Heads up: this sales call was " + " and ".join(warn) + ". Florida limits sales calls to 8 a.m.–8 p.m. and 3 per 24 hours.", "error")
        if outcome == "Talked: interested":
            core.set_status(g.db, lead_id, "hot", "call")
        elif outcome == "Talked: set appointment":
            core.set_status(g.db, lead_id, "appointment", "call")
        elif outcome == "Talked: not interested":
            core.set_status(g.db, lead_id, "dead", "call")
        elif outcome == "Asked not to be called":
            g.db.execute("INSERT INTO dnc_numbers(phone) VALUES(?) ON CONFLICT DO NOTHING", (lead["phone"],))
            g.db.execute("UPDATE leads SET dnc=1, inbound=0 WHERE id=?", (lead_id,))
            g.db.execute("UPDATE tasks SET done=1, done_at=?, outcome='Cancelled: asked not to be called' WHERE lead_id=? AND done=0 AND title LIKE 'Call%'",
                         (iso(now_utc()), lead_id))
            core.log(g.db, lead_id, "opt_out", "Asked not to be called. Added to your Do Not Call list.")
        elif outcome == "Working with another agent":
            g.db.execute("UPDATE leads SET has_agent=1 WHERE id=?", (lead_id,))
            core.stop_sequence(g.db, lead_id, "Automated follow-up stopped: working with another agent")
        elif lead["status"] == "new":
            core.set_status(g.db, lead_id, "contacting")
        if outcome.startswith("Talked"):
            import crm
            crm.advance_to(g.db, lead_id, "contacted", "talked on the phone")
    elif a == "enroll":
        seq_id = request.form.get("sequence_id")
        res = core.enroll(g.db, g.s, lead_id, int(seq_id) if seq_id and seq_id.isdigit() else None)
        if res and lead["status"] in core.STOP_STATUSES:
            g.db.execute("UPDATE leads SET status='contacting' WHERE id=?", (lead_id,))
        if not res:
            flash("No sequence matched. Pick one from the list (contacts marked do-not-contact or working with another agent can't be enrolled).", "error")
        commit()
        engine.run_sequences(lead_id=lead_id, max_seconds=20)
    elif a == "stop":
        core.stop_sequence(g.db, lead_id)
    elif a == "optout_email":
        g.db.execute("UPDATE leads SET opted_out_email=1 WHERE id=?", (lead_id,))
        core.log(g.db, lead_id, "opt_out", "Marked as unsubscribed from email")
    elif a == "optout_sms":
        g.db.execute("UPDATE leads SET opted_out_sms=1 WHERE id=?", (lead_id,))
        core.log(g.db, lead_id, "opt_out", "Marked as opted out of texts")
    elif a == "do_not_contact":
        core.set_do_not_contact(g.db, lead_id, "Marked do not contact")
        audit.log("contact.do_not_contact", entity="lead", entity_id=lead_id)
    elif a == "appointment":
        when = request.form.get("when", "")
        try:
            local = dt.datetime.strptime(when, "%Y-%m-%dT%H:%M").replace(tzinfo=tz_of(g.s))
        except ValueError:
            flash("Pick a date and time for the appointment.", "error")
            return redirect(url_for("lead_detail", lead_id=lead_id))
        kind = request.form.get("kind", "meeting")
        name = f"{lead['first_name']} {lead['last_name']}".strip() or "client"
        title = request.form.get("title", "").strip() or f"{kind.replace('_', ' ').capitalize()}: {name}"
        g.db.execute(
            "INSERT INTO appointments(lead_id, title, kind, starts_at, minutes, location, notes, created_at) VALUES(?,?,?,?,?,?,?,?)",
            (lead_id, title, kind, iso(local), int(request.form.get("minutes") or 60), request.form.get("location", ""),
             request.form.get("notes", ""), iso(now_utc())),
        )
        core.log(g.db, lead_id, "appointment", f"Appointment set: {title}")
        if lead["status"] in ("new", "contacting", "replied", "hot"):
            core.set_status(g.db, lead_id, "appointment", "appointment booked")
        commit()
        flash("Appointment saved. Use 'Add to Google Calendar' to put it on your calendar.", "ok")
    elif a == "send":
        ch = request.form.get("channel")
        subject, body = request.form.get("subject", ""), request.form.get("body", "")
        flags = compliance.fair_housing_flags(f"{subject}\n{body}")
        if flags and not request.form.get("fh_reviewed"):
            flash("Not sent. Check these words for fair housing: " + "; ".join(f"“{f['phrase']}” ({f['why']})" for f in flags)
                  + ". If they're fine in context, tick “I've reviewed” and send again.", "error")
            return redirect(url_for("lead_detail", lead_id=lead_id))
        if ch not in ("email", "sms"):
            abort(400)
        status, detail = engine.send_to_lead(g.db, g.s, lead, ch, subject, body, enforce_limits=False, automated=False)
        audit.log("message.manual_" + status, entity="lead", entity_id=lead_id, detail=f"channel {ch}")
        if status in ("sent", "dry_run"):
            flash("Sent." if status == "sent" else "Dry-run mode is on, so this was saved as a preview and not actually sent.", "ok")
        elif status == "deferred":
            flash("Not sent: it's outside your texting hours or you've reached 3 calls/texts to this person in 24 hours.", "error")
        else:
            flash(f"Not sent: {detail}.", "error")
    elif a == "delete":
        g.db.execute("DELETE FROM leads WHERE id=?", (lead_id,))
        audit.log("contact.deleted", entity="lead", entity_id=lead_id,
                  detail=f"{lead.get('first_name', '')} {lead.get('last_name', '')}".strip())
        commit()
        flash("Contact deleted.", "ok")
        return redirect(url_for("leads"))
    core.rescore(g.db, lead_id)
    commit()
    return redirect(url_for("lead_detail", lead_id=lead_id))


@app.post("/appointments/<int:appt_id>")
def appointment_update(appt_id):
    a = g.db.execute("SELECT * FROM appointments WHERE id=?", (appt_id,)).fetchone()
    if not a:
        abort(404)
    if a["lead_id"]:
        allowed = permissions.can_see_contact(g.db, a["lead_id"])
    elif a["property_id"]:
        allowed = permissions.can("rentals.edit") and permissions.can_see_property(g.db, a["property_id"])
    else:
        allowed = permissions.sees_all_contacts()
    if not allowed:
        security.deny()
    st = request.form.get("status")
    if st in ("done", "cancelled", "no_show", "scheduled"):
        g.db.execute("UPDATE appointments SET status=? WHERE id=?", (st, appt_id))
        if a["lead_id"]:
            core.log(g.db, a["lead_id"], "appointment", f"Appointment {st.replace('_', ' ')}: {a['title']}")
        commit()
    return redirect(security.back(url_for("dashboard")))


@app.template_global()
def gcal_link(appt, lead=None):
    """A link that opens Google Calendar with the event filled in."""
    from urllib.parse import urlencode
    start = parse_iso(appt["starts_at"])
    end = start + dt.timedelta(minutes=int(appt["minutes"] or 60))
    fmt = "%Y%m%dT%H%M%SZ"
    details = appt["notes"] or ""
    if lead:
        bits = [f"{lead.get('first_name') or ''} {lead.get('last_name') or ''}".strip(),
                pretty_phone(lead.get("phone")), lead.get("email") or ""]
        details = " · ".join(b for b in bits if b) + ("\n" + details if details else "")
    q = {"action": "TEMPLATE", "text": appt["title"], "dates": f"{start.strftime(fmt)}/{end.strftime(fmt)}",
         "details": details, "location": appt["location"] or ""}
    return "https://calendar.google.com/calendar/render?" + urlencode(q)


EXPORT_COLS = ["id", "lead_type", "roles", "source", "status", "score", "first_name", "last_name", "email", "phone",
               "address", "city", "state", "zip", "area", "price_min", "price_max", "timeframe_months",
               "preapproved", "years_owned", "equity_pct", "absentee", "inbound", "has_agent", "sms_consent",
               "sms_consent_at", "consent_text", "dnc", "do_not_contact", "opted_out_email", "opted_out_sms",
               "next_follow_up", "birthday", "home_anniversary", "last_contacted_at", "last_reply_at", "created_at", "notes"]


@app.route("/export.csv")
def export_csv():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(EXPORT_COLS)
    sc, sp = permissions.contact_scope("l")
    n = 0
    for r in g.db.execute(f"SELECT {', '.join('l.' + c for c in EXPORT_COLS)} FROM leads l WHERE 1=1 {sc} ORDER BY l.id", sp).fetchall():
        w.writerow([security.csv_safe((r[c] or "").replace(",", ";").strip(";") if c == "roles" else r[c]) for c in EXPORT_COLS])
        n += 1
    audit.log("export.contacts", detail=f"{n} contacts")
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=contacts.csv"})


BACKUP_TABLES = ["leads", "messages", "activities", "tasks", "appointments", "open_houses",
                 "sequences", "sequence_steps", "dnc_numbers", "properties", "analyses", "deals", "deal_items",
                 "incomes", "expenses", "mileage", "content_items", "broadcasts", "broadcast_recipients",
                 "applications", "leases", "users", "audit_events"]
# Passwords never leave the database, not even hashed.
BACKUP_QUERIES = {"users": "SELECT id, name, email, role, active, created_at FROM users"}


@app.route("/backup.zip")
def backup_zip():
    """Everything in one download: one spreadsheet (CSV) per table. Passwords
    and other secrets are left out on purpose."""
    import zipfile
    mem = io.BytesIO()
    with zipfile.ZipFile(mem, "w", zipfile.ZIP_DEFLATED) as z:
        for t in BACKUP_TABLES:
            cur = g.db.execute(BACKUP_QUERIES.get(t, f"SELECT * FROM {t}"))
            rows = cur.fetchall()
            buf = io.StringIO()
            w = csv.writer(buf)
            if rows:
                w.writerow(list(rows[0].keys()))
                for r in rows:
                    w.writerow([security.csv_safe(v) for v in r])
            z.writestr(f"{t}.csv", buf.getvalue())
        safe = {k: v for k, v in g.s.items()
                if k not in ("smtp_pass", "imap_pass", "twilio_token", "app_password", "secret_key", "session_version")
                and not k.startswith("_")}
        z.writestr("settings.csv", "key,value\n" + "".join(f'"{k}","{str(v).replace(chr(34), chr(39))}"\n' for k, v in sorted(safe.items())))
        z.writestr("README.txt", "Backup of your real estate hub, made " + iso(now_utc()) +
                   ".\nEach .csv file opens in Excel or Google Sheets. contacts are in leads.csv.\n"
                   "Passwords are not included; you'll re-enter them in Settings if you ever restore.\n")
    db.set_settings(g.db, {"last_backup_at": iso(now_utc())})
    audit.log("backup.downloaded")
    name = f"hub-backup-{local_today().isoformat()}.zip"
    return Response(mem.getvalue(), mimetype="application/zip",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


# ---------------------------------------------------------------- CSV import
FIELD_GUESSES = {
    "first_name": ["firstname", "first", "fname", "ownerfirstname", "owner1firstname", "givenname"],
    "last_name": ["lastname", "last", "lname", "ownerlastname", "owner1lastname", "surname", "familyname"],
    "full_name": ["name", "fullname", "ownername", "owner1fullname", "owner", "contactname", "leadname"],
    "email": ["email", "emailaddress", "email1", "primaryemail", "owneremail"],
    "phone": ["phone", "phonenumber", "mobile", "cell", "cellphone", "mobilephone", "phone1", "primaryphone", "ownerphone"],
    "address": ["address", "propertyaddress", "streetaddress", "street", "siteaddress", "address1", "situsaddress"],
    "city": ["city", "propertycity", "sitecity"],
    "state": ["state", "propertystate", "st"],
    "zip": ["zip", "zipcode", "postalcode", "propertyzip", "postal"],
    "area": ["area", "desiredarea", "neighborhood", "location", "searcharea", "lookingin"],
    "price_min": ["pricemin", "minprice", "budgetmin", "minbudget"],
    "price_max": ["pricemax", "maxprice", "budget", "budgetmax", "maxbudget", "pricerange"],
    "timeframe_months": ["timeframe", "timeframemonths", "timeline", "monthstomove"],
    "years_owned": ["yearsowned", "ownershiplength", "lengthofownership"],
    "equity_pct": ["equity", "equitypct", "equitypercent", "estimatedequitypercent", "estequity"],
    "notes": ["notes", "note", "comments", "message"],
    "preapproved": ["preapproved", "preapproval"],
    "absentee": ["absentee", "absenteeowner", "ownernotoccupied"],
    "sms_consent": ["smsconsent", "textconsent", "consenttotext"],
    "roles": ["roles", "tags", "type", "contacttype", "category"],
    "birthday": ["birthday", "birthdate", "dob", "dateofbirth"],
    "home_anniversary": ["homeanniversary", "closingdate", "closedate", "purchasedate", "lastsaledate", "saledate"],
}
IMPORT_FIELDS = list(FIELD_GUESSES)
MAX_IMPORT_ROWS = 20000
IMPORT_ALERT_LIMIT = 10  # alerts for the first 10 new inbound leads in one import, not hundreds


def _norm(h):
    return re.sub(r"[^a-z0-9]", "", (h or "").lower())


def guess_mapping(headers):
    mapping, used = {}, set()
    for field, syns in FIELD_GUESSES.items():
        for h in headers:
            if h not in used and _norm(h) in syns:
                mapping[field] = h
                used.add(h)
                break
    return mapping


def _read_csv(text):
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff"), newline=""))
    rows = list(reader)
    return reader.fieldnames or [], rows


@app.route("/import", methods=["GET", "POST"])
def import_leads():
    if request.method == "POST":
        f = request.files.get("file")
        if not f or not f.filename:
            flash("Choose a CSV file to upload.", "error")
            return redirect(url_for("import_leads"))
        if not f.filename.lower().endswith((".csv", ".txt")):
            flash("Upload a .csv file (in Excel: File → Save As → CSV).", "error")
            return redirect(url_for("import_leads"))
        token = secrets.token_hex(8)
        raw_bytes = f.read()
        if b"\x00" in raw_bytes[:4096]:
            flash("That file isn't a plain-text CSV. Save it as CSV and try again.", "error")
            return redirect(url_for("import_leads"))
        text = raw_bytes.decode("utf-8-sig", "replace")
        try:
            headers, rows = _read_csv(text)
        except csv.Error:
            flash("That CSV file couldn't be read. Save it again as CSV and retry.", "error")
            return redirect(url_for("import_leads"))
        if len(rows) > MAX_IMPORT_ROWS or len(headers) > 200:
            flash(f"That file is too big for one import (limit {MAX_IMPORT_ROWS:,} rows). Split it into smaller files.", "error")
            return redirect(url_for("import_leads"))
        session["import_token"] = token  # only the person who uploaded it can import it
        old = iso(now_utc() - dt.timedelta(days=1))
        g.db.execute("DELETE FROM uploads WHERE created_at<?", (old,))
        g.db.execute("INSERT INTO uploads(token, filename, content, created_at) VALUES(?,?,?,?)",
                     (token, f.filename, text, iso(now_utc())))
        commit()
        if not headers:
            flash("That file doesn't look like a CSV with a header row.", "error")
            return redirect(url_for("import_leads"))
        return render_template("import_map.html", token=token, headers=headers, preview=rows[:5],
                               count=len(rows), mapping=guess_mapping(headers), fields=IMPORT_FIELDS,
                               filename=f.filename)
    return render_template("import.html")


@app.post("/import/confirm")
def import_confirm():
    token = request.form.get("token", "")
    if not re.fullmatch(r"[0-9a-f]{16}", token) or token != session.get("import_token"):
        abort(400)
    up = g.db.execute("SELECT content FROM uploads WHERE token=?", (token,)).fetchone()
    if not up:
        flash("Upload expired. Please upload the file again.", "error")
        return redirect(url_for("import_leads"))
    headers, rows = _read_csv(up["content"])
    mapping = {f: request.form.get(f"map_{f}") for f in IMPORT_FIELDS if request.form.get(f"map_{f}")}
    defaults = {"lead_type": request.form.get("lead_type", "seller"), "source": request.form.get("source", "manual")}
    if request.form.get("inbound"):
        defaults["inbound"] = 1
    consent_all = request.form.get("sms_consent_all") == "1"
    auto_enroll = request.form.get("enroll") == "1"
    created = merged = skipped = enrolled = hidden = 0
    for row in rows:
        raw = {f: row.get(col, "") for f, col in mapping.items()}
        if raw.get("full_name") and not (raw.get("first_name") or raw.get("last_name")):
            parts = raw["full_name"].strip().split()
            if "," in raw["full_name"]:  # "SMITH, JOHN"
                last, _, first = raw["full_name"].partition(",")
                raw["first_name"], raw["last_name"] = first.strip().split(" ")[0] if first.strip() else "", last.strip()
            elif parts:
                raw["first_name"], raw["last_name"] = parts[0], " ".join(parts[1:])
        raw.pop("full_name", None)
        if consent_all:
            raw["sms_consent"] = "1"
        if not any((raw.get(k) or "").strip() for k in ("email", "phone", "address")):
            skipped += 1
            continue
        if _hidden_duplicate(raw):
            hidden += 1  # belongs to someone else; don't touch it
            continue
        lead_id, was_new = core.upsert_lead(g.db, raw, defaults)
        if was_new:
            _claim_new_lead(lead_id)
        if consent_all:
            g.db.execute("UPDATE leads SET consent_text=? WHERE id=? AND consent_text=''",
                         (f"Imported from {request.form.get('filename', 'CSV')}: agent confirmed these leads gave written consent to texts", lead_id))
        if was_new:
            created += 1
            if auto_enroll and core.enroll(g.db, g.s, lead_id):
                enrolled += 1
            if defaults.get("inbound") and created <= IMPORT_ALERT_LIMIT:
                speed.on_new_inbound_lead(g.db, g.s, lead_id, "imported as inbound")
        else:
            merged += 1
    g.db.execute("DELETE FROM uploads WHERE token=?", (token,))
    session.pop("import_token", None)
    audit.log("contacts.imported", detail=f"{created} new, {merged} merged, {skipped} skipped, {hidden} owned by others")
    commit()
    sent_note = ""
    if auto_enroll and enrolled:
        r = engine.run_sequences(max_seconds=20)
        n = r.get("sent", 0) + r.get("dry_run", 0)
        sent_note = f" {n} first message(s) {'previewed' if g.s.get('dry_run') == '1' else 'sent'} right away."
        if r.get("more"):
            sent_note += " The rest go out on the next run."
    flash(f"Imported {created} new lead(s), merged {merged} duplicate(s), skipped {skipped} row(s) with no email, phone or address."
          + (f" {enrolled} started on a follow-up sequence." if auto_enroll else "")
          + (f" {hidden} row(s) matched contacts assigned to someone else and were left alone." if hidden else "") + sent_note, "ok")
    return redirect(url_for("leads", sort="new"))


# ---------------------------------------------------------------- tasks & inbox
@app.route("/tasks")
def tasks():
    show = request.args.get("show", "due")
    q = ("SELECT t.*, l.first_name, l.last_name, l.phone, l.email, l.lead_type, l.score, l.address, l.dnc, l.inbound "
         "FROM tasks t JOIN leads l ON l.id=t.lead_id ")
    sc, sp = web.scope("l")
    if show == "done":
        rows = g.db.execute(q + f"WHERE t.done=1 {sc} ORDER BY t.done_at DESC LIMIT 200", sp).fetchall()
    elif show == "all":
        rows = g.db.execute(q + f"WHERE t.done=0 {sc} ORDER BY t.due_at", sp).fetchall()
    else:
        rows = g.db.execute(q + f"WHERE t.done=0 AND t.due_at<=? {sc} ORDER BY l.score DESC, t.due_at", (iso(now_utc()), *sp)).fetchall()
    return render_template("tasks.html", tasks=rows, show=show, in_window=compliance.in_contact_window(g.s),
                           window=compliance.window_hours(g.s))


@app.post("/tasks/<int:task_id>/done")
def task_done(task_id):
    t = g.db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not t:
        abort(404)
    if t["lead_id"]:
        allowed = permissions.can_see_contact(g.db, t["lead_id"])
    elif t["deal_id"]:
        allowed = permissions.can_see_deal(g.db, t["deal_id"])
    else:
        allowed = permissions.sees_all_contacts()
    if not allowed:
        security.deny()
    outcome = (request.form.get("outcome", "Done") or "Done")[:200]
    g.db.execute("UPDATE tasks SET done=1, done_at=?, outcome=? WHERE id=?", (iso(now_utc()), outcome, task_id))
    core.log(g.db, t["lead_id"], "task", f"Completed: {t['title']} ({outcome})")
    commit()
    return redirect(security.back(url_for("tasks")))


@app.post("/tasks/add")
def task_add():
    lead_id = request.form.get("lead_id", "")
    if not lead_id.isdigit():
        abort(400)
    lead_id = int(lead_id)
    if not permissions.can_see_contact(g.db, lead_id):
        security.deny()
    title = request.form.get("title", "").strip()[:300] or "Follow up"
    when = request.form.get("due", "")
    due = now_utc()
    if when:
        try:
            local = dt.datetime.strptime(when, "%Y-%m-%d").replace(hour=9, tzinfo=tz_of(g.s))
            due = local.astimezone(dt.timezone.utc)
        except ValueError:
            pass
    core.add_task(g.db, lead_id, title, due)
    commit()
    return redirect(url_for("lead_detail", lead_id=lead_id))


@app.route("/inbox")
def inbox():
    sc, sp = web.scope("l")
    rows = g.db.execute(
        "SELECT m.*, l.first_name, l.last_name, l.status, l.lead_type FROM messages m JOIN leads l ON l.id=m.lead_id "
        f"WHERE m.direction='in' {sc} ORDER BY m.created_at DESC LIMIT 200", sp
    ).fetchall()
    sent = g.db.execute(
        "SELECT m.*, l.first_name, l.last_name FROM messages m JOIN leads l ON l.id=m.lead_id "
        f"WHERE m.direction='out' {sc} ORDER BY m.created_at DESC LIMIT 100", sp
    ).fetchall()
    return render_template("inbox.html", replies=rows, sent=sent)


# ---------------------------------------------------------------- sequences
@app.route("/sequences")
def sequences():
    rows = g.db.execute(
        "SELECT s.*, (SELECT COUNT(*) FROM sequence_steps WHERE sequence_id=s.id) AS n_steps, "
        "(SELECT COUNT(*) FROM leads WHERE sequence_id=s.id AND next_action_at IS NOT NULL) AS n_active "
        "FROM sequences s ORDER BY lead_type DESC, id"
    ).fetchall()
    return render_template("sequences.html", seqs=rows)


@app.post("/sequences/new")
def sequence_new():
    name = request.form.get("name", "").strip() or "New sequence"
    cur = g.db.execute(
        "INSERT INTO sequences(name, lead_type, sources, audience, active, created_at) VALUES(?,?,?,?,1,?)",
        (name, request.form.get("lead_type", "seller"), "manual", "any", iso(now_utc())),
    )
    commit()
    return redirect(url_for("sequence_edit", seq_id=cur.lastrowid))


@app.route("/sequences/<int:seq_id>", methods=["GET", "POST"])
def sequence_edit(seq_id):
    seq = g.db.execute("SELECT * FROM sequences WHERE id=?", (seq_id,)).fetchone()
    if not seq:
        abort(404)
    if request.method == "POST":
        a = "delete_step" if request.form.get("delete_step") else request.form.get("action")
        if a == "meta":
            srcs = request.form.getlist("sources")
            g.db.execute(
                "UPDATE sequences SET name=?, lead_type=?, sources=?, audience=?, active=? WHERE id=?",
                (request.form.get("name", seq["name"]), request.form.get("lead_type", seq["lead_type"]),
                 ",".join(srcs) or "*", request.form.get("audience", "any"),
                 1 if request.form.get("active") else 0, seq_id),
            )
        elif a == "save_step":
            sid = request.form.get("step_id")
            if request.form.get("channel", "email") not in ("email", "sms", "call"):
                abort(400)
            if sid and not sid.isdigit():
                abort(400)
            try:
                day = int(request.form.get("day_offset") or 0)
            except ValueError:
                day = 0
            vals = (max(0, min(day, 3650)), request.form.get("channel", "email"),
                    request.form.get("subject", ""), request.form.get("body", ""))
            flags = compliance.fair_housing_flags(vals[2] + "\n" + vals[3])
            if flags:
                flash("Saved, but check for fair housing: " + "; ".join(f"“{f['phrase']}” ({f['why']})" for f in flags), "error")
            if sid:
                g.db.execute("UPDATE sequence_steps SET day_offset=?, channel=?, subject=?, body=? WHERE id=? AND sequence_id=?",
                             (*vals, int(sid), seq_id))
            else:
                n = g.db.execute("SELECT COALESCE(MAX(step_order),-1)+1 FROM sequence_steps WHERE sequence_id=?", (seq_id,)).fetchone()[0]
                g.db.execute("INSERT INTO sequence_steps(sequence_id, step_order, day_offset, channel, subject, body) VALUES(?,?,?,?,?,?)",
                             (seq_id, n, *vals))
            # keep steps ordered by day
            steps = g.db.execute("SELECT id FROM sequence_steps WHERE sequence_id=? ORDER BY day_offset, step_order, id", (seq_id,)).fetchall()
            for i, st in enumerate(steps):
                g.db.execute("UPDATE sequence_steps SET step_order=? WHERE id=?", (i, st["id"]))
        elif a == "delete_step":
            g.db.execute("DELETE FROM sequence_steps WHERE id=? AND sequence_id=?", (int(request.form["step_id"]), seq_id))
            steps = g.db.execute("SELECT id FROM sequence_steps WHERE sequence_id=? ORDER BY step_order, id", (seq_id,)).fetchall()
            for i, st in enumerate(steps):
                g.db.execute("UPDATE sequence_steps SET step_order=? WHERE id=?", (i, st["id"]))
        elif a == "delete":
            audit.log("sequence.deleted", entity="sequence", entity_id=seq_id, detail=seq["name"])
            g.db.execute("UPDATE leads SET sequence_id=NULL, next_action_at=NULL WHERE sequence_id=?", (seq_id,))
            g.db.execute("DELETE FROM sequences WHERE id=?", (seq_id,))
            commit()
            flash("Sequence deleted.", "ok")
            return redirect(url_for("sequences"))
        commit()
        if a != "save_step":
            flash("Saved.", "ok")
        elif not any(m for m in session.get("_flashes", []) if m[0] == "error"):
            flash("Saved.", "ok")
        return redirect(url_for("sequence_edit", seq_id=seq_id))
    steps = core.get_steps(g.db, seq_id)
    sample = {"first_name": "Jordan", "last_name": "Lee", "address": "123 Maple St", "city": "Springfield",
              "area": "Springfield", "price_min": 350000, "price_max": 450000}
    for st in steps:
        st["preview_subject"] = render(st["subject"], sample, g.s)
        st["preview_body"] = render(st["body"], sample, g.s)
        st["flags"] = compliance.fair_housing_flags(st["subject"] + "\n" + st["body"])
    return render_template("sequence_edit.html", seq=seq, steps=steps, merge_fields=MERGE_FIELD_NAMES,
                           seq_sources=[x.strip() for x in seq["sources"].split(",")])


# ---------------------------------------------------------------- settings
SETTINGS_FIELDS = ["agent_name", "agent_phone", "agent_email", "brokerage", "office_address", "license_number", "timezone",
                   "send_hour", "window_start", "window_end", "max_emails_per_day", "max_sms_per_day",
                   "smtp_host", "smtp_port", "smtp_user", "from_name", "imap_host", "imap_port", "imap_user",
                   "twilio_sid", "twilio_from", "checkin_days", "anniversary_subject", "anniversary_body",
                   "goal_calls", "goal_conversations", "goal_appointments", "goal_open_houses", "goal_new_contacts",
                   "goal_analyses", "tax_set_aside_pct", "income_goal", "default_commission_pct", "default_split_pct",
                   "default_fees", "mileage_rate"]
SECRET_FIELDS = ["smtp_pass", "imap_pass", "twilio_token"]


@app.route("/settings", methods=["GET", "POST"])
def settings():
    if request.method == "POST":
        a = request.form.get("action", "save")
        if a == "save":
            vals = {k: request.form.get(k, "").strip() for k in SETTINGS_FIELDS if k in request.form}
            for k in SECRET_FIELDS:
                v = request.form.get(k, "")
                if v:
                    vals[k] = v.strip()
                if request.form.get(f"clear_{k}"):
                    vals[k] = ""
            # The owner's password is changed on its own page (it asks for the current one).
            if not security.is_hosted() and (request.form.get("full_form") == "1" or "require_login" in request.form):
                # Only matters on your own computer; a hosted copy always requires a login.
                want = bool(request.form.get("require_login"))
                if want and not security.owner_password_configured(g.s):
                    flash("Set a login password first (Settings → Login → Change password), then turn on 'Require login'.", "error")
                else:
                    vals["login_off"] = "0" if want else "1"
            # Florida: sales calls and texts only between 8 a.m. and 8 p.m.
            if "window_start" in vals and "window_end" in vals:
                ws, we = compliance.window_hours(vals)
                if (vals["window_start"], vals["window_end"]) != (str(ws), str(we)):
                    flash(f"Contact hours set to {ws}:00–{we}:00. Florida allows sales calls and texts only 8 a.m.–8 p.m.", "error")
                vals["window_start"], vals["window_end"] = str(ws), str(we)
            full = request.form.get("full_form") == "1"  # checkboxes only count when the whole form was sent

            def box(name):
                if full or name in request.form:
                    return "1" if request.form.get(name) else "0"
                return g.s.get(name, "0")

            vals["anniversary_email"] = box("anniversary_email")
            merged = {**g.s, **vals}
            vals["license_active"] = box("license_active")
            if vals["license_active"] == "1" and compliance.license_problems(merged):
                vals["license_active"] = "0"
                flash("Outreach is still locked. Add " + ", ".join(compliance.license_problems(merged)) + " first.", "error")
            vals["dry_run"] = box("dry_run")
            if vals["dry_run"] == "0" and vals["license_active"] != "1":
                flash("Dry-run is off, but nothing will actually send until you confirm your license is active.", "error")
            changed = sorted(k for k, v in vals.items() if str(g.s.get(k, "")) != str(v))
            try:
                db.set_settings(g.db, vals)
            except db.SecretStoreError:
                g.db.rollback()
                flash("Not saved: the app can't encrypt passwords because SECRET_KEY isn't set. "
                      "Add SECRET_KEY in Vercel (see README), redeploy, then save again.", "error")
                return redirect(url_for("settings"))
            if changed:
                shown = [k if k not in db.SECRET_SETTINGS else f"{k} (changed; value not logged)" for k in changed]
                audit.log("settings.updated", detail=", ".join(shown))
            flash("Settings saved.", "ok")
        elif a == "test_email":
            try:
                to = g.s.get("agent_email") or g.s.get("smtp_user")
                channels.send_email({**g.s, "office_address": g.s.get("office_address") or "(test)"}, to,
                                    "Test from your real estate hub", "If you're reading this, email sending works.")
                flash(f"Test email sent to {to}.", "ok")
            except Exception as e:  # noqa: BLE001
                flash(f"Email test failed: {e}", "error")
        elif a == "test_sms":
            try:
                from util import normalize_phone
                to = normalize_phone(g.s.get("agent_phone"))
                if not to:
                    raise channels.ConfigError("Add your own mobile number under 'Your phone' first.")
                channels.send_sms(g.s, to, "Test from your real estate hub: texting works.")
                flash(f"Test text sent to {pretty_phone(to)}.", "ok")
            except Exception as e:  # noqa: BLE001
                flash(f"Text test failed: {e}", "error")
        elif a == "dnc":
            text = request.form.get("dnc_text", "")
            f = request.files.get("dnc_file")
            if f and f.filename:
                text += "\n" + f.read().decode("utf-8", "replace")
            n = core.load_dnc(g.db, text)
            audit.log("dnc.loaded", detail=f"{n} numbers")
            flash(f"Added {n} number(s) to your Do Not Call list. Contacts were re-checked.", "ok")
        elif a == "signout_everywhere":
            sv = str(int(g.s.get("session_version") or "1") + 1)
            db.set_settings(g.db, {"session_version": sv})
            if g.owner_session and not getattr(g, "local_bypass", False):
                session["sv"] = sv
            audit.log("sessions.revoked", detail="owner signed out on all other devices")
            flash("Signed out everywhere else. Team members are signed out when you change their password or deactivate them.", "ok")
        elif a == "rotate_secrets":
            n = db.rotate_secrets(g.db)
            audit.log("secrets.rotated", detail=f"{n} stored passwords re-encrypted")
            flash(f"Re-encrypted {n} stored password(s) with the current SECRET_KEY.", "ok")
        elif a == "rescore":
            core.rescore_all(g.db)
            commit()
            flash("All contacts rescored.", "ok")
        return redirect(url_for("settings"))
    dnc_count = g.db.execute("SELECT COUNT(*) FROM dnc_numbers").fetchone()[0]
    capture_links = [(k, label, url_for("capture", kind=k, _external=True)) for k, label in CAPTURE_KINDS.items()]
    secret_errors = [k for k in (g.s.get("_secret_errors") or "").split(",") if k]
    return render_template("settings.html", dnc_count=dnc_count, capture_links=capture_links,
                           license_problems=compliance.license_problems(g.s), secret_errors=secret_errors,
                           hosted_login=security.is_hosted(), owner_pw_set=security.owner_password_configured(g.s),
                           has_previous_key=bool(os.environ.get("SECRET_KEY_PREVIOUS")))


# ---------------------------------------------------------------- public capture forms
CAPTURE_KINDS = {
    "seller": "Sellers: “What's my home worth?”",
    "buyer": "Buyers: “Find homes”",
    "renter": "Renters: “Find a rental”",
    "landlord": "Landlords: “Rent out my property”",
    "investor": "Investors: “Find investment deals”",
}


def _public_gate():
    """Florida: no advertising until your license is active under a broker.
    Public pages show 'coming soon' until then (you can still preview them while logged in)."""
    return (compliance.outreach_allowed(g.s) or security.is_authenticated()
            or (not security.is_hosted() and security.local_bypass_allowed(g.s)))


def _public_form_check(form, bucket, limit_per_hour):
    """Bot and flood protection for public forms. Returns None if fine, 'bot'
    (silently pretend it worked), 'slow_down' or 'stale' (show the form again)."""
    if form.get("website"):  # honeypot field: bots fill it, people don't see it
        return "bot"
    problem = security.form_time_problem(app.secret_key, form.get("form_ts"))
    if problem:
        return problem
    # one cap across every public form, so a bot can't get around it by switching forms
    if (security.rate_limited(g.db, f"public:{request.remote_addr}", PUBLIC_FORMS_PER_HOUR, 60)
            or security.rate_limited(g.db, f"{bucket}:{request.remote_addr}", limit_per_hour, 60)):
        audit.log("security.rate_limited", detail=bucket)
        return "slow_down"
    return None


PUBLIC_FORMS_PER_HOUR = 80  # all public forms together, per connection (an open house tablet signs in many visitors)
PUBLIC_FORM_MESSAGES = {
    "stale": "This page was open for a long time. Please check your details and submit again.",
    "slow_down": "We've received several submissions from this connection. Please wait a little and try again.",
}


@app.context_processor
def _public_form_ctx():
    return {"form_ts": (lambda: security.form_timestamp(app.secret_key))}


def _save_public_lead(f, kind, source, extra=None):
    """Shared by the web forms and open-house sign-in. Returns (lead_id, created)."""
    ctext = core.consent_text(g.s)
    data = {
        "first_name": f.get("first_name", ""), "last_name": f.get("last_name", ""),
        "email": f.get("email", ""), "phone": f.get("phone", ""),
        "notes": f.get("notes", ""), "timeframe_months": f.get("timeframe_months", ""),
        "lead_type": kind, "source": source, "inbound": "1",
        "sms_consent": "1" if f.get("sms_consent") else "0",
        "has_agent": "1" if f.get("has_agent") == "yes" else "0",
    }
    data.update(extra or {})
    lead_id, created = core.upsert_lead(g.db, data)
    if data["sms_consent"] == "1":
        g.db.execute(
            "UPDATE leads SET consent_text=?, sms_consent=1, sms_consent_at=COALESCE(sms_consent_at, ?) WHERE id=?",
            (f"{'Open house sign-in' if source == 'open_house' else 'Web form'} {iso(now_utc())} from {request.remote_addr}: {ctext}",
             iso(now_utc()), lead_id),
        )
    if data["has_agent"] == "1":
        g.db.execute("UPDATE leads SET has_agent=1 WHERE id=?", (lead_id,))
    if created:
        phase7_team.route_new_lead(g.db, g.s, lead_id)
    return lead_id, created


@app.route("/capture/<kind>", methods=["GET", "POST"])
def capture(kind):
    if kind not in CAPTURE_KINDS:
        abort(404)
    if not _public_gate():
        return render_template("coming_soon.html"), 200
    ctext = core.consent_text(g.s)
    if request.method == "POST":
        f = request.form
        problem = _public_form_check(f, f"capture:{kind}", 6)
        if problem == "bot":
            return render_template("capture_thanks.html", kind=kind)
        if problem:
            flash(PUBLIC_FORM_MESSAGES[problem], "error")
            return render_template("capture.html", kind=kind, consent_text=ctext, form=f), 429 if problem == "slow_down" else 200
        if not (f.get("email") or f.get("phone")):
            flash("Please enter an email or phone number so we can reach you.", "error")
            return render_template("capture.html", kind=kind, consent_text=ctext, form=f)
        extra = {}
        if kind in ("seller", "landlord"):
            extra = {"address": f.get("address", ""), "city": f.get("city", ""), "zip": f.get("zip", "")}
        elif kind in ("buyer", "renter", "investor"):
            extra = {"area": f.get("area", ""), "price_max": f.get("price_max", ""),
                     "preapproved": "1" if f.get("preapproved") in ("yes", "cash") else "0"}
            if kind == "investor" and f.get("strategy"):
                extra["notes"] = (f.get("notes", "") + f"\nStrategy: {f.get('strategy')}").strip()
        lead_id, created = _save_public_lead(f, kind, "website", extra)
        lead = core.get_lead(g.db, lead_id)
        core.log(g.db, lead_id, "inbound", f"Submitted the {kind} form on your website")
        if (created or not lead["next_action_at"]) and not lead["has_agent"]:
            core.enroll(g.db, g.s, lead_id)
        core.add_task(g.db, lead_id, f"New website {kind} lead: {lead['first_name']} {lead['last_name']}".strip())
        speed.on_new_inbound_lead(g.db, g.s, lead_id, f"website {kind} form")
        commit()
        try:
            engine.run_sequences(lead_id=lead_id, max_seconds=15)
        except Exception:  # noqa: BLE001  (never show the visitor an error)
            app.logger.exception("instant follow-up failed")
        return render_template("capture_thanks.html", kind=kind)
    return render_template("capture.html", kind=kind, consent_text=ctext, form={})


# ---------------------------------------------------------------- open houses
def _qr_svg(url, scale=8):
    import segno
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=scale, border=2, xmldecl=False, svgns=True, omitsize=True)
    return buf.getvalue().decode()


@app.route("/open-houses", methods=["GET", "POST"])
def open_houses():
    if request.method == "POST":
        address = request.form.get("address", "").strip()
        if not address:
            flash("Add the property address.", "error")
            return redirect(url_for("open_houses"))
        code = secrets.token_urlsafe(6).replace("-", "").replace("_", "")[:8]
        cur = g.db.execute(
            "INSERT INTO open_houses(code, address, city, date, start_time, end_time, listing_agent, notes, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (code, address, request.form.get("city", ""), core._parse_date(request.form.get("date", "")) or None,
             request.form.get("start_time", ""), request.form.get("end_time", ""),
             request.form.get("listing_agent", ""), request.form.get("notes", ""), iso(now_utc())),
        )
        commit()
        return redirect(url_for("open_house_detail", oh_id=cur.lastrowid))
    rows = g.db.execute(
        "SELECT o.*, (SELECT COUNT(*) FROM leads l WHERE l.open_house_id=o.id" + permissions.contact_scope("l")[0]
        + ") AS n FROM open_houses o ORDER BY date DESC, id DESC", permissions.contact_scope("l")[1]
    ).fetchall()
    return render_template("open_houses.html", rows=rows, today=local_today().isoformat())


@app.route("/open-houses/<int:oh_id>", methods=["GET", "POST"])
def open_house_detail(oh_id):
    oh = g.db.execute("SELECT * FROM open_houses WHERE id=?", (oh_id,)).fetchone()
    if not oh:
        abort(404)
    if request.method == "POST" and request.form.get("action") == "delete":
        g.db.execute("UPDATE leads SET open_house_id=NULL WHERE open_house_id=?", (oh_id,))
        g.db.execute("DELETE FROM open_houses WHERE id=?", (oh_id,))
        audit.log("open_house.deleted", entity="open_house", entity_id=oh_id, detail=oh["address"])
        commit()
        flash("Open house deleted (the visitors stay in your contacts).", "ok")
        return redirect(url_for("open_houses"))
    sc, sp = permissions.contact_scope("l")
    visitors = g.db.execute(f"SELECT * FROM leads l WHERE open_house_id=? {sc} ORDER BY created_at", (oh_id, *sp)).fetchall()
    url = url_for("open_house_signin", code=oh["code"], _external=True)
    return render_template("open_house_detail.html", oh=oh, visitors=visitors, url=url, qr=_qr_svg(url, 6),
                           print_mode=request.args.get("print") == "1")


@app.route("/oh/<code>", methods=["GET", "POST"])
def open_house_signin(code):
    oh = g.db.execute("SELECT * FROM open_houses WHERE code=?", (code,)).fetchone()
    if not oh:
        abort(404)
    if not _public_gate():
        return render_template("coming_soon.html"), 200
    ctext = core.consent_text(g.s)
    if request.method == "POST":
        f = request.form
        # One tablet at an open house signs in many visitors, so the limit is generous.
        problem = _public_form_check(f, f"open_house:{oh['id']}", 60)
        if problem == "bot":
            return render_template("open_house_thanks.html", oh=oh)
        if problem:
            flash(PUBLIC_FORM_MESSAGES[problem], "error")
            return render_template("open_house_signin.html", oh=oh, consent_text=ctext, form=f), 429 if problem == "slow_down" else 200
        if not f.get("first_name") or not (f.get("email") or f.get("phone")):
            flash("Please add your name and an email or phone number.", "error")
            return render_template("open_house_signin.html", oh=oh, consent_text=ctext, form=f)
        looking = f.get("looking", "buying")
        kind = {"buying": "buyer", "selling": "seller", "both": "buyer", "renting": "renter",
                "investing": "investor", "neighbor": "sphere"}.get(looking, "buyer")
        extra = {"open_house_id": oh["id"], "area": oh["city"] or ""}
        if looking in ("selling", "both"):
            extra["address"] = f.get("own_address", "")
        if looking == "both":
            extra["roles"] = ["buyer", "seller"]
        lead_id, created = _save_public_lead(f, kind, "open_house", extra)
        g.db.execute("UPDATE leads SET open_house_id=? WHERE id=?", (oh["id"], lead_id))
        lead = core.get_lead(g.db, lead_id)
        core.log(g.db, lead_id, "inbound", f"Signed in at the open house: {oh['address']}" + (" (working with an agent)" if lead["has_agent"] else ""))
        if (created or not lead["next_action_at"]) and not lead["has_agent"]:
            core.enroll(g.db, g.s, lead_id)
        speed.on_new_inbound_lead(g.db, g.s, lead_id, f"open house sign-in at {oh['address']}")
        commit()
        try:
            engine.run_sequences(lead_id=lead_id, max_seconds=15)
        except Exception:  # noqa: BLE001
            app.logger.exception("instant follow-up failed")
        return render_template("open_house_thanks.html", oh=oh)
    return render_template("open_house_signin.html", oh=oh, consent_text=ctext, form={})


@app.route("/oh/<code>/qr.svg")
def open_house_qr(code):
    oh = g.db.execute("SELECT code FROM open_houses WHERE code=?", (code,)).fetchone()
    if not oh:
        abort(404)
    return Response(_qr_svg(url_for("open_house_signin", code=code, _external=True), 12), mimetype="image/svg+xml")


# ---------------------------------------------------------------- scheduled runs
@app.route("/api/cron", methods=["GET", "POST"])
def cron():
    """Called on a schedule by the host (Vercel Cron) to send due follow-ups."""
    secret = os.environ.get("CRON_SECRET", "")
    # Vercel Cron sends "Authorization: Bearer <CRON_SECRET>". (No ?key= in the address: addresses end up in logs.)
    supplied = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not secret or not secrets.compare_digest(supplied.encode(), secret.encode()):
        abort(401)
    r = engine.run_cycle(max_seconds=50)
    return {"ok": True, "replies": r["replies"], "sent": r["totals"]}


# ---------------------------------------------------------------- later phases
phase2_analyzer.init(app)
phase3_pipeline.init(app)
phase4_money.init(app)
phase5_marketing.init(app)
phase6_rentals.init(app)
phase7_team.init(app)
audit.init(app)
crm_views.init(app)
speed_views.init(app)
ui.init(app)


@app.errorhandler(403)
def forbidden(e):
    return render_template("forbidden.html"), 403


@app.errorhandler(400)
def bad_request(e):
    return render_template("error.html", title="That request didn't look right",
                           message="Go back, reload the page and try again."), 400


@app.errorhandler(413)
def too_big(e):
    return render_template("error.html", title="That file is too big",
                           message="Uploads are limited to 4 MB. Split the file into smaller parts."), 413


@app.errorhandler(500)
def server_error(e):
    ref = secrets.token_hex(4)
    app.logger.error("server error ref=%s on %s %s", ref, request.method, request.path)
    return render_template("error.html", title="Something went wrong",
                           message=f"The problem has been logged (reference {ref}). Try again, and if it keeps happening, "
                                   "send that reference to whoever maintains the app."), 500


# ---------------------------------------------------------------- startup
def setup():
    global SETUP_ERROR, CONFIG_WARNINGS
    SETUP_ERROR = None
    app.secret_key = os.environ.get("SECRET_KEY") or "temporary-" + secrets.token_hex(16)
    fatal, CONFIG_WARNINGS = security.config_problems()
    if fatal:
        SETUP_ERROR = fatal[0]
        return
    if db.HOSTED and not db.IS_POSTGRES:
        SETUP_ERROR = "no_database"
        return
    try:
        conn = db.init()
        seed.seed(conn)
        if os.environ.get("SECRET_KEY_PREVIOUS"):
            db.rotate_secrets(conn)
        app.secret_key = os.environ.get("SECRET_KEY") or db.get_settings(conn)["secret_key"]
        conn.close()
    except Exception as e:  # noqa: BLE001
        app.logger.exception("database setup failed")
        SETUP_ERROR = f"db_error: {type(e).__name__}"


setup()

if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5050"))
    if os.environ.get("NO_ENGINE") != "1":
        engine.start_background()
    if os.environ.get("NO_BROWSER") != "1":
        threading.Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    print(f"\n  Real Estate Hub is running at http://127.0.0.1:{port}\n  Leave this window open. Press Ctrl+C to stop.\n")
    app.run(host=host, port=port, debug=False, use_reloader=False)
