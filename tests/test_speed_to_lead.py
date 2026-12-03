"""Speed to lead: lead-email parsers, the lead webhook, Twilio webhooks,
missed-call text-back guardrails, alerts and the speed metric.

Nothing here sends a real email or text: conftest replaces the senders with
ones that fail the test, and individual tests swap in recorders."""
import base64
import datetime as dt
import email
import glob
import hashlib
import hmac
import os
from email.policy import default as default_policy
from urllib.parse import urlencode

import pytest

import channels
import compliance
import core
import db
import engine
import lead_email
import speed
import speed_views
from tests.conftest import login_owner, login_user, make_lead, make_user, post, sql
from util import iso, now_utc

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "lead_emails")
TW_TOKEN = "twilio-test-auth-token-123"


def _msg(name):
    with open(os.path.join(FIX, name), "rb") as f:
        return email.message_from_bytes(f.read(), policy=default_policy)


def _set(**kv):
    c = db.connect()
    try:
        db.set_settings(c, {k: str(v) for k, v in kv.items()})
        c.commit()
    finally:
        c.close()


def _license_on():
    _set(license_active="1", license_number="SL1234567", brokerage="Test Realty", agent_name="Sam Agent",
         office_address="1 Main St, Sarasota FL")


def _twilio_on():
    _set(twilio_sid="AC123", twilio_token=TW_TOKEN, twilio_from="+19415550000")


def _settings():
    c = db.connect()
    try:
        return db.get_settings(c)
    finally:
        c.close()


def _n(q, p=()):
    return sql(q, p)[0][0]


# ================================================================ parsers
EXPECTED = {
    "zillow_buyer.eml": dict(source="zillow", first_name="Jane", last_name="Buyer", email="jane.buyer@example.com",
                             phone="+19415550101", address="1234 Bayshore Dr, Sarasota, FL 34236", lead_type="buyer", price_max="649000"),
    "realtor_html.eml": dict(source="realtor", first_name="Carlos", last_name="Ortiz", email="carlos.o@example.net",
                             phone="+19415550177", address="88 Palm Ave, Bradenton, FL 34205", lead_type="buyer", price_max="425000"),
    "homes_seller.eml": dict(source="homes", first_name="Pat", last_name="Seller", email="pat.seller@example.org",
                             phone="+19415550199", address="77 Gulf Stream Ln, Venice, FL 34285", lead_type="seller"),
    "facebook_details.eml": dict(source="facebook", first_name="Aisha", last_name="Khan", email="aisha.k@example.com",
                                 phone="+19415550144", lead_type="buyer", price_max="500000"),
    "zillow_forwarded.eml": dict(source="zillow", first_name="Tom", last_name="Renter", email="", phone="+19415550166",
                                 address="9 Oak St, Sarasota, FL 34237", lead_type="renter"),
}


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_parser_reads_each_portal(name):
    p = lead_email.parse(_msg(name), ["agent@example.com"])
    assert p is not None
    for k, v in EXPECTED[name].items():
        assert p[k] == v, (name, k, p[k])
    assert not p["needs_attention"]


def test_parser_flags_facebook_without_details():
    p = lead_email.parse(_msg("facebook_no_details.eml"), ["agent@example.com"])
    assert p["source"] == "facebook" and p["needs_attention"] and not p["first_name"]


def test_parser_ignores_other_email():
    assert lead_email.parse(_msg("not_a_lead.eml"), ["agent@example.com"]) is None


def test_parser_never_uses_your_own_or_portal_address():
    p = lead_email.parse(_msg("zillow_forwarded.eml"), ["agent@example.com"])
    assert p["email"] == ""  # only the agent's own and Zillow's addresses are in it


def test_parser_detects_seller_and_preapproval():
    p = lead_email.parse(_msg("homes_seller.eml"))
    d = lead_email.to_lead_data(p)
    assert d["lead_type"] == "seller" and d["address"].startswith("77 Gulf") and d["inbound"] == "1"
    p = lead_email.parse(_msg("zillow_buyer.eml"))
    assert "pre-approved" in p["notes"].lower() or "move within 3 months" in p["notes"]


