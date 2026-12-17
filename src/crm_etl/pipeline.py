"""Orchestrator. Usage:  python -m crm_etl.pipeline --as-of 2026-11-16"""
import argparse
import csv
import json
import logging
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

from . import load, rules, scoring, transform

log = logging.getLogger("crm_etl")
ROOT = Path(__file__).resolve().parents[2]


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def build_snapshot(leads, activities, opps, orders, tickets, cfg, today):
    by = {k: defaultdict(list) for k in ("act", "opp", "ord", "tix")}
    for a in activities:
        by["act"][a["lead_id"]].append(a)
    for o in opps:
        by["opp"][o["lead_id"]].append(o)
    for o in orders:
        by["ord"][o["lead_id"]].append(o)
    for t in tickets:
        by["tix"][t["lead_id"]].append(t)
    snapshot, queue_rows = [], []
    for l in sorted(leads, key=lambda x: x["lead_id"]):
        acts = by["act"][l["lead_id"]]
        score, last, hot = scoring.score_lead(acts, today, cfg)
        score_ever, _, _ = scoring.score_lead(acts, today, cfg, decay=False)
        ctx = {"lead": l, "score": score, "score_ever": score_ever, "last_activity": last, "hot": hot,
               "orders": by["ord"][l["lead_id"]], "opps": by["opp"][l["lead_id"]], "tickets": by["tix"][l["lead_id"]]}
        res = rules.classify(ctx, cfg, today)
        cust = rules.customer_facts(ctx["orders"], today)
        d = cust["days_to_contract_end"] if cust else None
        flags = list(res["flags"]) + [f for f in l["dq_flags"]]
        row = {
            "lead_id": l["lead_id"], "stage": res["stage"], "team": res["team"], "priority": res["priority"],
            "reason": res["reason"], "rule_id": res["rule_id"], "score": score, "last_activity": last,
            "is_customer": bool(cust), "clv": cust["clv"] if cust else None,
            "latest_contract_end": cust["latest_contract_end"] if cust else None,
            "days_to_contract_end": d,
            "in_renewal_window": bool(cust and 0 <= d <= cfg["windows"]["renewal_window_days"]),
            "flags": flags,
        }
        snapshot.append(row)
        q = dict(row)
        q.update({k: l[k] for k in ("first_name", "last_name", "email", "phone", "company", "company_size", "country", "source", "owner")})
        q["flags"] = ";".join(flags)
        queue_rows.append(q)
    return snapshot, queue_rows


def run(as_of, raw_dir, out_dir, db_path, config_path):
    cfg = json.loads(Path(config_path).read_text())
    log.info("run start as_of=%s rules_version=%s", as_of, cfg["rules_version"])
    run_log = []

    def count(step, metric, n):
        run_log.append((step, metric, n))
        log.info("%-10s %-34s %6d", step, metric, n)

    # ---- Extract
    raw = {n: read_csv(Path(raw_dir) / ("%s.csv" % n)) for n in ("leads", "activities", "opportunities", "orders", "tickets")}
    for n, rows in raw.items():
        count("extract", "%s_rows" % n, len(rows))

    # ---- Transform
    rejects = transform.Rejects()
    all_ids = {(r.get("lead_id") or "").strip() for r in raw["leads"]}
    clean_leads, rejected_ids = transform.clean_leads(raw["leads"], rejects)
    count("clean", "leads_valid", len(clean_leads))
    count("clean", "leads_rejected", len(rejected_ids))
    survivors, merge_map = transform.dedupe_leads(clean_leads)
    count("dedupe", "leads_after_dedupe", len(survivors))
    count("dedupe", "duplicates_merged", len(clean_leads) - len(survivors))

    acts = transform.clean_activities(raw["activities"], merge_map, all_ids, rejected_ids, as_of, rejects)
    opps = transform.clean_opportunities(raw["opportunities"], merge_map, all_ids, rejected_ids, rejects)
    orders = transform.clean_orders(raw["orders"], merge_map, all_ids, rejected_ids, rejects)
    tickets = transform.clean_tickets(raw["tickets"], merge_map, all_ids, rejected_ids, rejects)
    for n, rows in (("activities", acts), ("opportunities", opps), ("orders", orders), ("tickets", tickets)):
        count("clean", "%s_kept" % n, len(rows))
    count("clean", "rejects_total", len(rejects.rows))

    # reconciliation: every input row is either kept, merged (leads) or rejected
    merged = len(clean_leads) - len(survivors)
    lead_rejects = sum(1 for r in rejects.rows if r["source_table"] == "leads")
    assert len(raw["leads"]) == len(survivors) + merged + lead_rejects, "row reconciliation failed for leads"
    for n, kept in (("activities", acts), ("opportunities", opps), ("orders", orders), ("tickets", tickets)):
        rej = sum(1 for r in rejects.rows if r["source_table"] == n)
        assert len(raw[n]) == len(kept) + rej, "row reconciliation failed for %s" % n

    # ---- Classify & route
    snapshot, queue_rows = build_snapshot(survivors, acts, opps, orders, tickets, cfg, as_of)
    count("classify", "leads_classified", len(snapshot))
    for stage in sorted({s["stage"] for s in snapshot}):
        count("classify", "stage:%s" % stage, sum(1 for s in snapshot if s["stage"] == stage))

    # ---- Load
    load.load_warehouse(db_path, as_of, cfg, survivors, merge_map, acts, opps, orders, tickets, rejects.rows, snapshot, run_log)
    qcounts = load.write_queues(out_dir, as_of, cfg, queue_rows)
    for t, n in qcounts.items():
        count("queues", "team:%s" % t, n)
    assert sum(qcounts.values()) == len(snapshot), "every lead must be in exactly one queue"
    load.write_rejects(out_dir, rejects.rows)
    log.info("run complete")
    return {"snapshot": snapshot, "rejects": rejects.rows, "queue_counts": qcounts, "run_log": run_log}


def main(argv=None):
    ap = argparse.ArgumentParser(description="CRM lifecycle ETL")
    ap.add_argument("--as-of", required=True, help="'today' for the run, YYYY-MM-DD (no system clock is read)")
    ap.add_argument("--raw-dir", default=str(ROOT / "data" / "raw"))
    ap.add_argument("--out-dir", default=str(ROOT / "output"))
    ap.add_argument("--db", default=str(ROOT / "warehouse" / "crm.db"))
    ap.add_argument("--config", default=str(ROOT / "config" / "rules.json"))
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    run(date.fromisoformat(a.as_of), a.raw_dir, a.out_dir, a.db, a.config)


if __name__ == "__main__":
    main()
