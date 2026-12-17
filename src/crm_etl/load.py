"""Load to SQLite + write team work-queue files and the rejects file.

Idempotency strategy
  * Current-state tables (dim_lead, fact_*, rejects, lead_merge_map) are fully replaced inside ONE
    transaction on every run, so a re-run (or a crash mid-run) can never leave duplicates or half data.
  * lead_lifecycle_snapshot is keyed by (as_of_date, lead_id): a run first deletes that as_of_date and
    re-inserts it. Other dates are never touched, so history is preserved and a rule change only
    affects the date being re-run (rows carry rules_version).
"""
import csv
import os
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS dim_lead (
  lead_id TEXT PRIMARY KEY, first_name TEXT, last_name TEXT, email TEXT UNIQUE, phone TEXT,
  company TEXT, company_size INTEGER, industry TEXT, country TEXT, source TEXT, lead_status TEXT,
  created_date TEXT, owner TEXT, dq_flags TEXT);
CREATE TABLE IF NOT EXISTS lead_merge_map (source_lead_id TEXT PRIMARY KEY, survivor_lead_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fact_activity (
  activity_id TEXT PRIMARY KEY, lead_id TEXT NOT NULL, source_lead_id TEXT, activity_type TEXT, activity_date TEXT);
CREATE TABLE IF NOT EXISTS fact_opportunity (
  opp_id TEXT PRIMARY KEY, lead_id TEXT NOT NULL, stage TEXT, amount REAL, close_date TEXT, is_open INTEGER);
CREATE TABLE IF NOT EXISTS fact_order (
  order_id TEXT PRIMARY KEY, lead_id TEXT NOT NULL, order_date TEXT, amount REAL, contract_end_date TEXT);
CREATE TABLE IF NOT EXISTS fact_ticket (
  ticket_id TEXT PRIMARY KEY, lead_id TEXT NOT NULL, opened_date TEXT, status TEXT, severity TEXT, is_open INTEGER);
CREATE TABLE IF NOT EXISTS rejects (
  source_table TEXT, record_id TEXT, reason TEXT, raw_record TEXT);
CREATE TABLE IF NOT EXISTS stage_dim (
  stage TEXT PRIMARY KEY, default_team TEXT, funnel_rank INTEGER, is_sql_or_better INTEGER);
CREATE TABLE IF NOT EXISTS lead_lifecycle_snapshot (
  as_of_date TEXT NOT NULL, lead_id TEXT NOT NULL, rules_version TEXT NOT NULL,
  stage TEXT NOT NULL, team TEXT NOT NULL, priority TEXT NOT NULL, reason TEXT NOT NULL, rule_id TEXT NOT NULL,
  score INTEGER, last_activity_date TEXT, is_customer INTEGER, clv REAL, latest_contract_end TEXT,
  days_to_contract_end INTEGER, in_renewal_window INTEGER, flags TEXT,
  PRIMARY KEY (as_of_date, lead_id));
CREATE TABLE IF NOT EXISTS run_log (
  as_of_date TEXT NOT NULL, step TEXT NOT NULL, metric TEXT NOT NULL, value INTEGER,
  PRIMARY KEY (as_of_date, step, metric));
DROP VIEW IF EXISTS v_lead_current;
CREATE VIEW v_lead_current AS
  SELECT s.*, l.first_name, l.last_name, l.email, l.company, l.company_size, l.source, l.country, l.owner
  FROM lead_lifecycle_snapshot s JOIN dim_lead l USING (lead_id)
  WHERE s.as_of_date = (SELECT MAX(as_of_date) FROM lead_lifecycle_snapshot);
"""


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def load_warehouse(db_path, as_of, cfg, leads, merge_map, activities, opps, orders, tickets, rejects, snapshot, run_log):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path)
    try:
        con.executescript(SCHEMA)
        with con:  # single transaction: all-or-nothing
            for t in ("dim_lead", "lead_merge_map", "fact_activity", "fact_opportunity", "fact_order",
                      "fact_ticket", "rejects", "stage_dim"):
                con.execute("DELETE FROM %s" % t)
            con.executemany(
                "INSERT INTO dim_lead VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(l["lead_id"], l["first_name"], l["last_name"], l["email"], l["phone"], l["company"],
                  l["company_size"], l["industry"], l["country"], l["source"], l["lead_status"],
                  _iso(l["created_date"]), l["owner"], ";".join(l["dq_flags"])) for l in leads])
            con.executemany("INSERT INTO lead_merge_map VALUES (?,?)", sorted(merge_map.items()))
            con.executemany("INSERT INTO fact_activity VALUES (?,?,?,?,?)",
                            [(a["activity_id"], a["lead_id"], a["source_lead_id"], a["activity_type"], _iso(a["activity_date"])) for a in activities])
            con.executemany("INSERT INTO fact_opportunity VALUES (?,?,?,?,?,?)",
                            [(o["opp_id"], o["lead_id"], o["stage"], o["amount"], _iso(o["close_date"]), int(o["is_open"])) for o in opps])
            con.executemany("INSERT INTO fact_order VALUES (?,?,?,?,?)",
                            [(o["order_id"], o["lead_id"], _iso(o["order_date"]), o["amount"], _iso(o["contract_end_date"])) for o in orders])
            con.executemany("INSERT INTO fact_ticket VALUES (?,?,?,?,?,?)",
                            [(t["ticket_id"], t["lead_id"], _iso(t["opened_date"]), t["status"], t["severity"], int(t["is_open"])) for t in tickets])
            con.executemany("INSERT INTO rejects VALUES (?,?,?,?)",
                            [(r["source_table"], r["record_id"], r["reason"], r["raw_record"]) for r in rejects])
            con.executemany("INSERT INTO stage_dim VALUES (?,?,?,?)",
                            [(k, v["team"], v["rank"], int(v["sql_or_better"])) for k, v in cfg["stages"].items()])
            con.execute("DELETE FROM lead_lifecycle_snapshot WHERE as_of_date = ?", (as_of.isoformat(),))
            con.executemany(
                "INSERT INTO lead_lifecycle_snapshot VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(as_of.isoformat(), s["lead_id"], cfg["rules_version"], s["stage"], s["team"], s["priority"], s["reason"],
                  s["rule_id"], s["score"], _iso(s["last_activity"]), int(s["is_customer"]), s["clv"],
                  _iso(s["latest_contract_end"]), s["days_to_contract_end"], int(s["in_renewal_window"]),
                  ";".join(s["flags"])) for s in snapshot])
            con.execute("DELETE FROM run_log WHERE as_of_date = ?", (as_of.isoformat(),))
            con.executemany("INSERT INTO run_log VALUES (?,?,?,?)",
                            [(as_of.isoformat(), a, b, c) for a, b, c in run_log])
    finally:
        con.close()


QUEUE_COLUMNS = ["priority", "lead_id", "first_name", "last_name", "email", "phone", "company", "company_size",
                 "country", "source", "owner", "stage", "score", "reason", "clv", "days_to_contract_end", "flags", "rule_id"]
PRIORITY_ORDER = {"P1": 1, "P2": 2, "P3": 3, "P4": 4}


def _safe_name(team):
    return "".join(c if c.isalnum() else "_" for c in team).strip("_").lower()


def write_queues(out_dir, as_of, cfg, rows):
    """One CSV per team (always written, even if empty, so consumers can rely on the file existing).
    Files are fully overwritten each run -> idempotent."""
    qdir = Path(out_dir) / "queues"
    qdir.mkdir(parents=True, exist_ok=True)
    for old in qdir.glob("*.csv"):
        old.unlink()
    counts = {}
    for team in cfg["all_teams"]:
        mine = [r for r in rows if r["team"] == team]
        mine.sort(key=lambda r: (PRIORITY_ORDER[r["priority"]], -(r["score"] or 0), -(r["clv"] or 0), r["lead_id"]))
        with open(qdir / ("%s.csv" % _safe_name(team)), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=QUEUE_COLUMNS, extrasaction="ignore")
            w.writeheader()
            w.writerows(mine)
        counts[team] = len(mine)
    return counts


def write_rejects(out_dir, rejects):
    p = Path(out_dir) / "rejects.csv"
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["source_table", "record_id", "reason", "raw_record"])
        w.writeheader()
        w.writerows(sorted(rejects, key=lambda r: (r["source_table"], r["record_id"], r["reason"])))
    return p