def test_inbox_processing_creates_once(local_app, monkeypatch):
    _set(lead_email_on="1", imap_host="imap.example.com", imap_user="me@example.com", imap_pass="x")
    msgs = [(m["Message-ID"], m) for m in (_msg(n) for n in ("zillow_buyer.eml", "realtor_html.eml", "facebook_no_details.eml", "not_a_lead.eml"))]
    monkeypatch.setattr(lead_email, "fetch_new", lambda s, seen, since, limit=25: [x for x in msgs if x[0] not in seen])
    c = db.connect()
    try:
        r1 = lead_email.process_inbox(c, db.get_settings(c))
        r2 = lead_email.process_inbox(c, db.get_settings(c))
    finally:
        c.close()
    assert (r1["created"], r1["needs_you"], r1["skipped"]) == (2, 1, 1)
    assert r2["checked"] == 0  # every message is processed only once
    lead = sql("SELECT * FROM leads WHERE email='jane.buyer@example.com'")[0]
    assert lead["source"] == "zillow" and lead["inbound"] == 1 and lead["received_at"]
    assert _n("SELECT COUNT(*) FROM tasks WHERE lead_id=?", (lead["id"],)) >= 1
    assert _n("SELECT COUNT(*) FROM lead_alerts WHERE lead_id=?", (lead["id"],)) == 1


def test_inbox_off_does_nothing(local_app, monkeypatch):
    monkeypatch.setattr(lead_email, "fetch_new", lambda *a, **k: pytest.fail("should not read the inbox"))
    c = db.connect()
    try:
        assert lead_email.process_inbox(c, db.get_settings(c))["checked"] == 0
    finally:
        c.close()


# ================================================================ lead webhook
def _key(purpose="leads", name="Zapier"):
    c = db.connect()
    try:
        k = speed_views.new_api_key(c, name, purpose)
        c.commit()
        return k
    finally:
        c.close()


def test_webhook_needs_a_valid_key(hosted_app):
    c = hosted_app.test_client()
    assert c.post("/api/leads", json={"email": "a@example.com"}).status_code == 401
    assert c.post("/api/leads", json={"email": "a@example.com"}, headers={"Authorization": "Bearer reh_lead_wrong"}).status_code == 401
    chk = _key("checker")
    assert c.post("/api/leads", json={"email": "a@example.com"}, headers={"Authorization": f"Bearer {chk}"}).status_code == 401
    assert _n("SELECT COUNT(*) FROM leads") == 0


def test_webhook_key_stored_only_as_hash(hosted_app):
    k = _key()
    rows = sql("SELECT * FROM api_keys")
    assert len(rows) == 1 and k not in str(dict(rows[0])) and rows[0]["key_hash"] == hashlib.sha256(k.encode()).hexdigest()


def test_webhook_creates_then_updates(hosted_app):
    k = _key()
    c = hosted_app.test_client()
    h = {"Authorization": f"Bearer {k}"}
    r = c.post("/api/leads", json={"name": "Jordan Lee", "email": "jordan@example.com", "lead_type": "buy",
                                   "source": "facebook", "price_max": "$550,000", "message": "3 bed please"}, headers=h)
    assert r.status_code == 201 and r.json["created"] is True
    lead = sql("SELECT * FROM leads WHERE id=?", (r.json["id"],))[0]
    assert (lead["first_name"], lead["lead_type"], lead["source"], lead["price_max"]) == ("Jordan", "buyer", "facebook", 550000)
    assert lead["sms_consent"] == 0 and lead["received_at"]
    r2 = c.post("/api/leads", json={"email": "jordan@example.com", "phone": "941-555-0123"}, headers={"X-API-Key": k})
    assert r2.status_code == 200 and r2.json["id"] == r.json["id"] and r2.json["created"] is False
    assert "api.lead_received" in [x["action"] for x in sql("SELECT action FROM audit_events")]


def test_webhook_validates(hosted_app):
    k = _key()
    c = hosted_app.test_client()
    h = {"Authorization": f"Bearer {k}"}
    assert c.post("/api/leads", json={"name": "No contact"}, headers=h).status_code == 422
    assert c.post("/api/leads", json={"email": "x@example.com", "lead_type": "alien"}, headers=h).status_code == 422
    assert c.post("/api/leads", json={"email": "x@example.com", "price_max": "lots"}, headers=h).status_code == 422
    r = c.post("/api/leads", json={"email": "x@example.com", "sms_consent": True}, headers=h)
    assert r.status_code == 422 and "consent_text" in r.json["error"]
    assert c.post("/api/leads", json=["not", "an", "object"], headers=h).status_code == 422


