"""The automation engine: runs follow-up sequences and picks up replies.

It runs every few minutes in the background while the app is open, and on
demand from the dashboard buttons.
"""
import datetime as dt
import logging
import threading
import time

import channels
import compliance
import core
import db
from util import UTC, iso, local_day_start_utc, now_utc, parse_iso, render, tz_of

log = logging.getLogger("engine")
_local_lock = threading.Lock()
SEQ_LOCK, REPLY_LOCK = 4242, 4243


class _Busy(Exception):
    pass


def _acquire(conn, key, wait_seconds=0):
    """Make sure only one run happens at a time, on this machine and across
    cloud instances. Returns False if another run is in progress."""
    deadline = time.time() + wait_seconds
    while True:
        if _local_lock.acquire(blocking=False):
            try:
                if conn.try_lock(key):
                    return True
            except Exception:
                _local_lock.release()
                raise
            _local_lock.release()
        if time.time() >= deadline:
            return False
        time.sleep(0.5)


def _release(conn, key):
    try:
        conn.unlock(key)
    finally:
        _local_lock.release()
INTERVAL_SECONDS = 300


# ---------------------------------------------------------------- compliance helpers
def sms_window_next(s, when):
    """None if `when` is inside the allowed contact window, else the next allowed time."""
    return compliance.next_window_open(s, when)


def sent_today(conn, s, channel):
    since = iso(local_day_start_utc(s))
    return conn.execute(
        "SELECT COUNT(*) FROM messages WHERE direction='out' AND channel=? "
        "AND status IN ('sent','dry_run') AND created_at>=?",
        (channel, since),
    ).fetchone()[0]


def daily_limit(s, channel):
    key, default = ("max_emails_per_day", 75) if channel == "email" else ("max_sms_per_day", 40)
    try:
        return int(s.get(key))
    except (TypeError, ValueError):
        return default


def can_email(lead):
    if lead.get("do_not_contact"):
        return "marked do not contact"
    if not lead.get("email"):
        return "no email address"
    if lead.get("opted_out_email"):
        return "unsubscribed from email"
    return None


def can_text(lead):
    if lead.get("do_not_contact"):
        return "marked do not contact"
    if not lead.get("phone"):
        return "no valid mobile number"
    if lead.get("opted_out_sms"):
        return "replied STOP to texts"
    if not lead.get("sms_consent"):
        return "no written consent to receive texts"
    return None


def can_call(lead):
    if lead.get("do_not_contact"):
        return "marked do not contact"
    if not lead.get("phone"):
        return "no phone number"
    if lead.get("opted_out_sms"):
        return "opted out by text (STOP)"
    if lead.get("dnc") and not lead.get("inbound"):
        return "number is on the Do Not Call list"
    return None


def record_message(conn, lead_id, direction, channel, subject, body, status, error="", external_id=None, actor=None):
    if actor is None:
        actor = "" if direction == "in" else core.actor_label()
    if direction == "out" and status == "sent":
        import speed
        speed.mark_human_contact(conn, lead_id, actor)
    conn.execute(
        "INSERT INTO messages(lead_id, direction, channel, subject, body, status, error, external_id, created_at, actor) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (lead_id, direction, channel, subject, body, status, error, external_id, iso(now_utc()), actor),
    )


def _mark_contacted(conn, lead):
    conn.execute("UPDATE leads SET last_contacted_at=? WHERE id=?", (iso(now_utc()), lead["id"]))
    if lead["status"] == "new":
        conn.execute("UPDATE leads SET status='contacting' WHERE id=?", (lead["id"],))
        lead["status"] = "contacting"


def _with_open_house(conn, lead):
    if lead.get("open_house_id") and not lead.get("open_house_address"):
        oh = conn.execute("SELECT address FROM open_houses WHERE id=?", (lead["open_house_id"],)).fetchone()
        if oh:
            lead = dict(lead)
            lead["open_house_address"] = oh["address"]
    return lead


def _ensure_brokerage_in_text(s, body):
    """Florida: every advertisement must include the brokerage's licensed name."""
    b = (s.get("brokerage") or "").strip()
    if b and b.lower() not in body.lower():
        body = f"{body} -{s.get('agent_name') or ''}, {b}".replace(" -,", " -")
    return body


