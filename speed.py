"""Speed to lead: answer every new lead in minutes, day or night.

* intake(): the one path for leads arriving from lead emails, the webhook,
  phone calls and texts (forms and open houses call on_new_inbound_lead()).
* Alerts to the OWNER (email, and text if Twilio is set up) the moment a lead
  arrives. Alerts go only to you, so the license lock and preview mode don't
  apply to them; everything sent to a LEAD still goes through engine.send_to_lead
  and every compliance check there.
* Speed-to-lead metric: minutes from a lead arriving to the first contact made
  by a person (not automation).
* Missed-call text-back, with consent / texted-first, calling-hours and
  3-per-24-hours checks; otherwise an urgent call task.
"""
import datetime as dt
import logging
import statistics

import channels
import compliance
import core
from util import iso, local_day_start_utc, now_utc, parse_iso, tz_of

log = logging.getLogger(__name__)

HOT_SCORE = 70
ALERT_DEFAULTS = {"alert_start": 7, "alert_end": 21}
# People who aren't the agent: nothing they do counts as "first human contact".
NON_HUMAN_ACTORS = {"Automation", "Website form", "", "not recorded", "Phone system"}


# ---------------------------------------------------------------- intake
def intake(conn, s, data, *, how, note="", consent_text=None, call_note=None, enroll=True):
    """Create or update a contact from an outside channel and start the usual
    follow-up. `how` is a short phrase for the timeline and alert ("Zillow lead
    email", "AI receptionist call"). Returns (lead_id, created)."""
    import phase7_team
    data = dict(data)
    data.setdefault("inbound", "1")
    lead_id, created = core.upsert_lead(conn, data)
    if consent_text and data.get("sms_consent") in ("1", 1, True):
        conn.execute("UPDATE leads SET consent_text=?, sms_consent=1, sms_consent_at=COALESCE(sms_consent_at, ?) WHERE id=?",
                     (consent_text[:2000], iso(now_utc()), lead_id))
    if data.get("has_agent") in ("1", 1, True):
        conn.execute("UPDATE leads SET has_agent=1 WHERE id=?", (lead_id,))
    if created:
        phase7_team.route_new_lead(conn, s, lead_id)
    core.log(conn, lead_id, "inbound", f"{how}" + (f": {note}" if note else ""))
    if call_note:
        core.log(conn, lead_id, "call", call_note)
    lead = core.get_lead(conn, lead_id)
    if enroll and (created or not lead["next_action_at"]) and not lead["has_agent"] and not lead["do_not_contact"]:
        core.enroll(conn, s, lead_id)
    who = f"{lead['first_name']} {lead['last_name']}".strip() or lead["email"] or lead["phone"] or "new lead"
    core.add_task(conn, lead_id, f"New lead ({how}): {who}")
    on_new_inbound_lead(conn, s, lead_id, how)
    return lead_id, created


def on_new_inbound_lead(conn, s, lead_id, how):
    """Every inbound arrival: stamp the arrival time (first time only) and alert the owner."""
    conn.execute("UPDATE leads SET received_at=COALESCE(received_at, ?) WHERE id=?", (iso(now_utc()), lead_id))
    core.rescore(conn, lead_id)
    try:
        queue_alert(conn, s, lead_id, how)
    except Exception:  # noqa: BLE001  (an alert problem must never lose the lead)
        log.exception("lead alert failed")


# ---------------------------------------------------------------- alerts to the owner
def alert_hours(s):
    try:
        start = int(s.get("alert_start") or ALERT_DEFAULTS["alert_start"])
        end = int(s.get("alert_end") or ALERT_DEFAULTS["alert_end"])
    except ValueError:
        start, end = ALERT_DEFAULTS["alert_start"], ALERT_DEFAULTS["alert_end"]
    return max(0, min(start, 23)), max(1, min(end, 24))


def in_alert_hours(s, when=None):
    start, end = alert_hours(s)
    h = (when or now_utc()).astimezone(tz_of(s)).hour
    return start <= h < end


def next_alert_start(s, when=None):
    start, _ = alert_hours(s)
    local = (when or now_utc()).astimezone(tz_of(s))
    nxt = local.replace(hour=start, minute=0, second=0, microsecond=0)
    if nxt <= local:
        nxt += dt.timedelta(days=1)
    return nxt.astimezone(dt.timezone.utc)


def alert_targets(s):
    email = (s.get("alert_email") or s.get("agent_email") or s.get("smtp_user") or "").strip()
    phone = channels.normalize_phone(s.get("alert_phone") or "") if s.get("alert_sms") == "1" else ""
    return email, phone