def test_webhook_consent_needs_the_words(hosted_app):
    k = _key()
    c = hosted_app.test_client()
    r = c.post("/api/leads", json={"phone": "9415550190", "sms_consent": True, "consent_text": "I agree to get texts from Sam."},
               headers={"Authorization": f"Bearer {k}"})
    lead = sql("SELECT * FROM leads WHERE id=?", (r.json["id"],))[0]
    assert lead["sms_consent"] == 1 and "I agree to get texts" in lead["consent_text"] and "Zapier" in lead["consent_text"]


def test_webhook_voice_agent_call_summary(hosted_app):
    k = _key(name="Receptionist")
    c = hosted_app.test_client()
    r = c.post("/api/leads", json=speed_views.SAMPLE_PAYLOAD, headers={"Authorization": f"Bearer {k}"})
    assert r.status_code == 201
    lead = sql("SELECT * FROM leads WHERE id=?", (r.json["id"],))[0]
    assert lead["source"] == "voice_agent" and lead["preapproved"] == 1 and lead["area"] == "Lakewood Ranch"
    note = sql("SELECT detail FROM activities WHERE lead_id=? AND kind='call'", (lead["id"],))[0]["detail"]
    assert "Relocating from Ohio" in note and "https://example.com/calls/123" in note
    # a call summary from a machine is not you contacting them
    assert lead["first_human_contact_at"] is None


def test_webhook_turned_off_key_stops_working(hosted_app):
    k = _key()
    sql("UPDATE api_keys SET revoked_at='2026-01-01T00:00:00Z'")
    assert hosted_app.test_client().post("/api/leads", json={"email": "a@example.com"},
                                         headers={"Authorization": f"Bearer {k}"}).status_code == 401


def test_webhook_locks_out_after_many_bad_keys(hosted_app):
    c = hosted_app.test_client()
    codes = [c.post("/api/leads", json={}, headers={"Authorization": "Bearer reh_lead_bad"}).status_code for _ in range(22)]
    assert codes[0] == 401 and codes[-1] == 429


def test_webhook_respects_has_agent(hosted_app):
    k = _key()
    r = hosted_app.test_client().post("/api/leads", json={"email": "h@example.com", "has_agent": True},
                                      headers={"Authorization": f"Bearer {k}"})
    lead = sql("SELECT * FROM leads WHERE id=?", (r.json["id"],))[0]
    assert lead["has_agent"] == 1 and lead["next_action_at"] is None


# ================================================================ checker
def test_checker_needs_its_key(hosted_app, monkeypatch):
    c = hosted_app.test_client()
    assert c.get("/api/check").status_code == 401
    assert c.get(f"/api/check?key={_key('leads')}").status_code == 401  # a webhook key isn't a checker key
    called = []
    monkeypatch.setattr(engine, "run_cycle", lambda **k: called.append(k) or {"ok": 1})
    k = _key("checker")
    r = c.get(f"/api/check?key={k}")
    assert r.status_code == 200 and r.json["status"] == "ok" and called
    assert c.get("/api/check", headers={"Authorization": f"Bearer {k}"}).json["status"] == "skipped"  # under a minute later


def test_checker_sends_held_alerts(hosted_app, monkeypatch):
    lid = make_lead(source="website", lead_type="buyer")
    sql("INSERT INTO lead_alerts(lead_id, reason, created_at, due_at, status) VALUES(?,?,?,?, 'pending')",
        (lid, "held", iso(now_utc()), iso(now_utc() - dt.timedelta(minutes=1))))
    _set(smtp_host="smtp.example.com", smtp_user="me@example.com", smtp_pass="x", agent_email="me@example.com")
    sent = []
    monkeypatch.setattr(channels, "send_email", lambda s, to, subj, body: sent.append(to) or "<id>")
    monkeypatch.setattr(engine, "run_cycle", lambda **k: None)
    r = hosted_app.test_client().get(f"/api/check?key={_key('checker')}")
    assert r.json["alerts_sent"] == 1 and sent == ["me@example.com"]


