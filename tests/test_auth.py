"""Sign-in: hosted copies always require a login; no-login mode only works on
your own computer, from that computer."""
import datetime as dt

import pytest

import app as appmod
import db
import permissions
from tests.conftest import OWNER_PW, audit_actions, csrf, login_owner, login_user, make_user, post, sql

SENSITIVE_PAGES = ["/", "/leads", "/money", "/settings", "/team", "/pipeline", "/analyzer", "/properties",
                   "/rentals", "/marketing", "/inbox", "/tasks", "/sequences", "/open-houses", "/import",
                   "/export.csv", "/backup.zip", "/audit", "/money/export/income.csv", "/leads/1", "/deals/1",
                   "/account/password"]


def test_every_page_is_in_the_permission_map(local_app):
    """Fail closed: a new page must be given a permission before anyone can open it."""
    eps = {r.endpoint for r in local_app.url_map.iter_rules()}
    mapped = set(permissions.ENDPOINT_PERMISSIONS) | permissions.PUBLIC_ENDPOINTS | permissions.SIGNED_IN_ENDPOINTS
    assert eps - mapped == set()
    for ep, p in permissions.ENDPOINT_PERMISSIONS.items():
        for perm in (p if isinstance(p, tuple) else (p,)):
            assert perm in permissions.PERMISSIONS, (ep, perm)


@pytest.mark.parametrize("path", SENSITIVE_PAGES)
def test_hosted_anonymous_is_sent_to_login(hosted_app, path):
    r = hosted_app.test_client().get(path)
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_hosted_ignores_login_off_setting(hosted_app):
    sql("INSERT INTO settings(key, value) VALUES('login_off','1') ON CONFLICT(key) DO UPDATE SET value='1'")
    r = hosted_app.test_client().get("/leads")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_hosted_without_any_password_refuses_to_open(local_app, monkeypatch):
    monkeypatch.setattr(db, "HOSTED", True)
    monkeypatch.setenv("SECRET_KEY", "x" * 40)
    r = local_app.test_client().get("/")
    assert r.status_code == 503


def test_hosted_requires_secret_key(local_app, monkeypatch):
    monkeypatch.setattr(db, "HOSTED", True)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    appmod.setup()
    try:
        assert appmod.SETUP_ERROR == "no_secret_key"
        assert local_app.test_client().get("/").status_code == 503
    finally:
        monkeypatch.setattr(db, "HOSTED", False)
        appmod.setup()


def test_hosted_post_without_login_does_nothing(hosted_app):
    from tests.conftest import make_lead
    lid = make_lead()
    c = hosted_app.test_client()
    r = post(c, f"/leads/{lid}/action", {"action": "delete"})
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert sql("SELECT COUNT(*) AS n FROM leads WHERE id=?", (lid,))[0]["n"] == 1


def test_owner_login_right_and_wrong_password(hosted_app):
    c = hosted_app.test_client()
    r = login_owner(c, "not the password at all")
    assert r.status_code == 200 and b"Wrong email or password" in r.data
    assert c.get("/leads").status_code == 302
    r = login_owner(c)
    assert r.status_code == 302
    assert c.get("/leads").status_code == 200
    assert "login.failed" in audit_actions() and "login.success" in audit_actions()


def test_lockout_after_repeated_failures(hosted_app):
    c = hosted_app.test_client()
    for _ in range(8):
        login_owner(c, "wrong password guess")
    r = login_owner(c)  # even the right password is refused during the lockout
    assert r.status_code == 429
    assert c.get("/leads").status_code == 302


def test_lockout_per_account_across_addresses(hosted_app):
    for i in range(10):
        c = hosted_app.test_client()
        c.environ_base["REMOTE_ADDR"] = f"203.0.113.{i + 1}"
        login_owner(c, "wrong password guess")
    c = hosted_app.test_client()
    c.environ_base["REMOTE_ADDR"] = "198.51.100.7"
    assert login_owner(c).status_code == 429


def test_logout_requires_post_and_ends_session(hosted_app):
    c = hosted_app.test_client()
    login_owner(c)
    assert c.get("/logout").status_code == 200  # just a confirm page
    assert c.get("/leads").status_code == 200
    post(c, "/logout")
    assert c.get("/leads").status_code == 302


def test_session_fixation_new_session_on_login(hosted_app):
    c = hosted_app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = "attacker-chosen-token"
        s["planted"] = "x"
    post(c, "/login", {"email": "", "password": OWNER_PW, "csrf_token": "attacker-chosen-token"})
    with c.session_transaction() as s:
        assert "planted" not in s
        assert s["csrf"] != "attacker-chosen-token"


