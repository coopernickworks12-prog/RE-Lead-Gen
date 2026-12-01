"""Sidebar navigation and small UI helpers. The menu only lists pages the
signed-in person is allowed to open (the server still checks every page)."""
from flask import g, request

import permissions

# section, label, endpoint, permission, icon, other endpoints that count as "here"
NAV = [
    ("Workspace", [
        ("Dashboard", "dashboard", "dashboard.view", "home", []),
        ("Contacts", "leads", "contacts.view", "users", ["lead_detail", "lead_edit", "lead_new", "duplicates", "merge_contacts"]),
        ("Lead pipeline", "lead_pipeline", "contacts.view", "columns", []),
        ("Open houses", "open_houses", "open_houses.view", "target", ["open_house_detail"]),
        ("Import contacts", "import_leads", "contacts.import", "upload", ["import_confirm"]),
        ("Inbox", "inbox", "contacts.view", "inbox", []),
        ("Follow-up sequences", "sequences", "sequences.view", "repeat", ["sequence_edit"]),
        ("Tasks", "tasks", "contacts.view", "check", []),
    ]),
    ("Transactions", [
        ("Deal pipeline", "pipeline", "deals.view", "briefcase", ["deal_new", "deal_detail"]),
        ("Properties", "properties", "properties.view", "building", ["property_detail", "flyer"]),
        ("Deal analyzer", "analyzer_list", "analyses.view", "calculator", ["analyzer_new", "analyzer_edit", "analyzer_summary"]),
        ("Rentals", "rentals", "rentals.view", "key", ["rental_detail"]),
    ]),
    ("Business", [
        ("Financials", "money", "finance.view", "dollar", []),
        ("Marketing", "marketing", "marketing.view", "megaphone", ["market_update", "fair_housing_check"]),
        ("Team", "team", "team.view", "team", []),
    ]),
    ("System", [
        ("Settings", "settings", "settings.manage", "settings", ["score_settings", "lead_stages"]),
        ("Activity log", "audit_log", "audit.view", "shield", []),
    ]),
]

ICONS = {  # 24x24 stroke icons
    "home": "M3 10.5 12 3l9 7.5V21h-6v-6H9v6H3z",
    "users": "M16 19v-1a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v1M9 10a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM22 19v-1a4 4 0 0 0-3-3.9M16 3.1a3.5 3.5 0 0 1 0 6.8",
    "columns": "M4 4h4v16H4zM10 4h4v10h-4zM16 4h4v13h-4z",
    "target": "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM12 12h.01",
    "upload": "M12 16V4M7 9l5-5 5 5M4 20h16",
    "inbox": "M3 13h5l2 3h4l2-3h5M5 5h14l2 8v6H3v-6z",
    "repeat": "M17 2l4 4-4 4M3 11V9a3 3 0 0 1 3-3h15M7 22l-4-4 4-4M21 13v2a3 3 0 0 1-3 3H3",
    "check": "M9 11l3 3 8-8M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11",
    "briefcase": "M3 7h18v13H3zM8 7V4h8v3M3 13h18",
    "building": "M4 21V4h11v17M15 9h5v12M8 8h3M8 12h3M8 16h3M2 21h20",
    "calculator": "M5 2h14v20H5zM8 6h8v4H8zM8 14h.01M12 14h.01M16 14h.01M8 18h.01M12 18h.01M16 18h.01",
    "key": "M15 7a4 4 0 1 1-3.5 6L4 20.5V17h3v-3h3l1.5-1.5A4 4 0 0 1 15 7zM16 7h.01",
    "dollar": "M12 2v20M17 6H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6",
    "megaphone": "M3 11v2a1 1 0 0 0 1 1h3l6 5V5L7 10H4a1 1 0 0 0-1 1zM17 8a5 5 0 0 1 0 8",
    "team": "M17 20v-1a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v1M10 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM21 20v-1a3 3 0 0 0-2-2.8",
    "settings": "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z",
    "shield": "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z",
    "search": "M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM21 21l-4.35-4.35",
    "menu": "M3 6h18M3 12h18M3 18h18",
    "chevrons": "M11 17l-5-5 5-5M18 17l-5-5 5-5",
    "logout": "M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9",
    "lock": "M5 11h14v10H5zM8 11V7a4 4 0 0 1 8 0v4",
    "plus": "M12 5v14M5 12h14",
    "phone": "M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1.9.4 1.8.7 2.7a2 2 0 0 1-.5 2.1L8.1 9.8a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.4c.9.3 1.8.6 2.7.7a2 2 0 0 1 1.7 2z",
    "mail": "M3 5h18v14H3zM3 6l9 7 9-7",
    "message": "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z",
    "note": "M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9zM14 3v6h6M8 13h8M8 17h5",
    "calendar": "M4 5h16v16H4zM16 3v4M8 3v4M4 10h16",
    "flag": "M4 22V4M4 4h13l-2 4 2 4H4",
}


def icon(name, size=18, cls="ico"):
    from markupsafe import Markup
    d = ICONS.get(name, "")
    return Markup(f'<svg class="{cls}" width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
                  f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="{d}"/></svg>')


def nav_for_current_user():
    ep = request.endpoint or ""
    out = []
    for section, items in NAV:
        visible = []
        for label, endpoint, perm, ico, also in items:
            if permissions.can(perm):
                visible.append({"label": label, "endpoint": endpoint, "icon": ico,
                                "active": ep == endpoint or ep in also})
        if visible:
            out.append({"section": section, "items": visible})
    return out


def badges(conn):
    """Counts shown next to menu items."""
    if not permissions.can("contacts.view"):
        return {}
    sc, sp = permissions.contact_scope("l")
    waiting = conn.execute(f"SELECT COUNT(*) FROM leads l WHERE last_reply_at IS NOT NULL AND "
                           f"(last_contacted_at IS NULL OR last_contacted_at<last_reply_at) AND do_not_contact=0 {sc}", sp).fetchone()[0]
    return {"inbox": waiting}


def init(app):
    app.jinja_env.globals["icon"] = icon

    @app.context_processor
    def _nav_ctx():
        if not hasattr(g, "db") or not permissions.current_role():
            return {"nav": [], "nav_badges": {}}
        try:
            b = badges(g.db)
        except Exception:  # noqa: BLE001
            b = {}
        return {"nav": nav_for_current_user(), "nav_badges": b}
