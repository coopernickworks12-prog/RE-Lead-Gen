"""Sending and receiving: email over SMTP/IMAP, texts over Twilio."""
import datetime as dt
import email
import imaplib
import re
import smtplib
from email.message import EmailMessage
from email.policy import default as default_policy
from email.utils import formataddr, make_msgid, parseaddr

import requests

from util import normalize_phone


class ConfigError(Exception):
    pass


# ---------------------------------------------------------------- email
def email_configured(s):
    return bool(s.get("smtp_host") and s.get("smtp_user") and s.get("smtp_pass"))


def email_footer(s):
    lines = ["", "--", s.get("agent_name") or ""]
    if s.get("brokerage"):
        lines.append(s["brokerage"])
    if s.get("agent_phone"):
        from util import pretty_phone
        lines.append(pretty_phone(s["agent_phone"]))
    lines.append("")
    if s.get("office_address"):
        lines.append(s["office_address"])
    lines.append('If you\'d rather not hear from me, just reply "unsubscribe" and I\'ll take you off my list.')
    return "\n".join(l for l in lines if l is not None)


def send_email(s, to_addr, subject, body):
    if not email_configured(s):
        raise ConfigError("Email isn't set up yet. Add your SMTP details in Settings.")
    if not s.get("office_address"):
        raise ConfigError("Add your office mailing address in Settings (required by CAN-SPAM).")
    msg = EmailMessage()
    from_name = s.get("from_name") or s.get("agent_name") or ""
    msg["From"] = formataddr((from_name, s["smtp_user"]))
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Reply-To"] = s.get("agent_email") or s["smtp_user"]
    msg["List-Unsubscribe"] = f"<mailto:{s['smtp_user']}?subject=unsubscribe>"
    msg["Message-ID"] = make_msgid(domain=s["smtp_user"].split("@")[-1])
    msg.set_content(body + "\n" + email_footer(s))
    port = int(s.get("smtp_port") or 587)
    if port == 465:
        server = smtplib.SMTP_SSL(s["smtp_host"], port, timeout=30)
    else:
        server = smtplib.SMTP(s["smtp_host"], port, timeout=30)
        server.ehlo()
        if server.has_extn("starttls"):
            server.starttls()
            server.ehlo()
    try:
        if server.has_extn("auth"):
            server.login(s["smtp_user"], s["smtp_pass"])
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:
            pass
    return msg["Message-ID"]


def _plain_body(msg):
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b""
        text = payload.decode("utf-8", "replace")
    if part.get_content_type() == "text/html":
        text = re.sub(r"<br\s*/?>|</p>", "\n", text, flags=re.I)
        text = re.sub(r"<[^>]+>", "", text)
    return text


def strip_quoted(text):
    """Keep only the new part of a reply."""
    out = []
    for line in text.splitlines():
        l = line.strip()
        if l.startswith(">"):
            break
        if re.match(r"^On .+wrote:$", l) or l.startswith("-----Original Message") or l.startswith("From:"):
            break
        out.append(line)
    return "\n".join(out).strip()[:2000]


def fetch_email_replies(s, known_emails, since):
    """Return replies from known lead addresses received since `since` (a date).
    Opens the inbox read-only, so nothing is marked as read."""
    user = s.get("imap_user") or s.get("smtp_user")
    pw = s.get("imap_pass") or s.get("smtp_pass")
    host = s.get("imap_host")
    if not (user and pw and host):
        return []
    M = imaplib.IMAP4_SSL(host, int(s.get("imap_port") or 993))
    results = []
    try:
        M.login(user, pw)
        M.select("INBOX", readonly=True)
        typ, data = M.search(None, f'(SINCE "{since.strftime("%d-%b-%Y")}")')
        ids = data[0].split()[-400:] if data and data[0] else []
        for num in ids:
            typ, hdr = M.fetch(num, "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT)])")
            if not hdr or not isinstance(hdr[0], tuple):
                continue
            h = email.message_from_bytes(hdr[0][1], policy=default_policy)
            sender = parseaddr(str(h.get("From", "")))[1].lower()
            if sender not in known_emails:
                continue
            typ, full = M.fetch(num, "(BODY.PEEK[])")
            if not full or not isinstance(full[0], tuple):
                continue
            m = email.message_from_bytes(full[0][1], policy=default_policy)
            results.append({
                "from": sender,
                "subject": str(m.get("Subject", "")),
                "message_id": str(m.get("Message-ID", "")) or f"imap-{num.decode()}-{sender}",
                "body": strip_quoted(_plain_body(m)),
            })
    finally:
        try:
            M.logout()
        except Exception:
            pass
    return results


# ---------------------------------------------------------------- SMS (Twilio)
def sms_configured(s):
    return bool(s.get("twilio_sid") and s.get("twilio_token") and s.get("twilio_from"))


def _twilio_url(s, path):
    return f"https://api.twilio.com/2010-04-01/Accounts/{s['twilio_sid']}/{path}"


def send_sms(s, to, body):
    if not sms_configured(s):
        raise ConfigError("Texting isn't set up yet. Add your Twilio details in Settings.")
    r = requests.post(
        _twilio_url(s, "Messages.json"),
        data={"From": normalize_phone(s["twilio_from"]) or s["twilio_from"], "To": to, "Body": body},
        auth=(s["twilio_sid"], s["twilio_token"]),
        timeout=30,
    )
    if r.status_code >= 400:
        try:
            msg = r.json().get("message", r.text)
        except ValueError:
            msg = r.text
        raise RuntimeError(f"Twilio error {r.status_code}: {msg}")
    return r.json().get("sid")


def fetch_sms_replies(s, since):
    if not sms_configured(s):
        return []
    params = {
        "To": normalize_phone(s["twilio_from"]) or s["twilio_from"],
        "DateSent>": (since - dt.timedelta(days=1)).strftime("%Y-%m-%d"),
        "PageSize": 200,
    }
    r = requests.get(
        _twilio_url(s, "Messages.json"), params=params,
        auth=(s["twilio_sid"], s["twilio_token"]), timeout=30,
    )
    r.raise_for_status()
    out = []
    for m in r.json().get("messages", []):
        if not str(m.get("direction", "")).startswith("inbound"):
            continue
        out.append({"from": normalize_phone(m.get("from")), "body": m.get("body") or "", "sid": m.get("sid")})
    return out


SMS_STOP_WORDS = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit", "revoke", "optout", "opt out"}
SMS_START_WORDS = {"start", "unstop", "yes"}
EMAIL_OPTOUT_PHRASES = [
    "unsubscribe", "remove me", "take me off", "stop emailing", "stop contacting",
    "do not contact", "don't contact", "dont contact", "do not email", "don't email", "no more emails",
]


def is_sms_stop(body):
    return body.strip().lower().strip(".! ") in SMS_STOP_WORDS


def is_sms_start(body):
    return body.strip().lower().strip(".! ") in {"start", "unstop"}


def is_email_optout(body, subject=""):
    t = f"{subject}\n{body}".lower()
    # Ignore our own footer if the reply quoted it without ">" markers.
    t = re.sub(r"if you.d rather not hear from me[^\n]*", "", t)
    return any(p in t for p in EMAIL_OPTOUT_PHRASES)
