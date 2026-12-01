"""Phase 4: money. Commissions by deal, other income, expenses, mileage, a tax
set-aside on every check, and income goals vs. actual.

Not tax advice: share the exports with a tax professional.
"""
import csv
import datetime as dt
import io

from flask import Response, abort, flash, g, redirect, render_template, request, url_for

from phase3_pipeline import commission
from util import now_utc, tz_of
import audit
import security
from web import commit, local_today, now_iso, to_cents, to_date, to_float

EXPENSE_CATEGORIES = [
    "MLS & Realtor dues", "License & education", "E&O insurance", "Brokerage fees", "Marketing & ads",
    "Signs, lockboxes & supplies", "Photography & staging", "Software & subscriptions", "Phone & internet",
    "Client gifts", "Meals (business)", "Office", "Vehicle (not mileage)", "Professional services", "Other",
]

# IRS standard business mileage rates (dollars per mile) by start date.
# Sources: IRS Notice 2026-10 (72.5¢ from Jan 1, 2026); IRS Announcement 2026-11 (76¢ from Jul 1, 2026).
# Add next year's rate here when the IRS announces it, or set your own in Settings → Money.
IRS_RATES = [
    ("2025-01-01", 0.70),
    ("2026-01-01", 0.725),
    ("2026-07-01", 0.76),
]


def irs_rate(date_str, override=""):
    try:
        if override and float(override) > 0:
            return float(override)
    except ValueError:
        pass
    rate = IRS_RATES[0][1]
    for start, r in IRS_RATES:
        if date_str >= start:
            rate = r
    return rate


def year_bounds(year):
    return f"{year}-01-01", f"{year}-12-31"


def summary(conn, s, year):
    start, end = year_bounds(year)
    tax_pct = to_float(s.get("tax_set_aside_pct")) or 0
    deals = []
    for r in conn.execute(
        "SELECT d.*, l.first_name, l.last_name, p.address FROM deals d LEFT JOIN leads l ON l.id=d.lead_id "
        "LEFT JOIN properties p ON p.id=d.property_id WHERE d.status='closed' ORDER BY COALESCE(d.closing_date, substr(d.closed_at,1,10)) DESC"
    ).fetchall():
        d = dict(r)
        when = (d.get("closing_date") or (d.get("closed_at") or "")[:10])
        if not (start <= when <= end):
            continue
        d["when"] = when
        d["c"] = commission(d)
        d["set_aside"] = d["c"]["net"] * tax_pct / 100
        deals.append(d)
    incomes = [dict(r) for r in conn.execute("SELECT * FROM incomes WHERE date>=? AND date<=? ORDER BY date DESC", (start, end)).fetchall()]
    expenses = [dict(r) for r in conn.execute("SELECT * FROM expenses WHERE date>=? AND date<=? ORDER BY date DESC", (start, end)).fetchall()]
    miles = [dict(r) for r in conn.execute("SELECT * FROM mileage WHERE date>=? AND date<=? ORDER BY date DESC", (start, end)).fetchall()]
    for m in miles:
        m["miles"] = (m["miles_tenths"] or 0) / 10
        m["rate"] = irs_rate(m["date"], s.get("mileage_rate"))
        m["deduction"] = m["miles"] * m["rate"]
    commissions = sum(d["c"]["net"] for d in deals)
    other = sum(i["amount_cents"] for i in incomes) / 100
    exp_total = sum(e["amount_cents"] for e in expenses) / 100
    mile_total = sum(m["deduction"] for m in miles)
    income_total = commissions + other
    by_cat = {}
    for e in expenses:
        by_cat[e["category"]] = by_cat.get(e["category"], 0) + e["amount_cents"] / 100
    monthly = []
    for m in range(1, 13):
        key = f"{year}-{m:02d}"
        inc = sum(d["c"]["net"] for d in deals if d["when"].startswith(key)) + sum(i["amount_cents"] for i in incomes if i["date"].startswith(key)) / 100
        monthly.append({"month": dt.date(year, m, 1).strftime("%b"), "income": inc})
    goal = to_float(s.get("income_goal")) or 0
    today = now_utc().astimezone(tz_of(s)).date()
    year_frac = 1.0 if today.year > year else ((today - dt.date(year, 1, 1)).days + 1) / 365 if today.year == year else 0
    return {
        "deals": deals, "incomes": incomes, "expenses": expenses, "miles": miles,
        "commissions": commissions, "other": other, "income_total": income_total,
        "expenses_total": exp_total, "mileage_total": mile_total, "miles_total": sum(m["miles"] for m in miles),
        "profit": income_total - exp_total - mile_total,
        "set_aside": income_total * tax_pct / 100, "tax_pct": tax_pct,
        "by_cat": sorted(by_cat.items(), key=lambda x: -x[1]), "monthly": monthly,
        "goal": goal, "goal_pct": (income_total / goal * 100) if goal else None,
        "on_pace": goal * year_frac, "year": year,
        "pending": sum(commission(dict(r))["net"] for r in conn.execute("SELECT * FROM deals WHERE status='open' AND stage='under_contract'").fetchall()),
    }