# ================================================================ alerts
def test_alert_goes_only_to_owner_even_in_preview_mode(local_app, monkeypatch):
    _set(dry_run="1", smtp_host="smtp.example.com", smtp_user="me@example.com", smtp_pass="x",
         alert_email="owner@example.com", alert_all_hours="1")
    sent = []
    monkeypatch.setattr(channels, "send_email", lambda s, to, subj, body: sent.append((to, subj, body)) or "<id>")
    lid = make_lead(source="website", lead_type="buyer", phone="9415550111", email="lead@example.com")
    c = db.connect()
    try:
        speed.on_new_inbound_lead(c, db.get_settings(c), lid, "website form")
        c.commit()
    finally:
        c.close()
    assert [x[0] for x in sent] == ["owner@example.com"]
    assert "tel:+19415550111" in sent[0][2]
    assert _n("SELECT COUNT(*) FROM messages") == 0  # nothing went to the lead


def test_alert_held_outside_hours_unless_hot(local_app, monkeypatch):
    monkeypatch.setattr(speed, "in_alert_hours", lambda s, when=None: False)
    cold = make_lead(source="website", lead_type="buyer")
    hot = make_lead(source="website", lead_type="buyer")
    sql("UPDATE leads SET score=90 WHERE id=?", (hot,))
    monkeypatch.setattr(core, "rescore", lambda conn, lid: None)
    c = db.connect()
    try:
        s = db.get_settings(c)
        speed.on_new_inbound_lead(c, s, cold, "web")
        speed.on_new_inbound_lead(c, s, hot, "web")
        c.commit()
    finally:
        c.close()
    rows = {r["lead_id"]: r for r in sql("SELECT * FROM lead_alerts")}
    assert rows[cold]["status"] == "pending" and rows[cold]["due_at"] > iso(now_utc())
    assert rows[hot]["status"] == "not_set_up"  # tried right away; email isn't configured in tests


def test_alerts_can_be_turned_off(local_app):
    _set(alerts_on="0")
    lid = make_lead(source="website")
    c = db.connect()
    try:
        speed.on_new_inbound_lead(c, db.get_settings(c), lid, "web")
        c.commit()
    finally:
        c.close()
    assert _n("SELECT COUNT(*) FROM lead_alerts") == 0


# ================================================================ Twilio
def _sign(url, params):
    data = url + "".join(k + v for k, v in sorted(params.items()))
    return base64.b64encode(hmac.new(TW_TOKEN.encode(), data.encode(), hashlib.sha1).digest()).decode()


def _twilio_post(client, path, params, good=True):
    url = "http://localhost" + path
    sig = _sign(url, params) if good else "bad"
    return client.post(path, data=urlencode(params), content_type="application/x-www-form-urlencoded",
                       headers={"X-Twilio-Signature": sig})


def test_twilio_rejects_unsigned(hosted_app):
    _twilio_on()
    c = hosted_app.test_client()
    p = {"From": "+19415550123", "Body": "hi", "MessageSid": "SM1"}
    assert _twilio_post(c, "/api/twilio/sms", p, good=False).status_code == 403
    assert c.post("/api/twilio/voice", data=p).status_code == 403
    assert _n("SELECT COUNT(*) FROM leads") == 0


def test_twilio_off_until_configured(hosted_app):
    c = hosted_app.test_client()
    assert _twilio_post(c, "/api/twilio/sms", {"From": "+19415550123", "Body": "hi"}).status_code == 403


def test_inbound_stop_is_instant(hosted_app):
    _twilio_on()
    lid = make_lead(phone="9415550123", sms_consent="1")
    r = _twilio_post(hosted_app.test_client(), "/api/twilio/sms", {"From": "+19415550123", "Body": "STOP", "MessageSid": "SM2"})
    assert r.status_code == 200 and b"<Response>" in r.data
    lead = sql("SELECT * FROM leads WHERE id=?", (lid,))[0]
    assert lead["opted_out_sms"] == 1 and lead["dnc"] == 1
    assert _n("SELECT COUNT(*) FROM dnc_numbers WHERE phone='+19415550123'") == 1