# ---------------------------------------------------------------- sending
def send_to_lead(conn, s, lead, channel, subject, body, enforce_limits=True, automated=True, reply_ok=False):
    """Send one message (or simulate it in dry-run mode), with every compliance
    check applied. Returns (status, detail) where status is one of
    sent | dry_run | skipped | deferred | limit | failed | blocked | task.
    reply_ok: a text answering someone who texted you first counts as having
    permission even without written consent (used for missed-call text-back)."""
    dry = s.get("dry_run") == "1"
    actor = "Automation" if automated else core.actor_label()
    lead = _with_open_house(conn, lead)
    if automated and lead.get("has_agent"):
        return "skipped", "they're working with another agent"
    if not dry and channel in ("email", "sms") and not compliance.outreach_allowed(s):
        return "blocked", "outreach is locked until your license is active (Settings → License)"

    if channel == "email":
        why = can_email(lead)
        if why:
            return "skipped", why
        if enforce_limits and sent_today(conn, s, "email") >= daily_limit(s, "email"):
            return "limit", "daily email limit reached"
        subject = render(subject, lead, s)
        body = render(body, lead, s)
        if dry:
            record_message(conn, lead["id"], "out", "email", subject, body + "\n" + channels.email_footer(s), "dry_run", actor=actor)
            _mark_contacted(conn, lead)
            return "dry_run", "previewed (dry-run mode)"
        try:
            mid = channels.send_email(s, lead["email"], subject, body)
        except Exception as e:  # noqa: BLE001
            record_message(conn, lead["id"], "out", "email", subject, body, "failed", str(e), actor=actor)
            return "failed", str(e)
        record_message(conn, lead["id"], "out", "email", subject, body, "sent", external_id=mid, actor=actor)
        _mark_contacted(conn, lead)
        return "sent", "email sent"

    if channel == "sms":
        why = can_text(lead)
        if why == "no written consent to receive texts" and reply_ok and conn.execute(
                "SELECT 1 FROM messages WHERE lead_id=? AND channel='sms' AND direction='in'", (lead["id"],)).fetchone():
            if lead.get("dnc"):
                return "skipped", "number is on the Do Not Call list"
            why = None
        if why:
            return "skipped", why
        nxt = sms_window_next(s, now_utc())
        if nxt:
            return "deferred", iso(nxt)
        ok, nxt = compliance.attempts_ok(conn, lead["id"])
        if not ok:
            return "deferred", iso(nxt)
        if enforce_limits and sent_today(conn, s, "sms") >= daily_limit(s, "sms"):
            return "limit", "daily text limit reached"
        body = _ensure_brokerage_in_text(s, render(body, lead, s).strip())
        first_text = conn.execute(
            "SELECT 1 FROM messages WHERE lead_id=? AND channel='sms' AND direction='out' AND status IN ('sent','dry_run')",
            (lead["id"],),
        ).fetchone() is None
        if first_text and "stop" not in body.lower():
            body += " Reply STOP to opt out."
        if dry:
            record_message(conn, lead["id"], "out", "sms", "", body, "dry_run", actor=actor)
            _mark_contacted(conn, lead)
            return "dry_run", "previewed (dry-run mode)"
        try:
            sid = channels.send_sms(s, lead["phone"], body)
        except Exception as e:  # noqa: BLE001
            record_message(conn, lead["id"], "out", "sms", "", body, "failed", str(e), actor=actor)
            return "failed", str(e)
        record_message(conn, lead["id"], "out", "sms", "", body, "sent", external_id=sid, actor=actor)
        _mark_contacted(conn, lead)
        return "sent", "text sent"

    if channel == "call":
        why = can_call(lead)
        if why:
            return "skipped", why
        title = render(subject or "Call {full_name}", lead, s)
        core.add_task(conn, lead["id"], title)
        if body:
            core.log(conn, lead["id"], "task", f"Call task created: {title}\nTalking points: {render(body, lead, s)}")
        else:
            core.log(conn, lead["id"], "task", f"Call task created: {title}")
        return "task", "call task created"

    return "skipped", f"unknown channel {channel}"