def queue_alert(conn, s, lead_id, reason, urgent=False):
    """Alert now if inside alert hours, the lead is hot, or it's urgent (missed call);
    otherwise hold it until alert hours start."""
    if s.get("alerts_on", "1") != "1":
        return None
    recent = conn.execute("SELECT 1 FROM lead_alerts WHERE lead_id=? AND reason=? AND created_at>=?",
                          (lead_id, reason, iso(now_utc() - dt.timedelta(minutes=30)))).fetchone()
    if recent:
        return None
    lead = core.get_lead(conn, lead_id)
    now = now_utc()
    immediate = urgent or in_alert_hours(s, now) or (lead and (lead["score"] or 0) >= HOT_SCORE) or s.get("alert_all_hours") == "1"
    due = now if immediate else next_alert_start(s, now)
    cur = conn.execute("INSERT INTO lead_alerts(lead_id, reason, created_at, due_at, status) VALUES(?,?,?,?,'pending')",
                       (lead_id, reason[:200], iso(now), iso(due)))
    aid = cur.lastrowid
    if immediate:
        send_alert(conn, s, aid)
    return aid


def alert_text(s, lead, reason):
    name = f"{lead['first_name'] or ''} {lead['last_name'] or ''}".strip() or "(no name)"
    kind = core.TYPE_LABELS.get(lead["lead_type"], lead["lead_type"])
    src = core.SOURCE_LABELS.get(lead["source"], lead["source"])
    phone = lead["phone"] or ""
    base = (s.get("public_base_url") or "").rstrip("/")
    link = f"{base}/leads/{lead['id']}" if base else ""
    sms = f"New lead: {name} · {kind} · {src} ({reason})." + (f" Call {phone}" if phone else "") + (f" {link}" if link else "")
    lines = [f"New lead: {name}", f"Type: {kind}", f"Source: {src}", f"How: {reason}", f"Score: {lead['score']}"]
    if phone:
        lines.append(f"Call: tel:{phone}  ({phone})")
    if lead["email"]:
        lines.append(f"Email: {lead['email']}")
    if lead["has_agent"]:
        lines.append("Note: says they're working with another agent (no automated sales messages).")
    if link:
        lines.append(f"Open in the app: {link}")
    lines.append("\nThis alert went only to you. The lead's own follow-up still respects your license lock and preview mode.")
    return f"New {kind.lower()} lead: {name} ({src})", "\n".join(lines), sms


def send_alert(conn, s, alert_id):
    """Send one queued alert to the owner. Returns the status written."""
    a = conn.execute("SELECT * FROM lead_alerts WHERE id=?", (alert_id,)).fetchone()
    lead = core.get_lead(conn, a["lead_id"]) if a else None
    if not a or not lead:
        return "gone"
    email, phone = alert_targets(s)
    subject, body, sms = alert_text(s, lead, a["reason"])
    sent, problems = [], []
    if email and channels.email_configured(s):
        try:
            channels.send_email(s, email, subject, body)
            sent.append("email")
        except Exception as e:  # noqa: BLE001
            problems.append(f"email: {e}")
    elif email:
        problems.append("email isn't set up in Settings")
    if phone:
        if channels.sms_configured(s):
            try:
                channels.send_sms(s, phone, sms[:600])
                sent.append("text")
            except Exception as e:  # noqa: BLE001
                problems.append(f"text: {e}")
        else:
            problems.append("Twilio isn't set up")
    status = "sent" if sent else ("not_set_up" if not problems or all("set up" in p for p in problems) else "failed")
    conn.execute("UPDATE lead_alerts SET status=?, sent_at=?, channels=?, detail=? WHERE id=?",
                 (status, iso(now_utc()) if sent else None, ",".join(sent), "; ".join(problems)[:500], alert_id))
    return status


def flush_alerts(conn, s, limit=20):
    """Send held alerts that are now due (runs from the 5-minute checker)."""
    rows = conn.execute("SELECT id FROM lead_alerts WHERE status='pending' AND due_at<=? ORDER BY id LIMIT ?",
                        (iso(now_utc()), limit)).fetchall()
    for r in rows:
        send_alert(conn, s, r["id"])
    return len(rows)


