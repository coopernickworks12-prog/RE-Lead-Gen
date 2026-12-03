"""Turn lead-notification emails (Zillow, Realtor.com, Homes.com, Facebook)
into contacts.

How it's used: a Gmail filter puts portal lead emails under a label (default
"Leads"). Every few minutes the checker reads new messages in that label
(read-only: nothing is marked read, moved or deleted), parses each one, and
hands the result to speed.intake(), which creates the contact, starts the
right follow-up and alerts you. Each email is only ever processed once.

Portals change their email layouts now and then. Each parser looks for the
portal's usual wording first and then falls back to generic "Name: / Email: /
Phone:" fields. Settings → Speed to lead has a "test a lead email" box: paste
any lead email there to see exactly what would be picked up.
"""
import email
import html as html_lib
import imaplib
import re
from email.policy import default as default_policy
from email.utils import parseaddr

from util import normalize_phone

PORTALS = {
    "zillow": ("zillow.com", "zillowgroup.com", "trulia.com", "hotpads.com", "zillowmail.com"),
    "realtor": ("realtor.com", "move.com", "moveinc.com", "realtormail.com"),
    "homes": ("homes.com", "costar.com", "homesmail.com"),
    "facebook": ("facebookmail.com", "facebook.com", "fb.com", "meta.com", "metamail.com"),
}
PORTAL_NAMES = {"zillow": "Zillow", "realtor": "Realtor.com", "homes": "Homes.com", "facebook": "Facebook"}
PORTAL_DOMAINS = {d for ds in PORTALS.values() for d in ds}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}")
ADDRESS_RE = re.compile(r"\b\d{1,6}\s+[A-Za-z0-9.' -]+?\s(?:St|Street|Ave|Avenue|Rd|Road|Dr|Drive|Ln|Lane|Ct|Court|Blvd|Boulevard|"
                        r"Way|Pl|Place|Cir|Circle|Ter|Terrace|Pkwy|Parkway|Hwy|Trl|Trail|Loop|Run|Cv|Cove)\b\.?"
                        r"(?:[,\s]+(?:(?:Apt|Unit|#)\s*\w+[,\s]+)?[A-Za-z .'-]+,\s*[A-Z]{2}(?:\s+\d{5})?)?", re.I)
SELLER_WORDS = ("home value", "home's value", "what's my home worth", "whats my home worth", "sell my", "selling my",
                "thinking of selling", "seller lead", "valuation", "home estimate", "list my home", "listing appointment")
RENTER_WORDS = ("rental", "for rent", "rent this", "lease", "apartment", "renter")


# ---------------------------------------------------------------- reading an email
def _html_to_text(h):
    h = re.sub(r"(?is)<(script|style).*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>|</h\d>", "\n", h)
    h = re.sub(r"(?i)</td>", " ", h)
    h = re.sub(r"<[^>]+>", "", h)
    return html_lib.unescape(h)


def body_text(msg):
    """Plain text of an email (falls back to the HTML part)."""
    plain = html = ""
    for part in (msg.walk() if msg.is_multipart() else [msg]):
        ctype = part.get_content_type()
        if part.get_content_disposition() == "attachment":
            continue
        try:
            content = part.get_content()
        except Exception:  # noqa: BLE001
            payload = part.get_payload(decode=True) or b""
            content = payload.decode("utf-8", "replace")
        if ctype == "text/plain" and not plain:
            plain = content
        elif ctype == "text/html" and not html:
            html = content
    text = plain if plain.strip() else _html_to_text(html)
    text = text.replace("\r", "")
    return re.sub(r"[ \t\xa0]+", " ", re.sub(r"\n{3,}", "\n\n", text)).strip()


def _domain(addr):
    return addr.rsplit("@", 1)[-1].lower() if "@" in (addr or "") else ""


def _is_portal(addr):
    d = _domain(addr)
    return any(d == p or d.endswith("." + p) for p in PORTAL_DOMAINS)


