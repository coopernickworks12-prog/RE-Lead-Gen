"""Investor deal math: long-term rental, fix-and-flip, and BRRRR.

Everything here is a plain function of the inputs so it's easy to check by
hand. These are estimates for comparing deals, not a guarantee of returns.
"""

# (key, label, default, unit, group, help)
FIELDS = [
    # Purchase
    ("purchase_price", "Purchase price", 300000, "$", "Purchase", ""),
    ("closing_costs", "Closing costs (buying)", 9000, "$", "Purchase", "Title, lender fees, prepaids. Often 2–4% of price."),
    ("repairs", "Repairs / rehab", 40000, "$", "Purchase", ""),
    ("arv", "After-repair value (ARV)", 400000, "$", "Purchase", "What it should sell or appraise for once fixed up."),
    # Financing
    ("down_payment_pct", "Down payment", 25, "%", "Financing", "100% = all cash."),
    ("interest_rate", "Interest rate", 7.5, "%", "Financing", ""),
    ("loan_years", "Loan term", 30, "years", "Financing", ""),
    ("loan_points_pct", "Loan points", 0, "%", "Financing", "Upfront lender fee as % of the loan (common with hard money)."),
    # Income
    ("rent", "Monthly rent", 2600, "$", "Income", ""),
    ("other_income", "Other monthly income", 0, "$", "Income", "Laundry, parking, storage."),
    ("vacancy_pct", "Vacancy", 6, "% of rent", "Income", ""),
    # Expenses
    ("taxes", "Property taxes", 5400, "$/year", "Expenses", "Check the county property appraiser. Taxes often reset after a sale in Florida."),
    ("insurance", "Homeowner's insurance", 3600, "$/year", "Expenses", "Florida premiums vary a lot. Get a real quote (wind mitigation and 4-point inspections can lower it)."),
    ("flood", "Flood insurance", 0, "$/year", "Expenses", "Required by lenders in some flood zones; check the FEMA flood map."),
    ("hoa", "HOA / condo fees", 0, "$/month", "Expenses", ""),
    ("utilities", "Utilities you pay", 0, "$/month", "Expenses", ""),
    ("management_pct", "Property management", 10, "% of rent", "Expenses", "0% if you'll self-manage."),
    ("maintenance_pct", "Maintenance", 5, "% of rent", "Expenses", ""),
    ("capex_pct", "Capital reserves (roof, AC…)", 5, "% of rent", "Expenses", ""),
    # Flip
    ("holding_months", "Months to fix and sell", 6, "months", "Flip", ""),
    ("selling_costs_pct", "Selling costs", 8, "% of ARV", "Flip", "Commissions, seller closing costs, concessions."),
    # BRRRR refinance
    ("refi_ltv_pct", "Refinance loan-to-value", 75, "% of ARV", "BRRRR refinance", ""),
    ("refi_rate", "Refinance interest rate", 7.25, "%", "BRRRR refinance", ""),
    ("refi_years", "Refinance term", 30, "years", "BRRRR refinance", ""),
    ("refi_closing_costs", "Refinance closing costs", 6000, "$", "BRRRR refinance", ""),
]
DEFAULTS = {k: d for k, _, d, _, _, _ in FIELDS}
GROUPS = ["Purchase", "Financing", "Income", "Expenses", "Flip", "BRRRR refinance"]


def _num(v, default=0.0):
    try:
        if v is None or str(v).strip() == "":
            return float(default)
        return float(str(v).replace(",", "").replace("$", "").replace("%", "").strip())
    except ValueError:
        return float(default)


def clean_inputs(raw):
    return {k: _num(raw.get(k), DEFAULTS[k]) for k in DEFAULTS}


def monthly_payment(principal, annual_rate_pct, years):
    """Standard fixed-rate mortgage payment (principal + interest)."""
    if principal <= 0:
        return 0.0
    n = int(round(years * 12))
    if n <= 0:
        return 0.0
    r = annual_rate_pct / 100 / 12
    if r == 0:
        return principal / n
    return principal * r / (1 - (1 + r) ** -n)


def loan_balance(principal, annual_rate_pct, years, months_paid):
    if principal <= 0:
        return 0.0
    r = annual_rate_pct / 100 / 12
    pmt = monthly_payment(principal, annual_rate_pct, years)
    if r == 0:
        return max(0.0, principal - pmt * months_paid)
    return max(0.0, principal * (1 + r) ** months_paid - pmt * ((1 + r) ** months_paid - 1) / r)


