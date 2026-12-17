import sqlite3
from datetime import date

from crm_etl import pipeline

ROOT = pipeline.ROOT
AS_OF = date(2026, 11, 16)


def _run(tmp_path):
    return pipeline.run(AS_OF, ROOT / "data" / "raw", tmp_path / "out", tmp_path / "wh.db", ROOT / "config" / "rules.json")


def _dump(db):
    con = sqlite3.connect(db)
    try:
        return {t: sorted(con.execute("SELECT * FROM %s" % t).fetchall())
                for t in ("dim_lead", "fact_activity", "fact_opportunity", "fact_order", "fact_ticket",
                          "rejects", "lead_lifecycle_snapshot", "run_log", "lead_merge_map")}
    finally:
        con.close()


def test_idempotent_rerun_gives_identical_warehouse_and_files(tmp_path):
    _run(tmp_path)
    first = _dump(tmp_path / "wh.db")
    files1 = {p.name: p.read_bytes() for p in (tmp_path / "out").rglob("*.csv")}
    _run(tmp_path)
    second = _dump(tmp_path / "wh.db")
    files2 = {p.name: p.read_bytes() for p in (tmp_path / "out").rglob("*.csv")}
    assert first == second
    assert files1 == files2


def test_every_lead_in_exactly_one_stage_and_team_and_queue(tmp_path):
    res = _run(tmp_path)
    snap = res["snapshot"]
    ids = [s["lead_id"] for s in snap]
    assert len(ids) == len(set(ids))
    assert sum(res["queue_counts"].values()) == len(snap)
    assert all(s["stage"] and s["team"] and s["priority"] and s["reason"] for s in snap)
    assert len(list((tmp_path / "out" / "queues").glob("*.csv"))) == 9  # one file per team


def test_row_reconciliation_and_known_data_problems(tmp_path):
    res = _run(tmp_path)
    log = {(s, m): v for s, m, v in res["run_log"]}
    assert log[("extract", "leads_rows")] == 259
    assert log[("dedupe", "duplicates_merged")] == 10
    reasons = [r["reason"] for r in res["rejects"]]
    assert sum("missing email" in r for r in reasons) == 5
    assert sum("invalid email" in r for r in reasons) == 4
    assert sum("future-dated" in r for r in reasons) == 4
    assert sum("duplicate activity_id" in r for r in reasons) == 6
    assert sum("orphan" in r for r in reasons) == 9  # 6 activities + 2 orders + 1 ticket


def test_rerun_with_other_date_keeps_earlier_snapshot(tmp_path):
    _run(tmp_path)
    pipeline.run(date(2026, 11, 17), ROOT / "data" / "raw", tmp_path / "out", tmp_path / "wh.db", ROOT / "config" / "rules.json")
    con = sqlite3.connect(tmp_path / "wh.db")
    n = con.execute("SELECT COUNT(DISTINCT as_of_date) FROM lead_lifecycle_snapshot").fetchone()[0]
    per_day = con.execute("SELECT COUNT(*) FROM lead_lifecycle_snapshot GROUP BY as_of_date").fetchall()
    con.close()
    assert n == 2 and per_day[0] == per_day[1]