def detect_source(from_addr, subject, text):
    """Which portal sent it. Also works for emails you forwarded to yourself."""
    hay = f"{from_addr}\n{subject}\n{text[:4000]}".lower()
    d = _domain(from_addr)
    for key, domains in PORTALS.items():
        if any(d == x or d.endswith("." + x) for x in domains):
            return key
    for key, domains in PORTALS.items():  # forwarded: "From: Zillow <...@zillow.com>" in the body
        if any(f"@{x}" in hay or f".{x}" in hay for x in domains):
            return key
    for key, words in (("zillow", ("zillow",)), ("realtor", ("realtor.com",)), ("homes", ("homes.com",)),
                       ("facebook", ("facebook lead", "lead ads", "leads center", "meta business"))):
        if any(w in hay for w in words):
            return key
    return None


# ---------------------------------------------------------------- generic field finder
LABELS = {
    "name": r"(?:full\s+name|name|contact\s+name|buyer\s+name|lead\s+name|contact)",
    "first_name": r"first\s+name",
    "last_name": r"last\s+name",
    "email": r"(?:e-?mail(?:\s+address)?)",
    "phone": r"(?:phone(?:\s+number)?|mobile|cell|tel(?:ephone)?)",
    "message": r"(?:message|comments?|note|inquiry|question|their\s+message)",
    "address": r"(?:property(?:\s+address)?|listing(?:\s+address)?|address|home|regarding|re)",
    "price": r"(?:list(?:ing)?\s+price|price|budget|price\s+range)",
    "timeframe": r"(?:timeframe|time\s*frame|move\s+timeline|when|timeline)",
    "financing": r"(?:financing|pre-?approved|pre-?qualified|mortgage)",
}


def labeled(text, key):
    m = re.search(rf"(?im)^\s*{LABELS[key]}\s*[:\-–]\s*(.+?)\s*$", text)
    return m.group(1).strip() if m else ""


def labeled_block(text, key):
    """A label whose value can run over several lines (messages)."""
    m = re.search(rf"(?ims)^\s*{LABELS[key]}\s*[:\-–]\s*(.+?)(?:\n\s*\n|\n\s*[A-Z][A-Za-z ]{{1,25}}:|\Z)", text)
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


def _clean_name(n):
    n = re.sub(r"<[^>]*>|\(.*?\)|\S+@\S+", "", n or "").strip(" ,.-\"'")
    n = re.sub(r"\s+", " ", n)
    if not n or len(n) > 60 or any(ch.isdigit() for ch in n):
        return ""
    low = n.lower()
    if low in ("no reply", "noreply", "lead", "new lead") or low.startswith(("your ", "you ", "a ", "the ")):
        return ""
    if any(w in low for w in ("zillow", "realtor", "homes.com", "facebook", "meta ", "trulia", "hotpads", "premier agent")):
        return ""
    return n


def _split_name(full):
    parts = _clean_name(full).split()
    if not parts:
        return "", ""
    return parts[0].title() if parts[0].islower() else parts[0], " ".join(parts[1:])


def _guess_type(source, subject, text):
    hay = f"{subject}\n{text}".lower()
    if any(w in hay for w in SELLER_WORDS):
        return "seller"
    if any(w in hay for w in RENTER_WORDS) and "for sale" not in hay:
        return "renter"
    return "buyer"


def _price(v):
    m = re.search(r"\$?\s*([\d,]{5,})", v or "")
    if not m:
        m = re.search(r"\$\s*([\d.]+)\s*[kK]", v or "")
        return str(int(float(m.group(1)) * 1000)) if m else ""
    return m.group(1).replace(",", "")


# ---------------------------------------------------------------- subject patterns per portal
SUBJECT_PATTERNS = {
    "zillow": [r"new (?:zillow )?lead:?\s*(?P<name>[^-–|]+?)(?:\s+(?:is|wants|about|for)\b|$)",
               r"^(?P<name>.+?) (?:is (?:requesting|interested)|wants to|has a question|requested a tour)",
               r"(?:inquiry|tour request) from (?P<name>.+?)(?: about| for|$)"],
    "realtor": [r"new (?:realtor\.com )?lead(?: from)?:?\s*(?P<name>.+?)(?: about| for| -|$)",
                r"^(?P<name>.+?) (?:is interested|sent you|wants|requested)"],
    "homes": [r"new (?:homes\.com )?lead(?: from)?:?\s*(?P<name>.+?)(?: about| for| -|$)",
              r"^(?P<name>.+?) (?:is interested|sent|wants|requested)"],
    "facebook": [r"new lead(?: from)?:?\s*(?P<name>.+?)(?: on | via | -|$)"],
}


