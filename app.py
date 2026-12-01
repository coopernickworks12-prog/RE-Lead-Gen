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
import compliance
import core
import db
import engine
import scoring
import phase2_analyzer
import phase3_pipeline
import phase4_money
import phase5_marketing
import phase6_rentals
import phase7_team
import seed
import web
from util import (MERGE_FIELD_NAMES, iso, local_day_start_utc, now_utc, parse_iso,
                  pretty_phone, render, tz_of)
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.jinja_env.globals["temp"] = scoring.label
app.jinja_env.globals["HOSTED"] = db.HOSTED
app.jinja_env.globals["IS_POSTGRES"] = db.IS_POSTGRES
app.jinja_env.globals["TYPE_LABELS"] = core.TYPE_LABELS
app.jinja_env.globals["roles_of"] = core.roles_of
app.config.update(
    PERMANENT_SESSION_LIFETIME=dt.timedelta(hours=12),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    MAX_CONTENT_LENGTH=4 * 1024 * 1024,
)
if db.HOSTED:
    app.config.update(SESSION_COOKIE_SECURE=True)

PUBLIC_ENDPOINTS = {"login", "capture", "static", "cron", "open_house_signin", "open_house_qr"}
SETUP_ERROR = None
MAX_FAILED_LOGINS = 8  # per 15 minutes, per IP


def password_ok(typed):
    """Check the dashboard password: the one set in Settings (stored as a hash),
    or ADMIN_PASSWORD from the hosting environment."""
    stored = g.s.get("app_password") or ""
    if stored:
        if stored.startswith(("pbkdf2:", "scrypt:")):
            return check_password_hash(stored, typed)
        return secrets.compare_digest(typed.encode(), stored.encode())  # older plain value
    env = os.environ.get("ADMIN_PASSWORD", "")
    return bool(env) and secrets.compare_digest(typed.encode(), env.encode())


def password_required():
    if g.s.get("app_password") or os.environ.get("ADMIN_PASSWORD"):
        return True
    return g.db.execute("SELECT 1 FROM users WHERE active=1").fetchone() is not None


def _same_origin():
    """Block form posts that come from another website (CSRF protection)."""
    origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
    if not origin:
        return True
    from urllib.parse import urlparse
    return urlparse(origin).netloc == request.host


# ---------------------------------------------------------------- request plumbing
@app.before_request
def before():
    if SETUP_ERROR and SETUP_ERROR.startswith("db_error"):
        setup()  # the database may have been asleep; try again
    if SETUP_ERROR:
        if request.endpoint == "static":
            return None
        return render_template("setup_needed.html", error=SETUP_ERROR), 503
    if request.method == "POST" and request.endpoint != "cron" and not _same_origin():
        abort(403)
    g.db = db.connect()
    g.s = db.get_settings(g.db)
    phase7_team.load_user()
    if request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if g.s.get("login_off") == "1" and not g.user:
        return None  # login turned off in Settings: everyone is treated as the owner
    if session.get("ok") or g.user:
        if not phase7_team.allowed(request.endpoint, request.method):
            abort(403)
        return None
    if password_required():
        return redirect(url_for("login", next=request.path))
    if db.HOSTED:  # never leave a hosted dashboard open to the internet
        return render_template("setup_needed.html", error="no_password"), 503


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    return resp