def _pct(a, b):
    return (a / b * 100) if b else None


def analyze(raw):
    i = clean_inputs(raw)
    price, repairs, arv = i["purchase_price"], i["repairs"], i["arv"]
    down_pct = min(max(i["down_payment_pct"], 0), 100)
    loan = price * (1 - down_pct / 100)
    down = price - loan
    points = loan * i["loan_points_pct"] / 100
    pi = monthly_payment(loan, i["interest_rate"], i["loan_years"])

    rent = i["rent"]
    gross = rent + i["other_income"]
    vacancy = rent * i["vacancy_pct"] / 100
    effective = gross - vacancy
    fixed_monthly = i["taxes"] / 12 + i["insurance"] / 12 + i["flood"] / 12 + i["hoa"] + i["utilities"]
    variable_monthly = rent * (i["management_pct"] + i["maintenance_pct"] + i["capex_pct"]) / 100
    opex = fixed_monthly + variable_monthly
    noi_monthly = effective - opex
    noi = noi_monthly * 12
    cash_in = down + i["closing_costs"] + repairs + points

    # --- Long-term rental (buy, fix, rent; keep the original loan)
    cf = noi_monthly - pi
    rental = {
        "loan_amount": loan,
        "down_payment": down,
        "monthly_pi": pi,
        "gross_income": gross,
        "vacancy": vacancy,
        "effective_income": effective,
        "operating_expenses": opex,
        "noi_annual": noi,
        "cash_flow_monthly": cf,
        "cash_flow_annual": cf * 12,
        "total_cash_invested": cash_in,
        "cash_on_cash_pct": _pct(cf * 12, cash_in),
        "cap_rate_pct": _pct(noi, price),
        "cap_rate_all_in_pct": _pct(noi, price + repairs),
        "dscr": (noi / (pi * 12)) if pi else None,
        "one_percent_rule": rent >= 0.01 * (price + repairs),
    }

    # --- 70% rule and flip
    mao = arv * 0.70 - repairs
    months = max(i["holding_months"], 0)
    holding = months * (pi + fixed_monthly)
    selling = arv * i["selling_costs_pct"] / 100
    payoff = loan_balance(loan, i["interest_rate"], i["loan_years"], months)
    flip_cash = down + i["closing_costs"] + repairs + points + holding
    # Sale pays selling costs and the remaining loan; whatever is left, minus
    # the cash you put in, is profit (principal paid down comes back to you).
    total_cost = flip_cash + payoff + selling
    profit = arv - total_cost
    flip = {
        "max_offer_70": mao,
        "passes_70": price <= mao,
        "over_by": price - mao,
        "holding_costs": holding,
        "selling_costs": selling,
        "loan_payoff": payoff,
        "total_cost": total_cost,
        "profit": profit,
        "cash_needed": flip_cash,
        "roi_pct": _pct(profit, flip_cash),
        "annualized_roi_pct": (_pct(profit, flip_cash) * 12 / months) if flip_cash and months else None,
        "margin_pct": _pct(profit, arv),
    }

    # --- BRRRR: buy, rehab, rent, refinance (at ARV), repeat
    refi_loan = arv * i["refi_ltv_pct"] / 100
    refi_pi = monthly_payment(refi_loan, i["refi_rate"], i["refi_years"])
    balance_at_refi = loan_balance(loan, i["interest_rate"], i["loan_years"], months)
    cash_out = refi_loan - balance_at_refi - i["refi_closing_costs"]
    cash_left = cash_in + holding - cash_out
    post_cf = noi_monthly - refi_pi
    brrrr = {
        "refi_loan": refi_loan,
        "refi_monthly_pi": refi_pi,
        "payoff_old_loan": balance_at_refi,
        "cash_out": cash_out,
        "cash_left_in_deal": cash_left,
        "all_cash_back": cash_left <= 0,
        "cash_flow_monthly": post_cf,
        "cash_on_cash_pct": None if cash_left <= 0 else _pct(post_cf * 12, cash_left),
        "dscr": (noi / (refi_pi * 12)) if refi_pi else None,
        # "Works" if the refinance returns most of your cash and it still cash-flows.
        "passes": post_cf > 0 and cash_left <= 0.25 * (cash_in + holding),
    }
    return {"inputs": i, "rental": rental, "flip": flip, "brrrr": brrrr}
