"""Entity-level transform: clean each table, de-duplicate leads, re-attach children, quarantine rejects."""
import json
from collections import defaultdict

from . import clean as C


class Rejects:
    """Collects every dropped record with a reason. Nothing is dropped silently."""

    def __init__(self):
        self.rows = []

    def add(self, table, record_id, reason, raw):
        self.rows.append({
            "source_table": table,
            "record_id": record_id,
            "reason": reason,
            "raw_record": json.dumps(raw, ensure_ascii=False, sort_keys=True),
        })


def clean_leads(raw_leads, rejects):
    """Returns (clean_leads, rejected_lead_ids). Lead-level hard failures are quarantined."""
    good, rejected_ids = [], set()
    seen_ids = set()
    for r in raw_leads:
        lid = (r.get("lead_id") or "").strip()
        if not lid:
            rejects.add("leads", "", "missing lead_id", r)
            continue
        if lid in seen_ids:
            rejects.add("leads", lid, "duplicate lead_id (exact source id repeated)", r)
            continue
        seen_ids.add(lid)
        email, why = C.clean_email(r.get("email"))
        if why:
            rejects.add("leads", lid, why, r)
            rejected_ids.add(lid)
            continue
        created = C.parse_date(r.get("created_date"))
        if created is None:
            rejects.add("leads", lid, "unparseable created_date", r)
            rejected_ids.add(lid)
            continue
        status = C.clean_lead_status(r.get("lead_status"))
        if status is None:
            rejects.add("leads", lid, "unknown lead_status", r)
            rejected_ids.add(lid)
            continue
        flags = []
        phone = C.clean_phone(r.get("phone"))
        if (r.get("phone") or "").strip() and phone is None:
            flags.append("phone_invalid_nulled")
        good.append({
            "lead_id": lid,
            "first_name": C.clean_name(r.get("first_name")),
            "last_name": C.clean_name(r.get("last_name")),
            "email": email,
            "phone": phone,
            "company": C.clean_text(r.get("company")),
            "company_size": C.clean_int(r.get("company_size")),
            "industry": C.clean_text(r.get("industry")),
            "country": C.clean_country(r.get("country")),
            "source": C.clean_text(r.get("source")),
            "lead_status": status,
            "created_date": created,
            "owner": C.clean_text(r.get("owner")),
            "dq_flags": flags,
        })
    return good, rejected_ids


def dedupe_leads(leads):
    """Group by normalised email. Survivor = earliest created_date (tie: lowest lead_id).
    Blank survivor fields are back-filled from the duplicates. Returns (survivors, merge_map)
    where merge_map maps every lead_id (incl. survivors) to its survivor lead_id."""
    groups = defaultdict(list)
    for l in leads:
        groups[l["email"]].append(l)
    survivors, merge_map = [], {}
    for email in sorted(groups):
        members = sorted(groups[email], key=lambda x: (x["created_date"], x["lead_id"]))
        keep = dict(members[0])
        keep["dq_flags"] = list(keep["dq_flags"])
        keep["merged_ids"] = []
        for dup in members[1:]:
            for k, v in dup.items():
                if k in ("dq_flags", "lead_id", "created_date", "lead_status", "merged_ids"):
                    continue
                if keep.get(k) is None and v is not None:
                    keep[k] = v
            keep["merged_ids"].append(dup["lead_id"])
            merge_map[dup["lead_id"]] = keep["lead_id"]
        if keep["merged_ids"]:
            keep["dq_flags"].append("merged_duplicates:" + "|".join(keep["merged_ids"]))
        merge_map[keep["lead_id"]] = keep["lead_id"]
        survivors.append(keep)
    return survivors, merge_map


def _resolve_parent(table, rid, lead_id, merge_map, all_source_ids, rejected_ids, raw, rejects):
    lid = (lead_id or "").strip()
    if lid in merge_map:
        return merge_map[lid]
    if lid in rejected_ids:
        rejects.add(table, rid, "parent lead quarantined (%s)" % lid, raw)
    elif lid in all_source_ids:
        rejects.add(table, rid, "parent lead not usable (%s)" % lid, raw)
    else:
        rejects.add(table, rid, "orphan: lead_id %s not found in leads" % (lid or "<blank>"), raw)
    return None