@app.teardown_request
def teardown(exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


@app.context_processor
def inject():
    open_tasks = g.db.execute(
        "SELECT COUNT(*) FROM tasks WHERE done=0 AND due_at<=?", (iso(now_utc()),)
    ).fetchone()[0] if hasattr(g, "db") else 0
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
    if g.s.get("login_off") == "1" and request.method == "GET":
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        ip = request.remote_addr or "?"
        since = iso(now_utc() - dt.timedelta(minutes=15))
        fails = g.db.execute("SELECT COUNT(*) FROM login_attempts WHERE ip=? AND ok=0 AND created_at>=?",
                             (ip, since)).fetchone()[0]
        if fails >= MAX_FAILED_LOGINS:
            flash("Too many wrong passwords. Wait 15 minutes and try again.", "error")
            return render_template("login.html"), 429
        email = request.form.get("email", "").strip().lower()
        uid = None
        if email:
            u = g.db.execute("SELECT * FROM users WHERE email=? AND active=1", (email,)).fetchone()
            good = bool(u) and check_password_hash(u["password_hash"], request.form.get("password", ""))
            uid = u["id"] if good else None
        else:
            good = password_ok(request.form.get("password", ""))
        g.db.execute("INSERT INTO login_attempts(ip, ok, created_at) VALUES(?,?,?)", (ip, 1 if good else 0, iso(now_utc())))
        g.db.execute("DELETE FROM login_attempts WHERE created_at<?", (iso(now_utc() - dt.timedelta(days=7)),))
        commit()
        if good:
            session.clear()
            session.permanent = True
            if uid:
                session["uid"] = uid
            else:
                session["ok"] = True
            nxt = request.args.get("next") or "/"
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/")
        flash("Wrong password.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------- dashboard
@app.route("/")
def dashboard():
    if db.HOSTED:
        # No always-on process in the cloud, so catch up whenever you open the dashboard.
        try:
            engine.run_cycle(max_seconds=20, min_gap_minutes=10)
        except Exception as e:  # noqa: BLE001
            app.logger.exception("catch-up run failed")
            flash(f"Background follow-up run hit an error: {e}", "error")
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

    calls = c.execute("SELECT COUNT(*) FROM activities WHERE kind='call' AND created_at>=?", (week_start_s,)).fetchone()[0]
    talked = c.execute("SELECT COUNT(*) FROM activities WHERE kind='call' AND detail LIKE 'Call: Talked%' AND created_at>=?",
                       (week_start_s,)).fetchone()[0]
    replied = c.execute("SELECT COUNT(DISTINCT lead_id) FROM messages WHERE direction='in' AND created_at>=?",
                        (week_start_s,)).fetchone()[0]
    appts_set = c.execute("SELECT COUNT(*) FROM appointments WHERE created_at>=?", (week_start_s,)).fetchone()[0]
    week_end_date = (today + dt.timedelta(days=6 - today.weekday())).isoformat()
    week_start_date = (today - dt.timedelta(days=today.weekday())).isoformat()
    ohs = c.execute("SELECT COUNT(*) FROM open_houses WHERE date>=? AND date<=?", (week_start_date, week_end_date)).fetchone()[0]
    new_week = c.execute("SELECT COUNT(*) FROM leads WHERE created_at>=?", (week_start_s,)).fetchone()[0]
    analyses_week = c.execute("SELECT COUNT(*) FROM analyses WHERE created_at>=?", (week_start_s,)).fetchone()[0]
    goals = [
        {"label": "Calls made", "done": calls, "goal": goal("goal_calls", 50)},
        {"label": "Conversations", "done": talked + replied, "goal": goal("goal_conversations", 15)},
        {"label": "Appointments set", "done": appts_set, "goal": goal("goal_appointments", 3)},
        {"label": "Open houses", "done": ohs, "goal": goal("goal_open_houses", 1)},
        {"label": "New contacts", "done": new_week, "goal": goal("goal_new_contacts", 25)},
        {"label": "Deal analyses", "done": analyses_week, "goal": goal("goal_analyses", 3)},
    ]
    stats = {
        "total": c.execute("SELECT COUNT(*) FROM leads").fetchone()[0],
        "hot": c.execute("SELECT COUNT(*) FROM leads WHERE score>=70 AND status NOT IN ('dead','closed') AND do_not_contact=0").fetchone()[0],
        "in_sequence": c.execute("SELECT COUNT(*) FROM leads WHERE next_action_at IS NOT NULL").fetchone()[0],
        "emails_today": engine.sent_today(c, g.s, "email"),
        "sms_today": engine.sent_today(c, g.s, "sms"),
    }
    by_type = {r[0]: r[1] for r in c.execute("SELECT lead_type, COUNT(*) FROM leads GROUP BY lead_type").fetchall()}
    last_backup = parse_iso(g.s.get("last_backup_at"))
    backup_due = stats["total"] > 0 and (not last_backup or now - last_backup > dt.timedelta(days=7))
    hour = now.astimezone(tz).hour
    greeting = "Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening"
    return render_template("dashboard.html", stats=stats, tasks=tasks, follow_ups=follow_ups, appts=appts,
                           new_contacts=new_contacts, replies=replies, hot=hot, goals=goals, by_type=by_type,
                           backup_due=backup_due, greeting=greeting, today=today, deadlines=deadlines,
                           pipeline_value=pipeline_value, pipeline_counts=pipeline_counts,
                           in_window=compliance.in_contact_window(g.s))


@app.post("/run")
def run_now():
    r = engine.run_sequences(max_seconds=40)
    bulk = engine.run_broadcasts(max_seconds=15)
    if bulk:
        flash(f"{bulk} queued email(s) from your email blasts went out.", "ok")
    if r.get("busy"):
        flash("A follow-up run is already in progress. Try again in a minute.", "error")
        return redirect(request.referrer or url_for("dashboard"))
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
    return redirect(request.referrer or url_for("dashboard"))


@app.post("/check-replies")
def check_replies_now():
    if not channels.email_configured(g.s) and not channels.sms_configured(g.s):
        flash("Connect your email or Twilio in Settings first, then I can check for replies.", "error")
        return redirect(request.referrer or url_for("dashboard"))
    r = engine.check_replies()
    msg = f"Found {r['replies']} new repl{'y' if r['replies'] == 1 else 'ies'}"
    if r["opt_outs"]:
        msg += f" and {r['opt_outs']} opt-out(s)"
    flash(msg + ".", "ok")
    for e in r["errors"]:
        flash(e, "error")
    return redirect(request.referrer or url_for("dashboard"))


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
    ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()]
    action = request.form.get("action") or ""
    if web.role() == "agent":  # agents can only act on their own contacts
        mine = {r[0] for r in g.db.execute("SELECT id FROM leads WHERE assigned_to=?", (g.user["id"],)).fetchall()}
        ids = [i for i in ids if i in mine]
    if not ids:
        flash("Select at least one contact first.", "error")
        return redirect(request.referrer or url_for("leads"))
    n = 0
    for lid in ids:
        if action == "auto_enroll":
            n += 1 if core.enroll(g.db, g.s, lid) else 0
        elif action.startswith("seq:"):
            n += 1 if core.enroll(g.db, g.s, lid, int(action[4:])) else 0
        elif action == "stop":
            core.stop_sequence(g.db, lid)
            n += 1
        elif action.startswith("status:"):
            core.set_status(g.db, lid, action[7:])
            n += 1
        elif action.startswith("assign:") and web.role() != "agent":
            target = action[7:]
            uid = int(target) if target.isdigit() else None
            g.db.execute("UPDATE leads SET assigned_to=? WHERE id=?", (uid, lid))
            g.db.execute("UPDATE tasks SET assigned_to=? WHERE lead_id=? AND done=0", (uid, lid))
            n += 1
        elif action == "delete" and web.role() == "agent":
            continue
        elif action.startswith("role:"):
            lead = core.get_lead(g.db, lid)
            core.update_lead(g.db, lid, {"roles": core.roles_of(lead) + [action[5:]]})
            n += 1
        elif action == "delete":
            g.db.execute("DELETE FROM leads WHERE id=?", (lid,))
            n += 1
    commit()
    flash(f"Updated {n} contact(s).", "ok")
    return redirect(request.referrer or url_for("leads"))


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
        lead_id, created = core.upsert_lead(g.db, data)
        if created and g.user and g.user["role"] == "agent":
            g.db.execute("UPDATE leads SET assigned_to=? WHERE id=?", (g.user["id"], lead_id))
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
        abort(403)
    timeline = []
    for m in g.db.execute("SELECT * FROM messages WHERE lead_id=?", (lead_id,)).fetchall():
        timeline.append({"type": "msg", "at": m["created_at"], **dict(m)})
    for a in g.db.execute("SELECT * FROM activities WHERE lead_id=?", (lead_id,)).fetchall():
        timeline.append({"type": "act", "at": a["created_at"], **dict(a)})
    timeline.sort(key=lambda x: (x["at"] or "", x["id"]), reverse=True)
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
        "SELECT d.*, p.address FROM deals d LEFT JOIN properties p ON p.id=d.property_id WHERE d.lead_id=? ORDER BY d.created_at DESC",
        (lead_id,)).fetchall()]
    assignee = g.db.execute("SELECT name FROM users WHERE id=?", (lead["assigned_to"],)).fetchone() if lead.get("assigned_to") else None
    return render_template("lead_detail.html", lead=lead, timeline=timeline, tasks=tasks, appts=appts, seqs=seqs,
                           deals=deals, assignee=assignee["name"] if assignee else None,
                           seq=seq, steps=steps, checks=checks, consent_text=core.consent_text(g.s),
                           attempts=len(attempts), max_attempts=compliance.FL_MAX_ATTEMPTS_24H,
                           in_window=compliance.in_contact_window(g.s), window=compliance.window_hours(g.s),
                           open_house=open_house, today=local_today().isoformat())