def init(app):
    @app.route("/money", methods=["GET", "POST"])
    def money():
        if request.method == "POST":
            f = request.form
            a = f.get("action")
            date = to_date(f.get("date", "")) or local_today().isoformat()
            if a == "expense":
                cents = to_cents(f.get("amount"))
                if not cents:
                    flash("Enter an amount.", "error")
                else:
                    cat = f.get("category") if f.get("category") in EXPENSE_CATEGORIES else "Other"
                    g.db.execute("INSERT INTO expenses(date, category, vendor, amount_cents, notes, created_at) VALUES(?,?,?,?,?,?)",
                                 (date, cat, f.get("vendor", ""), cents, f.get("notes", ""), now_iso()))
                    flash("Expense saved.", "ok")
            elif a == "income":
                cents = to_cents(f.get("amount"))
                if not cents:
                    flash("Enter an amount.", "error")
                else:
                    g.db.execute("INSERT INTO incomes(date, source, amount_cents, notes, created_at) VALUES(?,?,?,?,?)",
                                 (date, f.get("source", ""), cents, f.get("notes", ""), now_iso()))
                    flash("Income saved.", "ok")
            elif a == "mileage":
                miles = to_float(f.get("miles"))
                if not miles:
                    flash("Enter the miles.", "error")
                else:
                    g.db.execute("INSERT INTO mileage(date, miles_tenths, purpose, created_at) VALUES(?,?,?,?)",
                                 (date, int(round(miles * 10)), f.get("purpose", ""), now_iso()))
                    flash("Trip saved.", "ok")
            elif a in ("del_expense", "del_income", "del_mileage"):
                table = {"del_expense": "expenses", "del_income": "incomes", "del_mileage": "mileage"}[a]
                if not (f.get("id") or "").isdigit():
                    abort(400)
                row = g.db.execute(f"SELECT * FROM {table} WHERE id=?", (int(f["id"]),)).fetchone()
                if row:
                    # keep a copy of what was deleted, so the books stay traceable
                    snap = {k: row[k] for k in row.keys() if k in ("date", "category", "vendor", "source", "amount_cents",
                                                                  "miles_tenths", "purpose", "notes")}
                    audit.log(f"finance.{table}_deleted", entity=table, entity_id=row["id"], detail=str(snap))
                    g.db.execute(f"DELETE FROM {table} WHERE id=?", (row["id"],))
            commit()
            return redirect(url_for("money", year=request.args.get("year")) + (f"#{a.replace('del_', '')}" if a else ""))
        year = int(request.args.get("year") or local_today().year)
        return render_template("money.html", m=summary(g.db, g.s, year), categories=EXPENSE_CATEGORIES,
                               today=local_today().isoformat(), irs_now=irs_rate(local_today().isoformat(), g.s.get("mileage_rate")))

    @app.route("/money/export/<kind>.csv")
    def money_export(kind):
        try:
            year = int(request.args.get("year") or local_today().year)
        except ValueError:
            abort(400)
        m = summary(g.db, g.s, year)
        buf = io.StringIO()

        class _SafeWriter:
            def __init__(self, inner):
                self.inner = inner

            def writerow(self, row):
                self.inner.writerow([security.csv_safe(v) for v in row])

        w = _SafeWriter(csv.writer(buf))
        if kind == "expenses":
            w.writerow(["date", "category", "vendor", "amount", "notes"])
            for e in m["expenses"]:
                w.writerow([e["date"], e["category"], e["vendor"], f"{e['amount_cents'] / 100:.2f}", e["notes"]])
        elif kind == "mileage":
            w.writerow(["date", "miles", "purpose", "irs_rate", "deduction"])
            for x in m["miles"]:
                w.writerow([x["date"], f"{x['miles']:.1f}", x["purpose"], x["rate"], f"{x['deduction']:.2f}"])
        elif kind == "income":
            w.writerow(["date", "source", "gross_commission", "referral_fee", "your_split", "fees", "net", "tax_set_aside"])
            for d in m["deals"]:
                label = d.get("title") or d.get("address") or f"Deal {d['id']}"
                w.writerow([d["when"], label, f"{d['c']['gross']:.2f}", f"{d['c']['referral']:.2f}", f"{d['c']['share']:.2f}",
                            d.get("fees") or 0, f"{d['c']['net']:.2f}", f"{d['set_aside']:.2f}"])
            for i in m["incomes"]:
                w.writerow([i["date"], i["source"], "", "", "", "", f"{i['amount_cents'] / 100:.2f}", ""])
        else:
            abort(404)
        audit.log("export.finance", detail=f"{kind} {year}")
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={kind}-{year}.csv"})