def parse(msg, own_emails=()):
    """Parse one lead email. Returns a dict (see keys below) or None if it doesn't
    look like a lead email at all."""
    from_addr = parseaddr(str(msg.get("From", "")))[1].lower()
    reply_to = parseaddr(str(msg.get("Reply-To", "")))[1].lower()
    subject = re.sub(r"^\s*((fwd?|fw|re)\s*:\s*)+", "", str(msg.get("Subject", "")), flags=re.I).strip()
    text = body_text(msg)
    source = detect_source(from_addr, subject, text)
    if not source:
        return None
    own = {e.lower() for e in own_emails if e}
    out = {"source": source, "portal": PORTAL_NAMES[source], "subject": subject, "message_id": str(msg.get("Message-ID", "")).strip(),
           "first_name": "", "last_name": "", "email": "", "phone": "", "address": "", "notes": "", "price_max": "",
           "lead_type": _guess_type(source, subject, text), "needs_attention": ""}
    # name
    first, last = labeled(text, "first_name"), labeled(text, "last_name")
    if first:
        out["first_name"], out["last_name"] = _clean_name(first), _clean_name(last)
    else:
        name = labeled(text, "name")
        if not _clean_name(name):
            for pat in SUBJECT_PATTERNS.get(source, []):
                m = re.search(pat, subject, re.I)
                if m and _clean_name(m.group("name")):
                    name = m.group("name")
                    break
        out["first_name"], out["last_name"] = _split_name(name)
    # email: labeled, then Reply-To (portals put the lead there), then any non-portal address
    candidates = [labeled(text, "email"), reply_to, *EMAIL_RE.findall(text)]
    for c in candidates:
        m = EMAIL_RE.search(c or "")
        if m and not _is_portal(m.group(0)) and m.group(0).lower() not in own and "noreply" not in m.group(0).lower():
            out["email"] = m.group(0).lower()
            break
    # phone
    for c in (labeled(text, "phone"), text):
        m = PHONE_RE.search(c or "")
        if m and normalize_phone(m.group(0)):
            out["phone"] = normalize_phone(m.group(0))
            break
    # property
    addr = labeled(text, "address")
    m = ADDRESS_RE.search(addr) or ADDRESS_RE.search(subject) or ADDRESS_RE.search(text)
    if m:
        out["address"] = m.group(0).strip(" ,.")
    out["price_max"] = _price(labeled(text, "price"))
    message = labeled_block(text, "message")
    bits = [f"From {PORTAL_NAMES[source]}: {subject}"]
    if message:
        bits.append(f"Their message: {message[:1000]}")
    if out["address"]:
        bits.append(f"Property: {out['address']}")
    tf, fin = labeled(text, "timeframe"), labeled(text, "financing")
    if tf:
        bits.append(f"Timeframe: {tf[:100]}")
    if fin:
        bits.append(f"Financing: {fin[:100]}")
        if re.search(r"\b(yes|pre-?approved|cash)\b", fin, re.I) and not re.search(r"\bnot\b|\bno\b", fin, re.I):
            out["preapproved"] = "1"
    out["notes"] = "\n".join(bits)
    if not (out["email"] or out["phone"]):
        out["needs_attention"] = (f"No email or phone in this {PORTAL_NAMES[source]} email. "
                                  + ("Facebook often leaves details out: open Meta's Leads Center, or send Facebook leads "
                                     "to the lead webhook with Zapier." if source == "facebook" else "Open it in your inbox."))
    return out