@app.route("/leads/<int:lead_id>/edit", methods=["GET", "POST"])
def lead_edit(lead_id):
    lead = core.get_lead(g.db, lead_id)
    if not lead:
        abort(404)
    if not web.can_see_lead(lead):
        abort(403)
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
        abort(403)
    a = request.form.get("action")
    if a == "assign" and web.role() != "agent":
        uid = request.form.get("assigned_to", "")
        uid = int(uid) if uid.isdigit() else None
        g.db.execute("UPDATE leads SET assigned_to=? WHERE id=?", (uid, lead_id))
        g.db.execute("UPDATE tasks SET assigned_to=? WHERE lead_id=? AND done=0", (uid, lead_id))
        who = g.db.execute("SELECT name FROM users WHERE id=?", (uid,)).fetchone() if uid else None
        core.log(g.db, lead_id, "assigned", f"Assigned to {who['name'] if who else 'owner'}")
        commit()
        return redirect(url_for("lead_detail", lead_id=lead_id))
    if a == "delete" and web.role() == "agent":
        abort(403)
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
        status, detail = engine.send_to_lead(g.db, g.s, lead, ch, subject, body, enforce_limits=False, automated=False)
        if status in ("sent", "dry_run"):
            flash("Sent." if status == "sent" else "Dry-run mode is on, so this was saved as a preview and not actually sent.", "ok")
        elif status == "deferred":
            flash("Not sent: it's outside your texting hours or you've reached 3 calls/texts to this person in 24 hours.", "error")
        else:
            flash(f"Not sent: {detail}.", "error")
    elif a == "delete":
        g.db.execute("DELETE FROM leads WHERE id=?", (lead_id,))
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
    st = request.form.get("status")
    if st in ("done", "cancelled", "no_show", "scheduled"):
        g.db.execute("UPDATE appointments SET status=? WHERE id=?", (st, appt_id))
        if a["lead_id"]:
            core.log(g.db, a["lead_id"], "appointment", f"Appointment {st.replace('_', ' ')}: {a['title']}")
        commit()
    return redirect(request.referrer or url_for("dashboard"))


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
    for r in g.db.execute(f"SELECT {', '.join(EXPORT_COLS)} FROM leads ORDER BY id").fetchall():
        w.writerow([(r[c] or "").replace(",", ";").strip(";") if c == "roles" else r[c] for c in EXPORT_COLS])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=contacts.csv"})


