"""Phase 2: sidebar, dashboard, contact workspace, search, duplicates, lead
pipeline and lead scoring."""
import pytest

import core
import crm
import db
import scoring
from tests.conftest import (audit_actions, login_owner, login_user, make_deal, make_lead, make_user, post, sql)


@pytest.fixture
def owner(hosted_app):
    c = hosted_app.test_client()
    login_owner(c)
    return c


def as_user(app, u):
    c = app.test_client()
    assert login_user(c, u["email"], u["password"]).status_code == 302
    return c


# ---------------------------------------------------------------- navigation
def test_sidebar_only_lists_allowed_pages(hosted_app, owner):
    page = owner.get("/").data
    for label in (b"Financials", b"Settings", b"Activity log", b"Lead pipeline", b"Contacts"):
        assert label in page
    agent = as_user(hosted_app, make_user("agent"))
    page = agent.get("/").data
    assert b">Contacts<" in page and b">Lead pipeline<" in page
    for label in (b">Financials<", b">Settings<", b">Activity log<", b">Team<"):
        assert label not in page, label
    mkt = as_user(hosted_app, make_user("marketing"))
    page = mkt.get("/").data
    assert b">Marketing<" in page and b">Contacts<" not in page and b">Inbox<" not in page


# ---------------------------------------------------------------- dashboard
@pytest.mark.parametrize("rng", ["7d", "30d", "mtd", "90d", "ytd", "12m", "bogus"])
def test_dashboard_ranges(owner, rng):
    make_lead()
    assert owner.get(f"/?range={rng}").status_code == 200


def test_dashboard_labels_estimates(owner):
    make_deal(make_lead(), title="Open one")
    page = owner.get("/").data
    assert b"Commission pipeline" in page and b"estimate" in page and b"actual" in page


def test_priority_actions_and_scope(hosted_app, owner):
    a = make_user("agent", "pa@example.com")
    mine = make_lead(assigned_to=a["id"], first_name="Replier")
    other = make_lead(first_name="Ownerreplier")
    for lid in (mine, other):
        sql("UPDATE leads SET last_reply_at='2026-11-30T10:00:00Z', last_contacted_at=NULL WHERE id=?", (lid,))
    assert b"Ownerreplier" in owner.get("/").data
    page = as_user(hosted_app, a).get("/").data
    assert b"Replier" in page and b"Ownerreplier" not in page


def test_dashboard_widgets_saved_per_person(hosted_app, owner):
    post(owner, "/dashboard/widgets", {"w_kpis": "1"})
    page = owner.get("/").data
    assert b"<h2>Priority actions</h2>" not in page and b"Total contacts" in page
    agent = as_user(hosted_app, make_user("agent"))
    assert b"<h2>Priority actions</h2>" in agent.get("/").data  # someone else's choice doesn't affect them
    post(owner, "/dashboard/widgets", {"reset": "1"})
    assert b"<h2>Priority actions</h2>" in owner.get("/").data


# ---------------------------------------------------------------- contact workspace
def test_contact_timeline_shows_who_and_filters(hosted_app, owner):
    a = make_user("agent", "tl@example.com", name="Tina Lane")
    lid = make_lead(assigned_to=a["id"])
    post(owner, f"/leads/{lid}/action", {"action": "note", "note": "Owner note here"})
    ca = as_user(hosted_app, a)
    post(ca, f"/leads/{lid}/action", {"action": "call_log", "outcome": "No answer", "note": "Agent call"})
    page = ca.get(f"/leads/{lid}").data
    assert b"by Owner" in page and b"by Tina Lane" in page
    calls = ca.get(f"/leads/{lid}?t=call").data
    assert b"Agent call" in calls and b"Owner note here" not in calls


def test_contact_page_shows_score_reasons_and_consent(owner):
    lid = make_lead(source="referral", timeframe_months=2)
    page = owner.get(f"/leads/{lid}").data
    assert b"Why this score" in page and b"Came from a referral" in page and b"Wants to move within 3 months" in page
    assert b"Consent and opt-outs" in page and b"Real estate relationships" in page