# ---------------------------------------------------------------- sequences
def run_sequences(conn=None, lead_id=None, max_seconds=None):
    """Send every follow-up step that is due. Stops early after max_seconds
    (the rest go out on the next run)."""
    own = conn is None
    conn = conn or db.connect()
    totals = {"sent": 0, "dry_run": 0, "task": 0, "skipped": 0, "deferred": 0, "failed": 0, "limit": 0, "busy": 0, "more": 0}
    started = time.time()
    if not _acquire(conn, SEQ_LOCK, wait_seconds=10 if lead_id else 0):
        totals["busy"] = 1
        if own:
            conn.close()
        return totals
    if True:
        try:
            s = db.get_settings(conn)
            stop = tuple(core.STOP_STATUSES)
            sql = (
                "SELECT * FROM leads WHERE sequence_id IS NOT NULL AND next_action_at IS NOT NULL "
                f"AND next_action_at<=? AND status NOT IN ({','.join('?' * len(stop))})"
            )
            params = [iso(now_utc()), *stop]
            if lead_id:
                sql += " AND id=?"
                params.append(lead_id)
            sql += " ORDER BY score DESC, next_action_at"
            leads = [dict(r) for r in conn.execute(sql, params).fetchall()]
            limited = set()
            for lead in leads:
                if max_seconds and time.time() - started > max_seconds:
                    totals["more"] = 1
                    break
                steps = core.get_steps(conn, lead["sequence_id"])
                for _ in range(15):  # handle several same-day steps in one pass
                    idx = lead["sequence_step"] or 0
                    if idx >= len(steps):
                        conn.execute("UPDATE leads SET next_action_at=NULL WHERE id=?", (lead["id"],))
                        core.log(conn, lead["id"], "sequence", "Sequence finished")
                        break
                    step = steps[idx]
                    if step["channel"] in limited:
                        break
                    status, detail = send_to_lead(conn, s, lead, step["channel"], step["subject"], step["body"])
                    totals[status] = totals.get(status, 0) + 1
                    if status == "limit":
                        limited.add(step["channel"])
                        break
                    if status == "blocked":
                        limited.update({"email", "sms"})
                        break
                    if status == "deferred":
                        conn.execute("UPDATE leads SET next_action_at=? WHERE id=?", (detail, lead["id"]))
                        break
                    if status == "skipped":
                        core.log(conn, lead["id"], "skipped", f"Step {idx + 1} ({step['channel']}) skipped: {detail}")
                    if status == "failed":
                        core.log(conn, lead["id"], "error", f"Step {idx + 1} ({step['channel']}) failed: {detail}")
                    # advance
                    new_idx = idx + 1
                    lead["sequence_step"] = new_idx
                    if new_idx >= len(steps):
                        conn.execute(
                            "UPDATE leads SET sequence_step=?, next_action_at=NULL WHERE id=?", (new_idx, lead["id"])
                        )
                        core.log(conn, lead["id"], "sequence", "Sequence finished")
                        break
                    nxt = core.next_time_after(conn, s, lead, steps, new_idx)
                    conn.execute(
                        "UPDATE leads SET sequence_step=?, next_action_at=? WHERE id=?",
                        (new_idx, iso(nxt), lead["id"]),
                    )
                    if nxt > now_utc():
                        break
                core.rescore(conn, lead["id"])
                conn.commit()
            if not lead_id:
                db.set_settings(conn, {"last_engine_run": iso(now_utc())})
            conn.commit()
        finally:
            try:
                _release(conn, SEQ_LOCK)
            finally:
                if own:
                    conn.close()
        return totals


