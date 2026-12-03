"""Speed-to-lead endpoints and settings.

Machine-facing (no login; each checks its own credential):
  POST /api/leads            lead webhook, API key (see docs/LEAD_WEBHOOK.md)
  GET|POST /api/check        the 5-minute checker (cron-job.org), checker key
  POST /api/twilio/sms       incoming texts, Twilio signature
  POST /api/twilio/voice     incoming calls, Twilio signature
  POST /api/twilio/voice/after   what happens after the forwarded call rings out

Owner page: /settings/speed
"""
import base64
import datetime as dt
import hashlib
import hmac
import json
import secrets
from xml.sax.saxutils import escape as xml_escape

from flask import Response, abort, flash, g, jsonify, redirect, render_template, request, url_for

import audit
import channels
import compliance
import core
import db
import lead_email
import security
import speed
from util import iso, normalize_phone, now_utc, parse_iso
from web import commit

API_KEY_PREFIX = {"leads": "reh_lead_", "checker": "reh_chk_"}
LEAD_FIELDS_STR = {"first_name": 60, "last_name": 60, "name": 120, "email": 200, "phone": 40, "address": 200, "city": 80,
                   "state": 20, "zip": 12, "area": 200, "notes": 4000, "message": 4000, "consent_text": 2000}
WEBHOOK_PER_KEY_PER_HOUR = 300


# ---------------------------------------------------------------- API keys
def _hash_key(k):
    return hashlib.sha256(k.encode()).hexdigest()


def new_api_key(conn, name, purpose):
    raw = API_KEY_PREFIX[purpose] + secrets.token_urlsafe(32)
    conn.execute("INSERT INTO api_keys(name, prefix, key_hash, purpose, created_at) VALUES(?,?,?,?,?)",
                 (name[:80] or purpose, raw[:14], _hash_key(raw), purpose, iso(now_utc())))
    return raw


def check_api_key(conn, raw, purpose):
    if not raw or not raw.startswith(API_KEY_PREFIX[purpose]):
        return None
    r = conn.execute("SELECT * FROM api_keys WHERE key_hash=? AND purpose=? AND revoked_at IS NULL",
                     (_hash_key(raw), purpose)).fetchone()
    if r:
        conn.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (iso(now_utc()), r["id"]))
    return dict(r) if r else None


def _bearer():
    h = request.headers.get("Authorization", "")
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    return request.headers.get("X-API-Key", "").strip()


FAILS_PER_HOUR = 20


def _too_many_failures(conn):
    """Record a failed key/signature attempt from this address."""
    return security.rate_limited(conn, f"apifail:{request.remote_addr}", FAILS_PER_HOUR, 60)


def _locked_out(conn):
    """Too many bad keys from this address in the last hour: refuse without checking."""
    since = iso(now_utc() - dt.timedelta(minutes=60))
    n = conn.execute("SELECT COUNT(*) FROM rate_events WHERE bucket=? AND created_at>=?",
                     (f"apifail:{request.remote_addr}", since)).fetchone()[0]
    return n >= FAILS_PER_HOUR


# ---------------------------------------------------------------- Twilio signature
def twilio_signature_ok(s):
    """Twilio signs each request with your auth token: HMAC-SHA1 of the full URL plus
    the sorted form fields. Requests without a valid signature are refused."""
    token = s.get("twilio_token") or ""
    sig = request.headers.get("X-Twilio-Signature", "")
    if not token or not sig:
        return False
    base = (s.get("public_base_url") or "").rstrip("/")
    urls = {request.url, request.url.replace("http://", "https://", 1)}
    if base:
        urls.add(base + request.full_path.rstrip("?"))
    for url in urls:
        data = url + "".join(k + v for k, v in sorted(request.form.items(multi=False)))
        digest = base64.b64encode(hmac.new(token.encode(), data.encode(), hashlib.sha1).digest()).decode()
        if hmac.compare_digest(digest, sig):
            return True
    return False


def twiml(inner=""):
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><Response>{inner}</Response>', mimetype="text/xml")


# ---------------------------------------------------------------- webhook payload
class PayloadError(ValueError):
    pass


def _bool(v):
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "y", "on")


