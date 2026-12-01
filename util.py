"""Small helpers shared across the app."""
import datetime as dt
import re
from zoneinfo import ZoneInfo

UTC = dt.timezone.utc


def now_utc():
    return dt.datetime.now(UTC).replace(microsecond=0)


def iso(d):
    if d is None:
        return None
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    if not s:
        return None
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def tz_of(settings):
    try:
        return ZoneInfo(settings.get("timezone") or "America/New_York")
    except Exception:
        return ZoneInfo("America/New_York")


def local_day_start_utc(settings, when=None):
    """Midnight today (in the agent's timezone), expressed in UTC."""
    tz = tz_of(settings)
    local = (when or now_utc()).astimezone(tz)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def normalize_phone(raw):
    """Return +1XXXXXXXXXX for a valid US/CA number, else ''."""
    d = re.sub(r"\D", "", str(raw or ""))
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    if len(d) != 10:
        return ""
    return "+1" + d


def pretty_phone(p):
    d = re.sub(r"\D", "", p or "")
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    if len(d) == 10:
        return f"({d[:3]}) {d[3:6]}-{d[6:]}"
    return p or ""


def to_int(v):
    if v is None:
        return None
    s = re.sub(r"[^\d.\-]", "", str(v))
    if s in ("", "-", ".", "-."):
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def money_short(n):
    if not n:
        return ""
    if n >= 1_000_000:
        v = n / 1_000_000
        return f"${v:.2f}".rstrip("0").rstrip(".") + "M"
    if n >= 1000:
        return f"${round(n / 1000)}k"
    return f"${n}"


def price_range(lead):
    lo, hi = lead.get("price_min"), lead.get("price_max")
    if lo and hi:
        return f"{money_short(lo)}–{money_short(hi)}"
    if hi:
        return f"up to {money_short(hi)}"
    if lo:
        return f"{money_short(lo)}+"
    return "your price range"


def merge_fields(lead, s):
    first = (lead.get("first_name") or "").strip().title()
    last = (lead.get("last_name") or "").strip().title()
    return {
        "first_name": first or "there",
        "last_name": last,
        "full_name": (f"{first} {last}").strip() or "there",
        "address": (lead.get("address") or "").strip() or "your home",
        "city": (lead.get("city") or "").strip() or "your area",
        "state": (lead.get("state") or "").strip(),
        "zip": (lead.get("zip") or "").strip(),
        "area": (lead.get("area") or lead.get("city") or "").strip() or "the area",
        "price_range": price_range(lead),
        "agent_name": s.get("agent_name") or "your agent",
        "agent_first": (s.get("agent_name") or "").split(" ")[0] or "me",
        "agent_phone": pretty_phone(s.get("agent_phone")),
        "agent_email": s.get("agent_email") or s.get("smtp_user") or "",
        "brokerage": s.get("brokerage") or "",
        "open_house": (lead.get("open_house_address") or "").strip() or "the open house",
    }


MERGE_FIELD_NAMES = [
    "first_name", "last_name", "full_name", "address", "city", "state", "zip",
    "area", "price_range", "agent_name", "agent_first", "agent_phone",
    "agent_email", "brokerage", "open_house",
]


def render(text, lead, s):
    fields = merge_fields(lead, s)
    if not s.get("brokerage"):
        fields["brokerage"] = ""
    out = re.sub(r"\{(\w+)\}", lambda m: fields.get(m.group(1), m.group(0)), text or "")
    # Tidy phrases left dangling by an empty field, e.g. "Sam with ." -> "Sam."
    return re.sub(r" with (?=[.,!?])", "", out)


def row_to_dict(row):
    return dict(row) if row is not None else None
