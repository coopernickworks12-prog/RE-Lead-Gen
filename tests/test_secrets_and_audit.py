"""Stored email/Twilio passwords are always encrypted, and sensitive actions
are recorded in the audit log."""
import pytest

import db
from tests.conftest import TEST_SECRET, audit_actions, login_owner, make_lead, post, sql


def test_secrets_are_encrypted_at_rest(hosted_app):
    c = hosted_app.test_client()
    login_owner(c)
    post(c, "/settings", {"action": "save", "smtp_pass": "gmail-app-password-xyz"})
    raw = sql("SELECT value FROM settings WHERE key='smtp_pass'")[0]["value"]
    assert raw.startswith("enc:") and "gmail-app-password-xyz" not in raw
    conn = db.connect()
    assert db.get_settings(conn)["smtp_pass"] == "gmail-app-password-xyz"
    conn.close()
    # the audit log says it changed, never what it is
    detail = sql("SELECT detail FROM audit_events WHERE action='settings.updated'")[0]["detail"]
    assert "smtp_pass" in detail and "gmail-app-password-xyz" not in detail


def test_never_stores_unencrypted_when_hosted_without_key(hosted_app, monkeypatch):
    monkeypatch.delenv("SECRET_KEY")
    conn = db.connect()
    with pytest.raises(db.SecretStoreError):
        db.set_settings(conn, {"twilio_token": "abc123"})
    conn.close()
    assert not sql("SELECT value FROM settings WHERE key='twilio_token'")


def test_local_copy_uses_a_key_file(local_app, tmp_path):
    conn = db.connect()
    db.set_settings(conn, {"imap_pass": "local-secret"})
    raw = conn.execute("SELECT value FROM settings WHERE key='imap_pass'").fetchone()["value"]
    assert raw.startswith("enc:")
    assert (tmp_path / "secret.key").exists()
    assert db.get_settings(conn)["imap_pass"] == "local-secret"
    conn.close()


def test_wrong_key_is_reported_not_hidden(hosted_app, monkeypatch):
    conn = db.connect()
    db.set_settings(conn, {"smtp_pass": "pw-1"})
    monkeypatch.setenv("SECRET_KEY", "a-completely-different-key-0123456789abcdef")
    s = db.get_settings(conn)
    assert s["smtp_pass"] == "" and "smtp_pass" in s["_secret_errors"]
    conn.close()
    c = hosted_app.test_client()
    login_owner(c)
    assert b"can&#39;t be read" in c.get("/settings").data or b"can't be read" in c.get("/settings").data


def test_key_rotation(hosted_app, monkeypatch):
    conn = db.connect()
    db.set_settings(conn, {"smtp_pass": "rotate-me"})
    old_raw = conn.execute("SELECT value FROM settings WHERE key='smtp_pass'").fetchone()["value"]
    monkeypatch.setenv("SECRET_KEY", "the-new-secret-key-0123456789-abcdefghij")
    monkeypatch.setenv("SECRET_KEY_PREVIOUS", TEST_SECRET)
    assert db.get_settings(conn)["smtp_pass"] == "rotate-me"  # old key still reads it
    assert db.rotate_secrets(conn) == 1
    monkeypatch.delenv("SECRET_KEY_PREVIOUS")
    assert db.get_settings(conn)["smtp_pass"] == "rotate-me"  # new key alone now works
    assert conn.execute("SELECT value FROM settings WHERE key='smtp_pass'").fetchone()["value"] != old_raw
    conn.close()


def test_audit_records_sensitive_actions(hosted_app):
    lid = make_lead()
    c = hosted_app.test_client()
    login_owner(c)
    post(c, f"/leads/{lid}/action", {"action": "do_not_contact"})
    post(c, f"/leads/{lid}/action", {"action": "delete"})
    c.get("/export.csv")
    post(c, "/money", {"action": "expense", "amount": "12.50", "category": "Other"})
    eid = sql("SELECT id FROM expenses")[0]["id"]
    post(c, "/money", {"action": "del_expense", "id": str(eid)})
    acts = audit_actions()
    for a in ("login.success", "contact.do_not_contact", "contact.deleted", "export.contacts", "finance.expenses_deleted"):
        assert a in acts, a
    # deleted money records stay traceable
    detail = sql("SELECT detail FROM audit_events WHERE action='finance.expenses_deleted'")[0]["detail"]
    assert "1250" in detail
    page = c.get("/audit").data
    assert b"contact.deleted" in page


def test_audit_survives_a_refused_request(hosted_app):
    from tests.conftest import login_user, make_user
    u = make_user("agent")
    c = hosted_app.test_client()
    login_user(c, u["email"], u["password"])
    c.get("/money")
    row = sql("SELECT * FROM audit_events WHERE action='access.denied'")[0]
    assert row["user_id"] == u["id"] and "/money" in row["detail"]