BACKUP_TABLES = ["leads", "messages", "activities", "tasks", "appointments", "open_houses",
                 "sequences", "sequence_steps", "dnc_numbers", "properties", "analyses", "deals", "deal_items",
                 "incomes", "expenses", "mileage", "content_items", "broadcasts", "broadcast_recipients",
                 "applications", "leases"]


@app.route("/backup.zip")
def backup_zip():
    """Everything in one download: one spreadsheet (CSV) per table. Passwords
    and other secrets are left out on purpose."""
    import zipfile
    mem = io.BytesIO()
    with zipfile.ZipFile(mem, "w", zipfile.ZIP_DEFLATED) as z:
        for t in BACKUP_TABLES:
            cur = g.db.execute(f"SELECT * FROM {t}")
            rows = cur.fetchall()
            buf = io.StringIO()
            w = csv.writer(buf)
            if rows:
                w.writerow(list(rows[0].keys()))
                for r in rows:
                    w.writerow(list(r))
            z.writestr(f"{t}.csv", buf.getvalue())
        safe = {k: v for k, v in g.s.items() if k not in ("smtp_pass", "imap_pass", "twilio_token", "app_password", "secret_key")}
        z.writestr("settings.csv", "key,value\n" + "".join(f'"{k}","{str(v).replace(chr(34), chr(39))}"\n' for k, v in sorted(safe.items())))
        z.writestr("README.txt", "Backup of your real estate hub, made " + iso(now_utc()) +
                   ".\nEach .csv file opens in Excel or Google Sheets. contacts are in leads.csv.\n"
                   "Passwords are not included; you'll re-enter them in Settings if you ever restore.\n")
    db.set_settings(g.db, {"last_backup_at": iso(now_utc())})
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
        token = secrets.token_hex(8)
        text = f.read().decode("utf-8-sig", "replace")
        headers, rows = _read_csv(text)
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
    if not re.fullmatch(r"[0-9a-f]{16}", token):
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
    created = merged = skipped = enrolled = 0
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
        lead_id, was_new = core.upsert_lead(g.db, raw, defaults)
        if consent_all:
            g.db.execute("UPDATE leads SET consent_text=? WHERE id=? AND consent_text=''",
                         (f"Imported from {request.form.get('filename', 'CSV')}: agent confirmed these leads gave written consent to texts", lead_id))
        if was_new:
            created += 1
            if auto_enroll and core.enroll(g.db, g.s, lead_id):
                enrolled += 1
        else:
            merged += 1
    g.db.execute("DELETE FROM uploads WHERE token=?", (token,))
    commit()
    sent_note = ""
    if auto_enroll and enrolled:
        r = engine.run_sequences(max_seconds=20)
        n = r.get("sent", 0) + r.get("dry_run", 0)
        sent_note = f" {n} first message(s) {'previewed' if g.s.get('dry_run') == '1' else 'sent'} right away."
        if r.get("more"):
            sent_note += " The rest go out on the next run."
    flash(f"Imported {created} new lead(s), merged {merged} duplicate(s), skipped {skipped} row(s) with no email, phone or address."
          + (f" {enrolled} started on a follow-up sequence." if auto_enroll else "") + sent_note, "ok")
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
    if t["lead_id"] and not web.can_see_lead(core.get_lead(g.db, t["lead_id"]) or {}):
        abort(403)
    outcome = request.form.get("outcome", "Done")
    g.db.execute("UPDATE tasks SET done=1, done_at=?, outcome=? WHERE id=?", (iso(now_utc()), outcome, task_id))
    core.log(g.db, t["lead_id"], "task", f"Completed: {t['title']} ({outcome})")
    commit()
    return redirect(request.referrer or url_for("tasks"))