def test_stranger_stop_adds_dnc_without_contact(hosted_app):
    _twilio_on()
    _twilio_post(hosted_app.test_client(), "/api/twilio/sms", {"From": "+19415550777", "Body": "stop", "MessageSid": "SM3"})
    assert _n("SELECT COUNT(*) FROM leads") == 0
    assert _n("SELECT COUNT(*) FROM dnc_numbers WHERE phone='+19415550777'") == 1


def test_new_texter_becomes_lead_once(hosted_app):
    _twilio_on()
    c = hosted_app.test_client()
    p = {"From": "+19415550555", "Body": "Is 12 Main St still available?", "MessageSid": "SM4"}
    _twilio_post(c, "/api/twilio/sms", p)
    _twilio_post(c, "/api/twilio/sms", p)  # Twilio retry: same message id
    leads = sql("SELECT * FROM leads")
    assert len(leads) == 1 and leads[0]["source"] == "text_in" and leads[0]["received_at"]
    assert _n("SELECT COUNT(*) FROM messages WHERE direction='in'") == 1


def test_voice_forwards_to_cell(hosted_app):
    _twilio_on()
    _set(forward_to="9415550999", ring_seconds="15")
    r = _twilio_post(hosted_app.test_client(), "/api/twilio/voice", {"From": "+19415550123", "CallSid": "CA1"})
    assert b"<Number>+19415550999</Number>" in r.data and b'timeout="15"' in r.data
    assert _n("SELECT COUNT(*) FROM leads") == 0  # nothing logged until we know if you answered


def test_voice_after_hours_goes_to_receptionist(hosted_app, monkeypatch):
    _twilio_on()
    _set(forward_to="9415550999", voice_agent_number="9415550888", voice_agent_mode="after_hours")
    monkeypatch.setattr(compliance, "in_contact_window", lambda s, when=None: False)
    r = _twilio_post(hosted_app.test_client(), "/api/twilio/voice", {"From": "+19415550123", "CallSid": "CA2"})
    assert b"<Number>+19415550888</Number>" in r.data
    lead = sql("SELECT * FROM leads")[0]
    assert lead["source"] == "call_in"
    assert _n("SELECT COUNT(*) FROM messages WHERE direction='out'") == 0


def test_answered_call_counts_as_first_contact(hosted_app):
    _twilio_on()
    lid = make_lead(phone="9415550123", source="website")
    sql("UPDATE leads SET received_at=? WHERE id=?", (iso(now_utc() - dt.timedelta(minutes=3)), lid))
    _twilio_post(hosted_app.test_client(), "/api/twilio/voice/after",
                 {"From": "+19415550123", "DialCallStatus": "completed", "DialCallDuration": "65"})
    assert sql("SELECT first_human_contact_at FROM leads WHERE id=?", (lid,))[0][0]


# ================================================================ missed-call text-back guardrails
@pytest.fixture
def texting_ready(local_app, monkeypatch):
    """License on, preview off, Twilio set up, inside calling hours, text-back on. Sends are recorded."""
    _license_on()
    _twilio_on()
    _set(dry_run="0", missed_call_text_on="1")
    monkeypatch.setattr(compliance, "in_contact_window", lambda s, when=None: True)
    monkeypatch.setattr(engine, "sms_window_next", lambda s, when: None)
    sent = []
    monkeypatch.setattr(channels, "send_sms", lambda s, to, body: sent.append((to, body)) or f"SM{len(sent)}")
    return sent


def _missed(phone="+19415550123"):
    c = db.connect()
    try:
        out = speed.handle_missed_call(c, db.get_settings(c), phone)
        c.commit()
        return out
    finally:
        c.close()


def _urgent_tasks():
    return _n("SELECT COUNT(*) FROM tasks WHERE title LIKE 'URGENT: call back%'")


def test_missed_call_texts_back_with_consent(texting_ready):
    make_lead(phone="9415550123", sms_consent="1")
    _missed()
    assert len(texting_ready) == 1 and texting_ready[0][0] == "+19415550123"
    assert "STOP" in texting_ready[0][1] and "Test Realty" in texting_ready[0][1]
    assert _urgent_tasks() == 0


def test_missed_call_texts_back_if_they_texted_first(texting_ready):
    lid = make_lead(phone="9415550123")
    c = db.connect()
    try:
        engine.record_message(c, lid, "in", "sms", "", "hi there", "received", external_id="SMin")
        c.commit()
    finally:
        c.close()
    _missed()
    assert len(texting_ready) == 1