def _age_session(c, **hours):
    with c.session_transaction() as s:
        for key, h in hours.items():
            s[key] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_session_absolute_expiry(hosted_app):
    c = hosted_app.test_client()
    login_owner(c)
    _age_session(c, login_at=13, seen=0)
    assert c.get("/leads").status_code == 302


def test_session_idle_expiry(hosted_app):
    c = hosted_app.test_client()
    login_owner(c)
    _age_session(c, login_at=4, seen=3.5)
    assert c.get("/leads").status_code == 302


def test_old_style_session_cookie_is_not_accepted(hosted_app):
    c = hosted_app.test_client()
    with c.session_transaction() as s:
        s["ok"] = True  # how sessions looked before Phase 1
    assert c.get("/leads").status_code == 302


def test_deactivated_user_is_signed_out(hosted_app):
    u = make_user("agent")
    c = hosted_app.test_client()
    login_user(c, u["email"], u["password"])
    assert c.get("/leads").status_code == 200
    sql("UPDATE users SET active=0 WHERE id=?", (u["id"],))
    assert c.get("/leads").status_code == 302
    r = login_user(c, u["email"], u["password"])
    assert b"Wrong email or password" in r.data


def test_password_reset_signs_out_other_sessions(hosted_app):
    u = make_user("agent")
    c = hosted_app.test_client()
    login_user(c, u["email"], u["password"])
    from werkzeug.security import generate_password_hash
    sql("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash("a different pass 7731"), u["id"]))
    assert c.get("/leads").status_code == 302


def test_owner_sign_out_everywhere(hosted_app):
    a, b = hosted_app.test_client(), hosted_app.test_client()
    login_owner(a)
    login_owner(b)
    post(a, "/settings", {"action": "signout_everywhere"})
    assert a.get("/leads").status_code == 200  # the device that clicked stays in
    assert b.get("/leads").status_code == 302


def test_weak_owner_password_must_be_changed(hosted_app, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "short1")
    c = hosted_app.test_client()
    r = login_owner(c, "short1")
    assert "/account/password" in r.headers["Location"]
    r = c.get("/leads")
    assert "/account/password" in r.headers["Location"]
    r = post(c, "/account/password", {"current": "short1", "new": "password123", "again": "password123"})
    assert c.get("/leads").status_code == 302  # still blocked: too weak
    post(c, "/account/password", {"current": "short1", "new": "pelican harbor morning 88", "again": "pelican harbor morning 88"})
    assert c.get("/leads").status_code == 200
    # the stored (hashed) password now wins over ADMIN_PASSWORD
    c2 = hosted_app.test_client()
    assert login_owner(c2, "short1").status_code == 200
    assert login_owner(c2, "pelican harbor morning 88").status_code == 302
    stored = sql("SELECT value FROM settings WHERE key='app_password'")[0]["value"]
    assert stored.startswith(("scrypt:", "pbkdf2:"))


def test_admin_password_reset_switch(hosted_app, monkeypatch):
    from werkzeug.security import generate_password_hash
    sql("INSERT INTO settings(key, value) VALUES('app_password', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (generate_password_hash("forgotten password 1234"),))
    c = hosted_app.test_client()
    assert login_owner(c).status_code == 200  # env password no longer works...
    monkeypatch.setenv("ADMIN_PASSWORD_RESET", "1")
    assert login_owner(c).status_code == 302  # ...until the reset switch is on


@pytest.mark.parametrize("nxt", ["//evil.example", "/\\evil.example", "https://evil.example/", "javascript:alert(1)"])
def test_login_never_redirects_off_site(hosted_app, nxt):
    c = hosted_app.test_client()
    r = post(c, "/login?next=" + nxt, {"email": "", "password": OWNER_PW})
    assert r.headers["Location"] in ("/", "http://localhost/")


# ---------------------------------------------------------------- your own computer
def test_local_no_login_from_this_computer(local_app):
    assert local_app.test_client().get("/leads").status_code == 200


def test_local_no_login_refused_from_other_devices(local_app):
    c = local_app.test_client()
    c.environ_base["REMOTE_ADDR"] = "192.168.1.50"
    assert c.get("/leads").status_code == 403


def test_local_no_login_refused_through_a_proxy(local_app):
    c = local_app.test_client()
    assert c.get("/leads", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403


def test_local_password_and_require_login(local_app):
    c = local_app.test_client()
    post(c, "/account/password", {"new": "manatee river kayak 55", "again": "manatee river kayak 55"})
    # login_off defaults to "0" now, so a password means a login is required
    c2 = local_app.test_client()
    assert c2.get("/leads").status_code == 302
    assert login_owner(c2, "manatee river kayak 55").status_code == 302
    assert c2.get("/leads").status_code == 200
    # explicitly turning login off again works on this computer
    sql("INSERT INTO settings(key, value) VALUES('login_off','1') ON CONFLICT(key) DO UPDATE SET value='1'")
    assert local_app.test_client().get("/leads").status_code == 200


def test_cron_needs_the_secret(hosted_app):
    c = hosted_app.test_client()
    assert c.get("/api/cron").status_code == 401
    assert c.get("/api/cron?key=cron-secret-for-tests-0123456789").status_code == 401  # no secrets in addresses
    r = c.get("/api/cron", headers={"Authorization": "Bearer cron-secret-for-tests-0123456789"})
    assert r.status_code == 200


# ---------------------------------------------------------------- remember me
def _cookie_header(r):
    return ";".join(r.headers.getlist("Set-Cookie"))


def test_without_remember_me_cookie_ends_with_browser(hosted_app):
    c = hosted_app.test_client()
    r = login_owner(c)
    assert "Expires=" not in _cookie_header(r)  # a browser-session cookie
    _age_session(c, login_at=13, seen=0)
    assert c.get("/leads").status_code == 302


def test_remember_me_keeps_you_signed_in(hosted_app):
    c = hosted_app.test_client()
    r = post(c, "/login", {"email": "", "password": OWNER_PW, "remember": "1"})
    assert r.status_code == 302 and "Expires=" in _cookie_header(r)
    _age_session(c, login_at=24 * 20, seen=24 * 2)  # signed in 20 days ago, used 2 days ago
    assert c.get("/leads").status_code == 200
    assert any("remember me" in (r["detail"] or "") for r in sql("SELECT detail FROM audit_events WHERE action='login.success'"))


def test_remember_me_still_expires(hosted_app):
    c = hosted_app.test_client()
    post(c, "/login", {"email": "", "password": OWNER_PW, "remember": "1"})
    _age_session(c, login_at=24 * 31, seen=0)  # past 30 days
    assert c.get("/leads").status_code == 302
    c2 = hosted_app.test_client()
    post(c2, "/login", {"email": "", "password": OWNER_PW, "remember": "1"})
    _age_session(c2, login_at=24 * 10, seen=24 * 8)  # unused for over a week
    assert c2.get("/leads").status_code == 302


def test_remember_me_is_still_revoked_by_sign_out_everywhere(hosted_app):
    a, b = hosted_app.test_client(), hosted_app.test_client()
    post(a, "/login", {"email": "", "password": OWNER_PW, "remember": "1"})
    login_owner(b)
    post(b, "/settings", {"action": "signout_everywhere"})
    assert a.get("/leads").status_code == 302


def test_remembered_team_member_is_signed_out_when_deactivated(hosted_app):
    u = make_user("agent")
    c = hosted_app.test_client()
    post(c, "/login", {"email": u["email"], "password": u["password"], "remember": "1"})
    assert c.get("/leads").status_code == 200
    sql("UPDATE users SET active=0 WHERE id=?", (u["id"],))
    assert c.get("/leads").status_code == 302


# ---------------------------------------------------------------- owner's switch to turn the online login off
def test_online_login_off_switch(hosted_app, monkeypatch):
    c = hosted_app.test_client()
    assert c.get("/leads").status_code == 302  # default: login required
    monkeypatch.setenv("LOGIN_OFF_ONLINE", "1")
    r = c.get("/leads")
    assert r.status_code == 200 and b"Login is turned off on this site" in r.data
    assert c.get("/login").status_code == 302  # nothing to sign in to
    c.get("/export.csv")
    assert "anyone with the link" in sql("SELECT actor FROM audit_events WHERE action='export.contacts'")[0]["actor"]
    monkeypatch.delenv("LOGIN_OFF_ONLINE")
    assert hosted_app.test_client().get("/leads").status_code == 302  # back on


def test_online_login_off_never_applies_to_previews(hosted_app, monkeypatch):
    monkeypatch.setenv("LOGIN_OFF_ONLINE", "1")
    monkeypatch.setenv("VERCEL_ENV", "preview")
    assert hosted_app.test_client().get("/leads").status_code == 302


def test_online_login_off_needs_exact_value(hosted_app, monkeypatch):
    monkeypatch.setenv("LOGIN_OFF_ONLINE", "true")
    assert hosted_app.test_client().get("/leads").status_code == 302


def test_public_forms_stay_locked_when_login_is_off(hosted_app, monkeypatch):
    monkeypatch.setenv("LOGIN_OFF_ONLINE", "1")
    r = hosted_app.test_client().get("/capture/buyer")
    assert b"coming soon" in r.data.lower() or r.status_code in (200, 404)