# ---------------------------------------------------------------- search
def test_search_respects_permissions(hosted_app, owner):
    a = make_user("agent", "sa@example.com")
    b = make_user("agent", "sb@example.com")
    la = make_lead(assigned_to=a["id"], first_name="Zelda", last_name="Alpha")
    lb = make_lead(assigned_to=b["id"], first_name="Zelda", last_name="Bravo")
    did = make_deal(lb, assigned_to=b["id"], title="Bravo house")
    c = db.connect()
    core.log(c, lb, "note", "secret zebra note")
    c.commit()
    c.close()
    res = owner.get("/search?q=zelda").data
    assert b"Alpha" in res and b"Bravo" in res
    ca = as_user(hosted_app, a)
    res = ca.get("/search?q=zelda").data
    assert b"Alpha" in res and b"Bravo" not in res
    assert b"secret zebra" not in ca.get("/search?q=zebra").data
    assert b"Bravo house" not in ca.get(f"/search?q=%23{did}").data
    assert b"Bravo house" in owner.get(f"/search?q=%23{did}").data
    assert la


# ---------------------------------------------------------------- duplicates and merging
def test_duplicate_candidates_and_dismiss(owner):
    make_lead(first_name="Ann", last_name="Lee", email="ann1@example.com", city="Sarasota", zip="34236")
    make_lead(first_name="Ann", last_name="Lee", email="ann2@example.com", city="Sarasota", zip="34236")
    page = owner.get("/contacts/duplicates").data
    assert b"Possible" in page and b"ann1@example.com" in page
    ids = sorted(r["id"] for r in sql("SELECT id FROM leads WHERE last_name='Lee'"))
    post(owner, "/contacts/duplicates/dismiss", {"a": str(ids[0]), "b": str(ids[1])})
    assert b"ann1@example.com" not in owner.get("/contacts/duplicates").data


def test_same_phone_is_a_likely_duplicate(local_app):
    c = db.connect()
    for e in ("x1@example.com", "x2@example.com"):
        c.execute("INSERT INTO leads(first_name, email, phone, lead_type, source, status, created_at, updated_at) "
                  "VALUES('X', ?, '+19415550199', 'buyer', 'manual', 'new', 'x', 'x')", (e,))
    c.commit()
    pairs = crm.duplicate_candidates(c)
    c.close()
    assert pairs and pairs[0]["strength"] == "strong" and "same phone" in pairs[0]["why"]


def test_merge_keeps_opt_outs_and_history(owner):
    keep = make_lead(first_name="Keep", email="k@example.com", sms_consent="1")
    drop = make_lead(first_name="Drop", email="d@example.com", phone="9415550142", address="9 Merge Ln")
    sql("UPDATE leads SET opted_out_email=1, dnc=1, consent_text='Web form 2026: consent text' WHERE id=?", (drop,))
    sql("INSERT INTO messages(lead_id, direction, channel, body, status, created_at) VALUES(?,?,?,?,?,?)",
        (drop, "in", "email", "hello from drop", "received", "2026-01-01T00:00:00Z"))
    did = make_deal(drop)
    r = post(owner, "/contacts/merge", {"a": str(keep), "b": str(drop), "keep": str(keep), "pick_first_name": str(keep)})
    assert r.status_code == 302
    row = sql("SELECT * FROM leads WHERE id=?", (keep,))[0]
    assert row["first_name"] == "Keep" and row["phone"] == "+19415550142" and row["address"] == "9 Merge Ln"
    assert row["opted_out_email"] == 1 and row["dnc"] == 1  # opt-outs from the other record survive
    assert "consent text" in row["consent_text"]
    assert sql("SELECT COUNT(*) AS n FROM leads WHERE id=?", (drop,))[0]["n"] == 0
    assert sql("SELECT lead_id FROM messages WHERE body='hello from drop'")[0]["lead_id"] == keep
    assert sql("SELECT lead_id FROM deals WHERE id=?", (did,))[0]["lead_id"] == keep
    assert "contact.merged" in audit_actions()


def test_agents_cannot_merge(hosted_app):
    a = make_user("agent")
    l1, l2 = make_lead(assigned_to=a["id"]), make_lead(assigned_to=a["id"])
    c = as_user(hosted_app, a)
    assert c.get("/contacts/duplicates").status_code == 403
    assert post(c, "/contacts/merge", {"a": str(l1), "b": str(l2), "keep": str(l1)}).status_code == 403