def test_missed_call_no_consent_makes_task(texting_ready):
    make_lead(phone="9415550123")
    _missed()
    assert texting_ready == [] and _urgent_tasks() == 1


def test_missed_call_unknown_caller_makes_lead_and_task(texting_ready):
    _missed("+19415550444")
    lead = sql("SELECT * FROM leads")[0]
    assert lead["source"] == "call_in" and texting_ready == [] and _urgent_tasks() == 1


def test_missed_call_outside_hours_makes_task(texting_ready, monkeypatch):
    make_lead(phone="9415550123", sms_consent="1")
    monkeypatch.setattr(compliance, "in_contact_window", lambda s, when=None: False)
    _missed()
    assert texting_ready == [] and _urgent_tasks() == 1


def test_missed_call_respects_dnc(texting_ready):
    sql("INSERT INTO dnc_numbers(phone) VALUES('+19415550123')")
    lid = make_lead(phone="9415550123")
    c = db.connect()
    try:
        engine.record_message(c, lid, "in", "sms", "", "hi", "received", external_id="SMin2")
        c.commit()
    finally:
        c.close()
    _missed()
    assert texting_ready == [] and _urgent_tasks() == 1


def test_missed_call_respects_stop(texting_ready):
    lid = make_lead(phone="9415550123", sms_consent="1")
    sql("UPDATE leads SET opted_out_sms=1 WHERE id=?", (lid,))
    _missed()
    assert texting_ready == [] and _urgent_tasks() == 1


def test_missed_call_respects_license_lock(texting_ready):
    _set(license_active="0")
    make_lead(phone="9415550123", sms_consent="1")
    _missed()
    assert texting_ready == [] and _urgent_tasks() == 1


def test_missed_call_respects_preview_mode(texting_ready):
    _set(dry_run="1")
    make_lead(phone="9415550123", sms_consent="1")
    _missed()
    assert texting_ready == []
    assert _n("SELECT COUNT(*) FROM messages WHERE status='dry_run'") == 1


def test_missed_call_respects_3_per_day(texting_ready):
    lid = make_lead(phone="9415550123", sms_consent="1")
    c = db.connect()
    try:
        for i in range(3):
            engine.record_message(c, lid, "out", "sms", "", f"msg {i}", "sent", external_id=f"SMx{i}", actor="Automation")
        c.commit()
    finally:
        c.close()
    _missed()
    assert texting_ready == [] and _urgent_tasks() == 1


def test_missed_call_off_by_default(texting_ready):
    _set(missed_call_text_on="0")
    make_lead(phone="9415550123", sms_consent="1")
    _missed()
    assert texting_ready == [] and _urgent_tasks() == 1


# ================================================================ speed metric
def test_speed_metric_counts_people_not_automation(local_app):
    a = make_lead(source="website", email="a@example.com")
    b = make_lead(source="website", email="b@example.com")
    start = now_utc() - dt.timedelta(hours=1)
    sql("UPDATE leads SET received_at=? WHERE id IN (?,?)", (iso(now_utc() - dt.timedelta(minutes=10)), a, b))
    c = db.connect()
    try:
        engine.record_message(c, a, "out", "email", "hi", "auto", "sent", actor="Automation")
        engine.record_message(c, b, "out", "email", "hi", "auto", "sent", actor="Automation")
        engine.record_message(c, a, "out", "email", "hi", "from me", "sent", actor="Owner")
        c.commit()
        st = speed.speed_stats(c, start, now_utc() + dt.timedelta(minutes=1))
    finally:
        c.close()
    assert st["answered"] == 1 and st["waiting"] == 1 and 9 <= st["median_minutes"] <= 11


def test_logged_call_counts_missed_call_does_not(local_app):
    a = make_lead(source="website")
    sql("UPDATE leads SET received_at=? WHERE id=?", (iso(now_utc()), a))
    c = db.connect()
    try:
        from flask import g
        with local_app.test_request_context():
            g.owner_session = True
            core.log(c, a, "call", "Missed call")
            assert c.execute("SELECT first_human_contact_at FROM leads WHERE id=?", (a,)).fetchone()[0] is None
            core.log(c, a, "call", "Talked 5 min, wants a showing")
            assert c.execute("SELECT first_human_contact_at FROM leads WHERE id=?", (a,)).fetchone()[0]
    finally:
        c.close()


