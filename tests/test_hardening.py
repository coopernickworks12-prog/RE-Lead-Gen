"""Forged forms (CSRF), public form protection, headers, safe links, exports,
error pages."""
import io

import pytest

import app as appmod
import security
from tests.conftest import audit_actions, csrf, login_owner, make_lead, post, sql


# ---------------------------------------------------------------- CSRF
def test_post_without_token_is_refused(hosted_app):
    lid = make_lead()
    c = hosted_app.test_client()
    login_owner(c)
    r = post(c, f"/leads/{lid}/action", {"action": "delete"}, with_csrf=False)
    assert r.status_code == 400
    assert sql("SELECT COUNT(*) AS n FROM leads WHERE id=?", (lid,))[0]["n"] == 1
    assert "security.csrf_failed" in audit_actions()


def test_post_with_wrong_token_is_refused(hosted_app):
    lid = make_lead()
    c = hosted_app.test_client()
    login_owner(c)
    r = post(c, f"/leads/{lid}/action", {"action": "delete", "csrf_token": "guessed"})
    assert r.status_code == 400


def test_post_from_another_site_is_refused(hosted_app):
    lid = make_lead()
    c = hosted_app.test_client()
    login_owner(c)
    r = post(c, f"/leads/{lid}/action", {"action": "delete"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 400


def test_login_form_needs_token_too(hosted_app):
    from tests.conftest import OWNER_PW
    c = hosted_app.test_client()
    r = c.post("/login", data={"password": OWNER_PW})
    assert r.status_code == 400


def test_every_post_form_carries_a_token(local_app):
    import glob
    import re
    for f in glob.glob("templates/*.html"):
        s = open(f, encoding="utf-8").read()
        for m in re.finditer(r'<form\b[^>]*method="post"[^>]*>', s, flags=re.I):
            assert s[m.end():m.end() + 20].startswith("{{ csrf_field() }}"), (f, m.group(0))


def test_cron_is_exempt_but_needs_secret(hosted_app):
    c = hosted_app.test_client()
    assert c.post("/api/cron").status_code == 401


# ---------------------------------------------------------------- public forms
def _license_on():
    for k, v in (("license_active", "1"), ("license_number", "SL1234567"), ("brokerage", "Test Realty"),
                 ("agent_name", "Sam Agent"), ("office_address", "1 Main St, Sarasota FL")):
        sql("INSERT INTO settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))


def _capture_form(c, **extra):
    page = c.get("/capture/buyer").data
    ts = page.split(b'name="form_ts" value="')[1].split(b'"')[0].decode()
    data = {"first_name": "Visitor", "email": "visitor@example.com", "form_ts": ts}
    data.update(extra)
    return data


def test_capture_form_works_and_rejects_bots(hosted_app, monkeypatch):
    _license_on()
    c = hosted_app.test_client()
    data = _capture_form(c)
    r = post(c, "/capture/buyer", data)  # submitted instantly: looks like a bot, silently ignored
    assert r.status_code == 200
    assert sql("SELECT COUNT(*) AS n FROM leads WHERE email='visitor@example.com'")[0]["n"] == 0
    monkeypatch.setattr(security, "form_time_problem", lambda *a, **k: None)
    post(c, "/capture/buyer", data)
    assert sql("SELECT COUNT(*) AS n FROM leads WHERE email='visitor@example.com'")[0]["n"] == 1
    post(c, "/capture/buyer", {**data, "email": "bot@example.com", "website": "spam.example"})  # honeypot
    assert sql("SELECT COUNT(*) AS n FROM leads WHERE email='bot@example.com'")[0]["n"] == 0


def test_capture_form_rate_limited(hosted_app, monkeypatch):
    _license_on()
    monkeypatch.setattr(security, "form_time_problem", lambda *a, **k: None)
    c = hosted_app.test_client()
    data = _capture_form(c)
    codes = [post(c, "/capture/buyer", {**data, "email": f"v{i}@example.com"}).status_code for i in range(8)]
    assert codes[:6] == [200] * 6 and codes[6] == 429
    assert sql("SELECT COUNT(*) AS n FROM leads")[0]["n"] == 6


def test_form_timestamp_cannot_be_forged(hosted_app):
    assert security.form_time_problem(appmod.app.secret_key, "made-up") == "bot"
    assert security.form_time_problem(appmod.app.secret_key, "") == "bot"


# ---------------------------------------------------------------- headers, links, exports, errors
def test_security_headers(hosted_app):
    c = hosted_app.test_client()
    login_owner(c)
    r = c.get("/leads")
    h = r.headers
    assert "frame-ancestors" in h["Content-Security-Policy"] and "form-action 'self'" in h["Content-Security-Policy"]
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["Cache-Control"] == "no-store"
    assert "max-age" in h["Strict-Transport-Security"]


@pytest.mark.parametrize("url,expected", [
    ("javascript:alert(1)", ""), ("data:text/html,x", ""), ("https://example.com/a.jpg", "https://example.com/a.jpg"),
    ("example.com/x", "https://example.com/x"), ('https://x.com/"onerror=', ""), ("", "")])
def test_safe_external_url(url, expected):
    assert security.safe_external_url(url) == expected


def test_broker_link_cannot_be_javascript(hosted_app):
    from tests.conftest import make_deal
    did = make_deal()
    c = hosted_app.test_client()
    login_owner(c)
    post(c, f"/deals/{did}", {"action": "save", "side": "buyer", "broker_file_url": "javascript:alert(1)"})
    assert sql("SELECT broker_file_url FROM deals WHERE id=?", (did,))[0]["broker_file_url"] == ""


@pytest.mark.parametrize("v,out", [("=HYPERLINK(\"x\")", "'=HYPERLINK(\"x\")"), ("@SUM(1)", "'@SUM(1)"),
                                   ("+19415550101", "+19415550101"), ("-12.5", "-12.5"), ("+cmd", "'+cmd"),
                                   ("Jane", "Jane"), (5, 5)])
def test_csv_cells_cannot_run_formulas(v, out):
    assert security.csv_safe(v) == out


def test_export_neutralizes_formulas(hosted_app):
    make_lead(first_name="=cmd|' /C calc'!A0")
    c = hosted_app.test_client()
    login_owner(c)
    body = c.get("/export.csv").data.decode()
    assert "'=cmd" in body
    assert "export.contacts" in audit_actions()


def test_backup_excludes_passwords(hosted_app):
    import zipfile
    from tests.conftest import make_user
    make_user("agent", "agent@example.com")
    c = hosted_app.test_client()
    login_owner(c)
    z = zipfile.ZipFile(io.BytesIO(c.get("/backup.zip").data))
    users = z.read("users.csv").decode()
    assert "agent@example.com" in users and "password" not in users and "scrypt" not in users
    settings = z.read("settings.csv").decode()
    assert "app_password" not in settings and "secret_key" not in settings and "smtp_pass" not in settings
    assert "backup.downloaded" in audit_actions()


def test_upload_must_be_csv(hosted_app):
    c = hosted_app.test_client()
    login_owner(c)
    r = post(c, "/import", {"file": (io.BytesIO(b"\x00\x01binary"), "x.csv")}, content_type="multipart/form-data")
    assert r.status_code == 302
    r = post(c, "/import", {"file": (io.BytesIO(b"a,b\n1,2\n"), "x.exe")}, content_type="multipart/form-data")
    assert r.status_code == 302


def test_errors_do_not_leak_details(hosted_app, monkeypatch):
    import phase4_money

    def broken(*a, **k):
        raise RuntimeError("secret internal detail")
    monkeypatch.setattr(phase4_money, "summary", broken)
    appmod.app.config["TESTING"] = False
    appmod.app.config["PROPAGATE_EXCEPTIONS"] = False
    try:
        c = hosted_app.test_client()
        login_owner(c)
        r = c.get("/money")
        assert r.status_code == 500 and b"secret internal detail" not in r.data and b"reference" in r.data
    finally:
        appmod.app.config["TESTING"] = True
        appmod.app.config["PROPAGATE_EXCEPTIONS"] = None