# ---------------------------------------------------------------- lead pipeline
def test_move_stage_records_history(owner):
    lid = make_lead()
    post(owner, "/lead-pipeline/move", {"lead_id": str(lid), "stage": "qualified"})
    row = sql("SELECT pipeline_stage, pipeline_furthest FROM leads WHERE id=?", (lid,))[0]
    assert row["pipeline_stage"] == "qualified" and row["pipeline_furthest"] == 40
    assert sql("SELECT to_stage FROM lead_stage_history WHERE lead_id=?", (lid,))[0]["to_stage"] == "qualified"
    post(owner, "/lead-pipeline/move", {"lead_id": str(lid), "stage": "lost"})
    row = sql("SELECT pipeline_stage, pipeline_furthest FROM leads WHERE id=?", (lid,))[0]
    assert row["pipeline_stage"] == "lost" and row["pipeline_furthest"] == 40  # still counts as having reached qualified


def test_drag_and_drop_move_returns_json(owner):
    lid = make_lead()
    from tests.conftest import csrf
    tok = csrf(owner)
    r = owner.post("/lead-pipeline/move", data={"lead_id": str(lid), "stage": "engaged"},
                   headers={"X-Requested-With": "fetch", "X-CSRF-Token": tok})
    assert r.status_code == 200 and r.get_json()["moved"] is True


def test_agent_cannot_move_someone_elses_lead(hosted_app):
    a = make_user("agent")
    other = make_lead()
    c = as_user(hosted_app, a)
    assert post(c, "/lead-pipeline/move", {"lead_id": str(other), "stage": "lost"}).status_code == 403
    assert sql("SELECT pipeline_stage FROM leads WHERE id=?", (other,))[0]["pipeline_stage"] == "new_lead"
    assert post(c, "/lead-pipeline/quick", {"lead_id": str(other), "action": "note", "note": "x"}).status_code == 403


def test_status_changes_advance_the_pipeline_forward_only(local_app):
    lid = make_lead()
    c = db.connect()
    core.set_status(c, lid, "replied")
    assert c.execute("SELECT pipeline_stage FROM leads WHERE id=?", (lid,)).fetchone()[0] == "engaged"
    crm.move_stage(c, lid, "appointment_scheduled")
    core.set_status(c, lid, "contacting")  # an earlier status doesn't pull it back
    assert c.execute("SELECT pipeline_stage FROM leads WHERE id=?", (lid,)).fetchone()[0] == "appointment_scheduled"
    core.set_status(c, lid, "dead")
    assert c.execute("SELECT pipeline_stage FROM leads WHERE id=?", (lid,)).fetchone()[0] == "lost"
    core.set_status(c, lid, "hot")  # lost leads stay lost until someone moves them
    assert c.execute("SELECT pipeline_stage FROM leads WHERE id=?", (lid,)).fetchone()[0] == "lost"
    c.commit()
    c.close()


def test_pipeline_board_table_and_filters(hosted_app, owner):
    make_lead(first_name="Boardy", source="zillow")
    for q in ("", "?view=table", "?view=board&source=zillow", "?temp=hot", "?q=boardy", "?show_closed=1"):
        assert owner.get("/lead-pipeline" + q).status_code == 200
    assert b"Boardy" in owner.get("/lead-pipeline?q=boardy").data
    assert b"Boardy" not in owner.get("/lead-pipeline?source=referral").data


def test_quick_next_action_creates_task(owner):
    lid = make_lead()
    post(owner, "/lead-pipeline/quick", {"lead_id": str(lid), "action": "next", "date": "2030-01-05", "what": "Send comps", "task": "1"})
    row = sql("SELECT next_follow_up, next_action_note FROM leads WHERE id=?", (lid,))[0]
    assert row["next_follow_up"] == "2030-01-05" and row["next_action_note"] == "Send comps"
    assert sql("SELECT title FROM tasks WHERE lead_id=?", (lid,))[0]["title"] == "Send comps"