def test_dashboard_shows_speed(hosted_app):
    c = hosted_app.test_client()
    login_owner(c)
    assert b"Speed to lead (median)" in c.get("/").data


def test_capture_form_stamps_arrival_and_alerts(hosted_app, monkeypatch):
    import security
    monkeypatch.setattr(security, "form_time_problem", lambda *a, **k: None)
    _license_on()
    c = hosted_app.test_client()
    page = c.get("/capture/buyer").data
    ts = page.split(b'name="form_ts" value="')[1].split(b'"')[0].decode()
    post(c, "/capture/buyer", {"first_name": "Web", "email": "web@example.com", "form_ts": ts})
    lead = sql("SELECT * FROM leads WHERE email='web@example.com'")[0]
    assert lead["received_at"] and _n("SELECT COUNT(*) FROM lead_alerts WHERE lead_id=?", (lead["id"],)) == 1


# ================================================================ settings page
def test_speed_settings_owner_only(hosted_app):
    agent = make_user("agent")
    c = hosted_app.test_client()
    login_user(c, agent["email"], agent["password"])
    assert c.get("/settings/speed").status_code == 403
    c2 = hosted_app.test_client()
    login_owner(c2)
    assert c2.get("/settings/speed").status_code == 200


def test_settings_key_shown_once(hosted_app):
    c = hosted_app.test_client()
    login_owner(c)
    r = post(c, "/settings/speed", {"action": "new_key", "name": "Zapier"})
    assert b"reh_lead_" in r.data and b"copy it now" in r.data
    page = c.get("/settings/speed").data
    assert b"copy it now" not in page and b"Zapier" in page


def test_settings_save_and_paste_test(hosted_app):
    c = hosted_app.test_client()
    login_owner(c)
    post(c, "/settings/speed", {"action": "save", "alerts_on": "1", "alert_phone": "941 555 0100", "alert_start": "8",
                                "alert_end": "20", "voice_agent_mode": "bogus", "public_base_url": "javascript:alert(1)"})
    s = _settings()
    assert s["alert_phone"] == "941 555 0100" and s["voice_agent_mode"] == "off" and not s["public_base_url"].startswith("javascript")
    raw = open(os.path.join(FIX, "zillow_buyer.eml"), encoding="utf-8").read()
    r = post(c, "/settings/speed", {"action": "test_parse", "raw_email": raw})
    assert b"jane.buyer@example.com" in r.data
    assert _n("SELECT COUNT(*) FROM leads") == 0  # the paste test saves nothing


# ================================================================ Postgres (the live database)
def test_speed_to_lead_on_postgres(pg_app, monkeypatch):
    k = _key()
    c = pg_app.test_client()
    r = c.post("/api/leads", json=speed_views.SAMPLE_PAYLOAD, headers={"Authorization": f"Bearer {k}"})
    assert r.status_code == 201
    _set(lead_email_on="1", imap_host="imap.example.com", imap_user="me@example.com", imap_pass="x")
    msgs = [(m["Message-ID"], m) for m in (_msg(n) for n in ("zillow_buyer.eml", "homes_seller.eml"))]
    monkeypatch.setattr(lead_email, "fetch_new", lambda s, seen, since, limit=25: [x for x in msgs if x[0] not in seen])
    conn = db.connect()
    try:
        assert lead_email.process_inbox(conn, db.get_settings(conn))["created"] == 2
        assert lead_email.process_inbox(conn, db.get_settings(conn))["checked"] == 0
        lid, _ = speed.handle_missed_call(conn, db.get_settings(conn), "+19415550333")
        conn.commit()
        st = speed.speed_stats(conn, now_utc() - dt.timedelta(hours=1), now_utc() + dt.timedelta(minutes=1))
    finally:
        conn.close()
    assert st["waiting"] == 4 and _urgent_tasks() == 1
    _twilio_on()
    _twilio_post(c, "/api/twilio/sms", {"From": "+19415550333", "Body": "STOP", "MessageSid": "SMpg"})
    assert sql("SELECT opted_out_sms FROM leads WHERE id=?", (lid,))[0][0] == 1
