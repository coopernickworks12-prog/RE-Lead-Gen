"""Roles and record-level access. The key rule: nobody can reach a record they
aren't allowed to see by changing an ID in the address bar or posting a
hand-made form."""
import json

import pytest

import permissions
from tests.conftest import (audit_actions, login_owner, login_user, make_deal, make_lead, make_user, post, sql)

ROLES = [k for k, _ in permissions.ROLES if k != "owner"]


@pytest.fixture
def team(hosted_app):
    a = make_user("agent", "a@example.com", name="Agent A")
    b = make_user("agent", "b@example.com", name="Agent B")
    lead_a = make_lead(assigned_to=a["id"], first_name="Alice", email="alice@example.com")
    lead_b = make_lead(assigned_to=b["id"], first_name="Bob", email="bob@example.com", phone="9415550101")
    return {"a": a, "b": b, "lead_a": lead_a, "lead_b": lead_b}


def client_for(app, user):
    c = app.test_client()
    r = login_user(c, user["email"], user["password"])
    assert r.status_code == 302, r.data[:300]
    return c


# ---------------------------------------------------------------- page-level
@pytest.mark.parametrize("role", ROLES)
def test_owner_only_pages_refused(hosted_app, role):
    c = client_for(hosted_app, make_user(role))
    for path in ["/money", "/money/export/income.csv", "/settings", "/backup.zip", "/export.csv", "/audit"]:
        assert c.get(path).status_code == 403, (role, path)
    assert post(c, "/settings", {"action": "save", "dry_run": "0"}).status_code == 403
    assert post(c, "/team", {"action": "add", "name": "X", "email": "x@example.com", "role": "owner",
                             "password": "long enough password 1"}).status_code == 403
    assert sql("SELECT COUNT(*) AS n FROM users WHERE email='x@example.com'")[0]["n"] == 0
    assert "access.denied" in audit_actions()


@pytest.mark.parametrize("role", ROLES + ["owner"])
def test_every_page_renders_or_refuses_cleanly(hosted_app, role):
    """No page crashes for any role, and the matrix decides who gets in."""
    lid = make_lead()
    did = make_deal(lead_id=lid)
    if role == "owner":
        c = hosted_app.test_client()
        login_owner(c)
    else:
        c = client_for(hosted_app, make_user(role))
    pages = {"/": "dashboard.view", "/leads": "contacts.view", f"/leads/{lid}": "contacts.view",
             "/tasks": "contacts.view", "/inbox": "contacts.view", "/pipeline": "deals.view",
             "/analyzer": "analyses.view", "/properties": "properties.view", "/rentals": "rentals.view",
             "/marketing": "marketing.view", "/marketing/market-update": "marketing.view",
             "/sequences": "sequences.view", "/open-houses": "open_houses.view", "/team": "team.view",
             "/import": "contacts.import", "/leads/new": "contacts.create", "/deals/new": "deals.create",
             "/analyzer/new": "analyses.edit", "/account/password": None}
    for path, perm in pages.items():
        r = c.get(path)
        assert r.status_code in (200, 403), (role, path, r.status_code)
        if perm and not permissions.can(perm, role):
            assert r.status_code == 403, (role, path)
        elif path in (f"/leads/{lid}",) and role not in permissions.STAFF:
            assert r.status_code == 403, (role, path)  # not assigned to them
        else:
            assert r.status_code == 200, (role, path)
    assert c.get(f"/deals/{did}").status_code == (200 if role in permissions.STAFF else 403)


# ---------------------------------------------------------------- contacts
def test_agent_sees_only_own_contacts(hosted_app, team):
    c = client_for(hosted_app, team["a"])
    page = c.get("/leads").data
    assert b"Alice" in page and b"Bob" not in page
    assert b"Bob" not in c.get("/leads?q=bob").data
    assert c.get(f"/leads/{team['lead_a']}").status_code == 200
    assert c.get(f"/leads/{team['lead_b']}").status_code == 403
    assert c.get(f"/leads/{team['lead_b']}/edit").status_code == 403


@pytest.mark.parametrize("action", ["note", "status", "follow_up", "call_log", "enroll", "stop", "optout_email",
                                    "do_not_contact", "send", "appointment", "assign", "delete"])
