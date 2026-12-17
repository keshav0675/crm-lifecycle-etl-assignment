from datetime import date

import pytest

from crm_etl import clean as C
from crm_etl import transform as T


@pytest.mark.parametrize("raw,expected", [
    ("2026-11-16", date(2026, 11, 16)),
    ("16/11/2026", date(2026, 11, 16)),
    ("01/09/2026", date(2026, 9, 1)),      # DD/MM, not MM/DD
    ("06-Nov-2026", date(2026, 11, 6)),
    ("not a date", None),
    ("", None),
])
def test_parse_date(raw, expected):
    assert C.parse_date(raw) == expected


@pytest.mark.parametrize("raw,ok", [
    ("  DEV.ROY@NOVA-FOODS-46.EXAMPLE.COM ", True),
    ("john.doe@@mail.com", False),
    ("no-at-sign.com", False),
    ("a@b", False),
    ("x y@z.com", False),
    ("", False),
])
def test_clean_email(raw, ok):
    email, why = C.clean_email(raw)
    assert (email is not None) == ok
    assert (why is None) == ok
    if ok:
        assert email == email.lower().strip()


@pytest.mark.parametrize("raw,expected", [
    ("$60,000", 60000.0), ("12000", 12000.0), ("", None), ("abc", None), ("-5", None),
])
def test_clean_amount(raw, expected):
    assert C.clean_amount(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("12345", None), ("", None), ("+91 9877834855", "+919877834855"), ("(885) 555-6147", "+18855556147"),
])
def test_clean_phone(raw, expected):
    assert C.clean_phone(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("india", "India"), ("IN", "India"), ("USA", "United States"), ("US", "United States"),
    ("UK", "United Kingdom"), ("United Kingdom", "United Kingdom"), ("UAE", "United Arab Emirates"), ("", None),
])
def test_clean_country(raw, expected):
    assert C.clean_country(raw) == expected


def test_clean_status_casing():
    assert C.clean_lead_status("CONVERTED") == "Converted"
    assert C.clean_lead_status("bogus") is None


def _lead(lid, email, created, **kw):
    base = {"lead_id": lid, "first_name": "A", "last_name": "B", "email": email, "phone": None, "company": None,
            "company_size": None, "industry": None, "country": None, "source": "Website", "lead_status": "New",
            "created_date": created, "owner": None, "dq_flags": []}
    base.update(kw)
    return base


def test_dedupe_keeps_earliest_and_backfills():
    old = _lead("L1", "a@x.com", date(2026, 1, 1), phone=None)
    new = _lead("L9", "a@x.com", date(2026, 11, 1), phone="+911234567890", company="Acme")
    survivors, mm = T.dedupe_leads([new, old])
    assert len(survivors) == 1
    s = survivors[0]
    assert s["lead_id"] == "L1" and mm == {"L1": "L1", "L9": "L1"}
    assert s["phone"] == "+911234567890" and s["company"] == "Acme"  # blanks back-filled
    assert any(f.startswith("merged_duplicates:L9") for f in s["dq_flags"])


def test_children_reattach_and_nothing_dropped_silently():
    rejects = T.Rejects()
    leads, rej_ids = T.clean_leads([
        {"lead_id": "L1", "email": "a@x.com", "created_date": "2026-01-01", "lead_status": "new"},
        {"lead_id": "L9", "email": "A@X.COM ", "created_date": "2026-11-01", "lead_status": "New"},
        {"lead_id": "L8", "email": "", "created_date": "2026-11-01", "lead_status": "New"},
    ], rejects)
    survivors, mm = T.dedupe_leads(leads)
    all_ids = {"L1", "L9", "L8"}
    raw_acts = [
        {"activity_id": "A1", "lead_id": "L9", "activity_type": "call", "activity_date": "2026-10-01"},   # dup lead -> L1
        {"activity_id": "A1", "lead_id": "L9", "activity_type": "call", "activity_date": "2026-10-01"},   # repeated row
        {"activity_id": "A2", "lead_id": "L8", "activity_type": "call", "activity_date": "2026-10-01"},   # parent quarantined
        {"activity_id": "A3", "lead_id": "L404", "activity_type": "call", "activity_date": "2026-10-01"}, # orphan
        {"activity_id": "A4", "lead_id": "L1", "activity_type": "call", "activity_date": "2027-01-01"},   # future
    ]
    acts = T.clean_activities(raw_acts, mm, all_ids, rej_ids, date(2026, 11, 16), rejects)
    assert [(a["activity_id"], a["lead_id"]) for a in acts] == [("A1", "L1")]
    reasons = sorted(r["reason"].split(" ")[0] for r in rejects.rows if r["source_table"] == "activities")
    assert len(raw_acts) == len(acts) + len([r for r in rejects.rows if r["source_table"] == "activities"])
    assert any("orphan" in r["reason"] for r in rejects.rows)
    assert any("quarantined" in r["reason"] for r in rejects.rows)
    assert any("future" in r["reason"] for r in rejects.rows)
    assert any(r["source_table"] == "leads" and r["reason"] == "missing email" for r in rejects.rows)


def test_order_with_end_before_start_is_rejected():
    rejects = T.Rejects()
    out = T.clean_orders([{"order_id": "O1", "lead_id": "L1", "order_date": "2026-05-01", "amount": "$1,000",
                           "contract_end_date": "2026-04-01"}], {"L1": "L1"}, {"L1"}, set(), rejects)
    assert out == [] and len(rejects.rows) == 1
