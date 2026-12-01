"""The same key checks on Postgres (what the hosted copy uses). Skipped unless
TEST_DATABASE_URL is set."""
import io

import permissions
from tests.conftest import (audit_actions, login_owner, login_user, make_deal, make_lead, make_user, post, sql)

PAGES = ["/", "/leads", "/tasks", "/inbox", "/pipeline", "/analyzer", "/properties", "/rentals", "/marketing",
         "/marketing/market-update", "/sequences", "/open-houses", "/team", "/import", "/leads/new", "/deals/new",
         "/analyzer/new", "/money", "/settings", "/audit", "/account/password",
         # phase 2
         "/?range=ytd", "/lead-pipeline", "/lead-pipeline?view=table", "/search?q=pe", "/contacts/duplicates",
         "/settings/scoring", "/lead-pipeline/stages", "/leads/1", "/leads/1?t=email"]


def test_pages_for_every_role_on_postgres(pg_app):
    lid = make_lead()
    make_deal(lead_id=lid)
    for role, _ in permissions.ROLES:
        c = pg_app.test_client()
        if role == "owner":
            assert login_owner(c).status_code == 302
        else:
            u = make_user(role)
            assert login_user(c, u["email"], u["password"]).status_code == 302
        for path in PAGES:
            r = c.get(path)
            assert r.status_code in (200, 403), (role, path, r.status_code)


def test_scoping_and_writes_on_postgres(pg_app):
    a = make_user("agent", "a@example.com")
    b = make_user("agent", "b@example.com")
    la = make_lead(assigned_to=a["id"], first_name="Alice")
    lb = make_lead(assigned_to=b["id"], first_name="Bob")
    db_ = make_deal(lb, assigned_to=b["id"], title="Bravo")
    c = pg_app.test_client()
    login_user(c, a["email"], a["password"])
    assert b"Bob" not in c.get("/leads").data
    assert c.get(f"/leads/{lb}").status_code == 403
    assert c.get(f"/deals/{db_}").status_code == 403
    assert post(c, f"/leads/{lb}/action", {"action": "note", "note": "x"}).status_code == 403
    # writes that return new ids work on Postgres
    post(c, "/analyzer/new", {"name": "PG analysis", "address": "5 Gulf Dr", "purchase_price": "250000", "lead_id": str(la)})
    row = sql("SELECT created_by, property_id FROM analyses WHERE name='PG analysis'")[0]
    assert row["created_by"] == a["id"] and row["property_id"]
    assert sql("SELECT created_by FROM properties WHERE id=?", (row["property_id"],))[0]["created_by"] == a["id"]
    r = post(c, "/import", {"file": (io.BytesIO(b"email\nnew@example.com\n"), "x.csv")}, content_type="multipart/form-data")
    token = r.data.split(b'name="token" value="')[1].split(b'"')[0].decode()
    post(c, "/import/confirm", {"token": token, "map_email": "email", "lead_type": "buyer", "source": "manual"})
    assert sql("SELECT assigned_to FROM leads WHERE email='new@example.com'")[0]["assigned_to"] == a["id"]
    assert "access.denied" in audit_actions() and "contacts.imported" in audit_actions()


def test_hosted_postgres_requires_login(pg_app):
    sql("INSERT INTO settings(key, value) VALUES('login_off','1') ON CONFLICT(key) DO UPDATE SET value='1'")
    r = pg_app.test_client().get("/leads")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_phase2_on_postgres(pg_app):
    import crm, db as dbm
    from tests.conftest import post
    c = pg_app.test_client()
    login_owner(c)
    a, b = make_lead(first_name="Pg", email="pg1@example.com", phone="9415550777"), make_lead(first_name="Pg2", email="pg2@example.com")
    post(c, "/lead-pipeline/move", {"lead_id": str(a), "stage": "qualified"})
    assert sql("SELECT pipeline_stage FROM leads WHERE id=?", (a,))[0]["pipeline_stage"] == "qualified"
    sql("UPDATE leads SET phone='+19415550777' WHERE id=?", (b,))
    conn = dbm.connect()
    assert any(p["strength"] == "strong" for p in crm.duplicate_candidates(conn))
    conn.close()
    assert post(c, "/contacts/merge", {"a": str(a), "b": str(b), "keep": str(a)}).status_code == 302
    assert sql("SELECT COUNT(*) AS n FROM leads WHERE id=?", (b,))[0]["n"] == 0
    post(c, "/dashboard/widgets", {"w_kpis": "1"})
    assert c.get("/").status_code == 200