@app.post("/tasks/add")
def task_add():
    lead_id = int(request.form["lead_id"])
    title = request.form.get("title", "").strip() or "Follow up"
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
            vals = (int(request.form.get("day_offset") or 0), request.form.get("channel", "email"),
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
            new_pw = request.form.get("app_password", "")
            if new_pw:
                if len(new_pw) < 10:
                    flash("Login password not changed: use at least 10 characters.", "error")
                else:
                    vals["app_password"] = generate_password_hash(new_pw)
                    if not g.user:
                        session["ok"] = True  # keep you signed in after setting it
                        session.permanent = True
            elif request.form.get("clear_app_password") and not db.HOSTED:
                vals["app_password"] = ""
            if request.form.get("full_form") == "1" or "require_login" in request.form:
                want = bool(request.form.get("require_login"))
                vals["login_off"] = "0" if want else "1"
                if want and g.s.get("login_off") == "1" and not g.user:
                    session["ok"] = True  # don't lock yourself out the moment you turn it on
                    session.permanent = True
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
            db.set_settings(g.db, vals)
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
            flash(f"Added {n} number(s) to your Do Not Call list. Contacts were re-checked.", "ok")
        elif a == "rescore":
            for r in g.db.execute("SELECT id FROM leads").fetchall():
                core.rescore(g.db, r["id"])
            commit()
            flash("All contacts rescored.", "ok")
        return redirect(url_for("settings"))
    dnc_count = g.db.execute("SELECT COUNT(*) FROM dnc_numbers").fetchone()[0]
    capture_links = [(k, label, url_for("capture", kind=k, _external=True)) for k, label in CAPTURE_KINDS.items()]
    return render_template("settings.html", dnc_count=dnc_count, capture_links=capture_links,
                           license_problems=compliance.license_problems(g.s))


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
    return compliance.outreach_allowed(g.s) or session.get("ok")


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
        if request.form.get("website"):  # honeypot field: bots fill it, people don't see it
            return render_template("capture_thanks.html", kind=kind)
        f = request.form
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
        "SELECT o.*, (SELECT COUNT(*) FROM leads WHERE open_house_id=o.id) AS n FROM open_houses o ORDER BY date DESC, id DESC"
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
        commit()
        flash("Open house deleted (the visitors stay in your contacts).", "ok")
        return redirect(url_for("open_houses"))
    visitors = g.db.execute("SELECT * FROM leads WHERE open_house_id=? ORDER BY created_at", (oh_id,)).fetchall()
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
        if f.get("website"):
            return render_template("open_house_thanks.html", oh=oh)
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
    supplied = request.headers.get("Authorization", "").removeprefix("Bearer ").strip() or request.args.get("key", "")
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


@app.errorhandler(403)
def forbidden(e):
    return render_template("forbidden.html"), 403


# ---------------------------------------------------------------- startup
def setup():
    global SETUP_ERROR
    SETUP_ERROR = None
    app.secret_key = os.environ.get("SECRET_KEY") or "temporary-" + secrets.token_hex(16)
    if db.HOSTED and not db.IS_POSTGRES:
        SETUP_ERROR = "no_database"
        return
    try:
        conn = db.init()
        seed.seed(conn)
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