# ---------------------------------------------------------------- replies
def _handle_reply(conn, lead, channel, subject, body, external_id):
    record_message(conn, lead["id"], "in", channel, subject, body, "received", external_id=external_id)
    now = iso(now_utc())
    if channel == "sms" and (channels.is_sms_stop(body) or channels.is_email_optout(body)):
        # Honor it everywhere a phone is involved: no more texts and no more call tasks.
        conn.execute("UPDATE leads SET opted_out_sms=1, dnc=1, updated_at=? WHERE id=?", (now, lead["id"]))
        if lead.get("phone"):
            conn.execute("INSERT INTO dnc_numbers(phone) VALUES(?) ON CONFLICT DO NOTHING", (lead["phone"],))
        conn.execute("UPDATE tasks SET done=1, done_at=?, outcome='Cancelled: opted out' WHERE lead_id=? AND done=0 AND title LIKE 'Call%'",
                     (now, lead["id"]))
        core.log(conn, lead["id"], "opt_out", "Opted out by text. No more texts, and their number was added to your Do Not Call list.")
        return "opt_out"
    if channel == "sms" and channels.is_sms_start(body):
        conn.execute("UPDATE leads SET opted_out_sms=0, updated_at=? WHERE id=?", (now, lead["id"]))
        core.log(conn, lead["id"], "opt_in", "Replied START. Texts re-enabled.")
        return "opt_in"
    if channel == "email" and channels.is_email_optout(body, subject):
        conn.execute("UPDATE leads SET opted_out_email=1, updated_at=? WHERE id=?", (now, lead["id"]))
        core.log(conn, lead["id"], "opt_out", "Asked to unsubscribe. No more emails will be sent.")
        return "opt_out"
    conn.execute("UPDATE leads SET last_reply_at=?, updated_at=? WHERE id=?", (now, now, lead["id"]))
    if lead["status"] in ("new", "contacting"):
        core.set_status(conn, lead["id"], "replied", f"{channel} reply")
    else:
        conn.execute("UPDATE leads SET next_action_at=NULL WHERE id=?", (lead["id"],))
    who = f"{lead['first_name']} {lead['last_name']}".strip() or lead["email"] or lead["phone"]
    core.add_task(conn, lead["id"], f"Reply to {who} ({'text' if channel == 'sms' else 'email'})")
    core.rescore(conn, lead["id"])
    return "reply"


def check_replies(conn=None):
    own = conn is None
    conn = conn or db.connect()
    result = {"replies": 0, "opt_outs": 0, "errors": []}
    if not _acquire(conn, REPLY_LOCK, wait_seconds=5):
        if own:
            conn.close()
        return result
    if True:
        try:
            s = db.get_settings(conn)
            last = parse_iso(s.get("last_reply_check")) or (now_utc() - dt.timedelta(days=3))
            since = last - dt.timedelta(days=1)
            started = now_utc()

            if channels.email_configured(s):
                emails = {r["email"]: dict(r) for r in conn.execute(
                    "SELECT * FROM leads WHERE email<>''").fetchall()}
                try:
                    for m in channels.fetch_email_replies(s, set(emails), since.date()):
                        if conn.execute("SELECT 1 FROM messages WHERE external_id=?", (m["message_id"],)).fetchone():
                            continue
                        lead = emails[m["from"]]
                        # Only count it if we actually emailed them first.
                        if not conn.execute(
                            "SELECT 1 FROM messages WHERE lead_id=? AND channel='email' AND direction='out' AND status='sent'",
                            (lead["id"],),
                        ).fetchone():
                            continue
                        kind = _handle_reply(conn, lead, "email", m["subject"], m["body"], m["message_id"])
                        result["opt_outs" if kind == "opt_out" else "replies"] += 1
                except Exception as e:  # noqa: BLE001
                    result["errors"].append(f"Email inbox: {e}")

            if channels.sms_configured(s):
                phones = {r["phone"]: dict(r) for r in conn.execute("SELECT * FROM leads WHERE phone<>''").fetchall()}
                try:
                    for m in channels.fetch_sms_replies(s, since):
                        if not m["sid"] or m["from"] not in phones:
                            continue
                        if conn.execute("SELECT 1 FROM messages WHERE external_id=?", (m["sid"],)).fetchone():
                            continue
                        kind = _handle_reply(conn, phones[m["from"]], "sms", "", m["body"], m["sid"])
                        result["opt_outs" if kind == "opt_out" else "replies"] += 1
                except Exception as e:  # noqa: BLE001
                    result["errors"].append(f"Texts: {e}")

            if not result["errors"]:
                db.set_settings(conn, {"last_reply_check": iso(started)})
            conn.commit()
        finally:
            try:
                _release(conn, REPLY_LOCK)
            finally:
                if own:
                    conn.close()
        return result


# ---------------------------------------------------------------- relationship nurture
def _open_task(conn, lead_id, prefix):
    return conn.execute(
        "SELECT 1 FROM tasks WHERE lead_id=? AND done=0 AND title LIKE ?", (lead_id, prefix + "%")
    ).fetchone() is not None