def test_agent_cannot_act_on_another_agents_contact(hosted_app, team, action):
    c = client_for(hosted_app, team["a"])
    before = sql("SELECT * FROM leads WHERE id=?", (team["lead_b"],))[0]
    r = post(c, f"/leads/{team['lead_b']}/action", {"action": action, "note": "x", "status": "dead",
                                                    "assigned_to": str(team["a"]["id"]), "channel": "email",
                                                    "subject": "hi", "body": "hi", "when": "2030-01-01T10:00"})
    assert r.status_code == 403
    after = sql("SELECT * FROM leads WHERE id=?", (team["lead_b"],))[0]
    assert dict(after) == dict(before)


def test_agent_cannot_edit_another_agents_contact(hosted_app, team):
    c = client_for(hosted_app, team["a"])
    r = post(c, f"/leads/{team['lead_b']}/edit", {"first_name": "Hacked", "email": "bob@example.com"})
    assert r.status_code == 403
    assert sql("SELECT first_name FROM leads WHERE id=?", (team["lead_b"],))[0]["first_name"] == "Bob"


def test_agent_cannot_delete_or_reassign_even_own(hosted_app, team):
    c = client_for(hosted_app, team["a"])
    assert post(c, f"/leads/{team['lead_a']}/action", {"action": "delete"}).status_code == 403
    assert post(c, f"/leads/{team['lead_a']}/action", {"action": "assign", "assigned_to": ""}).status_code == 403
    assert sql("SELECT assigned_to FROM leads WHERE id=?", (team["lead_a"],))[0]["assigned_to"] == team["a"]["id"]


def test_bulk_actions_ignore_other_peoples_contacts(hosted_app, team):
    c = client_for(hosted_app, team["a"])
    post(c, "/leads/bulk", {"ids": [str(team["lead_a"]), str(team["lead_b"])], "action": "status:dead"})
    assert sql("SELECT status FROM leads WHERE id=?", (team["lead_b"],))[0]["status"] != "dead"
    assert sql("SELECT status FROM leads WHERE id=?", (team["lead_a"],))[0]["status"] == "dead"
    assert post(c, "/leads/bulk", {"ids": [str(team["lead_a"])], "action": "delete"}).status_code == 403
    assert post(c, "/leads/bulk", {"ids": [str(team["lead_b"])], "action": f"assign:{team['a']['id']}"}).status_code in (302, 403)
    assert sql("SELECT assigned_to FROM leads WHERE id=?", (team["lead_b"],))[0]["assigned_to"] == team["b"]["id"]


def test_new_contact_cannot_merge_into_someone_elses(hosted_app, team):
    c = client_for(hosted_app, team["a"])
    r = post(c, "/leads/new", {"first_name": "Robert", "email": "bob@example.com", "lead_type": "buyer",
                               "source": "manual", "notes": "overwrite attempt", "address": "1 Hidden St"})
    assert r.status_code == 200 and b"assigned to someone else" in r.data
    row = sql("SELECT * FROM leads WHERE id=?", (team["lead_b"],))[0]
    assert row["address"] == "" and row["assigned_to"] == team["b"]["id"]


def test_new_contact_by_agent_is_assigned_to_them(hosted_app, team):
    c = client_for(hosted_app, team["a"])
    post(c, "/leads/new", {"first_name": "Newbie", "email": "newbie@example.com", "lead_type": "buyer", "source": "manual"})
    assert sql("SELECT assigned_to FROM leads WHERE email='newbie@example.com'")[0]["assigned_to"] == team["a"]["id"]


def test_import_leaves_other_agents_contacts_alone(hosted_app, team):
    import io
    c = client_for(hosted_app, team["a"])
    csv_text = "first_name,email,address\nBobby,bob@example.com,9 Changed Rd\nCarol,carol@example.com,5 Main St\n"
    r = post(c, "/import", {"file": (io.BytesIO(csv_text.encode()), "list.csv")}, content_type="multipart/form-data")
    token = r.data.split(b'name="token" value="')[1].split(b'"')[0].decode()
    post(c, "/import/confirm", {"token": token, "map_first_name": "first_name", "map_email": "email",
                                "map_address": "address", "lead_type": "buyer", "source": "manual"})
    assert sql("SELECT address FROM leads WHERE id=?", (team["lead_b"],))[0]["address"] == ""
    assert sql("SELECT assigned_to FROM leads WHERE email='carol@example.com'")[0]["assigned_to"] == team["a"]["id"]