def to_lead_data(p):
    """Fields for core.upsert_lead from a parse() result."""
    d = {k: p[k] for k in ("first_name", "last_name", "email", "phone", "notes", "lead_type") if p.get(k)}
    d["source"] = p["source"]
    d["inbound"] = "1"
    if p.get("address"):
        if p["lead_type"] in ("seller", "landlord"):
            d["address"] = p["address"]
        else:
            d["area"] = p["address"]
    if p.get("price_max") and p["lead_type"] in ("buyer", "renter", "investor"):
        d["price_max"] = p["price_max"]
    if p.get("preapproved"):
        d["preapproved"] = "1"
    return d


# ---------------------------------------------------------------- reading the inbox label
def _imap_creds(s):
    return (s.get("imap_user") or s.get("smtp_user"), s.get("imap_pass") or s.get("smtp_pass"),
            s.get("imap_host"), int(s.get("imap_port") or 993))


def fetch_new(s, seen_ids, since, limit=25):
    """New messages in the lead label (read-only). Returns [(message_id, EmailMessage)]."""
    user, pw, host, port = _imap_creds(s)
    if not (user and pw and host):
        return []
    folder = (s.get("lead_email_folder") or "Leads").replace('"', "")
    M = imaplib.IMAP4_SSL(host, port, timeout=20)
    out = []
    try:
        M.login(user, pw)
        typ, _ = M.select(f'"{folder}"', readonly=True)
        if typ != "OK":
            raise RuntimeError(f'Couldn\'t open the "{folder}" label/folder in your mailbox')
        typ, data = M.search(None, f'(SINCE "{since.strftime("%d-%b-%Y")}")')
        ids = data[0].split()[-200:] if data and data[0] else []
        for num in reversed(ids):
            typ, hdr = M.fetch(num, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            if not hdr or not isinstance(hdr[0], tuple):
                continue
            mid = str(email.message_from_bytes(hdr[0][1], policy=default_policy).get("Message-ID", "")).strip() or f"imap-{folder}-{num.decode()}"
            if mid in seen_ids:
                continue
            typ, full = M.fetch(num, "(BODY.PEEK[])")
            if full and isinstance(full[0], tuple):
                out.append((mid, email.message_from_bytes(full[0][1], policy=default_policy)))
            if len(out) >= limit:
                break
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass
    return out


def process_inbox(conn, s, max_items=25):
    """Read new lead emails and create contacts. Returns a summary dict."""
    import datetime as dt
    import speed
    from util import iso, now_utc
    res = {"checked": 0, "created": 0, "updated": 0, "skipped": 0, "needs_you": 0, "error": ""}
    if s.get("lead_email_on") != "1":
        return res
    since = (now_utc() - dt.timedelta(days=3)).date()
    seen = {r[0] for r in conn.execute("SELECT message_id FROM processed_lead_emails WHERE created_at>=?",
                                       (iso(now_utc() - dt.timedelta(days=10)),)).fetchall()}
    try:
        msgs = fetch_new(s, seen, since, limit=max_items)
    except Exception as e:  # noqa: BLE001
        res["error"] = str(e)[:300]
        return res
    own = [s.get("agent_email"), s.get("smtp_user"), s.get("imap_user"), s.get("alert_email")]
    for mid, msg in msgs:
        res["checked"] += 1
        p = parse(msg, own)
        result, lead_id, src = "not a lead email", None, ""
        if p is None and s.get("lead_email_any_sender") != "1":
            res["skipped"] += 1
        elif p is None:
            res["skipped"] += 1
        elif p["needs_attention"]:
            result, src = p["needs_attention"], p["source"]
            res["needs_you"] += 1
        else:
            src = p["source"]
            lead_id, created = speed.intake(conn, s, to_lead_data(p), how=f"{p['portal']} lead email", note=p["subject"])
            result = "created" if created else "updated"
            res["created" if created else "updated"] += 1
        conn.execute("INSERT INTO processed_lead_emails(message_id, source, lead_id, result, created_at) VALUES(?,?,?,?,?) "
                     "ON CONFLICT(message_id) DO NOTHING", (mid[:500], src, lead_id, result[:300], iso(now_utc())))
        conn.commit()
    return res