def run_nurture(conn=None, force=False):
    """Once a day: check-in reminders for your sphere, past clients and referral
    partners; birthday and home-anniversary reminders (and an optional
    anniversary email). Returns counts."""
    own = conn is None
    conn = conn or db.connect()
    out = {"checkins": 0, "birthdays": 0, "anniversaries": 0, "emails": 0, "ran": False}
    try:
        s = db.get_settings(conn)
        tz = tz_of(s)
        today = now_utc().astimezone(tz).date()
        if not force and s.get("last_nurture_date") == today.isoformat():
            return out
        if not _acquire(conn, 4245, wait_seconds=0):
            return out
        try:
            out["ran"] = True
            try:
                days = max(14, int(s.get("checkin_days") or 90))
            except ValueError:
                days = 90
            cutoff = iso(now_utc() - dt.timedelta(days=days))
            mmdd = today.strftime("%m-%d")
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM leads WHERE do_not_contact=0 AND status<>'dead'").fetchall()]
            for lead in rows:
                roles = set(core.roles_of(lead)) | {lead["lead_type"]}
                name = (f"{lead['first_name']} {lead['last_name']}").strip() or lead["email"] or "contact"
                # Check-ins for relationship contacts
                if roles & core.NURTURE_TYPES:
                    last = max(filter(None, [lead.get("last_contacted_at"), lead.get("last_reply_at"),
                                             lead.get("last_checkin_task_at"), lead.get("created_at")]), default="")
                    if last < cutoff and not _open_task(conn, lead["id"], "Check in with"):
                        what = "past client" if "past_client" in roles else "referral partner" if "referral_partner" in roles else "sphere"
                        core.add_task(conn, lead["id"], f"Check in with {name} ({what}, {days}+ days since last touch)")
                        conn.execute("UPDATE leads SET last_checkin_task_at=? WHERE id=?", (iso(now_utc()), lead["id"]))
                        out["checkins"] += 1
                # Birthdays
                if lead.get("birthday") == mmdd and not _open_task(conn, lead["id"], "Birthday:"):
                    core.add_task(conn, lead["id"], f"Birthday: wish {name} a happy birthday (call or card)")
                    out["birthdays"] += 1
                # Home anniversaries
                ann = lead.get("home_anniversary") or ""
                if ann[5:] == mmdd and ann[:4] < str(today.year) and not _open_task(conn, lead["id"], "Home anniversary:"):
                    years = today.year - int(ann[:4])
                    core.add_task(conn, lead["id"], f"Home anniversary: {name}, {years} year{'s' if years != 1 else ''} in their home")
                    out["anniversaries"] += 1
                    if s.get("anniversary_email") == "1":
                        status, _ = send_to_lead(conn, s, lead, "email", s.get("anniversary_subject"),
                                                 s.get("anniversary_body"), enforce_limits=False, automated=False)
                        if status in ("sent", "dry_run"):
                            out["emails"] += 1
            out["deal_tasks"] = _deal_and_lease_reminders(conn, today)
            try:  # scores depend on how recent replies/contact were, so refresh them daily
                out["rescored"] = core.rescore_all(conn)
            except Exception:  # noqa: BLE001
                log.exception("daily rescore failed")
            db.set_settings(conn, {"last_nurture_date": today.isoformat()})
            conn.commit()
        finally:
            _release(conn, 4245)
    finally:
        if own:
            conn.close()
    return out