def lead_from_payload(p):
    """Validate a webhook JSON body. Returns (data for upsert_lead, consent_text, call_note, how)."""
    if not isinstance(p, dict):
        raise PayloadError("body must be a JSON object")
    d = {}
    for k, maxlen in LEAD_FIELDS_STR.items():
        v = p.get(k)
        if v is None:
            continue
        if not isinstance(v, (str, int, float)):
            raise PayloadError(f"{k} must be text")
        d[k] = str(v).strip()[:maxlen]
    if d.get("name") and not d.get("first_name"):
        parts = d["name"].split(None, 1)
        d["first_name"], d["last_name"] = parts[0], (parts[1] if len(parts) > 1 else "")
    d.pop("name", None)
    msg = d.pop("message", "")
    call = p.get("call") if isinstance(p.get("call"), dict) else None
    lead_type = str(p.get("lead_type") or (call or {}).get("intent") or "buyer").strip().lower()
    lead_type = {"buy": "buyer", "buying": "buyer", "sell": "seller", "selling": "seller", "rent": "renter", "renting": "renter",
                 "invest": "investor", "investing": "investor", "lease": "renter"}.get(lead_type, lead_type)
    if lead_type not in core.TYPE_LABELS:
        raise PayloadError(f"lead_type must be one of: {', '.join(core.TYPE_LABELS)}")
    d["lead_type"] = lead_type
    source = str(p.get("source") or ("voice_agent" if call else "api")).strip().lower()
    d["source"] = source if source in core.SOURCE_LABELS else "api"
    if not (d.get("email") or d.get("phone") or (call or {}).get("caller_phone")):
        raise PayloadError("include an email or phone number")
    if call and not d.get("phone") and call.get("caller_phone"):
        d["phone"] = str(call["caller_phone"])[:40]
    for k in ("price_min", "price_max", "timeframe_months"):
        if p.get(k) not in (None, ""):
            try:
                d[k] = str(int(float(str(p[k]).replace(",", "").replace("$", ""))))
            except ValueError:
                raise PayloadError(f"{k} must be a number")
    if call and call.get("price_range") and not d.get("price_max"):
        nums = [n for n in "".join(c if c.isdigit() or c in " ,-" else " " for c in str(call["price_range"]).replace(",", "")).split() if n.isdigit()]
        if nums:
            d["price_max"] = nums[-1]
    if call and call.get("area") and not d.get("area"):
        d["area"] = str(call["area"])[:200]
    if call and call.get("timeline") and not d.get("timeframe_months"):
        t = str(call["timeline"]).lower()
        for n in range(1, 25):
            if f"{n} month" in t:
                d["timeframe_months"] = str(n)
                break
    for k in ("preapproved", "has_agent"):
        v = p.get(k, (call or {}).get(k))
        if v is not None:
            d[k] = "1" if _bool(v) else "0"
    consent = None
    if _bool(p.get("sms_consent", False)):
        if not d.get("consent_text"):
            raise PayloadError("sms_consent needs consent_text: the exact words the person agreed to")
        consent = d["consent_text"]
        d["sms_consent"] = "1"
    d.pop("consent_text", None)
    notes = [x for x in (d.get("notes", ""), f"Their message: {msg}" if msg else "") if x]
    d["notes"] = "\n".join(notes)
    call_note = None
    if call:
        bits = ["AI receptionist call"]
        for label, key in (("Intent", "intent"), ("Timeline", "timeline"), ("Area", "area"), ("Price range", "price_range"),
                           ("Pre-approved", "preapproved"), ("Has an agent", "has_agent"), ("Duration (s)", "duration_seconds"),
                           ("Called at", "called_at")):
            if call.get(key) not in (None, ""):
                bits.append(f"{label}: {call[key]}")
        if call.get("summary"):
            bits.append(f"Summary: {str(call['summary'])[:3000]}")
        link = security.safe_external_url(str(call.get("transcript_url") or ""))
        if link:
            bits.append(f"Transcript: {link}")
        call_note = "\n".join(bits)
    how = {"voice_agent": "AI receptionist call"}.get(d["source"], f"{core.SOURCE_LABELS.get(d['source'], 'webhook')} (webhook)")
    return d, consent, call_note, how


