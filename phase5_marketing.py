"""Phase 5: marketing. Post/email/flyer templates, a content calendar, a monthly
market update you can email to your database, and a fair housing checker.

Every piece gets your brokerage's licensed name added (Florida advertising rule)
and is checked for risky fair housing wording.
"""
import datetime as dt
import re

from flask import abort, flash, g, redirect, render_template, request, url_for

import compliance
import core
import engine
import audit
import permissions
import security
from web import commit, local_today, now_iso, to_date

TEMPLATES = [
    {"key": "just_listed", "name": "Just listed", "kind": "Social post",
     "fields": ["address", "price", "beds_baths", "highlight"],
     "body": "JUST LISTED: {address}\n{beds_baths} · {price}\n\n{highlight}\n\nWant a private showing? Send me a message.\n\n{agent_name} | {brokerage}"},
    {"key": "just_sold", "name": "Just sold", "kind": "Social post",
     "fields": ["address", "highlight"],
     "body": "SOLD: {address}\n\n{highlight}\n\nThinking about what your home could sell for in today's market? I'm happy to run the numbers, no strings attached.\n\n{agent_name} | {brokerage}"},
    {"key": "open_house", "name": "Open house invite", "kind": "Social post",
     "fields": ["address", "date_time", "price", "highlight"],
     "body": "OPEN HOUSE: {date_time}\n{address} · {price}\n\n{highlight}\n\nStop by and say hi!\n\n{agent_name} | {brokerage}"},
    {"key": "home_value", "name": "What's your home worth?", "kind": "Social post",
     "fields": ["area"],
     "body": "Curious what your home is worth in {area} right now? Online estimates can be off by a lot because they can't see your updates or condition.\n\nI'll put together a free, no-obligation value report based on actual recent sales. Just send me a message.\n\n{agent_name} | {brokerage}"},
    {"key": "buyer_tip", "name": "Buyer tip: insurance first", "kind": "Social post",
     "fields": [],
     "body": "Buying in Florida? Get insurance quotes early. Premiums vary a lot from home to home, and roof age, wind mitigation features and the flood zone all matter. A quick quote during your inspection period can save you from surprises at closing.\n\nQuestions about buying? I'm here to help.\n\n{agent_name} | {brokerage}"},
    {"key": "investor_tip", "name": "Investor tip: the 70% rule", "kind": "Social post",
     "fields": [],
     "body": "Investor quick math: the 70% rule says a flip's max offer is about 70% of the after-repair value minus repairs.\n\nExample: $400,000 ARV, $50,000 repairs → max offer around $230,000.\n\nIt's a starting point, not the whole story. Want me to run the full numbers on a property you're watching?\n\n{agent_name} | {brokerage}"},
    {"key": "sphere_checkin", "name": "Sphere check-in email", "kind": "Email",
     "fields": [],
     "subject": "Quick hello",
     "body": "Hi {{first_name}},\n\nJust wanted to say hello and see how you're doing! If you or anyone you know has questions about buying, selling, renting or investing in real estate, I'm always happy to help.\n\n{agent_name}"},
    {"key": "new_agent", "name": "I'm officially licensed (announcement)", "kind": "Email",
     "fields": [],
     "subject": "Some exciting news",
     "body": "Hi {{first_name}},\n\nI wanted you to be one of the first to know: I'm now a licensed real estate agent with {brokerage}, serving Sarasota and Manatee counties.\n\nIf you ever have questions about buying, selling, renting or investing, or just want to know what your home is worth, I'd love to help. And if someone you know is thinking about a move, I'd be grateful for an introduction.\n\n{agent_name}"},
]
TEMPLATE_BY_KEY = {t["key"]: t for t in TEMPLATES}
FIELD_LABELS = {"address": "Property address", "price": "Price", "beds_baths": "Beds / baths (e.g. 3 bd · 2 ba)",
                "highlight": "One or two highlights", "date_time": "Date and time", "area": "Area / neighborhood"}
CHANNELS = [("instagram", "Instagram"), ("facebook", "Facebook"), ("linkedin", "LinkedIn"), ("email", "Email"),
            ("flyer", "Flyer / print"), ("video", "Video"), ("other", "Other")]
STATUSES = [("idea", "Idea"), ("draft", "Draft"), ("scheduled", "Scheduled"), ("posted", "Posted")]
AUDIENCES = [("sphere", "Sphere / friends"), ("past_client", "Past clients"), ("referral_partner", "Referral partners"),
             ("buyer", "Buyers"), ("seller", "Sellers"), ("investor", "Investors"), ("renter", "Renters"), ("landlord", "Landlords")]


def fill(text, values, s):
    vals = {"agent_name": s.get("agent_name") or "", "brokerage": s.get("brokerage") or "", **values}
    out = re.sub(r"(?<!\{)\{(\w+)\}(?!\})", lambda m: str(vals.get(m.group(1), "")) or f"[{m.group(1)}]", text)
    return out.replace("{{", "{").replace("}}", "}")


