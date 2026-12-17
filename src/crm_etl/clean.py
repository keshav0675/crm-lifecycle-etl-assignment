"""Pure field-level cleaning functions. Each returns the cleaned value, or None if unusable."""
import re
from datetime import datetime

DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%b-%Y")  # DD/MM/YYYY per the data dictionary
EMAIL_RE = re.compile(r"^[a-z0-9._%+\-]+@[a-z0-9\-]+(\.[a-z0-9\-]+)+$")

COUNTRY_MAP = {
    "india": "India", "in": "India",
    "usa": "United States", "us": "United States", "united states": "United States",
    "uk": "United Kingdom", "united kingdom": "United Kingdom", "gb": "United Kingdom",
    "germany": "Germany", "de": "Germany",
    "uae": "United Arab Emirates", "united arab emirates": "United Arab Emirates",
}
LEAD_STATUSES = {"new", "working", "qualified", "converted", "lost", "disqualified"}
OPP_STAGES = {
    "qualification": "Qualification", "proposal": "Proposal", "negotiation": "Negotiation",
    "closed won": "Closed Won", "closed lost": "Closed Lost",
}
OPEN_OPP_STAGES = {"Qualification", "Proposal", "Negotiation"}
TICKET_STATUSES = {"open": "Open", "pending": "Pending", "escalated": "Escalated", "closed": "Closed"}
SEVERITIES = {"low": "Low", "medium": "Medium", "high": "High"}
ACTIVITY_TYPES = {"web_visit", "email_open", "form_submit", "call", "meeting", "demo_request"}


def parse_date(value):
    """Parse the three formats seen in the extracts. Returns a datetime.date or None."""
    if value is None:
        return None
    s = value.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def clean_email(value):
    """Trim + lower-case. Returns (email, None) if valid, (None, reason) otherwise."""
    s = (value or "").strip().lower()
    if not s:
        return None, "missing email"
    if not EMAIL_RE.match(s):
        return None, "invalid email format"
    return s, None


def clean_phone(value):
    """Normalise to +digits. Placeholders / short numbers become None (a bad phone is not fatal)."""
    s = (value or "").strip()
    if not s:
        return None
    digits = re.sub(r"\D", "", s)
    if len(digits) < 8 or len(set(digits)) <= 2:  # '12345' style placeholders
        return None
    if s.startswith("+"):
        return "+" + digits
    if len(digits) == 10:  # bare 10-digit numbers are US-style in this extract
        return "+1" + digits
    return "+" + digits if len(digits) > 10 else digits


def clean_country(value):
    s = (value or "").strip().lower()
    if not s:
        return None
    return COUNTRY_MAP.get(s, s.title())


def clean_lead_status(value):
    s = (value or "").strip().lower()
    return s.title() if s in LEAD_STATUSES else None


def clean_name(value):
    s = (value or "").strip()
    if not s:
        return None
    return s.title() if (s.isupper() or s.islower()) else s


def clean_text(value):
    s = (value or "").strip()
    return s or None


def clean_int(value):
    s = (value or "").strip().replace(",", "")
    if not s:
        return None
    try:
        n = int(float(s))
    except ValueError:
        return None
    return n if n > 0 else None


def clean_amount(value):
    """'$60,000' -> 60000.0. Returns None if missing, unparseable or not positive."""
    s = (value or "").strip().replace("$", "").replace(",", "")
    if not s:
        return None
    try:
        n = float(s)
    except ValueError:
        return None
    return n if n > 0 else None


def clean_opp_stage(value):
    return OPP_STAGES.get((value or "").strip().lower())


def clean_ticket_status(value):
    return TICKET_STATUSES.get((value or "").strip().lower())


def clean_severity(value):
    return SEVERITIES.get((value or "").strip().lower())