def init(app):
    # ------------------------------------------------------------ lead webhook
    @app.post("/api/leads")
    def api_leads():
        if _locked_out(g.db):
            return jsonify({"error": "too many bad keys from this address; try again in an hour"}), 429
        key = check_api_key(g.db, _bearer(), "leads")
        if not key:
            _too_many_failures(g.db)
            commit()
            return jsonify({"error": "missing or invalid API key"}), 401
        if security.rate_limited(g.db, f"apikey:{key['id']}", WEBHOOK_PER_KEY_PER_HOUR, 60):
            return jsonify({"error": "too many requests; try again later"}), 429
        payload = request.get_json(silent=True)
        if payload is None and request.form:
            payload = request.form.to_dict()
        try:
            data, consent, call_note, how = lead_from_payload(payload or {})
        except PayloadError as e:
            return jsonify({"error": str(e)}), 422
        if consent:
            consent = f"{key['name']} (webhook) {iso(now_utc())}: {consent}"
        g.actor_override = f"{key['name']} (webhook)"
        lead_id, created = speed.intake(g.db, g.s, data, how=how, note=data.get("notes", "")[:200],
                                        consent_text=consent, call_note=call_note)
        audit.log("api.lead_received", entity="lead", entity_id=lead_id,
                  detail=f"key {key['name']} ({key['prefix']}…); {'created' if created else 'updated'}")
        commit()
        return jsonify({"status": "ok", "id": lead_id, "created": created}), 201 if created else 200

    # ------------------------------------------------------------ 5-minute checker
    @app.route("/api/check", methods=["GET", "POST"])
    def api_check():
        if _locked_out(g.db):
            return jsonify({"error": "too many bad keys from this address; try again in an hour"}), 429
        raw = _bearer() or request.args.get("key", "")
        if not check_api_key(g.db, raw, "checker"):
            _too_many_failures(g.db)
            commit()
            return jsonify({"error": "missing or invalid checker key"}), 401
        commit()
        last = parse_iso(g.s.get("last_check_run"))
        if last and now_utc() - last < dt.timedelta(seconds=50):
            return jsonify({"status": "skipped", "reason": "ran less than a minute ago"})
        db.set_settings(g.db, {"last_check_run": iso(now_utc())})
        out = {"lead_emails": lead_email.process_inbox(g.db, g.s)}
        out["alerts_sent"] = speed.flush_alerts(g.db, g.s)
        commit()
        import engine
        try:
            res = engine.run_cycle(max_seconds=8, min_gap_minutes=4)
            out["cycle"] = "ran" if res else "skipped (ran recently)"
        except Exception:  # noqa: BLE001
            app.logger.exception("checker cycle failed")
            out["cycle"] = "error"
        return jsonify({"status": "ok", **out})

    # ------------------------------------------------------------ Twilio: texts
    @app.post("/api/twilio/sms")
    def twilio_sms():
        if not channels.sms_configured(g.s) or not twilio_signature_ok(g.s):
            _too_many_failures(g.db)
            commit()
            abort(403)
        import engine
        g.actor_override = "Phone system"
        sid, body = request.form.get("MessageSid", ""), (request.form.get("Body") or "")[:1600]
        phone = normalize_phone(request.form.get("From", ""))
        if not phone or (sid and g.db.execute("SELECT 1 FROM messages WHERE external_id=?", (sid,)).fetchone()):
            return twiml()
        row = g.db.execute("SELECT * FROM leads WHERE phone=?", (phone,)).fetchone()
        if not row and channels.is_sms_stop(body):
            # A stranger texting STOP: just make sure we never text them. No contact is created.
            g.db.execute("INSERT INTO dnc_numbers(phone) VALUES(?) ON CONFLICT DO NOTHING", (phone,))
            commit()
            return twiml()
        if row:
            lead = dict(row)
        else:
            lead_id, _ = core.upsert_lead(g.db, {"phone": phone, "source": "text_in", "lead_type": "buyer", "inbound": "1",
                                                 "notes": "Texted your number first. Type is a guess; update it after you talk."})
            core.log(g.db, lead_id, "inbound", f"Texted your number: {body[:200]}")
            lead = core.get_lead(g.db, lead_id)
            speed.on_new_inbound_lead(g.db, g.s, lead_id, "texted your number")
        kind = engine._handle_reply(g.db, lead, "sms", "", body, sid or None)
        if kind == "reply" and row:
            speed.queue_alert(g.db, g.s, lead["id"], "texted you", urgent=True)
        commit()
        return twiml()

    # ------------------------------------------------------------ Twilio: calls
    def _dial(number, action=None, timeout=20):
        attrs = f' timeout="{int(timeout)}" answerOnBridge="true"'
        if action:
            attrs += f' action="{xml_escape(action)}" method="POST"'
        return f"<Dial{attrs}><Number>{xml_escape(number)}</Number></Dial>"

    def _agent_mode():
        mode = g.s.get("voice_agent_mode") or "off"
        return mode if normalize_phone(g.s.get("voice_agent_number") or "") else "off"

    MISSED_SAY = "<Say>Sorry we missed your call. We'll get right back to you.</Say><Hangup/>"

    @app.post("/api/twilio/voice")
    def twilio_voice():
        if not channels.sms_configured(g.s) or not twilio_signature_ok(g.s):
            _too_many_failures(g.db)
            commit()
            abort(403)
        g.actor_override = "Phone system"
        caller = request.form.get("From", "")
        mode = _agent_mode()
        agent = normalize_phone(g.s.get("voice_agent_number") or "")
        cell = normalize_phone(g.s.get("forward_to") or "")
        after_hours = not compliance.in_contact_window(g.s)
        if mode in ("after_hours", "after_hours_and_unanswered") and after_hours:
            speed.handle_missed_call(g.db, g.s, caller, forwarded_to_agent=True)
            commit()
            return twiml(_dial(agent, timeout=30))
        if cell:
            try:
                ring = max(10, min(int(g.s.get("ring_seconds") or 20), 45))
            except ValueError:
                ring = 20
            return twiml(_dial(cell, url_for("twilio_voice_after"), ring))
        speed.handle_missed_call(g.db, g.s, caller)
        commit()
        return twiml(MISSED_SAY)

    @app.post("/api/twilio/voice/after")
    def twilio_voice_after():
        if not channels.sms_configured(g.s) or not twilio_signature_ok(g.s):
            abort(403)
        g.actor_override = "Phone system"
        caller = request.form.get("From", "")
        status = request.form.get("DialCallStatus", "")
        if status in ("completed", "answered"):
            phone = normalize_phone(caller)
            row = g.db.execute("SELECT id FROM leads WHERE phone=?", (phone,)).fetchone() if phone else None
            if row:
                core.log(g.db, row["id"], "call", f"Answered call ({request.form.get('DialCallDuration', '?')} s)")
                speed.mark_human_contact(g.db, row["id"], "Owner")
                commit()
            return twiml("<Hangup/>")
        if _agent_mode() == "after_hours_and_unanswered":
            speed.handle_missed_call(g.db, g.s, caller, forwarded_to_agent=True)
            commit()
            return twiml(_dial(normalize_phone(g.s.get("voice_agent_number")), timeout=30))
        speed.handle_missed_call(g.db, g.s, caller)
        commit()
        return twiml(MISSED_SAY)

    # ------------------------------------------------------------ settings page
    SETTING_KEYS = ["alerts_on", "alert_email", "alert_sms", "alert_phone", "alert_start", "alert_end", "alert_all_hours",
                    "lead_email_on", "lead_email_folder", "public_base_url", "forward_to", "ring_seconds",
                    "voice_agent_number", "voice_agent_mode", "missed_call_text_on", "missed_call_text"]
    CHECKBOXES = {"alerts_on", "alert_sms", "alert_all_hours", "lead_email_on", "missed_call_text_on"}

    @app.route("/settings/speed", methods=["GET", "POST"])
    def speed_settings():
        new_key = parsed = None
        if request.method == "POST":
            a = request.form.get("action")
            if a == "save":
                vals = {}
                for k in SETTING_KEYS:
                    if k in CHECKBOXES:
                        vals[k] = "1" if request.form.get(k) else "0"
                    else:
                        vals[k] = (request.form.get(k) or "").strip()[:500]
                for k in ("alert_phone", "forward_to", "voice_agent_number"):
                    if vals[k] and not normalize_phone(vals[k]):
                        flash(f"That phone number doesn't look right: {vals[k]}", "error")
                        vals[k] = g.s.get(k, "")
                if vals["public_base_url"]:
                    vals["public_base_url"] = security.safe_external_url(vals["public_base_url"]).rstrip("/")
                if vals["voice_agent_mode"] not in ("off", "after_hours", "after_hours_and_unanswered"):
                    vals["voice_agent_mode"] = "off"
                db.set_settings(g.db, vals)
                audit.log("settings.speed_updated", detail=", ".join(sorted(k for k in vals if str(g.s.get(k, "")) != vals[k])))
                flash("Saved.", "ok")
            elif a == "test_alert":
                lead = g.db.execute("SELECT id FROM leads ORDER BY id DESC LIMIT 1").fetchone()
                if not lead:
                    flash("Add at least one contact first; the test alert uses your newest contact.", "error")
                else:
                    cur = g.db.execute("INSERT INTO lead_alerts(lead_id, reason, created_at, due_at, status) VALUES(?,?,?,?,'pending')",
                                       (lead["id"], "test alert", iso(now_utc()), iso(now_utc())))
                    st = speed.send_alert(g.db, g.s, cur.lastrowid)
                    row = g.db.execute("SELECT detail FROM lead_alerts WHERE id=?", (cur.lastrowid,)).fetchone()
                    flash(f"Test alert: {st}" + (f" ({row['detail']})" if row["detail"] else ""), "ok" if st == "sent" else "error")
            elif a == "check_emails":
                res = lead_email.process_inbox(g.db, {**g.s, "lead_email_on": "1"})
                flash(f"Lead emails: {res['checked']} new, {res['created']} contacts created, {res['updated']} updated, "
                      f"{res['needs_you']} need you." + (f" Problem: {res['error']}" if res["error"] else ""),
                      "error" if res["error"] else "ok")
            elif a == "test_parse":
                import email as email_mod
                from email.policy import default as dp
                raw = request.form.get("raw_email", "")[:200000]
                if "\n\n" not in raw.replace("\r", ""):
                    raw = "Subject: (pasted)\n\n" + raw
                msg = email_mod.message_from_string(raw, policy=dp)
                parsed = lead_email.parse(msg, [g.s.get("agent_email"), g.s.get("smtp_user")]) or {"error": "This doesn't look like a Zillow, Realtor.com, Homes.com or Facebook lead email."}
            elif a in ("new_key", "new_checker_key"):
                purpose = "checker" if a == "new_checker_key" else "leads"
                name = (request.form.get("name") or ("cron-job.org" if purpose == "checker" else "webhook")).strip()[:80]
                new_key = {"raw": new_api_key(g.db, name, purpose), "name": name, "purpose": purpose}
                audit.log("api.key_created", detail=f"{purpose}: {name}")
            elif a == "revoke_key":
                kid = request.form.get("id", "")
                if kid.isdigit():
                    g.db.execute("UPDATE api_keys SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (iso(now_utc()), int(kid)))
                    audit.log("api.key_revoked", entity="api_key", entity_id=int(kid))
                    flash("Key turned off. Anything using it stops working right away.", "ok")
            else:
                abort(400)
            commit()
            if a not in ("new_key", "new_checker_key", "test_parse"):
                return redirect(url_for("speed_settings"))
            g.s = db.get_settings(g.db)
        keys = g.db.execute("SELECT * FROM api_keys ORDER BY revoked_at IS NOT NULL, id DESC").fetchall()
        recent = g.db.execute("SELECT p.*, l.first_name, l.last_name FROM processed_lead_emails p LEFT JOIN leads l ON l.id=p.lead_id "
                              "ORDER BY p.id DESC LIMIT 15").fetchall()
        alerts = g.db.execute("SELECT a.*, l.first_name, l.last_name FROM lead_alerts a LEFT JOIN leads l ON l.id=a.lead_id "
                              "ORDER BY a.id DESC LIMIT 10").fetchall()
        base = (g.s.get("public_base_url") or request.host_url).rstrip("/")
        return render_template("speed_settings.html", keys=keys, recent=recent, alerts=alerts, new_key=new_key, parsed=parsed,
                               base=base, email_ok=channels.email_configured(g.s), sms_ok=channels.sms_configured(g.s),
                               default_missed=speed.DEFAULT_MISSED_TEXT, last_check=g.s.get("last_check_run"),
                               in_hours=speed.in_alert_hours(g.s), sample=json.dumps(SAMPLE_PAYLOAD, indent=2))


SAMPLE_PAYLOAD = {
    "name": "Jordan Lee", "phone": "941-555-0123", "email": "jordan@example.com", "lead_type": "buyer",
    "source": "voice_agent", "area": "Lakewood Ranch", "price_max": 550000, "timeframe_months": 3,
    "preapproved": True, "has_agent": False, "message": "Wants to see new construction",
    "call": {"summary": "Relocating from Ohio, wants 3 bed near good schools.", "intent": "buyer",
             "timeline": "3 months", "transcript_url": "https://example.com/calls/123", "duration_seconds": 214},
}