def ensure_brokerage(text, s):
    b = (s.get("brokerage") or "").strip()
    if b and b.lower() not in text.lower():
        text = text.rstrip() + f"\n\n{s.get('agent_name') or ''} | {b}".replace("\n\n | ", "\n\n")
    return text


def market_update_text(d, s):
    def money(v):
        return f"${v:,.0f}" if v else "—"
    chg = d.get("price_change")
    direction = "up" if (chg or 0) > 0 else "down" if (chg or 0) < 0 else "flat"
    lines = [
        f"Hi {{first_name}},",
        "",
        f"Here's a quick look at the {d['area']} housing market for {d['month']}:",
        "",
        f"• Median sale price: {money(d.get('median_price'))}" + (f" ({direction} {abs(chg):g}% from a year ago)" if chg is not None else ""),
        f"• Homes sold: {d.get('sold') or '—'}",
        f"• Median days on market: {d.get('dom') or '—'}",
        f"• Homes for sale: {d.get('inventory') or '—'}" + (f" (about {d['months_supply']:g} months of supply)" if d.get("months_supply") else ""),
    ]
    if d.get("rate"):
        lines.append(f"• Average 30-year mortgage rate: {d['rate']:g}%")
    if d.get("take"):
        lines += ["", f"My take: {d['take']}"]
    lines += ["", "If you're curious what this means for your home, or you're thinking about a move, just reply. I'm happy to help.",
              "", s.get("agent_name") or ""]
    if d.get("source"):
        lines += ["", f"Source: {d['source']}"]
    email = "\n".join(lines)
    post = (f"{d['area']} market update, {d['month']}\n\n"
            f"Median price: {money(d.get('median_price'))}" + (f" ({'+' if (chg or 0) > 0 else ''}{chg:g}% YoY)" if chg is not None else "") +
            f"\nHomes sold: {d.get('sold') or '—'}\nMedian days on market: {d.get('dom') or '—'}\n\n"
            + (f"{d['take']}\n\n" if d.get("take") else "") +
            "Want the details for your neighborhood? Send me a message.\n\n"
            + f"{s.get('agent_name') or ''} | {s.get('brokerage') or ''}")
    return email, post


def audience_query(conn, kinds):
    if not kinds:
        return []
    conds = " OR ".join(["lead_type=? OR roles LIKE ?"] * len(kinds))
    params = []
    for k in kinds:
        params += [k, f"%,{k},%"]
    return conn.execute(
        f"SELECT id FROM leads WHERE ({conds}) AND do_not_contact=0 AND opted_out_email=0 AND has_agent=0 AND email<>''",
        params,
    ).fetchall()