def _deal_and_lease_reminders(conn, today):
    """Tasks 2 days before each transaction checklist step, and 60 days before a lease ends."""
    n = 0
    soon = (today + dt.timedelta(days=2)).isoformat()
    rows = conn.execute(
        "SELECT i.id, i.title, i.due_date, d.id AS did, d.lead_id, d.assigned_to, d.title AS dtitle, p.address "
        "FROM deal_items i JOIN deals d ON d.id=i.deal_id LEFT JOIN properties p ON p.id=d.property_id "
        "WHERE i.done=0 AND d.status='open' AND i.due_date IS NOT NULL AND i.due_date<=? AND d.lead_id IS NOT NULL",
        (soon,),
    ).fetchall()
    for r in rows:
        title = f"Deal: {r['title']} ({r['address'] or r['dtitle'] or 'deal'}, due {r['due_date'][5:].replace('-', '/')})"
        if conn.execute("SELECT 1 FROM tasks WHERE deal_id=? AND title=?", (r["did"], title)).fetchone():
            continue
        conn.execute("INSERT INTO tasks(lead_id, deal_id, assigned_to, title, due_at, created_at) VALUES(?,?,?,?,?,?)",
                     (r["lead_id"], r["did"], r["assigned_to"], title, iso(now_utc()), iso(now_utc())))
        n += 1
    horizon = (today + dt.timedelta(days=60)).isoformat()
    leases = conn.execute(
        "SELECT s.*, p.address FROM leases s LEFT JOIN properties p ON p.id=s.property_id "
        "WHERE s.status='active' AND s.end_date IS NOT NULL AND s.end_date<=? AND s.end_date>=?",
        (horizon, today.isoformat()),
    ).fetchall()
    for ls in leases:
        who = ls["tenant_lead_id"] or ls["landlord_lead_id"]
        if not who:
            continue
        title = f"Lease ends {ls['end_date']}: renewal or move-out plan ({ls['address'] or 'rental'})"
        if conn.execute("SELECT 1 FROM tasks WHERE lead_id=? AND title=?", (who, title)).fetchone():
            continue
        core.add_task(conn, who, title)
        n += 1
    return n


def run_broadcasts(conn=None, max_seconds=30):
    """Send queued bulk emails (market updates, announcements) a few at a time,
    within your daily email limit. Each one goes through every compliance check."""
    own = conn is None
    conn = conn or db.connect()
    sent = 0
    started = time.time()
    try:
        if not _acquire(conn, 4246, wait_seconds=0):
            return 0
        try:
            s = db.get_settings(conn)
            pending = conn.execute(
                "SELECT r.id, r.lead_id, b.subject, b.body FROM broadcast_recipients r JOIN broadcasts b ON b.id=r.broadcast_id "
                "WHERE r.status='pending' ORDER BY r.id LIMIT 500"
            ).fetchall()
            for r in pending:
                if time.time() - started > max_seconds:
                    break
                lead = core.get_lead(conn, r["lead_id"])
                if not lead:
                    conn.execute("UPDATE broadcast_recipients SET status='skipped', detail='contact deleted' WHERE id=?", (r["id"],))
                    continue
                status, detail = send_to_lead(conn, s, lead, "email", r["subject"], r["body"], automated=False)
                if status in ("limit", "blocked"):
                    break  # try again on the next run
                final = status if status in ("sent", "dry_run", "failed") else "skipped"
                conn.execute("UPDATE broadcast_recipients SET status=?, detail=?, sent_at=? WHERE id=?",
                             (final, detail if final != "sent" else "", iso(now_utc()), r["id"]))
                if final in ("sent", "dry_run"):
                    sent += 1
                conn.commit()
            conn.execute(
                "UPDATE broadcasts SET status='done' WHERE status='sending' AND id NOT IN "
                "(SELECT broadcast_id FROM broadcast_recipients WHERE status='pending')"
            )
            conn.commit()
        finally:
            _release(conn, 4246)
    finally:
        if own:
            conn.close()
    return sent


# ---------------------------------------------------------------- background loop
def _loop():
    while True:
        try:
            check_replies()
        except Exception:  # noqa: BLE001
            log.exception("reply check failed")
        try:
            run_nurture()
            run_sequences()
            run_broadcasts()
        except Exception:  # noqa: BLE001
            log.exception("sequence run failed")
        time.sleep(INTERVAL_SECONDS)


def start_background():
    t = threading.Thread(target=_loop, name="outreach-engine", daemon=True)
    t.start()
    return t


def run_cycle(max_seconds=40, min_gap_minutes=0):
    """Check replies, then send what's due. With min_gap_minutes, skip if a
    run already happened recently (used when the dashboard opens)."""
    if min_gap_minutes:
        conn = db.connect()
        try:
            last = parse_iso(db.get_settings(conn).get("last_engine_run"))
        finally:
            conn.close()
        if last and now_utc() - last < dt.timedelta(minutes=min_gap_minutes):
            return None
    replies = check_replies()
    nurture = run_nurture()
    totals = run_sequences(max_seconds=max_seconds)
    bulk = run_broadcasts(max_seconds=max(5, max_seconds // 2))
    return {"replies": replies, "totals": totals, "nurture": nurture, "broadcast_sent": bulk}