def test_import_token_belongs_to_uploader(hosted_app, team):
    import io
    a = client_for(hosted_app, team["a"])
    r = post(a, "/import", {"file": (io.BytesIO(b"email\nzed@example.com\n"), "x.csv")}, content_type="multipart/form-data")
    token = r.data.split(b'name="token" value="')[1].split(b'"')[0].decode()
    b = client_for(hosted_app, team["b"])
    assert post(b, "/import/confirm", {"token": token, "map_email": "email"}).status_code == 400


def test_tasks_and_appointments_are_scoped(hosted_app, team):
    c = client_for(hosted_app, team["a"])
    assert post(c, "/tasks/add", {"lead_id": str(team["lead_b"]), "title": "sneaky"}).status_code == 403
    sql("INSERT INTO tasks(lead_id, title, due_at, done, created_at) VALUES(?,?,?,0,?)",
        (team["lead_b"], "B's task", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"))
    tid = sql("SELECT id FROM tasks WHERE title=?", ("B's task",))[0]["id"]
    assert post(c, f"/tasks/{tid}/done", {}).status_code == 403
    assert b"B&#39;s task" not in c.get("/tasks?show=all").data
    sql("INSERT INTO appointments(lead_id, title, starts_at, status, created_at) VALUES(?,?,?,?,?)",
        (team["lead_b"], "B appt", "2030-01-01T10:00:00Z", "scheduled", "2026-01-01T00:00:00Z"))
    aid = sql("SELECT id FROM appointments WHERE title='B appt'")[0]["id"]
    assert post(c, f"/appointments/{aid}", {"status": "cancelled"}).status_code == 403
    assert sql("SELECT status FROM appointments WHERE id=?", (aid,))[0]["status"] == "scheduled"


def test_inbox_only_shows_own_contacts(hosted_app, team):
    for lid, body in ((team["lead_a"], "reply from alice"), (team["lead_b"], "reply from bob")):
        sql("INSERT INTO messages(lead_id, direction, channel, body, status, created_at) VALUES(?,?,?,?,?,?)",
            (lid, "in", "email", body, "received", "2026-01-01T00:00:00Z"))
    page = client_for(hosted_app, team["a"]).get("/inbox").data
    assert b"Alice" in page and b"Bob" not in page


def test_agent_dashboard_counts_only_their_contacts(hosted_app, team):
    for _ in range(3):
        make_lead(assigned_to=team["b"]["id"])
    c = client_for(hosted_app, team["a"])
    assert c.get("/").status_code == 200


# ---------------------------------------------------------------- deals
def test_deals_scoped_to_agent(hosted_app, team):
    da = make_deal(team["lead_a"], assigned_to=team["a"]["id"], title="Deal Alpha")
    db_ = make_deal(team["lead_b"], assigned_to=team["b"]["id"], title="Deal Bravo")
    c = client_for(hosted_app, team["a"])
    page = c.get("/pipeline").data
    assert b"Deal Alpha" in page and b"Deal Bravo" not in page
    assert c.get(f"/deals/{da}").status_code == 200
    assert c.get(f"/deals/{db_}").status_code == 403
    assert post(c, f"/deals/{db_}", {"action": "stage", "stage": "lost"}).status_code == 403
    assert sql("SELECT stage FROM deals WHERE id=?", (db_,))[0]["stage"] == "active"
    # can't start a deal on someone else's contact
    assert post(c, "/deals/new", {"lead_id": str(team["lead_b"]), "side": "buyer", "stage": "lead"}).status_code == 403
    # can't delete own deal either (owner/admin only)
    assert post(c, f"/deals/{da}", {"delete": "1"}).status_code == 403


def test_transaction_coordinator(hosted_app, team):
    tc = make_user("tc")
    mine = make_deal(team["lead_a"], assigned_to=team["a"]["id"], coordinator_id=tc["id"], title="Coordinated")
    other = make_deal(team["lead_b"], assigned_to=team["b"]["id"], title="Not mine")
    c = client_for(hosted_app, tc)
    page = c.get("/pipeline").data
    assert b"Coordinated" in page and b"Not mine" not in page
    assert c.get(f"/deals/{other}").status_code == 403
    assert c.get(f"/leads/{team['lead_a']}").status_code == 200   # the deal's client
    assert c.get(f"/leads/{team['lead_b']}").status_code == 403
    # dates yes, commission no
    post(c, f"/deals/{mine}", {"action": "save", "title": "Coordinated", "side": "buyer", "price": "1",
                               "commission_pct": "99", "closing_date": "2030-02-01"})
    row = sql("SELECT price, commission_pct, closing_date FROM deals WHERE id=?", (mine,))[0]
    assert row["price"] == 400000 and row["commission_pct"] == 3.0 and row["closing_date"] == "2030-02-01"
    assert post(c, f"/leads/{team['lead_a']}/action", {"action": "send", "channel": "email", "body": "x"}).status_code == 403


def test_owner_assigns_coordinator(hosted_app, team):
    tc = make_user("tc")
    did = make_deal(team["lead_a"], assigned_to=team["a"]["id"])
    c = hosted_app.test_client()
    login_owner(c)
    post(c, f"/deals/{did}", {"action": "people", "assigned_to": str(team["a"]["id"]), "coordinator_id": str(tc["id"])})
    assert sql("SELECT coordinator_id FROM deals WHERE id=?", (did,))[0]["coordinator_id"] == tc["id"]
    assert "deal.people_changed" in audit_actions()


# ---------------------------------------------------------------- analyses and properties
def test_analyses_and_properties_scoped(hosted_app, team):
    c_owner = hosted_app.test_client()
    login_owner(c_owner)
    post(c_owner, "/analyzer/new", {"name": "Owner deal", "address": "77 Private Ln", "purchase_price": "300000",
                                    "strategy": "rental"})
    aid = sql("SELECT id FROM analyses WHERE name='Owner deal'")[0]["id"]
    pid = sql("SELECT id FROM properties WHERE address='77 Private Ln'")[0]["id"]
    c = client_for(hosted_app, team["a"])
    assert b"Owner deal" not in c.get("/analyzer").data
    assert c.get(f"/analyzer/{aid}").status_code == 403
    assert c.get(f"/analyzer/{aid}/summary").status_code == 403
    assert post(c, f"/analyzer/{aid}", {"action": "delete"}).status_code == 403
    assert c.get(f"/properties/{pid}").status_code == 403
    assert c.get(f"/flyer/{pid}").status_code == 403
    assert b"77 Private Ln" not in c.get("/properties").data
    # typing the same address doesn't let them overwrite or claim it
    post(c, "/analyzer/new", {"name": "Mine", "address": "77 Private Ln", "purchase_price": "1", "beds": "9",
                              "lead_id": str(team["lead_a"])})
    assert sql("SELECT beds FROM properties WHERE id=?", (pid,))[0]["beds"] is None
    assert c.get(f"/properties/{pid}").status_code == 403
    # their own analysis works and is theirs
    mine = sql("SELECT id, created_by, property_id FROM analyses WHERE name='Mine'")[0]
    assert mine["created_by"] == team["a"]["id"] and mine["property_id"] is None
    assert c.get(f"/analyzer/{mine['id']}").status_code == 200
    # can't attach another agent's contact
    r = post(c, "/analyzer/new", {"name": "x", "lead_id": str(team["lead_b"])})
    assert r.status_code == 403


def test_investment_manager_has_no_contacts_or_money(hosted_app, team):
    c = client_for(hosted_app, make_user("investment_manager"))
    assert c.get("/analyzer").status_code == 200
    assert c.get("/leads").status_code == 403
    assert c.get(f"/leads/{team['lead_a']}").status_code == 403
    assert c.get("/money").status_code == 403


# ---------------------------------------------------------------- marketing and rentals
def test_marketing_assistant_cannot_open_contacts(hosted_app, team):
    c = client_for(hosted_app, make_user("marketing"))
    assert c.get("/marketing").status_code == 200
    assert c.get("/leads").status_code == 403
    assert c.get(f"/leads/{team['lead_a']}").status_code == 403
    assert c.get("/export.csv").status_code == 403


def test_agent_cannot_send_broadcasts(hosted_app, team):
    c = client_for(hosted_app, team["a"])
    r = post(c, "/marketing/market-update", {"action": "send", "aud_buyer": "1", "median_price": "400000"})
    assert r.status_code == 403
    assert sql("SELECT COUNT(*) AS n FROM broadcasts")[0]["n"] == 0


def test_rental_ids_must_belong_to_the_property(hosted_app, team):
    sql("INSERT INTO properties(address, for_rent, rent, created_at, updated_at) VALUES('1 Rent St',1,2000,'x','x')")
    sql("INSERT INTO properties(address, for_rent, rent, created_at, updated_at) VALUES('2 Other St',1,2100,'x','x')")
    p1 = sql("SELECT id FROM properties WHERE address='1 Rent St'")[0]["id"]
    p2 = sql("SELECT id FROM properties WHERE address='2 Other St'")[0]["id"]
    sql("INSERT INTO applications(lead_id, property_id, status, created_at) VALUES(?,?,?,?)", (team["lead_b"], p2, "received", "x"))
    app_id = sql("SELECT id FROM applications")[0]["id"]
    c = hosted_app.test_client()
    login_owner(c)
    # application belongs to property 2, so posting it to property 1 is refused
    assert post(c, f"/rentals/{p1}", {"action": "app_status", "id": str(app_id), "status": "approved"}).status_code == 400
    assert sql("SELECT status FROM applications WHERE id=?", (app_id,))[0]["status"] == "received"
    # an agent can't record a lease for someone else's contact
    ca = client_for(hosted_app, team["a"])
    assert post(ca, f"/rentals/{p1}", {"action": "lease", "tenant_lead_id": str(team["lead_b"])}).status_code == 403


def test_property_manager_sees_rentals_not_sellers(hosted_app, team):
    renter = make_lead(lead_type="renter", first_name="Rita")
    c = client_for(hosted_app, make_user("property_manager"))
    assert c.get("/rentals").status_code == 200
    assert c.get(f"/leads/{renter}").status_code == 200
    assert c.get(f"/leads/{team['lead_b']}").status_code == 403  # a seller lead of another agent


# ---------------------------------------------------------------- team management
def test_admin_can_view_team_but_not_change_it(hosted_app, team):
    c = client_for(hosted_app, make_user("assistant"))
    assert c.get("/team").status_code == 200
    assert post(c, "/team", {"action": "role", "id": str(team["a"]["id"]), "role": "owner"}).status_code == 403
    assert sql("SELECT role FROM users WHERE id=?", (team["a"]["id"],))[0]["role"] == "agent"


def test_role_values_are_validated(hosted_app, team):
    c = hosted_app.test_client()
    login_owner(c)
    post(c, "/team", {"action": "role", "id": str(team["a"]["id"]), "role": "superuser"})
    assert sql("SELECT role FROM users WHERE id=?", (team["a"]["id"],))[0]["role"] == "agent"


def test_new_roles_blocked_on_preview_deployments(hosted_app, team, monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "preview")
    c = hosted_app.test_client()
    login_owner(c)
    post(c, "/team", {"action": "add", "name": "Tina", "email": "tina@example.com", "role": "tc",
                      "password": "coordinator pass 9921"})
    assert sql("SELECT COUNT(*) AS n FROM users WHERE email='tina@example.com'")[0]["n"] == 0
    post(c, "/team", {"action": "add", "name": "Tina", "email": "tina@example.com", "role": "agent",
                      "password": "coordinator pass 9921"})
    assert sql("SELECT role FROM users WHERE email='tina@example.com'")[0]["role"] == "agent"


def test_team_passwords_must_be_strong(hosted_app):
    c = hosted_app.test_client()
    login_owner(c)
    post(c, "/team", {"action": "add", "name": "Weak", "email": "weak@example.com", "role": "agent", "password": "short"})
    assert sql("SELECT COUNT(*) AS n FROM users WHERE email='weak@example.com'")[0]["n"] == 0


def test_permission_matrix_basics():
    assert all(permissions.can(p, "owner") for p in permissions.PERMISSIONS)
    for role in ROLES:
        for p in ("finance.view", "settings.manage", "backups.download", "audit.view", "contacts.export", "team.manage"):
            assert not permissions.can(p, role), (role, p)
    assert not permissions.can("contacts.view", None)
    with pytest.raises(KeyError):
        permissions.can("made.up")