def clean_activities(raw, merge_map, all_ids, rejected_ids, today, rejects):
    out, seen = [], set()
    for r in raw:
        aid = (r.get("activity_id") or "").strip()
        if aid in seen:
            rejects.add("activities", aid, "duplicate activity_id (repeated row)", r)
            continue
        seen.add(aid)
        atype = (r.get("activity_type") or "").strip().lower()
        d = C.parse_date(r.get("activity_date"))
        if atype not in C.ACTIVITY_TYPES:
            rejects.add("activities", aid, "unknown activity_type", r)
            continue
        if d is None:
            rejects.add("activities", aid, "unparseable activity_date", r)
            continue
        if d > today:
            rejects.add("activities", aid, "future-dated activity (after as-of date %s)" % today, r)
            continue
        lead = _resolve_parent("activities", aid, r.get("lead_id"), merge_map, all_ids, rejected_ids, r, rejects)
        if lead is None:
            continue
        out.append({"activity_id": aid, "lead_id": lead, "source_lead_id": r["lead_id"].strip(),
                    "activity_type": atype, "activity_date": d})
    return out


def clean_opportunities(raw, merge_map, all_ids, rejected_ids, rejects):
    out, seen = [], set()
    for r in raw:
        oid = (r.get("opp_id") or "").strip()
        if oid in seen:
            rejects.add("opportunities", oid, "duplicate opp_id", r)
            continue
        seen.add(oid)
        stage = C.clean_opp_stage(r.get("stage"))
        amount = C.clean_amount(r.get("amount"))
        d = C.parse_date(r.get("close_date"))
        if stage is None:
            rejects.add("opportunities", oid, "unknown stage", r)
            continue
        if amount is None:
            rejects.add("opportunities", oid, "missing/invalid amount", r)
            continue
        if d is None:
            rejects.add("opportunities", oid, "unparseable close_date", r)
            continue
        lead = _resolve_parent("opportunities", oid, r.get("lead_id"), merge_map, all_ids, rejected_ids, r, rejects)
        if lead is None:
            continue
        out.append({"opp_id": oid, "lead_id": lead, "stage": stage, "amount": amount,
                    "close_date": d, "is_open": stage in C.OPEN_OPP_STAGES})
    return out


def clean_orders(raw, merge_map, all_ids, rejected_ids, rejects):
    out, seen = [], set()
    for r in raw:
        oid = (r.get("order_id") or "").strip()
        if oid in seen:
            rejects.add("orders", oid, "duplicate order_id", r)
            continue
        seen.add(oid)
        amount = C.clean_amount(r.get("amount"))
        od = C.parse_date(r.get("order_date"))
        ce = C.parse_date(r.get("contract_end_date"))
        if amount is None:
            rejects.add("orders", oid, "missing/invalid amount", r)
            continue
        if od is None or ce is None:
            rejects.add("orders", oid, "unparseable order_date or contract_end_date", r)
            continue
        if ce <= od:
            rejects.add("orders", oid, "contract_end_date not after order_date", r)
            continue
        lead = _resolve_parent("orders", oid, r.get("lead_id"), merge_map, all_ids, rejected_ids, r, rejects)
        if lead is None:
            continue
        out.append({"order_id": oid, "lead_id": lead, "order_date": od, "amount": amount,
                    "contract_end_date": ce})
    return out


def clean_tickets(raw, merge_map, all_ids, rejected_ids, rejects):
    out, seen = [], set()
    for r in raw:
        tid = (r.get("ticket_id") or "").strip()
        if tid in seen:
            rejects.add("tickets", tid, "duplicate ticket_id", r)
            continue
        seen.add(tid)
        status = C.clean_ticket_status(r.get("status"))
        sev = C.clean_severity(r.get("severity"))
        d = C.parse_date(r.get("opened_date"))
        if status is None or sev is None or d is None:
            rejects.add("tickets", tid, "invalid status/severity/opened_date", r)
            continue
        lead = _resolve_parent("tickets", tid, r.get("lead_id"), merge_map, all_ids, rejected_ids, r, rejects)
        if lead is None:
            continue
        out.append({"ticket_id": tid, "lead_id": lead, "opened_date": d, "status": status,
                    "severity": sev, "is_open": status != "Closed"})
    return out