# ---------------------------------------------------------------- speed-to-lead metric
def mark_human_contact(conn, lead_id, actor):
    """Called when a person emails, texts or calls a lead. First one wins."""
    if lead_id and actor not in NON_HUMAN_ACTORS and not str(actor).endswith("(webhook)"):
        conn.execute("UPDATE leads SET first_human_contact_at=? WHERE id=? AND first_human_contact_at IS NULL "
                     "AND received_at IS NOT NULL", (iso(now_utc()), lead_id))


def speed_stats(conn, start, end, scope_sql="", scope_params=()):
    """Median minutes from arrival to first human contact for leads that arrived in [start, end)."""
    rows = conn.execute(f"SELECT received_at, first_human_contact_at FROM leads l WHERE received_at>=? AND received_at<? {scope_sql}",
                        (iso(start), iso(end), *scope_params)).fetchall()
    mins, waiting = [], 0
    for r in rows:
        a, b = parse_iso(r[0]), parse_iso(r[1]) if r[1] else None
        if a and b and b >= a:
            mins.append((b - a).total_seconds() / 60)
        elif a and not b:
            waiting += 1
    return {"median_minutes": round(statistics.median(mins), 1) if mins else None, "answered": len(mins),
            "waiting": waiting, "under_5": sum(1 for m in mins if m <= 5)}


def fmt_minutes(m):
    if m is None:
        return "—"
    if m < 60:
        return f"{m:g} min"
    if m < 60 * 48:
        return f"{m / 60:.1f} h"
    return f"{m / 1440:.1f} days"


# ---------------------------------------------------------------- missed calls
DEFAULT_MISSED_TEXT = ("Sorry I missed your call! It's {agent_first} with {brokerage}. "
                       "How can I help? Text me back here or I'll call you shortly.")


def texted_first(conn, lead_id):
    return conn.execute("SELECT 1 FROM messages WHERE lead_id=? AND channel='sms' AND direction='in'", (lead_id,)).fetchone() is not None


def handle_missed_call(conn, s, caller, *, forwarded_to_agent=False):
    """A call to your Twilio number wasn't answered. Text back if allowed; otherwise
    create an urgent call task. Returns (lead_id, what_happened)."""
    import engine
    phone = channels.normalize_phone(caller)
    if not phone:
        return None, "no caller ID"
    lead_id = conn.execute("SELECT id FROM leads WHERE phone=?", (phone,)).fetchone()
    lead_id = lead_id[0] if lead_id else None
    if not lead_id:
        lead_id, _ = core.upsert_lead(conn, {"phone": phone, "source": "call_in", "lead_type": "buyer", "inbound": "1",
                                             "notes": "Created from a missed call. Type is a guess; update it after you talk."})
        on_new_inbound_lead(conn, s, lead_id, "missed call")
    core.log(conn, lead_id, "call", "Missed call" + (" (sent to your AI receptionist)" if forwarded_to_agent else ""))
    lead = core.get_lead(conn, lead_id)
    if forwarded_to_agent:
        queue_alert(conn, s, lead_id, "missed call, sent to your AI receptionist", urgent=True)
        return lead_id, "forwarded to AI receptionist"
    allowed = lead["sms_consent"] or texted_first(conn, lead_id)
    why_not = None
    if s.get("missed_call_text_on") != "1":
        why_not = "text-back is off"
    elif not allowed:
        why_not = "no text consent and they haven't texted you"
    elif lead["dnc"] and not lead["sms_consent"]:
        why_not = "number is on the Do Not Call list"
    elif not compliance.in_contact_window(s):
        why_not = "outside calling hours"
    result = None
    if not why_not:
        body = (s.get("missed_call_text") or DEFAULT_MISSED_TEXT)
        status, detail = engine.send_to_lead(conn, s, lead, "sms", "", body, enforce_limits=True, automated=True, reply_ok=True)
        result = status
        if status in ("sent", "dry_run"):
            core.log(conn, lead_id, "sequence", "Missed-call text-back " + ("sent" if status == "sent" else "previewed (preview mode/license lock)"))
        else:
            why_not = detail
    if why_not:
        due = now_utc()
        if not compliance.in_contact_window(s):
            nxt = compliance.next_window_open(s)
            due = nxt or due
        core.add_task(conn, lead_id, f"URGENT: call back {lead['first_name'] or phone} (missed call)", due)
        core.log(conn, lead_id, "task", f"Urgent call-back task created (no text-back: {why_not})")
    queue_alert(conn, s, lead_id, "missed call", urgent=True)
    return lead_id, result or f"task ({why_not})"


def local_day_bounds(s):
    start = local_day_start_utc(s)
    return start, start + dt.timedelta(days=1)