def test_owner_customizes_stages_without_touching_deals(hosted_app, owner):
    sid = sql("SELECT id FROM lead_stages WHERE key='engaged'")[0]["id"]
    form = {"action": "save"}
    for s in sql("SELECT * FROM lead_stages"):
        form[f"label_{s['id']}"] = s["label"]
        form[f"sort_{s['id']}"] = str(s["sort"])
        form[f"active_{s['id']}"] = "1"
    form[f"label_{sid}"] = "Talking"
    post(owner, "/lead-pipeline/stages", form)
    assert sql("SELECT label FROM lead_stages WHERE id=?", (sid,))[0]["label"] == "Talking"
    post(owner, "/lead-pipeline/stages", {"action": "add", "label": "Nurture", "after": "engaged"})
    assert sql("SELECT COUNT(*) AS n FROM lead_stages WHERE label='Nurture'")[0]["n"] == 1
    # a stage that still has leads can't be hidden
    lid = make_lead()
    post(owner, "/lead-pipeline/move", {"lead_id": str(lid), "stage": "engaged"})
    form.pop(f"active_{sid}")
    post(owner, "/lead-pipeline/stages", form)
    assert sql("SELECT active FROM lead_stages WHERE id=?", (sid,))[0]["active"] == 1
    agent = as_user(hosted_app, make_user("agent"))
    assert agent.get("/lead-pipeline/stages").status_code == 403


def test_conversion_counts(local_app):
    c = db.connect()
    ids = [make_lead() for _ in range(4)]
    for lid in ids[:2]:
        crm.move_stage(c, lid, "engaged")
    crm.move_stage(c, ids[0], "qualified")
    c.commit()
    conv = {x["key"]: x for x in crm.conversion(c)}
    assert conv["new_lead"]["reached"] == 4 and conv["engaged"]["reached"] == 2 and conv["qualified"]["reached"] == 1
    assert conv["qualified"]["rate"] == 50.0
    c.close()


# ---------------------------------------------------------------- scoring
def test_score_reasons_and_caps():
    lead = {"id": 1, "lead_type": "buyer", "source": "referral", "timeframe_months": 2, "preapproved": 1,
            "email": "a@b.co", "phone": "", "roles": ",buyer,", "status": "new"}
    score, reasons = scoring.explain(lead, {"appointments": 1})
    labels = [r[1] for r in reasons]
    assert "Came from a referral" in labels and "Booked an appointment" in labels
    assert score == sum(p for p, _ in reasons)
    assert scoring.explain({**lead, "has_agent": 1})[0] <= 10
    assert scoring.explain({**lead, "do_not_contact": 1})[0] == 0


def test_score_ignores_location_and_names():
    """No stand-ins for protected characteristics: name, city, ZIP and area don't move the score."""
    base = {"id": 1, "lead_type": "seller", "source": "manual", "email": "a@b.co", "roles": ",seller,", "status": "new",
            "address": "1 Main St", "area": "", "price_max": 400000}
    s1 = scoring.explain({**base, "first_name": "Ann", "last_name": "Smith", "city": "Sarasota", "zip": "34236"})[0]
    s2 = scoring.explain({**base, "first_name": "Mohammed", "last_name": "Nguyen", "city": "Bradenton", "zip": "34208"})[0]
    assert s1 == s2


def test_weights_are_configurable(hosted_app, owner):
    lid = make_lead(source="referral")
    before = sql("SELECT score FROM leads WHERE id=?", (lid,))[0]["score"]
    form = {k: str(v) for k, v in scoring.DEFAULT_WEIGHTS.items()}
    form["referral"] = "40"
    post(owner, "/settings/scoring", form)
    assert sql("SELECT score FROM leads WHERE id=?", (lid,))[0]["score"] == before + 28
    post(owner, "/settings/scoring", {"action": "reset"})
    assert sql("SELECT score FROM leads WHERE id=?", (lid,))[0]["score"] == before
    agent = as_user(hosted_app, make_user("agent"))
    assert post(agent, "/settings/scoring", form).status_code == 403


def test_rescore_all_matches_single_rescore(local_app):
    ids = [make_lead(source=s, timeframe_months=t) for s, t in (("referral", 2), ("expired", 8), ("website", None))]
    c = db.connect()
    sql("UPDATE leads SET score=0")
    core.rescore_all(c)
    batch = {r["id"]: r["score"] for r in c.execute("SELECT id, score FROM leads").fetchall()}
    for lid in ids:
        core.rescore(c, lid)
    single = {r["id"]: r["score"] for r in c.execute("SELECT id, score FROM leads").fetchall()}
    assert batch == single
    c.close()