def init(app):
    app.jinja_env.globals.update(CONTENT_CHANNELS=CHANNELS, CONTENT_STATUSES=STATUSES)

    @app.route("/marketing", methods=["GET", "POST"])
    def marketing():
        result, flags, tpl = None, [], None
        key = request.values.get("t")
        if key in TEMPLATE_BY_KEY:
            tpl = TEMPLATE_BY_KEY[key]
        if request.method == "POST" and request.form.get("action") == "render" and tpl:
            vals = {f: request.form.get(f, "").strip() for f in tpl["fields"]}
            result = ensure_brokerage(fill(tpl["body"], vals, g.s), g.s)
            flags = compliance.fair_housing_flags(result)
        elif request.method == "POST" and request.form.get("action") == "calendar_add":
            title = request.form.get("title", "").strip() or "Untitled post"
            g.db.execute("INSERT INTO content_items(title, channel, body, scheduled_for, status, created_at) VALUES(?,?,?,?,?,?)",
                         (title, request.form.get("channel", "instagram"), ensure_brokerage(request.form.get("body", ""), g.s) if request.form.get("body") else "",
                          to_date(request.form.get("scheduled_for", "")), request.form.get("status", "idea"), now_iso()))
            commit()
            flash("Added to your content calendar.", "ok")
            return redirect(url_for("marketing") + "#calendar")
        elif request.method == "POST" and request.form.get("action") in ("calendar_status", "calendar_delete"):
            if not (request.form.get("id") or "").isdigit():
                abort(400)
            cid = int(request.form["id"])
            if request.form.get("action") == "calendar_status" and request.form.get("status") not in dict(STATUSES):
                abort(400)
            if request.form["action"] == "calendar_delete":
                g.db.execute("DELETE FROM content_items WHERE id=?", (cid,))
            else:
                g.db.execute("UPDATE content_items SET status=? WHERE id=?", (request.form.get("status"), cid))
            commit()
            return redirect(url_for("marketing") + "#calendar")
        today = local_today()
        month_start = today.replace(day=1)
        items = g.db.execute(
            "SELECT * FROM content_items WHERE scheduled_for IS NULL OR scheduled_for>=? ORDER BY scheduled_for IS NULL, scheduled_for, id",
            ((month_start - dt.timedelta(days=31)).isoformat(),),
        ).fetchall()
        broadcasts = g.db.execute(
            "SELECT b.*, (SELECT COUNT(*) FROM broadcast_recipients WHERE broadcast_id=b.id) AS total, "
            "(SELECT COUNT(*) FROM broadcast_recipients WHERE broadcast_id=b.id AND status IN ('sent','dry_run')) AS done, "
            "(SELECT COUNT(*) FROM broadcast_recipients WHERE broadcast_id=b.id AND status='pending') AS pending "
            "FROM broadcasts b ORDER BY b.id DESC LIMIT 10"
        ).fetchall()
        return render_template("marketing.html", templates=TEMPLATES, tpl=tpl, field_labels=FIELD_LABELS, result=result,
                               flags=flags, items=items, broadcasts=broadcasts, today=today.isoformat(), form=request.form)

    @app.route("/marketing/check", methods=["POST"])
    def fair_housing_check():
        text = request.form.get("text", "")
        flags = compliance.fair_housing_flags(text)
        return render_template("fh_check.html", text=text, flags=flags)

    @app.route("/marketing/market-update", methods=["GET", "POST"])
    def market_update():
        from web import to_dollars, to_float
        d = None
        email = post = None
        flags = []
        if request.method == "POST":
            f = request.form
            d = {"month": f.get("month", "").strip() or local_today().strftime("%B %Y"), "area": f.get("area", "").strip() or "Sarasota–Manatee",
                 "median_price": to_dollars(f.get("median_price")), "price_change": to_float(f.get("price_change")),
                 "sold": f.get("sold", "").strip(), "dom": f.get("dom", "").strip(), "inventory": f.get("inventory", "").strip(),
                 "months_supply": to_float(f.get("months_supply")), "rate": to_float(f.get("rate")),
                 "take": f.get("take", "").strip(), "source": f.get("source", "").strip()}
            email, post = market_update_text(d, g.s)
            subject = f.get("subject", "").strip() or f"{d['area']} market update: {d['month']}"
            flags = compliance.fair_housing_flags(email + "\n" + (d.get("take") or ""))
            if f.get("action") == "send":
                if not permissions.can("broadcasts.send"):
                    security.deny()
                kinds = [k for k, _ in AUDIENCES if f.get(f"aud_{k}")]
                if flags and not f.get("fh_reviewed"):
                    flash("Not sent. Review the fair housing warnings first, then tick “I've reviewed” and send again.", "error")
                elif not kinds:
                    flash("Pick at least one group to send to.", "error")
                else:
                    ids = audience_query(g.db, kinds)
                    cur = g.db.execute("INSERT INTO broadcasts(subject, body, audience, status, created_at) VALUES(?,?,?,?,?)",
                                       (subject, email, ",".join(kinds), "sending", now_iso()))
                    bid = cur.lastrowid
                    for r in ids:
                        g.db.execute("INSERT INTO broadcast_recipients(broadcast_id, lead_id, status) VALUES(?,?,'pending')", (bid, r["id"]))
                    audit.log("broadcast.queued", entity="broadcast", entity_id=bid,
                              detail=f"{len(ids)} recipients; groups {','.join(kinds)}")
                    commit()
                    n = engine.run_broadcasts(max_seconds=20)
                    left = g.db.execute("SELECT COUNT(*) FROM broadcast_recipients WHERE broadcast_id=? AND status='pending'", (bid,)).fetchone()[0]
                    msg = f"Queued for {len(ids)} contact(s); {n} {'previewed' if g.s.get('dry_run') == '1' else 'sent'} now."
                    if left:
                        msg += f" {left} more will go out automatically within your daily email limit" + ("" if compliance.outreach_allowed(g.s) else " once your license is active") + "."
                    flash(msg, "ok")
                    return redirect(url_for("marketing") + "#broadcasts")
        counts = {k: len(audience_query(g.db, [k])) for k, _ in AUDIENCES}
        return render_template("market_update.html", d=d, email=email, post=post, flags=flags, audiences=AUDIENCES,
                               counts=counts, form=request.form, month=local_today().strftime("%B %Y"))

    @app.route("/flyer/<int:pid>")
    def flyer(pid):
        p = core.get_property(g.db, pid)
        if not p:
            abort(404)
        if not permissions.can_see_property(g.db, pid):
            security.deny()
        highlights = [h.strip("•- ").strip() for h in (p.get("highlights") or "").splitlines() if h.strip()]
        flags = compliance.fair_housing_flags("\n".join(highlights) + "\n" + (p.get("notes") or ""))
        return render_template("flyer.html", p=p, highlights=highlights, flags=flags)
